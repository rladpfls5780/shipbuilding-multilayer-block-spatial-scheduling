"""Reference-generated fixed-trace cost experiment for CORE400.

Trace generation uses the layer-aware search with Reference only.  Timing
workers replay one frozen trace with one checker in a fresh process, after an
untimed warm-up whose objects are discarded.  Trace I/O and validation are
outside the timer; mask-catalog construction, checker construction, updates,
queries and rollback are inside it.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import csv
import gc
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parent
for name, value in {
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "PYTHONHASHSEED": "0",
    "PYTHONDONTWRITEBYTECODE": "1",
}.items():
    os.environ[name] = value
sys.path.insert(0, str(ROOT / "implementation"))

import core400_experiment as quality  # noqa: E402
from storm_core import MaskFactory  # noqa: E402
from storm_search.model import Assignment, SearchProblem  # noqa: E402
from storm_search.settings import load_settings  # noqa: E402
from storm_search_core400.adapter import build_core400_adapter  # noqa: E402
from storm_search_core400.audit import RecordingAdapter  # noqa: E402
from storm_search_core400.engine import Core400ALNSEngine  # noqa: E402


RUN_ROOT = quality.RUN_ROOT / "speed"
TRACE_DIR = RUN_ROOT / "traces"
TRACE_WORK_DIR = RUN_ROOT / "trace_work"
TRACE_MANIFEST = RUN_ROOT / "trace_manifest.json"
RESULT_DIR = RUN_ROOT / "paired_runs"
SUMMARY = RUN_ROOT / "speed_summary.json"
RAW_CSV = RUN_ROOT / "speed_raw.csv"
INSTANCE_CSV = RUN_ROOT / "speed_by_instance.csv"
TARGET_CALLS = 2_000
MAX_ITERATIONS = 200
REPEATS = 5
INITIAL_SEED = 1109
SEARCH_SEED = 53001
TRACE_PROTOCOL = "core400-speed-trace-v1"


class TraceTargetReached(RuntimeError):
    """Raised at an iteration boundary after the target call count."""


def canonical_hash(value: object) -> str:
    payload = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return sha256(payload).hexdigest()


def digest(path: Path) -> str:
    result = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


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


def state_digest(state) -> str:
    return canonical_hash([list(item.canonical_tuple()) for item in state])


class StoppingRecordingAdapter(RecordingAdapter):
    def __init__(self, delegate, target_calls: int) -> None:
        super().__init__(delegate)
        self.target_calls = target_calls
        self.predicate_calls = 0
        self.iteration_starts = 0

    def checkpoint(self):
        if self.iteration_starts and self.predicate_calls >= self.target_calls:
            raise TraceTargetReached
        self.iteration_starts += 1
        return super().checkpoint()

    def evaluate(self, candidate):
        result = super().evaluate(candidate)
        self.predicate_calls += 1
        return result

    def commit(self, candidate):
        result = super().commit(candidate)
        self.predicate_calls += 1
        return result


def materialize_catalog(factory: MaskFactory) -> None:
    for block_id, block in enumerate(factory.problem["blocks"]):
        for orientation_index, _ in enumerate(block["shape"]):
            factory.local(block_id, orientation_index)


def load_case(instance_id: str):
    initial_item = quality._initial_map()[(instance_id, INITIAL_SEED)]
    instance_path = ROOT / initial_item["input_path"]
    initial_path = ROOT / initial_item["assignments_path"]
    if digest(instance_path) != initial_item["input_sha256"]:
        raise RuntimeError(f"instance hash mismatch: {instance_id}")
    if digest(initial_path) != initial_item["assignments_sha256"]:
        raise RuntimeError(f"initial hash mismatch: {instance_id}")
    data = read_json(instance_path)
    initial_payload = read_json(initial_path)
    initial = tuple(Assignment(*row) for row in initial_payload["assignments"])
    problem = SearchProblem.from_mapping(instance_id, initial_item["input_sha256"], data)
    settings = load_settings(quality.SETTINGS)
    settings = __import__("dataclasses").replace(
        settings, protocol_label="core400-layer-repair-v1"
    )
    return data, initial, problem, settings, initial_item


def generate_one_trace(instance_id: str, representation: str) -> dict:
    data, initial, problem, settings, initial_item = load_case(instance_id)
    factory = MaskFactory(data)
    delegate = build_core400_adapter(
        problem_data=data,
        search_problem=problem,
        representation=representation,
        checking_method="reference",
        initial=initial,
        mask_factory=factory,
    )
    recorder = StoppingRecordingAdapter(delegate, TARGET_CALLS)
    engine = Core400ALNSEngine(
        problem=problem,
        adapter=recorder,
        settings=settings,
        run_seed=SEARCH_SEED,
        clock=lambda: 0,
        masks=factory,
        representation=representation,
    )
    stopped_at_target = False
    completed_iterations = 0
    try:
        result = engine.run(
            initial,
            time_limit_ns=10**18,
            max_completed_iterations=MAX_ITERATIONS,
        )
        completed_iterations = result.counters.completed_iterations
    except TraceTargetReached:
        stopped_at_target = True
        completed_iterations = recorder.iteration_starts
    events = [event.canonical_record() for event in recorder.events]
    predicate_calls = sum(row[0] in ("evaluate", "commit") for row in events)
    if predicate_calls != recorder.predicate_calls:
        raise RuntimeError("trace predicate-call count disagrees")
    if stopped_at_target and predicate_calls < TARGET_CALLS:
        raise RuntimeError("trace stopped before target")
    if completed_iterations <= 0 or completed_iterations > MAX_ITERATIONS:
        raise RuntimeError("trace iteration count is outside the protocol")
    trace_id = f"speed--{instance_id.replace('/', '--')}--{representation}"
    payload = {
        "schema": TRACE_PROTOCOL,
        "trace_protocol": TRACE_PROTOCOL,
        "trace_id": trace_id,
        "instance_id": instance_id,
        "representation": representation,
        "initial_seed": INITIAL_SEED,
        "search_seed": SEARCH_SEED,
        "target_predicate_calls": TARGET_CALLS,
        "maximum_iterations": MAX_ITERATIONS,
        "stopped_at_target": stopped_at_target,
        "completed_iterations": completed_iterations,
        "predicate_calls": predicate_calls,
        "event_count": len(events),
        "initial_state_sha256": state_digest(initial),
        "final_state_sha256": state_digest(recorder.state),
        "instance_sha256": initial_item["input_sha256"],
        "initial_sha256": initial_item["assignments_sha256"],
        "settings_sha256": digest(quality.SETTINGS),
        "quality_source_bundle_sha256": canonical_hash(quality.source_manifest()),
        "events": events,
    }
    payload["payload_sha256"] = canonical_hash(payload)
    return payload


def generate_traces(workers: int) -> int:
    if workers < 1:
        raise ValueError("trace-generation workers must be positive")
    if TRACE_MANIFEST.exists():
        manifest = read_json(TRACE_MANIFEST)
        payload = dict(manifest)
        expected = payload.pop("payload_sha256", None)
        if (
            manifest.get("status") != "FROZEN_BEFORE_TIMING"
            or expected is None
            or canonical_hash(payload) != expected
            or manifest.get("quality_source_bundle_sha256") != canonical_hash(quality.source_manifest())
            or manifest.get("speed_script_sha256") != digest(Path(__file__))
            or len(manifest.get("traces", [])) != 32
        ):
            raise RuntimeError("existing speed trace manifest is stale or invalid")
        for item in manifest["traces"]:
            path = ROOT / item["path"]
            if digest(path) != item["sha256"]:
                raise RuntimeError(f"frozen trace changed: {item['trace_id']}")
        print(json.dumps({"status": "REUSED", "traces": len(manifest["traces"])}, indent=2))
        return 0
    if TRACE_DIR.exists() and TRACE_WORK_DIR.exists():
        raise RuntimeError("both published and working trace directories exist")
    RUN_ROOT.mkdir(parents=True, exist_ok=True)
    work = TRACE_DIR if TRACE_DIR.exists() else TRACE_WORK_DIR
    work.mkdir(parents=True, exist_ok=True)
    entries = []
    jobs = [
        (instance_id, representation)
        for instance_id, _, _ in quality._instance_rows()
        for representation in ("full", "merge")
    ]
    indexed_payloads = {}
    missing = []
    for index, (instance_id, representation) in enumerate(jobs):
        trace_id = f"speed--{instance_id.replace('/', '--')}--{representation}"
        path = work / f"{trace_id}.json"
        if not path.exists():
            missing.append((index, instance_id, representation))
            continue
        payload = load_trace_checked(path)
        if (
            payload.get("trace_protocol") != TRACE_PROTOCOL
            or payload.get("instance_id") != instance_id
            or payload.get("representation") != representation
            or payload.get("initial_seed") != INITIAL_SEED
            or payload.get("search_seed") != SEARCH_SEED
            or payload.get("target_predicate_calls") != TARGET_CALLS
            or payload.get("maximum_iterations") != MAX_ITERATIONS
            or payload.get("quality_source_bundle_sha256")
            != canonical_hash(quality.source_manifest())
        ):
            raise RuntimeError(f"working trace is stale or invalid: {path}")
        indexed_payloads[index] = payload
        print(f"TRACE {len(indexed_payloads)}/32 REUSED {trace_id}", flush=True)
    if missing:
        with ProcessPoolExecutor(max_workers=workers, max_tasks_per_child=1) as executor:
            futures = {
                executor.submit(generate_one_trace, instance_id, representation): index
                for index, instance_id, representation in missing
            }
            for future in as_completed(futures):
                index = futures[future]
                payload = future.result()
                path = work / f"{payload['trace_id']}.json"
                if path.exists():
                    raise RuntimeError(f"refusing to replace working trace: {path}")
                atomic_json(path, payload)
                indexed_payloads[index] = payload
                print(f"TRACE {len(indexed_payloads)}/32 {payload['trace_id']}", flush=True)
    if len(indexed_payloads) != len(jobs):
        raise RuntimeError("trace work set is incomplete after generation")
    for index, _ in enumerate(jobs):
        payload = indexed_payloads[index]
        path = work / f"{payload['trace_id']}.json"
        final_path = TRACE_DIR / path.name
        entries.append(
            {
                "trace_id": payload["trace_id"],
                "instance_id": payload["instance_id"],
                "representation": payload["representation"],
                "path": final_path.relative_to(ROOT).as_posix(),
                "sha256": digest(path),
                "predicate_calls": payload["predicate_calls"],
                "event_count": payload["event_count"],
                "completed_iterations": payload["completed_iterations"],
                "stopped_at_target": payload["stopped_at_target"],
            }
        )
    manifest = {
        "schema": "core400-speed-trace-manifest-v1",
        "status": "FROZEN_BEFORE_TIMING",
        "reference_only_generation": True,
        "initial_seed": INITIAL_SEED,
        "search_seed": SEARCH_SEED,
        "target_predicate_calls": TARGET_CALLS,
        "maximum_iterations": MAX_ITERATIONS,
        "generation_workers": workers,
        "quality_source_bundle_sha256": canonical_hash(quality.source_manifest()),
        "speed_script_sha256": digest(Path(__file__)),
        "traces": entries,
    }
    manifest["payload_sha256"] = canonical_hash(manifest)
    if work == TRACE_WORK_DIR:
        os.replace(TRACE_WORK_DIR, TRACE_DIR)
    atomic_json(TRACE_MANIFEST, manifest)
    return 0


def load_trace_checked(path: Path, expected_sha256: str | None = None) -> dict:
    if expected_sha256 is not None and digest(path) != expected_sha256:
        raise RuntimeError("trace file hash mismatch")
    payload = read_json(path)
    expected = payload.pop("payload_sha256")
    if canonical_hash(payload) != expected:
        raise RuntimeError("trace payload hash mismatch")
    payload["payload_sha256"] = expected
    return payload


def replay_events(adapter, events: list) -> dict:
    checkpoint = None
    observations = []
    predicate_calls = 0
    for index, row in enumerate(events):
        operation, candidate_row, feasible, reason, before_sha, after_sha = row
        if state_digest(adapter.state) != before_sha:
            raise RuntimeError(f"pre-state mismatch at event {index}")
        if operation == "checkpoint":
            checkpoint = adapter.checkpoint()
            observed_candidate = None
            observed_feasible = None
            observed_reason = ""
        elif operation == "rollback":
            if checkpoint is None:
                raise RuntimeError(f"rollback without checkpoint at event {index}")
            adapter.rollback(checkpoint)
            observed_candidate = None
            observed_feasible = None
            observed_reason = ""
        elif operation == "remove":
            expected_assignment = Assignment(*candidate_row)
            removed = adapter.remove(expected_assignment.block_id)
            observed_candidate = list(removed.canonical_tuple())
            observed_feasible = True
            observed_reason = ""
        elif operation in ("evaluate", "commit"):
            candidate = Assignment(*candidate_row)
            result = getattr(adapter, operation)(candidate)
            observed_candidate = list(candidate.canonical_tuple())
            observed_feasible = result.feasible
            observed_reason = result.reason
            predicate_calls += 1
        else:
            raise RuntimeError(f"unknown trace operation: {operation}")
        if observed_candidate != candidate_row:
            raise RuntimeError(f"candidate mismatch at event {index}")
        if observed_feasible != feasible or observed_reason != reason:
            raise RuntimeError(f"decision mismatch at event {index}")
        observed_after = state_digest(adapter.state)
        if observed_after != after_sha:
            raise RuntimeError(f"post-state mismatch at event {index}")
        observations.append([operation, observed_feasible, observed_reason, observed_after])
    return {
        "predicate_calls": predicate_calls,
        "event_count": len(events),
        "final_state_sha256": state_digest(adapter.state),
        "observation_sha256": canonical_hash(observations),
    }


def build_and_replay(data, initial, problem, representation, method, events):
    start_ns = time.perf_counter_ns()
    factory = MaskFactory(data)
    materialize_catalog(factory)
    adapter = build_core400_adapter(
        problem_data=data,
        search_problem=problem,
        representation=representation,
        checking_method=method,
        initial=initial,
        mask_factory=factory,
    )
    initialized_ns = time.perf_counter_ns()
    result = replay_events(adapter, events)
    finished_ns = time.perf_counter_ns()
    return result, initialized_ns - start_ns, finished_ns - initialized_ns, finished_ns - start_ns


def speed_worker(args) -> int:
    manifest = read_json(TRACE_MANIFEST)
    if manifest["speed_script_sha256"] != digest(Path(__file__)):
        raise RuntimeError("speed script changed after trace freeze")
    if manifest["quality_source_bundle_sha256"] != canonical_hash(quality.source_manifest()):
        raise RuntimeError("quality source changed after trace freeze")
    matches = [item for item in manifest["traces"] if item["trace_id"] == args.trace_id]
    if len(matches) != 1:
        raise RuntimeError("trace lookup did not return exactly one row")
    entry = matches[0]
    trace_path = ROOT / entry["path"]
    trace = load_trace_checked(trace_path, entry["sha256"])
    data, initial, problem, _, initial_item = load_case(trace["instance_id"])
    import psutil
    from threadpoolctl import threadpool_info

    process = psutil.Process()
    process.cpu_affinity([args.cpu_id])
    if process.cpu_affinity() != [args.cpu_id]:
        raise RuntimeError("speed worker CPU affinity failed")
    pools = threadpool_info()
    if not pools or any(int(item["num_threads"]) != 1 for item in pools):
        raise RuntimeError(f"speed worker numeric pool is not single-threaded: {pools}")
    process_threads = process.num_threads()

    warm, _, _, _ = build_and_replay(
        data, initial, problem, trace["representation"], args.method, trace["events"]
    )
    del warm
    gc.collect()
    result, init_ns, replay_ns, total_ns = build_and_replay(
        data, initial, problem, trace["representation"], args.method, trace["events"]
    )
    if result["predicate_calls"] != trace["predicate_calls"]:
        raise RuntimeError("timed replay predicate count mismatch")
    if result["final_state_sha256"] != trace["final_state_sha256"]:
        raise RuntimeError("timed replay final state mismatch")
    output = {
        "schema": "core400-speed-method-run-v1",
        "status": "PASS",
        "trace_id": trace["trace_id"],
        "trace_sha256": entry["sha256"],
        "instance_id": trace["instance_id"],
        "representation": trace["representation"],
        "method": args.method,
        "repeat": args.repeat,
        "cpu_id": args.cpu_id,
        "warmups": 1,
        "numeric_thread_pools": pools,
        "process_threads": process_threads,
        "predicate_calls": result["predicate_calls"],
        "event_count": result["event_count"],
        "initialization_ns": init_ns,
        "replay_ns": replay_ns,
        "total_ns": total_ns,
        "qps": result["predicate_calls"] / (replay_ns / 1e9),
        "final_state_sha256": result["final_state_sha256"],
        "observation_sha256": result["observation_sha256"],
        "initial_sha256": initial_item["assignments_sha256"],
        "quality_source_bundle_sha256": canonical_hash(quality.source_manifest()),
        "speed_script_sha256": digest(Path(__file__)),
        "environment_sha256": canonical_hash(quality.environment_record()),
    }
    output["payload_sha256"] = canonical_hash(output)
    if args.output.exists():
        raise RuntimeError(f"refusing to replace speed output: {args.output}")
    atomic_json(args.output, output)
    return 0


def expected_order(instance_id: str, repeat: int, ids: list[str]) -> tuple[str, str]:
    rank = ids.index(instance_id)
    reference_first = rank % 2 == 0
    if repeat % 2 == 0:
        reference_first = not reference_first
    return ("reference", "m2") if reference_first else ("m2", "reference")


def run_timing(cpu_id: int) -> int:
    manifest = read_json(TRACE_MANIFEST)
    if manifest["speed_script_sha256"] != digest(Path(__file__)):
        raise RuntimeError("speed script changed after trace freeze")
    if manifest["quality_source_bundle_sha256"] != canonical_hash(quality.source_manifest()):
        raise RuntimeError("quality source changed after trace freeze")
    ids = sorted({item["instance_id"] for item in manifest["traces"]})
    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "implementation")
    for item in manifest["traces"]:
        for repeat in range(1, REPEATS + 1):
            pair = {}
            for method in expected_order(item["instance_id"], repeat, ids):
                output = RESULT_DIR / f"{item['trace_id']}--r{repeat:02d}--{method}.json"
                if output.exists():
                    existing = read_json(output)
                    payload = dict(existing)
                    expected = payload.pop("payload_sha256", None)
                    if (
                        existing.get("status") != "PASS"
                        or expected is None
                        or canonical_hash(payload) != expected
                        or existing.get("trace_sha256") != item["sha256"]
                        or existing.get("speed_script_sha256") != manifest["speed_script_sha256"]
                        or existing.get("quality_source_bundle_sha256") != manifest["quality_source_bundle_sha256"]
                    ):
                        raise RuntimeError(f"invalid existing speed result: {output}")
                    pair[method] = existing
                    continue
                command = [
                    sys.executable,
                    "-B",
                    str(Path(__file__)),
                    "worker",
                    "--trace-id",
                    item["trace_id"],
                    "--method",
                    method,
                    "--repeat",
                    str(repeat),
                    "--cpu-id",
                    str(cpu_id),
                    "--output",
                    str(output),
                ]
                completed = subprocess.run(command, cwd=ROOT, env=env)
                if completed.returncode:
                    raise RuntimeError(f"speed worker failed: {item['trace_id']} r{repeat} {method}")
                pair[method] = read_json(output)
            if (
                pair["reference"]["observation_sha256"] != pair["m2"]["observation_sha256"]
                or pair["reference"]["final_state_sha256"] != pair["m2"]["final_state_sha256"]
            ):
                raise RuntimeError(f"paired replay mismatch: {item['trace_id']} r{repeat}")
            print(f"PAIR {item['trace_id']} r{repeat}/5 PASS", flush=True)
    return 0


def analyze() -> int:
    manifest = read_json(TRACE_MANIFEST)
    if manifest["speed_script_sha256"] != digest(Path(__file__)):
        raise RuntimeError("speed script changed after trace freeze")
    if manifest["quality_source_bundle_sha256"] != canonical_hash(quality.source_manifest()):
        raise RuntimeError("quality source changed after trace freeze")
    raw = []
    for item in manifest["traces"]:
        for repeat in range(1, REPEATS + 1):
            rows = {}
            for method in ("reference", "m2"):
                path = RESULT_DIR / f"{item['trace_id']}--r{repeat:02d}--{method}.json"
                rows[method] = read_json(path)
                payload = dict(rows[method])
                expected = payload.pop("payload_sha256", None)
                if expected is None or canonical_hash(payload) != expected:
                    raise RuntimeError(f"invalid speed method payload: {path}")
            reference = rows["reference"]
            m2 = rows["m2"]
            if reference["observation_sha256"] != m2["observation_sha256"]:
                raise RuntimeError("analysis found an observation mismatch")
            raw.append(
                {
                    "instance_id": item["instance_id"],
                    "representation": item["representation"],
                    "repeat": repeat,
                    "predicate_calls": reference["predicate_calls"],
                    "reference_total_s": reference["total_ns"] / 1e9,
                    "m2_total_s": m2["total_ns"] / 1e9,
                    "total_speed_ratio": reference["total_ns"] / m2["total_ns"],
                    "reference_init_s": reference["initialization_ns"] / 1e9,
                    "m2_init_s": m2["initialization_ns"] / 1e9,
                    "reference_qps": reference["qps"],
                    "m2_qps": m2["qps"],
                    "qps_ratio": m2["qps"] / reference["qps"],
                    "valid": 1,
                }
            )
    RAW_CSV.parent.mkdir(parents=True, exist_ok=True)
    with RAW_CSV.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(raw[0]))
        writer.writeheader()
        writer.writerows(raw)
    grouped = []
    for item in manifest["traces"]:
        rows = [
            row
            for row in raw
            if row["instance_id"] == item["instance_id"]
            and row["representation"] == item["representation"]
        ]
        if len(rows) != REPEATS:
            raise RuntimeError("speed analysis requires 5/5 valid pairs")
        grouped.append(
            {
                "instance_id": item["instance_id"],
                "representation": item["representation"],
                "valid_pairs": len(rows),
                "planned_pairs": REPEATS,
                "predicate_calls": item["predicate_calls"],
                "median_total_speed_ratio": statistics.median(row["total_speed_ratio"] for row in rows),
                "median_qps_ratio": statistics.median(row["qps_ratio"] for row in rows),
                "median_reference_total_s": statistics.median(row["reference_total_s"] for row in rows),
                "median_m2_total_s": statistics.median(row["m2_total_s"] for row in rows),
            }
        )
    with INSTANCE_CSV.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(grouped[0]))
        writer.writeheader()
        writer.writerows(grouped)
    payload = {
        "schema": "core400-speed-summary-v1",
        "status": "PASS",
        "trace_count": len(manifest["traces"]),
        "paired_repeats": len(raw),
        "valid_pairs": len(raw),
        "raw_csv_sha256": digest(RAW_CSV),
        "instance_csv_sha256": digest(INSTANCE_CSV),
        "trace_manifest_sha256": digest(TRACE_MANIFEST),
        "quality_source_bundle_sha256": manifest["quality_source_bundle_sha256"],
        "speed_script_sha256": digest(Path(__file__)),
    }
    payload["payload_sha256"] = canonical_hash(payload)
    atomic_json(SUMMARY, payload)
    return 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    generator = sub.add_parser("generate-traces")
    generator.add_argument("--workers", type=int, default=2)
    runner = sub.add_parser("run")
    runner.add_argument("--cpu-id", type=int, default=0)
    worker = sub.add_parser("worker")
    worker.add_argument("--trace-id", required=True)
    worker.add_argument("--method", choices=("reference", "m2"), required=True)
    worker.add_argument("--repeat", type=int, required=True)
    worker.add_argument("--cpu-id", type=int, required=True)
    worker.add_argument("--output", type=Path, required=True)
    sub.add_parser("analyze")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.command == "generate-traces":
        return generate_traces(args.workers)
    if args.command == "worker":
        return speed_worker(args)
    if args.command == "run":
        return run_timing(args.cpu_id)
    if args.command == "analyze":
        return analyze()
    raise AssertionError(args.command)


if __name__ == "__main__":
    raise SystemExit(main())

