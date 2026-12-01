# G8 timing protocol amendment

Status: `LOCKED_PREIMPLEMENTATION`

Decision time: `2026-11-12T17:28:41.4809952+09:00`

Understood as: the two aborted G8 batches remain immutable timing evidence only; the deadline design is repaired without inspecting or reusing their objectives, then a new freeze and timing-only pilot must pass before all 320 G8 rows are rerun from row 1.

## Reason for the amendment

- The first archived batch detected a source-inventory mutation and is excluded from every analysis.
- The replacement batch exposed a separate timing-design defect and is also excluded from every analysis.
- In the timing-only audit, 17 of 18 completed M2 runs exceeded the old allowance, whereas 0 of 18 Reference runs did.
- The M2 overruns were 0.94–6.55 s. Reference returned within the old allowance in every audited run.
- The asymmetry comes from deadline-crossing rollback. M2 reconstructs its incremental state, while Reference restores a much lighter logical state.
- Row-wise exclusion would therefore create checker-dependent missingness and could make G9 non-estimable.
- No objective value, quality counter, or configuration ranking from either archived batch may be inspected, reported, pooled, or reused.

## Locked deadline rule

Let `T` be the nominal wall-clock limit assigned to the instance.

- The common termination guard is `g(T) = ceil(max(10.0, 0.02*T))` seconds.
- The production limits map to guards as follows: 120→10, 240→10, 360→10, 480→10, and 600→12 s.
- A run is invalid if `T <= g(T)`; every production limit satisfies this requirement.
- The timed interval starts before mask, catalog, checker, cache, or search-engine construction.
- The admission deadline is `A = start + T - g(T)`.
- The hard deadline is `D = start + T`.
- No new non-preemptive search operation may start at or after `A`.
- An operation started before `A` may finish during the guard interval.
- A candidate, counter, incumbent, operator-weight update, and completed-iteration index may change only when the complete iteration and its bookkeeping finish no later than `D`.
- A deadline-crossing or incomplete iteration is rolled back atomically.
- The engine must return a coherent state no later than `D`.
- Any `engine_return_ns > D` is `TIMING_PROTOCOL_FAILURE`. It is not an excluded row and it stops the controller.
- The old method-specific post-hoc allowance is abolished. It cannot determine eligibility.

## Independent process watchdog

- The controller starts an independent watchdog when it spawns the worker.
- Its cap is `T + 60 s`.
- The extra 60 s is not search time. It covers process startup, preflight, result writing, official validation, and postflight.
- A watchdog expiry terminates the worker process tree, records `TIMING_PROTOCOL_FAILURE`, and stops the controller.
- A timing-protocol failure is not an external-interruption retry case.

## Required timing evidence

Each run record must make the following auditable:

- nominal limit `T`
- termination guard `g(T)`
- admission budget `T-g(T)`
- timed start, admission deadline, hard deadline, and engine return in monotonic nanoseconds
- search wall time, deadline-drain time, and hard-deadline overrun
- independent process cap, process elapsed time, and watchdog status
- last timed operation start and finish when available
- rollback finish when rollback occurs
- termination reason and timeout flag

Missing event timestamps must be represented as unavailable, never fabricated.

## Eligibility and stopping rule

A G8 row is eligible only if all of the following hold:

- the process exits normally without watchdog intervention;
- the engine returns no later than `D`;
- the incumbent and counters obey the locked deadline rule;
- the official checker passes;
- objective recomputation, file hashes, and postflight pass.

Any guard, hard-deadline, or watchdog failure stops the batch as a protocol failure. It must not be converted into a smaller analysis sample.

## Pre-run validation

### Deterministic tests

- Exercise all four configurations at 120 s and 600 s with a fake monotonic clock.
- Inject operation finishes at `A-1 ns`, `A`, between `A` and `D`, `D`, and `D+1 ns`.
- Check admission, candidate and feasibility counters, incumbent, operator weights, completed-iteration index, and rollback.
- Inject a hung worker with a reduced test cap and verify process-tree termination and fatal classification.
- Verify the five production guard values exactly.

### Timing-only shakedown

- Use one input-hash-selected instance from each limit stratum: 120, 240, 360, 480, and 600 s.
- Use seeds 1109 and 1113 and all four configurations, for 40 runs in the frozen Williams order.
- Reuse the common initial solution and all unchanged G8 settings.
- Do not inspect objectives, quality counters, or configuration rankings.
- PASS requires 40/40 eligible, zero hard-deadline overruns, and zero watchdogs.
- Any failure archives the complete pilot as timing-only evidence. No pilot row may be reused selectively.
- Pilot rows are never pooled with the main G8 experiment.

## New freeze and restart

- Preserve G7R1 and both archived G8 batches without modification.
- Create a new additive freeze identity, `G7R2`.
- Bind the timing amendment, changed source and schema, tests, pilot manifest, environment, unchanged 320-row matrix, and reused initial-solution hashes into G7R2.
- Revalidate all reused initial solutions with the official checker and all four adapters.
- Revise and re-freeze G9 preanalysis only for the new timing fields and eligibility rule. Effect definitions and statistical tests remain unchanged.
- After the shakedown and G7R2 verification pass, restart all 320 G8 runs from row 1 without `--resume`.

## Preserved results and claim boundary

- G6 remains unchanged: 320,000 decision comparisons had zero mismatches.
- G6 also remains a negative speed result: the median M2/Reference QPS ratio was 0.6681, and 15 of 16 instance ratios were below 1.
- The timing repair does not make M2 faster and must not be described as speed evidence.
- Any claim that M2 reduces checking cost or increases search opportunity requires new G8 evidence. If that evidence is absent, the claim is removed.

