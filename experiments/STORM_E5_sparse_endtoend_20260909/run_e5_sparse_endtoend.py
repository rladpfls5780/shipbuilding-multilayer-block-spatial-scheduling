#!/usr/bin/env python3
"""Run E5: Full representation with packed, Boolean, and sparse-cell scans."""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE_PACKAGE = HERE.parent / "STORM_E2_E4_experiment_package_v1_20260904"
sys.path.insert(0, str(BASE_PACKAGE))
import experiment_common as ec

E5_MANIFEST_PATH = HERE / "e5_manifest.json"
E5_MANIFEST = json.loads(E5_MANIFEST_PATH.read_text(encoding="utf-8"))
ec.MANIFEST = E5_MANIFEST
ec.MANIFEST_PATH = E5_MANIFEST_PATH
ec.INSTANCES = tuple(E5_MANIFEST["instances"])

WILLIAMS3 = (
    ("Full_packed", "Full_boolean", "Full_sparse"),
    ("Full_boolean", "Full_sparse", "Full_packed"),
    ("Full_sparse", "Full_packed", "Full_boolean"),
    ("Full_sparse", "Full_boolean", "Full_packed"),
    ("Full_packed", "Full_sparse", "Full_boolean"),
    ("Full_boolean", "Full_packed", "Full_sparse"),
)
DEFAULT_RUNTIME = Path(
    r"C:\Users\USER\Desktop\OGC 2026\scratch\fairness_D_v43_smoke_runtime"
    r"\instance_generator\bitpack_ablation_20260904"
)


def load_release_gate(path, label):
    path = Path(path)
    if not path.is_file():
        raise SystemExit(label + " gate missing: " + str(path))
    gate = json.loads(path.read_text(encoding="utf-8"))
    if gate.get("pass") is not True:
        raise SystemExit(label + " gate is not PASS")
    if gate.get("manifest_sha256") != ec.sha256(ec.MANIFEST_PATH):
        raise SystemExit(label + " gate manifest mismatch")
    source_path = gate.get("source_path")
    expected_source_sha = gate.get("source_sha256") or gate.get("e3_source_sha256")
    if source_path and expected_source_sha:
        if not Path(source_path).is_file() or ec.sha256(source_path) != expected_source_sha:
            raise SystemExit(label + " source changed after gate creation")
    return gate


def arm_order(instance_index, seed):
    return WILLIAMS3[(instance_index + seed - 1) % len(WILLIAMS3)]


def expected_keys(smoke=False):
    labels = ec.INSTANCES[:1] if smoke else ec.INSTANCES
    seeds = (1,) if smoke else tuple(range(1, E5_MANIFEST["e4"]["seeds"] + 1))
    return {(label, arm, seed) for label in labels for seed in seeds
            for arm in E5_MANIFEST["e4"]["arms"]}


def arm_config(fl, name):
    spec = ec.MANIFEST["e4"]["arms"][name]
    return {
        "solver_dir": fl.YR16,
        "transform": spec["transform"],
        "nest": True,
        "res": 2,
        "overrides": {"_KLVL": 1, "_KMAX": 6},
        "scan_backend": spec["scan_backend"],
    }


def normalized_label(row):
    return str(row.get("instance", "")).removesuffix(".json")


