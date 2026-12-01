#!/usr/bin/env python3
"""Merge the published canonical G4 terminal results into Table 2.

This is deliberately a fail-closed post-processing step.  It never launches
G4, and it does not infer a negative witness result from a partial search.
"""

from __future__ import annotations

import csv
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Iterable, Mapping, Sequence


ROOT = Path(__file__).resolve().parent
G4_DIR = ROOT / "runs" / "gates" / "G4"
PLAN_PATH = G4_DIR / "g4_plan.json"
EXPERIMENT_PLAN_PATH = ROOT / "experiment_plan.json"
RECORDS_PATH = G4_DIR / "witness_records.csv"
RUN_MANIFEST_PATH = G4_DIR / "g4_run_manifest.json"
SUMMARY_PATH = G4_DIR / "g4_summary.json"
CANONICAL_LOCK_PATH = G4_DIR / ".canonical_run.lock"
SCHEMA_PATH = ROOT / "schemas" / "witness_records.csv"
INSTANCES_MANIFEST_PATH = ROOT / "instances_manifest.json"
TABLE2_PATH = ROOT / "tables" / "table2_instance_characteristics.csv"

TABLE2_FIELDS = (
    "instance_id",
    "dataset",
    "num_blocks",
    "num_bays",
    "max_layers",
    "num_blocks_3plus",
    "pct_blocks_3plus",
    "num_mask_different_blocks",
    "pct_mask_different_blocks",
    "num_mask_different_orientations",
    "merge_extra_occupied_cell_layer_pairs",
    "valid_g4_terminal_records",
    "confirmed_witness_seeds",
    "strict_witness_class",
    "w1",
    "w2",
    "w3",
    "time_limit_s",
    "input_sha256",
)
RESULT_FIELDS = frozenset(
    {
        "valid_g4_terminal_records",
        "confirmed_witness_seeds",
        "strict_witness_class",
    }
)
TERMINAL_STATUSES = frozenset(
    {
        "witness_found",
        "attempt_cap_reached",
        "base_cap_reached",
        "state_complete",
        "no_common_extension",
        "failed",
    }
)
STRICT_WITNESS_CLASSES = frozenset(
    {
        "witness_confirmed",
        "not_confirmed_within_budget",
        "incomplete",
    }
)
CONFIRMED_WITNESS_VALUES = {
    "strict_witness": "1",
    "certificate_status": "pass",
    "full_m2_accept": "1",
    "merge_m2_accept": "0",
    "full_reference_accept": "1",
    "merge_reference_accept": "0",
}
WITNESS_DETAIL_FIELDS = (
    "witness_id",
    "base_state_id",
    "common_base_state_sha256",
    "proposal_id",
    "proposal_sha256",
    "proposal_stream_index",
    "proposal_stream_kind",
    "proposal_stream_sha256",
    "block_id",
    "orientation_index",
    "bay_id",
    "x_coordinate",
    "y_coordinate",
    "entry_date",
    "exit_date",
    "merge_reference_reject_code",
    "merge_certifier_reject_code",
    "full_reference_post_state_sha256",
    "full_certifier_post_state_sha256",
    "full_reference_order_sha256",
    "full_certifier_order_sha256",
    "full_mask_sha256",
    "merge_mask_sha256",
    "certifier_certificate_sha256",
)
NON_WITNESS_NA_FIELDS = WITNESS_DETAIL_FIELDS + (
    "full_m2_accept",
    "merge_m2_accept",
    "full_reference_accept",
    "merge_reference_accept",
)
REQUIRED_RECORD_FIELDS = frozenset(
    {
        "protocol_version",
        "instance_id",
        "search_seed",
        "rng",
        "budget_pilot_summary_sha256",
        "max_base_states",
        "guided_proposal_cap_per_base",
        "general_proposal_cap_per_base",
        "raw_draw_cap_per_stream",
        "max_total_proposals_per_instance_seed",
        "terminal_status",
        "strict_witness",
        "certificate_status",
        "search_manifest_path",
        "search_manifest_sha256",
        *CONFIRMED_WITNESS_VALUES,
        *NON_WITNESS_NA_FIELDS,
    }
)


class BuildError(RuntimeError):
    """The canonical evidence is unsafe or incomplete for Table 2."""


