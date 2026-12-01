# Fixed-sequence manifest

The fixed-workload package contains 32 operation sequences: 16 instances × Full and Merge representations. The sequences were generated reference-only from one frozen initial seed and replayed by both checkers; each timing pair therefore executes the same logical work.

| Path | Generating run | Fields or columns | Manuscript use |
|---|---|---|---|
| `traces/speed--<split>--<instance>--<representation>.json` (32 files) | CORE400 fixed-sequence generation | trace ID, instance and representation, initial/search seeds and hashes, event count, predicate calls, serialized events, final-state hash, and payload hash | Table 5; Tables C.3 and C.4 |
| `trace_manifest.json` | fixed-sequence freeze | one row per trace: path, SHA-256, instance, representation, event and predicate counts, completed iterations, and stop status | integrity and completeness check |
| `speed_raw.csv` | 160 paired replays | instance, representation, repeat, predicate calls, Reference/M2 time and QPS, ratios, and validity | Table 5; Table C.3 |
| `speed_by_instance.csv` | aggregation of `speed_raw.csv` | instance, representation, pair counts, predicate calls, median time/QPS ratios, and median checker times | Table 5; Tables C.3 and C.4 |
| `speed_summary.json` | fixed-sequence verification | trace count, paired-repeat count, valid-pair count, source hashes, and PASS status | package-level quick check |

The source package reports 32 traces and 160 valid paired replays. Timing values are meaningful only under the locked environment; decision equality is machine independent.
