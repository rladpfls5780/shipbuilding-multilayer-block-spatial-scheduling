"""Build the preregistered G9 tables from the publication-last G8 bundle.

The analyzer treats ``g8_summary.selected_attempts`` as the only selection
authority.  Unselected attempts remain provenance only and cannot enter a
table.  A PASS summary is published last, after every dependency has been
rehashed and every table has been atomically replaced.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import shutil
import statistics
import sys
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Iterable, Mapping, Sequence
from g9_r2_contract import FINAL_PATH, MANIFEST_PATH, RULES_PATH, PROTOCOL_VERSION, effective_rules, validate_timing_row, reject_failed_batch


EXPECTED_CONFIGS = {"full_m2", "full_reference", "merge_m2", "merge_reference"}
EXPECTED_CONFIG_IDENTITY = {
    "full_m2": ("full", "m2"),
    "full_reference": ("full", "reference"),
    "merge_m2": ("merge", "m2"),
    "merge_reference": ("merge", "reference"),
}
EXPECTED_INSTANCE_COUNT = 16
EXPECTED_SEEDS_PER_INSTANCE = 5
EXPECTED_RUN_COUNT = (
    EXPECTED_INSTANCE_COUNT * EXPECTED_SEEDS_PER_INSTANCE * len(EXPECTED_CONFIGS)
)
TIE_TOLERANCE = 1e-6
PREANALYSIS_RULES_PATH = RULES_PATH

TABLE_HEADERS = {
    "table6_search_opportunity.csv": [
        "instance_id", "time_limit_s", "n_valid_four_config_seed_blocks",
        "full_m2_feasibility_checks", "full_reference_feasibility_checks",
        "median_seed_level_full_m2_to_reference_check_ratio",
        "merge_m2_feasibility_checks", "merge_reference_feasibility_checks",
        "full_m2_completed_iterations", "full_reference_completed_iterations",
        "median_seed_level_full_m2_to_reference_iteration_ratio",
        "merge_m2_completed_iterations", "merge_reference_completed_iterations",
        "analysis_status", "exclusion_reason",
    ],
    "table7a_schedule_quality.csv": [
        "instance_id", "dataset", "time_limit_s", "witness_class",
        "n_valid_seed_pairs", "median_full_m2_objective",
        "median_merge_m2_objective", "median_symmetric_full_gain_pct",
        "median_tardiness_difference_merge_minus_full",
        "median_load_gap_difference_merge_minus_full",
        "median_preference_loss_difference_merge_minus_full", "effect_sign",
    ],
    "table7a_incomplete_instances.csv": [
        "instance_id", "witness_class", "num_valid_pairs", "num_planned_pairs",
        "failed_or_missing_pairs", "exclusion_reason", "median_available_gain_pct",
    ],
    "table7a_statistical_summary.csv": [
        "analysis_set", "num_planned_instances", "num_analyzed_complete_instances",
        "num_excluded_incomplete_instances", "num_non_ties", "num_positive",
        "num_ties", "num_negative", "median_symmetric_gain_pct", "min_gain_pct",
        "max_gain_pct", "exact_sign_test_p", "interpretation",
    ],
    "table7b_interaction_diagnostic.csv": [
        "instance_id", "n_valid_four_config_seed_blocks",
        "median_full_gain_m2_pct", "median_full_gain_reference_pct",
        "median_seed_level_interaction_pp",
    ],
}

MATRIX_IDENTITY_FIELDS = (
    "global_run_order", "global_block_order",
    "williams_sequence_id", "within_block_position", "run_id", "instance_id",
    "dataset", "input_sha256", "num_blocks", "time_limit_s", "seed", "config_id",
    "representation", "checking_method", "initial_solution_id",
    "initial_solution_sha256",
)

FINITE_FLOAT_FIELDS = (
    "time_limit_s", "wall_time_s", "guard_time_s", "admission_budget_s",
    "drain_time_s", "hard_deadline_overrun_s", "rollback_time_s",
    "solution_write_time_s", "official_validation_time_s", "reported_objective",
    "recomputed_objective", "objective_abs_difference", "obj1_tardiness",
    "obj2_load_gap", "obj3_preference_loss",
)

NONNEGATIVE_INTEGER_FIELDS = (
    "candidate_feasibility_checks", "alns_iterations_completed",
)

SHA_FIELDS = (
    "input_sha256", "initial_solution_sha256", "g7_freeze_manifest_sha256",
    "official_checker_sha256", "solution_sha256", "log_sha256", "code_sha256",
    "config_sha256", "environment_sha256",
)


class AnalysisError(RuntimeError):
    """Raised when a frozen dependency or analysis invariant is violated."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_json_sha256(value: object) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise AnalysisError(f"missing required JSON: {path}") from exc
    if not isinstance(value, dict):
        raise AnalysisError(f"expected a JSON object: {path}")
    return value


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    try:
        stream = path.open(encoding="utf-8-sig", newline="")
    except FileNotFoundError as exc:
        raise AnalysisError(f"missing required CSV: {path}") from exc
    with stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames is None or len(reader.fieldnames) != len(set(reader.fieldnames)):
            raise AnalysisError(f"invalid or duplicate CSV header: {path}")
        rows = [dict(row) for row in reader]
    return list(reader.fieldnames), rows


def inside(root: Path, relative: object, label: str) -> Path:
    value = str(relative)
    candidate = Path(value)
    if candidate.is_absolute():
        raise AnalysisError(f"{label} must be experiment-relative: {value}")
    resolved = (root / candidate).resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise AnalysisError(f"{label} escapes experiment root: {value}")
    return resolved


def require_sha(value: str, label: str) -> None:
    if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
        raise AnalysisError(f"{label} is not a lowercase SHA-256 digest")


