# E5 Full-representation scan-backend experiment

## Status and timing

This protocol was frozen before any end-to-end `sparse_cell` outcome was generated. E5 was motivated after the E4 packed-versus-Boolean results were known. It is therefore a targeted robustness experiment, not an untouched external confirmation.

## Question

Does the packed word-parallel scan retain an end-to-end search advantage when compared with an optimized compiled cell-wise scan that uses the same occupancy state, candidate order, early-stop limit, solver build, and strict wall-clock budget?

## Fixed design

- Sample: the same 20 generated six-layer extension instances used in E2-E4.
- Representation: Full only.
- Arms: `Full_packed`, `Full_boolean`, and `Full_sparse`.
- Seeds: 1-12 for every instance and arm.
- Budget: strict 180 s per run, including preprocessing and checker completion.
- Concurrency: six block workers. Each `(instance, seed)` block runs all three arms consecutively.
- Order: the six permutations of the three arms are assigned cyclically by instance and seed. Across 12 seeds, each arm occupies each order position equally often.
- Checker: the fixed BEST checker used in E4.
- Failure policy: every planned run is retained. Missing, failed, infeasible, or late runs invalidate the primary complete-case analysis; no selective reruns are allowed.

The sparse-cell arm shares the packed incremental occupancy state with the other arms and changes only `feasible_positions`. It unpacks the requested occupancy window, caches that cell view by state version, and calls a compiled sparse kernel that visits occupied mask cells in row-major candidate order. This isolates the scan implementation within the current solver architecture; it is not a comparison with a separately engineered dense-state solver.

## Correctness gate

Before E5, the targeted candidate audit must report exact packed, dense-cell, and sparse-cell agreement for all 40 occupied test states and all five return caps (200 comparisons). The audit checks both feasible and blocked positions and exact returned order. E5 may not start if this gate is not `PASS`.

## Primary estimand and inference

For each `(instance, seed)`, compute the objective reduction of packed relative to sparse as

`100 * (Z_sparse - Z_packed) / Z_sparse`,

where lower objective values are better and `Z_sparse > 0`. Take the median over the 12 paired seeds within each instance. The primary estimate is the median of these 20 instance-level effects. Report a stratified 95% bootstrap confidence interval over instances and a two-sided exact Wilcoxon signed-rank test over the 20 instance-level effects. The prespecified support rule is a confidence-interval lower endpoint above zero and `p < 0.05`.

## Secondary outcomes

- packed-to-sparse feasibility-query throughput ratio;
- packed-to-sparse search-iteration ratio;
- time to first incumbent and peak RSS;
- packed-to-Boolean effects as a direct E4 replication under the 12-seed design.

All effect signs, confidence intervals, ties, and failure counts are reported. Secondary outcomes are descriptive unless explicitly identified otherwise.

## Next experiment

Only after E5 passes all gates will the same two-arm packed-versus-sparse comparison be run on all 40 OGC instances. That replication will be frozen separately before its outcomes are read.
