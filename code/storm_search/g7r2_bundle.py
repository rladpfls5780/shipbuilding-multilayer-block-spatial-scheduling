"""Read-only provenance verification for the additive G7R2 timing amendment.

Understood as: G7R1 remains immutable evidence.  G7R2 first freezes a
candidate implementation and a timing-only pilot plan, then becomes a final
gate only after all forty pilot processes pass without a hard-deadline or
watchdog failure.  None of the verifiers reads a quality result, search
counter, operator weight, or ordinary G8 terminal.
"""
from __future__ import annotations

import csv
from hashlib import sha256
import json
import math
from pathlib import Path
from typing import Iterable, Mapping

from .g7_bundle import (
    canonical_hash,
    digest,
    environment_snapshot,
    read_csv,
    read_json,
    safe_path,
    validate_initial_evidence,
)


G7R2_RELATIVE = "runs/gates/G7R2"
G7R2_CANDIDATE_PATH = G7R2_RELATIVE + "/g7r2_candidate_manifest.json"
G7R2_FINAL_PATH = G7R2_RELATIVE + "/g7r2_freeze_manifest.json"
G7R2_SUMMARY_PATH = G7R2_RELATIVE + "/g7r2_summary.json"
G7R2_REVALIDATION_PATH = G7R2_RELATIVE + "/initial_revalidation.json"
G7R2_PILOT_PLAN_PATH = G7R2_RELATIVE + "/timing_pilot_plan.csv"
G7R2_PILOT_RELATIVE = G7R2_RELATIVE + "/timing_pilot"
G7R2_PILOT_SUMMARY_PATH = G7R2_PILOT_RELATIVE + "/timing_pilot_summary.json"

G7R1_FREEZE_PATH = "runs/gates/G7R1/g7_freeze_manifest.json"
G7R1_SUMMARY_PATH = "runs/gates/G7R1/g7_summary.json"
G7R1_SNAPSHOT_MANIFEST_PATH = G7R2_RELATIVE + "/g7r1_source_snapshot_manifest.json"
G7R1_SNAPSHOT_ROOT = G7R2_RELATIVE + "/g7r1_source_snapshot"
FROZEN_MATRIX_PATH = "runs/run_matrix_frozen.csv"
TIMING_AMENDMENT_PATH = "TIMING_PROTOCOL_AMENDMENT_20261112.json"
TIMING_AMENDMENT_DOCUMENT_PATH = "TIMING_PROTOCOL_AMENDMENT_20261112.md"

EXPECTED_G7R1_FREEZE_SHA256 = (
    "726095ed0e9d1d0ce9e31c6d274c7a7d12d9868e37ed976fae34fbc8ed427900"
)
EXPECTED_MATRIX_SHA256 = (
    "f699cb40da14794742f0e4613791026835a63c1907f759649c09e5e07e700e1c"
)
EXPECTED_TIMING_AMENDMENT_SHA256 = (
    "3f69c065e12d15b2fa9b67f1797cb5cf8a9758afb44c916a3ceb2456505f681a"
)

ARCHIVE_MANIFESTS = {
    "runs/archive/G8_STOPPED_FATAL_20261112T074224Z/archive_manifest.json": {
        "sha256": "3f5323c0c68cc024a4060113c0b41ea3a47ca673891ca70dc5a5fef5ef56d51a",
        "status": "ABORTED_PROTOCOL_MUTATION",
    },
    "runs/archive/G8_TIMING_PROTOCOL_INVALID_20261112T082022Z/archive_manifest.json": {
        "sha256": "400db412b913e79f116a73cfe19d2dac634b194338141697b771e554e29a284f",
        "status": "TIMING_PROTOCOL_INVALID",
    },
}

PILOT_LIMITS_S = (120, 240, 360, 480, 600)
PILOT_SEEDS = (1109, 1113)
PILOT_CONFIG_IDS = frozenset(
    ("full_m2", "merge_m2", "full_reference", "merge_reference")
)
PILOT_PREFIX_FIELDS = (
    "pilot_order",
    "pilot_block_order",
    "pilot_id",
    "pilot_limit_stratum_s",
)
G7R2_RUNTIME_SCRIPTS = (
    "prepare_g7_bundle.py",
    "prepare_g7r2_bundle.py",
    "g8_worker.py",
    "run_g8_optimization.py",
    "run_g7r2_timing_pilot.py",
)
G7R2_REQUIRED_SOURCE_FILES = (
    "schemas/optimization_runs.csv",
    "schemas/README.md",
    "verify_g9.py",
    "analyze_g9.py",
    "G9_PREANALYSIS_RULES_20261112.json",
    "G9_PREANALYSIS_RULES_20261112.md",
    "g9_preanalysis_tests/test_g9_analysis.py",
)
# Any additive G9-R2 rule, script, or test created before candidate publication
# is automatically frozen too.  Adding one after publication invalidates the
# candidate's exact live inventory and therefore requires a new candidate.
G7R2_FUTURE_G9_PATTERNS = (
    "G9*R2*.json",
    "G9*R2*.md",
    "*g9*r2*.py",
    "g9*/*r2*.py",
    "g9*/**/*r2*.py",
)
EXPECTED_PILOT_INSTANCES = {
    120: (
        "train/prob_24",
        "b236dc3e0a3326bf25af9762754fdb9ac8cd2277cc5eb030c37162c51d111e60",
    ),
    240: (
        "train/prob_26",
        "8eec21f19c23dc5ff463ee4b929a2061f03b6a4373926916e3c9cdda15050060",
    ),
    360: (
        "final_practice/prob_38",
        "04cec87991458cecb73ed5ef4080e56064d366257ac8274da9597cef21b82b31",
    ),
    480: (
        "final_practice/prob_35",
        "1f0ff9ecb43cf968d9407591b271c0898fdc5ff63348a0f3e9ee2c06984efabc",
    ),
    600: (
        "final_practice/prob_23",
        "500bd452cba990541120bd9e278e188dde71cdb6fab1962ed99c39bc3e955ea8",
    ),
}

