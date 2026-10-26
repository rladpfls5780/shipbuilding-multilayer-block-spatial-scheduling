# EB protocol: broad complete-configuration comparison of K2, Full, F2D, and FS

Protocol version EB-1.0. Frozen on 2026-10-07, before any EB run.

## Status and timing

EB is a prespecified follow-up. It was designed after earlier results on the same instances were known: the broad comparison (Table 2; reference configuration, nominal 60 s), the extension-set comparisons, and E9. It is therefore not an independent confirmation. It answers two questions those results leave open:

- Does the Full–K2 effect appear beyond the deep-stack extension set when the complete configuration is used?
- How does Full compare with the flat (F2D) and full-stack (FS) controls under that configuration?

EB does not test whether faster checking changed the Table 2 results. Table 2 used the reference configuration with a nominal 60-s budget; EB uses the complete configuration with a strict 180-s limit. EB measures the complete configuration on the broad benchmark.

## Fixed design

- Build and settings: identical to E9 (`e9_manifest.json`). Solver `YR_16/solver.py` md5 `f1f9ff791df9ddbbd2c8f4934d6b431e`, benchmark checker md5 `d38be094b28a1014ed5e6999d6a7f01a`, raster resolution R = 2, `_NEST = True`, `_KLVL = 1`, `_KMAX = 6`, auxiliary compiled routines enabled, bit-packed scan, entry point `solve_single`. No solver file is modified.
- Harness: the E9 search and checker wrappers and `transforms.py`, unchanged (SHA-256 in `eb_manifest.json`); runtime `fairness_local.py` as in E9. `eb_common.run_arm_keep` copies `fairness_local.run_arm` (strict-deadline branch) with one addition: the final schedule is kept before the temporary files are removed.
- Sample: the 104 instances of the broad comparison: 40 OGC 2026 training instances, 20 calib, 20 scale, and 24 esicup instances (SHA-256 in `eb_manifest.json`).
  - Changed geometry (55 instances): at least one block has three or more layers, so K2 and Full differ.
  - Identical geometry (49 instances): every block has at most two layers, so K2 and Full coincide.
- Arms: all four use the same build and settings; only the representation transform differs. A union that is not a simple polygon is replaced by its convex hull, as in Table 2.
  - `K2_packed` (transform k2)
  - `Full_packed` (no transform)
  - `F2D_packed` (k1: one footprint, the union of the layers)
  - `FS_packed` (fullstack: every layer replaced by that union)
- F2D and FS admit the same placements, because both forbid any overlap of the union footprints. They differ only in how many levels are stored and checked. This is a property of the definitions, not a finding.
- Seeds 1–10 for every instance and arm (4,160 runs).
- Order: one block = one (instance, seed). Its four arms run consecutively in the order given by row `(instance_index + seed - 1) mod 4` of the 4×4 Williams square in the manifest. Each arm takes each position once per square, and each ordered pair of adjacent arms occurs once.
- Budget: strict 180 s per run, including preprocessing and checker completion (soft stop 170 s, hard kill 174 s, checker deadline 179.5 s). Any overrun or checker rejection is a failure row.
- Concurrency: six block workers on one machine, as in E5–E9 and EA. EB does not run at the same time as EA.
- Gates:
  - The targeted candidate-accuracy audit used by E9 must be PASS.
  - The 104 instance files are copied from the benchmark zip files and the OGC training folder and checked against their SHA-256 before any run.
  - A smoke test runs first: S_n500_s1 (the largest instance, 500 blocks), prob_40, and E_dagli_oH_s1, seed 1, all four arms.
  - The full suite may start only if all 12 smoke runs are accepted with their schedules kept.
  - The smoke gate records the SHA-256 of the EB files; the full suite refuses to start if any of them changes afterwards.

## Failure and resume policy

- Recording: every planned run is recorded, including failures, and no completed run is ever rerun.
- Resume: a block is written atomically after its four arms finish. If the machine stops, unfinished blocks are run again from the start on resume, and the resume time is logged.
- Availability: accepted runs over planned runs, reported per arm and per instance set.
- Cells and exclusions: a contrast uses the (instance, seed) cells in which both of its arms were accepted. An instance enters a contrast only if at least 5 of its 10 seeds give a defined value. Excluded instances and undefined cells are reported.

## Estimands and inference

Cell value: 100 (Z[reference] − Z[Full]) / Z[reference], so positive values favor Full. It is 0 when both objectives are 0, and undefined (left out and counted) when only the reference objective is 0. The instance value is the median over valid seeds.

For each contrast, report:

- the median of the instance values;
- a stratified bootstrap 95% CI (100,000 resamples, seed in the manifest; strata are the instance sets);
- a two-sided exact Wilcoxon signed-rank test (zeros omitted);
- an exact sign test and wins/ties/losses.

The contrasts:

- **Primary P1:** Full vs K2 on the 55 changed-geometry instances.
  - Supported when p < 0.05 and the CI lies above zero; reversed when p < 0.05 and the CI lies below zero; otherwise not supported.
  - Also reported: per-instance outcomes from exact Wilcoxon tests over seeds, Holm-adjusted over the 55 instances.
- **Secondary S1 and S2:** Full vs F2D and Full vs FS on all 104 instances, with Holm adjustment over the two. They are read with the same rule but are not used to support the paper's core claim.
- **Negative control N1:** Full vs K2 on the 49 identical-geometry instances. The inputs are identical, so any difference reflects run-to-run timing, and the median is expected near zero. A significant N1 is reported as a caution about timing noise in P1.
- **Supporting (descriptive, unadjusted):**
  - Full vs K2 on all 104 instances.
  - Every contrast by instance set (OGC, calib, scale, esicup), and S1 and S2 by geometry group.
  - F2D vs FS.
  - Availability, iterations, scan throughput, time to first incumbent, peak memory, and wall time per arm.

All analysis code (`analyze_eb.py`) is frozen with this protocol.

## Prespecified use in the manuscript

- **Table S4:** a new row "Broad complete-configuration comparison | arms, seeds 1–10, Williams design, 180-s limit, primary contrast on the 55 changed-geometry instances, negative control, secondary contrasts with Holm adjustment, failure rules, and analysis code | Yes | Prespecified broad complete-configuration follow-up".
- **Table 2:** stays as the reference-configuration result. EB is reported next to it as a separate complete-configuration result. The difference between the two is not attributed to faster checking.
- **Wording by the P1 outcome**, in Sections 6.1 and 6.4, Table 7, the conclusion, and the abstract sentence on the broad benchmark:
  - Supported: under the complete configuration, Full also improved on K2 on the broad benchmark's changed-geometry instances (median, CI, p), so the effect is not confined to the deep-stack extension set.
  - Not supported: Full and K2 did not differ significantly on these instances under the complete configuration, and the improvement remains established only on the deep-stack extension set.
  - Reversed: K2 was better on these instances under the complete configuration.
- **S1 and S2:** reported whatever their direction. If F2D or FS is better than Full, the manuscript states that the simpler representation was better on this benchmark under the complete configuration. This is consistent with comparing representations for the intended instances and checking implementation; no selection rule is derived.
- **N1:** reported in the supplement.
- Results are reported whatever their direction.

## Files

`eb_manifest.json`, `eb_common.py`, `run_eb.py`, `analyze_eb.py`, `run_eb_all.bat`, `start_eb_background.bat`, and the Korean run guide `README_EB.md`. `run_eb.py prepare` creates the `instances/` folder from the benchmark zip files in `OGC 2026/instance_generator` and the OGC training folder of the runtime.
