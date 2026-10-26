"""
Instance generator for the Multi-Bay Irregular Block Storage Scheduling Problem
(K-level occupancy model benchmark, C&IE submission).

Output format is byte-compatible with the OGC 2026 competition JSON schema:

{
  "name": str,
  "bays": [{"width": int, "height": int}, ...],
  "blocks": [
     {"release_time": int, "due_date": int, "processing_time": int,
      "workload": int, "bay_preferences": [int * n_bays  (sum=100)],
      "shape": [ {"orientation": k, "layers": [[[x,y],...], ...]} for k in 0..7 ]},
     ...],
  "weights": {"w1": int, "w2": int, "w3": int}
}

Conventions reproduced from the 40 competition training instances:
  * 8 orientations = exact rotations of orientation 0 by 45*k degrees about the origin.
  * Base-layer vertex 0 of orientation 0 sits at (0, 0); all layers share one frame.
  * Vertices are clockwise (negative shoelace signed area), rounded to 4 decimals.
  * Layer polygons may be identical to the layer below ("prism"), smaller
    ("shrink") or larger ("overhang" / terrace-inducing top-heavy geometry).
  * bay_preferences are non-negative integers summing to 100.

Shape sources:
  * 'synthetic' (default): calibrated random star-shaped polygons.
  * 'esicup': base polygons imported from the canonical ESICUP 2D-irregular
    (nesting) benchmark instances -- ESICUP, "A collection of Cutting and
    Packing datasets", https://github.com/ESICUP/datasets -- parsed into a
    pool file by esicup_shapes.py. This makes the shape dimension of the
    generated spatio-temporal instances directly comparable with the
    irregular-packing literature (albano, shirts, trousers, swim, ...).

Controllable experimental factors (see ExperimentDesign doc):
  density        rho = sum_b(base_area_b * proc_b) / (total_bay_area * horizon)
  ml_frac / layer_probs   fraction of multi-layer blocks and layer-count law
  overhang       intensity of top-heavy transitions (p_expand, ratio law)
  dwell regime   'S' (short stays, proc 3~13) or 'L' (long stays, proc 5~31)
  scale          n_blocks, n_bays, bay dimensions, release span
  K              maximum number of layers (>=2; competition data reaches 4)

All randomness flows through a single seeded RNG -> full reproducibility.
"""

from __future__ import annotations

import json
import math
import os
import random
from dataclasses import dataclass, field
from typing import Optional

# -----------------------------------------------------------------------------
# Calibration constants extracted from the 40 competition training instances
# (see calibration_stats.json produced by extract_calibration.py)
# -----------------------------------------------------------------------------

NVERT_DIST = {3: 15, 4: 956, 5: 1090, 6: 1145, 7: 1273, 8: 1416,
              9: 797, 10: 692, 11: 75, 12: 41}          # base-layer vertex counts
WORKLOAD_LOGN = (4.138, 0.977)                          # log-mean, log-sd; clip [2, 1900]
PROC_RANGE = {"S": (3, 13), "L": (5, 31)}               # dwell regimes observed
SLACK_FRAC_MAX = 0.45                                   # slack ~ U(0, 0.45)*proc
PRISM_FRAC_DEFAULT = 0.255                              # identical successive layers
ASPECT_LOGN = (math.log(1.6), 0.35)                     # bbox aspect ratio, clip [1, 3.3]
BAY_W_RANGE = (32, 179)
BAY_H_RANGE = (15, 29)

# Non-prism transition-ratio law observed in data: median 1.0,
# q10 0.52 / q90 1.89, expand:shrink roughly balanced (48% : 47%).
SHRINK_RATIO_RANGE = (0.45, 0.95)

