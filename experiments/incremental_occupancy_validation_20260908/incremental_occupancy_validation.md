# Incremental occupancy validation

Status: **PASS**

- Solver MD5: `f1f9ff791df9ddbbd2c8f4934d6b431e`
- Sample: 20 six-layer extension instances
- Deterministic add/remove cycles: 25 per instance
- Incremental mutations compared with full reconstruction: 1000
- Packed/cellwise candidate-list comparisons: 500
- Remove-before-query self-exclusion checks: 500
- Cache-window comparisons after mutation: 1000
- Returned candidate coordinates checked against bay boundaries: 2950

After every remove and add operation, the incremental occupancy arrays, movement-boundary
arrays, free-area vectors, objective accumulators, exit lists, and placements matched a fresh
reconstruction from the current schedule exactly.  Every packed candidate list matched the
cellwise reference in both membership and order.  After removing a block, its previous
coordinate was feasible again, confirming that relocation queries do not collide with the
block's former placement.  Cache-derived conflict masks matched full reconstruction after
each mutation.

The observed timing ratio is descriptive only: the median full-state reconstruction took
175.1 times the median single-slice incremental
mutation.  It is not used as a new paper-level performance estimand.
