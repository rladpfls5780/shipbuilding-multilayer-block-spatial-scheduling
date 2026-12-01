"""Rollback-safe query and witness audit primitives for G10E.

This module is deliberately independent of the planner implementation.  The
planner and the search engine share one :class:`G10EQueryGuard`, so a logical
request is charged before another request can be issued and work from an
unfinished iteration can be removed from the retained ledger without erasing
the executed work.

The detailed targeted-candidate ledger is sealed evidence.  Its public
projection exposes counts only; it never exposes objectives, assignments, or
trajectory states.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Callable, Literal, Mapping, Sequence, TypeVar

from storm_search.model import Assignment, Clock, canonical_assignments

from .model import CrossLayerWitness


QueryCategory = Literal[
    "screen_full",
    "screen_candidate_merge",
    "selected_reference_recheck",
    "selected_m2_recheck",
    "active_evaluate",
    "commit_recheck",
]

QUERY_CATEGORIES: tuple[QueryCategory, ...] = (
    "screen_full",
    "screen_candidate_merge",
    "selected_reference_recheck",
    "selected_m2_recheck",
    "active_evaluate",
    "commit_recheck",
)


def _record_sha256(value: object) -> str:
    return sha256(
        json.dumps(
            value, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        ).encode("ascii")
    ).hexdigest()


def _is_sha256(value: object) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    try:
        int(value, 16)
    except ValueError:
        return False
    return value == value.lower()


@dataclass(frozen=True, slots=True)
class QueryWork:
    """One category's logical requests and physical/cache disposition."""

    logical_requests: int = 0
    physical_computations: int = 0
    cache_hits: int = 0

    def __post_init__(self) -> None:
        if min(
            self.logical_requests, self.physical_computations, self.cache_hits
        ) < 0:
            raise ValueError("query counters must be nonnegative")
        if self.logical_requests != self.physical_computations + self.cache_hits:
            raise ValueError(
                "every logical request must be one physical computation or cache hit"
            )

    def to_record(self) -> dict[str, int]:
        return {
            "logical_requests": self.logical_requests,
            "physical_computations": self.physical_computations,
            "cache_hits": self.cache_hits,
        }


@dataclass(frozen=True, slots=True)
class QueryBreakdown:
    screen_full: QueryWork = QueryWork()
    screen_candidate_merge: QueryWork = QueryWork()
    selected_reference_recheck: QueryWork = QueryWork()
    selected_m2_recheck: QueryWork = QueryWork()
    active_evaluate: QueryWork = QueryWork()
    commit_recheck: QueryWork = QueryWork()

    @classmethod
    def from_mapping(
        cls, source: Mapping[QueryCategory, Sequence[int]]
    ) -> "QueryBreakdown":
        if set(source) != set(QUERY_CATEGORIES):
            raise ValueError("query category inventory differs from G10E")
        values: dict[str, QueryWork] = {}
        for category in QUERY_CATEGORIES:
            raw = tuple(source[category])
            if len(raw) != 3:
                raise ValueError("query counter rows need three integers")
            values[category] = QueryWork(*raw)
        return cls(**values)

    @property
    def total_logical_requests(self) -> int:
        return sum(
            getattr(self, category).logical_requests
            for category in QUERY_CATEGORIES
        )

    @property
    def total_physical_computations(self) -> int:
        return sum(
            getattr(self, category).physical_computations
            for category in QUERY_CATEGORIES
        )

    @property
    def total_cache_hits(self) -> int:
        return sum(getattr(self, category).cache_hits for category in QUERY_CATEGORIES)

    def to_record(self) -> dict[str, object]:
        return {
            "by_category": {
                category: getattr(self, category).to_record()
                for category in QUERY_CATEGORIES
            },
            "total_logical_requests": self.total_logical_requests,
            "total_physical_computations": self.total_physical_computations,
            "total_cache_hits": self.total_cache_hits,
        }


@dataclass(frozen=True, slots=True)
class QueryLedgerSnapshot:
    executed: QueryBreakdown
    retained: QueryBreakdown

    def __post_init__(self) -> None:
        for category in QUERY_CATEGORIES:
            executed = getattr(self.executed, category)
            retained = getattr(self.retained, category)
            if retained.logical_requests > executed.logical_requests:
                raise ValueError("retained logical queries exceed executed queries")
            if retained.physical_computations > executed.physical_computations:
                raise ValueError("retained physical work exceeds executed work")
            if retained.cache_hits > executed.cache_hits:
                raise ValueError("retained cache hits exceed executed cache hits")

    def public_record(self) -> dict[str, object]:
        return {
            "executed": self.executed.to_record(),
            "retained": self.retained.to_record(),
        }


