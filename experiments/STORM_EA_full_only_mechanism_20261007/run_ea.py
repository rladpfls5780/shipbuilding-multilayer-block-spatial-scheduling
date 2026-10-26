#!/usr/bin/env python3
"""Run EA: rerun the E9 complete configuration (K2_packed and Full_packed) and keep every
final schedule, which E9 did not store.  Exploratory and post hoc; see protocol_EA.md.

Suites
  smoke  X_d4_oH_r35_s1 and X_d6_oH_r35_s1, seed 1, both arms (4 runs), followed by the
         analysis self-check (analyze_ea.self_check).  Creates results/ea_smoke180_gate.json.
  full   the 40 deep-stack extension instances, seeds 1-5, both arms (400 runs).
         One block = one (instance, seed); its two arms run consecutively in the order
         given by row (instance_index + seed - 1) mod 2 of the manifest.

Every run uses the E9 settings: frozen solver build, the E9 search and checker wrappers,
auxiliary compiled routines enabled, bit-packed scan, strict 180 s, six block workers.

usage
  python run_ea.py plan
  python run_ea.py smoke
  python run_ea.py full                (requires a PASS smoke gate made by the same files)
  python run_ea.py dryrun --budget 60 --labels X_d4_oH_r35_s1 --seeds 1 --workers 1
        (plumbing test only; writes to results_dryrun/, never creates gates)
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import ea_common as C
from ea_common import ec

HERE = C.HERE


# --------------------------------------------------------------------------
# one run: fairness_local.run_arm with the final schedule kept
# --------------------------------------------------------------------------
def run_arm_keep(fl, suite, inst, arm_name, arm_cfg, seed, keep):
    """fairness_local.run_arm, strict-deadline branch, with one addition.

    The sidecar written by the search process holds the final schedule, and the checker
    process evaluates exactly that file.  run_arm deletes it; here it is read into
    keep["sidecar"] first, in the finally clause, after total_s has been measured.
    Every other step (spawn, soft/hard deadlines, checker deadline, failure rows, row
    fields) is unchanged.  fl.HERE points to the E9 folder, so the E9 search wrapper runs.
    """
    fd, sidecar = tempfile.mkstemp(suffix='.side.json')
    os.close(fd)
    os.unlink(sidecar)
    job = dict(arm_cfg)
    job.update(instance=inst, seed=seed, referee_dir=fl.REFEREE,
               mode='d1', sidecar=sidecar)
    T0 = time.time()
    t_soft_rel, t_hard_rel, t_chk_rel, t_fin = fl.PROTO[suite]
    job['t_soft'] = T0 + t_soft_rel
    t_hard, t_check_end = T0 + t_hard_rel, T0 + t_chk_rel
    fd, jobfile = tempfile.mkstemp(suffix='.job.json')
    with os.fdopen(fd, 'w') as f:
        json.dump(job, f)

    killed = False
    errlog = jobfile + '.err'
    try:
        with open(errlog, 'w') as ef:
            p = subprocess.Popen(
                [sys.executable,
                 os.path.join(fl.HERE, 'fair_search_one.py'), jobfile],
                stdout=subprocess.DEVNULL, stderr=ef, text=True)
            try:
                p.wait(timeout=max(t_hard - time.time(), 0.1))
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
                killed = True
        search_end = time.time()

        try:
            side = json.load(open(sidecar))
        except Exception:
            err = open(errlog).read()[-400:] if os.path.exists(errlog) else ''
            return fl._fail_row(suite, inst, arm_name, seed,
                                'search produced no sidecar; ' + err,
                                {'stage': 'search-crash'})
        if side.get('solution') is None:
            return fl._fail_row(suite, inst, arm_name, seed,
                                'no incumbent before %s deadline'
                                % ('hard' if killed else 'soft'),
                                {'stage': 'construction',
                                 'search_wall_s': round(search_end - T0, 2),
                                 'status': 'killed' if killed else side['status']})

        rem = t_check_end - time.time()
        if rem < 0.3:
            return fl._fail_row(suite, inst, arm_name, seed,
                                'no time left for verification',
                                {'stage': 'verification-window',
                                 'search_wall_s': round(search_end - T0, 2)})
        c = subprocess.Popen([sys.executable,
                              os.path.join(fl.HERE, 'fair_check_one.py'), jobfile],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True)
        try:
            cout, cerr = c.communicate(timeout=rem)
        except subprocess.TimeoutExpired:
            c.kill()
            c.communicate()
            return fl._fail_row(suite, inst, arm_name, seed,
                                'verification did not finish by %.0fs deadline' % t_fin,
                                {'stage': 'verification-timeout',
                                 'search_wall_s': round(search_end - T0, 2)})
        try:
            chk = json.loads(cout.strip().splitlines()[-1])
        except Exception:
            return fl._fail_row(suite, inst, arm_name, seed,
                                'checker crashed: ' + (cerr or '')[-300:],
                                {'stage': 'checker'})
        if not chk.get('ok'):
            return fl._fail_row(suite, inst, arm_name, seed, chk.get('err', '?'))

        total_s = time.time() - T0
        diag = {'search_wall_s': round(search_end - T0, 2),
                'status': 'killed' if killed else side['status'],
                'feasibility_queries': side['feasibility_queries'],
                'total_s': round(total_s, 2)}
        if not chk['feasible']:
            return fl._fail_row(suite, inst, arm_name, seed,
                                'checker infeasible: ' + chk.get('violation', '?')[:200],
                                dict(diag, stage='infeasible'))
        if total_s > t_fin:
            return fl._fail_row(suite, inst, arm_name, seed,
                                'exceeded %.1fs total (deadline failure)' % t_fin,
                                dict(diag, stage='deadline'))
        events = side.get('events') or []
        ttfi = round(events[0][0], 2) if events else None
        ttb = None
        oi = side.get('objective_internal')
        if oi is not None:
            for t_rel, v in events:
                if v <= oi + 1e-9:
                    ttb = t_rel
                    break
        row = {
            'ok': True, 'suite': suite,
            'instance': os.path.basename(inst), 'arm': arm_name, 'seed': seed,
            'feasible': chk['feasible'], 'objective': chk['objective'],
            'obj1': chk.get('obj1'), 'obj2': chk.get('obj2'),
            'obj3': chk.get('obj3'), 'objective_internal': oi,
            'status': 'killed' if killed else side['status'],
            'search_wall_s': round(search_end - T0, 2),
            'spawn_overhead_s': round(side['t_proc0'] - T0, 2),
            'pre_s': side.get('pre_s'), 'cpu_s': side.get('cpu_s'),
            'peak_rss_mb': side.get('peak_rss_mb'),
            'check_s': chk.get('check_s'), 'total_s': round(total_s, 2),
            'iterations': side['iterations'],
            'feasibility_queries': side['feasibility_queries'],
            'cand_positions_found': side['cand_positions_found'],
            'scan_backend': side.get('scan_backend'),
            'feasibility_scan_s': side.get('feasibility_scan_s'),
            'time_to_first_incumbent_s': ttfi,
            'time_to_best_s': ttb, 'n_improvements': len(events),
            'transform': arm_cfg['transform'],
            'solver_md5': fl._md5(arm_cfg['solver_dir']),
            'checker_md5': fl._md5(fl.REFEREE, 'utils.py'),
            'engine_sha': fl._build_sha(arm_cfg['solver_dir']),
            'checker_sha': fl._build_sha(fl.REFEREE),
            'instance_sha': fl._sha256(inst),
            'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
        }
        if chk.get('violation'):
            row['violation'] = chk['violation']
        row['budget'] = t_fin
        return row
    finally:
        try:
            with open(sidecar) as stream:
                keep['sidecar'] = json.load(stream)
        except Exception as exc:
            keep['sidecar'] = None
            keep['sidecar_error'] = '%s: %s' % (type(exc).__name__, exc)
        for f in (jobfile, sidecar, errlog):
            try:
                os.unlink(f)
            except OSError:
                pass


# --------------------------------------------------------------------------
# rows and blocks
# --------------------------------------------------------------------------
def stamp_row(row, suite_name, label, arm, seed, position, workers, budget, side):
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
    solution = side.get("solution") if isinstance(side, dict) else None
    row.update({
        "label": label, "instance_requested": label + ".json",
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
    row.setdefault("instance_sha", C.INSTANCE_SHA[label])
    for field in C.BUILD_FIELDS:
        row.setdefault(field, C.BUILD[field])
    if row.get("ok") is not True:
        row["feasible"] = False
        row.setdefault("stage", "checker-or-runner")
        row.setdefault("err", "unspecified")
    return row


def run_block(fl, paths, suite_name, label, seed, workers, budget):
    path = Path(paths["benchmark"]) / (label + ".json")
    entries = []
    for position, arm in enumerate(C.order(label, seed), 1):
        keep = {}
        try:
            row = run_arm_keep(fl, suite_name, str(path), arm, C.arm_config(fl, arm), seed, keep)
        except Exception as exc:  # recorded, never retried
            row = {"ok": False, "suite": suite_name, "instance": label + ".json",
                   "arm": arm, "seed": seed, "stage": "runner-exception",
                   "err": "%s: %s" % (type(exc).__name__, exc),
                   "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
        side = keep.get("sidecar")
        row = stamp_row(row, suite_name, label, arm, seed, position, workers, budget, side)
        if keep.get("sidecar_error"):
            row["sidecar_error"] = keep["sidecar_error"]
        entries.append({"row": row, "sidecar": side})
    return entries


def validate_entries(blocks, suite_name, labels, seeds, budget, workers):
    """Resume and analysis share this check of the atomic block files."""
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
            row, side = entry["row"], entry.get("sidecar")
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
            if row.get("instance_sha") != C.INSTANCE_SHA.get(label):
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
                solution = side.get("solution") if isinstance(side, dict) else None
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


def tool_hashes():
    return {name: ec.sha256(HERE / name)
            for name in ("ea_manifest.json", "ea_common.py", "run_ea.py", "analyze_ea.py")}


def load_gate(path):
    path = Path(path)
    if not path.is_file():
        raise SystemExit("smoke gate missing: " + str(path))
    gate = json.loads(path.read_text(encoding="utf-8"))
    if gate.get("pass") is not True:
        raise SystemExit("smoke gate is not PASS: " + str(path))
    if gate.get("tool_sha256") != tool_hashes():
        raise SystemExit("EA files changed after the smoke gate; run the smoke step again")
    return gate


# --------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("plan", "smoke", "full", "dryrun"))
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
        labels = tuple(args.labels.split(",")) if args.labels else tuple(C.RUNS["smoke_labels"][:1])
        seeds = tuple(range(1, (args.seeds or 1) + 1))
    else:
        labels, seeds = C.LABELS, tuple(range(1, C.RUNS["seeds"] + 1))
    for label in labels:
        if label not in C.LABELS:
            raise SystemExit("unknown label " + label)
    planned = len(labels) * len(seeds) * len(C.ARMS)
    print("EA %s: instances=%d seeds=%d arms=%d runs=%d workers=%d budget=%.0f" %
          (args.mode, len(labels), len(seeds), len(C.ARMS), planned, workers, budget), flush=True)
    if args.mode == "plan":
        for label in labels[:3]:
            print("  %s seed1 order: %s" % (label, " > ".join(C.order(label, 1))))
        return

    if args.mode in ("smoke", "full"):
        print("sleep prevention: %s" % ("on" if keep_system_awake() else "unavailable"), flush=True)
    fl, paths = ec.load_fairness_runtime(args.runtime_dir)
    fl.HERE = str(C.E9_DIR)
    for label in labels:
        path = Path(paths["benchmark"]) / (label + ".json")
        if not path.is_file() or ec.sha256(path) != C.INSTANCE_SHA[label]:
            raise SystemExit("instance missing or changed: %s (%s)" % (label, path))
    gate = json.loads(Path(args.accuracy_gate).read_text(encoding="utf-8"))
    if gate.get("status") != "PASS" or gate.get("all_three_scans_exact") is not True:
        raise SystemExit("targeted candidate-accuracy gate is not PASS")

    suite_name = C.suite_name(args.mode)
    results = C.results_dir(args.mode)
    blocks_path = C.block_dir(args.mode)
    output = results / ("%s.jsonl" % suite_name)
    smoke_gate_path = C.results_dir("smoke") / ("%s_gate.json" % C.SUITE_SMOKE)
    if args.mode == "full":
        smoke_gate = load_gate(smoke_gate_path)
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
        "workers": workers, "budget_s": budget, "arms": list(C.ARMS),
        "orders": [list(o) for o in C.ORDERS],
        "ea_tool_sha256": tool_hashes(),
        "e9_reference_sha256": C.MANIFEST["e9_reference"]["files_sha256"],
        "runtime_dir": str(Path(args.runtime_dir).resolve()),
        "environment": ec.environment_snapshot(),
        "accuracy_gate_sha256": ec.sha256(args.accuracy_gate),
        "started": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if args.mode == "full":
        meta["smoke_gate_sha256"] = ec.sha256(smoke_gate_path)
    frozen = ("suite", "labels", "seeds", "workers", "budget_s", "arms", "orders",
              "ea_tool_sha256", "e9_reference_sha256", "accuracy_gate_sha256",
              "smoke_gate_sha256")
    if meta_path.is_file():
        old = json.loads(meta_path.read_text(encoding="utf-8"))
        for field in frozen:
            if old.get(field) != meta.get(field):
                if args.mode == "smoke" and field == "ea_tool_sha256":
                    # The smoke runs are kept; only the self-check is repeated with the new
                    # files, and the gate records which files it checked.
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
        futures = {pool.submit(run_block, fl, paths, suite_name, label, seed, workers, budget):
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
                                    "sidecar": None})
            C.write_json_atomic(C.block_file(blocks_path, label, seed), entries)
            existing[(label, seed)] = entries
            materialize_jsonl(existing, output, labels, seeds)
            completed += len(entries)
            status = ", ".join("%s:%s" % (e["row"]["arm"], "ok" if e["row"].get("ok") else "FAIL")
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
    import analyze_ea
    failures = [r for r in rows if r.get("ok") is not True]
    check = analyze_ea.self_check(final, args.runtime_dir) if not failures else {
        "pass": False, "problems": ["smoke run failed"]}
    gate = {
        "pass": (not failures) and check["pass"], "suite": suite_name,
        "criterion": ("every smoke run checker-accepted with its schedule kept, and the "
                      "analysis self-check passes (see protocol_EA.md)"),
        "self_check": check,
        "tool_sha256": tool_hashes(),
        "source_completion_sha256": ec.sha256(results / ("%s_completion.json" % suite_name)),
        "failures": [{"label": r.get("label"), "arm": r.get("arm"), "stage": r.get("stage"),
                      "err": r.get("err")} for r in failures],
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    ec.write_json(smoke_gate_path, gate)
    if not gate["pass"]:
        raise SystemExit("EA smoke gate FAILED; see " + str(smoke_gate_path))
    print("smoke gate PASS -> " + str(smoke_gate_path), flush=True)


if __name__ == "__main__":
    main()
