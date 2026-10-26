#!/usr/bin/env python3
"""Run EB: the broad benchmark (104 instances) with K2, Full, F2D, and FS under the complete
configuration (the E9 settings with the bit-packed scan).  See protocol_EB.md.

Suites
  smoke  S_n500_s1 (largest instance), prob_40, E_dagli_oH_s1; seed 1; all four arms (12 runs).
         Creates results/eb_smoke180_gate.json.
  full   the 104 instances, seeds 1-10, all four arms (4,160 runs).  One block = one
         (instance, seed); its four arms run consecutively in the order given by row
         (instance_index + seed - 1) mod 4 of the 4x4 Williams square in the manifest.

Every run uses the same frozen solver build, the E9 search and checker wrappers, auxiliary
compiled routines enabled, the bit-packed scan, a strict 180-s limit, and six block workers;
only the representation transform differs between arms.

usage
  python run_eb.py plan
  python run_eb.py prepare            (copies and checks the 104 instance files)
  python run_eb.py smoke
  python run_eb.py full               (requires a PASS smoke gate made by the same files)
  python run_eb.py dryrun --budget 60 --labels prob_24 --seeds 1 --workers 1
        (plumbing test only; writes to results_dryrun/, never creates gates)
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import time
from pathlib import Path

import eb_common as C
from eb_common import ec

HERE = C.HERE


def stamp_row(row, suite_name, label, arm, seed, position, workers, budget, solution):
    spec = C.ARM_SPECS[arm]
    planned = C.order(label, seed)
    observed = {
        "suite_observed": row.get("suite"),
        "arm_observed": row.get("arm"),
        "seed_observed": row.get("seed"),
        "instance_observed": row.get("instance"),
        "transform_observed": row.get("transform"),
        "scan_backend_observed": row.get("scan_backend"),
    }
    for field in C.BUILD_FIELDS + ("instance_sha",):
        observed[field + "_observed"] = row.get(field)
    item = C.INSTANCES[label]
    row.update({
        "label": label, "set": item["set"], "geometry": item["geometry"],
        "instance_requested": label + ".json",
        "arm_requested": arm, "seed_requested": seed, "suite_requested": suite_name,
        "representation": C.representation_of(arm),
        "scan_backend_requested": spec["scan_backend"],
        "transform_requested": spec["transform"],
        "planned_order": list(planned), "order_position": position,
        "sequence_index": C.sequence_index(label, seed),
        "block_id": "%s|%d" % (label, seed), "workers": workers, "budget": budget,
        "schedule_kept": solution is not None,
        "solution_sha256": ec.canonical_sha(solution) if solution is not None else None,
    })
    row.update(observed)
    row.setdefault("suite", suite_name)
    row.setdefault("instance", label + ".json")
    row.setdefault("arm", arm)
    row.setdefault("seed", seed)
    row.setdefault("transform", spec["transform"])
    row.setdefault("scan_backend", spec["scan_backend"])
    row.setdefault("instance_sha", item["sha256"])
    for field in C.BUILD_FIELDS:
        row.setdefault(field, C.BUILD[field])
    if row.get("ok") is not True:
        row["feasible"] = False
        row.setdefault("stage", "checker-or-runner")
        row.setdefault("err", "unspecified")
    return row


def run_block(fl, suite_name, label, seed, workers, budget):
    path = C.instance_path(label)
    entries = []
    for position, arm in enumerate(C.order(label, seed), 1):
        keep = {}
        try:
            row = C.run_arm_keep(fl, suite_name, str(path), arm, C.arm_config(fl, arm), seed, keep)
        except Exception as exc:  # recorded, never retried
            row = {"ok": False, "suite": suite_name, "instance": label + ".json",
                   "arm": arm, "seed": seed, "stage": "runner-exception",
                   "err": "%s: %s" % (type(exc).__name__, exc),
                   "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
        solution = keep.get("solution")
        row = stamp_row(row, suite_name, label, arm, seed, position, workers, budget, solution)
        if keep.get("sidecar_error"):
            row["sidecar_error"] = keep["sidecar_error"]
        entries.append({"row": row, "solution": solution})
    return entries


def validate_entries(blocks, suite_name, labels, seeds, budget, workers):
    expected = {(label, seed) for label in labels for seed in seeds}
    violations = []
    for key, entries in blocks.items():
        label, seed = key
        if key not in expected:
            violations.append("unexpected block %r" % (key,))
            continue
        planned = C.order(label, seed)
        if tuple(e["row"].get("arm") for e in entries) != planned:
            violations.append("arm order mismatch %r" % (key,))
        for position, entry in enumerate(entries, 1):
            row, solution = entry["row"], entry.get("solution")
            arm = row.get("arm")
            if arm not in C.ARM_SPECS:
                violations.append("unknown arm %r" % (key,))
                continue
            spec = C.ARM_SPECS[arm]
            ident = (label, arm, seed)
            if row.get("suite") != suite_name or row.get("budget") != budget:
                violations.append("suite/budget mismatch %r" % (ident,))
            if (row.get("suite_requested") != suite_name or row.get("label") != label or
                    row.get("arm_requested") != arm or row.get("seed_requested") != seed):
                violations.append("requested identity mismatch %r" % (ident,))
            if (row.get("transform") != spec["transform"] or
                    row.get("transform_requested") != spec["transform"]):
                violations.append("transform mismatch %r" % (ident,))
            if (row.get("scan_backend") != spec["scan_backend"] or
                    row.get("scan_backend_requested") != spec["scan_backend"]):
                violations.append("backend mismatch %r" % (ident,))
            if row.get("representation") != C.representation_of(arm):
                violations.append("representation mismatch %r" % (ident,))
            if row.get("instance_sha") != C.INSTANCES[label]["sha256"]:
                violations.append("instance SHA mismatch %r" % (ident,))
            for field in C.BUILD_FIELDS:
                if row.get(field) != C.BUILD[field]:
                    violations.append("%s mismatch %r" % (field, ident))
            if row.get("workers") != workers:
                violations.append("workers mismatch %r" % (ident,))
            if row.get("order_position") != position or tuple(row.get("planned_order", ())) != planned:
                violations.append("position mismatch %r" % (ident,))
            if row.get("block_id") != "%s|%d" % (label, seed):
                violations.append("block id mismatch %r" % (ident,))
            if type(row.get("ok")) is not bool:
                violations.append("invalid terminal status %r" % (ident,))
            elif row["ok"] is True:
                if (row.get("arm_observed") != arm or row.get("seed_observed") != seed or
                        row.get("suite_observed") != suite_name):
                    violations.append("observed identity mismatch %r" % (ident,))
                if (row.get("transform_observed") != spec["transform"] or
                        row.get("scan_backend_observed") != spec["scan_backend"]):
                    violations.append("observed treatment mismatch %r" % (ident,))
                for field in C.BUILD_FIELDS + ("instance_sha",):
                    if row.get(field + "_observed") != row.get(field):
                        violations.append("observed %s mismatch %r" % (field, ident))
                for field in C.NUMERIC_FIELDS:
                    if not ec.finite_number(row.get(field)):
                        violations.append("nonfinite %s %r" % (field, ident))
                if ec.finite_number(row.get("total_s")) and not (0 < row["total_s"] <= budget):
                    violations.append("invalid total_s %r" % (ident,))
                if (ec.finite_number(row.get("objective")) and
                        ec.finite_number(row.get("objective_internal")) and
                        abs(row["objective"] - row["objective_internal"]) > 1e-9):
                    violations.append("checker objective mismatch %r" % (ident,))
                if row.get("feasible") is not True:
                    violations.append("ok row not feasible %r" % (ident,))
                if solution is None or row.get("schedule_kept") is not True:
                    violations.append("schedule not kept %r" % (ident,))
                elif ec.canonical_sha(solution) != row.get("solution_sha256"):
                    violations.append("schedule hash mismatch %r" % (ident,))
            elif not row.get("stage") or not row.get("err"):
                violations.append("failure details missing %r" % (ident,))
    return violations


def materialize_jsonl(blocks, output, labels, seeds):
    output = Path(output)
    tmp = output.with_suffix(output.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as sink:
        for label in labels:
            for seed in seeds:
                for entry in blocks.get((label, seed), []):
                    sink.write(json.dumps(entry["row"], ensure_ascii=False) + "\n")
        sink.flush()
        os.fsync(sink.fileno())
    os.replace(tmp, output)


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


def ea_running():
    """True while the EA launcher holds its lock file (Windows only; EB must not overlap EA)."""
    lock = C.PAPER / "STORM_EA_full_only_mechanism_20261007" / "logs" / "ea_runner.lock"
    if os.name != "nt" or not lock.is_file():
        return False
    try:
        with open(lock, "a"):
            return False
    except PermissionError:
        return True


def tool_hashes():
    return {name: ec.sha256(HERE / name)
            for name in ("eb_manifest.json", "eb_common.py", "run_eb.py", "analyze_eb.py")}


def load_gate(path):
    path = Path(path)
    if not path.is_file():
        raise SystemExit("smoke gate missing: " + str(path))
    gate = json.loads(path.read_text(encoding="utf-8"))
    if gate.get("pass") is not True:
        raise SystemExit("smoke gate is not PASS: " + str(path))
    if gate.get("tool_sha256") != tool_hashes():
        raise SystemExit("EB files changed after the smoke gate; run the smoke step again")
    return gate


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("plan", "prepare", "smoke", "full", "dryrun"))
    parser.add_argument("--runtime-dir", default=str(C.DEFAULT_RUNTIME))
    parser.add_argument("--accuracy-gate", default=str(C.DEFAULT_ACCURACY_GATE))
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--budget", type=float, default=None, help="dryrun only")
    parser.add_argument("--labels", default=None, help="dryrun only, comma separated")
    parser.add_argument("--seeds", type=int, default=None, help="dryrun only")
    args = parser.parse_args()

    if args.mode != "dryrun" and (args.budget or args.labels or args.seeds):
        raise SystemExit("--budget/--labels/--seeds are dryrun-only")
    C.verify_e9_reference()
    workers = C.RUNS["workers"] if args.workers is None else args.workers
    if args.mode in ("smoke", "full") and workers != C.RUNS["workers"]:
        raise SystemExit("workers are fixed at %d for %s" % (C.RUNS["workers"], args.mode))
    budget = C.RUNS["budget_s"] if args.mode != "dryrun" else float(args.budget or 60.0)
    if args.mode == "smoke":
        labels, seeds = tuple(C.RUNS["smoke_labels"]), (1,)
    elif args.mode == "dryrun":
        labels = tuple(args.labels.split(",")) if args.labels else ("prob_24",)
        seeds = tuple(range(1, (args.seeds or 1) + 1))
    else:
        labels, seeds = C.LABELS, tuple(range(1, C.RUNS["seeds"] + 1))
    for label in labels:
        if label not in C.INSTANCES:
            raise SystemExit("unknown label " + label)
    planned = len(labels) * len(seeds) * len(C.ARMS)
    print("EB %s: instances=%d seeds=%d arms=%d runs=%d workers=%d budget=%.0f" %
          (args.mode, len(labels), len(seeds), len(C.ARMS), planned, workers, budget), flush=True)
    if args.mode == "plan":
        for label in labels[:4]:
            print("  %s seed1 order: %s" % (label, " > ".join(C.order(label, 1))))
        return

    fl, paths = ec.load_fairness_runtime(args.runtime_dir)
    fl.HERE = str(C.E9_DIR)
    written = C.prepare_instances(paths)
    print("instances: %d checked, %d copied" % (len(C.LABELS), written), flush=True)
    if args.mode == "prepare":
        return
    if args.mode in ("smoke", "full"):
        if ea_running():
            raise SystemExit("EA is still running; start EB after EA has finished")
        print("sleep prevention: %s" % ("on" if keep_system_awake() else "unavailable"), flush=True)
    gate = json.loads(Path(args.accuracy_gate).read_text(encoding="utf-8"))
    if gate.get("status") != "PASS" or gate.get("all_three_scans_exact") is not True:
        raise SystemExit("targeted candidate-accuracy gate is not PASS")

    suite_name = C.suite_name(args.mode)
    results = C.results_dir(args.mode)
    blocks_path = C.block_dir(args.mode)
    output = results / ("%s.jsonl" % suite_name)
    smoke_gate_path = C.results_dir("smoke") / ("%s_gate.json" % C.SUITE_SMOKE)
    if args.mode == "full":
        load_gate(smoke_gate_path)
    tail = budget - 180.0
    fl.PROTO[suite_name] = (170.0 + tail, 174.0 + tail, 179.5 + tail, budget)
    results.mkdir(parents=True, exist_ok=True)
    existing = C.load_block_entries(blocks_path)
    violations = validate_entries(existing, suite_name, labels, seeds, budget, workers)
    if violations:
        raise SystemExit("existing output is not resumable:\n" + "\n".join(violations[:40]))
    materialize_jsonl(existing, output, labels, seeds)
    jobs = [(label, seed) for seed in seeds for label in labels if (label, seed) not in existing]
    print("existing_blocks=%d pending_blocks=%d" % (len(existing), len(jobs)), flush=True)

    meta_path = results / ("%s_run_meta.json" % suite_name)
    meta = {
        "suite": suite_name, "mode": args.mode, "labels": list(labels), "seeds": list(seeds),
        "workers": workers, "budget_s": budget, "arms": C.ARM_SPECS,
        "orders": [list(o) for o in C.ORDERS],
        "eb_tool_sha256": tool_hashes(),
        "e9_reference_sha256": C.MANIFEST["e9_reference"]["files_sha256"],
        "runtime_dir": str(Path(args.runtime_dir).resolve()),
        "environment": ec.environment_snapshot(),
        "accuracy_gate_sha256": ec.sha256(args.accuracy_gate),
        "started": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if args.mode == "full":
        meta["smoke_gate_sha256"] = ec.sha256(smoke_gate_path)
    frozen = ("suite", "labels", "seeds", "workers", "budget_s", "arms", "orders",
              "eb_tool_sha256", "e9_reference_sha256", "accuracy_gate_sha256",
              "smoke_gate_sha256")
    if meta_path.is_file():
        old = json.loads(meta_path.read_text(encoding="utf-8"))
        for field in frozen:
            if old.get(field) != meta.get(field):
                if args.mode == "smoke" and field == "eb_tool_sha256":
                    old.setdefault("tool_changes", []).append(
                        {"at": time.strftime("%Y-%m-%d %H:%M:%S"), field: meta[field]})
                    old[field] = meta[field]
                    continue
                hint = " (delete results_dryrun to start a new dry run)" if args.mode == "dryrun" else ""
                raise SystemExit("run metadata mismatch on resume: " + field + hint)
        old.setdefault("resumed", []).append(time.strftime("%Y-%m-%d %H:%M:%S"))
        ec.write_json(meta_path, old)
    else:
        ec.write_json(meta_path, meta)

    completed = sum(len(v) for v in existing.values())
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(run_block, fl, suite_name, label, seed, workers, budget):
                   (label, seed) for label, seed in jobs}
        for future in concurrent.futures.as_completed(futures):
            label, seed = futures[future]
            try:
                entries = future.result()
            except Exception as exc:
                entries = []
                for position, arm in enumerate(C.order(label, seed), 1):
                    row = {"ok": False, "suite": suite_name, "instance": label + ".json",
                           "arm": arm, "seed": seed, "stage": "block-exception",
                           "err": "%s: %s" % (type(exc).__name__, exc),
                           "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
                    entries.append({"row": stamp_row(row, suite_name, label, arm, seed, position,
                                                     workers, budget, None),
                                    "solution": None})
            C.write_json_atomic(C.block_file(blocks_path, label, seed), entries)
            existing[(label, seed)] = entries
            materialize_jsonl(existing, output, labels, seeds)
            completed += len(entries)
            status = ", ".join("%s:%s" % (e["row"]["arm"].split("_")[0], "ok" if e["row"].get("ok") else "FAIL")
                               for e in entries)
            print("[%s] [%d/%d] %s seed=%d %s" % (time.strftime("%m-%d %H:%M"), completed,
                                                   planned, label, seed, status), flush=True)

    final = C.load_block_entries(blocks_path)
    violations = validate_entries(final, suite_name, labels, seeds, budget, workers)
    materialize_jsonl(final, output, labels, seeds)
    if violations:
        raise SystemExit("ledger validation failed:\n" + "\n".join(violations[:40]))
    rows = [e["row"] for entries in final.values() for e in entries]
    if len(rows) != planned:
        return
    completion = {
        "complete": True, "suite": suite_name, "runs": len(rows), "blocks": len(final),
        "failures": sum(r.get("ok") is not True for r in rows),
        "output_sha256": ec.sha256(output),
        "block_sha256": {p.name: ec.sha256(p) for p in sorted(Path(blocks_path).glob("*.json"))},
        "run_meta_sha256": ec.sha256(meta_path),
        "finished": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    ec.write_json(results / ("%s_completion.json" % suite_name), completion)
    print("complete: runs=%d failures=%d" % (len(rows), completion["failures"]), flush=True)
    if args.mode != "smoke":
        return

    if smoke_gate_path.is_file():
        try:
            load_gate(smoke_gate_path)
        except SystemExit:
            pass
        else:
            print("smoke gate PASS (existing gate kept) -> " + str(smoke_gate_path), flush=True)
            return
    failures = [r for r in rows if r.get("ok") is not True]
    gate = {
        "pass": not failures, "suite": suite_name,
        "criterion": "every smoke run (including the largest instance) checker-accepted with its schedule kept",
        "tool_sha256": tool_hashes(),
        "source_completion_sha256": ec.sha256(results / ("%s_completion.json" % suite_name)),
        "runs": [{"label": r.get("label"), "arm": r.get("arm"), "ok": r.get("ok"),
                  "total_s": r.get("total_s"), "peak_rss_mb": r.get("peak_rss_mb"),
                  "time_to_first_incumbent_s": r.get("time_to_first_incumbent_s"),
                  "stage": r.get("stage"), "err": r.get("err")} for r in rows],
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    ec.write_json(smoke_gate_path, gate)
    if not gate["pass"]:
        raise SystemExit("EB smoke gate FAILED; see " + str(smoke_gate_path))
    print("smoke gate PASS -> " + str(smoke_gate_path), flush=True)


if __name__ == "__main__":
    main()
