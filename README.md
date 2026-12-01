# Shipbuilding multi-layer block spatial scheduling

This repository is the version 2.0.0 reproducibility package for **“A layer-resolved time-expanded occupancy framework for spatial scheduling of multi-layer shipbuilding blocks”** by Yerin Kim, Gibeom Park, Jaeyoung Jung, and Hyerim Bae, submitted to *Computers & Industrial Engineering*. It contains the all-layer and upper-layer-merging representations, the accelerated and full-state-reconstruction checkers, the common adaptive large neighborhood search (ALNS), an independent raster validator, frozen settings and seeds, initial schedules, fixed operation sequences, raw outputs, and the scripts and source data used for the reported tables and figures.

## Manuscript-to-repository map

All numbers below are read from the archived result files. Run `python scripts/verify_paper_artifacts.py` to recalculate the mapped summaries and compare them with `tables/`.

| Manuscript item | Public source data | Generator or verification script | Reported result |
|---|---|---|---|
| Table 3 | `tables/table3_selected_instances.csv` | `scripts/build_paper_tables.py` | 16 selected instances with confirmed layer-shape differences |
| Table 5 | `tables/table5_equivalence_and_cost_summary.csv` | `scripts/build_paper_tables.py`; `scripts/verify_core400_main.py` | 0 decision mismatches; fixed-work speed ratios: Full 23.3 [19.2, 27.4] and Merge 12.9 [10.8, 14.9]; median completed iterations: C 8.5, A 569 |
| Table 6 | `tables/table6_quality_contrasts.csv` | `scripts/analyze_core400.py`; `scripts/build_paper_tables.py` | A–B median 0.0059154% [−0.323475, 0.255409], wins/ties/losses 8/2/6, exact sign-test p = 0.790527; A–C median 3.260771%, 16/0/0 |
| Table A.1 | `tables/tableA1_exact_two_block_comparisons.csv` | `scripts/verify_g5_results.py`; `scripts/build_paper_tables.py` | four two-block cases solved to optimality under both representations; objective differences were 0 in all four |
| Table C.1 | `tables/tableC1_search_settings.json` | `scripts/build_paper_tables.py` | exact copy of the frozen search settings in `settings/g4b_settings.json` |
| Table C.2 | `tables/tableC2_recheck_under_merging.csv` | `scripts/analyze_g9.py`; `scripts/build_paper_tables.py` | 43 of 48 all-layer final schedules were rejected under upper-layer merging; the same 43 were rejected when their saved operation order was replayed |
| Table C.3 | `tables/tableC3_checking_cost_by_instance.csv` | `scripts/build_paper_tables.py` | per-instance fixed-sequence checking times and speed ratios underlying the Table 5 medians |
| Table C.4 | `tables/tableC4_full_vs_merge_endtoend.csv` | `scripts/build_paper_tables.py` | Full/Merge checking-cost ratio 1.83 under full-state reconstruction and 1.07 under accelerated checking; median added time 200.5 s and 1.2 s, respectively |
| Table C.5 | `tables/tableC5_objectives_by_instance.csv` | `scripts/build_paper_tables.py` | 192 independently verified 4T records: 48 runs for each of A, B, C, and D |
| Table C.6 | `tables/tableC6_bay_width_sensitivity.csv` | `scripts/analyze_stage4_recovery.py`; `scripts/build_paper_tables.py` | A–B medians at 100%, 90%, and 80% width: −0.086694%, −0.051109%, and −0.064468% |
| Table C.7 | `tables/tableC7_exploratory_D_contrasts.csv` | `scripts/analyze_d80_addon.py`; `scripts/build_paper_tables.py` | exploratory A–D median 3.258421%, wins/ties/losses 16/0/0 |
| Figure 6 | `tables/fig6_certified_case_FP15.json` | `scripts/build_paper_tables.py` | certified FP 15 case: Full accepted; Merge rejected, with 35 overlapping merged-layer cells |
| Figure 7 | `tables/fig7_AB_AC_instance_effects.csv` | `scripts/analyze_core400.py`; `scripts/build_paper_tables.py` | 16 instance-level A–B and A–C effects summarized in Table 6 |

## Quick check

Create a clean Python 3.12.3 environment, install the pinned packages, and run the artifact check. It reads the archived outputs, rebuilds the manuscript summaries, and prints `MATCH` only when every mapped value agrees.

```powershell
python -m pip install -r requirements.txt
python scripts/verify_paper_artifacts.py
```

The check uses stored outputs and normally completes in about one minute; it does not require the third-party benchmark files.

## Reproduction procedures

The examples below assume that an OGC 2026 instance has been obtained separately from the organizer. Paths in angle brackets are supplied by the user and are never stored in this repository.

### Replay one fixed operation sequence

This command replays the same Merge sequence with both the full-state-reconstruction and accelerated checkers. The 32 archived sequences cover 16 instances and two representations.

```powershell
python scripts/replay_fixed_sequence.py --instance <OGC_INSTANCE_JSON> --trace sequences/traces/speed--train--prob_24--merge.json --initial initial_schedules/train--prob_24-s1109-initial/assignments.json --method both
```

Both methods must report `PASS` with the same observation and final-state hashes; timing varies by machine and is not compared across environments.

### Independently verify one stored schedule

```powershell
python scripts/verify_schedule.py --instance <OGC_INSTANCE_JSON> --official-checker <OGC_OFFICIAL_CHECKER_PY> --solution raw_runs/CORE240/main/main--train--prob_24--i1109--s52001--A--4T/attempt-001/solution.json --representation full
```

The validator loads the separately obtained organizer checker, rebuilds the internal Boolean raster state from the stored solution, and requires both feasibility verdicts and the recomputed objective to agree.

### Re-run the complete CORE240 campaign

```powershell
python scripts/run_core240.py --instances <OGC_INSTANCE_DIR> --official-checker <OGC_OFFICIAL_CHECKER_PY>
```

The frozen matrix contains 240 single-worker runs. The instance-specific base budget T is 120, 240, 360, 480, or 600 s, and 4T is 480, 960, 1,440, 1,920, or 2,400 s. The archived terminal timestamps sum to 244,921.659 s (68.034 h) of elapsed run time; initialization, file checks, and post-run verification add machine-dependent overhead. The campaign writes to a new output directory and does not overwrite the archived evidence.

## Execution environment

The archived experiments used Windows 11 build 22631, an Intel Core i7-14700 CPU, and 64 GB of memory. Python was 3.12.3 with NumPy 2.3.1, Shapely 2.1.2, SciPy 1.17.1, and NetworkX 3.6.1. Each run used one worker, and native numerical thread pools were restricted to one thread. The exact search configuration, protocol amendments, and provenance hashes are in `settings/`.

Code is licensed under the MIT License in `LICENSE`. Repository-generated data and records are licensed under CC BY 4.0 as described in `LICENSE-DATA.md`.

## Third-party benchmark material

The OGC 2026 benchmark instances and official checker are distributed by the organizer at <https://www.optichallenge.com/>. They are not included in this repository and remain subject to the organizer’s terms. This package records identifiers and hashes only to let users verify separately obtained copies.

## Version note

Tags `v1.0.0`–`v1.0.2` package earlier manuscript versions and do not correspond to the current paper. Version 2.0.0 is the reproducibility package mapped above.
