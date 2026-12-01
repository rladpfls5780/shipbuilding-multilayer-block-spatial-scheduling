"""Outcome-independent proposal streams for the frozen G4 witness audit."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Iterable

import numpy as np

from .contract import LogicalState, Proposal
from .masks import MaskFactory


@dataclass(frozen=True, slots=True)
class PlacementDomain:
    """One block-orientation-bay domain with inclusive integer anchor bounds."""

    block_id: int
    orientation_index: int
    bay_id: int
    x_low: int
    x_high: int
    y_low: int
    y_high: int


@dataclass(frozen=True, slots=True)
class DifferenceFeature:
    """Cells introduced at one original upper band by upper-layer merging."""

    band_index: int
    extra_cells: tuple[tuple[int, int], ...]


@dataclass(frozen=True, slots=True)
class SearchCatalog:
    """Result-independent finite proposal domain for one instance."""

    domains: tuple[PlacementDomain, ...]
    features: dict[tuple[int, int], tuple[DifferenceFeature, ...]]
    max_due_date: int
    max_processing_time: int


@dataclass(frozen=True, slots=True)
class StreamGenerationStats:
    """Outcome-blind draw and materialization counts for one base state."""

    guided_raw_draws: int
    guided_unique_pool_size: int
    guided_sample_size: int
    general_raw_draws: int
    general_unique_pool_size: int
    general_sample_size: int


def valid_anchor_bounds(
    masks: MaskFactory, block_id: int, orientation_index: int, bay_id: int
) -> tuple[int, int, int, int] | None:
    """Return common Full/Merge C0 bounds for integer problem-coordinate anchors."""

    local = masks.local(block_id, orientation_index).full
    cells = [cell for band in local for cell in band]
    if not cells:
        return None
    min_u = min(u for u, _ in cells)
    max_u = max(u for u, _ in cells)
    min_v = min(v for _, v in cells)
    max_v = max(v for _, v in cells)
    bay = masks.problem["bays"][bay_id]
    width = int(bay["width"]) * masks.r
    height = int(bay["height"]) * masks.r
    x_low = math.ceil(-min_u / masks.r)
    x_high = math.floor((width - 1 - max_u) / masks.r)
    y_low = math.ceil(-min_v / masks.r)
    y_high = math.floor((height - 1 - max_v) / masks.r)
    if x_low > x_high or y_low > y_high:
        return None
    return x_low, x_high, y_low, y_high


def build_catalog(masks: MaskFactory) -> SearchCatalog:
    problem = masks.problem
    domains: list[PlacementDomain] = []
    features: dict[tuple[int, int], tuple[DifferenceFeature, ...]] = {}
    for block_id, block in enumerate(problem["blocks"]):
        for orientation_index, _ in enumerate(block["shape"]):
            local = masks.local(block_id, orientation_index)
            upper_union = local.merge[1] if len(local.merge) > 1 else frozenset()
            per_band: list[DifferenceFeature] = []
            for band_index in range(1, masks.full_band_count):
                extra = tuple(sorted(upper_union.difference(local.full[band_index])))
                if extra:
                    per_band.append(DifferenceFeature(band_index, extra))
            if per_band:
                features[(block_id, orientation_index)] = tuple(per_band)
            for bay_id, _ in enumerate(problem["bays"]):
                bounds = valid_anchor_bounds(
                    masks, block_id, orientation_index, bay_id
                )
                if bounds is not None:
                    domains.append(
                        PlacementDomain(
                            block_id,
                            orientation_index,
                            bay_id,
                            *bounds,
                        )
                    )
    return SearchCatalog(
        tuple(domains),
        features,
        max(int(block["due_date"]) for block in problem["blocks"]),
        max(int(block["processing_time"]) for block in problem["blocks"]),
    )


def _rng_index(rng: np.random.Generator, length: int) -> int:
    if length <= 0:
        raise ValueError("cannot draw from an empty domain")
    return int(rng.integers(0, length))


def _draw_dates(
    problem,
    catalog: SearchCatalog,
    block_id: int,
    rng: np.random.Generator,
) -> tuple[int, int]:
    block = problem["blocks"][block_id]
    release = int(block["release_time"])
    processing = int(block["processing_time"])
    horizon = catalog.max_due_date + catalog.max_processing_time
    entry_high = min(catalog.max_due_date, horizon - processing)
    if release > entry_high:
        raise ValueError("empty entry-date domain")
    entry = int(rng.integers(release, entry_high + 1))
    exit_low = entry + processing
    exit_high = horizon
    if exit_low > exit_high:
        raise ValueError("empty exit-date domain")
    exit_date = int(rng.integers(exit_low, exit_high + 1))
    return entry, exit_date


def _draw_overlapping_dates(
    problem,
    catalog: SearchCatalog,
    block_id: int,
    resident_entry: int,
    resident_exit: int,
    rng: np.random.Generator,
) -> tuple[int, int] | None:
    """Draw a valid candidate interval that overlaps the resident's ``[e,f)``."""

    block = problem["blocks"][block_id]
    release = int(block["release_time"])
    processing = int(block["processing_time"])
    horizon = catalog.max_due_date + catalog.max_processing_time
    entry_high = min(catalog.max_due_date, horizon - processing, resident_exit - 1)
    if release > entry_high:
        return None
    entry = int(rng.integers(release, entry_high + 1))
    exit_low = max(entry + processing, resident_entry + 1)
    exit_high = horizon
    if exit_low > exit_high:
        return None
    exit_date = int(rng.integers(exit_low, exit_high + 1))
    return entry, exit_date


