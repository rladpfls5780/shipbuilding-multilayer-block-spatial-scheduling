"""Post-freeze adapter for analysis-only M2 mechanism diagnostics.

The frozen quality matrix contains one full-reconstruction checker cell (C).
That checker intentionally has no M2 mechanism snapshot, so its stored value is
``None``.  The frozen analysis script assumed every cell had an M2 snapshot.
This adapter preserves every quality result and reports the two M2-only
transaction diagnostics as not applicable for cell C.
"""

from __future__ import annotations

import statistics


POLICY = "m2-mechanism-metrics-not-applicable-to-full-reconstruction-v1"
M2_CELLS = frozenset({"A", "B"})
FULL_RECONSTRUCTION_CELL = "C"


def build_search_table(records: list[dict]) -> list[dict]:
    """Build the frozen search-volume table with explicit N/A semantics.

    Only M2 cells A and B may carry ``mechanism_snapshot``.  Cell C uses the
    full-reconstruction checker and must store ``None``.  Search diagnostics
    that are common to all checkers remain numeric for every row; M2-specific
    rollback and full-rebuild counters are reported as ``N/A`` for C.
    """

    rows = []
    for cell, budget in (("A", "T"), ("B", "T"), ("A", "4T"), ("B", "4T"), ("C", "4T")):
        subset = [
            item
            for item in records
            if item["request"]["cell"] == cell and item["request"]["budget_label"] == budget
        ]
        if not subset:
            raise RuntimeError(f"missing search-volume records for {cell}/{budget}")

        layer_generated = []
        layer_selected = []
        rollbacks = []
        rebuilds = []
        snapshot_runs = 0
        for item in subset:
            diagnostics = item["run"]["search_diagnostics"]
            layer_generated.append(int(diagnostics.get("candidate_streams", {}).get("layer_cross_band", 0)))
            layer_selected.append(int(diagnostics.get("selected_streams", {}).get("layer_cross_band", 0)))
            snapshot = item["run"].get("mechanism_snapshot")
            if cell in M2_CELLS:
                if not isinstance(snapshot, dict):
                    raise RuntimeError(f"M2 cell {cell}/{budget} is missing its mechanism snapshot")
                tx = snapshot.get("transaction_counters", {})
                if not isinstance(tx, dict):
                    raise RuntimeError(f"M2 cell {cell}/{budget} has invalid transaction counters")
                rollbacks.append(int(tx.get("rollback_count", 0)))
                rebuilds.append(int(tx.get("full_rebuild_count", 0)))
                snapshot_runs += 1
            elif cell == FULL_RECONSTRUCTION_CELL:
                if snapshot is not None:
                    raise RuntimeError("full-reconstruction cell C unexpectedly carries an M2 snapshot")
            else:  # Defensive even though the fixed row list above is exhaustive.
                raise RuntimeError(f"unknown checker cell: {cell}")

        rows.append(
            {
                "cell": cell,
                "budget": budget,
                "valid_runs": len(subset),
                "median_completed_iterations": statistics.median(
                    int(item["run"]["counters"]["completed_iterations"]) for item in subset
                ),
                "median_feasibility_checks": statistics.median(
                    int(item["run"]["counters"]["feasibility_checks"]) for item in subset
                ),
                "median_candidate_pools": statistics.median(
                    int(item["run"]["counters"]["candidate_pools"]) for item in subset
                ),
                "median_layer_candidates_generated": statistics.median(layer_generated),
                "median_layer_candidates_selected": statistics.median(layer_selected),
                "m2_mechanism_snapshot_runs": snapshot_runs,
                "median_rollbacks": statistics.median(rollbacks) if rollbacks else "N/A",
                "max_full_rebuilds": max(rebuilds) if rebuilds else "N/A",
            }
        )
    return rows
