"""Dynamic ALNS integration of persistent occupancy and exact layer repair.

This is a new development protocol, not a byte-identical G10M timing replay.
It retains G10E's repair, acceptance and executed/retained work accounting.
"""

from dataclasses import asdict

from storm_search.candidates import materialize_candidate_pool
from storm_search.engine import AdapterContractError
from storm_search.model import canonical_assignments
from storm_search_g10e.audit import QueryStop
from storm_search_g10e.engine import G10EALNSEngine, _query_delta
from storm_search_g10e.model import G10ECandidate, G10ECandidatePool, ScreenedPairSlot
from storm_search_g10e.planner import _rng
from storm_search_g10h.model import canonical_sha256

from .context import DynamicPlannerRuntime
from .planner import DynamicPairPlan, DynamicPlanStats, build_live_pair_plan


class DynamicLayerALNSEngine(G10EALNSEngine):
    """Full representation pilot; share the adapter's exact live M2 object.

    Merge runs require a separately specified Full screening sidecar. Reject
    them explicitly here instead of silently comparing different algorithms.
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if self.adapter.representation != "full":
            raise ValueError("dynamic pilot currently supports Full targeted/shared arms")
        self.runtime = DynamicPlannerRuntime(
            problem=self.problem, evaluator=self.adapter.evaluator,
            run_seed=self.run_seed,
        )
        self.stage_records = []
        self._last_restored_checkpoint = None

    def _rollback(self, checkpoint, audit):
        # Frozen G10E's incomplete-repair error rolls back before its outer
        # cleanup runs. Keep adapter capabilities single-use, while making
        # that exact engine cleanup repetition harmless only in restored state.
        if checkpoint is self._last_restored_checkpoint:
            if self.adapter.evaluator.state != checkpoint.state:
                raise AdapterContractError("repeated cleanup after state changed")
            return
        super()._rollback(checkpoint, audit)
        self._last_restored_checkpoint = checkpoint

    def _pool_g10e(self, *, incumbent, original, pair_label, repair_stage,
                   iteration, deadline_ns, guard, plan_ledger):
        before = guard.ledger.snapshot().executed
        try:
            pool = self._materialize(
                incumbent=incumbent, original=original, pair_label=pair_label,
                repair_stage=repair_stage, iteration=iteration,
                deadline_ns=deadline_ns, guard=guard,
            )
        except QueryStop as stop:
            after = guard.ledger.snapshot().executed
            plan_ledger.record_aborted_materialization(_query_delta(before, after))
            return stop.reason, None
        after = guard.ledger.snapshot().executed
        plan_ledger.record_pool(pool, _query_delta(before, after))
        if not pool.complete:
            return self._incomplete_reason(pool, guard), pool
        return "ok", pool

    def _materialize(self, *, incumbent, original, pair_label, repair_stage,
                     iteration, deadline_ns, guard):
        if canonical_assignments(incumbent) != self.adapter.state:
            raise AdapterContractError("repair incumbent differs from live M2")
        core = materialize_candidate_pool(
            problem=self.problem, incumbent=incumbent, original=original,
            settings=self.g10e_settings.base, run_seed=self.run_seed,
            iteration=iteration, operator_pair=pair_label, repair_stage=repair_stage,
            deadline_ns=deadline_ns, clock=self.clock,
        )
        core_records = tuple(G10ECandidate(
            assignment=c.assignment, rank_group=1, tie_priority=0,
            origin="core", source=c.stream,
        ) for c in core.candidates)
        slots, plans = [], []
        grouped = {}
        for i, c in enumerate(core.candidates):
            a = c.assignment
            grouped.setdefault((a.block_id, a.bay_id, a.orientation_index,
                                a.entry, a.exit), (i, a))
        parents = tuple(grouped[k] for k in sorted(grouped))
        stopped_time = not core.complete
        stopped_budget = False
        requests = passes = 0
        stage = None
        cache_before = self.runtime.m2.cache_stats
        if core.complete:
            stage = self.runtime.stage(iteration=iteration, operator_pair=pair_label,
                                       repair_stage=repair_stage)
            order_rng = _rng(problem=self.problem, run_seed=self.run_seed,
                             purpose="dynamic_parent_order", iteration=iteration,
                             operator_pair=pair_label, repair_stage=repair_stage,
                             block_id=original.block_id)
            exclusions = [c.assignment for c in core.candidates]
            chain = []
            for idx in order_rng.permutation(len(parents)):
                if len(slots) >= self.g10e_settings.augmentation_slots:
                    break
                if self.clock() >= deadline_ns:
                    stopped_time = True
                    break
                core_index, parent = parents[int(idx)]
                plan = build_live_pair_plan(
                    context=stage, parent=parent, core_sha256=core.canonical_sha256,
                    exclusions=exclusions, earlier_slot_chain=chain,
                    deadline_ns=deadline_ns, clock=self.clock, query_guard=guard,
                )
                plans.append(plan)
                if not plan.complete:
                    stopped_budget = plan.stats.stopped_by_query_budget
                    stopped_time = not stopped_budget
                    break
                if plan.pair is None:
                    continue
                p = plan.pair
                slots.append(ScreenedPairSlot(
                    len(slots), core_index, parent, p.targeted_assignment,
                    p.shared_assignment, p.witness,
                ))
                exclusions.extend((p.targeted_assignment, p.shared_assignment))
                chain.append(plan.canonical_sha256)
            stage.assert_hot_intact()
            requests, passes = stage.delta.full_requests, stage.delta.full_passes
        if slots:
            tie_rng = _rng(problem=self.problem, run_seed=self.run_seed,
                           purpose="dynamic_pair_ties", iteration=iteration,
                           operator_pair=pair_label, repair_stage=repair_stage,
                           block_id=original.block_id)
            priorities = {int(i): rank for rank, i in enumerate(tie_rng.permutation(len(slots)))}
            slots = [s.with_priority(priorities[s.slot_id]) for s in slots]
        if not stopped_budget and self.clock() > deadline_ns:
            stopped_time = True
        stats = DynamicPlanStats(
            requested_slots=self.g10e_settings.augmentation_slots,
            materialized_slots=len(slots),
            screened_parent_count=sum(p.complete for p in plans),
            paired_parent_count=sum(p.pair is not None for p in plans),
            anchors_considered=requests, full_accepted_anchors=passes,
            targeted_anchor_count=sum(p.stats.targeted_anchor_count for p in plans),
            shared_anchor_count=sum(p.pair is not None for p in plans),
            stopped_by_deadline=stopped_time, stopped_by_query_budget=stopped_budget,
        )
        matched = DynamicPairPlan(
            original.block_id, tuple(slots), tuple(plans),
            not stopped_time and not stopped_budget, stats,
            canonical_sha256({"protocol": "storm-dynamic-layer-repair-v1",
                              "plans": [p.canonical_sha256 for p in plans],
                              "slots": [s.canonical_record() for s in slots],
                              "stats": asdict(stats)}),
        )
        augmentation = tuple(G10ECandidate(
            assignment=s.targeted_assignment if self.candidate_policy == "targeted" else s.shared_assignment,
            rank_group=0, tie_priority=s.tie_priority, origin="augmentation",
            source=self.candidate_policy, augmentation_slot=s.slot_id, matched_slot=s,
        ) for s in slots)
        pool = G10ECandidatePool.build(
            block_id=original.block_id, candidates=(*core_records, *augmentation),
            complete=matched.complete, raw_draws=core.raw_draws + requests,
            core_sha256=core.canonical_sha256, matched_plan=matched,
        )
        self.stage_records.append({
            "iteration": iteration, "repair_stage": repair_stage,
            "block_id": original.block_id,
            "state_sha256": stage.resident_state_sha256 if stage else None,
            "bay_versions": list(stage.versions) if stage else None,
            "borrowed_live_evaluator": self.runtime.m2 is self.adapter.evaluator,
            "full_screen_requests": requests,
            "cache_delta": {k: self.runtime.m2.cache_stats[k] - v for k, v in cache_before.items()},
            "plan_sha256": matched.canonical_sha256,
            "complete": matched.complete,
        })
        if pool.complete and self.clock() > deadline_ns:
            from dataclasses import replace
            pool = replace(pool, complete=False, matched_plan=matched.mark_late())
            self.stage_records[-1]["complete"] = False
            self.stage_records[-1]["plan_sha256"] = pool.matched_plan.canonical_sha256
        return pool
