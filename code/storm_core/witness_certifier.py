"""Independent raw-polygon certificates for G4 strict witnesses.

This module deliberately does not import the production mask catalog,
Reference evaluator, M2 evaluator, or same-day graph implementation.  It
rasterizes the input polygons with the audit clipping path and emits direct
collision or event-DAG evidence.
"""

from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
import heapq
import json
import struct

from audit_raster_shapes import as_fraction, normalize_rings, rasterize_clip

from .contract import LogicalAssignment, LogicalState, Proposal


CERTIFIER_VERSION = "raw_polygon_dag_v2"
Cell = tuple[int, int]
BandMask = frozenset[Cell]


def _hash_json(value) -> str:
    return sha256(
        json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode(
            "ascii"
        )
    ).hexdigest()


def _state_mask_digest(
    assignments: tuple[LogicalAssignment, ...],
    shifted: dict[int, tuple[BandMask, ...]],
) -> str:
    digest = sha256(b"storm-g4-raw-mask-state-v1\0")
    digest.update(struct.pack(">Q", len(assignments)))
    for assignment in assignments:
        digest.update(struct.pack(">q", assignment.block_id))
        bands = shifted[assignment.block_id]
        digest.update(struct.pack(">Q", len(bands)))
        for band_index, mask in enumerate(bands):
            digest.update(struct.pack(">QQ", band_index, len(mask)))
            for u, v in sorted(mask):
                digest.update(struct.pack(">qq", u, v))
    return digest.hexdigest()


def _first_intersection(first: BandMask, second: BandMask) -> Cell | None:
    smaller, larger = (first, second) if len(first) <= len(second) else (second, first)
    matches = [cell for cell in smaller if cell in larger]
    return min(matches) if matches else None


def _canonical_directed_cycle(
    nodes: tuple[int, ...], edges: set[tuple[int, int]]
) -> list[int]:
    """Extract one deterministic directed cycle and repeat its start node.

    Kahn's algorithm can leave acyclic nodes downstream of a cycle in its
    unresolved set.  A sorted depth-first search therefore examines the
    residual directed graph explicitly.  The returned cycle is rotated to
    start at its smallest block ID; its direction is unchanged.
    """

    node_set = set(nodes)
    outgoing = {
        node: tuple(
            sorted(
                target
                for source, target in edges
                if source == node and target in node_set
            )
        )
        for node in nodes
    }
    colour = {node: 0 for node in nodes}
    stack: list[int] = []
    stack_index: dict[int, int] = {}

    def visit(source: int) -> list[int] | None:
        colour[source] = 1
        stack_index[source] = len(stack)
        stack.append(source)
        for target in outgoing[source]:
            if colour[target] == 0:
                found = visit(target)
                if found is not None:
                    return found
            elif colour[target] == 1:
                return stack[stack_index[target] :] + [target]
        stack.pop()
        stack_index.pop(source)
        colour[source] = 2
        return None

    for source in sorted(nodes):
        if colour[source] != 0:
            continue
        cycle = visit(source)
        if cycle is None:
            continue
        core = cycle[:-1]
        start = min(range(len(core)), key=lambda index: core[index])
        rotated = core[start:] + core[:start]
        return rotated + [rotated[0]]
    raise AssertionError("Kahn residual does not contain a directed cycle")


