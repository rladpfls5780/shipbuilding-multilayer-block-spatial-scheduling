"""CORE240 revision pilot/main controller and isolated run worker."""

from __future__ import annotations

import argparse
import csv
import ctypes
from dataclasses import asdict, replace
from datetime import datetime, timezone
from hashlib import sha256
from functools import lru_cache
import importlib.util
import json
import math
import os
import platform
import struct
import statistics
from pathlib import Path
import subprocess
import sys
import time
from typing import Iterable

import campaign_config as campaign


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "implementation"))

from storm_core import ReferenceEvaluator
from storm_core.solution import to_solution
from storm_search.g7_adapter import to_logical_state, to_proposal
from storm_search.model import Assignment, SearchProblem
from storm_search.objective import official_objective
from storm_search.settings import load_settings
from storm_search_core400 import Core400WallClockBudget, execute_core400_wall_clock


RUN_ROOT = ROOT / "runs" / "TIME_QUALITY_20261116"
FREEZE = ROOT / "runs" / "gates" / "G7R1" / "g7_freeze_manifest.json"
SETTINGS = ROOT / "runs" / "gates" / "G7R1" / "g7r1_settings.json"
CHECKER = Path(os.environ.get("OGC_OFFICIAL_CHECKER", "official_checker.py"))
THREAD_ENV = {
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "PYTHONHASHSEED": "0",
    "PYTHONDONTWRITEBYTECODE": "1",
}
CELLS = {
    "A": ("full", "m2"),
    "B": ("merge", "m2"),
    "C": ("full", "reference"),
    "D": ("merge", "reference"),
}
BASE_LIMITS = {100: 120, 150: 240, 200: 360, 250: 480, 300: 600}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def canonical_hash(value: object) -> str:
    payload = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return sha256(payload).hexdigest()


@lru_cache(maxsize=1)
def source_manifest() -> dict[str, str]:
    paths = [Path(__file__).resolve(), ROOT / "campaign_config.py"]
    paths.extend(sorted((ROOT / "implementation").rglob("*.py")))
    return {
        path.relative_to(ROOT).as_posix(): digest(path)
        for path in paths
        if "__pycache__" not in path.parts
    }


@lru_cache(maxsize=1)
def environment_record() -> dict[str, object]:
    import numpy
    import psutil
    import shapely
    import threadpoolctl

    return {
        "python": sys.version,
        "executable": str(Path(sys.executable).resolve()),
        "platform": platform.platform(),
        "numpy": numpy.__version__,
        "shapely": shapely.__version__,
        "psutil": psutil.__version__,
        "threadpoolctl": threadpoolctl.__version__,
        "thread_environment": dict(sorted(THREAD_ENV.items())),
    }


SCHEDULING_KEYS = {
    "request_sha256",
    "wave_id",
    "barrier_dir",
    "cpu_id",
    "slot",
    "worker_count",
}


def design_payload(request: dict) -> dict:
    return {
        key: value
        for key, value in request.items()
        if key not in SCHEDULING_KEYS and key != "design_sha256"
    }


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temp, path)


def atomic_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(value, encoding="utf-8")
    os.replace(temp, path)


def _load_checker():
    spec = importlib.util.spec_from_file_location("core400_official_checker", CHECKER)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load official checker: {CHECKER}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.check_feasibility


def _initial_map() -> dict[tuple[str, int], dict]:
    manifest = read_json(FREEZE)
    result = {}
    for item in manifest["initial_solutions"]:
        result[(item["instance_id"], int(item["seed"]))] = item
    return result


def _instance_rows() -> list[tuple[str, str, int]]:
    manifest = read_json(FREEZE)
    seen = {}
    for item in manifest["initial_solutions"]:
        seen[item["instance_id"]] = item["input_path"]
    rows = []
    for instance_id, relative in seen.items():
        data = read_json(ROOT / relative)
        rows.append((instance_id, relative, len(data["blocks"])))
    return sorted(rows)


