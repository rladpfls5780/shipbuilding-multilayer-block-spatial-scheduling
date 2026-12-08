# Raw-run manifest

This directory preserves the execution evidence used to build the public manuscript tables. Machine-local request wrappers, the path-bearing CORE240 matrix, freeze manifest, and controller state, and other files containing absolute paths were deliberately omitted; the retained solutions, traces, terminal records, validations, summaries, and hashes are sufficient to verify the reported results. The path-free frozen execution matrix is in `seeds/g7_execution_matrix.csv`.

| Subtree | Generating run | Retained files and fields | Manuscript use |
|---|---|---|---|
| `CORE240/` | `ROLLBACK_REPAIR_20261122` CORE240 campaign | 240 run directories with `solution.json`, `terminal.json`, `trace.json`, and `validation.json`; protocol; analysis summaries; equivalence gate; independently verified 4T records | Tables 5–7, C.3–C.5; Figure 6 |
| `D48/` | `D48_ADDON_20261122` | 48 D-cell run directories with the same four run files, analysis outputs, paired-instance effects, descriptive summaries, verification records, amendment, and status | Tables C.5 and C.7 |
| `G5_exact/` | G5 exact two-block comparison | four frozen candidate sets; Full/Merge models, certificates, and exact results; freeze/result audits and summary CSV | Table A.1 |
| `G4_certification/` | G4 additional-placement certification | certification summary, witness records, and the FP 15 certificate | Figure 5; certified-placement count in Section 6.1 |
| `layer_benefit_diagnostics/` | `LAYER_BENEFIT_DIAGNOSTICS_20261127`, stage 1 | final schedule counts, saved-order replay, regression-test result, summary, and report | Table C.2 |
| `bay_width_sensitivity/` | `LAYER_BENEFIT_DIAGNOSTICS_20261127`, stage 4 | 192 adopted runs at 90% and 80% nominal width, adoption manifest, analysis outputs, and area summary; the 100% baseline is reused from CORE240, and the failed `area80 / prob_23 / i1109 / A` memory-exhaustion attempt is excluded in favor of its recovery run | Table C.6 |
| `flat_projection/` | frozen Flat-projection comparison | 96 E runs at T and 4T, final fresh verification records, seed/instance effects, and analysis summary | Table 6, Table C.5, and Figure 6 |
| `ogc_baseline/` | organizer-provided constructive baseline comparison | 48 technical repeats with all feasible and infeasible outcomes retained, fresh verification, and descriptive analysis | Table 8 |

Common run-file meanings:

| File | Principal fields |
|---|---|
| `solution.json` | scheduled operations returned by the search |
| `trace.json` | iteration/check counters, checkpoints, objective history, and provenance hashes |
| `validation.json` | independent feasibility and objective checks |
| `terminal.json` | run ID, start/finish timestamps, status, and provenance hashes |

The principal derived CSV schemas are documented in `tables/`. In particular, `verified_4t_runs.csv` records instance, initialization/search seeds, cell, representation, checker, time limit, objective and three objective components, iterations, feasibility checks, candidate pools, rollback counters, and wall time. `schedule_counts_final.csv` records the Merge recheck verdict, saved-order verdict, unique rejection-pair counts, raster-overlap and vertical-blocking counts, work-order cycles, and run ID.
