#!/usr/bin/env python3
"""Replay one frozen operation sequence with the reconstruction and/or accelerated checker."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[name] = "1"
os.environ["PYTHONHASHSEED"] = "0"
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "code"))

from storm_core import MaskFactory  # noqa: E402
from storm_search.model import Assignment, SearchProblem  # noqa: E402
from storm_search_core400.adapter import build_core400_adapter  # noqa: E402


def canonical_hash(value: object) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def state_digest(state) -> str:
    return canonical_hash([list(item.canonical_tuple()) for item in state])


def load_trace(path: Path) -> dict:
    payload = read_json(path)
    expected = payload.pop("payload_sha256")
    observed = canonical_hash(payload)
    if observed != expected:
        raise RuntimeError(f"trace payload hash mismatch: expected {expected}, observed {observed}")
    payload["payload_sha256"] = expected
    return payload


def materialize_catalog(factory: MaskFactory) -> None:
    for block_id, block in enumerate(factory.problem["blocks"]):
        for orientation_index, _ in enumerate(block["shape"]):
            factory.local(block_id, orientation_index)


def replay(adapter, events: list) -> dict:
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
            raise RuntimeError(f"decision mismatch at event {index}: {operation}")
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


def run_method(data: dict, problem: SearchProblem, initial, trace: dict, method: str) -> dict:
    started = time.perf_counter()
    factory = MaskFactory(data)
    materialize_catalog(factory)
    adapter = build_core400_adapter(
        problem_data=data,
        search_problem=problem,
        representation=trace["representation"],
        checking_method=method,
        initial=initial,
        mask_factory=factory,
    )
    initialized = time.perf_counter()
    result = replay(adapter, trace["events"])
    finished = time.perf_counter()
    if result["predicate_calls"] != trace["predicate_calls"]:
        raise RuntimeError("predicate-call count mismatch")
    if result["final_state_sha256"] != trace["final_state_sha256"]:
        raise RuntimeError("final-state hash mismatch")
    return {
        "status": "PASS",
        "method": method,
        "initialization_s": initialized - started,
        "replay_s": finished - initialized,
        "total_s": finished - started,
        **result,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance", type=Path, required=True, help="Organizer-supplied OGC instance JSON")
    parser.add_argument("--trace", type=Path, required=True)
    parser.add_argument("--initial", type=Path, required=True)
    parser.add_argument("--method", choices=("reference", "m2", "both"), default="both")
    args = parser.parse_args(argv)

    trace = load_trace(args.trace)
    if digest(args.instance) != trace["instance_sha256"]:
        raise RuntimeError("instance hash does not match the frozen trace")
    if digest(args.initial) != trace["initial_sha256"]:
        raise RuntimeError("initial-schedule hash does not match the frozen trace")
    data = read_json(args.instance)
    initial_payload = read_json(args.initial)
    initial = tuple(Assignment(*row) for row in initial_payload["assignments"])
    problem = SearchProblem.from_mapping(trace["instance_id"], trace["instance_sha256"], data)
    methods = ("reference", "m2") if args.method == "both" else (args.method,)
    results = [run_method(data, problem, initial, trace, method) for method in methods]
    if len(results) == 2 and results[0]["observation_sha256"] != results[1]["observation_sha256"]:
        raise RuntimeError("the two checkers produced different observations")
    print(json.dumps({"trace_id": trace["trace_id"], "results": results}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