def _row(
    *,
    scope: str,
    instance_id: str,
    instance_path: str,
    block_count: int,
    initial_seed: int,
    search_seed: int,
    cell: str,
    budget_label: str,
    max_completed_iterations: int | None = None,
    run_suffix: str = "",
    calibration_role: str | None = None,
) -> dict:
    initial = _initial_map()[(instance_id, initial_seed)]
    representation, checking_method = CELLS[cell]
    if budget_label == "FIXED1":
        limit = 600
    else:
        multiplier = 1 if budget_label == "T" else 4
        limit = BASE_LIMITS[block_count] * multiplier
    run_id = (
        f"{scope}--{instance_id.replace('/', '--')}--i{initial_seed}--"
        f"s{search_seed}--{cell}--{budget_label}{run_suffix}"
    )
    value = {
        "schema": "core400-run-request-v1",
        "campaign_id": campaign.CAMPAIGN_ID,
        "scope": scope,
        "run_id": run_id,
        "instance_id": instance_id,
        "instance_path": instance_path,
        "instance_sha256": initial["input_sha256"],
        "block_count": block_count,
        "initial_seed": initial_seed,
        "initial_solution_id": initial["initial_solution_id"],
        "initial_path": initial["assignments_path"],
        "initial_sha256": initial["assignments_sha256"],
        "search_seed": search_seed,
        "cell": cell,
        "representation": representation,
        "checking_method": checking_method,
        "budget_label": budget_label,
        "time_limit_s": limit,
        "settings_path": SETTINGS.relative_to(ROOT).as_posix(),
        "settings_sha256": digest(SETTINGS),
        "protocol_label": "core400-layer-repair-v1",
        "official_checker_path": str(CHECKER),
        "official_checker_sha256": digest(CHECKER),
        "source_bundle_sha256": canonical_hash(source_manifest()),
        "environment_sha256": canonical_hash(environment_record()),
    }
    if max_completed_iterations is not None:
        if scope != "smoke" and not scope.startswith("calibration_W"):
            raise ValueError("an iteration cap is allowed only for smoke/calibration")
        value["max_completed_iterations"] = max_completed_iterations
    if calibration_role is not None:
        value["calibration_role"] = calibration_role
    value["design_sha256"] = canonical_hash(value)
    return value


def build_matrix(scope: str) -> list[dict]:
    if scope == "smoke":
        return [
            _row(
                scope="smoke",
                instance_id="train/prob_24",
                instance_path="final_instances/train/prob_24.json",
                block_count=100,
                initial_seed=1109,
                search_seed=54001,
                cell="A",
                budget_label="T",
                max_completed_iterations=1,
            )
        ]
    if scope == "pilot":
        rows = []
        for seed in (51001, 51002, 51003):
            for cell, label in (
                ("A", "T"),
                ("B", "T"),
                ("A", "4T"),
                ("B", "4T"),
                ("C", "4T"),
            ):
                rows.append(
                    _row(
                        scope="pilot",
                        instance_id="train/prob_24",
                        instance_path="final_instances/train/prob_24.json",
                        block_count=100,
                        initial_seed=1109,
                        search_seed=seed,
                        cell=cell,
                        budget_label=label,
                    )
                )
        return rows
    if scope in ("calibration_W1", "calibration_W2", "calibration_W4"):
        workers = int(scope[-1])
        instances = _instance_rows()
        largest_count = max(row[2] for row in instances)
        largest = min(
            (row for row in instances if row[2] == largest_count),
            key=lambda row: row[0],
        )
        selected = [
            ("train/prob_24", "final_instances/train/prob_24.json", 100),
            largest,
        ]
        rows = []
        for instance_id, instance_path, block_count in selected:
            for cell in ("A", "B", "C"):
                for seed in (55001, 55002, 55003):
                    rows.append(
                        _row(
                            scope=scope,
                            instance_id=instance_id,
                            instance_path=instance_path,
                            block_count=block_count,
                            initial_seed=1109,
                            search_seed=seed,
                            cell=cell,
                            budget_label="FIXED1",
                            max_completed_iterations=1,
                            calibration_role="focal",
                        )
                    )
                if workers > 1:
                    rows.append(
                        _row(
                            scope=scope,
                            instance_id=instance_id,
                            instance_path=instance_path,
                            block_count=block_count,
                            initial_seed=1109,
                            search_seed=55001,
                            cell=cell,
                            budget_label="FIXED1",
                            max_completed_iterations=1,
                            run_suffix="--companion",
                            calibration_role="load_companion",
                        )
                    )
        return rows
    if scope != "main":
        raise ValueError("scope must be smoke, pilot or main")
    rows = []
    initial_by_seed = dict(zip(campaign.MAIN_SEARCH_SEEDS, campaign.MAIN_INITIAL_SEEDS, strict=True))
    # Fixed homogeneous ordering: cell/budget, then nominal duration, instance, seed.
    for cell, label in campaign.CORE_CONDITIONS:
        group = []
        for instance_id, instance_path, block_count in _instance_rows():
            for search_seed, initial_seed in initial_by_seed.items():
                group.append(
                    _row(
                        scope="main",
                        instance_id=instance_id,
                        instance_path=instance_path,
                        block_count=block_count,
                        initial_seed=initial_seed,
                        search_seed=search_seed,
                        cell=cell,
                        budget_label=label,
                    )
                )
        rows.extend(
            sorted(
                group,
                key=lambda item: (
                    item["time_limit_s"],
                    item["instance_id"],
                    item["search_seed"],
                ),
            )
        )
    if len(rows) != campaign.CORE_ROWS:
        raise AssertionError(f"{campaign.CAMPAIGN_LABEL} matrix has {len(rows)} rows")
    return rows


