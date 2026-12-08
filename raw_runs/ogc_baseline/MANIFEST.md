# OGC baseline comparison manifest

This subtree preserves the exploratory 4T comparison with the organizer-provided constructive baseline. It does not include the organizer's code, benchmark instances, or official checker.

The 48 run directories contain three technical repeats for each of the 16 selected instances. Request wrappers are excluded because they contain local paths. The retained run, solution, terminal, worker-log, and fresh verification records preserve successful and infeasible outcomes alike.

`analysis/by_instance.csv` and `analysis/technical_repeats.csv` are the direct sources for manuscript Table 8. Three instances produced no feasible baseline schedule in any repeat; those failures are retained as reliability outcomes and excluded from the 13-instance quality-effect summary. The comparison is descriptive, the baseline repeats are not paired with the three search seeds of configuration A, and no p-value is reported.
