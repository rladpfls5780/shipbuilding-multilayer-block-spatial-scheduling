"""Incremental, versioned and bit-packed implementation of RasterEval (M2)."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import heapq
import json
from typing import Iterable

import numpy as np

from .contract import (
    ContractViolation,
    EventOrder,
    LogicalAssignment,
    LogicalState,
    Proposal,
    RasterEvalResult,
)
from .digests import array_mapping_digest, field_digest, packed_placement_digest
from .masks import MaskFactory, Representation
from .same_day import GroupOrderResult, derive_group_order


@dataclass(frozen=True, slots=True)
class PackedPlacement:
    """One translated placement in both sparse-cell and packed-word form."""

    block_id: int
    bay_id: int
    cells: tuple[tuple[int, ...], ...]
    words: np.ndarray

    def __post_init__(self) -> None:
        if self.words.dtype != np.uint64 or self.words.ndim != 2:
            raise TypeError("words must be a two-dimensional uint64 array")
        if len(self.cells) != self.words.shape[0]:
            raise ValueError("cells and words must use the same band count")
        rebuilt = np.zeros_like(self.words)
        for band, indices in enumerate(self.cells):
            if tuple(sorted(set(indices))) != indices:
                raise ValueError("placement cell indices must be unique and sorted")
            for index in indices:
                if not (0 <= index < self.words.shape[1] * 64):
                    raise ValueError("placement cell index is outside packed words")
                word_index, bit_index = divmod(index, 64)
                rebuilt[band, word_index] |= np.uint64(1) << np.uint64(bit_index)
        if not np.array_equal(rebuilt, self.words):
            raise ValueError("placement cells and packed words disagree")


@dataclass(frozen=True, slots=True)
class IntervalPayload:
    occupancy_words: np.ndarray
    resident_blocker_words: np.ndarray
    internal_event_keys: tuple[tuple[int, int, str], ...]
    digest: str


@dataclass(frozen=True, slots=True)
class GroupPayload:
    result: GroupOrderResult
    movers: tuple[int, ...]
    survivors: tuple[int, ...]
    survivor_blocker_words: np.ndarray
    digest: str


@dataclass(frozen=True, slots=True)
class M2Checkpoint:
    context_sha256: str
    state: LogicalState
    sequence: int


def _readonly(array: np.ndarray) -> np.ndarray:
    array.setflags(write=False)
    return array


def _hash_json(value) -> str:
    return sha256(
        json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode(
            "ascii"
        )
    ).hexdigest()


class AcceleratedEvaluator:
    """Stateful M2 evaluator with contributor counts, caches and packed masks.

    The logical state is the public semantic state.  Contributor fields,
    versions and caches are implementation details and are excluded from its
    digest.  All public mutations preserve a certified feasible state.
    """

    backend_name = "incremental_versioned_bitpacked"
    _INTERVAL_CACHE_LIMIT = 4096
    _GROUP_CACHE_LIMIT = 2048
    _PLACEMENT_CACHE_LIMIT = 8192
    _CONTEXT_ATTRIBUTES = frozenset(
        {
            "_masks",
            "_problem",
            "_representation",
            "_band_count",
            "_bay_shapes",
            "_word_counts",
            "_context_sha256",
            "_problem_sha256",
            "_raster_config_sha256",
            "_mask_catalog_sha256",
            "_context_sealed",
        }
    )

    def __setattr__(self, name: str, value) -> None:
        if getattr(self, "_context_sealed", False) and name in self._CONTEXT_ATTRIBUTES:
            raise AttributeError("AcceleratedEvaluator context is immutable")
        object.__setattr__(self, name, value)

    def __init__(
        self,
        problem: dict,
        representation: Representation,
        initial_state: LogicalState | None = None,
        *,
        mask_factory: MaskFactory | None = None,
    ):
        object.__setattr__(self, "_context_sealed", False)
        if representation not in ("full", "merge"):
            raise ValueError("representation must be 'full' or 'merge'")
        self._masks = mask_factory if mask_factory is not None else MaskFactory(problem)
        if mask_factory is not None:
            supplied = json.dumps(
                problem, ensure_ascii=True, sort_keys=True, separators=(",", ":")
            ).encode("ascii")
            if supplied != self._masks.problem_canonical_bytes:
                raise ContractViolation(
                    "CONTEXT_CHANGED", "problem and supplied mask catalog differ"
                )
        self._problem = self._masks.problem
        self._representation = representation
        self._band_count = self._masks.band_count(representation)
        self._bay_shapes = tuple(
            (
                int(bay["width"]) * self._masks.r,
                int(bay["height"]) * self._masks.r,
            )
            for bay in self._problem["bays"]
        )
        self._word_counts = tuple(
            (width * height + 63) // 64 for width, height in self._bay_shapes
        )
        (
            self._problem_sha256,
            self._raster_config_sha256,
            self._mask_catalog_sha256,
            self._context_sha256,
        ) = self._build_context_hashes()
        self._state = LogicalState()
        self._state_digest = self._state.digest()
        self._certified = True
        self._counts: dict[tuple[int, int], np.ndarray] = {}
        self._occupancy_words: dict[tuple[int, int], np.ndarray] = {}
        self._events: dict[tuple[int, int, str], set[int]] = {}
        self._placements: dict[int, PackedPlacement] = {}
        self._packed_placement_cache: dict[tuple[int, ...], PackedPlacement] = {}
        self._bay_versions = [0 for _ in self._problem["bays"]]
        self._interval_cache: dict[tuple, IntervalPayload] = {}
        self._entry_cache: dict[tuple, GroupPayload] = {}
        self._exit_cache: dict[tuple, GroupPayload] = {}
        self._cache_stats = {
            "interval_hits": 0,
            "interval_misses": 0,
            "entry_hits": 0,
            "entry_misses": 0,
            "exit_hits": 0,
            "exit_misses": 0,
        }
        self._checkpoint_sequence = 0
        self._audit_rebuild_state_sha256: str | None = None
        self._audit_rebuild_components = None
        self._audit_state_static: dict[str, object] | None = None
        self._audit_interval_payloads: dict[tuple, IntervalPayload] = {}
        self._audit_group_payloads: dict[tuple[int, int, str], GroupPayload] = {}
        self._audit_placement_payloads: dict[tuple[int, ...], PackedPlacement] = {}
        self._audit_placement_actuals: dict[tuple[int, ...], PackedPlacement] = {}
        self._audit_placement_mismatches: set[tuple[int, ...]] = set()
        object.__setattr__(self, "_context_sealed", True)
        if initial_state is not None and initial_state.assignments:
            self.bind_validated_state(initial_state)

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
    def state(self) -> LogicalState:
        return self._state

    @property
    def context_sha256(self) -> str:
        return self._context_sha256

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
    def bay_versions(self) -> tuple[int, ...]:
        return tuple(self._bay_versions)

    @property
    def cache_stats(self) -> dict[str, int]:
        return dict(self._cache_stats)

    def _build_context_hashes(self) -> tuple[str, str, str, str]:
        mask_catalog = [
            (
                block_id,
                orientation_index,
                self._masks.local(block_id, orientation_index).digest(
                    self._representation
                ),
            )
            for block_id, block in enumerate(self._problem["blocks"])
            for orientation_index, _ in enumerate(block["shape"])
        ]
        problem_sha256 = sha256(self._masks.problem_canonical_bytes).hexdigest()
        raster_config = {
            "cells_per_meter": self._masks.r,
            "cell_rule": "positive_intersection_area",
            "boundary_contact": "allowed",
            "representation": self._representation,
            "full_band_count": self._masks.full_band_count,
            "merge_rule": "cellwise_or_above_base",
        }
        raster_config_sha256 = _hash_json(raster_config)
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

    def _nonspatial_code(self, assignment: LogicalAssignment) -> str | None:
        if not (0 <= assignment.block_id < len(self._problem["blocks"])):
            return "INVALID_BLOCK"
        if not (0 <= assignment.bay_id < len(self._problem["bays"])):
            return "INVALID_BAY"
        block = self._problem["blocks"][assignment.block_id]
        if not (0 <= assignment.orientation_index < len(block["shape"])):
            return "INVALID_ORIENTATION"
        if assignment.entry < int(block["release_time"]):
            return "RELEASE_DATE"
        if assignment.exit - assignment.entry < int(block["processing_time"]):
            return "PROCESSING_TIME"
        return None

    def _placement_uncached(self, assignment: LogicalAssignment) -> PackedPlacement:
        if not self._masks.fits_bay(self._representation, assignment):
            raise ValueError("assignment does not fit its bay")
        width, height = self._bay_shapes[assignment.bay_id]
        word_count = self._word_counts[assignment.bay_id]
        masks = self._masks.for_assignment(self._representation, assignment)
        words = np.zeros((self._band_count, word_count), dtype=np.uint64)
        cells: list[tuple[int, ...]] = []
        for band, mask in enumerate(masks):
            indices = tuple(sorted(v * width + u for u, v in mask))
            cells.append(indices)
            for index in indices:
                word_index, bit_index = divmod(index, 64)
                words[band, word_index] |= np.uint64(1) << np.uint64(bit_index)
        if width * height % 64:
            valid_bits = width * height % 64
            padding_mask = ~((np.uint64(1) << np.uint64(valid_bits)) - np.uint64(1))
            if np.bitwise_and(words[:, -1], padding_mask).any():
                raise AssertionError("packed placement has nonzero padding bits")
        placement = PackedPlacement(
            assignment.block_id,
            assignment.bay_id,
            tuple(cells),
            _readonly(words),
        )
        return placement

    def _placement(self, assignment: LogicalAssignment) -> PackedPlacement:
        cache_key = (
            assignment.block_id,
            assignment.bay_id,
            assignment.x,
            assignment.y,
            assignment.orientation_index,
        )
        cached = self._packed_placement_cache.get(cache_key)
        if cached is not None:
            return cached
        placement = self._placement_uncached(assignment)
        self._cache_put(
            self._packed_placement_cache,
            cache_key,
            placement,
            self._PLACEMENT_CACHE_LIMIT,
        )
        return placement

    @staticmethod
    def _packed_overlap(first: np.ndarray, second: np.ndarray) -> bool:
        if first.dtype != np.uint64 or second.dtype != np.uint64:
            raise TypeError("packed overlap requires uint64 arrays")
        if first.shape != second.shape:
            raise ValueError("packed overlap requires identical array shapes")
        return bool(np.bitwise_and(first, second).any())

    def _blocked(self, moving: PackedPlacement, resident: PackedPlacement) -> bool:
        if moving.bay_id != resident.bay_id:
            return False
        for lower in range(self._band_count):
            for higher in range(lower, self._band_count):
                if self._packed_overlap(
                    moving.words[lower], resident.words[higher]
                ):
                    return True
        return False

    def _resident_blocker_words(
        self,
        bay_id: int,
        moving_ids: Iterable[int],
        placements: dict[int, PackedPlacement] | None = None,
    ) -> np.ndarray:
        """Cells in each resident band that block at least one listed mover."""

        blocker = self._empty_words(bay_id)
        source = self._placements if placements is None else placements
        for moving_id in moving_ids:
            moving = source[moving_id]
            swept = self._empty_words(bay_id)
            running = np.zeros(self._word_counts[bay_id], dtype=np.uint64)
            for higher in range(self._band_count):
                running |= moving.words[higher]
                swept[higher] = running
            blocker |= swept
        return blocker

    def _moving_blocker_words(
        self,
        bay_id: int,
        resident_ids: Iterable[int],
        placements: dict[int, PackedPlacement] | None = None,
    ) -> np.ndarray:
        """Cells forbidden to each band of a moving candidate by residents."""

        blocker = self._empty_words(bay_id)
        source = self._placements if placements is None else placements
        for resident_id in resident_ids:
            resident = source[resident_id]
            running = np.zeros(self._word_counts[bay_id], dtype=np.uint64)
            for lower in range(self._band_count - 1, -1, -1):
                running |= resident.words[lower]
                blocker[lower] |= running
        return blocker

    def _empty_counts(self, bay_id: int) -> np.ndarray:
        width, height = self._bay_shapes[bay_id]
        return np.zeros((self._band_count, width * height), dtype=np.uint16)

    def _empty_words(self, bay_id: int) -> np.ndarray:
        return np.zeros(
            (self._band_count, self._word_counts[bay_id]), dtype=np.uint64
        )

    @staticmethod
    def _cache_put(cache: dict, key: tuple, value, limit: int) -> None:
        if key in cache:
            cache[key] = value
            return
        while len(cache) >= limit:
            cache.pop(next(iter(cache)))
        cache[key] = value

    def _invalidate_bay_cache(self, bay_id: int) -> None:
        for cache in (self._interval_cache, self._entry_cache, self._exit_cache):
            stale = [key for key in cache if key[1] == bay_id]
            for key in stale:
                del cache[key]

    def _invalidate_audit_rebuild(self) -> None:
        self._audit_rebuild_state_sha256 = None
        self._audit_rebuild_components = None
        self._audit_state_static = None
        self._audit_interval_payloads.clear()
        self._audit_group_payloads.clear()

    def _set_word_bit(
        self, words: np.ndarray, band: int, index: int, occupied: bool
    ) -> None:
        word_index, bit_index = divmod(index, 64)
        bit = np.uint64(1) << np.uint64(bit_index)
        if occupied:
            words[band, word_index] |= bit
        else:
            words[band, word_index] &= ~bit

    def _preflight_add(self, assignment: LogicalAssignment, placement: PackedPlacement) -> None:
        if assignment.block_id in self._placements:
            raise ContractViolation(
                "INTERNAL_STATE_MISMATCH", "placement already exists before add"
            )
        for event_key in (
            (assignment.entry, assignment.bay_id, "entry"),
            (assignment.exit, assignment.bay_id, "exit"),
        ):
            if assignment.block_id in self._events.get(event_key, set()):
                raise ContractViolation(
                    "INTERNAL_STATE_MISMATCH", "event already exists before add"
                )
        for date in range(assignment.entry, assignment.exit):
            counts = self._counts.get((assignment.bay_id, date))
            if counts is None:
                continue
            words = self._occupancy_words.get((assignment.bay_id, date))
            if words is None or words.shape != placement.words.shape:
                raise ContractViolation(
                    "INTERNAL_STATE_MISMATCH", "packed field is missing or malformed"
                )
            for band, indices in enumerate(placement.cells):
                if indices and np.any(counts[band, list(indices)] == np.iinfo(np.uint16).max):
                    raise OverflowError("contributor count overflow")

    def _add_fields(self, assignment: LogicalAssignment, *, bump_version: bool) -> None:
        placement = self._placement(assignment)
        self._preflight_add(assignment, placement)
        self._certified = False
        bay_id = assignment.bay_id
        for date in range(assignment.entry, assignment.exit):
            key = (bay_id, date)
            counts = self._counts.setdefault(key, self._empty_counts(bay_id))
            words = self._occupancy_words.setdefault(key, self._empty_words(bay_id))
            for band, indices in enumerate(placement.cells):
                for index in indices:
                    old = int(counts[band, index])
                    counts[band, index] = old + 1
                    if old == 0:
                        self._set_word_bit(words, band, index, True)
        self._events.setdefault((assignment.entry, bay_id, "entry"), set()).add(
            assignment.block_id
        )
        self._events.setdefault((assignment.exit, bay_id, "exit"), set()).add(
            assignment.block_id
        )
        self._placements[assignment.block_id] = placement
        self._state = self._state.with_assignment(assignment)
        self._state_digest = self._state.digest()
        self._invalidate_audit_rebuild()
        self._certified = True
        if bump_version:
            self._bay_versions[bay_id] += 1
            self._invalidate_bay_cache(bay_id)

    def _preflight_remove(self, assignment: LogicalAssignment) -> PackedPlacement:
        placement = self._placements.get(assignment.block_id)
        if placement is None:
            raise ContractViolation("INTERNAL_STATE_MISMATCH", "placement is missing")
        for date in range(assignment.entry, assignment.exit):
            counts = self._counts.get((assignment.bay_id, date))
            if counts is None:
                raise ContractViolation("INTERNAL_STATE_MISMATCH", "count field is missing")
            words = self._occupancy_words.get((assignment.bay_id, date))
            if words is None or words.shape != placement.words.shape:
                raise ContractViolation(
                    "INTERNAL_STATE_MISMATCH", "packed field is missing or malformed"
                )
            for band, indices in enumerate(placement.cells):
                if indices and np.any(counts[band, list(indices)] == 0):
                    raise ContractViolation("INTERNAL_STATE_MISMATCH", "count underflow")
                for index in indices:
                    word_index, bit_index = divmod(index, 64)
                    bit = np.uint64(1) << np.uint64(bit_index)
                    if not bool(words[band, word_index] & bit):
                        raise ContractViolation(
                            "INTERNAL_STATE_MISMATCH",
                            "packed occupancy is absent before remove",
                        )
        for event_key in (
            (assignment.entry, assignment.bay_id, "entry"),
            (assignment.exit, assignment.bay_id, "exit"),
        ):
            if assignment.block_id not in self._events.get(event_key, set()):
                raise ContractViolation(
                    "INTERNAL_STATE_MISMATCH", "event is missing before remove"
                )
        return placement

    def _remove_fields(self, assignment: LogicalAssignment, *, bump_version: bool) -> None:
        placement = self._preflight_remove(assignment)
        self._certified = False
        bay_id = assignment.bay_id
        for date in range(assignment.entry, assignment.exit):
            key = (bay_id, date)
            counts = self._counts[key]
            words = self._occupancy_words[key]
            for band, indices in enumerate(placement.cells):
                for index in indices:
                    old = int(counts[band, index])
                    counts[band, index] = old - 1
                    if old == 1:
                        self._set_word_bit(words, band, index, False)
            if not counts.any():
                del self._counts[key]
                del self._occupancy_words[key]
        for key in (
            (assignment.entry, bay_id, "entry"),
            (assignment.exit, bay_id, "exit"),
        ):
            movers = self._events[key]
            movers.remove(assignment.block_id)
            if not movers:
                del self._events[key]
        del self._placements[assignment.block_id]
        self._state = self._state.without(assignment.block_id)
        self._state_digest = self._state.digest()
        self._invalidate_audit_rebuild()
        self._certified = True
        if bump_version:
            self._bay_versions[bay_id] += 1
            self._invalidate_bay_cache(bay_id)

    def _rebuild_components(
        self, state: LogicalState
    ) -> tuple[
        dict[tuple[int, int], np.ndarray],
        dict[tuple[int, int], np.ndarray],
        dict[tuple[int, int, str], set[int]],
        dict[int, PackedPlacement],
    ]:
        counts: dict[tuple[int, int], np.ndarray] = {}
        words: dict[tuple[int, int], np.ndarray] = {}
        events: dict[tuple[int, int, str], set[int]] = {}
        placements: dict[int, PackedPlacement] = {}
        for assignment in state.assignments:
            code = self._nonspatial_code(assignment)
            if code is not None:
                raise ContractViolation(
                    "BASE_STATE_NOT_VALIDATED",
                    f"base block {assignment.block_id}: {code}",
                )
            if not self._masks.fits_bay(self._representation, assignment):
                raise ContractViolation(
                    "BASE_STATE_NOT_VALIDATED",
                    f"base block {assignment.block_id} violates C0",
                )
            placement = self._placement_uncached(assignment)
            placements[assignment.block_id] = placement
            for date in range(assignment.entry, assignment.exit):
                key = (assignment.bay_id, date)
                day_counts = counts.setdefault(key, self._empty_counts(assignment.bay_id))
                day_words = words.setdefault(key, self._empty_words(assignment.bay_id))
                for band, indices in enumerate(placement.cells):
                    for index in indices:
                        old = int(day_counts[band, index])
                        day_counts[band, index] = old + 1
                        if old == 0:
                            self._set_word_bit(day_words, band, index, True)
                        if old >= 1:
                            raise ContractViolation(
                                "BASE_STATE_NOT_VALIDATED",
                                "base state violates C1",
                            )
            events.setdefault(
                (assignment.entry, assignment.bay_id, "entry"), set()
            ).add(assignment.block_id)
            events.setdefault(
                (assignment.exit, assignment.bay_id, "exit"), set()
            ).add(assignment.block_id)
        return counts, words, events, placements

    def _group_result_from(
        self,
        *,
        date: int,
        bay_id: int,
        kind: str,
        state: LogicalState,
        events: dict[tuple[int, int, str], set[int]],
        placements: dict[int, PackedPlacement],
    ) -> GroupOrderResult:
        movers = tuple(sorted(events.get((date, bay_id, kind), set())))
        survivors = tuple(
            assignment.block_id
            for assignment in state.assignments
            if assignment.bay_id == bay_id
            and assignment.entry < date < assignment.exit
        )
        return derive_group_order(
            movers,
            survivors,
            lambda moving, resident: self._blocked(
                placements[moving], placements[resident]
            ),
            kind,
        )

    def bind_validated_state(self, state: LogicalState) -> None:
        """Atomically rebuild and certify an externally supplied state."""

        counts, words, events, placements = self._rebuild_components(state)
        for date, bay_id, kind in sorted(events):
            result = self._group_result_from(
                date=date,
                bay_id=bay_id,
                kind=kind,
                state=state,
                events=events,
                placements=placements,
            )
            if not result.feasible:
                raise ContractViolation(
                    "BASE_STATE_NOT_VALIDATED",
                    f"base event {(date, bay_id, kind)} violates C2",
                )
        touched = set(range(len(self._problem["bays"])))
        self._counts = counts
        self._occupancy_words = words
        self._events = events
        self._placements = placements
        self._state = state
        self._state_digest = state.digest()
        self._invalidate_audit_rebuild()
        self._certified = True
        for bay_id in touched:
            self._bay_versions[bay_id] += 1
        self._interval_cache.clear()
        self._entry_cache.clear()
        self._exit_cache.clear()

    def _assert_bound_state(self, state: LogicalState) -> None:
        if (
            not self._certified
            or state != self._state
            or state.digest() != self._state_digest
        ):
            raise ContractViolation(
                "BASE_STATE_NOT_VALIDATED",
                "M2 is not bound to the supplied certified base state",
            )

    def _make_interval_payload(
        self,
        *,
        bay_id: int,
        entry: int,
        exit: int,
        words: dict[tuple[int, int], np.ndarray],
        events: dict[tuple[int, int, str], set[int]],
        placements: dict[int, PackedPlacement],
    ) -> IntervalPayload:
        occupancy = self._empty_words(bay_id)
        for date in range(entry, exit):
            day_words = words.get((bay_id, date))
            if day_words is not None:
                occupancy |= day_words
        event_keys = tuple(
            sorted(
                event_key
                for event_key in events
                if event_key[1] == bay_id and entry < event_key[0] < exit
            )
        )
        moving_ids = tuple(
            sorted(
                {
                    block_id
                    for event_key in event_keys
                    for block_id in events[event_key]
                }
            )
        )
        resident_blocker = self._resident_blocker_words(
            bay_id, moving_ids, placements
        )
        digest = self._interval_digest(occupancy, resident_blocker, event_keys)
        return IntervalPayload(
            _readonly(occupancy),
            _readonly(resident_blocker),
            event_keys,
            digest,
        )

    def _interval_payload(self, bay_id: int, entry: int, exit: int) -> IntervalPayload:
        key = (
            self._context_sha256,
            bay_id,
            entry,
            exit,
            self._bay_versions[bay_id],
        )
        cached = self._interval_cache.get(key)
        if cached is not None:
            self._cache_stats["interval_hits"] += 1
            return cached
        self._cache_stats["interval_misses"] += 1
        payload = self._make_interval_payload(
            bay_id=bay_id,
            entry=entry,
            exit=exit,
            words=self._occupancy_words,
            events=self._events,
            placements=self._placements,
        )
        self._cache_put(
            self._interval_cache,
            key,
            payload,
            self._INTERVAL_CACHE_LIMIT,
        )
        return payload

    @staticmethod
    def _interval_digest(
        occupancy: np.ndarray,
        resident_blocker: np.ndarray,
        event_keys: tuple[tuple[int, int, str], ...],
    ) -> str:
        digest = sha256()
        digest.update(occupancy.tobytes(order="C"))
        digest.update(resident_blocker.tobytes(order="C"))
        digest.update(json.dumps(event_keys, separators=(",", ":")).encode("ascii"))
        return digest.hexdigest()

    @staticmethod
    def _result_from_edges(
        movers: Iterable[int], edges: Iterable[tuple[int, int]]
    ) -> GroupOrderResult:
        mover_ids = tuple(sorted(movers))
        edge_ids = tuple(sorted(set(edges)))
        outgoing = {block_id: [] for block_id in mover_ids}
        indegree = {block_id: 0 for block_id in mover_ids}
        for source, target in edge_ids:
            if source not in indegree or target not in indegree:
                raise ContractViolation(
                    "INTERNAL_STATE_MISMATCH", "cached graph edge has an unknown node"
                )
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
            unresolved = tuple(
                sorted(block_id for block_id, degree in indegree.items() if degree > 0)
            )
            return GroupOrderResult(False, (), edge_ids, (), unresolved)
        return GroupOrderResult(True, tuple(order), edge_ids, (), ())

    def _make_group_payload(
        self,
        *,
        date: int,
        bay_id: int,
        kind: str,
        state: LogicalState,
        events: dict[tuple[int, int, str], set[int]],
        placements: dict[int, PackedPlacement],
    ) -> GroupPayload:
        movers = tuple(sorted(events.get((date, bay_id, kind), set())))
        survivors = tuple(
            assignment.block_id
            for assignment in state.assignments
            if assignment.bay_id == bay_id
            and assignment.entry < date < assignment.exit
        )
        result = self._group_result_from(
            date=date,
            bay_id=bay_id,
            kind=kind,
            state=state,
            events=events,
            placements=placements,
        )
        survivor_blocker = self._moving_blocker_words(
            bay_id, survivors, placements
        )
        digest = self._group_payload_digest(
            result, movers, survivors, survivor_blocker
        )
        payload = GroupPayload(
            result,
            movers,
            survivors,
            _readonly(survivor_blocker),
            digest,
        )
        return payload

    @classmethod
    def _group_payload_digest(
        cls,
        result: GroupOrderResult,
        movers: tuple[int, ...],
        survivors: tuple[int, ...],
        survivor_blocker: np.ndarray,
    ) -> str:
        digest = sha256(b"storm-group-payload-v2\0")
        digest.update(
            json.dumps(
                {
                    "result": cls._group_payload_record(result),
                    "movers": movers,
                    "survivors": survivors,
                },
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("ascii")
        )
        digest.update(survivor_blocker.tobytes(order="C"))
        return digest.hexdigest()

    def _base_group_payload(self, date: int, bay_id: int, kind: str) -> GroupPayload:
        cache = self._exit_cache if kind == "exit" else self._entry_cache
        key = (
            self._context_sha256,
            bay_id,
            date,
            self._bay_versions[bay_id],
        )
        cached = cache.get(key)
        if cached is not None:
            self._cache_stats[f"{kind}_hits"] += 1
            return cached
        self._cache_stats[f"{kind}_misses"] += 1
        payload = self._make_group_payload(
            date=date,
            bay_id=bay_id,
            kind=kind,
            state=self._state,
            events=self._events,
            placements=self._placements,
        )
        self._cache_put(cache, key, payload, self._GROUP_CACHE_LIMIT)
        return payload

    def _base_group_result(self, date: int, bay_id: int, kind: str) -> GroupOrderResult:
        return self._base_group_payload(date, bay_id, kind).result

    def _endpoint_group(
        self,
        candidate: LogicalAssignment,
        candidate_placement: PackedPlacement,
        kind: str,
    ) -> GroupOrderResult:
        date = candidate.exit if kind == "exit" else candidate.entry
        base = self._base_group_payload(date, candidate.bay_id, kind)
        if not base.result.feasible:
            raise ContractViolation(
                "BASE_STATE_NOT_VALIDATED", "cached base event is infeasible"
            )
        if self._packed_overlap(
            candidate_placement.words, base.survivor_blocker_words
        ):
            blockers = tuple(
                (candidate.block_id, resident_id)
                for resident_id in base.survivors
                if self._blocked(candidate_placement, self._placements[resident_id])
            )
            return GroupOrderResult(False, (), (), blockers, ())

        edges = set(base.result.edges)
        for mover_id in base.movers:
            mover = self._placements[mover_id]
            if self._blocked(candidate_placement, mover):
                edges.add(
                    (mover_id, candidate.block_id)
                    if kind == "exit"
                    else (candidate.block_id, mover_id)
                )
            if self._blocked(mover, candidate_placement):
                edges.add(
                    (candidate.block_id, mover_id)
                    if kind == "exit"
                    else (mover_id, candidate.block_id)
                )
        return self._result_from_edges(base.movers + (candidate.block_id,), edges)

    @staticmethod
    def _event_sort_key(key: tuple[int, int, str]) -> tuple[int, int, int]:
        date, bay_id, kind = key
        return (date, 0 if kind == "exit" else 1, bay_id)

    def evaluate(self, state: LogicalState, proposal: Proposal) -> RasterEvalResult:
        self._assert_bound_state(state)
        if state.get(proposal.block_id) is not None:
            raise ContractViolation(
                "CANDIDATE_ALREADY_PRESENT",
                "RasterEval requires a base state without the proposal block",
            )
        try:
            candidate = proposal.to_assignment()
        except (TypeError, ValueError) as exc:
            raise ContractViolation("INVALID_PROPOSAL", str(exc)) from exc
        code = self._nonspatial_code(candidate)
        if code is not None:
            raise ContractViolation(
                "NONSPATIAL_PRECONDITION_FAILED",
                f"block {candidate.block_id}: {code}",
            )
        if not self._masks.fits_bay(self._representation, candidate):
            return RasterEvalResult.rejected_result("C0_OUTSIDE_BAY")
        candidate_placement = self._placement(candidate)
        interval = self._interval_payload(
            candidate.bay_id, candidate.entry, candidate.exit
        )
        if self._packed_overlap(candidate_placement.words, interval.occupancy_words):
            return RasterEvalResult.rejected_result("C1_OVERLAP")

        if self._packed_overlap(
            candidate_placement.words, interval.resident_blocker_words
        ):
            return RasterEvalResult.rejected_result("C2_MID_EVENT_BLOCKED")

        exit_result = self._endpoint_group(candidate, candidate_placement, "exit")
        if not exit_result.feasible:
            return RasterEvalResult.rejected_result(
                "C2_EXIT_SURVIVOR_BLOCKED"
                if exit_result.survivor_blockers
                else "C2_EXIT_CYCLE"
            )
        entry_result = self._endpoint_group(candidate, candidate_placement, "entry")
        if not entry_result.feasible:
            return RasterEvalResult.rejected_result(
                "C2_ENTRY_SURVIVOR_BLOCKED"
                if entry_result.survivor_blockers
                else "C2_ENTRY_CYCLE"
            )

        proposed = state.with_assignment(candidate)
        event_keys = set(self._events)
        event_keys.add((candidate.entry, candidate.bay_id, "entry"))
        event_keys.add((candidate.exit, candidate.bay_id, "exit"))
        orders: list[EventOrder] = []
        for date, bay_id, kind in sorted(event_keys, key=self._event_sort_key):
            if (
                bay_id == candidate.bay_id
                and date == candidate.exit
                and kind == "exit"
            ):
                result = exit_result
            elif (
                bay_id == candidate.bay_id
                and date == candidate.entry
                and kind == "entry"
            ):
                result = entry_result
            else:
                result = self._base_group_result(date, bay_id, kind)
            if not result.feasible:
                raise ContractViolation(
                    "BASE_STATE_NOT_VALIDATED",
                    f"proposal-independent event {(date, bay_id, kind)} is infeasible",
                )
            orders.append(EventOrder(date, bay_id, kind.upper(), result.order))
        return RasterEvalResult.accepted_result(proposed, orders)

    def commit(self, proposal: Proposal) -> RasterEvalResult:
        result = self.evaluate(self._state, proposal)
        if result.accepted:
            self._add_fields(proposal.to_assignment(), bump_version=True)
            if self._state != result.post_state:
                raise AssertionError("incremental commit differs from evaluated post-state")
        return result

    def remove(self, block_id: int) -> LogicalAssignment:
        assignment = self._state.get(block_id)
        if assignment is None:
            raise ContractViolation("BLOCK_NOT_PRESENT", f"block {block_id} is absent")
        self._remove_fields(assignment, bump_version=True)
        return assignment

    def checkpoint(self) -> M2Checkpoint:
        self._checkpoint_sequence += 1
        return M2Checkpoint(
            self._context_sha256, self._state, self._checkpoint_sequence
        )

    def rollback(self, checkpoint: M2Checkpoint) -> None:
        if checkpoint.context_sha256 != self._context_sha256:
            raise ContractViolation("CHECKPOINT_CONTEXT_MISMATCH", "wrong evaluator")
        before = {a.block_id: a for a in self._state.assignments}
        after = {a.block_id: a for a in checkpoint.state.assignments}
        touched: set[int] = set()
        for block_id in set(before).union(after):
            if before.get(block_id) != after.get(block_id):
                if block_id in before:
                    touched.add(before[block_id].bay_id)
                if block_id in after:
                    touched.add(after[block_id].bay_id)
        counts, words, events, placements = self._rebuild_components(checkpoint.state)
        for date, bay_id, kind in sorted(events):
            result = self._group_result_from(
                date=date,
                bay_id=bay_id,
                kind=kind,
                state=checkpoint.state,
                events=events,
                placements=placements,
            )
            if not result.feasible:
                raise ContractViolation(
                    "CHECKPOINT_NOT_VALIDATED", "checkpoint state is infeasible"
                )
        self._counts = counts
        self._occupancy_words = words
        self._events = events
        self._placements = placements
        self._state = checkpoint.state
        self._state_digest = checkpoint.state.digest()
        self._invalidate_audit_rebuild()
        self._certified = True
        for bay_id in touched:
            self._bay_versions[bay_id] += 1
            self._invalidate_bay_cache(bay_id)

    def _field_digest(
        self,
        counts: dict[tuple[int, int], np.ndarray],
        events: dict[tuple[int, int, str], set[int]],
    ) -> str:
        return field_digest(counts, events)

    @staticmethod
    def _word_field_digest(words: dict[tuple[int, int], np.ndarray]) -> str:
        return array_mapping_digest(words, domain=b"storm-packed-field-v2")

    @staticmethod
    def _placement_digest(placements: dict[int, PackedPlacement]) -> str:
        return packed_placement_digest(placements)

    def incremental_field_digest(self) -> str:
        return self._field_digest(self._counts, self._events)

    def rebuilt_field_digest(self) -> str:
        counts, _, events, _ = self._rebuild_components(self._state)
        return self._field_digest(counts, events)

    def incremental_word_field_digest(self) -> str:
        return self._word_field_digest(self._occupancy_words)

    def rebuilt_word_field_digest(self) -> str:
        _, words, _, _ = self._rebuild_components(self._state)
        return self._word_field_digest(words)

    def incremental_placement_digest(self) -> str:
        return self._placement_digest(self._placements)

    def rebuilt_placement_digest(self) -> str:
        _, _, _, placements = self._rebuild_components(self._state)
        return self._placement_digest(placements)

    def audit_cache_payloads(self) -> tuple[tuple[str, tuple], ...]:
        """Return all reachable cache mismatches against independent recomputation."""
        return self.audit_snapshot()["cache_mismatches"]

    @staticmethod
    def _group_payload_record(result: GroupOrderResult) -> tuple:
        return (
            result.feasible,
            result.order,
            result.edges,
            result.survivor_blockers,
            result.unresolved_nodes,
        )

    def _group_cache_record(self, payload: GroupPayload) -> tuple:
        actual_digest = self._group_payload_digest(
            payload.result,
            payload.movers,
            payload.survivors,
            payload.survivor_blocker_words,
        )
        return (
            self._group_payload_record(payload.result),
            payload.movers,
            payload.survivors,
            actual_digest,
            payload.digest,
        )

    def cache_payload_digests(self) -> tuple[str, str]:
        """Hash reachable cached payloads and fresh logical-state recomputations."""
        audit = self.audit_snapshot(full_placement_cache=True)
        return audit["stored_cache_sha256"], audit["rebuilt_cache_sha256"]

    def padding_nonzero_bits(self) -> int:
        """Count forbidden one-bits outside every bay's valid cell range."""

        total = 0
        arrays = list(self._occupancy_words.values()) + [
            placement.words for placement in self._placements.values()
        ]
        bay_ids = [key[0] for key in self._occupancy_words] + [
            placement.bay_id for placement in self._placements.values()
        ]
        for bay_id, words in zip(bay_ids, arrays, strict=True):
            width, height = self._bay_shapes[bay_id]
            valid_bits = width * height % 64
            if not valid_bits:
                continue
            padding_mask = ~(
                (np.uint64(1) << np.uint64(valid_bits)) - np.uint64(1)
            )
            total += sum(
                int(value).bit_count()
                for value in np.bitwise_and(words[:, -1], padding_mask)
            )
        return total

    def audit_snapshot(self, *, full_placement_cache: bool = False) -> dict[str, object]:
        """Rebuild every decision-bearing field once and return audit digests."""

        if self._audit_rebuild_state_sha256 != self._state_digest:
            self._audit_rebuild_components = self._rebuild_components(self._state)
            self._audit_rebuild_state_sha256 = self._state_digest
            self._audit_interval_payloads.clear()
            self._audit_group_payloads = {}
            (
                rebuilt_counts,
                rebuilt_words,
                rebuilt_events,
                rebuilt_placements,
            ) = self._audit_rebuild_components
            for date, bay_id, kind in sorted(rebuilt_events):
                self._audit_group_payloads[(date, bay_id, kind)] = (
                    self._make_group_payload(
                        date=date,
                        bay_id=bay_id,
                        kind=kind,
                        state=self._state,
                        events=rebuilt_events,
                        placements=rebuilt_placements,
                    )
                )
            self._audit_state_static = {
                "rebuilt_field_sha256": self._field_digest(
                    rebuilt_counts, rebuilt_events
                ),
                "rebuilt_word_sha256": self._word_field_digest(rebuilt_words),
                "rebuilt_placement_sha256": self._placement_digest(
                    rebuilt_placements
                ),
                "infeasible_event_groups": sum(
                    not payload.result.feasible
                    for payload in self._audit_group_payloads.values()
                ),
            }
        (
            rebuilt_counts,
            rebuilt_words,
            rebuilt_events,
            rebuilt_placements,
        ) = self._audit_rebuild_components
        cache_mismatches: list[tuple[str, tuple]] = []
        stored_cache_records: list[tuple] = []
        rebuilt_cache_records: list[tuple] = []
        for key, payload in sorted(self._interval_cache.items()):
            _, bay_id, entry, exit, version = key
            if version != self._bay_versions[bay_id]:
                continue
            rebuilt_payload = self._audit_interval_payloads.get(key)
            if rebuilt_payload is None:
                rebuilt_payload = self._make_interval_payload(
                    bay_id=bay_id,
                    entry=entry,
                    exit=exit,
                    words=rebuilt_words,
                    events=rebuilt_events,
                    placements=rebuilt_placements,
                )
                self._audit_interval_payloads[key] = rebuilt_payload
            stored_actual_digest = self._interval_digest(
                payload.occupancy_words,
                payload.resident_blocker_words,
                payload.internal_event_keys,
            )
            stored_record = (
                "interval",
                key,
                stored_actual_digest,
                payload.digest,
            )
            rebuilt_record = (
                "interval",
                key,
                rebuilt_payload.digest,
                rebuilt_payload.digest,
            )
            stored_cache_records.append(stored_record)
            rebuilt_cache_records.append(rebuilt_record)
            if stored_record != rebuilt_record:
                cache_mismatches.append(("interval", key))
        for kind, cache in (("entry", self._entry_cache), ("exit", self._exit_cache)):
            for key, payload in sorted(cache.items()):
                _, bay_id, date, version = key
                if version != self._bay_versions[bay_id]:
                    continue
                group_key = (date, bay_id, kind)
                rebuilt = self._audit_group_payloads.get(group_key)
                if rebuilt is None:
                    rebuilt = self._make_group_payload(
                        date=date,
                        bay_id=bay_id,
                        kind=kind,
                        state=self._state,
                        events=rebuilt_events,
                        placements=rebuilt_placements,
                    )
                    self._audit_group_payloads[group_key] = rebuilt
                stored_record = (kind, key, self._group_cache_record(payload))
                rebuilt_record = (kind, key, self._group_cache_record(rebuilt))
                stored_cache_records.append(stored_record)
                rebuilt_cache_records.append(rebuilt_record)
                if stored_record != rebuilt_record:
                    cache_mismatches.append((kind, key))
        for key, payload in sorted(self._packed_placement_cache.items()):
            rebuilt = self._audit_placement_payloads.get(key)
            if (
                rebuilt is not None
                and self._audit_placement_actuals.get(key) is payload
                and not full_placement_cache
            ):
                continue
            if rebuilt is None or full_placement_cache:
                block_id, bay_id, x, y, orientation_index = key
                block = self._problem["blocks"][block_id]
                entry = int(block["release_time"])
                rebuilt = self._placement_uncached(
                    LogicalAssignment(
                        block_id=block_id,
                        bay_id=bay_id,
                        x=x,
                        y=y,
                        orientation_index=orientation_index,
                        entry=entry,
                        exit=entry + int(block["processing_time"]),
                    )
                )
                self._audit_placement_payloads[key] = rebuilt
            self._audit_placement_actuals[key] = payload
            stored_digest = self._placement_digest({payload.block_id: payload})
            rebuilt_digest = self._placement_digest({rebuilt.block_id: rebuilt})
            stored_record = ("placement", key, stored_digest)
            rebuilt_record = ("placement", key, rebuilt_digest)
            if stored_record != rebuilt_record:
                self._audit_placement_mismatches.add(key)
            else:
                self._audit_placement_mismatches.discard(key)
        cache_mismatches.extend(
            ("placement", key) for key in sorted(self._audit_placement_mismatches)
        )
        assert self._audit_state_static is not None
        stale_cache_entries = sum(
            key[-1] != self._bay_versions[key[1]]
            for cache in (self._interval_cache, self._entry_cache, self._exit_cache)
            for key in cache
        )
        return {
            "incremental_field_sha256": self._field_digest(
                self._counts, self._events
            ),
            "rebuilt_field_sha256": self._audit_state_static[
                "rebuilt_field_sha256"
            ],
            "incremental_word_sha256": self._word_field_digest(
                self._occupancy_words
            ),
            "rebuilt_word_sha256": self._audit_state_static[
                "rebuilt_word_sha256"
            ],
            "incremental_placement_sha256": self._placement_digest(
                self._placements
            ),
            "rebuilt_placement_sha256": self._audit_state_static[
                "rebuilt_placement_sha256"
            ],
            "stored_cache_sha256": _hash_json(stored_cache_records),
            "rebuilt_cache_sha256": _hash_json(rebuilt_cache_records),
            "cache_mismatches": tuple(cache_mismatches),
            "padding_nonzero_bits": self.padding_nonzero_bits(),
            "infeasible_event_groups": self._audit_state_static[
                "infeasible_event_groups"
            ],
            "cache_entry_count": (
                len(self._interval_cache)
                + len(self._entry_cache)
                + len(self._exit_cache)
            ),
            "placement_cache_entry_count": len(self._packed_placement_cache),
            "placement_cache_mismatches": len(
                self._audit_placement_mismatches
            ),
            "stale_cache_entries": stale_cache_entries,
        }

    def assert_internal_consistency(self) -> None:
        if self._state.digest() != self._state_digest:
            raise ContractViolation("INTERNAL_STATE_MISMATCH", "state digest differs")
        audit = self.audit_snapshot(full_placement_cache=True)
        if audit["incremental_field_sha256"] != audit["rebuilt_field_sha256"]:
            raise ContractViolation("INTERNAL_STATE_MISMATCH", "field digest differs")
        if audit["incremental_word_sha256"] != audit["rebuilt_word_sha256"]:
            raise ContractViolation(
                "INTERNAL_STATE_MISMATCH", "packed occupancy field differs"
            )
        if (
            audit["incremental_placement_sha256"]
            != audit["rebuilt_placement_sha256"]
        ):
            raise ContractViolation(
                "INTERNAL_STATE_MISMATCH", "translated placement differs"
            )
        if audit["cache_mismatches"]:
            raise ContractViolation("INTERNAL_STATE_MISMATCH", "cache payload differs")
        if audit["infeasible_event_groups"]:
            raise ContractViolation(
                "INTERNAL_STATE_MISMATCH", "rebuilt event DAG is infeasible"
            )
        for key, counts in self._counts.items():
            words = self._occupancy_words.get(key)
            if words is None:
                raise ContractViolation(
                    "INTERNAL_STATE_MISMATCH", "packed occupancy field is missing"
                )
            rebuilt_words = self._empty_words(key[0])
            for band, cell in np.argwhere(counts > 0):
                self._set_word_bit(rebuilt_words, int(band), int(cell), True)
            if not np.array_equal(words, rebuilt_words):
                raise ContractViolation(
                    "INTERNAL_STATE_MISMATCH",
                    "packed occupancy does not equal positive contributor counts",
                )
        if set(self._occupancy_words) != set(self._counts):
            raise ContractViolation(
                "INTERNAL_STATE_MISMATCH", "count and packed-field keys differ"
            )
        if audit["padding_nonzero_bits"]:
            raise ContractViolation("INTERNAL_STATE_MISMATCH", "nonzero padding bit")