def write_matrix(scope: str, rows: list[dict]) -> Path:
    path = RUN_ROOT / f"{scope}_matrix.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = list(rows[0])
    temp = path.with_suffix(".csv.tmp")
    with temp.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temp, path)
    return path


def _certify(data, representation, assignments):
    state = to_logical_state(assignments)
    largest = max(assignments, key=lambda item: item.block_id)
    reference = ReferenceEvaluator(data, representation)
    accepted = reference.evaluate(
        state.without(largest.block_id), to_proposal(largest)
    )
    if not accepted.accepted or accepted.post_state != state:
        raise RuntimeError(
            f"fresh Reference rejected incumbent: {accepted.reject_code}"
        )
    return to_solution(accepted)


def worker(request_path: Path, attempt_dir: Path) -> int:
    started_utc = utc_now()
    request = read_json(request_path)
    attempt_dir.mkdir(parents=True, exist_ok=True)
    atomic_json(attempt_dir / "request.json", request)
    terminal = {
        "status": "FAIL",
        "run_id": request.get("run_id"),
        "request_sha256": request.get("request_sha256"),
        "design_sha256": request.get("design_sha256"),
        "started_utc": started_utc,
    }
    try:
        expected_hash = request["request_sha256"]
        check = dict(request)
        del check["request_sha256"]
        if canonical_hash(check) != expected_hash:
            raise RuntimeError("request hash mismatch")
        if canonical_hash(design_payload(request)) != request["design_sha256"]:
            raise RuntimeError("scientific design hash mismatch")
        if canonical_hash(source_manifest()) != request["source_bundle_sha256"]:
            raise RuntimeError("source bundle hash mismatch")
        if canonical_hash(environment_record()) != request["environment_sha256"]:
            raise RuntimeError("environment identity mismatch")
        instance_path = ROOT / request["instance_path"]
        initial_path = ROOT / request["initial_path"]
        settings_path = ROOT / request["settings_path"]
        for path, expected in (
            (instance_path, request["instance_sha256"]),
            (initial_path, request["initial_sha256"]),
            (settings_path, request["settings_sha256"]),
            (CHECKER, request["official_checker_sha256"]),
        ):
            if digest(path) != expected:
                raise RuntimeError(f"input hash mismatch: {path}")
        data = read_json(instance_path)
        initial_payload = read_json(initial_path)
        initial = tuple(Assignment(*row) for row in initial_payload["assignments"])
        problem = SearchProblem.from_mapping(
            request["instance_id"], request["instance_sha256"], data
        )
        settings = replace(
            load_settings(settings_path), protocol_label=request["protocol_label"]
        )
        import psutil
        from threadpoolctl import threadpool_info

        cpu_id = int(request["cpu_id"])
        process = psutil.Process()
        process.cpu_affinity([cpu_id])
        if process.cpu_affinity() != [cpu_id]:
            raise RuntimeError(f"CPU affinity was not fixed to logical CPU {cpu_id}")
        thread_pools_at_start = threadpool_info()
        if not thread_pools_at_start or any(int(item["num_threads"]) != 1 for item in thread_pools_at_start):
            raise RuntimeError(f"numeric thread pool is not single-threaded: {thread_pools_at_start}")
        process_threads_at_start = process.num_threads()
        official_checker = _load_checker()
        barrier_dir = Path(request["barrier_dir"])
        ready_path = barrier_dir / f"ready-{int(request['slot']):02d}.json"
        atomic_json(
            ready_path,
            {
                "wave_id": request["wave_id"],
                "run_id": request["run_id"],
                "cpu_id": cpu_id,
                "ready_ns": time.perf_counter_ns(),
            },
        )
        signal_path = barrier_dir / "start.json"
        wait_deadline = time.monotonic() + 120.0
        signal = None
        while time.monotonic() < wait_deadline:
            if signal_path.is_file():
                candidate_signal = read_json(signal_path)
                if candidate_signal.get("wave_id") == request["wave_id"]:
                    signal = candidate_signal
                    break
            time.sleep(0.01)
        if signal is None:
            raise RuntimeError("start barrier timed out")
        signal_observed_ns = time.perf_counter_ns()
        available_ram_at_start = psutil.virtual_memory().available
        cpu_at_start = process.cpu_times()
        budget = Core400WallClockBudget.from_seconds(
            float(request["time_limit_s"])
        )
        executed = execute_core400_wall_clock(
            problem_data=data,
            search_problem=problem,
            initial=initial,
            settings=settings,
            representation=request["representation"],
            checking_method=request["checking_method"],
            run_seed=int(request["search_seed"]),
            budget=budget,
            max_completed_iterations=request.get("max_completed_iterations"),
        )
        cpu_at_finish = process.cpu_times()
        memory_at_finish = process.memory_info()
        thread_pools_at_finish = threadpool_info()
        if any(int(item["num_threads"]) != 1 for item in thread_pools_at_finish):
            raise RuntimeError(f"numeric thread pool changed from single-threaded: {thread_pools_at_finish}")
        process_threads_at_finish = process.num_threads()
        available_ram_at_finish = psutil.virtual_memory().available
        if executed.search_result is None:
            raise RuntimeError("setup exhausted the admission budget")
        result = executed.search_result
        if executed.hard_deadline_overrun_ns:
            raise RuntimeError(
                f"hard deadline overrun: {executed.hard_deadline_overrun_ns} ns"
            )
        if result.counters.completed_iterations < 1:
            raise RuntimeError("run completed no search iteration")
        solution = _certify(data, request["representation"], executed.incumbent)
        official = official_checker(data, solution)
        if official.get("feasible") is not True or official.get("violations"):
            raise RuntimeError(f"official checker rejected incumbent: {official}")
        objective = official_objective(problem, executed.incumbent)
        official_total = float(official["objective"])
        if not math.isclose(
            objective.total, official_total, rel_tol=1e-12, abs_tol=1e-6
        ):
            raise RuntimeError(
                f"objective mismatch: engine={objective.total}, official={official_total}"
            )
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
        if not history or history[0]["elapsed_s"] != 0.0:
            raise RuntimeError("best-so-far history has no initial point")
        if any(
            right["elapsed_s"] < left["elapsed_s"]
            or right["total"] >= left["total"]
            for left, right in zip(history, history[1:])
        ):
            raise RuntimeError("best-so-far history is not time-ordered and strictly improving")
        if not math.isclose(
            history[-1]["total"], objective.total, rel_tol=1e-12, abs_tol=1e-6
        ):
            raise RuntimeError("best-so-far history does not end at the incumbent")
        trace = {
            "pool_hashes": list(result.pool_hashes),
            "pool_hash_count": len(result.pool_hashes),
        }
        atomic_json(attempt_dir / "trace.json", trace)
        atomic_json(attempt_dir / "solution.json", solution)
        validation = {
            "status": "PASS",
            "fresh_reference": True,
            "official": official,
            "engine_objective": asdict(objective),
        }
        atomic_json(attempt_dir / "validation.json", validation)
        run_record = {
            "status": "PASS",
            "run_id": request["run_id"],
            "request_sha256": expected_hash,
            "design_sha256": request["design_sha256"],
            "source_bundle_sha256": request["source_bundle_sha256"],
            "environment_sha256": request["environment_sha256"],
            "wave_id": request["wave_id"],
            "slot": request["slot"],
            "worker_count": request["worker_count"],
            "cpu_id": cpu_id,
            "barrier_release_ns": signal["release_ns"],
            "signal_observed_ns": signal_observed_ns,
            "timed_start_ns": budget.start_ns,
            "start_skew_from_release_ns": budget.start_ns - int(signal["release_ns"]),
            "cpu_time_s": (
                cpu_at_finish.user
                + cpu_at_finish.system
                - cpu_at_start.user
                - cpu_at_start.system
            ),
            "peak_working_set_bytes": memory_at_finish.peak_wset,
            "process_threads_at_start": process_threads_at_start,
            "process_threads_at_finish": process_threads_at_finish,
            "numeric_thread_pools_at_start": thread_pools_at_start,
            "numeric_thread_pools_at_finish": thread_pools_at_finish,
            "available_ram_at_start_bytes": available_ram_at_start,
            "available_ram_at_finish_bytes": available_ram_at_finish,
            "phase": executed.phase,
            "wall_time_s": (executed.finished_ns - budget.start_ns) / 1e9,
            "construction_time_s": (
                executed.construction_finished_ns - budget.start_ns
            )
            / 1e9,
            "hard_deadline_overrun_ns": executed.hard_deadline_overrun_ns,
            "objective": asdict(objective),
            "best_so_far_history": history,
            "counters": asdict(result.counters),
            "timed_out": result.timed_out,
            "search_timing": asdict(result.timing) if result.timing is not None else None,
            "search_diagnostics": executed.search_diagnostics,
            "mechanism_snapshot": executed.mechanism_snapshot,
            "trace_sha256": digest(attempt_dir / "trace.json"),
            "solution_sha256": digest(attempt_dir / "solution.json"),
            "validation_sha256": digest(attempt_dir / "validation.json"),
            "finished_utc": utc_now(),
        }
        atomic_json(attempt_dir / "run.json", run_record)
        terminal.update(
            status="PASS",
            run_sha256=digest(attempt_dir / "run.json"),
            finished_utc=utc_now(),
        )
        atomic_json(attempt_dir / "terminal.json", terminal)
        return 0
    except Exception as exc:
        terminal.update(
            status="FAIL",
            error_type=type(exc).__name__,
            error=str(exc),
            finished_utc=utc_now(),
        )
        atomic_json(attempt_dir / "terminal.json", terminal)
        return 1


