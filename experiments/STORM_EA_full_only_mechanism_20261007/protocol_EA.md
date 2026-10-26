# EA protocol: placements that only the retained-layer representation admits

Protocol version EA-1.0. Frozen on 2026-10-07, before any EA run. Exploratory and post hoc.

## Status and timing

EA was designed after all E9 outcomes were known, in response to a review comment: the evidence for the mechanism behind the Full–K2 gain is indirect (faster checking, more search iterations, a larger gain), and no study has counted the placements that only Full admits or traced their contribution to tardiness. EA tests no hypothesis. It measures, in final schedules, whether Full uses placements that the K2 geometry rejects and whether those placements are linked to lower tardiness. E9 did not store final schedules, so EA reruns the E9 complete configuration and keeps them.

## Question

On the 40 deep-stack extension instances, do the final Full schedules contain placements that K2 rejects (Full-only placements)? How many, of which kind, and is the Full–K2 gap linked to them?

## Fixed design

- Build and settings: identical to E9 (`e9_manifest.json`). Solver `YR_16/solver.py` md5 `f1f9ff791df9ddbbd2c8f4934d6b431e`, benchmark checker md5 `d38be094b28a1014ed5e6999d6a7f01a`, raster resolution R = 2, `_NEST = True`, `_KLVL = 1`, `_KMAX = 6`, auxiliary compiled routines enabled, bit-packed scan, entry point `solve_single`. No solver file is modified.
- Harness: the E9 search and checker wrappers and `transforms.py`, unchanged (SHA-256 values in `ea_manifest.json`); runtime `fairness_local.py` as in E9. `run_ea.py` copies `fairness_local.run_arm` (strict-deadline branch) with one addition: the sidecar, which holds the final schedule that the checker evaluated, is kept before the temporary files are removed. Deadlines, failure rows, and row fields are unchanged.
- Sample: the 40 extension instances (20 four-layer, 20 six-layer), SHA-256 in the E9 manifest.
- Arms: `K2_packed` and `Full_packed` (the E9 arms of the same names).
- Seeds 1–5 (400 runs). One block = one (instance, seed); its two arms run consecutively, in the order given by row `(instance_index + seed - 1) mod 2` of the manifest.
- Budget: strict 180 s per run, including preprocessing and checker completion (soft stop 170 s, hard kill 174 s, checker deadline 179.5 s). Any overrun or checker rejection is a failure row.
- Concurrency: six block workers on one machine, as in E5–E9. EA does not run at the same time as any other experiment on that machine.
- Gates: the targeted candidate-accuracy audit used by E9 must be PASS. A smoke test runs first (X_d4_oH_r35_s1 and X_d6_oH_r35_s1, seed 1, both arms). The full suite may start only if all four smoke runs are accepted with their schedules kept and the analysis self-check (below) passes on them. The smoke gate records the SHA-256 of the EA files; the full suite refuses to start if any of them changes afterwards.

## Measurements

For every (instance, seed) block in which both runs were accepted:

1. **K2 re-evaluation of the Full schedule.** The K2 geometry is the E9 transform (base layer kept, upper layers merged into one band; a union that is not a simple polygon is replaced by its convex hull). The Full schedule is evaluated on the K2-transformed instance with the benchmark checker's own primitives (`check_entry`, `check_exit`, `check_collisions`, `Bay.contains_block`), following stages 2–5 of `check_feasibility`. Unlike `check_feasibility`, which stops at the first failing stage, every violation is recorded, and the stage-5 replay keeps an obstructed block so that one violation does not hide or cause others. A conflict pair is two blocks that violate the K2 geometry together.
2. **Full-only placements.** The placements that must be undone for K2 to accept the schedule: the block with the most remaining conflict partners is removed first, ties going to the later entry day and then the larger block id, until no pair remains. Blocks involved: all blocks in at least one pair. Shares are reported relative to all blocks and to deep blocks (three or more layers; K2 and Full coincide for blocks with one or two layers).
3. **Kind of conflict.** Same K2 level (the merged upper parts overlap) or crane path (one block's base layer against the other's merged upper layer).
4. **Block-level tardiness.** For every block, its tardiness in the K2 schedule minus its tardiness in the Full schedule of the same instance and seed. Summary: mean over involved deep blocks minus mean over the other deep blocks (days per block).
5. **Within-schedule counterfactual.** The Full-only placements are removed and the same blocks are reinserted one at a time (ascending due date, release day, block id) by the solver's best-insertion routine (`State.insert_best`) of the frozen build with the E9 settings, all other placements fixed. This is done once under the K2 geometry (repair) and once under the Full geometry (control). Objectives come from the benchmark checker. Attributable increase = 100 (repair − control) / Full objective; the same difference is also reported in total tardiness days.
6. **Full–K2 gap of the rerun.** 100 (Z[K2] − Z[Full]) / Z[K2] per block.

## Validation

Run for every block; a block that fails any check is reported with the reason and left out of the summaries.

- Negative control: the K2 schedule has no violation on the K2 geometry.
- Positive control: the accepted Full schedule has no violation on the Full geometry.
- On the K2 geometry, `check_feasibility`'s verdict for the Full schedule agrees with the evaluator, and every block pair it names is among the evaluator's pairs.
- After the Full-only placements are removed, the remaining placements have no K2 violation.
- The benchmark checker accepts the repaired schedule on the K2 geometry and on the original instance, and the control schedule on the original instance.

The smoke self-check applies these checks to the four smoke runs.

## Summaries

Instance values are medians over valid seeds; an instance needs at least three of its five seeds. Across instances: the median, a stratified bootstrap 95% CI (100,000 resamples, seed in the manifest; strata are the eight depth × overhang × utilization design cells), and counts of positive, zero, and negative values; also for the four-layer and six-layer instances separately, without a formal contrast. No p-values are computed.

Descriptive association: the Spearman correlation between an instance's share of Full-only placements and its E9 Full–K2 gap (E9 analysis file), with a bootstrap interval. Reproduction: the rerun's Full–K2 gap against the E9 gap on the same instances.

## Prespecified reading for the manuscript

- Observed: the instance median of Full-only placements per Full schedule is at least 1 in at least 21 of the 40 instances.
- Linked: the median attributable increase is positive and its 95% CI lies above zero.
- Branch 1 (observed and linked): the manuscript reports, as an exploratory post hoc measurement, that final Full schedules use placements K2 rejects and that forbidding them raises the objective beyond the reinsertion control. The mechanism sentence in Section 6.4 and the Table 7 entry then cite this measurement instead of calling the evidence indirect.
- Branch 2 (otherwise): the manuscript narrows the conclusion to the interaction between representation and checking implementation, and states that the direct measurement did not support the geometric-opportunity explanation (or found such placements rare).
- In both branches, the block-level comparison, the kinds of conflict, the depth strata, and every failure and validation problem are reported. Results are reported whatever their direction.

## What EA does not measure

- In-search counts or acceptance rates of Full-only candidates; measuring them would need instrumentation that changes run timing.
- A causal effect of individual placements. The counterfactual is local (other placements fixed, greedy reinsertion), and the block-level comparison is between two independent searches.
- Other instance sets, budgets, or configurations.

## Failure and resume policy

As in E9: every planned run is recorded, including failures, and no completed run is ever rerun. A block is written atomically after both arms finish; if the machine stops, unfinished blocks are run again from the start on resume, and the resume time is logged in the run metadata. Availability (accepted runs over planned runs) is reported per arm.

## Files

`ea_manifest.json`, `ea_common.py`, `run_ea.py`, `analyze_ea.py`, `run_ea_all.bat`, `start_ea_background.bat`, and the Korean run guide `README_EA.md`. All analysis code is frozen with this protocol; any later change is reported with its reason.
