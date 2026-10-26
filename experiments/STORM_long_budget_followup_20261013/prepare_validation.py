"""Prepare and, only on explicit later invocation, run additional STORM validation.

This wrapper reuses EB run/ledger validation and E9 search/checker wrappers.
It never edits the original E9/EB packages. plan/check do not optimize or generate data.
The supplied design is a draft until freeze is called; no external registration is implied.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
PAPER = HERE.parents[2]
ROOT = PAPER.parent
DESIGN_PATH = HERE / "design.json"
PROTOCOL_PATH = PAPER / "STORM_추가검증_실행계획_v45.md"
LOCK_PATH = HERE / "DESIGN_LOCK.json"
DATA_PATH = HERE / "DATA_LOCK.json"
EB = PAPER / "STORM_EB_broad_complete_config_20261007"
E9 = PAPER / "STORM_E9_unified_depth_checking_20261001"
RUNTIME = ROOT / "scratch/fairness_D_v43_smoke_runtime/instance_generator/bitpack_ablation_20260904"
ARM_SPECS = {
    "K2_packed": {"transform": "k2", "scan_backend": "packed"},
    "Full_packed": {"transform": "none", "scan_backend": "packed"},
}
ALLOWED_BUDGETS = (180, 600)


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def put_new(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S %z")


def production_environment(design):
    code = ("import json,platform,importlib.metadata as m; "
            "print(json.dumps(dict(python_version=platform.python_version(), "
            "numpy=m.version('numpy'),numba=m.version('numba'),shapely=m.version('shapely'))))")
    actual = json.loads(subprocess.check_output([design["production_python"], "-B", "-c", code], text=True, timeout=30))
    if actual != design["expected_environment"]:
        raise SystemExit("Production environment differs from design: " + repr(actual))
    return actual


def sources():
    files = [DESIGN_PATH, Path(__file__), HERE / "analyze_validation.py",
             HERE / "check_adapter_readonly.py", PROTOCOL_PATH]
    files += [EB / name for name in ("run_eb.py", "eb_common.py", "eb_manifest.json", "analyze_eb.py")]
    files += [E9 / name for name in ("e9_manifest.json", "fair_search_one.py", "fair_check_one.py", "transforms.py")]
    files += [RUNTIME / "fairness_local.py"]
    files += [PAPER / "STORM_E2_E4_experiment_package_v1_20260904/experiment_common.py"]
    files += [PAPER / "STORM_matched_cellwise_kernel_20260909/targeted_candidate_accuracy.json"]
    return {str(p): digest(p) for p in files}


def dependencies():
    sys.path.insert(0, str(EB))
    import eb_common as C
    import run_eb as runner
    return C, runner


def long_items(design):
    manifest = read(E9 / "e9_manifest.json")
    benchmark = RUNTIME.parent / "benchmark/klevel_ext"
    reps = design["long_budget"]["extension_replicates"]
    items = []
    for label, sha in manifest["instances"].items():
        if int(label.rsplit("_s", 1)[1]) in reps:
            items.append({"label": label, "set": "extension", "geometry": "changed",
                          "stratum": label.rsplit("_s", 1)[0], "sha256": sha,
                          "source_path": str(benchmark / (label + ".json"))})
    strata = {item["stratum"] for item in items}
    if reps != [1, 2, 3] or len(items) != 24 or len(strata) != 8:
        raise SystemExit("The reduced design requires 24 extension instances: eight strata, replicates 1-3")
    return items


def validate_request(design, suite, budget):
    # Reject removed suites/budgets before reading locks or setting up production.
    if suite != "long":
        raise SystemExit("Only the long extension suite is supported")
    cfg = design["long_budget"]
    if (cfg["budgets_s"] != list(ALLOWED_BUDGETS) or cfg["arms"] != list(ARM_SPECS)
            or cfg["solver_seeds"] != 5):
        raise SystemExit("The reduced design requires two packed arms, five seeds, and 180/600 seconds")
    if budget not in ALLOWED_BUDGETS:
        raise SystemExit("Only 180 and 600 second budgets are supported")
    return cfg


def plan(design):
    items = long_items(design)
    lcfg = validate_request(design, "long", design["long_budget"]["primary_budget_s"])
    long_hours = len(items) * lcfg["solver_seeds"] * len(lcfg["arms"]) * sum(lcfg["budgets_s"]) / 3600
    smoke_hours = 2 * len(lcfg["arms"]) * sum(lcfg["budgets_s"]) / 3600
    result = {
        "status": "LOCALLY_LOCKED" if LOCK_PATH.exists() else design["status"],
        "long_budget": {"instances": len(items), "extension": sum(i["set"] == "extension" for i in items),
                        "runs": len(items) * lcfg["solver_seeds"] * len(lcfg["arms"]) * len(lcfg["budgets_s"]),
                        "allocated_cpu_hours": long_hours, "labels": [i["label"] for i in items]},
        "smoke": {"labels": [items[0]["label"], items[-1]["label"]], "solver_seeds": [1],
                  "runs": 2 * len(lcfg["arms"]) * len(lcfg["budgets_s"]),
                  "allocated_cpu_hours": smoke_hours},
        "allocated_cpu_hours_total": long_hours,
        "ideal_production_wall_hours_at_six_workers": long_hours / design["workers"],
        "note": "Budget-slot estimates, not measured CPU time. Production total excludes the separate smoke allowance and overhead. No solver or generator was called."
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


def check(design):
    validate_request(design, "long", design["long_budget"]["primary_budget_s"])
    C, _ = dependencies()
    C.verify_e9_reference()
    fl, _ = C.ec.load_fairness_runtime(RUNTIME)
    bad = [item["label"] for item in long_items(design)
           if not Path(item["source_path"]).is_file() or digest(item["source_path"]) != item["sha256"]]
    if bad:
        raise SystemExit("Source instance mismatch: " + ", ".join(bad))
    if not Path(design["production_python"]).is_file():
        raise SystemExit("Production Python not found")
    environment = production_environment(design)
    gate = read(C.DEFAULT_ACCURACY_GATE)
    if gate.get("status") != "PASS" or gate.get("all_three_scans_exact") is not True:
        raise SystemExit("Accuracy gate is not exact")
    report = {"status": "PASS_READ_ONLY", "expected_build": C.BUILD,
              "source_sha256": sources(), "production_python": design["production_python"],
              "production_environment": environment,
              "optimization_runs": 0, "generated_instances": 0,
              "note": "Checks hashes and imports runtime wrapper; does not call the solver."}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return report


def require_lock():
    if not LOCK_PATH.is_file():
        raise SystemExit("Run explicit freeze first; this draft is not locked")
    lock = read(LOCK_PATH)
    if lock["source_sha256"] != sources():
        raise SystemExit("Design or source changed after lock; use a new experiment directory/version")
    return lock


def freeze(design):
    if LOCK_PATH.exists() or DATA_PATH.exists() or (HERE / "runs").exists() or (HERE / "instances").exists():
        raise SystemExit("A lock or run folder exists; never overwrite a frozen protocol")
    report = check(design)
    report.update({"status": "LOCALLY_LOCKED_BEFORE_NEW_OUTCOMES", "locked_at": now(),
                   "external_preregistration": False})
    put_new(LOCK_PATH, report)
    print("Created local DESIGN_LOCK.json; no experiments run")


def prepare(design):
    require_lock()
    if DATA_PATH.exists():
        validate_data()
        print("Existing locked data verified; no files copied")
        return
    items = {"long": []}
    for item in long_items(design):
        target = HERE / "instances/long" / (item["label"] + ".json")
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.copyfile(item["source_path"], target)
        if digest(target) != item["sha256"]:
            raise SystemExit("Copied file mismatch: " + item["label"])
        items["long"].append(dict(item, file=str(target)))
    put_new(DATA_PATH, {"created_at": now(), "design_lock_sha256": digest(LOCK_PATH), "instances": items})
    print("Data prepared and locked; no optimization runs performed")


def validate_data():
    require_lock()
    data = read(DATA_PATH)
    if data["design_lock_sha256"] != digest(LOCK_PATH):
        raise SystemExit("Data lock does not match design lock")
    expected = [dict(item, file=str(HERE / "instances/long" / (item["label"] + ".json")))
                for item in long_items(read(DESIGN_PATH))]
    if data["instances"] != {"long": expected}:
        raise SystemExit("Data lock must contain exactly the 24 selected extension instances")
    for values in data["instances"].values():
        for item in values:
            if digest(item["file"]) != item["sha256"]:
                raise SystemExit("Data checksum mismatch: " + item["label"])
    return data


def configure(design, suite, budget):
    cfg = validate_request(design, suite, budget)
    data = validate_data()
    production_environment(design)
    C, runner = dependencies()
    C.HERE = HERE / "runs" / f"{suite}_{budget}"
    runner.HERE = C.HERE
    C.INSTANCES = {i["label"]: i for i in data["instances"][suite]}
    C.LABELS = tuple(C.INSTANCES)
    C.ARM_SPECS = {arm: ARM_SPECS[arm] for arm in cfg["arms"]}
    C.ARMS = tuple(C.ARM_SPECS)
    C.ORDERS = (C.ARMS, tuple(reversed(C.ARMS)))
    # Smoke uses separate solver seed 1 records and separate suite paths.
    smoke_labels = [C.LABELS[0], C.LABELS[-1]]
    C.RUNS = {"workers": design["workers"], "seeds": cfg["solver_seeds"], "budget_s": float(budget),
              "smoke_labels": smoke_labels}
    C.SUITE_MAIN = f"v45_{suite}_{budget}"
    C.SUITE_SMOKE = C.SUITE_MAIN + "_smoke"
    C.SUITE_DRYRUN = C.SUITE_MAIN + "_dryrun"
    C.instance_path = lambda label: Path(C.INSTANCES[label]["file"])
    C.prepare_instances = lambda paths: (validate_data() and 0)
    # Preserve EB ledger/gate behavior while also binding it to this design and adapter.
    runner.tool_hashes = lambda: dict(sources(), design_lock=digest(LOCK_PATH), data_lock=digest(DATA_PATH))
    return C, runner


@contextlib.contextmanager
def exclusive_execution():
    # The file remains as provenance; the OS lock is released on process exit/crash.
    if os.name != "nt":
        raise SystemExit("The supplied execution adapter is for the recorded Windows runtime")
    import msvcrt
    path = HERE / "execution.lock"
    with path.open("a+b") as stream:
        stream.seek(0)
        if path.stat().st_size == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise SystemExit("Another v45 experiment is running; run suites sequentially")
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("mode", choices=["plan", "check", "freeze", "prepare", "smoke", "full"])
    ap.add_argument("--suite", choices=["long"])
    ap.add_argument("--budget", type=int, choices=ALLOWED_BUDGETS)
    args = ap.parse_args()
    design = read(DESIGN_PATH)
    if args.mode in ("plan", "check", "freeze", "prepare"):
        if args.suite or args.budget:
            ap.error("--suite and --budget are used only with smoke/full")
        return globals()[args.mode](design)
    if not args.suite or not args.budget:
        ap.error("smoke/full require --suite and --budget")
    validate_request(design, args.suite, args.budget)
    if Path(sys.executable).resolve() != Path(design["production_python"]).resolve():
        raise SystemExit("Use production_python from design.json to preserve the E9/EB environment")
    C, runner = configure(design, args.suite, args.budget)
    with exclusive_execution():
        sys.argv = [str(EB / "run_eb.py"), args.mode, "--runtime-dir", str(RUNTIME)]
        runner.main()


if __name__ == "__main__":
    main()
