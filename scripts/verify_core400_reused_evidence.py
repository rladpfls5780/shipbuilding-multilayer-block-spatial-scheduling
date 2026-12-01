"""Revalidate reused CORE400 initials and stored strict witnesses.

This script never regenerates an initial schedule or searches for a witness.
It reopens the immutable evidence, checks its hashes, and evaluates the stored
objects with the current CORE400 adapters and the independent raw-polygon
certifier.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import csv
from dataclasses import asdict
from hashlib import sha256
import importlib.util
import json
import math
import os
from pathlib import Path
import sys


for _name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[_name] = "1"
os.environ["PYTHONHASHSEED"] = "0"
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"


ROOT = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "implementation"))

import core400_experiment as quality  # noqa: E402
from storm_core import AcceleratedEvaluator, MaskFactory, ReferenceEvaluator, order_digest  # noqa: E402
from storm_core.witness_certifier import RawPolygonWitnessCertifier  # noqa: E402
from storm_search.g7_adapter import to_logical_state, to_proposal  # noqa: E402
from storm_search.model import Assignment, SearchProblem  # noqa: E402
from storm_search.objective import official_objective  # noqa: E402
from storm_search_core400.adapter import build_core400_adapter  # noqa: E402


OUTPUT = quality.RUN_ROOT / "gates" / "reused_evidence_validation.json"
INITIAL_CHECKPOINT = quality.RUN_ROOT / "gates" / "reused_initials_checkpoint.json"
G4 = ROOT / "runs" / "gates" / "G4"


def digest(path: Path) -> str:
    result = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def canonical_hash(value: object) -> str:
    return sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def load_official():
    spec = importlib.util.spec_from_file_location("core400_reuse_official", quality.CHECKER)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot import official checker")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.check_feasibility


def _validate_initial_group(items: list[dict]) -> list[dict]:
    official = load_official()
    records = []
    first = items[0]
    instance_path = ROOT / first["input_path"]
    if digest(instance_path) != first["input_sha256"]:
        raise RuntimeError(f"reused instance hash mismatch: {instance_path}")
    data = read_json(instance_path)
    problem = SearchProblem.from_mapping(first["instance_id"], first["input_sha256"], data)
    factory = MaskFactory(data)
    for item in items:
        if item["instance_id"] != first["instance_id"] or item["input_sha256"] != first["input_sha256"]:
            raise RuntimeError("initial validation group mixes instances")
        instance_path = ROOT / item["input_path"]
        initial_path = ROOT / item["assignments_path"]
        solution_path = ROOT / item["solution_path"]
        for path, expected in (
            (instance_path, item["input_sha256"]),
            (initial_path, item["assignments_sha256"]),
            (solution_path, item["solution_sha256"]),
        ):
            if digest(path) != expected:
                raise RuntimeError(f"reused initial hash mismatch: {path}")
        initial_payload = read_json(initial_path)
        assignments = tuple(Assignment(*row) for row in initial_payload["assignments"])
        statuses = {}
        for representation in ("full", "merge"):
            for method in ("reference", "m2"):
                adapter = build_core400_adapter(
                    problem_data=data,
                    search_problem=problem,
                    representation=representation,
                    checking_method=method,
                    initial=assignments,
                    mask_factory=factory,
                )
                adapter.assert_complete_feasible(assignments, problem)
                statuses[f"{representation}_{method}"] = "PASS"
        solution = read_json(solution_path)
        report = official(data, solution)
        if report.get("feasible") is not True or report.get("violations"):
            raise RuntimeError(f"official checker rejected {item['initial_solution_id']}")
        objective = official_objective(problem, assignments)
        if not math.isclose(objective.total, float(report["objective"]), rel_tol=1e-12, abs_tol=1e-6):
            raise RuntimeError(f"initial objective mismatch: {item['initial_solution_id']}")
        records.append(
            {
                "initial_solution_id": item["initial_solution_id"],
                "instance_id": item["instance_id"],
                "seed": item["seed"],
                "input_sha256": item["input_sha256"],
                "assignments_sha256": item["assignments_sha256"],
                "solution_sha256": item["solution_sha256"],
                "adapter_statuses": statuses,
                "official_checker": "PASS",
                "objective": asdict(objective),
            }
        )
    return records


def _groups(rows: list[dict], key: str) -> list[list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(str(row[key]), []).append(row)
    return [grouped[name] for name in sorted(grouped)]


def _parallel_groups(function, groups: list[list[dict]], workers: int, label: str) -> list[dict]:
    records: list[dict] = []
    completed = 0
    with ProcessPoolExecutor(max_workers=workers, max_tasks_per_child=1) as executor:
        futures = {executor.submit(function, group): group[0] for group in groups}
        for future in as_completed(futures):
            batch = future.result()
            records.extend(batch)
            completed += len(batch)
            print(f"{label} {completed}/80 PASS", flush=True)
    return records


def validate_initials(workers: int) -> list[dict]:
    items = sorted(
        quality.read_json(quality.FREEZE)["initial_solutions"],
        key=lambda row: row["initial_solution_id"],
    )
    if len(items) != 80:
        raise RuntimeError("the frozen initial set is not 80 rows")
    records = _parallel_groups(_validate_initial_group, _groups(items, "instance_id"), workers, "INITIAL")
    return sorted(records, key=lambda row: row["initial_solution_id"])


def _assignments(rows: list[dict]) -> tuple[Assignment, ...]:
    return tuple(
        Assignment(
            int(row["block_id"]),
            int(row["bay_id"]),
            int(row["x"]),
            int(row["y"]),
            int(row["orientation_index"]),
            int(row["entry"]),
            int(row["exit"]),
        )
        for row in rows
    )


def _proposal(row: dict) -> Assignment:
    return Assignment(
        int(row["block_id"]),
        int(row["bay_id"]),
        int(row["x_coordinate"]),
        int(row["y_coordinate"]),
        int(row["orientation_index"]),
        int(row["entry_date"]),
        int(row["exit_date"]),
    )


def _validate_witness_group(rows: list[dict]) -> list[dict]:
    records = []
    first = rows[0]
    instance_path = ROOT / "final_instances" / f"{first['instance_id']}.json"
    data = read_json(instance_path)
    problem = SearchProblem.from_mapping(first["instance_id"], digest(instance_path), data)
    factory = MaskFactory(data)
    raw_certifiers = {
        representation: RawPolygonWitnessCertifier(data, representation)
        for representation in ("full", "merge")
    }
    for row in rows:
        if row["instance_id"] != first["instance_id"]:
            raise RuntimeError("witness validation group mixes instances")
        search_manifest_path = ROOT / row["search_manifest_path"]
        if digest(search_manifest_path) != row["search_manifest_sha256"]:
            raise RuntimeError("witness search manifest hash mismatch")
        search_manifest = read_json(search_manifest_path)
        certificate_path = ROOT / search_manifest["witness"]["certificate_path"]
        if digest(certificate_path) != row["certifier_certificate_sha256"]:
            raise RuntimeError("witness certificate hash mismatch")
        certificate = read_json(certificate_path)
        instance_path = ROOT / "final_instances" / f"{row['instance_id']}.json"
        if digest(instance_path) != search_manifest["input_sha256"]:
            raise RuntimeError("witness instance hash mismatch")
        base = _assignments(certificate["common_base"])
        candidate = _proposal(certificate["proposal"])
        if search_manifest["input_sha256"] != problem.instance_sha256:
            raise RuntimeError("witness group instance hash mismatch")
        logical_state = to_logical_state(base)
        proposal = to_proposal(candidate)
        observed = {}
        for representation in ("full", "merge"):
            reference = ReferenceEvaluator(data, representation, mask_factory=factory)
            reference.validate_base(logical_state)
            reference_result = reference.evaluate(logical_state, proposal)
            accelerated = AcceleratedEvaluator(
                data, representation, logical_state, mask_factory=factory
            )
            accelerated_result = accelerated.evaluate(logical_state, proposal)
            for method, result in (
                ("reference", reference_result),
                ("m2", accelerated_result),
            ):
                observed[f"{representation}_{method}"] = {
                    "feasible": result.accepted,
                    "reason": result.reject_code or "",
                }
        if not observed["full_reference"]["feasible"] or not observed["full_m2"]["feasible"]:
            raise RuntimeError(f"stored Full witness no longer passes: {row['witness_id']}")
        if observed["merge_reference"]["feasible"] or observed["merge_m2"]["feasible"]:
            raise RuntimeError(f"stored Merge witness no longer rejects: {row['witness_id']}")
        expected_reason = row["merge_reference_reject_code"]
        if observed["merge_reference"]["reason"] != expected_reason or observed["merge_m2"]["reason"] != expected_reason:
            raise RuntimeError(f"stored Merge reason changed: {row['witness_id']}")

        raw = {
            representation: raw_certifiers[representation].certify(logical_state, proposal)
            for representation in ("full", "merge")
        }
        if not raw["full"]["accepted"] or raw["merge"]["accepted"]:
            raise RuntimeError(f"raw-polygon witness changed: {row['witness_id']}")
        for representation in ("full", "merge"):
            saved = certificate[representation]["raw_polygon"]
            current = raw[representation]
            if (
                current["accepted"] != saved["accepted"]
                or current["reject_code"] != saved["reject_code"]
                or current["post_state_sha256"] != saved["post_state_sha256"]
                or canonical_hash(current["orders"]) != canonical_hash(saved["orders"])
            ):
                raise RuntimeError(f"raw certificate detail changed: {row['witness_id']} {representation}")
        records.append(
            {
                "witness_id": row["witness_id"],
                "instance_id": row["instance_id"],
                "search_seed": int(row["search_seed"]),
                "certificate_sha256": row["certifier_certificate_sha256"],
                "adapter_results": observed,
                "raw_polygon_full": "PASS",
                "raw_polygon_merge": "PASS",
            }
        )
    return records


def validate_witnesses(workers: int) -> list[dict]:
    with (G4 / "witness_records.csv").open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if len(rows) != 80 or any(row["certificate_status"] != "pass" for row in rows):
        raise RuntimeError("G4 does not contain 80 passed witness rows")
    records = _parallel_groups(_validate_witness_group, _groups(rows, "instance_id"), workers, "WITNESS")
    return sorted(records, key=lambda row: row["witness_id"])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=min(4, os.cpu_count() or 1))
    args = parser.parse_args()
    if args.workers < 1:
        raise ValueError("--workers must be positive")
    if OUTPUT.exists():
        existing = read_json(OUTPUT)
        payload = dict(existing)
        expected = payload.pop("payload_sha256", None)
        if (
            existing.get("status") != "PASS"
            or expected is None
            or canonical_hash(payload) != expected
            or existing.get("quality_source_bundle_sha256") != canonical_hash(quality.source_manifest())
            or existing.get("official_checker_sha256") != digest(quality.CHECKER)
            or existing.get("script_sha256") != digest(Path(__file__))
        ):
            raise RuntimeError("existing reused-evidence report is stale or invalid; preserve it before rerunning")
        print(json.dumps({"status": "REUSED", "path": str(OUTPUT)}, indent=2))
        return 0
    if INITIAL_CHECKPOINT.exists():
        checkpoint = read_json(INITIAL_CHECKPOINT)
        if (
            checkpoint.get("status") != "PASS"
            or checkpoint.get("quality_source_bundle_sha256") != canonical_hash(quality.source_manifest())
            or checkpoint.get("official_checker_sha256") != digest(quality.CHECKER)
            or checkpoint.get("script_sha256") != digest(Path(__file__))
            or len(checkpoint.get("initial_records", [])) != 80
        ):
            raise RuntimeError("existing initial-validation checkpoint is stale or invalid")
        initial_records = checkpoint["initial_records"]
        print("INITIAL 80/80 REUSED", flush=True)
    else:
        initial_records = validate_initials(args.workers)
        checkpoint = {
            "schema": "core400-reused-initials-checkpoint-v1",
            "status": "PASS",
            "initial_records": initial_records,
            "quality_source_bundle_sha256": canonical_hash(quality.source_manifest()),
            "official_checker_sha256": digest(quality.CHECKER),
            "script_sha256": digest(Path(__file__)),
        }
        checkpoint["payload_sha256"] = canonical_hash(checkpoint)
        atomic_json(INITIAL_CHECKPOINT, checkpoint)
    witness_records = validate_witnesses(args.workers)
    payload = {
        "schema": "core400-reused-evidence-validation-v1",
        "status": "PASS",
        "regenerated_initials": False,
        "searched_new_witnesses": False,
        "validation_workers": args.workers,
        "initial_count": len(initial_records),
        "witness_count": len(witness_records),
        "initial_checkpoint_sha256": digest(INITIAL_CHECKPOINT),
        "initial_records": initial_records,
        "witness_records": witness_records,
        "quality_source_bundle_sha256": canonical_hash(quality.source_manifest()),
        "official_checker_sha256": digest(quality.CHECKER),
        "script_sha256": digest(Path(__file__)),
    }
    payload["payload_sha256"] = canonical_hash(payload)
    atomic_json(OUTPUT, payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

