"""Deterministic same-day EXIT and ENTRY ordering from blocker relations."""

from __future__ import annotations

from dataclasses import dataclass
import heapq
from typing import Callable, Iterable, Literal


GroupKind = Literal["exit", "entry"]
BlockerPredicate = Callable[[int, int], bool]


@dataclass(frozen=True, slots=True)
class GroupOrderResult:
    feasible: bool
    order: tuple[int, ...]
    edges: tuple[tuple[int, int], ...]
    survivor_blockers: tuple[tuple[int, int], ...]
    unresolved_nodes: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class SameDayOrderResult:
    feasible: bool
    exit_result: GroupOrderResult
    entry_result: GroupOrderResult

    @property
    def operation_order(self) -> tuple[tuple[str, int], ...]:
        if not self.feasible:
            return ()
        return tuple(("EXIT", block_id) for block_id in self.exit_result.order) + tuple(
            ("ENTRY", block_id) for block_id in self.entry_result.order
        )


def _unique_sorted(values: Iterable[int], name: str) -> tuple[int, ...]:
    result = tuple(sorted(values))
    if len(result) != len(set(result)):
        raise ValueError(f"{name} contains duplicate block IDs")
    if any(type(value) is not int or value < 0 for value in result):
        raise ValueError(f"{name} must contain nonnegative integer block IDs")
    return result


def derive_group_order(
    movers: Iterable[int],
    survivors: Iterable[int],
    blocked_by: BlockerPredicate,
    kind: GroupKind,
) -> GroupOrderResult:
    """Return the deterministic feasible order for one same-day operation group.

    ``blocked_by(i, k)`` is true when moving block ``i`` cannot move while
    resident block ``k`` is present.  For EXIT, a moving blocker ``k`` must be
    removed before ``i`` (edge ``k -> i``).  For ENTRY, ``i`` must enter before
    moving blocker ``k`` (edge ``i -> k``).  A survivor blocker makes the group
    infeasible immediately.
    """

    if kind not in ("exit", "entry"):
        raise ValueError("kind must be 'exit' or 'entry'")

    mover_ids = _unique_sorted(movers, "movers")
    survivor_ids = _unique_sorted(survivors, "survivors")
    overlap = set(mover_ids).intersection(survivor_ids)
    if overlap:
        raise ValueError(f"movers and survivors overlap: {sorted(overlap)}")

    survivor_blockers = tuple(
        (moving, resident)
        for moving in mover_ids
        for resident in survivor_ids
        if blocked_by(moving, resident)
    )
    if survivor_blockers:
        return GroupOrderResult(
            feasible=False,
            order=(),
            edges=(),
            survivor_blockers=survivor_blockers,
            unresolved_nodes=(),
        )

    edge_set: set[tuple[int, int]] = set()
    for moving in mover_ids:
        for resident in mover_ids:
            if moving == resident or not blocked_by(moving, resident):
                continue
            edge_set.add((resident, moving) if kind == "exit" else (moving, resident))

    edges = tuple(sorted(edge_set))
    outgoing: dict[int, list[int]] = {block_id: [] for block_id in mover_ids}
    indegree = {block_id: 0 for block_id in mover_ids}
    for source, target in edges:
        outgoing[source].append(target)
        indegree[target] += 1
    for targets in outgoing.values():
        targets.sort()

    ready = [block_id for block_id in mover_ids if indegree[block_id] == 0]
    heapq.heapify(ready)
    order: list[int] = []
    while ready:
        source = heapq.heappop(ready)
        order.append(source)
        for target in outgoing[source]:
            indegree[target] -= 1
            if indegree[target] == 0:
                heapq.heappush(ready, target)

    if len(order) != len(mover_ids):
        unresolved = tuple(sorted(block_id for block_id, degree in indegree.items() if degree > 0))
        return GroupOrderResult(
            feasible=False,
            order=(),
            edges=edges,
            survivor_blockers=(),
            unresolved_nodes=unresolved,
        )

    return GroupOrderResult(
        feasible=True,
        order=tuple(order),
        edges=edges,
        survivor_blockers=(),
        unresolved_nodes=(),
    )


def derive_same_day_order(
    exiters: Iterable[int],
    exit_survivors: Iterable[int],
    entrants: Iterable[int],
    entry_survivors: Iterable[int],
    blocked_by: BlockerPredicate,
) -> SameDayOrderResult:
    """Derive all EXIT operations first and then all ENTRY operations."""

    exit_result = derive_group_order(exiters, exit_survivors, blocked_by, "exit")
    if not exit_result.feasible:
        empty_entry = GroupOrderResult(True, (), (), (), ())
        return SameDayOrderResult(False, exit_result, empty_entry)

    entry_result = derive_group_order(entrants, entry_survivors, blocked_by, "entry")
    return SameDayOrderResult(entry_result.feasible, exit_result, entry_result)

