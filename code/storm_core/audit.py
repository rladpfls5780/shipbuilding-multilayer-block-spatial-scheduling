"""Independent serialization helpers for transition-replay evidence."""

from __future__ import annotations

from hashlib import sha256
import json

import numpy as np

from .contract import EventOrder, LogicalState, Proposal, RasterEvalResult
from .digests import field_digest
from .reference import ReferenceEvaluator


def hash_json(value) -> str:
    return sha256(
        json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode(
            "ascii"
        )
    ).hexdigest()


def proposal_digest(proposal: Proposal | None) -> str:
    if proposal is None:
        return "NA"
    return hash_json(
        {
            "block_id": proposal.block_id,
            "bay_id": proposal.bay_id,
            "x": proposal.x,
            "y": proposal.y,
            "orientation_index": proposal.orientation_index,
            "entry": proposal.entry,
            "exit": proposal.exit,
        }
    )


def order_digest(orders: tuple[EventOrder, ...] | None) -> str:
    if orders is None:
        return "NA"
    return hash_json(
        [
            {
                "date": order.date,
                "bay_id": order.bay_id,
                "kind": order.kind,
                "block_ids": order.block_ids,
            }
            for order in orders
        ]
    )


def result_record(result: RasterEvalResult | None) -> dict[str, str]:
    if result is None:
        return {
            "accept": "NA",
            "reject_code": "NA",
            "order_sha256": "NA",
            "post_state_sha256": "NA",
        }
    return {
        "accept": "1" if result.accepted else "0",
        "reject_code": result.reject_code or "NA",
        "order_sha256": order_digest(result.orders),
        "post_state_sha256": (
            result.post_state.digest() if result.post_state is not None else "NA"
        ),
    }


def reference_field_digest(
    evaluator: ReferenceEvaluator, state: LogicalState
) -> str:
    """Rebuild the canonical count/event field from dense Reference arrays."""

    dense = {
        assignment.block_id: evaluator._dense_placement(assignment)
        for assignment in state.assignments
    }
    counts: dict[tuple[int, int], np.ndarray] = {}
    for assignment in state.assignments:
        placement = dense[assignment.block_id]
        width = placement.bands.shape[2]
        band_count = placement.bands.shape[0]
        cell_count = placement.bands.shape[1] * width
        for date in range(assignment.entry, assignment.exit):
            day = counts.setdefault(
                (assignment.bay_id, date),
                np.zeros((band_count, cell_count), dtype=np.uint16),
            )
            for band in range(band_count):
                indices = np.flatnonzero(placement.bands[band].reshape(-1))
                day[band, indices] += 1

    event_sets: dict[tuple[int, int, str], set[int]] = {}
    for assignment in state.assignments:
        event_sets.setdefault(
            (assignment.entry, assignment.bay_id, "entry"), set()
        ).add(assignment.block_id)
        event_sets.setdefault(
            (assignment.exit, assignment.bay_id, "exit"), set()
        ).add(assignment.block_id)
    return field_digest(counts, event_sets)


def versions_digest(versions: tuple[int, ...]) -> str:
    return hash_json(versions)
