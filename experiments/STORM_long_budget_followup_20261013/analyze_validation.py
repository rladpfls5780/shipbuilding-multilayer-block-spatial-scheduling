"""Analyze the reduced, locked extension follow-up; never launches a solver.

Only the 600-second contrast has inferential output. The independent 180-second
runs are a descriptive reference on the same previously studied instances.
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
from collections import Counter
from pathlib import Path

import prepare_validation as P


def effect(reference, target):
    if reference > 0:
        return 100 * (reference - target) / reference
    if reference == 0 and target == 0:
        return 0.0
    return None


def load_suite(design, suite, budget):
    C, runner = P.configure(design, suite, budget)
    cfg = design["long_budget"]
    results = C.results_dir("full")
    completion = P.read(results / (C.SUITE_MAIN + "_completion.json"))
    if completion.get("complete") is not True:
        raise SystemExit("Suite is incomplete")
    ledger = results / (C.SUITE_MAIN + ".jsonl")
    if P.digest(ledger) != completion["output_sha256"]:
        raise SystemExit("Ledger checksum mismatch")
    metadata_path = results / (C.SUITE_MAIN + "_run_meta.json")
    if P.digest(metadata_path) != completion["run_meta_sha256"]:
        raise SystemExit("Metadata checksum mismatch")
    meta = P.read(metadata_path)
    if meta["eb_tool_sha256"] != runner.tool_hashes():
        raise SystemExit("Code/design differs from executed suite")
    blocks = C.load_block_entries(C.block_dir("full"))
    for filename, expected in completion["block_sha256"].items():
        if P.digest(C.block_dir("full") / filename) != expected:
            raise SystemExit("Block checksum mismatch: " + filename)
    bad = runner.validate_entries(blocks, C.SUITE_MAIN, C.LABELS,
                                  tuple(range(1, cfg["solver_seeds"] + 1)), budget, design["workers"])
    if bad:
        raise SystemExit("Ledger validation: " + repr(bad[:20]))
    expected_runs = len(C.LABELS) * cfg["solver_seeds"] * len(C.ARMS)
    rows = [e["row"] for entries in blocks.values() for e in entries]
    if len(rows) != expected_runs or completion["runs"] != expected_runs:
        raise SystemExit("Missing or extra runs")
    by = {(r["label"], r["seed"], r["arm"]): r for r in rows}
    availability = {}
    for arm in C.ARMS:
        selected = [r for r in rows if r["arm"] == arm]
        successful = [r for r in selected if r["ok"]]
        availability[arm] = {"planned": len(selected), "accepted": len(successful),
                             "failure_stages": dict(Counter(r.get("stage") for r in selected if not r["ok"])),
                             "median_total_s": statistics.median(r["total_s"] for r in successful) if successful else None,
                             "median_iterations": statistics.median(r["iterations"] for r in successful) if successful else None}
    return list(C.INSTANCES.values()), by, availability


def contrast(design, specs, by, cfg, name, arms, compute, primary=False):
    import analyze_eb as stats
    per_instance = []
    for item in specs:
        values, failed, undefined = [], 0, 0
        for seed in range(1, cfg["solver_seeds"] + 1):
            rows = [by[(item["label"], seed, arm)] for arm in arms]
            if not all(r["ok"] for r in rows):
                failed += 1
                continue
            value = compute([r["objective"] for r in rows])
            if value is None:
                undefined += 1
            else:
                values.append(value)
        included = len(values) >= cfg["minimum_valid_seed_pairs"]
        per_instance.append({"label": item["label"], "stratum": item["stratum"], "set": item["set"],
                             "valid_seed_cells": len(values), "failed_seed_cells": failed,
                             "undefined_seed_cells": undefined, "included": included,
                             "median_effect": statistics.median(values) if included else None})
    included = [i for i in per_instance if i["included"]]
    values = [i["median_effect"] for i in included]
    summary = {"n_instances": len(values),
               "median": statistics.median(values) if values else None,
               "wins_ties_losses": stats.wtl(values)}
    if primary:
        summary["bootstrap_95_ci"] = stats.stratified_bootstrap_ci(
            values, [i["stratum"] for i in included], design["bootstrap_replicates"], cfg["bootstrap_seed"])
        p, n_eff = stats.ec.exact_wilcoxon(values) if values else (None, 0)
        summary.update({"exact_wilcoxon_two_sided_p": p, "wilcoxon_nonzero_n": n_eff})
    summary.update({"contrast": name, "excluded_instances": [i["label"] for i in per_instance if not i["included"]],
                    "per_instance": per_instance})
    return summary


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("suite", choices=["long"])
    args = ap.parse_args()
    P.require_lock()
    design = P.read(P.DESIGN_PATH)
    output = {"suite": args.suite, "design_lock_sha256": P.digest(P.LOCK_PATH), "results": []}
    cfg = design["long_budget"]
    for budget in cfg["budgets_s"]:
        specs, by, availability = load_suite(design, "long", budget)
        primary = budget == cfg["primary_budget_s"]
        result = contrast(design, specs, by, cfg, f"Full_vs_K2_extension_{budget}",
                          ["K2_packed", "Full_packed"], lambda z: effect(*z), primary=primary)
        result.update({"budget_s": budget, "population": "extension",
                       "inference_role": "primary" if primary else "descriptive_reference",
                       "availability": availability})
        if primary:
            import analyze_eb as stats
            result["decision"] = stats.decision(result, result["exact_wilcoxon_two_sided_p"])
        output["results"].append(result)
    output["interpretation"] = (
        "Follow-up on 24 previously studied extension instances; 180 seconds is descriptive. "
        "No independent-population confirmation or budget-interaction test is performed.")
    target = P.HERE / "analysis"
    target.mkdir(exist_ok=True)
    json_path = target / (args.suite + "_analysis.json")
    if json_path.exists():
        raise SystemExit("Analysis already exists; do not overwrite an analysis artifact")
    P.put_new(json_path, output)
    csv_path = target / (args.suite + "_instance_effects.csv")
    with csv_path.open("x", newline="", encoding="utf-8-sig") as stream:
        fields = ["contrast", "label", "stratum", "set", "valid_seed_cells", "failed_seed_cells", "undefined_seed_cells", "included", "median_effect"]
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for result in output["results"]:
            for row in result["per_instance"]:
                writer.writerow(dict(row, contrast=result["contrast"]))
    print(json.dumps({"output": str(json_path), "optimization_runs": 0}, ensure_ascii=False))


if __name__ == "__main__":
    main()
