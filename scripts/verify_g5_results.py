"""Independent post-result audit and sole publisher of canonical G5 status."""

from __future__ import annotations

import csv
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Any, Mapping


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "implementation"))

from storm_core import ContractViolation, LogicalAssignment, LogicalState, ReferenceEvaluator  # noqa: E402
from storm_exact.case_builder import canonical_sha256  # noqa: E402
from storm_search.model import Assignment, SearchProblem  # noqa: E402
from storm_search.objective import official_objective  # noqa: E402
from audit_g5_case_freeze import run as regenerate_case_freeze_audit  # noqa: E402


G5_DIR = ROOT / "runs" / "gates" / "G5"
TABLE_PATH = ROOT / "tables" / "table4_exact_comparison.csv"


class AuditError(RuntimeError):
    pass


def file_sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def snapshot_key(path: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return str(resolved)


def verification_input_snapshot(freeze: Mapping[str, Any]) -> dict[str, str]:
    """Hash every file that may affect the independent audit or its publication."""

    paths: set[Path] = {
        G5_DIR / "g5_case_freeze_manifest.json",
        G5_DIR / "g5_case_freeze_summary.json",
        G5_DIR / "g5_case_freeze_audit.json",
        G5_DIR / "g5_run_summary.json",
        G5_DIR / "table4_exact_comparison.csv",
    }
    for relative in freeze["dependency_hashes"]:
        paths.add(ROOT / relative)
    for case_ref in freeze["selected_cases"]:
        case_path = G5_DIR / case_ref["case_manifest_path"]
        candidate_path = G5_DIR / case_ref["candidate_set_path"]
        paths.update((case_path, candidate_path))
        case = load_json(case_path)
        paths.add(ROOT / case["instance_path"])
        paths.add(ROOT / case["witness_certificate_path"])
        for representation in ("full", "merge"):
            paths.add(G5_DIR / case["model_files"][representation]["path"])
            name = f"{case_ref['case_id'].lower()}_{representation}.json"
            paths.add(G5_DIR / "results" / name)
            paths.add(G5_DIR / "certificates" / name)
    missing = [snapshot_key(path) for path in paths if not path.is_file()]
    if missing:
        raise AuditError(f"verification input is missing: {sorted(missing)}")
    return {
        snapshot_key(path): file_sha256(path)
        for path in sorted(paths, key=lambda item: snapshot_key(item))
    }


def require_same_snapshot(
    expected: Mapping[str, str], observed: Mapping[str, str]
) -> None:
    if expected == observed:
        return
    expected_keys = set(expected)
    observed_keys = set(observed)
    added = sorted(observed_keys - expected_keys)
    removed = sorted(expected_keys - observed_keys)
    changed = sorted(
        key for key in expected_keys & observed_keys if expected[key] != observed[key]
    )
    raise AuditError(
        "verification inputs changed during independent enumeration: "
        f"added={added}, removed={removed}, changed={changed}"
    )


def logical(record: Mapping[str, Any]) -> LogicalAssignment:
    return LogicalAssignment(
        block_id=int(record["block_id"]),
        bay_id=int(record["bay_id"]),
        x=int(record["x"]),
        y=int(record["y"]),
        orientation_index=int(record["orientation_index"]),
        entry=int(record["entry"]),
        exit=int(record["exit"]),
    )


def independent_enumeration(
    problem_data: Mapping[str, Any],
    instance_id: str,
    instance_sha256: str,
    candidate_set: Mapping[str, Any],
    representation: str,
) -> dict[str, Any]:
    """Independent no-timeout product loop; does not import the production enumerator."""

    blocks = candidate_set["blocks"]
    candidate_lists = [tuple(block["candidates"]) for block in blocks]
    total = 1
    for values in candidate_lists:
        total *= len(values)
    evaluator = ReferenceEvaluator(dict(problem_data), representation)  # type: ignore[arg-type]
    problem = SearchProblem.from_mapping(instance_id, instance_sha256, problem_data)
    feasible = 0
    infeasible = 0
    best_key: tuple[float, tuple[str, ...]] | None = None
    best: dict[str, Any] | None = None
    for records in product(*candidate_lists):
        assignments = tuple(logical(record) for record in records)
        state = LogicalState(assignments)
        try:
            evaluator.validate_base(state)
        except ContractViolation as exc:
            if exc.code != "BASE_STATE_NOT_VALIDATED":
                raise
            infeasible += 1
            continue
        search_assignments = tuple(
            Assignment(
                block_id=item.block_id,
                bay_id=item.bay_id,
                x=item.x,
                y=item.y,
                orientation_index=item.orientation_index,
                entry=item.entry,
                exit=item.exit,
            )
            for item in assignments
        )
        objective = official_objective(problem, search_assignments)
        candidate_ids = tuple(str(record["candidate_id"]) for record in records)
        key = (objective.total, candidate_ids)
        if best_key is None or key < best_key:
            best_key = key
            best = {
                "candidate_ids": list(candidate_ids),
                "assignments": [
                    {
                        "block_id": item.block_id,
                        "bay_id": item.bay_id,
                        "x": item.x,
                        "y": item.y,
                        "orientation_index": item.orientation_index,
                        "entry": item.entry,
                        "exit": item.exit,
                    }
                    for item in assignments
                ],
                "objective": asdict(objective),
                "state_sha256": state.digest(),
            }
        feasible += 1
    return {
        "cartesian_combination_count": total,
        "enumerated_combination_count": total,
        "feasible_combination_count": feasible,
        "infeasible_combination_count": infeasible,
        "status": "OPTIMAL" if best is not None else "INFEASIBLE",
        "lower_bound": best["objective"]["total"] if best is not None else None,
        "upper_bound": best["objective"]["total"] if best is not None else None,
        "best": best,
    }


def verify_preconditions(
    *, expected_snapshot: Mapping[str, str] | None = None
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, str]]:
    if (G5_DIR / "g5_summary.json").exists():
        raise AuditError("canonical G5 summary already exists")
    freeze = load_json(G5_DIR / "g5_case_freeze_manifest.json")
    current_snapshot = verification_input_snapshot(freeze)
    if expected_snapshot is not None:
        require_same_snapshot(expected_snapshot, current_snapshot)
    freeze_summary = load_json(G5_DIR / "g5_case_freeze_summary.json")
    preaudit = load_json(G5_DIR / "g5_case_freeze_audit.json")
    run_summary = load_json(G5_DIR / "g5_run_summary.json")
    run_payload = dict(run_summary)
    claimed_run_hash = run_payload.pop("summary_payload_sha256", None)
    if canonical_sha256(run_payload) != claimed_run_hash:
        raise AuditError("G5 run-summary payload hash differs")
    if preaudit.get("status") != "PASS" or preaudit.get("failures"):
        raise AuditError("preobjective case-freeze audit is not a clean PASS")
    regenerated = regenerate_case_freeze_audit(write_output=False)
    if regenerated.get("status") != "PASS" or regenerated.get("failures"):
        raise AuditError("fresh deterministic case-freeze regeneration did not pass")
    for key in (
        "selected_case_count",
        "freeze_manifest_sha256",
        "freeze_summary_sha256",
    ):
        if regenerated.get(key) != preaudit.get(key):
            raise AuditError(f"fresh preobjective audit differs: {key}")
    if preaudit["freeze_manifest_sha256"] != file_sha256(
        G5_DIR / "g5_case_freeze_manifest.json"
    ):
        raise AuditError("preobjective audit points to another freeze manifest")
    if preaudit["freeze_summary_sha256"] != file_sha256(
        G5_DIR / "g5_case_freeze_summary.json"
    ):
        raise AuditError("preobjective audit points to another freeze summary")
    if run_summary.get("status") != "COMPLETED_AWAITING_INDEPENDENT_AUDIT":
        raise AuditError("G5 run is not awaiting independent audit")
    if run_summary["preobjective_audit_sha256"] != file_sha256(
        G5_DIR / "g5_case_freeze_audit.json"
    ):
        raise AuditError("run points to another preobjective audit")
    if run_summary["freeze_manifest_sha256"] != file_sha256(
        G5_DIR / "g5_case_freeze_manifest.json"
    ):
        raise AuditError("run points to another freeze manifest")
    for relative, expected in freeze["dependency_hashes"].items():
        if file_sha256(ROOT / relative) != expected:
            raise AuditError(f"frozen dependency changed: {relative}")
    expected_results = {
        f"{case['case_id'].lower()}_{rep}.json"
        for case in freeze["selected_cases"]
        for rep in ("full", "merge")
    }
    observed_results = {path.name for path in (G5_DIR / "results").glob("*.json")}
    observed_certs = {path.name for path in (G5_DIR / "certificates").glob("*.json")}
    if observed_results != expected_results or observed_certs != expected_results:
        raise AuditError("result or certificate file set differs from the frozen cases")
    # Detect a change that occurred while the precondition checks themselves ran.
    require_same_snapshot(current_snapshot, verification_input_snapshot(freeze))
    return freeze, freeze_summary, run_summary, current_snapshot


