#!/usr/bin/env python3
"""Gate and analyze E8 without inference on incomplete data."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import statistics
from pathlib import Path

import run_e8_compiled_reconstruction as runner

ec = runner.ec
HERE = Path(__file__).resolve().parent
CFG = runner.E8_MANIFEST["e8"]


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
    runner.verify_frozen_package()
    smoke = args.mode == "smoke"
    default = HERE / "results" / ("e8_smoke180.jsonl" if smoke else
                                    "e8_compiled_reconstruction_strict180.jsonl")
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
            "runner_sha256": ec.sha256(HERE / "run_e8_compiled_reconstruction.py"),
            "search_wrapper_sha256": ec.sha256(HERE / "fair_search_one.py"),
            "checker_wrapper_sha256": ec.sha256(HERE / "fair_check_one.py"),
            "transforms_sha256": ec.sha256(HERE / "transforms.py"),
        }
        for field, digest in current_hashes.items():
            if meta.get(field) != digest:
                violations.append(field + " changed after run start")
        if meta.get("manifest_sha256") != ec.sha256(runner.E8_MANIFEST_PATH):
            violations.append("manifest changed after run start")
        if meta.get("package_source_digest") != runner.package_source_digest():
            violations.append("frozen package source mismatch")
        if meta.get("environment") != ec.environment_snapshot():
            violations.append("execution environment differs from run start")
        current_blocks = {p.name: ec.sha256(p) for p in sorted(block_dir.glob("*.json"))}
        if (completion.get("complete") is not True or
                completion.get("output_sha256") != ec.sha256(path) or
                completion.get("block_sha256") != current_blocks or
                completion.get("run_meta_sha256") != ec.sha256(meta_path) or
                completion.get("manifest_sha256") != ec.sha256(runner.E8_MANIFEST_PATH)):
            violations.append("completion seal mismatch")
    failures = [row for row in rows if row.get("ok") is not True or
                row.get("feasible") is not True]
    verified = 0
    if smoke:
        verified = sum(int(row.get("occupancy_windows_verified", 0)) for row in rows
                       if row.get("arm") == "Full_rebuild")
        if verified <= 0:
            violations.append("smoke checked no reconstructed occupancy windows")
        smoke_gate_path = HERE / "results" / "e8_smoke_gate.json"
        if not smoke_gate_path.is_file():
            violations.append("smoke runner gate missing")
        else:
            smoke_gate = json.loads(smoke_gate_path.read_text(encoding="utf-8"))
            if (smoke_gate.get("pass") is not True or
                    smoke_gate.get("source_sha256") != ec.sha256(path) or
                    smoke_gate.get("manifest_sha256") != ec.sha256(runner.E8_MANIFEST_PATH) or
                    smoke_gate.get("package_source_digest") != runner.package_source_digest()):
                violations.append("smoke runner gate mismatch")
    else:
        try:
            runner.load_smoke_release()
        except SystemExit as exc:
            violations.append("sealed smoke analysis invalid: " + str(exc))
    complete_success = not violations and not failures and len(rows) == len(expected)
    print("E8 DATA GATE:", "PASS" if complete_success else "FAIL")
    print("E8 PRIMARY INFERENCE:", "VALID" if complete_success else "SUPPRESSED")
    for violation in violations[:40]:
        print(" -", violation)

    summary = {
        "gate": "PASS" if complete_success else "FAIL",
        "primary_inference_valid": complete_success,
        "rows": len(rows),
        "failures": [{"instance": row.get("instance"), "arm": row.get("arm"),
                      "seed": row.get("seed"), "stage": row.get("stage"),
                      "error": row.get("err")} for row in failures],
        "failure_stage_counts": dict(Counter(
            row.get("stage", "unknown") for row in failures)),
        "source_sha256": ec.sha256(path),
        "manifest_sha256": ec.sha256(runner.E8_MANIFEST_PATH),
        "package_source_digest": runner.package_source_digest(),
    }
    if smoke:
        summary["occupancy_windows_verified"] = verified
        if smoke_gate_path.is_file():
            summary["smoke_gate_sha256"] = ec.sha256(smoke_gate_path)
    if not smoke and complete_success:
        per_instance = []
        for label in ec.INSTANCES:
            objective_effects = []
            qps_ratios = []
            wall_query_rate_ratios = []
            iteration_ratios = []
            window_ratios = []
            window_time_share_differences = []
            rss_differences = []
            first_incumbent_differences = []
            improvement_differences = []
            for seed in range(1, CFG["seeds"] + 1):
                field = by[(label, "Full_field", seed)]
                rebuild = by[(label, "Full_rebuild", seed)]
                objective_effects.append(
                    100.0 * (rebuild["objective"] - field["objective"]) /
                    rebuild["objective"])
                field_qps = field["feasibility_queries"] / field["feasibility_scan_s"]
                rebuild_qps = rebuild["feasibility_queries"] / rebuild["feasibility_scan_s"]
                qps_ratios.append(field_qps / rebuild_qps)
                field_wall_qps = field["feasibility_queries"] / field["search_wall_s"]
                rebuild_wall_qps = rebuild["feasibility_queries"] / rebuild["search_wall_s"]
                wall_query_rate_ratios.append(field_wall_qps / rebuild_wall_qps)
                iteration_ratios.append(
                    field["iterations"] / max(rebuild["iterations"], 1e-12))
                field_window_qps = (field["occupancy_window_calls"] /
                                    field["occupancy_window_s"])
                rebuild_window_qps = (rebuild["occupancy_window_calls"] /
                                      rebuild["occupancy_window_s"])
                window_ratios.append(field_window_qps / rebuild_window_qps)
                window_time_share_differences.append(
                    100.0 * field["occupancy_window_s"] / field["search_wall_s"] -
                    100.0 * rebuild["occupancy_window_s"] / rebuild["search_wall_s"])
                rss_differences.append(field["peak_rss_mb"] - rebuild["peak_rss_mb"])
                first_incumbent_differences.append(
                    rebuild["time_to_first_incumbent_s"] -
                    field["time_to_first_incumbent_s"])
                improvement_differences.append(
                    field["n_improvements"] - rebuild["n_improvements"])
            per_instance.append({
                "instance": label,
                "field_vs_rebuild_objective_reduction_pct": statistics.median(objective_effects),
                "field_vs_rebuild_instrumented_scan_time_query_rate_ratio": statistics.median(qps_ratios),
                "field_vs_rebuild_wall_time_query_rate_ratio": statistics.median(
                    wall_query_rate_ratios),
                "field_vs_rebuild_iteration_ratio": statistics.median(iteration_ratios),
                "field_vs_rebuild_window_qps_ratio": statistics.median(window_ratios),
                "field_minus_rebuild_window_time_share_percentage_points": statistics.median(
                    window_time_share_differences),
                "field_minus_rebuild_peak_rss_mb": statistics.median(rss_differences),
                "rebuild_minus_field_time_to_first_incumbent_s": statistics.median(
                    first_incumbent_differences),
                "field_minus_rebuild_n_improvements": statistics.median(
                    improvement_differences),
            })
        labels = [row["instance"] for row in per_instance]
        seed = CFG["bootstrap_seed"]
        primary_values = [row["field_vs_rebuild_objective_reduction_pct"]
                          for row in per_instance]
        primary = infer(primary_values, labels, seed)
        primary["support_rule"] = "95% CI lower endpoint > 0 and exact Wilcoxon p < 0.05"
        primary["supported"] = bool(
            primary["stratified_bootstrap_95_ci"][0] > 0 and
            primary["exact_wilcoxon_two_sided_p"] < 0.05)
        summary.update({
            "primary_field_vs_rebuild_objective_reduction_pct": primary,
            "secondary_field_vs_rebuild_instrumented_scan_time_query_rate_ratio": infer(
                [r["field_vs_rebuild_instrumented_scan_time_query_rate_ratio"]
                 for r in per_instance], labels, seed + 1),
            "secondary_field_vs_rebuild_wall_time_query_rate_ratio": infer(
                [r["field_vs_rebuild_wall_time_query_rate_ratio"]
                 for r in per_instance], labels, seed + 2),
            "secondary_field_vs_rebuild_iteration_ratio": infer(
                [r["field_vs_rebuild_iteration_ratio"] for r in per_instance], labels, seed + 3),
            "secondary_field_vs_rebuild_window_qps_ratio": infer(
                [r["field_vs_rebuild_window_qps_ratio"] for r in per_instance], labels, seed + 4),
            "secondary_field_minus_rebuild_window_time_share_percentage_points": infer(
                [r["field_minus_rebuild_window_time_share_percentage_points"]
                 for r in per_instance], labels, seed + 5),
            "secondary_field_minus_rebuild_peak_rss_mb": infer(
                [r["field_minus_rebuild_peak_rss_mb"] for r in per_instance], labels, seed + 6),
            "secondary_rebuild_minus_field_time_to_first_incumbent_s": infer(
                [r["rebuild_minus_field_time_to_first_incumbent_s"]
                 for r in per_instance], labels, seed + 7),
            "secondary_field_minus_rebuild_n_improvements": infer(
                [r["field_minus_rebuild_n_improvements"]
                 for r in per_instance], labels, seed + 8),
            "per_instance": per_instance,
        })
    output = HERE / "results" / ("e8_smoke_analysis.json" if smoke else
                                  "e8_compiled_reconstruction_analysis.json")
    ec.write_json(output, summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if not complete_success:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