def validate_existing(rows, smoke):
    expected = expected_keys(smoke)
    by = {}
    blocks = {}
    violations = []
    expected_suite = (ec.MANIFEST["e4"]["smoke_suite"] if smoke else
                      ec.MANIFEST["e4"]["suite"])
    expected_budget = ec.MANIFEST["e4"]["budget_s"]
    for line_no, row in enumerate(rows):
        label = normalized_label(row)
        key = (label, row.get("arm"), row.get("seed"))
        if key in by:
            violations.append("duplicate %r" % (key,))
        by[key] = row
        blocks.setdefault((label, row.get("seed")), []).append((line_no, row))
        if key not in expected:
            violations.append("unexpected %r" % (key,))
        spec = ec.MANIFEST["e4"]["arms"].get(row.get("arm"), {})
        if row.get("suite") != expected_suite or row.get("budget") != expected_budget:
            violations.append("suite/budget mismatch %r" % (key,))
        if (row.get("suite_requested") != expected_suite or
                row.get("instance_requested") != row.get("instance") or
                row.get("arm_requested") != row.get("arm") or
                row.get("seed_requested") != row.get("seed")):
            violations.append("requested identity mismatch %r" % (key,))
        if row.get("transform") != spec.get("transform"):
            violations.append("transform mismatch %r" % (key,))
        if row.get("transform_requested") != spec.get("transform"):
            violations.append("requested transform mismatch %r" % (key,))
        if (row.get("scan_backend") != spec.get("scan_backend") or
                row.get("scan_backend_requested") != spec.get("scan_backend")):
            violations.append("backend mismatch %r" % (key,))
        if row.get("instance_sha") != ec.MANIFEST["instances"].get(label):
            violations.append("instance SHA mismatch %r" % (key,))
        for field in ("engine_sha", "checker_sha", "solver_md5", "checker_md5"):
            if row.get(field) != ec.MANIFEST["expected_build"][field]:
                violations.append("%s mismatch %r" % (field, key))
        if row.get("workers") != ec.MANIFEST["e4"]["workers"]:
            violations.append("workers mismatch %r" % (key,))
        if type(row.get("ok")) is not bool:
            violations.append("invalid terminal status %r" % (key,))
        elif row.get("ok") is True:
            if (row.get("suite_observed") != row.get("suite") or
                    row.get("instance_observed") != row.get("instance") or
                    row.get("arm_observed") != row.get("arm") or
                    row.get("seed_observed") != row.get("seed")):
                violations.append("observed identity mismatch %r" % (key,))
            if (row.get("transform_observed") != spec.get("transform") or
                    row.get("scan_backend_observed") != spec.get("scan_backend")):
                violations.append("observed treatment mismatch %r" % (key,))
            for field in ("engine_sha", "checker_sha", "solver_md5", "checker_md5",
                          "instance_sha"):
                if row.get(field + "_observed") != row.get(field):
                    violations.append("observed %s mismatch %r" % (field, key))
            for field in ("objective", "objective_internal", "total_s", "iterations",
                          "feasibility_queries", "feasibility_scan_s", "cpu_s",
                          "peak_rss_mb", "time_to_first_incumbent_s"):
                if not ec.finite_number(row.get(field)):
                    violations.append("nonfinite %s %r" % (field, key))
            budget = ec.MANIFEST["e4"]["budget_s"]
            if ec.finite_number(row.get("total_s")) and not (0 < row["total_s"] <= budget):
                violations.append("invalid total_s %r" % (key,))
            for field in ("feasibility_queries", "feasibility_scan_s", "cpu_s",
                          "peak_rss_mb"):
                if ec.finite_number(row.get(field)) and row[field] <= 0:
                    violations.append("nonpositive %s %r" % (field, key))
            if (ec.finite_number(row.get("time_to_first_incumbent_s")) and
                    ec.finite_number(row.get("total_s")) and
                    not (0 <= row["time_to_first_incumbent_s"] <= row["total_s"])):
                violations.append("invalid time to first incumbent %r" % (key,))
            if (ec.finite_number(row.get("objective")) and
                    ec.finite_number(row.get("objective_internal")) and
                    abs(row["objective"] - row["objective_internal"]) > 1e-9):
                violations.append("checker objective mismatch %r" % (key,))
        elif not row.get("stage") or not row.get("err"):
            violations.append("failure details missing %r" % (key,))
    for (label, seed), members in blocks.items():
        if len(members) != 3:
            violations.append("partial block %s seed=%s" % (label, seed))
            continue
        indexes = [item[0] for item in members]
        if indexes != list(range(indexes[0], indexes[0] + 3)):
            violations.append("non-contiguous block %s seed=%s" % (label, seed))
        if label not in ec.INSTANCES or not isinstance(seed, int):
            violations.append("invalid block identity %s seed=%r" % (label, seed))
            continue
        instance_index = ec.INSTANCES.index(label)
        order = arm_order(instance_index, int(seed))
        actual = tuple(item[1].get("arm") for item in members)
        if actual != order:
            violations.append("arm order mismatch %s seed=%s" % (label, seed))
        if [item[1].get("order_position") for item in members] != [1, 2, 3]:
            violations.append("position mismatch %s seed=%s" % (label, seed))
        if any(tuple(item[1].get("planned_order", ())) != order for item in members):
            violations.append("planned order metadata mismatch %s seed=%s" % (label, seed))
        sequence_index = (instance_index + int(seed) - 1) % 6
        if any(item[1].get("sequence_index") != sequence_index for item in members):
            violations.append("sequence index mismatch %s seed=%s" % (label, seed))
        if any(item[1].get("lead_arm") != order[0] for item in members):
            violations.append("lead arm mismatch %s seed=%s" % (label, seed))
        if any(item[1].get("block_id") != "%s|%d" % (label, int(seed)) for item in members):
            violations.append("block id mismatch %s seed=%s" % (label, seed))
    if violations:
        raise SystemExit("existing output is not resumable:\n" + "\n".join(violations[:40]))
    return by, blocks


