"""Recover the interrupted v45 600-second run without changing its scientific design.

The frozen adapter and EB/E9 sources remain untouched.  This recovery adapter only
replaces Windows file-persistence helpers at runtime, resumes from validated atomic
block files, and refuses analysis unless the final 240-run ledger is complete.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

import prepare_validation as P


HERE = Path(__file__).resolve().parent
LOCK = HERE / "RECOVERY_LOCK_v45.json"
READ_LOG = HERE / "RECOVERY_READ_v45.md"
ORIGINAL_FAILURE = HERE / "PIPELINE_FAILED.json"
ORIGINAL_LOG = HERE / "pipeline_v45.log"
RESUME_COMPLETE = HERE / "RECOVERY_RESUME_COMPLETE.json"
VERIFIED = HERE / "RECOVERY_VERIFIED.json"
PIPELINE_SCRIPT = HERE / "run_recovery_v45.ps1"
IO_TEST = HERE / "test_resume_v45_io.py"
EXPECTED_BLOCKS = 24 * 5
EXPECTED_RUNS = EXPECTED_BLOCKS * 2
INITIAL_BLOCKS = 27
INITIAL_RUNS = 54
INITIAL_SEED2_LABELS = (
    "X_d4_oH_r35_s1",
    "X_d4_oH_r35_s2",
    "X_d4_oH_r50_s1",
)
AUDITED_INITIAL_MANIFEST_SHA256 = (
    "90e3456bfcc6b340b07539c37e6e9d07817db280f9558af2b7cf0f2c0d6f0e8e"
)
AUDITED_MISSING_IDS_SHA256 = (
    "595e904a15bf7de94bae9a0ad8422474b6b16d67d379c3c5cd8b004b82704ad1"
)


def digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sequence_sha256(values) -> str:
    """Hash a newline-delimited ordered manifest, including its final newline."""
    payload = "".join(f"{value}\n" for value in values).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def block_manifest_sha256(paths) -> str:
    return sequence_sha256(f"{path.name}\t{digest(path)}" for path in sorted(paths))


def put_new(path: Path, value) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())


def retryable_windows_lock(exc: OSError) -> bool:
    return isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in {5, 32, 33}


def replace_with_retry(source: Path, target: Path, timeout_s: float, context: str) -> None:
    deadline = time.monotonic() + timeout_s
    delay = 0.10
    attempts = 0
    while True:
        attempts += 1
        try:
            os.replace(source, target)
            if attempts > 1:
                print(f"RECOVERY_IO replacement succeeded after {attempts} attempts: {context}", flush=True)
            return
        except OSError as exc:
            if not retryable_windows_lock(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 1.7, 2.0)


def unique_temp(target: Path) -> Path:
    return target.with_name(f".{target.name}.recovery-{os.getpid()}-{uuid.uuid4().hex}.tmp")


def write_json_atomic_retry(path, value, indent=None) -> None:
    """Drop-in replacement for EB atomic block writes with Windows-lock retries."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = unique_temp(target)
    try:
        with tmp.open("w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=indent)
            stream.flush()
            os.fsync(stream.fileno())
        replace_with_retry(tmp, target, 120.0, f"atomic JSON {target.name}")
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def materialize_jsonl_retry(blocks, output, labels, seeds) -> None:
    """Materialize the derived ledger while treating block JSON files as source of truth.

    A transient lock on an incomplete ledger is deferred so all already-running blocks
    can still be persisted.  Once every block exists, replacement is strict and must
    succeed before the EB completion artifact can be written.
    """
    target = Path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = unique_temp(target)
    complete = len(blocks) == len(labels) * len(seeds)
    try:
        with tmp.open("w", encoding="utf-8") as stream:
            for label in labels:
                for seed in seeds:
                    for entry in blocks.get((label, seed), []):
                        stream.write(json.dumps(entry["row"], ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        try:
            replace_with_retry(tmp, target, 120.0 if complete else 5.0,
                               f"{'final' if complete else 'intermediate'} ledger {target.name}")
        except OSError as exc:
            if complete or not retryable_windows_lock(exc):
                raise
            print(f"RECOVERY_IO deferred intermediate ledger update: {type(exc).__name__}: {exc}",
                  flush=True)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def configured():
    design = P.read(P.DESIGN_PATH)
    if Path(sys.executable).resolve() != Path(design["production_python"]).resolve():
        raise SystemExit("Use production_python from design.json")
    C, runner = P.configure(design, "long", 600)
    return design, C, runner


def validated_blocks(C, runner, design):
    blocks = C.load_block_entries(C.block_dir("full"))
    bad = runner.validate_entries(
        blocks,
        C.SUITE_MAIN,
        C.LABELS,
        tuple(range(1, design["long_budget"]["solver_seeds"] + 1)),
        600,
        design["workers"],
    )
    if bad:
        raise SystemExit("Existing 600-second block validation failed: " + repr(bad[:20]))
    rows = [entry["row"] for entries in blocks.values() for entry in entries]
    return blocks, rows


def expected_ids(C, design):
    seeds = range(1, design["long_budget"]["solver_seeds"] + 1)
    return {(label, seed) for label in C.LABELS for seed in seeds}


def expected_filenames(C, design):
    return {
        C.block_file(C.block_dir("full"), label, seed).name
        for label, seed in expected_ids(C, design)
    }


def audited_initial_ids(C):
    return {(label, 1) for label in C.LABELS} | {
        (label, 2) for label in INITIAL_SEED2_LABELS
    }


def audit_analysis_absence() -> None:
    paths = (
        HERE / "analysis" / "long_analysis.json",
        HERE / "analysis" / "long_instance_effects.csv",
        RESUME_COMPLETE,
        VERIFIED,
        HERE / "PIPELINE_RECOVERY_COMPLETE.json",
        HERE / "PIPELINE_RECOVERY_FAILED.json",
        HERE / "recovery_pipeline_v45.log",
    )
    present = [str(path) for path in paths if path.exists()]
    if present:
        raise SystemExit("Recovery outputs must be absent before locking: " + repr(present))


def audit() -> None:
    if LOCK.exists():
        raise SystemExit("Recovery lock already exists")
    if not ORIGINAL_FAILURE.is_file() or not ORIGINAL_LOG.is_file():
        raise SystemExit("Original failure evidence is missing")
    if not READ_LOG.is_file():
        raise SystemExit("Recovery read log is missing")
    design, C, runner = configured()
    results = C.results_dir("full")
    completion = results / f"{C.SUITE_MAIN}_completion.json"
    if completion.exists():
        raise SystemExit("600-second completion already exists; recovery is not applicable")
    blocks, rows = validated_blocks(C, runner, design)
    if len(blocks) != INITIAL_BLOCKS or len(rows) != INITIAL_RUNS:
        raise SystemExit(f"Expected the audited 27 blocks/54 runs, found {len(blocks)}/{len(rows)}")
    if set(blocks) != audited_initial_ids(C):
        raise SystemExit("The initial block identities differ from the independently audited set")
    initial_paths = sorted(C.block_dir("full").glob("*.json"))
    initial_names = {path.name for path in initial_paths}
    expected_initial_names = {
        C.block_file(C.block_dir("full"), label, seed).name
        for label, seed in audited_initial_ids(C)
    }
    if initial_names != expected_initial_names:
        raise SystemExit("The initial block filenames differ from the independently audited set")
    initial_manifest = block_manifest_sha256(initial_paths)
    if initial_manifest != AUDITED_INITIAL_MANIFEST_SHA256:
        raise SystemExit("The initial block manifest differs from the independent audit")
    audit_analysis_absence()
    output = results / f"{C.SUITE_MAIN}.jsonl"
    stale_tmp = output.with_suffix(output.suffix + ".tmp")
    run_meta = results / f"{C.SUITE_MAIN}_run_meta.json"
    if not output.is_file() or not stale_tmp.is_file():
        raise SystemExit("Interrupted final and temporary ledgers must both be preserved")
    if not run_meta.is_file():
        raise SystemExit("The original 600-second run metadata is missing")
    all_ids = [(label, seed) for label in C.LABELS for seed in range(1, 6)]
    missing_ids = [(label, seed) for label, seed in all_ids if (label, seed) not in blocks]
    if len(missing_ids) != EXPECTED_BLOCKS - INITIAL_BLOCKS:
        raise SystemExit("The fixed missing-block set is not the audited set of 93")
    missing_digest = sequence_sha256(f"{label}|{seed}" for label, seed in missing_ids)
    if missing_digest != AUDITED_MISSING_IDS_SHA256:
        raise SystemExit("The fixed missing-block identities differ from the independent audit")
    order_counts = {}
    for label, seed in missing_ids:
        key = " > ".join(C.order(label, seed))
        order_counts[key] = order_counts.get(key, 0) + 1
    lock = {
        "status": "LOCKED_RECOVERY_OF_IO_FAILURE_ONLY",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S %z"),
        "scientific_design_change": False,
        "instances": len(C.LABELS),
        "arms": list(C.ARMS),
        "seeds": list(range(1, design["long_budget"]["solver_seeds"] + 1)),
        "budget_s": 600,
        "expected_blocks": EXPECTED_BLOCKS,
        "expected_runs": EXPECTED_RUNS,
        "accepted_initial_blocks": len(blocks),
        "accepted_initial_runs": len(rows),
        "pending_blocks": EXPECTED_BLOCKS - len(blocks),
        "pending_runs": EXPECTED_RUNS - len(rows),
        "missing_block_ids": [f"{label}|{seed}" for label, seed in missing_ids],
        "missing_block_ids_sha256": missing_digest,
        "missing_order_counts": order_counts,
        "selection_basis": (
            "Missing identities are fixed solely by absent atomic block files; "
            "the earlier unpersisted outcomes were unobserved and unselected."
        ),
        "resume_command": (
            "C:/Users/USER/miniconda3/python.exe -B resume_v45.py run"
        ),
        "resume_adapter_sha256": digest(Path(__file__)),
        "recovery_pipeline_sha256": digest(PIPELINE_SCRIPT),
        "recovery_io_test_sha256": digest(IO_TEST),
        "recovery_read_sha256": digest(READ_LOG),
        "design_lock_sha256": digest(P.LOCK_PATH),
        "data_lock_sha256": digest(P.DATA_PATH),
        "original_failure_sha256": digest(ORIGINAL_FAILURE),
        "original_pipeline_log_sha256": digest(ORIGINAL_LOG),
        "interrupted_ledger_sha256": digest(output),
        "interrupted_tmp_ledger_sha256": digest(stale_tmp),
        "original_run_meta_sha256": digest(run_meta),
        "original_run_meta_tool_sha256": load_json(run_meta).get("eb_tool_sha256"),
        "initial_block_sha256": {
            path.name: digest(path) for path in initial_paths
        },
        "initial_block_manifest_sha256": initial_manifest,
        "analysis_outputs_absent_before_resume": True,
        "acceptance_gate": (
            "120 validated paired blocks, 240 rows, zero identity/hash violations, "
            "ledger/completion/block hashes consistent, then prespecified analysis"
        ),
    }
    put_new(LOCK, lock)
    print(json.dumps({
        "status": "PASS_RECOVERY_AUDIT",
        "accepted_blocks": len(blocks),
        "accepted_runs": len(rows),
        "pending_blocks": lock["pending_blocks"],
        "pending_runs": lock["pending_runs"],
        "optimization_runs": 0,
    }, ensure_ascii=False))


def require_recovery_lock(C) -> dict:
    if not LOCK.is_file():
        raise SystemExit("Run recovery audit before resume")
    lock = load_json(LOCK)
    if lock.get("resume_adapter_sha256") != digest(Path(__file__)):
        raise SystemExit("Recovery adapter changed after recovery lock")
    if lock.get("design_lock_sha256") != digest(P.LOCK_PATH):
        raise SystemExit("Design lock changed after recovery lock")
    if lock.get("data_lock_sha256") != digest(P.DATA_PATH):
        raise SystemExit("Data lock changed after recovery lock")
    if lock.get("original_failure_sha256") != digest(ORIGINAL_FAILURE):
        raise SystemExit("Original failure evidence changed")
    if lock.get("original_pipeline_log_sha256") != digest(ORIGINAL_LOG):
        raise SystemExit("Original pipeline log changed")
    if lock.get("recovery_pipeline_sha256") != digest(PIPELINE_SCRIPT):
        raise SystemExit("Recovery pipeline changed after recovery lock")
    if lock.get("recovery_io_test_sha256") != digest(IO_TEST):
        raise SystemExit("Recovery I/O test changed after recovery lock")
    if lock.get("recovery_read_sha256") != digest(READ_LOG):
        raise SystemExit("Recovery read record changed after recovery lock")
    if lock.get("initial_block_manifest_sha256") != AUDITED_INITIAL_MANIFEST_SHA256:
        raise SystemExit("Recovery lock has the wrong initial block manifest")
    if lock.get("missing_block_ids_sha256") != AUDITED_MISSING_IDS_SHA256:
        raise SystemExit("Recovery lock has the wrong missing-block manifest")
    run_meta = C.results_dir("full") / f"{C.SUITE_MAIN}_run_meta.json"
    if load_json(run_meta).get("eb_tool_sha256") != lock.get("original_run_meta_tool_sha256"):
        raise SystemExit("Run metadata tool identity changed")
    for name, expected in lock["initial_block_sha256"].items():
        path = C.block_dir("full") / name
        if not path.is_file() or digest(path) != expected:
            raise SystemExit("An accepted initial block changed: " + name)
    return lock


def official_checker_replay(C, blocks) -> dict:
    """Freshly replay every successful stored schedule with the fixed official checker."""
    fl, _ = C.ec.load_fairness_runtime(P.RUNTIME)
    checker_wrapper = P.E9 / "fair_check_one.py"
    checker_path = Path(fl.REFEREE) / "utils.py"
    checked = 0
    terminal_failures = 0
    for (label, seed), entries in sorted(blocks.items()):
        for entry in entries:
            row = entry["row"]
            if row.get("ok") is not True:
                terminal_failures += 1
                continue
            sidecar = None
            jobfile = None
            try:
                with tempfile.NamedTemporaryFile(
                        mode="w", suffix=".recovery.side.json", encoding="utf-8",
                        delete=False) as stream:
                    json.dump({"solution": entry.get("solution")}, stream, ensure_ascii=True)
                    sidecar = Path(stream.name)
                with tempfile.NamedTemporaryFile(
                        mode="w", suffix=".recovery.job.json", encoding="utf-8",
                        delete=False) as stream:
                    json.dump({
                        "instance": str(C.instance_path(label)),
                        "sidecar": str(sidecar),
                        "referee_dir": str(fl.REFEREE),
                    }, stream, ensure_ascii=True)
                    jobfile = Path(stream.name)
                replay = subprocess.run(
                    [sys.executable, str(checker_wrapper), str(jobfile)],
                    capture_output=True, text=True, timeout=60, check=False,
                )
                ident = (label, seed, row.get("arm"))
                if replay.returncode != 0:
                    raise SystemExit("Fresh official checker crashed " + repr(ident))
                try:
                    result = json.loads(replay.stdout.strip().splitlines()[-1])
                except Exception as exc:
                    raise SystemExit(
                        "Fresh official checker returned invalid output " + repr(ident)
                    ) from exc
                feasible = bool(result.get("feasible", result.get("is_feasible")))
                if result.get("ok") is not True or not feasible:
                    raise SystemExit("Fresh official-checker replay rejected " + repr(ident))
                objective = float(result.get("objective"))
                if abs(objective - float(row["objective"])) > 1e-9:
                    raise SystemExit("Fresh official-checker objective mismatch " + repr(ident))
                for field in ("obj1", "obj2", "obj3"):
                    recorded, replayed = row.get(field), result.get(field)
                    if recorded is None and replayed is None:
                        continue
                    if (recorded is None or replayed is None
                            or abs(float(recorded) - float(replayed)) > 1e-9):
                        raise SystemExit(f"Fresh official-checker {field} mismatch " + repr(ident))
                checked += 1
            finally:
                for path in (sidecar, jobfile):
                    if path is not None:
                        try:
                            path.unlink()
                        except OSError:
                            pass
    return {
        "successful_schedules_replayed": checked,
        "terminal_failure_rows_without_schedule_replay": terminal_failures,
        "checker_wrapper_sha256": digest(checker_wrapper),
        "checker_sha256": digest(checker_path),
        "checker_build_sha": C.BUILD.get("checker_sha"),
    }


def verify_completed_suite(design, C, runner) -> dict:
    blocks, rows = validated_blocks(C, runner, design)
    if len(blocks) != EXPECTED_BLOCKS or len(rows) != EXPECTED_RUNS:
        raise SystemExit(f"Recovery incomplete: {len(blocks)} blocks, {len(rows)} runs")
    if set(blocks) != expected_ids(C, design):
        raise SystemExit("Recovered block identities do not equal the locked design")
    actual_paths = sorted(C.block_dir("full").glob("*.json"))
    if {path.name for path in actual_paths} != expected_filenames(C, design):
        raise SystemExit("Recovered block filenames do not equal the locked design")
    row_ids = [(row.get("label"), row.get("seed"), row.get("arm")) for row in rows]
    if len(set(row_ids)) != EXPECTED_RUNS:
        raise SystemExit("Recovered rows do not have 240 unique label/seed/arm identities")
    results = C.results_dir("full")
    output = results / f"{C.SUITE_MAIN}.jsonl"
    completion_path = results / f"{C.SUITE_MAIN}_completion.json"
    run_meta_path = results / f"{C.SUITE_MAIN}_run_meta.json"
    if not completion_path.is_file():
        raise SystemExit("600-second completion artifact is missing")
    completion = load_json(completion_path)
    if (completion.get("complete") is not True or completion.get("runs") != EXPECTED_RUNS
            or completion.get("blocks") != EXPECTED_BLOCKS):
        raise SystemExit("600-second completion artifact is not complete")
    if digest(output) != completion.get("output_sha256"):
        raise SystemExit("600-second ledger hash mismatch")
    if digest(run_meta_path) != completion.get("run_meta_sha256"):
        raise SystemExit("600-second run metadata hash mismatch")
    run_meta = load_json(run_meta_path)
    if run_meta.get("eb_tool_sha256") != runner.tool_hashes():
        raise SystemExit("600-second run metadata no longer matches the frozen tools/design")
    actual_block_hashes = {path.name: digest(path) for path in actual_paths}
    if actual_block_hashes != completion.get("block_sha256"):
        raise SystemExit("600-second block hash map mismatch")
    ledger_rows = sum(1 for line in output.read_text(encoding="utf-8").splitlines() if line.strip())
    if ledger_rows != EXPECTED_RUNS:
        raise SystemExit(f"600-second ledger has {ledger_rows} rows, expected {EXPECTED_RUNS}")
    actual_ledger = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines() if line.strip()]
    expected_ledger = []
    for label in C.LABELS:
        for seed in range(1, design["long_budget"]["solver_seeds"] + 1):
            expected_ledger.extend(entry["row"] for entry in blocks[(label, seed)])
    if actual_ledger != expected_ledger:
        raise SystemExit("600-second ledger is not the exact materialization of the atomic blocks")
    actual_failures = sum(row.get("ok") is not True for row in rows)
    if completion.get("failures") != actual_failures:
        raise SystemExit("600-second completion failure count mismatch")
    replay = official_checker_replay(C, blocks)
    return {
        "blocks": len(blocks),
        "runs": len(rows),
        "failures": completion.get("failures"),
        "ledger_sha256": digest(output),
        "completion_sha256": digest(completion_path),
        "run_meta_sha256": digest(run_meta_path),
        "block_sha256": actual_block_hashes,
        "official_checker_replay": replay,
    }


def run() -> None:
    if RESUME_COMPLETE.exists():
        raise SystemExit("Recovery resume is already complete")
    with P.exclusive_execution():
        design, C, runner = configured()
        lock = require_recovery_lock(C)
        blocks, rows = validated_blocks(C, runner, design)
        if len(blocks) < lock["accepted_initial_blocks"] or len(rows) < lock["accepted_initial_runs"]:
            raise SystemExit("Validated recovery state regressed")
        current = set(blocks)
        initial = audited_initial_ids(C)
        locked_missing = {
            (value.rsplit("|", 1)[0], int(value.rsplit("|", 1)[1]))
            for value in lock["missing_block_ids"]
        }
        if not initial.issubset(current) or not (current - initial).issubset(locked_missing):
            raise SystemExit("Recovery state contains identities outside the locked resume set")
        pending = expected_ids(C, design) - current
        if not pending.issubset(locked_missing):
            raise SystemExit("Pending identities differ from the locked resume set")
        print(f"RECOVERY_STATE existing_blocks={len(current)} pending_blocks={len(pending)}", flush=True)
        run_meta = C.results_dir("full") / f"{C.SUITE_MAIN}_run_meta.json"
        if len(blocks) == lock["accepted_initial_blocks"]:
            if digest(run_meta) != lock["original_run_meta_sha256"]:
                raise SystemExit("Original run metadata changed before the first recovery resume")
            output = C.results_dir("full") / f"{C.SUITE_MAIN}.jsonl"
            stale_tmp = output.with_suffix(output.suffix + ".tmp")
            if digest(output) != lock["interrupted_ledger_sha256"]:
                raise SystemExit("Interrupted ledger changed before the first recovery resume")
            if digest(stale_tmp) != lock["interrupted_tmp_ledger_sha256"]:
                raise SystemExit("Interrupted temporary ledger changed before the first recovery resume")
        C.write_json_atomic = write_json_atomic_retry
        runner.materialize_jsonl = materialize_jsonl_retry
        sys.argv = [str(P.EB / "run_eb.py"), "full", "--runtime-dir", str(P.RUNTIME)]
        runner.main()
        require_recovery_lock(C)
        verified = verify_completed_suite(design, C, runner)
    verified.update({
        "status": "RECOVERY_RESUME_COMPLETE",
        "completed_at": time.strftime("%Y-%m-%d %H:%M:%S %z"),
        "scientific_design_change": False,
        "resume_adapter_sha256": digest(Path(__file__)),
        "recovery_lock_sha256": digest(LOCK),
    })
    put_new(RESUME_COMPLETE, verified)
    print(json.dumps({
        "status": verified["status"], "blocks": verified["blocks"],
        "runs": verified["runs"], "failures": verified["failures"]
    }, ensure_ascii=False))


def verify() -> None:
    if VERIFIED.exists():
        raise SystemExit("Recovery verification already exists")
    design, C, runner = configured()
    lock = require_recovery_lock(C)
    suite = verify_completed_suite(design, C, runner)
    if not RESUME_COMPLETE.is_file():
        raise SystemExit("Recovery resume completion evidence is missing")
    resume_evidence = load_json(RESUME_COMPLETE)
    if (resume_evidence.get("status") != "RECOVERY_RESUME_COMPLETE"
            or resume_evidence.get("recovery_lock_sha256") != digest(LOCK)
            or resume_evidence.get("ledger_sha256") != suite["ledger_sha256"]
            or resume_evidence.get("completion_sha256") != suite["completion_sha256"]
            or resume_evidence.get("run_meta_sha256") != suite["run_meta_sha256"]
            or resume_evidence.get("block_sha256") != suite["block_sha256"]):
        raise SystemExit("Recovery resume evidence does not match the completed suite")
    analysis_json = HERE / "analysis" / "long_analysis.json"
    analysis_csv = HERE / "analysis" / "long_instance_effects.csv"
    if not analysis_json.is_file() or not analysis_csv.is_file():
        raise SystemExit("Prespecified analysis artifacts are missing")
    if (analysis_json.stat().st_mtime_ns <= RESUME_COMPLETE.stat().st_mtime_ns
            or analysis_csv.stat().st_mtime_ns <= RESUME_COMPLETE.stat().st_mtime_ns):
        raise SystemExit("Analysis artifacts do not postdate recovery completion")
    analysis = load_json(analysis_json)
    if analysis.get("design_lock_sha256") != digest(P.LOCK_PATH):
        raise SystemExit("Analysis design-lock identity mismatch")
    results = {int(item["budget_s"]): item for item in analysis.get("results", [])}
    if len(analysis.get("results", [])) != 2 or set(results) != {180, 600}:
        raise SystemExit("Analysis must contain exactly the 180- and 600-second results")
    if results[180].get("inference_role") != "descriptive_reference":
        raise SystemExit("180-second result is not marked descriptive")
    if results[600].get("inference_role") != "primary":
        raise SystemExit("600-second result is not marked primary")
    with analysis_csv.open("r", encoding="utf-8-sig", newline="") as stream:
        csv_rows = list(csv.DictReader(stream))
    def csv_value(value):
        return "" if value is None else str(value)

    expected_csv_rows = []
    for budget in (180, 600):
        result = results[budget]
        for item in result.get("per_instance", []):
            expected_csv_rows.append({
                "contrast": csv_value(result.get("contrast")),
                "label": csv_value(item.get("label")),
                "stratum": csv_value(item.get("stratum")),
                "set": csv_value(item.get("set")),
                "valid_seed_cells": csv_value(item.get("valid_seed_cells")),
                "failed_seed_cells": csv_value(item.get("failed_seed_cells")),
                "undefined_seed_cells": csv_value(item.get("undefined_seed_cells")),
                "included": csv_value(item.get("included")),
                "median_effect": csv_value(item.get("median_effect")),
            })
    if csv_rows != expected_csv_rows or len(csv_rows) != 48:
        raise SystemExit("Analysis CSV does not exactly match the JSON per-instance results")
    C180, _ = P.configure(design, "long", 180)
    results180 = C180.results_dir("full")
    completion180 = results180 / "v45_long_180_completion.json"
    ledger180 = results180 / "v45_long_180.jsonl"
    run_meta180 = results180 / "v45_long_180_run_meta.json"
    evidence = {
        "status": "RECOVERY_AND_ANALYSIS_VERIFIED",
        "verified_at": time.strftime("%Y-%m-%d %H:%M:%S %z"),
        "scientific_design_change": False,
        "suite": suite,
        "analysis_json_sha256": digest(analysis_json),
        "analysis_csv_sha256": digest(analysis_csv),
        "analysis_inputs": {
            "design_lock_sha256": digest(P.LOCK_PATH),
            "analyzer_sha256": digest(HERE / "analyze_validation.py"),
            "reference_180_completion_sha256": digest(completion180),
            "reference_180_ledger_sha256": digest(ledger180),
            "reference_180_run_meta_sha256": digest(run_meta180),
            "primary_600_completion_sha256": suite["completion_sha256"],
            "primary_600_ledger_sha256": suite["ledger_sha256"],
            "primary_600_run_meta_sha256": suite["run_meta_sha256"],
            "recovery_lock_sha256": digest(LOCK),
            "analysis_absent_before_resume": lock.get("analysis_outputs_absent_before_resume"),
        },
        "reference_180": {
            key: results[180].get(key) for key in
            ("n_instances", "median", "wins_ties_losses", "excluded_instances")
        },
        "primary_600": {
            key: results[600].get(key) for key in
            ("n_instances", "median", "wins_ties_losses", "bootstrap_95_ci",
             "exact_wilcoxon_two_sided_p", "wilcoxon_nonzero_n", "decision",
             "excluded_instances")
        },
        "interpretation": analysis.get("interpretation"),
    }
    put_new(VERIFIED, evidence)
    print(json.dumps(evidence, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("audit", "run", "verify"))
    args = parser.parse_args()
    globals()[args.mode]()


if __name__ == "__main__":
    main()
