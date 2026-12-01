"""Exact layer-aware pairing using persistent M2 throughout Full screening."""

from dataclasses import dataclass, replace

from storm_search_g10h.context import G10HDescriptorView
from storm_search_g10h.model import canonical_sha256
from storm_search_g10h.planner import _Planner as RowPlanner


class LiveRowPlanner(RowPlanner):
    """Preserve exact T enumeration and unbiased lazy shared-anchor sampling."""

    def _screen_targeted(self, candidates):
        result = super()._screen_targeted(candidates)
        self._empty_t_proved = result[1] and not result[0]
        return result

    def _c0_domain(self):
        # N is undefined unless T exists. No RNG is consumed in this branch.
        if getattr(self, "_empty_t_proved", False):
            return [], canonical_sha256([]), self.work.checkpoint()
        return super()._c0_domain()


def build_live_pair_plan(*, context, parent, core_sha256, exclusions,
                         earlier_slot_chain=(), deadline_ns, clock,
                         query_guard=None):
    view = G10HDescriptorView.build(
        context=context, parent=parent, core_sha256=core_sha256,
        excluded_assignments=exclusions,
        earlier_slot_chain=earlier_slot_chain,
        source_identity="storm-dynamic-layer-repair-v1",
    )
    return LiveRowPlanner(
        context=context, descriptor_view=view, parent=parent,
        deadline_ns=deadline_ns, clock=clock, query_guard=query_guard,
    ).run()


@dataclass(frozen=True)
class DynamicPlanStats:
    requested_slots: int
    materialized_slots: int
    screened_parent_count: int
    paired_parent_count: int
    anchors_considered: int
    full_accepted_anchors: int
    targeted_anchor_count: int
    shared_anchor_count: int  # Selected shared anchors, NOT total shared space.
    stopped_by_deadline: bool
    stopped_by_query_budget: bool

    @property
    def stop_reason(self):
        return ("budget" if self.stopped_by_query_budget else
                "timeout" if self.stopped_by_deadline else None)


@dataclass(frozen=True)
class DynamicPairPlan:
    block_id: int
    slots: tuple
    descriptor_plans: tuple
    complete: bool
    stats: DynamicPlanStats
    canonical_sha256: str

    def mark_late(self):
        stats = replace(self.stats, stopped_by_deadline=True,
                        stopped_by_query_budget=False)
        return replace(self, complete=False, stats=stats,
                       canonical_sha256=canonical_sha256({
                           "late_plan": self.canonical_sha256}))
