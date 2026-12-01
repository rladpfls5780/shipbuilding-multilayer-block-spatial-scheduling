"""Independent, resumable validation of every adopted CORE240 main result."""

from __future__ import annotations

import csv
from dataclasses import asdict
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "implementation"))

import core400_experiment as quality  # noqa: E402
import campaign_config as campaign  # noqa: E402
from storm_core import MaskFactory  # noqa: E402
from storm_search.model import Assignment, SearchProblem  # noqa: E402
from storm_search.objective import official_objective  # noqa: E402
from storm_search_core400.adapter import build_core400_adapter  # noqa: E402


RUN_ROOT = quality.RUN_ROOT
FREEZE = RUN_ROOT / "freeze_manifest.json"
DETAIL_DIR = RUN_ROOT / "verification" / "main"
CSV_PATH = RUN_ROOT / "verification" / "main_independent.csv"
SUMMARY = RUN_ROOT / "verification" / "main_independent_summary.json"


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


def assignments_from_solution(solution: dict, block_count: int) -> tuple[Assignment, ...]:
    entries = {}
    exits = {}
    for date_text, operations in solution.get("operations", {}).items():
        date = int(date_text)
        for operation in operations:
            block_id = int(operation["block_id"])
            kind = operation["type"]
            if kind == "ENTRY":
                if block_id in entries:
                    raise RuntimeError("solution repeats an ENTRY")
                entries[block_id] = (
                    int(operation["bay_id"]),
                    int(operation["x"]),
                    int(operation["y"]),
                    int(operation["orient_idx"]),
                    date,
                )
            elif kind == "EXIT":
                if block_id in exits:
                    raise RuntimeError("solution repeats an EXIT")
                exits[block_id] = (int(operation["bay_id"]), date)
            else:
                raise RuntimeError(f"unknown solution operation: {kind}")
    expected = set(range(block_count))
    if set(entries) != expected or set(exits) != expected:
        raise RuntimeError("solution does not contain exactly one ENTRY and EXIT per block")
    assignments = []
    for block_id in range(block_count):
        bay, x, y, orientation, entry = entries[block_id]
        exit_bay, exit_date = exits[block_id]
        if bay != exit_bay:
            raise RuntimeError("ENTRY and EXIT bay IDs differ")
        assignments.append(Assignment(block_id, bay, x, y, orientation, entry, exit_date))
    return tuple(assignments)


def history_at(history: list[dict], point_s: float) -> dict:
    eligible = [row for row in history if float(row["elapsed_s"]) <= point_s]
    if not eligible:
        raise RuntimeError("best-so-far history lacks an initial point")
    return eligible[-1]


