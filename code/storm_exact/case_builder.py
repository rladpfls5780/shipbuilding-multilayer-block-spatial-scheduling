"""Build the frozen G5 restricted cases without evaluating objective values.

This module deliberately does not import the objective implementation.  It
turns one independently certified G4 strict witness into a finite, common
candidate set for Full and Merge according to the locked G5 reduction rule.
"""

from __future__ import annotations

from collections import deque
from hashlib import sha256
import json
from typing import Any, Iterable, Mapping

from storm_core.contract import LogicalAssignment
from storm_core.masks import MaskFactory


CASE_BUILDER_VERSION = "g5_case_builder_v1"
POSITION_OFFSETS = ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1))


def canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def canonical_sha256(value: object) -> str:
    return sha256(canonical_bytes(value)).hexdigest()


def _numeric_suffix(value: str, prefix: str) -> int:
    if not value.startswith(prefix):
        raise ValueError(f"{value!r} does not start with {prefix!r}")
    return int(value[len(prefix) :])


def witness_sort_key(row: Mapping[str, str]) -> tuple[object, ...]:
    """Outcome-blind selector used when an instance has several witnesses."""

    return (
        int(row["search_seed"]),
        _numeric_suffix(row["base_state_id"], "b"),
        int(row["proposal_stream_index"]),
        row["witness_id"],
    )


def _ids_from_cause(value: Any, *, key: str = "") -> set[int]:
    """Collect block IDs explicitly named by a reject cause/evidence object."""

    result: set[int] = set()
    singular_keys = {
        "block_id",
        "left_block_id",
        "right_block_id",
        "moving_block_id",
        "resident_block_id",
        "mover_id",
        "resident_id",
    }
    sequence_keys = {
        "block_ids",
        "movers",
        "survivors",
        "unresolved_nodes",
        "directed_cycle",
    }
    pair_keys = {"edges", "survivor_blockers"}
    if isinstance(value, Mapping):
        for child_key, child in value.items():
            if child_key in singular_keys and type(child) is int:
                result.add(child)
            elif child_key in sequence_keys and isinstance(child, list):
                result.update(item for item in child if type(item) is int)
            elif child_key in pair_keys and isinstance(child, list):
                for pair in child:
                    if isinstance(pair, list):
                        result.update(item for item in pair if type(item) is int)
                    elif isinstance(pair, Mapping):
                        result.update(_ids_from_cause(pair, key=child_key))
                    else:
                        raise ValueError(
                            f"unsupported block-pair evidence under {child_key}"
                        )
            else:
                result.update(_ids_from_cause(child, key=child_key))
    elif isinstance(value, list):
        for child in value:
            result.update(_ids_from_cause(child, key=key))
    return result


def _merge_direct_blockers(certificate: Mapping[str, Any]) -> tuple[set[int], list[dict]]:
    raw = certificate["merge"]["raw_polygon"]
    direct: set[int] = set()
    evidence: list[dict] = []
    cause = raw.get("cause")
    if cause is not None:
        ids = _ids_from_cause(cause)
        direct.update(ids)
        evidence.append({"source": "merge.raw_polygon.cause", "block_ids": sorted(ids)})
    for group_index, group in enumerate(raw.get("event_groups", [])):
        if group.get("feasible", True):
            continue
        reduced = {
            "survivor_blockers": group.get("survivor_blockers", []),
            "directed_cycle": group.get("directed_cycle", []),
            "cycle_edge_evidence": group.get("cycle_edge_evidence", []),
            "edge_evidence": group.get("edge_evidence", []),
            "edges": group.get("edges", []),
            "unresolved_nodes": group.get("unresolved_nodes", []),
        }
        ids = _ids_from_cause(reduced)
        direct.update(ids)
        evidence.append(
            {
                "source": f"merge.raw_polygon.event_groups[{group_index}]",
                "block_ids": sorted(ids),
            }
        )
    return direct, evidence


