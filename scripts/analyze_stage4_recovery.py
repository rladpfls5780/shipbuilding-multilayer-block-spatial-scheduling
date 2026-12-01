"""Recovery-aware final Stage 4 analysis.

This is a new post-completion reader.  It does not alter the frozen campaign,
the stopped controller state, or any search attempt.  The 192 new rows are
adopted only through the immutable incident-recovery authority chain, then
combined with the 96 independently verified CORE240 reuse rows.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import sys

import analyze_stage4 as base


ROOT = Path(__file__).resolve().parent
PREPARED = ROOT / "prepared"
OUT = ROOT / "analysis"
INCIDENT = ROOT / "incidents" / "20261130_memory_exhaustion_recovery"
ADMISSION_FREEZE = ROOT / "admission_recovery_freeze_manifest.json"
RECOVERY_STATUS = INCIDENT / "recovery_status.json"
COMBINED_ADOPTION = INCIDENT / "combined_192_adoption_manifest.json"
RECOVERY_MANIFEST = INCIDENT / "recovery_manifest.json"
ORIGINAL_TREE_SEAL = INCIDENT / "original_main_tree_seal.json"

EXPECTED_NON_MANIFEST_OUTPUTS = {
    "all_runs.csv",
    "paired_seed_gains.csv",
    "instance_area_gains.csv",
    "area_summary.csv",
    "certified_return_rates.csv",
    "summary.json",
    "area_vs_symmetric_gain.png",
    "area_vs_symmetric_gain.pdf",
    "REPORT.md",
}


def collect_recovery():
    """Fail closed on every authority and artifact binding before output."""
    sources: dict[str, str] = {}

    def bind(path, expected=None):
        path = Path(path).resolve()
        actual = base.digest(path)
        base.check(expected is None or actual == expected, f"source hash changed: {path}")
        base.check(
            str(path) not in sources or sources[str(path)] == actual,
            f"source was bound inconsistently: {path}",
        )
        sources[str(path)] = actual
        return path

    def bind_inventory(freeze, inventory_name, hash_name):
        inventory = freeze.get(inventory_name)
        base.check(isinstance(inventory, dict) and inventory, f"empty {inventory_name}")
        base.check(
            base.canonical_hash(inventory) == freeze.get(hash_name),
            f"{inventory_name} digest differs",
        )
        for raw_path, expected in inventory.items():
            bind(raw_path, expected)

    protocol = base.load(bind(ROOT / "protocol.json"))
    base.check(protocol["tie_tolerance"] == base.TOL, "analysis tolerance differs")
    bind(ROOT / "EXPERIMENT_PLAN.md", protocol["experiment_plan_sha256"])
    bind(ROOT / "analyze_stage4.py")
    bind(Path(__file__))

    freeze = base.load(bind(ADMISSION_FREEZE))
    base.check(
        freeze.get("schema") == "storm-layer-benefit-stage4-admission-recovery-freeze-v1",
        "bad admission-recovery freeze schema",
    )
    base.check(
        freeze.get("state") == "FROZEN_FOR_60S_TECHNICAL_PREFLIGHT_THEN_UNCHANGED_MAIN",
        "admission-recovery freeze is not active",
    )
    bind_inventory(freeze, "source_inventory", "source_inventory_sha256")
    bind_inventory(freeze, "artifact_inventory", "artifact_inventory_sha256")
    environment = freeze.get("environment")
    base.check(
        isinstance(environment, dict)
        and base.canonical_hash(environment) == freeze.get("environment_sha256"),
        "environment digest differs",
    )
    pools = environment.get("numeric_thread_pools", [])
    base.check(
        pools and all(int(pool.get("num_threads", -1)) == 1 for pool in pools),
        "numeric pools are not all single-threaded",
    )
    base.check(freeze.get("protocol_sha256") == base.digest(ROOT / "protocol.json"), "freeze/protocol differs")
    base.check(
        freeze.get("experiment_plan_sha256") == base.digest(ROOT / "EXPERIMENT_PLAN.md"),
        "freeze/experiment plan differs",
    )
    base.check(
        freeze.get("main_policy", {}).get("row_count") == 192
        and freeze.get("main_policy", {}).get("automatic_retry") is False,
        "frozen main policy differs",
    )

    recovery_status = base.load(bind(RECOVERY_STATUS))
    base.check(
        recovery_status.get("schema") == "storm-stage4-memory-recovery-status-v1"
        and recovery_status.get("state") == "COMPLETE_192_INDEPENDENTLY_VERIFIED",
        "recovery status is not complete",
    )
    base.check(
        recovery_status.get("planned") == recovery_status.get("completed") == 5
        and recovery_status.get("adopted_rows") == 192,
        "recovery status counts differ",
    )
    base.check(
        Path(recovery_status["combined_manifest"]).resolve() == COMBINED_ADOPTION.resolve(),
        "recovery status points to another combined manifest",
    )
    combined = base.load(bind(COMBINED_ADOPTION, recovery_status["combined_manifest_sha256"]))
    base.check(
        combined.get("schema") == "storm-stage4-combined-192-adoption-v1"
        and combined.get("status") == "MAIN_PASS_INDEPENDENTLY_VERIFIED_WITH_INCIDENT_RECOVERY",
        "combined adoption is not independently verified",
    )
    base.check(
        combined.get("planned") == combined.get("completed") == 192
        and combined.get("original_rows") == 187
        and combined.get("recovery_rows") == 5,
        "combined adoption counts differ",
    )
    admission_freeze_sha256 = base.digest(ADMISSION_FREEZE)
    base.check(
        combined.get("admission_recovery_freeze_sha256") == admission_freeze_sha256,
        "combined adoption freeze differs",
    )
    base.check(
        combined.get("source_bundle_sha256") == freeze.get("source_inventory_sha256"),
        "combined adoption source bundle differs",
    )

    recovery = base.load(bind(RECOVERY_MANIFEST, combined["recovery_manifest_sha256"]))
    base.check(
        recovery.get("schema") == "storm-stage4-memory-recovery-manifest-v1"
        and recovery.get("recovery_id") == combined.get("recovery_id"),
        "recovery manifest identity differs",
    )
    base.check(
        recovery.get("scientific_design_unchanged") is True
        and recovery.get("frozen_worker_code_unchanged") is True
        and recovery.get("failure_policy") == "stop on first failure; no automatic retry",
        "recovery policy differs",
    )
    bind(INCIDENT / "memory_recovery_helper.py", recovery["helper_sha256"])
    bind(INCIDENT / "memory_recovery_orchestrator.py", recovery["orchestrator_sha256"])

    seal = base.load(bind(ORIGINAL_TREE_SEAL, combined["original_tree_seal_sha256"]))
    base.check(seal.get("schema") == "storm-stage4-original-main-tree-seal-v1", "bad original-tree seal")
    snapshot = seal.get("snapshot", {})
    base.check(
        snapshot.get("attempt_count") == 188
        and snapshot.get("run_json_count") == 187
        and snapshot.get("validation_json_count") == 187
        and snapshot.get("error_json_count") == 1,
        "original-tree accounting differs",
    )
    base.check(
        base.canonical_hash(snapshot.get("files", {})) == snapshot.get("files_sha256"),
        "original-tree inventory digest differs",
    )
    external_state = snapshot.get("external_state_files", {})
    base.check(
        base.canonical_hash(external_state) == snapshot.get("external_state_files_sha256"),
        "original external-state digest differs",
    )
    for raw_path, metadata in external_state.items():
        bound = bind(raw_path, metadata["sha256"])
        base.check(bound.stat().st_size == int(metadata["size"]), "external-state size differs")
    stopped_state = base.load(ROOT / "controller_state.json")
    base.check(
        stopped_state.get("state") == "STOPPED_ERROR_NO_AUTOMATIC_RETRY"
        and stopped_state.get("planned") == 192
        and stopped_state.get("completed") == 187
        and len(stopped_state.get("results", [])) == 187,
        "sealed stopped-controller evidence differs",
    )

    failure = recovery["original_failure"]
    failed_attempt = Path(failure["attempt"])
    bind(failed_attempt / "error.json", failure["error_sha256"])
    bind(failed_attempt / "request.json", failure["request_file_sha256"])
    bind(failed_attempt / "terminal.json", failure["terminal_sha256"])
    bind(failed_attempt / "worker.log", failure["worker_log_sha256"])

    adopted = base.unique_index(combined["adopted"], "run_id")
    base.check(len(adopted) == 192, "combined adoption coverage differs")
    base.check(
        Counter(row["source"] for row in adopted.values())
        == {"ORIGINAL_187": 187, "MEMORY_RECOVERY": 5},
        "combined adoption source counts differ",
    )
    base.check(
        Counter((row["source"], int(row["campaign_attempt_ordinal"])) for row in adopted.values())
        == {("ORIGINAL_187", 1): 187, ("MEMORY_RECOVERY", 1): 4, ("MEMORY_RECOVERY", 2): 1},
        "campaign-attempt provenance differs",
    )
    base.check(
        all(row.get("selection_rule") == "fixed unfinished-row recovery; objective values were not used" for row in adopted.values()),
        "objective-independent adoption rule differs",
    )
    second_attempts = [row for row in adopted.values() if int(row["campaign_attempt_ordinal"]) == 2]
    base.check(
        len(second_attempts) == 1
        and second_attempts[0]["run_id"] == failure["run_id"]
        and Path(second_attempts[0]["original_failed_attempt"]).resolve() == failed_attempt.resolve(),
        "explicit retry provenance differs",
    )

    matrix_expected = freeze["matrix_enrichment_audit"]["reconstructed_comparison_matrix_sha256"]
    matrix = base.rows(bind(PREPARED / "comparison_matrix.csv", matrix_expected))
    base.check(len(matrix) == 288, "comparison matrix is not 288 rows")
    base.unique_index(matrix, "run_id")
    base.check(
        Counter((row["source"], int(row["area_pct"])) for row in matrix)
        == {("CORE240_REUSE", 100): 96, ("STAGE4_NEW", 90): 96, ("STAGE4_NEW", 80): 96},
        "comparison design counts differ",
    )
    base.check(
        set(adopted) == {row["run_id"] for row in matrix if row["source"] == "STAGE4_NEW"},
        "combined adoption does not cover the fixed new-row matrix",
    )
    matrix_index = {row["run_id"]: row for row in matrix}

    recovery_targets = base.unique_index(recovery["target_rows"], "run_id")
    base.check(
        set(recovery_targets) == {row["run_id"] for row in adopted.values() if row["source"] == "MEMORY_RECOVERY"}
        == set(recovery["target_run_ids"]),
        "fixed recovery targets differ",
    )
    receipts = {}
    for run_id, target in recovery_targets.items():
        row = matrix_index[run_id]
        base.check(row["design_sha256"] == target["matrix_design_sha256"], "recovery design hash differs")
        receipt_path = bind(INCIDENT / "receipts" / f"{run_id}.json")
        receipt = base.load(receipt_path)
        current = adopted[run_id]
        base.check(
            receipt.get("schema") == "storm-stage4-memory-recovery-row-receipt-v1"
            and receipt.get("status") == "PASS"
            and receipt.get("run_id") == run_id
            and receipt.get("recovery_id") == combined["recovery_id"],
            "recovery receipt identity differs",
        )
        base.check(
            receipt.get("matrix_design_sha256") == row["design_sha256"]
            and receipt.get("execution_freeze_sha256") == admission_freeze_sha256
            and receipt.get("source_bundle_sha256") == combined["source_bundle_sha256"],
            "recovery receipt authority differs",
        )
        base.check(
            receipt.get("certificate_sha256") == current["independent_certificate_sha256"]
            and receipt.get("run_sha256") == current["run_sha256"]
            and receipt.get("solution_sha256") == current["solution_sha256"]
            and receipt.get("objective") == current["objective"],
            "recovery receipt artifact binding differs",
        )
        receipts[run_id] = receipt

    reuse = base.load(bind(PREPARED / "area100_core240_ab_t_reuse.json"))
    base.check(
        reuse.get("status") == "BOUND_AND_INDEPENDENTLY_VERIFIED"
        and reuse.get("adopted_run_count") == 96,
        "reuse authority differs",
    )
    reused = base.unique_index(reuse["adopted_runs"], "run_id")
    base.check(len(reused) == 96, "reuse coverage differs")

    initialization = base.rows(bind(PREPARED / "initialization_outcomes.csv"))
    init_index = base.unique_index(initialization, "shared_initial_id")
    base.check(len(init_index) == 144, "shared-initial coverage differs")
    base.check(
        Counter(row["status"] for row in initialization)
        == {"VALIDATED_SHARED_INITIAL": 96, "VALIDATED_SHARED_INITIAL_REUSED": 48},
        "shared-initial outcomes differ",
    )
    audit = base.load(bind(PREPARED / "initialization_audit.json"))
    transforms = base.load(bind(PREPARED / "transform_manifest.json"))

    detail = []
    for row in matrix:
        outcome = init_index[row["shared_initial_id"]]
        base.check(row["shared_initial_status"] == outcome["status"], "shared initial status differs")
        initial_valid = outcome["status"] in base.SUCCESS_INITIALS
        base.check(initial_valid, "final adopted row lacks a validated shared initial")
        bind(base.resolve(row["input_path"]), row["input_sha256"])
        bind(base.resolve(row["initial_path"]), row["initial_sha256"])

        record = {key: row[key] for key in (
            "run_id", "source", "instance_id", "block_count", "cell", "representation",
            "checking_method", "budget_label", "initial_seed", "search_seed", "time_limit_s",
            "shared_initial_id", "shared_initial_status", "input_sha256", "initial_sha256"
        )}
        record.update(
            area_pct=int(row["area_pct"]),
            initial_valid=True,
            certified_return=False,
            status="",
            reason="",
            certificate_path="",
            attempt_path="",
            adoption_source="",
            campaign_attempt_ordinal=None,
            original_failed_attempt="",
            adoption_manifest_sha256=base.digest(COMBINED_ADOPTION) if row["source"] == "STAGE4_NEW" else "",
            recovery_id=combined["recovery_id"] if row["source"] == "STAGE4_NEW" else "",
            total=None,
            tardiness=None,
            imbalance=None,
            preference_loss=None,
            initial_total=None,
            improved_from_initial=None,
            completed_iterations=None,
            wall_time_s=None,
            realized_area_ratio=float(row["realized_area_ratio"]),
        )

        if row["source"] == "CORE240_REUSE":
            old = reused[row["adopted_run_id"]]
            for key in ("instance_id", "cell", "initial_seed", "search_seed"):
                base.check(str(old[key]) == str(row[key]), f"reuse identity differs: {key}")
            attempt = Path(old["attempt_path"])
            for name, expected in old["artifacts"].items():
                bind(attempt / name, expected)
            certificate_path = bind(old["verification_detail_path"], old["verification_detail_sha256"])
            cert = base.load(certificate_path)
            base.check(
                cert["status"] == "PASS"
                and cert["run_id"] == old["run_id"]
                and cert["objective"] == old["objective"],
                "reuse certificate differs",
            )
            base.check(
                cert["run_sha256"] == old["artifacts"]["run.json"]
                and cert["solution_sha256"] == old["artifacts"]["solution.json"],
                "reuse certificate artifacts differ",
            )
            run = base.load(attempt / "run.json")
            record["adoption_source"] = "CORE240_REUSE"
        else:
            current = adopted[row["run_id"]]
            attempt = Path(current["attempt"]).resolve()
            if current["source"] == "ORIGINAL_187":
                expected_attempt = (ROOT / "runs" / "main" / row["run_id"] / "attempt-001").resolve()
            else:
                expected_attempt = (
                    ROOT / "runs" / "main" / "incident-memory-recovery-20261130"
                    / row["run_id"] / "attempt-001"
                ).resolve()
            base.check(attempt == expected_attempt, "adopted attempt path differs from provenance")

            artifact_hashes = {
                "independent_verification.json": current["independent_certificate_sha256"],
                "request.json": current["request_sha256"],
                "run.json": current["run_sha256"],
                "solution.json": current["solution_sha256"],
                "terminal.json": current["terminal_sha256"],
                "trace.json": current["trace_sha256"],
                "validation.json": current["validation_sha256"],
            }
            for name, expected in artifact_hashes.items():
                bind(attempt / name, expected)
            certificate_path = attempt / "independent_verification.json"
            cert = base.load(certificate_path)
            base.check(
                cert["status"] == "PASS"
                and cert["scope"] == "main"
                and cert["run_id"] == row["run_id"]
                and cert["main_run_id"] == row["run_id"],
                "new certificate identity differs",
            )
            base.check(
                cert["execution_freeze_sha256"] == admission_freeze_sha256
                and cert["exact_entry_exit_per_block"]
                and cert["reference_complete_feasible"]
                and cert["saved_order_official_feasible"],
                "new certificate authority or feasibility differs",
            )
            for cert_key, artifact_name in (
                ("run_sha256", "run.json"),
                ("solution_sha256", "solution.json"),
                ("validation_sha256", "validation.json"),
                ("terminal_sha256", "terminal.json"),
                ("trace_sha256", "trace.json"),
                ("request_file_sha256", "request.json"),
            ):
                base.check(cert[cert_key] == artifact_hashes[artifact_name], f"certificate {cert_key} differs")
            bind(attempt / "worker.log", cert["worker_log_sha256"])
            bind(attempt / "barrier" / "ready-00.json", cert["ready_sha256"])
            bind(attempt / "barrier" / "start.json", cert["start_signal_sha256"])

            request = base.load(attempt / "request.json")
            base.check(
                request["run_id"] == row["run_id"]
                and request["main_run_id"] == row["run_id"]
                and request["matrix_design_sha256"] == row["design_sha256"]
                and request["execution_freeze_sha256"] == admission_freeze_sha256
                and request["source_bundle_sha256"] == combined["source_bundle_sha256"],
                "request authority differs",
            )
            for key in ("instance_id", "cell", "representation", "checking_method", "budget_label"):
                base.check(str(request[key]) == str(row[key]), f"request identity differs: {key}")
            for key in ("area_pct", "block_count", "initial_seed", "search_seed", "time_limit_s"):
                base.check(int(request[key]) == int(row[key]), f"request identity differs: {key}")
            base.check(cert["objective"] == current["objective"], "combined/certificate objective differs")
            if current["source"] == "MEMORY_RECOVERY":
                receipt = receipts[row["run_id"]]
                base.check(
                    receipt["request_sha256"] == request["request_sha256"]
                    and receipt["scientific_design_sha256"] == request["design_sha256"],
                    "recovery receipt scientific request differs",
                )
            run = base.load(attempt / "run.json")
            record.update(
                adoption_source=current["source"],
                campaign_attempt_ordinal=int(current["campaign_attempt_ordinal"]),
                original_failed_attempt=current.get("original_failed_attempt") or "",
            )

        base.check(run["objective"] == cert["objective"], "run/certificate objective differs")
        base.check(
            run["hard_deadline_overrun_ns"] == 0
            and float(run["wall_time_s"]) <= int(row["time_limit_s"]),
            "late returned schedule",
        )
        history = run["best_so_far_history"]
        base.check(history and history[0]["elapsed_s"] == 0, "initial objective missing")
        for key in base.OBJECTIVES:
            value = float(run["objective"][key])
            base.check(math.isfinite(value), "non-finite objective component")
            record[key] = value
        record.update(
            status="PASS",
            certified_return=True,
            certificate_path=str(certificate_path),
            attempt_path=str(attempt),
            initial_total=float(history[0]["total"]),
            improved_from_initial=float(history[0]["total"]) - record["total"] > base.TOL,
            completed_iterations=int(run["counters"]["completed_iterations"]),
            wall_time_s=float(run["wall_time_s"]),
        )
        detail.append(record)

    authority = {
        "mode": "RECOVERY_AWARE_FIXED_ADOPTION",
        "recovery_id": combined["recovery_id"],
        "combined_adoption_manifest": str(COMBINED_ADOPTION),
        "combined_adoption_manifest_sha256": base.digest(COMBINED_ADOPTION),
        "admission_recovery_freeze": str(ADMISSION_FREEZE),
        "admission_recovery_freeze_sha256": admission_freeze_sha256,
        "original_tree_seal": str(ORIGINAL_TREE_SEAL),
        "original_tree_seal_sha256": base.digest(ORIGINAL_TREE_SEAL),
        "original_rows": 187,
        "recovery_rows": 5,
        "recovery_first_attempt_rows": 4,
        "recovery_explicit_second_attempt_rows": 1,
        "selection_rule": "fixed unfinished-row recovery; objective values were not used",
        "stopped_controller_preserved": True,
    }
    return detail, audit, transforms, dict(sorted(sources.items())), authority


def calculate():
    detail, audit, transforms, sources, authority = collect_recovery()
    pairs, instances, summaries, returns = base.aggregate(detail)
    base.check(len(detail) == 288 and len(pairs) == 144 and len(instances) == 48, "final accounting differs")
    base.check(all(row["paired_certified"] for row in pairs), "uncertified seed pair remains")
    base.check(all(row["status"] == "COMPLETE_3_OF_3" for row in instances), "incomplete instance remains")
    base.check(all(row["certified_on_time"] == 48 for row in returns), "incomplete return-rate cell remains")
    return detail, audit, transforms, sources, authority, pairs, instances, summaries, returns


def write_outputs(calculated):
    detail, audit, transforms, sources, authority, pairs, instances, summaries, returns = calculated
    for name, data in (
        ("all_runs.csv", detail),
        ("paired_seed_gains.csv", pairs),
        ("instance_area_gains.csv", instances),
        ("area_summary.csv", summaries),
        ("certified_return_rates.csv", returns),
    ):
        base.csv_out(OUT / name, data)

    provenance_counts = dict(sorted(Counter(row["adoption_source"] for row in detail).items()))
    summary = {
        "status": "COMPLETE_EXPLORATORY_DESCRIPTIVE_RECOVERY_AWARE",
        "all_runs": 288,
        "reused_runs": 96,
        "new_runs": 192,
        "paired_seed_rows": 144,
        "instance_area_rows": 48,
        "provenance_counts": provenance_counts,
        "recovery_authority": authority,
        "area_summary": summaries,
        "return_rates": returns,
        "initialization_audit": audit,
        "normalization_audits": transforms["instance_area_audits"],
        "quantiles": "linear interpolation at (n-1)*p; no p-values",
        "tie_tolerance_objective": base.TOL,
        "gain_definition": "200*(objective_B-objective_A)/(|objective_A|+|objective_B|); positive favors A",
        "source_file_count": len(sources),
    }
    base.json_out(OUT / "summary.json", summary)
    base.figure(instances, summaries)

    text = [
        "# Bay 용량 축소 결과 (복구 인지 최종 분석)",
        "",
        "탐색적 기술 분석이다. 모든 수준에서 같은 T 예산을 비교했다.",
        "",
        "| 명목 bay 폭 수준 | 완전한 인스턴스 | A–B 이득 중앙값(%) | Q1 | Q3 | A/동률/B |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in summaries:
        text.append(
            f"| {row['area_pct']}% | {row['complete_instances']}/16 | "
            f"{row['median_gain_pct']:.10f} | {row['q1_gain_pct']:.10f} | "
            f"{row['q3_gain_pct']:.10f} | {row['A_wins']}/{row['ties']}/{row['B_wins']} |"
        )
    text += [
        "",
        "양수는 A(층 보존+가속 검사) 우위다. 각 인스턴스 값은 세 paired seed 이득의 중앙값이다.",
        "48개 인스턴스-면적 조합과 144개 seed 쌍이 모두 완전하며, 6개 면적-구성 셀 모두 48/48 정시 독립 검증 일정이다.",
        "",
        "100%의 96행은 기존 CORE240 검증 결과다. 90/80%의 192행은 Stage 4 후속 실행이다.",
        "Stage 4 중 187행은 원 실행, 5행은 메모리 소진 사고 후 고정된 미완료 행 복구다.",
        "복구 5행 중 1행만 명시적으로 승인된 두 번째 campaign attempt이고, 나머지 4행은 실행되지 않았던 행의 첫 attempt다.",
        "채택 대상은 목적값과 무관하게 사고 전 고정되었고, 과학 설계와 동결 worker 코드는 바뀌지 않았다.",
        "원 controller_state와 실패 attempt는 수정하지 않고 보존했다.",
        "",
        "가속 검사는 A/B에 공통 적용했다. 따라서 이 비교는 가속 효과의 추가 추정이 아니다.",
        "명목 폭 수준은 정수 폭 반올림 때문에 실제 총면적 비율과 조금 다르다.",
        "원시 목적값의 수준 간 차이를 순수한 공간 압력 효과로 해석하지 않는다.",
        "p-value를 계산하지 않았으며, 결과는 탐색적 기술 통계로만 해석한다.",
        "",
    ]
    base.immutable(OUT / "REPORT.md", "\n".join(text))

    actual = {path.name for path in OUT.iterdir() if path.is_file() and path.name != "manifest.json"}
    base.check(actual == EXPECTED_NON_MANIFEST_OUTPUTS, f"unexpected analysis output set: {sorted(actual)}")
    outputs = {name: base.digest(OUT / name) for name in sorted(EXPECTED_NON_MANIFEST_OUTPUTS)}
    manifest = {
        "schema": "stage4-recovery-aware-analysis-manifest-v1",
        "status": "PASS",
        "authority": authority,
        "accounting": {
            "all_runs": 288,
            "reused_runs": 96,
            "new_original_rows": 187,
            "new_recovery_rows": 5,
            "paired_seed_rows": 144,
            "instance_area_rows": 48,
        },
        "sources": sources,
        "outputs": outputs,
    }
    base.json_out(OUT / "manifest.json", manifest)
    return manifest


def verify_only():
    calculated = calculate()
    summaries = calculated[-2]
    returns = calculated[-1]
    print(json.dumps({
        "status": "PASS_READ_ONLY_RECOVERY_AWARE",
        "rows": len(calculated[0]),
        "sources": len(calculated[3]),
        "area_summary": summaries,
        "return_rates": returns,
    }, ensure_ascii=False, indent=2, allow_nan=False))


def run():
    manifest = write_outputs(calculate())
    print(json.dumps({
        "status": "PASS",
        "output": str(OUT),
        "rows": manifest["accounting"]["all_runs"],
        "manifest_sha256": base.digest(OUT / "manifest.json"),
    }, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("run", "verify", "selftest"))
    args = parser.parse_args()
    try:
        if args.command == "selftest":
            base.selftest()
        elif args.command == "verify":
            verify_only()
        else:
            run()
    except Exception as error:
        print(f"RECOVERY_AWARE_ANALYSIS_BLOCKED: {type(error).__name__}: {error}", file=sys.stderr)
        raise
