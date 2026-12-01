"""Repair-stage snapshots borrowing one persistent, changing Full M2 field."""

from __future__ import annotations

from storm_core.reference import ReferenceEvaluator
from storm_search.g7_adapter import from_logical_state, to_proposal
from storm_search_g10e.model import DeltaPredicateResult
from storm_search_g10e.planner import validate_g10e_context
from storm_search_g10e.screening import CandidateDeltaPredicate
from storm_search_g10h.context import ResidentRowIndex, _rows_from_cells
from storm_search_g10h.model import canonical_sha256


class LiveFullPredicate:
    """Use the live occupancy field for Full; Merge remains candidate-local.

    A Full-feasible resident schedule need not be Merge feasible. Therefore
    Merge screening must not reject a candidate for unrelated resident pairs.
    """

    def __init__(self, context):
        self.context = context
        self.merge = CandidateDeltaPredicate(
            mask_factory=context.masks, state=context.incumbent
        )
        self.full_requests = 0
        self.full_passes = 0

    def evaluate(self, representation, candidate):
        self.context.assert_hot_intact()
        if representation == "merge":
            return self.merge.evaluate("merge", candidate)
        if representation != "full":
            raise ValueError("unknown representation")
        self.full_requests += 1
        result = self.context.m2.evaluate(
            self.context.logical_state, to_proposal(candidate)
        )
        self.full_passes += int(result.accepted)
        self.context.assert_hot_intact()
        return DeltaPredicateResult(result.accepted, result.reject_code)

    def cross_layer_witness(self, candidate):
        self.context.assert_hot_intact()
        return self.merge.cross_layer_witness(candidate)


class _ReferenceAtStage:
    def __init__(self, context):
        self.context = context

    def evaluate_selected(self, proposal):
        self.context.assert_hot_intact()
        result = self.context.owner.reference.evaluate(
            self.context.logical_state, proposal
        )
        self.context.assert_hot_intact()
        return result


class DynamicPlannerRuntime:
    """One runtime per ALNS run; immutable geometry survives state changes.

    The evaluator is borrowed, never built or rebound by the planner. Only
    local geometry is shared across stages. Every feasibility answer is tied
    to the current evaluator state and bay versions.
    """

    def __init__(self, *, problem, evaluator, run_seed):
        if evaluator.representation != "full":
            raise ValueError("the targeted planner requires a Full evaluator")
        self.problem = problem
        self.m2 = evaluator
        self.masks = evaluator.masks
        self.run_seed = run_seed
        validate_g10e_context(problem=problem, mask_factory=self.masks)
        import json
        self.reference = ReferenceEvaluator(
            json.loads(self.masks.problem_canonical_bytes),
            "full", mask_factory=self.masks,
        )
        self._local = {}
        self._resident = {}
        self._evaluator_id = id(evaluator)
        self._mask_id = id(self.masks)
        self.stats = {
            "stages": 0, "local_row_builds": 0, "local_row_hits": 0,
            "resident_row_builds": 0, "resident_row_hits": 0,
        }

    def local_rows(self, block_id, orientation):
        key = (block_id, orientation)
        if key in self._local:
            self.stats["local_row_hits"] += 1
            return self._local[key], False
        rows = tuple(
            _rows_from_cells(layer, global_u=False)
            for layer in self.masks.local(*key).full
        )
        self._local[key] = rows
        self.stats["local_row_builds"] += 1
        return rows, True

    def resident_rows(self, assignment):
        # Dates affect which residents are selected, but not placed geometry.
        key = (assignment.block_id, assignment.orientation_index,
               assignment.x, assignment.y)
        if key in self._resident:
            self.stats["resident_row_hits"] += 1
            layers = self._resident[key]
        else:
            layers = tuple(
                _rows_from_cells(layer, global_u=True)
                for layer in self.masks.for_assignment("full", assignment)
            )
            self._resident[key] = layers
            self.stats["resident_row_builds"] += 1
        return ResidentRowIndex(assignment, layers)

    def stage(self, *, iteration, operator_pair, repair_stage):
        self.stats["stages"] += 1
        return DynamicStageContext(
            self, iteration=iteration, operator_pair=operator_pair,
            repair_stage=repair_stage,
        )


class DynamicStageContext:
    def __init__(self, owner, *, iteration, operator_pair, repair_stage):
        self.owner = owner
        self.problem = owner.problem
        self.m2 = owner.m2
        self.masks = owner.masks
        self.logical_state = self.m2.state
        self.incumbent = from_logical_state(self.logical_state)
        self.versions = self.m2.bay_versions
        self.run_seed = owner.run_seed
        self.iteration = iteration
        self.operator_pair = operator_pair
        self.repair_stage = repair_stage
        self.resident_state_sha256 = self.logical_state.digest()
        self.canonical_sha256 = canonical_sha256({
            "protocol": "storm-dynamic-layer-repair-v1",
            "problem": self.problem.instance_sha256,
            "evaluator_context": self.m2.context_sha256,
            "state": self.resident_state_sha256,
            "bay_versions": self.versions,
            "seed": self.run_seed, "iteration": iteration,
            "operator_pair": operator_pair, "repair_stage": repair_stage,
        })
        self.resident_rows = tuple(owner.resident_rows(a) for a in self.incumbent)
        self.delta = LiveFullPredicate(self)
        self.reference = _ReferenceAtStage(self)
        self.assert_hot_intact()

    def local_rows(self, block_id, orientation):
        self.assert_hot_intact()
        return self.owner.local_rows(block_id, orientation)

    def assert_hot_intact(self):
        if (id(self.m2) != self.owner._evaluator_id
                or id(self.masks) != self.owner._mask_id
                or self.m2.masks is not self.masks):
            raise ValueError("planner evaluator or mask catalog was replaced")
        if self.m2.state is not self.logical_state or self.m2.bay_versions != self.versions:
            raise ValueError("stale repair stage: live occupancy changed")