def _draw_anchor(domain: PlacementDomain, rng: np.random.Generator) -> tuple[int, int]:
    return (
        int(rng.integers(domain.x_low, domain.x_high + 1)),
        int(rng.integers(domain.y_low, domain.y_high + 1)),
    )


def _proposal(
    problem,
    catalog: SearchCatalog,
    domain: PlacementDomain,
    rng: np.random.Generator,
    *,
    anchor: tuple[int, int] | None = None,
) -> Proposal:
    x, y = anchor if anchor is not None else _draw_anchor(domain, rng)
    entry, exit_date = _draw_dates(problem, catalog, domain.block_id, rng)
    return Proposal(
        domain.block_id,
        domain.bay_id,
        x,
        y,
        domain.orientation_index,
        entry,
        exit_date,
    )


def _eligible_domains(
    catalog: SearchCatalog, present: set[int]
) -> tuple[PlacementDomain, ...]:
    return tuple(domain for domain in catalog.domains if domain.block_id not in present)


def _guided_domains(
    catalog: SearchCatalog, present: set[int]
) -> tuple[PlacementDomain, ...]:
    return tuple(
        domain
        for domain in catalog.domains
        if domain.block_id not in present
        and (domain.block_id, domain.orientation_index) in catalog.features
    )


def _resident_cells_by_residue(
    masks: MaskFactory,
    state: LogicalState,
) -> dict[tuple[int, int, int, int], tuple[tuple[int, int], ...]]:
    """Index resident local Full cells by block, band and R-cell residue."""

    result: dict[tuple[int, int, int, int], tuple[tuple[int, int], ...]] = {}
    for assignment in state.assignments:
        local = masks.local(assignment.block_id, assignment.orientation_index).full
        for band_index, band in enumerate(local):
            buckets: dict[tuple[int, int], list[tuple[int, int]]] = {}
            for u, v in band:
                buckets.setdefault((u % masks.r, v % masks.r), []).append((u, v))
            for residue, cells in buckets.items():
                result[(assignment.block_id, band_index, *residue)] = tuple(
                    sorted(cells)
                )
    return result