# This is the entire worker-to-pilot-controller disclosure surface.  In
# particular, ordinary terminal/log/solution paths and all quality/search
# measurements are absent.
TIMING_TERMINAL_KEYS = frozenset(
    {
        "schema_version",
        "execution_stage",
        "status",
        "fatal",
        "error_type",
        "run_id",
        "attempt_id",
        "config_id",
        "time_limit_s",
        "guard_time_s",
        "admission_budget_s",
        "timed_start_ns",
        "admission_deadline_ns",
        "hard_deadline_ns",
        "engine_return_ns",
        "search_wall_time_s",
        "drain_time_s",
        "hard_deadline_overrun_s",
        "rollback_count",
        "rollback_time_s",
        "rollback_finished_ns",
        "last_operation_started_ns",
        "last_operation_finished_ns",
        "termination_reason",
        "timed_out",
        "validation_status",
        "timing_status",
        "g7r2_candidate_manifest_sha256",
        "official_checker_sha256",
    }
)
FORBIDDEN_OUTCOME_KEYS = frozenset(
    {
        "objective",
        "reported_objective",
        "recomputed_objective",
        "obj1",
        "obj2",
        "obj3",
        "candidate_feasibility_checks",
        "alns_iterations_completed",
        "accepted_moves",
        "feasible_candidates",
        "operator_weights",
        "pool_hashes",
        "analysis_status",
        "artifact_paths",
        "solution_path",
        "terminal_path",
        "log_path",
    }
)


def g7r2_source_inventory_paths(root: Path) -> tuple[str, ...]:
    """Return the complete live Python inventory bound by a G7R2 candidate."""

    root = Path(root).resolve()
    paths = set(G7R2_RUNTIME_SCRIPTS) | set(G7R2_REQUIRED_SOURCE_FILES)
    for folder in ("implementation/storm_core", "implementation/storm_search", "tests"):
        base = root / folder
        paths.update(
            path.relative_to(root).as_posix() for path in base.rglob("*.py")
        )
    for pattern in G7R2_FUTURE_G9_PATTERNS:
        paths.update(
            path.relative_to(root).as_posix()
            for path in root.glob(pattern)
            if path.is_file()
        )
    missing = [relative for relative in paths if not safe_path(root, relative).is_file()]
    if missing:
        raise ValueError(f"G7R2 source inventory contains missing files: {missing}")
    return tuple(sorted(paths))


def _walk_keys(value: object) -> Iterable[str]:
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield str(key)
            yield from _walk_keys(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk_keys(item)


def _reject_outcomes(value: object, label: str) -> None:
    found = FORBIDDEN_OUTCOME_KEYS.intersection(_walk_keys(value))
    if found:
        raise ValueError(f"{label} exposes forbidden outcome fields: {sorted(found)}")


def _reject_outcomes_with_frozen_initials(
    manifest: object,
    label: str,
    *,
    initial_list_keys: Iterable[str],
) -> None:
    """Allow only the pre-frozen input ``solution_path`` metadata.

    The G7R2 candidate and final manifests must bind the exact G7R1 initial
    schedules that G8 will load.  Their G7R1 entries necessarily contain a
    ``solution_path`` pointing to a pre-experiment input, while the same field
    is forbidden for newly produced pilot/search outcomes.  Remove only that
    top-level field from the named initial-entry lists before applying the
    ordinary recursive outcome filter.  Every other forbidden field remains
    visible, and the caller subsequently requires exact equality with G7R1.
    """

    if not isinstance(manifest, Mapping):
        _reject_outcomes(manifest, label)
        return
    sanitized = dict(manifest)
    for key in initial_list_keys:
        entries = sanitized.get(key)
        if not isinstance(entries, list):
            continue
        projected = []
        for entry in entries:
            if not isinstance(entry, Mapping):
                projected.append(entry)
                continue
            item = dict(entry)
            item.pop("solution_path", None)
            projected.append(item)
        sanitized[key] = projected
    _reject_outcomes(sanitized, label)


def _finite_number(value: object, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be numeric, not boolean")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} is not numeric") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label} is not finite")
    return number