def block_file(block_dir, label, seed):
    return Path(block_dir) / ("%s__seed%02d.json" % (label, seed))


def write_block_atomic(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as sink:
        json.dump(rows, sink, ensure_ascii=False, indent=2)
        sink.flush()
        os.fsync(sink.fileno())
    os.replace(tmp, path)


def load_block_ledger(block_dir, smoke):
    block_dir = Path(block_dir)
    rows = []
    if block_dir.is_dir():
        for path in sorted(block_dir.glob("*.json")):
            value = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(value, list) or len(value) != 3:
                raise SystemExit("invalid atomic block file: " + str(path))
            rows.extend(value)
    _, blocks = validate_existing(rows, smoke)
    return rows, blocks


def materialize_jsonl(block_dir, output, labels, seeds, preserve_existing=False):
    output = Path(output)
    tmp = output.with_suffix(output.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as sink:
        for label in labels:
            for seed in seeds:
                path = block_file(block_dir, label, seed)
                if not path.is_file():
                    continue
                rows = json.loads(path.read_text(encoding="utf-8"))
                for row in rows:
                    sink.write(json.dumps(row, ensure_ascii=False) + "\n")
        sink.flush()
        os.fsync(sink.fileno())
    if preserve_existing and output.is_file() and output.read_bytes() != tmp.read_bytes():
        backup = output.with_suffix(output.suffix + ".bak.%d" % int(time.time()))
        shutil.copy2(output, backup)
    os.replace(tmp, output)


def stamp_row(row, suite, label, arm, seed, order, position, sequence_index, workers):
    spec = ec.MANIFEST["e4"]["arms"][arm]
    expected = ec.MANIFEST["expected_build"]
    observed = {
        "suite_observed": row.get("suite"),
        "instance_observed": row.get("instance"),
        "arm_observed": row.get("arm"),
        "seed_observed": row.get("seed"),
        "transform_observed": row.get("transform"),
        "scan_backend_observed": row.get("scan_backend"),
        "engine_sha_observed": row.get("engine_sha"),
        "checker_sha_observed": row.get("checker_sha"),
        "solver_md5_observed": row.get("solver_md5"),
        "checker_md5_observed": row.get("checker_md5"),
        "instance_sha_observed": row.get("instance_sha"),
    }
    row.update({
        "instance_requested": label + ".json", "arm_requested": arm,
        "seed_requested": seed, "suite_requested": suite,
        "representation": "Full",
        "scan_backend_requested": spec["scan_backend"],
        "transform_requested": spec["transform"],
        "planned_order": list(order), "lead_arm": order[0],
        "order_position": position, "sequence_index": sequence_index,
        "block_id": "%s|%d" % (label, seed), "workers": workers,
        "budget": ec.MANIFEST["e4"]["budget_s"],
    })
    row.update(observed)
    row.setdefault("instance", label + ".json")
    row.setdefault("arm", arm)
    row.setdefault("seed", seed)
    row.setdefault("transform", spec["transform"])
    row.setdefault("scan_backend", spec["scan_backend"])
    row.setdefault("instance_sha", ec.MANIFEST["instances"][label])
    for field in ("engine_sha", "checker_sha", "solver_md5", "checker_md5"):
        row.setdefault(field, expected[field])
    if row.get("ok") is not True:
        row["feasible"] = False
    return row


def run_block(fl, paths, suite, label, seed, workers):
    instance_index = ec.INSTANCES.index(label)
    sequence_index = (instance_index + seed - 1) % 6
    order = arm_order(instance_index, seed)
    path = paths["benchmark"] / (label + ".json")
    rows = []
    for position, arm in enumerate(order, 1):
        try:
            row = fl.run_arm(suite, str(path), arm, arm_config(fl, arm), seed, {})
        except Exception as exc:
            row = {"ok": False, "suite": suite, "instance": label + ".json",
                   "arm": arm, "seed": seed, "stage": "runner-exception",
                   "err": "%s: %s" % (type(exc).__name__, exc),
                   "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
        rows.append(stamp_row(row, suite, label, arm, seed, order, position,
                              sequence_index, workers))
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("plan", "smoke", "full"))
    parser.add_argument("--runtime-dir", default=str(DEFAULT_RUNTIME))
    parser.add_argument("--workers", type=int, default=ec.MANIFEST["e4"]["workers"])
    parser.add_argument("--accuracy-gate", default=str(
        HERE.parent / "STORM_matched_cellwise_kernel_20260909" /
        "targeted_candidate_accuracy.json"))
    args = parser.parse_args()
    if args.mode != "plan" and args.workers != ec.MANIFEST["e4"]["workers"]:
        raise SystemExit("E4 workers are fixed at %d" % ec.MANIFEST["e4"]["workers"])
    fl, paths = ec.load_fairness_runtime(args.runtime_dir)
    fl.HERE = str(HERE)
    labels = ec.INSTANCES[:1] if args.mode == "smoke" else ec.INSTANCES
    seeds = (1,) if args.mode == "smoke" else tuple(range(1, ec.MANIFEST["e4"]["seeds"] + 1))
    planned = len(labels) * len(seeds) * 3
    print("E5 %s: instances=%d seeds=%d rows=%d workers=%d" %
          (args.mode, len(labels), len(seeds), planned, args.workers))
    if args.mode == "plan":
        return
    accuracy_gate = json.loads(Path(args.accuracy_gate).read_text(encoding="utf-8"))
    if accuracy_gate.get("status") != "PASS" or accuracy_gate.get("all_three_scans_exact") is not True:
        raise SystemExit("targeted candidate-accuracy gate is not PASS")
    if args.mode == "smoke":
        suite = ec.MANIFEST["e4"]["smoke_suite"]
        output = HERE / "results" / "e5_smoke180.jsonl"
    else:
        suite = ec.MANIFEST["e4"]["suite"]
        output = HERE / "results" / "e5_sparse_strict180.jsonl"
        smoke_gate_path = HERE / "results" / "e5_smoke_gate.json"
        smoke_gate = load_release_gate(smoke_gate_path, "E5 smoke")
        smoke_source = HERE / "results" / "e5_smoke180.jsonl"
        if smoke_gate.get("source_sha256") != ec.sha256(smoke_source):
            raise SystemExit("E4 smoke output changed after PASS")
    budget = ec.MANIFEST["e4"]["budget_s"]
    if budget != 180.0:
        raise SystemExit("unsupported E4 budget in manifest")
    fl.PROTO[suite] = (170.0, 174.0, 179.5, budget)
    output.parent.mkdir(parents=True, exist_ok=True)
    block_dir = output.with_name(output.stem + "_blocks")
    if output.is_file() and not block_dir.is_dir() and output.stat().st_size:
        raise SystemExit("derived JSONL exists without its atomic block ledger")
    existing_rows, blocks = load_block_ledger(block_dir, args.mode == "smoke")
    materialize_jsonl(block_dir, output, labels, seeds, preserve_existing=True)
    jobs = [(suite, label, seed) for label in labels for seed in seeds
            if (label, seed) not in blocks]
    print("existing_rows=%d pending_blocks=%d" % (len(existing_rows), len(jobs)))
    meta_path = output.with_name(output.stem + "_run_meta.json")
    meta = {
        "suite": suite, "instances": list(labels), "seeds": list(seeds),
        "workers": args.workers, "arms": ec.MANIFEST["e4"]["arms"],
        "manifest_sha256": ec.sha256(ec.MANIFEST_PATH),
        "runner_sha256": ec.sha256(__file__),
        "search_wrapper_sha256": ec.sha256(HERE / "fair_search_one.py"),
        "checker_wrapper_sha256": ec.sha256(HERE / "fair_check_one.py"),
        "transforms_sha256": ec.sha256(HERE / "transforms.py"),
        "environment": ec.environment_snapshot(),
        "accuracy_gate_sha256": ec.sha256(args.accuracy_gate),
        "accuracy_gate_path": str(Path(args.accuracy_gate).resolve()),
        "started": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if args.mode == "full":
        meta["smoke_gate_path"] = str(smoke_gate_path.resolve())
        meta["smoke_gate_sha256"] = ec.sha256(smoke_gate_path)
    if meta_path.is_file():
        old_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        for field in ("suite", "instances", "seeds", "workers", "arms",
                      "manifest_sha256", "runner_sha256", "accuracy_gate_sha256",
                      "accuracy_gate_path", "search_wrapper_sha256",
                      "checker_wrapper_sha256", "transforms_sha256",
                      "smoke_gate_path", "smoke_gate_sha256"):
            if old_meta.get(field) != meta.get(field):
                raise SystemExit("run metadata mismatch on resume: " + field)
        meta = old_meta
    else:
        ec.write_json(meta_path, meta)
    completed = len(existing_rows)
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(run_block, fl, paths, suite, label, seed, args.workers):
                   (label, seed) for _, label, seed in jobs}
        for future in concurrent.futures.as_completed(futures):
            label, seed = futures[future]
            try:
                rows = future.result()
            except Exception as exc:
                instance_index = ec.INSTANCES.index(label)
                sequence_index = (instance_index + seed - 1) % 6
                order = arm_order(instance_index, seed)
                rows = []
                for position, arm in enumerate(order, 1):
                    row = {"ok": False, "suite": suite,
                           "instance": label + ".json", "arm": arm, "seed": seed,
                           "stage": "block-exception",
                           "err": "%s: %s" % (type(exc).__name__, exc),
                           "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
                    rows.append(stamp_row(row, suite, label, arm, seed, order, position,
                                          sequence_index, args.workers))
            write_block_atomic(block_file(block_dir, label, seed), rows)
            materialize_jsonl(block_dir, output, labels, seeds)
            completed += len(rows)
            status = ", ".join("%s:%s" %
                               (row["arm"], "ok" if row.get("ok") else "FAIL")
                               for row in rows)
            print("[%d/%d] %s seed=%d %s" %
                  (completed, planned, label, seed, status), flush=True)
    final_rows, final_blocks = load_block_ledger(block_dir, args.mode == "smoke")
    materialize_jsonl(block_dir, output, labels, seeds)
    if len(final_rows) == planned and len(final_blocks) == len(labels) * len(seeds):
        completion = {
            "complete": True, "suite": suite, "rows": len(final_rows),
            "blocks": len(final_blocks), "output_sha256": ec.sha256(output),
            "block_sha256": {
                path.name: ec.sha256(path) for path in sorted(block_dir.glob("*.json"))},
            "run_meta_sha256": ec.sha256(meta_path),
            "manifest_sha256": ec.sha256(ec.MANIFEST_PATH),
            "finished": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        ec.write_json(output.with_name(output.stem + "_completion.json"), completion)
        if args.mode == "smoke":
            failures = [row for row in final_rows if row.get("ok") is not True]
            if failures:
                raise SystemExit("E5 smoke completed with failure rows")
            gate = {
                "pass": True,
                "label": "E5 smoke",
                "manifest_sha256": ec.sha256(E5_MANIFEST_PATH),
                "source_path": str(output.resolve()),
                "source_sha256": ec.sha256(output),
                "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            ec.write_json(HERE / "results" / "e5_smoke_gate.json", gate)


if __name__ == "__main__":
    main()
