"""Logical search records and the only adapter boundary used by G4B."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Callable, Mapping, Protocol, Sequence


@dataclass(frozen=True, order=True, slots=True)
class Assignment:
    block_id: int
    bay_id: int
    x: int
    y: int
    orientation_index: int
    entry: int
    exit: int

    def __post_init__(self) -> None:
        for name in (
            "block_id",
            "bay_id",
            "x",
            "y",
            "orientation_index",
            "entry",
            "exit",
        ):
            if type(getattr(self, name)) is not int:
                raise TypeError(f"{name} must be an int")
        if self.block_id < 0 or self.bay_id < 0 or self.orientation_index < 0:
            raise ValueError("IDs and orientation_index must be nonnegative")
        if self.entry < 0 or self.entry >= self.exit:
            raise ValueError("assignment requires 0 <= entry < exit")

    def canonical_tuple(self) -> tuple[int, ...]:
        return (
            self.block_id,
            self.bay_id,
            self.x,
            self.y,
            self.orientation_index,
            self.entry,
            self.exit,
        )


@dataclass(frozen=True, slots=True)
class SearchProblem:
    """Raw input needed by the objective and raw-polygon candidate factory."""

    instance_id: str
    instance_sha256: str
    bays: tuple[Mapping[str, object], ...]
    blocks: tuple[Mapping[str, object], ...]
    weights: Mapping[str, float]

    @classmethod
    def from_mapping(
        cls, instance_id: str, instance_sha256: str, data: Mapping[str, object]
    ) -> "SearchProblem":
        return cls(
            instance_id=instance_id,
            instance_sha256=instance_sha256,
            bays=tuple(data["bays"]),  # type: ignore[arg-type]
            blocks=tuple(data["blocks"]),  # type: ignore[arg-type]
            weights=dict(data.get("weights", {})),  # type: ignore[arg-type]
        )


@dataclass(frozen=True, slots=True)
class ObjectiveBreakdown:
    total: float
    tardiness: float
    imbalance: float
    preference_loss: float


@dataclass(frozen=True, slots=True)
class Candidate:
    assignment: Assignment
    stream: str

    def canonical_tuple(self) -> tuple[object, ...]:
        return (*self.assignment.canonical_tuple(), self.stream)


@dataclass(frozen=True, slots=True)
class CandidatePool:
    block_id: int
    candidates: tuple[Candidate, ...]
    complete: bool
    raw_draws: int
    canonical_sha256: str

    @classmethod
    def build(
        cls,
        block_id: int,
        candidates: Sequence[Candidate],
        complete: bool,
        raw_draws: int,
    ) -> "CandidatePool":
        payload = [candidate.canonical_tuple() for candidate in candidates]
        digest = sha256(
            json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        ).hexdigest()
        return cls(block_id, tuple(candidates), complete, raw_draws, digest)


@dataclass(frozen=True, slots=True)
class CheckResult:
    feasible: bool
    state_assignments: tuple[Assignment, ...] | None
    reason: str = ""

    def __post_init__(self) -> None:
        if self.feasible != (self.state_assignments is not None):
            raise ValueError("feasible and state_assignments must agree")


class FeasibilityAdapter(Protocol):
    """G7 must implement this protocol for each representation/checker pair.

    ``evaluate`` is nonmutating.  Only ``remove``, ``commit`` and ``rollback``
    may change state.  Reference and M2 adapters must implement the same call
    pattern; the selected candidate is checked again by ``commit`` so its cost
    and counter treatment remain symmetric.
    """

    @property
    def state(self) -> tuple[Assignment, ...]: ...

    def assert_complete_feasible(
        self, assignments: tuple[Assignment, ...], problem: SearchProblem
    ) -> None: ...

    def checkpoint(self) -> object: ...

    def rollback(self, checkpoint: object) -> None: ...

    def remove(self, block_id: int) -> Assignment: ...

    def evaluate(self, candidate: Assignment) -> CheckResult: ...

    def commit(self, candidate: Assignment) -> CheckResult: ...


@dataclass(frozen=True, slots=True)
class SearchCounters:
    feasibility_checks: int = 0
    completed_iterations: int = 0
    candidate_pools: int = 0


@dataclass(frozen=True, slots=True)
class SearchTiming:
    """Monotonic timing audit for a guarded search run.

    ``last_operation_*`` covers only search operations for which the engine
    already owns both clock reads (candidate materialization is audited by its
    own deadline checks).  Rollback duration is measured only for guarded G8
    runs so legacy callers do not acquire extra clock reads.
    """

    start_ns: int
    admission_deadline_ns: int
    hard_deadline_ns: int
    last_operation_started_ns: int | None
    last_operation_finished_ns: int | None
    rollback_count: int
    rollback_elapsed_ns: int
    rollback_finished_ns: int | None


@dataclass(frozen=True, slots=True)
class SearchResult:
    incumbent: tuple[Assignment, ...]
    incumbent_objective: ObjectiveBreakdown
    current: tuple[Assignment, ...]
    current_objective: ObjectiveBreakdown
    counters: SearchCounters
    operator_weights: tuple[float, float, float, float]
    completed_iteration_index: int
    timed_out: bool
    pool_hashes: tuple[str, ...]
    timing: SearchTiming | None = None
    improvement_history: tuple[tuple[int, float, float, float, float], ...] = ()


Clock = Callable[[], int]


def canonical_assignments(
    assignments: Sequence[Assignment],
) -> tuple[Assignment, ...]:
    result = tuple(sorted(assignments, key=lambda item: item.block_id))
    ids = [item.block_id for item in result]
    if len(ids) != len(set(ids)):
        raise ValueError("a complete or partial state cannot repeat a block")
    return result