def _nonnegative_int(value: object, label: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{label} must be a nonnegative integer")
    return value


def guard_seconds(limit_s: int | float) -> int:
    limit = _finite_number(limit_s, "time limit")
    if limit < 10:
        raise ValueError("G7R2 pilot accepts production limits of at least 10 seconds")
    return int(math.ceil(max(10.0, 0.02 * limit)))


def validate_timing_amendment(root: Path) -> dict:
    root = Path(root).resolve()
    path = root / TIMING_AMENDMENT_PATH
    if digest(path) != EXPECTED_TIMING_AMENDMENT_SHA256:
        raise ValueError("timing amendment differs from the locked preimplementation record")
    amendment = read_json(path)
    expected = {
        "schema_version": 1,
        "amendment_id": "G8-TIMING-20261112",
        "status": "LOCKED_PREIMPLEMENTATION",
        "archived_batches_analysis_use": "FORBIDDEN",
        "nominal_limits_s": list(PILOT_LIMITS_S),
        "guard_rule": "ceil(max(10.0, 0.02*T))",
        "new_freeze_id": "G7R2",
        "main_g8_restart": "all 320 rows from row 1 without resume",
    }
    for key, value in expected.items():
        if amendment.get(key) != value:
            raise ValueError(f"timing amendment field changed: {key}")
    pilot = amendment.get("required_pilot", {})
    if (
        pilot.get("purpose") != "timing_only"
        or pilot.get("limit_strata_s") != list(PILOT_LIMITS_S)
        or pilot.get("seeds") != list(PILOT_SEEDS)
        or pilot.get("configurations_per_block") != 4
        or pilot.get("planned_runs") != 40
        or pilot.get("objective_inspection") != "FORBIDDEN"
        or pilot.get("pool_with_main_g8") is not False
    ):
        raise ValueError("timing pilot declaration differs from the locked amendment")
    watchdog = amendment.get("watchdog", {})
    if (
        watchdog.get("cap_rule") != "T + 60 seconds"
        or watchdog.get("expiry_policy")
        != "TERMINATE_PROCESS_TREE_AND_STOP_AS_TIMING_PROTOCOL_FAILURE"
    ):
        raise ValueError("watchdog rule differs from the locked amendment")
    return amendment


def validate_g7r1_anchor(root: Path) -> dict:
    """Validate immutable G7R1 evidence without comparing it to live source."""

    root = Path(root).resolve()
    freeze_path = root / G7R1_FREEZE_PATH
    if digest(freeze_path) != EXPECTED_G7R1_FREEZE_SHA256:
        raise ValueError("G7R1 freeze manifest changed")
    freeze = read_json(freeze_path)
    if (
        freeze.get("gate") != "G7R1"
        or freeze.get("status") != "PASS"
        or freeze.get("initial_count") != 80
        or freeze.get("run_count") != 320
        or freeze.get("frozen_matrix_path") != FROZEN_MATRIX_PATH
    ):
        raise ValueError("G7R1 freeze identity is invalid")
    summary = read_json(root / G7R1_SUMMARY_PATH)
    if (
        summary.get("gate") != "G7R1"
        or summary.get("status") != "PASS"
        or summary.get("freeze_manifest_sha256") != EXPECTED_G7R1_FREEZE_SHA256
    ):
        raise ValueError("G7R1 summary no longer anchors the freeze")
    if digest(root / FROZEN_MATRIX_PATH) != EXPECTED_MATRIX_SHA256:
        raise ValueError("the frozen 320-row matrix changed")
    if freeze.get("files", {}).get(FROZEN_MATRIX_PATH) != EXPECTED_MATRIX_SHA256:
        raise ValueError("G7R1 did not bind the expected frozen matrix")
    initials = freeze.get("initial_solutions")
    if (
        not isinstance(initials, list)
        or len(initials) != 80
        or len({item.get("initial_solution_id") for item in initials}) != 80
    ):
        raise ValueError("G7R1 does not contain 80 unique initial schedules")

    snapshot_manifest = read_json(root / G7R1_SNAPSHOT_MANIFEST_PATH)
    if (
        snapshot_manifest.get("status") != "PASS"
        or snapshot_manifest.get("g7r1_freeze_manifest_sha256")
        != EXPECTED_G7R1_FREEZE_SHA256
        or snapshot_manifest.get("snapshot_root") != G7R1_SNAPSHOT_ROOT
        or snapshot_manifest.get("source_count") != len(freeze.get("source_sha256", {}))
    ):
        raise ValueError("G7R1 source snapshot manifest is invalid")
    for relative, expected in freeze.get("source_sha256", {}).items():
        snapshot_path = safe_path(root, f"{G7R1_SNAPSHOT_ROOT}/{relative}")
        if digest(snapshot_path) != expected:
            raise ValueError(f"G7R1 source snapshot changed: {relative}")
    return freeze


def validate_archives(root: Path) -> list[dict[str, str]]:
    root = Path(root).resolve()
    records: list[dict[str, str]] = []
    for relative, expected in sorted(ARCHIVE_MANIFESTS.items()):
        path = safe_path(root, relative)
        if digest(path) != expected["sha256"]:
            raise ValueError(f"archived G8 manifest changed: {relative}")
        payload = read_json(path)
        if (
            payload.get("status") != expected["status"]
            or payload.get("analysis_use") != "FORBIDDEN"
            or payload.get("g7r1_freeze_manifest_sha256")
            != EXPECTED_G7R1_FREEZE_SHA256
            or payload.get("frozen_run_matrix_sha256") != EXPECTED_MATRIX_SHA256
        ):
            raise ValueError(f"archived G8 status or provenance changed: {relative}")
        files = payload.get("files")
        if not isinstance(files, list) or len(files) != payload.get("total_file_count"):
            raise ValueError(f"archived G8 file inventory is incomplete: {relative}")
        size_sum = 0
        for item in files:
            archived = safe_path(root, item["archived_path"])
            if archived.stat().st_size != item["size_bytes"] or digest(archived) != item["sha256"]:
                raise ValueError(f"archived G8 evidence changed: {item['archived_path']}")
            size_sum += item["size_bytes"]
        if size_sum != payload.get("total_size_bytes"):
            raise ValueError(f"archived G8 byte count changed: {relative}")
        records.append(
            {
                "path": relative,
                "sha256": expected["sha256"],
                "status": expected["status"],
                "analysis_use": "FORBIDDEN",
            }
        )
    return records


def select_timing_pilot_rows(matrix_rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Select the deterministic 5 x 2 x 4 timing-only pilot rows."""

    if len(matrix_rows) != 320 or len({row["run_id"] for row in matrix_rows}) != 320:
        raise ValueError("pilot selection requires the 320 unique frozen rows")
    selected: list[dict[str, str]] = []
    pilot_order = 0
    pilot_block = 0
    for limit in PILOT_LIMITS_S:
        stratum = [row for row in matrix_rows if int(row["time_limit_s"]) == limit]
        identities = sorted({(row["input_sha256"], row["instance_id"]) for row in stratum})
        if not identities:
            raise ValueError(f"frozen matrix has no {limit}-second stratum")
        input_sha, instance_id = identities[0]
        for seed in PILOT_SEEDS:
            block = [
                row
                for row in stratum
                if row["input_sha256"] == input_sha
                and row["instance_id"] == instance_id
                and int(row["seed"]) == seed
            ]
            block.sort(key=lambda row: int(row["within_block_position"]))
            if (
                len(block) != 4
                or [int(row["within_block_position"]) for row in block] != [1, 2, 3, 4]
                or {row["config_id"] for row in block} != PILOT_CONFIG_IDS
                or len({row["williams_sequence_id"] for row in block}) != 1
                or len({row["global_block_order"] for row in block}) != 1
            ):
                raise ValueError(f"pilot block is not one frozen Williams block: {limit}/{seed}")
            pilot_block += 1
            for row in block:
                pilot_order += 1
                output = {
                    "pilot_order": str(pilot_order),
                    "pilot_block_order": str(pilot_block),
                    "pilot_id": f"g7r2-t{limit}-s{seed}-{row['config_id']}",
                    "pilot_limit_stratum_s": str(limit),
                }
                output.update(row)
                selected.append(output)
    if len(selected) != 40 or len({row["pilot_id"] for row in selected}) != 40:
        raise ValueError("timing pilot plan is not exactly 40 unique rows")
    return selected


def pilot_plan_header(matrix_header: list[str]) -> list[str]:
    if not matrix_header or len(matrix_header) != len(set(matrix_header)):
        raise ValueError("frozen matrix header is invalid")
    if set(PILOT_PREFIX_FIELDS).intersection(matrix_header):
        raise ValueError("frozen matrix collides with G7R2 pilot fields")
    return [*PILOT_PREFIX_FIELDS, *matrix_header]


def _validate_revalidation_report(root: Path, candidate: dict, g7r1: dict) -> None:
    path = safe_path(root, candidate["initial_revalidation_path"])
    if digest(path) != candidate["initial_revalidation_sha256"]:
        raise ValueError("G7R2 initial revalidation report changed")
    report = read_json(path)
    _reject_outcomes(report, "initial revalidation report")
    rows = report.get("records")
    if (
        report.get("status") != "PASS"
        or report.get("reused_without_regeneration") is not True
        or report.get("record_count") != 80
        or not isinstance(rows, list)
        or len(rows) != 80
    ):
        raise ValueError("initial revalidation report is not an 80-record PASS")
    expected = {item["initial_solution_id"]: item for item in g7r1["initial_solutions"]}
    if len(expected) != 80 or {row.get("initial_solution_id") for row in rows} != set(expected):
        raise ValueError("initial revalidation identities differ from G7R1")
    for row in rows:
        item = expected[row["initial_solution_id"]]
        if (
            row.get("instance_id") != item["instance_id"]
            or row.get("seed") != item["seed"]
            or row.get("input_sha256") != item["input_sha256"]
            or row.get("solution_sha256") != item["solution_sha256"]
            or row.get("assignments_sha256") != item["assignments_sha256"]
            or row.get("logical_state_sha256") != item["logical_state_sha256"]
            or row.get("official_checker_status") != "PASS"
            or row.get("adapter_statuses")
            != {name: "PASS" for name in sorted(PILOT_CONFIG_IDS)}
        ):
            raise ValueError(f"initial revalidation differs from G7R1: {row.get('initial_solution_id')}")


def _validate_reused_initials(root: Path, candidate: dict, g7r1: dict) -> None:
    reused = candidate.get("reused_initial_solutions")
    if (
        reused != g7r1["initial_solutions"]
        or candidate.get("initial_solutions") != reused
        or candidate.get("reused_initial_count") != 80
    ):
        raise ValueError("G7R2 does not bind all 80 G7R1 initial schedules exactly")
    initial_rows = read_csv(safe_path(root, g7r1["initial_manifest_path"]))
    by_id = {row["initial_solution_id"]: row for row in initial_rows}
    if len(by_id) != 80:
        raise ValueError("G7R1 initial manifest is not 80 unique rows")
    for item in reused:
        for path_key, hash_key in (
            ("input_path", "input_sha256"),
            ("solution_path", "solution_sha256"),
            ("assignments_path", "assignments_sha256"),
        ):
            if digest(safe_path(root, item[path_key])) != item[hash_key]:
                raise ValueError(f"reused initial evidence changed: {item[path_key]}")
        validate_initial_evidence(root, g7r1, item, by_id[item["initial_solution_id"]])


def validate_pilot_plan(root: Path, candidate: dict) -> list[dict[str, str]]:
    path = safe_path(root, candidate["timing_pilot_plan_path"])
    if digest(path) != candidate["timing_pilot_plan_sha256"]:
        raise ValueError("timing pilot plan changed")
    actual = read_csv(path)
    matrix = read_csv(root / FROZEN_MATRIX_PATH)
    expected = select_timing_pilot_rows(matrix)
    if actual != expected or candidate.get("timing_pilot_plan_count") != 40:
        raise ValueError("timing pilot plan is not the deterministic 40-row selection")
    selected_instances = {
        int(row["time_limit_s"]): (row["instance_id"], row["input_sha256"])
        for row in expected
    }
    if selected_instances != EXPECTED_PILOT_INSTANCES:
        raise ValueError("hash-selected timing pilot instances changed")
    if candidate.get("timing_pilot_selection") != {
        "limit_strata_s": list(PILOT_LIMITS_S),
        "seeds": list(PILOT_SEEDS),
        "instance_rule": "smallest (input_sha256, instance_id) within each time-limit stratum",
        "within_block_rule": "retain the frozen Williams within_block_position order",
        "configurations_per_block": 4,
        "selected_instances": {
            str(limit): {"instance_id": identity[0], "input_sha256": identity[1]}
            for limit, identity in EXPECTED_PILOT_INSTANCES.items()
        },
    }:
        raise ValueError("timing pilot selection rule changed")
    return actual


def verify_candidate_manifest(
    root: Path, manifest: dict, *, check_environment: bool = True
) -> dict:
    """Verify a candidate freeze without executing a search or reading outcomes."""

    root = Path(root).resolve()
    _reject_outcomes_with_frozen_initials(
        manifest,
        "G7R2 candidate manifest",
        initial_list_keys=("initial_solutions", "reused_initial_solutions"),
    )
    validate_timing_amendment(root)
    g7r1 = validate_g7r1_anchor(root)
    if (
        manifest.get("gate") != "G7R2-CANDIDATE"
        or manifest.get("status") != "READY_FOR_TIMING_PILOT"
        or manifest.get("schema_version") != 1
        or manifest.get("g7r1_freeze_manifest_path") != G7R1_FREEZE_PATH
        or manifest.get("g7r1_freeze_manifest_sha256") != EXPECTED_G7R1_FREEZE_SHA256
        or manifest.get("frozen_matrix_path") != FROZEN_MATRIX_PATH
        or manifest.get("frozen_matrix_sha256") != EXPECTED_MATRIX_SHA256
        or manifest.get("timing_amendment_path") != TIMING_AMENDMENT_PATH
        or manifest.get("timing_amendment_sha256") != EXPECTED_TIMING_AMENDMENT_SHA256
        or manifest.get("settings_path") != g7r1.get("settings_path")
        or manifest.get("settings_sha256") != g7r1.get("settings_sha256")
    ):
        raise ValueError("G7R2 candidate identity is invalid")
    archives = validate_archives(root)
    if manifest.get("archived_batches") != archives:
        raise ValueError("G7R2 candidate archive bindings differ")

    current_paths = g7r2_source_inventory_paths(root)
    source = manifest.get("source_sha256")
    if not isinstance(source, dict) or set(source) != set(current_paths):
        raise ValueError("G7R2 source inventory is incomplete or changed")
    for relative, expected in source.items():
        if digest(safe_path(root, relative)) != expected:
            raise ValueError(f"G7R2 source changed: {relative}")
    if canonical_hash(source) != manifest.get("source_bundle_sha256"):
        raise ValueError("G7R2 source bundle digest mismatch")
    if digest(safe_path(root, manifest["settings_path"])) != manifest["settings_sha256"]:
        raise ValueError("G7R2 search settings changed")

    environment = manifest.get("environment")
    if canonical_hash(environment) != manifest.get("environment_sha256"):
        raise ValueError("G7R2 environment digest mismatch")
    if check_environment and environment_snapshot() != environment:
        raise ValueError("current environment differs from the G7R2 candidate")
    checker = Path(manifest.get("official_checker_path", ""))
    if (
        manifest.get("official_checker_sha256") != g7r1["official_checker_sha256"]
        or not checker.is_file()
        or digest(checker) != manifest["official_checker_sha256"]
    ):
        raise ValueError("official checker differs from G7R1/G7R2")

    snapshot_path = root / G7R1_SNAPSHOT_MANIFEST_PATH
    if (
        manifest.get("g7r1_source_snapshot_manifest_path")
        != G7R1_SNAPSHOT_MANIFEST_PATH
        or manifest.get("g7r1_source_snapshot_manifest_sha256") != digest(snapshot_path)
    ):
        raise ValueError("G7R1 source snapshot is not bound by the candidate")
    if (
        manifest.get("timing_amendment_document_path")
        != TIMING_AMENDMENT_DOCUMENT_PATH
        or manifest.get("timing_amendment_document_sha256")
        != digest(root / TIMING_AMENDMENT_DOCUMENT_PATH)
    ):
        raise ValueError("timing amendment document is not bound")
    _validate_reused_initials(root, manifest, g7r1)
    _validate_revalidation_report(root, manifest, g7r1)
    validate_pilot_plan(root, manifest)
    return manifest


def verify_candidate(root: Path, *, check_environment: bool = True) -> dict:
    root = Path(root).resolve()
    return verify_candidate_manifest(
        root, read_json(root / G7R2_CANDIDATE_PATH), check_environment=check_environment
    )


def validate_timing_terminal(
    payload: dict,
    plan_row: Mapping[str, str],
    *,
    candidate_sha256: str,
    official_checker_sha256: str,
) -> dict:
    """Validate only the worker's timing disclosure for one pilot process."""

    if not isinstance(payload, dict) or set(payload) != TIMING_TERMINAL_KEYS:
        extra = sorted(set(payload) - TIMING_TERMINAL_KEYS) if isinstance(payload, dict) else []
        missing = sorted(TIMING_TERMINAL_KEYS - set(payload)) if isinstance(payload, dict) else []
        raise ValueError(f"timing terminal allowlist mismatch; extra={extra}, missing={missing}")
    _reject_outcomes(payload, "timing terminal")
    if (
        payload["schema_version"] != 1
        or payload["execution_stage"] != "timing_pilot"
        or payload["status"] != "completed"
        or payload["fatal"] is not False
        or payload["error_type"] not in (None, "NA", "")
        or payload["run_id"] != plan_row["run_id"]
        or payload["config_id"] != plan_row["config_id"]
        or payload["validation_status"] != "pass"
        or payload["timing_status"] != "eligible"
        or payload["g7r2_candidate_manifest_sha256"] != candidate_sha256
        or payload["official_checker_sha256"] != official_checker_sha256
    ):
        raise ValueError("timing terminal does not report a valid completed pilot run")
    limit = _finite_number(payload["time_limit_s"], "time_limit_s")
    if limit != float(plan_row["time_limit_s"]):
        raise ValueError("timing terminal time limit differs from the pilot plan")
    guard = _finite_number(payload["guard_time_s"], "guard_time_s")
    admission = _finite_number(payload["admission_budget_s"], "admission_budget_s")
    if guard != guard_seconds(limit) or admission != limit - guard:
        raise ValueError("timing terminal guard/admission budget differs from the amendment")
    start = _nonnegative_int(payload["timed_start_ns"], "timed_start_ns")
    admission_deadline = _nonnegative_int(
        payload["admission_deadline_ns"], "admission_deadline_ns"
    )
    hard_deadline = _nonnegative_int(payload["hard_deadline_ns"], "hard_deadline_ns")
    engine_return = _nonnegative_int(payload["engine_return_ns"], "engine_return_ns")
    if admission_deadline != start + int(admission * 1e9):
        raise ValueError("admission deadline is inconsistent")
    if hard_deadline != start + int(limit * 1e9):
        raise ValueError("hard deadline is inconsistent")
    if not (
        start <= admission_deadline <= hard_deadline
        and start <= engine_return <= hard_deadline
    ):
        raise ValueError("timing terminal deadlines are not ordered")
    wall = _finite_number(payload["search_wall_time_s"], "search_wall_time_s")
    drain = _finite_number(payload["drain_time_s"], "drain_time_s")
    overrun = _finite_number(payload["hard_deadline_overrun_s"], "hard_deadline_overrun_s")
    if not math.isclose(wall, (engine_return - start) / 1e9, rel_tol=0, abs_tol=1e-9):
        raise ValueError("search wall time differs from the recorded clocks")
    if not math.isclose(
        drain, max(0, engine_return - admission_deadline) / 1e9, rel_tol=0, abs_tol=1e-9
    ):
        raise ValueError("drain time differs from the recorded clocks")
    if overrun != 0.0:
        raise ValueError("pilot worker crossed the hard deadline")
    rollback_count = _nonnegative_int(payload["rollback_count"], "rollback_count")
    if _finite_number(payload["rollback_time_s"], "rollback_time_s") < 0:
        raise ValueError("rollback_time_s must be nonnegative")
    rollback_finished = payload["rollback_finished_ns"]
    if rollback_count:
        rollback_finished = _nonnegative_int(rollback_finished, "rollback_finished_ns")
        if not start <= rollback_finished <= engine_return:
            raise ValueError("rollback finish is outside the timed engine interval")
    elif rollback_finished not in (None, "NA"):
        raise ValueError("rollback finish must be unavailable when no rollback occurred")

    operation_started = payload["last_operation_started_ns"]
    operation_finished = payload["last_operation_finished_ns"]
    if (operation_started in (None, "NA")) != (operation_finished in (None, "NA")):
        raise ValueError("last operation timestamps must be both available or both unavailable")
    if operation_started not in (None, "NA"):
        operation_started = _nonnegative_int(operation_started, "last_operation_started_ns")
        operation_finished = _nonnegative_int(operation_finished, "last_operation_finished_ns")
        if not start <= operation_started < admission_deadline:
            raise ValueError("last operation was not admitted before the admission deadline")
        if not operation_started <= operation_finished <= engine_return:
            raise ValueError("last operation timestamps are not ordered within the engine interval")

    timed_out = payload["timed_out"]
    if type(timed_out) is not bool:
        raise ValueError("timed_out must be a Boolean")
    expected_reason = "admission_cutoff" if timed_out else "search_completed"
    if payload["termination_reason"] != expected_reason:
        raise ValueError("termination reason and timeout flag disagree")
    if timed_out and engine_return < admission_deadline:
        raise ValueError("a timed-out search returned before its admission deadline")
    return payload


def verify_timing_pilot_summary(root: Path, candidate: dict) -> dict:
    """Verify PASS using only timing terminals and controller lifecycle records."""

    root = Path(root).resolve()
    path = root / G7R2_PILOT_SUMMARY_PATH
    summary = read_json(path)
    _reject_outcomes(summary, "timing pilot summary")
    candidate_sha = digest(root / G7R2_CANDIDATE_PATH)
    plan = validate_pilot_plan(root, candidate)
    records = summary.get("records")
    if (
        summary.get("gate") != "G7R2-TIMING-PILOT"
        or summary.get("status") != "PASS"
        or summary.get("candidate_manifest_sha256") != candidate_sha
        or summary.get("pilot_plan_sha256") != candidate["timing_pilot_plan_sha256"]
        or summary.get("planned_runs") != 40
        or summary.get("completed_runs") != 40
        or summary.get("eligible_runs") != 40
        or summary.get("validation_passes") != 40
        or summary.get("hard_deadline_overruns") != 0
        or summary.get("watchdog_failures") != 0
        or not isinstance(records, list)
        or len(records) != 40
    ):
        raise ValueError("timing pilot summary is not an exact 40/40 PASS")
    for plan_row, record in zip(plan, records, strict=True):
        if (
            record.get("pilot_id") != plan_row["pilot_id"]
            or record.get("run_id") != plan_row["run_id"]
            or record.get("watchdog_status") != "pass"
            or record.get("validation_status") != "pass"
            or record.get("timing_status") != "eligible"
            or record.get("hard_deadline_overrun_s") != 0.0
        ):
            raise ValueError("timing pilot record differs from the plan or PASS rule")
        terminal_path = safe_path(root, record["timing_terminal_path"])
        lifecycle_path = safe_path(root, record["lifecycle_path"])
        if (
            digest(terminal_path) != record["timing_terminal_sha256"]
            or digest(lifecycle_path) != record["lifecycle_sha256"]
        ):
            raise ValueError("timing pilot evidence changed")
        lifecycle = read_json(lifecycle_path)
        _reject_outcomes(lifecycle, "timing pilot lifecycle")
        cap = _finite_number(lifecycle.get("external_process_cap_s"), "external_process_cap_s")
        elapsed = _finite_number(lifecycle.get("process_elapsed_s"), "process_elapsed_s")
        if (
            lifecycle.get("pilot_id") != plan_row["pilot_id"]
            or lifecycle.get("run_id") != plan_row["run_id"]
            or lifecycle.get("attempt_id") != record.get("attempt_id")
            or lifecycle.get("watchdog_status") != "pass"
            or lifecycle.get("process_exit_code") != 0
            or cap != float(plan_row["time_limit_s"]) + 60.0
            or elapsed < 0
            or elapsed > cap
        ):
            raise ValueError("timing pilot lifecycle is not a watchdog PASS")
        terminal = read_json(terminal_path)
        validate_timing_terminal(
            terminal,
            plan_row,
            candidate_sha256=candidate_sha,
            official_checker_sha256=candidate["official_checker_sha256"],
        )
        # The controller's process timer is independent of the worker's search
        # clock.  It includes launch and post-search validation, so it cannot be
        # shorter than the worker-reported timed interval (apart from sub-ms
        # scheduling/serialization resolution).
        if elapsed + 0.001 < float(terminal["search_wall_time_s"]):
            raise ValueError("controller process time is shorter than worker search time")
        if terminal["attempt_id"] != record.get("attempt_id"):
            raise ValueError("timing terminal attempt identity differs from the summary")
    return summary


def verify_final_manifest(
    root: Path, manifest: dict, *, check_environment: bool = True
) -> dict:
    root = Path(root).resolve()
    _reject_outcomes_with_frozen_initials(
        manifest,
        "G7R2 final manifest",
        initial_list_keys=("initial_solutions",),
    )
    candidate = verify_candidate(root, check_environment=check_environment)
    candidate_sha = digest(root / G7R2_CANDIDATE_PATH)
    if (
        manifest.get("gate") != "G7R2"
        or manifest.get("status") != "PASS"
        or manifest.get("schema_version") != 1
        or manifest.get("candidate_manifest_path") != G7R2_CANDIDATE_PATH
        or manifest.get("candidate_manifest_sha256") != candidate_sha
        or manifest.get("source_sha256") != candidate["source_sha256"]
        or manifest.get("source_bundle_sha256") != candidate["source_bundle_sha256"]
        or manifest.get("environment_sha256") != candidate["environment_sha256"]
        or manifest.get("official_checker_sha256") != candidate["official_checker_sha256"]
        or manifest.get("settings_path") != candidate["settings_path"]
        or manifest.get("settings_sha256") != candidate["settings_sha256"]
        or manifest.get("initial_solutions") != candidate["initial_solutions"]
        or manifest.get("frozen_matrix_sha256") != EXPECTED_MATRIX_SHA256
        or manifest.get("initial_count") != 80
        or manifest.get("pilot_run_count") != 40
        or manifest.get("planned_main_run_count") != 320
    ):
        raise ValueError("G7R2 final manifest identity is invalid")
    pilot = verify_timing_pilot_summary(root, candidate)
    if (
        manifest.get("timing_pilot_summary_path") != G7R2_PILOT_SUMMARY_PATH
        or manifest.get("timing_pilot_summary_sha256")
        != digest(root / G7R2_PILOT_SUMMARY_PATH)
        or manifest.get("timing_pilot_status") != pilot["status"]
    ):
        raise ValueError("G7R2 final manifest does not bind the PASS pilot")
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise ValueError("G7R2 final file map is missing")
    required = {
        G7R2_CANDIDATE_PATH,
        G7R2_PILOT_SUMMARY_PATH,
        G7R2_PILOT_PLAN_PATH,
        G7R2_REVALIDATION_PATH,
    }
    for record in pilot["records"]:
        required.update((record["timing_terminal_path"], record["lifecycle_path"]))
    if not required.issubset(files):
        raise ValueError("G7R2 final manifest omits pilot evidence")
    for relative, expected in files.items():
        if digest(safe_path(root, relative)) != expected:
            raise ValueError(f"G7R2 final evidence changed: {relative}")
    return manifest


def verify_final_freeze(root: Path, *, check_environment: bool = True) -> dict:
    root = Path(root).resolve()
    freeze_path = root / G7R2_FINAL_PATH
    summary = read_json(root / G7R2_SUMMARY_PATH)
    if (
        summary.get("gate") != "G7R2"
        or summary.get("status") != "PASS"
        or summary.get("freeze_manifest_sha256") != digest(freeze_path)
    ):
        raise ValueError("G7R2 summary does not bind a PASS final manifest")
    return verify_final_manifest(
        root, read_json(freeze_path), check_environment=check_environment
    )


__all__ = [
    "ARCHIVE_MANIFESTS",
    "EXPECTED_G7R1_FREEZE_SHA256",
    "EXPECTED_MATRIX_SHA256",
    "EXPECTED_PILOT_INSTANCES",
    "EXPECTED_TIMING_AMENDMENT_SHA256",
    "FROZEN_MATRIX_PATH",
    "G7R1_FREEZE_PATH",
    "G7R1_SNAPSHOT_MANIFEST_PATH",
    "G7R2_CANDIDATE_PATH",
    "G7R2_FINAL_PATH",
    "G7R2_PILOT_PLAN_PATH",
    "G7R2_PILOT_RELATIVE",
    "G7R2_PILOT_SUMMARY_PATH",
    "G7R2_REVALIDATION_PATH",
    "G7R2_SUMMARY_PATH",
    "PILOT_CONFIG_IDS",
    "PILOT_LIMITS_S",
    "PILOT_PREFIX_FIELDS",
    "PILOT_SEEDS",
    "TIMING_AMENDMENT_DOCUMENT_PATH",
    "TIMING_AMENDMENT_PATH",
    "TIMING_TERMINAL_KEYS",
    "g7r2_source_inventory_paths",
    "guard_seconds",
    "pilot_plan_header",
    "select_timing_pilot_rows",
    "validate_archives",
    "validate_g7r1_anchor",
    "validate_pilot_plan",
    "validate_timing_amendment",
    "validate_timing_terminal",
    "verify_candidate",
    "verify_candidate_manifest",
    "verify_final_freeze",
    "verify_final_manifest",
    "verify_timing_pilot_summary",
]
