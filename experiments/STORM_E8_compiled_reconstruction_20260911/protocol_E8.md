# E8 persistent field versus compiled reconstruction

## Status and scope

This protocol was fixed on 2026-09-11 before any complete compiled-reconstruction outcome was generated. An integrity audit stopped and quarantined an incomplete run before its objectives were inspected. The estimand, sample, pairing, and support rule were unchanged; the execution gate was strengthened to bind the treatment source, require checker-feasible smoke rows, verify the smoke analysis seal, preallocate equal work arrays for every bay, and authenticate the execution environment on resume.

Both arms solve the same Full-representation surrogate and use the same compiled packed collision scan. Both maintain the solver's normal time-expanded state because other search scores consume it. They also build and update the same mirrored placement arrays, preallocate the same per-bay work arrays, and pay the same compilation and setup cost. The only treatment is the source of the occupancy window supplied to `feasible_positions`:

- `Full_field` reads the requested bay-time-layer window from the incrementally maintained field and its versioned cache.
- `Full_rebuild` reconstructs that window on every query with a Numba-compiled loop over mirrored current placements, using the same pre-shifted packed masks and no occupancy-result cache.

E8 estimates the value of persistent occupancy-window reuse against this compiled reconstruction within the tested solver. It is not a comparison with every possible interval index or reconstruction data structure.

## Question

Under a fixed wall-clock budget, does persistent occupancy-window reuse improve query supply, search progress, or schedule quality relative to semantically identical compiled reconstruction from current placements?

## Fixed design

- Sample: the 20 generated six-layer extension instances used in E2-E7.
- Representation: Full in both arms.
- Collision kernel: the same compiled packed scan in both arms.
- Arms: `Full_field` and `Full_rebuild`.
- Seeds: 1-12 for every instance and arm.
- Budget: strict 180 s per run, including preprocessing and checker completion.
- Concurrency: six paired-block workers.
- Order: the leading arm alternates by instance and seed, so each arm leads six times within every instance.
- Solver, checker, search parameters, geometry, candidate order, candidate cap, packed masks, mirrored placement updates, and compilation work are fixed.
- All planned rows are retained. Missing, failed, infeasible, late, duplicated, or selectively retried rows suppress the complete-grid inference.

## Correctness gate

The smoke run uses live ALNS states. Before every compiled-reconstruction scan, it compares the reconstructed window with the maintained window bit for bit. Both smoke arms must return checker-feasible schedules, and the sealed smoke gate must contain at least one comparison and zero mismatches before the full run can start.

This is a differential implementation check on visited search states. It is not an independent geometry oracle.

## Primary estimand

For each `(instance, seed)`, define the objective reduction from persistent-field reuse as

`100 * (Z_rebuild - Z_field) / Z_rebuild`,

where lower objective values are better. Take the median over 12 paired seeds within each instance and then the median over the 20 instance effects. Report a design-stratified 95% bootstrap interval over instances and a two-sided exact Wilcoxon signed-rank test over the 20 instance effects. The support rule requires both a confidence-interval lower endpoint above zero and `p < 0.05`.

## Secondary outcomes

- occupancy-window supply rate measured within the instrumented window-access calls;
- feasibility-query rates measured both within the instrumented scan calls and over search wall time;
- search-iteration ratio;
- occupancy-window time as a share of search wall time;
- time to first incumbent, number of improvements, and peak RSS;
- completion, failure stage, and checker feasibility.

Report all signs, intervals, ties, and failures. Attribute any difference only to persistent window reuse relative to the compiled reconstruction implemented here, not to the full framework or bit packing alone.