def performance_core_ids() -> list[int]:
    """Return one logical CPU from every highest-efficiency physical core."""

    kernel32 = ctypes.windll.kernel32
    needed = ctypes.c_ulong(0)
    kernel32.GetLogicalProcessorInformationEx(0, None, ctypes.byref(needed))
    buffer = (ctypes.c_ubyte * needed.value)()
    if not kernel32.GetLogicalProcessorInformationEx(
        0, ctypes.byref(buffer), ctypes.byref(needed)
    ):
        raise OSError("GetLogicalProcessorInformationEx failed")
    raw = bytes(buffer)
    position = 0
    cores: list[tuple[int, list[int]]] = []
    while position < len(raw):
        relationship, size = struct.unpack_from("<II", raw, position)
        if relationship == 0:
            efficiency = raw[position + 9]
            group_count = struct.unpack_from("<H", raw, position + 30)[0]
            if group_count != 1:
                raise RuntimeError("multi-group CPU topology is unsupported")
            mask = struct.unpack_from("<Q", raw, position + 32)[0]
            logical = [index for index in range(64) if (mask >> index) & 1]
            cores.append((efficiency, logical))
        position += size
    if not cores:
        raise RuntimeError("no physical CPU cores were discovered")
    best = max(value for value, _ in cores)
    return [logical[0] for value, logical in cores if value == best]


