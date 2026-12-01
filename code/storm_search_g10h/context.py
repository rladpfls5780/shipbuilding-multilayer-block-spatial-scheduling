"""Fail-closed, base-bound planning context for G10H."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from types import MappingProxyType
from typing import Mapping, Sequence

from storm_core.accelerated import AcceleratedEvaluator
from storm_core.masks import MaskFactory
from storm_search.g7_adapter import to_logical_state
from storm_search.model import Assignment, SearchProblem
from storm_search_g10e.screening import CandidateDeltaPredicate

from .model import canonical_sha256
from .reference import ValidatedResidentReference


G10H_CONTEXT_PROTOCOL = "STORM-G10H-STAGE-CONTEXT-v1"
G10H_PLANNER_IDENTITY = "g10h_exact_row_bitset_v1"
G10H_PREDICATE_IDENTITY = "g10e_candidate_delta_v1"
G10H_CHECKER_IDENTITY = "validated_resident_reference_plus_m2_v1"


def _semantic_problem_bytes(problem: SearchProblem) -> bytes:
    return json.dumps(
        {
            "bays": list(problem.bays),
            "blocks": list(problem.blocks),
            "weights": dict(problem.weights),
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def _descriptor(assignment: Assignment) -> tuple[int, int, int, int, int]:
    return (
        assignment.block_id,
        assignment.bay_id,
        assignment.orientation_index,
        assignment.entry,
        assignment.exit,
    )


def _rows_from_cells(
    cells: Sequence[tuple[int, int]] | frozenset[tuple[int, int]],
    *,
    global_u: bool,
) -> Mapping[int, tuple[int, int]]:
    by_row: dict[int, list[int]] = {}
    for u, v in cells:
        if global_u and u < 0:
            raise ValueError("a resident row contains a negative global column")
        by_row.setdefault(v, []).append(u)
    rows: dict[int, tuple[int, int]] = {}
    for v, values in by_row.items():
        origin = 0 if global_u else min(values)
        bits = 0
        for u in values:
            bits |= 1 << (u - origin)
        rows[v] = (origin, bits)
    return MappingProxyType(dict(sorted(rows.items())))


@dataclass(frozen=True, slots=True)
class ResidentRowIndex:
    assignment: Assignment
    layers: tuple[Mapping[int, tuple[int, int]], ...]

    def canonical_record(self) -> list[object]:
        return [
            list(self.assignment.canonical_tuple()),
            [
                [[row, origin, bits] for row, (origin, bits) in layer.items()]
                for layer in self.layers
            ],
        ]


@dataclass(frozen=True, slots=True)
class G10HDescriptorView:
    context_sha256: str
    parent_descriptor: tuple[int, int, int, int, int]
    core_sha256: str
    exclusions: tuple[Assignment, ...]
    earlier_slot_chain: tuple[str, ...]
    source_identity: str
    canonical_sha256: str

    @classmethod
    def build(
        cls,
        *,
        context: "G10HStageContext",
        parent: Assignment,
        core_sha256: str,
        excluded_assignments: Sequence[Assignment],
        source_identity: str,
        earlier_slot_chain: Sequence[str] = (),
    ) -> "G10HDescriptorView":
        context.assert_hot_intact()
        if len(core_sha256) != 64:
            raise ValueError("core_sha256 must be a SHA-256 digest")
        if not source_identity:
            raise ValueError("descriptor source identity cannot be empty")
        chain = tuple(earlier_slot_chain)
        if any(len(digest) != 64 for digest in chain):
            raise ValueError("earlier-slot records must be SHA-256 digests")
        exclusions = tuple(
            sorted(set(excluded_assignments), key=Assignment.canonical_tuple)
        )
        if any(item.block_id != parent.block_id for item in exclusions):
            raise ValueError("G10H exclusions must belong to the repaired block")
        parent_descriptor = _descriptor(parent)
        payload = {
            "context_sha256": context.canonical_sha256,
            "parent_descriptor": list(parent_descriptor),
            "core_sha256": core_sha256,
            "exclusions": [list(item.canonical_tuple()) for item in exclusions],
            "earlier_slot_chain": list(chain),
            "source_identity": source_identity,
        }
        digest = canonical_sha256(payload)
        return cls(
            context.canonical_sha256,
            parent_descriptor,
            core_sha256,
            exclusions,
            chain,
            source_identity,
            digest,
        )

    @property
    def exclusion_keys(self) -> frozenset[tuple[int, ...]]:
        return frozenset(item.canonical_tuple() for item in self.exclusions)

    @property
    def exclusion_sha256(self) -> str:
        return canonical_sha256(
            [list(item.canonical_tuple()) for item in self.exclusions]
        )

    def assert_matches(
        self, context: "G10HStageContext", parent: Assignment
    ) -> None:
        context.assert_hot_intact()
        if self.context_sha256 != context.canonical_sha256:
            raise ValueError("descriptor view belongs to a different G10H context")
        if self.parent_descriptor != _descriptor(parent):
            raise ValueError("descriptor view and parent assignment disagree")
        rebuilt = type(self).build(
            context=context,
            parent=parent,
            core_sha256=self.core_sha256,
            excluded_assignments=self.exclusions,
            source_identity=self.source_identity,
            earlier_slot_chain=self.earlier_slot_chain,
        )
        if rebuilt.canonical_sha256 != self.canonical_sha256:
            raise ValueError("descriptor view binding changed")


class G10HStageContext:
    """Immutable view over borrowed, long-lived Full evaluator sidecars."""

    __slots__ = (
        "problem",
        "incumbent",
        "masks",
        "reference",
        "m2",
        "delta",
        "run_seed",
        "iteration",
        "operator_pair",
        "repair_stage",
        "source_identity",
        "logical_state",
        "resident_state_sha256",
        "resident_rows",
        "resident_rows_sha256",
        "canonical_sha256",
        "_semantic_problem_sha256",
        "_mask_problem_sha256",
        "_reference_context_sha256",
        "_reference_state_token",
        "_m2_context_sha256",
        "_reference_object_id",
        "_m2_object_id",
        "_resident_rows_object_id",
        "_local_rows",
        "_local_row_ids",
        "_local_rows_object_id",
    )

    def __init__(
        self,
        *,
        problem: SearchProblem,
        incumbent: Sequence[Assignment],
        mask_factory: MaskFactory,
        reference: ValidatedResidentReference,
        m2: AcceleratedEvaluator,
        run_seed: int,
        iteration: int,
        operator_pair: str,
        repair_stage: int,
        source_identity: str,
    ) -> None:
        if type(run_seed) is not int or type(iteration) is not int or iteration < 0:
            raise ValueError("run seed and nonnegative iteration must be integers")
        if type(repair_stage) is not int or repair_stage < 0:
            raise ValueError("repair_stage must be a nonnegative integer")
        if not operator_pair or not source_identity:
            raise ValueError("operator pair and source identity cannot be empty")
        semantic = _semantic_problem_bytes(problem)
        if semantic != _semantic_mask_problem_bytes(mask_factory):
            raise ValueError("SearchProblem and MaskFactory disagree")
        if reference.representation != "full" or m2.representation != "full":
            raise ValueError("G10H sidecars must use the Full representation")
        if reference.masks is not mask_factory or m2.masks is not mask_factory:
            raise ValueError("G10H sidecars must borrow the exact mask catalog")
        if (
            reference.problem_sha256 != m2.problem_sha256
            or reference.mask_catalog_sha256 != m2.mask_catalog_sha256
        ):
            raise ValueError("Reference and M2 context bindings disagree")
        canonical = tuple(sorted(incumbent, key=lambda item: item.block_id))
        if len({item.block_id for item in canonical}) != len(canonical):
            raise ValueError("resident state repeats a block")
        logical_state = to_logical_state(canonical)
        if reference.state != logical_state:
            raise ValueError("validated Reference is not bound to the resident state")
        if m2.state != logical_state:
            raise ValueError("borrowed M2 is not bound to the resident state")

        self.problem = problem
        self.incumbent = canonical
        self.masks = mask_factory
        self.reference = reference
        self.m2 = m2
        self.delta = CandidateDeltaPredicate(
            mask_factory=mask_factory, state=canonical
        )
        self.run_seed = run_seed
        self.iteration = iteration
        self.operator_pair = operator_pair
        self.repair_stage = repair_stage
        self.source_identity = source_identity
        # Pin the exact immutable state object owned by the borrowed M2.  Any
        # remove, commit or rollback swaps that object and is caught in O(1)
        # by the hot-path integrity check.
        self.logical_state = m2.state
        self.resident_state_sha256 = self.logical_state.digest()
        self._semantic_problem_sha256 = sha256(semantic).hexdigest()
        self._mask_problem_sha256 = sha256(
            mask_factory.problem_canonical_bytes
        ).hexdigest()
        self._reference_context_sha256 = reference.context_sha256
        self._reference_state_token = reference.validated_state_token
        self._m2_context_sha256 = m2.context_sha256
        self._reference_object_id = id(reference)
        self._m2_object_id = id(m2)
        self.resident_rows = tuple(self._build_resident_rows(item) for item in canonical)
        # ResidentRowIndex and every nested row mapping are immutable.  Pin
        # the owning tuple as well so a caller cannot redirect the planner to
        # a different, internally valid row index after the context is bound.
        self._resident_rows_object_id = id(self.resident_rows)
        self.resident_rows_sha256 = canonical_sha256(
            [item.canonical_record() for item in self.resident_rows]
        )
        self._local_rows: dict[
            tuple[int, int], tuple[Mapping[int, tuple[int, int]], ...]
        ] = {}
        self._local_row_ids: dict[tuple[int, int], int] = {}
        self._local_rows_object_id = id(self._local_rows)
        payload = {
            "protocol": G10H_CONTEXT_PROTOCOL,
            "planner": G10H_PLANNER_IDENTITY,
            "predicate": G10H_PREDICATE_IDENTITY,
            "checker": G10H_CHECKER_IDENTITY,
            "problem_instance_id": problem.instance_id,
            "problem_instance_sha256": problem.instance_sha256,
            "semantic_problem_sha256": self._semantic_problem_sha256,
            "mask_problem_sha256": self._mask_problem_sha256,
            "raster_resolution": mask_factory.r,
            "mask_catalog_sha256": reference.mask_catalog_sha256,
            "resident_state_sha256": self.resident_state_sha256,
            "resident_assignments": [
                list(item.canonical_tuple()) for item in canonical
            ],
            "resident_rows_sha256": self.resident_rows_sha256,
            "run_seed": run_seed,
            "iteration": iteration,
            "operator_pair": operator_pair,
            "repair_stage": repair_stage,
            "source_identity": source_identity,
            "reference_context_sha256": reference.context_sha256,
            "validated_reference_state_token": reference.validated_state_token,
            "m2_context_sha256": m2.context_sha256,
        }
        self.canonical_sha256 = canonical_sha256(payload)
        self.assert_intact()

    def _build_resident_rows(self, assignment: Assignment) -> ResidentRowIndex:
        layers = self.masks.for_assignment("full", assignment)
        return ResidentRowIndex(
            assignment,
            tuple(_rows_from_cells(layer, global_u=True) for layer in layers),
        )

    def local_rows(
        self, block_id: int, orientation_index: int
    ) -> tuple[tuple[Mapping[int, tuple[int, int]], ...], bool]:
        """Return sealed candidate rows and whether this call built them.

        First construction belongs to the hot interval.  Later retrieval is a
        dictionary lookup plus an exact object-identity check; no mask catalog
        traversal or digest recomputation is performed.
        """

        key = (block_id, orientation_index)
        cached = self._local_rows.get(key)
        if cached is None:
            cached = tuple(
                _rows_from_cells(layer, global_u=False)
                for layer in self.masks.local(block_id, orientation_index).full
            )
            self._local_rows[key] = cached
            self._local_row_ids[key] = id(cached)
            return cached, True
        if self._local_row_ids.get(key) != id(cached):
            raise ValueError("candidate local-row cache was redirected")
        return cached, False

    def assert_hot_intact(self) -> None:
        if id(self.reference) != self._reference_object_id or id(self.m2) != self._m2_object_id:
            raise ValueError("a borrowed evaluator object was redirected")
        if self.reference.masks is not self.masks or self.m2.masks is not self.masks:
            raise ValueError("a borrowed evaluator was redirected")
        if (
            self.reference.context_sha256 != self._reference_context_sha256
            or self.m2.context_sha256 != self._m2_context_sha256
        ):
            raise ValueError("a borrowed evaluator context changed")
        self.reference.assert_hot_intact()
        if self.reference.validated_state_token != self._reference_state_token:
            raise ValueError("validated Reference resident token changed")
        if self.m2.state is not self.logical_state:
            raise ValueError("borrowed M2 resident state changed")
        if id(self.resident_rows) != self._resident_rows_object_id:
            raise ValueError("resident row-bitset index was redirected")
        if id(self._local_rows) != self._local_rows_object_id:
            raise ValueError("candidate local-row cache was redirected")

    def assert_intact(self) -> None:
        self.assert_hot_intact()
        self.reference.assert_intact()
        self._assert_nonreference_intact()

    def _assert_nonreference_intact(self) -> None:
        if sha256(_semantic_problem_bytes(self.problem)).hexdigest() != self._semantic_problem_sha256:
            raise ValueError("SearchProblem changed after G10H context binding")
        if sha256(self.masks.problem_canonical_bytes).hexdigest() != self._mask_problem_sha256:
            raise ValueError("mask catalog changed after G10H context binding")
        if self.m2.state.digest() != self.resident_state_sha256:
            raise ValueError("borrowed M2 resident state changed")
        if canonical_sha256(
            [item.canonical_record() for item in self.resident_rows]
        ) != self.resident_rows_sha256:
            raise ValueError("resident row-bitset index changed")
        for key, cached in self._local_rows.items():
            if self._local_row_ids.get(key) != id(cached):
                raise ValueError("candidate local-row cache was redirected")
            expected = tuple(
                _rows_from_cells(layer, global_u=False)
                for layer in self.masks.local(*key).full
            )
            if canonical_sha256(_row_layers_record(cached)) != canonical_sha256(
                _row_layers_record(expected)
            ):
                raise ValueError("candidate local-row cache changed")

    def hot_audit_seal(self) -> str:
        """Perform the single full context audit at hot finalization."""

        self.assert_hot_intact()
        reference_seal = self.reference.hot_audit_seal()
        self._assert_nonreference_intact()
        return canonical_sha256(
            {
                "context_sha256": self.canonical_sha256,
                "validated_reference_audit_sha256": reference_seal,
                "m2_state_sha256": self.m2.state.digest(),
                "resident_rows_sha256": self.resident_rows_sha256,
                "sealed_local_rows": [
                    [list(key), canonical_sha256(_row_layers_record(rows))]
                    for key, rows in sorted(self._local_rows.items())
                ],
            }
        )


def _semantic_mask_problem_bytes(mask_factory: MaskFactory) -> bytes:
    raw = json.loads(mask_factory.problem_canonical_bytes.decode("ascii"))
    return json.dumps(
        {
            "bays": raw["bays"],
            "blocks": raw["blocks"],
            "weights": raw.get("weights", {}),
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def _row_layers_record(
    layers: tuple[Mapping[int, tuple[int, int]], ...]
) -> list[list[list[int]]]:
    return [
        [[row, origin, bits] for row, (origin, bits) in layer.items()]
        for layer in layers
    ]


def build_test_stage_context(
    *,
    problem: SearchProblem,
    incumbent: Sequence[Assignment],
    mask_factory: MaskFactory,
    run_seed: int,
    iteration: int,
    operator_pair: str,
    repair_stage: int,
    source_identity: str = "test-only-sidecar-factory",
) -> G10HStageContext:
    """Build evaluators for finite tests; production must pass borrowed sidecars."""

    raw = json.loads(mask_factory.problem_canonical_bytes.decode("ascii"))
    logical = to_logical_state(incumbent)
    reference = ValidatedResidentReference(
        raw, logical, mask_factory=mask_factory
    )
    m2 = AcceleratedEvaluator(
        raw, "full", initial_state=logical, mask_factory=mask_factory
    )
    return G10HStageContext(
        problem=problem,
        incumbent=incumbent,
        mask_factory=mask_factory,
        reference=reference,
        m2=m2,
        run_seed=run_seed,
        iteration=iteration,
        operator_pair=operator_pair,
        repair_stage=repair_stage,
        source_identity=source_identity,
    )


__all__ = [
    "G10H_CHECKER_IDENTITY",
    "G10H_CONTEXT_PROTOCOL",
    "G10H_PLANNER_IDENTITY",
    "G10H_PREDICATE_IDENTITY",
    "G10HDescriptorView",
    "G10HStageContext",
    "ResidentRowIndex",
    "build_test_stage_context",
]




