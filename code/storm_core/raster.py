"""Package-local canonical polygon-to-cell conversion used by all evaluators."""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction
import math
from typing import Any, Sequence

import numpy as np
import shapely
from shapely.geometry import Polygon


def as_fraction(value: Any) -> Fraction:
    """Preserve JSON decimals and literal test floats as decimal-exact values."""

    if isinstance(value, Fraction):
        return value
    if isinstance(value, Decimal):
        return Fraction(value)
    if isinstance(value, float):
        return Fraction(str(value))
    return Fraction(value)


def normalize_rings(
    layer: Sequence[Sequence[Any]], ref: tuple[Fraction, Fraction]
) -> tuple[
    tuple[tuple[float, float], ...],
    tuple[tuple[Fraction, Fraction], ...],
]:
    """Return float and exact views of one reference-point-normalized ring."""

    rx, ry = ref
    exact = tuple(
        (as_fraction(point[0]) - rx, as_fraction(point[1]) - ry)
        for point in layer
    )
    return tuple((float(x), float(y)) for x, y in exact), exact


def _cell_bounds(poly: Polygon, cells_per_meter: int) -> tuple[int, int, int, int]:
    min_x, min_y, max_x, max_y = poly.bounds
    return (
        math.floor(min_x * cells_per_meter),
        math.ceil(max_x * cells_per_meter),
        math.floor(min_y * cells_per_meter),
        math.ceil(max_y * cells_per_meter),
    )


def rasterize_shapely(
    ring: tuple[tuple[float, float], ...], cells_per_meter: int
) -> frozenset[tuple[int, int]]:
    """Mark cells whose interior has positive-area overlap with the polygon."""

    poly = Polygon(ring)
    u0, u1, v0, v1 = _cell_bounds(poly, cells_per_meter)
    if u0 >= u1 or v0 >= v1:
        return frozenset()
    occupied: set[tuple[int, int]] = set()
    width = u1 - u0
    chunk_rows = max(1, 20000 // max(width, 1))
    for first_v in range(v0, v1, chunk_rows):
        last_v = min(v1, first_v + chunk_rows)
        us = np.arange(u0, u1, dtype=np.int64)
        vs = np.arange(first_v, last_v, dtype=np.int64)
        grid_u, grid_v = np.meshgrid(us, vs)
        cells = shapely.box(
            grid_u.ravel() / cells_per_meter,
            grid_v.ravel() / cells_per_meter,
            (grid_u.ravel() + 1) / cells_per_meter,
            (grid_v.ravel() + 1) / cells_per_meter,
        )
        hit = np.asarray(shapely.intersects(cells, poly)) & ~np.asarray(
            shapely.touches(cells, poly)
        )
        for u, v in zip(
            grid_u.ravel()[hit].tolist(), grid_v.ravel()[hit].tolist()
        ):
            occupied.add((int(u), int(v)))
    return frozenset(occupied)
