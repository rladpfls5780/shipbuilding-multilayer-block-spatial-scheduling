"""Descriptive, verified-only analysis of the repaired CORE240 D48 supplement.

Nothing is executed on import. The repaired CORE240 A/B analysis is never edited
or recomputed here. All new outputs stay under runs/D48_ADDON_20261122.
"""

from __future__ import annotations

import argparse
import csv
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import statistics
import sys
import unittest
from campaign_config import CORE_ROWS as CORE_COUNT, D_ROWS as ADDON_COUNT, MAIN_INITIAL_SEEDS, MAIN_SEARCH_SEEDS
import analysis_mechanism_snapshot_adapter as analysis_snapshot_adapter
import official_checker_order_adapter as order_adapter


ROOT = Path(__file__).resolve().parent
CORE_REL = Path("runs/TIME_QUALITY_20261116")
ADDON_REL = Path("runs/D48_ADDON_20261122")
TOL = 1e-6
CHECKPOINTS = {"0.5T": 0.5, "T": 1.0, "2T": 2.0, "4T": 4.0}
COMPONENTS = ("total", "tardiness", "imbalance", "preference_loss")
COUNTERS = ("completed_iterations", "feasibility_checks", "candidate_pools",
            "search_rollback_count", "search_rollback_elapsed_ns")
CELLS = {"A": ("full", "m2"), "B": ("merge", "m2"),
         "C": ("full", "reference"), "D": ("merge", "reference")}
PAIR_FIELDS = ("instance_id", "instance_path", "instance_sha256", "block_count",
               "initial_seed", "initial_solution_id", "initial_path", "initial_sha256",
               "search_seed", "budget_label", "time_limit_s", "settings_path",
               "settings_sha256", "protocol_label", "official_checker_path",
               "official_checker_sha256", "source_bundle_sha256", "environment_sha256")


def digest(path: Path) -> str:
    result = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def canonical_hash(value: object) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise RuntimeError(f"expected a JSON object: {path}")
    return value


def checked_json(path: Path, status: str | None = "PASS") -> dict:
    value = read_json(path)
    payload = dict(value)
    expected = payload.pop("payload_sha256", None)
    if expected != canonical_hash(payload):
        raise RuntimeError(f"invalid payload hash: {path}")
    if status is not None and value.get("status") != status:
        raise RuntimeError(f"required status {status}: {path}")
    return value


def inside(root: Path, value: str | Path, *, relative: bool = False) -> Path:
    path = Path(value)
    if relative and path.is_absolute():
        raise RuntimeError(f"expected a root-relative path: {value}")
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise RuntimeError(f"path leaves experiment root: {value}")
    return resolved


def check_hash(path: Path, expected: str | None) -> None:
    if not isinstance(expected, str) or digest(path) != expected:
        raise RuntimeError(f"artifact hash mismatch: {path}")


def check_artifacts(root: Path, hashes: dict) -> dict[str, Path]:
    if not isinstance(hashes, dict) or not hashes:
        raise RuntimeError("missing bound artifact hashes")
    result = {}
    for relative, expected in hashes.items():
        path = inside(root, relative, relative=True)
        check_hash(path, expected)
        if path.name in result:
            raise RuntimeError(f"duplicate artifact basename: {path.name}")
        result[path.name] = path
    return result


def finite(value: object) -> float:
    if isinstance(value, bool):
        raise RuntimeError("boolean is not a measurement")
    number = float(value)
    if not math.isfinite(number):
        raise RuntimeError("non-finite measurement")
    return number


def pair_key(row: dict) -> tuple[str, int, int]:
    return row["instance_id"], int(row["initial_seed"]), int(row["search_seed"])


def record_key(row: dict) -> tuple:
    return (*pair_key(row), row["cell"], row["budget_label"])


