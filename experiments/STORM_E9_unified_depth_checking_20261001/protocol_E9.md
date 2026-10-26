# E9 protocol: representation depth x feasibility-checking implementation under one configuration

Protocol version E9-1.0. Frozen on 2026-10-01, before any E9 outcome was generated.

## Status and timing

E9 was designed after the outcomes of the strict 180-s extension comparison (Table 2), the E4 depth-by-scan experiment, the E5 scan-backend experiment, and the finals-practice comparison were known. It is a confirmatory replication under a single execution configuration, not an untouched external confirmation. The solver build, search settings, instances, checker, and harness are unchanged from E4-E6.

## Why E9 is run

The paper's position is that the time-expanded occupancy field lowers the cost of checking retained geometry, so that added layer detail can turn into better schedules within a search budget. The earlier depth comparisons (Tables 1-3, finals-practice comparison) ran with auxiliary compiled routines disabled. In that configuration the solver uses the dense Boolean-array scan and also replaces the contact-scored event-time placement with first-admissible-orientation bottom-left placement. The component experiments (E4-E8) ran with auxiliary compiled routines enabled. E9 measures the depth effect and its dependence on checking speed in one experiment, in which every arm runs the complete configuration and only the representation transform and the scan backend change.

## Fixed design

- Build: `YR_16/solver.py` md5 `f1f9ff791df9ddbbd2c8f4934d6b431e`, checker md5 `d38be094b28a1014ed5e6999d6a7f01a`, engine and checker SHA values in `e9_manifest.json`. No solver file is modified for E9.
- Harness: `fair_search_one.py`, `fair_check_one.py`, `transforms.py` copied byte-for-byte from the E5 package; runtime `fairness_local.py` from `bitpack_ablation_20260904` (SHA values in the manifest). Auxiliary compiled routines are enabled in every arm; the scan backend is switched only inside `feasible_positions()`.
- Execution settings: raster resolution R = 2, `_NEST = True`, `_KLVL = 1`, `_KMAX = 6`, entry point `solve_single`, portfolio disabled. All other settings are the module defaults of the frozen build.
- Main suite `e9_main_depth_x_scan_strict180`
  - Sample: the 40 deep-stack extension instances (20 with four layers, 20 with six), SHA-256 in the manifest.
  - Arms: `K2_packed`, `Full_packed`, `K2_sparse`, `Full_sparse`, `K2_boolean`, `Full_boolean`.
  - Seeds 1-20 for every instance and arm (4,800 runs).
  - One block = one (instance, seed); a block runs its six arms consecutively in the order given by row `(instance_index + seed - 1) mod 6` of the 6x6 Williams square in the manifest. Each arm occupies each position once per square and each ordered pair of adjacent arms occurs once per square.
- Auxiliary suite `e9_aux_deep9_packed_strict180`
  - Sample: the nine four-layer instances of the finals-practice collection (F05, F08, F15, F18, F23, F31, F35, F38, F39), SHA-256 in the finals manifest. This collection was used repeatedly during solver development; its results are supporting evidence only.
  - Arms: `K2_packed`, `Full_packed`; seeds 1-20 (360 runs); order alternates by `(instance_index + seed - 1) mod 2`.
- Budget: strict 180 s per run including preprocessing and checker completion (soft stop 170 s, hard kill 174 s, checker deadline 179.5 s). Any overrun or checker rejection is a failure row.
- Concurrency: six block workers on one machine, as in E5-E8.
- Gates: the targeted candidate-accuracy audit (`STORM_matched_cellwise_kernel_20260909/targeted_candidate_accuracy.json`, all three scans exact for K2 and Full) must be PASS. Each suite runs a smoke test first (main: X_d4_oH_r35_s1 and X_d6_oH_r35_s1, seed 1, all six arms; aux: F05, seed 1); the full suite may start only if every smoke row is checker-accepted.

## Failure and resume policy

Every planned run is recorded, including failures. No completed run is ever rerun. A block is written atomically only after all its arms finish; if the machine stops, unfinished blocks are run again from the start on resume, and the resume time is logged in the run metadata. Objective contrasts use (instance, seed) cells in which every arm entering that contrast succeeded. An instance enters a contrast only if at least 10 of its 20 seeds are valid for that contrast; excluded instances and failure counts are reported. Availability (successful runs over planned runs) is reported per arm with failures in the denominator.

## Estimands and inference

Lower objective values are better. Effects are oriented so that positive values favor the first-named arm. For each (instance, seed) cell a percentage effect is computed; the instance-level value is the median over valid seeds, and inference uses the instance-level values. If any denominator objective of a contrast is nonpositive, that contrast uses absolute differences for every cell.

Co-primary hypotheses (Holm adjustment over the two):

- P1, depth effect under the proposed configuration: `100 (Z[K2_packed] - Z[Full_packed]) / Z[K2_packed]`.
- P2, dependence of the depth effect on checking speed (E4 definition): `b_Full - b_K2`, where `b_rep = 100 (Z[rep_boolean] - Z[rep_packed]) / Z[rep_boolean]`.

For each, report the median of the 40 instance values, a stratified bootstrap 95% CI (100,000 resamples, seed in the manifest; strata are the eight depth x overhang x utilization design cells of five instances), and a two-sided exact Wilcoxon signed-rank test (zeros omitted). A hypothesis is supported when its Holm-adjusted p < 0.05 and the CI lies above zero, reversed when the adjusted p < 0.05 and the CI lies below zero, and otherwise not supported. P1 also reports Holm-adjusted instance-level outcomes from per-instance exact Wilcoxon tests over seeds.

Secondary (prespecified; reported with intervals and unadjusted tests, not used for support claims):

- S1: the P2 contrast with the compiled sparse-cell scan as reference.
- S2: the Full-K2 effect under the sparse-cell and Boolean scans.
- S3: packed-versus-reference objective reductions by representation.
- S4: per-arm iterations, scan throughput, time to first incumbent, peak memory, wall time, and Full/K2 ratios by backend.
- Four-layer and six-layer strata for P1, P2, S1, and S2.

Auxiliary suite: the median of the nine instance-level Full-K2 effects, a bootstrap 95% CI, two-sided exact sign and Wilcoxon tests, and Holm-adjusted instance-level outcomes. Supporting evidence only.

All analysis code (`analyze_e9.py`) is frozen with this protocol.

## Prespecified use in the manuscript

- The E9 main suite becomes the principal heuristic comparison. The earlier strict 180-s extension comparison (Table 2), the E4 interaction, and the finals-practice comparison are retained as reference-configuration results, labelled with their configuration (auxiliary compiled routines disabled for Table 2 and the finals-practice comparison).
- Abstract: the sentence on the 40 extension instances reports the P1 median and its Wilcoxon p if P1 is supported. If P1 is not supported, that sentence reports the P1 median with its 95% CI and no improvement claim.
- If P2 is supported, Section 6 states that faster checking increased the benefit of retained layers by the P2 median (CI, Holm p), with the S2 decomposition. If P2 is not supported, Section 6 states that the depth effect under the proposed configuration did not depend significantly on the scan backend, and the E4 interaction is reported only as an earlier smaller experiment.
- S1 determines the Table 7 entry on persistence against compiled sparse-cell checking.
- Results are reported whatever their direction, including reversed outcomes.