# (w1, w2, w3) pool with the horizon of the source training instance,
# used for horizon-matched empirical weight sampling.
WEIGHTS_POOL = [
    (55, (29091, 7, 200)), (53, (29091, 10, 150)), (58, (26667, 10, 150)),
    (64, (21918, 7, 200)), (86, (16000, 7, 150)), (57, (29630, 7, 150)),
    (85, (17778, 7, 150)), (136, (10000, 4, 200)), (103, (13333, 5, 150)),
    (100, (14545, 7, 133)), (67, (22857, 7, 133)), (69, (21918, 7, 133)),
    (80, (18605, 5, 133)), (82, (17778, 5, 133)), (100, (14815, 5, 133)),
    (150, (8889, 5, 133)), (144, (9697, 4, 133)), (108, (13333, 4, 133)),
    (129, (10667, 4, 133)), (59, (26667, 6, 125)), (83, (13333, 10, 150)),
    (67, (13333, 3, 400)), (68, (13559, 7, 200)), (77, (13333, 5, 300)),
    (86, (667, 1, 20)), (76, (13333, 7, 150)), (80, (13333, 2, 400)),
    (72, (13333, 3, 300)), (62, (13333, 3, 300)), (66, (13333, 4, 200)),
    (86, (13333, 3, 267)), (70, (3333, 5, 600)), (76, (6667, 10, 150)),
    (77, (3333, 7, 533)), (65, (13333, 5, 150)), (66, (667, 1, 13)),
    (68, (3333, 4, 600)), (85, (13333, 2, 300)), (66, (13333, 4, 150)),
    (83, (667, 1, 13)),
]

# Overhang-intensity presets: (p_expand_given_nonprism, expand_ratio_range)
OVERHANG_PRESETS = {
    "low":  (0.15, (1.05, 1.35)),
    "mid":  (0.48, (1.05, 2.00)),   # calibrated to competition data
    "high": (0.75, (1.25, 2.60)),
}

# Layer-count presets (probability over number of layers per block).
LAYER_PRESETS = {
    "flat2":  {1: 0.16, 2: 0.84},                        # probs 1-8, 11-23 style
    "deep4":  {1: 0.03, 2: 0.34, 3: 0.31, 4: 0.32},      # probs 9/10/14/24/26/32/40 style
    "deep6":  {1: 0.03, 2: 0.22, 3: 0.22, 4: 0.21, 5: 0.16, 6: 0.16},  # K-extension
}


@dataclass
class GenConfig:
    name: str
    seed: int
    n_blocks: int = 150
    n_bays: int = 3
    bay_dims: Optional[list] = None          # [(w,h),...]; None -> sampled
    density: float = 0.30                    # target rho (see module docstring)
    layer_probs: dict = field(default_factory=lambda: dict(LAYER_PRESETS["flat2"]))
    ml_frac: Optional[float] = None          # overrides P(layers>=2) if given
    overhang: str | tuple = "mid"            # preset name or (p_expand, (lo,hi))
    prism_frac: float = PRISM_FRAC_DEFAULT
    dwell: str = "S"                         # 'S' | 'L' | custom (lo, hi) tuple
    release_span: Optional[int] = None       # R; releases ~ U{0..R}. None -> auto
    slack_frac_max: float = SLACK_FRAC_MAX
    weights: str | tuple = "empirical"       # 'empirical' | explicit (w1,w2,w3)
    area_sigma: float = 0.70                 # log-sd of block base areas
    round_dp: int = 4
    # --- ESICUP shape-import mode ------------------------------------------
    # shape_source='esicup' draws base polygons from the canonical ESICUP
    # 2D-irregular (nesting) instances instead of synthesising star polygons.
    # Pool file is produced by esicup_shapes.py from the ESICUP repository:
    #   https://github.com/ESICUP/datasets  (2d_irregular/)
    # Upper layers are then prism/shrink/expand *scaled copies* of the
    # imported polygon, so each block keeps its canonical shape identity.
    shape_source: str = "synthetic"          # 'synthetic' | 'esicup'
    shape_pool_path: Optional[str] = None    # default: esicup_shapes.json
    shape_sources: Optional[list] = None     # e.g. ['albano']; None = all in pool
    max_vertices: Optional[int] = None       # optional polygon decimation


# --------------------------------------------------------------------------- #
# geometry helpers                                                            #
# --------------------------------------------------------------------------- #

def _signed_area(poly):
    s = 0.0
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        s += x1 * y2 - x2 * y1
    return s / 2.0