def check_record(detail: dict, request: dict, run: dict, freeze: dict) -> None:
    """Bind verified numeric values to the adopted, hash-checked run."""
    for field in ("run_id", "instance_id", "initial_seed", "search_seed", "cell",
                  "budget_label", "representation", "checking_method", "time_limit_s"):
        if str(detail[field]) != str(request[field]):
            raise RuntimeError(f"verification/request mismatch: {field}")
    if (detail["representation"], detail["checking_method"]) != CELLS[detail["cell"]]:
        raise RuntimeError("wrong cell representation/checker")
    for field in ("source_bundle_sha256", "environment_sha256"):
        if request[field] != freeze[field] or run.get(field) != freeze[field]:
            raise RuntimeError(f"run differs from original freeze: {field}")
    if run.get("status") != "PASS" or run.get("run_id") != detail["run_id"]:
        raise RuntimeError("adopted run is not matching PASS")
    if run.get("solution_sha256") != detail["solution_sha256"]:
        raise RuntimeError("verification/run solution mismatch")
    for name in COMPONENTS:
        if not math.isclose(finite(detail["objective"][name]), finite(run["objective"][name]),
                            rel_tol=1e-12, abs_tol=TOL):
            raise RuntimeError(f"verification/run objective mismatch: {name}")
    for name in COUNTERS[:3]:
        if finite(detail[name]) != finite(run["counters"][name]):
            raise RuntimeError(f"verification/run counter mismatch: {name}")
    for name in COUNTERS[3:]:
        if finite(detail[name]) != finite(run["search_timing"][name.removeprefix("search_")]):
            raise RuntimeError(f"verification/run timing mismatch: {name}")
    if finite(detail["wall_time_s"]) != finite(run["wall_time_s"]):
        raise RuntimeError("verification/run wall-time mismatch")
    if detail["hard_deadline_overrun_ns"] != 0 or run["hard_deadline_overrun_ns"] != 0:
        raise RuntimeError("verified run exceeded its hard deadline")
    if detail["budget_label"] == "4T":
        history = run["best_so_far_history"]
        if not history or finite(history[0]["elapsed_s"]) != 0:
            raise RuntimeError("adopted run lacks its initial history point")
        if int(detail["history_points"]) != len(history):
            raise RuntimeError("history length differs from verification")
        for label, multiple in CHECKPOINTS.items():
            eligible = [row for row in history
                        if finite(row["elapsed_s"]) <= multiple * int(detail["time_limit_s"]) / 4]
            if detail["checkpoints"].get(label) != eligible[-1]:
                raise RuntimeError(f"checkpoint differs from adopted history: {label}")


