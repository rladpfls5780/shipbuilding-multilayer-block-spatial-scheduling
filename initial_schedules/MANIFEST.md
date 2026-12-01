# Initial-schedule manifest

This directory contains 48 frozen feasible initial schedules: 16 selected instances × initialization seeds 1109, 1110, and 1111. They were produced and audited in G7R1 and then reused unchanged across paired comparison cells.

Each directory follows `<split>--<instance>-s<initial_seed>-initial/` and contains:

| File | Fields or contents | Used by |
|---|---|---|
| `assignments.json` | assignments, block order, failure fields, horizon, initializer label, instance ID/hash, seed, and status | ALNS initialization; fixed-sequence replay |
| `solution.json` | organizer-format operation list | independent feasibility audit of the frozen initial solution |
| `validation.json` | official-checker verdict at freeze time and Full/Merge reference-context hashes | G7 acceptance gate |
| `record.json` | manifest row, file digests, pre-run manifest digest, and status | provenance and integrity checking |

There are 192 schedule artifacts, plus this manifest. Benchmark contents and the organizer’s checker are not included; the stored instance hashes bind each schedule to a separately obtained input. These schedules underpin Tables 5, 6, C.3–C.5, and C.7.