def _bbox(poly):
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def _seg_intersect(p1, p2, p3, p4):
    """True if closed segments p1p2 and p3p4 properly intersect or overlap."""
    def orient(a, b, c):
        v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        if abs(v) < 1e-12:
            return 0
        return 1 if v > 0 else -1

    def on_seg(a, b, c):
        return (min(a[0], b[0]) - 1e-12 <= c[0] <= max(a[0], b[0]) + 1e-12 and
                min(a[1], b[1]) - 1e-12 <= c[1] <= max(a[1], b[1]) + 1e-12)

    o1, o2 = orient(p1, p2, p3), orient(p1, p2, p4)
    o3, o4 = orient(p3, p4, p1), orient(p3, p4, p2)
    if o1 != o2 and o3 != o4:
        return True
    if o1 == 0 and on_seg(p1, p2, p3):
        return True
    if o2 == 0 and on_seg(p1, p2, p4):
        return True
    if o3 == 0 and on_seg(p3, p4, p1):
        return True
    if o4 == 0 and on_seg(p3, p4, p2):
        return True
    return False


def _is_simple(poly):
    """Pure-python simplicity test (no shapely dependency); n<=12 so O(n^2) ok."""
    n = len(poly)
    if n < 3:
        return False
    for i in range(n):
        a1, a2 = poly[i], poly[(i + 1) % n]
        if abs(a1[0] - a2[0]) < 1e-9 and abs(a1[1] - a2[1]) < 1e-9:
            return False                       # duplicate consecutive vertex
        for j in range(i + 1, n):
            if j == i or (j + 1) % n == i or (i + 1) % n == j:
                continue                       # skip adjacent edges
            b1, b2 = poly[j], poly[(j + 1) % n]
            if _seg_intersect(a1, a2, b1, b2):
                return False
    return True


def _star_polygon(rng: random.Random, n_vert: int, target_area: float,
                  aspect: float, center=(0.0, 0.0), irregularity: float = 0.55,
                  dp: int = 4):
    """Simple (self-intersection-free) star-shaped polygon with exact target area.

    Vertices are placed at sorted random angles with jittered radii around
    `center`, squeezed by `aspect` along a random axis, then uniformly scaled
    so the shoelace area equals `target_area`. Rejection-sampled until the
    rounded polygon passes an explicit simplicity check. Returned clockwise.
    """
    for _ in range(200):
        # sorted angles with minimum pairwise gap and bounded largest gap,
        # so shapes are neither slivers nor narrow cones
        for _try in range(50):
            angles = sorted(rng.uniform(0.0, 2.0 * math.pi) for _ in range(n_vert))
            gaps = [angles[i + 1] - angles[i] for i in range(n_vert - 1)]
            gaps.append(2.0 * math.pi - angles[-1] + angles[0])
            if min(gaps) > 0.12 * 2.0 * math.pi / n_vert and max(gaps) < math.pi:
                break
        else:
            continue
        radii = [1.0 - irregularity / 2.0 + irregularity * rng.random()
                 for _ in range(n_vert)]
        theta = rng.uniform(0.0, math.pi)           # squeeze axis
        ct, st = math.cos(theta), math.sin(theta)
        pts = []
        for a, r in zip(angles, radii):
            x, y = r * math.cos(a), r * math.sin(a)
            u, v = x * ct + y * st, -x * st + y * ct
            v /= aspect
            pts.append((u * ct - v * st, u * st + v * ct))
        area = abs(_signed_area(pts))
        s = math.sqrt(target_area / max(area, 1e-12))
        pts = [(round(center[0] + x * s, dp), round(center[1] + y * s, dp))
               for x, y in pts]
        if _signed_area(pts) > 0:                    # enforce clockwise winding
            pts.reverse()
        if _is_simple(pts) and abs(_signed_area(pts)) > 0.05:
            return pts
    raise RuntimeError("star polygon sampling failed")


def _point_in_poly(pt, poly):
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xin = (x2 - x1) * (y - y1) / (y2 - y1) + x1
            if x < xin:
                inside = not inside
    return inside


def _centroid(poly):
    return (sum(p[0] for p in poly) / len(poly),
            sum(p[1] for p in poly) / len(poly))


def _rotate(poly, k, dp):
    th = math.radians(45.0 * k)
    c, s = math.cos(th), math.sin(th)
    return [[round(x * c - y * s, dp), round(x * s + y * c, dp)] for x, y in poly]


# --------------------------------------------------------------------------- #
# ESICUP shape pool                                                           #
# --------------------------------------------------------------------------- #

_POOL_CACHE: dict = {}


