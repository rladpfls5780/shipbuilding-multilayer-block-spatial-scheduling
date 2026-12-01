# Settings manifest

These files freeze the search configuration, execution protocol, environment, and approved protocol changes. They were copied from the final `ROLLBACK_REPAIR_20261122` snapshot; no benchmark instance or organizer code is included.

| File | Origin or generating event | Contents | Manuscript use |
|---|---|---|---|
| `g4b_settings.json` | G4B frozen base search configuration | ALNS operators, adaptive weights, annealing, candidate-pool policy, random-number policy, and deadline counters | archived base settings and Table C.1 source |
| `g7r1_effective_settings.json` | G7R1 effective campaign configuration | effective day horizon and campaign settings used by CORE240 and D48 | CORE240 and D48 execution provenance |
| `PROTOCOL_LOCK.md` | pre-outcome CIE experiment protocol | gate order, frozen definitions, comparison cells, seeds, stopping rules, and reporting rules | design of Tables 3, 5, 6, A.1, and C.1–C.7 |
| `ENVIRONMENT_LOCK.md` | G6/G8 environment audit | OS, processor, memory, Python and library versions, thread limits, and timing rules | execution-environment statement; Table 5 timing context |
| `PROTOCOL_AMENDMENT_20261112.md` and `.json` | approved protocol amendment | human-readable and machine-readable amendment record | provenance for affected runs |
| `TIMING_PROTOCOL_AMENDMENT_20261112.md` and `.json` | approved timing amendment | timing-protocol correction and its machine-readable record | Table 5 and Table C.3 timing provenance |
| `G8_PROTOCOL_MUTATION_INCIDENT_20261112.md` and `.json` | G8 incident review | detected mutation, affected scope, and corrective action | exclusion and rerun provenance |
| `ROLLBACK_REPAIR_AMENDMENT.md` | rollback-repair freeze | final recovery and evidence-adoption rules | CORE240 and D48 provenance |
| `HASHES.sha256` | package assembly | SHA-256 values for the environment lock and frozen settings | integrity check used by `scripts/verify_paper_artifacts.py` |

JSON fields retain their frozen names. Markdown files are protocol records rather than tabular data. `HASHES.sha256` uses the conventional two-column format: SHA-256 digest followed by repository-relative path.
