#!/usr/bin/env python3
"""Gate and analyze E5 without emitting inference on incomplete data."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import statistics
from pathlib import Path

import run_e5_sparse_endtoend as runner

ec = runner.ec
HERE = Path(__file__).resolve().parent
CFG = runner.E5_MANIFEST["e4"]


def signs(values):
    return [sum(v > 1e-12 for v in values),
            sum(abs(v) <= 1e-12 for v in values),
            sum(v < -1e-12 for v in values)]


def infer(values, labels, seed):
    p_value, n_eff = ec.exact_wilcoxon(values)
    return {
        "median": statistics.median(values),
        "stratified_bootstrap_95_ci": ec.stratified_bootstrap_median_ci(
            values, labels, CFG["bootstrap_reps"], seed),
        "exact_wilcoxon_two_sided_p": p_value,
        "wilcoxon_nonzero_n": n_eff,
        "wins_ties_losses": signs(values),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("smoke", "full"))
    parser.add_argument("--input")
    args = parser.parse_args()
    smoke = args.mode == "smoke"
    default = HERE / "results" / ("e5_smoke180.jsonl" if smoke else
                                    "e5_sparse_strict180.jsonl")
    path = Path(args.input) if args.input else default
    rows = ec.load_jsonl(path)
    by, _ = runner.validate_existing(rows, smoke)
    expected = runner.expected_keys(smoke)
    violations = []
    if set(by) != expected:
        violations.append("planned grid is incomplete or contains extra rows")
    block_dir = path.with_name(path.stem + "_blocks")
    ledger_rows, _ = runner.load_block_ledger(block_dir, smoke)
    if ec.canonical_sha(rows) != ec.canonical_sha(ledger_rows):
        violations.append("derived JSONL differs from atomic block ledger")
    meta_path = path.with_name(path.stem + "_run_meta.json")
    completion_path = path.with_name(path.stem + "_completion.json")
    if not meta_path.is_file() or not completion_path.is_file():
        violations.append("run metadata or completion seal missing")
    else:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        completion = json.loads(completion_path.read_text(encoding="utf-8"))
        current_hashes = {
            "runner_sha256": ec.sha256(HERE / "run_e5_sparse_endtoend.py"),
            "search_wrapper_sha256": ec.sha256(HERE / "fair_search_one.py"),
            "checker_wrapper_sha256": ec.sha256(HERE / "fair_check_one.py"),
            "transforms_sha256": ec.sha256(HERE / "transforms.py"),
        }
        for field, digest in current_hashes.items():
            if meta.get(field) != digest:
                violations.append(field + " changed after run start")
        if meta.get("manifest_sha256") != ec.sha256(runner.E5_MANIFEST_PATH):
            violations.append("manifest changed after run start")
        current_blocks = {p.name: ec.sha256(p) for p in sorted(block_dir.glob("*.json"))}
        if (completion.get("complete") is not True or
                completion.get("output_sha256") != ec.sha256(path) or
                completion.get("block_sha256") != current_blocks or
                completion.get("run_meta_sha256") != ec.sha256(meta_path) or
                completion.get("manifest_sha256") != ec.sha256(runner.E5_MANIFEST_PATH)):
            violations.append("completion seal mismatch")
    failures = [row for row in rows if row.get("ok") is not True or
                row.get("feasible") is not True]
    complete_success = not violations and not failures and len(rows) == len(expected)
    print("E5 DATA GATE:", "PASS" if not violations else "FAIL")
    print("E5 PRIMARY INFERENCE:", "VALID" if complete_success else "SUPPRESSED")
    for violation in violations[:40]:
        print(" -", violation)

    summary = {
        "gate": "PASS" if not violations else "FAIL",
        "primary_inference_valid": complete_success,
        "rows": len(rows),
        "failures": [{"instance": row.get("instance"), "arm": row.get("arm"),
                      "seed": row.get("seed"), "stage": row.get("stage"),
                      "error": row.get("err")} for row in failures],
        "failure_stage_counts": dict(Counter(
            row.get("stage", "unknown") for row in failures)),
        "source_sha256": ec.sha256(path),
    }
    if not smoke and complete_success:
        per_instance = []
        for label in ec.INSTANCES:
            objective = {"sparse": [], "boolean": []}
            qps = {"sparse": [], "boolean": []}
            iterations = {"sparse": [], "boolean": []}
            rss = {"sparse": [], "boolean": []}
            for seed in range(1, CFG["seeds"] + 1):
                packed = by[(label, "Full_packed", seed)]
                for name, arm_name in (("sparse", "Full_sparse"),
                                       ("boolean", "Full_boolean")):
                    reference = by[(label, arm_name, seed)]
                    objective[name].append(
                        100.0 * (reference["objective"] - packed["objective"]) /
                        reference["objective"])
                    packed_qps = packed["feasibility_queries"] / packed["feasibility_scan_s"]
                    reference_qps = (reference["feasibility_queries"] /
                                     reference["feasibility_scan_s"])
                    qps[name].append(packed_qps / reference_qps)
                    iterations[name].append(
                        packed["iterations"] / max(reference["iterations"], 1e-12))
                    rss[name].append(packed["peak_rss_mb"] - reference["peak_rss_mb"])
            per_instance.append({
                "instance": label,
                "packed_vs_sparse_objective_reduction_pct": statistics.median(objective["sparse"]),
                "packed_vs_sparse_scan_qps_ratio": statistics.median(qps["sparse"]),
                "packed_vs_sparse_iteration_ratio": statistics.median(iterations["sparse"]),
                "packed_minus_sparse_peak_rss_mb": statistics.median(rss["sparse"]),
                "packed_vs_boolean_objective_reduction_pct": statistics.median(objective["boolean"]),
                "packed_vs_boolean_scan_qps_ratio": statistics.median(qps["boolean"]),
                "packed_vs_boolean_iteration_ratio": statistics.median(iterations["boolean"]),
                "packed_minus_boolean_peak_rss_mb": statistics.median(rss["boolean"]),
            })
        labels = [row["instance"] for row in per_instance]
        seed = CFG["bootstrap_seed"]
        primary_values = [row["packed_vs_sparse_objective_reduction_pct"]
                          for row in per_instance]
        primary = infer(primary_values, labels, seed)
        primary["support_rule"] = "95% CI lower endpoint > 0 and exact Wilcoxon p < 0.05"
        primary["supported"] = bool(
            primary["stratified_bootstrap_95_ci"][0] > 0 and
            primary["exact_wilcoxon_two_sided_p"] < 0.05)
        summary.update({
            "primary_packed_vs_sparse_objective_reduction_pct": primary,
            "secondary_packed_vs_sparse_scan_qps_ratio": infer(
                [r["packed_vs_sparse_scan_qps_ratio"] for r in per_instance], labels, seed + 1),
            "secondary_packed_vs_sparse_iteration_ratio": infer(
                [r["packed_vs_sparse_iteration_ratio"] for r in per_instance], labels, seed + 2),
            "replication_packed_vs_boolean_objective_reduction_pct": infer(
                [r["packed_vs_boolean_objective_reduction_pct"] for r in per_instance], labels, seed + 3),
            "per_instance": per_instance,
        })
    output = HERE / "results" / ("e5_smoke_analysis.json" if smoke else
                                  "e5_sparse_analysis.json")
    ec.write_json(output, summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if not complete_success:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