class G10EQueryLedger:
    """Mutable transaction ledger; executed work is never rolled back."""

    def __init__(self) -> None:
        self._executed = self._empty()
        self._retained = self._empty()
        self._pending: dict[QueryCategory, list[int]] | None = None

    @staticmethod
    def _empty() -> dict[QueryCategory, list[int]]:
        return {category: [0, 0, 0] for category in QUERY_CATEGORIES}

    @property
    def iteration_active(self) -> bool:
        return self._pending is not None

    @property
    def executed_logical_total(self) -> int:
        return sum(row[0] for row in self._executed.values())

    def begin_iteration(self) -> None:
        if self._pending is not None:
            raise RuntimeError("a query transaction is already active")
        self._pending = self._empty()

    def record(self, category: QueryCategory, *, cache_hit: bool) -> None:
        if category not in QUERY_CATEGORIES:
            raise ValueError("unknown G10E query category")
        if self._pending is None:
            raise RuntimeError("query work must belong to an active iteration")
        physical = int(not cache_hit)
        cached = int(cache_hit)
        for target in (self._executed, self._pending):
            target[category][0] += 1
            target[category][1] += physical
            target[category][2] += cached

    def commit_iteration(self) -> None:
        if self._pending is None:
            raise RuntimeError("no query transaction is active")
        for category in QUERY_CATEGORIES:
            for index in range(3):
                self._retained[category][index] += self._pending[category][index]
        self._pending = None

    def rollback_iteration(self) -> None:
        if self._pending is None:
            raise RuntimeError("no query transaction is active")
        self._pending = None

    def snapshot(self) -> QueryLedgerSnapshot:
        return QueryLedgerSnapshot(
            QueryBreakdown.from_mapping(self._executed),
            QueryBreakdown.from_mapping(self._retained),
        )


class QueryStop(RuntimeError):
    """A fixed-work or wall boundary that stops before the next transaction."""

    def __init__(self, reason: Literal["budget", "timeout"], *, issued: bool) -> None:
        super().__init__(reason)
        self.reason = reason
        self.issued = issued


T = TypeVar("T")


class G10EQueryGuard:
    """Issue one logical request under a stop-before-next-request contract."""

    def __init__(
        self,
        *,
        ledger: G10EQueryLedger,
        clock: Clock,
        admission_deadline_ns: int,
        hard_deadline_ns: int,
        query_cap: int | None,
    ) -> None:
        if admission_deadline_ns > hard_deadline_ns:
            raise ValueError("admission deadline cannot exceed the hard deadline")
        if query_cap is not None and (type(query_cap) is not int or query_cap <= 0):
            raise ValueError("query_cap must be a positive integer")
        self.ledger = ledger
        self.clock = clock
        self.admission_deadline_ns = admission_deadline_ns
        self.hard_deadline_ns = hard_deadline_ns
        self.query_cap = query_cap
        self.last_started_ns: int | None = None
        self.last_finished_ns: int | None = None

    def call(
        self,
        category: QueryCategory,
        operation: Callable[[], T],
        *,
        cache_hit: bool = False,
    ) -> T:
        if not self.ledger.iteration_active:
            raise RuntimeError("a guarded request requires an active iteration")
        if (
            self.query_cap is not None
            and self.ledger.executed_logical_total >= self.query_cap
        ):
            raise QueryStop("budget", issued=False)
        started = self.clock()
        if started >= self.admission_deadline_ns:
            raise QueryStop("timeout", issued=False)
        self.last_started_ns = started
        try:
            result = operation()
        except Exception:
            finished = self.clock()
            self.last_finished_ns = finished
            self.ledger.record(category, cache_hit=cache_hit)
            raise
        finished = self.clock()
        self.last_finished_ns = finished
        self.ledger.record(category, cache_hit=cache_hit)
        if finished > self.hard_deadline_ns:
            raise QueryStop("timeout", issued=True)
        return result