def _passed_attempt(run_dir: Path, design_hash: str) -> Path | None:
    if not run_dir.is_dir():
        return None
    for attempt in sorted(run_dir.glob("attempt-*"), reverse=True):
        terminal_path = attempt / "terminal.json"
        if terminal_path.is_file():
            terminal = read_json(terminal_path)
            if (
                terminal.get("status") == "PASS"
                and terminal.get("design_sha256") == design_hash
            ):
                return attempt
    return None


def _next_attempt(run_dir: Path) -> Path:
    existing = [int(path.name.split("-")[-1]) for path in run_dir.glob("attempt-*")]
    number = max(existing, default=0) + 1
    return run_dir / f"attempt-{number:03d}"


def _prepare_attempt(
    row: dict,
    *,
    wave_id: str,
    barrier_dir: Path,
    slot: int,
    worker_count: int,
    cpu_id: int,
) -> tuple[Path, Path, dict]:
    run_dir = RUN_ROOT / row["scope"] / row["run_id"]
    attempt = _next_attempt(run_dir)
    request = dict(row)
    request.update(
        wave_id=wave_id,
        barrier_dir=str(barrier_dir),
        slot=slot,
        worker_count=worker_count,
        cpu_id=cpu_id,
    )
    request["request_sha256"] = canonical_hash(request)
    request_path = attempt / "controller_request.json"
    atomic_json(request_path, request)
    return attempt, request_path, request


def _launch_worker(request_path: Path, attempt: Path):
    env = os.environ.copy()
    env.update(THREAD_ENV)
    env["PYTHONPATH"] = str(ROOT / "implementation")
    command = [
        sys.executable,
        "-B",
        str(Path(__file__).resolve()),
        "worker",
        "--request",
        str(request_path),
        "--attempt-dir",
        str(attempt),
    ]
    return subprocess.Popen(command, cwd=ROOT, env=env)


def _run_wave(
    rows: list[dict],
    *,
    scope: str,
    wave_number: int,
    requested_workers: int,
    cpu_ids: list[int],
) -> list[dict]:
    passed = [
        _passed_attempt(RUN_ROOT / row["scope"] / row["run_id"], row["design_sha256"])
        for row in rows
    ]
    if all(path is not None for path in passed):
        records = [read_json(path / "run.json") for path in passed]  # type: ignore[operator]
        wave_ids = {record.get("wave_id") for record in records}
        worker_counts = {record.get("worker_count") for record in records}
        if len(wave_ids) == 1 and worker_counts == {len(rows)}:
            return [
                {
                    "run_id": row["run_id"],
                    "status": "PASS",
                    "attempt": str(path),
                    "reused": True,
                }
                for row, path in zip(rows, passed, strict=True)
            ]

    worker_count = len(rows)
    if worker_count > requested_workers:
        raise AssertionError("wave exceeds requested worker count")
    token = f"{time.time_ns()}"
    wave_id = f"{scope}-wave-{wave_number:04d}-W{worker_count}-{token}"
    barrier_dir = RUN_ROOT / scope / "barriers" / wave_id
    barrier_dir.mkdir(parents=True, exist_ok=False)
    prepared = [
        _prepare_attempt(
            row,
            wave_id=wave_id,
            barrier_dir=barrier_dir,
            slot=slot,
            worker_count=worker_count,
            cpu_id=cpu_ids[slot],
        )
        for slot, row in enumerate(rows)
    ]
    processes = [
        _launch_worker(request_path, attempt)
        for attempt, request_path, _ in prepared
    ]
    ready_deadline = time.monotonic() + 120.0
    ready_paths = [barrier_dir / f"ready-{slot:02d}.json" for slot in range(worker_count)]
    while time.monotonic() < ready_deadline:
        if all(path.is_file() for path in ready_paths):
            break
        if any(process.poll() is not None for process in processes):
            break
        time.sleep(0.05)
    if not all(path.is_file() for path in ready_paths):
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            process.wait(timeout=30)
        raise RuntimeError(f"wave {wave_id} failed before the start barrier")
    release_ns = time.perf_counter_ns()
    atomic_json(
        barrier_dir / "start.json",
        {"wave_id": wave_id, "release_ns": release_ns, "released_utc": utc_now()},
    )
    exit_codes = [process.wait() for process in processes]
    results = []
    for row, (attempt, _, _), exit_code in zip(rows, prepared, exit_codes, strict=True):
        terminal_path = attempt / "terminal.json"
        if not terminal_path.is_file():
            results.append(
                {
                    "run_id": row["run_id"],
                    "status": "FAIL",
                    "attempt": str(attempt),
                    "reused": False,
                    "exit_code": exit_code,
                    "error": "worker produced no terminal record",
                }
            )
            continue
        terminal = read_json(terminal_path)
        results.append(
            {
                "run_id": row["run_id"],
                "status": terminal["status"],
                "attempt": str(attempt),
                "reused": False,
                "exit_code": exit_code,
                "error": terminal.get("error"),
            }
        )
    return results