def _full_event_adjacency(certificate: Mapping[str, Any]) -> tuple[dict[int, set[int]], list[dict]]:
    adjacency: dict[int, set[int]] = {}
    evidence: list[dict] = []
    groups = certificate["full"]["raw_polygon"].get("event_groups", [])
    for group_index, group in enumerate(groups):
        if not group.get("feasible", False):
            raise ValueError("the selected G4 Full certificate is not accepted")
        observed_edges: list[list[int]] = []
        for edge in group.get("edges", []):
            if not isinstance(edge, list) or len(edge) != 2:
                raise ValueError("a Full event edge is not a two-block pair")
            left, right = edge
            if type(left) is not int or type(right) is not int:
                raise ValueError("a Full event edge contains a non-integer ID")
            adjacency.setdefault(left, set()).add(right)
            adjacency.setdefault(right, set()).add(left)
            observed_edges.append([left, right])
        if observed_edges:
            evidence.append(
                {
                    "source": f"full.raw_polygon.event_groups[{group_index}]",
                    "date": int(group["date"]),
                    "bay_id": int(group["bay_id"]),
                    "kind": group["kind"],
                    "edges": observed_edges,
                }
            )
    return adjacency, evidence


def _witness_assignment_map(certificate: Mapping[str, Any]) -> dict[int, dict[str, int]]:
    assignments: dict[int, dict[str, int]] = {}
    for record in certificate["common_base"]:
        assignment = {
            "block_id": int(record["block_id"]),
            "bay_id": int(record["bay_id"]),
            "x": int(record["x"]),
            "y": int(record["y"]),
            "orientation_index": int(record["orientation_index"]),
            "entry": int(record["entry"]),
            "exit": int(record["exit"]),
        }
        assignments[assignment["block_id"]] = assignment
    proposal = certificate["proposal"]
    proposal_assignment = {
        "block_id": int(proposal["block_id"]),
        "bay_id": int(proposal["bay_id"]),
        "x": int(proposal["x_coordinate"]),
        "y": int(proposal["y_coordinate"]),
        "orientation_index": int(proposal["orientation_index"]),
        "entry": int(proposal["entry_date"]),
        "exit": int(proposal["exit_date"]),
    }
    if proposal_assignment["block_id"] in assignments:
        raise ValueError("witness proposal block is already in the common base")
    assignments[proposal_assignment["block_id"]] = proposal_assignment
    return assignments


def _closure(seed: set[int], adjacency: Mapping[int, set[int]], universe: set[int]) -> set[int]:
    if not seed <= universe:
        missing = sorted(seed - universe)
        raise ValueError(f"closure seed names blocks absent from the witness: {missing}")
    closed = set(seed)
    queue = deque(sorted(seed))
    while queue:
        current = queue.popleft()
        for neighbor in sorted(adjacency.get(current, set())):
            if neighbor not in universe:
                raise ValueError("Full event edge names a block absent from the witness")
            if neighbor not in closed:
                closed.add(neighbor)
                queue.append(neighbor)
    return closed


def _candidate_intervals(
    *,
    release: int,
    processing: int,
    horizon: int,
    witness_dates: Iterable[int],
    original_entry: int,
    original_exit: int,
) -> tuple[tuple[int, int], ...]:
    entries = {release, original_entry}
    entries.update(date for date in witness_dates if date >= release)
    intervals: set[tuple[int, int]] = set()
    for entry in sorted(entries):
        exits = {entry + processing}
        exits.update(date for date in witness_dates if date >= entry + processing)
        for exit_date in exits:
            if release <= entry < exit_date <= horizon and exit_date - entry >= processing:
                intervals.add((entry, exit_date))
    if not (
        release <= original_entry < original_exit <= horizon
        and original_exit - original_entry >= processing
    ):
        raise ValueError("the selected witness assignment violates nonspatial timing")
    intervals.add((original_entry, original_exit))
    return tuple(sorted(intervals))


