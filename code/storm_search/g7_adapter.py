"""Concrete G7 bindings between the frozen ALNS shell and RasterEval.

This module is deliberately outside the G4B-frozen search files.  It only
translates records and supplies the transaction semantics required by
``FeasibilityAdapter``; it does not change candidate generation, acceptance,
or any search parameter.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Literal, Mapping, Sequence

from storm_core import (
    AcceleratedEvaluator,
    ContractViolation,
    LogicalAssignment,
    LogicalState,
    M2Checkpoint,
    MaskFactory,
    Proposal,
    RasterEvalResult,
    ReferenceEvaluator,
)

from .calendar import calendar_horizon
from .candidates import _valid_bbox, _valid_timing
from .model import Assignment, CheckResult, SearchProblem, canonical_assignments


Representation = Literal["full", "merge"]
CheckingMethod = Literal["reference", "m2"]


def to_logical_assignment(assignment: Assignment) -> LogicalAssignment:
    """Translate one frozen-search assignment without changing coordinates."""

    return LogicalAssignment(*assignment.canonical_tuple())


def from_logical_assignment(assignment: LogicalAssignment) -> Assignment:
    """Translate one RasterEval assignment without changing coordinates."""

    return Assignment(
        assignment.block_id,
        assignment.bay_id,
        assignment.x,
        assignment.y,
        assignment.orientation_index,
        assignment.entry,
        assignment.exit,
    )


def to_logical_state(assignments: Sequence[Assignment]) -> LogicalState:
    return LogicalState.from_iterable(to_logical_assignment(item) for item in assignments)


def from_logical_state(state: LogicalState) -> tuple[Assignment, ...]:
    return canonical_assignments(
        tuple(from_logical_assignment(item) for item in state.assignments)
    )


def to_proposal(assignment: Assignment) -> Proposal:
    return Proposal(*assignment.canonical_tuple())


def _check_result(result: RasterEvalResult) -> CheckResult:
    if result.accepted:
        if result.post_state is None:
            raise AssertionError("accepted RasterEval result has no post-state")
        return CheckResult(True, from_logical_state(result.post_state), "")
    return CheckResult(False, None, result.reject_code or "UNSPECIFIED_REJECTION")


def _semantic_problem_bytes(problem: SearchProblem) -> bytes:
    payload = {
        "bays": list(problem.bays),
        "blocks": list(problem.blocks),
        "weights": dict(problem.weights),
    }
    return json.dumps(
        payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode("ascii")


def _raw_problem_semantic_bytes(problem_data: Mapping[str, object]) -> bytes:
    payload = {
        "bays": problem_data["bays"],
        "blocks": problem_data["blocks"],
        "weights": problem_data.get("weights", {}),
    }
    return json.dumps(
        payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode("ascii")


def _require_complete(
    assignments: Sequence[Assignment], problem: SearchProblem
) -> tuple[Assignment, ...]:
    canonical = canonical_assignments(assignments)
    expected = tuple(range(len(problem.blocks)))
    observed = tuple(item.block_id for item in canonical)
    if observed != expected:
        raise ContractViolation(
            "INCOMPLETE_SEARCH_STATE",
            "a complete search state must assign every block exactly once",
        )
    return canonical


def _search_horizon(problem: SearchProblem) -> int:
    if not problem.blocks:
        raise ContractViolation(
            "EMPTY_SEARCH_PROBLEM", "G7 search requires at least one block"
        )
    return calendar_horizon(problem)


def _require_candidate_compatible(
    assignments: Sequence[Assignment], problem: SearchProblem
) -> int:
    """Check the frozen candidate factory's preconditions before search starts."""

    horizon = _search_horizon(problem)
    for assignment in assignments:
        if not _valid_timing(problem, assignment, horizon):
            raise ContractViolation(
                "INITIAL_TIMING_OUTSIDE_SEARCH_DOMAIN",
                f"block {assignment.block_id} is outside search horizon {horizon}",
            )
        if not _valid_bbox(problem, assignment):
            raise ContractViolation(
                "INITIAL_ANCHOR_OUTSIDE_SEARCH_DOMAIN",
                f"block {assignment.block_id} is outside the raw-polygon anchor domain",
            )
    return horizon


