#!/usr/bin/env python3
"""Shared definitions for EB (see protocol_EB.md).

EB reuses the E9 runtime, search wrapper, checker wrapper, and execution settings without
changing them.  This module loads the EB manifest, checks the E9 reference files, points the
shared experiment helpers (experiment_common.py of the E2/E4 package) at the E9 manifest as
run_e9.py does, prepares the 104 instance files, and runs one arm.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PAPER = HERE.parent
OGC_ROOT = PAPER.parent
E9_DIR = PAPER / "STORM_E9_unified_depth_checking_20261001"
BASE_PACKAGE = PAPER / "STORM_E2_E4_experiment_package_v1_20260904"
DEFAULT_RUNTIME = Path(
    r"C:\Users\USER\Desktop\OGC 2026\scratch\fairness_D_v43_smoke_runtime"
    r"\instance_generator\bitpack_ablation_20260904"
)
DEFAULT_ACCURACY_GATE = (PAPER / "STORM_matched_cellwise_kernel_20260909" /
                         "targeted_candidate_accuracy.json")

MANIFEST_PATH = HERE / "eb_manifest.json"
MANIFEST = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))

sys.path.insert(0, str(BASE_PACKAGE))
import experiment_common as ec  # noqa: E402

E9_MANIFEST_PATH = E9_DIR / "e9_manifest.json"
E9_MANIFEST = json.loads(E9_MANIFEST_PATH.read_text(encoding="utf-8"))
ec.MANIFEST = E9_MANIFEST
ec.MANIFEST_PATH = E9_MANIFEST_PATH
ec.INSTANCES = tuple(E9_MANIFEST["instances"])

RUNS = MANIFEST["runs"]
ANALYSIS = MANIFEST["analysis"]
INSTANCES = {item["label"]: item for item in MANIFEST["instances"]}
LABELS = tuple(item["label"] for item in MANIFEST["instances"])
ARM_SPECS = dict(RUNS["arms"])
ARMS = tuple(ARM_SPECS)
ORDERS = tuple(tuple(row) for row in RUNS["williams4"])
EXECUTION = E9_MANIFEST["execution_overrides"]
BUILD = E9_MANIFEST["expected_build"]
BUILD_FIELDS = ("engine_sha", "checker_sha", "solver_md5", "checker_md5")
NUMERIC_FIELDS = ("objective", "objective_internal", "total_s", "iterations",
                  "feasibility_queries", "feasibility_scan_s", "cpu_s",
                  "peak_rss_mb", "time_to_first_incumbent_s")

SUITE_MAIN = RUNS["suite"]
SUITE_SMOKE = RUNS["smoke_suite"]
SUITE_DRYRUN = "eb_dryrun"

for _order in ORDERS:
    if sorted(_order) != sorted(ARMS):
        raise SystemExit("order rows must be permutations of the arms")


def verify_e9_reference():
    bad = []
    for name, digest in MANIFEST["e9_reference"]["files_sha256"].items():
        path = E9_DIR / name
        if not path.is_file() or ec.sha256(path) != digest:
            bad.append(name)
    if bad:
        raise SystemExit("E9 reference files missing or changed: " + ", ".join(bad))


def order(label, seed):
    return ORDERS[(LABELS.index(label) + seed - 1) % len(ORDERS)]


def sequence_index(label, seed):
    return (LABELS.index(label) + seed - 1) % len(ORDERS)


def representation_of(arm):
    return arm.split("_", 1)[0]


def instance_path(label):
    return HERE / INSTANCES[label]["file"]


def arm_config(fl, arm):
    spec = ARM_SPECS[arm]
    return {
        "solver_dir": fl.YR16,
        "transform": spec["transform"],
        "nest": bool(EXECUTION["nest"]),
        "res": int(EXECUTION["res"]),
        "overrides": dict(EXECUTION["overrides"]),
        "scan_backend": spec["scan_backend"],
    }


def results_dir(mode):
    return HERE / ("results_dryrun" if mode == "dryrun" else "results")


def suite_name(mode):
    return {"smoke": SUITE_SMOKE, "full": SUITE_MAIN, "dryrun": SUITE_DRYRUN}[mode]


def block_dir(mode):
    return results_dir(mode) / (suite_name(mode) + "_blocks")


def block_file(directory, label, seed):
    return Path(directory) / ("%s__seed%02d.json" % (label, seed))


def load_block_entries(directory):
    """{(label, seed): [entry x 4]} where entry = {"row": ..., "solution": ...}."""
    blocks = {}
    directory = Path(directory)
    if directory.is_dir():
        for path in sorted(directory.glob("*.json")):
            value = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(value, list) or len(value) != len(ARMS):
                raise SystemExit("invalid atomic block file: " + str(path))
            first = value[0].get("row", {})
            blocks[(first.get("label"), first.get("seed"))] = value
    return blocks


def write_json_atomic(path, value, indent=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as sink:
        json.dump(value, sink, ensure_ascii=False, indent=indent)
        sink.flush()
        os.fsync(sink.fileno())
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# instance files
# --------------------------------------------------------------------------
def prepare_instances(paths):
    """Copy the 104 instance files into instances/ and check every SHA-256.

    OGC instances come from the runtime's train folder; the generated sets from the
    benchmark zip files in OGC 2026/instance_generator.  Existing files are only checked.
    """
    problems, written = [], 0
    for label in LABELS:
        item = INSTANCES[label]
        target = instance_path(label)
        if not (target.is_file() and ec.sha256(target) == item["sha256"]):
            source = item["source"]
            if source["kind"] == "runtime_train":
                data = (Path(paths["root"]) / "train" / source["path"]).read_bytes()
            else:
                with zipfile.ZipFile(OGC_ROOT / source["zip"]) as archive:
                    data = archive.read(source["member"])
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".json.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, target)
            written += 1
        if ec.sha256(target) != item["sha256"]:
            problems.append(label)
    if problems:
        raise SystemExit("instance SHA-256 mismatch: " + ", ".join(problems))
    return written


# --------------------------------------------------------------------------
# one run: fairness_local.run_arm with the final schedule kept
# --------------------------------------------------------------------------
def run_arm_keep(fl, suite, inst, arm_name, arm_cfg, seed, keep):
    """fairness_local.run_arm, strict-deadline branch, with one addition.

    The sidecar written by the search process holds the final schedule, and the checker
    process evaluates exactly that file.  run_arm deletes it; here its schedule is copied
    into keep["solution"] first, in the finally clause, after total_s has been measured.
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
                keep['solution'] = json.load(stream).get('solution')
        except Exception as exc:
            keep['solution'] = None
            keep['sidecar_error'] = '%s: %s' % (type(exc).__name__, exc)
        for f in (jobfile, sidecar, errlog):
            try:
                os.unlink(f)
            except OSError:
                pass