@dataclass(frozen=True, slots=True)
class TargetedAuditRecord:
    """Sealed evidence for one targeted selection in a completed iteration."""

    iteration_index: int
    completed_iteration: int
    repair_stage: int
    plan_sha256: str
    slot_id: int
    candidate_assignment: tuple[int, ...]
    candidate_sha256: str
    resident_assignment: tuple[int, ...]
    resident_sha256: str
    witness_record: tuple[object, ...]
    witness_sha256: str
    committed: bool
    repair_completed: bool
    sa_retained: bool
    witness_persisted: bool

    def __post_init__(self) -> None:
        if min(
            self.iteration_index,
            self.completed_iteration,
            self.repair_stage,
            self.slot_id,
        ) < 0:
            raise ValueError("targeted audit indices must be nonnegative")
        if self.completed_iteration != self.iteration_index + 1:
            raise ValueError("completed iteration identity is inconsistent")
        if len(self.candidate_assignment) != 7 or len(self.resident_assignment) != 7:
            raise ValueError("targeted audit assignments must have seven integers")
        if any(
            type(value) is not int
            for value in (*self.candidate_assignment, *self.resident_assignment)
        ):
            raise ValueError("targeted audit assignments must be integral")
        for value in (
            self.plan_sha256,
            self.candidate_sha256,
            self.resident_sha256,
            self.witness_sha256,
        ):
            if not _is_sha256(value):
                raise ValueError("targeted audit hash is malformed")
        if self.witness_persisted and not (
            self.committed and self.repair_completed and self.sa_retained
        ):
            raise ValueError("a persisted witness requires a retained committed repair")
        if self.sa_retained and not self.repair_completed:
            raise ValueError("SA retention requires a complete repair")

    def sealed_record(self) -> dict[str, object]:
        return {
            "iteration_index": self.iteration_index,
            "completed_iteration": self.completed_iteration,
            "repair_stage": self.repair_stage,
            "plan_sha256": self.plan_sha256,
            "slot_id": self.slot_id,
            "candidate_assignment": list(self.candidate_assignment),
            "candidate_sha256": self.candidate_sha256,
            "resident_assignment": list(self.resident_assignment),
            "resident_sha256": self.resident_sha256,
            "witness_record": list(self.witness_record),
            "witness_sha256": self.witness_sha256,
            "committed": self.committed,
            "repair_completed": self.repair_completed,
            "sa_retained": self.sa_retained,
            "witness_persisted": self.witness_persisted,
        }


@dataclass(slots=True)
class _PendingTargeted:
    token: int
    iteration_index: int
    repair_stage: int
    plan_sha256: str
    slot_id: int
    candidate: Assignment
    witness: CrossLayerWitness
    commit_attempted: bool = False
    committed: bool = False


PersistenceVerifier = Callable[
    [tuple[Assignment, ...], Assignment, CrossLayerWitness], None
]


