"""Independent scalar-cell and exhaustive-permutation oracle for G1.

This module deliberately does not import ``masks.py``, ``same_day.py`` or
``reference.py``.  Polygon cells are obtained with the audit program's
independent clipping rasterizer, and same-day orders are found by enumerating
every permutation.  It is intentionally slow and is restricted to microcases.
"""

from __future__ import annotations

from collections import defaultdict
from itertools import permutations

from audit_raster_shapes import as_fraction, normalize_rings, rasterize_clip

from .contract import (
    ContractViolation,
    EventOrder,
    LogicalAssignment,
    LogicalState,
    Proposal,
    RasterEvalResult,
)


Cell = tuple[int, int]
BandMask = frozenset[Cell]


def _intersects(first: BandMask, second: BandMask) -> bool:
    """Scalar membership implementation, independent of set intersection APIs."""

    if len(first) > len(second):
        first, second = second, first
    return any(cell in second for cell in first)


class ScalarPermutationOracle:
    """Very small-state oracle for the canonical raster predicate."""

    def __init__(self, problem: dict, representation: str, cells_per_meter: int = 2):
        if representation not in ("full", "merge"):
            raise ValueError("representation must be 'full' or 'merge'")
        if cells_per_meter != 2:
            raise ValueError("the frozen experiment grid requires R=2 cells/m")
        self.problem = problem
        self.representation = representation
        self.r = cells_per_meter
        self.full_band_count = max(
            len(orientation["layers"])
            for block in problem["blocks"]
            for orientation in block["shape"]
        )

    def _nonspatial_code(self, assignment: LogicalAssignment) -> str | None:
        if not (0 <= assignment.block_id < len(self.problem["blocks"])):
            return "INVALID_BLOCK"
        if not (0 <= assignment.bay_id < len(self.problem["bays"])):
            return "INVALID_BAY"
        block = self.problem["blocks"][assignment.block_id]
        if not (0 <= assignment.orientation_index < len(block["shape"])):
            return "INVALID_ORIENTATION"
        if assignment.entry < int(block["release_time"]):
            return "RELEASE_DATE"
        if assignment.exit - assignment.entry < int(block["processing_time"]):
            return "PROCESSING_TIME"
        return None

    def _local_masks(self, assignment: LogicalAssignment) -> tuple[BandMask, ...]:
        orientation = self.problem["blocks"][assignment.block_id]["shape"][
            assignment.orientation_index
        ]
        layers = orientation["layers"]
        ref = (as_fraction(layers[0][0][0]), as_fraction(layers[0][0][1]))
        full: list[BandMask] = []
        for layer in layers:
            floating, exact = normalize_rings(layer, ref)
            full.append(rasterize_clip(floating, exact, self.r))
        if self.representation == "full":
            return tuple(full) + (frozenset(),) * (self.full_band_count - len(full))
        if self.full_band_count == 1:
            return (full[0],)
        upper = frozenset().union(*full[1:]) if len(full) > 1 else frozenset()
        return (full[0], upper)

    def _shifted_masks(self, assignment: LogicalAssignment) -> tuple[BandMask, ...]:
        du, dv = assignment.x * self.r, assignment.y * self.r
        return tuple(
            frozenset((u + du, v + dv) for u, v in mask)
            for mask in self._local_masks(assignment)
        )

    @staticmethod
    def _same_level_overlap(
        first: tuple[BandMask, ...], second: tuple[BandMask, ...]
    ) -> bool:
        if len(first) != len(second):
            raise AssertionError("oracle masks do not share a global band count")
        return any(_intersects(first[h], second[h]) for h in range(len(first)))

    @staticmethod
    def _blocked(
        moving: tuple[BandMask, ...], resident: tuple[BandMask, ...]
    ) -> bool:
        if len(moving) != len(resident):
            raise AssertionError("oracle masks do not share a global band count")
        for lower in range(len(moving)):
            for higher in range(lower, len(resident)):
                if _intersects(moving[lower], resident[higher]):
                    return True
        return False

    def _permutation_order(
        self,
        movers: tuple[int, ...],
        survivors: tuple[int, ...],
        shifted: dict[int, tuple[BandMask, ...]],
        kind: str,
    ) -> tuple[int, ...] | None:
        """Return the lexicographically first executable permutation."""

        for order in permutations(sorted(movers)):
            residents = set(survivors)
            if kind == "exit":
                residents.update(movers)
                feasible = True
                for moving_id in order:
                    residents.remove(moving_id)
                    if any(
                        self._blocked(shifted[moving_id], shifted[resident_id])
                        for resident_id in sorted(residents)
                    ):
                        feasible = False
                        break
            else:
                feasible = True
                for moving_id in order:
                    if any(
                        self._blocked(shifted[moving_id], shifted[resident_id])
                        for resident_id in sorted(residents)
                    ):
                        feasible = False
                        break
                    residents.add(moving_id)
            if feasible:
                return tuple(order)
        return None

    def validate_base(self, state: LogicalState) -> None:
        """Independently verify the base-state precondition for G1 cases."""

        assignments = state.assignments
        for assignment in assignments:
            code = self._nonspatial_code(assignment)
            if code is not None:
                raise ContractViolation(
                    "BASE_STATE_NOT_VALIDATED",
                    f"base block {assignment.block_id}: {code}",
                )
        shifted = {
            assignment.block_id: self._shifted_masks(assignment)
            for assignment in assignments
        }
        for assignment in assignments:
            bay = self.problem["bays"][assignment.bay_id]
            width_cells = int(bay["width"]) * self.r
            height_cells = int(bay["height"]) * self.r
            if any(
                not (0 <= u < width_cells and 0 <= v < height_cells)
                for mask in shifted[assignment.block_id]
                for u, v in mask
            ):
                raise ContractViolation(
                    "BASE_STATE_NOT_VALIDATED",
                    f"base block {assignment.block_id} violates C0",
                )
        for left_index, left in enumerate(assignments):
            for right in assignments[left_index + 1 :]:
                if left.bay_id != right.bay_id:
                    continue
                if left.entry >= right.exit or right.entry >= left.exit:
                    continue
                if self._same_level_overlap(
                    shifted[left.block_id], shifted[right.block_id]
                ):
                    raise ContractViolation(
                        "BASE_STATE_NOT_VALIDATED",
                        f"base blocks {left.block_id} and {right.block_id} violate C1",
                    )

        operations: dict[tuple[int, int], dict[str, list[int]]] = defaultdict(
            lambda: {"exit": [], "entry": []}
        )
        for assignment in assignments:
            operations[(assignment.exit, assignment.bay_id)]["exit"].append(
                assignment.block_id
            )
            operations[(assignment.entry, assignment.bay_id)]["entry"].append(
                assignment.block_id
            )
        for date, bay_id in sorted(operations):
            for kind in ("exit", "entry"):
                movers = tuple(sorted(operations[(date, bay_id)][kind]))
                if not movers:
                    continue
                survivors = tuple(
                    sorted(
                        assignment.block_id
                        for assignment in assignments
                        if assignment.bay_id == bay_id
                        and assignment.entry < date < assignment.exit
                    )
                )
                if self._permutation_order(movers, survivors, shifted, kind) is None:
                    raise ContractViolation(
                        "BASE_STATE_NOT_VALIDATED",
                        f"base event {(date, bay_id, kind)} violates C2",
                    )

    def evaluate(self, state: LogicalState, proposal: Proposal) -> RasterEvalResult:
        if state.get(proposal.block_id) is not None:
            raise ContractViolation(
                "CANDIDATE_ALREADY_PRESENT",
                "oracle requires a base state without the proposal block",
            )
        try:
            candidate = proposal.to_assignment()
        except (TypeError, ValueError) as exc:
            raise ContractViolation("INVALID_PROPOSAL", str(exc)) from exc
        self.validate_base(state)
        proposed = state.with_assignment(candidate)
        assignments = proposed.assignments

        for assignment in assignments:
            code = self._nonspatial_code(assignment)
            if code is not None:
                raise ContractViolation(
                    "NONSPATIAL_PRECONDITION_FAILED",
                    f"block {assignment.block_id}: {code}",
                )

        shifted = {
            assignment.block_id: self._shifted_masks(assignment)
            for assignment in assignments
        }

        for assignment in assignments:
            bay = self.problem["bays"][assignment.bay_id]
            width_cells = int(bay["width"]) * self.r
            height_cells = int(bay["height"]) * self.r
            if any(
                not (0 <= u < width_cells and 0 <= v < height_cells)
                for mask in shifted[assignment.block_id]
                for u, v in mask
            ):
                return RasterEvalResult.rejected_result("C0_OUTSIDE_BAY")

        for left_index, left in enumerate(assignments):
            for right in assignments[left_index + 1 :]:
                if left.bay_id != right.bay_id:
                    continue
                if left.entry >= right.exit or right.entry >= left.exit:
                    continue
                if self._same_level_overlap(shifted[left.block_id], shifted[right.block_id]):
                    return RasterEvalResult.rejected_result("C1_OVERLAP")

        operations: dict[tuple[int, int], dict[str, list[int]]] = defaultdict(
            lambda: {"exit": [], "entry": []}
        )
        for assignment in assignments:
            operations[(assignment.exit, assignment.bay_id)]["exit"].append(
                assignment.block_id
            )
            operations[(assignment.entry, assignment.bay_id)]["entry"].append(
                assignment.block_id
            )

        # Apply the canonical C2 priority before endpoint graph failures.
        for (date, bay_id), groups in sorted(operations.items()):
            if bay_id != candidate.bay_id or not (
                candidate.entry < date < candidate.exit
            ):
                continue
            for kind in ("exit", "entry"):
                if any(
                    self._blocked(shifted[moving_id], shifted[candidate.block_id])
                    for moving_id in groups[kind]
                ):
                    return RasterEvalResult.rejected_result("C2_MID_EVENT_BLOCKED")

        orders: list[EventOrder] = []
        event_outcomes: dict[
            tuple[int, int, str], tuple[tuple[int, ...] | None, bool]
        ] = {}
        event_keys = sorted(
            (date, 0 if kind == "exit" else 1, bay_id, kind)
            for date, bay_id in operations
            for kind in ("exit", "entry")
            if operations[(date, bay_id)][kind]
        )
        for date, _, bay_id, kind in event_keys:
            groups = operations[(date, bay_id)]
            movers = tuple(sorted(groups[kind]))
            survivors = tuple(
                sorted(
                    assignment.block_id
                    for assignment in assignments
                    if assignment.bay_id == bay_id
                    and assignment.entry < date < assignment.exit
                )
            )
            order = self._permutation_order(movers, survivors, shifted, kind)
            survivor_blocked = any(
                self._blocked(shifted[moving_id], shifted[resident_id])
                for moving_id in movers
                for resident_id in survivors
            )
            event_outcomes[(date, bay_id, kind)] = (order, survivor_blocked)
            if order is not None:
                orders.append(EventOrder(date, bay_id, kind.upper(), order))

        # Reject-code priority is semantic, not chronological.  In particular,
        # a candidate blocked by the same survivor at both endpoints must report
        # the EXIT failure even though ENTRY occurs first in time.
        for kind, label in (("exit", "EXIT"), ("entry", "ENTRY")):
            date = candidate.exit if kind == "exit" else candidate.entry
            order, survivor_blocked = event_outcomes[(date, candidate.bay_id, kind)]
            if order is None:
                suffix = "SURVIVOR_BLOCKED" if survivor_blocked else "CYCLE"
                return RasterEvalResult.rejected_result(f"C2_{label}_{suffix}")

        unexpected = [
            key for key, (order, _) in event_outcomes.items() if order is None
        ]
        if unexpected:
            raise ContractViolation(
                "BASE_STATE_NOT_VALIDATED",
                f"proposal-independent C2 violation remained at {sorted(unexpected)[0]}",
            )

        return RasterEvalResult.accepted_result(proposed, orders)

