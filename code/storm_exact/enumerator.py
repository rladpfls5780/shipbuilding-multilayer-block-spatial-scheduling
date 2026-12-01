"""Deterministic exhaustive solver for a frozen G5 finite candidate set."""

from __future__ import annotations

from dataclasses import asdict
from itertools import product
from time import perf_counter_ns
from typing import Any, Mapping

from storm_core import ContractViolation, LogicalAssignment, LogicalState, ReferenceEvaluator
from storm_search.model import Assignment, SearchProblem
from storm_search.objective import official_objective

from .case_builder import canonical_sha256


SOLVER_NAME = "deterministic complete-state exhaustive enumerator"
SOLVER_VERSION = "storm_g5_exact_v1"


def _logical(record: Mapping[str, Any]) -> LogicalAssignment:
    return LogicalAssignment(
        block_id=int(record["block_id"]),
        bay_id=int(record["bay_id"]),
        x=int(record["x"]),
        y=int(record["y"]),
        orientation_index=int(record["orientation_index"]),
        entry=int(record["entry"]),
        exit=int(record["exit"]),
    )


def _search_assignment(item: LogicalAssignment) -> Assignment:
    return Assignment(
        block_id=item.block_id,
        bay_id=item.bay_id,
        x=item.x,
        y=item.y,
        orientation_index=item.orientation_index,
        entry=item.entry,
        exit=item.exit,
    )


def enumerate_frozen_case(
    *,
    problem_data: Mapping[str, Any],
    instance_id: str,
    instance_sha256: str,
    candidate_set: Mapping[str, Any],
    representation: str,
    time_limit_s: float,
) -> dict[str, Any]:
    """Evaluate every Cartesian assignment as one complete state.

    No sequential-insertion shortcut is used: same-day movers and survivors
    are determined from the complete retained-block assignment on every leaf.
    """

    if representation not in {"full", "merge"}:
        raise ValueError("representation must be full or merge")
    if time_limit_s <= 0:
        raise ValueError("time_limit_s must be positive")
    blocks = candidate_set["blocks"]
    retained = tuple(int(value) for value in candidate_set["retained_block_ids"])
    observed = tuple(int(block["block_id"]) for block in blocks)
    if observed != retained or observed != tuple(sorted(observed)):
        raise ValueError("candidate blocks are not in canonical retained-block order")
    candidate_lists = [tuple(block["candidates"]) for block in blocks]
    if any(not items for items in candidate_lists):
        raise ValueError("every retained block requires at least one candidate")

    total = 1
    for items in candidate_lists:
        total *= len(items)
    evaluator = ReferenceEvaluator(dict(problem_data), representation)  # type: ignore[arg-type]
    problem = SearchProblem.from_mapping(instance_id, instance_sha256, problem_data)
    deadline_ns = perf_counter_ns() + int(time_limit_s * 1_000_000_000)
    start_ns = perf_counter_ns()
    enumerated = 0
    feasible = 0
    infeasible = 0
    best_key: tuple[float, tuple[str, ...]] | None = None
    best: dict[str, Any] | None = None

    for candidate_tuple in product(*candidate_lists):
        if perf_counter_ns() >= deadline_ns:
            break
        logical = tuple(_logical(record) for record in candidate_tuple)
        state = LogicalState(logical)
        try:
            evaluator.validate_base(state)
        except ContractViolation as exc:
            if exc.code != "BASE_STATE_NOT_VALIDATED":
                raise
            if perf_counter_ns() > deadline_ns:
                break
            infeasible += 1
            enumerated += 1
            continue
        search_assignments = tuple(_search_assignment(item) for item in logical)
        objective = official_objective(problem, search_assignments)
        if perf_counter_ns() > deadline_ns:
            break
        if not all(value == value for value in asdict(objective).values()):
            raise ValueError("objective contains NaN")
        ids = tuple(str(record["candidate_id"]) for record in candidate_tuple)
        key = (objective.total, ids)
        if best_key is None or key < best_key:
            best_key = key
            best = {
                "candidate_ids": list(ids),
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
                    for item in logical
                ],
                "objective": asdict(objective),
                "state_sha256": state.digest(),
            }
        feasible += 1
        enumerated += 1

    elapsed_ns = perf_counter_ns() - start_ns
    complete = enumerated == total
    if complete and best is not None:
        status = "OPTIMAL"
        lower_bound = best["objective"]["total"]
        upper_bound = best["objective"]["total"]
    elif complete:
        status = "INFEASIBLE"
        lower_bound = None
        upper_bound = None
    else:
        status = "TIME_LIMIT"
        lower_bound = None
        upper_bound = best["objective"]["total"] if best is not None else None
    result = {
        "schema_version": 1,
        "solver": SOLVER_NAME,
        "solver_version": SOLVER_VERSION,
        "representation": representation,
        "complete_state_predicate": "ReferenceEvaluator.validate_base(LogicalState(all retained assignments))",
        "objective_scope": "official objective restricted to retained blocks; original bays and weights",
        "status": status,
        "complete_enumeration": complete,
        "time_limit_s": time_limit_s,
        "solve_time_s": elapsed_ns / 1_000_000_000,
        "cartesian_combination_count": total,
        "enumerated_combination_count": enumerated,
        "feasible_combination_count": feasible,
        "infeasible_combination_count": infeasible,
        "lower_bound": lower_bound,
        "upper_bound": upper_bound,
        "best": best,
        "optimality_rule": (
            "OPTIMAL only after every Cartesian combination has been evaluated "
            "as a complete state; then lower_bound=upper_bound=best objective"
        ),
        "infeasible_rule": (
            "INFEASIBLE only after exhaustive coverage with no feasible complete state"
        ),
        "timeout_rule": (
            "A timed-out case is not replaced; lower bound is NA and any incumbent "
            "is reported only as an upper bound"
        ),
    }
    result["result_payload_sha256"] = canonical_sha256(result)
    return result
