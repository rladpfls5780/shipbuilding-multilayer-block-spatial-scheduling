"""Read-only provenance validation and I/O primitives for G7/G8 integration."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from hashlib import sha256
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import sys
import uuid

from storm_core.provenance import canonical_csv_projection_sha256
from storm_core.contract import LogicalAssignment, LogicalState

THREAD_ENV = {
    "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1",
    "PYTHONHASHSEED": "0",
}
G7_RELATIVE = "runs/gates/G7R1"
G7_PRE_RUN_PATH = G7_RELATIVE + "/g7_pre_run_manifest.json"
G7_TEST_REPORT_PATH = G7_RELATIVE + "/g7_test_report.json"
G7_FREEZE_PATH = G7_RELATIVE + "/g7_freeze_manifest.json"
G7_SUMMARY_PATH = G7_RELATIVE + "/g7_summary.json"
G7_SETTINGS_PATH = G7_RELATIVE + "/g7r1_settings.json"
AMENDMENT_PATH = "PROTOCOL_AMENDMENT_20261112.json"
AMENDMENT_DOCUMENT_PATH = "PROTOCOL_AMENDMENT_20261112.md"
ORIGINAL_SETTINGS_PATH = "runs/gates/G4B/g4b_settings.json"
ORIGINAL_PRE_RUN_PATH = "runs/gates/G7/g7_pre_run_manifest.json"
SOURCE_SNAPSHOT_PATH = "runs/gates/G7/revision0_source_snapshot"
AMENDED_FROZEN_SOURCE = "implementation/storm_search/candidates.py"
HORIZON_RULE = "max_release_time + sum_processing_times"
MECHANICAL_RECHECK_PATH = G7_RELATIVE + "/g4b_mechanical_recheck.json"
GATE_SUMMARIES = (
    "runs/gates/G0/g0_summary.json", "runs/gates/G1/g1_summary.json",
    "runs/gates/G2/g2_summary.json", "runs/gates/G3/g3_replay_summary.json",
    "runs/gates/G4/g4_summary.json", "runs/gates/G4B/g4b_summary.json",
    "runs/gates/G5/g5_summary.json", "runs/gates/G6/g6_summary.json",
)
IMMUTABLE_METADATA = (
    "PROTOCOL_LOCK.md", "experiment_plan.json", "instances_manifest.json",
    "ENVIRONMENT_LOCK.md", "G7_PRE_RUN_RULES.md", "schemas/README.md",
    "schemas/optimization_runs.csv", "schemas/initial_solutions_manifest.csv",
    "runs/run_matrix.csv", "runs/initial_solutions_manifest.csv",
    "runs/gates/G4B/g4b_settings.json",
    "runs/gates/G4B/g4b_search_settings_manifest.json",
    "runs/gates/G6/g6_pre_run_manifest.json",
    AMENDMENT_PATH, AMENDMENT_DOCUMENT_PATH, G7_SETTINGS_PATH,
    ORIGINAL_PRE_RUN_PATH, MECHANICAL_RECHECK_PATH, "proofs/CALENDAR_HORIZON.md",
)
RUNTIME_SCRIPTS = ("prepare_g7_bundle.py", "g8_worker.py", "run_g8_optimization.py")


def source_inventory_paths(root: Path) -> tuple[str, ...]:
    paths = set(RUNTIME_SCRIPTS)
    for folder in ("implementation/storm_core", "implementation/storm_search", "tests"):
        paths.update(path.relative_to(root).as_posix()
                     for path in (root / folder).rglob("*.py"))
    return tuple(sorted(paths))


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def digest(path: Path) -> str:
    result = sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def canonical_hash(value: object) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def read_csv(path: Path) -> list[dict[str, str]]:
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def atomic_json(path: Path, value: object, *, overwrite: bool = False) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(value, ensure_ascii=False, sort_keys=True,
                          indent=2, allow_nan=False) + "\n").encode("utf-8")
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    with temporary.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    if overwrite:
        os.replace(temporary, path)
    else:
        try:
            # Linking a fully written sibling gives atomic visibility without
            # replacing an existing target. Both files are on the same volume.
            os.link(temporary, path)
        finally:
            temporary.unlink()


def safe_path(root: Path, relative: str) -> Path:
    candidate = (root / relative).resolve()
    if not candidate.is_relative_to(root.resolve()):
        raise ValueError(f"path escapes experiment root: {relative}")
    return candidate


def validate_amendment(root: Path) -> dict:
    """Accept only the approved G7R1 delta while preserving original evidence."""
    amendment = read_json(root / AMENDMENT_PATH)
    identity = {
        "schema_version": 1, "amendment_id": "G7R1-20261112",
        "status": "APPROVED_PRE_INITIALIZATION",
        "old_gate_path": "runs/gates/G7", "new_gate_path": G7_RELATIVE,
        "old_pre_run_manifest_path": ORIGINAL_PRE_RUN_PATH,
        "source_snapshot_path": SOURCE_SNAPSHOT_PATH,
        "amendment_document_path": AMENDMENT_DOCUMENT_PATH,
        "horizon_rule": HORIZON_RULE,
    }
    if any(amendment.get(key) != value for key, value in identity.items()):
        raise ValueError("G7R1 amendment identity or rule is not approved")
    for path_key, hash_key in (
        ("old_pre_run_manifest_path", "old_pre_run_manifest_sha256"),
        ("amendment_document_path", "amendment_document_sha256"),
    ):
        if digest(safe_path(root, amendment[path_key])) != amendment.get(hash_key):
            raise ValueError(f"amendment evidence changed: {path_key}")
    original = read_json(root / ORIGINAL_PRE_RUN_PATH)
    if original.get("status") != "READY_FOR_INITIALIZATION" or not original.get("source_sha256"):
        raise ValueError("original G7 pre-run source evidence is missing")
    for relative, expected in original["source_sha256"].items():
        snapshot = SOURCE_SNAPSHOT_PATH + "/" + relative
        if digest(safe_path(root, snapshot)) != expected:
            raise ValueError(f"original source snapshot changed: {relative}")
    changes = amendment.get("changed_frozen_sources")
    if not isinstance(changes, dict) or set(changes) != {AMENDED_FROZEN_SOURCE}:
        raise ValueError("amendment frozen-source allowlist must contain candidates.py only")
    old_gate_path = "runs/gates/G4B/g4b_search_settings_manifest.json"
    if digest(root / old_gate_path) != original.get("files", {}).get(old_gate_path):
        raise ValueError("original G4B source manifest changed")
    old_gate = read_json(root / old_gate_path)
    if AMENDED_FROZEN_SOURCE not in old_gate["source_sha256"]:
        raise ValueError("amended source is not in the original G4B freeze")
    for relative, expected in old_gate["source_sha256"].items():
        # G4B also lists its runner, mechanical suite and settings as sources;
        # these need not belong to G7's narrower active Python-source inventory.
        # The complete G4B manifest is already anchored above. Any overlapping
        # G7 source/metadata entry must agree; every unchanged live file is still
        # checked against the original G4B hash below, including G4B-only files.
        for inventory in (original["source_sha256"], original.get("files", {})):
            if relative in inventory and inventory[relative] != expected:
                raise ValueError("original G4B/G7 frozen source identity differs")
        if relative == AMENDED_FROZEN_SOURCE:
            change = changes[relative]
            if (change.get("old_sha256") != expected
                    or original["source_sha256"].get(relative) != expected
                    or change.get("snapshot_path") != SOURCE_SNAPSHOT_PATH + "/" + relative
                    or change.get("new_sha256") == expected
                    or digest(safe_path(root, relative)) != change.get("new_sha256")):
                raise ValueError("amended candidates source does not match approved old/new hashes")
        elif digest(safe_path(root, relative)) != expected:
            raise ValueError(f"G4B frozen source changed outside amendment: {relative}")
    settings = amendment.get("settings", {})
    if (settings.get("original_path") != ORIGINAL_SETTINGS_PATH
            or settings.get("revised_path") != G7_SETTINGS_PATH
            or settings.get("changed_fields") != ["candidate_pool.horizon"]):
        raise ValueError("amendment settings identity is invalid")
    for path_key, hash_key in (("original_path", "original_sha256"),
                              ("revised_path", "revised_sha256")):
        if digest(safe_path(root, settings[path_key])) != settings.get(hash_key):
            raise ValueError("amendment settings hash mismatch")
    if original.get("files", {}).get(ORIGINAL_SETTINGS_PATH) != settings["original_sha256"]:
        raise ValueError("original settings are not preserved from G7")
    before = read_json(root / ORIGINAL_SETTINGS_PATH)
    revised = read_json(root / G7_SETTINGS_PATH)
    if before.get("candidate_pool", {}).get("horizon") != "max_due_date + max_processing_time":
        raise ValueError("unexpected original horizon rule")
    before["candidate_pool"]["horizon"] = HORIZON_RULE
    if revised != before:
        raise ValueError("revised settings change more than candidate_pool.horizon")
    return amendment


def amendment_dependency_paths(root: Path) -> tuple[str, ...]:
    """All original source copies are evidence, never active source inventory."""
    original = read_json(root / ORIGINAL_PRE_RUN_PATH)
    return tuple(sorted(SOURCE_SNAPSHOT_PATH + "/" + relative
                        for relative in original["source_sha256"]))


def environment_snapshot() -> dict:
    power_plan = None
    if os.name == "nt":
        result = subprocess.run(["powercfg", "/getactivescheme"],
                                capture_output=True, check=True)
        import re
        match = re.search(rb"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", result.stdout)
        if not match:
            raise RuntimeError("active power-plan GUID unavailable")
        power_plan = match.group().decode("ascii").lower()
    return {
        "python_executable": str(Path(sys.executable).resolve()),
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "platform": platform.platform(), "machine": platform.machine(),
        "processor": platform.processor(), "logical_cpu_count": os.cpu_count(),
        "hostname": platform.node(), "byteorder": sys.byteorder,
        "power_plan_guid": power_plan,
        "packages": {name: importlib.metadata.version(name)
                     for name in ("numpy", "shapely", "scipy", "networkx")},
        "thread_environment": {name: os.environ.get(name) for name in THREAD_ENV},
    }


def validate_matrix(root: Path, manifest: dict) -> list[dict[str, str]]:
    draft = safe_path(root, "runs/run_matrix.csv")
    frozen = safe_path(root, manifest["frozen_matrix_path"])
    if canonical_csv_projection_sha256(draft) != canonical_csv_projection_sha256(frozen):
        raise ValueError("frozen matrix changed the preregistered design")
    rows = read_csv(frozen)
    if len(rows) != 320 or len({row["run_id"] for row in rows}) != 320:
        raise ValueError("expected 320 unique planned runs")
    initials = {item["initial_solution_id"]: item for item in manifest["initial_solutions"]}
    if len(manifest["initial_solutions"]) != 80 or len(initials) != 80:
        raise ValueError("expected 80 unique initial schedules")
    for row in rows:
        item = initials[row["initial_solution_id"]]
        if (row["instance_id"], int(row["seed"]), row["input_sha256"]) != (
            item["instance_id"], item["seed"], item["input_sha256"]):
            raise ValueError("initial schedule identity mismatch")
        if row["initial_solution_sha256"] != item["solution_sha256"]:
            raise ValueError("initial schedule hash differs across design")
        if row["design_status"] != "ready" or row["run_status"] != "planned":
            raise ValueError("frozen matrix is not ready/planned")
    return rows


def validate_initial_evidence(root: Path, manifest: dict, item: dict, row: dict) -> None:
    """Verify saved G7 certificates without rebuilding masks or checking geometry.

    The record and validation live beside the solution, not at a caller-chosen
    evidence path. The final freeze binds both and every edge of their identity,
    artifact hashes, logical state, and full-precision objective audit.
    """
    solution_path = safe_path(root, item["solution_path"])
    record_path = solution_path.with_name("record.json")
    validation_path = solution_path.with_name("validation.json")
    record_relative = record_path.relative_to(root).as_posix()
    validation_relative = validation_path.relative_to(root).as_posix()
    files = manifest["files"]
    for relative in (record_relative, validation_relative):
        if relative not in files:
            raise ValueError(f"initial evidence is not bound: {relative}")
    record = read_json(record_path)
    if record.get("status") != "completed":
        raise ValueError("initial evidence record is not completed")
    pre_relative = G7_PRE_RUN_PATH
    if record.get("pre_run_manifest_sha256") != files[pre_relative]:
        raise ValueError("initial evidence belongs to another pre-run manifest")
    if record.get("entry") != item:
        raise ValueError("initial evidence entry differs from final manifest")
    recorded_row = record.get("manifest_row")
    if not isinstance(recorded_row, dict) or {key: str(value) for key, value in recorded_row.items()} != row:
        raise ValueError("initial evidence manifest row differs from final CSV")
    expected_artifacts = {
        item["solution_path"]: item["solution_sha256"],
        item["assignments_path"]: item["assignments_sha256"],
        validation_relative: files[validation_relative],
    }
    if record.get("files") != expected_artifacts:
        raise ValueError("initial evidence must bind exactly its three artifact hashes")
    if any(files.get(relative) != expected for relative, expected in expected_artifacts.items()):
        raise ValueError("initial evidence artifact hashes differ from final freeze")
    validation = read_json(validation_path)
    official = validation.get("official")
    if (validation.get("status") != "PASS"
            or validation.get("all_four_adapter_validations") != "PASS"
            or not isinstance(official, dict)
            or official.get("feasible") is not True
            or official.get("violations") != []):
        raise ValueError("initial validation evidence is not a complete PASS")
    if row.get("official_checker_sha256") != manifest["official_checker_sha256"]:
        raise ValueError("initial official checker identity differs from final freeze")
    for key, column in (("objective", "objective"), ("obj1", "obj1_tardiness"),
                        ("obj2", "obj2_load_gap"), ("obj3", "obj3_preference_loss")):
        raw = official.get(key)
        try:
            official_value = float(raw)
            csv_value = float(row[column])
        except (TypeError, ValueError, KeyError) as exc:
            raise ValueError(f"initial objective evidence is invalid: {key}") from exc
        if (isinstance(raw, bool) or not math.isfinite(official_value)
                or not math.isfinite(csv_value) or official_value != csv_value):
            raise ValueError(f"initial objective evidence differs from CSV or is non-finite: {key}")
    payload = read_json(safe_path(root, item["assignments_path"]))
    if not isinstance(payload, dict) or (
        payload.get("status"), payload.get("instance_id"), payload.get("instance_sha256"), payload.get("seed")
    ) != ("INITIALIZED", item["instance_id"], item["input_sha256"], item["seed"]):
        raise ValueError("initial assignments metadata differs from the final entry")
    records = payload.get("assignments")
    if (not isinstance(records, list) or not records
            or any(not isinstance(record, list) or len(record) != 7 for record in records)):
        raise ValueError("initial assignments must contain canonical seven-int arrays")
    try:
        assignments = tuple(LogicalAssignment(*record) for record in records)
        state = LogicalState.from_iterable(assignments)
    except (TypeError, ValueError) as exc:
        raise ValueError("initial assignments contain invalid logical records") from exc
    if state.assignments != assignments or tuple(a.block_id for a in assignments) != tuple(range(len(assignments))):
        raise ValueError("initial assignments are not in complete canonical block order")
    if state.digest() != item.get("logical_state_sha256"):
        raise ValueError("initial assignments logical state hash differs from final entry")


def verify_manifest(root: Path, manifest: dict, *, check_environment: bool = True) -> dict:
    root = Path(root).resolve()
    if manifest.get("status") != "PASS":
        raise ValueError("G7 manifest is not PASS")
    validate_amendment(root)
    if (manifest.get("gate") != "G7R1"
            or manifest.get("amendment_path") != AMENDMENT_PATH
            or manifest.get("amendment_sha256") != digest(root / AMENDMENT_PATH)
            or manifest.get("settings_path") != G7_SETTINGS_PATH):
        raise ValueError("final manifest does not identify the G7R1 amendment")
    required = set(GATE_SUMMARIES + IMMUTABLE_METADATA) | {
        manifest["frozen_matrix_path"], manifest["initial_manifest_path"],
        manifest["settings_path"], G7_PRE_RUN_PATH, G7_TEST_REPORT_PATH,
    }
    required.update(amendment_dependency_paths(root))
    if not required.issubset(manifest["files"]):
        raise ValueError("required G7 dependencies are not bound")
    if set(manifest["source_sha256"]) != set(source_inventory_paths(root)):
        raise ValueError("G7 source inventory is incomplete or changed")
    for relative, expected in manifest["files"].items():
        if digest(safe_path(root, relative)) != expected:
            raise ValueError(f"G7 dependency changed: {relative}")
    for relative, expected in manifest["source_sha256"].items():
        if manifest["files"].get(relative) != expected:
            raise ValueError(f"unbound source entry: {relative}")
    if canonical_hash(manifest["source_sha256"]) != manifest["source_bundle_sha256"]:
        raise ValueError("source bundle digest mismatch")
    if canonical_hash(manifest["environment"]) != manifest["environment_sha256"]:
        raise ValueError("environment digest mismatch")
    if manifest["files"][manifest["settings_path"]] != manifest["settings_sha256"]:
        raise ValueError("settings digest mismatch")
    pre = read_json(root / G7_PRE_RUN_PATH)
    if pre.get("status") != "READY_FOR_INITIALIZATION" or pre.get("source_sha256") != manifest["source_sha256"]:
        raise ValueError("pre-run/final source agreement missing")
    if pre.get("environment_sha256") != manifest["environment_sha256"]:
        raise ValueError("pre-run/final environment agreement missing")
    if (pre.get("amendment_path") != AMENDMENT_PATH
            or pre.get("amendment_sha256") != manifest["amendment_sha256"]
            or pre.get("settings_path") != G7_SETTINGS_PATH):
        raise ValueError("pre-run/final amendment agreement missing")
    for relative, expected in pre.get("files", {}).items():
        if manifest["files"].get(relative) != expected:
            raise ValueError("pre-run dependency was not preserved in final freeze")
    report = read_json(root / G7_TEST_REPORT_PATH)
    if report.get("status") != "PASS" or len(report.get("tests", [])) != 3 or any(
        test.get("exit_code") != 0 for test in report["tests"]
    ):
        raise ValueError("G7 development tests did not pass")
    for relative in GATE_SUMMARIES:
        if str(read_json(root / relative).get("status", "")).lower() != "pass":
            raise ValueError(f"prerequisite gate is not PASS: {relative}")
    if digest(Path(manifest["official_checker_path"])) != manifest["official_checker_sha256"]:
        raise ValueError("official checker changed")
    if check_environment and environment_snapshot() != manifest["environment"]:
        raise ValueError("current environment differs from G7 freeze")
    for item in manifest["initial_solutions"]:
        for field, hash_field in (("input_path", "input_sha256"),
                                 ("solution_path", "solution_sha256"),
                                 ("assignments_path", "assignments_sha256")):
            relative = item[field]
            if manifest["files"].get(relative) != item[hash_field]:
                raise ValueError(f"initial file is not bound: {relative}")
    initial_rows = read_csv(safe_path(root, manifest["initial_manifest_path"]))
    if len(initial_rows) != 80 or len({row["initial_solution_id"] for row in initial_rows}) != 80:
        raise ValueError("initial manifest is not exactly 80 unique records")
    initials = {item["initial_solution_id"]: item for item in manifest["initial_solutions"]}
    for row in initial_rows:
        item = initials[row["initial_solution_id"]]
        if (row["instance_id"], int(row["seed"])) != (item["instance_id"], item["seed"]):
            raise ValueError("initial manifest identity mismatch")
        if row["status"] != "completed" or row["validation_status"] != "pass":
            raise ValueError("initial manifest contains a nonvalid record")
        if row["initial_solution_sha256"] != item["solution_sha256"]:
            raise ValueError("initial manifest solution hash mismatch")
        validate_initial_evidence(root, manifest, item, row)
    validate_matrix(root, manifest)
    return manifest


def verify_freeze(root: Path, *, check_environment: bool = True) -> dict:
    root = Path(root).resolve()
    path = root / G7_FREEZE_PATH
    summary = read_json(root / G7_SUMMARY_PATH)
    if summary.get("status") != "PASS" or summary.get("freeze_manifest_sha256") != digest(path):
        raise ValueError("G7 summary/manifest hash mismatch or not PASS")
    return verify_manifest(root, read_json(path), check_environment=check_environment)
