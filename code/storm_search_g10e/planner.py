"""Screened T/N paired planner for the additive G10E search revision."""

from __future__ import annotations

from dataclasses import replace
import json
import math
from typing import Callable, Sequence, TypeVar

import numpy as np

from storm_core.masks import MaskFactory
from storm_core.accelerated import AcceleratedEvaluator
from storm_core.reference import ReferenceEvaluator
from storm_search.g7_adapter import to_logical_state, to_proposal
from storm_search.model import Assignment, Candidate, Clock, SearchProblem
from storm_search.rng import separated_rng

from .audit import G10EQueryGuard, QueryCategory, QueryStop
from .model import (
    CrossLayerWitness,
    DescriptorScreenRecord,
    ScreenedPairPlan,
    ScreenedPairSlot,
    ScreenedPlanStats,
)
from .screening import CandidateDeltaPredicate, verify_cross_layer_witness


G10E_RNG_PROTOCOL = "STORM-G10E-SCREENED-PAIRED-v1"
_QueryResult = TypeVar("_QueryResult")


def _search_context_bytes(problem: SearchProblem) -> bytes:
    return json.dumps(
        {
            "bays": problem.bays,
            "blocks": problem.blocks,
            "weights": dict(problem.weights),
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def _mask_search_context_bytes(mask_factory: MaskFactory) -> bytes:
    payload = json.loads(mask_factory.problem_canonical_bytes.decode("ascii"))
    return json.dumps(
        {
            "bays": payload["bays"],
            "blocks": payload["blocks"],
            "weights": payload.get("weights", {}),
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def validate_g10e_context(
    *, problem: SearchProblem, mask_factory: MaskFactory
) -> None:
    if _search_context_bytes(problem) != _mask_search_context_bytes(mask_factory):
        raise ValueError("SearchProblem and MaskFactory canonical data disagree")


def _anchor_bounds(
    masks: MaskFactory, assignment: Assignment
) -> tuple[int, int, int, int] | None:
    local = masks.local(assignment.block_id, assignment.orientation_index).full
    cells = [cell for band in local for cell in band]
    if not cells:
        return None
    min_u = min(u for u, _ in cells)
    max_u = max(u for u, _ in cells)
    min_v = min(v for _, v in cells)
    max_v = max(v for _, v in cells)
    bay = masks.problem["bays"][assignment.bay_id]
    width = int(bay["width"]) * masks.r
    height = int(bay["height"]) * masks.r
    x_low = math.ceil(-min_u / masks.r)
    x_high = math.floor((width - 1 - max_u) / masks.r)
    y_low = math.ceil(-min_v / masks.r)
    y_high = math.floor((height - 1 - max_v) / masks.r)
    if x_low > x_high or y_low > y_high:
        return None
    return x_low, x_high, y_low, y_high


def _rng(
    *,
    problem: SearchProblem,
    run_seed: int,
    purpose: str,
    iteration: int,
    operator_pair: str,
    repair_stage: int,
    block_id: int,
) -> np.random.Generator:
    return separated_rng(
        protocol=G10E_RNG_PROTOCOL,
        instance_sha256=problem.instance_sha256,
        run_seed=run_seed,
        purpose=purpose,
        iteration=iteration,
        operator_pair=operator_pair,
        repair_stage=repair_stage,
        block_id=block_id,
    )


class _Planner:
    def __init__(
        self,
        *,
        problem: SearchProblem,
        incumbent: Sequence[Assignment],
        core_candidates: Sequence[Candidate],
        mask_factory: MaskFactory,
        run_seed: int,
        iteration: int,
        operator_pair: str,
        repair_stage: int,
        block_id: int,
        requested_slots: int,
        deadline_ns: int,
        clock: Clock,
        query_guard: G10EQueryGuard | None,
    ) -> None:
        validate_g10e_context(problem=problem, mask_factory=mask_factory)
        self.problem = problem
        self.incumbent = tuple(sorted(incumbent, key=lambda item: item.block_id))
        self.core = tuple(core_candidates)
        grouped: dict[tuple[int, int, int, int, int], tuple[int, Assignment]] = {}
        for core_index, item in enumerate(self.core):
            assignment = item.assignment
            descriptor = (
                assignment.block_id,
                assignment.bay_id,
                assignment.orientation_index,
                assignment.entry,
                assignment.exit,
            )
            grouped.setdefault(descriptor, (core_index, assignment))
        self.parents = tuple(grouped[key] for key in sorted(grouped))
        self.masks = mask_factory
        self.run_seed = run_seed
        self.iteration = iteration
        self.operator_pair = operator_pair
        self.repair_stage = repair_stage
        self.block_id = block_id
        self.requested_slots = requested_slots
        self.deadline_ns = deadline_ns
        self.clock = clock
        self.query_guard = query_guard
        self.anchors_considered = 0
        self.full_accepted = 0
        self.targeted_count = 0
        self.shared_count = 0
        self.screened_parents = 0
        self.paired_parents = 0
        self.deadline_crossed = False
        self.query_budget_exhausted = False
        self.screen_full_queries = 0
        self.screen_merge_queries = 0
        self.reference_recheck_queries = 0
        self.m2_recheck_queries = 0
        self.prefix_keys = {
            item.assignment.canonical_tuple() for item in self.core
        }
        self.used_keys: set[tuple[int, ...]] = set()
        self.delta = CandidateDeltaPredicate(
            mask_factory=self.masks, state=self.incumbent
        )
        raw_problem = json.loads(self.masks.problem_canonical_bytes.decode("ascii"))
        self.reference = ReferenceEvaluator(
            raw_problem, "full", mask_factory=self.masks
        )
        self.logical_state = to_logical_state(self.incumbent)
        # This is a precondition audit, not an outcome-dependent screen.
        self.reference.validate_base(self.logical_state)
        self.m2 = AcceleratedEvaluator(
            raw_problem,
            "full",
            initial_state=self.logical_state,
            mask_factory=self.masks,
        )
        self.parent_rng = _rng(
            problem=problem,
            run_seed=run_seed,
            purpose="g10e_parent_order",
            iteration=iteration,
            operator_pair=operator_pair,
            repair_stage=repair_stage,
            block_id=block_id,
        )
        self.tie_rng = _rng(
            problem=problem,
            run_seed=run_seed,
            purpose="g10e_pair_ties",
            iteration=iteration,
            operator_pair=operator_pair,
            repair_stage=repair_stage,
            block_id=block_id,
        )

    def _within_deadline(self) -> bool:
        if self.clock() >= self.deadline_ns:
            self.deadline_crossed = True
            return False
        return True

    def _count_issued_query(self, category: QueryCategory) -> None:
        """Count a request only after the canonical guard has admitted it."""

        if category == "screen_full":
            self.screen_full_queries += 1
        elif category == "screen_candidate_merge":
            self.screen_merge_queries += 1
        elif category == "selected_reference_recheck":
            self.reference_recheck_queries += 1
        elif category == "selected_m2_recheck":
            self.m2_recheck_queries += 1
        else:  # pragma: no cover - the planner owns exactly four categories.
            raise AssertionError(f"planner cannot issue query category {category!r}")

    def _call_query(
        self,
        category: QueryCategory,
        operation: Callable[[], _QueryResult],
    ) -> tuple[bool, _QueryResult | None]:
        """Issue one request under the canonical stop-before-request guard.

        The wrapper increments local statistics only if the operation is
        actually issued.  A refused request consumes no work; an operation
        that overruns the hard deadline remains executed in both ledgers.
        """

        if self.query_guard is None and not self._within_deadline():
            return False, None

        def issued() -> _QueryResult:
            self._count_issued_query(category)
            return operation()

        if self.query_guard is None:
            result = issued()
            if self.clock() > self.deadline_ns:
                self.deadline_crossed = True
                return False, None
            return True, result

        try:
            return True, self.query_guard.call(category, issued)
        except QueryStop as stop:
            if stop.reason == "budget":
                self.query_budget_exhausted = True
            else:
                self.deadline_crossed = True
            return False, None

    def _choice_rng(self, purpose: str, parent_index: int) -> np.random.Generator:
        return _rng(
            problem=self.problem,
            run_seed=self.run_seed,
            purpose=f"{purpose}:{parent_index}",
            iteration=self.iteration,
            operator_pair=self.operator_pair,
            repair_stage=self.repair_stage,
            block_id=self.block_id,
        )

    def _screen_parent(
        self, parent_index: int, parent: Assignment
    ) -> tuple[
        list[tuple[Assignment, CrossLayerWitness]],
        list[Assignment],
        DescriptorScreenRecord,
    ]:
        descriptor = (
            parent.block_id,
            parent.bay_id,
            parent.orientation_index,
            parent.entry,
            parent.exit,
        )
        bounds = _anchor_bounds(self.masks, parent)
        if bounds is None:
            self.screened_parents += 1
            return [], [], DescriptorScreenRecord.build(
                descriptor=descriptor,
                parent_core_index=parent_index,
                c0_domain_size=0,
                excluded_core_count=0,
                excluded_used_count=0,
                anchors_considered=0,
                full_pass_count=0,
                targeted=(),
                shared=(),
                complete=True,
            )
        x_low, x_high, y_low, y_high = bounds
        domain_size = (x_high - x_low + 1) * (y_high - y_low + 1)
        targeted: list[tuple[Assignment, CrossLayerWitness]] = []
        shared: list[Assignment] = []
        excluded_core = 0
        excluded_used = 0
        considered = 0
        full_pass = 0

        def record(complete: bool) -> DescriptorScreenRecord:
            return DescriptorScreenRecord.build(
                descriptor=descriptor,
                parent_core_index=parent_index,
                c0_domain_size=domain_size,
                excluded_core_count=excluded_core,
                excluded_used_count=excluded_used,
                anchors_considered=considered,
                full_pass_count=full_pass,
                targeted=tuple(item[0] for item in targeted),
                shared=shared,
                complete=complete,
            )

        for x in range(x_low, x_high + 1):
            for y in range(y_low, y_high + 1):
                candidate = replace(parent, x=x, y=y)
                key = candidate.canonical_tuple()
                if key in self.prefix_keys:
                    excluded_core += 1
                    continue
                if key in self.used_keys:
                    excluded_used += 1
                    continue

                def evaluate_full():
                    nonlocal considered
                    self.anchors_considered += 1
                    considered += 1
                    return self.delta.evaluate("full", candidate)

                completed, full = self._call_query(
                    "screen_full", evaluate_full
                )
                if not completed:
                    return targeted, shared, record(False)
                if full is None:  # pragma: no cover - operation never returns None.
                    raise AssertionError("Full screen returned no result")
                if not full.accepted:
                    continue
                self.full_accepted += 1
                full_pass += 1
                def evaluate_merge():
                    result = self.delta.evaluate("merge", candidate)
                    witness = (
                        self.delta.cross_layer_witness(candidate)
                        if not result.accepted
                        and result.reject_code == "C1_OVERLAP"
                        else None
                    )
                    return result, witness

                completed, merge_payload = self._call_query(
                    "screen_candidate_merge",
                    evaluate_merge,
                )
                if not completed:
                    return targeted, shared, record(False)
                if merge_payload is None:  # pragma: no cover - never returns None.
                    raise AssertionError("Merge screen returned no result")
                merge, witness = merge_payload
                if merge.accepted:
                    shared.append(candidate)
                    self.shared_count += 1
                    continue
                if merge.reject_code != "C1_OVERLAP":
                    continue
                if witness is None:
                    raise AssertionError(
                        "Full accepted but Merge C1 rejected without a cross-layer witness"
                    )
                targeted.append((candidate, witness))
                self.targeted_count += 1
        self.screened_parents += 1
        return targeted, shared, record(True)

    def _reference_recheck(self, candidate: Assignment) -> bool:
        completed, result = self._call_query(
            "selected_reference_recheck",
            lambda: self.reference.evaluate(
                self.logical_state, to_proposal(candidate)
            ),
        )
        if not completed:
            return False
        if result is None:  # pragma: no cover - operation never returns None.
            raise AssertionError("Reference recheck returned no result")
        if not result.accepted:
            raise AssertionError(
                "candidate-delta Full accept disagrees with canonical Reference: "
                f"{result.reject_code}"
            )
        return True

    def _m2_recheck(self, candidate: Assignment) -> bool:
        before = self.m2.state

        def evaluate_m2():
            result = self.m2.evaluate(
                self.logical_state, to_proposal(candidate)
            )
            if self.m2.state != before or self.m2.state != self.logical_state:
                raise AssertionError("M2 selected-anchor recheck mutated logical state")
            return result

        completed, result = self._call_query(
            "selected_m2_recheck",
            evaluate_m2,
        )
        if not completed:
            return False
        if result is None:  # pragma: no cover - operation never returns None.
            raise AssertionError("M2 recheck returned no result")
        if not result.accepted:
            raise AssertionError(
                "candidate-delta Full accept disagrees with M2: "
                f"{result.reject_code}"
            )
        return True

    def run(self) -> ScreenedPairPlan:
        slots: list[ScreenedPairSlot] = []
        descriptor_records: list[DescriptorScreenRecord] = []
        if self.parents:
            order = self.parent_rng.permutation(len(self.parents))
        else:
            order = np.asarray([], dtype=np.int64)
        for raw_index in order:
            if len(slots) >= self.requested_slots or not self._within_deadline():
                break
            descriptor_index = int(raw_index)
            parent_index, parent = self.parents[descriptor_index]
            targeted, shared, screen_record = self._screen_parent(
                parent_index, parent
            )
            if not screen_record.complete:
                descriptor_records.append(screen_record)
                break
            if not targeted or not shared:
                descriptor_records.append(screen_record)
                continue
            self.paired_parents += 1
            targeted.sort(key=lambda item: item[0].canonical_tuple())
            shared.sort(key=Assignment.canonical_tuple)
            target_rng = self._choice_rng("g10e_target_anchor", parent_index)
            shared_rng = self._choice_rng("g10e_shared_anchor", parent_index)
            target_index = int(target_rng.integers(0, len(targeted)))
            shared_index = int(shared_rng.integers(0, len(shared)))
            targeted_assignment, witness = targeted[target_index]
            shared_assignment = shared[shared_index]
            # Independent canonical Reference recheck protects the optimized
            # candidate-delta screen from silently changing Full semantics.
            if not self._reference_recheck(targeted_assignment):
                descriptor_records.append(screen_record)
                break
            if not self._m2_recheck(targeted_assignment):
                descriptor_records.append(screen_record)
                break
            if not self._reference_recheck(shared_assignment):
                descriptor_records.append(screen_record)
                break
            if not self._m2_recheck(shared_assignment):
                descriptor_records.append(screen_record)
                break
            verify_cross_layer_witness(
                mask_factory=self.masks,
                state=self.incumbent,
                candidate=targeted_assignment,
                witness=witness,
                recheck_predicates=False,
            )
            selected_record = DescriptorScreenRecord.build(
                descriptor=screen_record.descriptor,
                parent_core_index=screen_record.parent_core_index,
                c0_domain_size=screen_record.c0_domain_size,
                excluded_core_count=screen_record.excluded_core_count,
                excluded_used_count=screen_record.excluded_used_count,
                anchors_considered=screen_record.anchors_considered,
                full_pass_count=screen_record.full_pass_count,
                targeted=tuple(item[0] for item in targeted),
                shared=shared,
                complete=True,
                selected_targeted_rank=target_index,
                selected_shared_rank=shared_index,
            )
            descriptor_records.append(selected_record)
            slot = ScreenedPairSlot(
                len(slots),
                parent_index,
                parent,
                targeted_assignment,
                shared_assignment,
                witness,
            )
            slots.append(slot)
            self.used_keys.add(targeted_assignment.canonical_tuple())
            self.used_keys.add(shared_assignment.canonical_tuple())

        if slots:
            permutation = self.tie_rng.permutation(len(slots))
            priorities = {
                int(slot_index): priority
                for priority, slot_index in enumerate(permutation)
            }
            slots = [
                slot.with_priority(priorities[slot.slot_id]) for slot in slots
            ]
        if not self.query_budget_exhausted and self.clock() > self.deadline_ns:
            self.deadline_crossed = True
        complete = not self.deadline_crossed and not self.query_budget_exhausted
        stats = ScreenedPlanStats(
            requested_slots=self.requested_slots,
            materialized_slots=len(slots),
            core_parent_count=len(self.core),
            unique_descriptor_count=len(self.parents),
            screened_parent_count=self.screened_parents,
            paired_parent_count=self.paired_parents,
            anchors_considered=self.anchors_considered,
            full_accepted_anchors=self.full_accepted,
            targeted_anchor_count=self.targeted_count,
            shared_anchor_count=self.shared_count,
            screen_full_queries=self.screen_full_queries,
            screen_candidate_merge_queries=self.screen_merge_queries,
            selected_reference_recheck_queries=self.reference_recheck_queries,
            selected_m2_recheck_queries=self.m2_recheck_queries,
            stopped_by_deadline=self.deadline_crossed,
            stopped_by_query_budget=self.query_budget_exhausted,
        )
        return ScreenedPairPlan.build(
            block_id=self.block_id,
            slots=slots,
            descriptor_records=descriptor_records,
            complete=complete,
            stats=stats,
        )


def build_screened_pair_plan(
    *,
    problem: SearchProblem,
    incumbent: Sequence[Assignment],
    core_candidates: Sequence[Candidate],
    mask_factory: MaskFactory,
    run_seed: int,
    iteration: int,
    operator_pair: str,
    repair_stage: int,
    block_id: int,
    requested_slots: int,
    deadline_ns: int,
    clock: Clock,
    query_guard: G10EQueryGuard | None = None,
) -> ScreenedPairPlan:
    """Build both T and N pools before either policy selects an arm."""

    plan = _Planner(
        problem=problem,
        incumbent=incumbent,
        core_candidates=core_candidates,
        mask_factory=mask_factory,
        run_seed=run_seed,
        iteration=iteration,
        operator_pair=operator_pair,
        repair_stage=repair_stage,
        block_id=block_id,
        requested_slots=requested_slots,
        deadline_ns=deadline_ns,
        clock=clock,
        query_guard=query_guard,
    ).run()
    # Include hashing/materialization in the same wall-clock budget.
    if plan.complete and clock() > deadline_ns:
        return ScreenedPairPlan.build(
            block_id=plan.block_id,
            slots=plan.slots,
            descriptor_records=plan.descriptor_records,
            complete=False,
            stats=replace(plan.stats, stopped_by_deadline=True),
        )
    return plan


__all__ = [
    "G10E_RNG_PROTOCOL",
    "build_screened_pair_plan",
    "validate_g10e_context",
]