def _read_matrix(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def load_verified(root: Path = ROOT) -> tuple[list[dict], list[dict], dict]:
    """Load complete bound evidence; never filter by an outcome or accept partial data."""
    root = root.resolve()
    core, addon = root / CORE_REL, root / ADDON_REL
    freeze_path = core / "freeze_manifest.json"
    freeze = checked_json(freeze_path, "FROZEN_BEFORE_MAIN")
    manifest_path = addon / "freeze_manifest.json"
    manifest = checked_json(manifest_path, "FROZEN_BEFORE_D48")
    manifest_hash, freeze_hash = digest(manifest_path), digest(freeze_path)
    if manifest.get("core_freeze_sha256") != freeze_hash:
        raise RuntimeError("addon manifest does not bind the original freeze")
    scripts = manifest.get("artifacts", {})
    check_hash(Path(__file__), scripts.get("analyze_d80_addon.py"))
    for relative, expected in scripts.items():
        check_hash(inside(root, relative, relative=True), expected)
    adapter_hash = digest(root / "official_checker_order_adapter.py")
    adapter_policy = manifest.get("official_checker_operation_date_order_policy")
    analysis_adapter_hash = digest(root / "analysis_mechanism_snapshot_adapter.py")
    analysis_adapter_policy = manifest.get("core_analysis_adapter_policy")
    if (manifest.get("official_checker_order_adapter_sha256") != adapter_hash
            or scripts.get("official_checker_order_adapter.py") != adapter_hash
            or adapter_policy != order_adapter.POLICY
            or manifest.get("stored_solution_rewritten") is not False):
        raise RuntimeError("addon order-adapter provenance differs from the frozen manifest")
    if (manifest.get("core_analysis_adapter_sha256") != analysis_adapter_hash
            or scripts.get("analysis_mechanism_snapshot_adapter.py") != analysis_adapter_hash
            or analysis_adapter_policy != analysis_snapshot_adapter.POLICY):
        raise RuntimeError("addon CORE-analysis adapter provenance differs from the frozen manifest")
    prep_test_path = addon / "d48_preparation_test_report.json"
    prep_test = checked_json(prep_test_path)
    if (manifest.get("preparation_test_report_sha256") != digest(prep_test_path)
            or prep_test.get("status") != "PASS"):
        raise RuntimeError("D48 preparation test report differs from the frozen manifest")
    for relative, expected in prep_test.get("identity", {}).items():
        check_hash(inside(root, relative, relative=True), expected)
    recovery_path = core / "recovery/verifier_order_recovery_manifest.json"
    amendment_path = core / "recovery/analysis_recovery_amendment.json"
    recovery = checked_json(recovery_path)
    amendment = checked_json(amendment_path)
    recovery_identity = recovery.get("identity", {})
    recovery_analysis_adapter = recovery.get("analysis_runtime_adapter", {})
    recovery_analysis_test = inside(root, recovery.get("analysis_adapter_test_report_path", ""), relative=True)
    checker_path = Path(freeze["official_checker_path"])
    checker_hash = digest(checker_path)
    if (recovery.get("schema") != "core240-verifier-order-recovery-v1"
            or int(recovery.get("verified", 0)) != CORE_COUNT
            or recovery.get("stored_solution_rewritten") is not False
            or recovery.get("failed_receipt14_preserved") is not True
            or recovery_identity.get("adapter_sha256") != adapter_hash
            or recovery_identity.get("adapter_policy") != adapter_policy
            or recovery_identity.get("freeze_manifest_sha256") != digest(freeze_path)
            or recovery_identity.get("frozen_verifier_sha256") != digest(root / "verify_core400_main.py")
            or checker_hash != freeze["official_checker_sha256"]
            or recovery_identity.get("official_checker_path") != str(checker_path)
            or recovery_identity.get("official_checker_sha256") != checker_hash
            or manifest.get("official_checker_sha256") != checker_hash):
        raise RuntimeError("CORE recovery provenance differs from the frozen D48 boundary")
    if (recovery_analysis_adapter.get("path") != "analysis_mechanism_snapshot_adapter.py"
            or recovery_analysis_adapter.get("sha256") != analysis_adapter_hash
            or recovery_analysis_adapter.get("policy") != analysis_adapter_policy
            or recovery_analysis_adapter.get("test_path") != "tests/test_analysis_mechanism_snapshot_adapter.py"
            or recovery_analysis_adapter.get("test_sha256") != digest(root / "tests/test_analysis_mechanism_snapshot_adapter.py")
            or recovery.get("frozen_analysis_sha256") != digest(root / "analyze_core400.py")
            or recovery.get("analysis_adapter_test_report_sha256") != digest(recovery_analysis_test)):
        raise RuntimeError("CORE analysis-adapter recovery provenance differs")
    recovery_analysis_test_record = checked_json(recovery_analysis_test)
    if (recovery_analysis_test_record.get("status") != "PASS"
            or recovery_analysis_test_record.get("identity") != recovery_analysis_adapter):
        raise RuntimeError("CORE analysis-adapter test evidence differs")
    if (manifest.get("core_recovery_manifest_sha256") != digest(recovery_path)
            or scripts.get(recovery_path.relative_to(root).as_posix()) != digest(recovery_path)):
        raise RuntimeError("addon manifest does not bind the CORE recovery manifest")
    if (manifest.get("core_analysis_recovery_amendment_sha256") != digest(amendment_path)
            or scripts.get(amendment_path.relative_to(root).as_posix()) != digest(amendment_path)
            or amendment.get("schema") != "core240-analysis-recovery-amendment-v1"
            or amendment.get("status") != "PASS"
            or int(amendment.get("verified", 0)) != CORE_COUNT
            or amendment.get("stored_solution_rewritten") is not False
            or amendment.get("final_recovery_manifest_path") != recovery_path.relative_to(root).as_posix()
            or amendment.get("final_recovery_manifest_sha256") != digest(recovery_path)
            or amendment.get("verification_manifest_sha256") != recovery.get("verification_manifest_sha256")
            or amendment.get("analysis_manifest_path") != recovery.get("analysis_manifest_path")
            or amendment.get("analysis_manifest_sha256") != recovery.get("analysis_manifest_sha256")
            or amendment.get("analysis_controller_path") != "recover_core240_analysis_null.py"
            or amendment.get("analysis_controller_sha256") != digest(root / "recover_core240_analysis_null.py")
            or amendment.get("analysis_runtime_adapter") != recovery_analysis_adapter
            or amendment.get("analysis_adapter_test_report_path") != recovery.get("analysis_adapter_test_report_path")
            or amendment.get("analysis_adapter_test_report_sha256") != recovery.get("analysis_adapter_test_report_sha256")
            or amendment.get("frozen_analysis_sha256") != recovery.get("frozen_analysis_sha256")):
        raise RuntimeError("addon manifest does not bind the CORE analysis recovery amendment")
    verification_recovery = core / "recovery/verifier_order_verification_manifest.json"
    core_analysis = core / "analysis/analysis_manifest.json"
    if (recovery.get("verification_manifest_sha256") != digest(verification_recovery)
            or recovery.get("analysis_manifest_sha256") != digest(core_analysis)):
        raise RuntimeError("CORE recovery manifest does not bind verification and analysis")
    recovery_verification = checked_json(verification_recovery)
    if (recovery_verification.get("status") != "PASS"
            or recovery_verification.get("identity") != recovery_identity
            or int(recovery_verification.get("verified", 0)) != CORE_COUNT):
        raise RuntimeError("CORE recovery verification identity differs")
    recovery_details = {path.name: digest(path)
                        for path in sorted((core / "verification/main").glob("*.json"))}
    if (len(recovery_details) != CORE_COUNT
            or canonical_hash(recovery_details) != recovery_verification.get("verification_detail_set_sha256")):
        raise RuntimeError("CORE recovery verification detail set changed")
    recovery_summary = root / recovery_verification["verification_summary_path"]
    if (not recovery_summary.is_file()
            or recovery_verification.get("verification_summary_sha256") != digest(recovery_summary)):
        raise RuntimeError("CORE recovery verification summary changed")
    recovered_analysis = checked_json(core_analysis)
    if recovered_analysis.get("status") != "PASS" or int(recovered_analysis.get("verified_runs", 0)) != CORE_COUNT:
        raise RuntimeError("CORE recovered analysis is incomplete")
    plan_path = addon / "run_plan.json"
    if plan_path.relative_to(root).as_posix() not in scripts:
        raise RuntimeError("addon manifest lacks the frozen run plan")
    d_plan = read_json(plan_path)["rows"]
    d_planned = {row["run_id"]: row for row in d_plan}
    if len(d_plan) != ADDON_COUNT or len(d_planned) != ADDON_COUNT:
        raise RuntimeError("D48 frozen plan does not contain 48 unique runs")
    summary_path = core / "verification/main_independent_summary.json"
    summary = checked_json(summary_path)
    if (summary.get("planned"), summary.get("verified"), summary.get("detail_count")) != (CORE_COUNT,) * 3:
        raise RuntimeError("repaired CORE240 verification is not complete 240/240")
    check_hash(freeze_path, summary.get("freeze_manifest_sha256"))
    check_hash(core / "main_controller_state.json", summary.get("main_state_sha256"))
    verifier_path = root / "verify_core400_main.py"
    check_hash(verifier_path, summary.get("verifier_script_sha256"))
    check_hash(inside(root, summary["csv_path"], relative=True), summary.get("csv_sha256"))
    matrix_path = inside(root, freeze["main_matrix_path"], relative=True)
    check_hash(matrix_path, freeze["main_matrix_sha256"])
    matrix = _read_matrix(matrix_path)
    planned = {row["run_id"]: row for row in matrix}
    if len(matrix) != CORE_COUNT or len(planned) != CORE_COUNT:
        raise RuntimeError("repaired frozen matrix is not 240 distinct rows")
    state = read_json(core / "main_controller_state.json")
    if state.get("state") != "MAIN_PASS" or len(state.get("results", [])) != CORE_COUNT:
        raise RuntimeError("repaired main controller is not complete PASS")
    detail_paths = sorted((core / "verification/main").glob("*.json"))
    if len(detail_paths) != CORE_COUNT:
        raise RuntimeError("expected exactly 240 repaired core verification details")
    details, input_hashes = {}, {}
    for path in detail_paths:
        row = checked_json(path)
        if row["run_id"] in details or path.stem != row["run_id"]:
            raise RuntimeError("duplicate or misnamed original verification detail")
        if row.get("verifier_script_sha256") != summary["verifier_script_sha256"]:
            raise RuntimeError("original verification uses another verifier")
        details[row["run_id"]] = row
        input_hashes[path.relative_to(root).as_posix()] = digest(path)
    if set(details) != set(planned):
        raise RuntimeError("original verification run set differs from frozen matrix")
    original, seen = [], set()
    for adopted in state["results"]:
        if adopted.get("status") != "PASS" or adopted["run_id"] in seen:
            raise RuntimeError("duplicate or non-PASS adopted original run")
        run_id = adopted["run_id"]
        seen.add(run_id)
        detail = details[run_id]
        attempt = inside(root, adopted["attempt"])
        check_hash(attempt / "run.json", detail["run_sha256"])
        check_hash(attempt / "solution.json", detail["solution_sha256"])
        request, run = read_json(attempt / "request.json"), read_json(attempt / "run.json")
        for field, value in planned[run_id].items():
            if str(request.get(field)) != value:
                raise RuntimeError(f"adopted request differs from frozen matrix: {run_id} {field}")
        check_record(detail, request, run, freeze)
        original.append({"verified": detail, "request": request})
    if seen != set(planned):
        raise RuntimeError("adopted original run set differs from frozen matrix")
    d_summary_path = addon / "verification/d48_summary.json"
    d_summary = checked_json(d_summary_path)
    if (d_summary.get("planned"), d_summary.get("verified")) != (ADDON_COUNT, ADDON_COUNT):
        raise RuntimeError("D48 verification is not complete 48/48")
    for field, expected in (("d48_manifest_sha256", manifest_hash),
                            ("freeze_manifest_sha256", freeze_hash),
                            ("official_checker_order_adapter_sha256", adapter_hash),
                            ("official_checker_operation_date_order_policy", adapter_policy),
                            ("stored_solution_rewritten", False)):
        if d_summary.get(field) != expected:
            raise RuntimeError(f"D48 summary binding mismatch: {field}")
    bindings = d_summary.get("details", {})
    actual_paths = {path.resolve() for path in (addon / "verification/d48").glob("*.json")}
    bound_paths = {inside(root, path, relative=True) for path in bindings}
    if len(bindings) != ADDON_COUNT or actual_paths != bound_paths:
        raise RuntimeError("D48 detail bindings do not cover exactly all 48 records")
    supplement = []
    for relative, expected in sorted(bindings.items()):
        path = inside(root, relative, relative=True)
        check_hash(path, expected)
        detail = checked_json(path)
        for field, binding in (("d48_manifest_sha256", manifest_hash),
                               ("freeze_manifest_sha256", freeze_hash),
                               ("official_checker_order_adapter_sha256", adapter_hash),
                               ("official_checker_operation_date_order_policy", adapter_policy),
                               ("stored_solution_rewritten", False)):
            if detail.get(field) != binding:
                raise RuntimeError(f"D48 detail binding mismatch: {field}")
        if detail.get("verifier_script_sha256") != summary["verifier_script_sha256"]:
            raise RuntimeError("D48 detail uses a different independent verifier")
        check_hash(root / "d80_followon.py", detail.get("addon_verifier_script_sha256"))
        artifacts = check_artifacts(root, detail.get("artifacts", {}))
        required = {"controller_request.json", "request.json", "terminal.json", "run.json",
                    "solution.json", "validation.json", "trace.json"}
        if not required.issubset(artifacts):
            raise RuntimeError("D48 verification lacks required bound artifacts")
        request, run = read_json(artifacts["request.json"]), read_json(artifacts["run.json"])
        planned_request = d_planned.get(detail["run_id"])
        if planned_request is None or any(request.get(field) != value for field, value in planned_request.items()):
            raise RuntimeError("D48 request differs from frozen run plan")
        check_hash(artifacts["run.json"], detail["run_sha256"])
        check_hash(artifacts["solution.json"], detail["solution_sha256"])
        if path.stem != detail["run_id"] or detail["cell"] != "D" or detail["budget_label"] != "4T":
            raise RuntimeError("misnamed or non-D4T supplemental record")
        check_record(detail, request, run, freeze)
        supplement.append({"verified": detail, "request": request})
        input_hashes[relative] = expected
    validate_pairing(original, supplement)
    for path in (summary_path, d_summary_path, freeze_path, manifest_path, matrix_path,
                 recovery_path, verification_recovery, core_analysis, prep_test_path,
                 recovery_analysis_test, amendment_path,
                 root / "recover_core240_analysis_null.py"):
        input_hashes[path.relative_to(root).as_posix()] = digest(path)
    return original, supplement, {"inputs": input_hashes, "analyst_sha256": digest(Path(__file__))}


def validate_pairing(original: list[dict], supplement: list[dict]) -> dict:
    if len(original) != CORE_COUNT or len(supplement) != ADDON_COUNT:
        raise RuntimeError("analysis requires all 240 repaired core and 48 supplemental records")
    lookup = {}
    for item in [*original, *supplement]:
        row = item["verified"]
        key = record_key(row)
        if key in lookup:
            raise RuntimeError(f"duplicate verified pair/cell/budget: {key}")
        lookup[key] = item
    a = {pair_key(item["verified"]): item for item in original
         if (item["verified"]["cell"], item["verified"]["budget_label"]) == ("A", "4T")}
    d = {pair_key(item["verified"]): item for item in supplement}
    if len(a) != ADDON_COUNT or len(d) != ADDON_COUNT or set(a) != set(d):
        raise RuntimeError("A4T and D4T must have exactly the same 48 paired keys")
    instances = {key[0] for key in a}
    expected_seed_pairs = set(zip(MAIN_INITIAL_SEEDS, MAIN_SEARCH_SEEDS, strict=True))
    if len(instances) != 16 or any({key[1:] for key in a if key[0] == instance} != expected_seed_pairs
                                   for instance in instances):
        raise RuntimeError("paired keys differ from the frozen 16-instance x 3-seed design")
    expected_keys = {(*key, cell, budget) for key in a
                     for cell, budget in (("A", "T"), ("B", "T"), ("A", "4T"),
                                          ("B", "4T"), ("C", "4T"), ("D", "4T"))}
    if set(lookup) != expected_keys:
        raise RuntimeError("verified cells/budgets differ from the complete CORE240 plus D48 design")
    for key in a:
        for field in PAIR_FIELDS:
            if str(a[key]["request"][field]) != str(d[key]["request"][field]):
                raise RuntimeError(f"paired A/D input mismatch: {key} {field}")
        if (d[key]["verified"]["cell"], d[key]["verified"]["budget_label"]) != ("D", "4T"):
            raise RuntimeError("supplement contains a non-D4T run")
    return lookup


def symmetric_gain(a: float, d: float) -> float:
    """200*(D-A)/(|D|+|A|); positive favors A for this minimization objective."""
    a, d = finite(a), finite(d)
    if abs(d - a) <= TOL:
        return 0.0
    return 200.0 * (d - a) / (abs(d) + abs(a))


def quantile(values: list[float], fraction: float) -> float:
    values = sorted(finite(value) for value in values)
    if not values or not 0 <= fraction <= 1:
        raise ValueError("quantile requires observations and a fraction in [0, 1]")
    position = (len(values) - 1) * fraction
    left = math.floor(position)
    right = math.ceil(position)
    return values[left] + (values[right] - values[left]) * (position - left)


def describe(values: list[float]) -> dict:
    return {"n_instances": len(values), "median": statistics.median(values),
            "q1": quantile(values, .25), "q3": quantile(values, .75),
            "iqr": quantile(values, .75) - quantile(values, .25)}


def effect_summary(values: list[float]) -> dict:
    return {**describe(values), "A_wins": sum(value > 0 for value in values),
            "ties": sum(value == 0 for value in values),
            "A_losses": sum(value < 0 for value in values)}


def build_tables(original: list[dict], supplement: list[dict]) -> dict[str, list[dict]]:
    lookup = validate_pairing(original, supplement)
    pairs = sorted(pair_key(item["verified"]) for item in supplement)
    seed_rows, curve_rows, raw_rows = [], [], []
    for key in pairs:
        a, d = (lookup[(*key, cell, "4T")]["verified"] for cell in ("A", "D"))
        identity = {"instance_id": key[0], "initial_seed": key[1], "search_seed": key[2]}
        row = {**identity, "a_run_id": a["run_id"], "d_run_id": d["run_id"],
               "time_limit_s": a["time_limit_s"]}
        for name in COMPONENTS:
            av, dv = finite(a["objective"][name]), finite(d["objective"][name])
            row.update({f"a_{name}": av, f"d_{name}": dv,
                        f"g_ad_{name}": symmetric_gain(av, dv)})
        row["a_outcome"] = "win" if row["g_ad_total"] > 0 else "loss" if row["g_ad_total"] < 0 else "tie"
        seed_rows.append(row)
        for label, multiple in CHECKPOINTS.items():
            av, dv = finite(a["checkpoints"][label]["total"]), finite(d["checkpoints"][label]["total"])
            curve_rows.append({**identity, "checkpoint": label, "time_over_t": multiple,
                               "a_total": av, "d_total": dv, "g_ad_total": symmetric_gain(av, dv)})
        for cell in CELLS:
            record = lookup[(*key, cell, "4T")]["verified"]
            raw_rows.append({**identity, "cell": cell, "run_id": record["run_id"],
                             "representation": record["representation"], "checking_method": record["checking_method"],
                             "time_limit_s": record["time_limit_s"],
                             **{name: finite(record["objective"][name]) for name in COMPONENTS},
                             **{name: finite(record[name]) for name in COUNTERS},
                             "wall_time_s": finite(record["wall_time_s"])})
    instance_rows = []
    numeric = [f"{prefix}_{name}" for name in COMPONENTS for prefix in ("a", "d", "g_ad")]
    for instance in sorted({key[0] for key in pairs}):
        subset = [row for row in seed_rows if row["instance_id"] == instance]
        instance_rows.append({"instance_id": instance, "paired_seeds": len(subset),
                              **{f"median_{field}": statistics.median(row[field] for row in subset)
                                 for field in numeric}})
    effects = [{"measure": name, **effect_summary([row[f"median_g_ad_{name}"] for row in instance_rows])}
               for name in COMPONENTS]
    raw_instances = []
    for instance in sorted({key[0] for key in pairs}):
        for cell in CELLS:
            subset = [row for row in raw_rows if row["instance_id"] == instance and row["cell"] == cell]
            raw_instances.append({"instance_id": instance, "cell": cell, "seeds": len(subset),
                                  **{f"median_{name}": statistics.median(row[name] for row in subset)
                                     for name in (*COMPONENTS, *COUNTERS, "wall_time_s")}})
    raw_summary = [{"cell": cell, "measure": name,
                    **describe([row[f"median_{name}"] for row in raw_instances if row["cell"] == cell])}
                   for cell in CELLS for name in (*COMPONENTS, *COUNTERS, "wall_time_s")]
    curve_instances = []
    for instance in sorted({key[0] for key in pairs}):
        for label, multiple in CHECKPOINTS.items():
            subset = [row for row in curve_rows if row["instance_id"] == instance and row["checkpoint"] == label]
            curve_instances.append({"instance_id": instance, "checkpoint": label, "time_over_t": multiple,
                                    **{f"median_{name}": statistics.median(row[name] for row in subset)
                                       for name in ("a_total", "d_total", "g_ad_total")}})
    curve_summary = [{"checkpoint": label, "time_over_t": multiple,
                      **effect_summary([row["median_g_ad_total"] for row in curve_instances if row["checkpoint"] == label])}
                     for label, multiple in CHECKPOINTS.items()]
    return {"paired_seed_effects": seed_rows, "paired_instance_effects": instance_rows,
            "descriptive_effect_summary": effects, "verified_4t_runs": raw_rows,
            "raw_instance_medians": raw_instances, "raw_descriptive_summary": raw_summary,
            "time_quality_seed": curve_rows, "time_quality_instance": curve_instances,
            "time_quality_summary": curve_summary}


def atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def write_table(path: Path, rows: list[dict]) -> None:
    if not rows:
        raise RuntimeError("refusing an empty analysis table")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".csv.tmp")
    with temporary.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temporary, path)
    columns = list(rows[0])
    def display(value):
        text = f"{value:.8g}" if isinstance(value, float) else str(value)
        return text.replace("|", "\\|").replace("\n", " ")
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join("---" for _ in columns) + " |"]
    lines += ["| " + " | ".join(display(row[column]) for column in columns) + " |" for row in rows]
    atomic_text(path.with_suffix(".md"), "\n".join(lines) + "\n")


