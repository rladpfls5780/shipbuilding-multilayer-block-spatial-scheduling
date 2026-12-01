"""Common layer-aware candidate materialization for CORE400.

The rule is representation-neutral: it receives only the active representation
and applies the same cross-band overlap construction to Full and Merge.  Full
may expose more distinct bands, but the algorithm contains no Full-only test.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Sequence

from storm_core import MaskFactory
from storm_search.calendar import calendar_horizon
from storm_search.candidates import (
    _valid_bbox,
    _valid_timing,
    materialize_candidate_pool,
)
from storm_search.model import (
    Assignment,
    Candidate,
    CandidatePool,
    Clock,
    SearchProblem,
)
from storm_search.settings import SearchSettings
from storm_search_g10h.context import _rows_from_cells


@dataclass(frozen=True, slots=True)
class LayerRepairSettings:
    """Pre-outcome bounds for the common cross-band proposal stream."""

    candidate_cap: int = 16
    resident_orientation_cap: int = 24
    anchors_per_pair: int = 8
    dates_per_anchor: int = 2

    def __post_init__(self) -> None:
        values = (
            self.candidate_cap,
            self.resident_orientation_cap,
            self.anchors_per_pair,
            self.dates_per_anchor,
        )
        if any(type(value) is not int or value < 1 for value in values):
            raise ValueError("layer-repair bounds must be positive integers")


def _anchor_bounds(
    masks: MaskFactory,
    representation: str,
    assignment: Assignment,
) -> tuple[int, int, int, int] | None:
    local = masks.local(
        assignment.block_id, assignment.orientation_index
    ).for_representation(representation)  # type: ignore[arg-type]
    cells = tuple(cell for band in local for cell in band)
    if not cells:
        return None
    min_u = min(u for u, _ in cells)
    max_u = max(u for u, _ in cells)
    min_v = min(v for _, v in cells)
    max_v = max(v for _, v in cells)
    bay = masks.problem["bays"][assignment.bay_id]
    width = int(bay["width"]) * masks.r
    height = int(bay["height"]) * masks.r
    x0 = (-min_u + masks.r - 1) // masks.r
    x1 = (width - 1 - max_u) // masks.r
    y0 = (-min_v + masks.r - 1) // masks.r
    y1 = (height - 1 - max_v) // masks.r
    if x0 > x1 or y0 > y1:
        return None
    return x0, x1, y0, y1


def _cross_band_anchors(
    *,
    masks: MaskFactory,
    representation: str,
    parent: Assignment,
    resident: Assignment,
    cap: int,
    deadline_ns: int,
    clock: Clock,
) -> tuple[tuple[int, int], ...] | None:
    """Return anchors where two different active bands overlap spatially.

    ``None`` means the deadline interrupted materialization.  Feasibility is
    deliberately not decided here; the selected experimental checker evaluates
    every returned assignment later through the common engine boundary.
    """

    bounds = _anchor_bounds(masks, representation, parent)
    if bounds is None:
        return ()
    x0, x1, y0, y1 = bounds
    local = masks.local(
        parent.block_id, parent.orientation_index
    ).for_representation(representation)  # type: ignore[arg-type]
    placed = masks.for_assignment(representation, resident)  # type: ignore[arg-type]
    local_rows = tuple(_rows_from_cells(band, global_u=False) for band in local)
    resident_rows = tuple(_rows_from_cells(band, global_u=True) for band in placed)
    anchors: set[tuple[int, int]] = set()
    steps = 0
    for h, moving_band in enumerate(local_rows):
        for k, resident_band in enumerate(resident_rows):
            if h == k or not moving_band or not resident_band:
                continue
            for moving_v, (origin, bits) in moving_band.items():
                for resident_v, (_, resident_bits) in resident_band.items():
                    steps += 1
                    if steps % 128 == 0 and clock() >= deadline_ns:
                        return None
                    delta_v = resident_v - moving_v
                    if delta_v % masks.r:
                        continue
                    y = delta_v // masks.r
                    if not y0 <= y <= y1:
                        continue
                    for x in range(x0, x1 + 1):
                        shifted_origin = origin + x * masks.r
                        if shifted_origin < 0:
                            continue
                        if (bits << shifted_origin) & resident_bits:
                            anchors.add((x, y))
                            if len(anchors) >= cap:
                                return tuple(sorted(anchors))
    if clock() > deadline_ns:
        return None
    return tuple(sorted(anchors))


def _time_pairs(base: CandidatePool, cap: int) -> tuple[tuple[int, int], ...]:
    pairs: list[tuple[int, int]] = []
    for candidate in base.candidates:
        pair = (candidate.assignment.entry, candidate.assignment.exit)
        if pair not in pairs:
            pairs.append(pair)
        if len(pairs) >= cap:
            break
    return tuple(pairs)


def materialize_core400_candidate_pool(
    *,
    problem: SearchProblem,
    incumbent: Sequence[Assignment],
    original: Assignment,
    settings: SearchSettings,
    layer_settings: LayerRepairSettings,
    masks: MaskFactory,
    representation: str,
    run_seed: int,
    iteration: int,
    operator_pair: str,
    repair_stage: int,
    deadline_ns: int,
    clock: Clock,
) -> CandidatePool:
    """Insert a bounded common layer stream before generic contact/global rows."""

    if representation not in ("full", "merge"):
        raise ValueError("representation must be 'full' or 'merge'")
    base = materialize_candidate_pool(
        problem=problem,
        incumbent=incumbent,
        original=original,
        settings=settings,
        run_seed=run_seed,
        iteration=iteration,
        operator_pair=operator_pair,
        repair_stage=repair_stage,
        deadline_ns=deadline_ns,
        clock=clock,
    )
    if not base.complete:
        return base

    date_pairs = _time_pairs(base, layer_settings.dates_per_anchor)
    horizon = calendar_horizon(problem)
    layer_candidates: list[Candidate] = []
    seen_layer: set[tuple[int, ...]] = set()
    pair_count = 0
    layer_draws = 0
    for resident in sorted(incumbent, key=lambda item: item.block_id):
        if resident.block_id == original.block_id:
            continue
        for orientation in range(len(problem.blocks[original.block_id]["shape"])):
            if pair_count >= layer_settings.resident_orientation_cap:
                break
            if clock() >= deadline_ns:
                return CandidatePool.build(
                    original.block_id, base.candidates, False, base.raw_draws + layer_draws
                )
            pair_count += 1
            parent = replace(
                original,
                bay_id=resident.bay_id,
                orientation_index=orientation,
            )
            anchors = _cross_band_anchors(
                masks=masks,
                representation=representation,
                parent=parent,
                resident=resident,
                cap=layer_settings.anchors_per_pair,
                deadline_ns=deadline_ns,
                clock=clock,
            )
            if anchors is None:
                return CandidatePool.build(
                    original.block_id, base.candidates, False, base.raw_draws + layer_draws
                )
            for x, y in anchors:
                for entry, exit_time in date_pairs:
                    layer_draws += 1
                    assignment = replace(
                        parent, x=x, y=y, entry=entry, exit=exit_time
                    )
                    key = assignment.canonical_tuple()
                    if (
                        key not in seen_layer
                        and _valid_timing(problem, assignment, horizon)
                        and _valid_bbox(problem, assignment)
                    ):
                        seen_layer.add(key)
                        layer_candidates.append(
                            Candidate(assignment, "layer_cross_band")
                        )
                        if len(layer_candidates) >= layer_settings.candidate_cap:
                            break
                if len(layer_candidates) >= layer_settings.candidate_cap:
                    break
            if len(layer_candidates) >= layer_settings.candidate_cap:
                break
        if (
            pair_count >= layer_settings.resident_orientation_cap
            or len(layer_candidates) >= layer_settings.candidate_cap
        ):
            break

    ordered: list[Candidate] = []
    seen: set[tuple[int, ...]] = set()

    def add(candidate: Candidate) -> None:
        key = candidate.assignment.canonical_tuple()
        if key not in seen and len(ordered) < settings.candidate_cap:
            seen.add(key)
            ordered.append(candidate)

    for candidate in base.candidates:
        if candidate.stream in ("original", "local"):
            add(candidate)
    for candidate in layer_candidates:
        add(candidate)
    for candidate in base.candidates:
        add(candidate)
    complete = clock() <= deadline_ns
    return CandidatePool.build(
        original.block_id,
        ordered,
        complete,
        base.raw_draws + layer_draws,
    )
