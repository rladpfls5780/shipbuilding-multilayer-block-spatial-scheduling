# Seed manifest

The seed files separate initialization randomness, search randomness, and the frozen G7 execution matrix. They are the seed records used to select the initial schedules and to build the CORE240/D48 run requests.

| File | Generating run | Fields | Manuscript use |
|---|---|---|---|
| `initial_schedule_seeds.csv` | G7R1 initial-schedule freeze | `instance_id`, `initial_seed` | links the 48 directories in `initial_schedules/` to CORE240 and D48 |
| `search_seeds.csv` | G7 execution freeze | `instance_id`, `initial_seed`, `search_seed` | paired-seed comparisons in Tables 6, C.5, and C.7 |
| `g7_execution_matrix.csv` | G7 frozen execution matrix | schema/protocol versions, run ordering, run and instance identifiers, dataset, input hash, size and time limit, seed, treatment/configuration, representation, checker, initial-solution identifier/hash, and design/run status | execution design for Tables 5, 6, C.5, and C.7 |

The seed registries contain identifiers and hashes only. They do not embed instance contents or machine-local paths.
