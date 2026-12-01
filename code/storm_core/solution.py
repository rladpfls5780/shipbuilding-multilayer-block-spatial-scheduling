"""Serialize an accepted logical state in the official operation-list format."""

from __future__ import annotations

from collections import defaultdict

from .contract import RasterEvalResult


def to_solution(result: RasterEvalResult) -> dict:
    if not result.accepted or result.post_state is None:
        raise ValueError("only an accepted RasterEvalResult can be serialized")

    assignments = {assignment.block_id: assignment for assignment in result.post_state.assignments}
    exit_groups = {
        (order.date, order.bay_id): order.block_ids
        for order in result.orders
        if order.kind == "EXIT"
    }
    entry_groups = {
        (order.date, order.bay_id): order.block_ids
        for order in result.orders
        if order.kind == "ENTRY"
    }
    dates = sorted({date for date, _ in exit_groups} | {date for date, _ in entry_groups})
    by_date: dict[int, list[dict]] = defaultdict(list)

    for date in dates:
        for key in sorted(k for k in exit_groups if k[0] == date):
            _, bay_id = key
            for block_id in exit_groups[key]:
                assignment = assignments[block_id]
                if assignment.bay_id != bay_id or assignment.exit != date:
                    raise ValueError("EXIT order is inconsistent with post_state")
                by_date[date].append(
                    {"type": "EXIT", "block_id": block_id, "bay_id": bay_id}
                )
        for key in sorted(k for k in entry_groups if k[0] == date):
            _, bay_id = key
            for block_id in entry_groups[key]:
                assignment = assignments[block_id]
                if assignment.bay_id != bay_id or assignment.entry != date:
                    raise ValueError("ENTRY order is inconsistent with post_state")
                by_date[date].append(
                    {
                        "type": "ENTRY",
                        "block_id": block_id,
                        "bay_id": bay_id,
                        "x": assignment.x,
                        "y": assignment.y,
                        "orient_idx": assignment.orientation_index,
                    }
                )

    expected_ids = set(assignments)
    exit_ids = {
        op["block_id"]
        for operations in by_date.values()
        for op in operations
        if op["type"] == "EXIT"
    }
    entry_ids = {
        op["block_id"]
        for operations in by_date.values()
        for op in operations
        if op["type"] == "ENTRY"
    }
    if exit_ids != expected_ids or entry_ids != expected_ids:
        raise ValueError("operation orders do not cover the entire post_state exactly once")

    return {"operations": {str(date): by_date[date] for date in dates}}