class RawPolygonWitnessCertifier:
    """Independent scalar raster and explicit-DAG certifier."""

    def __init__(self, problem: dict, representation: str, cells_per_meter: int = 2):
        if representation not in ("full", "merge"):
            raise ValueError("representation must be full or merge")
        if cells_per_meter != 2:
            raise ValueError("the frozen raster uses R=2")
        canonical = json.dumps(
            problem, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        ).encode("ascii")
        self.problem = json.loads(canonical.decode("ascii"))
        self.representation = representation
        self.r = cells_per_meter
        self.problem_sha256 = sha256(canonical).hexdigest()
        self.full_band_count = max(
            len(orientation["layers"])
            for block in self.problem["blocks"]
            for orientation in block["shape"]
        )
        self.context_sha256 = _hash_json(
            {
                "certifier": CERTIFIER_VERSION,
                "problem_sha256": self.problem_sha256,
                "representation": representation,
                "cells_per_meter": cells_per_meter,
                "cell_rule": "positive_intersection_area_scalar_clipping",
                "merge_rule": "cellwise_or_above_base",
            }
        )

    def _local_masks(self, assignment: LogicalAssignment) -> tuple[BandMask, ...]:
        orientation = self.problem["blocks"][assignment.block_id]["shape"][
            assignment.orientation_index
        ]
        layers = orientation["layers"]
        reference = (as_fraction(layers[0][0][0]), as_fraction(layers[0][0][1]))
        full: list[BandMask] = []
        for layer in layers:
            floating, exact = normalize_rings(layer, reference)
            full.append(rasterize_clip(floating, exact, self.r))
        if self.representation == "full":
            return tuple(full) + (frozenset(),) * (self.full_band_count - len(full))
        upper = frozenset().union(*full[1:]) if len(full) > 1 else frozenset()
        return (full[0], upper) if self.full_band_count > 1 else (full[0],)

    def _shifted(self, assignment: LogicalAssignment) -> tuple[BandMask, ...]:
        du, dv = assignment.x * self.r, assignment.y * self.r
        return tuple(
            frozenset((u + du, v + dv) for u, v in band)
            for band in self._local_masks(assignment)
        )

    def _nonspatial_code(self, assignment: LogicalAssignment) -> str | None:
        if not (0 <= assignment.block_id < len(self.problem["blocks"])):
            return "INVALID_BLOCK"
        if not (0 <= assignment.bay_id < len(self.problem["bays"])):
            return "INVALID_BAY"
        block = self.problem["blocks"][assignment.block_id]
        if not (0 <= assignment.orientation_index < len(block["shape"])):
            return "INVALID_ORIENTATION"
        if assignment.entry < int(block["release_time"]):
            return "RELEASE_DATE"
        if assignment.exit - assignment.entry < int(block["processing_time"]):
            return "PROCESSING_TIME"
        return None

    def _outside_evidence(
        self,
        assignment: LogicalAssignment,
        masks: tuple[BandMask, ...],
    ) -> dict | None:
        bay = self.problem["bays"][assignment.bay_id]
        width = int(bay["width"]) * self.r
        height = int(bay["height"]) * self.r
        outside = [
            (band_index, u, v)
            for band_index, band in enumerate(masks)
            for u, v in band
            if not (0 <= u < width and 0 <= v < height)
        ]
        if not outside:
            return None
        band_index, u, v = min(outside)
        return {
            "kind": "C0_OUTSIDE_CELL",
            "block_id": assignment.block_id,
            "band_index": band_index,
            "cell": [u, v],
            "bay_shape_cells": [width, height],
        }

    @staticmethod
    def _overlap_evidence(
        left: LogicalAssignment,
        right: LogicalAssignment,
        shifted: dict[int, tuple[BandMask, ...]],
    ) -> dict | None:
        if left.bay_id != right.bay_id:
            return None
        if left.entry >= right.exit or right.entry >= left.exit:
            return None
        for band_index, (first, second) in enumerate(
            zip(shifted[left.block_id], shifted[right.block_id], strict=True)
        ):
            cell = _first_intersection(first, second)
            if cell is not None:
                return {
                    "kind": "C1_COLLISION_CELL",
                    "left_block_id": left.block_id,
                    "right_block_id": right.block_id,
                    "band_index": band_index,
                    "cell": list(cell),
                }
        return None

    @staticmethod
    def _blocker_evidence(
        moving_id: int,
        resident_id: int,
        shifted: dict[int, tuple[BandMask, ...]],
    ) -> dict | None:
        moving = shifted[moving_id]
        resident = shifted[resident_id]
        if len(moving) != len(resident):
            raise AssertionError("raw masks do not share a band count")
        for moving_band in range(len(moving)):
            for resident_band in range(moving_band, len(resident)):
                cell = _first_intersection(
                    moving[moving_band], resident[resident_band]
                )
                if cell is not None:
                    return {
                        "moving_block_id": moving_id,
                        "resident_block_id": resident_id,
                        "moving_band": moving_band,
                        "resident_band": resident_band,
                        "cell": list(cell),
                    }
        return None

    def _event_group(
        self,
        movers: tuple[int, ...],
        survivors: tuple[int, ...],
        shifted: dict[int, tuple[BandMask, ...]],
        kind: str,
    ) -> dict:
        survivor_evidence = [
            evidence
            for moving_id in movers
            for resident_id in survivors
            if (
                evidence := self._blocker_evidence(
                    moving_id, resident_id, shifted
                )
            )
            is not None
        ]
        if survivor_evidence:
            return {
                "feasible": False,
                "order": [],
                "edges": [],
                "edge_evidence": [],
                "survivor_blockers": survivor_evidence,
                "unresolved_nodes": [],
                "directed_cycle": [],
                "cycle_edge_evidence": [],
            }
        edges: set[tuple[int, int]] = set()
        edge_evidence: list[dict] = []
        for moving_id in movers:
            for resident_id in movers:
                if moving_id == resident_id:
                    continue
                evidence = self._blocker_evidence(moving_id, resident_id, shifted)
                if evidence is None:
                    continue
                edge = (
                    (resident_id, moving_id)
                    if kind == "exit"
                    else (moving_id, resident_id)
                )
                if edge not in edges:
                    edges.add(edge)
                    edge_evidence.append({"edge": list(edge), "blocker": evidence})
        outgoing = {block_id: [] for block_id in movers}
        indegree = {block_id: 0 for block_id in movers}
        for source, target in sorted(edges):
            outgoing[source].append(target)
            indegree[target] += 1
        ready = [block_id for block_id in movers if indegree[block_id] == 0]
        heapq.heapify(ready)
        order: list[int] = []
        while ready:
            source = heapq.heappop(ready)
            order.append(source)
            for target in sorted(outgoing[source]):
                indegree[target] -= 1
                if indegree[target] == 0:
                    heapq.heappush(ready, target)
        unresolved = sorted(
            block_id for block_id, degree in indegree.items() if degree > 0
        )
        directed_cycle = (
            _canonical_directed_cycle(tuple(unresolved), edges) if unresolved else []
        )
        evidence_by_edge = {
            tuple(item["edge"]): item for item in edge_evidence
        }
        cycle_edge_evidence = [
            evidence_by_edge[(source, target)]
            for source, target in zip(
                directed_cycle[:-1], directed_cycle[1:], strict=True
            )
        ]
        return {
            "feasible": not unresolved,
            "order": order if not unresolved else [],
            "edges": [list(edge) for edge in sorted(edges)],
            "edge_evidence": sorted(
                edge_evidence, key=lambda item: tuple(item["edge"])
            ),
            "survivor_blockers": [],
            "unresolved_nodes": unresolved,
            "directed_cycle": directed_cycle,
            "cycle_edge_evidence": cycle_edge_evidence,
        }

    @staticmethod
    def _operations(assignments: tuple[LogicalAssignment, ...]):
        operations = defaultdict(lambda: {"exit": [], "entry": []})
        for assignment in assignments:
            operations[(assignment.exit, assignment.bay_id)]["exit"].append(
                assignment.block_id
            )
            operations[(assignment.entry, assignment.bay_id)]["entry"].append(
                assignment.block_id
            )
        return operations

    def _event_certificates(
        self,
        assignments: tuple[LogicalAssignment, ...],
        shifted: dict[int, tuple[BandMask, ...]],
    ) -> dict[tuple[int, int, str], dict]:
        operations = self._operations(assignments)
        results = {}
        for date, bay_id in sorted(operations):
            for kind in ("exit", "entry"):
                movers = tuple(sorted(operations[(date, bay_id)][kind]))
                if not movers:
                    continue
                survivors = tuple(
                    sorted(
                        assignment.block_id
                        for assignment in assignments
                        if assignment.bay_id == bay_id
                        and assignment.entry < date < assignment.exit
                    )
                )
                result = self._event_group(movers, survivors, shifted, kind)
                result.update(
                    {
                        "date": date,
                        "bay_id": bay_id,
                        "kind": kind.upper(),
                        "movers": list(movers),
                        "survivors": list(survivors),
                    }
                )
                results[(date, bay_id, kind)] = result
        return results

    def certify_state(self, state: LogicalState) -> dict:
        assignments = state.assignments
        for assignment in assignments:
            code = self._nonspatial_code(assignment)
            if code is not None:
                return {
                    "feasible": False,
                    "reject_code": code,
                    "cause": {"kind": "NONSPATIAL", "block_id": assignment.block_id},
                }
        shifted = {
            assignment.block_id: self._shifted(assignment)
            for assignment in assignments
        }
        mask_sha256 = _state_mask_digest(assignments, shifted)
        for assignment in assignments:
            cause = self._outside_evidence(assignment, shifted[assignment.block_id])
            if cause is not None:
                return {
                    "feasible": False,
                    "reject_code": "C0_OUTSIDE_BAY",
                    "cause": cause,
                    "raw_polygon_mask_sha256": mask_sha256,
                }
        for index, left in enumerate(assignments):
            for right in assignments[index + 1 :]:
                cause = self._overlap_evidence(left, right, shifted)
                if cause is not None:
                    return {
                        "feasible": False,
                        "reject_code": "C1_OVERLAP",
                        "cause": cause,
                        "raw_polygon_mask_sha256": mask_sha256,
                    }
        groups = self._event_certificates(assignments, shifted)
        for key in sorted(groups, key=lambda x: (x[0], 0 if x[2] == "exit" else 1, x[1])):
            if not groups[key]["feasible"]:
                return {
                    "feasible": False,
                    "reject_code": "C2_BASE_EVENT",
                    "cause": groups[key],
                    "event_groups": list(groups.values()),
                    "raw_polygon_mask_sha256": mask_sha256,
                }
        return {
            "feasible": True,
            "reject_code": None,
            "cause": None,
            "event_groups": list(groups.values()),
            "raw_polygon_mask_sha256": mask_sha256,
        }

    def certify(self, state: LogicalState, proposal: Proposal) -> dict:
        base = self.certify_state(state)
        if not base["feasible"]:
            raise ValueError("raw-polygon certifier received an infeasible base")
        if state.get(proposal.block_id) is not None:
            raise ValueError("proposal block is already present")
        candidate = proposal.to_assignment()
        code = self._nonspatial_code(candidate)
        if code is not None:
            raise ValueError(f"proposal failed nonspatial precheck: {code}")
        proposed = state.with_assignment(candidate)
        assignments = proposed.assignments
        shifted = {
            assignment.block_id: self._shifted(assignment)
            for assignment in assignments
        }
        mask_sha256 = _state_mask_digest(assignments, shifted)
        cause = self._outside_evidence(candidate, shifted[candidate.block_id])
        if cause is not None:
            return self._result(False, "C0_OUTSIDE_BAY", cause, base, mask_sha256)
        for resident in state.assignments:
            cause = self._overlap_evidence(resident, candidate, shifted)
            if cause is not None:
                return self._result(False, "C1_OVERLAP", cause, base, mask_sha256)

        operations = self._operations(assignments)
        for (date, bay_id), groups in sorted(operations.items()):
            if bay_id != candidate.bay_id or not (candidate.entry < date < candidate.exit):
                continue
            for kind in ("exit", "entry"):
                for moving_id in sorted(groups[kind]):
                    evidence = self._blocker_evidence(
                        moving_id, candidate.block_id, shifted
                    )
                    if evidence is not None:
                        return self._result(
                            False,
                            "C2_MID_EVENT_BLOCKED",
                            {
                                "kind": "C2_MID_EVENT_BLOCKER",
                                "date": date,
                                "bay_id": bay_id,
                                "event_kind": kind.upper(),
                                "blocker": evidence,
                            },
                            base,
                            mask_sha256,
                        )

        event_groups = self._event_certificates(assignments, shifted)
        for kind, label, date in (
            ("exit", "EXIT", candidate.exit),
            ("entry", "ENTRY", candidate.entry),
        ):
            group = event_groups[(date, candidate.bay_id, kind)]
            if not group["feasible"]:
                suffix = "SURVIVOR_BLOCKED" if group["survivor_blockers"] else "CYCLE"
                return self._result(
                    False,
                    f"C2_{label}_{suffix}",
                    group,
                    base,
                    mask_sha256,
                    event_groups,
                )
        unexpected = [group for group in event_groups.values() if not group["feasible"]]
        if unexpected:
            raise AssertionError("proposal created an unclassified nonendpoint event failure")
        orders = [
            {
                "date": date,
                "bay_id": bay_id,
                "kind": kind.upper(),
                "block_ids": event_groups[(date, bay_id, kind)]["order"],
            }
            for date, bay_id, kind in sorted(
                event_groups, key=lambda x: (x[0], 0 if x[2] == "exit" else 1, x[1])
            )
        ]
        return {
            "accepted": True,
            "reject_code": None,
            "orders": orders,
            "post_state_sha256": proposed.digest(),
            "cause": None,
            "event_groups": list(event_groups.values()),
            "common_base": base,
            "raw_polygon_mask_sha256": mask_sha256,
            "certifier_version": CERTIFIER_VERSION,
            "context_sha256": self.context_sha256,
        }

    def _result(
        self,
        accepted: bool,
        reject_code: str,
        cause: dict,
        base: dict,
        mask_sha256: str,
        event_groups: dict | None = None,
    ) -> dict:
        return {
            "accepted": accepted,
            "reject_code": reject_code,
            "orders": [],
            "post_state_sha256": None,
            "cause": cause,
            "event_groups": list((event_groups or {}).values()),
            "common_base": base,
            "raw_polygon_mask_sha256": mask_sha256,
            "certifier_version": CERTIFIER_VERSION,
            "context_sha256": self.context_sha256,
        }

