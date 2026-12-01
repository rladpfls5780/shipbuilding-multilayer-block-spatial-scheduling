#!/usr/bin/env python3
"""Re-run the frozen 240-row CORE240 campaign with one fresh process per run."""

from __future__ import annotations

import argparse
import csv
from dataclasses import asdict, replace
from datetime import datetime, timezone
from hashlib import sha256
import importlib.util
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
CODE = ROOT / "code"
SETTINGS = ROOT / "settings" / "g7r1_effective_settings.json"
INSTANCE_TABLE = ROOT / "tables" / "table3_selected_instances.csv"
SEED_TABLE = ROOT / "seeds" / "search_seeds.csv"
INITIAL_ROOT = ROOT / "initial_schedules"
THREAD_ENV = {
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "PYTHONHASHSEED": "0",
    "PYTHONDONTWRITEBYTECODE": "1",
}
CONDITIONS = (
    ("A", "T", "full", "m2"),
    ("B", "T", "merge", "m2"),
    ("A", "4T", "full", "m2"),
    ("B", "4T", "merge", "m2"),
    ("C", "4T", "full", "reference"),
)

for name, value in THREAD_ENV.items():
    os.environ[name] = value
sys.dont_write_bytecode = True
sys.path.insert(0, str(CODE))

from official_checker_order_adapter import wrap_official_checker  # noqa: E402

