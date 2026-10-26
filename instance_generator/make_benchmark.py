"""
Build the full benchmark suite for the C&IE computational study.

Six sets, each tied to a research question of the experimental design:

  calib/      RQ1/RQ3   competition-calibrated instances (S/L regimes, 5 sizes)
  factorial/  RQ5       3x3x2x2 full factorial: density x ml_frac x overhang x dwell
  scale/      RQ3/RQ6   size sweep 100..500 blocks at fixed mid factors
  milp/       RQ4       small single-bay instances for exact (MILP/CP) comparison
  klevel/     RQ6       K-sensitivity: max layers 2/4/6 x overhang mid/high
  soundness/  RQ1       stratified corner cells for randomized soundness testing

Every instance is deterministic given its (name, seed); a manifest.csv records
the factor levels of each instance for the statistical analysis.

Usage:  python make_benchmark.py [out_root]     (default: ./benchmark)
"""

import csv
import os
import sys
import time
import zlib

from generator import GenConfig, LAYER_PRESETS, write_instance
from validate import check_instance

BASE_SEED = 20260728          # date-stamped master seed for the whole suite


def seed_of(*parts):
    """Stable per-instance seed derived from the master seed and factor tuple."""
    h = BASE_SEED
    for p in parts:
        h = (h * 1000003 + zlib.crc32(str(p).encode())) % (2**31 - 1)
    return h


