# RA protocol: post hoc re-analyses of existing runs and saved states

Protocol version RA-1.0. Frozen on 2026-10-12, before any RA summary is computed. Exploratory and post hoc. No solver run is repeated or added.

## Status and timing

All inputs were produced before this protocol by experiments E2, E9, EA and EB and by the instance generator. The analyses were chosen after the results of those experiments were known, in response to the v31 completeness review:

- the gain on the official instances against every control;
- instance features associated with the gain;
- behavior by instance size;
- added placement opportunity measured independently of search;
- fixed-work speedups on states that have output;
- the conservatism of convex-hull replacement.

None of the summaries defined below had been computed when this protocol was frozen. The input files are fixed by the SHA-256 values in `ra_manifest.json`.

## Inputs (read only)

- **EB** (broad complete-configuration comparison; K2, Full, F2D, FS with the bit-packed scan; 104 instances, seeds 1–10, strict 180 s):
  - `STORM_EB_broad_complete_config_20261007/results/eb_broad_complete_strict180.jsonl` (4,160 runs)
  - the instance files in `instances/{OGC,calib,scale,esicup}`
- **E9 main** (K2 and Full × bit-packed, sparse-cell and Boolean-array scans; 40 extension instances, seeds 1–20): `STORM_E9_unified_depth_checking_20261001/results/e9_main_depth_x_scan_strict180.jsonl` (4,800 runs).
- **E9 companion** (K2 and Full, bit-packed; the nine four-layer auxiliary instances, seeds 1–20): `results/e9_aux_deep9_packed_strict180.jsonl` (360 runs).
- **EA** (post hoc placement count; final schedules of K2 and Full, bit-packed, seeds 1–5, 40 extension instances): `STORM_EA_full_only_mechanism_20261007/results/ea_main_k2_full_strict180_blocks/*.json` (200 blocks).
- **Engine and geometry:**
  - frozen engine `YR_16/solver.py` (md5 f1f9ff791df9ddbbd2c8f4934d6b431e) and `transforms.py`, loaded with the EA loader (`analyze_ea.load_tools`) and the E9 settings, exactly as in the E4 diagnostic (`_work/rev31_20261011/e4_crane_diag/diag_e4_crane.py`);
  - extension instances: `scratch/fairness_D_v43_smoke_runtime/instance_generator/benchmark/klevel_ext/X_*.json`;
  - auxiliary instances: `결선 연습문제/prob_*.json`.
- **Fixed work:**
  - `STORM_E2_E4_experiment_package_v1_20260904/results/e2_fixed_work.jsonl` (480 states; complete bit-packed and Boolean-array check paths);
  - `STORM_matched_cellwise_kernel_20260909/matched_kernel.jsonl` (480 states, 288 timed; bit-packed and compiled sparse-cell kernels).

## Common rules

- **Gap:**
  - The gap is 100 (Z_control − Z_Full) / Z_control for each (instance, seed). Positive values favor Full.
  - The instance value is the median over seeds. Summaries over instances are the median with [min, max].
- **Bootstrap:** percentile 95% intervals over instances, 10,000 resamples, NumPy `default_rng(20261012)`, unless stated otherwise.
- **Association:** Spearman rank correlation with average ranks, with a bootstrap interval. No p-values are reported and no multiplicity claims are made.
- **Reporting:**
  - Every quantity defined below is reported whatever its value.
  - No analysis is added after the results are seen. If one is added later, it is labeled as added after this protocol.
- **Pass/fail checks:** a failed check is reported with its count, and the affected units are left out of the summaries.

## RA1. Official and committee-generated instances

(a) **The 40 OGC instances (EB).** Recompute from the runs, for Full–K2, Full–F2D and Full–FS:

- the median instance gap;
- the counts of positive, zero and negative instance medians.

Check the results against Table S15.

(b) **The 16 committee-generated instances whose geometry K2 changes:**

- 7 OGC instances (EB, seeds 1–10);
- 9 auxiliary instances (E9 companion, seeds 1–20).

Report:

- each instance median of the Full–K2 gap;
- the counts of positive, zero and negative values;
- the median.

This summary is descriptive, because it pools two runs that use different seed counts.

(c) Report the features of RA2 for these 16 instances.

## RA2. Instance features and the size of the gain (association)

**Features.** They are computed per instance with the definitions of Table C.1 and Section S4.1, from the first orientation of each block, using Shapely:

- plan-view load = Σ_i area(union of the layers of i) · p_i / (Σ_bays W·H · max_i d_i);
- share of blocks with three or more layers;
- share of adjacent-layer pairs in which the upper layer extends more than 0.01 m² outside the lower;
- number of blocks;
- Lmax.

**Populations.**

- P1: EB, the 55 instances whose geometry K2 changes; Full–K2 gap.
- P2: EB, all 104 instances; Full–F2D gap.
- P3: E9 main, the 40 extension instances; Full–K2 gap with the bit-packed scan.