from storm_core import ReferenceEvaluator  # noqa: E402
from storm_core.solution import to_solution  # noqa: E402
from storm_search.g7_adapter import to_logical_state, to_proposal  # noqa: E402
from storm_search.model import Assignment, SearchProblem  # noqa: E402
from storm_search.objective import official_objective  # noqa: E402
from storm_search.settings import load_settings  # noqa: E402
from storm_search_core400 import (  # noqa: E402
    Core400WallClockBudget,
    execute_core400_wall_clock,
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def digest(path: Path) -> str:
    result = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def load_official_checker(path: Path):
    if not path.is_file():
        raise FileNotFoundError(f"official checker not found: {path}")
    spec = importlib.util.spec_from_file_location("ogc2026_official_checker", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load official checker: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    checker = getattr(module, "check_feasibility", None)
    if not callable(checker):
        raise AttributeError("official checker does not define check_feasibility")
    return wrap_official_checker(checker)


def initial_directory(instance_id: str, initial_seed: int) -> Path:
    return INITIAL_ROOT / f"{instance_id.replace('/', '--')}-s{initial_seed}-initial"


def resolve_instance(root: Path, instance_id: str) -> Path:
    dataset, name = instance_id.split("/", 1)
    candidates = (
        root / dataset / f"{name}.json",
        root / "final_instances" / dataset / f"{name}.json",
        root / "instances" / dataset / f"{name}.json",
        root / f"{name}.json",
    )
    found = [path for path in candidates if path.is_file()]
    if not found:
        expected = ", ".join(str(path) for path in candidates[:3])
        raise FileNotFoundError(f"cannot find {instance_id}; tried {expected}")
    hashes = {digest(path) for path in found}
    if len(hashes) != 1:
        raise RuntimeError(f"multiple copies of {instance_id} have different hashes")
    return found[0].resolve()


def load_public_matrix(instances_root: Path) -> list[dict[str, object]]:
    with INSTANCE_TABLE.open(newline="", encoding="utf-8-sig") as stream:
        instance_rows = list(csv.DictReader(stream))
    with SEED_TABLE.open(newline="", encoding="utf-8-sig") as stream:
        seed_rows = list(csv.DictReader(stream))
    seed_map: dict[str, list[tuple[int, int]]] = {}
    for row in seed_rows:
        seed_map.setdefault(row["instance_id"], []).append(
            (int(row["initial_seed"]), int(row["search_seed"]))
        )
    if set(seed_map) != {row["instance_id"] for row in instance_rows}:
        raise RuntimeError("selected-instance and seed tables contain different instance IDs")
    if any(len(pairs) != 3 for pairs in seed_map.values()):
        raise RuntimeError("every instance must have exactly three paired seeds")

    prepared = []
    for row in instance_rows:
        instance_id = row["instance_id"]
        instance_path = resolve_instance(instances_root, instance_id)
        initial_probe = initial_directory(instance_id, seed_map[instance_id][0][0])
        record = read_json(initial_probe / "record.json")
        expected_instance_hash = record["entry"]["input_sha256"]
        observed_instance_hash = digest(instance_path)
        if observed_instance_hash != expected_instance_hash:
            raise RuntimeError(
                f"organizer instance hash mismatch for {instance_id}: "
                f"expected {expected_instance_hash}, observed {observed_instance_hash}"
            )
        prepared.append(
            {
                "instance_id": instance_id,
                "instance_path": instance_path,
                "instance_sha256": observed_instance_hash,
                "block_count": int(row["blocks"]),
                "T": int(row["T_s"]),
                "4T": int(row["4T_s"]),
            }
        )

    matrix: list[dict[str, object]] = []
    global_order = 0
    for cell, budget_label, representation, checking_method in CONDITIONS:
        group = []
        for instance in prepared:
            instance_id = str(instance["instance_id"])
            for initial_seed, search_seed in sorted(seed_map[instance_id], key=lambda item: item[1]):
                initial_dir = initial_directory(instance_id, initial_seed)
                assignment_path = initial_dir / "assignments.json"
                record = read_json(initial_dir / "record.json")
                expected_assignment_hash = record["entry"]["assignments_sha256"]
                if digest(assignment_path) != expected_assignment_hash:
                    raise RuntimeError(f"initial-schedule hash mismatch: {assignment_path}")
                time_limit_s = int(instance[budget_label])
                run_id = (
                    f"main--{instance_id.replace('/', '--')}--i{initial_seed}--"
                    f"s{search_seed}--{cell}--{budget_label}"
                )
                group.append(
                    {
                        "run_id": run_id,
                        "instance_id": instance_id,
                        "instance_path": str(instance["instance_path"]),
                        "instance_sha256": instance["instance_sha256"],
                        "block_count": instance["block_count"],
                        "initial_seed": initial_seed,
                        "initial_path": str(assignment_path.resolve()),
                        "initial_sha256": expected_assignment_hash,
                        "search_seed": search_seed,
                        "cell": cell,
                        "representation": representation,
                        "checking_method": checking_method,
                        "budget_label": budget_label,
                        "time_limit_s": time_limit_s,
                    }
                )
        for row in sorted(
            group,
            key=lambda item: (item["time_limit_s"], item["instance_id"], item["search_seed"]),
        ):
            global_order += 1
            row["global_order"] = global_order
            matrix.append(row)
    if len(matrix) != 240:
        raise RuntimeError(f"the frozen CORE240 matrix must contain 240 rows, got {len(matrix)}")
    return matrix


def certify_solution(data: dict, representation: str, assignments: tuple[Assignment, ...]) -> dict:
    state = to_logical_state(assignments)
    last = max(assignments, key=lambda item: item.block_id)
    result = ReferenceEvaluator(data, representation).evaluate(
        state.without(last.block_id), to_proposal(last)
    )
    if not result.accepted or result.post_state != state:
        raise RuntimeError(f"fresh full-state reconstruction rejected the result: {result.reject_code}")
    return to_solution(result)


def run_one(request_path: Path, attempt_dir: Path) -> int:
    request = read_json(request_path)
    terminal = {
        "status": "FAIL",
        "run_id": request.get("run_id"),
        "started_utc": utc_now(),
    }
    try:
        instance_path = Path(request["instance_path"])
        initial_path = Path(request["initial_path"])
        if digest(instance_path) != request["instance_sha256"]:
            raise RuntimeError("instance hash changed after matrix validation")
        if digest(initial_path) != request["initial_sha256"]:
            raise RuntimeError("initial-schedule hash changed after matrix validation")
        checker_path = Path(request["official_checker_path"])
        if digest(checker_path) != request["official_checker_sha256"]:
            raise RuntimeError("official-checker hash changed after matrix validation")
        official_checker = load_official_checker(checker_path)
        data = read_json(instance_path)
        initial = tuple(
            Assignment(*row) for row in read_json(initial_path)["assignments"]
        )
        problem = SearchProblem.from_mapping(
            request["instance_id"], request["instance_sha256"], data
        )
        settings = replace(
            load_settings(SETTINGS), protocol_label="core400-layer-repair-v1"
        )
        budget = Core400WallClockBudget.from_seconds(float(request["time_limit_s"]))
        executed = execute_core400_wall_clock(
            problem_data=data,
            search_problem=problem,
            initial=initial,
            settings=settings,
            representation=request["representation"],
            checking_method=request["checking_method"],
            run_seed=int(request["search_seed"]),
            budget=budget,
        )
        if executed.search_result is None:
            raise RuntimeError("setup exhausted the admission budget")
        if executed.hard_deadline_overrun_ns:
            raise RuntimeError(
                f"hard deadline overrun: {executed.hard_deadline_overrun_ns} ns"
            )
        result = executed.search_result
        if result.counters.completed_iterations < 1:
            raise RuntimeError("run completed no ALNS iteration")
        incumbent = tuple(executed.incumbent)
        solution = certify_solution(data, request["representation"], incumbent)
        objective = official_objective(problem, incumbent)
        official_report = official_checker(data, solution)
        if official_report.get("feasible") is not True or official_report.get("violations"):
            raise RuntimeError(f"organizer checker rejected the result: {official_report}")
        if not math.isclose(
            objective.total,
            float(official_report["objective"]),
            rel_tol=1e-12,
            abs_tol=1e-6,
        ):
            raise RuntimeError("internal objective differs from the organizer checker")
        history = [
            {
                "elapsed_s": row[0] / 1e9,
                "total": row[1],
                "tardiness": row[2],
                "imbalance": row[3],
                "preference_loss": row[4],
            }
            for row in result.improvement_history
        ]
        if not history or not math.isclose(history[-1]["total"], objective.total, abs_tol=1e-6):
            raise RuntimeError("best-so-far history does not end at the verified incumbent")

        attempt_dir.mkdir(parents=True, exist_ok=True)
        write_json(attempt_dir / "request.json", request)
        write_json(attempt_dir / "solution.json", solution)
        validation = {
            "status": "PASS",
            "organizer_checker_feasible": True,
            "fresh_full_state_reconstruction": True,
            "representation": request["representation"],
            "objective": asdict(objective),
            "official_objective": float(official_report["objective"]),
        }
        write_json(attempt_dir / "validation.json", validation)
        run = {
            "status": "PASS",
            "run_id": request["run_id"],
            "phase": executed.phase,
            "wall_time_s": (executed.finished_ns - budget.start_ns) / 1e9,
            "construction_time_s": (executed.construction_finished_ns - budget.start_ns) / 1e9,
            "hard_deadline_overrun_ns": executed.hard_deadline_overrun_ns,
            "objective": asdict(objective),
            "best_so_far_history": history,
            "counters": asdict(result.counters),
            "timed_out": result.timed_out,
            "search_timing": asdict(result.timing) if result.timing is not None else None,
            "search_diagnostics": executed.search_diagnostics,
            "mechanism_snapshot": executed.mechanism_snapshot,
            "solution_sha256": digest(attempt_dir / "solution.json"),
            "validation_sha256": digest(attempt_dir / "validation.json"),
            "finished_utc": utc_now(),
        }
        write_json(attempt_dir / "run.json", run)
        terminal.update(
            status="PASS",
            run_sha256=digest(attempt_dir / "run.json"),
            finished_utc=utc_now(),
        )
        write_json(attempt_dir / "terminal.json", terminal)
        return 0
    except Exception as exc:
        attempt_dir.mkdir(parents=True, exist_ok=True)
        terminal.update(
            status="FAIL",
            error_type=type(exc).__name__,
            error=str(exc),
            finished_utc=utc_now(),
        )
        write_json(attempt_dir / "terminal.json", terminal)
        return 1


def matrix_csv(path: Path, rows: list[dict[str, object]]) -> None:
    fieldnames = list(rows[0])
    temporary = path.with_suffix(".csv.tmp")
    with temporary.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temporary, path)


def default_output() -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return ROOT.parent / f"{ROOT.name}-core240-{stamp}"


def terminal_pass(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        return read_json(path).get("status") == "PASS"
    except (OSError, ValueError, TypeError):
        return False


def controller(args) -> int:
    matrix = load_public_matrix(args.instances.resolve())
    checker_path = args.official_checker.resolve()
    checker_sha256 = digest(checker_path)
    for row in matrix:
        row["official_checker_path"] = str(checker_path)
        row["official_checker_sha256"] = checker_sha256
    selected = matrix[: args.max_runs] if args.max_runs is not None else matrix
    if args.dry_run:
        print(
            json.dumps(
                {
                    "status": "PASS",
                    "mode": "dry-run",
                    "validated_instances": 16,
                    "validated_initial_schedules": 48,
                    "frozen_rows": len(matrix),
                    "selected_rows": len(selected),
                    "nominal_seconds": sum(int(row["time_limit_s"]) for row in selected),
                },
                indent=2,
            )
        )
        return 0

    output = (args.output or default_output()).resolve()
    archived = (ROOT / "raw_runs").resolve()
    if output == archived or output.is_relative_to(archived):
        raise RuntimeError("output cannot be inside the archived raw_runs directory")
    if output.exists() and not args.resume:
        raise FileExistsError(f"output already exists; use --resume to continue: {output}")
    output.mkdir(parents=True, exist_ok=True)
    matrix_csv(output / "run_matrix.csv", matrix)
    requests = output / "requests"
    requests.mkdir(exist_ok=True)

    completed = 0
    started = time.perf_counter()
    for position, row in enumerate(selected, 1):
        run_dir = output / "runs" / str(row["run_id"]) / "attempt-001"
        if args.resume and terminal_pass(run_dir / "terminal.json"):
            completed += 1
            print(f"[{position}/{len(selected)}] SKIP {row['run_id']} (PASS)", flush=True)
            continue
        request_path = requests / f"{row['run_id']}.json"
        write_json(request_path, row)
        env = os.environ.copy()
        env.update(THREAD_ENV)
        command = [
            sys.executable,
            str(Path(__file__).resolve()),
            "--_worker-request",
            str(request_path),
            "--_worker-output",
            str(run_dir),
        ]
        print(f"[{position}/{len(selected)}] RUN  {row['run_id']}", flush=True)
        finished = subprocess.run(command, env=env, check=False)
        if finished.returncode != 0:
            print(f"FAIL: {row['run_id']} (see {run_dir / 'terminal.json'})", file=sys.stderr)
            return finished.returncode
        completed += 1
    summary = {
        "status": "PASS",
        "completed_rows": completed,
        "selected_rows": len(selected),
        "frozen_rows": len(matrix),
        "elapsed_s": time.perf_counter() - started,
        "finished_utc": utc_now(),
    }
    write_json(output / "summary.json", summary)
    print(json.dumps(summary, indent=2))
    return 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instances", type=Path, help="Directory containing separately obtained OGC instances")
    parser.add_argument("--official-checker", type=Path, help="Separately obtained OGC checker Python file")
    parser.add_argument("--output", type=Path, help="New output directory (default: timestamped directory in the current working directory)")
    parser.add_argument("--resume", action="store_true", help="Resume an existing output directory and skip terminal PASS rows")
    parser.add_argument("--dry-run", action="store_true", help="Validate all input and initial-schedule hashes without running ALNS")
    parser.add_argument("--max-runs", type=int, help="Run only the first N rows for a local smoke test")
    parser.add_argument("--_worker-request", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--_worker-output", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args._worker_request is not None:
        if args._worker_output is None:
            parser.error("--_worker-output is required with --_worker-request")
        return args
    if args.instances is None:
        parser.error("--instances is required")
    if args.official_checker is None:
        parser.error("--official-checker is required")
    if args.max_runs is not None and not 1 <= args.max_runs <= 240:
        parser.error("--max-runs must be between 1 and 240")
    if args.resume and args.output is None:
        parser.error("--resume requires --output")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    if args._worker_request is not None:
        return run_one(args._worker_request, args._worker_output)
    return controller(args)


if __name__ == "__main__":
    raise SystemExit(main())