def build(out_root="benchmark"):
    jobs = []  # (set, name, cfg, factor-dict)

    # ---- 1. calib: competition-calibrated -------------------------------
    for regime in ("S", "L"):
        for n in (100, 150, 200, 250, 300):
            for s in (1, 2):
                deep = (n in (200, 250)) and s == 2      # ~20% deep, like data
                name = f"C_{regime}_n{n}_s{s}"
                cfg = GenConfig(
                    name=name, seed=seed_of("calib", regime, n, s),
                    n_blocks=n, n_bays=2 + (n // 100),
                    density=0.22 if regime == "S" else 0.42,
                    layer_probs=LAYER_PRESETS["deep4" if deep else "flat2"],
                    overhang="mid", dwell=regime)
                jobs.append(("calib", name, cfg, dict(
                    regime=regime, n_blocks=n, seed=s,
                    layers="deep4" if deep else "flat2")))

    # ---- 2. factorial: RQ5 boundary-condition study ---------------------
    for d, dl in ((0.20, "20"), (0.40, "40"), (0.60, "60")):
        for m, mlab in ((0.30, "30"), (0.60, "60"), (0.90, "90")):
            for o, ol in (("low", "L"), ("high", "H")):
                for t in ("S", "L"):
                    for s in (1, 2, 3):
                        name = f"F_d{dl}_m{mlab}_o{ol}_t{t}_s{s}"
                        cfg = GenConfig(
                            name=name, seed=seed_of("fact", dl, mlab, ol, t, s),
                            n_blocks=150, n_bays=3, density=d,
                            layer_probs=LAYER_PRESETS["deep4"], ml_frac=m,
                            overhang=o, dwell=t)
                        jobs.append(("factorial", name, cfg, dict(
                            density=d, ml_frac=m, overhang=o, dwell=t, seed=s)))

    # ---- 3. scale: size sweep ------------------------------------------
    for n in (100, 200, 300, 400, 500):
        for s in (1, 2, 3, 4):
            name = f"S_n{n}_s{s}"
            cfg = GenConfig(
                name=name, seed=seed_of("scale", n, s),
                n_blocks=n, n_bays=max(2, min(5, n // 100 + 1)),
                density=0.35, layer_probs=LAYER_PRESETS["deep4"],
                overhang="mid", dwell="S")
            jobs.append(("scale", name, cfg, dict(n_blocks=n, seed=s)))

    # ---- 4. milp: small exact-comparison set ----------------------------
    for n in (10, 15, 20):
        for d, dl in ((0.25, "25"), (0.45, "45")):
            for s in (1, 2, 3):
                name = f"M_n{n}_d{dl}_s{s}"
                cfg = GenConfig(
                    name=name, seed=seed_of("milp", n, dl, s),
                    n_blocks=n, n_bays=1, bay_dims=[(45, 18)], density=d,
                    layer_probs=LAYER_PRESETS["deep4"], overhang="mid",
                    dwell="S", release_span=8)
                jobs.append(("milp", name, cfg, dict(
                    n_blocks=n, density=d, seed=s)))

    # ---- 5. klevel: K-sensitivity --------------------------------------
    for k, preset in ((2, "flat2"), (4, "deep4"), (6, "deep6")):
        for o, ol in (("mid", "M"), ("high", "H")):
            for s in (1, 2):
                name = f"K_k{k}_o{ol}_s{s}"
                cfg = GenConfig(
                    name=name, seed=seed_of("klevel", k, ol, s),
                    n_blocks=150, n_bays=3, density=0.45,
                    layer_probs=LAYER_PRESETS[preset], overhang=o, dwell="S")
                jobs.append(("klevel", name, cfg, dict(
                    max_layers=k, overhang=o, seed=s)))

    # ---- 6. soundness: stratified corner cells --------------------------
    for d, dl in ((0.20, "20"), (0.60, "60")):
        for o, ol in (("low", "L"), ("high", "H")):
            for k, preset in ((2, "flat2"), (4, "deep4"), (6, "deep6")):
                for s in (1, 2):
                    name = f"V_d{dl}_o{ol}_k{k}_s{s}"
                    cfg = GenConfig(
                        name=name, seed=seed_of("sound", dl, ol, k, s),
                        n_blocks=80, n_bays=2, density=d,
                        layer_probs=LAYER_PRESETS[preset], overhang=o, dwell="S")
                    jobs.append(("soundness", name, cfg, dict(
                        density=d, overhang=o, max_layers=k, seed=s)))

    # ---- 7. esicup: canonical-shape variant set --------------------------
    # Base polygons from the ESICUP 2D-irregular nesting benchmarks
    # (https://github.com/ESICUP/datasets), pool built by esicup_shapes.py.
    # Bridges the shape dimension to the irregular-packing literature.
    if os.path.exists("esicup_shapes.json"):
        for src in ("albano", "shirts", "trousers", "swim", "dagli", "marques"):
            for o, ol in (("mid", "M"), ("high", "H")):
                for s in (1, 2):
                    name = f"E_{src}_o{ol}_s{s}"
                    cfg = GenConfig(
                        name=name, seed=seed_of("esicup", src, ol, s),
                        n_blocks=150, n_bays=3, density=0.45,
                        layer_probs=LAYER_PRESETS["deep4"], overhang=o,
                        dwell="S", shape_source="esicup",
                        shape_pool_path="esicup_shapes.json",
                        shape_sources=[src], max_vertices=20)
                    jobs.append(("esicup", name, cfg, dict(
                        shape_src=src, overhang=o, seed=s)))
    else:
        print("[warn] esicup_shapes.json not found -> esicup set skipped "
              "(run esicup_shapes.py first)")

    # ---- 8. klevel_ext: expanded deep-stack set (P1 reinforcement) -------
    # 40 instances with genuine deep stacks: preset {deep4, deep6} x
    # overhang {mid, high} x density {0.35, 0.50} x 5 seeds, n=150.
    # Purpose: widen the thin 12-instance klevel sample behind the paper's
    # headline claim; the core KL-vs-2L comparison runs with 20 solver seeds
    # so per-instance Wilcoxon can pass Holm-corrected thresholds.
    for preset, kl in (("deep4", "d4"), ("deep6", "d6")):
        for o, ol in (("mid", "M"), ("high", "H")):
            for dens, dl in ((0.35, "35"), (0.50, "50")):
                for s in (1, 2, 3, 4, 5):
                    name = f"X_{kl}_o{ol}_r{dl}_s{s}"
                    cfg = GenConfig(
                        name=name, seed=seed_of("klevel_ext", kl, ol, dl, s),
                        n_blocks=150, n_bays=3, density=dens,
                        layer_probs=LAYER_PRESETS[preset], overhang=o,
                        dwell="S")
                    jobs.append(("klevel_ext", name, cfg, dict(
                        preset=preset, overhang=o, density=dens, seed=s)))

    # ---- run -------------------------------------------------------------
    os.makedirs(out_root, exist_ok=True)
    manifest = []
    t0 = time.time()
    for i, (subset, name, cfg, factors) in enumerate(jobs, 1):
        path = write_instance(cfg, os.path.join(out_root, subset))
        errors, _warn, stats = check_instance(path)
        if errors:
            raise SystemExit(f"[FATAL] {name}: {errors[:3]}")
        row = dict(set=subset, name=name, master_seed=cfg.seed, **factors)
        row.update({f"achieved_{k}": v for k, v in stats.items()
                    if k in ("density", "ml_frac", "horizon", "prism", "expand")})
        row["n_bays"] = stats["n_bays"]
        row["layer_hist"] = str(stats["layers"])
        manifest.append(row)
        if i % 20 == 0 or i == len(jobs):
            print(f"  {i}/{len(jobs)} ({time.time()-t0:.0f}s)")

    keys = sorted({k for r in manifest for k in r}, key=lambda k: (k != "set", k != "name", k))
    with open(os.path.join(out_root, "manifest.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(manifest)
    print(f"done: {len(jobs)} instances -> {out_root}/  (+ manifest.csv)")


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else "benchmark")