class RollbackSafeTargetedLedger:
    """Keep tentative T events private until their iteration completes."""

    def __init__(self) -> None:
        self._iteration_index: int | None = None
        self._next_token = 0
        self._pending: dict[int, _PendingTargeted] = {}
        self._records: list[TargetedAuditRecord] = []
        self._executed_selected = 0
        self._executed_commit_attempts = 0
        self._executed_committed = 0

    @property
    def iteration_active(self) -> bool:
        return self._iteration_index is not None

    @property
    def records(self) -> tuple[TargetedAuditRecord, ...]:
        return tuple(self._records)

    def begin_iteration(self, iteration_index: int) -> None:
        if self._iteration_index is not None:
            raise RuntimeError("a targeted audit transaction is already active")
        if iteration_index < 0:
            raise ValueError("iteration index must be nonnegative")
        self._iteration_index = iteration_index
        self._pending = {}

    def note_selected(
        self,
        *,
        repair_stage: int,
        plan_sha256: str,
        slot_id: int,
        candidate: Assignment,
        witness: CrossLayerWitness,
    ) -> int:
        if self._iteration_index is None:
            raise RuntimeError("selection must belong to an active iteration")
        if repair_stage < 0 or slot_id < 0 or not _is_sha256(plan_sha256):
            raise ValueError("targeted selection identity is malformed")
        if witness.resident_assignment[0] == candidate.block_id:
            raise ValueError("candidate cannot be its own witness resident")
        token = self._next_token
        self._next_token += 1
        self._pending[token] = _PendingTargeted(
            token,
            self._iteration_index,
            repair_stage,
            plan_sha256,
            slot_id,
            candidate,
            witness,
        )
        self._executed_selected += 1
        return token

    def note_committed(self, token: int) -> None:
        pending = self._pending.get(token)
        if pending is None:
            raise ValueError("unknown targeted selection token")
        if not pending.commit_attempted:
            raise ValueError("targeted selection was not issued for commit")
        if pending.committed:
            raise ValueError("targeted selection was committed twice")
        pending.committed = True
        self._executed_committed += 1

    def note_commit_attempt(self, token: int) -> None:
        """Record that the guarded commit operation was actually issued.

        The query guard invokes this inside its operation callback.  A request
        denied at the cap/deadline therefore is not an attempt, while a commit
        that finishes after the hard deadline remains visible after rollback.
        """

        pending = self._pending.get(token)
        if pending is None:
            raise ValueError("unknown targeted selection token")
        if pending.commit_attempted:
            raise ValueError("targeted commit was issued twice")
        pending.commit_attempted = True
        self._executed_commit_attempts += 1

    def rollback_iteration(self) -> None:
        if self._iteration_index is None:
            raise RuntimeError("no targeted audit transaction is active")
        self._pending = {}
        self._iteration_index = None

    def complete_iteration(
        self,
        *,
        repair_completed: bool,
        sa_retained: bool,
        final_state: Sequence[Assignment] | None,
        verify_persistence: PersistenceVerifier,
    ) -> None:
        if self._iteration_index is None:
            raise RuntimeError("no targeted audit transaction is active")
        if sa_retained and not repair_completed:
            raise ValueError("an incomplete repair cannot survive SA")
        if repair_completed and any(not item.committed for item in self._pending.values()):
            raise ValueError("a complete repair contains an uncommitted selection")
        canonical = (
            canonical_assignments(final_state) if final_state is not None else None
        )
        if sa_retained and canonical is None:
            raise ValueError("a retained repair requires its final state")
        by_tuple = (
            {item.canonical_tuple(): item for item in canonical}
            if canonical is not None
            else {}
        )
        completed_records: list[TargetedAuditRecord] = []
        for token in sorted(self._pending):
            pending = self._pending[token]
            candidate_tuple = pending.candidate.canonical_tuple()
            resident_tuple = pending.witness.resident_assignment
            persisted = False
            if sa_retained and pending.committed:
                if candidate_tuple not in by_tuple:
                    raise ValueError("retained targeted candidate is absent from final state")
                # A later repair stage may legitimately move the certified
                # resident.  That is non-persistence, not a search contract
                # failure.  Only an exact resident identity authorizes the
                # independent witness replay.
                if resident_tuple in by_tuple:
                    base = tuple(
                        item
                        for item in canonical or ()
                        if item.block_id != pending.candidate.block_id
                    )
                    verify_persistence(base, pending.candidate, pending.witness)
                    persisted = True
            witness_record = tuple(pending.witness.canonical_record())
            completed_records.append(
                TargetedAuditRecord(
                    iteration_index=pending.iteration_index,
                    completed_iteration=pending.iteration_index + 1,
                    repair_stage=pending.repair_stage,
                    plan_sha256=pending.plan_sha256,
                    slot_id=pending.slot_id,
                    candidate_assignment=candidate_tuple,
                    candidate_sha256=_record_sha256(list(candidate_tuple)),
                    resident_assignment=resident_tuple,
                    resident_sha256=_record_sha256(list(resident_tuple)),
                    witness_record=witness_record,
                    witness_sha256=_record_sha256(
                        pending.witness.canonical_record()
                    ),
                    committed=pending.committed,
                    repair_completed=repair_completed,
                    sa_retained=sa_retained and pending.committed,
                    witness_persisted=persisted,
                )
            )
        # Publish the completed iteration atomically only after every
        # persistence replay and record invariant has succeeded.
        self._records.extend(completed_records)
        self._pending = {}
        self._iteration_index = None

    def public_counts(self) -> dict[str, int]:
        return {
            "executed_targeted_selected": self._executed_selected,
            "executed_targeted_commit_attempts": self._executed_commit_attempts,
            "executed_targeted_committed": self._executed_committed,
            "retained_targeted_selected": len(self._records),
            "retained_targeted_committed": sum(
                item.committed for item in self._records
            ),
            "targeted_in_completed_repairs": sum(
                item.committed and item.repair_completed for item in self._records
            ),
            "targeted_sa_retained": sum(item.sa_retained for item in self._records),
            "retained_witnesses": sum(
                item.witness_persisted for item in self._records
            ),
        }


__all__ = [
    "G10EQueryGuard",
    "G10EQueryLedger",
    "QUERY_CATEGORIES",
    "QueryBreakdown",
    "QueryCategory",
    "QueryLedgerSnapshot",
    "QueryStop",
    "QueryWork",
    "RollbackSafeTargetedLedger",
    "TargetedAuditRecord",
]
