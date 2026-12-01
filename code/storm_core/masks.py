"""Audited Full and Merge raster masks on the fixed R=2 grid."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import json
import struct
from types import MappingProxyType
from typing import Any
from typing import Literal

from .raster import as_fraction, normalize_rings, rasterize_shapely

from .contract import LogicalAssignment


Cell = tuple[int, int]
BandMask = frozenset[Cell]
Representation = Literal["full", "merge"]


def _freeze_json(value: Any) -> Any:
    """Recursively freeze a JSON value without changing its scalar values."""

    if isinstance(value, dict):
        return MappingProxyType({key: _freeze_json(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_json(item) for item in value)
    return value


def _mask_digest(masks: tuple[BandMask, ...]) -> str:
    digest = sha256()
    digest.update(struct.pack(">Q", len(masks)))
    for band_index, mask in enumerate(masks):
        digest.update(struct.pack(">QQ", band_index, len(mask)))
        for u, v in sorted(mask):
            digest.update(struct.pack(">qq", u, v))
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class LocalMasks:
    full: tuple[BandMask, ...]
    merge: tuple[BandMask, ...]

    def for_representation(self, representation: Representation) -> tuple[BandMask, ...]:
        if representation == "full":
            return self.full
        if representation == "merge":
            return self.merge
        raise ValueError("representation must be 'full' or 'merge'")

    def digest(self, representation: Representation) -> str:
        return _mask_digest(self.for_representation(representation))


class MaskFactory:
    """Create masks from an immutable, evaluator-owned problem snapshot."""

    __slots__ = (
        "_problem",
        "_problem_canonical_bytes",
        "_r",
        "_full_band_count",
        "_sealed",
    )

    def __init__(self, problem: dict, cells_per_meter: int = 2):
        if cells_per_meter != 2:
            raise ValueError("the frozen experiment grid requires R=2 cells/m")
        canonical = json.dumps(
            problem, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        ).encode("ascii")
        snapshot = json.loads(canonical.decode("ascii"))
        if not isinstance(snapshot, dict):
            raise TypeError("problem must be a JSON object")
        frozen_problem = _freeze_json(snapshot)
        full_band_count = max(
            len(orientation["layers"])
            for block in frozen_problem["blocks"]
            for orientation in block["shape"]
        )
        if full_band_count < 1:
            raise ValueError("the problem must contain at least one physical layer")
        object.__setattr__(self, "_problem", frozen_problem)
        object.__setattr__(self, "_problem_canonical_bytes", canonical)
        object.__setattr__(self, "_r", cells_per_meter)
        object.__setattr__(self, "_full_band_count", full_band_count)
        object.__setattr__(self, "_sealed", True)

    def __setattr__(self, name: str, value: Any) -> None:
        if getattr(self, "_sealed", False):
            raise AttributeError("MaskFactory context is immutable")
        object.__setattr__(self, name, value)

    @property
    def problem(self):
        return self._problem

    @property
    def problem_canonical_bytes(self) -> bytes:
        return self._problem_canonical_bytes

    @property
    def r(self) -> int:
        return self._r

    @property
    def full_band_count(self) -> int:
        return self._full_band_count

    def band_count(self, representation: Representation) -> int:
        if representation == "full":
            return self.full_band_count
        if representation == "merge":
            return min(self.full_band_count, 2)
        raise ValueError("representation must be 'full' or 'merge'")

    @lru_cache(maxsize=None)
    def local(self, block_id: int, orientation_index: int) -> LocalMasks:
        block = self.problem["blocks"][block_id]
        orientation = block["shape"][orientation_index]
        layers = orientation["layers"]
        if not layers or not layers[0]:
            raise ValueError(f"block {block_id} orientation {orientation_index} has no base layer")
        ref = (as_fraction(layers[0][0][0]), as_fraction(layers[0][0][1]))
        full: list[BandMask] = []
        for layer in layers:
            ring, _ = normalize_rings(layer, ref)
            mask = rasterize_shapely(ring, self.r)
            if not mask:
                raise ValueError(
                    f"block {block_id} orientation {orientation_index} has an empty raster layer"
                )
            full.append(mask)
        upper = frozenset().union(*full[1:]) if len(full) > 1 else frozenset()
        padded_full = tuple(full) + (frozenset(),) * (self.full_band_count - len(full))
        merge = (full[0], upper) if self.full_band_count > 1 else (full[0],)
        return LocalMasks(padded_full, merge)

    @lru_cache(maxsize=None)
    def shifted(
        self,
        representation: Representation,
        block_id: int,
        orientation_index: int,
        x: int,
        y: int,
    ) -> tuple[BandMask, ...]:
        du, dv = x * self.r, y * self.r
        return tuple(
            frozenset((u + du, v + dv) for u, v in mask)
            for mask in self.local(block_id, orientation_index).for_representation(representation)
        )

    def for_assignment(
        self, representation: Representation, assignment: LogicalAssignment
    ) -> tuple[BandMask, ...]:
        return self.shifted(
            representation,
            assignment.block_id,
            assignment.orientation_index,
            assignment.x,
            assignment.y,
        )

    def fits_bay(
        self, representation: Representation, assignment: LogicalAssignment
    ) -> bool:
        bay = self.problem["bays"][assignment.bay_id]
        width_cells = int(bay["width"]) * self.r
        height_cells = int(bay["height"]) * self.r
        return all(
            0 <= u < width_cells and 0 <= v < height_cells
            for mask in self.for_assignment(representation, assignment)
            for u, v in mask
        )


def same_level_overlap(
    first: tuple[BandMask, ...], second: tuple[BandMask, ...]
) -> bool:
    if len(first) != len(second):
        raise ValueError("band masks must use the same global band count")
    return any(not first[h].isdisjoint(second[h]) for h in range(len(first)))


def vertical_move_blocked(
    moving: tuple[BandMask, ...], resident: tuple[BandMask, ...]
) -> bool:
    """Return whether the moving block is blocked under the l_moving <= l_resident rule."""

    if len(moving) != len(resident):
        raise ValueError("band masks must use the same global band count")

    return any(
        not moving[lower].isdisjoint(resident[higher])
        for lower in range(len(moving))
        for higher in range(lower, len(resident))
    )