def finite_float(value: object, label: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise AnalysisError(f"{label} is not numeric: {value!r}") from exc
    if not math.isfinite(result):
        raise AnalysisError(f"{label} is not finite")
    return result


def nonnegative_int(value: object, label: str) -> int:
    try:
        result = int(str(value))
    except (TypeError, ValueError) as exc:
        raise AnalysisError(f"{label} is not an integer: {value!r}") from exc
    if str(result) != str(value).strip() or result < 0:
        raise AnalysisError(f"{label} is not a canonical nonnegative integer: {value!r}")
    return result


def fmt(value: float | int | str | None) -> str:
    if value is None:
        return "NA"
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return str(value)
    if not math.isfinite(value):
        raise AnalysisError("attempted to publish a non-finite table value")
    return format(value, ".17g")


def median(values: Iterable[float | int]) -> float:
    materialized = list(values)
    if not materialized:
        raise AnalysisError("median requested for an empty sequence")
    return float(statistics.median(materialized))


def symmetric_gain(full: float, merge: float) -> float:
    """Return the preregistered Full gain, applying tie rules first."""
    if abs(merge - full) <= TIE_TOLERANCE:
        return 0.0
    denominator = abs(merge) + abs(full)
    if denominator == 0.0:
        return 0.0
    return 200.0 * (merge - full) / denominator


def exact_two_sided_sign_p(positive: int, negative: int) -> float:
    non_ties = positive + negative
    if non_ties <= 0:
        raise AnalysisError("exact sign test needs at least one non-tie")
    tail = min(positive, negative)
    probability = Fraction(
        2 * sum(math.comb(non_ties, index) for index in range(tail + 1)),
        2 ** non_ties,
    )
    return float(min(Fraction(1, 1), probability))


def load_preanalysis_rules(root: Path) -> tuple[dict, dict[str, str]]:
    path = root / PREANALYSIS_RULES_PATH
    actual_sha = sha256_file(path)
    try:
        rules = effective_rules(root)
    except (ValueError, OSError, KeyError) as exc:
        raise AnalysisError(str(exc)) from exc
    if (
        rules.get("schema_version") != 1
        or rules.get("status") != "frozen_preoutcome"
        or int(rules.get("selection", {}).get("expected_run_ids", -1)) != EXPECTED_RUN_COUNT
        or float(
            rules.get("table7_primary", {}).get("objective_tie_tolerance_abs", -1)
        ) != TIE_TOLERANCE
        or int(rules.get("primary_test", {}).get("minimum_non_ties", -1)) != 6
    ):
        raise AnalysisError("G9 preanalysis rules do not encode the frozen analysis contract")
    return rules, {"path": PREANALYSIS_RULES_PATH, "sha256": actual_sha}


def write_csv(path: Path, header: list[str], rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=header, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            if set(row) != set(header):
                raise AnalysisError(
                    f"row keys differ from {path.name} header: "
                    f"missing={sorted(set(header) - set(row))}, "
                    f"extra={sorted(set(row) - set(header))}"
                )
            writer.writerow({key: fmt(row[key]) for key in header})
        stream.flush()
        os.fsync(stream.fileno())


def write_json(path: Path, value: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def verify_matrix(rows: list[dict[str, str]], manifest: Mapping[str, object]) -> dict[str, dict[str, str]]:
    if len(rows) != EXPECTED_RUN_COUNT or len(rows) != int(manifest.get("run_count", -1)):
        raise AnalysisError(
            f"frozen matrix must have {EXPECTED_RUN_COUNT} rows; found {len(rows)}"
        )
    required = set(MATRIX_IDENTITY_FIELDS) | {"design_status", "run_status"}
    if any(not required.issubset(row) for row in rows):
        raise AnalysisError("frozen matrix is missing required identity fields")
    ordered = sorted(rows, key=lambda row: nonnegative_int(row["global_run_order"], "global_run_order"))
    if [int(row["global_run_order"]) for row in ordered] != list(range(1, len(rows) + 1)):
        raise AnalysisError("frozen global_run_order is not contiguous from one")
    by_id = {row["run_id"]: row for row in ordered}
    if len(by_id) != len(ordered):
        raise AnalysisError("frozen run_id values are not unique")
    blocks: dict[int, list[dict[str, str]]] = defaultdict(list)
    for row in ordered:
        if row["design_status"] != "ready" or row["run_status"] != "planned":
            raise AnalysisError(f"frozen row is not ready/planned: {row['run_id']}")
        blocks[int(row["global_block_order"])].append(row)
    if sorted(blocks) != list(range(1, EXPECTED_INSTANCE_COUNT * EXPECTED_SEEDS_PER_INSTANCE + 1)):
        raise AnalysisError("frozen global_block_order is not contiguous")
    for number, block in blocks.items():
        block.sort(key=lambda row: int(row["within_block_position"]))
        if [int(row["within_block_position"]) for row in block] != [1, 2, 3, 4]:
            raise AnalysisError(f"frozen block {number} does not have positions 1..4")
        if {row["config_id"] for row in block} != EXPECTED_CONFIGS:
            raise AnalysisError(f"frozen block {number} lacks the four planned configurations")
        for row in block:
            if (row["representation"], row["checking_method"]) != EXPECTED_CONFIG_IDENTITY[
                row["config_id"]
            ]:
                raise AnalysisError(f"frozen treatment identity is inconsistent: {row['run_id']}")
        common = {
            (row["instance_id"], row["seed"], row["input_sha256"], row["time_limit_s"],
             row["initial_solution_id"], row["initial_solution_sha256"])
            for row in block
        }
        if len(common) != 1:
            raise AnalysisError(f"frozen block {number} is not paired")
    instances: dict[str, set[int]] = defaultdict(set)
    for row in ordered:
        instances[row["instance_id"]].add(int(row["seed"]))
    if len(instances) != EXPECTED_INSTANCE_COUNT:
        raise AnalysisError(f"expected {EXPECTED_INSTANCE_COUNT} frozen instances")
    if len({tuple(sorted(seeds)) for seeds in instances.values()}) != 1:
        raise AnalysisError("the five frozen seeds are not common to every instance")
    for instance_id, seeds in instances.items():
        if len(seeds) != EXPECTED_SEEDS_PER_INSTANCE:
            raise AnalysisError(f"{instance_id} does not have five frozen seeds")
        identity = {
            (row["dataset"], row["input_sha256"], row["num_blocks"], row["time_limit_s"])
            for row in ordered if row["instance_id"] == instance_id
        }
        if len(identity) != 1:
            raise AnalysisError(f"{instance_id} changes identity across frozen seeds")
    return by_id


def selected_rows(
    root: Path,
    g8_summary: Mapping[str, object],
    matrix_by_id: Mapping[str, dict[str, str]],
    freeze_manifest: Mapping[str, object],
    freeze_sha256: str,
) -> tuple[list[dict[str, str]], Path]:
    selected = g8_summary.get("selected_attempts")
    if not isinstance(selected, dict) or any(
        not isinstance(run_id, str) or not isinstance(attempt_id, str) or not attempt_id
        for run_id, attempt_id in selected.items()
    ):
        raise AnalysisError("G8 selected_attempts must be a nonempty string mapping")
    if set(selected) != set(matrix_by_id) or len(set(selected.values())) != len(selected):
        raise AnalysisError("G8 must select exactly one unique attempt per frozen run_id")
    for key in ("planned_run_count", "selected_complete_run_count"):
        if int(g8_summary.get(key, -1)) != len(matrix_by_id):
            raise AnalysisError(f"G8 {key} does not cover the frozen matrix")
    if g8_summary.get("missing_selected_run_ids") not in ([], None):
        raise AnalysisError("G8 PASS summary reports missing selected runs")
    if g8_summary.get("incomplete_block_orders") not in ([], None):
        raise AnalysisError("G8 PASS summary reports incomplete blocks")
    if g8_summary.get("g7_freeze_manifest_sha256") != freeze_sha256:
        raise AnalysisError("G8 and G7 freeze-manifest hashes differ")
    optimization_path = inside(
        root, g8_summary.get("optimization_runs_path", ""), "optimization_runs_path"
    )
    schema_header, _ = read_csv(root / "schemas" / "optimization_runs.csv")
    actual_header, attempts = read_csv(optimization_path)
    try:
        reject_failed_batch(root, attempts)
    except (ValueError, OSError) as exc:
        raise AnalysisError(str(exc)) from exc
    if actual_header != schema_header:
        raise AnalysisError("G8 optimization_runs header differs from its frozen schema")
    by_pair: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for row in attempts:
        by_pair[(row.get("run_id", ""), row.get("attempt_id", ""))].append(row)
    chosen: list[dict[str, str]] = []
    for run_id in sorted(selected):
        matches = by_pair.get((run_id, selected[run_id]), [])
        if len(matches) != 1:
            raise AnalysisError(f"selected attempt join is not one-to-one: {run_id}")
        row = matches[0]
        frozen = matrix_by_id[run_id]
        for field in MATRIX_IDENTITY_FIELDS:
            if row.get(field) != frozen.get(field):
                raise AnalysisError(f"selected {run_id} differs from frozen {field}")
        if row.get("g7_freeze_manifest_sha256") != freeze_sha256:
            raise AnalysisError(f"selected {run_id} has a different G7 freeze hash")
        bindings = {
            "code_sha256": freeze_manifest.get("source_bundle_sha256"),
            "config_sha256": freeze_manifest.get("settings_sha256"),
            "environment_sha256": freeze_manifest.get("environment_sha256"),
            "official_checker_sha256": freeze_manifest.get("official_checker_sha256"),
        }
        for field, expected in bindings.items():
            if row.get(field) != expected:
                raise AnalysisError(f"selected {run_id} differs from frozen {field}")
        if row.get("run_status") != "completed" or row.get("validation_status") != "pass":
            raise AnalysisError(f"selected {run_id} is not completed with official PASS")
        try:
            validate_timing_row(row)
        except (ValueError, KeyError, TypeError) as exc:
            raise AnalysisError(f"selected {run_id}: {exc}") from exc
        for field in FINITE_FLOAT_FIELDS:
            finite_float(row.get(field), f"{run_id}.{field}")
        for field in NONNEGATIVE_INTEGER_FIELDS:
            nonnegative_int(row.get(field), f"{run_id}.{field}")
        for field in SHA_FIELDS:
            require_sha(row.get(field, ""), f"{run_id}.{field}")
        reported = finite_float(row["reported_objective"], f"{run_id}.reported_objective")
        recomputed = finite_float(row["recomputed_objective"], f"{run_id}.recomputed_objective")
        difference = finite_float(row["objective_abs_difference"], f"{run_id}.objective_abs_difference")
        if not math.isclose(difference, abs(reported - recomputed), rel_tol=0.0, abs_tol=1e-9):
            raise AnalysisError(f"selected {run_id} has inconsistent objective difference")
        if not math.isclose(reported, recomputed, rel_tol=1e-12, abs_tol=TIE_TOLERANCE):
            raise AnalysisError(f"selected {run_id} engine/official objective mismatch")
        chosen.append(row)
    chosen.sort(key=lambda row: int(row["global_run_order"]))
    return chosen, optimization_path


def derive_witness_classes(
    root: Path,
    instance_ids: set[str],
    freeze_manifest: Mapping[str, object],
    preanalysis_rules: Mapping[str, object],
) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    summary_path = root / "runs" / "gates" / "G4" / "g4_summary.json"
    records_path = root / "runs" / "gates" / "G4" / "witness_records.csv"
    summary = read_json(summary_path)
    summary_sha = sha256_file(summary_path)
    frozen_input = preanalysis_rules.get("frozen_input_bindings", {})
    if summary_sha != frozen_input.get("g4_summary_sha256"):
        raise AnalysisError("G4 summary differs from the directly frozen G9 binding")
    if summary.get("status") != "PASS" or summary.get("complete") is not True:
        raise AnalysisError("G4 summary is not complete PASS")
    records_sha = sha256_file(records_path)
    if records_sha != summary.get("witness_records_sha256"):
        raise AnalysisError("G4 witness-record hash differs from its PASS summary")
    _, records = read_csv(records_path)
    if len(records) != EXPECTED_INSTANCE_COUNT * EXPECTED_SEEDS_PER_INSTANCE:
        raise AnalysisError("G4 witness records do not contain the frozen 16x5 coverage")
    if (
        int(summary.get("planned_record_count", -1)) != len(records)
        or int(summary.get("actual_record_count", -1)) != len(records)
        or int(summary.get("failure_count", -1)) != 0
    ):
        raise AnalysisError("G4 PASS summary record counts do not match the frozen CSV")
    grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in records:
        grouped[row.get("instance_id", "")].append(row)
    if set(grouped) != instance_ids:
        raise AnalysisError("G4 witness instances differ from the frozen G8 design")
    recognized_terminal_statuses = {
        "witness_found", "attempt_cap_reached", "base_cap_reached",
        "state_complete", "no_common_extension", "failed",
    }
    common_seed_set: tuple[int, ...] | None = None
    classes: dict[str, str] = {}
    for instance_id in sorted(instance_ids):
        rows = grouped[instance_id]
        if len(rows) != EXPECTED_SEEDS_PER_INSTANCE:
            raise AnalysisError(f"G4 seed coverage is incomplete: {instance_id}")
        try:
            seeds = tuple(sorted(int(row["search_seed"]) for row in rows))
        except (KeyError, ValueError) as exc:
            raise AnalysisError(f"G4 search seed is invalid: {instance_id}") from exc
        if len(set(seeds)) != EXPECTED_SEEDS_PER_INSTANCE:
            raise AnalysisError(f"G4 search seeds are duplicated: {instance_id}")
        if common_seed_set is None:
            common_seed_set = seeds
        elif seeds != common_seed_set:
            raise AnalysisError(f"G4 search seeds are not common across instances: {instance_id}")
        statuses = {row.get("terminal_status") for row in rows}
        if not statuses.issubset(recognized_terminal_statuses):
            raise AnalysisError(f"G4 has an unrecognized terminal status: {instance_id}")
        if "failed" in statuses:
            raise AnalysisError(f"G4 PASS bundle contains a failed seed: {instance_id}")
        strict = []
        for row in rows:
            is_strict = row.get("strict_witness") == "1"
            if is_strict:
                if not (
                    row.get("certificate_status") == "pass"
                    and row.get("full_m2_accept") == "1"
                    and row.get("full_reference_accept") == "1"
                    and row.get("merge_m2_accept") == "0"
                    and row.get("merge_reference_accept") == "0"
                ):
                    raise AnalysisError(f"G4 strict witness is not independently confirmed: {instance_id}")
                strict.append(row)
        if strict:
            classes[instance_id] = "witness_confirmed"
        else:
            classes[instance_id] = "not_confirmed_within_budget"
    if int(summary.get("witness_count", -1)) != sum(
        row.get("strict_witness") == "1" for row in records
    ):
        raise AnalysisError("G4 PASS summary witness count differs from the frozen CSV")
    dependencies = {
        "g4_summary": {
            "path": "runs/gates/G4/g4_summary.json", "sha256": summary_sha,
        },
        "g4_witness_records": {
            "path": "runs/gates/G4/witness_records.csv", "sha256": records_sha,
        },
    }
    return classes, dependencies


def bind_g6(
    root: Path,
    instance_ids: set[str],
    freeze_manifest: Mapping[str, object],
    preanalysis_rules: Mapping[str, object],
) -> tuple[dict[str, object], dict[str, dict[str, str]]]:
    frozen_g6 = preanalysis_rules.get("g6_bindings", {})
    summary_path = inside(root, frozen_g6.get("summary_path", ""), "G6 summary path")
    table_path = inside(root, frozen_g6.get("table_path", ""), "G6 table path")
    summary = read_json(summary_path)
    summary_sha = sha256_file(summary_path)
    if summary_sha != frozen_g6.get("summary_sha256"):
        raise AnalysisError("G6 summary differs from the directly frozen G9 binding")
    if summary.get("status") != "PASS" or summary.get("complete") is not True:
        raise AnalysisError("G6 summary is not complete PASS")
    table_sha = sha256_file(table_path)
    if table_sha != frozen_g6.get("table_sha256"):
        raise AnalysisError("G6 Table 5B differs from the directly frozen G9 binding")
    if table_sha != summary.get("table5b_sha256"):
        raise AnalysisError("G6 Table 5B hash differs from its PASS summary")
    _, rows = read_csv(table_path)
    if len(rows) != EXPECTED_INSTANCE_COUNT or {row["instance_id"] for row in rows} != instance_ids:
        raise AnalysisError("G6 Table 5B must cover all 16 frozen instances")
    ratios: list[float] = []
    for row in rows:
        if (
            row.get("analysis_status") != "eligible"
            or row.get("valid_paired_repeats") != "9"
            or row.get("planned_paired_repeats") != "9"
        ):
            raise AnalysisError(f"G6 speed row is incomplete: {row.get('instance_id')}")
        ratio = finite_float(row.get("speed_ratio"), f"G6 {row.get('instance_id')} speed_ratio")
        if ratio <= 0:
            raise AnalysisError("G6 speed ratio must be positive")
        ratios.append(ratio)
    if not (
        int(summary.get("speed_instance_count", -1)) == EXPECTED_INSTANCE_COUNT
        and int(summary.get("speed_instance_count_total", -1)) == EXPECTED_INSTANCE_COUNT
        and int(summary.get("speed_instance_exclusions", -1)) == 0
        and int(summary.get("valid_speed_pairs", -1)) == 144
        # The immutable G6 summary predates a separate planned-pair field.
        # Its 16 eligible instances and the frozen 9-repeat rule imply 144.
        and int(summary.get("planned_speed_pairs", 144)) == 144
    ):
        raise AnalysisError("G6 PASS summary lacks mandatory 16/16, 144/144 coverage")
    binding = {
        "eligible_instances": len(ratios),
        "planned_instances": EXPECTED_INSTANCE_COUNT,
        "median_m2_to_reference_qps_ratio": median(ratios),
        "ratio_gt_one_count": sum(value > 1.0 for value in ratios),
        "ratio_equal_one_count": sum(value == 1.0 for value in ratios),
        "ratio_lt_one_count": sum(value < 1.0 for value in ratios),
        "interpretation": "checker_speed_only_not_g8_search_counter",
    }
    if (
        binding["planned_instances"] != int(frozen_g6.get("planned_instances", -1))
        or binding["eligible_instances"] != int(frozen_g6.get("analyzed_instances", -1))
        or binding["ratio_gt_one_count"] != int(frozen_g6.get("ratios_above_one", -1))
        or binding["ratio_equal_one_count"] != int(frozen_g6.get("ratios_equal_one", -1))
        or binding["ratio_lt_one_count"] != int(frozen_g6.get("ratios_below_one", -1))
        or frozen_g6.get("forbidden_substitution")
        != "g8_search_counters_for_checker_speed"
    ):
        raise AnalysisError("computed G6 speed result differs from the frozen G9 binding")
    dependencies = {
        "g6_summary": {
            "path": "runs/gates/G6/g6_summary.json", "sha256": summary_sha,
        },
        "g6_table5b": {
            "path": "tables/table5b_speed_full.csv", "sha256": table_sha,
        },
    }
    return binding, dependencies


def is_eligible(row: Mapping[str, str]) -> bool:
    return (
        row.get("run_status") == "completed"
        and row.get("validation_status") == "pass"
        and row.get("analysis_status") == "eligible"
    )


def by_instance_seed_config(
    rows: Iterable[dict[str, str]],
) -> dict[str, dict[int, dict[str, dict[str, str]]]]:
    grouped: dict[str, dict[int, dict[str, dict[str, str]]]] = defaultdict(
        lambda: defaultdict(dict)
    )
    for row in rows:
        seed = int(row["seed"])
        config = row["config_id"]
        if config in grouped[row["instance_id"]][seed]:
            raise AnalysisError("duplicate selected configuration in an instance-seed block")
        grouped[row["instance_id"]][seed][config] = row
    return grouped


def table6_rows(
    grouped: Mapping[str, Mapping[int, Mapping[str, dict[str, str]]]],
) -> list[dict[str, object]]:
    output: list[dict[str, object]] = []
    for instance_id in sorted(grouped):
        seed_blocks = grouped[instance_id]
        valid_blocks = [
            (seed, block) for seed, block in sorted(seed_blocks.items())
            if set(block) == EXPECTED_CONFIGS and all(is_eligible(row) for row in block.values())
        ]
        counters: dict[str, dict[str, list[int]]] = {
            config: {"checks": [], "iterations": []} for config in EXPECTED_CONFIGS
        }
        check_ratios: list[float] = []
        iteration_ratios: list[float] = []
        zero_check_seeds: list[int] = []
        zero_iteration_seeds: list[int] = []
        for seed, block in valid_blocks:
            for config, row in block.items():
                counters[config]["checks"].append(int(row["candidate_feasibility_checks"]))
                counters[config]["iterations"].append(int(row["alns_iterations_completed"]))
            reference_checks = int(block["full_reference"]["candidate_feasibility_checks"])
            reference_iterations = int(block["full_reference"]["alns_iterations_completed"])
            if reference_checks == 0:
                zero_check_seeds.append(seed)
            else:
                check_ratios.append(
                    int(block["full_m2"]["candidate_feasibility_checks"]) / reference_checks
                )
            if reference_iterations == 0:
                zero_iteration_seeds.append(seed)
            else:
                iteration_ratios.append(
                    int(block["full_m2"]["alns_iterations_completed"]) / reference_iterations
                )
        complete = len(valid_blocks) == EXPECTED_SEEDS_PER_INSTANCE
        ratio_complete = (
            len(check_ratios) == EXPECTED_SEEDS_PER_INSTANCE
            and len(iteration_ratios) == EXPECTED_SEEDS_PER_INSTANCE
        )
        reasons: list[str] = []
        if not complete:
            reasons.append(f"INCOMPLETE_FOUR_CONFIG_BLOCKS:{len(valid_blocks)}/5")
        if zero_check_seeds:
            reasons.append("ZERO_FULL_REFERENCE_CHECKS:" + ",".join(map(str, zero_check_seeds)))
        if zero_iteration_seeds:
            reasons.append("ZERO_FULL_REFERENCE_ITERATIONS:" + ",".join(map(str, zero_iteration_seeds)))
        first = next(iter(seed_blocks.values()))
        any_row = next(iter(first.values()))

        def med(config: str, metric: str) -> float | None:
            values = counters[config][metric]
            return median(values) if values else None

        output.append({
            "instance_id": instance_id,
            "time_limit_s": any_row["time_limit_s"],
            "n_valid_four_config_seed_blocks": len(valid_blocks),
            "full_m2_feasibility_checks": med("full_m2", "checks"),
            "full_reference_feasibility_checks": med("full_reference", "checks"),
            "median_seed_level_full_m2_to_reference_check_ratio": (
                median(check_ratios) if check_ratios else None
            ),
            "merge_m2_feasibility_checks": med("merge_m2", "checks"),
            "merge_reference_feasibility_checks": med("merge_reference", "checks"),
            "full_m2_completed_iterations": med("full_m2", "iterations"),
            "full_reference_completed_iterations": med("full_reference", "iterations"),
            "median_seed_level_full_m2_to_reference_iteration_ratio": (
                median(iteration_ratios) if iteration_ratios else None
            ),
            "merge_m2_completed_iterations": med("merge_m2", "iterations"),
            "merge_reference_completed_iterations": med("merge_reference", "iterations"),
            "analysis_status": "eligible" if complete and ratio_complete else "incomplete",
            "exclusion_reason": "NA" if complete and ratio_complete else ";".join(reasons),
        })
    return output


def table7_rows(
    grouped: Mapping[str, Mapping[int, Mapping[str, dict[str, str]]]],
    witness_classes: Mapping[str, str],
) -> tuple[
    list[dict[str, object]], list[dict[str, object]], list[dict[str, object]], dict[str, float]
]:
    complete: list[dict[str, object]] = []
    incomplete: list[dict[str, object]] = []
    interactions: list[dict[str, object]] = []
    effects: dict[str, float] = {}
    for instance_id in sorted(grouped):
        blocks = grouped[instance_id]
        valid_pairs: list[tuple[int, dict[str, str], dict[str, str], float]] = []
        failed_seeds: list[int] = []
        for seed, block in sorted(blocks.items()):
            full = block.get("full_m2")
            merge = block.get("merge_m2")
            if full is None or merge is None or not is_eligible(full) or not is_eligible(merge):
                failed_seeds.append(seed)
                continue
            gain = symmetric_gain(
                finite_float(full["recomputed_objective"], "Full-M2 objective"),
                finite_float(merge["recomputed_objective"], "Merge-M2 objective"),
            )
            valid_pairs.append((seed, full, merge, gain))
        if len(valid_pairs) == EXPECTED_SEEDS_PER_INSTANCE:
            gains = [item[3] for item in valid_pairs]
            effect = median(gains)
            effects[instance_id] = effect
            first_full = valid_pairs[0][1]
            complete.append({
                "instance_id": instance_id,
                "dataset": first_full["dataset"],
                "time_limit_s": first_full["time_limit_s"],
                "witness_class": witness_classes[instance_id],
                "n_valid_seed_pairs": len(valid_pairs),
                "median_full_m2_objective": median(
                    float(item[1]["recomputed_objective"]) for item in valid_pairs
                ),
                "median_merge_m2_objective": median(
                    float(item[2]["recomputed_objective"]) for item in valid_pairs
                ),
                "median_symmetric_full_gain_pct": effect,
                "median_tardiness_difference_merge_minus_full": median(
                    float(item[2]["obj1_tardiness"]) - float(item[1]["obj1_tardiness"])
                    for item in valid_pairs
                ),
                "median_load_gap_difference_merge_minus_full": median(
                    float(item[2]["obj2_load_gap"]) - float(item[1]["obj2_load_gap"])
                    for item in valid_pairs
                ),
                "median_preference_loss_difference_merge_minus_full": median(
                    float(item[2]["obj3_preference_loss"])
                    - float(item[1]["obj3_preference_loss"])
                    for item in valid_pairs
                ),
                "effect_sign": "+" if effect > 0.0 else "-" if effect < 0.0 else "0",
            })
        else:
            available = [item[3] for item in valid_pairs]
            incomplete.append({
                "instance_id": instance_id,
                "witness_class": witness_classes[instance_id],
                "num_valid_pairs": len(valid_pairs),
                "num_planned_pairs": EXPECTED_SEEDS_PER_INSTANCE,
                "failed_or_missing_pairs": ",".join(map(str, failed_seeds)) or "NA",
                "exclusion_reason": f"INCOMPLETE_FULL_M2_MERGE_M2_PAIRS:{len(valid_pairs)}/5",
                "median_available_gain_pct": median(available) if available else None,
            })

        four_config: list[tuple[float, float, float]] = []
        for _, block in sorted(blocks.items()):
            if set(block) != EXPECTED_CONFIGS or not all(is_eligible(row) for row in block.values()):
                continue
            gain_m2 = symmetric_gain(
                float(block["full_m2"]["recomputed_objective"]),
                float(block["merge_m2"]["recomputed_objective"]),
            )
            gain_reference = symmetric_gain(
                float(block["full_reference"]["recomputed_objective"]),
                float(block["merge_reference"]["recomputed_objective"]),
            )
            four_config.append((gain_m2, gain_reference, gain_m2 - gain_reference))
        if len(four_config) == EXPECTED_SEEDS_PER_INSTANCE:
            interactions.append({
                "instance_id": instance_id,
                "n_valid_four_config_seed_blocks": len(four_config),
                "median_full_gain_m2_pct": median(item[0] for item in four_config),
                "median_full_gain_reference_pct": median(item[1] for item in four_config),
                "median_seed_level_interaction_pp": median(item[2] for item in four_config),
            })
    return complete, incomplete, interactions, effects


def statistical_summary_rows(
    witness_classes: Mapping[str, str], effects: Mapping[str, float]
) -> list[dict[str, object]]:
    definitions = [
        (
            "Strict-witness confirmed",
            {instance for instance, value in witness_classes.items() if value == "witness_confirmed"},
            "primary",
        ),
        (
            "Not confirmed within budget",
            {
                instance for instance, value in witness_classes.items()
                if value == "not_confirmed_within_budget"
            },
            "not_confirmed",
        ),
        ("All 16 audit cases", set(witness_classes), "all"),
    ]
    rows: list[dict[str, object]] = []
    for label, planned, kind in definitions:
        values = [effects[instance] for instance in sorted(planned) if instance in effects]
        positive = sum(value > 0.0 for value in values)
        negative = sum(value < 0.0 for value in values)
        ties = sum(value == 0.0 for value in values)
        non_ties = positive + negative
        p_value: float | None = None
        if kind == "primary" and non_ties >= 6:
            p_value = exact_two_sided_sign_p(positive, negative)
            interpretation = "primary_exact_sign_test"
        elif kind == "primary":
            interpretation = "primary_descriptive_non_ties_lt_6"
        elif kind == "not_confirmed":
            interpretation = "descriptive_not_evidence_of_witness_absence"
        else:
            interpretation = "sensitivity_descriptive"
        rows.append({
            "analysis_set": label,
            "num_planned_instances": len(planned),
            "num_analyzed_complete_instances": len(values),
            "num_excluded_incomplete_instances": len(planned) - len(values),
            "num_non_ties": non_ties,
            "num_positive": positive,
            "num_ties": ties,
            "num_negative": negative,
            "median_symmetric_gain_pct": median(values) if values else None,
            "min_gain_pct": min(values) if values else None,
            "max_gain_pct": max(values) if values else None,
            "exact_sign_test_p": p_value,
            "interpretation": interpretation,
        })
    return rows


def build_analysis(root: Path) -> tuple[dict[str, list[dict[str, object]]], dict[str, object]]:
    root = root.resolve()
    preanalysis_rules, preanalysis_binding = load_preanalysis_rules(root)
    frozen_inputs = preanalysis_rules.get("frozen_input_bindings", {})
    fixed_paths = {
        "protocol_lock": ("PROTOCOL_LOCK.md", "protocol_lock_sha256"),
        "experiment_plan": ("experiment_plan.json", "experiment_plan_sha256"),
        "optimization_schema": (
            "schemas/optimization_runs.csv", "optimization_schema_sha256"
        ),
        "table2_instance_characteristics": (
            "tables/table2_instance_characteristics.csv",
            "table2_instance_characteristics_sha256",
        ),
    }
    fixed_dependencies: dict[str, dict[str, str]] = {}
    for name, (relative, binding_key) in fixed_paths.items():
        path = root / relative
        actual = sha256_file(path)
        if actual != frozen_inputs.get(binding_key):
            raise AnalysisError(f"{name} differs from the directly frozen G9 binding")
        fixed_dependencies[name] = {"path": relative, "sha256": actual}
    if (root / "runs" / "gates" / "G8" / "controller.lock.json").exists():
        raise AnalysisError("G8 controller lock still exists; analysis would race publication")
    g8_path = root / "runs" / "gates" / "G8" / "g8_summary.json"
    g8_summary = read_json(g8_path)
    if g8_summary.get("status") != "PASS":
        raise AnalysisError("G9 refuses to run unless G8 summary status is PASS")
    freeze_path = root / FINAL_PATH
    freeze = read_json(freeze_path)
    freeze_sha = sha256_file(freeze_path)
    if freeze_sha != frozen_inputs.get("g7_freeze_manifest_sha256"):
        raise AnalysisError("G7R2 manifest differs from the directly frozen G9 binding")
    if freeze.get("status") != "PASS" or freeze.get("gate") != "G7R2":
        raise AnalysisError("G7R2 final freeze manifest is not PASS")
    matrix_path = inside(root, freeze.get("frozen_matrix_path", ""), "frozen_matrix_path")
    matrix_sha = sha256_file(matrix_path)
    if matrix_sha != frozen_inputs.get("frozen_run_matrix_sha256"):
        raise AnalysisError("run matrix differs from the directly frozen G9 binding")
    if matrix_sha != freeze.get("frozen_matrix_sha256"):
        raise AnalysisError("frozen matrix hash differs from the G7R2 manifest")
    _, matrix_rows = read_csv(matrix_path)
    matrix_by_id = verify_matrix(matrix_rows, {**freeze, "run_count": freeze.get("planned_main_run_count")})
    chosen, optimization_path = selected_rows(
        root, g8_summary, matrix_by_id, freeze, freeze_sha
    )
    grouped = by_instance_seed_config(chosen)
    instance_ids = set(grouped)
    witness_classes, g4_dependencies = derive_witness_classes(
        root, instance_ids, freeze, preanalysis_rules
    )
    g6_binding, g6_dependencies = bind_g6(
        root, instance_ids, freeze, preanalysis_rules
    )
    rows6 = table6_rows(grouped)
    rows7, incomplete7, interactions, effects = table7_rows(
        grouped, witness_classes
    )
    statistics_rows = statistical_summary_rows(witness_classes, effects)
    selected_map = dict(sorted(g8_summary["selected_attempts"].items()))
    dependencies: dict[str, dict[str, str]] = {
        "g9_preanalysis_rules": preanalysis_binding,
        "g9_preanalysis_manifest": {"path": MANIFEST_PATH, "sha256": sha256_file(root / MANIFEST_PATH)},
        **fixed_dependencies,
        "g8_summary": {
            "path": "runs/gates/G8/g8_summary.json", "sha256": sha256_file(g8_path),
        },
        "optimization_runs": {
            "path": optimization_path.relative_to(root).as_posix(),
            "sha256": sha256_file(optimization_path),
        },
        "g7_freeze_manifest": {
            "path": FINAL_PATH, "sha256": freeze_sha,
        },
        "frozen_run_matrix": {
            "path": matrix_path.relative_to(root).as_posix(), "sha256": matrix_sha,
        },
        **g4_dependencies,
        **g6_dependencies,
    }
    context = {
        "protocol_version": PROTOCOL_VERSION,
        "planned_run_count": len(matrix_by_id),
        "selected_run_count": len(chosen),
        "planned_instance_count": len(instance_ids),
        "planned_seed_count_per_instance": EXPECTED_SEEDS_PER_INSTANCE,
        "selected_attempts_sha256": canonical_json_sha256(selected_map),
        "dependencies": dependencies,
        "g6_speed_binding": g6_binding,
        "table6_complete_instance_count": sum(
            row["analysis_status"] == "eligible" for row in rows6
        ),
        "table6_incomplete_instance_count": sum(
            row["analysis_status"] != "eligible" for row in rows6
        ),
        "table7a_complete_instance_count": len(rows7),
        "table7a_incomplete_instance_count": len(incomplete7),
        "table7b_complete_instance_count": len(interactions),
        "primary_analysis_set": "witness_confirmed",
        "primary_non_ties": next(
            row["num_non_ties"] for row in statistics_rows
            if row["analysis_set"] == "Strict-witness confirmed"
        ),
        "primary_exact_sign_test_p": next(
            row["exact_sign_test_p"] for row in statistics_rows
            if row["analysis_set"] == "Strict-witness confirmed"
        ),
    }
    tables = {
        "table6_search_opportunity.csv": rows6,
        "table7a_schedule_quality.csv": rows7,
        "table7a_incomplete_instances.csv": incomplete7,
        "table7a_statistical_summary.csv": statistics_rows,
        "table7b_interaction_diagnostic.csv": interactions,
    }
    return tables, context


def publish(root: Path, tables: Mapping[str, list[dict[str, object]]], context: dict[str, object]) -> dict:
    root = root.resolve()
    gate = root / "runs" / "gates" / "G9"
    gate.mkdir(parents=True, exist_ok=True)
    staging = gate / (".staging-" + uuid.uuid4().hex)
    staging.mkdir(exist_ok=False)
    try:
        output_records: dict[str, dict[str, object]] = {}
        for filename, rows in tables.items():
            staged = staging / filename
            write_csv(staged, TABLE_HEADERS[filename], rows)
            output_records[filename.removesuffix(".csv")] = {
                "path": f"tables/{filename}",
                "sha256": sha256_file(staged),
                "row_count": len(rows),
            }
        created = utc_now()
        manifest = {
            "schema_version": 1,
            "gate": "G9",
            "status": "PASS",
            "protocol_version": context["protocol_version"],
            "created_utc": created,
            "dependencies": context["dependencies"],
            "selected_attempts_sha256": context["selected_attempts_sha256"],
            "selected_run_count": context["selected_run_count"],
            "analysis_rules": {
                "planned_seeds_per_instance": EXPECTED_SEEDS_PER_INSTANCE,
                "quality_tie_tolerance": TIE_TOLERANCE,
                "quality_gain": "200*(Merge-Full)/(|Merge|+|Full|)",
                "component_difference": "median_of_seedwise_Merge_minus_Full",
                "interaction": "median_of_seedwise_gain_M2_minus_gain_Reference",
                "primary_test": "two_sided_exact_binomial_sign_test",
                "minimum_primary_non_ties": 6,
                "g8_counters_are_checker_speed": False,
            },
            "g6_speed_binding": context["g6_speed_binding"],
            "outputs": output_records,
        }
        manifest_path = staging / "g9_manifest.json"
        write_json(manifest_path, manifest)
        manifest_sha = sha256_file(manifest_path)
        dependencies = context["dependencies"]
        g6 = context["g6_speed_binding"]
        summary = {
            "schema_version": 1,
            "gate": "G9",
            "status": "PASS",
            "protocol_version": context["protocol_version"],
            "created_utc": created,
            "planned_run_count": context["planned_run_count"],
            "selected_run_count": context["selected_run_count"],
            "planned_instance_count": context["planned_instance_count"],
            "planned_seed_count_per_instance": context["planned_seed_count_per_instance"],
            "table6_complete_instance_count": context["table6_complete_instance_count"],
            "table6_incomplete_instance_count": context["table6_incomplete_instance_count"],
            "table7a_complete_instance_count": context["table7a_complete_instance_count"],
            "table7a_incomplete_instance_count": context["table7a_incomplete_instance_count"],
            "table7b_complete_instance_count": context["table7b_complete_instance_count"],
            "primary_analysis_set": context["primary_analysis_set"],
            "primary_non_ties": context["primary_non_ties"],
            "primary_exact_sign_test_p": (
                "NA" if context["primary_exact_sign_test_p"] is None
                else context["primary_exact_sign_test_p"]
            ),
            "g8_summary_sha256": dependencies["g8_summary"]["sha256"],
            "g9_preanalysis_rules_sha256": dependencies["g9_preanalysis_rules"]["sha256"],
            "optimization_runs_sha256": dependencies["optimization_runs"]["sha256"],
            "frozen_matrix_sha256": dependencies["frozen_run_matrix"]["sha256"],
            "g7_freeze_manifest_sha256": dependencies["g7_freeze_manifest"]["sha256"],
            "g6_summary_sha256": dependencies["g6_summary"]["sha256"],
            "g6_table5b_sha256": dependencies["g6_table5b"]["sha256"],
            "g6_speed_instance_count": g6["eligible_instances"],
            "g6_speed_ratio_median": g6["median_m2_to_reference_qps_ratio"],
            "g6_speed_ratio_gt_one_count": g6["ratio_gt_one_count"],
            "g6_speed_ratio_equal_one_count": g6["ratio_equal_one_count"],
            "g6_speed_ratio_lt_one_count": g6["ratio_lt_one_count"],
            "selected_attempts_sha256": context["selected_attempts_sha256"],
            "output_table_sha256": {
                key: value["sha256"] for key, value in output_records.items()
            },
            "g9_manifest_sha256": manifest_sha,
        }
        summary["summary_payload_sha256"] = canonical_json_sha256(summary)
        summary_path = staging / "g9_summary.json"
        write_json(summary_path, summary)

        # Publication-last check: dependencies must not change during analysis.
        for binding in dependencies.values():
            path = inside(root, binding["path"], "dependency path")
            if sha256_file(path) != binding["sha256"]:
                raise AnalysisError(f"dependency changed during G9: {binding['path']}")

        # Invalidate any prior PASS before replacing a table.  Thus a crash in
        # the short multi-file publication window leaves no stale PASS marker
        # that could attest a mixture of old and new table files.
        publishing_path = staging / "g9_summary_publishing.json"
        write_json(publishing_path, {
            "schema_version": 1,
            "gate": "G9",
            "status": "PUBLISHING",
            "created_utc": created,
            "reason": "table_and_manifest_replacement_in_progress",
        })
        os.replace(publishing_path, gate / "g9_summary.json")

        # Tables and manifest are published first; summary PASS is the commit marker.
        for filename in TABLE_HEADERS:
            destination = root / "tables" / filename
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staging / filename, destination)
        os.replace(manifest_path, gate / "g9_manifest.json")
        os.replace(summary_path, gate / "g9_summary.json")
        return summary
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment-root", type=Path, required=True)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        tables, context = build_analysis(args.experiment_root)
        summary = publish(args.experiment_root, tables, context)
    except (AnalysisError, OSError, ValueError, KeyError) as exc:
        print(f"G9 refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