def validate_one(result_row: dict, freeze: dict, official) -> dict:
    attempt = Path(result_row["attempt"])
    if not attempt.resolve().is_relative_to(RUN_ROOT.resolve()):
        raise RuntimeError("adopted attempt is outside this campaign's run root")
    request_path = attempt / "request.json"
    run_path = attempt / "run.json"
    solution_path = attempt / "solution.json"
    validation_path = attempt / "validation.json"
    terminal_path = attempt / "terminal.json"
    request = read_json(request_path)
    if request.get("campaign_id") != campaign.CAMPAIGN_ID:
        raise RuntimeError("main request belongs to a different campaign")
    run = read_json(run_path)
    terminal = read_json(terminal_path)
    if result_row.get("status") != "PASS" or run.get("status") != "PASS" or terminal.get("status") != "PASS":
        raise RuntimeError("main result is not terminal PASS")
    if terminal.get("run_sha256") != digest(run_path):
        raise RuntimeError("terminal/run hash mismatch")
    if run.get("solution_sha256") != digest(solution_path):
        raise RuntimeError("run/solution hash mismatch")
    if run.get("validation_sha256") != digest(validation_path):
        raise RuntimeError("run/validation hash mismatch")
    if request["source_bundle_sha256"] != freeze["source_bundle_sha256"]:
        raise RuntimeError("main request source differs from freeze")
    if request["environment_sha256"] != freeze["environment_sha256"]:
        raise RuntimeError("main request environment differs from freeze")
    if quality.canonical_hash(quality.design_payload(request)) != request["design_sha256"]:
        raise RuntimeError("main request design hash mismatch")
    data = read_json(ROOT / request["instance_path"])
    solution = read_json(solution_path)
    assignments = assignments_from_solution(solution, int(request["block_count"]))
    report = official(data, solution)
    if report.get("feasible") is not True or report.get("violations"):
        raise RuntimeError("official checker rejected adopted main schedule")
    problem = SearchProblem.from_mapping(request["instance_id"], request["instance_sha256"], data)
    adapter = build_core400_adapter(
        problem_data=data,
        search_problem=problem,
        representation=request["representation"],
        checking_method="reference",
        initial=assignments,
        mask_factory=MaskFactory(data),
    )
    adapter.assert_complete_feasible(assignments, problem)
    objective = official_objective(problem, assignments)
    if not math.isclose(objective.total, float(report["objective"]), rel_tol=1e-12, abs_tol=1e-6):
        raise RuntimeError("independent objective differs from official checker")
    for name, value in asdict(objective).items():
        if not math.isclose(float(value), float(run["objective"][name]), rel_tol=1e-12, abs_tol=1e-6):
            raise RuntimeError(f"independent objective component differs: {name}")
    history = run.get("best_so_far_history", [])
    if not history or float(history[0]["elapsed_s"]) != 0.0:
        raise RuntimeError("main history has no initial point")
    for left, right in zip(history, history[1:]):
        if float(right["elapsed_s"]) < float(left["elapsed_s"]) or float(right["total"]) >= float(left["total"]):
            raise RuntimeError("main history is not ordered and strictly improving")
    if not math.isclose(float(history[-1]["total"]), objective.total, rel_tol=1e-12, abs_tol=1e-6):
        raise RuntimeError("main history final value differs from adopted result")
    if float(history[-1]["elapsed_s"]) > float(run["wall_time_s"]):
        raise RuntimeError("main history extends beyond the measured run")
    timing = run.get("search_timing")
    if run.get("timed_out") is not True or timing is None:
        raise RuntimeError("main run lacks a timed-out search timing audit")
    if int(timing.get("rollback_count", 0)) < 1:
        raise RuntimeError("main run recorded no timeout rollback")
    if int(timing["hard_deadline_ns"]) - int(timing["start_ns"]) != int(request["time_limit_s"]) * 1_000_000_000:
        raise RuntimeError("main run timing audit uses the wrong nominal deadline")
    if timing.get("rollback_finished_ns") is None or int(timing["rollback_finished_ns"]) > int(timing["hard_deadline_ns"]):
        raise RuntimeError("main run rollback crossed the hard deadline")
    if int(run["hard_deadline_overrun_ns"]) != 0:
        raise RuntimeError("main run exceeded the hard deadline")
    pools = [*run.get("numeric_thread_pools_at_start", []), *run.get("numeric_thread_pools_at_finish", [])]
    if not pools or any(int(item["num_threads"]) != 1 for item in pools):
        raise RuntimeError("main run numeric thread pool was not single-threaded")
    checkpoints = {}
    if request["budget_label"] == "4T":
        base_t = float(request["time_limit_s"]) / 4.0
        for label, multiple in (("0.5T", 0.5), ("T", 1.0), ("2T", 2.0), ("4T", 4.0)):
            checkpoints[label] = history_at(history, multiple * base_t)
    return {
        "status": "PASS",
        "run_id": request["run_id"],
        "instance_id": request["instance_id"],
        "initial_seed": int(request["initial_seed"]),
        "search_seed": int(request["search_seed"]),
        "cell": request["cell"],
        "budget_label": request["budget_label"],
        "representation": request["representation"],
        "checking_method": request["checking_method"],
        "time_limit_s": int(request["time_limit_s"]),
        "solution_sha256": digest(solution_path),
        "run_sha256": digest(run_path),
        "objective": asdict(objective),
        "history_points": len(history),
        "checkpoints": checkpoints,
        "completed_iterations": int(run["counters"]["completed_iterations"]),
        "feasibility_checks": int(run["counters"]["feasibility_checks"]),
        "candidate_pools": int(run["counters"]["candidate_pools"]),
        "wall_time_s": float(run["wall_time_s"]),
        "hard_deadline_overrun_ns": int(run["hard_deadline_overrun_ns"]),
        "search_rollback_count": int(timing["rollback_count"]),
        "search_rollback_elapsed_ns": int(timing["rollback_elapsed_ns"]),
        "process_threads_at_start": int(run["process_threads_at_start"]),
        "process_threads_at_finish": int(run["process_threads_at_finish"]),
    }


