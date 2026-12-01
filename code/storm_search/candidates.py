"""Deadline-aware, raw-polygon candidate-pool materialization."""

from __future__ import annotations

from dataclasses import replace
import math
from typing import Iterable, Sequence

from .calendar import calendar_horizon
from .model import Assignment, Candidate, CandidatePool, Clock, SearchProblem
from .rng import separated_rng
from .settings import SearchSettings


def _numeric_points(value: object) -> Iterable[tuple[float, float]]:
    if isinstance(value, (list, tuple)):
        if (
            len(value) == 2
            and isinstance(value[0], (int, float))
            and isinstance(value[1], (int, float))
        ):
            yield float(value[0]), float(value[1])
            return
        for child in value:
            yield from _numeric_points(child)


def raw_polygon_bbox(
    problem: SearchProblem, block_id: int, orientation_index: int
) -> tuple[float, float, float, float]:
    """Bounding box of every raw polygon point in the selected orientation."""

    orientation = problem.blocks[block_id]["shape"][orientation_index]
    points = tuple(_numeric_points(orientation["layers"]))
    if not points:
        raise ValueError("an orientation contains no raw polygon coordinates")
    reference_x, reference_y = points[0]
    xs = [point[0] - reference_x for point in points]
    ys = [point[1] - reference_y for point in points]
    return min(xs), min(ys), max(xs), max(ys)


def _anchor_ranges(
    problem: SearchProblem,
    block_id: int,
    bay_id: int,
    orientation_index: int,
) -> tuple[range, range] | None:
    min_x, min_y, max_x, max_y = raw_polygon_bbox(
        problem, block_id, orientation_index
    )
    bay = problem.bays[bay_id]
    low_x = math.ceil(-min_x)
    high_x = math.floor(float(bay["width"]) - max_x)
    low_y = math.ceil(-min_y)
    high_y = math.floor(float(bay["height"]) - max_y)
    if low_x > high_x or low_y > high_y:
        return None
    return range(low_x, high_x + 1), range(low_y, high_y + 1)


def _valid_timing(
    problem: SearchProblem, assignment: Assignment, horizon: int
) -> bool:
    block = problem.blocks[assignment.block_id]
    processing = int(block["processing_time"])
    return (
        assignment.entry >= int(block["release_time"])
        and assignment.entry <= horizon - processing
        and assignment.exit - assignment.entry >= processing
        and assignment.exit <= horizon
    )


def _valid_bbox(problem: SearchProblem, assignment: Assignment) -> bool:
    if not 0 <= assignment.bay_id < len(problem.bays):
        return False
    if not 0 <= assignment.orientation_index < len(
        problem.blocks[assignment.block_id]["shape"]
    ):
        return False
    ranges = _anchor_ranges(
        problem,
        assignment.block_id,
        assignment.bay_id,
        assignment.orientation_index,
    )
    return ranges is not None and assignment.x in ranges[0] and assignment.y in ranges[1]


def _canonical_key(assignment: Assignment) -> tuple[int, ...]:
    return assignment.canonical_tuple()


