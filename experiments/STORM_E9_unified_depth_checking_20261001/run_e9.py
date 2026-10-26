#!/usr/bin/env python3
"""Run E9: representation depth x feasibility-checking implementation.

Suites
  main  40 deep-stack extension instances (20 four-layer, 20 six-layer),
        arms {K2, Full} x {packed, sparse_cell, boolean}, seeds 1-20,
        strict 180 s, one (instance, seed) block runs all six arms in a
        6x6 Williams order.
  aux   the nine four-layer instances of the auxiliary (finals-practice)
        collection, arms {K2, Full} x packed, seeds 1-20, strict 180 s.

Every arm uses the same frozen solver build, the same harness, and auxiliary
compiled routines enabled; only the representation transform and the scan
backend inside feasible_positions() differ.  See protocol_E9.md.

usage
  python run_e9.py plan  --suite main
  python run_e9.py smoke --suite main      (creates results/<suite>_smoke_gate.json)
  python run_e9.py full  --suite main      (requires the smoke gate)
  python run_e9.py dryrun --suite main --budget 60 --labels X_d4_oH_r35_s1 --seeds 1 --workers 1
        (plumbing test only; writes to results_dryrun/, never creates gates)
"""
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
import experiment_common as ec  # noqa: E402

MANIFEST_PATH = HERE / "e9_manifest.json"
MANIFEST = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
ec.MANIFEST = MANIFEST
ec.MANIFEST_PATH = MANIFEST_PATH
ec.INSTANCES = tuple(MANIFEST["instances"])

DEFAULT_RUNTIME = Path(
    r"C:\Users\USER\Desktop\OGC 2026\scratch\fairness_D_v43_smoke_runtime"
    r"\instance_generator\bitpack_ablation_20260904"
)
DEFAULT_ACCURACY_GATE = (HERE.parent / "STORM_matched_cellwise_kernel_20260909" /
                         "targeted_candidate_accuracy.json")
NUMERIC_FIELDS = ("objective", "objective_internal", "total_s", "iterations",
                  "feasibility_queries", "feasibility_scan_s", "cpu_s",
                  "peak_rss_mb", "time_to_first_incumbent_s")
BUILD_FIELDS = ("engine_sha", "checker_sha", "solver_md5", "checker_md5")


# --------------------------------------------------------------------------
# suite definition
# --------------------------------------------------------------------------
class Suite:
    def __init__(self, name, finals_manifest_path=None, instance_dir=None):
        if name not in ("main", "aux"):
            raise SystemExit("unknown suite " + name)
        self.name = name
        self.cfg = MANIFEST[name]
        self.arms = tuple(self.cfg["arms"])
        if name == "main":
            self.labels = tuple(MANIFEST["instances"])
            self.orders = tuple(tuple(row) for row in self.cfg["williams6"])
            self.sha = dict(MANIFEST["instances"])
            self.file_by_label = {label: label + ".json" for label in self.labels}
            self.instance_dir = None          # resolved from the runtime layout
        else:
            path = Path(finals_manifest_path or self.cfg["finals_manifest_path"])
            if not path.is_file() or ec.sha256(path) != self.cfg["finals_manifest_sha256"]:
                raise SystemExit("finals manifest missing or changed: " + str(path))
            finals = json.loads(path.read_text(encoding="utf-8"))
            by_label = {item["label"]: item for item in finals["instances"]}
            self.labels = tuple(self.cfg["labels"])
            missing = [label for label in self.labels if label not in by_label]
            if missing:
                raise SystemExit("aux labels missing from finals manifest: %s" % missing)
            self.orders = tuple(tuple(row) for row in self.cfg["orders"])
            self.sha = {label: by_label[label]["sha256"] for label in self.labels}
            self.file_by_label = {label: by_label[label]["file"] for label in self.labels}
            self.instance_dir = Path(instance_dir or self.cfg["instance_source_dir"])
        for order in self.orders:
            if sorted(order) != sorted(self.arms):
                raise SystemExit("order rows must be permutations of the arms")

    def order(self, label, seed):
        index = self.labels.index(label)
        return self.orders[(index + seed - 1) % len(self.orders)]

    def sequence_index(self, label, seed):
        return (self.labels.index(label) + seed - 1) % len(self.orders)

    def instance_path(self, paths, label):
        base = paths["benchmark"] if self.instance_dir is None else self.instance_dir
        return Path(base) / self.file_by_label[label]


