"""Auditable post-freeze recovery for the CORE240 independent verifier.

The completed CORE240 schedules and the frozen verifier remain byte-for-byte
unchanged.  Recovery only wraps the external official checker with an
in-memory numeric date-order view, then reuses the frozen verifier and frozen
analysis script.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import traceback


ROOT = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[key] = "1"
sys.path.insert(0, str(ROOT / "implementation"))

import analyze_core400 as analysis
import core400_experiment as quality
import freeze_core400 as frozen
import official_checker_order_adapter as order_adapter
import verify_core400_main as verifier
from campaign_config import CORE_ROWS


CORE = ROOT / "runs" / "TIME_QUALITY_20261116"
RECOVERY = CORE / "recovery"
SESSION = CORE / "verification" / "order_recovery_session.json"
VERIFY_MANIFEST = RECOVERY / "verifier_order_verification_manifest.json"
FINAL_MANIFEST = RECOVERY / "verifier_order_recovery_manifest.json"
RECEIPTS = ROOT / "pipeline_receipts"
RECEIPT14 = RECEIPTS / "14_SPEED_THEN_CORE240.json"
RECEIPT15 = RECEIPTS / "15_CORE240_VERIFIER_ORDER_RECOVERY.json"
RECEIPT16 = RECEIPTS / "16_CORE240_ANALYSIS_RECOVERY.json"
ARCHIVE = CORE / "verification_direct_patch_aborted_20261127"
LOCK = ROOT / "repair_pipeline.lock"
TEST = ROOT / "tests" / "test_postfreeze_order_adapter.py"
TEST_LOG = RECOVERY / "order_adapter_tests.log"
TEST_REPORT = RECOVERY / "order_adapter_test_report.json"

EXPECTED_FREEZE = "dea518902063e02ce46abaace94d67d83a539ddbf61d71e4e65c897a2557e1ea"
EXPECTED_MAIN_STATE = "d9767380dc5d2d8e3b06c231d2c5997e2a234f1ce41b152e2440b9e8a4290a20"
EXPECTED_RECEIPT14 = "7a49640bb086629e8f42711bcce901e35af4fc959b998ca72e3bef8c823a7809"
EXPECTED_VERIFIER = "77e374d53bdf71042a4e80fcb7e94163ba38287288cfe46b6809e3e0e3e6271e"


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def signed(path: Path) -> dict:
    value = quality.read_json(path)
    payload = dict(value)
    expected = payload.pop("payload_sha256", None)
    check(expected == quality.canonical_hash(payload), f"payload hash mismatch: {path}")
    return value


def immutable_json(path: Path, value: dict) -> dict:
    if path.exists():
        check(quality.read_json(path) == value, f"refuse to overwrite immutable recovery artifact: {path}")
    else:
        quality.atomic_json(path, value)
    return value


def sign(value: dict) -> dict:
    value = dict(value)
    value["payload_sha256"] = quality.canonical_hash(value)
    return value


def directory_binding(path: Path) -> dict:
    check(path.is_dir(), f"missing evidence directory: {path}")
    files = {
        item.relative_to(ROOT).as_posix(): quality.digest(item)
        for item in sorted(path.rglob("*")) if item.is_file()
    }
    return {"path": path.relative_to(ROOT).as_posix(), "file_count": len(files),
            "files_sha256": quality.canonical_hash(files)}


def solution_bindings(state: dict) -> dict[str, str]:
    bindings = {}
    for row in state["results"]:
        attempt = Path(row["attempt"])
        solution = attempt / "solution.json"
        check(solution.is_file(), f"missing adopted solution: {solution}")
        run_id = attempt.parent.name
        check(run_id not in bindings, f"duplicate adopted run ID: {run_id}")
        bindings[run_id] = quality.digest(solution)
    check(len(bindings) == CORE_ROWS, "expected 240 distinct adopted solutions")
    return bindings


def official_checker_binding() -> dict[str, str]:
    freeze = signed(CORE / "freeze_manifest.json")
    path = Path(freeze["official_checker_path"])
    check(path.is_file(), "frozen official checker is missing")
    current = quality.digest(path)
    check(current == freeze["official_checker_sha256"], "frozen official checker changed")
    return {"path": str(path), "sha256": current}


def identity() -> dict:
    checker = official_checker_binding()
    return {
        "freeze_manifest_sha256": quality.digest(CORE / "freeze_manifest.json"),
        "main_state_sha256": quality.digest(CORE / "main_controller_state.json"),
        "failed_receipt14_sha256": quality.digest(RECEIPT14),
        "frozen_verifier_sha256": quality.digest(ROOT / "verify_core400_main.py"),
        "adapter_sha256": quality.digest(ROOT / "official_checker_order_adapter.py"),
        "adapter_policy": order_adapter.POLICY,
        "controller_sha256": quality.digest(Path(__file__)),
        "adapter_test_sha256": quality.digest(TEST),
        "official_checker_path": checker["path"],
        "official_checker_sha256": checker["sha256"],
    }


def verify_fixed_boundary() -> tuple[dict, dict[str, str]]:
    check(quality.digest(CORE / "freeze_manifest.json") == EXPECTED_FREEZE, "CORE freeze changed")
    check(quality.digest(CORE / "main_controller_state.json") == EXPECTED_MAIN_STATE, "CORE main state changed")
    check(quality.digest(RECEIPT14) == EXPECTED_RECEIPT14, "preserved failed receipt 14 changed")
    check(quality.digest(ROOT / "verify_core400_main.py") == EXPECTED_VERIFIER, "frozen verifier changed")
    receipt14 = quality.read_json(RECEIPT14)
    check(receipt14.get("status") == "FAIL" and int(receipt14.get("exit_code", 0)) == 1,
          "receipt 14 no longer records the original failed boundary")
    frozen.verify_freeze()
    official_checker_binding()
    state = quality.read_json(CORE / "main_controller_state.json")
    check(state.get("state") == "MAIN_PASS" and len(state.get("results", [])) == CORE_ROWS,
          "CORE240 optimization results are not complete PASS")
    check(all(row.get("status") == "PASS" for row in state["results"]),
          "CORE240 contains a non-PASS adopted result")
    check(ARCHIVE.is_dir() and len(list(ARCHIVE.rglob("*.json"))) == 28,
          "aborted direct-patch verification archive is missing or changed")
    return state, solution_bindings(state)


def relevant_processes() -> list[dict]:
    import psutil
    ignored = {os.getpid(), *(parent.pid for parent in psutil.Process().parents())}
    names = {"repair_campaign.py", "continue_core400_pipeline.py", "verify_core400_main.py",
             "analyze_core400.py", "freeze_core400.py", "core400_main_scheduler.py",
             "core400_experiment.py", "d80_followon.py", "recover_core240_verifier_order.py"}
    found = []
    for process in psutil.process_iter(["pid", "name"]):
        if process.pid in ignored or "python" not in (process.info["name"] or "").lower():
            continue
        try:
            command = process.cmdline()
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            found.append({"pid": process.pid, "reason": "cannot inspect command line"})
            continue
        if {Path(item).name.lower() for item in command} & names:
            found.append({"pid": process.pid, "command": command})
    return found


@contextmanager
def exclusive_lock():
    import msvcrt
    with LOCK.open("a+b") as stream:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("repair pipeline lock is already held") from exc
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def write_current_status(state: str, phase: str, detail: str) -> None:
    now = quality.utc_now()
    quality.atomic_json(ROOT / "repair_pipeline_state.json", {
        "state": state, "phase": phase, "detail": detail, "updated_utc": now,
        "pid": os.getpid(), "recovery_of_receipt": RECEIPT14.relative_to(ROOT).as_posix(),
        "recovery_of_receipt_sha256": EXPECTED_RECEIPT14,
    })
    quality.atomic_text(ROOT / "STATUS.md", f"""# 복원 수정본 실행 상태