def _candidate_records(
    problem: Mapping[str, Any],
    retained: tuple[int, ...],
    witness_assignments: Mapping[int, Mapping[str, int]],
) -> tuple[list[dict], dict[str, Any]]:
    blocks = problem["blocks"]
    horizon = max(int(block["due_date"]) for block in blocks) + max(
        int(block["processing_time"]) for block in blocks
    )
    witness_dates = sorted(
        {
            date
            for assignment in witness_assignments.values()
            for date in (int(assignment["entry"]), int(assignment["exit"]))
        }
    )
    mask_factory = MaskFactory(dict(problem))
    per_block: list[dict] = []
    for block_id in retained:
        block = blocks[block_id]
        anchor = witness_assignments[block_id]
        intervals = _candidate_intervals(
            release=int(block["release_time"]),
            processing=int(block["processing_time"]),
            horizon=horizon,
            witness_dates=witness_dates,
            original_entry=int(anchor["entry"]),
            original_exit=int(anchor["exit"]),
        )
        tuples: set[tuple[int, ...]] = set()
        for orientation_index in range(len(block["shape"])):
            for dx, dy in POSITION_OFFSETS:
                for entry, exit_date in intervals:
                    candidate_tuple = (
                        block_id,
                        int(anchor["bay_id"]),
                        int(anchor["x"]) + dx,
                        int(anchor["y"]) + dy,
                        orientation_index,
                        entry,
                        exit_date,
                    )
                    assignment = LogicalAssignment(
                        block_id=candidate_tuple[0],
                        bay_id=candidate_tuple[1],
                        x=candidate_tuple[2],
                        y=candidate_tuple[3],
                        orientation_index=candidate_tuple[4],
                        entry=candidate_tuple[5],
                        exit=candidate_tuple[6],
                    )
                    if (
                        mask_factory.fits_bay("full", assignment)
                        and mask_factory.fits_bay("merge", assignment)
                    ):
                        tuples.add(candidate_tuple)
        candidates = []
        for index, item in enumerate(sorted(tuples), start=1):
            record = {
                "candidate_id": f"b{block_id:04d}-c{index:06d}",
                "block_id": item[0],
                "bay_id": item[1],
                "x": item[2],
                "y": item[3],
                "orientation_index": item[4],
                "entry": item[5],
                "exit": item[6],
            }
            record["assignment_sha256"] = canonical_sha256(
                {key: value for key, value in record.items() if key not in {"candidate_id"}}
            )
            candidates.append(record)
        original_tuple = (
            block_id,
            int(anchor["bay_id"]),
            int(anchor["x"]),
            int(anchor["y"]),
            int(anchor["orientation_index"]),
            int(anchor["entry"]),
            int(anchor["exit"]),
        )
        if original_tuple not in tuples:
            raise AssertionError("witness assignment was not retained in the candidate set")
        per_block.append(
            {
                "block_id": block_id,
                "anchor": dict(anchor),
                "release_time": int(block["release_time"]),
                "processing_time": int(block["processing_time"]),
                "orientation_count": len(block["shape"]),
                "position_offsets": [list(offset) for offset in POSITION_OFFSETS],
                "intervals": [list(interval) for interval in intervals],
                "candidate_count": len(candidates),
                "candidates": candidates,
            }
        )
    metadata = {
        "horizon": horizon,
        "witness_event_dates": witness_dates,
        "date_rule": (
            "E={release_i} union {witness date d: d>=release_i}; "
            "F(e)={e+p_i} union {witness date d: d>=e+p_i}; "
            "retain f<=H and include the original witness interval"
        ),
        "position_rule": "fixed witness bay; witness anchor plus cross offsets (0,0),(+/-1,0),(0,+/-1); all input orientations",
        "candidate_filter": (
            "retain only assignments satisfying the frozen nonspatial timing rules "
            "and common Full-and-Merge raster C0"
        ),
    }
    return per_block, metadata


