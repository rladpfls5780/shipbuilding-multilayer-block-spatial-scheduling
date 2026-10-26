"""OGC instance statistics quoted in Section 1 and Section S4.1 (86.7%, 11.5%, 42.8%).

Input : the 40 publicly released OGC 2026 training instances (prob_1.json ... prob_40.json; OGC, 2026).
Output: ogc_instance_stats.json (totals and per-instance counts) and ogc_instance_stats.csv (per instance).

Definitions (Section S4.1)
- A block is multi-layer when it has two or more layers; deep when it has three or more.
- For every pair of adjacent layers (z, z+1) of every block, the overhang area is the area of layer z+1 outside the
  plan-view projection of layer z, area(P_{z+1} minus P_z), computed with polygon operations (Shapely). A pair counts
  as an overhang pair when this area exceeds 0.01 m^2.
- Layers are listed bottom-up in the instance file (layer 0 = base layer). Every listed orientation is evaluated, and
  the script reports whether the counts are the same in all of them.

Usage: python3 ogc_instance_stats.py <folder with prob_*.json> [output folder]
"""
import csv
import hashlib
import json
import sys
from pathlib import Path

from shapely.geometry import Polygon
from shapely.validation import make_valid

THRESHOLD = 0.01  # m^2


def poly(coords):
    p = Polygon(coords)
    return p if p.is_valid else make_valid(p)


def overhang_flags(layers):
    ps = [poly(c) for c in layers]
    return [ps[z + 1].difference(ps[z]).area > THRESHOLD for z in range(len(ps) - 1)]


def main(src, out):
    files = sorted(Path(src).glob("prob_*.json"), key=lambda p: int(p.stem.split("_")[1]))
    assert len(files) == 40, len(files)
    tot = dict(blocks=0, multi=0, deep=0, pairs=0, overhang_pairs=0)
    orient_counts, mismatches, per = {}, [], []
    for f in files:
        data = json.loads(f.read_bytes())
        row = dict(instance=f.stem, sha256=hashlib.sha256(f.read_bytes()).hexdigest(), blocks=0, multi=0, deep=0,
                   pairs=0, overhang_pairs=0)
        for bi, b in enumerate(data["blocks"]):
            shapes = b["shape"]
            orient_counts[len(shapes)] = orient_counts.get(len(shapes), 0) + 1
            per_orient = [(len(s["layers"]), sum(overhang_flags(s["layers"]))) for s in shapes]
            if len(set(per_orient)) != 1:
                mismatches.append((f.stem, bi, per_orient))
            n_layers, n_over = per_orient[0]            # first listed orientation
            row["blocks"] += 1
            row["multi"] += n_layers >= 2
            row["deep"] += n_layers >= 3
            row["pairs"] += max(n_layers - 1, 0)
            row["overhang_pairs"] += n_over
        for k in tot:
            tot[k] += row[k]
        per.append(row)
    res = dict(instances=len(files), **tot,
               multi_share=round(100 * tot["multi"] / tot["blocks"], 1),
               deep_share=round(100 * tot["deep"] / tot["blocks"], 1),
               overhang_pair_share=round(100 * tot["overhang_pairs"] / tot["pairs"], 1),
               threshold_m2=THRESHOLD, orientations_per_block=dict(sorted(orient_counts.items())),
               same_in_every_listed_orientation=not mismatches, orientation_mismatches=mismatches[:20],
               per_instance=per)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "ogc_instance_stats.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    with open(out / "ogc_instance_stats.csv", "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(per[0].keys()))
        w.writeheader()
        w.writerows(per)
    print({k: v for k, v in res.items() if k not in ("per_instance", "orientation_mismatches")})


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else ".")
