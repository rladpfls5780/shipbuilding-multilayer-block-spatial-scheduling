"""Candidate-pool integration for the G10E screened T/N plan."""

from __future__ import annotations

from typing import Sequence

from storm_core.masks import MaskFactory
from storm_search.candidates import materialize_candidate_pool
from storm_search.model import Assignment, Clock, SearchProblem

from .audit import G10EQueryGuard
from .model import (
    G10ECandidate,
    G10ECandidatePool,
    G10EPolicy,
    ScreenedPairPlan,
    ScreenedPlanStats,
)
from .planner import build_screened_pair_plan, validate_g10e_context
from .settings import G10ECandidateSettings, validate_g10e_policy


def _empty_plan(block_id: int, settings: G10ECandidateSettings) -> ScreenedPairPlan:
    stats = ScreenedPlanStats(
        requested_slots=settings.augmentation_slots,
        materialized_slots=0,
        core_parent_count=0,
        unique_descriptor_count=0,
        screened_parent_count=0,
        paired_parent_count=0,
        anchors_considered=0,
        full_accepted_anchors=0,
        targeted_anchor_count=0,
        shared_anchor_count=0,
        screen_full_queries=0,
        screen_candidate_merge_queries=0,
        selected_reference_recheck_queries=0,
        selected_m2_recheck_queries=0,
        stopped_by_deadline=True,
        stopped_by_query_budget=False,
    )
    return ScreenedPairPlan.build(
        block_id=block_id,
        slots=(),
        descriptor_records=(),
        complete=False,
        stats=stats,
    )


def materialize_g10e_candidate_pool(
    *,
    problem: SearchProblem,
    incumbent: Sequence[Assignment],
    original: Assignment,
    settings: G10ECandidateSettings,
    candidate_policy: G10EPolicy | str,
    mask_factory: MaskFactory,
    run_seed: int,
    iteration: int,
    operator_pair: str,
    repair_stage: int,
    deadline_ns: int,
    clock: Clock,
    query_guard: G10EQueryGuard | None = None,
) -> G10ECandidatePool:
    """Materialize the frozen core, common T/N plan, then choose one arm."""

    policy = validate_g10e_policy(candidate_policy)
    validate_g10e_context(problem=problem, mask_factory=mask_factory)
    core = materialize_candidate_pool(
        problem=problem,
        incumbent=incumbent,
        original=original,
        settings=settings.base,
        run_seed=run_seed,
        iteration=iteration,
        operator_pair=operator_pair,
        repair_stage=repair_stage,
        deadline_ns=deadline_ns,
        clock=clock,
    )
    core_records = tuple(
        G10ECandidate(
            assignment=item.assignment,
            rank_group=1,
            tie_priority=0,
            origin="core",
            source=item.stream,
        )
        for item in core.candidates
    )
    if not core.complete:
        plan = _empty_plan(original.block_id, settings)
        return G10ECandidatePool.build(
            block_id=original.block_id,
            candidates=core_records,
            complete=False,
            raw_draws=core.raw_draws,
            core_sha256=core.canonical_sha256,
            matched_plan=plan,
        )
    plan = build_screened_pair_plan(
        problem=problem,
        incumbent=incumbent,
        core_candidates=core.candidates,
        mask_factory=mask_factory,
        run_seed=run_seed,
        iteration=iteration,
        operator_pair=operator_pair,
        repair_stage=repair_stage,
        block_id=original.block_id,
        requested_slots=settings.augmentation_slots,
        deadline_ns=deadline_ns,
        clock=clock,
        query_guard=query_guard,
    )
    augmentation = tuple(
        G10ECandidate(
            assignment=(
                slot.targeted_assignment
                if policy == "targeted"
                else slot.shared_assignment
            ),
            rank_group=0,
            tie_priority=slot.tie_priority,
            origin="augmentation",
            source=policy,
            augmentation_slot=slot.slot_id,
            matched_slot=slot,
        )
        for slot in plan.slots
    )
    pool = G10ECandidatePool.build(
        block_id=original.block_id,
        candidates=(*core_records, *augmentation),
        complete=plan.complete,
        raw_draws=core.raw_draws + plan.stats.anchors_considered,
        core_sha256=core.canonical_sha256,
        matched_plan=plan,
    )
    if pool.complete and clock() > deadline_ns:
        late_stats = ScreenedPlanStats(
            requested_slots=plan.stats.requested_slots,
            materialized_slots=plan.stats.materialized_slots,
            core_parent_count=plan.stats.core_parent_count,
            unique_descriptor_count=plan.stats.unique_descriptor_count,
            screened_parent_count=plan.stats.screened_parent_count,
            paired_parent_count=plan.stats.paired_parent_count,
            anchors_considered=plan.stats.anchors_considered,
            full_accepted_anchors=plan.stats.full_accepted_anchors,
            targeted_anchor_count=plan.stats.targeted_anchor_count,
            shared_anchor_count=plan.stats.shared_anchor_count,
            screen_full_queries=plan.stats.screen_full_queries,
            screen_candidate_merge_queries=(
                plan.stats.screen_candidate_merge_queries
            ),
            selected_reference_recheck_queries=(
                plan.stats.selected_reference_recheck_queries
            ),
            selected_m2_recheck_queries=plan.stats.selected_m2_recheck_queries,
            stopped_by_deadline=True,
            stopped_by_query_budget=plan.stats.stopped_by_query_budget,
        )
        late_plan = ScreenedPairPlan.build(
            block_id=plan.block_id,
            slots=plan.slots,
            descriptor_records=plan.descriptor_records,
            complete=False,
            stats=late_stats,
        )
        return G10ECandidatePool.build(
            block_id=original.block_id,
            candidates=pool.candidates,
            complete=False,
            raw_draws=pool.raw_draws,
            core_sha256=pool.core_sha256,
            matched_plan=late_plan,
        )
    return pool


__all__ = ["materialize_g10e_candidate_pool"]