def _status(
    scope: str,
    rows: list[dict],
    results: list[dict],
    state: str,
    workers: int,
) -> None:
    passed = sum(item.get("status") == "PASS" for item in results)
    failed = sum(item.get("status") == "FAIL" for item in results)
    nominal = sum(int(row["time_limit_s"]) for row in rows)
    text = f"""# {campaign.CAMPAIGN_LABEL} status

## Current phase

- State: `{state}`
- Scope: `{scope}`
- Settings: {'frozen' if state.startswith('MAIN') else 'provisional; not frozen'}
- Matrix rows: {len(rows)}
- Completed PASS: {passed}
- Failed: {failed}
- Nominal serial budget: {nominal / 3600:.2f} h
- Last update: {utc_now()}

## Resume command

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTHONPATH="$PWD\\implementation"
python -B core400_experiment.py controller --scope {scope} --workers {workers}
```

Successful attempts are immutable and reused by request hash. Failed or interrupted rows resume in a new attempt directory.

## Fixed rule

- Do not change instances, seeds, cells or time budgets in response to quality.
- Pilot and calibration must pass before settings and the {campaign.CAMPAIGN_LABEL} main matrix are frozen.
- Historical runs and manuscripts remain outside this run root.
"""
    atomic_text(RUN_ROOT / "STATUS.md", text)
    atomic_json(
        RUN_ROOT / f"{scope}_controller_state.json",
        {"scope": scope, "state": state, "rows": len(rows), "results": results, "updated_utc": utc_now()},
    )


def controller(
    scope: str,
    workers: int,
    dry_run: bool,
    max_total_s: float | None = None,
) -> int:
    if workers < 1:
        raise ValueError("workers must be positive")
    if scope == "pilot" and workers != 1:
        raise ValueError("the pre-calibration pilot is fixed to one worker")
    if scope.startswith("calibration_W") and workers != int(scope[-1]):
        raise ValueError("calibration scope and worker count disagree")
    rows = build_matrix(scope)
    matrix = write_matrix(scope, rows)
    if dry_run:
        print(json.dumps({"scope": scope, "rows": len(rows), "matrix": str(matrix), "nominal_s": sum(row["time_limit_s"] for row in rows)}, ensure_ascii=False))
        return 0
    cpu_ids = performance_core_ids()
    if workers > len(cpu_ids):
        raise ValueError(
            f"requested {workers} workers but only {len(cpu_ids)} performance cores exist"
        )
    results: list[dict] = []
    _status(scope, rows, results, f"{scope.upper()}_RUNNING", workers)
    # Never mix cell or time-budget groups in a wave.
    groups: dict[tuple[object, ...], list[dict]] = {}
    for row in rows:
        key = (row["cell"], row["budget_label"], row["time_limit_s"])
        if scope.startswith("calibration_W"):
            key = (*key, row["instance_id"])
        groups.setdefault(key, []).append(row)
    wave_number = 0
    controller_started = time.monotonic()
    for group in groups.values():
        for start in range(0, len(group), workers):
            if max_total_s is not None and time.monotonic() - controller_started >= max_total_s:
                _status(scope, rows, results, f"{scope.upper()}_INCOMPLETE", workers)
                return 1
            wave = group[start : start + workers]
            wave_results = _run_wave(
                wave,
                scope=scope,
                wave_number=wave_number,
                requested_workers=workers,
                cpu_ids=cpu_ids,
            )
            wave_number += 1
            results.extend(wave_results)
            _status(scope, rows, results, f"{scope.upper()}_RUNNING", workers)
            if any(item["status"] != "PASS" for item in wave_results):
                _status(scope, rows, results, f"{scope.upper()}_FAILED", workers)
                return 1
    _status(scope, rows, results, f"{scope.upper()}_PASS", workers)
    return 0