def run() -> dict[str, Any]:
    freeze, _, run_summary, initial_snapshot = verify_preconditions()
    failures: list[str] = []
    independent_records: list[dict[str, Any]] = []
    selected_ids = [item["case_id"] for item in freeze["selected_cases"]]
    if len(selected_ids) != len(set(selected_ids)):
        raise AuditError("frozen selected-case IDs are not unique")
    expected_counts = Counter({case_id: 1 for case_id in selected_ids})
    run_records = run_summary.get("cases", [])
    run_counts = Counter(item.get("case_id") for item in run_records)
    if run_counts != expected_counts:
        failures.append(
            "run summary must contain exactly one record per frozen case: "
            f"observed={dict(run_counts)}"
        )
    if run_summary.get("case_count") != len(selected_ids):
        failures.append("run-summary case_count differs from the frozen case count")
    if run_summary.get("restricted_subproblem_only") is not True:
        failures.append("run summary does not limit its claim to the restricted subproblem")
    run_cases = {
        case_id: matches[0]
        for case_id in selected_ids
        if len(matches := [item for item in run_records if item.get("case_id") == case_id]) == 1
    }
    table_path = G5_DIR / "table4_exact_comparison.csv"
    with table_path.open("r", encoding="utf-8-sig", newline="") as handle:
        table_records = list(csv.DictReader(handle))
    table_counts = Counter(row.get("case_id") for row in table_records)
    if table_counts != expected_counts:
        failures.append(
            "Table 4 must contain exactly one row per frozen case: "
            f"observed={dict(table_counts)}"
        )
    table_rows = {
        case_id: matches[0]
        for case_id in selected_ids
        if len(matches := [row for row in table_records if row.get("case_id") == case_id]) == 1
    }

    for case_ref in freeze["selected_cases"]:
        case = load_json(G5_DIR / case_ref["case_manifest_path"])
        candidate_set = load_json(G5_DIR / case_ref["candidate_set_path"])
        problem = load_json(ROOT / case["instance_path"])
        independent_case: dict[str, Any] = {"case_id": case["case_id"]}
        run_case = run_cases.get(case["case_id"])
        if run_case is None:
            failures.append(f"run summary omits {case['case_id']}")
            continue
        certificate_file_hashes: dict[str, str] = {}
        for representation in ("full", "merge"):
            result_path = G5_DIR / "results" / f"{case['case_id'].lower()}_{representation}.json"
            cert_path = G5_DIR / "certificates" / f"{case['case_id'].lower()}_{representation}.json"
            result = load_json(result_path)
            certificate = load_json(cert_path)
            certificate_file_hashes[representation] = file_sha256(cert_path)
            result_payload = dict(result)
            claimed_result_hash = result_payload.pop("result_payload_sha256", None)
            if canonical_sha256(result_payload) != claimed_result_hash:
                failures.append(f"result payload hash mismatch: {case['case_id']}/{representation}")
            cert_payload = dict(certificate)
            claimed_cert_hash = cert_payload.pop("certificate_payload_sha256", None)
            if canonical_sha256(cert_payload) != claimed_cert_hash:
                failures.append(f"certificate payload hash mismatch: {case['case_id']}/{representation}")
            independent = independent_enumeration(
                problem,
                case["instance_id"],
                case["instance_sha256"],
                candidate_set,
                representation,
            )
            independent_case[representation] = independent
            for key in (
                "status",
                "cartesian_combination_count",
                "enumerated_combination_count",
                "feasible_combination_count",
                "infeasible_combination_count",
                "lower_bound",
                "upper_bound",
                "best",
            ):
                if result.get(key) != independent.get(key):
                    failures.append(
                        f"independent enumeration differs: {case['case_id']}/{representation}/{key}"
                    )
            if result.get("complete_enumeration") is not True:
                failures.append(f"enumeration incomplete: {case['case_id']}/{representation}")
            expected_result_identity = {
                "case_id": case["case_id"],
                "instance_id": case["instance_id"],
                "representation": representation,
                "case_manifest_file_sha256": case_ref["case_manifest_file_sha256"],
                "candidate_set_file_sha256": case_ref["candidate_set_file_sha256"],
                "model_payload_sha256": case[f"{representation}_model_sha256"],
            }
            for key, expected in expected_result_identity.items():
                if result.get(key) != expected:
                    failures.append(
                        f"result identity differs: {case['case_id']}/{representation}/{key}"
                    )
            expected_certificate = {
                "case_id": case["case_id"],
                "representation": representation,
                "restricted_subproblem_only": True,
                "case_manifest_file_sha256": case_ref["case_manifest_file_sha256"],
                "candidate_set_file_sha256": case_ref["candidate_set_file_sha256"],
                "model_payload_sha256": case[f"{representation}_model_sha256"],
                "coverage": {
                    "cartesian_combination_count": independent[
                        "cartesian_combination_count"
                    ],
                    "enumerated_combination_count": independent[
                        "enumerated_combination_count"
                    ],
                    "complete": True,
                },
                "status": independent["status"],
                "lower_bound": independent["lower_bound"],
                "upper_bound": independent["upper_bound"],
                "best": independent["best"],
            }
            for key, expected in expected_certificate.items():
                if certificate.get(key) != expected:
                    failures.append(
                        f"certificate differs: {case['case_id']}/{representation}/{key}"
                    )
            if certificate.get("result_payload_sha256") != claimed_result_hash:
                failures.append(f"certificate/result link differs: {case['case_id']}/{representation}")
            if run_case.get(representation) != result:
                failures.append(
                    f"run-summary/result payload differs: {case['case_id']}/{representation}"
                )
        expected_bundle = {
            "case_id": case["case_id"],
            "instance_id": case["instance_id"],
            "witness_id": case["witness_id"],
            "case_manifest_file_sha256": case_ref["case_manifest_file_sha256"],
            "candidate_set_file_sha256": case_ref["candidate_set_file_sha256"],
            "full_model_sha256": case["full_model_sha256"],
            "merge_model_sha256": case["merge_model_sha256"],
            "full_certificate_sha256": certificate_file_hashes["full"],
            "merge_certificate_sha256": certificate_file_hashes["merge"],
        }
        expected_bundle_sha = canonical_sha256(expected_bundle)
        if run_case.get("certificate_bundle") != expected_bundle:
            failures.append(f"certificate bundle differs: {case['case_id']}")
        if run_case.get("certificate_bundle_sha256") != expected_bundle_sha:
            failures.append(f"certificate bundle hash differs: {case['case_id']}")
        row = table_rows.get(case["case_id"])
        if row is not None:
            full = independent_case["full"]
            merge = independent_case["merge"]
            difference = (
                merge["best"]["objective"]["total"]
                - full["best"]["objective"]["total"]
                if full["status"] == merge["status"] == "OPTIMAL"
                else None
            )
            expected_cells = {
                "source_instance_id": case["instance_id"],
                "witness_id": case["witness_id"],
                "case_manifest_sha256": case_ref["case_manifest_file_sha256"],
                "num_blocks": str(case["retained_block_count"]),
                "candidate_placements": str(case["candidate_placement_count"]),
                "solver": case["solver"],
                "solver_version": case["solver_version"],
                "time_limit_s": str(case["time_limit_s"]),
                "full_solve_status": full["status"],
                "full_solve_time_s": str(run_case["full"]["solve_time_s"]),
                "merge_solve_status": merge["status"],
                "full_objective": str(full["upper_bound"]) if full["upper_bound"] is not None else "NA",
                "full_lower_bound": str(full["lower_bound"]) if full["lower_bound"] is not None else "NA",
                "full_upper_bound": str(full["upper_bound"]) if full["upper_bound"] is not None else "NA",
                "merge_solve_time_s": str(run_case["merge"]["solve_time_s"]),
                "merge_objective": str(merge["upper_bound"]) if merge["upper_bound"] is not None else "NA",
                "merge_lower_bound": str(merge["lower_bound"]) if merge["lower_bound"] is not None else "NA",
                "merge_upper_bound": str(merge["upper_bound"]) if merge["upper_bound"] is not None else "NA",
                "certified_difference_merge_minus_full": str(difference) if difference is not None else "NA",
                "guaranteed_difference_lower_bound": str(difference) if difference is not None else "NA",
                "full_model_sha256": case["full_model_sha256"],
                "merge_model_sha256": case["merge_model_sha256"],
                "candidate_set_sha256": case_ref["candidate_set_file_sha256"],
                "full_certificate_sha256": certificate_file_hashes["full"],
                "merge_certificate_sha256": certificate_file_hashes["merge"],
                "certificate_bundle_sha256": expected_bundle_sha,
            }
            for key, expected in expected_cells.items():
                if row.get(key) != expected:
                    failures.append(f"Table 4 differs: {case['case_id']}/{key}")
        independent_records.append(independent_case)

    status = "PASS" if not failures else "FAIL"
    audit = {
        "schema_version": 1,
        "gate": "G5",
        "stage": "independent_result_audit",
        "status": status,
        "restricted_subproblem_only": True,
        "independent_method": (
            "separate no-timeout Cartesian product loop with complete-state Reference "
            "validation and exact official retained-block objective recomputation"
        ),
        "case_count": len(independent_records),
        "cases": independent_records,
        "freeze_manifest_sha256": file_sha256(G5_DIR / "g5_case_freeze_manifest.json"),
        "preobjective_audit_sha256": file_sha256(G5_DIR / "g5_case_freeze_audit.json"),
        "run_summary_sha256": file_sha256(G5_DIR / "g5_run_summary.json"),
        "table4_sha256": file_sha256(table_path),
        "verification_input_file_count": len(initial_snapshot),
        "verification_input_snapshot_sha256": canonical_sha256(initial_snapshot),
        "failures": failures,
        "generated_utc": datetime.now(timezone.utc).isoformat(),
    }
    audit["audit_payload_sha256"] = canonical_sha256(audit)
    staging = Path(tempfile.mkdtemp(prefix="g5_audit_", dir=G5_DIR))
    try:
        write_json(staging / "g5_result_audit.json", audit)
        canonical_summary = {
            "schema_version": 1,
            "gate": "G5",
            "status": status,
            "complete": status == "PASS",
            "restricted_subproblem_only": True,
            "case_count": len(independent_records),
            "freeze_manifest_sha256": audit["freeze_manifest_sha256"],
            "preobjective_audit_sha256": audit["preobjective_audit_sha256"],
            "run_summary_sha256": audit["run_summary_sha256"],
            "result_audit_sha256": file_sha256(staging / "g5_result_audit.json"),
            "table4_sha256": audit["table4_sha256"],
            "generated_utc": datetime.now(timezone.utc).isoformat(),
        }
        canonical_summary["summary_payload_sha256"] = canonical_sha256(canonical_summary)
        write_json(staging / "g5_summary.json", canonical_summary)
        # Reopen and rehash every audit input immediately before any canonical
        # publication.  This covers outcomes as well as all frozen dependencies.
        freeze_again, _, run_again, final_snapshot = verify_preconditions(
            expected_snapshot=initial_snapshot
        )
        if freeze_again != freeze or run_again != run_summary:
            raise AuditError("freeze or run summary changed during independent audit")
        require_same_snapshot(initial_snapshot, final_snapshot)
        if (G5_DIR / "g5_result_audit.json").exists() or (G5_DIR / "g5_summary.json").exists():
            raise AuditError("canonical audit or summary appeared during verification")
        # Audit first; canonical gate summary is the last publication marker.
        staged_audit_path = staging / "g5_result_audit.json"
        destination_audit_path = G5_DIR / "g5_result_audit.json"
        staged_audit_sha256 = file_sha256(staged_audit_path)
        shutil.copy2(staged_audit_path, destination_audit_path)
        if file_sha256(destination_audit_path) != staged_audit_sha256:
            raise AuditError("published result-audit hash differs from staged audit")
        if status == "PASS":
            shutil.copy2(table_path, TABLE_PATH)
            if file_sha256(TABLE_PATH) != initial_snapshot[snapshot_key(table_path)]:
                raise AuditError("published Table 4 hash differs from verified source")
        staged_summary_path = staging / "g5_summary.json"
        destination_summary_path = G5_DIR / "g5_summary.json"
        staged_summary_sha256 = file_sha256(staged_summary_path)
        shutil.copy2(staged_summary_path, destination_summary_path)
        if file_sha256(destination_summary_path) != staged_summary_sha256:
            raise AuditError("published canonical summary hash differs from staged summary")
        shutil.rmtree(staging)
        return canonical_summary
    except Exception:
        if staging.exists():
            shutil.rmtree(staging)
        raise


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, ensure_ascii=False))
