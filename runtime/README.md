# Frozen runtime

This folder is the runtime used by the complete-configuration experiments (E5, E8, E9, EA, EB, and the long-budget
follow-up). Its layout is the one the harness expects.

| Path | Contents |
|---|---|
| `YR_16/` | Frozen solver build: `solver.py` (SHA-256 `48af0c9a3b0f78458d4c774892a2b3426be727dfdd6edfb691811b9747127529`) and the entry point `myalgorithm.py`. |
| `BEST/` | Checker build. The harness scores every returned schedule with `BEST/utils.py`, the organizers' benchmark checker; `solver.py` and `myalgorithm.py` belong to the build whose hash the harness verifies. |
| `instance_generator/bitpack_ablation_20260904/` | Run harness: `fairness_local.py` (build checks and arm definitions), `fair_manifest.py` (expected build hashes, instance lists, and instance SHA-256 values), `fair_search_one.py` (one search run in its own process), `fair_check_one.py` (checker process), `transforms.py` (K2, F2D, and FS representation transforms). |
| `instance_generator/benchmark/klevel_ext/` | The 40 synthetic extension instances. |
| `instance_generator/benchmark/calib/` | The calibration instance used by the harness's smoke mode. |

## Files to add from the organizer package

These files are distributed by the OGC 2026 organizers and are not included:

1. `utils.py` from the organizer package (it contains the benchmark checker): copy it to `YR_16/utils.py` and
   `BEST/utils.py`. Its MD5 must be `d38be094b28a1014ed5e6999d6a7f01a`.
2. The 40 training instances `prob_1.json` … `prob_40.json`: copy them to `train/`.

The harness then reproduces the build hashes recorded in the experiment manifests (`engine_sha`, `checker_sha`) and
refuses to run if any file differs. `reproduce/verify_analyses.py --workdir DIR --ogc-utils ... --ogc-train ...` places
these files in a copy of the repository with the original folder layout, and `reproduce/prepare_rerun.py` does the same
for a new run of one experiment (see Section 3.2 of the main README).
