"""Exact row-bitset T enumeration and lazy first-success N for G10H."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import json
from typing import Callable, TypeVar

import numpy as np

from storm_search.g7_adapter import to_proposal
from storm_search.model import Assignment, Clock
from storm_search.rng import separated_rng
from storm_search_g10e.model import CrossLayerWitness
from storm_search_g10e.screening import verify_cross_layer_witness

from .audit import G10HQueryGuard, QueryCategory, QueryStop
from .context import G10HDescriptorView, G10HStageContext
from .model import (
    G10HNTranscript,
    G10HPair,
    G10HPlan,
    G10HPlanStats,
    G10HTSelection,
    canonical_sha256,
)
from .sampling import LazyFisherYates, PCG64Bounded


G10H_T_RNG_PROTOCOL = "STORM-G10H-T-v1"
G10H_N_RNG_PROTOCOL = "STORM-G10H-N-PERM-v1"
INNER_CHECKPOINT_OPERATIONS = 256
_QueryResult = TypeVar("_QueryResult")


def _overlap(left: Assignment, right: Assignment) -> bool:
    return left.entry < right.exit and right.entry < left.exit


def _descriptor(assignment: Assignment) -> tuple[int, int, int, int, int]:
    return (
        assignment.block_id,
        assignment.bay_id,
        assignment.orientation_index,
        assignment.entry,
        assignment.exit,
    )


def _anchor_bounds(
    context: G10HStageContext, parent: Assignment
) -> tuple[int, int, int, int] | None:
    masks = context.masks
    local = masks.local(parent.block_id, parent.orientation_index).full
    cells = [cell for band in local for cell in band]
    if not cells:
        return None
    min_u = min(u for u, _ in cells)
    max_u = max(u for u, _ in cells)
    min_v = min(v for _, v in cells)
    max_v = max(v for _, v in cells)
    bay = masks.problem["bays"][parent.bay_id]
    width = int(bay["width"]) * masks.r
    height = int(bay["height"]) * masks.r
    ceil_div = lambda value, divisor: -((-value) // divisor)
    bounds = (
        ceil_div(-min_u, masks.r),
        (width - 1 - max_u) // masks.r,
        ceil_div(-min_v, masks.r),
        (height - 1 - max_v) // masks.r,
    )
    if bounds[0] > bounds[1] or bounds[2] > bounds[3]:
        return None
    return bounds


def _rng_binding(
    *,
    context: G10HStageContext,
    view: G10HDescriptorView,
    purpose: str,
    protocol: str,
    block_id: int,
) -> tuple[np.random.Generator, str]:
    keyed_operator = f"{context.operator_pair}|{view.canonical_sha256}"
    payload = {
        "protocol": protocol,
        "numpy_version": np.__version__,
        "bit_generator": "PCG64",
        "instance_sha256": context.problem.instance_sha256,
        "run_seed": context.run_seed,
        "purpose": purpose,
        "iteration": context.iteration,
        "operator_pair": keyed_operator,
        "repair_stage": context.repair_stage,
        "block_id": block_id,
        "context_sha256": context.canonical_sha256,
        "descriptor_view_sha256": view.canonical_sha256,
    }
    generator = separated_rng(
        protocol=protocol,
        instance_sha256=context.problem.instance_sha256,
        run_seed=context.run_seed,
        purpose=purpose,
        iteration=context.iteration,
        operator_pair=keyed_operator,
        repair_stage=context.repair_stage,
        block_id=block_id,
    )
    return generator, canonical_sha256(payload)


class _Work:
    def __init__(
        self,
        *,
        clock: Clock,
        deadline_ns: int,
        query_guard: G10HQueryGuard | None,
    ) -> None:
        self.clock = clock
        self.deadline_ns = deadline_ns
        self.query_guard = query_guard
        self.stopped_by_deadline = False
        self.stopped_by_query_budget = False
        self.queries: dict[QueryCategory, int] = {
            "screen_full": 0,
            "screen_candidate_merge": 0,
            "selected_reference_recheck": 0,
            "selected_m2_recheck": 0,
            "active_evaluate": 0,
            "commit_recheck": 0,
        }

    def checkpoint(self) -> bool:
        if self.stopped_by_deadline or self.stopped_by_query_budget:
            return False
        if self.clock() >= self.deadline_ns:
            self.stopped_by_deadline = True
            return False
        return True

    def call(
        self,
        category: QueryCategory,
        operation: Callable[[], _QueryResult],
    ) -> tuple[bool, _QueryResult | None]:
        if self.query_guard is None and not self.checkpoint():
            return False, None

        def issued() -> _QueryResult:
            self.queries[category] += 1
            return operation()

        if self.query_guard is None:
            result = issued()
            if self.clock() > self.deadline_ns:
                self.stopped_by_deadline = True
                return False, None
            return True, result
        try:
            return True, self.query_guard.call(category, issued)
        except QueryStop as stop:
            if stop.reason == "budget":
                self.stopped_by_query_budget = True
            else:
                self.stopped_by_deadline = True
            return False, None


class _Planner:
    def __init__(
        self,
        *,
        context: G10HStageContext,
        descriptor_view: G10HDescriptorView,
        parent: Assignment,
        deadline_ns: int,
        clock: Clock,
        query_guard: G10HQueryGuard | None,
    ) -> None:
        descriptor_view.assert_matches(context, parent)
        self.context = context
        self.view = descriptor_view
        self.parent = parent
        self.excluded = descriptor_view.exclusion_keys
        self.work = _Work(
            clock=clock, deadline_ns=deadline_ns, query_guard=query_guard
        )
        self.geometry_row_pairs = 0
        self.x_operations = 0
        self.row_pair_iterations = 0
        self.x_anchor_iterations = 0
        self.unique_geometry = 0
        self.c0_geometry = 0
        self.n_domain_size = 0
        self.n_rejected: list[Assignment] = []
        self.t_rng, self.t_rng_binding = _rng_binding(
            context=context,
            view=descriptor_view,
            purpose="g10h_targeted_uniform",
            protocol=G10H_T_RNG_PROTOCOL,
            block_id=parent.block_id,
        )
        self.n_rng, self.n_rng_binding = _rng_binding(
            context=context,
            view=descriptor_view,
            purpose="g10h_shared_lazy_first_success",
            protocol=G10H_N_RNG_PROTOCOL,
            block_id=parent.block_id,
        )

    def _geometry_candidates(self) -> tuple[list[Assignment], bool]:
        bounds = _anchor_bounds(self.context, self.parent)
        if bounds is None:
            return [], True
        x_low, x_high, y_low, y_high = bounds
        r = self.context.masks.r
        if not self.work.checkpoint():
            return [], False
        candidate_layers, _ = self.context.local_rows(
            self.parent.block_id, self.parent.orientation_index
        )
        if not self.work.checkpoint():
            return [], False
        anchors: set[tuple[int, int]] = set()
        x_checkpoint_ops = 0
        row_pair_checkpoint_ops = 0

        for resident in self.context.resident_rows:
            assignment = resident.assignment
            if assignment.bay_id != self.parent.bay_id or not _overlap(
                assignment, self.parent
            ):
                continue
            for candidate_layer in range(1, len(candidate_layers)):
                candidate_rows = candidate_layers[candidate_layer]
                if not candidate_rows:
                    continue
                for resident_layer in range(1, len(resident.layers)):
                    if candidate_layer == resident_layer:
                        continue
                    resident_rows = resident.layers[resident_layer]
                    if not resident_rows:
                        continue
                    if not self.work.checkpoint():
                        self.unique_geometry = len(anchors)
                        return [], False
                    for candidate_v, (candidate_origin, candidate_bits) in candidate_rows.items():
                        for resident_v, (_, resident_bits) in resident_rows.items():
                            self.row_pair_iterations += 1
                            row_pair_checkpoint_ops += 1
                            if row_pair_checkpoint_ops >= INNER_CHECKPOINT_OPERATIONS:
                                row_pair_checkpoint_ops = 0
                                if not self.work.checkpoint():
                                    self.unique_geometry = len(anchors)
                                    return [], False
                            dv = resident_v - candidate_v
                            if dv % r:
                                continue
                            y = dv // r
                            if not y_low <= y <= y_high:
                                continue
                            self.geometry_row_pairs += 1
                            for x in range(x_low, x_high + 1):
                                self.x_anchor_iterations += 1
                                x_checkpoint_ops += 1
                                if x_checkpoint_ops >= INNER_CHECKPOINT_OPERATIONS:
                                    x_checkpoint_ops = 0
                                    if not self.work.checkpoint():
                                        self.unique_geometry = len(anchors)
                                        return [], False
                                if (x, y) in anchors:
                                    continue
                                shift = candidate_origin + x * r
                                if shift < 0:
                                    raise AssertionError("C0 x bound produced a negative shift")
                                self.x_operations += 1
                                if (candidate_bits << shift) & resident_bits:
                                    anchors.add((x, y))
        if not self.work.checkpoint():
            self.unique_geometry = len(anchors)
            return [], False
        self.unique_geometry = len(anchors)
        candidates = [
            replace(self.parent, x=x, y=y)
            for x, y in sorted(anchors)
            if replace(self.parent, x=x, y=y).canonical_tuple()
            not in self.excluded
        ]
        # Bounds are exact for Full C0.  The canonical call is kept as an
        # independent guard against any future mask/range disagreement.
        candidates = [
            item for item in candidates if self.context.masks.fits_bay("full", item)
        ]
        self.c0_geometry = len(candidates)
        return candidates, True

    def _screen_targeted(
        self, candidates: list[Assignment]
    ) -> tuple[list[tuple[Assignment, CrossLayerWitness]], bool]:
        targeted: list[tuple[Assignment, CrossLayerWitness]] = []
        for candidate in candidates:
            completed, full = self.work.call(
                "screen_full", lambda: self.context.delta.evaluate("full", candidate)
            )
            if not completed:
                return targeted, False
            if full is None:  # pragma: no cover
                raise AssertionError("Full screen returned no result")
            if not full.accepted:
                continue

            def merge_and_witness():
                merge = self.context.delta.evaluate("merge", candidate)
                witness = (
                    self.context.delta.cross_layer_witness(candidate)
                    if not merge.accepted and merge.reject_code == "C1_OVERLAP"
                    else None
                )
                return merge, witness

            completed, payload = self.work.call(
                "screen_candidate_merge", merge_and_witness
            )
            if not completed:
                return targeted, False
            if payload is None:  # pragma: no cover
                raise AssertionError("Merge screen returned no result")
            merge, witness = payload
            if merge.accepted or merge.reject_code != "C1_OVERLAP":
                continue
            if witness is None:
                raise AssertionError("Merge-only C1 rejection lacks a witness")
            targeted.append((candidate, witness))
        targeted.sort(key=lambda item: item[0].canonical_tuple())
        return targeted, True

    def _c0_domain(self) -> tuple[list[Assignment], str, bool]:
        bounds = _anchor_bounds(self.context, self.parent)
        if bounds is None:
            return [], canonical_sha256([]), True
        x_low, x_high, y_low, y_high = bounds
        domain: list[Assignment] = []
        inspected = 0
        for x in range(x_low, x_high + 1):
            for y in range(y_low, y_high + 1):
                item = replace(self.parent, x=x, y=y)
                if item.canonical_tuple() not in self.excluded:
                    domain.append(item)
                inspected += 1
                if inspected % INNER_CHECKPOINT_OPERATIONS == 0:
                    if not self.work.checkpoint():
                        return [], canonical_sha256([]), False
        domain.sort(key=Assignment.canonical_tuple)
        if not self.work.checkpoint():
            return [], canonical_sha256([]), False
        digest = sha256()
        for index, item in enumerate(domain, 1):
            record = json.dumps(
                list(item.canonical_tuple()), separators=(",", ":")
            ).encode("ascii")
            digest.update(len(record).to_bytes(8, "big"))
            digest.update(record)
            if index % INNER_CHECKPOINT_OPERATIONS == 0:
                if not self.work.checkpoint():
                    return [], canonical_sha256([]), False
        if not self.work.checkpoint():
            return [], canonical_sha256([]), False
        return domain, digest.hexdigest(), True

    def _empty_n_transcript(
        self, status: str, *, domain_size: int = 0, domain_sha256: str | None = None
    ) -> G10HNTranscript:
        return G10HNTranscript(
            domain_sha256=(
                canonical_sha256([]) if domain_sha256 is None else domain_sha256
            ),
            domain_size=domain_size,
            exclusion_sha256=self.view.exclusion_sha256,
            rng_binding_sha256=self.n_rng_binding,
            status=status,  # type: ignore[arg-type]
            draws=0,
            accepted_raw_words=0,
            rejected_raw_words=0,
            rejected_prefix_count=0,
            rejected_prefix_sha256=canonical_sha256([]),
            selected_step=None,
            selected_assignment=None,
        )

    def _select_shared(
        self, domain: list[Assignment], domain_hash: str
    ) -> tuple[Assignment | None, G10HNTranscript, bool]:
        self.n_domain_size = len(domain)
        bounded = PCG64Bounded(self.n_rng)
        sampler = LazyFisherYates(domain, bounded.draw)
        selected: Assignment | None = None
        complete = True
        while not sampler.exhausted:
            if not self.work.checkpoint():
                complete = False
                break
            candidate = sampler.draw()
            if not self.work.checkpoint():
                complete = False
                break
            completed, full = self.work.call(
                "screen_full", lambda: self.context.delta.evaluate("full", candidate)
            )
            if not completed:
                complete = False
                break
            if full is None:  # pragma: no cover
                raise AssertionError("N Full screen returned no result")
            if full.accepted:
                completed, merge = self.work.call(
                    "screen_candidate_merge",
                    lambda: self.context.delta.evaluate("merge", candidate),
                )
                if not completed:
                    complete = False
                    break
                if merge is None:  # pragma: no cover
                    raise AssertionError("N Merge screen returned no result")
                if merge.accepted:
                    selected = candidate
                    break
            self.n_rejected.append(candidate)

        status = (
            "incomplete"
            if not complete
            else "selected"
            if selected is not None
            else "exhausted_empty"
        )
        counts = bounded.counts
        transcript = G10HNTranscript(
            domain_sha256=domain_hash,
            domain_size=len(domain),
            exclusion_sha256=self.view.exclusion_sha256,
            rng_binding_sha256=self.n_rng_binding,
            status=status,  # type: ignore[arg-type]
            draws=sampler.step,
            accepted_raw_words=counts.accepted,
            rejected_raw_words=counts.rejected,
            rejected_prefix_count=len(self.n_rejected),
            rejected_prefix_sha256=canonical_sha256(
                [list(item.canonical_tuple()) for item in self.n_rejected]
            ),
            selected_step=sampler.step if selected is not None else None,
            selected_assignment=selected,
        )
        return selected, transcript, complete

    def _recheck(self, candidate: Assignment) -> bool:
        self.context.assert_hot_intact()
        completed, reference = self.work.call(
            "selected_reference_recheck",
            lambda: self.context.reference.evaluate_selected(to_proposal(candidate)),
        )
        if not completed:
            return False
        if reference is None or not reference.accepted:
            code = None if reference is None else reference.reject_code
            raise AssertionError(f"selected arm failed Full Reference: {code}")
        before = self.context.m2.state

        def m2_operation():
            result = self.context.m2.evaluate(
                self.context.logical_state, to_proposal(candidate)
            )
            if self.context.m2.state != before:
                raise AssertionError("M2 selected-arm recheck mutated state")
            return result

        completed, m2 = self.work.call("selected_m2_recheck", m2_operation)
        if not completed:
            return False
        if m2 is None or not m2.accepted:
            code = None if m2 is None else m2.reject_code
            raise AssertionError(f"selected arm failed Full M2: {code}")
        self.context.assert_hot_intact()
        return True

    def _stats(self, targeted_count: int) -> G10HPlanStats:
        return G10HPlanStats(
            row_pair_iterations=self.row_pair_iterations,
            x_anchor_iterations=self.x_anchor_iterations,
            geometry_row_pairs=self.geometry_row_pairs,
            x_anchor_bit_operations=self.x_operations,
            unique_geometry_anchors=self.unique_geometry,
            c0_geometry_anchors=self.c0_geometry,
            targeted_anchor_count=targeted_count,
            n_domain_size=self.n_domain_size,
            n_rejected_prefix_count=len(self.n_rejected),
            screen_full_queries=self.work.queries["screen_full"],
            screen_candidate_merge_queries=self.work.queries[
                "screen_candidate_merge"
            ],
            selected_reference_recheck_queries=self.work.queries[
                "selected_reference_recheck"
            ],
            selected_m2_recheck_queries=self.work.queries[
                "selected_m2_recheck"
            ],
            stopped_by_deadline=self.work.stopped_by_deadline,
            stopped_by_query_budget=self.work.stopped_by_query_budget,
        )

    def run(self) -> G10HPlan:
        geometry, geometry_complete = self._geometry_candidates()
        targeted: list[tuple[Assignment, CrossLayerWitness]] = []
        targeted_complete = False
        if geometry_complete:
            targeted, targeted_complete = self._screen_targeted(geometry)
            if targeted_complete and not self.work.checkpoint():
                targeted_complete = False

        selected_rank: int | None = None
        shared: Assignment | None = None
        n_complete = False
        t_selection = G10HTSelection(self.t_rng_binding, None, 0, 0)
        if targeted_complete and targeted:
            bounded_t = PCG64Bounded(self.t_rng)
            selected_rank = bounded_t.draw(len(targeted))
            t_selection = G10HTSelection(
                self.t_rng_binding,
                selected_rank,
                bounded_t.counts.accepted,
                bounded_t.counts.rejected,
            )
            domain, domain_hash, domain_complete = self._c0_domain()
            if domain_complete:
                shared, transcript, n_complete = self._select_shared(
                    domain, domain_hash
                )
            else:
                transcript = self._empty_n_transcript("incomplete")
        elif targeted_complete:
            domain, domain_hash, domain_complete = self._c0_domain()
            if domain_complete:
                self.n_domain_size = len(domain)
                transcript = self._empty_n_transcript(
                    "not_needed_t_empty",
                    domain_size=len(domain),
                    domain_sha256=domain_hash,
                )
                n_complete = True
            else:
                transcript = self._empty_n_transcript("incomplete")
        else:
            transcript = self._empty_n_transcript("incomplete")

        pair: G10HPair | None = None
        complete = geometry_complete and targeted_complete and n_complete
        if complete and selected_rank is not None and shared is not None:
            selected, witness = targeted[selected_rank]
            if not self._recheck(selected) or not self._recheck(shared):
                complete = False
            else:
                if not self.work.checkpoint():
                    complete = False
                else:
                    rebuilt = self.context.delta.cross_layer_witness(selected)
                    if rebuilt is None:
                        raise AssertionError("selected T lost its canonical witness")
                    rebuilt_bytes = json.dumps(
                        rebuilt.canonical_record(), separators=(",", ":")
                    ).encode("ascii")
                    stored_bytes = json.dumps(
                        witness.canonical_record(), separators=(",", ":")
                    ).encode("ascii")
                    if rebuilt_bytes != stored_bytes:
                        raise AssertionError("selected T witness bytes changed")
                    verify_cross_layer_witness(
                        mask_factory=self.context.masks,
                        state=self.context.incumbent,
                        candidate=selected,
                        witness=rebuilt,
                        recheck_predicates=True,
                    )
                    if not self.work.checkpoint():
                        complete = False
                    else:
                        pair = G10HPair(selected, shared, rebuilt)
        if not complete:
            pair = None
        self.context.assert_hot_intact()
        if not self.work.checkpoint():
            complete = False
            pair = None
        plan = G10HPlan.build(
            context_sha256=self.context.canonical_sha256,
            descriptor_view_sha256=self.view.canonical_sha256,
            parent_descriptor=_descriptor(self.parent),
            targeted=targeted,
            targeted_complete=targeted_complete,
            t_selection=(
                t_selection
                if targeted_complete
                else G10HTSelection(self.t_rng_binding, None, 0, 0)
            ),
            pair=pair,
            n_transcript=transcript,
            complete=complete,
            stats=self._stats(len(targeted)),
        )
        if self.work.clock() > self.work.deadline_ns and plan.complete:
            self.work.stopped_by_deadline = True
            plan = G10HPlan.build(
                context_sha256=self.context.canonical_sha256,
                descriptor_view_sha256=self.view.canonical_sha256,
                parent_descriptor=_descriptor(self.parent),
                targeted=targeted,
                targeted_complete=targeted_complete,
                t_selection=t_selection,
                pair=None,
                n_transcript=transcript,
                complete=False,
                stats=self._stats(len(targeted)),
            )
        return plan


def build_row_bitset_pair_plan(
    *,
    context: G10HStageContext,
    descriptor_view: G10HDescriptorView,
    parent: Assignment,
    deadline_ns: int,
    clock: Clock,
    query_guard: G10HQueryGuard | None = None,
) -> G10HPlan:
    """Build one exact T set and paired N without constructing evaluators."""

    return _Planner(
        context=context,
        descriptor_view=descriptor_view,
        parent=parent,
        deadline_ns=deadline_ns,
        clock=clock,
        query_guard=query_guard,
    ).run()


__all__ = [
    "G10H_N_RNG_PROTOCOL",
    "G10H_T_RNG_PROTOCOL",
    "INNER_CHECKPOINT_OPERATIONS",
    "build_row_bitset_pair_plan",
]




