"""Whole-state Boolean Reference implementation of the canonical raster predicate."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json

import numpy as np

from .contract import (
    ContractViolation,
    EventOrder,
    LogicalAssignment,
    LogicalState,
    Proposal,
    RasterEvalResult,
)
from .masks import MaskFactory, Representation
from .same_day import GroupOrderResult, derive_group_order


@dataclass(frozen=True, slots=True)
class DensePlacement:
    """One assignment rebuilt as bay-local dense Boolean band arrays."""

    bands: np.ndarray
    fits_bay: bool

    def __post_init__(self) -> None:
        if self.bands.dtype != np.bool_ or self.bands.ndim != 3:
            raise TypeError("bands must be a three-dimensional Boolean array")


def _dense_same_level_overlap(first: DensePlacement, second: DensePlacement) -> bool:
    """Evaluate C1 using only dense Boolean-array operations."""

    if first.bands.shape != second.bands.shape:
        raise ValueError("dense placements must share band and bay dimensions")
    return bool(np.logical_and(first.bands, second.bands).any())


def _dense_vertical_move_blocked(
    moving: DensePlacement, resident: DensePlacement
) -> bool:
    """Evaluate C2 with the frozen lower-or-equal-to-higher band rule."""

    if moving.bands.shape != resident.bands.shape:
        raise ValueError("dense placements must share band and bay dimensions")
    band_count = moving.bands.shape[0]
    return any(
        bool(np.logical_and(moving.bands[lower], resident.bands[higher]).any())
        for lower in range(band_count)
        for higher in range(lower, band_count)
    )


class ReferenceEvaluator:
    """Rebuild dense Boolean masks and all event graphs for every proposal.

    This implementation favors transparency over speed. It is the algorithmic
    Reference used in P1 and the baseline for P3 equivalence.  The immutable
    local raster catalog is shared with other implementations, but translated
    masks, dense bay arrays and event graphs are rebuilt for every call.  This
    class intentionally does not consume ``MaskFactory.shifted`` or the sparse
    set-intersection helpers used elsewhere.
    """

    backend_name = "dense_boolean_whole_rebuild"
    __slots__ = (
        "_problem",
        "_representation",
        "_masks",
        "_problem_sha256",
        "_raster_config_sha256",
        "_mask_catalog_sha256",
        "_context_sha256",
        "_sealed",
    )

    def __init__(
        self,
        problem: dict,
        representation: Representation,
        *,
        mask_factory: MaskFactory | None = None,
    ):
        if representation not in ("full", "merge"):
            raise ValueError("representation must be 'full' or 'merge'")
        masks = mask_factory if mask_factory is not None else MaskFactory(problem)
        if mask_factory is not None:
            supplied = json.dumps(
                problem, ensure_ascii=True, sort_keys=True, separators=(",", ":")
            ).encode("ascii")
            if supplied != masks.problem_canonical_bytes:
                raise ContractViolation(
                    "CONTEXT_CHANGED", "problem and supplied mask catalog differ"
                )
        self._problem = masks.problem
        self._representation = representation
        self._masks = masks
        (
            self._problem_sha256,
            self._raster_config_sha256,
            self._mask_catalog_sha256,
            self._context_sha256,
        ) = self._build_context_hashes()
        object.__setattr__(self, "_sealed", True)

    def __setattr__(self, name: str, value) -> None:
        if getattr(self, "_sealed", False):
            raise AttributeError("ReferenceEvaluator context is immutable")
        object.__setattr__(self, name, value)

    @property
    def problem(self):
        return self._problem

    @property
    def representation(self) -> Representation:
        return self._representation

    @property
    def masks(self) -> MaskFactory:
        return self._masks

    @property
    def problem_sha256(self) -> str:
        return self._problem_sha256

    @property
    def raster_config_sha256(self) -> str:
        return self._raster_config_sha256

    @property
    def mask_catalog_sha256(self) -> str:
        return self._mask_catalog_sha256

    @property
    def context_sha256(self) -> str:
        return self._context_sha256

    def _build_context_hashes(self) -> tuple[str, str, str, str]:
        """Hash the immutable context once, before any timed evaluation."""

        problem_sha256 = sha256(self._canonical_problem_bytes()).hexdigest()
        raster_config = {
            "cells_per_meter": self.masks.r,
            "cell_rule": "positive_intersection_area",
            "boundary_contact": "allowed",
            "representation": self.representation,
            "full_band_count": self.masks.full_band_count,
            "merge_rule": "cellwise_or_above_base",
        }
        raster_config_sha256 = sha256(
            json.dumps(raster_config, sort_keys=True, separators=(",", ":")).encode(
                "ascii"
            )
        ).hexdigest()
        try:
            mask_catalog = [
                (
                    block_id,
                    orientation_index,
                    self.masks.local(block_id, orientation_index).digest(
                        self.representation
                    ),
                )
                for block_id, block in enumerate(self.problem["blocks"])
                for orientation_index, _ in enumerate(block["shape"])
            ]
        except (IndexError, KeyError, TypeError, ValueError) as exc:
            raise ContractViolation(
                "CONTEXT_CHANGED",
                "the raster context changed after the evaluator was bound",
            ) from exc
        mask_catalog_sha256 = sha256(
            json.dumps(mask_catalog, separators=(",", ":")).encode("ascii")
        ).hexdigest()
        context_sha256 = sha256(
            (
                f"{problem_sha256}:{raster_config_sha256}:"
                f"{mask_catalog_sha256}"
            ).encode("ascii")
        ).hexdigest()
        return (
            problem_sha256,
            raster_config_sha256,
            mask_catalog_sha256,
            context_sha256,
        )

    def _canonical_problem_bytes(self) -> bytes:
        return self.masks.problem_canonical_bytes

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

    def _dense_placement(self, assignment: LogicalAssignment) -> DensePlacement:
        """Rebuild one translated mask as ``[band, v, u]`` Boolean arrays."""

        bay = self.problem["bays"][assignment.bay_id]
        width_cells = int(bay["width"]) * self.masks.r
        height_cells = int(bay["height"]) * self.masks.r
        band_count = self.masks.band_count(self.representation)
        dense = np.zeros((band_count, height_cells, width_cells), dtype=np.bool_)
        local = self.masks.local(
            assignment.block_id, assignment.orientation_index
        ).for_representation(self.representation)
        if len(local) != band_count:
            raise AssertionError("local mask catalog has the wrong global band count")

        du, dv = assignment.x * self.masks.r, assignment.y * self.masks.r
        fits_bay = True
        for band_index, mask in enumerate(local):
            for local_u, local_v in mask:
                u, v = local_u + du, local_v + dv
                if 0 <= u < width_cells and 0 <= v < height_cells:
                    dense[band_index, v, u] = True
                else:
                    fits_bay = False
        dense.setflags(write=False)
        return DensePlacement(dense, fits_bay)

    def _dense_state(
        self, assignments: tuple[LogicalAssignment, ...]
    ) -> dict[int, DensePlacement]:
        """Rebuild every assignment without retaining translated-array caches."""

        return {
            assignment.block_id: self._dense_placement(assignment)
            for assignment in assignments
        }

    @staticmethod
    def _operations(
        assignments: tuple[LogicalAssignment, ...]
    ) -> dict[tuple[int, int], dict[str, list[int]]]:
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
        return operations

    def _event_results(
        self,
        assignments: tuple[LogicalAssignment, ...],
        dense: dict[int, DensePlacement],
    ) -> tuple[dict[tuple[int, int, str], GroupOrderResult], list[EventOrder]]:
        operations = self._operations(assignments)
        results: dict[tuple[int, int, str], GroupOrderResult] = {}
        orders: list[EventOrder] = []
        event_keys = sorted(
            (date, 0 if kind == "exit" else 1, bay_id, kind)
            for date, bay_id in operations
            for kind in ("exit", "entry")
            if operations[(date, bay_id)][kind]
        )
        for date, _, bay_id, kind in event_keys:
            movers = tuple(sorted(operations[(date, bay_id)][kind]))
            survivors = tuple(
                sorted(
                    assignment.block_id
                    for assignment in assignments
                    if assignment.bay_id == bay_id
                    and assignment.entry < date < assignment.exit
                )
            )

            def blocked_by(moving_id: int, resident_id: int) -> bool:
                return _dense_vertical_move_blocked(
                    dense[moving_id], dense[resident_id]
                )

            result = derive_group_order(movers, survivors, blocked_by, kind)
            results[(date, bay_id, kind)] = result
            if result.feasible:
                orders.append(EventOrder(date, bay_id, kind.upper(), result.order))
        return results, orders

    def _assert_valid_base(self, state: LogicalState) -> None:
        assignments = state.assignments
        for assignment in assignments:
            code = self._nonspatial_code(assignment)
            if code is not None:
                raise ContractViolation(
                    "BASE_STATE_NOT_VALIDATED",
                    f"base block {assignment.block_id}: {code}",
                )
        dense = self._dense_state(assignments)
        for assignment in assignments:
            if not dense[assignment.block_id].fits_bay:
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
                if _dense_same_level_overlap(
                    dense[left.block_id], dense[right.block_id]
                ):
                    raise ContractViolation(
                        "BASE_STATE_NOT_VALIDATED",
                        f"base blocks {left.block_id} and {right.block_id} violate C1",
                    )
        event_results, _ = self._event_results(assignments, dense)
        for key, result in event_results.items():
            if not result.feasible:
                raise ContractViolation(
                    "BASE_STATE_NOT_VALIDATED",
                    f"base event {key} violates C2",
                )

    def validate_base(self, state: LogicalState) -> None:
        """Validate the G0 precondition without evaluating a proposal."""

        self._assert_valid_base(state)

    @staticmethod
    def _event_key(item: tuple[tuple[int, int, str], GroupOrderResult]):
        date, bay_id, kind = item[0]
        return (date, 0 if kind == "exit" else 1, bay_id)

    def evaluate(self, state: LogicalState, proposal: Proposal) -> RasterEvalResult:
        if state.get(proposal.block_id) is not None:
            raise ContractViolation(
                "CANDIDATE_ALREADY_PRESENT",
                "RasterEval requires a base state without the proposal block",
            )
        try:
            candidate = proposal.to_assignment()
        except (TypeError, ValueError) as exc:
            raise ContractViolation("INVALID_PROPOSAL", str(exc)) from exc

        self.validate_base(state)
        candidate_code = self._nonspatial_code(candidate)
        if candidate_code is not None:
            raise ContractViolation(
                "NONSPATIAL_PRECONDITION_FAILED",
                f"block {candidate.block_id}: {candidate_code}",
            )
        if not self._dense_placement(candidate).fits_bay:
            return RasterEvalResult.rejected_result("C0_OUTSIDE_BAY")

        proposed = state.with_assignment(candidate)
        assignments = proposed.assignments
        dense = self._dense_state(assignments)
        for existing in state.assignments:
            if existing.bay_id != candidate.bay_id:
                continue
            if existing.entry >= candidate.exit or candidate.entry >= existing.exit:
                continue
            if _dense_same_level_overlap(
                dense[candidate.block_id], dense[existing.block_id]
            ):
                return RasterEvalResult.rejected_result("C1_OVERLAP")

        event_results, orders = self._event_results(assignments, dense)

        for (date, bay_id, _), result in sorted(
            event_results.items(), key=self._event_key
        ):
            if bay_id != candidate.bay_id:
                continue
            if not (candidate.entry < date < candidate.exit):
                continue
            if any(
                resident_id == candidate.block_id
                for _, resident_id in result.survivor_blockers
            ):
                return RasterEvalResult.rejected_result("C2_MID_EVENT_BLOCKED")

        exit_result = event_results[(candidate.exit, candidate.bay_id, "exit")]
        if not exit_result.feasible:
            return RasterEvalResult.rejected_result(
                "C2_EXIT_SURVIVOR_BLOCKED"
                if exit_result.survivor_blockers
                else "C2_EXIT_CYCLE"
            )

        entry_result = event_results[(candidate.entry, candidate.bay_id, "entry")]
        if not entry_result.feasible:
            return RasterEvalResult.rejected_result(
                "C2_ENTRY_SURVIVOR_BLOCKED"
                if entry_result.survivor_blockers
                else "C2_ENTRY_CYCLE"
            )

        unexpected = [key for key, result in event_results.items() if not result.feasible]
        if unexpected:
            raise ContractViolation(
                "BASE_STATE_NOT_VALIDATED",
                f"proposal-independent C2 violation remained at {unexpected[0]}",
            )
        return RasterEvalResult.accepted_result(proposed, orders)