def main() -> int:
    freeze = read_json(FREEZE)
    state = read_json(RUN_ROOT / "main_controller_state.json")
    if freeze.get("campaign_id") != campaign.CAMPAIGN_ID:
        raise RuntimeError("freeze belongs to a different campaign")
    if state.get("state") != "MAIN_PASS" or len(state.get("results", [])) != campaign.CORE_ROWS:
        raise RuntimeError(f"{campaign.CAMPAIGN_LABEL} main is not complete PASS")
    official = quality._load_checker()
    DETAIL_DIR.mkdir(parents=True, exist_ok=True)
    records = []
    for index, result_row in enumerate(state["results"], 1):
        run_id = Path(result_row["attempt"]).parent.name
        detail_path = DETAIL_DIR / f"{run_id}.json"
        if detail_path.exists():
            detail = read_json(detail_path)
            payload = dict(detail)
            expected = payload.pop("payload_sha256", None)
            if (
                detail.get("status") != "PASS"
                or expected is None
                or canonical_hash(payload) != expected
                or detail.get("verifier_script_sha256") != digest(Path(__file__))
                or detail.get("run_sha256") != digest(Path(result_row["attempt"]) / "run.json")
            ):
                raise RuntimeError(f"existing verification is stale or invalid: {detail_path}")
        else:
            detail = validate_one(result_row, freeze, official)
            detail["verifier_script_sha256"] = digest(Path(__file__))
            detail["payload_sha256"] = canonical_hash(detail)
            atomic_json(detail_path, detail)
        records.append(detail)
        print(f"VERIFY {index}/{campaign.CORE_ROWS} {run_id} PASS", flush=True)
    flat = []
    for row in records:
        flat.append(
            {
                "run_id": row["run_id"],
                "instance_id": row["instance_id"],
                "initial_seed": row["initial_seed"],
                "search_seed": row["search_seed"],
                "cell": row["cell"],
                "budget_label": row["budget_label"],
                "time_limit_s": row["time_limit_s"],
                "total": row["objective"]["total"],
                "tardiness": row["objective"]["tardiness"],
                "imbalance": row["objective"]["imbalance"],
                "preference_loss": row["objective"]["preference_loss"],
                "completed_iterations": row["completed_iterations"],
                "feasibility_checks": row["feasibility_checks"],
                "candidate_pools": row["candidate_pools"],
                "wall_time_s": row["wall_time_s"],
                "history_points": row["history_points"],
                "status": row["status"],
            }
        )
    CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = CSV_PATH.with_suffix(".csv.tmp")
    with temporary.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(flat[0]))
        writer.writeheader()
        writer.writerows(flat)
    os.replace(temporary, CSV_PATH)
    summary = {
        "schema": "core400-main-independent-summary-v1",
        "status": "PASS",
        "campaign_id": campaign.CAMPAIGN_ID,
        "planned": campaign.CORE_ROWS,
        "verified": len(records),
        "detail_count": len(list(DETAIL_DIR.glob("*.json"))),
        "csv_path": CSV_PATH.relative_to(ROOT).as_posix(),
        "csv_sha256": digest(CSV_PATH),
        "main_state_sha256": digest(RUN_ROOT / "main_controller_state.json"),
        "freeze_manifest_sha256": digest(FREEZE),
        "verifier_script_sha256": digest(Path(__file__)),
    }
    summary["payload_sha256"] = canonical_hash(summary)
    atomic_json(SUMMARY, summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