def plot_figures(addon: Path, tables: dict) -> list[Path]:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    target = addon / "figures"
    target.mkdir(parents=True, exist_ok=True)
    outputs = []
    rows = tables["paired_instance_effects"]
    fig, axis = plt.subplots(figsize=(10, 6.5))
    values = [row["median_g_ad_total"] for row in rows]
    axis.barh([row["instance_id"] for row in rows], values,
              color=["#2166ac" if value >= 0 else "#b35806" for value in values])
    axis.axvline(0, color="#444444", linewidth=.8)
    axis.set(xlabel="Median paired symmetric gain (%) • positive favors A",
             title="Exploratory A vs D at 4T: one median per instance")
    axis.grid(axis="x", alpha=.2)
    fig.tight_layout()
    for extension in ("png", "svg"):
        path = target / f"ad_instance_effects.{extension}"
        fig.savefig(path, dpi=180)
        outputs.append(path)
    plt.close(fig)
    rows = tables["time_quality_summary"]
    fig, axis = plt.subplots(figsize=(8, 4.5))
    x = [row["time_over_t"] for row in rows]
    axis.plot(x, [row["median"] for row in rows], marker="o", color="#2166ac", label="Instance median")
    axis.fill_between(x, [row["q1"] for row in rows], [row["q3"] for row in rows],
                      alpha=.2, color="#2166ac", label="Between-instance IQR")
    axis.axhline(0, color="#444444", linewidth=.8)
    axis.set(xticks=x, xticklabels=list(CHECKPOINTS), xlabel="Checkpoint within each 4T run",
             ylabel="Paired symmetric gain (%) • positive favors A",
             title="Exploratory A vs D time-quality comparison")
    axis.legend(frameon=False)
    axis.grid(alpha=.2)
    fig.tight_layout()
    for extension in ("png", "svg"):
        path = target / f"ad_time_quality.{extension}"
        fig.savefig(path, dpi=180)
        outputs.append(path)
    plt.close(fig)
    return outputs


