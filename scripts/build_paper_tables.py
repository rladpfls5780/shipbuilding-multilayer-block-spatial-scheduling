#!/usr/bin/env python3
"""Build the manuscript-numbered data tables from the archived final results.

The script is intentionally read-only outside ``tables/``.  It does not use
the unavailable OGC benchmark instances or the organizer's checker.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
from collections import defaultdict
from pathlib import Path
from statistics import median

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
TABLES = ROOT / "tables"


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write_csv(path: Path, rows: list[dict[str, object]], fieldnames=None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if fieldnames is None:
        if not rows:
            raise RuntimeError(f"cannot infer columns for empty table: {path}")
        fieldnames = list(rows[0])
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def q(values: list[float], p: float) -> float:
    return float(np.quantile(np.asarray(values, dtype=float), p))


def symmetric_gain(proposed: float, baseline: float) -> float:
    denominator = proposed + baseline
    return 0.0 if denominator == 0 else 200.0 * (baseline - proposed) / denominator


def copy_table(source: Path, destination: str) -> None:
    if not source.exists():
        raise FileNotFoundError(source)
    shutil.copyfile(source, TABLES / destination)


def build_table5() -> None:
    gate = read_json(ROOT / "raw_runs/CORE240/gates/core400_equivalence.json")
    if gate.get("status") != "PASS":
        raise RuntimeError("equivalence gate is not PASS")

    speed = read_csv(ROOT / "sequences/speed_by_instance.csv")
    speed_by_rep = defaultdict(list)
    for row in speed:
        speed_by_rep[row["representation"]].append(float(row["median_total_speed_ratio"]))

    paired = read_csv(ROOT / "raw_runs/CORE240/verified_4t_runs.csv")
    by_instance_cell = defaultdict(list)
    checks_by_instance_cell = defaultdict(list)
    for row in paired:
        key = (row["instance_id"], row["cell"])
        by_instance_cell[key].append(float(row["completed_iterations"]))
        checks_by_instance_cell[key].append(float(row["feasibility_checks"]))
    iteration_medians = defaultdict(list)
    check_medians = defaultdict(list)
    for (instance, cell), values in by_instance_cell.items():
        iteration_medians[cell].append(float(median(values)))
        check_medians[cell].append(float(median(checks_by_instance_cell[(instance, cell)])))

    c4 = build_c4_rows()
    reference_ratios = [float(row["full_to_merge_reference_ratio"]) for row in c4]
    accelerated_ratios = [float(row["full_to_merge_accelerated_ratio"]) for row in c4]
    reference_added = [float(row["full_minus_merge_reference_s"]) for row in c4]
    accelerated_added = [float(row["full_minus_merge_accelerated_s"]) for row in c4]

    def summary_row(measure, comparison, values, unit, source):
        return {
            "measure": measure,
            "comparison": comparison,
            "n": len(values),
            "median": median(values),
            "q1": q(values, 0.25),
            "q3": q(values, 0.75),
            "unit": unit,
            "source": source,
        }

    rows = [
        {
            "measure": "decision_mismatches",
            "comparison": "accelerated vs full-state reconstruction",
            "n": int(gate["event_count"]),
            "median": 0,
            "q1": 0,
            "q3": 0,
            "unit": "events",
            "source": "core400_equivalence.json",
        },
        summary_row("checking_speedup", "Full", speed_by_rep["full"], "ratio", "speed_by_instance.csv"),
        summary_row("checking_speedup", "Merge", speed_by_rep["merge"], "ratio", "speed_by_instance.csv"),
        summary_row("Full/Merge checking cost", "full-state reconstruction", reference_ratios, "ratio", "speed_by_instance.csv"),
        summary_row("Full/Merge checking cost", "accelerated", accelerated_ratios, "ratio", "speed_by_instance.csv"),
        summary_row("Full-Merge checking time", "full-state reconstruction", reference_added, "seconds", "speed_by_instance.csv"),
        summary_row("Full-Merge checking time", "accelerated", accelerated_added, "seconds", "speed_by_instance.csv"),
        summary_row("completed ALNS iterations", "A: Full + accelerated", iteration_medians["A"], "iterations", "verified_4t_runs.csv"),
        summary_row("completed ALNS iterations", "C: Full + reconstruction", iteration_medians["C"], "iterations", "verified_4t_runs.csv"),
        summary_row("completed feasibility checks", "A: Full + accelerated", check_medians["A"], "checks", "verified_4t_runs.csv"),
        summary_row("completed feasibility checks", "C: Full + reconstruction", check_medians["C"], "checks", "verified_4t_runs.csv"),
    ]
    write_csv(TABLES / "table5_equivalence_and_cost_summary.csv", rows)


def build_table6() -> None:
    summary = read_json(ROOT / "raw_runs/CORE240/analysis/quality_summary.json")
    specs = [
        ("A-B", "Primary", "primary_ab_4t", "all-layer+accelerated vs upper-layer-merge+accelerated"),
        ("A-C", "Descriptive", "descriptive_ac_4t", "all-layer+accelerated vs all-layer+full-state-reconstruction"),
    ]
    rows = []
    for contrast, status, key, components in specs:
        item = summary[key]
        rows.append(
            {
                "contrast": contrast,
                "status": status,
                "changed_component": components,
                "n_instances": item["n_instances"],
                "median_symmetric_gain_percent": item["median"],
                "q1_percent": item["q1"],
                "q3_percent": item["q3"],
                "wins": item["positive"],
                "ties": item["tie"],
                "losses": item["negative"],
                "exact_sign_test_p": item.get("exact_sign_test_p", ""),
                "clopper_pearson_95_low": item.get("clopper_pearson_95_low", ""),
                "clopper_pearson_95_high": item.get("clopper_pearson_95_high", ""),
            }
        )
    write_csv(TABLES / "table6_quality_contrasts.csv", rows)


def build_c4_rows() -> list[dict[str, object]]:
    source = read_csv(ROOT / "sequences/speed_by_instance.csv")
    indexed = {(row["instance_id"], row["representation"]): row for row in source}
    instances = sorted({row["instance_id"] for row in source})
    rows = []
    for instance in instances:
        full = indexed[(instance, "full")]
        merge = indexed[(instance, "merge")]
        full_ref = float(full["median_reference_total_s"])
        merge_ref = float(merge["median_reference_total_s"])
        full_m2 = float(full["median_m2_total_s"])
        merge_m2 = float(merge["median_m2_total_s"])
        rows.append(
            {
                "instance_id": instance,
                "full_reference_s": full_ref,
                "merge_reference_s": merge_ref,
                "full_to_merge_reference_ratio": full_ref / merge_ref,
                "full_minus_merge_reference_s": full_ref - merge_ref,
                "full_accelerated_s": full_m2,
                "merge_accelerated_s": merge_m2,
                "full_to_merge_accelerated_ratio": full_m2 / merge_m2,
                "full_minus_merge_accelerated_s": full_m2 - merge_m2,
            }
        )
    return rows


def build_c5() -> None:
    records = read_csv(ROOT / "raw_runs/CORE240/verified_4t_runs.csv")
    grouped = defaultdict(list)
    for row in records:
        grouped[(row["instance_id"], row["cell"])].append(row)
    instances = sorted({key[0] for key in grouped})
    rows = []
    for instance in instances:
        item: dict[str, object] = {"instance_id": instance, "paired_seeds": 3}
        medians = {}
        for cell in ("A", "B", "C"):
            cell_rows = grouped[(instance, cell)]
            medians[cell] = float(median(float(row["total"]) for row in cell_rows))
            item[f"median_{cell.lower()}_total"] = medians[cell]
            for component in ("tardiness", "imbalance", "preference_loss"):
                item[f"median_{cell.lower()}_{component}"] = float(
                    median(float(row[component]) for row in cell_rows)
                )
        seed_index = {
            cell: {int(row["initial_seed"]): float(row["total"]) for row in grouped[(instance, cell)]}
            for cell in ("A", "B", "C")
        }
        for left, right in (("A", "B"), ("A", "C")):
            gains = [
                symmetric_gain(seed_index[left][seed], seed_index[right][seed])
                for seed in sorted(seed_index[left])
            ]
            item[f"median_gain_{left.lower()}{right.lower()}_percent"] = float(median(gains))
        rows.append(item)
    write_csv(TABLES / "tableC5_objectives_by_instance.csv", rows)


def build_c7() -> None:
    records = read_csv(ROOT / "raw_runs/D48/tables/verified_4t_runs.csv")
    grouped = defaultdict(dict)
    for row in records:
        grouped[(row["instance_id"], int(row["initial_seed"]))][row["cell"]] = float(row["total"])
    instance_gains = defaultdict(lambda: defaultdict(list))
    for (instance, _seed), values in grouped.items():
        for left in ("A", "B", "C"):
            instance_gains[left][instance].append(symmetric_gain(values[left], values["D"]))
    rows = []
    for left in ("A", "B", "C"):
        values = [float(median(seed_values)) for seed_values in instance_gains[left].values()]
        rows.append(
            {
                "contrast": f"{left}-D",
                "n_instances": len(values),
                "median_symmetric_gain_percent": median(values),
                "q1_percent": q(values, 0.25),
                "q3_percent": q(values, 0.75),
                "wins": sum(value > 1e-6 for value in values),
                "ties": sum(abs(value) <= 1e-6 for value in values),
                "losses": sum(value < -1e-6 for value in values),
            }
        )
    write_csv(TABLES / "tableC7_exploratory_D_contrasts.csv", rows)


def build_all() -> None:
    TABLES.mkdir(parents=True, exist_ok=True)
    copy_table(ROOT / "raw_runs/CORE240/tables/instance_characteristics.csv", "table3_selected_instances.csv")
    build_table5()
    build_table6()
    copy_table(ROOT / "raw_runs/G5_exact/table4_exact_comparison.csv", "tableA1_exact_two_block_comparisons.csv")
    copy_table(ROOT / "settings/g4b_settings.json", "tableC1_search_settings.json")
    copy_table(ROOT / "raw_runs/layer_benefit_diagnostics/schedule_counts_final.csv", "tableC2_recheck_under_merging.csv")
    copy_table(ROOT / "sequences/speed_by_instance.csv", "tableC3_checking_cost_by_instance.csv")
    write_csv(TABLES / "tableC4_full_vs_merge_endtoend.csv", build_c4_rows())
    build_c5()
    copy_table(ROOT / "raw_runs/bay_width_sensitivity/analysis/area_summary.csv", "tableC6_bay_width_sensitivity.csv")
    build_c7()
    copy_table(ROOT / "raw_runs/G4_certification/FP15_certificate.json", "fig6_certified_case_FP15.json")
    copy_table(ROOT / "raw_runs/CORE240/analysis/instance_effects.csv", "fig7_AB_AC_instance_effects.csv")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    build_all()
    print(f"WROTE {len(list(TABLES.iterdir()))} manuscript data files to {TABLES}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
