# D48 exploratory supplemental comparison

This supplement belongs to the repaired CORE240 campaign. Its three paired-seed
design was fixed after inspection of legacy CORE400 interim results and before
repaired results. Legacy run outcomes are not adopted. The repaired campaign's
A/B comparison remains its primary analysis. This report provides descriptive
A/D comparisons without p-values, confirmatory tests, or factorial interaction claims.

A is full representation with M2 checking. D is merge representation with the
internal whole-rebuild reference checker. D is an internal baseline, not a
standard prior-art method or an external algorithm comparison. B (merge/M2) and
C (full/reference) appear only as verified descriptive context in raw tables.

The complete 16-instance by three paired-seed design contributes all 48 A4T/D4T
pairs. Pairing uses (instance_id, initial_seed, search_seed); inputs, initial
solutions, settings, source/environment hashes, and nominal budgets must agree.
There are no outcome-based omissions. Lower objectives are better.

For every seed pair, g_AD = 200*(D-A)/(|D|+|A|). Absolute objective differences
at most 1e-6 are ties with gain zero (including zero/zero). Positive gain favors
A. Three seed gains are reduced to a median for each instance, then the 16
instance medians receive equal weight. Quartiles use linear interpolation.
Wins/ties/losses classify these instance medians, not 48 independent replicates.
Raw components and search counters use the same seed-median then equal-instance
summary; counters are descriptive measurements, not quality outcomes.

At 4T, the median total-objective gain is 3.2584215%
(Q1 1.5188821%, Q3 4.2551309%; IQR 2.7362488 percentage points).
A wins/ties/losses across instance medians: 16/0/0.

The time-quality plot uses verified 0.5T, T, 2T, and 4T checkpoints from the same
4T trajectories. Its shaded band is the between-instance IQR, not a confidence
interval; these are not new independently executed shorter-budget experiments.

D was run sequentially after CORE240, not concurrently or in a randomized
interleaving with A. Post-interim design choices and timing/order confounding remain:
machine load, thermal state, and other time-varying conditions can affect
wall-clock search progress even with frozen software, inputs, seeds, and budgets.
The observed difference cannot isolate representation, checker, or their
interaction as a causal effect. All tables and figures belong to this add-on.

## Artifacts

- `tables/paired_seed_effects.csv` and `.md`: every paired outcome and raw component.
- `tables/paired_instance_effects.csv` and `.md`: three-seed medians per instance.
- `tables/descriptive_effect_summary.csv` and `.md`: equal-instance effects and W/T/L.
- `tables/verified_4t_runs.csv` and `.md`: all 192 verified A/B/C/D 4T endpoints and counters.
- `tables/raw_instance_medians.csv` and `raw_descriptive_summary.csv` (also `.md`): raw summaries.
- `tables/time_quality_*.csv` and `.md`: checkpoint values at seed, instance, and summary levels.
- `figures/ad_instance_effects.png` and `ad_time_quality.png` (also `.svg`).
- `analysis/analysis_manifest.json`: hashes of inputs, analysis code, and generated outputs.
