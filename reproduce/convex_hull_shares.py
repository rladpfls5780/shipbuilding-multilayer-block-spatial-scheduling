"""Recompute the convex-hull replacement counts (post hoc re-analysis RA6) from the instance files and compare them
with the archived output and with the shares stated in the article.

    python reproduce/convex_hull_shares.py [--ogc-train DIR]

The input transform replaces a union that is not a simple polygon (a MultiPolygon or a polygon with holes) by its
convex hull: K2 does so for the union of the upper layers of a block with three or more layers (Section 4.2), and
the single-footprint controls F2D and FS for the union of all layers of a multi-layer block (Section 6.2).  The
counts follow ra_stats.py (experiments/STORM_RA_post_hoc_reanalysis_20261012), which wrote ra_stats.json.  The
extension, calibration (OGC-like), scale, and ESICUP-derived sets are in this repository; the OGC row needs the 40
OGC 2026 training instances (--ogc-train), and the auxiliary collection (the organizers' 40 final-round practice
instances) is taken from the archived output.  The article states at most 0.11% of the blocks with three or more
layers for K2 in any tested instance set, and at most 0.16% of the blocks with two or more layers for the union of
all layers in any instance set of the broad benchmark.
"""
import argparse
import json
import math
import statistics
import sys
from pathlib import Path

from shapely.geometry import MultiPolygon, Polygon
from shapely.ops import unary_union

REPO = Path(__file__).resolve().parents[1]
RA = REPO / "experiments/STORM_RA_post_hoc_reanalysis_20261012"
EB = REPO / "experiments/STORM_EB_broad_complete_config_20261007/instances"
EXT = REPO / "runtime/instance_generator/benchmark/klevel_ext"
BROAD = ("OGC", "calib", "scale", "esicup")
K2_BOUND, UNION_BOUND = 0.0011, 0.0016  # published: at most 0.11% and at most 0.16%


def needs_hull(geom):  # as in ra_stats.py
    return isinstance(geom, MultiPolygon) or not isinstance(geom, Polygon) or bool(list(geom.interiors))


def hull_stats(files):  # as in ra_stats.py
    k2_n = k2_h = all_n = all_h = 0
    k2_add, all_add = [], []
    for p in files:
        d = json.loads(Path(p).read_text(encoding="utf-8"))
        for blk in d["blocks"]:
            layers = [Polygon(l) for l in blk["shape"][0]["layers"]]
            if len(layers) >= 2:
                u = unary_union(layers)
                all_n += 1
                if needs_hull(u):
                    all_h += 1
                    all_add.append((u.convex_hull.area - u.area) / u.area)
            if len(layers) >= 3:
                u = unary_union(layers[1:])
                k2_n += 1
                if needs_hull(u):
                    k2_h += 1
                    k2_add.append((u.convex_hull.area - u.area) / u.area)
    return {"k2_blocks_3plus": k2_n, "k2_hull": k2_h, "k2_share": (k2_h / k2_n) if k2_n else None,
            "k2_added_area_median": statistics.median(k2_add) if k2_add else None,
            "multilayer_blocks": all_n, "union_hull": all_h, "union_share": (all_h / all_n) if all_n else None,
            "union_added_area_median": statistics.median(all_add) if all_add else None}


def same(a, b):
    if a is None or b is None:
        return a is None and b is None
    return a == b or abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ogc-train", help="folder with the OGC 2026 training instances prob_1.json ... prob_40.json")
    a = ap.parse_args()
    archived = json.loads((RA / "ra_stats.json").read_text(encoding="utf-8"))["RA6"]
    sets = {"extension": sorted(EXT.glob("X_*.json"))}
    for s in ("calib", "scale", "esicup"):
        sets[s] = sorted((EB / s).glob("*.json"))
    if a.ogc_train:
        sets["OGC"] = sorted(Path(a.ogc_train).glob("prob_*.json"))
    ok, used = True, {}
    for lab in ("extension", "OGC", "calib", "scale", "esicup", "auxiliary"):
        if lab not in sets:
            print("%-9s from the archived output (%s)" % (lab, "needs --ogc-train" if lab == "OGC" else
                                                         "organizer files, not recomputed"))
            used[lab] = archived[lab]
            continue
        st = hull_stats(sets[lab])
        good = all(same(st[k], archived[lab][k]) for k in archived[lab])
        ok &= good
        used[lab] = st
        if not good:
            print("%-9s DIFFERENT: recomputed %s, archived %s" % (lab, st, archived[lab]))
    k2_max = max(v["k2_share"] for v in used.values() if v["k2_share"] is not None)
    union_max = max(used[s]["union_share"] for s in BROAD)
    ok &= k2_max <= K2_BOUND and union_max <= UNION_BOUND
    print("K2 upper-layer union replaced by its hull: at most %.3f%% of the blocks with three or more layers "
          "(published at most 0.11%%); union of all layers, broad benchmark: at most %.3f%% of the multi-layer "
          "blocks (published at most 0.16%%)" % (100 * k2_max, 100 * union_max))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