def _calibration_records(scope: str) -> list[tuple[dict, dict, Path]]:
    state_path = RUN_ROOT / f"{scope}_controller_state.json"
    if not state_path.is_file():
        raise RuntimeError(f"missing controller state: {scope}")
    state = read_json(state_path)
    if state.get("state") != f"{scope.upper()}_PASS":
        raise RuntimeError(f"calibration scope is not PASS: {scope}")
    records = []
    current_source = canonical_hash(source_manifest())
    current_environment = canonical_hash(environment_record())
    for result in state["results"]:
        if result.get("status") != "PASS":
            raise RuntimeError(f"calibration result is not PASS: {scope}")
        attempt = Path(result["attempt"])
        request = read_json(attempt / "request.json")
        run = read_json(attempt / "run.json")
        terminal = read_json(attempt / "terminal.json")
        if (
            request.get("source_bundle_sha256") != current_source
            or run.get("source_bundle_sha256") != current_source
            or request.get("environment_sha256") != current_environment
            or run.get("environment_sha256") != current_environment
        ):
            raise RuntimeError(f"calibration result uses a superseded source/environment: {scope}")
        if terminal.get("run_sha256") != digest(attempt / "run.json"):
            raise RuntimeError(f"calibration terminal/run hash mismatch: {scope}")
        if run.get("solution_sha256") != digest(attempt / "solution.json"):
            raise RuntimeError(f"calibration solution hash mismatch: {scope}")
        if run.get("validation_sha256") != digest(attempt / "validation.json"):
            raise RuntimeError(f"calibration validation hash mismatch: {scope}")
        records.append((request, run, attempt))
    return records


