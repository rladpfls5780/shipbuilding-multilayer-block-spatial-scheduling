"""Validated resident-dense Reference sidecar for the G10H hot path.

The ordinary :class:`storm_core.reference.ReferenceEvaluator` deliberately
rebuilds every resident placement and event graph for every proposal.  This
sidecar validates one Full resident state at setup, seals the resulting dense
placements and event index, and rebuilds only the selected candidate during a
nonmutating hot query.  It implements the same canonical predicate and result
precedence without calling ReferenceEvaluator.evaluate, CandidateDelta, or M2.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
from types import MappingProxyType
from typing import Mapping

import numpy as np

from storm_core.contract import (
    ContractViolation,
    EventOrder,
    LogicalAssignment,
    LogicalState,
    Proposal,
    RasterEvalResult,
)
from storm_core.masks import MaskFactory
from storm_core.same_day import GroupOrderResult, derive_group_order


G10H_VALIDATED_REFERENCE_PROTOCOL = "STORM-G10H-VALIDATED-RESIDENT-v1"


def _canonical_sha256(value: object) -> str:
    return sha256(
        json.dumps(
            value, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        ).encode("ascii")
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class ValidatedDensePlacement:
    """One immutable bay-local ``[band, v, u]`` Boolean placement."""

    bands: np.ndarray
    fits_bay: bool

    def __post_init__(self) -> None:
        if self.bands.dtype != np.bool_ or self.bands.ndim != 3:
            raise TypeError("bands must be a three-dimensional Boolean array")
        if self.bands.flags.writeable:
            raise ValueError("validated dense placements must be read-only")


def _dense_overlap(
    first: ValidatedDensePlacement, second: ValidatedDensePlacement
) -> bool:
    if first.bands.shape != second.bands.shape:
        raise ValueError("dense placements must share band and bay dimensions")
    return bool(np.logical_and(first.bands, second.bands).any())


def _vertical_blocked(
    moving: ValidatedDensePlacement, resident: ValidatedDensePlacement
) -> bool:
    if moving.bands.shape != resident.bands.shape:
        raise ValueError("dense placements must share band and bay dimensions")
    band_count = moving.bands.shape[0]
    return any(
        bool(np.logical_and(moving.bands[lower], resident.bands[higher]).any())
        for lower in range(band_count)
        for higher in range(lower, band_count)
    )


def _event_sort_key(key: tuple[int, int, str]) -> tuple[int, int, int]:
    date, bay_id, kind = key
    return (date, 0 if kind == "exit" else 1, bay_id)


def _group_record(result: GroupOrderResult) -> list[object]:
    return [
        result.feasible,
        list(result.order),
        [list(edge) for edge in result.edges],
        [list(pair) for pair in result.survivor_blockers],
        list(result.unresolved_nodes),
    ]


class ValidatedResidentReference:
    """Immutable resident cache with an exact nonmutating selected query.

    Only ``evaluate_selected`` is supported in the G10H vertical slice.  State
    mutation is intentionally rejected until the later engine integration has
    an explicit transactional contract.
    """

    backend_name = "validated_resident_dense_candidate_only"
    __slots__ = (
        "_problem",
        "_masks",
        "_state",
        "_resident_dense",
        "_operations",
        "_base_groups",
        "_base_orders",
        "_problem_sha256",
        "_mask_catalog_sha256",
        "_context_sha256",
        "_validated_state_token",
        "_sealed_state_token",
        "_bound_ids",
        "_resident_build_count",
        "_candidate_build_count",
    )

    def __init__(
        self,
        problem: dict,
        initial_state: LogicalState,
        *,
        mask_factory: MaskFactory | None = None,
    ) -> None:
        masks = mask_factory if mask_factory is not None else MaskFactory(problem)
        supplied = json.dumps(
            problem, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        ).encode("ascii")
        if supplied != masks.problem_canonical_bytes:
            raise ContractViolation(
                "CONTEXT_CHANGED", "problem and supplied mask catalog differ"
            )
        self._problem = masks.problem
        self._masks = masks
        self._state = initial_state

        resident_dense: dict[int, ValidatedDensePlacement] = {}
        for assignment in initial_state.assignments:
            code = self._nonspatial_code(assignment)
            if code is not None:
                raise ContractViolation(
                    "BASE_STATE_NOT_VALIDATED",
                    f"base block {assignment.block_id}: {code}",
                )
            resident_dense[assignment.block_id] = self._dense_placement(assignment)
        self._resident_build_count = len(resident_dense)
        for assignment in initial_state.assignments:
            if not resident_dense[assignment.block_id].fits_bay:
                raise ContractViolation(
                    "BASE_STATE_NOT_VALIDATED",
                    f"base block {assignment.block_id} violates C0",
                )
        assignments = initial_state.assignments
        for left_index, left in enumerate(assignments):
            for right in assignments[left_index + 1 :]:
                if left.bay_id != right.bay_id:
                    continue
                if left.entry >= right.exit or right.entry >= left.exit:
                    continue
                if _dense_overlap(
                    resident_dense[left.block_id], resident_dense[right.block_id]
                ):
                    raise ContractViolation(
                        "BASE_STATE_NOT_VALIDATED",
                        f"base blocks {left.block_id} and {right.block_id} violate C1",
                    )

        operations = self._operations_for(assignments)
        base_groups: dict[tuple[int, int, str], GroupOrderResult] = {}
        base_orders: list[EventOrder] = []
        for key in sorted(operations, key=_event_sort_key):
            result = self._derive_group(
                key=key,
                assignments=assignments,
                operations=operations,
                dense=resident_dense,
            )
            if not result.feasible:
                raise ContractViolation(
                    "BASE_STATE_NOT_VALIDATED", f"base event {key} violates C2"
                )
            base_groups[key] = result
            date, bay_id, kind = key
            base_orders.append(
                EventOrder(date, bay_id, kind.upper(), result.order)
            )

        self._resident_dense = MappingProxyType(resident_dense)
        self._operations = MappingProxyType(operations)
        self._base_groups = MappingProxyType(base_groups)
        self._base_orders = tuple(base_orders)
        self._candidate_build_count = 0
        self._problem_sha256 = sha256(masks.problem_canonical_bytes).hexdigest()
        self._mask_catalog_sha256 = self._catalog_sha256()
        self._context_sha256 = _canonical_sha256(
            {
                "protocol": G10H_VALIDATED_REFERENCE_PROTOCOL,
                "problem_sha256": self._problem_sha256,
                "mask_catalog_sha256": self._mask_catalog_sha256,
                "representation": "full",
            }
        )
        self._validated_state_token = self._build_state_token()
        self._sealed_state_token = self._validated_state_token
        self._bound_ids = (
            id(self._problem),
            id(self._masks),
            id(self._state),
            id(self._resident_dense),
            id(self._operations),
            id(self._base_groups),
            id(self._base_orders),
        )
        self.assert_intact()

    @property
    def problem(self) -> Mapping[str, object]:
        return self._problem

    @property
    def representation(self) -> str:
        return "full"

    @property
    def masks(self) -> MaskFactory:
        return self._masks

    @property
    def state(self) -> LogicalState:
        return self._state

    @property
    def context_sha256(self) -> str:
        return self._context_sha256

    @property
    def problem_sha256(self) -> str:
        return self._problem_sha256

    @property
    def mask_catalog_sha256(self) -> str:
        return self._mask_catalog_sha256

    @property
    def validated_state_token(self) -> str:
        return self._validated_state_token

    @property
    def resident_build_count(self) -> int:
        return self._resident_build_count

    @property
    def candidate_build_count(self) -> int:
        return self._candidate_build_count

    def _catalog_sha256(self) -> str:
        catalog = [
            [
                block_id,
                orientation_index,
                self.masks.local(block_id, orientation_index).digest("full"),
            ]
            for block_id, block in enumerate(self.problem["blocks"])
            for orientation_index, _ in enumerate(block["shape"])
        ]
        return _canonical_sha256(catalog)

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

    def _dense_placement(
        self, assignment: LogicalAssignment
    ) -> ValidatedDensePlacement:
        bay = self.problem["bays"][assignment.bay_id]
        width_cells = int(bay["width"]) * self.masks.r
        height_cells = int(bay["height"]) * self.masks.r
        band_count = self.masks.band_count("full")
        dense = np.zeros((band_count, height_cells, width_cells), dtype=np.bool_)
        local = self.masks.local(
            assignment.block_id, assignment.orientation_index
        ).full
        if len(local) != band_count:
            raise AssertionError("local mask catalog has the wrong band count")
        du, dv = assignment.x * self.masks.r, assignment.y * self.masks.r
        fits_bay = True
        for band_index, mask in enumerate(local):
            for local_u, local_v in mask:
                u, v = local_u + du, local_v + dv
                if 0 <= u < width_cells and 0 <= v < height_cells:
                    dense[band_index, v, u] = True
                else:
                    fits_bay = False
        # Back the published array by immutable ``bytes`` rather than merely
        # clearing NumPy's WRITEABLE flag.  A caller cannot re-enable writes
        # with ``setflags(write=True)`` on this view.
        immutable = np.frombuffer(dense.tobytes(order="C"), dtype=np.bool_).reshape(
            dense.shape
        )
        immutable.setflags(write=False)
        return ValidatedDensePlacement(immutable, fits_bay)

    @staticmethod
    def _operations_for(
        assignments: tuple[LogicalAssignment, ...],
    ) -> dict[tuple[int, int, str], tuple[int, ...]]:
        mutable: dict[tuple[int, int, str], list[int]] = defaultdict(list)
        for assignment in assignments:
            mutable[(assignment.exit, assignment.bay_id, "exit")].append(
                assignment.block_id
            )
            mutable[(assignment.entry, assignment.bay_id, "entry")].append(
                assignment.block_id
            )
        return {
            key: tuple(sorted(values)) for key, values in sorted(mutable.items())
        }

    @staticmethod
    def _derive_group(
        *,
        key: tuple[int, int, str],
        assignments: tuple[LogicalAssignment, ...],
        operations: Mapping[tuple[int, int, str], tuple[int, ...]],
        dense: Mapping[int, ValidatedDensePlacement],
    ) -> GroupOrderResult:
        date, bay_id, kind = key
        movers = operations.get(key, ())
        survivors = tuple(
            sorted(
                assignment.block_id
                for assignment in assignments
                if assignment.bay_id == bay_id
                and assignment.entry < date < assignment.exit
            )
        )
        return derive_group_order(
            movers,
            survivors,
            lambda moving_id, resident_id: _vertical_blocked(
                dense[moving_id], dense[resident_id]
            ),
            kind,  # type: ignore[arg-type]
        )

    @staticmethod
    def _dense_digest(placement: ValidatedDensePlacement) -> str:
        payload = (
            str(placement.bands.shape).encode("ascii")
            + b":"
            + placement.bands.tobytes(order="C")
            + (b":1" if placement.fits_bay else b":0")
        )
        return sha256(payload).hexdigest()

    def _build_state_token(self) -> str:
        return _canonical_sha256(
            {
                "protocol": G10H_VALIDATED_REFERENCE_PROTOCOL,
                "context_sha256": self._context_sha256,
                "state_sha256": self.state.digest(),
                "resident_dense": [
                    [block_id, self._dense_digest(placement)]
                    for block_id, placement in sorted(self._resident_dense.items())
                ],
                "operations": [
                    [list(key), list(values)]
                    for key, values in sorted(
                        self._operations.items(), key=lambda item: _event_sort_key(item[0])
                    )
                ],
                "base_groups": [
                    [list(key), _group_record(result)]
                    for key, result in sorted(
                        self._base_groups.items(), key=lambda item: _event_sort_key(item[0])
                    )
                ],
                "base_orders": [
                    [order.date, order.bay_id, order.kind, list(order.block_ids)]
                    for order in self._base_orders
                ],
            }
        )

    def assert_hot_intact(self) -> None:
        if self._validated_state_token != self._sealed_state_token:
            raise ContractViolation(
                "VALIDATED_STATE_CHANGED", "validated resident token changed"
            )
        observed = (
            id(self._problem),
            id(self._masks),
            id(self._state),
            id(self._resident_dense),
            id(self._operations),
            id(self._base_groups),
            id(self._base_orders),
        )
        if observed != self._bound_ids:
            raise ContractViolation(
                "VALIDATED_STATE_CHANGED", "validated resident cache was redirected"
            )

    def assert_intact(self) -> None:
        self.assert_hot_intact()
        if sha256(self.masks.problem_canonical_bytes).hexdigest() != self._problem_sha256:
            raise ContractViolation("CONTEXT_CHANGED", "problem catalog changed")
        if self._catalog_sha256() != self._mask_catalog_sha256:
            raise ContractViolation("CONTEXT_CHANGED", "mask catalog changed")
        for placement in self._resident_dense.values():
            if placement.bands.flags.writeable:
                raise ContractViolation(
                    "VALIDATED_STATE_CHANGED", "resident dense array became writeable"
                )
        if self._build_state_token() != self._sealed_state_token:
            raise ContractViolation(
                "VALIDATED_STATE_CHANGED", "validated resident cache content changed"
            )

    def hot_audit_seal(self) -> str:
        """Full final audit used once inside the smoke hot boundary."""

        self.assert_intact()
        return _canonical_sha256(
            {
                "validated_state_token": self.validated_state_token,
                "resident_build_count": self.resident_build_count,
                "candidate_build_count": self.candidate_build_count,
            }
        )

    def _endpoint_group(
        self,
        candidate: LogicalAssignment,
        candidate_dense: ValidatedDensePlacement,
        kind: str,
    ) -> GroupOrderResult:
        date = candidate.exit if kind == "exit" else candidate.entry
        key = (date, candidate.bay_id, kind)
        movers = tuple(sorted(self._operations.get(key, ()) + (candidate.block_id,)))
        survivors = tuple(
            sorted(
                item.block_id
                for item in self.state.assignments
                if item.bay_id == candidate.bay_id
                and item.entry < date < item.exit
            )
        )

        def placement(block_id: int) -> ValidatedDensePlacement:
            return (
                candidate_dense
                if block_id == candidate.block_id
                else self._resident_dense[block_id]
            )

        return derive_group_order(
            movers,
            survivors,
            lambda moving_id, resident_id: _vertical_blocked(
                placement(moving_id), placement(resident_id)
            ),
            kind,  # type: ignore[arg-type]
        )

    def evaluate_selected(self, proposal: Proposal) -> RasterEvalResult:
        """Evaluate one candidate against the sealed resident state."""

        self.assert_hot_intact()
        if self.state.get(proposal.block_id) is not None:
            raise ContractViolation(
                "CANDIDATE_ALREADY_PRESENT",
                "RasterEval requires a base state without the proposal block",
            )
        try:
            candidate = proposal.to_assignment()
        except (TypeError, ValueError) as exc:
            raise ContractViolation("INVALID_PROPOSAL", str(exc)) from exc
        candidate_code = self._nonspatial_code(candidate)
        if candidate_code is not None:
            raise ContractViolation(
                "NONSPATIAL_PRECONDITION_FAILED",
                f"block {candidate.block_id}: {candidate_code}",
            )

        candidate_dense = self._dense_placement(candidate)
        self._candidate_build_count += 1
        if not candidate_dense.fits_bay:
            return RasterEvalResult.rejected_result("C0_OUTSIDE_BAY")

        for existing in self.state.assignments:
            if existing.bay_id != candidate.bay_id:
                continue
            if existing.entry >= candidate.exit or candidate.entry >= existing.exit:
                continue
            if _dense_overlap(
                candidate_dense, self._resident_dense[existing.block_id]
            ):
                return RasterEvalResult.rejected_result("C1_OVERLAP")

        for key in sorted(self._operations, key=_event_sort_key):
            date, bay_id, _ = key
            if bay_id != candidate.bay_id:
                continue
            if not (candidate.entry < date < candidate.exit):
                continue
            if any(
                _vertical_blocked(
                    self._resident_dense[moving_id], candidate_dense
                )
                for moving_id in self._operations[key]
            ):
                return RasterEvalResult.rejected_result("C2_MID_EVENT_BLOCKED")

        exit_result = self._endpoint_group(candidate, candidate_dense, "exit")
        if not exit_result.feasible:
            return RasterEvalResult.rejected_result(
                "C2_EXIT_SURVIVOR_BLOCKED"
                if exit_result.survivor_blockers
                else "C2_EXIT_CYCLE"
            )
        entry_result = self._endpoint_group(candidate, candidate_dense, "entry")
        if not entry_result.feasible:
            return RasterEvalResult.rejected_result(
                "C2_ENTRY_SURVIVOR_BLOCKED"
                if entry_result.survivor_blockers
                else "C2_ENTRY_CYCLE"
            )

        proposed = self.state.with_assignment(candidate)
        event_keys = set(self._operations)
        event_keys.add((candidate.entry, candidate.bay_id, "entry"))
        event_keys.add((candidate.exit, candidate.bay_id, "exit"))
        orders: list[EventOrder] = []
        for key in sorted(event_keys, key=_event_sort_key):
            date, bay_id, kind = key
            if key == (candidate.exit, candidate.bay_id, "exit"):
                result = exit_result
            elif key == (candidate.entry, candidate.bay_id, "entry"):
                result = entry_result
            else:
                result = self._base_groups[key]
            if not result.feasible:
                raise ContractViolation(
                    "BASE_STATE_NOT_VALIDATED",
                    f"proposal-independent event {key} is infeasible",
                )
            orders.append(EventOrder(date, bay_id, kind.upper(), result.order))
        self.assert_hot_intact()
        return RasterEvalResult.accepted_result(proposed, orders)

    def _unsupported(self, operation: str):
        raise ContractViolation(
            "UNSUPPORTED_MUTATION",
            f"{operation} is unavailable in the G10H nonmutating vertical slice",
        )

    def evaluate(self, *_args, **_kwargs):
        return self._unsupported("evaluate; use evaluate_selected")

    def commit(self, *_args, **_kwargs):
        return self._unsupported("commit")

    def remove(self, *_args, **_kwargs):
        return self._unsupported("remove")

    def checkpoint(self, *_args, **_kwargs):
        return self._unsupported("checkpoint")

    def rollback(self, *_args, **_kwargs):
        return self._unsupported("rollback")


__all__ = [
    "G10H_VALIDATED_REFERENCE_PROTOCOL",
    "ValidatedDensePlacement",
    "ValidatedResidentReference",
]
