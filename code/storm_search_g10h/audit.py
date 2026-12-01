"""G10H deadline and reversible query-ledger contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, TypeVar

from storm_search.model import Clock
from storm_search_g10e.audit import (
    QUERY_CATEGORIES,
    QueryBreakdown,
    QueryCategory,
    QueryLedgerSnapshot,
    QueryStop,
)


T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class G10HFinalizeToken:
    sequence: int
    pending: tuple[tuple[QueryCategory, tuple[int, int, int]], ...]


class G10HQueryLedger:
    """Executed work persists; a provisional retained commit is reversible."""

    def __init__(self) -> None:
        self._executed = self._empty()
        self._retained = self._empty()
        self._pending: dict[QueryCategory, list[int]] | None = None
        self._provisional: G10HFinalizeToken | None = None
        self._sequence = 0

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
        if self._pending is not None or self._provisional is not None:
            raise RuntimeError("a query transaction is already active")
        self._pending = self._empty()

    def record(self, category: QueryCategory, *, cache_hit: bool) -> None:
        if category not in QUERY_CATEGORIES:
            raise ValueError("unknown G10H query category")
        if self._pending is None or self._provisional is not None:
            raise RuntimeError("query work must belong to an active iteration")
        row = [1, int(not cache_hit), int(cache_hit)]
        for index in range(3):
            self._executed[category][index] += row[index]
            self._pending[category][index] += row[index]

    def provisional_commit(self) -> G10HFinalizeToken:
        if self._pending is None or self._provisional is not None:
            raise RuntimeError("no open query transaction")
        self._sequence += 1
        token = G10HFinalizeToken(
            self._sequence,
            tuple(
                (category, tuple(self._pending[category]))
                for category in QUERY_CATEGORIES
            ),
        )
        for category, row in token.pending:
            for index in range(3):
                self._retained[category][index] += row[index]
        self._pending = None
        self._provisional = token
        return token

    def confirm_commit(self, token: G10HFinalizeToken) -> None:
        if self._provisional != token:
            raise RuntimeError("wrong provisional commit token")
        self._provisional = None

    def revert_commit(self, token: G10HFinalizeToken) -> None:
        if self._provisional != token:
            raise RuntimeError("wrong provisional commit token")
        for category, row in token.pending:
            for index in range(3):
                self._retained[category][index] -= row[index]
        self._provisional = None

    def rollback_iteration(self) -> None:
        if self._provisional is not None:
            raise RuntimeError("revert the provisional commit first")
        if self._pending is None:
            raise RuntimeError("no query transaction is active")
        self._pending = None

    def snapshot(self) -> QueryLedgerSnapshot:
        return QueryLedgerSnapshot(
            QueryBreakdown.from_mapping(self._executed),
            QueryBreakdown.from_mapping(self._retained),
        )


class G10HQueryGuard:
    """Stop new work at the limit; allow issued work to finish at the limit."""

    def __init__(
        self,
        *,
        ledger: G10HQueryLedger,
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
            self.last_finished_ns = self.clock()
            self.ledger.record(category, cache_hit=cache_hit)
            raise
        finished = self.clock()
        self.last_finished_ns = finished
        self.ledger.record(category, cache_hit=cache_hit)
        if finished > self.hard_deadline_ns:
            raise QueryStop("timeout", issued=True)
        return result


__all__ = [
    "G10HFinalizeToken",
    "G10HQueryGuard",
    "G10HQueryLedger",
    "QueryCategory",
    "QueryStop",
]