def analyze_calibration() -> int:
    all_records = {
        workers: _calibration_records(f"calibration_W{workers}")
        for workers in (1, 2, 4)
    }
    baseline = {}
    for request, run, _ in all_records[1]:
        if request.get("calibration_role") != "focal":
            continue
        key = (request["instance_id"], request["cell"], request["search_seed"])
        baseline[key] = (request, run)
    if len(baseline) != 18:
        raise RuntimeError(f"expected 18 W1 focal records, found {len(baseline)}")

    tolerance_skew_ns = 100_000_000
    ram_floor = 12 * 1024**3
    summaries = {}
    for workers, records in all_records.items():
        focal = []
        trace_equal = True
        solution_equal = True
        slowdowns = []
        by_instance_cell: dict[tuple[str, str], list[float]] = {}
        by_wave: dict[str, list[dict]] = {}
        min_ram = min(
            min(
                int(run["available_ram_at_start_bytes"]),
                int(run["available_ram_at_finish_bytes"]),
            )
            for _, run, _ in records
        )
        numeric_thread_pools_single = all(
            int(pool["num_threads"]) == 1
            for _, run, _ in records
            for pool in (
                *run.get("numeric_thread_pools_at_start", []),
                *run.get("numeric_thread_pools_at_finish", []),
            )
        ) and all(
            bool(run.get("numeric_thread_pools_at_start"))
            and bool(run.get("numeric_thread_pools_at_finish"))
            for _, run, _ in records
        )
        max_process_threads = max(
            max(int(run["process_threads_at_start"]), int(run["process_threads_at_finish"]))
            for _, run, _ in records
        )
        for request, run, _ in records:
            by_wave.setdefault(run["wave_id"], []).append(run)
            if request.get("calibration_role") != "focal":
                continue
            key = (request["instance_id"], request["cell"], request["search_seed"])
            base_request, base_run = baseline[key]
            trace_equal &= run["trace_sha256"] == base_run["trace_sha256"]
            solution_equal &= run["solution_sha256"] == base_run["solution_sha256"]
            slowdown = 100.0 * (
                float(run["wall_time_s"]) / float(base_run["wall_time_s"]) - 1.0
            )
            slowdowns.append(
                {
                    "instance_id": key[0],
                    "cell": key[1],
                    "search_seed": key[2],
                    "percent": slowdown,
                }
            )
            by_instance_cell.setdefault((key[0], key[1]), []).append(slowdown)
            focal.append((request, run))
        medians = {
            f"{instance}|{cell}": statistics.median(values)
            for (instance, cell), values in sorted(by_instance_cell.items())
        }
        spreads = {}
        for instance in sorted({key[0] for key in by_instance_cell}):
            values = [
                medians[f"{instance}|{cell}"] for cell in ("A", "B", "C")
            ]
            spreads[instance] = max(values) - min(values)
        wave_skews = {
            wave: max(int(item["timed_start_ns"]) for item in items)
            - min(int(item["timed_start_ns"]) for item in items)
            for wave, items in by_wave.items()
        }
        elapsed = sum(max(float(item["wall_time_s"]) for item in items) for items in by_wave.values())
        throughput = len(records) / elapsed
        technical_pass = (
            trace_equal
            and solution_equal
            and numeric_thread_pools_single
            and min_ram >= ram_floor
            and all(value <= tolerance_skew_ns for value in wave_skews.values())
            and (workers == 1 or all(value <= 10.0 for value in medians.values()))
            and (workers == 1 or all(value <= 5.0 for value in spreads.values()))
        )
        summaries[str(workers)] = {
            "workers": workers,
            "focal_records": len(focal),
            "total_records_including_companions": len(records),
            "trace_equal_to_W1": trace_equal,
            "solution_equal_to_W1": solution_equal,
            "paired_slowdowns": slowdowns,
            "median_slowdown_by_instance_cell": medians,
            "configuration_spread_pp_by_instance": spreads,
            "wave_start_skew_ns": wave_skews,
            "start_skew_tolerance_ns": tolerance_skew_ns,
            "minimum_available_ram_bytes": min_ram,
            "ram_floor_bytes": ram_floor,
            "numeric_thread_pools_single": numeric_thread_pools_single,
            "maximum_process_threads_observed": max_process_threads,
            "throughput_runs_per_second": throughput,
            "technical_pass_without_throughput": technical_pass,
        }

    baseline_throughput = summaries["1"]["throughput_runs_per_second"]
    for workers in (2, 4):
        item = summaries[str(workers)]
        item["throughput_increased_vs_W1"] = (
            item["throughput_runs_per_second"] > baseline_throughput
        )
        item["pass"] = (
            item["technical_pass_without_throughput"]
            and item["throughput_increased_vs_W1"]
        )
    summaries["1"]["throughput_increased_vs_W1"] = None
    summaries["1"]["pass"] = summaries["1"]["technical_pass_without_throughput"]
    # Concurrency is approved monotonically: W4 is considered only after W2.
    # This retains the original fallback W4 -> W2 -> W1 and prevents an
    # anomalous W4 pass from bypassing a failed W2 calibration.
    if summaries["2"]["pass"] and summaries["4"]["pass"]:
        approved = 4
    elif summaries["2"]["pass"]:
        approved = 2
    else:
        approved = 1
    payload = {
        "schema": "core400-calibration-summary-v1",
        "status": "PASS" if summaries["1"]["pass"] else "FAIL",
        "created_utc": utc_now(),
        "fixed_work": "one completed ALNS iteration",
        "instances": sorted({key[0] for key in baseline}),
        "seeds": [55001, 55002, 55003],
        "performance_core_ids": performance_core_ids(),
        "maximum_total_budget_s_per_worker_level": 7200,
        "summaries": summaries,
        "approved_workers": approved,
        "source_bundle_sha256": canonical_hash(source_manifest()),
        "environment_sha256": canonical_hash(environment_record()),
        "controller_state_sha256": {
            f"W{workers}": digest(RUN_ROOT / f"calibration_W{workers}_controller_state.json")
            for workers in (1, 2, 4)
        },
    }
    payload["payload_sha256"] = canonical_hash(payload)
    atomic_json(RUN_ROOT / "calibration_summary.json", payload)
    atomic_json(
        RUN_ROOT / "parallel_approval.json",
        {
            "status": payload["status"],
            "approved_workers": approved,
            "calibration_summary_sha256": digest(
                RUN_ROOT / "calibration_summary.json"
            ),
            "created_utc": utc_now(),
        },
    )
    print(
        json.dumps(
            {"status": payload["status"], "approved_workers": approved},
            ensure_ascii=False,
        )
    )
    return 0 if payload["status"] == "PASS" else 1


def parse_args(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    worker_parser = sub.add_parser("worker")
    worker_parser.add_argument("--request", type=Path, required=True)
    worker_parser.add_argument("--attempt-dir", type=Path, required=True)
    controller_parser = sub.add_parser("controller")
    controller_parser.add_argument(
        "--scope",
        choices=(
            "smoke",
            "pilot",
            "calibration_W1",
            "calibration_W2",
            "calibration_W4",
            "main",
        ),
        required=True,
    )
    controller_parser.add_argument("--workers", type=int, default=1)
    controller_parser.add_argument("--dry-run", action="store_true")
    controller_parser.add_argument("--max-total-s", type=float)
    sub.add_parser("analyze-calibration")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.command == "worker":
        return worker(args.request, args.attempt_dir)
    if args.command == "analyze-calibration":
        return analyze_calibration()
    return controller(args.scope, args.workers, args.dry_run, args.max_total_s)


if __name__ == "__main__":
    raise SystemExit(main())