def build_case_definition(
    *,
    case_id: str,
    instance_id: str,
    problem: Mapping[str, Any],
    certificate: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return outcome-blind case and candidate-set payloads."""

    if certificate["instance_id"] != instance_id:
        raise ValueError("certificate and selected instance IDs differ")
    if not certificate["full"]["reference"]["accepted"]:
        raise ValueError("selected certificate is not a Full-accepted witness")
    if certificate["merge"]["reference"]["accepted"]:
        raise ValueError("selected certificate is not a Merge-rejected witness")
    reject_code = certificate["merge"]["reference"].get("reject_code")
    supported = {
        "C1_OVERLAP",
        "C2_MID_EVENT_BLOCKED",
        "C2_EXIT_SURVIVOR_BLOCKED",
        "C2_EXIT_CYCLE",
        "C2_ENTRY_SURVIVOR_BLOCKED",
        "C2_ENTRY_CYCLE",
    }
    if reject_code not in supported:
        raise ValueError(f"unsupported Merge strict-witness reject code: {reject_code}")

    witness_assignments = _witness_assignment_map(certificate)
    proposal_id = int(certificate["proposal"]["block_id"])
    direct, direct_evidence = _merge_direct_blockers(certificate)
    if proposal_id not in direct:
        raise ValueError("Merge reject evidence does not explicitly name the proposal block")
    direct.discard(proposal_id)
    if not direct:
        raise ValueError("Merge reject evidence does not name a direct blocker")
    seed = {proposal_id, *direct}
    adjacency, dag_evidence = _full_event_adjacency(certificate)
    retained = tuple(sorted(_closure(seed, adjacency, set(witness_assignments))))

    candidate_blocks, candidate_metadata = _candidate_records(
        problem, retained, witness_assignments
    )
    candidate_set = {
        "schema_version": 1,
        "builder_version": CASE_BUILDER_VERSION,
        "case_id": case_id,
        "instance_id": instance_id,
        "witness_id": certificate["witness_id"],
        "retained_block_ids": list(retained),
        "candidate_metadata": candidate_metadata,
        "blocks": candidate_blocks,
    }
    candidate_set["candidate_set_payload_sha256"] = canonical_sha256(candidate_set)
    total_candidates = sum(block["candidate_count"] for block in candidate_blocks)
    combination_count = 1
    for block in candidate_blocks:
        combination_count *= block["candidate_count"]
    case = {
        "schema_version": 1,
        "builder_version": CASE_BUILDER_VERSION,
        "case_id": case_id,
        "instance_id": instance_id,
        "witness_id": certificate["witness_id"],
        "witness_search_seed": int(certificate["search_seed"]),
        "witness_base_state_id": certificate["base_state_id"],
        "witness_proposal_stream_index": int(certificate["proposal_stream_index"]),
        "witness_candidate_block_id": proposal_id,
        "direct_blocker_ids": sorted(direct),
        "closure_seed_ids": sorted(seed),
        "retained_block_ids": list(retained),
        "retained_block_count": len(retained),
        "closure_rule": (
            "proposal plus every block explicitly named by the Merge raw reject "
            "cause/evidence, followed by undirected transitive predecessor/successor "
            "closure over Full accepted same-day DAG edges"
        ),
        "closure_evidence": {
            "merge_direct": direct_evidence,
            "full_event_edges": dag_evidence,
        },
        "candidate_set_payload_sha256": candidate_set[
            "candidate_set_payload_sha256"
        ],
        "candidate_placement_count": total_candidates,
        "cartesian_combination_count": combination_count,
        "candidate_count_by_block": {
            str(block["block_id"]): block["candidate_count"]
            for block in candidate_blocks
        },
        "restricted_subproblem_scope": (
            "The exact result applies only to this retained block set and its "
            "frozen finite candidate set, not to the original full instance."
        ),
    }
    case["case_payload_sha256"] = canonical_sha256(case)
    return case, candidate_set
