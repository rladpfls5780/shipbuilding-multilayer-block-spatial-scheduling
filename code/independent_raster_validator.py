#!/usr/bin/env python3
"""Audit Full-vs-Merge raster geometry and freeze the final experiment set.

The audit reads the 80 original instances, not the prefiltered copies.  It uses
two independently written raster predicates:

1. vectorized Shapely intersection-area tests; and
2. a scalar Sutherland-Hodgman cell-clipping implementation.

Any mask disagreement in a three-or-more-layer instance aborts finalization.
No schedule, solver output, or objective value is read by this program.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import platform
import shutil
import statistics
import struct
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np
import shapely
from shapely.geometry import Polygon
from shapely.validation import explain_validity


PROTOCOL_VERSION = "1.1.0"
CELLS_PER_METER = 2
CELL_SIZE_M = 1.0 / CELLS_PER_METER
# This value only routes numerically small intersections to exact arithmetic.
# It is not an occupancy threshold: the final rule remains exact positive area.
FLOAT_AMBIGUITY_AREA_M2 = 1e-10
EXPECTED_PER_SOURCE = 40
TIME_LIMIT_BY_BLOCKS = {100: 120, 150: 240, 200: 360, 250: 480, 300: 600}
SOURCE_MAP = {"final_practice": "결선 연습문제", "train": "train"}
REASON_INCLUDED = "included_placeable_raster_change"


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def atomic_write_json(path: Path, value: Any) -> None:
    atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def numeric_suffix(path: Path) -> int:
    return int(path.stem.rsplit("_", 1)[1])


def as_float(x: Any) -> float:
    return float(x)


def as_fraction(x: Any) -> Fraction:
    """Preserve JSON decimals exactly; make literal test floats decimal-exact."""
    if isinstance(x, Fraction):
        return x
    if isinstance(x, Decimal):
        return Fraction(x)
    if isinstance(x, float):
        return Fraction(str(x))
    return Fraction(x)


def normalize_rings(
    layer: Sequence[Sequence[Any]], ref: tuple[Fraction, Fraction]
) -> tuple[
    tuple[tuple[float, float], ...],
    tuple[tuple[Fraction, Fraction], ...],
]:
    """Return float and exact views of one reference-point-normalized ring."""
    rx, ry = ref
    exact = tuple((as_fraction(p[0]) - rx, as_fraction(p[1]) - ry) for p in layer)
    floating = tuple((float(x), float(y)) for x, y in exact)
    return floating, exact


def cell_bounds(poly: Polygon, r: int) -> tuple[int, int, int, int]:
    minx, miny, maxx, maxy = poly.bounds
    return (
        math.floor(minx * r),
        math.ceil(maxx * r),
        math.floor(miny * r),
        math.ceil(maxy * r),
    )


def rasterize_shapely(ring: tuple[tuple[float, float], ...], r: int) -> frozenset[tuple[int, int]]:
    """Primary rasterizer: polygon interiors overlap, not boundary contact alone."""
    poly = Polygon(ring)
    u0, u1, v0, v1 = cell_bounds(poly, r)
    if u0 >= u1 or v0 >= v1:
        return frozenset()
    out: set[tuple[int, int]] = set()
    width = u1 - u0
    chunk_rows = max(1, 20000 // max(width, 1))
    for va in range(v0, v1, chunk_rows):
        vb = min(v1, va + chunk_rows)
        us = np.arange(u0, u1, dtype=np.int64)
        vs = np.arange(va, vb, dtype=np.int64)
        gu, gv = np.meshgrid(us, vs)
        cells = shapely.box(
            gu.ravel() / r,
            gv.ravel() / r,
            (gu.ravel() + 1) / r,
            (gv.ravel() + 1) / r,
        )
        hit = np.asarray(shapely.intersects(cells, poly)) & ~np.asarray(
            shapely.touches(cells, poly)
        )
        for u, v in zip(gu.ravel()[hit].tolist(), gv.ravel()[hit].tolist()):
            out.add((int(u), int(v)))
    return frozenset(out)


def _clip_axis_float(
    vertices: list[tuple[float, float]], axis: int, boundary: float, keep_ge: bool
) -> list[tuple[float, float]]:
    if not vertices:
        return []

    def inside(p: tuple[float, float]) -> bool:
        return p[axis] >= boundary if keep_ge else p[axis] <= boundary

    def intersection(s: tuple[float, float], e: tuple[float, float]) -> tuple[float, float]:
        ds = e[axis] - s[axis]
        if ds == 0.0:
            return s
        t = (boundary - s[axis]) / ds
        return (s[0] + t * (e[0] - s[0]), s[1] + t * (e[1] - s[1]))

    output: list[tuple[float, float]] = []
    s = vertices[-1]
    s_in = inside(s)
    for e in vertices:
        e_in = inside(e)
        if e_in:
            if not s_in:
                output.append(intersection(s, e))
            output.append(e)
        elif s_in:
            output.append(intersection(s, e))
        s, s_in = e, e_in
    return output


def _clipped_vertices_float(
    ring: tuple[tuple[float, float], ...], x0: float, y0: float, x1: float, y1: float
) -> list[tuple[float, float]]:
    vertices = list(ring)
    vertices = _clip_axis_float(vertices, 0, x0, True)
    vertices = _clip_axis_float(vertices, 0, x1, False)
    vertices = _clip_axis_float(vertices, 1, y0, True)
    vertices = _clip_axis_float(vertices, 1, y1, False)
    return vertices


def _polygon_area_float(vertices: Sequence[tuple[float, float]]) -> float:
    if len(vertices) < 3:
        return 0.0
    twice = 0.0
    x_prev, y_prev = vertices[-1]
    for x, y in vertices:
        twice += x_prev * y - x * y_prev
        x_prev, y_prev = x, y
    return abs(twice) * 0.5


def _clip_axis_exact(
    vertices: list[tuple[Fraction, Fraction]],
    axis: int,
    boundary: Fraction,
    keep_ge: bool,
) -> list[tuple[Fraction, Fraction]]:
    if not vertices:
        return []

    def inside(p: tuple[Fraction, Fraction]) -> bool:
        return p[axis] >= boundary if keep_ge else p[axis] <= boundary

    def intersection(
        s: tuple[Fraction, Fraction], e: tuple[Fraction, Fraction]
    ) -> tuple[Fraction, Fraction]:
        ds = e[axis] - s[axis]
        if ds == 0:
            raise AssertionError("parallel edge cannot cross a clipping boundary")
        t = (boundary - s[axis]) / ds
        return (s[0] + t * (e[0] - s[0]), s[1] + t * (e[1] - s[1]))

    output: list[tuple[Fraction, Fraction]] = []
    s = vertices[-1]
    s_in = inside(s)
    for e in vertices:
        e_in = inside(e)
        if e_in:
            if not s_in:
                output.append(intersection(s, e))
            output.append(e)
        elif s_in:
            output.append(intersection(s, e))
        s, s_in = e, e_in
    return output


def _exact_positive_clipped_area(
    ring: tuple[tuple[Fraction, Fraction], ...],
    u: int,
    v: int,
    r: int,
) -> bool:
    """Decide positive polygon-cell area with rational arithmetic."""
    x0, x1 = Fraction(u, r), Fraction(u + 1, r)
    y0, y1 = Fraction(v, r), Fraction(v + 1, r)
    vertices = list(ring)
    vertices = _clip_axis_exact(vertices, 0, x0, True)
    vertices = _clip_axis_exact(vertices, 0, x1, False)
    vertices = _clip_axis_exact(vertices, 1, y0, True)
    vertices = _clip_axis_exact(vertices, 1, y1, False)
    if len(vertices) < 3:
        return False
    twice = Fraction(0)
    x_prev, y_prev = vertices[-1]
    for x, y in vertices:
        twice += x_prev * y - x * y_prev
        x_prev, y_prev = x, y
    return twice != 0


def _cross_exact(
    a: tuple[Fraction, Fraction],
    b: tuple[Fraction, Fraction],
    c: tuple[Fraction, Fraction],
) -> Fraction:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment_exact(
    a: tuple[Fraction, Fraction],
    b: tuple[Fraction, Fraction],
    p: tuple[Fraction, Fraction],
) -> bool:
    return (
        _cross_exact(a, b, p) == 0
        and min(a[0], b[0]) <= p[0] <= max(a[0], b[0])
        and min(a[1], b[1]) <= p[1] <= max(a[1], b[1])
    )


def _segments_intersect_exact(
    a: tuple[Fraction, Fraction],
    b: tuple[Fraction, Fraction],
    c: tuple[Fraction, Fraction],
    d: tuple[Fraction, Fraction],
) -> bool:
    abc, abd = _cross_exact(a, b, c), _cross_exact(a, b, d)
    cda, cdb = _cross_exact(c, d, a), _cross_exact(c, d, b)
    if abc == 0 and _on_segment_exact(a, b, c):
        return True
    if abd == 0 and _on_segment_exact(a, b, d):
        return True
    if cda == 0 and _on_segment_exact(c, d, a):
        return True
    if cdb == 0 and _on_segment_exact(c, d, b):
        return True
    return (abc > 0) != (abd > 0) and (cda > 0) != (cdb > 0)


def _point_in_polygon_exact(
    point: tuple[Fraction, Fraction],
    ring: tuple[tuple[Fraction, Fraction], ...],
) -> bool:
    """Closed-set point-in-polygon predicate using exact ray crossings."""
    inside = False
    a = ring[-1]
    for b in ring:
        if _on_segment_exact(a, b, point):
            return True
        if (a[1] > point[1]) != (b[1] > point[1]):
            x_cross = a[0] + (point[1] - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
            if x_cross > point[0]:
                inside = not inside
        a = b
    return inside


def _may_intersect_cell_exact(
    ring: tuple[tuple[Fraction, Fraction], ...], u: int, v: int, r: int
) -> bool:
    """Cheap exact filter before rational clipping of a numerically empty cell."""
    x0, x1 = Fraction(u, r), Fraction(u + 1, r)
    y0, y1 = Fraction(v, r), Fraction(v + 1, r)
    corners = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    if any(x0 <= x <= x1 and y0 <= y <= y1 for x, y in ring):
        return True
    cell_edges = tuple(zip(corners, corners[1:] + corners[:1]))
    a = ring[-1]
    for b in ring:
        segment_bbox_overlaps = not (
            max(a[0], b[0]) < x0
            or min(a[0], b[0]) > x1
            or max(a[1], b[1]) < y0
            or min(a[1], b[1]) > y1
        )
        if segment_bbox_overlaps and any(
            _segments_intersect_exact(a, b, c, d) for c, d in cell_edges
        ):
            return True
        a = b
    # With no vertex in the cell and no boundary crossing, a nonempty
    # intersection can only mean that the cell is contained in the polygon.
    return _point_in_polygon_exact(corners[0], ring)


def _cell_bounds_exact(
    ring: tuple[tuple[Fraction, Fraction], ...], r: int
) -> tuple[int, int, int, int]:
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    return (
        math.floor(min(xs) * r),
        math.ceil(max(xs) * r),
        math.floor(min(ys) * r),
        math.ceil(max(ys) * r),
    )


def rasterize_clip(
    ring: tuple[tuple[float, float], ...],
    exact_ring: tuple[tuple[Fraction, Fraction], ...],
    r: int,
) -> frozenset[tuple[int, int]]:
    """Independent clipping, with exact decisions near the zero-area boundary."""
    u0, u1, v0, v1 = _cell_bounds_exact(exact_ring, r)
    out: set[tuple[int, int]] = set()
    for v in range(v0, v1):
        y0, y1 = v / r, (v + 1) / r
        for u in range(u0, u1):
            x0, x1 = u / r, (u + 1) / r
            vertices = _clipped_vertices_float(ring, x0, y0, x1, y1)
            area = _polygon_area_float(vertices)
            if area > FLOAT_AMBIGUITY_AREA_M2 or (
                (len(vertices) >= 3 or _may_intersect_cell_exact(exact_ring, u, v, r))
                and _exact_positive_clipped_area(exact_ring, u, v, r)
            ):
                out.add((u, v))
    return frozenset(out)


def mask_hash(mask: Iterable[tuple[int, int]]) -> str:
    h = hashlib.sha256()
    cells = sorted(mask)
    h.update(struct.pack(">Q", len(cells)))
    for u, v in cells:
        h.update(struct.pack(">qq", int(u), int(v)))
    return h.hexdigest()


def placeable_bays(
    mask: frozenset[tuple[int, int]], bays: Sequence[dict[str, Any]], r: int
) -> list[int]:
    """Bays admitting at least one integer reference-point placement under raster C0."""
    if not mask:
        return []
    us = [c[0] for c in mask]
    vs = [c[1] for c in mask]
    min_u, max_u, min_v, max_v = min(us), max(us), min(vs), max(vs)
    valid: list[int] = []
    for j, bay in enumerate(bays):
        width_cells = int(bay["width"]) * r
        height_cells = int(bay["height"]) * r
        x_lo = math.ceil(-min_u / r)
        x_hi = math.floor((width_cells - 1 - max_u) / r)
        y_lo = math.ceil(-min_v / r)
        y_hi = math.floor((height_cells - 1 - max_v) / r)
        if x_lo <= x_hi and y_lo <= y_hi:
            valid.append(j)
    return valid


def validate_instance(prob: dict[str, Any]) -> tuple[list[str], list[str], int, int]:
    errors: list[str] = []
    warnings: list[str] = []
    max_layers = 0
    n_l3 = 0
    blocks = prob.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        return ["blocks must be a nonempty list"], warnings, 0, 0
    bays = prob.get("bays")
    if not isinstance(bays, list) or not bays:
        errors.append("bays must be a nonempty list")
    for bi, block in enumerate(blocks):
        shapes = block.get("shape")
        if not isinstance(shapes, list) or not shapes:
            errors.append(f"block {bi}: shape must be a nonempty list")
            continue
        counts: list[int] = []
        labels: list[Any] = []
        for oi, shape in enumerate(shapes):
            labels.append(shape.get("orientation"))
            layers = shape.get("layers")
            if not isinstance(layers, list) or not layers:
                errors.append(f"block {bi} orientation {oi}: layers must be nonempty")
                continue
            counts.append(len(layers))
            max_layers = max(max_layers, len(layers))
            for li, layer in enumerate(layers):
                if not isinstance(layer, list) or len(layer) < 3:
                    errors.append(f"block {bi} orientation {oi} layer {li}: fewer than 3 vertices")
                    continue
                coords: list[tuple[float, float]] = []
                for pi, point in enumerate(layer):
                    if not isinstance(point, list) or len(point) != 2:
                        errors.append(
                            f"block {bi} orientation {oi} layer {li} vertex {pi}: invalid point"
                        )
                        continue
                    x, y = as_float(point[0]), as_float(point[1])
                    if not math.isfinite(x) or not math.isfinite(y):
                        errors.append(
                            f"block {bi} orientation {oi} layer {li} vertex {pi}: nonfinite"
                        )
                    coords.append((x, y))
                if len(coords) >= 3:
                    poly = Polygon(coords)
                    if poly.area <= 0.0:
                        errors.append(f"block {bi} orientation {oi} layer {li}: zero area")
                    if not poly.is_valid:
                        errors.append(
                            f"block {bi} orientation {oi} layer {li}: {explain_validity(poly)}"
                        )
        if counts and len(set(counts)) != 1:
            errors.append(f"block {bi}: orientation layer counts differ: {counts}")
        if counts and counts[0] >= 3:
            n_l3 += 1
        if len(labels) != len({json.dumps(x, sort_keys=True) for x in labels}):
            warnings.append(f"block {bi}: duplicate orientation metadata labels")
    return errors, warnings, max_layers, n_l3


def audit_instance(task: tuple[str, str, str]) -> dict[str, Any]:
    dataset, instance_id, source_path_text = task
    source_path = Path(source_path_text)
    text = source_path.read_text(encoding="utf-8")
    prob = json.loads(text, parse_float=Decimal)
    source_hash = sha256_bytes(source_path.read_bytes())
    errors, warnings, max_layers, n_l3 = validate_instance(prob)
    blocks = prob.get("blocks", [])
    bays = prob.get("bays", [])
    result: dict[str, Any] = {
        "instance_id": instance_id,
        "dataset": dataset,
        "source_path": source_path_text,
        "source_sha256": source_hash,
        "name": prob.get("name", source_path.stem),
        "num_blocks": len(blocks),
        "num_bays": len(bays),
        "bays": [
            {"width": int(b["width"]), "height": int(b["height"])} for b in bays
        ],
        "weights": {k: int(v) for k, v in prob.get("weights", {}).items()},
        "time_limit_seconds": TIME_LIMIT_BY_BLOCKS.get(len(blocks)),
        "max_layers": max_layers,
        "num_blocks_with_3plus_layers": n_l3,
        "share_blocks_with_3plus_layers": (n_l3 / len(blocks)) if blocks else 0.0,
        "preflight_errors": errors,
        "preflight_warnings": warnings,
        "crosscheck_mismatches": [],
        "orientation_details": [],
    }
    if errors:
        result.update(
            {
                "num_orientations": sum(len(b.get("shape", [])) for b in blocks),
                "num_changed_blocks": 0,
                "num_changed_orientations": 0,
                "num_placeable_changed_orientations": 0,
                "false_cell_layer_pairs": 0,
                "median_false_cell_layer_pairs_per_orientation": 0.0,
                "max_false_cell_layer_pairs_per_orientation": 0,
                "included": False,
                "reason_code": "failed_input_preflight",
            }
        )
        return result
    if n_l3 == 0:
        result.update(
            {
                "num_orientations": sum(len(b["shape"]) for b in blocks),
                "num_changed_blocks": 0,
                "num_changed_orientations": 0,
                "num_placeable_changed_orientations": 0,
                "false_cell_layer_pairs": 0,
                "median_false_cell_layer_pairs_per_orientation": 0.0,
                "max_false_cell_layer_pairs_per_orientation": 0,
                "included": False,
                "reason_code": "excluded_no_three_layer_block",
            }
        )
        return result

    cache_a: dict[tuple[tuple[float, float], ...], frozenset[tuple[int, int]]] = {}
    cache_b: dict[
        tuple[tuple[Fraction, Fraction], ...], frozenset[tuple[int, int]]
    ] = {}
    changed_blocks: set[int] = set()
    changed_orientations = 0
    placeable_changed_orientations = 0
    false_values: list[int] = []
    num_orientations = 0

    for bi, block in enumerate(blocks):
        for oi, shape in enumerate(block["shape"]):
            num_orientations += 1
            layers = shape["layers"]
            if len(layers) < 3:
                continue
            ref = (as_fraction(layers[0][0][0]), as_fraction(layers[0][0][1]))
            masks_a: list[frozenset[tuple[int, int]]] = []
            masks_b: list[frozenset[tuple[int, int]]] = []
            polys: list[Polygon] = []
            for li, layer in enumerate(layers):
                ring, exact_ring = normalize_rings(layer, ref)
                if ring not in cache_a:
                    cache_a[ring] = rasterize_shapely(ring, CELLS_PER_METER)
                if exact_ring not in cache_b:
                    cache_b[exact_ring] = rasterize_clip(
                        ring, exact_ring, CELLS_PER_METER
                    )
                ma, mb = cache_a[ring], cache_b[exact_ring]
                masks_a.append(ma)
                masks_b.append(mb)
                polys.append(Polygon(ring))
                if ma != mb:
                    only_a = sorted(ma - mb)
                    only_b = sorted(mb - ma)
                    result["crosscheck_mismatches"].append(
                        {
                            "block_id": bi,
                            "orient_idx": oi,
                            "layer": li,
                            "only_shapely_count": len(only_a),
                            "only_clip_count": len(only_b),
                            "only_shapely_cells": [list(c) for c in only_a[:20]],
                            "only_clip_cells": [list(c) for c in only_b[:20]],
                        }
                    )
            merged_a = frozenset().union(*masks_a[1:])
            merged_b = frozenset().union(*masks_b[1:])
            if merged_a != merged_b:
                only_a = sorted(merged_a - merged_b)
                only_b = sorted(merged_b - merged_a)
                result["crosscheck_mismatches"].append(
                    {
                        "block_id": bi,
                        "orient_idx": oi,
                        "layer": "merged_upper",
                        "only_shapely_count": len(only_a),
                        "only_clip_count": len(only_b),
                        "only_shapely_cells": [list(c) for c in only_a[:20]],
                        "only_clip_cells": [list(c) for c in only_b[:20]],
                    }
                )
            extra_by_layer = [len(merged_a - m) for m in masks_a[1:]]
            false_pairs = sum(extra_by_layer)
            changed = false_pairs > 0
            full_union = frozenset().union(*masks_a)
            valid_bays = placeable_bays(full_union, bays, CELLS_PER_METER)
            placeable_changed = changed and bool(valid_bays)
            if changed:
                changed_blocks.add(bi)
                changed_orientations += 1
                false_values.append(false_pairs)
            if placeable_changed:
                placeable_changed_orientations += 1
            upper_union_poly = shapely.unary_union(polys[1:])
            raw_extra = [float(upper_union_poly.difference(p).area) for p in polys[1:]]
            upper_cells = sum(len(m) for m in masks_a[1:])
            merged_pairs = (len(masks_a) - 1) * len(merged_a)
            result["orientation_details"].append(
                {
                    "block_id": bi,
                    "orient_idx": oi,
                    "orientation_label": shape.get("orientation"),
                    "num_layers": len(layers),
                    "layer_cell_counts": [len(m) for m in masks_a],
                    "layer_mask_sha256": [mask_hash(m) for m in masks_a],
                    "merged_upper_cell_count": len(merged_a),
                    "merged_upper_mask_sha256": mask_hash(merged_a),
                    "extra_cells_by_upper_layer": extra_by_layer,
                    "num_changed_upper_layers": sum(x > 0 for x in extra_by_layer),
                    "false_cell_layer_pairs": false_pairs,
                    "false_fraction_of_merged_pairs": (
                        false_pairs / merged_pairs if merged_pairs else 0.0
                    ),
                    "overstatement_vs_full_upper_cells": (
                        false_pairs / upper_cells if upper_cells else 0.0
                    ),
                    "raw_upper_union_extra_area_by_layer_m2": raw_extra,
                    "placeable_bays": valid_bays,
                    "changed": changed,
                    "placeable_changed": placeable_changed,
                }
            )

    if result["crosscheck_mismatches"]:
        reason = "failed_crosscheck"
    elif changed_orientations == 0:
        reason = "excluded_no_raster_change"
    elif placeable_changed_orientations == 0:
        reason = "excluded_change_only_unplaceable"
    else:
        reason = REASON_INCLUDED
    result.update(
        {
            "num_orientations": num_orientations,
            "num_changed_blocks": len(changed_blocks),
            "share_changed_blocks": len(changed_blocks) / len(blocks) if blocks else 0.0,
            "num_changed_orientations": changed_orientations,
            "num_placeable_changed_orientations": placeable_changed_orientations,
            "false_cell_layer_pairs": sum(false_values),
            "median_false_cell_layer_pairs_per_orientation": (
                statistics.median(false_values) if false_values else 0.0
            ),
            "max_false_cell_layer_pairs_per_orientation": max(false_values, default=0),
            "included": reason == REASON_INCLUDED,
            "reason_code": reason,
        }
    )
    return result


def run_self_tests() -> None:
    r = CELLS_PER_METER

    def reference_mask(
        ring: tuple[tuple[float, float], ...]
    ) -> frozenset[tuple[int, int]]:
        floating, exact = normalize_rings(ring, (Fraction(0), Fraction(0)))
        return rasterize_clip(floating, exact, r)

    cases = {
        "grid_square": (((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)), 4),
        "negative": (((-0.6, -0.6), (-0.1, -0.6), (-0.1, -0.1), (-0.6, -0.1)), 4),
        "sliver": (((0.4999, 0.1), (0.5001, 0.1), (0.5001, 0.4), (0.4999, 0.4)), 2),
        "triangle": (((0.0, 0.0), (1.0, 0.0), (0.0, 1.0)), 3),
    }
    for name, (ring, expected) in cases.items():
        a, b = rasterize_shapely(ring, r), reference_mask(ring)
        if a != b or len(a) != expected:
            raise AssertionError(f"self-test {name} failed: {len(a)=}, {len(b)=}, {expected=}")
        rotated = ring[1:] + ring[:1]
        reversed_ring = tuple(reversed(ring))
        if reference_mask(rotated) != b or reference_mask(reversed_ring) != b:
            raise AssertionError(f"self-test {name} is vertex-order dependent")
    base = ((-0.4, -0.2), (0.7, -0.2), (0.7, 0.8), (-0.4, 0.8))
    shift = (2, -3)
    shifted = tuple((x + shift[0], y + shift[1]) for x, y in base)
    expected_shift = frozenset(
        (u + r * shift[0], v + r * shift[1]) for u, v in reference_mask(base)
    )
    if reference_mask(shifted) != expected_shift:
        raise AssertionError("integer translation does not translate cell indices exactly")
    lower = reference_mask(((0, 0), (1, 0), (1, 1), (0, 1)))
    upper_a = reference_mask(((0, 0), (1, 0), (1, 1), (0, 1)))
    upper_b = reference_mask(((0, 0), (0.5, 0), (0.5, 1), (0, 1)))
    merged = upper_a | upper_b
    if not upper_a <= merged or not upper_b <= merged or merged != upper_a:
        raise AssertionError("Merge OR invariant failed")
    if lower != upper_a:
        raise AssertionError("identical layer masks changed unexpectedly")

    # Exact boundary contact must be empty in the neighboring cell, while an
    # arbitrarily small positive overlap must remain occupied.
    touch = ((0.0, 0.0), (0.5, 0.0), (0.5, 0.5), (0.0, 0.5))
    tiny = (
        (0.0, 0.0),
        (0.5000000000001, 0.0),
        (0.5000000000001, 0.5),
        (0.0, 0.5),
    )
    if (1, 0) in reference_mask(touch):
        raise AssertionError("boundary contact was classified as occupied")
    if (1, 0) not in reference_mask(tiny):
        raise AssertionError("positive sub-threshold sliver was discarded")


def discover_tasks(root: Path) -> list[tuple[str, str, str]]:
    tasks: list[tuple[str, str, str]] = []
    for dataset, folder_name in SOURCE_MAP.items():
        folder = root / folder_name
        files = sorted(folder.glob("prob_*.json"), key=numeric_suffix)
        if len(files) != EXPECTED_PER_SOURCE:
            raise RuntimeError(
                f"{folder}: expected {EXPECTED_PER_SOURCE} prob_*.json files, found {len(files)}"
            )
        for path in files:
            tasks.append((dataset, f"{dataset}/{path.stem}", str(path.resolve())))
    return tasks


def apply_duplicate_rule(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_hash: dict[str, list[dict[str, Any]]] = {}
    for item in results:
        by_hash.setdefault(item["source_sha256"], []).append(item)
    for items in by_hash.values():
        eligible = sorted((x for x in items if x["included"]), key=lambda x: x["instance_id"])
        for duplicate in eligible[1:]:
            duplicate["included"] = False
            duplicate["reason_code"] = "excluded_duplicate_input"
            duplicate["duplicate_of"] = eligible[0]["instance_id"]
    return results


def settings_record() -> dict[str, Any]:
    return {
        "protocol_version": PROTOCOL_VERSION,
        "cells_per_meter": CELLS_PER_METER,
        "cell_size_m": CELL_SIZE_M,
        "grid_origin": "block reference point; first vertex of first layer",
        "occupied_cell_rule": "positive polygon-cell intersection area",
        "boundary_contact": "not occupied",
        "full": "one mask per original layer",
        "merge": "layer 0 unchanged; upper mask is cellwise OR of all layers ell>=1",
        "orientation_key": "original positional index in shape array",
        "candidate_position": "integer reference-point coordinates",
        "placeability": "at least one integer raster-C0 placement in at least one bay",
        "primary_rasterizer": "vectorized Shapely intersects AND NOT touches",
        "reference_rasterizer": (
            "scalar Sutherland-Hodgman clipping; exact rational positive-area "
            f"decision when float area <= {FLOAT_AMBIGUITY_AREA_M2} m^2"
        ),
    }


def copy_final_instances(base: Path, results: list[dict[str, Any]]) -> None:
    final_root = base / "final_instances"
    desired = {
        Path(item["dataset"]) / (Path(item["source_path"]).stem + ".json"): item
        for item in results
        if item["included"]
    }
    existing = {
        p.relative_to(final_root)
        for p in final_root.glob("**/*.json")
        if p.is_file()
    } if final_root.exists() else set()
    extras = existing - set(desired)
    if extras:
        raise RuntimeError(
            "final_instances contains files outside the new frozen set: "
            + ", ".join(sorted(p.as_posix() for p in extras))
        )
    for rel, item in sorted(desired.items(), key=lambda kv: kv[0].as_posix()):
        dst = final_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item["source_path"], dst)
        copied_hash = sha256_file(dst)
        if copied_hash != item["source_sha256"]:
            raise RuntimeError(f"copy hash mismatch: {dst}")
        item["final_path"] = dst.relative_to(base).as_posix()
        item["final_sha256"] = copied_hash


def write_csv(path: Path, results: list[dict[str, Any]]) -> None:
    fields = [
        "instance_id",
        "dataset",
        "num_blocks",
        "num_bays",
        "max_layers",
        "num_blocks_with_3plus_layers",
        "share_blocks_with_3plus_layers",
        "num_changed_blocks",
        "share_changed_blocks",
        "num_orientations",
        "num_changed_orientations",
        "num_placeable_changed_orientations",
        "false_cell_layer_pairs",
        "median_false_cell_layer_pairs_per_orientation",
        "max_false_cell_layer_pairs_per_orientation",
        "time_limit_seconds",
        "included",
        "reason_code",
        "source_sha256",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(results)
    os.replace(tmp, path)


def build_manifest(base: Path, root: Path, results: list[dict[str, Any]]) -> dict[str, Any]:
    settings = settings_record()
    settings_hash = sha256_bytes(canonical_json_bytes(settings))
    script_hash = sha256_file(Path(__file__).resolve())
    protocol_hash = sha256_file(base / "AUDIT_PROTOCOL.md")
    included = sorted((x for x in results if x["included"]), key=lambda x: x["instance_id"])
    final_set_material = [
        {
            "instance_id": x["instance_id"],
            "source_sha256": x["source_sha256"],
            "settings_sha256": settings_hash,
        }
        for x in included
    ]
    result_material = [
        {
            "instance_id": x["instance_id"],
            "source_sha256": x["source_sha256"],
            "reason_code": x["reason_code"],
            "num_changed_blocks": x["num_changed_blocks"],
            "num_changed_orientations": x["num_changed_orientations"],
            "false_cell_layer_pairs": x["false_cell_layer_pairs"],
        }
        for x in sorted(results, key=lambda y: y["instance_id"])
    ]
    reason_counts: dict[str, int] = {}
    for x in results:
        reason_counts[x["reason_code"]] = reason_counts.get(x["reason_code"], 0) + 1
    duplicate_groups: list[list[str]] = []
    by_hash: dict[str, list[str]] = {}
    for x in results:
        by_hash.setdefault(x["source_sha256"], []).append(x["instance_id"])
    for ids in by_hash.values():
        if len(ids) > 1:
            duplicate_groups.append(sorted(ids))
    entries: list[dict[str, Any]] = []
    for x in sorted(results, key=lambda y: y["instance_id"]):
        entry = {k: v for k, v in x.items() if k not in {"orientation_details", "source_path"}}
        source_abs = Path(x["source_path"])
        entry["source_relative_path"] = source_abs.relative_to(root).as_posix()
        candidate = base / "instances" / x["dataset"] / source_abs.name
        if candidate.exists():
            candidate_hash = sha256_file(candidate)
            entry["candidate_copy_path"] = candidate.relative_to(base).as_posix()
            entry["candidate_copy_sha256"] = candidate_hash
            entry["candidate_copy_matches_source"] = candidate_hash == x["source_sha256"]
        entries.append(entry)
    return {
        "schema_version": 3,
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "purpose": "Result-independent raster audit and frozen final experiment set",
        "source_root": str(root.resolve()),
        "source_instance_count": len(results),
        "settings": settings,
        "settings_sha256": settings_hash,
        "auditor_sha256": script_hash,
        "protocol_sha256": protocol_hash,
        "environment": {
            "python": sys.version.split()[0],
            "numpy": np.__version__,
            "shapely": shapely.__version__,
            "geos": shapely.geos_version_string,
            "platform": platform.platform(),
        },
        "reason_counts": dict(sorted(reason_counts.items())),
        "duplicate_input_groups": sorted(duplicate_groups),
        "final_experiment_instance_count": len(included),
        "final_instance_ids": [x["instance_id"] for x in included],
        "final_set_sha256": sha256_bytes(canonical_json_bytes(final_set_material)),
        "audit_result_sha256": sha256_bytes(canonical_json_bytes(result_material)),
        "instances": entries,
    }


def write_summary(path: Path, manifest: dict[str, Any]) -> None:
    lines = [
        "# Raster 형상 감사 결과",
        "",
        f"- 설정: `R={manifest['settings']['cells_per_meter']}` cells/m "
        f"(`{manifest['settings']['cell_size_m']} m × {manifest['settings']['cell_size_m']} m`)",
        f"- 전수 감사: {manifest['source_instance_count']}개",
        f"- 최종 포함: {manifest['final_experiment_instance_count']}개",
        f"- 설정 SHA-256: `{manifest['settings_sha256']}`",
        f"- 최종 세트 SHA-256: `{manifest['final_set_sha256']}`",
        f"- 감사 결과 SHA-256: `{manifest['audit_result_sha256']}`",
        "",
        "## 분류",
        "",
    ]
    for reason, count in manifest["reason_counts"].items():
        lines.append(f"- `{reason}`: {count}개")
    lines.extend(["", "## 최종 인스턴스", ""])
    for iid in manifest["final_instance_ids"]:
        lines.append(f"- `{iid}`")
    lines.append("")
    atomic_write_text(path, "\n".join(lines))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="folder containing 결선 연습문제 and train",
    )
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--self-test-only", action="store_true")
    parser.add_argument("--no-finalize", action="store_true")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be at least 1")
    run_self_tests()
    print("PASS self-tests")
    if args.self_test_only:
        return 0

    base = Path(__file__).resolve().parent
    root = args.root.resolve()
    tasks = discover_tasks(root)
    print(f"Auditing {len(tasks)} source instances at R={CELLS_PER_METER} ...")
    if args.jobs == 1:
        results = [audit_instance(t) for t in tasks]
    else:
        with ProcessPoolExecutor(max_workers=args.jobs) as pool:
            results = list(pool.map(audit_instance, tasks))
    results = apply_duplicate_rule(sorted(results, key=lambda x: x["instance_id"]))
    preflight_count = sum(len(x["preflight_errors"]) for x in results)
    failed_path = base / "audit" / "raster_shape_details_failed.json"
    if preflight_count:
        atomic_write_json(
            failed_path,
            {"failure": "input_preflight", "instances": results},
        )
        print(f"FAIL {preflight_count} input preflight errors; wrote {failed_path}")
        return 3
    mismatch_count = sum(len(x["crosscheck_mismatches"]) for x in results)
    if mismatch_count:
        atomic_write_json(
            failed_path,
            {"failure": "raster_crosscheck", "instances": results},
        )
        print(f"FAIL {mismatch_count} raster cross-check mismatches; wrote {failed_path}")
        return 2

    if failed_path.exists():
        failed_path.unlink()

    if args.no_finalize:
        manifest = build_manifest(base, root, results)
        print("PASS repeat audit: all audited masks agree")
        print("reason counts:", json.dumps(manifest["reason_counts"], ensure_ascii=False))
        print("final instances:", manifest["final_experiment_instance_count"])
        print("final set sha256:", manifest["final_set_sha256"])
        print("audit result sha256:", manifest["audit_result_sha256"])
        return 0

    copy_final_instances(base, results)
    details = {
        "protocol_version": PROTOCOL_VERSION,
        "settings": settings_record(),
        "instances": [
            {
                "instance_id": x["instance_id"],
                "reason_code": x["reason_code"],
                "orientation_details": x["orientation_details"],
            }
            for x in results
            if x["num_blocks_with_3plus_layers"] > 0
        ],
    }
    atomic_write_json(base / "audit" / "raster_shape_details.json", details)
    write_csv(base / "audit" / "raster_shape_audit.csv", results)
    manifest = build_manifest(base, root, results)
    atomic_write_json(base / "instances_manifest.json", manifest)
    write_summary(base / "audit" / "FINAL_INSTANCE_SET.md", manifest)
    print("PASS cross-check: all audited masks agree")
    print("reason counts:", json.dumps(manifest["reason_counts"], ensure_ascii=False))
    print("final instances:", manifest["final_experiment_instance_count"])
    for iid in manifest["final_instance_ids"]:
        print("  ", iid)
    print("final set sha256:", manifest["final_set_sha256"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
