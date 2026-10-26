# -*- coding: utf-8 -*-
"""Stage 0A (plan v2, 2026-08-27): tiny exact proof set  n in {5, 8}.

Same generator, same factor rules and the SAME master-seed function as the
paper's milp/ set (make_benchmark.py: seed_of("milp", n, dl, s), single bay
45x18, deep4 layer preset, overhang mid, dwell S, release_span 8).  The full
factor grid n x rho* x replicate is generated and fixed by manifest_tiny.csv
(with SHA-256) before any run - nothing is selected after the fact.

Output: benchmark/milp_tiny/M_n{5,8}_d{25,45}_s{1,2,3}.json + manifest_tiny.csv
"""
import csv
import hashlib
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from make_benchmark import seed_of, BASE_SEED          # noqa: E402
from generator import GenConfig, LAYER_PRESETS, write_instance  # noqa: E402
from validate import check_instance                     # noqa: E402

OUT = os.path.join(ROOT, "benchmark", "milp_tiny")


def main():
    os.makedirs(OUT, exist_ok=True)
    rows = []
    t0 = time.time()
    for n in (5, 8):
        for d, dl in ((0.25, "25"), (0.45, "45")):
            for s in (1, 2, 3):
                name = f"M_n{n}_d{dl}_s{s}"
                cfg = GenConfig(
                    name=name, seed=seed_of("milp", n, dl, s),
                    n_blocks=n, n_bays=1, bay_dims=[(45, 18)], density=d,
                    layer_probs=LAYER_PRESETS["deep4"], overhang="mid",
                    dwell="S", release_span=8)
                path = write_instance(cfg, OUT)
                errors, _warn, stats = check_instance(path)
                if errors:
                    raise SystemExit(f"[FATAL] {name}: {errors[:3]}")
                sha = hashlib.sha256(open(path, "rb").read()).hexdigest()
                row = dict(set="milp_tiny", name=name, master_seed=cfg.seed,
                           base_seed=BASE_SEED, n_blocks=n, density=d, seed=s)
                row.update({f"achieved_{k}": v for k, v in stats.items()
                            if k in ("density", "ml_frac", "horizon",
                                     "prism", "expand")})
                row["n_bays"] = stats["n_bays"]
                row["layer_hist"] = str(stats["layers"])
                row["sha256"] = sha
                rows.append(row)
                print(f"  {name}: rho={stats.get('density')} layers={stats['layers']} sha={sha[:12]}")
    keys = sorted({k for r in rows for k in r},
                  key=lambda k: (k != "set", k != "name", k))
    with open(os.path.join(OUT, "manifest_tiny.csv"), "w", newline="",
              encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    print(f"done: {len(rows)} instances -> {OUT} ({time.time()-t0:.1f}s)")


if __name__ == "__main__":
    main()