def report_text(tables: dict) -> str:
    total = tables["descriptive_effect_summary"][0]
    return f"""# D48 exploratory supplemental comparison

This supplement belongs to the repaired CORE240 campaign. Its three paired-seed
design was fixed after inspection of legacy CORE400 interim results and before
repaired results. Legacy run outcomes are not adopted. The repaired campaign's
A/B comparison remains its primary analysis. This report provides descriptive
A/D comparisons without p-values, confirmatory tests, or factorial interaction claims.

A is full representation with M2 checking. D is merge representation with the
internal whole-rebuild reference checker. D is an internal baseline, not a
standard prior-art method or an external algorithm comparison. B (merge/M2) and
C (full/reference) appear only as verified descriptive context in raw tables.

The complete 16-instance by three paired-seed design contributes all 48 A4T/D4T
pairs. Pairing uses (instance_id, initial_seed, search_seed); inputs, initial
solutions, settings, source/environment hashes, and nominal budgets must agree.
There are no outcome-based omissions. Lower objectives are better.

For every seed pair, g_AD = 200*(D-A)/(|D|+|A|). Absolute objective differences
at most 1e-6 are ties with gain zero (including zero/zero). Positive gain favors
A. Three seed gains are reduced to a median for each instance, then the 16
instance medians receive equal weight. Quartiles use linear interpolation.
Wins/ties/losses classify these instance medians, not 48 independent replicates.
Raw components and search counters use the same seed-median then equal-instance
summary; counters are descriptive measurements, not quality outcomes.

At 4T, the median total-objective gain is {total['median']:.8g}%
(Q1 {total['q1']:.8g}%, Q3 {total['q3']:.8g}%; IQR {total['iqr']:.8g} percentage points).
A wins/ties/losses across instance medians: {total['A_wins']}/{total['ties']}/{total['A_losses']}.

The time-quality plot uses verified 0.5T, T, 2T, and 4T checkpoints from the same
4T trajectories. Its shaded band is the between-instance IQR, not a confidence
interval; these are not new independently executed shorter-budget experiments.

D was run sequentially after CORE240, not concurrently or in a randomized
interleaving with A. Post-interim design choices and timing/order confounding remain:
machine load, thermal state, and other time-varying conditions can affect
wall-clock search progress even with frozen software, inputs, seeds, and budgets.
The observed difference cannot isolate representation, checker, or their
interaction as a causal effect. All tables and figures belong to this add-on.

## Artifacts

- `tables/paired_seed_effects.csv` and `.md`: every paired outcome and raw component.
- `tables/paired_instance_effects.csv` and `.md`: three-seed medians per instance.
- `tables/descriptive_effect_summary.csv` and `.md`: equal-instance effects and W/T/L.
- `tables/verified_4t_runs.csv` and `.md`: all 192 verified A/B/C/D 4T endpoints and counters.
- `tables/raw_instance_medians.csv` and `raw_descriptive_summary.csv` (also `.md`): raw summaries.
- `tables/time_quality_*.csv` and `.md`: checkpoint values at seed, instance, and summary levels.
- `figures/ad_instance_effects.png` and `ad_time_quality.png` (also `.svg`).
- `analysis/analysis_manifest.json`: hashes of inputs, analysis code, and generated outputs.
"""