def materialize_candidate_pool(
    *,
    problem: SearchProblem,
    incumbent: Sequence[Assignment],
    original: Assignment,
    settings: SearchSettings,
    run_seed: int,
    iteration: int,
    operator_pair: str,
    repair_stage: int,
    deadline_ns: int,
    clock: Clock,
) -> CandidatePool:
    """Build the complete ordered pool before any feasibility call is allowed.

    Stream order is original, local, contact, then global.  Assignment tuples,
    not stream labels, define duplicates.  A deadline crossing returns an
    explicitly incomplete pool; the caller must roll back the whole iteration.
    """

    candidates: list[Candidate] = []
    seen: set[tuple[int, ...]] = set()

    def cannot_start() -> bool:
        return clock() >= deadline_ns

    def finished_late() -> bool:
        return clock() > deadline_ns

    def add(assignment: Assignment, stream: str) -> None:
        if len(candidates) >= settings.candidate_cap:
            return
        if assignment.block_id != original.block_id:
            raise ValueError("candidate block differs from repaired block")
        key = _canonical_key(assignment)
        if key in seen or not _valid_timing(problem, assignment, horizon) or not _valid_bbox(problem, assignment):
            return
        seen.add(key)
        candidates.append(Candidate(assignment, stream))

    if cannot_start():
        return CandidatePool.build(original.block_id, candidates, False, 0)
    horizon = calendar_horizon(problem)
    add(original, "original")
    if not candidates:
        raise ValueError("the original assignment must be bbox- and timing-valid")

    raw_draws = 0
    local_added = 0
    spatial_offsets = (
        (-1, 0),
        (1, 0),
        (0, -1),
        (0, 1),
        (-1, -1),
        (-1, 1),
        (1, -1),
        (1, 1),
    )
    time_offsets = ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (-1, 1), (1, -1))
    local_specs: list[tuple[int, int, int, int]] = []
    local_specs.extend((dx, dy, 0, 0) for dx, dy in spatial_offsets)
    local_specs.extend((0, 0, de, df) for de, df in time_offsets)
    local_specs.extend(
        (dx, dy, de, df)
        for (dx, dy), (de, df) in zip(spatial_offsets, time_offsets, strict=True)
    )
    for dx, dy, de, df in local_specs:
        if cannot_start():
            return CandidatePool.build(original.block_id, candidates, False, raw_draws)
        if raw_draws >= settings.raw_draw_cap:
            break
        raw_draws += 1
        before = len(candidates)
        candidate_entry = original.entry + de
        candidate_exit = original.exit + df
        if candidate_entry < 0 or candidate_entry >= candidate_exit:
            continue
        add(
            replace(
                original,
                x=original.x + dx,
                y=original.y + dy,
                entry=candidate_entry,
                exit=candidate_exit,
            ),
            "local",
        )
        local_added += len(candidates) - before
        if local_added >= settings.local_cap or len(candidates) >= settings.candidate_cap:
            break

    contact_added = 0
    moving_box = raw_polygon_bbox(
        problem, original.block_id, original.orientation_index
    )
    for resident in sorted(incumbent, key=lambda item: item.block_id):
        if resident.block_id == original.block_id or resident.bay_id != original.bay_id:
            continue
        resident_box = raw_polygon_bbox(
            problem, resident.block_id, resident.orientation_index
        )
        resident_xmin = resident.x + resident_box[0]
        resident_xmax = resident.x + resident_box[2]
        resident_ymin = resident.y + resident_box[1]
        resident_ymax = resident.y + resident_box[3]
        raw_x = (
            resident_xmin - moving_box[2],
            resident_xmax - moving_box[0],
        )
        raw_y = (
            resident_ymin - moving_box[3],
            resident_ymax - moving_box[1],
        )
        anchors: list[tuple[int, int]] = []
        for value in raw_x:
            anchors.extend((rounded, original.y) for rounded in sorted({math.floor(value), math.ceil(value)}))
        for value in raw_y:
            anchors.extend((original.x, rounded) for rounded in sorted({math.floor(value), math.ceil(value)}))
        for x_value in raw_x:
            for y_value in raw_y:
                anchors.extend(
                    (x_round, y_round)
                    for x_round in sorted({math.floor(x_value), math.ceil(x_value)})
                    for y_round in sorted({math.floor(y_value), math.ceil(y_value)})
                )
        for x, y in anchors:
            if cannot_start():
                return CandidatePool.build(original.block_id, candidates, False, raw_draws)
            if raw_draws >= settings.raw_draw_cap:
                break
            raw_draws += 1
            before = len(candidates)
            add(replace(original, x=x, y=y), "contact")
            contact_added += len(candidates) - before
            if (
                contact_added >= settings.contact_cap
                or len(candidates) >= settings.candidate_cap
            ):
                break
        if (
            contact_added >= settings.contact_cap
            or raw_draws >= settings.raw_draw_cap
            or len(candidates) >= settings.candidate_cap
        ):
            break

    rng = separated_rng(
        protocol=settings.protocol_label,
        instance_sha256=problem.instance_sha256,
        run_seed=run_seed,
        purpose="candidate_global",
        iteration=iteration,
        operator_pair=operator_pair,
        repair_stage=repair_stage,
        block_id=original.block_id,
    )
    block = problem.blocks[original.block_id]
    release = int(block["release_time"])
    processing = int(block["processing_time"])
    n_orientations = len(block["shape"])
    while len(candidates) < settings.candidate_cap and raw_draws < settings.raw_draw_cap:
        if cannot_start():
            return CandidatePool.build(original.block_id, candidates, False, raw_draws)
        raw_draws += 1
        bay_id = int(rng.integers(0, len(problem.bays)))
        orientation_index = int(rng.integers(0, n_orientations))
        ranges = _anchor_ranges(problem, original.block_id, bay_id, orientation_index)
        if ranges is None or release > horizon - processing:
            continue
        entry = int(rng.integers(release, horizon - processing + 1))
        # EXIT is independently sampled from every legal value; it is not fixed
        # to entry + processing.
        exit_time = int(rng.integers(entry + processing, horizon + 1))
        x = int(rng.integers(ranges[0].start, ranges[0].stop))
        y = int(rng.integers(ranges[1].start, ranges[1].stop))
        add(
            Assignment(
                original.block_id,
                bay_id,
                x,
                y,
                orientation_index,
                entry,
                exit_time,
            ),
            "global",
        )
    if finished_late():
        return CandidatePool.build(original.block_id, candidates, False, raw_draws)
    return CandidatePool.build(original.block_id, candidates, True, raw_draws)
