"""Run G5 only after the outcome-blind freeze has been externally approved."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Any


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "implementation"))

from storm_exact.case_builder import canonical_sha256  # noqa: E402
from storm_exact.enumerator import enumerate_frozen_case  # noqa: E402
from audit_g5_case_freeze import run as regenerate_case_freeze_audit  # noqa: E402


G5_DIR = ROOT / "runs" / "gates" / "G5"


class G5Error(RuntimeError):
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


def verify_freeze() -> tuple[dict[str, Any], dict[str, Any]]:
    summary_path = G5_DIR / "g5_case_freeze_summary.json"
    manifest_path = G5_DIR / "g5_case_freeze_manifest.json"
    summary = load_json(summary_path)
    manifest = load_json(manifest_path)
    audit_path = G5_DIR / "g5_case_freeze_audit.json"
    audit = load_json(audit_path)
    if summary.get("objective_evaluated") or manifest.get("objective_evaluated"):
        raise G5Error("case freeze is not outcome-blind")
    if summary.get("status") != "FROZEN_AWAITING_PREOBJECTIVE_AUDIT":
        raise G5Error("case freeze is not ready for exact evaluation")
    if file_sha256(manifest_path) != summary["freeze_manifest_sha256"]:
        raise G5Error("case freeze manifest hash differs from the summary")
    if audit.get("status") != "PASS" or audit.get("failures"):
        raise G5Error("preobjective case-freeze audit is not a clean PASS")
    if audit.get("freeze_manifest_sha256") != file_sha256(manifest_path):
        raise G5Error("preobjective audit points to another freeze manifest")
    if audit.get("freeze_summary_sha256") != file_sha256(summary_path):
        raise G5Error("preobjective audit points to another freeze summary")
    regenerated = regenerate_case_freeze_audit(write_output=False)
    if regenerated.get("status") != "PASS" or regenerated.get("failures"):
        raise G5Error("fresh deterministic case-freeze regeneration did not pass")
    for key in (
        "selected_case_count",
        "freeze_manifest_sha256",
        "freeze_summary_sha256",
    ):
        if regenerated.get(key) != audit.get(key):
            raise G5Error(f"fresh preobjective audit differs: {key}")
    for relative, expected in manifest["dependency_hashes"].items():
        path = ROOT / relative
        if file_sha256(path) != expected:
            raise G5Error(f"frozen dependency changed after case freeze: {relative}")
    for item in manifest["selected_cases"]:
        for key in ("case_manifest", "candidate_set"):
            path_key = f"{key}_path"
            hash_key = f"{key}_file_sha256"
            if file_sha256(G5_DIR / item[path_key]) != item[hash_key]:
                raise G5Error(f"frozen {key} hash differs for {item['case_id']}")
        case = load_json(G5_DIR / item["case_manifest_path"])
        for representation in ("full", "merge"):
            model_ref = case["model_files"][representation]
            if file_sha256(G5_DIR / model_ref["path"]) != model_ref["file_sha256"]:
                raise G5Error(
                    f"frozen {representation} model hash differs for {item['case_id']}"
                )
    return summary, manifest


def validate_staged(
    staging: Path,
    freeze: dict[str, Any],
    table_rows: list[dict[str, Any]],
) -> None:
    expected_names = {
        f"{case['case_id'].lower()}_{representation}.json"
        for case in freeze["selected_cases"]
        for representation in ("full", "merge")
    }
    result_names = {path.name for path in (staging / "results").glob("*.json")}
    certificate_names = {
        path.name for path in (staging / "certificates").glob("*.json")
    }
    if result_names != expected_names or certificate_names != expected_names:
        raise G5Error("staged result/certificate file set differs from frozen cases")
    if {row["case_id"] for row in table_rows} != {
        case["case_id"] for case in freeze["selected_cases"]
    }:
        raise G5Error("staged Table 4 case set differs from frozen cases")
    for name in sorted(expected_names):
        result = load_json(staging / "results" / name)
        result_payload = dict(result)
        claimed_result = result_payload.pop("result_payload_sha256", None)
        if canonical_sha256(result_payload) != claimed_result:
            raise G5Error(f"staged result payload hash mismatch: {name}")
        certificate = load_json(staging / "certificates" / name)
        cert_payload = dict(certificate)
        claimed_cert = cert_payload.pop("certificate_payload_sha256", None)
        if canonical_sha256(cert_payload) != claimed_cert:
            raise G5Error(f"staged certificate payload hash mismatch: {name}")
        if certificate.get("result_payload_sha256") != claimed_result:
            raise G5Error(f"staged certificate/result link mismatch: {name}")


def run() -> dict[str, Any]:
    _, freeze = verify_freeze()
    results_dir = G5_DIR / "results"
    certificates_dir = G5_DIR / "certificates"
    if results_dir.exists() or certificates_dir.exists() or (G5_DIR / "g5_summary.json").exists():
        raise G5Error("G5 outcome artifacts already exist; refusing to overwrite")
    staging = Path(tempfile.mkdtemp(prefix="g5_results_", dir=G5_DIR))
    table_rows: list[dict[str, Any]] = []
    result_records: list[dict[str, Any]] = []
    try:
        for case_ref in freeze["selected_cases"]:
            case = load_json(G5_DIR / case_ref["case_manifest_path"])
            candidates = load_json(G5_DIR / case_ref["candidate_set_path"])
            problem_path = ROOT / case["instance_path"]
            if file_sha256(problem_path) != case["instance_sha256"]:
                raise G5Error(f"instance changed for {case['case_id']}")
            problem = load_json(problem_path)
            representation_results: dict[str, dict[str, Any]] = {}
            certificate_refs: dict[str, dict[str, str]] = {}
            for representation in ("full", "merge"):
                result = enumerate_frozen_case(
                    problem_data=problem,
                    instance_id=case["instance_id"],
                    instance_sha256=case["instance_sha256"],
                    candidate_set=candidates,
                    representation=representation,
                    time_limit_s=float(case["time_limit_s"]),
                )
                result.update(
                    {
                        "case_id": case["case_id"],
                        "instance_id": case["instance_id"],
                        "case_manifest_file_sha256": case_ref[
                            "case_manifest_file_sha256"
                        ],
                        "candidate_set_file_sha256": case_ref[
                            "candidate_set_file_sha256"
                        ],
                        "model_payload_sha256": case[f"{representation}_model_sha256"],
                    }
                )
                result.pop("result_payload_sha256", None)
                result["result_payload_sha256"] = canonical_sha256(result)
                certificate = {
                    "schema_version": 1,
                    "case_id": case["case_id"],
                    "representation": representation,
                    "restricted_subproblem_only": True,
                    "case_manifest_file_sha256": case_ref[
                        "case_manifest_file_sha256"
                    ],
                    "candidate_set_file_sha256": case_ref[
                        "candidate_set_file_sha256"
                    ],
                    "model_payload_sha256": case[f"{representation}_model_sha256"],
                    "coverage": {
                        "cartesian_combination_count": result[
                            "cartesian_combination_count"
                        ],
                        "enumerated_combination_count": result[
                            "enumerated_combination_count"
                        ],
                        "complete": result["complete_enumeration"],
                    },
                    "status": result["status"],
                    "lower_bound": result["lower_bound"],
                    "upper_bound": result["upper_bound"],
                    "best": result["best"],
                    "result_payload_sha256": result["result_payload_sha256"],
                }
                certificate["certificate_payload_sha256"] = canonical_sha256(certificate)
                cert_path = staging / "certificates" / f"{case['case_id'].lower()}_{representation}.json"
                write_json(cert_path, certificate)
                result_path = staging / "results" / f"{case['case_id'].lower()}_{representation}.json"
                write_json(result_path, result)
                representation_results[representation] = result
                certificate_refs[representation] = {
                    "path": cert_path.relative_to(staging).as_posix(),
                    "file_sha256": file_sha256(cert_path),
                    "payload_sha256": certificate["certificate_payload_sha256"],
                }

            full = representation_results["full"]
            merge = representation_results["merge"]
            both_optimal = full["status"] == merge["status"] == "OPTIMAL"
            difference = (
                merge["best"]["objective"]["total"]
                - full["best"]["objective"]["total"]
                if both_optimal
                else None
            )
            guaranteed = None
            if merge["lower_bound"] is not None and full["upper_bound"] is not None:
                guaranteed = merge["lower_bound"] - full["upper_bound"]
            bundle = {
                "case_id": case["case_id"],
                "instance_id": case["instance_id"],
                "witness_id": case["witness_id"],
                "case_manifest_file_sha256": case_ref["case_manifest_file_sha256"],
                "candidate_set_file_sha256": case_ref["candidate_set_file_sha256"],
                "full_model_sha256": case["full_model_sha256"],
                "merge_model_sha256": case["merge_model_sha256"],
                "full_certificate_sha256": certificate_refs["full"]["file_sha256"],
                "merge_certificate_sha256": certificate_refs["merge"]["file_sha256"],
            }
            bundle_sha = canonical_sha256(bundle)
            record = {
                "case_id": case["case_id"],
                "instance_id": case["instance_id"],
                "witness_id": case["witness_id"],
                "full": full,
                "merge": merge,
                "certified_difference_merge_minus_full": difference,
                "guaranteed_difference_lower_bound": guaranteed,
                "certificate_bundle": bundle,
                "certificate_bundle_sha256": bundle_sha,
            }
            result_records.append(record)
            table_rows.append(
                {
                    "case_id": case["case_id"],
                    "source_instance_id": case["instance_id"],
                    "witness_id": case["witness_id"],
                    "case_manifest_sha256": case_ref["case_manifest_file_sha256"],
                    "num_blocks": case["retained_block_count"],
                    "candidate_placements": case["candidate_placement_count"],
                    "solver": case["solver"],
                    "solver_version": case["solver_version"],
                    "time_limit_s": case["time_limit_s"],
                    "full_solve_status": full["status"],
                    "full_solve_time_s": full["solve_time_s"],
                    "full_objective": full["best"]["objective"]["total"] if full["best"] else "NA",
                    "full_lower_bound": full["lower_bound"] if full["lower_bound"] is not None else "NA",
                    "full_upper_bound": full["upper_bound"] if full["upper_bound"] is not None else "NA",
                    "merge_solve_status": merge["status"],
                    "merge_solve_time_s": merge["solve_time_s"],
                    "merge_objective": merge["best"]["objective"]["total"] if merge["best"] else "NA",
                    "merge_lower_bound": merge["lower_bound"] if merge["lower_bound"] is not None else "NA",
                    "merge_upper_bound": merge["upper_bound"] if merge["upper_bound"] is not None else "NA",
                    "certified_difference_merge_minus_full": difference if difference is not None else "NA",
                    "guaranteed_difference_lower_bound": guaranteed if guaranteed is not None else "NA",
                    "full_model_sha256": case["full_model_sha256"],
                    "merge_model_sha256": case["merge_model_sha256"],
                    "candidate_set_sha256": case_ref["candidate_set_file_sha256"],
                    "full_certificate_sha256": certificate_refs["full"]["file_sha256"],
                    "merge_certificate_sha256": certificate_refs["merge"]["file_sha256"],
                    "certificate_bundle_sha256": bundle_sha,
                }
            )

        table_path = staging / "table4_exact_comparison.csv"
        fields = list(table_rows[0]) if table_rows else []
        with table_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(table_rows)
        run_summary = {
            "schema_version": 1,
            "gate": "G5",
            "stage": "exact_run",
            "status": "COMPLETED_AWAITING_INDEPENDENT_AUDIT",
            "complete": True,
            "restricted_subproblem_only": True,
            "case_count": len(result_records),
            "cases": result_records,
            "freeze_manifest_sha256": file_sha256(
                G5_DIR / "g5_case_freeze_manifest.json"
            ),
            "preobjective_audit_sha256": file_sha256(
                G5_DIR / "g5_case_freeze_audit.json"
            ),
            "table4_sha256": file_sha256(table_path),
            "generated_utc": datetime.now(timezone.utc).isoformat(),
        }
        run_summary["summary_payload_sha256"] = canonical_sha256(run_summary)
        write_json(staging / "g5_run_summary.json", run_summary)

        validate_staged(staging, freeze, table_rows)
        # Close the TOCTOU window: regenerate every freeze/audit/hash check and
        # confirm outcome paths are still absent immediately before publication.
        _, freeze_again = verify_freeze()
        if freeze_again != freeze:
            raise G5Error("case freeze changed during exact evaluation")
        if results_dir.exists() or certificates_dir.exists() or any(
            (G5_DIR / name).exists()
            for name in (
                "table4_exact_comparison.csv",
                "g5_run_summary.json",
                "g5_result_audit.json",
                "g5_summary.json",
            )
        ):
            raise G5Error("G5 outcome artifact appeared during staged evaluation")
        (staging / "results").replace(results_dir)
        (staging / "certificates").replace(certificates_dir)
        shutil.copy2(table_path, G5_DIR / "table4_exact_comparison.csv")
        # The run summary is the last runner publication marker.  It is not a
        # canonical gate PASS; only verify_g5_results.py may publish that.
        shutil.copy2(staging / "g5_run_summary.json", G5_DIR / "g5_run_summary.json")
        shutil.rmtree(staging)
        return run_summary
    except Exception:
        if staging.exists():
            shutil.rmtree(staging)
        raise


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, ensure_ascii=False))
