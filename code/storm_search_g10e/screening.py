"""Outcome-free candidate-delta raster predicates for G10E screening.

The Full base is validated once by the canonical Reference implementation.
For each proposed anchor this module then evaluates exactly the constraints
whose truth value can change because the candidate is added.  This is crucial
for the Merge control: a Full trajectory can already contain unrelated
resident/resident Merge violations, which must not disqualify a candidate
anchor merely because the baseline representation is coarser.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Iterable, Literal, Sequence

from storm_core.masks import (
    MaskFactory,
    Representation,
    same_level_overlap,
    vertical_move_blocked,
)
from storm_search.model import Assignment

from .audit import G10EQueryGuard
from .model import Cell, CrossLayerWitness, DeltaPredicateResult


EventKind = Literal["exit", "entry"]


def _overlap(left: Assignment, right: Assignment) -> bool:
    return left.entry < right.exit and right.entry < left.exit


def _candidate_in_cycle(
    candidate_id: int, nodes: Sequence[int], edges: Iterable[tuple[int, int]]
) -> bool:
    """Return whether one directed cycle contains ``candidate_id``."""

    outgoing: dict[int, set[int]] = {node: set() for node in nodes}
    incoming: dict[int, set[int]] = {node: set() for node in nodes}
    for source, target in edges:
        outgoing[source].add(target)
        incoming[target].add(source)

    def reachable(graph: dict[int, set[int]]) -> set[int]:
        seen: set[int] = set()
        pending = list(graph[candidate_id])
        while pending:
            node = pending.pop()
            if node in seen:
                continue
            seen.add(node)
            pending.extend(graph[node].difference(seen))
        return seen

    return bool(reachable(outgoing).intersection(reachable(incoming)))


class CandidateDeltaPredicate:
    """Check candidate-involving C0/C1/C2 while ignoring unrelated base faults."""

    def __init__(
        self,
        *,
        mask_factory: MaskFactory,
        state: Sequence[Assignment],
    ) -> None:
        canonical = tuple(sorted(state, key=lambda item: item.block_id))
        ids = tuple(item.block_id for item in canonical)
        if len(ids) != len(set(ids)):
            raise ValueError("candidate-delta state repeats a block")
        self.masks = mask_factory
        self.state = canonical
        self._ids = frozenset(ids)
        self._placements: dict[
            tuple[Representation, int], tuple[frozenset[tuple[int, int]], ...]
        ] = {}

    def _placement(
        self, representation: Representation, assignment: Assignment
    ) -> tuple[frozenset[tuple[int, int]], ...]:
        key = (representation, assignment.block_id)
        cached = self._placements.get(key)
        if cached is not None:
            return cached
        placed = self.masks.for_assignment(representation, assignment)
        # Residents are immutable.  Candidate placements are not cached under
        # the block ID because many anchors are screened for that same block.
        if assignment.block_id in self._ids:
            self._placements[key] = placed
        return placed

    def _same_bay(self, candidate: Assignment) -> tuple[Assignment, ...]:
        return tuple(item for item in self.state if item.bay_id == candidate.bay_id)

    @staticmethod
    def _event_date(assignment: Assignment, kind: EventKind) -> int:
        return assignment.exit if kind == "exit" else assignment.entry

    def _candidate_event_result(
        self,
        *,
        representation: Representation,
        candidate: Assignment,
        kind: EventKind,
        placements: dict[int, tuple[frozenset[tuple[int, int]], ...]],
    ) -> str | None:
        date = self._event_date(candidate, kind)
        residents = self._same_bay(candidate)
        movers = tuple(
            sorted(
                (
                    candidate,
                    *(
                        item
                        for item in residents
                        if self._event_date(item, kind) == date
                    ),
                ),
                key=lambda item: item.block_id,
            )
        )
        survivors = tuple(
            item for item in residents if item.entry < date < item.exit
        )
        candidate_mask = placements[candidate.block_id]

        # Only a survivor blocker of the candidate is new at its own event.
        if any(
            vertical_move_blocked(candidate_mask, placements[item.block_id])
            for item in survivors
        ):
            return f"C2_{kind.upper()}_SURVIVOR_BLOCKED"

        # Base/base edges are retained to detect a newly formed cycle, but a
        # pre-existing base-only cycle is deliberately ignored.  Since adding
        # the candidate cannot alter a base/base edge, every new cycle must
        # contain the candidate node.
        edges: set[tuple[int, int]] = set()
        for moving in movers:
            for resident in movers:
                if moving.block_id == resident.block_id:
                    continue
                if not vertical_move_blocked(
                    placements[moving.block_id], placements[resident.block_id]
                ):
                    continue
                if kind == "exit":
                    edges.add((resident.block_id, moving.block_id))
                else:
                    edges.add((moving.block_id, resident.block_id))
        node_ids = tuple(item.block_id for item in movers)
        if _candidate_in_cycle(candidate.block_id, node_ids, edges):
            return f"C2_{kind.upper()}_CYCLE"
        return None

    def evaluate(
        self, representation: Representation, candidate: Assignment
    ) -> DeltaPredicateResult:
        """Evaluate all and only constraints that can involve ``candidate``."""

        if representation not in ("full", "merge"):
            raise ValueError("representation must be full or merge")
        if candidate.block_id in self._ids:
            raise ValueError("candidate block must be absent from the base state")
        if not (0 <= candidate.block_id < len(self.masks.problem["blocks"])):
            raise ValueError("candidate block is outside the problem")
        if not (0 <= candidate.bay_id < len(self.masks.problem["bays"])):
            raise ValueError("candidate bay is outside the problem")
        block = self.masks.problem["blocks"][candidate.block_id]
        if not (0 <= candidate.orientation_index < len(block["shape"])):
            raise ValueError("candidate orientation is outside the problem")
        if candidate.entry < int(block["release_time"]):
            raise ValueError("candidate violates its release date")
        if candidate.exit - candidate.entry < int(block["processing_time"]):
            raise ValueError("candidate violates its processing time")

        if not self.masks.fits_bay(representation, candidate):
            return DeltaPredicateResult(False, "C0_OUTSIDE_BAY")

        candidate_mask = self.masks.for_assignment(representation, candidate)
        residents = self._same_bay(candidate)
        placements = {
            item.block_id: self._placement(representation, item)
            for item in residents
        }
        placements[candidate.block_id] = candidate_mask

        for resident in residents:
            if not _overlap(candidate, resident):
                continue
            if same_level_overlap(candidate_mask, placements[resident.block_id]):
                return DeltaPredicateResult(False, "C1_OVERLAP")

        # Candidate as an internal-date survivor.  A mover blocked by the new
        # survivor is precisely the candidate-related mid-event violation.
        events: dict[tuple[int, EventKind], set[int]] = defaultdict(set)
        for resident in residents:
            if candidate.entry < resident.exit < candidate.exit:
                events[(resident.exit, "exit")].add(resident.block_id)
            if candidate.entry < resident.entry < candidate.exit:
                events[(resident.entry, "entry")].add(resident.block_id)
        for (_, _), mover_ids in sorted(
            events.items(), key=lambda item: (item[0][0], 0 if item[0][1] == "exit" else 1)
        ):
            if any(
                vertical_move_blocked(placements[mover], candidate_mask)
                for mover in sorted(mover_ids)
            ):
                return DeltaPredicateResult(False, "C2_MID_EVENT_BLOCKED")

        for kind in ("exit", "entry"):
            code = self._candidate_event_result(
                representation=representation,
                candidate=candidate,
                kind=kind,
                placements=placements,
            )
            if code is not None:
                return DeltaPredicateResult(False, code)
        return DeltaPredicateResult(True)

    def cross_layer_witness(
        self, candidate: Assignment
    ) -> CrossLayerWitness | None:
        """Return the canonical symmetric witness for a Merge-only C1 overlap."""

        candidate_merge = self.masks.for_assignment("merge", candidate)
        if len(candidate_merge) < 2:
            return None
        candidate_full = self.masks.for_assignment("full", candidate)
        records: list[
            tuple[
                tuple[int, ...],
                Cell,
                int,
                int,
                CrossLayerWitness,
            ]
        ] = []
        for resident in self._same_bay(candidate):
            if not _overlap(candidate, resident):
                continue
            resident_merge = self._placement("merge", resident)
            if len(resident_merge) < 2:
                continue
            intersection = candidate_merge[1].intersection(resident_merge[1])
            if not intersection:
                continue
            resident_full = self._placement("full", resident)
            for cell in sorted(intersection):
                candidate_layers = tuple(
                    h
                    for h in range(1, len(candidate_full))
                    if cell in candidate_full[h]
                )
                resident_layers = tuple(
                    h
                    for h in range(1, len(resident_full))
                    if cell in resident_full[h]
                )
                for candidate_layer in candidate_layers:
                    for resident_layer in resident_layers:
                        if candidate_layer == resident_layer:
                            continue
                        witness = CrossLayerWitness(
                            resident.canonical_tuple(),
                            candidate_layer,
                            resident_layer,
                            (
                                cell[0] - candidate.x * self.masks.r,
                                cell[1] - candidate.y * self.masks.r,
                            ),
                            (
                                cell[0] - resident.x * self.masks.r,
                                cell[1] - resident.y * self.masks.r,
                            ),
                            cell,
                        )
                        records.append(
                            (
                                resident.canonical_tuple(),
                                cell,
                                candidate_layer,
                                resident_layer,
                                witness,
                            )
                        )
        if not records:
            return None
        records.sort(key=lambda item: item[:-1])
        return records[0][-1]


def verify_cross_layer_witness(
    *,
    mask_factory: MaskFactory,
    state: Sequence[Assignment],
    candidate: Assignment,
    witness: CrossLayerWitness,
    recheck_predicates: bool = True,
    query_guard: G10EQueryGuard | None = None,
) -> None:
    """Recheck a serialized witness without invoking the planner."""

    matches = [
        item
        for item in state
        if item.canonical_tuple() == witness.resident_assignment
    ]
    if len(matches) != 1:
        raise ValueError("witness resident is absent or ambiguous")
    resident = matches[0]
    if resident.block_id == candidate.block_id:
        raise ValueError("candidate cannot witness against itself")
    if resident.bay_id != candidate.bay_id or not _overlap(candidate, resident):
        raise ValueError("witness resident is not an overlapping same-bay block")
    hc = witness.candidate_physical_layer
    hr = witness.resident_physical_layer
    candidate_local = mask_factory.local(
        candidate.block_id, candidate.orientation_index
    ).full
    resident_local = mask_factory.local(
        resident.block_id, resident.orientation_index
    ).full
    if not (0 < hc < len(candidate_local)) or not (0 < hr < len(resident_local)):
        raise ValueError("witness physical layer is outside the mask catalog")
    if witness.candidate_local_cell not in candidate_local[hc]:
        raise ValueError("candidate local cell is absent at the recorded layer")
    if witness.resident_local_cell not in resident_local[hr]:
        raise ValueError("resident local cell is absent at the recorded layer")
    candidate_global = (
        witness.candidate_local_cell[0] + candidate.x * mask_factory.r,
        witness.candidate_local_cell[1] + candidate.y * mask_factory.r,
    )
    resident_global = (
        witness.resident_local_cell[0] + resident.x * mask_factory.r,
        witness.resident_local_cell[1] + resident.y * mask_factory.r,
    )
    if not candidate_global == resident_global == witness.aligned_global_cell:
        raise ValueError("witness local cells do not align globally")
    if recheck_predicates:
        delta = CandidateDeltaPredicate(mask_factory=mask_factory, state=state)
        full = (
            delta.evaluate("full", candidate)
            if query_guard is None
            else query_guard.call(
                "screen_full", lambda: delta.evaluate("full", candidate)
            )
        )
        if not full.accepted:
            raise ValueError("witness candidate is not Full-feasible")
        merge = (
            delta.evaluate("merge", candidate)
            if query_guard is None
            else query_guard.call(
                "screen_candidate_merge",
                lambda: delta.evaluate("merge", candidate),
            )
        )
        if merge.accepted or merge.reject_code != "C1_OVERLAP":
            raise ValueError("witness candidate is not rejected by Merge C1")


__all__ = ["CandidateDeltaPredicate", "verify_cross_layer_witness"]