def representation_of(arm):
    return arm.split("_", 1)[0]


def arm_config(fl, suite, arm):
    spec = suite.cfg["arms"][arm]
    ex = MANIFEST["execution_overrides"]
    return {
        "solver_dir": fl.YR16,
        "transform": spec["transform"],
        "nest": bool(ex["nest"]),
        "res": int(ex["res"]),
        "overrides": dict(ex["overrides"]),
        "scan_backend": spec["scan_backend"],
    }


# --------------------------------------------------------------------------
# validation of an existing ledger (resume and analysis share this)
# --------------------------------------------------------------------------
def normalized_label(row, suite):
    name = str(row.get("label") or "")
    if name:
        return name
    raw = str(row.get("instance", ""))
    for label, file in suite.file_by_label.items():
        if raw == file:
            return label
    return raw.removesuffix(".json")


def expected_keys(suite, labels, seeds):
    return {(label, arm, seed) for label in labels for seed in seeds for arm in suite.arms}


def validate_rows(rows, suite, suite_name, labels, seeds, budget, workers):
    expected = expected_keys(suite, labels, seeds)
    by, blocks, violations = {}, {}, []
    for line_no, row in enumerate(rows):
        label = normalized_label(row, suite)
        key = (label, row.get("arm"), row.get("seed"))
        if key in by:
            violations.append("duplicate %r" % (key,))
        by[key] = row
        blocks.setdefault((label, row.get("seed")), []).append((line_no, row))
        if key not in expected:
            violations.append("unexpected %r" % (key,))
            continue
        spec = suite.cfg["arms"][row["arm"]]
        if row.get("suite") != suite_name or row.get("budget") != budget:
            violations.append("suite/budget mismatch %r" % (key,))
        if (row.get("suite_requested") != suite_name or
                row.get("label") != label or
                row.get("arm_requested") != row.get("arm") or
                row.get("seed_requested") != row.get("seed")):
            violations.append("requested identity mismatch %r" % (key,))
        if (row.get("transform") != spec["transform"] or
                row.get("transform_requested") != spec["transform"]):
            violations.append("transform mismatch %r" % (key,))
        if (row.get("scan_backend") != spec["scan_backend"] or
                row.get("scan_backend_requested") != spec["scan_backend"]):
            violations.append("backend mismatch %r" % (key,))
        if row.get("representation") != representation_of(row["arm"]):
            violations.append("representation mismatch %r" % (key,))
        if row.get("instance_sha") != suite.sha.get(label):
            violations.append("instance SHA mismatch %r" % (key,))
        for field in BUILD_FIELDS:
            if row.get(field) != MANIFEST["expected_build"][field]:
                violations.append("%s mismatch %r" % (field, key))
        if row.get("workers") != workers:
            violations.append("workers mismatch %r" % (key,))
        if type(row.get("ok")) is not bool:
            violations.append("invalid terminal status %r" % (key,))
        elif row["ok"] is True:
            if (row.get("arm_observed") != row.get("arm") or
                    row.get("seed_observed") != row.get("seed") or
                    row.get("suite_observed") != row.get("suite")):
                violations.append("observed identity mismatch %r" % (key,))
            if (row.get("transform_observed") != spec["transform"] or
                    row.get("scan_backend_observed") != spec["scan_backend"]):
                violations.append("observed treatment mismatch %r" % (key,))
            for field in BUILD_FIELDS + ("instance_sha",):
                if row.get(field + "_observed") != row.get(field):
                    violations.append("observed %s mismatch %r" % (field, key))
            for field in NUMERIC_FIELDS:
                if not ec.finite_number(row.get(field)):
                    violations.append("nonfinite %s %r" % (field, key))
            if ec.finite_number(row.get("total_s")) and not (0 < row["total_s"] <= budget):
                violations.append("invalid total_s %r" % (key,))
            if (ec.finite_number(row.get("objective")) and
                    ec.finite_number(row.get("objective_internal")) and
                    abs(row["objective"] - row["objective_internal"]) > 1e-9):
                violations.append("checker objective mismatch %r" % (key,))
            if row.get("feasible") is not True:
                violations.append("ok row not feasible %r" % (key,))
        elif not row.get("stage") or not row.get("err"):
            violations.append("failure details missing %r" % (key,))
    n_arms = len(suite.arms)
    for (label, seed), members in blocks.items():
        if len(members) != n_arms:
            violations.append("partial block %s seed=%s" % (label, seed))
            continue
        indexes = [item[0] for item in members]
        if indexes != list(range(indexes[0], indexes[0] + n_arms)):
            violations.append("non-contiguous block %s seed=%s" % (label, seed))
        if label not in suite.labels or not isinstance(seed, int):
            violations.append("invalid block identity %s seed=%r" % (label, seed))
            continue
        order = suite.order(label, seed)
        if tuple(item[1].get("arm") for item in members) != order:
            violations.append("arm order mismatch %s seed=%s" % (label, seed))
        if [item[1].get("order_position") for item in members] != list(range(1, n_arms + 1)):
            violations.append("position mismatch %s seed=%s" % (label, seed))
        if any(tuple(item[1].get("planned_order", ())) != order for item in members):
            violations.append("planned order metadata mismatch %s seed=%s" % (label, seed))
        if any(item[1].get("sequence_index") != suite.sequence_index(label, seed)
               for item in members):
            violations.append("sequence index mismatch %s seed=%s" % (label, seed))
        if any(item[1].get("block_id") != "%s|%d" % (label, seed) for item in members):
            violations.append("block id mismatch %s seed=%s" % (label, seed))
    return by, blocks, violations


