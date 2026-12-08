"""Cellwise-OR Flat masks without modifying the frozen CORE240 code."""

from __future__ import annotations

from functools import lru_cache

from storm_core.masks import (
    LocalMasks,
    MaskFactory,
    as_fraction,
    normalize_rings,
    rasterize_shapely,
)


class FlatMaskFactory(MaskFactory):
    """Expose the OR of all physical layers as one representation band."""

    @property
    def full_band_count(self) -> int:
        return 1

    def band_count(self, representation: str) -> int:
        if representation not in ("full", "merge"):
            raise ValueError("representation must be 'full' or 'merge'")
        return 1

    @lru_cache(maxsize=None)
    def local(self, block_id: int, orientation_index: int) -> LocalMasks:
        block = self.problem["blocks"][block_id]
        orientation = block["shape"][orientation_index]
        layers = orientation["layers"]
        if not layers or not layers[0]:
            raise ValueError(
                f"block {block_id} orientation {orientation_index} has no base layer"
            )
        ref = (as_fraction(layers[0][0][0]), as_fraction(layers[0][0][1]))
        physical = []
        for layer in layers:
            ring, _ = normalize_rings(layer, ref)
            mask = rasterize_shapely(ring, self.r)
            if not mask:
                raise ValueError(
                    f"block {block_id} orientation {orientation_index} has an empty raster layer"
                )
            physical.append(mask)
        flat = frozenset().union(*physical)
        single_band = (flat,)
        return LocalMasks(single_band, single_band)