def _aligned_guided_proposal(
    problem,
    masks: MaskFactory,
    catalog: SearchCatalog,
    state: LogicalState,
    domains: tuple[PlacementDomain, ...],
    resident_cells: dict[tuple[int, int, int, int], tuple[tuple[int, int], ...]],
    rng: np.random.Generator,
    *,
    attempts: int = 64,
) -> Proposal | None:
    """Align a candidate merge-only cell with a resident cell at that Full band."""

    if not state.assignments or not domains:
        return None
    residents_by_bay: dict[int, tuple] = {}
    for bay_id in range(len(problem["bays"])):
        residents_by_bay[bay_id] = tuple(
            assignment for assignment in state.assignments if assignment.bay_id == bay_id
        )
    for _ in range(attempts):
        domain = domains[_rng_index(rng, len(domains))]
        residents = residents_by_bay[domain.bay_id]
        if not residents:
            continue
        feature_set = catalog.features[(domain.block_id, domain.orientation_index)]
        feature = feature_set[_rng_index(rng, len(feature_set))]
        candidate_cell = feature.extra_cells[
            _rng_index(rng, len(feature.extra_cells))
        ]
        resident = residents[_rng_index(rng, len(residents))]
        residue = (candidate_cell[0] % masks.r, candidate_cell[1] % masks.r)
        compatible = resident_cells.get(
            (resident.block_id, feature.band_index, *residue), ()
        )
        if not compatible:
            continue
        resident_local = compatible[_rng_index(rng, len(compatible))]
        target_u = resident_local[0] + resident.x * masks.r
        target_v = resident_local[1] + resident.y * masks.r
        delta_u = target_u - candidate_cell[0]
        delta_v = target_v - candidate_cell[1]
        if delta_u % masks.r or delta_v % masks.r:
            raise AssertionError("residue index admitted a noninteger anchor")
        anchor = (delta_u // masks.r, delta_v // masks.r)
        if not (
            domain.x_low <= anchor[0] <= domain.x_high
            and domain.y_low <= anchor[1] <= domain.y_high
        ):
            continue
        dates = _draw_overlapping_dates(
            problem,
            catalog,
            domain.block_id,
            resident.entry,
            resident.exit,
            rng,
        )
        if dates is None:
            continue
        return Proposal(
            domain.block_id,
            domain.bay_id,
            anchor[0],
            anchor[1],
            domain.orientation_index,
            dates[0],
            dates[1],
        )
    return None


def proposal_tuple(proposal: Proposal) -> tuple[int, int, int, int, int, int, int]:
    """Frozen serialization key used for sorting and deduplication."""

    return (
        proposal.block_id,
        proposal.orientation_index,
        proposal.bay_id,
        proposal.x,
        proposal.y,
        proposal.entry,
        proposal.exit,
    )


def proposal_from_tuple(values: tuple[int, int, int, int, int, int, int]) -> Proposal:
    block_id, orientation, bay_id, x, y, entry, exit_date = values
    return Proposal(block_id, bay_id, x, y, orientation, entry, exit_date)


def _nonreplacement_sample(
    ordered: tuple[tuple[int, int, int, int, int, int, int], ...],
    limit: int,
    rng: np.random.Generator,
) -> tuple[Proposal, ...]:
    if limit < 0:
        raise ValueError("sample limit must be nonnegative")
    if not ordered or limit == 0:
        return ()
    indices = rng.permutation(len(ordered))[: min(limit, len(ordered))]
    return tuple(proposal_from_tuple(ordered[int(index)]) for index in indices)


def generate_proposal_stream(
    problem,
    masks: MaskFactory,
    catalog: SearchCatalog,
    state: LogicalState,
    guided_rng: np.random.Generator,
    general_rng: np.random.Generator,
    *,
    guided_limit: int,
    general_limit: int,
    guided_pool_draws: int,
    general_pool_draws: int,
) -> tuple[tuple[tuple[Proposal, str], ...], StreamGenerationStats]:
    """Build the complete base stream before any proposal outcome is observed."""

    if min(guided_limit, general_limit, guided_pool_draws, general_pool_draws) < 0:
        raise ValueError("stream budgets must be nonnegative")
    present = {assignment.block_id for assignment in state.assignments}
    general = _eligible_domains(catalog, present)
    if not general:
        return (), StreamGenerationStats(0, 0, 0, 0, 0, 0)
    guided = _guided_domains(catalog, present)
    resident_cells = _resident_cells_by_residue(masks, state)
    guided_keys: set[tuple[int, int, int, int, int, int, int]] = set()
    # The empty base has no resident x candidate alignment and therefore an
    # empty guided domain by construction.
    if state.assignments and guided:
        for _ in range(guided_pool_draws):
            proposal = _aligned_guided_proposal(
                problem,
                masks,
                catalog,
                state,
                guided,
                resident_cells,
                guided_rng,
                attempts=1,
            )
            if proposal is not None:
                guided_keys.add(proposal_tuple(proposal))
    guided_ordered = tuple(sorted(guided_keys))
    guided_sample = _nonreplacement_sample(
        guided_ordered, guided_limit, guided_rng
    )
    guided_sample_keys = {proposal_tuple(proposal) for proposal in guided_sample}

    general_keys: set[tuple[int, int, int, int, int, int, int]] = set()
    for _ in range(general_pool_draws):
        domain = general[_rng_index(general_rng, len(general))]
        key = proposal_tuple(_proposal(problem, catalog, domain, general_rng))
        if key not in guided_sample_keys:
            general_keys.add(key)
    general_ordered = tuple(sorted(general_keys))
    general_sample = _nonreplacement_sample(
        general_ordered, general_limit, general_rng
    )
    stream = tuple(
        [(proposal, "geometry_guided") for proposal in guided_sample]
        + [(proposal, "general_pcg64") for proposal in general_sample]
    )
    stats = StreamGenerationStats(
        guided_raw_draws=(guided_pool_draws if state.assignments and guided else 0),
        guided_unique_pool_size=len(guided_ordered),
        guided_sample_size=len(guided_sample),
        general_raw_draws=general_pool_draws,
        general_unique_pool_size=len(general_ordered),
        general_sample_size=len(general_sample),
    )
    return stream, stats


def proposal_records(stream: Iterable[tuple[Proposal, str]]) -> list[dict]:
    return [
        {
            "stream_index": index,
            "stream_kind": kind,
            "block_id": proposal.block_id,
            "bay_id": proposal.bay_id,
            "x": proposal.x,
            "y": proposal.y,
            "orientation_index": proposal.orientation_index,
            "entry": proposal.entry,
            "exit": proposal.exit,
        }
        for index, (proposal, kind) in enumerate(stream)
    ]