# --------------------------------------------------------------------------
# atomic block ledger
# --------------------------------------------------------------------------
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


def load_block_rows(block_dir, n_arms):
    rows = []
    block_dir = Path(block_dir)
    if block_dir.is_dir():
        for path in sorted(block_dir.glob("*.json")):
            value = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(value, list) or len(value) != n_arms:
                raise SystemExit("invalid atomic block file: " + str(path))
            rows.extend(value)
    return rows


def materialize_jsonl(block_dir, output, labels, seeds, preserve_existing=False):
    output = Path(output)
    tmp = output.with_suffix(output.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as sink:
        for label in labels:
            for seed in seeds:
                path = block_file(block_dir, label, seed)
                if path.is_file():
                    for row in json.loads(path.read_text(encoding="utf-8")):
                        sink.write(json.dumps(row, ensure_ascii=False) + "\n")
        sink.flush()
        os.fsync(sink.fileno())
    if (preserve_existing and output.is_file() and output.stat().st_size and
            output.read_bytes() != tmp.read_bytes()):
        backup = output.with_suffix(output.suffix + ".bak.%d" % int(time.time()))
        shutil.copy2(output, backup)
    os.replace(tmp, output)


# --------------------------------------------------------------------------
# running one block
# --------------------------------------------------------------------------
def stamp_row(row, suite, suite_name, label, arm, seed, position, workers, budget):
    spec = suite.cfg["arms"][arm]
    expected = MANIFEST["expected_build"]
    order = suite.order(label, seed)
    observed = {
        "suite_observed": row.get("suite"),
        "arm_observed": row.get("arm"),
        "seed_observed": row.get("seed"),
        "instance_observed": row.get("instance"),
        "transform_observed": row.get("transform"),
        "scan_backend_observed": row.get("scan_backend"),
    }
    for field in BUILD_FIELDS + ("instance_sha",):
        observed[field + "_observed"] = row.get(field)
    row.update({
        "label": label,
        "instance_requested": suite.file_by_label[label],
        "arm_requested": arm, "seed_requested": seed, "suite_requested": suite_name,
        "representation": representation_of(arm),
        "scan_backend_requested": spec["scan_backend"],
        "transform_requested": spec["transform"],
        "planned_order": list(order), "lead_arm": order[0],
        "order_position": position,
        "sequence_index": suite.sequence_index(label, seed),
        "block_id": "%s|%d" % (label, seed), "workers": workers, "budget": budget,
    })
    row.update(observed)
    row.setdefault("suite", suite_name)
    row.setdefault("instance", suite.file_by_label[label])
    row.setdefault("arm", arm)
    row.setdefault("seed", seed)
    row.setdefault("transform", spec["transform"])
    row.setdefault("scan_backend", spec["scan_backend"])
    row.setdefault("instance_sha", suite.sha[label])
    for field in BUILD_FIELDS:
        row.setdefault(field, expected[field])
    if row.get("ok") is not True:
        row["feasible"] = False
        row.setdefault("stage", "checker-or-runner")
        row.setdefault("err", "unspecified")
    return row


def run_block(fl, paths, suite, suite_name, label, seed, workers, budget):
    path = suite.instance_path(paths, label)
    rows = []
    for position, arm in enumerate(suite.order(label, seed), 1):
        try:
            row = fl.run_arm(suite_name, str(path), arm, arm_config(fl, suite, arm), seed, {})
        except Exception as exc:  # recorded, never retried
            row = {"ok": False, "suite": suite_name, "instance": suite.file_by_label[label],
                   "arm": arm, "seed": seed, "stage": "runner-exception",
                   "err": "%s: %s" % (type(exc).__name__, exc),
                   "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
        rows.append(stamp_row(row, suite, suite_name, label, arm, seed, position,
                              workers, budget))
    return rows


def keep_system_awake():
    """Ask Windows not to sleep while this runner is alive (no setting is changed)."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        set_state = ctypes.windll.kernel32.SetThreadExecutionState
        set_state.argtypes = [ctypes.c_uint32]
        set_state.restype = ctypes.c_uint32
        return bool(set_state(0x80000000 | 0x00000001))   # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    except Exception:
        return False


def load_release_gate(path, suite_name):
    path = Path(path)
    if not path.is_file():
        raise SystemExit("smoke gate missing: " + str(path))
    gate = json.loads(path.read_text(encoding="utf-8"))
    if gate.get("pass") is not True:
        raise SystemExit("smoke gate is not PASS: " + str(path))
    if gate.get("manifest_sha256") != ec.sha256(MANIFEST_PATH):
        raise SystemExit("smoke gate manifest mismatch")
    if gate.get("suite") != suite_name:
        raise SystemExit("smoke gate belongs to another suite")
    source = Path(gate.get("source_path", ""))
    if not source.is_file() or ec.sha256(source) != gate.get("source_sha256"):
        raise SystemExit("smoke output changed after gate creation")
    return gate


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("plan", "smoke", "full", "dryrun"))
    parser.add_argument("--suite", choices=("main", "aux"), required=True)
    parser.add_argument("--runtime-dir", default=str(DEFAULT_RUNTIME))
    parser.add_argument("--accuracy-gate", default=str(DEFAULT_ACCURACY_GATE))
    parser.add_argument("--finals-manifest", default=None,
                        help="override the finals manifest path (aux suite, dryrun only)")
    parser.add_argument("--instance-dir", default=None,
                        help="override the aux instance directory (dryrun only)")
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--budget", type=float, default=None, help="dryrun only")
    parser.add_argument("--labels", default=None, help="dryrun only, comma separated")
    parser.add_argument("--seeds", type=int, default=None, help="dryrun only")
    args = parser.parse_args()

    if args.mode != "dryrun" and (args.budget or args.labels or args.seeds or
                                  args.finals_manifest or args.instance_dir):
        raise SystemExit("--budget/--labels/--seeds/--finals-manifest/--instance-dir "
                         "are dryrun-only")
    suite = Suite(args.suite, args.finals_manifest, args.instance_dir)
    cfg = suite.cfg
    workers = cfg["workers"] if args.workers is None else args.workers
    if args.mode in ("smoke", "full") and workers != cfg["workers"]:
        raise SystemExit("workers are fixed at %d for %s" % (cfg["workers"], args.mode))
    budget = cfg["budget_s"] if args.mode != "dryrun" else float(args.budget or 60.0)

    if args.mode == "smoke":
        labels, seeds, suite_name = tuple(cfg["smoke_labels"]), (1,), cfg["smoke_suite"]
    elif args.mode == "dryrun":
        labels = tuple(args.labels.split(",")) if args.labels else tuple(cfg["smoke_labels"][:1])
        seeds = tuple(range(1, (args.seeds or 1) + 1))
        suite_name = cfg["suite"] + "_dryrun"
    else:
        labels, seeds, suite_name = suite.labels, tuple(range(1, cfg["seeds"] + 1)), cfg["suite"]
    for label in labels:
        if label not in suite.labels:
            raise SystemExit("unknown label " + label)
    planned = len(labels) * len(seeds) * len(suite.arms)
    print("E9 %s %s: instances=%d seeds=%d arms=%d rows=%d workers=%d budget=%.0f" %
          (args.suite, args.mode, len(labels), len(seeds), len(suite.arms), planned,
           workers, budget), flush=True)
    if args.mode == "plan":
        for label in labels[:3]:
            print("  %s seed1 order: %s" % (label, " > ".join(suite.order(label, 1))))
        return

    if args.mode in ("smoke", "full"):
        print("sleep prevention: %s" % ("on" if keep_system_awake() else "unavailable"), flush=True)
    fl, paths = ec.load_fairness_runtime(args.runtime_dir)
    fl.HERE = str(HERE)
    for label in labels:
        path = suite.instance_path(paths, label)
        if not path.is_file() or ec.sha256(path) != suite.sha[label]:
            raise SystemExit("instance missing or changed: %s (%s)" % (label, path))
    gate = json.loads(Path(args.accuracy_gate).read_text(encoding="utf-8"))
    if gate.get("status") != "PASS" or gate.get("all_three_scans_exact") is not True:
        raise SystemExit("targeted candidate-accuracy gate is not PASS")

    results = HERE / ("results_dryrun" if args.mode == "dryrun" else "results")
    output = results / ("%s.jsonl" % suite_name)
    smoke_gate_path = results / ("%s_smoke_gate.json" % cfg["suite"])
    if args.mode == "full":
        smoke_gate = load_release_gate(smoke_gate_path, cfg["smoke_suite"])
    tail = budget - 180.0
    fl.PROTO[suite_name] = (170.0 + tail, 174.0 + tail, 179.5 + tail, budget)
    output.parent.mkdir(parents=True, exist_ok=True)
    block_dir = output.with_name(output.stem + "_blocks")
    if output.is_file() and not block_dir.is_dir() and output.stat().st_size:
        raise SystemExit("derived JSONL exists without its atomic block ledger")
    existing = load_block_rows(block_dir, len(suite.arms))
    _, blocks, violations = validate_rows(existing, suite, suite_name, labels, seeds,
                                          budget, workers)
    if violations:
        raise SystemExit("existing output is not resumable:\n" + "\n".join(violations[:40]))
    materialize_jsonl(block_dir, output, labels, seeds, preserve_existing=True)
    jobs = [(label, seed) for label in labels for seed in seeds if (label, seed) not in blocks]
    print("existing_rows=%d pending_blocks=%d" % (len(existing), len(jobs)), flush=True)

    meta_path = output.with_name(output.stem + "_run_meta.json")
    meta = {
        "suite": suite_name, "suite_key": args.suite, "mode": args.mode,
        "labels": list(labels), "seeds": list(seeds), "workers": workers,
        "budget_s": budget, "arms": cfg["arms"], "orders": [list(o) for o in suite.orders],
        "manifest_sha256": ec.sha256(MANIFEST_PATH),
        "runner_sha256": ec.sha256(__file__),
        "search_wrapper_sha256": ec.sha256(HERE / "fair_search_one.py"),
        "checker_wrapper_sha256": ec.sha256(HERE / "fair_check_one.py"),
        "transforms_sha256": ec.sha256(HERE / "transforms.py"),
        "environment": ec.environment_snapshot(),
        "accuracy_gate_path": str(Path(args.accuracy_gate).resolve()),
        "accuracy_gate_sha256": ec.sha256(args.accuracy_gate),
        "started": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if args.mode == "full":
        meta["smoke_gate_path"] = str(smoke_gate_path.resolve())
        meta["smoke_gate_sha256"] = ec.sha256(smoke_gate_path)
    frozen_fields = ("suite", "labels", "seeds", "workers", "budget_s", "arms", "orders",
                     "manifest_sha256", "runner_sha256", "search_wrapper_sha256",
                     "checker_wrapper_sha256", "transforms_sha256", "accuracy_gate_sha256",
                     "smoke_gate_sha256")
    if meta_path.is_file():
        old = json.loads(meta_path.read_text(encoding="utf-8"))
        for field in frozen_fields:
            if old.get(field) != meta.get(field):
                raise SystemExit("run metadata mismatch on resume: " + field)
        old.setdefault("resumed", []).append(time.strftime("%Y-%m-%d %H:%M:%S"))
        ec.write_json(meta_path, old)
    else:
        ec.write_json(meta_path, meta)

    completed = len(existing)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(run_block, fl, paths, suite, suite_name, label, seed,
                               workers, budget): (label, seed) for label, seed in jobs}
        for future in concurrent.futures.as_completed(futures):
            label, seed = futures[future]
            try:
                rows = future.result()
            except Exception as exc:
                rows = []
                for position, arm in enumerate(suite.order(label, seed), 1):
                    row = {"ok": False, "suite": suite_name,
                           "instance": suite.file_by_label[label], "arm": arm, "seed": seed,
                           "stage": "block-exception",
                           "err": "%s: %s" % (type(exc).__name__, exc),
                           "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
                    rows.append(stamp_row(row, suite, suite_name, label, arm, seed,
                                          position, workers, budget))
            write_block_atomic(block_file(block_dir, label, seed), rows)
            materialize_jsonl(block_dir, output, labels, seeds)
            completed += len(rows)
            status = ", ".join("%s:%s" % (row["arm"], "ok" if row.get("ok") else "FAIL")
                               for row in rows)
            print("[%s] [%d/%d] %s seed=%d %s" % (time.strftime("%m-%d %H:%M"), completed,
                                                   planned, label, seed, status), flush=True)

    final = load_block_rows(block_dir, len(suite.arms))
    _, final_blocks, violations = validate_rows(final, suite, suite_name, labels, seeds,
                                                budget, workers)
    materialize_jsonl(block_dir, output, labels, seeds)
    if violations:
        raise SystemExit("ledger validation failed:\n" + "\n".join(violations[:40]))
    if len(final) == planned and len(final_blocks) == len(labels) * len(seeds):
        completion = {
            "complete": True, "suite": suite_name, "rows": len(final),
            "blocks": len(final_blocks), "failures": sum(r.get("ok") is not True for r in final),
            "output_sha256": ec.sha256(output),
            "block_sha256": {p.name: ec.sha256(p) for p in sorted(block_dir.glob("*.json"))},
            "run_meta_sha256": ec.sha256(meta_path),
            "manifest_sha256": ec.sha256(MANIFEST_PATH),
            "finished": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        ec.write_json(output.with_name(output.stem + "_completion.json"), completion)
        print("complete: rows=%d failures=%d" % (len(final), completion["failures"]), flush=True)
        if args.mode == "smoke":
            failures = [r for r in final if r.get("ok") is not True]
            if not failures and smoke_gate_path.is_file():
                # The launcher reruns the smoke step on resume.  An existing valid gate
                # is kept byte-for-byte so that the full-suite run metadata, which
                # records the gate SHA-256, stays resumable.
                try:
                    load_release_gate(smoke_gate_path, suite_name)
                except SystemExit:
                    pass
                else:
                    print("smoke gate PASS (existing gate kept) -> " + str(smoke_gate_path),
                          flush=True)
                    return
            gate = {
                "pass": not failures, "suite": suite_name,
                "criterion": "every smoke block completed with checker-accepted solutions",
                "manifest_sha256": ec.sha256(MANIFEST_PATH),
                "source_path": str(output.resolve()), "source_sha256": ec.sha256(output),
                "failures": [{"label": r.get("label"), "arm": r.get("arm"),
                              "stage": r.get("stage"), "err": r.get("err")} for r in failures],
                "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            ec.write_json(smoke_gate_path, gate)
            if failures:
                raise SystemExit("E9 smoke completed with failure rows; see " + str(smoke_gate_path))
            print("smoke gate PASS -> " + str(smoke_gate_path), flush=True)


if __name__ == "__main__":
    main()
