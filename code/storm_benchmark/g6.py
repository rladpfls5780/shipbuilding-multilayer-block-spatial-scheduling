"""Canonical G6 trace generation and checker replay.

Trace generation consumes only an untimed :class:`ReferenceEvaluator`.  M2
outputs and all timing observations are therefore unable to influence the
query stream.  Replays keep trace parsing and correctness checks outside the
per-query timer; only the complete semantic query operation is timed.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import math
from pathlib import Path
import platform
import re
import subprocess
import sys
from time import perf_counter_ns
from typing import Iterable, Literal

import numpy as np

from storm_core import (
    AcceleratedEvaluator,
    LogicalAssignment,
    LogicalState,
    MaskFactory,
    Proposal,
    ReferenceEvaluator,
    order_digest,
    result_record,
)


Operation = Literal[
    "commit",
    "evaluate_only",
    "cache_repeat",
    "checkpoint_rollback",
    "version_refresh",
    "move_trial",
]


def canonical_bytes(value) -> bytes:
    return json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode("ascii")


def hash_json(value) -> str:
    return sha256(canonical_bytes(value)).hexdigest()


def hash_file(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def current_power_scheme_guid() -> str:
    """Return the active Windows power-plan GUID used by timing runs."""

    if platform.system() != "Windows":
        return "NA_NON_WINDOWS"
    completed = subprocess.run(
        ["powercfg", "/GETACTIVESCHEME"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    match = re.search(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        completed.stdout,
    )
    if match is None:
        raise RuntimeError("could not parse the active power-plan GUID")
    return match.group(0).lower()


def validate_freeze_manifest(root: Path, freeze: dict) -> None:
    """Fail closed if any dependency recorded before G6 has changed."""

    expected_payload = freeze.get("freeze_payload_sha256")
    payload = dict(freeze)
    payload.pop("freeze_payload_sha256", None)
    if expected_payload != hash_json(payload):
        raise RuntimeError("G6 freeze manifest payload hash mismatch")
    if freeze.get("status") != "FROZEN_BEFORE_TRACE_AND_TIMING":
        raise RuntimeError("G6 freeze manifest status is not canonical")
    if freeze.get("python") != sys.version.split()[0]:
        raise RuntimeError("Python version differs from the G6 freeze")
    if freeze.get("numpy") != np.__version__:
        raise RuntimeError("NumPy version differs from the G6 freeze")
    if freeze.get("platform") != platform.platform():
        raise RuntimeError("platform differs from the G6 freeze")
    if freeze.get("power_scheme_guid") != current_power_scheme_guid():
        raise RuntimeError("active power plan differs from the G6 freeze")
    for item in freeze.get("files", []):
        path = root / item["path"]
        if (
            not path.is_file()
            or path.stat().st_size != int(item["bytes"])
            or hash_file(path) != item["sha256"]
        ):
            raise RuntimeError(f"frozen dependency changed: {item['path']}")
    for item in freeze.get("instances", []):
        path = root / item["path"]
        if not path.is_file() or hash_file(path) != item["sha256"]:
            raise RuntimeError(f"frozen instance changed: {item['instance_id']}")


def materialize_local_mask_catalog(factory: MaskFactory) -> None:
    """Build every immutable block-orientation raster mask exactly once."""

    for block_id, block in enumerate(factory.problem["blocks"]):
        for orientation_index, _ in enumerate(block["shape"]):
            factory.local(block_id, orientation_index)


def clear_shifted_mask_cache(factory: MaskFactory) -> None:
    """Reset shared translated-mask memoization while retaining local masks."""

    factory.shifted.cache_clear()


def release_mask_factory_caches(factory: MaskFactory) -> None:
    """Release all method-level mask caches after a factory's final use.

    This is terminal lifecycle cleanup only.  Speed measurement uses
    ``clear_shifted_mask_cache`` between warm-up and timing so that the
    immutable local-mask catalog remains materialized within a paired run.
    """

    factory.shifted.cache_clear()
    factory.local.cache_clear()


def proposal_record(proposal: Proposal) -> dict[str, int]:
    return {
        "block_id": proposal.block_id,
        "bay_id": proposal.bay_id,
        "x": proposal.x,
        "y": proposal.y,
        "orientation_index": proposal.orientation_index,
        "entry": proposal.entry,
        "exit": proposal.exit,
    }


def proposal_from_record(record: dict[str, int]) -> Proposal:
    return Proposal(**{name: int(value) for name, value in record.items()})


def result_signature(result) -> dict[str, str]:
    record = result_record(result)
    return {
        "accept": record["accept"],
        "reject_code": record["reject_code"],
        "order_sha256": record["order_sha256"],
        "post_state_sha256": record["post_state_sha256"],
    }


def cache_coverage_valid(operation: Operation, delta: dict[str, int]) -> bool:
    """Check the predeclared cache-repeat and version-refresh diagnostics."""

    if operation == "cache_repeat":
        return (
            delta["interval_hits"] >= 1
            and delta["entry_hits"] >= 1
            and delta["exit_hits"] >= 1
            and delta["interval_misses"] == 0
            and delta["entry_misses"] == 0
            and delta["exit_misses"] == 0
        )
    if operation == "version_refresh":
        return (
            delta["interval_misses"] >= 1
            and delta["entry_misses"] >= 1
            and delta["exit_misses"] >= 1
        )
    return True


@dataclass(frozen=True, slots=True)
class TraceRecord:
    query_index: int
    operation: Operation
    proposal: Proposal
    pre_state_sha256: str
    expected_result: dict[str, str]
    next_state_sha256: str

    def as_json(self) -> dict:
        return {
            "type": "query",
            "query_index": self.query_index,
            "operation": self.operation,
            "proposal": proposal_record(self.proposal),
            "proposal_sha256": hash_json(proposal_record(self.proposal)),
            "pre_state_sha256": self.pre_state_sha256,
            "expected_result": self.expected_result,
            "next_state_sha256": self.next_state_sha256,
        }


@dataclass(frozen=True, slots=True)
class G6Trace:
    trace_id: str
    instance_id: str
    representation: str
    base_seed: int
    effective_seed: int
    context_sha256: str
    records: tuple[TraceRecord, ...]
    operation_counts: dict[str, int]
    accept_count: int
    reject_code_counts: dict[str, int]

    def header(self) -> dict:
        return {
            "type": "header",
            "schema_version": 1,
            "trace_id": self.trace_id,
            "instance_id": self.instance_id,
            "representation": self.representation,
            "base_seed": self.base_seed,
            "effective_seed": self.effective_seed,
            "context_sha256": self.context_sha256,
            "initial_state": [],
            "initial_state_sha256": LogicalState().digest(),
            "num_queries": len(self.records),
            "operation_counts": self.operation_counts,
            "accept_count": self.accept_count,
            "reject_code_counts": self.reject_code_counts,
        }


def stable_effective_seed(instance_id: str, representation: str, base_seed: int) -> int:
    suffix = int(
        sha256(f"G6|{instance_id}|{representation}".encode("utf-8")).hexdigest()[:8],
        16,
    )
    return base_seed + suffix


def valid_anchor_range(
    reference: ReferenceEvaluator,
    block_id: int,
    orientation: int,
    bay_id: int,
):
    masks = reference.masks.local(block_id, orientation).for_representation(
        reference.representation
    )
    cells = [cell for band in masks for cell in band]
    if not cells:
        return None
    min_u = min(u for u, _ in cells)
    max_u = max(u for u, _ in cells)
    min_v = min(v for _, v in cells)
    max_v = max(v for _, v in cells)
    bay = reference.problem["bays"][bay_id]
    width = int(bay["width"]) * reference.masks.r
    height = int(bay["height"]) * reference.masks.r
    x_low = math.ceil(-min_u / reference.masks.r)
    x_high = math.floor((width - 1 - max_u) / reference.masks.r)
    y_low = math.ceil(-min_v / reference.masks.r)
    y_high = math.floor((height - 1 - max_v) / reference.masks.r)
    if x_low > x_high or y_low > y_high:
        return None
    return x_low, x_high, y_low, y_high


def fit_proposal(
    reference: ReferenceEvaluator,
    state: LogicalState,
    block_id: int,
    rng: np.random.Generator,
    *,
    after_schedule: bool,
    required_bay: int | None = None,
) -> Proposal | None:
    block = reference.problem["blocks"][block_id]
    orientation_ids = list(range(len(block["shape"])))
    rng.shuffle(orientation_ids)
    bay_ids = (
        [required_bay]
        if required_bay is not None
        else list(range(len(reference.problem["bays"])))
    )
    if required_bay is None:
        rng.shuffle(bay_ids)
    for bay_id in bay_ids:
        for orientation in orientation_ids:
            bounds = valid_anchor_range(reference, block_id, orientation, int(bay_id))
            if bounds is None:
                continue
            x_low, x_high, y_low, y_high = bounds
            x = int(rng.integers(x_low, x_high + 1))
            y = int(rng.integers(y_low, y_high + 1))
            release = int(block["release_time"])
            processing = int(block["processing_time"])
            if after_schedule:
                last_exit = max(
                    (assignment.exit for assignment in state.assignments), default=-1
                )
                entry = max(release, last_exit + 1)
            else:
                entry = release + int(rng.integers(0, 16))
            exit_date = entry + processing + int(rng.integers(0, 3))
            return Proposal(
                int(block_id),
                int(bay_id),
                x,
                y,
                int(orientation),
                entry,
                exit_date,
            )
    return None


def accepted_proposal(
    reference: ReferenceEvaluator,
    state: LogicalState,
    rng: np.random.Generator,
    *,
    only_block: int | None = None,
    required_bay: int | None = None,
):
    present = {assignment.block_id for assignment in state.assignments}
    candidates = (
        [only_block]
        if only_block is not None
        else sorted(set(range(len(reference.problem["blocks"]))) - present)
    )
    candidates = [block_id for block_id in candidates if block_id not in present]
    rng.shuffle(candidates)
    for block_id in candidates:
        # A small fixed number of anchors avoids accepting or rejecting a block
        # merely because the first random anchor was unfortunate.
        for _ in range(32):
            proposal = fit_proposal(
                reference,
                state,
                int(block_id),
                rng,
                after_schedule=True,
                required_bay=required_bay,
            )
            if proposal is None:
                break
            result = reference.evaluate(state, proposal)
            if result.accepted:
                return proposal, result
    raise RuntimeError("could not construct an accepted C0-valid proposal")


def forced_c0_reject(
    reference: ReferenceEvaluator,
    state: LogicalState,
    rng: np.random.Generator,
    *,
    block_id: int | None = None,
    required_bay: int | None = None,
):
    present = {assignment.block_id for assignment in state.assignments}
    if block_id is None:
        block_id = next(
            candidate
            for candidate in range(len(reference.problem["blocks"]))
            if candidate not in present
        )
    if block_id in present:
        raise ValueError("forced reject block must be absent from the base state")
    block = reference.problem["blocks"][block_id]
    bay_id = (
        int(required_bay)
        if required_bay is not None
        else int(rng.integers(0, len(reference.problem["bays"])))
    )
    entry = int(block["release_time"])
    proposal = Proposal(
        int(block_id),
        bay_id,
        int(reference.problem["bays"][bay_id]["width"]) + 100,
        0,
        0,
        entry,
        entry + int(block["processing_time"]),
    )
    result = reference.evaluate(state, proposal)
    if result.accepted or result.reject_code != "C0_OUTSIDE_BAY":
        raise AssertionError("forced C0 proposal did not produce C0_OUTSIDE_BAY")
    return proposal, result


def random_query(reference: ReferenceEvaluator, state: LogicalState, rng):
    present = {assignment.block_id for assignment in state.assignments}
    absent = sorted(set(range(len(reference.problem["blocks"]))) - present)
    block_id = int(rng.choice(absent))
    proposal = fit_proposal(reference, state, block_id, rng, after_schedule=False)
    if proposal is None:
        return forced_c0_reject(reference, state, rng, block_id=block_id)
    return proposal, reference.evaluate(state, proposal)


def _make_record(
    index: int,
    operation: Operation,
    proposal: Proposal,
    pre_state: LogicalState,
    result,
    next_state: LogicalState,
) -> TraceRecord:
    return TraceRecord(
        query_index=index,
        operation=operation,
        proposal=proposal,
        pre_state_sha256=pre_state.digest(),
        expected_result=result_signature(result),
        next_state_sha256=next_state.digest(),
    )


def build_trace(
    instance_id: str,
    reference: ReferenceEvaluator,
    representation: str,
    base_seed: int,
    *,
    num_queries: int = 10_000,
    resident_target: int = 8,
) -> G6Trace:
    """Build a deterministic Reference-only trace with 100-query batches."""

    if num_queries <= 0 or num_queries % 100 != 0:
        raise ValueError("num_queries must be a positive multiple of 100")
    if resident_target <= 0:
        raise ValueError("resident_target must be positive")
    effective_seed = stable_effective_seed(instance_id, representation, base_seed)
    rng = np.random.Generator(np.random.PCG64(effective_seed))
    state = LogicalState()
    records: list[TraceRecord] = []
    repeat_pair: tuple[Proposal, object] | None = None

    for query_index in range(num_queries):
        slot = query_index % 100
        pre_state = state
        if len(state.assignments) < resident_target:
            proposal, result = accepted_proposal(reference, state, rng)
            state = result.post_state
            operation: Operation = "commit"
        elif slot == 92:
            proposal, result = forced_c0_reject(reference, state, rng)
            operation = "evaluate_only"
        elif slot == 93:
            proposal, result = accepted_proposal(reference, state, rng)
            repeat_pair = (proposal, result)
            operation = "evaluate_only"
        elif slot == 94:
            if repeat_pair is None:
                raise AssertionError("cache-repeat source is missing")
            proposal = repeat_pair[0]
            result = reference.evaluate(state, proposal)
            operation = "cache_repeat"
        elif slot == 95:
            if repeat_pair is None:
                raise AssertionError("rollback source is missing")
            proposal = repeat_pair[0]
            result = reference.evaluate(state, proposal)
            if not result.accepted:
                raise AssertionError("checkpoint trial must be accepted")
            operation = "checkpoint_rollback"
        elif slot == 96:
            if repeat_pair is None:
                raise AssertionError("version-refresh source is missing")
            proposal = repeat_pair[0]
            result = reference.evaluate(state, proposal)
            operation = "version_refresh"
        elif slot == 99:
            old = state.assignments[(query_index // 100) % len(state.assignments)]
            base = state.without(old.block_id)
            target_bay = (
                (old.bay_id + 1) % len(reference.problem["bays"])
                if len(reference.problem["bays"]) > 1
                else old.bay_id
            )
            try:
                proposal, result = accepted_proposal(
                    reference,
                    base,
                    rng,
                    only_block=old.block_id,
                    required_bay=target_bay,
                )
            except RuntimeError:
                proposal, result = forced_c0_reject(
                    reference,
                    base,
                    rng,
                    block_id=old.block_id,
                    required_bay=target_bay,
                )
            if result.accepted:
                state = result.post_state
            operation = "move_trial"
        else:
            proposal, result = random_query(reference, state, rng)
            operation = "evaluate_only"
        records.append(
            _make_record(
                query_index,
                operation,
                proposal,
                pre_state,
                result,
                state,
            )
        )

    operation_counts: dict[str, int] = {}
    reject_code_counts: dict[str, int] = {}
    accept_count = 0
    for record in records:
        operation_counts[record.operation] = operation_counts.get(record.operation, 0) + 1
        if record.expected_result["accept"] == "1":
            accept_count += 1
        else:
            code = record.expected_result["reject_code"]
            reject_code_counts[code] = reject_code_counts.get(code, 0) + 1
    safe_id = instance_id.replace("/", "__")
    trace_id = f"g6__{safe_id}__{representation}__s{base_seed}"
    return G6Trace(
        trace_id=trace_id,
        instance_id=instance_id,
        representation=representation,
        base_seed=base_seed,
        effective_seed=effective_seed,
        context_sha256=reference.context_sha256,
        records=tuple(records),
        operation_counts=operation_counts,
        accept_count=accept_count,
        reject_code_counts=reject_code_counts,
    )


def trace_to_jsonl(trace: G6Trace) -> str:
    lines = [json.dumps(trace.header(), ensure_ascii=True, sort_keys=True, separators=(",", ":"))]
    lines.extend(
        json.dumps(record.as_json(), ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        for record in trace.records
    )
    return "\n".join(lines) + "\n"


def load_trace(path: Path) -> tuple[dict, tuple[TraceRecord, ...]]:
    with path.open("r", encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle if line.strip()]
    if not rows or rows[0].get("type") != "header":
        raise RuntimeError("trace header is missing")
    header = rows[0]
    records: list[TraceRecord] = []
    for expected_index, row in enumerate(rows[1:]):
        if row.get("type") != "query" or int(row["query_index"]) != expected_index:
            raise RuntimeError("trace query order is not canonical")
        proposal = proposal_from_record(row["proposal"])
        if row.get("proposal_sha256") != hash_json(proposal_record(proposal)):
            raise RuntimeError("trace proposal hash mismatch")
        records.append(
            TraceRecord(
                query_index=expected_index,
                operation=row["operation"],
                proposal=proposal,
                pre_state_sha256=row["pre_state_sha256"],
                expected_result=row["expected_result"],
                next_state_sha256=row["next_state_sha256"],
            )
        )
    if int(header["num_queries"]) != len(records):
        raise RuntimeError("trace query count mismatch")
    return header, tuple(records)


def _check_observation(record: TraceRecord, result, state: LogicalState) -> None:
    if result_signature(result) != record.expected_result:
        raise RuntimeError(f"result mismatch at query {record.query_index}")
    if state.digest() != record.next_state_sha256:
        raise RuntimeError(f"state mismatch at query {record.query_index}")


def _reference_query(
    evaluator: ReferenceEvaluator,
    state: LogicalState,
    record: TraceRecord,
):
    proposal = record.proposal
    if record.operation == "move_trial":
        base = state.without(proposal.block_id)
        result = evaluator.evaluate(base, proposal)
        if record.expected_result["accept"] == "1":
            next_state = result.post_state
        else:
            next_state = state
    elif record.operation == "checkpoint_rollback":
        checkpoint = state
        result = evaluator.evaluate(state, proposal)
        if record.expected_result["accept"] == "1":
            trial_state = result.post_state
            _ = trial_state
        next_state = checkpoint
    else:
        result = evaluator.evaluate(state, proposal)
        if record.operation == "commit" and record.expected_result["accept"] == "1":
            next_state = result.post_state
        else:
            next_state = state
    return result, next_state


def _m2_query(evaluator: AcceleratedEvaluator, record: TraceRecord):
    proposal = record.proposal
    if record.operation == "commit":
        result = evaluator.commit(proposal)
    elif record.operation == "checkpoint_rollback":
        checkpoint = evaluator.checkpoint()
        result = evaluator.commit(proposal)
        evaluator.rollback(checkpoint)
    elif record.operation == "move_trial":
        checkpoint = evaluator.checkpoint()
        evaluator.remove(proposal.block_id)
        result = evaluator.commit(proposal)
        if record.expected_result["accept"] != "1":
            evaluator.rollback(checkpoint)
    else:
        result = evaluator.evaluate(evaluator.state, proposal)
    return result, evaluator.state


def replay_reference(
    evaluator: ReferenceEvaluator,
    records: Iterable[TraceRecord],
    *,
    timed: bool,
) -> dict[str, object]:
    state = LogicalState()
    elapsed_ns = 0
    completed = 0
    for record in records:
        if state.digest() != record.pre_state_sha256:
            raise RuntimeError(f"Reference pre-state mismatch at {record.query_index}")
        if timed:
            start = perf_counter_ns()
            result, next_state = _reference_query(evaluator, state, record)
            state = next_state
            elapsed_ns += perf_counter_ns() - start
        else:
            result, next_state = _reference_query(evaluator, state, record)
        _check_observation(record, result, next_state)
        if not timed:
            state = next_state
        completed += 1
    return {
        "completed_queries": completed,
        "elapsed_ns": elapsed_ns,
        "final_state_sha256": state.digest(),
    }


def replay_m2(
    evaluator: AcceleratedEvaluator,
    records: Iterable[TraceRecord],
    *,
    timed: bool,
) -> dict[str, object]:
    elapsed_ns = 0
    completed = 0
    for record in records:
        if evaluator.state.digest() != record.pre_state_sha256:
            raise RuntimeError(f"M2 pre-state mismatch at {record.query_index}")
        if timed:
            start = perf_counter_ns()
            result, next_state = _m2_query(evaluator, record)
            elapsed_ns += perf_counter_ns() - start
        else:
            result, next_state = _m2_query(evaluator, record)
        _check_observation(record, result, next_state)
        completed += 1
    return {
        "completed_queries": completed,
        "elapsed_ns": elapsed_ns,
        "final_state_sha256": evaluator.state.digest(),
    }
