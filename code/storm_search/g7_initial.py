"""Deterministic, objective-free common initialization for G7.

``g7-envelope-v2`` reserves integer all-layer bounding rectangles over each
block's minimum stay.  The shared input-only calendar bound guarantees a
complete first-fit construction when every block has a bay-fitting envelope.
Interval reservations avoid allocating a time-by-space array.  Bounding-box
exclusion is used only here, not as a Full/Merge feasibility predicate.
No files, manifests, optimization runs, or objective-based selection are made.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import math
from typing import Callable, Literal, Mapping

import numpy as np

from storm_core.contract import LogicalAssignment, LogicalState, Proposal
from storm_core.masks import MaskFactory
from storm_core.reference import ReferenceEvaluator
from storm_core.solution import to_solution

from .calendar import calendar_horizon
from .candidates import raw_polygon_bbox
from .g7_runtime import validate_initial_candidate_compatibility
from .model import Assignment, SearchProblem, canonical_assignments


INITIALIZER_LABEL = "g7-envelope-v2"
# Preserve the v1 block-order tie breaks across the calendar-only amendment.
TIE_DIGEST_NAMESPACE = "g7-envelope-v1"
InitializationStatus = Literal["INITIALIZED", "INITIALIZATION_FAILED"]
OfficialChecker = Callable[[dict, dict], Mapping[str, object]]


@dataclass(frozen=True, slots=True)
class _Envelope:
    width: int
    height: int
    orientation_index: int
    left: int
    bottom: int

    def sort_key(self) -> tuple[int, int, int, int]:
        return (
            self.width * self.height,
            self.height,
            self.width,
            self.orientation_index,
        )


@dataclass(frozen=True, slots=True)
class InitialConstruction:
    """Construction outcome; assignments remain partial on bounded failure."""

    status: InitializationStatus
    instance_id: str
    instance_sha256: str
    seed: int
    horizon: int
    block_order: tuple[int, ...]
    assignments: tuple[Assignment, ...]
    failed_block_id: int | None = None
    failure_reason: str | None = None
    initializer_label: str = INITIALIZER_LABEL

    @property
    def complete(self) -> bool:
        return self.status == "INITIALIZED"

    @property
    def last_exit(self) -> int | None:
        return max((item.exit for item in self.assignments), default=None)


@dataclass(frozen=True, slots=True)
class ValidatedInitialSchedule:
    """A common schedule that passed both References and the official checker.

    solution_bytes use core.to_solution's numeric chronological insertion
    order.  They must be written verbatim, without lexicographically sorting
    the date keys.  Objective values returned by the official checker are
    deliberately omitted from this validation record.
    """

    construction: InitialConstruction
    logical_state_sha256: str
    solution_bytes: bytes
    solution_sha256: str
    merge_reference_context_sha256: str
    full_reference_context_sha256: str
    official_stage: int | None
    official_violations: tuple[str, ...]

    @property
    def solution(self) -> dict:
        """Return an independent dictionary with chronological date keys."""

        return json.loads(self.solution_bytes)


class InitialValidationError(ValueError):
    """A construction failed an independent validation, not an optimizer."""


def _integer(value: object, name: str, *, positive: bool = False) -> int:
    if type(value) is not int or value < (1 if positive else 0):
        qualifier = "positive" if positive else "nonnegative"
        raise ValueError(f"{name} must be a {qualifier} integer")
    return value


def _envelopes(problem: SearchProblem, block_id: int) -> tuple[_Envelope, ...]:
    shapes = problem.blocks[block_id]["shape"]
    if not isinstance(shapes, (list, tuple)) or not shapes:
        raise ValueError(f"block {block_id} has no orientations")
    result = []
    for orientation_index in range(len(shapes)):
        xmin, ymin, xmax, ymax = raw_polygon_bbox(
            problem, block_id, orientation_index
        )
        if not all(math.isfinite(value) for value in (xmin, ymin, xmax, ymax)):
            raise ValueError(f"block {block_id} has non-finite geometry")
        left, bottom = math.floor(xmin), math.floor(ymin)
        width, height = math.ceil(xmax) - left, math.ceil(ymax) - bottom
        if width <= 0 or height <= 0:
            raise ValueError(f"block {block_id} has a degenerate envelope")
        result.append(_Envelope(width, height, orientation_index, left, bottom))
    return tuple(sorted(result, key=_Envelope.sort_key))


def _tie_digest(instance_id: str, seed: int, block_id: int) -> str:
    material = f"{TIE_DIGEST_NAMESPACE}|{instance_id}|{seed}|{block_id}"
    return sha256(material.encode("utf-8")).hexdigest()


def construct_envelope_initial(
    problem: SearchProblem, seed: int
) -> InitialConstruction:
    """Return the first-fit construction without evaluating an objective.

    Blocks: (release, -minimum envelope area, seeded SHA-256, block ID).
    Trials: entry day, bay ID, (envelope area, height, width, orientation ID),
    then the first free lower-left position in (y, x) order.  The seed digest
    material is exactly ``g7-envelope-v1|instance_id|seed|block_id`` in UTF-8.
    All admitted blocks stay for their minimum processing duration.  This
    initializer choice does not restrict the search's independent entry/exit.

    Only release and prior EXIT dates need trials: as an entry date advances,
    an occupied rectangle can leave the stay-window union only on its EXIT.
    Thus skipped integer dates cannot produce an earlier first fit.  See
    proofs/CALENDAR_HORIZON.md for this equivalence and the completion proof.
    """

    _integer(seed, "seed")
    if not problem.blocks or not problem.bays:
        raise ValueError("initialization needs nonempty blocks and bays")
    dimensions = [
        (
            _integer(bay["height"], f"bay {j} height", positive=True),
            _integer(bay["width"], f"bay {j} width", positive=True),
        )
        for j, bay in enumerate(problem.bays)
    ]
    releases = [
        _integer(block["release_time"], f"block {i} release")
        for i, block in enumerate(problem.blocks)
    ]
    durations = [
        _integer(block["processing_time"], f"block {i} processing", positive=True)
        for i, block in enumerate(problem.blocks)
    ]
    horizon = calendar_horizon(problem)
    envelopes = [_envelopes(problem, i) for i in range(len(problem.blocks))]
    order = tuple(
        sorted(
            range(len(problem.blocks)),
            key=lambda i: (
                releases[i],
                -min(item.width * item.height for item in envelopes[i]),
                _tie_digest(problem.instance_id, seed, i),
                i,
            ),
        )
    )
    for block_id in order:
        if not any(
            envelope.width <= width and envelope.height <= height
            for height, width in dimensions
            for envelope in envelopes[block_id]
        ):
            return InitialConstruction(
                status="INITIALIZATION_FAILED",
                instance_id=problem.instance_id,
                instance_sha256=problem.instance_sha256,
                seed=seed,
                horizon=horizon,
                block_order=order,
                assignments=(),
                failed_block_id=block_id,
                failure_reason=(
                    "NO_BAY_FITTING_ENVELOPE: no orientation has an integer "
                    "enclosing rectangle that fits any bay"
                ),
            )
    # Each record is (entry, exit, x, y, width, height) in envelope coordinates.
    reserved: list[list[tuple[int, int, int, int, int, int]]] = [
        [] for _ in dimensions
    ]
    assignments: list[Assignment] = []

    for block_id in order:
        duration = durations[block_id]
        selected: tuple[int, int, int, int, _Envelope] | None = None
        entry_dates = sorted(
            {releases[block_id]}
            | {item.exit for item in assignments if item.exit >= releases[block_id]}
        )
        for entry in entry_dates:
            if entry + duration > horizon:
                continue
            for bay_id, (bay_height, bay_width) in enumerate(dimensions):
                occupied = np.zeros((bay_height, bay_width), dtype=np.bool_)
                for start, finish, x, y, w, h in reserved[bay_id]:
                    if start < entry + duration and entry < finish:
                        occupied[y : y + h, x : x + w] = True
                integral = np.pad(
                    occupied.astype(np.int32), ((1, 0), (1, 0))
                ).cumsum(0).cumsum(1)
                for envelope in envelopes[block_id]:
                    w, h = envelope.width, envelope.height
                    if w > bay_width or h > bay_height:
                        continue
                    counts = (
                        integral[h:, w:]
                        - integral[:-h, w:]
                        - integral[h:, :-w]
                        + integral[:-h, :-w]
                    )
                    free = np.flatnonzero(counts == 0)
                    if free.size:
                        y, x = divmod(int(free[0]), counts.shape[1])
                        selected = entry, bay_id, x, y, envelope
                        break
                if selected is not None:
                    break
            if selected is not None:
                break

        if selected is None:
            return InitialConstruction(
                status="INITIALIZATION_FAILED",
                instance_id=problem.instance_id,
                instance_sha256=problem.instance_sha256,
                seed=seed,
                horizon=horizon,
                block_order=order,
                assignments=canonical_assignments(assignments),
                failed_block_id=block_id,
                failure_reason=(
                    "ENVELOPE_COMPLETION_INVARIANT_FAILED: individually fitting "
                    "blocks must complete within the serial calendar bound"
                ),
            )
        entry, bay_id, x, y, envelope = selected
        exit_day = entry + duration
        reserved[bay_id].append(
            (entry, exit_day, x, y, envelope.width, envelope.height)
        )
        assignments.append(
            Assignment(
                block_id,
                bay_id,
                x - envelope.left,
                y - envelope.bottom,
                envelope.orientation_index,
                entry,
                exit_day,
            )
        )

    canonical = canonical_assignments(assignments)
    validate_initial_candidate_compatibility(problem, canonical)
    return InitialConstruction(
        status="INITIALIZED",
        instance_id=problem.instance_id,
        instance_sha256=problem.instance_sha256,
        seed=seed,
        horizon=horizon,
        block_order=order,
        assignments=canonical,
    )


def validate_initial_construction(
    problem_data: dict,
    search_problem: SearchProblem,
    construction: InitialConstruction,
    official_checker: OfficialChecker,
    *,
    mask_factory: MaskFactory | None = None,
) -> ValidatedInitialSchedule:
    """Validate a completed construction and serialize via core.to_solution.

    A failed construction is never promoted to a valid initial schedule.
    Both representations are checked independently.  The official checker
    may calculate objective values internally; they are neither read nor
    returned here, and never affect initialization or validation selection.
    """

    if not construction.complete:
        raise InitialValidationError("INITIALIZATION_FAILED is not a complete schedule")
    if (
        construction.initializer_label != INITIALIZER_LABEL
        or construction.instance_id != search_problem.instance_id
        or construction.instance_sha256 != search_problem.instance_sha256
    ):
        raise InitialValidationError("construction and problem identities differ")
    expected = SearchProblem.from_mapping(
        search_problem.instance_id, search_problem.instance_sha256, problem_data
    )
    if expected != search_problem:
        raise InitialValidationError("raw input and SearchProblem differ")
    validate_initial_candidate_compatibility(
        search_problem, construction.assignments
    )
    state = LogicalState.from_iterable(
        LogicalAssignment(*item.canonical_tuple()) for item in construction.assignments
    )
    masks = mask_factory if mask_factory is not None else MaskFactory(problem_data)
    merge = ReferenceEvaluator(problem_data, "merge", mask_factory=masks)
    full = ReferenceEvaluator(problem_data, "full", mask_factory=masks)
    merge.validate_base(state)
    full.validate_base(state)

    last = state.assignments[-1]
    result = merge.evaluate(
        state.without(last.block_id),
        Proposal(
            last.block_id,
            last.bay_id,
            last.x,
            last.y,
            last.orientation_index,
            last.entry,
            last.exit,
        ),
    )
    if not result.accepted or result.post_state != state:
        raise InitialValidationError("Merge re-insertion did not preserve the initial state")
    solution = to_solution(result)
    serialized = (
        json.dumps(solution, ensure_ascii=True, separators=(",", ":")) + "\n"
    ).encode("ascii")
    # Pass a copy so a caller-supplied checker cannot mutate the archived bytes.
    report = official_checker(problem_data, json.loads(serialized))
    violations = tuple(str(item) for item in report.get("violations", ()))
    if report.get("feasible") is not True or violations:
        raise InitialValidationError(
            "official checker rejected initialization: " + "; ".join(violations)
        )
    stage = report.get("stage")
    return ValidatedInitialSchedule(
        construction=construction,
        logical_state_sha256=state.digest(),
        solution_bytes=serialized,
        solution_sha256=sha256(serialized).hexdigest(),
        merge_reference_context_sha256=merge.context_sha256,
        full_reference_context_sha256=full.context_sha256,
        official_stage=stage if type(stage) is int else None,
        official_violations=violations,
    )


__all__ = [
    "INITIALIZER_LABEL",
    "InitialConstruction",
    "InitialValidationError",
    "ValidatedInitialSchedule",
    "construct_envelope_initial",
    "validate_initial_construction",
]