class _AdapterContext:
    """Immutable problem identity shared by the two concrete bindings."""

    def __init__(
        self,
        *,
        problem_data: Mapping[str, object],
        search_problem: SearchProblem,
        representation: Representation,
        checking_method: CheckingMethod,
    ) -> None:
        if representation not in ("full", "merge"):
            raise ValueError("representation must be 'full' or 'merge'")
        if checking_method not in ("reference", "m2"):
            raise ValueError("checking_method must be 'reference' or 'm2'")
        raw_semantics = _raw_problem_semantic_bytes(problem_data)
        search_semantics = _semantic_problem_bytes(search_problem)
        if raw_semantics != search_semantics:
            raise ContractViolation(
                "SEARCH_PROBLEM_MISMATCH",
                "SearchProblem and RasterEval problem data differ",
            )
        self.representation = representation
        self.checking_method = checking_method
        self.instance_id = search_problem.instance_id
        self.instance_sha256 = search_problem.instance_sha256
        self.problem_semantic_sha256 = sha256(raw_semantics).hexdigest()
        self.search_horizon = _search_horizon(search_problem)

    def assert_problem(self, problem: SearchProblem) -> None:
        if (
            problem.instance_id != self.instance_id
            or problem.instance_sha256 != self.instance_sha256
            or sha256(_semantic_problem_bytes(problem)).hexdigest()
            != self.problem_semantic_sha256
        ):
            raise ContractViolation(
                "SEARCH_PROBLEM_MISMATCH",
                "adapter was asked to validate a different SearchProblem",
            )


@dataclass(frozen=True, slots=True)
class _ReferenceCheckpoint:
    context_sha256: str
    state: LogicalState
    sequence: int


class ReferenceSearchAdapter:
    """Transactional state wrapper around the stateless whole-rebuild checker."""

    checking_method: CheckingMethod = "reference"

    def __init__(
        self,
        *,
        problem_data: Mapping[str, object],
        search_problem: SearchProblem,
        representation: Representation,
        initial: Sequence[Assignment],
        mask_factory: MaskFactory | None = None,
    ) -> None:
        self._context = _AdapterContext(
            problem_data=problem_data,
            search_problem=search_problem,
            representation=representation,
            checking_method="reference",
        )
        self.representation = representation
        initial_canonical = _require_complete(initial, search_problem)
        _require_candidate_compatible(initial_canonical, search_problem)
        self._state = to_logical_state(initial_canonical)
        self._evaluator = ReferenceEvaluator(
            dict(problem_data), representation, mask_factory=mask_factory
        )
        self._evaluator.validate_base(self._state)
        self._checkpoint_sequence = 0

    @property
    def state(self) -> tuple[Assignment, ...]:
        return from_logical_state(self._state)

    @property
    def context_sha256(self) -> str:
        return self._evaluator.context_sha256

    @property
    def search_horizon(self) -> int:
        return self._context.search_horizon

    def assert_complete_feasible(
        self, assignments: tuple[Assignment, ...], problem: SearchProblem
    ) -> None:
        self._context.assert_problem(problem)
        canonical = _require_complete(assignments, problem)
        _require_candidate_compatible(canonical, problem)
        logical = to_logical_state(canonical)
        if logical != self._state:
            raise ContractViolation(
                "ADAPTER_STATE_MISMATCH",
                "supplied complete state differs from the Reference adapter state",
            )
        self._evaluator.validate_base(logical)

    def checkpoint(self) -> _ReferenceCheckpoint:
        self._checkpoint_sequence += 1
        return _ReferenceCheckpoint(
            self.context_sha256, self._state, self._checkpoint_sequence
        )

    def rollback(self, checkpoint: object) -> None:
        if not isinstance(checkpoint, _ReferenceCheckpoint):
            raise ContractViolation(
                "CHECKPOINT_TYPE_MISMATCH", "checkpoint was not made by Reference adapter"
            )
        if checkpoint.context_sha256 != self.context_sha256:
            raise ContractViolation(
                "CHECKPOINT_CONTEXT_MISMATCH", "checkpoint belongs to another context"
            )
        self._evaluator.validate_base(checkpoint.state)
        self._state = checkpoint.state

    def remove(self, block_id: int) -> Assignment:
        assignment = self._state.get(block_id)
        if assignment is None:
            raise ContractViolation("BLOCK_NOT_PRESENT", f"block {block_id} is absent")
        self._state = self._state.without(block_id)
        return from_logical_assignment(assignment)

    def evaluate(self, candidate: Assignment) -> CheckResult:
        before = self._state.digest()
        result = self._evaluator.evaluate(self._state, to_proposal(candidate))
        if self._state.digest() != before:
            raise AssertionError("Reference evaluate changed adapter state")
        return _check_result(result)

    def commit(self, candidate: Assignment) -> CheckResult:
        result = self._evaluator.evaluate(self._state, to_proposal(candidate))
        if result.accepted:
            if result.post_state is None:
                raise AssertionError("accepted Reference result has no post-state")
            self._state = result.post_state
        return _check_result(result)