@dataclass(frozen=True)
class InstanceG4Summary:
    instance_id: str
    valid_g4_terminal_records: int
    confirmed_witness_seeds: int
    strict_witness_class: str
    issues: tuple[str, ...] = ()


def _canonical_json_bytes(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode("ascii")


def hash_json(value: object) -> str:
    return sha256(_canonical_json_bytes(value)).hexdigest()


def hash_file(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path: Path, label: str) -> dict:
    if not path.is_file():
        raise BuildError(f"missing {label}: {path}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise BuildError(f"cannot read {label}: {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise BuildError(f"{label} must contain a JSON object: {path}")
    return value


def _read_csv(path: Path, label: str) -> tuple[tuple[str, ...], list[dict[str, str]]]:
    if not path.is_file():
        raise BuildError(f"missing {label}: {path}")
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            raw_rows = list(csv.reader(handle))
    except (OSError, UnicodeError, csv.Error) as exc:
        raise BuildError(f"cannot read {label}: {path}: {exc}") from exc
    if not raw_rows:
        raise BuildError(f"{label} is empty: {path}")
    header = tuple(raw_rows[0])
    if not header or any(not field for field in header):
        raise BuildError(f"{label} has a blank header field: {path}")
    if len(header) != len(set(header)):
        raise BuildError(f"{label} has duplicate header fields: {path}")
    records: list[dict[str, str]] = []
    for line_number, values in enumerate(raw_rows[1:], start=2):
        # csv.DictReader, used by the G4 publisher, treats a physically blank
        # line as no record.  Match that contract while still rejecting rows
        # containing explicit empty fields.
        if not values:
            continue
        if len(values) != len(header):
            raise BuildError(
                f"{label} row {line_number} has {len(values)} fields; "
                f"expected {len(header)}"
            )
        if any(value == "" for value in values):
            raise BuildError(f"{label} row {line_number} contains a blank value")
        records.append(dict(zip(header, values)))
    return header, records


def _schema_header(path: Path) -> tuple[str, ...]:
    header, rows = _read_csv(path, "frozen witness schema")
    if rows:
        raise BuildError("frozen witness schema must contain only its header")
    return header


def _parse_seed(value: str, context: str) -> int:
    try:
        seed = int(value)
    except (TypeError, ValueError) as exc:
        raise BuildError(f"non-integer search seed in {context}: {value!r}") from exc
    if str(seed) != value:
        raise BuildError(f"noncanonical search seed in {context}: {value!r}")
    return seed


def _plan_contract(
    plan: Mapping[str, object], experiment_plan: Mapping[str, object]
) -> tuple[tuple[int, ...], int, Mapping[str, object]]:
    protocol_version = plan.get("protocol_version")
    if not isinstance(protocol_version, str) or not protocol_version:
        raise BuildError("G4 plan has no protocol_version")
    if experiment_plan.get("protocol_version") != protocol_version:
        raise BuildError("G4 and experiment plans have different protocol versions")

    witness_search = experiment_plan.get("witness_search")
    if not isinstance(witness_search, dict):
        raise BuildError("experiment plan has no witness_search object")
    raw_seeds = plan.get("search_seeds")
    if not isinstance(raw_seeds, list):
        raise BuildError("G4 plan has no search_seeds list")
    try:
        seeds = tuple(int(seed) for seed in raw_seeds)
    except (TypeError, ValueError) as exc:
        raise BuildError("G4 plan contains a non-integer search seed") from exc
    if len(seeds) != 5 or len(set(seeds)) != 5:
        raise BuildError(f"G4 plan must contain exactly five distinct seeds: {seeds}")
    raw_experiment_seeds = witness_search.get("search_seeds")
    if not isinstance(raw_experiment_seeds, list):
        raise BuildError("experiment witness plan has no search_seeds list")
    try:
        experiment_seeds = tuple(int(seed) for seed in raw_experiment_seeds)
    except (TypeError, ValueError) as exc:
        raise BuildError("experiment witness plan has a non-integer seed") from exc
    if experiment_seeds != seeds:
        raise BuildError("G4 and experiment plans have different search seeds")

    raw_statuses = plan.get("terminal_statuses")
    if not isinstance(raw_statuses, list) or set(raw_statuses) != set(
        TERMINAL_STATUSES
    ):
        raise BuildError("G4 plan terminal statuses differ from the frozen protocol")
    experiment_statuses = witness_search.get("terminal_statuses")
    if not isinstance(experiment_statuses, list) or set(experiment_statuses) != set(
        TERMINAL_STATUSES
    ):
        raise BuildError(
            "experiment witness terminal statuses differ from the frozen protocol"
        )

    completeness = plan.get("canonical_completeness")
    if not isinstance(completeness, dict):
        raise BuildError("G4 plan lacks canonical_completeness")
    try:
        instance_count = int(completeness["instance_count"])
        seed_count = int(completeness["seed_count_per_instance"])
        record_count = int(completeness["record_count"])
    except (KeyError, TypeError, ValueError) as exc:
        raise BuildError("invalid G4 canonical_completeness contract") from exc
    if seed_count != 5 or record_count != instance_count * 5:
        raise BuildError("G4 canonical completeness is not instance_count x five seeds")
    try:
        experiment_record_count = int(witness_search["planned_instance_seed_pairs"])
    except (KeyError, TypeError, ValueError) as exc:
        raise BuildError("invalid experiment witness planned pair count") from exc
    if experiment_record_count != record_count:
        raise BuildError("G4 and experiment plans have different record counts")

    budget = plan.get("budget")
    if not isinstance(budget, dict):
        raise BuildError("G4 plan has no budget object")
    budget_pairs = (
        ("max_base_states_per_seed", "max_base_states_per_instance_seed"),
        ("guided_sample_limit_per_base", "guided_proposal_cap_per_base"),
        ("general_sample_limit_per_base", "general_proposal_cap_per_base"),
        (
            "max_evaluated_proposals_per_instance_seed",
            "max_evaluated_proposals_per_instance_seed",
        ),
    )
    for g4_field, experiment_field in budget_pairs:
        try:
            g4_value = int(budget[g4_field])
            experiment_value = int(witness_search[experiment_field])
        except (KeyError, TypeError, ValueError) as exc:
            raise BuildError(
                f"invalid G4/experiment budget field: {g4_field}"
            ) from exc
        if g4_value != experiment_value:
            raise BuildError(
                f"G4 and experiment plans disagree on budget field {g4_field}"
            )
    try:
        raw_draw_cap = int(witness_search["raw_draw_cap_per_stream_per_base"])
        guided_raw_draw_cap = int(budget["guided_pool_draws_per_base"])
        general_raw_draw_cap = int(budget["general_pool_draws_per_base"])
        max_proposals_per_base = int(witness_search["max_proposals_per_base"])
        max_total_proposals = int(witness_search["max_total_evaluated_proposals"])
    except (KeyError, TypeError, ValueError) as exc:
        raise BuildError("invalid G4/experiment derived budget field") from exc
    if guided_raw_draw_cap != raw_draw_cap or general_raw_draw_cap != raw_draw_cap:
        raise BuildError("G4 and experiment plans have different raw-draw caps")
    if max_proposals_per_base != (
        int(budget["guided_sample_limit_per_base"])
        + int(budget["general_sample_limit_per_base"])
    ):
        raise BuildError("experiment max_proposals_per_base differs from G4 caps")
    if max_total_proposals != (
        record_count * int(budget["max_evaluated_proposals_per_instance_seed"])
    ):
        raise BuildError("experiment total proposal cap differs from the G4 plan")

    pilot = plan.get("budget_pilot")
    if not isinstance(pilot, dict):
        raise BuildError("G4 plan has no budget_pilot object")
    pilot_pairs = (
        ("summary", "budget_pilot_summary"),
        ("summary_sha256", "budget_pilot_summary_sha256"),
        ("raw_sha256", "budget_pilot_raw_sha256"),
        ("config_sha256", "budget_pilot_config_sha256"),
        ("runner_sha256", "budget_pilot_code_sha256"),
    )
    for g4_field, experiment_field in pilot_pairs:
        if pilot.get(g4_field) != witness_search.get(experiment_field):
            raise BuildError(
                f"G4 and experiment plans disagree on pilot field {g4_field}"
            )

    record_rng = witness_search.get("rng")
    if not isinstance(record_rng, str) or not record_rng:
        raise BuildError("experiment witness plan has no terminal-record RNG string")
    derivation_rng = plan.get("rng")
    if not isinstance(derivation_rng, str) or not derivation_rng:
        raise BuildError("G4 plan has no RNG derivation rule")
    return seeds, instance_count, witness_search


def _record_contract_issues(
    row: Mapping[str, str],
    plan: Mapping[str, object],
    witness_search: Mapping[str, object],
) -> tuple[str, ...]:
    missing = sorted(REQUIRED_RECORD_FIELDS.difference(row))
    if missing:
        return (f"missing terminal fields: {','.join(missing)}",)
    issues: list[str] = []
    status = row["terminal_status"]
    if status not in TERMINAL_STATUSES:
        issues.append(f"invalid terminal status {status!r}")
    if status == "failed":
        issues.append("failed terminal status")
    if row["protocol_version"] != str(plan.get("protocol_version")):
        issues.append("protocol version differs from G4 plan")
    if row["rng"] != str(witness_search.get("rng")):
        issues.append("RNG contract differs from experiment witness plan")
    if row["budget_pilot_summary_sha256"] != str(
        witness_search.get("budget_pilot_summary_sha256")
    ):
        issues.append("budget-pilot hash differs from experiment witness plan")
    budget_fields = {
        "max_base_states": "max_base_states_per_instance_seed",
        "guided_proposal_cap_per_base": "guided_proposal_cap_per_base",
        "general_proposal_cap_per_base": "general_proposal_cap_per_base",
        "raw_draw_cap_per_stream": "raw_draw_cap_per_stream_per_base",
        "max_total_proposals_per_instance_seed": (
            "max_evaluated_proposals_per_instance_seed"
        ),
    }
    for row_field, plan_field in budget_fields.items():
        try:
            if int(row[row_field]) != int(witness_search[plan_field]):
                issues.append(f"{row_field} differs from experiment witness plan")
        except (KeyError, TypeError, ValueError):
            issues.append(f"invalid {row_field}")
    if row["search_manifest_path"] == "NA":
        issues.append("missing search-manifest path")
    if row["search_manifest_sha256"] == "NA":
        issues.append("missing search-manifest hash")

    if status == "witness_found":
        for field, expected in CONFIRMED_WITNESS_VALUES.items():
            if row[field] != expected:
                issues.append(f"witness_found has {field}={row[field]!r}")
        for field in WITNESS_DETAIL_FIELDS:
            if row[field] == "NA":
                issues.append(f"witness_found lacks {field}")
    else:
        if row["strict_witness"] != "0":
            issues.append("non-witness terminal row has strict_witness != 0")
        if row["certificate_status"] != "not_run":
            issues.append("non-witness terminal row has a certificate")
        for field in NON_WITNESS_NA_FIELDS:
            if row[field] != "NA":
                issues.append(f"non-witness terminal row contains {field}")
    return tuple(issues)


def aggregate_terminal_records(
    instance_ids: Sequence[str],
    search_seeds: Sequence[int],
    rows: Iterable[Mapping[str, str]],
    plan: Mapping[str, object],
    witness_search: Mapping[str, object],
) -> tuple[dict[str, InstanceG4Summary], tuple[str, ...]]:
    """Classify each instance without ever treating an incomplete search as absence."""

    expected_instances = set(instance_ids)
    expected_seeds = set(search_seeds)
    grouped: dict[tuple[str, int], list[Mapping[str, str]]] = defaultdict(list)
    per_instance_issues: dict[str, list[str]] = {
        instance_id: [] for instance_id in instance_ids
    }
    global_issues: list[str] = []

    for row_index, row in enumerate(rows, start=1):
        instance_id = row.get("instance_id", "")
        if instance_id not in expected_instances:
            global_issues.append(
                f"terminal row {row_index} has unexpected instance {instance_id!r}"
            )
            continue
        try:
            seed = _parse_seed(row.get("search_seed", ""), f"terminal row {row_index}")
        except BuildError as exc:
            per_instance_issues[instance_id].append(str(exc))
            continue
        if seed not in expected_seeds:
            per_instance_issues[instance_id].append(f"unexpected seed {seed}")
            continue
        grouped[(instance_id, seed)].append(row)

    summaries: dict[str, InstanceG4Summary] = {}
    for instance_id in instance_ids:
        valid_count = 0
        witness_count = 0
        issues = per_instance_issues[instance_id]
        for seed in search_seeds:
            pair_rows = grouped.get((instance_id, seed), [])
            if not pair_rows:
                issues.append(f"missing seed {seed}")
                continue
            if len(pair_rows) != 1:
                issues.append(f"duplicate seed {seed} ({len(pair_rows)} rows)")
                continue
            row = pair_rows[0]
            row_issues = _record_contract_issues(row, plan, witness_search)
            if row_issues:
                issues.extend(f"seed {seed}: {issue}" for issue in row_issues)
                continue
            valid_count += 1
            witness_count += row["terminal_status"] == "witness_found"

        if issues or valid_count != 5:
            witness_class = "incomplete"
        elif witness_count:
            witness_class = "witness_confirmed"
        else:
            witness_class = "not_confirmed_within_budget"
        if witness_class not in STRICT_WITNESS_CLASSES:
            raise AssertionError(f"unexpected witness class: {witness_class}")
        summaries[instance_id] = InstanceG4Summary(
            instance_id=instance_id,
            valid_g4_terminal_records=valid_count,
            confirmed_witness_seeds=witness_count,
            strict_witness_class=witness_class,
            issues=tuple(issues),
        )
    return summaries, tuple(global_issues)


def _canonical_bundle_issues(
    *,
    summary: Mapping[str, object],
    run_manifest: Mapping[str, object],
    rows: Sequence[Mapping[str, str]],
    records_path: Path,
    run_manifest_path: Path,
    plan_path: Path,
    experiment_plan_path: Path,
    protocol_version: str,
    expected_pairs: set[tuple[str, int]],
) -> tuple[str, ...]:
    issues: list[str] = []
    expected_count = len(expected_pairs)
    summary_requirements = {
        "gate": "G4",
        "status": "PASS",
        "mode": "canonical",
        "complete": True,
        "planned_record_count": expected_count,
        "actual_record_count": expected_count,
        "failure_count": 0,
    }
    for field, expected in summary_requirements.items():
        if summary.get(field) != expected:
            issues.append(f"G4 summary {field} is not {expected!r}")
    if summary.get("failures") != []:
        issues.append("G4 summary contains failures")
    if summary.get("witness_records_sha256") != hash_file(records_path):
        issues.append("G4 summary witness-record hash mismatch")
    if summary.get("run_manifest_sha256") != hash_file(run_manifest_path):
        issues.append("G4 summary run-manifest hash mismatch")

    manifest_requirements = {
        "gate": "G4",
        "mode": "canonical",
        "complete": True,
        "planned_record_count": expected_count,
        "instance_seed_record_count": expected_count,
    }
    for field, expected in manifest_requirements.items():
        if run_manifest.get(field) != expected:
            issues.append(f"G4 run manifest {field} is not {expected!r}")
    if run_manifest.get("protocol_version") != protocol_version:
        issues.append("G4 run-manifest protocol version mismatch")
    source_hashes = {
        "generator_config_sha256": hash_file(plan_path),
        "experiment_plan_sha256": hash_file(experiment_plan_path),
    }
    for label, artifact in (("summary", summary), ("run manifest", run_manifest)):
        for field, expected in source_hashes.items():
            if artifact.get(field) != expected:
                issues.append(f"G4 {label} {field} mismatch")
    manifest_records = run_manifest.get("records")
    if not isinstance(manifest_records, list):
        issues.append("G4 run manifest has no record list")
        manifest_records = []
    if run_manifest.get("record_bundle_sha256") != hash_json(manifest_records):
        issues.append("G4 run-manifest record-bundle hash mismatch")

    csv_by_pair: dict[tuple[str, int], Mapping[str, str]] = {}
    for row_number, row in enumerate(rows, start=2):
        try:
            pair = (
                row["instance_id"],
                _parse_seed(row["search_seed"], f"witness CSV row {row_number}"),
            )
        except (BuildError, KeyError) as exc:
            issues.append(str(exc))
            continue
        if pair in csv_by_pair:
            issues.append(f"duplicate terminal pair in witness CSV: {pair}")
        csv_by_pair[pair] = row
    if set(csv_by_pair) != expected_pairs:
        missing = sorted(expected_pairs.difference(csv_by_pair))
        extra = sorted(set(csv_by_pair).difference(expected_pairs))
        issues.append(f"witness CSV pair set differs: missing={missing}, extra={extra}")

    manifest_by_pair: dict[tuple[str, int], Mapping[str, object]] = {}
    for item_number, item in enumerate(manifest_records, start=1):
        if not isinstance(item, dict):
            issues.append(f"run-manifest record {item_number} is not an object")
            continue
        try:
            pair = (str(item["instance_id"]), int(item["search_seed"]))
        except (KeyError, TypeError, ValueError) as exc:
            issues.append(f"invalid run-manifest record {item_number}: {exc}")
            continue
        if pair in manifest_by_pair:
            issues.append(f"duplicate pair in G4 run manifest: {pair}")
        manifest_by_pair[pair] = item
    if set(manifest_by_pair) != expected_pairs:
        issues.append("G4 run-manifest pair set differs from the frozen plan")
    for pair in sorted(expected_pairs.intersection(csv_by_pair, manifest_by_pair)):
        row = csv_by_pair[pair]
        item = manifest_by_pair[pair]
        links = {
            "terminal_status": row["terminal_status"],
            "manifest_path": row["search_manifest_path"],
            "manifest_sha256": row["search_manifest_sha256"],
        }
        for field, expected in links.items():
            if item.get(field) != expected:
                issues.append(f"terminal/run-manifest {field} mismatch for {pair}")

    status_counts = Counter(row.get("terminal_status") for row in rows)
    expected_status_counts = {
        status: status_counts.get(status, 0) for status in sorted(TERMINAL_STATUSES)
    }
    witness_count = status_counts.get("witness_found", 0)
    for label, artifact in (("summary", summary), ("run manifest", run_manifest)):
        if artifact.get("terminal_status_counts") != expected_status_counts:
            issues.append(f"G4 {label} terminal-status counts mismatch")
        if artifact.get("witness_count") != witness_count:
            issues.append(f"G4 {label} witness count mismatch")
    if status_counts.get("failed", 0):
        issues.append("G4 witness CSV contains failed terminal records")
    return tuple(issues)


def _atomic_write_csv(
    path: Path, fieldnames: Sequence[str], rows: Sequence[Mapping[str, object]]
) -> None:
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            newline="",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            writer = csv.DictWriter(
                handle, fieldnames=fieldnames, extrasaction="raise"
            )
            writer.writeheader()
            writer.writerows(rows)
        os.replace(temporary_path, path)
    except (OSError, csv.Error, ValueError) as exc:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise BuildError(f"cannot atomically write Table 2: {exc}") from exc


def build_table2(
    *,
    table_path: Path = TABLE2_PATH,
    records_path: Path = RECORDS_PATH,
    summary_path: Path = SUMMARY_PATH,
    run_manifest_path: Path = RUN_MANIFEST_PATH,
    plan_path: Path = PLAN_PATH,
    experiment_plan_path: Path = EXPERIMENT_PLAN_PATH,
    schema_path: Path = SCHEMA_PATH,
    instances_manifest_path: Path = INSTANCES_MANIFEST_PATH,
    canonical_lock_path: Path = CANONICAL_LOCK_PATH,
) -> dict[str, InstanceG4Summary]:
    """Validate the canonical bundle and atomically update three result columns."""

    if canonical_lock_path.exists():
        raise BuildError("canonical G4 is currently running")
    plan = _read_json(plan_path, "frozen G4 plan")
    experiment_plan = _read_json(experiment_plan_path, "frozen experiment plan")
    search_seeds, planned_instance_count, witness_search = _plan_contract(
        plan, experiment_plan
    )
    instances_manifest = _read_json(
        instances_manifest_path, "frozen instance manifest"
    )
    raw_instance_ids = instances_manifest.get("final_instance_ids")
    if not isinstance(raw_instance_ids, list) or any(
        not isinstance(instance_id, str) or not instance_id
        for instance_id in raw_instance_ids
    ):
        raise BuildError("instance manifest has no valid final_instance_ids list")
    if len(raw_instance_ids) != len(set(raw_instance_ids)):
        raise BuildError("instance manifest contains duplicate final instance IDs")
    if len(raw_instance_ids) != planned_instance_count:
        raise BuildError(
            "instance manifest count differs from G4 canonical completeness"
        )
    instance_ids = tuple(raw_instance_ids)

    table_header, table_rows = _read_csv(table_path, "frozen Table 2")
    if table_header != TABLE2_FIELDS:
        raise BuildError("Table 2 header differs from the frozen output contract")
    table_ids = [row["instance_id"] for row in table_rows]
    if len(table_ids) != len(set(table_ids)):
        raise BuildError("Table 2 contains duplicate instance IDs")
    if set(table_ids) != set(instance_ids):
        raise BuildError("Table 2 instance set differs from the frozen instance set")

    schema_header = _schema_header(schema_path)
    missing_schema_fields = sorted(REQUIRED_RECORD_FIELDS.difference(schema_header))
    if missing_schema_fields:
        raise BuildError(
            "frozen witness schema lacks builder fields: "
            + ",".join(missing_schema_fields)
        )
    records_header, terminal_rows = _read_csv(
        records_path, "canonical G4 witness records"
    )
    if records_header != schema_header:
        raise BuildError("canonical witness-record header differs from frozen schema")

    summaries, aggregation_issues = aggregate_terminal_records(
        instance_ids, search_seeds, terminal_rows, plan, witness_search
    )
    summary = _read_json(summary_path, "canonical G4 summary")
    run_manifest = _read_json(run_manifest_path, "canonical G4 run manifest")
    expected_pairs = {
        (instance_id, seed)
        for instance_id in instance_ids
        for seed in search_seeds
    }
    bundle_issues = _canonical_bundle_issues(
        summary=summary,
        run_manifest=run_manifest,
        rows=terminal_rows,
        records_path=records_path,
        run_manifest_path=run_manifest_path,
        plan_path=plan_path,
        experiment_plan_path=experiment_plan_path,
        protocol_version=str(plan["protocol_version"]),
        expected_pairs=expected_pairs,
    )
    incomplete = [
        result for result in summaries.values() if result.strict_witness_class == "incomplete"
    ]
    if aggregation_issues or bundle_issues or incomplete:
        details = [*aggregation_issues, *bundle_issues]
        for result in incomplete:
            reason = "; ".join(result.issues) or "fewer than five valid seeds"
            details.append(f"{result.instance_id}: {reason}")
        preview = " | ".join(details[:12])
        if len(details) > 12:
            preview += f" | ... {len(details) - 12} more issue(s)"
        raise BuildError(f"refusing incomplete or failed canonical G4 data: {preview}")

    output_rows: list[dict[str, object]] = []
    for source_row in table_rows:
        result = summaries[source_row["instance_id"]]
        output_row: dict[str, object] = dict(source_row)
        output_row.update(
            {
                "valid_g4_terminal_records": result.valid_g4_terminal_records,
                "confirmed_witness_seeds": result.confirmed_witness_seeds,
                "strict_witness_class": result.strict_witness_class,
            }
        )
        for field in TABLE2_FIELDS:
            if field not in RESULT_FIELDS and output_row[field] != source_row[field]:
                raise AssertionError(f"frozen design field changed: {field}")
        output_rows.append(output_row)

    # A canonical rerun invalidates its public summary under this lock.  Check
    # again immediately before replacement so a concurrent rerun cannot race a
    # stale Table 2 publication.
    if canonical_lock_path.exists():
        raise BuildError("canonical G4 started while Table 2 was being built")
    _atomic_write_csv(table_path, table_header, output_rows)
    return summaries


def main() -> int:
    try:
        summaries = build_table2()
    except BuildError as exc:
        print(f"TABLE 2 BUILD REFUSED: {exc}", file=sys.stderr)
        return 1
    valid = sum(item.valid_g4_terminal_records for item in summaries.values())
    witnesses = sum(item.confirmed_witness_seeds for item in summaries.values())
    print(
        f"TABLE 2: {len(summaries)} instances, {valid} valid G4 terminal "
        f"records, {witnesses} confirmed witness seeds"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