def analyze(root: Path = ROOT) -> int:
    original, supplement, provenance = load_verified(root)
    tables = build_tables(original, supplement)
    addon = root.resolve() / ADDON_REL
    outputs = []
    for name, rows in tables.items():
        path = addon / "tables" / f"{name}.csv"
        write_table(path, rows)
        outputs.extend((path, path.with_suffix(".md")))
    outputs.extend(plot_figures(addon, tables))
    report = addon / "D48_EXPLORATORY_REPORT.md"
    atomic_text(report, report_text(tables))
    outputs.append(report)
    manifest = {"schema": "d48-descriptive-analysis-v1", "status": "PASS",
                "paired_runs": ADDON_COUNT, "instances": 16, "analysis_type": "post-interim exploratory descriptive",
                "primary_core240_analysis_preserved": True, "legacy_results_adopted": False, **provenance,
                "outputs": {path.relative_to(root.resolve()).as_posix(): digest(path) for path in outputs}}
    manifest["payload_sha256"] = canonical_hash(manifest)
    atomic_text(addon / "analysis/analysis_manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n")
    print(json.dumps({"status": "PASS", "paired_runs": ADDON_COUNT, "instances": 16,
                      "report": str(report)}, ensure_ascii=False))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", choices=("analyze", "self-test"), default="analyze")
    args = parser.parse_args(argv)
    if args.command == "self-test":
        suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern="test_d80_analysis.py")
        return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1
    return analyze()


if __name__ == "__main__":
    raise SystemExit(main())