def _load_shape_pool(cfg: GenConfig):
    """Load (and cache) the ESICUP polygon pool as a flat weighted list."""
    path = cfg.shape_pool_path or "esicup_shapes.json"
    key = (os.path.abspath(path), tuple(cfg.shape_sources or ()))
    if key in _POOL_CACHE:
        return _POOL_CACHE[key]
    with open(path) as f:
        raw = json.load(f)
    flat = []
    for src, data in raw["sources"].items():
        if cfg.shape_sources and src not in cfg.shape_sources:
            continue
        for p in data["pieces"]:
            flat.append((src, p["quantity"], [tuple(v) for v in p["vertices"]]))
    if not flat:
        raise ValueError(f"shape pool {path} has no pieces for {cfg.shape_sources}")
    _POOL_CACHE[key] = flat
    return flat


def _decimate(poly, max_vertices):
    """Drop vertices with the smallest triangle area until <= max_vertices,
    keeping the polygon simple."""
    poly = list(poly)
    while len(poly) > max_vertices:
        best_i, best_a = None, None
        for i in range(len(poly)):
            a, b, c = poly[i - 1], poly[i], poly[(i + 1) % len(poly)]
            tri = abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]))
            if best_a is None or tri < best_a:
                best_i, best_a = i, tri
        cand = poly[:best_i] + poly[best_i + 1:]
        if len(cand) < 3 or not _is_simple(cand):
            break
        poly = cand
    return poly


def _esicup_base(rng: random.Random, cfg: GenConfig, target_area: float, dp: int):
    """Sample a canonical polygon from the pool, scale to target area, return
    (clockwise polygon, source name)."""
    flat = _load_shape_pool(cfg)
    weights = [q for _s, q, _v in flat]
    src, _q, verts = rng.choices(flat, weights=weights, k=1)[0]
    if cfg.max_vertices and len(verts) > cfg.max_vertices:
        verts = _decimate(verts, cfg.max_vertices)
    cx, cy = _centroid(verts)
    area = abs(_signed_area(verts))
    s = math.sqrt(target_area / max(area, 1e-12))
    poly = [(round((x - cx) * s, dp), round((y - cy) * s, dp)) for x, y in verts]
    if _signed_area(poly) > 0:
        poly.reverse()
    return poly, src


def _scaled_layer(rng: random.Random, prev, ratio: float, dp: int):
    """Next layer as a copy of `prev` scaled by sqrt(ratio) about an interior
    anchor with positional jitter (keeps the canonical shape identity)."""
    x0, y0, x1, y1 = _bbox(prev)
    span = max(x1 - x0, y1 - y0)
    cx, cy = _centroid(prev)
    ax, ay = cx, cy
    for _ in range(20):
        jx = cx + rng.uniform(-0.15, 0.15) * span
        jy = cy + rng.uniform(-0.15, 0.15) * span
        if _point_in_poly((jx, jy), prev):
            ax, ay = jx, jy
            break
    s = math.sqrt(ratio)
    return [(round(ax + (x - ax) * s, dp), round(ay + (y - ay) * s, dp))
            for x, y in prev]


# --------------------------------------------------------------------------- #
# sampling helpers                                                            #
# --------------------------------------------------------------------------- #

def _sample_discrete(rng, dist: dict):
    total = sum(dist.values())
    u = rng.random() * total
    acc = 0.0
    for k, w in sorted(dist.items()):
        acc += w
        if u <= acc:
            return k
    return max(dist)


def _sample_layer_count(rng, cfg: GenConfig):
    probs = dict(cfg.layer_probs)
    if cfg.ml_frac is not None:
        p1 = max(0.0, 1.0 - cfg.ml_frac)
        rest = {k: v for k, v in probs.items() if k >= 2}
        z = sum(rest.values()) or 1.0
        probs = {1: p1, **{k: v / z * cfg.ml_frac for k, v in rest.items()}}
    return _sample_discrete(rng, probs)


def _overhang_params(cfg: GenConfig):
    if isinstance(cfg.overhang, str):
        return OVERHANG_PRESETS[cfg.overhang]
    return cfg.overhang


def _proc_range(cfg: GenConfig):
    if isinstance(cfg.dwell, str):
        return PROC_RANGE[cfg.dwell]
    return cfg.dwell


def _pick_weights(rng, cfg: GenConfig, horizon: int):
    if isinstance(cfg.weights, tuple):
        w = cfg.weights
    else:  # 'empirical': horizon-matched sampling from the competition pool
        ranked = sorted(WEIGHTS_POOL, key=lambda hw: abs(hw[0] - horizon))
        w = rng.choice(ranked[:6])[1]
    return {"w1": w[0], "w2": w[1], "w3": w[2]}


