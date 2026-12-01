"""Representation-neutral logical contract shared by Reference and M2."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Iterable, Literal


EventKind = Literal["EXIT", "ENTRY"]


class ContractViolation(ValueError):
    """A caller error, distinct from an ordinary infeasible proposal."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, order=True, slots=True)
class LogicalAssignment:
    """One block's logical decision variables.

    The half-open residence interval is ``[entry, exit)``.  Geometry and cache
    objects are intentionally absent so the same state can be evaluated by all
    representations and checking implementations.
    """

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
        if self.block_id < 0:
            raise ValueError("block_id must be nonnegative")
        if self.bay_id < 0:
            raise ValueError("bay_id must be nonnegative")
        if self.orientation_index < 0:
            raise ValueError("orientation_index must be nonnegative")
        if self.entry < 0:
            raise ValueError("entry must be nonnegative")
        if self.entry >= self.exit:
            raise ValueError("entry must be strictly earlier than exit")

    def as_record(self) -> dict[str, int]:
        return {
            "block_id": self.block_id,
            "bay_id": self.bay_id,
            "x": self.x,
            "y": self.y,
            "orientation_index": self.orientation_index,
            "entry": self.entry,
            "exit": self.exit,
        }


@dataclass(frozen=True, slots=True)
class Proposal:
    """A proposed complete replacement of one block's logical assignment."""

    block_id: int
    bay_id: int
    x: int
    y: int
    orientation_index: int
    entry: int
    exit: int

    def to_assignment(self) -> LogicalAssignment:
        return LogicalAssignment(
            block_id=self.block_id,
            bay_id=self.bay_id,
            x=self.x,
            y=self.y,
            orientation_index=self.orientation_index,
            entry=self.entry,
            exit=self.exit,
        )


@dataclass(frozen=True, slots=True)
class LogicalState:
    """Canonical, representation-neutral state sorted by block ID."""

    assignments: tuple[LogicalAssignment, ...] = ()

    def __post_init__(self) -> None:
        canonical = tuple(sorted(self.assignments, key=lambda a: a.block_id))
        ids = tuple(a.block_id for a in canonical)
        if len(ids) != len(set(ids)):
            raise ValueError("a logical state cannot contain a block more than once")
        if self.assignments != canonical:
            object.__setattr__(self, "assignments", canonical)

    @classmethod
    def from_iterable(cls, assignments: Iterable[LogicalAssignment]) -> "LogicalState":
        return cls(tuple(assignments))

    def get(self, block_id: int) -> LogicalAssignment | None:
        for assignment in self.assignments:
            if assignment.block_id == block_id:
                return assignment
        return None

    def without(self, block_id: int) -> "LogicalState":
        return LogicalState(tuple(a for a in self.assignments if a.block_id != block_id))

    def with_assignment(self, assignment: LogicalAssignment) -> "LogicalState":
        base = self.without(assignment.block_id)
        return LogicalState(base.assignments + (assignment,))

    def canonical_bytes(self) -> bytes:
        payload = [assignment.as_record() for assignment in self.assignments]
        return json.dumps(
            payload,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")

    def digest(self) -> str:
        return sha256(self.canonical_bytes()).hexdigest()


@dataclass(frozen=True, slots=True)
class EventOrder:
    """One deterministic same-day operation order for one bay.

    Canonical ordering is date, EXIT before ENTRY, and bay ID.  ``block_ids``
    contains every mover of that kind in the accepted post-state exactly once.
    """

    date: int
    bay_id: int
    kind: EventKind
    block_ids: tuple[int, ...]

    def __post_init__(self) -> None:
        if type(self.date) is not int or self.date < 0:
            raise ValueError("date must be a nonnegative int")
        if type(self.bay_id) is not int or self.bay_id < 0:
            raise ValueError("bay_id must be a nonnegative int")
        if self.kind not in ("EXIT", "ENTRY"):
            raise ValueError("kind must be EXIT or ENTRY")
        if not self.block_ids:
            raise ValueError("an event order must contain at least one block")
        if any(type(block_id) is not int or block_id < 0 for block_id in self.block_ids):
            raise ValueError("block_ids must be nonnegative ints")
        if len(self.block_ids) != len(set(self.block_ids)):
            raise ValueError("an event order cannot repeat a block")

    def sort_key(self) -> tuple[int, int, int]:
        return (self.date, 0 if self.kind == "EXIT" else 1, self.bay_id)


@dataclass(frozen=True, slots=True)
class RasterEvalResult:
    """Complete observable result required to compare Reference and M2.

    Orders cover every operation in the entire accepted post-state, not only
    the proposal's two endpoint events.
    """

    accepted: bool
    orders: tuple[EventOrder, ...]
    post_state: LogicalState | None
    reject_code: str | None = None

    def __post_init__(self) -> None:
        canonical_orders = tuple(sorted(self.orders, key=EventOrder.sort_key))
        if self.orders != canonical_orders:
            raise ValueError("orders must use date, EXIT-before-ENTRY, bay ordering")
        order_keys = tuple((o.date, o.bay_id, o.kind) for o in self.orders)
        if len(order_keys) != len(set(order_keys)):
            raise ValueError("orders cannot repeat a date-bay-kind group")
        if self.accepted:
            if self.post_state is None:
                raise ValueError("an accepted result must include post_state")
            if self.reject_code is not None:
                raise ValueError("an accepted result cannot include reject_code")
            expected: dict[tuple[int, int, EventKind], set[int]] = {}
            for assignment in self.post_state.assignments:
                expected.setdefault(
                    (assignment.exit, assignment.bay_id, "EXIT"), set()
                ).add(assignment.block_id)
                expected.setdefault(
                    (assignment.entry, assignment.bay_id, "ENTRY"), set()
                ).add(assignment.block_id)
            observed = {
                (order.date, order.bay_id, order.kind): set(order.block_ids)
                for order in self.orders
            }
            if observed != expected:
                raise ValueError(
                    "accepted orders must cover every post-state ENTRY and EXIT "
                    "event exactly once"
                )
        else:
            if self.post_state is not None:
                raise ValueError("a rejected result cannot include post_state")
            if not self.reject_code:
                raise ValueError("a rejected result must include reject_code")
            if self.orders:
                raise ValueError("a rejected result cannot include operation orders")

    @classmethod
    def accepted_result(
        cls, post_state: LogicalState, orders: Iterable[EventOrder]
    ) -> "RasterEvalResult":
        canonical = tuple(sorted(tuple(orders), key=EventOrder.sort_key))
        return cls(True, canonical, post_state, None)

    @classmethod
    def rejected_result(cls, reject_code: str) -> "RasterEvalResult":
        return cls(False, (), None, reject_code)

    @property
    def exit_orders(self) -> tuple[tuple[int, int, tuple[int, ...]], ...]:
        """Compatibility view; new code should consume named ``EventOrder`` records."""

        return tuple(
            (order.date, order.bay_id, order.block_ids)
            for order in self.orders
            if order.kind == "EXIT"
        )

    @property
    def entry_orders(self) -> tuple[tuple[int, int, tuple[int, ...]], ...]:
        """Compatibility view; new code should consume named ``EventOrder`` records."""

        return tuple(
            (order.date, order.bay_id, order.block_ids)
            for order in self.orders
            if order.kind == "ENTRY"
        )