- State: `{state}`
- Phase: `{phase}`
- Updated UTC: {now}
- Detail: {detail}
- CORE240 결과 240건은 재실행하지 않았습니다.
- 기존 실패 receipt 14와 중단 산출물 28건은 보존했습니다.
- 복구 경계: frozen verifier는 변경하지 않고 post-freeze 날짜순 어댑터만 사용합니다.
- 하위 진행: `runs/TIME_QUALITY_20261116/STATUS.md` 및 `runs/D48_ADDON_20261122/STATUS.md`.
""")


def publish_core_recovered_status() -> None:
    now = quality.utc_now()
    quality.atomic_text(CORE / "STATUS.md", f"""# CORE240 status

## Current phase

- State: `PIPELINE_PASS`
- Detail: Frozen CORE240 schedules were independently verified through the documented post-freeze date-order adapter; frozen analysis completed.
- Campaign: `ROLLBACK_REPAIR_20261122`
- Verified schedules: `240/240`
- Stored schedules rewritten: `no`
- Frozen verifier changed: `no`
- Recovery manifest: `recovery/verifier_order_recovery_manifest.json`
- Last update: {now}

D48 is a separately gated follow-on and has not been declared complete here.
""")
    write_current_status("RUNNING", "CORE240_RECOVERED_AWAITING_D48",
                         "CORE240 verification and analysis PASS; D48 preparation is next.")


def run_adapter_tests() -> dict:
    RECOVERY.mkdir(parents=True, exist_ok=True)
    current_identity = identity()
    if TEST_REPORT.exists():
        report = signed(TEST_REPORT)
        check(report["status"] == "PASS" and report["identity"] == current_identity,
              "stale adapter test report")
        check(TEST_LOG.is_file() and quality.digest(TEST_LOG) == report["log_sha256"],
              "adapter test log changed")
        return report
    env = dict(os.environ, **quality.THREAD_ENV, PYTHONPATH=str(ROOT / "implementation"))
    completed = subprocess.run([sys.executable, "-B", str(TEST)], cwd=ROOT, env=env,
                               capture_output=True, text=True, encoding="utf-8")
    quality.atomic_text(TEST_LOG, completed.stdout + completed.stderr)
    check(completed.returncode == 0, f"order adapter regression tests failed; see {TEST_LOG}")
    report = sign({"schema": "order-adapter-test-report-v1", "status": "PASS",
                   "identity": current_identity, "exit_code": completed.returncode,
                   "log_path": TEST_LOG.relative_to(ROOT).as_posix(),
                   "log_sha256": quality.digest(TEST_LOG), "created_utc": quality.utc_now()})
    return immutable_json(TEST_REPORT, report)


def verification_session(test_report: dict, solution_hash: str) -> dict:
    value = sign({"schema": "core240-order-recovery-session-v1", "status": "ACTIVE",
                  "identity": identity(), "test_report_sha256": quality.digest(TEST_REPORT),
                  "adopted_solution_set_sha256": solution_hash,
                  "stored_solution_rewritten": False, "created_utc": quality.utc_now()})
    if SESSION.exists():
        old = signed(SESSION)
        for key in ("identity", "test_report_sha256", "adopted_solution_set_sha256",
                    "stored_solution_rewritten"):
            check(old[key] == value[key], f"stale recovery session field: {key}")
        return old
    canonical = CORE / "verification"
    check(not canonical.exists(), "canonical verification exists without a recovery session")
    return immutable_json(SESSION, value)


def receipt_outputs(path: Path, phase: str, outputs: dict[str, str]) -> dict | None:
    if not path.exists():
        return None
    receipt = signed(path)
    check(receipt.get("status") == "PASS" and receipt.get("phase") == phase
          and receipt.get("identity") == identity()
          and receipt.get("recovery_of_receipt_sha256") == EXPECTED_RECEIPT14
          and receipt.get("outputs") == outputs,
          f"stale or invalid recovery receipt: {path}")
    for relative, expected in outputs.items():
        artifact = ROOT / relative
        check(artifact.is_file() and quality.digest(artifact) == expected,
              f"recovery receipt output changed: {relative}")
    return receipt


def validate_verification_manifest(solution_hash: str) -> dict:
    manifest = signed(VERIFY_MANIFEST)
    check(manifest.get("schema") == "core240-order-recovery-verification-v1"
          and manifest.get("status") == "PASS" and int(manifest.get("verified", 0)) == CORE_ROWS
          and manifest.get("identity") == identity()
          and manifest.get("stored_solution_rewritten") is False
          and manifest.get("adopted_solution_set_sha256") == solution_hash,
          "stale CORE order-recovery verification manifest")
    check(manifest.get("recovery_session_sha256") == quality.digest(SESSION)
          and manifest.get("test_report_sha256") == quality.digest(TEST_REPORT),
          "CORE verification manifest session/test binding differs")
    summary_path = ROOT / manifest["verification_summary_path"]
    check(summary_path.is_file() and quality.digest(summary_path) == manifest["verification_summary_sha256"],
          "CORE verification summary binding differs")
    summary = signed(summary_path)
    check(summary.get("status") == "PASS" and summary.get("verifier_script_sha256") == EXPECTED_VERIFIER
          and all(int(summary.get(key, 0)) == CORE_ROWS for key in ("planned", "verified", "detail_count")),
          "CORE independent summary is not frozen-verifier 240/240 PASS")
    check(quality.digest(CORE / "verification" / "main_independent.csv") == manifest["verification_csv_sha256"],
          "CORE verification CSV binding differs")
    details = {path.name: quality.digest(path)
               for path in sorted((CORE / "verification" / "main").glob("*.json"))}
    check(len(details) == CORE_ROWS
          and quality.canonical_hash(details) == manifest["verification_detail_set_sha256"],
          "CORE verification detail set differs")
    check(manifest.get("aborted_direct_patch_archive") == directory_binding(ARCHIVE),
          "aborted direct-patch archive binding differs")
    return manifest


def publish_receipt(path: Path, phase: str, outputs: dict[str, str]) -> dict:
    existing = receipt_outputs(path, phase, outputs)
    if existing is not None:
        return existing
    receipt = sign({"schema": "pipeline-recovery-receipt-v1", "status": "PASS", "exit_code": 0,
                    "phase": phase,
                    "recovery_of_receipt": RECEIPT14.relative_to(ROOT).as_posix(),
                    "recovery_of_receipt_sha256": EXPECTED_RECEIPT14,
                    "identity": identity(), "outputs": outputs,
                    "completed_utc": quality.utc_now()})
    return immutable_json(path, receipt)


def verify_core() -> dict:
    state, before = verify_fixed_boundary()
    check(not relevant_processes(), "another experiment or recovery process is active")
    report = run_adapter_tests()
    solution_hash = quality.canonical_hash(before)
    session = verification_session(report, solution_hash)
    if VERIFY_MANIFEST.exists():
        manifest = validate_verification_manifest(solution_hash)
        outputs = {VERIFY_MANIFEST.relative_to(ROOT).as_posix(): quality.digest(VERIFY_MANIFEST),
                   manifest["verification_summary_path"]: manifest["verification_summary_sha256"],
                   TEST_REPORT.relative_to(ROOT).as_posix(): quality.digest(TEST_REPORT)}
        publish_receipt(RECEIPT15, "CORE240_VERIFIER_ORDER_RECOVERY", outputs)
        check(solution_bindings(state) == before,
              "an adopted solution changed after recovered independent verification")
        return manifest
    original_loader = quality._load_checker
    wrapped = order_adapter.wrap_official_checker(original_loader())
    try:
        quality._load_checker = lambda: wrapped
        code = verifier.main()
    finally:
        quality._load_checker = original_loader
    check(code == 0, "frozen CORE verifier returned nonzero")
    after = solution_bindings(state)
    check(after == before, "an adopted solution changed during independent verification")
    summary_path = CORE / "verification" / "main_independent_summary.json"
    summary = signed(summary_path)
    check(summary.get("status") == "PASS" and
          all(int(summary.get(key, 0)) == CORE_ROWS for key in ("planned", "verified", "detail_count")),
          "CORE independent verification is not complete PASS")
    check(summary["verifier_script_sha256"] == EXPECTED_VERIFIER,
          "CORE summary is not bound to the frozen verifier")
    check(quality.digest(CORE / "main_controller_state.json") == summary["main_state_sha256"],
          "CORE summary main-state binding differs")
    check(quality.digest(CORE / "freeze_manifest.json") == summary["freeze_manifest_sha256"],
          "CORE summary freeze binding differs")
    details = sorted((CORE / "verification" / "main").glob("*.json"))
    check(len(details) == CORE_ROWS, "CORE verification detail count differs")
    detail_hashes = {path.name: quality.digest(path) for path in details}
    manifest = sign({"schema": "core240-order-recovery-verification-v1", "status": "PASS",
                     "identity": identity(), "recovery_session_sha256": quality.digest(SESSION),
                     "test_report_sha256": quality.digest(TEST_REPORT),
                     "verified": CORE_ROWS, "stored_solution_rewritten": False,
                     "adopted_solution_set_sha256": solution_hash,
                     "verification_summary_path": summary_path.relative_to(ROOT).as_posix(),
                     "verification_summary_sha256": quality.digest(summary_path),
                     "verification_csv_sha256": quality.digest(CORE / "verification" / "main_independent.csv"),
                     "verification_detail_set_sha256": quality.canonical_hash(detail_hashes),
                     "aborted_direct_patch_archive": directory_binding(ARCHIVE),
                     "completed_utc": quality.utc_now()})
    immutable_json(VERIFY_MANIFEST, manifest)
    publish_receipt(RECEIPT15, "CORE240_VERIFIER_ORDER_RECOVERY",
                    {VERIFY_MANIFEST.relative_to(ROOT).as_posix(): quality.digest(VERIFY_MANIFEST),
                     summary_path.relative_to(ROOT).as_posix(): quality.digest(summary_path),
                     TEST_REPORT.relative_to(ROOT).as_posix(): quality.digest(TEST_REPORT)})
    return manifest


def analyze_core() -> dict:
    state, solutions = verify_fixed_boundary()
    solution_hash = quality.canonical_hash(solutions)
    check(VERIFY_MANIFEST.is_file(), "CORE recovery verification manifest is absent")
    verification = validate_verification_manifest(solution_hash)
    verify_outputs = {VERIFY_MANIFEST.relative_to(ROOT).as_posix(): quality.digest(VERIFY_MANIFEST),
                      verification["verification_summary_path"]: verification["verification_summary_sha256"],
                      TEST_REPORT.relative_to(ROOT).as_posix(): quality.digest(TEST_REPORT)}
    publish_receipt(RECEIPT15, "CORE240_VERIFIER_ORDER_RECOVERY", verify_outputs)
    if FINAL_MANIFEST.exists():
        final = signed(FINAL_MANIFEST)
        analysis_path = ROOT / final["analysis_manifest_path"]
        check(final.get("schema") == "core240-verifier-order-recovery-v1"
              and final.get("status") == "PASS" and final.get("identity") == identity()
              and int(final.get("verified", 0)) == CORE_ROWS
              and final.get("stored_solution_rewritten") is False
              and final.get("failed_receipt14_preserved") is True
              and final.get("verification_manifest_sha256") == quality.digest(VERIFY_MANIFEST)
              and analysis_path.is_file()
              and final.get("analysis_manifest_sha256") == quality.digest(analysis_path),
              "stale CORE final recovery manifest")
        for relative, expected in final.get("analysis_outputs", {}).items():
            path = ROOT / relative
            check(path.is_file() and quality.digest(path) == expected,
                  f"CORE final recovery output changed: {relative}")
        publish_receipt(RECEIPT16, "CORE240_ANALYSIS_RECOVERY",
                        {FINAL_MANIFEST.relative_to(ROOT).as_posix(): quality.digest(FINAL_MANIFEST),
                         final["analysis_manifest_path"]: final["analysis_manifest_sha256"]})
        check(solution_bindings(state) == solutions, "an adopted solution changed after CORE analysis")
        publish_core_recovered_status()
        return final
    code = analysis.main(["analyze"])
    check(code == 0, "frozen CORE analysis returned nonzero")
    analysis_path = CORE / "analysis" / "analysis_manifest.json"
    result = signed(analysis_path)
    check(result.get("status") == "PASS" and int(result.get("verified_runs", 0)) == CORE_ROWS,
          "CORE analysis is not complete PASS")
    for relative, expected in result.get("outputs", {}).items():
        path = ROOT / relative
        check(path.is_file() and quality.digest(path) == expected, f"CORE analysis output changed: {relative}")
    final = sign({"schema": "core240-verifier-order-recovery-v1", "status": "PASS",
                  "identity": identity(), "verification_manifest_sha256": quality.digest(VERIFY_MANIFEST),
                  "analysis_manifest_path": analysis_path.relative_to(ROOT).as_posix(),
                  "analysis_manifest_sha256": quality.digest(analysis_path),
                  "analysis_outputs": result["outputs"], "verified": CORE_ROWS,
                  "stored_solution_rewritten": False,
                  "failed_receipt14_preserved": quality.digest(RECEIPT14) == EXPECTED_RECEIPT14,
                  "completed_utc": quality.utc_now()})
    immutable_json(FINAL_MANIFEST, final)
    publish_receipt(RECEIPT16, "CORE240_ANALYSIS_RECOVERY",
                    {FINAL_MANIFEST.relative_to(ROOT).as_posix(): quality.digest(FINAL_MANIFEST),
                     analysis_path.relative_to(ROOT).as_posix(): quality.digest(analysis_path)})
    publish_core_recovered_status()
    return final


def recover_core() -> int:
    with exclusive_lock():
        try:
            write_current_status("RUNNING", "CORE240_VERIFIER_ORDER_RECOVERY",
                                 "Running adapter regression and frozen independent verifier.")
            verify_core()
            write_current_status("RUNNING", "CORE240_ANALYSIS_RECOVERY",
                                 "Verification PASS; running frozen analysis.")
            analyze_core()
            return 0
        except Exception as exc:
            write_current_status("RECOVERY_FAILED", "CORE240_RECOVERY_STOPPED",
                                 f"{type(exc).__name__}: {exc}")
            traceback.print_exc()
            return 1


def status() -> dict:
    return {"fixed_boundary_ok": all((
                quality.digest(CORE / "freeze_manifest.json") == EXPECTED_FREEZE,
                quality.digest(CORE / "main_controller_state.json") == EXPECTED_MAIN_STATE,
                quality.digest(RECEIPT14) == EXPECTED_RECEIPT14,
                quality.digest(ROOT / "verify_core400_main.py") == EXPECTED_VERIFIER)),
            "verification_manifest": VERIFY_MANIFEST.is_file(),
            "analysis_recovery_manifest": FINAL_MANIFEST.is_file(),
            "adapter_policy": order_adapter.POLICY}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("recover-core", "verify-core", "analyze-core", "status"))
    command = parser.parse_args(argv).command
    if command == "recover-core":
        return recover_core()
    if command == "status":
        print(json.dumps(status(), ensure_ascii=False, indent=2))
        return 0
    with exclusive_lock():
        if command == "verify-core":
            verify_core()
        else:
            analyze_core()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