def _bay_preferences(rng, n_bays):
    cuts = sorted(rng.randint(0, 100) for _ in range(n_bays - 1))
    parts = [b - a for a, b in zip([0] + cuts, cuts + [100])]
    rng.shuffle(parts)
    return parts


# --------------------------------------------------------------------------- #
# main generation                                                             #
# --------------------------------------------------------------------------- #

def generate(cfg: GenConfig) -> dict:
    """Generate one instance; re-calibrates the area scale up to 3 times so the
    achieved density matches the target within ~7% even when bay-fit clipping
    shrinks large or strongly overhanging stacks."""
    mult, best, best_gap = 1.0, None, float("inf")
    for attempt in range(3):
        inst = _generate_once(cfg, cfg.seed + 100003 * attempt, mult)
        rho = _achieved_density(inst)
        gap = abs(rho - cfg.density) / max(cfg.density, 1e-9)
        if gap < best_gap:
            best, best_gap = inst, gap
        if gap <= 0.07:
            break
        mult = min(2.5, mult * cfg.density / max(rho, 1e-9))
    return best


def _achieved_density(inst) -> float:
    total_bay_area = sum(b["width"] * b["height"] for b in inst["bays"])
    horizon = max(b["due_date"] for b in inst["blocks"])
    load = sum(abs(_signed_area(b["shape"][0]["layers"][0])) * b["processing_time"]
               for b in inst["blocks"])
    return load / (total_bay_area * horizon)