**Summaries.** For each population and feature, Spearman ρ with a bootstrap interval. In addition, for P1 and P2, the median gap within the tertiles of plan-view load.

**Reading.**

- Features covary with instance set and design, so the results are associations only.
- If ρ(plan-view load) in P1 has a bootstrap interval above zero, the manuscript may state as post hoc that the Full–K2 gain was larger on instances with higher plan-view load.
- Otherwise, the manuscript keeps the statement that no instance feature predicts the gain reliably.

## RA3. Instance size and computational behavior

**Data.** All 4,160 EB runs.

**Per-run quantities:**

- iterations;
- feasibility queries per second of search (feasibility_queries / search_wall_s);
- peak resident set size;
- time to first incumbent.

**Groups.** Instances are grouped by number of blocks.

**Summaries.** For each group and arm:

- the median of instance medians of each quantity;
- the median Full/K2 iteration ratio, formed per (instance, seed) and summarized per instance first;
- the median Full–K2 gap of the changed-geometry instances in the group.

The scale set (five sizes × four replicates) is also reported separately. All RA3 results are descriptive.

## RA4. Placement opportunity independent of search

**Units.** Each of the 200 K2 final schedules of EA (40 instances × seeds 1–5).

**Procedure.**

1. Rebuild the occupancy field twice, with every block placed as scheduled:
   - once with the K2 geometry (`transforms.apply_transform(prob, "k2")`);
   - once with the Full geometry (`"none"`).
2. For every placed block i, with the other placements fixed, define:
   - A_K2(i): the positions of the scheduled orientation of i in its bay that the engine accepts at the scheduled entry and exit days (`State.feasible_positions`, Boolean-array path, limit 0, as in E4), under the K2 geometry;
   - A_Full(i): the same set under the Full geometry.

**Checks.** For every block:

- A_K2(i) ⊆ A_Full(i), which follows from Proposition 1;
- the scheduled position lies in both sets.

**Per-schedule quantities:**

1. the share of blocks with A_Full(i) ⊋ A_K2(i);
2. the pooled share of Full-accepted positions that K2 does not accept, 1 − Σ|A_K2| / Σ|A_Full|;
3. the median of |A_Full| / |A_K2| over blocks with |A_K2| > 0;
4. the share of blocks with |A_K2| = 0 < |A_Full|.

**Summaries.** The instance value is the median over the five seeds. Report the median [min, max] over the 40 instances, overall and for the four-layer and six-layer strata.

**Reading.**

- This analysis is conditional on dense final K2 states, with all other placements fixed.
- It covers the extension set only, with five seeds.
- It measures added admissible positions, not schedule quality.

## RA5. Fixed-work subsets

(a) **Kernel** (`matched_kernel.jsonl`). The per-state ratio is the compiled sparse-cell time over the bit-packed time, as in Table 5. Pooled over the two representations, it gives one median per instance.

- Report the median over instances, with the stratified bootstrap of Table 5 (strata: the four overhang × utilization cells of the six-layer instances; 100,000 resamples).
- Do this for (i) the states with at least one feasible position and (ii) the timed states without one.

(b) **Complete path** (`e2_fixed_work.jsonl`). The per-state ratio is the Boolean-array time over the bit-packed time. Apply the same procedure to:

- (i) all 480 states, to check the result against Table 5;
- (ii) states with at least one candidate position in the bay, when this can be determined;
- (iii) states with at least one feasible position.

(c) **Cache hit rates.** Report whether any run record of E7–E9, EA or EB contains a cache-hit field. If none does, report that the rates were not recorded.

## RA6. Convex-hull replacement

**Sets.** Every instance of the extension set (40), the broad benchmark (104) and the auxiliary collection (40).

**Quantities:**

- for blocks with three or more layers: the share whose K2 terminal-band union (layers 2 to L) is a MultiPolygon or has holes, and is therefore replaced by its convex hull in `transforms.py`;
- for all blocks: the same share for the union of all layers, which F2D and FS use;
- for replaced unions: the median of (hull area − union area) / union area.

Report each quantity by set.

## Prespecified reading for the manuscript

- All RA results are post hoc and descriptive. They do not change the prespecified hypotheses, their tests, or the core claim.
- RA1(a): Section 6.3, Table 7 (boundary of RQ3), and Section S5.5. RA1(b): supplement.
- RA2: as stated under RA2. Section 6.1 or 6.3, plus a supplement table.
- RA3: one sentence in Section 6.2 and a supplement table.
- RA4: one sentence in Section 6.1 (RQ1) and a supplement table. Table S17 then reports how often the opportunity occurs in the final states of the extension set, with the conditions above.
- RA5: the note of Table 5.
- RA6: the limitation on convex-hull conservatism in Section 6.5, with numbers.
- Results are reported whatever their direction. If a result contradicts a sentence of the manuscript, that sentence is narrowed.
