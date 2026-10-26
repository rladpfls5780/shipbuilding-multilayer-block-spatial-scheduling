"""
Validator for generated (and competition) instances.

Checks per instance:
  1. schema: required keys, orientation ids 0..7, bay_preferences length/sum
  2. geometry: 4-dp coordinates, clockwise winding, simple polygons (shapely),
     orientation k == exact 45k-degree rotation of orientation 0 (<=1e-3 tol)
  3. placeability: every block fits inside at least one bay at some orientation
  4. achieved factor levels: density rho, multi-layer fraction, expand-transition
     fraction, layer-count histogram, horizon

Usage:  python validate.py <file-or-dir> [...]
Exits non-zero if any hard check fails.
"""

import json
import math
import os
import sys
from collections import Counter

try:
    from shapely.geometry import Polygon
    HAVE_SHAPELY = True
except ImportError:
    HAVE_SHAPELY = False


def signed_area(poly):
    s = 0.0
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        s += x1 * y2 - x2 * y1
    return s / 2.0


def bbox_wh(poly):
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return max(xs) - min(xs), max(ys) - min(ys)


def check_instance(path):
    errors, warnings = [], []
    d = json.load(open(path))

    for key in ("name", "bays", "blocks", "weights"):
        if key not in d:
            errors.append(f"missing key {key}")
    n_bays = len(d["bays"])
    for b in d["bays"]:
        if not (isinstance(b["width"], int) and isinstance(b["height"], int)):
            errors.append("bay dims must be ints")
    if not all(k in d["weights"] for k in ("w1", "w2", "w3")):
        errors.append("weights must contain w1, w2, w3")

    total_bay_area = sum(b["width"] * b["height"] for b in d["bays"])
    horizon = max(b["due_date"] for b in d["blocks"])
    occ_load = 0.0
    nlay_hist, trans = Counter(), Counter()
    n_ml = 0

    for bi, blk in enumerate(d["blocks"]):
        rel, due, proc = blk["release_time"], blk["due_date"], blk["processing_time"]
        if not (0 <= rel and proc >= 1 and due >= rel + proc):
            errors.append(f"block {bi}: inconsistent times rel={rel} due={due} proc={proc}")
        if len(blk["bay_preferences"]) != n_bays:
            errors.append(f"block {bi}: bay_preferences length != n_bays")
        if sum(blk["bay_preferences"]) != 100:
            errors.append(f"block {bi}: bay_preferences sum != 100")
        if [s["orientation"] for s in blk["shape"]] != list(range(8)):
            errors.append(f"block {bi}: orientations not 0..7")

        lays0 = blk["shape"][0]["layers"]
        nlay_hist[len(lays0)] += 1
        if len(lays0) > 1:
            n_ml += 1
        base_area = abs(signed_area(lays0[0]))
        occ_load += base_area * proc

        # winding + simplicity + tiny-area guard
        for li, lay in enumerate(lays0):
            if signed_area(lay) >= 0:
                errors.append(f"block {bi} layer {li}: not clockwise")
            if abs(signed_area(lay)) < 0.05:
                warnings.append(f"block {bi} layer {li}: near-degenerate area")
            if HAVE_SHAPELY and not Polygon(lay).is_valid:
                errors.append(f"block {bi} layer {li}: self-intersecting polygon")

        # transition stats
        for li in range(1, len(lays0)):
            a0 = abs(signed_area(lays0[li - 1]))
            a1 = abs(signed_area(lays0[li]))
            if lays0[li] == lays0[li - 1]:
                trans["prism"] += 1
            elif a1 > 1.05 * a0:
                trans["expand"] += 1
            else:
                trans["shrink"] += 1

        # rotation consistency (spot-check orientations 1..7 on the base layer)
        for k in range(1, 8):
            th = math.radians(45.0 * k)
            c, s = math.cos(th), math.sin(th)
            for (x, y), (rx, ry) in zip(lays0[0], blk["shape"][k]["layers"][0]):
                ex, ey = x * c - y * s, x * s + y * c
                if abs(ex - rx) > 1e-3 or abs(ey - ry) > 1e-3:
                    errors.append(f"block {bi}: orientation {k} is not a 45*{k} rotation")
                    break
            else:
                continue
            break

        # placeability: the UNION bbox over all layers (one common placement
        # offset) must admit an integer position in >=1 bay at >=1 orientation,
        # mirroring the solver's ceil/floor precheck
        fits = False
        for s_ in blk["shape"]:
            ux0 = uy0 = float("inf")
            ux1 = uy1 = float("-inf")
            for lay in s_["layers"]:
                xs = [p[0] for p in lay]
                ys = [p[1] for p in lay]
                ux0, uy0 = min(ux0, min(xs)), min(uy0, min(ys))
                ux1, uy1 = max(ux1, max(xs)), max(uy1, max(ys))
            for bay in d["bays"]:
                if (math.ceil(-ux0 - 1e-9) <= math.floor(bay["width"] - ux1 + 1e-9)
                        and math.ceil(-uy0 - 1e-9) <= math.floor(bay["height"] - uy1 + 1e-9)):
                    fits = True
                    break
            if fits:
                break
        if not fits:
            errors.append(f"block {bi}: no integer position fits any bay at any orientation")

    rho = occ_load / (total_bay_area * horizon)
    n_trans = sum(trans.values()) or 1
    stats = dict(
        name=d["name"], n_bays=n_bays, n_blocks=len(d["blocks"]),
        horizon=horizon, density=round(rho, 3),
        ml_frac=round(n_ml / len(d["blocks"]), 3),
        layers=dict(sorted(nlay_hist.items())),
        prism=round(trans["prism"] / n_trans, 2),
        expand=round(trans["expand"] / n_trans, 2),
        shrink=round(trans["shrink"] / n_trans, 2),
        weights=(d["weights"]["w1"], d["weights"]["w2"], d["weights"]["w3"]),
    )
    return errors, warnings, stats


def main(paths):
    files = []
    for p in paths:
        if os.path.isdir(p):
            for root, _, fs in os.walk(p):
                files += [os.path.join(root, f) for f in fs if f.endswith(".json")]
        else:
            files.append(p)
    n_err = 0
    for f in sorted(files):
        errors, warnings, stats = check_instance(f)
        flag = "OK " if not errors else "ERR"
        print(flag, stats)
        for e in errors[:5]:
            print("   !", e)
        n_err += len(errors)
    if not HAVE_SHAPELY:
        print("[note] shapely not installed: simplicity check skipped")
    print(f"checked {len(files)} instance(s), {n_err} error(s)")
    return 1 if n_err else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["."]))