def _generate_once(cfg: GenConfig, seed: int, area_mult: float) -> dict:
    rng = random.Random(seed)
    dp = cfg.round_dp

    # ---- bays -------------------------------------------------------------
    if cfg.bay_dims is not None:
        bays = [{"width": int(w), "height": int(h)} for w, h in cfg.bay_dims]
    else:
        bays = [{"width": rng.randint(*BAY_W_RANGE),
                 "height": rng.randint(*BAY_H_RANGE)}
                for _ in range(cfg.n_bays)]
    total_bay_area = sum(b["width"] * b["height"] for b in bays)
    max_bay_w = max(b["width"] for b in bays)
    max_bay_h = max(b["height"] for b in bays)

    # ---- temporal structure ----------------------------------------------
    lo, hi = _proc_range(cfg)
    procs = [int(round(rng.triangular(lo, hi, (lo + hi) / 2.0)))
             for _ in range(cfg.n_blocks)]
    procs = [min(max(p, lo), hi) for p in procs]
    R = cfg.release_span
    if R is None:                       # keep horizons in the competition range
        R = max(10, int(round(3.6 * (sum(procs) / len(procs)))))
    rels = [rng.randint(0, R) for _ in range(cfg.n_blocks)]
    slacks = [int(round(p * rng.uniform(0.0, cfg.slack_frac_max))) for p in procs]
    dues = [r + p + s for r, p, s in zip(rels, procs, slacks)]
    horizon = max(dues)

    # ---- block areas scaled to hit the target density ---------------------
    mean_area = area_mult * cfg.density * total_bay_area * horizon / (
        cfg.n_blocks * (sum(procs) / len(procs)))
    raw = [rng.lognormvariate(0.0, cfg.area_sigma) for _ in range(cfg.n_blocks)]
    scale = mean_area / (sum(raw) / len(raw))
    areas = [max(1.0, a * scale) for a in raw]

    p_expand, expand_rng = _overhang_params(cfg)

    blocks = []
    for i in range(cfg.n_blocks):
        n_lay = _sample_layer_count(rng, cfg)
        base_area = areas[i]

        # base polygon; re-draw until it fits the largest bay with margin
        for _attempt in range(60):
            if cfg.shape_source == "esicup":
                poly, _src = _esicup_base(rng, cfg, base_area, dp)
            else:
                nv = _sample_discrete(rng, NVERT_DIST)
                aspect = min(3.3, max(1.0, rng.lognormvariate(*ASPECT_LOGN)))
                poly = _star_polygon(rng, nv, base_area, aspect)
            x0, y0, x1, y1 = _bbox(poly)
            w, h = x1 - x0, y1 - y0
            short, longer = min(w, h), max(w, h)
            if short <= 0.92 * max_bay_h and longer <= 0.92 * max_bay_w:
                break
            base_area *= 0.92           # shrink slightly and retry
        layers = [poly]

        # upper layers: prism / shrink / expand transitions
        for _lv in range(1, n_lay):
            prev = layers[-1]
            if rng.random() < cfg.prism_frac:
                layers.append(list(prev))
                continue
            if rng.random() < p_expand:
                ratio = rng.uniform(*expand_rng)
            else:
                ratio = rng.uniform(*SHRINK_RATIO_RANGE)
            if cfg.shape_source == "esicup":
                # scaled copy of the imported polygon: keeps shape identity
                layers.append(_scaled_layer(rng, prev, ratio, dp))
                continue
            tgt = abs(_signed_area(prev)) * ratio
            px0, py0, px1, py1 = _bbox(prev)
            span = max(px1 - px0, py1 - py0)
            for _attempt in range(40):
                cx, cy = _centroid(prev)
                jx = cx + rng.uniform(-0.22, 0.22) * span
                jy = cy + rng.uniform(-0.22, 0.22) * span
                if not _point_in_poly((jx, jy), prev):
                    continue
                nv2 = _sample_discrete(rng, NVERT_DIST)
                asp2 = min(3.3, max(1.0, rng.lognormvariate(*ASPECT_LOGN)))
                cand = _star_polygon(rng, nv2, tgt, asp2, center=(jx, jy))
                bx0, by0, bx1, by1 = _bbox(cand)
                bw, bh = bx1 - bx0, by1 - by0
                if min(bw, bh) <= 0.95 * max_bay_h and max(bw, bh) <= 0.95 * max_bay_w:
                    layers.append(cand)
                    break
            else:                        # fallback: prism copy
                layers.append(list(prev))

        # whole-stack placeability: the UNION bbox over all layers (layers are
        # placed at one common offset, so their union must fit) must fit at
        # least one bay at 0 or 90 degrees; otherwise shrink uniformly
        def _stack_wh(ls):
            x0 = y0 = float("inf")
            x1 = y1 = float("-inf")
            for lay in ls:
                bx0, by0, bx1, by1 = _bbox(lay)
                x0, y0 = min(x0, bx0), min(y0, by0)
                x1, y1 = max(x1, bx1), max(y1, by1)
            return x1 - x0, y1 - y0

        for _ in range(60):
            sw, sh = _stack_wh(layers)
            # require one unit of slack so an integer grid position exists
            if any((sw <= b["width"] - 1 and sh <= b["height"] - 1) or
                   (sh <= b["width"] - 1 and sw <= b["height"] - 1) for b in bays):
                break
            cx, cy = _centroid(layers[0])
            layers = [[(cx + (x - cx) * 0.93, cy + (y - cy) * 0.93)
                       for x, y in lay] for lay in layers]

        # normalise frame: base vertex 0 -> origin; then 8 rotations
        ox, oy = layers[0][0]
        layers = [[[x - ox, y - oy] for x, y in lay] for lay in layers]
        shape = [{"orientation": k,
                  "layers": [_rotate(lay, k, dp) for lay in layers]}
                 for k in range(8)]

        wl = int(round(min(1900.0, max(2.0, rng.lognormvariate(*WORKLOAD_LOGN)))))
        blocks.append({
            "release_time": rels[i],
            "due_date": dues[i],
            "processing_time": procs[i],
            "workload": wl,
            "bay_preferences": _bay_preferences(rng, len(bays)),
            "shape": shape,
        })

    return {
        "name": cfg.name,
        "bays": bays,
        "blocks": blocks,
        "weights": _pick_weights(rng, cfg, horizon),
    }


def write_instance(cfg: GenConfig, out_dir: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    inst = generate(cfg)
    path = os.path.join(out_dir, cfg.name + ".json")
    with open(path, "w") as f:
        json.dump(inst, f)
    return path


# --------------------------------------------------------------------------- #
# quick self-test                                                             #
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    cfg = GenConfig(name="demo", seed=1, n_blocks=50, density=0.35,
                    layer_probs=LAYER_PRESETS["deep4"], overhang="high")
    inst = generate(cfg)
    print(inst["name"], len(inst["blocks"]), "blocks,",
          len(inst["bays"]), "bays, weights", inst["weights"])