class M2SearchAdapter:
    """Transactional binding to the incremental, versioned bit-packed checker."""

    checking_method: CheckingMethod = "m2"

    def __init__(
        self,
        *,
        problem_data: Mapping[str, object],
        search_problem: SearchProblem,
        representation: Representation,
        initial: Sequence[Assignment],
        mask_factory: MaskFactory | None = None,
    ) -> None:
        self._context = _AdapterContext(
            problem_data=problem_data,
            search_problem=search_problem,
            representation=representation,
            checking_method="m2",
        )
        self.representation = representation
        initial_canonical = _require_complete(initial, search_problem)
        _require_candidate_compatible(initial_canonical, search_problem)
        logical = to_logical_state(initial_canonical)
        self._evaluator = AcceleratedEvaluator(
            dict(problem_data),
            representation,
            logical,
            mask_factory=mask_factory,
        )

    @property
    def state(self) -> tuple[Assignment, ...]:
        return from_logical_state(self._evaluator.state)

    @property
    def context_sha256(self) -> str:
        return self._evaluator.context_sha256

    @property
    def search_horizon(self) -> int:
        return self._context.search_horizon

    def assert_complete_feasible(
        self, assignments: tuple[Assignment, ...], problem: SearchProblem
    ) -> None:
        self._context.assert_problem(problem)
        canonical = _require_complete(assignments, problem)
        _require_candidate_compatible(canonical, problem)
        logical = to_logical_state(canonical)
        if logical != self._evaluator.state:
            raise ContractViolation(
                "ADAPTER_STATE_MISMATCH",
                "supplied complete state differs from the M2 adapter state",
            )
        self._evaluator.assert_internal_consistency()

    def checkpoint(self) -> M2Checkpoint:
        return self._evaluator.checkpoint()

    def rollback(self, checkpoint: object) -> None:
        if not isinstance(checkpoint, M2Checkpoint):
            raise ContractViolation(
                "CHECKPOINT_TYPE_MISMATCH", "checkpoint was not made by M2"
            )
        self._evaluator.rollback(checkpoint)

    def remove(self, block_id: int) -> Assignment:
        return from_logical_assignment(self._evaluator.remove(block_id))

    def evaluate(self, candidate: Assignment) -> CheckResult:
        before = self._evaluator.state.digest()
        result = self._evaluator.evaluate(
            self._evaluator.state, to_proposal(candidate)
        )
        if self._evaluator.state.digest() != before:
            raise AssertionError("M2 evaluate changed adapter state")
        return _check_result(result)

    def commit(self, candidate: Assignment) -> CheckResult:
        return _check_result(self._evaluator.commit(to_proposal(candidate)))


def build_g7_adapter(
    *,
    problem_data: Mapping[str, object],
    search_problem: SearchProblem,
    representation: Representation,
    checking_method: CheckingMethod,
    initial: Sequence[Assignment],
    mask_factory: MaskFactory | None = None,
) -> ReferenceSearchAdapter | M2SearchAdapter:
    """Build one of the four frozen experiment bindings explicitly."""

    if checking_method == "reference":
        return ReferenceSearchAdapter(
            problem_data=problem_data,
            search_problem=search_problem,
            representation=representation,
            initial=initial,
            mask_factory=mask_factory,
        )
    if checking_method == "m2":
        return M2SearchAdapter(
            problem_data=problem_data,
            search_problem=search_problem,
            representation=representation,
            initial=initial,
            mask_factory=mask_factory,
        )
    raise ValueError("checking_method must be 'reference' or 'm2'")


__all__ = [
    "M2SearchAdapter",
    "ReferenceSearchAdapter",
    "build_g7_adapter",
    "from_logical_assignment",
    "from_logical_state",
    "to_logical_assignment",
    "to_logical_state",
    "to_proposal",
]
