# Flat-projection comparison manifest

Configuration E replaces every oriented block by one raster mask formed by the cellwise OR of all input-layer masks. The accelerated checker and all non-representation search settings remain those of configuration A. The protocol and addendum were frozen before the corresponding execution phases.

The `runs/4T/` and `runs/T/` subtrees contain 48 serial runs each. Every retained attempt includes assignments, the run record, solution, terminal record, candidate-pool trace, and validation. Machine-local request wrappers are excluded because they contain absolute paths; the path-independent matrices and input hashes are under `settings/flat_projection/`.

`verification/summary_4T.json` and `summary_T.json` are the final fresh-verification records. They supersede the earlier order-sensitive verification attempt and report 48/48 passes for each budget under the organizer checker, Flat, Full, and objective recomputation. Merge feasibility is reported but was not required by the pass rule.

`analysis/seed_effects.csv` and `instance_effects.csv` contain the seed-level and instance-level A-E and B-E comparisons. `analysis/summary.json` records the final verified summaries used in Table 6, Table C.5, and Figure 6.
