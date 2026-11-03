# Spatial scheduling of multi-layer shipbuilding blocks: code and data

This repository contains the materials needed to reproduce the results reported in the article
**"A time-expanded occupancy framework for spatial scheduling of multi-layer shipbuilding blocks"**: the frozen
solver build and run harness, the instance generator and the instance files used in the runs, the run-level records
of the reported experiments, the analysis scripts with their archived outputs, and scripts that check all of these.

The OGC 2026 instances and the official feasibility checker (the benchmark checker) are distributed by the
competition organizers (OGC, 2026) and are **not** included; see [Third-party material](#third-party-material).

There are three ways in:

1. [Quick check](#1-quick-check): recompute the reported tables and statistics from the archived run-level records
   (about a minute).
2. [Results map](#2-results-map): for each table and reported result, the records and the analysis that produce it.
3. [Optional re-runs](#3-optional-re-runs): regenerate the instances, run a search experiment again, or use the
   official checker.

The details of the individual experiments are at the end ([Experiment details](#experiment-details)).

## 1. Quick check

Requirements: Python 3.10 or later with NumPy and Shapely (`pip install -r requirements.txt`). From the repository
root:

```bash
python reproduce/verify_analyses.py --skip-heavy
```

The script copies the repository into a temporary folder with the folder layout that the archived scripts expect,
runs each analysis script on the archived run-level records, and compares every regenerated output with the archived
one (timestamps, the run times of the analyses themselves, and absolute paths are ignored). It first checks that every
instance file listed in the experiment records is present and equals the input recorded for the runs. Without the
organizer files, fifteen checks run; each should report `MATCH`:

```text
Inputs     MATCH   Section 6.1 (instance files equal to the inputs recorded for the runs)
Table2     MATCH   Table 2 (instance characteristics; OGC row needs --ogc-train)
RA6        MATCH   Sections 4.2 and 6.2 (convex-hull replacement shares; OGC row needs --ogc-train)
E10        MATCH   Section 6.2 (instances on which the admission rule can act)
MILP       MATCH   Table 3, Appendix A
E9-main    MATCH   Table 5 (extension-set row), Table 6, Section 7.3
EB         MATCH   Table 5 (broad benchmark rows), Table 7, Section 7.3
Prelim     MATCH   Section 7.3 (earlier preliminary comparison with F2D and FS)
K2round    MATCH   Appendix C (rounded K2: comparisons without the changed instances)
LB600      MATCH   Table 5 (600-s follow-up row), Section 7.3
E8         MATCH   Table 4 (field reuse), Section 7.2
E5         MATCH   Table 4 (bit-packed checking)
kernel     MATCH   Section 7.2 (kernel speedup on pre-built states)
RA4        MATCH   Section 7.1 (re-scan of final K2 schedules)
crane      MATCH   Section 7.1 (crane-interference diagnostic)
```

Each line also shows the run time of the check, and indented lines below a check give details or say what was skipped.
The checks that need organizer files (`OPS`, `OGC-stats`) are reported as `SKIPPED`. With the organizer files, the OGC
rows of Table 2, of the convex-hull counts, and of the admission-rule diagnostic, the OGC set statistics, the
operational decomposition, and the post hoc conflict analysis (`EA`, which takes several minutes and needs Numba) also
run, and `Inputs` also checks the organizer files against the hashes recorded for the runs:

```bash
python reproduce/verify_analyses.py --ogc-utils PATH/TO/utils.py --ogc-train PATH/TO/train
```

Without `--skip-heavy`, two further checks of the rounded K2 transform (Appendix C) also run: `K2masks` rebuilds the
masks of every block and orientation of the 144 instances of the search experiments with the solver's own
preprocessing (tens of minutes; its OGC row needs `--ogc-train` and is otherwise taken from the archived output), and
`K2sched` re-checks the stored final K2 schedules of the instances with missing cells (a few minutes).

`--ogc-utils` is `utils.py` from the organizer package (it contains the benchmark checker) and `--ogc-train` the
folder with the 40 training instances `prob_1.json` … `prob_40.json`. `--list` lists all checks, `--only NAME ...`
runs selected ones, and `--regenerate` adds the regeneration of the synthetic instances (Section 3.1). The scripts run
in Python's UTF-8 mode, so the result does not depend on the system's default encoding (for example CP949 on a Korean
Windows installation). If `--workdir DIR` is used to keep the mirror, `DIR` must be new or empty and outside this
repository; the verifier never removes existing contents. The checks were run under Linux with Python 3.10 and 3.12.

## 2. Results map

"Records" are the run-level records; "Analysis" is the script that produces the reported statistics from them;
`verify_analyses.py` names the check in the last column.

| Article | Experiment folder | Records | Analysis → output | Check |
|---|---|---|---|---|
| Section 6.1 (instances) | `runtime/instance_generator/benchmark/`, `experiments/*/instances*/`, `instance_generator/benchmark_milp.zip` | instance files; hashes in the manifests and locks | `reproduce/check_inputs.py`; generator: Section 3.1 | `Inputs` |
| Table 2 | `runtime/instance_generator/benchmark/klevel_ext/`, `experiments/STORM_EB_broad_complete_config_20261007/instances/` | instance files | `reproduce/table2_instance_characteristics.py` | `Table2` |
| Section 6.1 (OGC set statistics) | `experiments/STORM_OGC_instance_statistics_20261007/` | OGC instances (organizers) | `ogc_instance_stats.py` → `ogc_instance_stats.json` | `OGC-stats` |
| Section 6.2 (admission rule) | `experiments/STORM_E10_admission_rule_sensitivity_20261024/` | instance files | `diag_slack_fast.py` → `diag_slack_at_release_all_sets.json` | `E10` |
| Sections 4.2 and 6.2 (convex-hull replacement shares) | `experiments/STORM_RA_post_hoc_reanalysis_20261012/` | instance files | `ra_stats.py` → `ra_stats.json`, `ra_stats.md` (RA6); recomputed by `reproduce/convex_hull_shares.py` | `RA6` |
| Table 3, Appendix A | `experiments/STORM_exact_MILP_comparison_20260828/` | `runs.jsonl`, `starts/` | `scripts/analyze_milp_exact.py` → `analyze_final_출력.txt`; model `scripts/milp_exact.py` with `scripts/milp_rq4.py` (needs Gurobi); staged plan `gurobi_7200s_exact_validation_plan_20260827.md` | `MILP` |
| Table 5 (extension-set row), Table 6, Section 7.3 (depth × checking interaction) | `experiments/STORM_E9_unified_depth_checking_20261001/` | `results/e9_main_depth_x_scan_strict180.jsonl` | `analyze_e9.py main` → `results/e9_main_depth_x_scan_strict180_analysis.json` | `E9-main` |
| Table 5 (broad benchmark rows), Section 7.3 | `experiments/STORM_EB_broad_complete_config_20261007/` | `results/eb_broad_complete_strict180.jsonl` | `analyze_eb.py full` → `results/eb_broad_complete_strict180_analysis.json` (`P1_full_vs_k2_changed`, `N1_full_vs_k2_identical`) | `EB` |
| Table 7, Section 7.3 (single-footprint controls F2D and FS) | `experiments/STORM_EB_broad_complete_config_20261007/` | `results/eb_broad_complete_strict180.jsonl` | `analyze_eb.py full` → `results/eb_broad_complete_strict180_analysis.json` (`S1_full_vs_f2d_all`, `S2_full_vs_fs_all`, `supporting_f2d_vs_fs_all`; OGC rows in `by_set`; iteration medians in `arms`) | `EB` |
| Section 7.3 (earlier preliminary comparison with F2D and FS) | `experiments/STORM_reference_config_comparisons_20260728/` | `raw.csv` (suite `main`) | `make_paper_tables.py` → `paper_tables.tex` (first table, rows "all"); recomputed with the article's conventions by `reproduce/preliminary_comparison.py` | `Prelim` |
| Table 5 (600-s follow-up row), Section 7.3 | `experiments/STORM_long_budget_followup_20261013/` | `runs/long_600/results/`, `runs/long_180/results/` | `analyze_validation.py long` → `analysis/long_analysis.json` | `LB600` |
| Section 7.1 (conflicting pairs in final Full schedules) | `experiments/STORM_EA_full_only_mechanism_20261007/` | `results/ea_main_k2_full_strict180.jsonl`, final schedules in `results/ea_main_k2_full_strict180_blocks/` | `analyze_ea.py full` → `results/ea_main_k2_full_strict180_analysis.json` | `EA` |
| Section 7.1 (re-scan of final K2 schedules under Full) | `experiments/STORM_RA_post_hoc_reanalysis_20261012/` | `ra4_rows/` | `ra4_opportunity.py --summarize` → `ra4_summary.json` | `RA4` |
| Section 7.1 (crane-interference diagnostic) | `experiments/STORM_crane_interference_diagnostic_20261011/` | `rows/` | `diag_e4_crane.py`, `summarize_e4.py` → `e4_summary.json` | `crane` |
| Section 7.2 (agreement and incremental-update audits) | `experiments/STORM_matched_cellwise_kernel_20260909/`, `experiments/incremental_occupancy_validation_20260908/` | `targeted_candidate_accuracy.json`, `incremental_occupancy_validation.json` | `run_targeted_candidate_accuracy.py`, `validate_incremental_occupancy_20260908.py` (re-run with the solver) | – |
| Section 7.2 (kernel speedup on 288 pre-built states) | `experiments/STORM_matched_cellwise_kernel_20260909/` | `matched_kernel.jsonl` | `run_matched_cellwise_kernel.py` → `matched_kernel_analysis.json` (recomputed by `reproduce/kernel_speedup.py`) | `kernel` |
| Table 4 (field reuse), Section 7.2 (mask supply) | `experiments/STORM_E8_compiled_reconstruction_20260911/` | `results/e8_compiled_reconstruction_strict180.jsonl` | `analyze_e8.py full` → `results/e8_compiled_reconstruction_analysis.json` | `E8` |
| Table 4 (bit-packed checking) | `experiments/STORM_E5_sparse_endtoend_20260909/` | `results/e5_sparse_strict180.jsonl` | `analyze_e5.py full` → `results/e5_sparse_analysis.json` | `E5` |
| Section 7.3 (tardiness reductions) | `experiments/STORM_operational_decomposition_20261013/` | E9 and EB records | `analyze_operational.py` → `summary.csv`, `operational_metrics.json` | `OPS` |
| Proposition 1 and Appendix C (rounded K2 transform) | `reproduce/k2_rounding_check/` | instance files; run records from E9, EB, and the long-budget follow-up; final schedules from EB, the long-budget follow-up, and EA | `reproduce/k2_mask_inclusion.py` → `k2_mask_inclusion.json`; `reproduce/k2_rounding_effects.py` → `k2_rounding_sensitivity.json` and, with `--schedules`, `k2_stored_schedules.json` | `K2masks`, `K2round`, `K2sched` |
| Appendix C (search settings) | `runtime/YR_16/solver.py` | – | – | – |

The final schedules (`*_blocks/` folders) and the JSONL records hold the same runs: the analyses read both and check
that they agree, so neither can be removed.

## 3. Optional re-runs

### 3.1 Regenerate the synthetic instances

The instance files in this repository are the reference for the reported runs: their SHA-256 values are recorded in
the experiment manifests and locks, the runners and analyses check them, and so does the `Inputs` check. The generator
can recreate them:

```bash
python reproduce/verify_analyses.py --only Regenerate      # or: python reproduce/regenerate_instances.py
```

From `instance_generator/`, `python make_benchmark.py OUT` writes the sets used in the article (calib, scale, esicup,
milp, and klevel_ext, the extension set), three further sets (factorial, klevel, soundness), and `manifest.csv` to
`OUT` (about 30 s). `experiments/STORM_exact_MILP_comparison_20260828/scripts/make_milp_tiny.py` writes the twelve
MILP instances with 5 and 8 blocks with the same generator and seed function; it imports the generator from its parent
folder. `extract_calibration.py` recomputes the calibration statistics built into `generator.py` from the OGC
instances, and `esicup_shapes.py` builds `esicup_shapes.json` from the ESICUP datasets.

The generator is plain Python and rounds every vertex coordinate to four decimals. Its output depends on the Python
version through one function: `generator._centroid` uses the built-in `sum()`, and Python 3.12 changed the summation of
floating-point numbers to compensated (Neumaier) summation. The centroids then differ in the last bits, a coordinate
that lies on a rounding boundary can round the other way, and the change carries over to the layers built from it. The
sets of `make_benchmark.py` (generated on 28–29 July 2026) are reproduced exactly with the summation of Python 3.11 and
earlier, and the twelve smallest MILP instances (27 August 2026) with that of Python 3.12. `regenerate_instances.py`
therefore runs each part of the generator with the summation of its original environment, on any Python version, and
compares the files byte for byte; under Linux, with Python 3.10–3.13, every file is identical.
With `--summation native`, the running Python's own `sum()` is used instead: on Python 3.12 and later, 12 of the files
written by `make_benchmark.py` then differ in a few coordinates by 1 × 10⁻⁴ m (2 × 10⁻⁴ m at most, in
`X_d6_oH_r50_s2.json`) or in the sign of a zero, and on Python 3.11 and earlier one MILP instance (`M_n8_d45_s1.json`)
differs in two coordinates by 1 × 10⁻⁴ m.

### 3.2 Run a search experiment again

The runners keep their records in the experiment folder and resume from the records they find there, so a copy of the
repository would only resume the archived runs. `prepare_rerun.py` builds a copy for a new run:

```bash
python reproduce/prepare_rerun.py E9 --workdir DIR --ogc-utils PATH/TO/utils.py --ogc-train PATH/TO/train
```

It builds `DIR/project` with the original folder layout and the organizer files in place, moves the archived outputs
of the experiment (E5, E8, E9, EA, or EB) inside the copy to `archived_outputs/`, and prints the commands to run: for
E9, a short set-up check (`run_e9.py dryrun`), then `run_e9.py smoke`, `run_e9.py full`, and `analyze_e9.py main`. The
repository itself is not changed. Each run takes up to 180 s and six runs execute concurrently, so the full runs take
about 40 hours (E9), 35 hours (EB), 6 hours (E5), 4 hours (E8), and 3.5 hours (EA). The runs were made on one
workstation (Intel Core i7-14700, 28 logical CPUs, Windows 11) with Python 3.12.3, NumPy 2.3.1, Numba 0.67.0, and
Shapely 2.1.2. Because the search is time-limited, a new run on other hardware reproduces the protocol, not the
run-level objective values; the reported statistics are reproduced from the archived records (Section 1).

Other experiments:

- **Long-budget follow-up.** `prepare_validation.py` runs only in the recorded environment: it checks the Python
  executable and the package versions given in `design.json`, and its execution lock uses Windows file locking.
- **Exact MILP comparison.** `scripts/milp_exact.py` needs Gurobi (13.0.2 was used) and SciPy. The folders it reads
  and writes are set at the top of `milp_exact.py` (`ROOT`, `RESULTS`) and `milp_rq4.py` (`REF_DIR`, the folder of the
  benchmark checker).
- **Kernel benchmark and audits.** `run_matched_cellwise_kernel.py`, `run_targeted_candidate_accuracy.py`, and
  `validate_incremental_occupancy_20260908.py` refer to the original project folder (`C:\Users\USER\Desktop\OGC
  2026\...`); run them in a copy made with `verify_analyses.py --workdir DIR --ogc-utils ... --ogc-train ...` through
  `python reproduce/compat.py DIR/project SCRIPT ...` from the script's folder in that copy.

### 3.3 Official checker and organizer files

`runtime/README.md` describes where the organizers' `utils.py` and training instances go. The harness then verifies
the combined build hashes recorded in the manifests (`engine_sha`, `checker_sha`) before every run and scores every
returned schedule with the official checker.

## Repository layout

| Folder | Contents |
|---|---|
| `reproduce/` | `verify_analyses.py` (runs all checks), `check_inputs.py`, `table2_instance_characteristics.py`, `admission_rule_slack.py`, `kernel_speedup.py`, `convex_hull_shares.py`, `preliminary_comparison.py`, `k2_mask_inclusion.py` and `k2_rounding_effects.py` with their outputs in `k2_rounding_check/`, `regenerate_instances.py`, `prepare_rerun.py`, and `compat.py` (runs an archived script unchanged on another machine). |
| `runtime/` | Frozen solver build `YR_16/` (`solver.py`, `myalgorithm.py`), the checker build `BEST/`, the run harness (`instance_generator/bitpack_ablation_20260904/`), and the 40 synthetic extension instances (`instance_generator/benchmark/klevel_ext/`). See `runtime/README.md`. |
| `instance_generator/` | Instance generator (`generator.py`, `make_benchmark.py`, `validate.py`), the design table `manifest.csv`, the ESICUP-derived base shapes (`esicup_shapes.json`), and the milp set (`benchmark_milp.zip`; the exact MILP comparison uses its instances with 10 and 15 blocks). |
| `experiments/` | One folder per reported experiment: protocol, manifest, run and analysis scripts, run-level records, and archived analysis outputs. The calibration, scale, and ESICUP-derived instances are in `experiments/STORM_EB_broad_complete_config_20261007/instances/`. Folder names are those of the original project; the scripts locate each other by these names. |

## Experiment details

Experiment numbers in folder names (E5, E8, E9, E10, EA, EB, RA) are the numbers used in the protocols.

| Experiment | Design | Runs |
|---|---|---|
| E9 (complete-configuration comparison) | K2 and Full × Boolean-array, compiled sparse-cell, and compiled bit-packed checking; 40 extension instances, seeds 1–20, strict 180 s | 4,800 |
| Long-budget follow-up | K2 and Full, bit-packed checking; 24 extension instances, seeds 1–5; separate strict 180-s and 600-s runs | 480 |
| EB (broad comparison) | K2, Full, F2D, FS with bit-packed checking; 104 broad-benchmark instances, seeds 1–10 (K2 and Full in Table 5, F2D and FS in Table 7) | 4,160 |
| Earlier preliminary comparison | K2, Full, F2D, FS in an earlier configuration of the solver (Boolean-array checking, nominal 60-s budget); 104 broad-benchmark instances, seeds 1–10 | 4,160 |
| EA (post hoc rerun) | K2 and Full, bit-packed checking, seeds 1–5, keeping the final schedules | 400 |
| RA4, crane diagnostic | Post hoc re-scans of the EA final schedules | – |
| E8 | Field reuse vs compiled reconstruction; Full, bit-packed, 20 six-layer instances, 12 seeds | 480 |
| E5 | Bit-packed vs compiled sparse-cell vs Boolean-array checking; Full, 20 six-layer instances, 12 seeds | 720 |
| Matched kernel and audits | Kernel timing on 288 pre-built states; candidate-agreement and incremental-update audits | – |
| Exact MILP | Finite-candidate MILP, K2 and Full, 24 single-bay instances, 7,200 s | 48 |
| E10 diagnostic | Slack at release: the instances on which the admission rule can act | – |
| K2 rounding check | Masks of Full, of K2 as run, and of K2 without the rounding of the merged layer for the 144 instances of the search experiments; Full–K2 contrasts without the 14 instances whose K2 masks the rounding changed; re-check of the 75 stored final K2 schedules of the 8 instances with missing cells | – |

The protocols (`protocol_*.md`, the staged MILP plan, and the locked design of the long-budget follow-up) state the
design of each experiment; the manifests and the run metadata (`*_run_meta.json`, with the execution environment)
record the frozen build and settings. The run metadata also record when a run was resumed after an interruption
(`resumed`).

The 600-s run of the long-budget follow-up stopped once, on 14 October 2026, when Windows refused to replace a derived
record file (`PIPELINE_FAILED.json`, `pipeline_v45.log`). At that point 27 of the 120 instance–seed blocks (54 of 240
runs) had been written. The other 93 blocks, identified only by their missing files, were run with `resume_v45.py`,
which changes only how the files are written. `RECOVERY_LOCK_v45.json` fixed these blocks and the hashes of the adapter,
the design, and the data before the resumed run; `RECOVERY_RESUME_COMPLETE.json` and `RECOVERY_VERIFIED.json` record the
complete ledger of 240 runs, all replayed by the benchmark checker, and the verified analysis. The hashes in these files
match the included records.

`experiments/STORM_E2_E4_experiment_package_v1_20260904/` holds the two files of an earlier experiment
package that the later experiments use: `experiment_common.py` (shared helpers, imported by every later experiment)
and `experiment_manifest.json`, which it loads (instance list, seeds, and build hashes). The RA
protocol defines six post hoc re-analyses; the article reports RA4 and RA6. The inputs and outputs of RA4 are included,
and `ra_stats.py` wrote `ra_stats.json` and `ra_stats.md` (RA1–RA3, RA5, and RA6), with the frozen inputs recorded in
`ra_manifest.json` (`ra_freeze.py`). `ra_stats.py` reads files of the original project that are not all included, so it
is archived rather than re-run; `reproduce/convex_hull_shares.py` recomputes RA6 from the instance files. The staged
MILP plan and the long-budget plan are written in Korean; they are kept unchanged (the hash of the long-budget plan is
recorded in `DESIGN_LOCK.json` and the run metadata).

`experiments/STORM_reference_config_comparisons_20260728/` holds the run-level records of the comparisons made with the
first experiment harness (`raw.csv`). Its suite `main` is the earlier preliminary comparison reported in Section 7.3,
with the arms `repr_full` (Full), `repr_2lvl` (K2), `repr_flat` (F2D), and `repr_stack` (FS); the other suites are
earlier runs that the article does not report. The folder also holds the representation transforms of that harness
(`transforms.py`) and the analysis that produced the archived table (`make_paper_tables.py` → `paper_tables.tex`, where
Full is labeled KL and K2 2L; `python make_paper_tables.py raw.csv` regenerates it with pandas and SciPy). These runs
used an earlier build of the solver, which is not included; the reported values are recomputed from the records
(`Prelim`).

## Third-party material

- **OGC 2026 instances and benchmark checker.** The 40 training instances, the problem statement, and `utils.py` (which
  contains the benchmark checker) are distributed by the organizers and are not included. Their file names and SHA-256
  hashes are listed in the manifests (for example `eb_manifest.json`); `verify_analyses.py --ogc-train ... --ogc-utils
  ...` checks obtained copies against them.
- **ESICUP shapes.** The base polygons of the `esicup` set are taken from the ESICUP datasets
  (https://github.com/ESICUP/datasets); per-dataset attributions are in `instance_generator/ESICUP_SOURCES.md`.

## Notes

- All files except `README.md`, `runtime/README.md`, the license files, `requirements.txt`, `.gitattributes`,
  `.gitignore`, and the scripts in `reproduce/` with the outputs in `reproduce/k2_rounding_check/` are byte-for-byte
  copies of the archived originals. `.gitattributes`
  disables line-ending conversion so that the hashes recorded in the manifests remain valid after checkout.
- Run records contain the original absolute Windows paths and workstation names; these are left unchanged.
- The K2 transform of the runs (`transforms.py`, `k2`) stores the merged upper layer with its vertex coordinates
  rounded to four decimals. `reproduce/k2_rounding_check/` holds the outputs of the check of this rounding
  (Appendix C), made for release v1.0.2 with Python 3.13, NumPy 2.3.1, and Shapely 2.1.2.
- Archived protocols, summaries, and plans cite the table and section numbers of the manuscript version current when
  they were written (for example, "Table 2" in the EB protocol and summary is the earlier preliminary comparison). The
  [Results map](#2-results-map) gives the numbers of the article.
- Some paths are up to about 135 characters long below the repository folder; on Windows, clone into a short folder or
  enable long paths (`git config --global core.longpaths true`).

## License

Code (Python and PowerShell scripts) is released under the MIT License (`LICENSE`). Data, run records, protocols, and documentation are
released under the Creative Commons Attribution 4.0 International License (`LICENSE-DATA.md`). Third-party material
keeps its original terms.

## Citation

If you use these materials, please cite the article. The full reference will be added here on publication.
