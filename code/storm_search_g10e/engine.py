"""Transactional ALNS engine for the additive G10E paired planner.

The engine keeps executed work separate from work retained at a completed
iteration boundary.  Candidate screening, selected-pair rechecks, active
evaluation, and commit rechecks all use the same query guard.  An unfinished
iteration restores the adapter and every retained ledger while preserving the
executed-query and executed-attempt audit.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from hashlib import sha256
import json
import math
import time
from typing import Callable, Mapping, Sequence

from storm_core.masks import MaskFactory
from storm_search.engine import (
    ALNSEngine,
    AdapterContractError,
    _TimingAudit,
    destroy_size,
    sa_accept,
    select_victims,
    update_pair_weights,
)
from storm_search.model import (
    Assignment,
    CheckResult,
    Clock,
    FeasibilityAdapter,
    ObjectiveBreakdown,
    SearchCounters,
    SearchProblem,
    SearchTiming,
    canonical_assignments,
)
from storm_search.objective import official_objective

from .audit import (
    G10EQueryGuard,
    G10EQueryLedger,
    QUERY_CATEGORIES,
    QueryBreakdown,
    QueryLedgerSnapshot,
    QueryStop,
    RollbackSafeTargetedLedger,
    TargetedAuditRecord,
)
from .candidates import materialize_g10e_candidate_pool
from .model import G10ECandidate, G10ECandidatePool
from .planner import validate_g10e_context
from .settings import G10ECandidateSettings, G10EPolicy, validate_g10e_policy


def _state_sha256(assignments: Sequence[Assignment]) -> str:
    payload = [item.canonical_tuple() for item in canonical_assignments(assignments)]
    return sha256(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    ).hexdigest()


PLAN_WORK_FIELDS = (
    "plans",
    "complete_plans",
    "incomplete_plans",
    "core_candidates_materialized",
    "augmentation_candidates_materialized",
    "requested_slots",
    "materialized_slots",
    "screened_parents",
    "paired_parents",
    "anchors_considered",
    "full_accepted_anchors",
    "targeted_anchor_count",
    "shared_anchor_count",
    "incomplete_screen_full_queries",
    "incomplete_screen_candidate_merge_queries",
    "incomplete_selected_reference_recheck_queries",
    "incomplete_selected_m2_recheck_queries",
)


@dataclass(frozen=True, slots=True)
class G10EPlanWork:
    plans: int = 0
    complete_plans: int = 0
    incomplete_plans: int = 0
    core_candidates_materialized: int = 0
    augmentation_candidates_materialized: int = 0
    requested_slots: int = 0
    materialized_slots: int = 0
    screened_parents: int = 0
    paired_parents: int = 0
    anchors_considered: int = 0
    full_accepted_anchors: int = 0
    targeted_anchor_count: int = 0
    shared_anchor_count: int = 0
    incomplete_screen_full_queries: int = 0
    incomplete_screen_candidate_merge_queries: int = 0
    incomplete_selected_reference_recheck_queries: int = 0
    incomplete_selected_m2_recheck_queries: int = 0

    def __post_init__(self) -> None:
        if any(getattr(self, name) < 0 for name in PLAN_WORK_FIELDS):
            raise ValueError("plan-work counters must be nonnegative")
        if self.plans != self.complete_plans + self.incomplete_plans:
            raise ValueError("complete and incomplete plans do not sum to plans")
        if self.materialized_slots > self.requested_slots:
            raise ValueError("materialized slots exceed requested slots")
        if self.paired_parents > self.screened_parents:
            raise ValueError("paired parents exceed screened parents")
        if self.full_accepted_anchors > self.anchors_considered:
            raise ValueError("Full accepts exceed screened anchors")

    def to_record(self) -> dict[str, int]:
        return {name: getattr(self, name) for name in PLAN_WORK_FIELDS}


class _PlanWorkLedger:
    def __init__(self) -> None:
        self._executed = {name: 0 for name in PLAN_WORK_FIELDS}
        self._retained = {name: 0 for name in PLAN_WORK_FIELDS}
        self._pending: dict[str, int] | None = None

    @property
    def active(self) -> bool:
        return self._pending is not None

    def begin_iteration(self) -> None:
        if self._pending is not None:
            raise RuntimeError("a plan-work transaction is already active")
        self._pending = {name: 0 for name in PLAN_WORK_FIELDS}

    @staticmethod
    def _query_logical(delta: QueryBreakdown, category: str) -> int:
        return getattr(delta, category).logical_requests

    def _apply(self, values: Mapping[str, int]) -> None:
        if self._pending is None:
            raise RuntimeError("plan work requires an active iteration")
        for name, value in values.items():
            if name not in self._executed or type(value) is not int or value < 0:
                raise ValueError("plan-work update is malformed")
            self._executed[name] += value
            self._pending[name] += value

    def record_pool(
        self, pool: G10ECandidatePool, query_delta: QueryBreakdown
    ) -> None:
        stats = pool.plan_stats
        incomplete = not pool.complete
        values = {
            "plans": 1,
            "complete_plans": int(pool.complete),
            "incomplete_plans": int(incomplete),
            "core_candidates_materialized": sum(
                item.origin == "core" for item in pool.candidates
            ),
            "augmentation_candidates_materialized": sum(
                item.origin == "augmentation" for item in pool.candidates
            ),
            "requested_slots": stats.requested_slots,
            "materialized_slots": stats.materialized_slots,
            "screened_parents": stats.screened_parent_count,
            "paired_parents": stats.paired_parent_count,
            "anchors_considered": stats.anchors_considered,
            "full_accepted_anchors": stats.full_accepted_anchors,
            "targeted_anchor_count": stats.targeted_anchor_count,
            "shared_anchor_count": stats.shared_anchor_count,
            "incomplete_screen_full_queries": (
                self._query_logical(query_delta, "screen_full") if incomplete else 0
            ),
            "incomplete_screen_candidate_merge_queries": (
                self._query_logical(query_delta, "screen_candidate_merge")
                if incomplete
                else 0
            ),
            "incomplete_selected_reference_recheck_queries": (
                self._query_logical(query_delta, "selected_reference_recheck")
                if incomplete
                else 0
            ),
            "incomplete_selected_m2_recheck_queries": (
                self._query_logical(query_delta, "selected_m2_recheck")
                if incomplete
                else 0
            ),
        }
        self._apply(values)

    def record_aborted_materialization(self, query_delta: QueryBreakdown) -> None:
        """Count a guard stop before the materializer can return its plan."""

        self._apply(
            {
                "plans": 1,
                "incomplete_plans": 1,
                "incomplete_screen_full_queries": self._query_logical(
                    query_delta, "screen_full"
                ),
                "incomplete_screen_candidate_merge_queries": self._query_logical(
                    query_delta, "screen_candidate_merge"
                ),
                "incomplete_selected_reference_recheck_queries": self._query_logical(
                    query_delta, "selected_reference_recheck"
                ),
                "incomplete_selected_m2_recheck_queries": self._query_logical(
                    query_delta, "selected_m2_recheck"
                ),
            }
        )

    def commit_iteration(self) -> None:
        if self._pending is None:
            raise RuntimeError("no plan-work transaction is active")
        for name in PLAN_WORK_FIELDS:
            self._retained[name] += self._pending[name]
        self._pending = None

    def rollback_iteration(self) -> None:
        if self._pending is None:
            raise RuntimeError("no plan-work transaction is active")
        self._pending = None

    def snapshot(self) -> tuple[G10EPlanWork, G10EPlanWork]:
        return G10EPlanWork(**self._executed), G10EPlanWork(**self._retained)


def _query_delta(before: QueryBreakdown, after: QueryBreakdown) -> QueryBreakdown:
    values: dict[str, tuple[int, int, int]] = {}
    for category in QUERY_CATEGORIES:
        left = getattr(before, category)
        right = getattr(after, category)
        row = (
            right.logical_requests - left.logical_requests,
            right.physical_computations - left.physical_computations,
            right.cache_hits - left.cache_hits,
        )
        if min(row) < 0:
            raise AdapterContractError("query ledger moved backwards")
        values[category] = row
    return QueryBreakdown.from_mapping(values)  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True)
class G10ESetupAudit:
    start_ns: int
    base_validation_started_ns: int
    base_validation_finished_ns: int
    initial_objective_started_ns: int
    initial_objective_finished_ns: int
    search_loop_started_ns: int
    crossed_hard_deadline: bool

    def __post_init__(self) -> None:
        ordered = (
            self.start_ns,
            self.base_validation_started_ns,
            self.base_validation_finished_ns,
            self.initial_objective_started_ns,
            self.initial_objective_finished_ns,
            self.search_loop_started_ns,
        )
        if tuple(sorted(ordered)) != ordered:
            raise ValueError("setup audit timestamps are not monotone")

    def public_record(self) -> dict[str, object]:
        return {
            "start_ns": self.start_ns,
            "base_validation_started_ns": self.base_validation_started_ns,
            "base_validation_finished_ns": self.base_validation_finished_ns,
            "initial_objective_started_ns": self.initial_objective_started_ns,
            "initial_objective_finished_ns": self.initial_objective_finished_ns,
            "search_loop_started_ns": self.search_loop_started_ns,
            "crossed_hard_deadline": self.crossed_hard_deadline,
        }


@dataclass(frozen=True, slots=True)
class G10EIterationCheckpoint:
    completed_iterations: int
    retained_queries: int
    current_sha256: str
    incumbent_sha256: str
    retained_pool_hash_count: int
    retained_plan_hash_count: int
    retained_targeted_record_count: int


@dataclass(frozen=True, slots=True)
class G10EMechanismProjection:
    query_ledger: QueryLedgerSnapshot
    executed_plan_work: G10EPlanWork
    retained_plan_work: G10EPlanWork
    targeted_counts: tuple[tuple[str, int], ...]
    completed_iterations: int
    executed_pool_hash_count: int
    retained_pool_hash_count: int
    executed_plan_hash_count: int
    retained_plan_hash_count: int

    def public_record(self) -> dict[str, object]:
        return {
            "query_ledger": self.query_ledger.public_record(),
            "plan_work": {
                "executed": self.executed_plan_work.to_record(),
                "retained": self.retained_plan_work.to_record(),
            },
            "targeted_counts": dict(self.targeted_counts),
            "completed_iterations": self.completed_iterations,
            "executed_pool_hash_count": self.executed_pool_hash_count,
            "retained_pool_hash_count": self.retained_pool_hash_count,
            "executed_plan_hash_count": self.executed_plan_hash_count,
            "retained_plan_hash_count": self.retained_plan_hash_count,
        }


@dataclass(frozen=True, slots=True)
class G10ESearchResult:
    incumbent: tuple[Assignment, ...]
    incumbent_objective: ObjectiveBreakdown
    current: tuple[Assignment, ...]
    current_objective: ObjectiveBreakdown
    counters: SearchCounters
    operator_weights: tuple[float, float, float, float]
    completed_iteration_index: int
    timed_out: bool
    budget_exhausted: bool
    setup_audit: G10ESetupAudit
    timing: SearchTiming | None
    query_ledger: QueryLedgerSnapshot
    executed_plan_work: G10EPlanWork
    retained_plan_work: G10EPlanWork
    executed_pool_hashes: tuple[str, ...]
    retained_pool_hashes: tuple[str, ...]
    executed_core_pool_hashes: tuple[str, ...]
    retained_core_pool_hashes: tuple[str, ...]
    executed_plan_hashes: tuple[str, ...]
    retained_plan_hashes: tuple[str, ...]
    targeted_records: tuple[TargetedAuditRecord, ...]
    targeted_counts: tuple[tuple[str, int], ...]
    iteration_checkpoints: tuple[G10EIterationCheckpoint, ...]

    def __post_init__(self) -> None:
        if (
            self.query_ledger.retained.total_logical_requests
            > self.query_ledger.executed.total_logical_requests
        ):
            raise ValueError("retained queries exceed executed queries")
        if self.counters.feasibility_checks != (
            self.query_ledger.retained.total_logical_requests
        ):
            raise ValueError("public feasibility count differs from retained queries")
        if len(self.iteration_checkpoints) != self.counters.completed_iterations:
            raise ValueError("every completed iteration needs one checkpoint")
        if len(self.retained_pool_hashes) > len(self.executed_pool_hashes):
            raise ValueError("retained pool hashes exceed executed hashes")
        if len(self.retained_plan_hashes) > len(self.executed_plan_hashes):
            raise ValueError("retained plan hashes exceed executed hashes")

    def public_mechanism_projection(self) -> G10EMechanismProjection:
        return G10EMechanismProjection(
            self.query_ledger,
            self.executed_plan_work,
            self.retained_plan_work,
            self.targeted_counts,
            self.counters.completed_iterations,
            len(self.executed_pool_hashes),
            len(self.retained_pool_hashes),
            len(self.executed_plan_hashes),
            len(self.retained_plan_hashes),
        )


@dataclass(frozen=True, slots=True)
class _RankedCandidate:
    score: float
    candidate: G10ECandidate
    state: tuple[Assignment, ...]
    plan_sha256: str
    repair_stage: int

    @property
    def ranking_key(self) -> tuple[float, int, int, tuple[int, ...]]:
        return self.candidate.ranking_key(self.score)


@dataclass(slots=True)
class _RepairOutcome:
    status: str
    assignments: tuple[Assignment, ...] | None
    pool_hashes: list[str]
    core_pool_hashes: list[str]
    plan_hashes: list[str]
    used_targeted: bool = False


class G10EALNSEngine(ALNSEngine):
    """G10E common-plan search with atomic query and witness transactions."""

    def __init__(
        self,
        *,
        problem: SearchProblem,
        adapter: FeasibilityAdapter,
        settings: G10ECandidateSettings,
        candidate_policy: G10EPolicy | str,
        mask_factory: MaskFactory,
        run_seed: int,
        clock: Clock = time.perf_counter_ns,
    ) -> None:
        super().__init__(
            problem=problem,
            adapter=adapter,
            settings=settings.base,
            run_seed=run_seed,
            clock=clock,
        )
        self.g10e_settings = settings
        self.candidate_policy = validate_g10e_policy(candidate_policy)
        validate_g10e_context(problem=problem, mask_factory=mask_factory)
        self.mask_factory = mask_factory
        self._active_iteration_cleanup: Callable[[], None] | None = None

    @staticmethod
    def _pool_hashes(
        pool: G10ECandidatePool,
    ) -> tuple[str, str, str]:
        return (
            pool.canonical_sha256,
            pool.core_sha256,
            pool.matched_plan.canonical_sha256,
        )

    @staticmethod
    def _incomplete_reason(
        pool: G10ECandidatePool,
        guard: G10EQueryGuard,
    ) -> str:
        reason = getattr(pool, "stop_reason", None)
        if reason is None:
            reason = getattr(pool.matched_plan, "stop_reason", None)
        if reason in ("budget", "timeout"):
            return str(reason)
        if (
            guard.query_cap is not None
            and guard.ledger.executed_logical_total >= guard.query_cap
        ):
            return "budget"
        return "timeout"

    def _pool_g10e(
        self,
        *,
        incumbent: tuple[Assignment, ...],
        original: Assignment,
        pair_label: str,
        repair_stage: int,
        iteration: int,
        deadline_ns: int,
        guard: G10EQueryGuard,
        plan_ledger: _PlanWorkLedger,
    ) -> tuple[str, G10ECandidatePool | None]:
        before = guard.ledger.snapshot().executed
        try:
            pool = materialize_g10e_candidate_pool(
                problem=self.problem,
                incumbent=incumbent,
                original=original,
                settings=self.g10e_settings,
                candidate_policy=self.candidate_policy,
                mask_factory=self.mask_factory,
                run_seed=self.run_seed,
                iteration=iteration,
                operator_pair=pair_label,
                repair_stage=repair_stage,
                deadline_ns=deadline_ns,
                clock=self.clock,
                query_guard=guard,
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

    def _rank_pool_g10e(
        self,
        pool: G10ECandidatePool,
        *,
        repair_stage: int,
        admission_deadline_ns: int,
        hard_deadline_ns: int,
        guard: G10EQueryGuard,
        audit: _TimingAudit | None,
    ) -> tuple[str, list[_RankedCandidate]]:
        ranked: list[_RankedCandidate] = []
        for candidate in pool.candidates:
            try:
                result = guard.call(
                    "active_evaluate",
                    lambda item=candidate: self.adapter.evaluate(item.assignment),
                )
            except QueryStop as stop:
                return stop.reason, []
            assert isinstance(result, CheckResult)
            if candidate.origin == "augmentation":
                representation = getattr(self.adapter, "representation", None)
                if representation not in ("full", "merge"):
                    raise AdapterContractError(
                        "active adapter does not expose the G10E representation"
                    )
                expected_feasible = (
                    representation == "full" or candidate.source == "shared"
                )
                if result.feasible != expected_feasible:
                    arm = "T" if candidate.source == "targeted" else "N"
                    raise AdapterContractError(
                        f"screened {arm} candidate disagrees with active "
                        f"{representation} checking"
                    )
            if not result.feasible:
                continue
            assert result.state_assignments is not None
            state = canonical_assignments(result.state_assignments)
            started = self.clock()
            if started >= admission_deadline_ns:
                return "timeout", []
            if audit is not None:
                audit.last_operation_started_ns = started
            score = official_objective(self.problem, state).total
            finished = self.clock()
            if audit is not None:
                audit.last_operation_finished_ns = finished
            if finished > hard_deadline_ns:
                return "timeout", []
            ranked.append(
                _RankedCandidate(
                    score,
                    candidate,
                    state,
                    pool.matched_plan.canonical_sha256,
                    repair_stage,
                )
            )
        ranked.sort(key=lambda item: item.ranking_key)
        return "ok", ranked

    def _commit_selected_g10e(
        self,
        selected: _RankedCandidate,
        *,
        guard: G10EQueryGuard,
        targeted_ledger: RollbackSafeTargetedLedger,
    ) -> tuple[str, bool]:
        targeted = selected.candidate.source == "targeted"
        token: int | None = None
        if targeted:
            slot = selected.candidate.matched_slot
            if slot is None:
                raise AdapterContractError("targeted candidate lacks its paired slot")
            token = targeted_ledger.note_selected(
                repair_stage=selected.repair_stage,
                plan_sha256=selected.plan_sha256,
                slot_id=slot.slot_id,
                candidate=selected.candidate.assignment,
                witness=slot.witness,
            )

        def issue_commit() -> CheckResult:
            if token is not None:
                targeted_ledger.note_commit_attempt(token)
            return self.adapter.commit(selected.candidate.assignment)

        try:
            committed = guard.call(
                "commit_recheck",
                issue_commit,
            )
        except QueryStop as stop:
            return stop.reason, targeted
        assert isinstance(committed, CheckResult)
        if not committed.feasible or committed.state_assignments is None:
            raise AdapterContractError("selected evaluate was feasible but commit rejected")
        committed_state = canonical_assignments(committed.state_assignments)
        if (
            committed_state != selected.state
            or committed_state != canonical_assignments(self.adapter.state)
        ):
            raise AdapterContractError("evaluate, commit and adapter state disagree")
        if token is not None:
            targeted_ledger.note_committed(token)
        return "ok", targeted

    def _repair_greedy_g10e(
        self,
        originals: dict[int, Assignment],
        pair_label: str,
        iteration: int,
        admission_deadline_ns: int,
        hard_deadline_ns: int,
        guard: G10EQueryGuard,
        plan_ledger: _PlanWorkLedger,
        targeted_ledger: RollbackSafeTargetedLedger,
        audit: _TimingAudit | None,
    ) -> _RepairOutcome:
        victim_ids = sorted(originals)
        self._rng("repair_order", iteration, pair_label).shuffle(victim_ids)
        pools: list[str] = []
        cores: list[str] = []
        plans: list[str] = []
        used_targeted = False
        for stage, block_id in enumerate(victim_ids):
            status, pool = self._pool_g10e(
                incumbent=canonical_assignments(self.adapter.state),
                original=originals[block_id],
                pair_label=pair_label,
                repair_stage=stage,
                iteration=iteration,
                deadline_ns=admission_deadline_ns,
                guard=guard,
                plan_ledger=plan_ledger,
            )
            if pool is not None:
                pool_hash, core_hash, plan_hash = self._pool_hashes(pool)
                pools.append(pool_hash)
                cores.append(core_hash)
                plans.append(plan_hash)
            if status != "ok":
                return _RepairOutcome(
                    status, None, pools, cores, plans, used_targeted
                )
            assert pool is not None
            status, ranked = self._rank_pool_g10e(
                pool,
                repair_stage=stage,
                admission_deadline_ns=admission_deadline_ns,
                hard_deadline_ns=hard_deadline_ns,
                guard=guard,
                audit=audit,
            )
            if status != "ok":
                return _RepairOutcome(
                    status, None, pools, cores, plans, used_targeted
                )
            if not ranked:
                return _RepairOutcome(
                    "repair_failed", None, pools, cores, plans, used_targeted
                )
            status, targeted = self._commit_selected_g10e(
                ranked[0], guard=guard, targeted_ledger=targeted_ledger
            )
            used_targeted |= targeted
            if status != "ok":
                return _RepairOutcome(
                    status, None, pools, cores, plans, used_targeted
                )
        return _RepairOutcome(
            "ok",
            canonical_assignments(self.adapter.state),
            pools,
            cores,
            plans,
            used_targeted,
        )

    def _repair_regret2_g10e(
        self,
        originals: dict[int, Assignment],
        pair_label: str,
        iteration: int,
        admission_deadline_ns: int,
        hard_deadline_ns: int,
        guard: G10EQueryGuard,
        plan_ledger: _PlanWorkLedger,
        targeted_ledger: RollbackSafeTargetedLedger,
        audit: _TimingAudit | None,
    ) -> _RepairOutcome:
        remaining = dict(originals)
        pools: list[str] = []
        cores: list[str] = []
        plans: list[str] = []
        used_targeted = False
        stage = 0
        while remaining:
            stage_context = canonical_assignments(self.adapter.state)
            choices: list[tuple[float, int, tuple, _RankedCandidate]] = []
            for block_id in sorted(remaining):
                status, pool = self._pool_g10e(
                    incumbent=stage_context,
                    original=remaining[block_id],
                    pair_label=pair_label,
                    repair_stage=stage,
                    iteration=iteration,
                    deadline_ns=admission_deadline_ns,
                    guard=guard,
                    plan_ledger=plan_ledger,
                )
                if pool is not None:
                    pool_hash, core_hash, plan_hash = self._pool_hashes(pool)
                    pools.append(pool_hash)
                    cores.append(core_hash)
                    plans.append(plan_hash)
                if status != "ok":
                    return _RepairOutcome(
                        status, None, pools, cores, plans, used_targeted
                    )
                assert pool is not None
                status, ranked = self._rank_pool_g10e(
                    pool,
                    repair_stage=stage,
                    admission_deadline_ns=admission_deadline_ns,
                    hard_deadline_ns=hard_deadline_ns,
                    guard=guard,
                    audit=audit,
                )
                if status != "ok":
                    return _RepairOutcome(
                        status, None, pools, cores, plans, used_targeted
                    )
                if not ranked:
                    continue
                regret = (
                    math.inf
                    if len(ranked) == 1
                    else ranked[1].score - ranked[0].score
                )
                choices.append(
                    (-regret, block_id, ranked[0].ranking_key, ranked[0])
                )
            if not choices:
                return _RepairOutcome(
                    "repair_failed", None, pools, cores, plans, used_targeted
                )
            choices.sort(key=lambda row: (row[0], row[1], row[2]))
            _, selected_block, _, selected = choices[0]
            # Only the globally selected regret-2 candidate enters the
            # targeted selection ledger; local bests for other blocks do not.
            status, targeted = self._commit_selected_g10e(
                selected, guard=guard, targeted_ledger=targeted_ledger
            )
            used_targeted |= targeted
            if status != "ok":
                return _RepairOutcome(
                    status, None, pools, cores, plans, used_targeted
                )
            del remaining[selected_block]
            stage += 1
        return _RepairOutcome(
            "ok",
            canonical_assignments(self.adapter.state),
            pools,
            cores,
            plans,
            used_targeted,
        )

    def run(
        self,
        initial: Sequence[Assignment],
        *,
        time_limit_ns: int,
        admission_time_limit_ns: int | None = None,
        max_completed_iterations: int | None = None,
        total_query_cap: int | None = None,
    ) -> G10ESearchResult:
        """Run with a fail-closed cleanup boundary around each iteration.

        The inner implementation registers its current transaction cleanup as
        soon as the mutable iteration begins.  Any exception not converted to
        the normal timeout/budget status therefore restores the adapter and
        all pending retained ledgers before the original exception escapes.
        """

        if self._active_iteration_cleanup is not None:
            raise RuntimeError("G10E engine runs are not reentrant")
        try:
            return self._run_transactional(
                initial,
                time_limit_ns=time_limit_ns,
                admission_time_limit_ns=admission_time_limit_ns,
                max_completed_iterations=max_completed_iterations,
                total_query_cap=total_query_cap,
            )
        except BaseException:
            cleanup = self._active_iteration_cleanup
            if cleanup is not None:
                cleanup()
            raise
        finally:
            self._active_iteration_cleanup = None

    def _run_transactional(
        self,
        initial: Sequence[Assignment],
        *,
        time_limit_ns: int,
        admission_time_limit_ns: int | None = None,
        max_completed_iterations: int | None = None,
        total_query_cap: int | None = None,
    ) -> G10ESearchResult:
        if type(time_limit_ns) is not int or time_limit_ns <= 0:
            raise ValueError("time_limit_ns must be a positive integer")
        if admission_time_limit_ns is not None and (
            type(admission_time_limit_ns) is not int
            or admission_time_limit_ns <= 0
            or admission_time_limit_ns >= time_limit_ns
        ):
            raise ValueError(
                "admission_time_limit_ns must be a positive integer below time_limit_ns"
            )
        if total_query_cap is not None and (
            type(total_query_cap) is not int or total_query_cap <= 0
        ):
            raise ValueError("total_query_cap must be a positive integer")

        start_ns = self.clock()
        hard_deadline_ns = start_ns + time_limit_ns
        admission_deadline_ns = start_ns + (
            admission_time_limit_ns
            if admission_time_limit_ns is not None
            else time_limit_ns
        )
        current = canonical_assignments(initial)
        expected_ids = tuple(range(len(self.problem.blocks)))
        if tuple(item.block_id for item in current) != expected_ids:
            raise ValueError("initial state must assign every block exactly once")
        if canonical_assignments(self.adapter.state) != current:
            raise ValueError("adapter state must equal the supplied initial state")

        base_started = self.clock()
        self.adapter.assert_complete_feasible(current, self.problem)
        base_finished = self.clock()
        objective_started = self.clock()
        current_obj = official_objective(self.problem, current)
        objective_finished = self.clock()
        loop_started = self.clock()
        setup_crossed = loop_started > hard_deadline_ns
        setup_audit = G10ESetupAudit(
            start_ns,
            base_started,
            base_finished,
            objective_started,
            objective_finished,
            loop_started,
            setup_crossed,
        )
        incumbent, incumbent_obj = current, current_obj
        query_ledger = G10EQueryLedger()
        plan_ledger = _PlanWorkLedger()
        targeted_ledger = RollbackSafeTargetedLedger()
        guard = G10EQueryGuard(
            ledger=query_ledger,
            clock=self.clock,
            admission_deadline_ns=admission_deadline_ns,
            hard_deadline_ns=hard_deadline_ns,
            query_cap=total_query_cap,
        )
        audit = _TimingAudit() if admission_time_limit_ns is not None else None
        weights = [self.settings.initial_weight] * 4
        segment_scores = [0.0] * 4
        segment_uses = [0] * 4
        completed_iterations = 0
        executed_pool_hashes: list[str] = []
        retained_pool_hashes: list[str] = []
        executed_core_hashes: list[str] = []
        retained_core_hashes: list[str] = []
        executed_plan_hashes: list[str] = []
        retained_plan_hashes: list[str] = []
        checkpoints: list[G10EIterationCheckpoint] = []
        timed_out = setup_crossed
        budget_exhausted = False

        while not timed_out and (
            max_completed_iterations is None
            or completed_iterations < max_completed_iterations
        ):
            if (
                total_query_cap is not None
                and query_ledger.executed_logical_total >= total_query_cap
            ):
                budget_exhausted = True
                break
            if self.clock() >= admission_deadline_ns:
                timed_out = True
                break
            iteration = completed_iterations
            checkpoint = self.adapter.checkpoint()
            checkpoint_restored = False
            before_current, before_current_obj = current, current_obj
            before_incumbent, before_incumbent_obj = incumbent, incumbent_obj
            before_weights = tuple(weights)
            before_scores = tuple(segment_scores)
            before_uses = tuple(segment_uses)
            retained_lengths = (
                len(retained_pool_hashes),
                len(retained_core_hashes),
                len(retained_plan_hashes),
                len(checkpoints),
            )
            query_ledger.begin_iteration()
            plan_ledger.begin_iteration()
            targeted_ledger.begin_iteration(iteration)

            def restore_unfinished() -> None:
                nonlocal checkpoint_restored, current, current_obj
                nonlocal incumbent, incumbent_obj, weights, segment_scores, segment_uses
                if not checkpoint_restored:
                    self._rollback(checkpoint, audit)
                    checkpoint_restored = True
                current, current_obj = before_current, before_current_obj
                incumbent, incumbent_obj = before_incumbent, before_incumbent_obj
                weights = list(before_weights)
                segment_scores = list(before_scores)
                segment_uses = list(before_uses)
                if query_ledger.iteration_active:
                    query_ledger.rollback_iteration()
                if plan_ledger.active:
                    plan_ledger.rollback_iteration()
                if targeted_ledger.iteration_active:
                    targeted_ledger.rollback_iteration()
                del retained_pool_hashes[retained_lengths[0] :]
                del retained_core_hashes[retained_lengths[1] :]
                del retained_plan_hashes[retained_lengths[2] :]
                del checkpoints[retained_lengths[3] :]

            # The public run wrapper owns the exception boundary.  Register
            # this closure before the first destructive operation.
            self._active_iteration_cleanup = restore_unfinished

            pair_index, destroy_name, repair_name = self._select_pair(weights, iteration)
            pair_label = f"{destroy_name}+{repair_name}"
            q = destroy_size(
                len(current), self._rng("destroy_size", iteration, pair_label)
            )
            victims = select_victims(
                current,
                q,
                destroy_name,
                self._rng("destroy_victims", iteration, pair_label),
            )
            originals: dict[int, Assignment] = {}
            removal_timeout = False
            for block_id in victims:
                started = self.clock()
                if started >= admission_deadline_ns:
                    removal_timeout = True
                    break
                if audit is not None:
                    audit.last_operation_started_ns = started
                originals[block_id] = self.adapter.remove(block_id)
                finished = self.clock()
                if audit is not None:
                    audit.last_operation_finished_ns = finished
                if finished > hard_deadline_ns:
                    removal_timeout = True
                    break
            if removal_timeout:
                restore_unfinished()
                timed_out = True
                break

            try:
                if repair_name == "R1_greedy":
                    outcome = self._repair_greedy_g10e(
                        originals,
                        pair_label,
                        iteration,
                        admission_deadline_ns,
                        hard_deadline_ns,
                        guard,
                        plan_ledger,
                        targeted_ledger,
                        audit,
                    )
                else:
                    outcome = self._repair_regret2_g10e(
                        originals,
                        pair_label,
                        iteration,
                        admission_deadline_ns,
                        hard_deadline_ns,
                        guard,
                        plan_ledger,
                        targeted_ledger,
                        audit,
                    )
            except Exception:
                # Contract failures are fail-closed, but they must not leave
                # the mutable adapter or a retained ledger half-applied.
                restore_unfinished()
                raise
            executed_pool_hashes.extend(outcome.pool_hashes)
            executed_core_hashes.extend(outcome.core_pool_hashes)
            executed_plan_hashes.extend(outcome.plan_hashes)
            if outcome.status in ("timeout", "budget"):
                restore_unfinished()
                timed_out = outcome.status == "timeout"
                budget_exhausted = outcome.status == "budget"
                break
            retained_pool_hashes.extend(outcome.pool_hashes)
            retained_core_hashes.extend(outcome.core_pool_hashes)
            retained_plan_hashes.extend(outcome.plan_hashes)

            reward = self.settings.reward_reject
            repair_completed = outcome.status == "ok"
            sa_retained = False
            if outcome.status == "repair_failed":
                self._rollback(checkpoint, audit)
                checkpoint_restored = True
                current, current_obj = before_current, before_current_obj
            else:
                assert outcome.assignments is not None
                candidate_state = outcome.assignments
                if len(candidate_state) != len(self.problem.blocks):
                    self._rollback(checkpoint, audit)
                    raise AdapterContractError("repair ended with an incomplete state")
                objective_started_ns = self.clock()
                if objective_started_ns >= admission_deadline_ns:
                    restore_unfinished()
                    timed_out = True
                    break
                if audit is not None:
                    audit.last_operation_started_ns = objective_started_ns
                candidate_obj = official_objective(self.problem, candidate_state)
                objective_finished_ns = self.clock()
                if audit is not None:
                    audit.last_operation_finished_ns = objective_finished_ns
                if objective_finished_ns > hard_deadline_ns:
                    restore_unfinished()
                    timed_out = True
                    break
                accepted = sa_accept(
                    current=before_current_obj.total,
                    candidate=candidate_obj.total,
                    settings=self.settings,
                    completed_iteration_index=iteration,
                    rng=self._rng("sa_acceptance", iteration, pair_label),
                )
                if accepted:
                    sa_retained = True
                    current, current_obj = candidate_state, candidate_obj
                    if (
                        candidate_obj.total
                        < incumbent_obj.total - self.settings.objective_tolerance
                    ):
                        incumbent, incumbent_obj = candidate_state, candidate_obj
                        reward = self.settings.reward_global_best
                    elif (
                        candidate_obj.total
                        < before_current_obj.total - self.settings.objective_tolerance
                    ):
                        reward = self.settings.reward_current_improvement
                    else:
                        reward = self.settings.reward_accepted_non_improvement
                else:
                    self._rollback(checkpoint, audit)
                    checkpoint_restored = True
                    current, current_obj = before_current, before_current_obj

            next_iterations = completed_iterations + 1
            next_scores = list(segment_scores)
            next_uses = list(segment_uses)
            next_weights = list(weights)
            next_uses[pair_index] += 1
            next_scores[pair_index] += reward
            if next_iterations % self.settings.segment_length == 0:
                next_weights = update_pair_weights(
                    next_weights, next_scores, next_uses, self.settings
                )
                next_scores = [0.0] * 4
                next_uses = [0] * 4
            if self.clock() > hard_deadline_ns:
                restore_unfinished()
                timed_out = True
                break

            def verify_persisted_identity(
                base: tuple[Assignment, ...],
                candidate: Assignment,
                witness,
            ) -> None:
                residents = [
                    item
                    for item in base
                    if item.canonical_tuple() == witness.resident_assignment
                ]
                if len(residents) != 1:
                    raise AdapterContractError("persisted witness resident is ambiguous")
                resident = residents[0]
                if (
                    resident.bay_id != candidate.bay_id
                    or not (
                        candidate.entry < resident.exit
                        and resident.entry < candidate.exit
                    )
                ):
                    raise AdapterContractError("persisted witness lost strict coexistence")

            targeted_ledger.complete_iteration(
                repair_completed=repair_completed,
                sa_retained=sa_retained,
                final_state=current if sa_retained else None,
                verify_persistence=verify_persisted_identity,
            )
            query_ledger.commit_iteration()
            plan_ledger.commit_iteration()
            completed_iterations = next_iterations
            weights = next_weights
            segment_scores = next_scores
            segment_uses = next_uses
            snapshot = query_ledger.snapshot()
            checkpoints.append(
                G10EIterationCheckpoint(
                    completed_iterations,
                    snapshot.retained.total_logical_requests,
                    _state_sha256(current),
                    _state_sha256(incumbent),
                    len(retained_pool_hashes),
                    len(retained_plan_hashes),
                    len(targeted_ledger.records),
                )
            )
            self._active_iteration_cleanup = None

        query_snapshot = query_ledger.snapshot()
        executed_plan_work, retained_plan_work = plan_ledger.snapshot()
        targeted_counts = tuple(sorted(targeted_ledger.public_counts().items()))
        last_started = guard.last_started_ns
        last_finished = guard.last_finished_ns
        if audit is not None:
            if (
                audit.last_operation_finished_ns is not None
                and (last_finished is None or audit.last_operation_finished_ns > last_finished)
            ):
                last_started = audit.last_operation_started_ns
                last_finished = audit.last_operation_finished_ns
        return G10ESearchResult(
            incumbent,
            incumbent_obj,
            current,
            current_obj,
            SearchCounters(
                query_snapshot.retained.total_logical_requests,
                completed_iterations,
                retained_plan_work.complete_plans,
            ),
            tuple(weights),
            completed_iterations,
            timed_out,
            budget_exhausted,
            setup_audit,
            (
                SearchTiming(
                    start_ns,
                    admission_deadline_ns,
                    hard_deadline_ns,
                    last_started,
                    last_finished,
                    audit.rollback_count,
                    audit.rollback_elapsed_ns,
                    audit.rollback_finished_ns,
                )
                if audit is not None
                else None
            ),
            query_snapshot,
            executed_plan_work,
            retained_plan_work,
            tuple(executed_pool_hashes),
            tuple(retained_pool_hashes),
            tuple(executed_core_hashes),
            tuple(retained_core_hashes),
            tuple(executed_plan_hashes),
            tuple(retained_plan_hashes),
            targeted_ledger.records,
            targeted_counts,
            tuple(checkpoints),
        )


__all__ = [
    "G10EALNSEngine",
    "G10EIterationCheckpoint",
    "G10EMechanismProjection",
    "G10EPlanWork",
    "G10ESearchResult",
    "G10ESetupAudit",
]
