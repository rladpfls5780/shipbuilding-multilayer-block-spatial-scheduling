"""Frozen complete-state ALNS shell with transactional adapter semantics."""

from __future__ import annotations

from dataclasses import dataclass
import math
import time
from typing import Sequence

import numpy as np

from .candidates import materialize_candidate_pool
from .model import (
    Assignment,
    CheckResult,
    Clock,
    FeasibilityAdapter,
    ObjectiveBreakdown,
    SearchCounters,
    SearchProblem,
    SearchResult,
    SearchTiming,
    canonical_assignments,
)
from .objective import official_objective
from .rng import separated_rng
from .settings import SearchSettings


class AdapterContractError(RuntimeError):
    """Raised when evaluate and selected commit do not have the same meaning."""


@dataclass(slots=True)
class _MutableCounters:
    checks: int = 0
    iterations: int = 0
    pools: int = 0


@dataclass(slots=True)
class _RepairOutcome:
    status: str
    assignments: tuple[Assignment, ...] | None
    pool_hashes: list[str]


@dataclass(slots=True)
class _TimingAudit:
    last_operation_started_ns: int | None = None
    last_operation_finished_ns: int | None = None
    rollback_count: int = 0
    rollback_elapsed_ns: int = 0
    rollback_finished_ns: int | None = None


def destroy_size(n_blocks: int, rng: np.random.Generator) -> int:
    if n_blocks <= 0:
        raise ValueError("ALNS needs at least one block")
    if n_blocks <= 2:
        return 1
    upper = min(10, max(2, math.ceil(0.05 * n_blocks)))
    return int(rng.integers(2, upper + 1))


def select_victims(
    state: Sequence[Assignment],
    q: int,
    operator: str,
    rng: np.random.Generator,
) -> tuple[int, ...]:
    if not 1 <= q <= len(state):
        raise ValueError("destroy size is outside the complete state")
    canonical = tuple(sorted(state, key=lambda item: item.block_id))
    if operator == "D1_random":
        selected = rng.choice(len(canonical), size=q, replace=False)
        return tuple(canonical[int(index)].block_id for index in selected)
    if operator != "D2_time_bay_related":
        raise ValueError(f"unknown destroy operator: {operator}")
    seed = canonical[int(rng.integers(0, len(canonical)))]
    ranked = sorted(
        (assignment for assignment in canonical if assignment.block_id != seed.block_id),
        key=lambda assignment: (
            0 if assignment.bay_id == seed.bay_id else 1,
            abs(assignment.entry - seed.entry) + abs(assignment.exit - seed.exit),
            assignment.block_id,
        ),
    )
    return (seed.block_id, *(item.block_id for item in ranked[: q - 1]))


def temperature(settings: SearchSettings, completed_iteration_index: int) -> float:
    return max(
        settings.sa_min_temperature,
        settings.sa_initial_temperature
        * settings.sa_cooling**completed_iteration_index,
    )


def sa_accept(
    *,
    current: float,
    candidate: float,
    settings: SearchSettings,
    completed_iteration_index: int,
    rng: np.random.Generator,
) -> bool:
    delta = candidate - current
    if delta <= settings.objective_tolerance:
        return True
    normalized = delta / max(1.0, abs(current))
    return bool(rng.random() < math.exp(-normalized / temperature(settings, completed_iteration_index)))


def update_pair_weights(
    weights: Sequence[float],
    scores: Sequence[float],
    uses: Sequence[int],
    settings: SearchSettings,
) -> list[float]:
    if not (len(weights) == len(scores) == len(uses) == 4):
        raise ValueError("exactly four operator-pair records are required")
    updated: list[float] = []
    for old, score, use_count in zip(weights, scores, uses, strict=True):
        if use_count == 0:
            updated.append(max(settings.weight_floor, float(old)))
        else:
            target = score / use_count
            value = (1.0 - settings.reaction_factor) * old + settings.reaction_factor * target
            updated.append(max(settings.weight_floor, float(value)))
    return updated


class ALNSEngine:
    """Representation-neutral search; geometry exists only behind the adapter."""

    def __init__(
        self,
        *,
        problem: SearchProblem,
        adapter: FeasibilityAdapter,
        settings: SearchSettings,
        run_seed: int,
        clock: Clock = time.perf_counter_ns,
    ) -> None:
        self.problem = problem
        self.adapter = adapter
        self.settings = settings
        self.run_seed = int(run_seed)
        self.clock = clock

    def _rng(
        self,
        purpose: str,
        iteration: int,
        operator_pair: str = "-",
        repair_stage: int = -1,
        block_id: int = -1,
    ) -> np.random.Generator:
        return separated_rng(
            protocol=self.settings.protocol_label,
            instance_sha256=self.problem.instance_sha256,
            run_seed=self.run_seed,
            purpose=purpose,
            iteration=iteration,
            operator_pair=operator_pair,
            repair_stage=repair_stage,
            block_id=block_id,
        )

    def _select_pair(self, weights: Sequence[float], iteration: int) -> tuple[int, str, str]:
        rng = self._rng("operator_pair", iteration)
        total = sum(weights)
        draw = float(rng.random()) * total
        cumulative = 0.0
        index = len(weights) - 1
        for candidate_index, weight in enumerate(weights):
            cumulative += weight
            if draw < cumulative:
                index = candidate_index
                break
        destroy, repair = self.settings.operator_pairs[index]
        return index, destroy, repair

    def _timed_call(
        self,
        method: str,
        candidate: Assignment,
        admission_deadline_ns: int,
        hard_deadline_ns: int,
        counters: _MutableCounters,
        audit: _TimingAudit | None,
    ) -> tuple[str, CheckResult | None]:
        started_ns = self.clock()
        if started_ns >= admission_deadline_ns:
            return "timeout", None
        if audit is not None:
            audit.last_operation_started_ns = started_ns
        result = getattr(self.adapter, method)(candidate)
        finished_ns = self.clock()
        if audit is not None:
            audit.last_operation_finished_ns = finished_ns
        if finished_ns > hard_deadline_ns:
            return "timeout", None
        counters.checks += 1
        return "ok", result

    def _pool(
        self,
        *,
        incumbent: tuple[Assignment, ...],
        original: Assignment,
        pair_label: str,
        repair_stage: int,
        iteration: int,
        deadline_ns: int,
        counters: _MutableCounters,
    ):
        pool = materialize_candidate_pool(
            problem=self.problem,
            incumbent=incumbent,
            original=original,
            settings=self.settings,
            run_seed=self.run_seed,
            iteration=iteration,
            operator_pair=pair_label,
            repair_stage=repair_stage,
            deadline_ns=deadline_ns,
            clock=self.clock,
        )
        if pool.complete:
            counters.pools += 1
        return pool

    def _rank_pool(
        self,
        pool,
        admission_deadline_ns: int,
        hard_deadline_ns: int,
        counters: _MutableCounters,
        audit: _TimingAudit | None,
    ) -> tuple[str, list[tuple[float, Assignment, tuple[Assignment, ...]]]]:
        ranked: list[tuple[float, Assignment, tuple[Assignment, ...]]] = []
        for candidate in pool.candidates:
            status, result = self._timed_call(
                "evaluate", candidate.assignment, admission_deadline_ns,
                hard_deadline_ns, counters, audit
            )
            if status == "timeout":
                return "timeout", []
            assert result is not None
            if not result.feasible:
                continue
            assert result.state_assignments is not None
            state = canonical_assignments(result.state_assignments)
            objective_started_ns = self.clock()
            if objective_started_ns >= admission_deadline_ns:
                return "timeout", []
            if audit is not None:
                audit.last_operation_started_ns = objective_started_ns
            score = official_objective(self.problem, state).total
            objective_finished_ns = self.clock()
            if audit is not None:
                audit.last_operation_finished_ns = objective_finished_ns
            if objective_finished_ns > hard_deadline_ns:
                return "timeout", []
            ranked.append((score, candidate.assignment, state))
        ranked.sort(key=lambda row: (row[0], row[1].canonical_tuple()))
        return "ok", ranked

    def _commit_selected(
        self,
        selected: tuple[float, Assignment, tuple[Assignment, ...]],
        admission_deadline_ns: int,
        hard_deadline_ns: int,
        counters: _MutableCounters,
        audit: _TimingAudit | None,
    ) -> str:
        _, assignment, evaluated_state = selected
        status, committed = self._timed_call(
            "commit", assignment, admission_deadline_ns,
            hard_deadline_ns, counters, audit
        )
        if status == "timeout":
            return "timeout"
        assert committed is not None
        if not committed.feasible or committed.state_assignments is None:
            raise AdapterContractError("selected evaluate was feasible but commit rejected")
        committed_state = canonical_assignments(committed.state_assignments)
        if committed_state != evaluated_state or committed_state != canonical_assignments(self.adapter.state):
            raise AdapterContractError("evaluate, commit and adapter state disagree")
        return "ok"

    def _repair_greedy(
        self,
        originals: dict[int, Assignment],
        incumbent: tuple[Assignment, ...],
        pair_label: str,
        iteration: int,
        admission_deadline_ns: int,
        hard_deadline_ns: int,
        counters: _MutableCounters,
        audit: _TimingAudit | None,
    ) -> _RepairOutcome:
        victim_ids = sorted(originals)
        rng = self._rng("repair_order", iteration, pair_label)
        rng.shuffle(victim_ids)
        hashes: list[str] = []
        for stage, block_id in enumerate(victim_ids):
            pool = self._pool(
                incumbent=canonical_assignments(self.adapter.state),
                original=originals[block_id],
                pair_label=pair_label,
                repair_stage=stage,
                iteration=iteration,
                deadline_ns=admission_deadline_ns,
                counters=counters,
            )
            if not pool.complete:
                return _RepairOutcome("timeout", None, hashes)
            hashes.append(pool.canonical_sha256)
            status, ranked = self._rank_pool(
                pool, admission_deadline_ns, hard_deadline_ns, counters, audit
            )
            if status == "timeout":
                return _RepairOutcome("timeout", None, hashes)
            if not ranked:
                return _RepairOutcome("repair_failed", None, hashes)
            if self._commit_selected(
                ranked[0], admission_deadline_ns, hard_deadline_ns, counters, audit
            ) == "timeout":
                return _RepairOutcome("timeout", None, hashes)
        return _RepairOutcome("ok", canonical_assignments(self.adapter.state), hashes)

    def _repair_regret2(
        self,
        originals: dict[int, Assignment],
        incumbent: tuple[Assignment, ...],
        pair_label: str,
        iteration: int,
        admission_deadline_ns: int,
        hard_deadline_ns: int,
        counters: _MutableCounters,
        audit: _TimingAudit | None,
    ) -> _RepairOutcome:
        remaining = dict(originals)
        hashes: list[str] = []
        stage = 0
        while remaining:
            stage_context = canonical_assignments(self.adapter.state)
            choices: list[
                tuple[float, int, tuple[int, ...], tuple[float, Assignment, tuple[Assignment, ...]]]
            ] = []
            for block_id in sorted(remaining):
                pool = self._pool(
                    incumbent=stage_context,
                    original=remaining[block_id],
                    pair_label=pair_label,
                    repair_stage=stage,
                    iteration=iteration,
                    deadline_ns=admission_deadline_ns,
                    counters=counters,
                )
                if not pool.complete:
                    return _RepairOutcome("timeout", None, hashes)
                hashes.append(pool.canonical_sha256)
                status, ranked = self._rank_pool(
                    pool, admission_deadline_ns, hard_deadline_ns, counters, audit
                )
                if status == "timeout":
                    return _RepairOutcome("timeout", None, hashes)
                if not ranked:
                    continue
                regret = math.inf if len(ranked) == 1 else ranked[1][0] - ranked[0][0]
                choices.append(
                    (-regret, block_id, ranked[0][1].canonical_tuple(), ranked[0])
                )
            if not choices:
                return _RepairOutcome("repair_failed", None, hashes)
            choices.sort(key=lambda row: (row[0], row[1], row[2]))
            _, selected_block, _, selected = choices[0]
            if self._commit_selected(
                selected, admission_deadline_ns, hard_deadline_ns, counters, audit
            ) == "timeout":
                return _RepairOutcome("timeout", None, hashes)
            del remaining[selected_block]
            stage += 1
        return _RepairOutcome("ok", canonical_assignments(self.adapter.state), hashes)

    def _rollback(self, checkpoint: object, audit: _TimingAudit | None) -> None:
        """Restore a checkpoint and, for guarded runs, measure cleanup cost."""

        if audit is None:
            self.adapter.rollback(checkpoint)
            return
        started_ns = self.clock()
        self.adapter.rollback(checkpoint)
        finished_ns = self.clock()
        audit.rollback_count += 1
        audit.rollback_elapsed_ns += max(0, finished_ns - started_ns)
        audit.rollback_finished_ns = finished_ns

    def run(
        self,
        initial: Sequence[Assignment],
        *,
        time_limit_ns: int,
        admission_time_limit_ns: int | None = None,
        max_completed_iterations: int | None = None,
    ) -> SearchResult:
        """Run from a caller-supplied complete feasible state; no initializer exists."""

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
        current = canonical_assignments(initial)
        expected_ids = tuple(range(len(self.problem.blocks)))
        if tuple(item.block_id for item in current) != expected_ids:
            raise ValueError("initial state must assign every block exactly once")
        if canonical_assignments(self.adapter.state) != current:
            raise ValueError("adapter state must already equal the supplied initial state")
        self.adapter.assert_complete_feasible(current, self.problem)
        current_obj = official_objective(self.problem, current)
        incumbent = current
        incumbent_obj = current_obj
        start_ns = self.clock()
        incumbent_history: list[tuple[int, float, float, float, float]] = [
            (
                0,
                incumbent_obj.total,
                incumbent_obj.tardiness,
                incumbent_obj.imbalance,
                incumbent_obj.preference_loss,
            )
        ]
        hard_deadline_ns = start_ns + time_limit_ns
        admission_deadline_ns = start_ns + (
            admission_time_limit_ns
            if admission_time_limit_ns is not None
            else time_limit_ns
        )
        audit = _TimingAudit() if admission_time_limit_ns is not None else None
        weights = [self.settings.initial_weight] * 4
        segment_scores = [0.0] * 4
        segment_uses = [0] * 4
        counters = _MutableCounters()
        all_pool_hashes: list[str] = []
        timed_out = False

        while max_completed_iterations is None or counters.iterations < max_completed_iterations:
            iteration = counters.iterations
            if self.clock() >= admission_deadline_ns:
                timed_out = True
                break
            checkpoint = self.adapter.checkpoint()
            checkpoint_restored = False
            before_current = current
            before_current_obj = current_obj
            before_incumbent = incumbent
            before_incumbent_obj = incumbent_obj
            before_weights = tuple(weights)
            before_scores = tuple(segment_scores)
            before_uses = tuple(segment_uses)
            before_checks = counters.checks
            before_pools = counters.pools
            before_pool_hash_count = len(all_pool_hashes)
            pending_incumbent_history: tuple[float, float, float, float] | None = None
            pair_index, destroy_name, repair_name = self._select_pair(weights, iteration)
            pair_label = f"{destroy_name}+{repair_name}"
            q_rng = self._rng("destroy_size", iteration, pair_label)
            q = destroy_size(len(current), q_rng)
            victim_rng = self._rng("destroy_victims", iteration, pair_label)
            victims = select_victims(current, q, destroy_name, victim_rng)
            originals: dict[int, Assignment] = {}
            timeout_this_iteration = False
            for block_id in victims:
                operation_started_ns = self.clock()
                if operation_started_ns >= admission_deadline_ns:
                    timeout_this_iteration = True
                    break
                if audit is not None:
                    audit.last_operation_started_ns = operation_started_ns
                originals[block_id] = self.adapter.remove(block_id)
                operation_finished_ns = self.clock()
                if audit is not None:
                    audit.last_operation_finished_ns = operation_finished_ns
                if operation_finished_ns > hard_deadline_ns:
                    timeout_this_iteration = True
                    break
            if timeout_this_iteration:
                self._rollback(checkpoint, audit)
                checkpoint_restored = True
                current, current_obj = before_current, before_current_obj
                incumbent, incumbent_obj = before_incumbent, before_incumbent_obj
                weights = list(before_weights)
                segment_scores = list(before_scores)
                segment_uses = list(before_uses)
                counters.checks = before_checks
                counters.pools = before_pools
                del all_pool_hashes[before_pool_hash_count:]
                timed_out = True
                break

            if repair_name == "R1_greedy":
                outcome = self._repair_greedy(
                    originals,
                    before_current,
                    pair_label,
                    iteration,
                    admission_deadline_ns,
                    hard_deadline_ns,
                    counters,
                    audit,
                )
            else:
                outcome = self._repair_regret2(
                    originals,
                    before_current,
                    pair_label,
                    iteration,
                    admission_deadline_ns,
                    hard_deadline_ns,
                    counters,
                    audit,
                )
            all_pool_hashes.extend(outcome.pool_hashes)
            if outcome.status == "timeout":
                self._rollback(checkpoint, audit)
                checkpoint_restored = True
                current, current_obj = before_current, before_current_obj
                incumbent, incumbent_obj = before_incumbent, before_incumbent_obj
                weights = list(before_weights)
                segment_scores = list(before_scores)
                segment_uses = list(before_uses)
                counters.checks = before_checks
                counters.pools = before_pools
                del all_pool_hashes[before_pool_hash_count:]
                timed_out = True
                break

            reward = self.settings.reward_reject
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
                    self._rollback(checkpoint, audit)
                    checkpoint_restored = True
                    current, current_obj = before_current, before_current_obj
                    incumbent, incumbent_obj = before_incumbent, before_incumbent_obj
                    weights = list(before_weights)
                    segment_scores = list(before_scores)
                    segment_uses = list(before_uses)
                    counters.checks = before_checks
                    counters.pools = before_pools
                    del all_pool_hashes[before_pool_hash_count:]
                    timed_out = True
                    break
                if audit is not None:
                    audit.last_operation_started_ns = objective_started_ns
                candidate_obj = official_objective(self.problem, candidate_state)
                objective_finished_ns = self.clock()
                if audit is not None:
                    audit.last_operation_finished_ns = objective_finished_ns
                if objective_finished_ns > hard_deadline_ns:
                    self._rollback(checkpoint, audit)
                    current, current_obj = before_current, before_current_obj
                    incumbent, incumbent_obj = before_incumbent, before_incumbent_obj
                    weights = list(before_weights)
                    segment_scores = list(before_scores)
                    segment_uses = list(before_uses)
                    counters.checks = before_checks
                    counters.pools = before_pools
                    del all_pool_hashes[before_pool_hash_count:]
                    timed_out = True
                    break
                accept_rng = self._rng("sa_acceptance", iteration, pair_label)
                accepted = sa_accept(
                    current=before_current_obj.total,
                    candidate=candidate_obj.total,
                    settings=self.settings,
                    completed_iteration_index=iteration,
                    rng=accept_rng,
                )
                if accepted:
                    current, current_obj = candidate_state, candidate_obj
                    if candidate_obj.total < incumbent_obj.total - self.settings.objective_tolerance:
                        incumbent, incumbent_obj = candidate_state, candidate_obj
                        pending_incumbent_history = (
                            incumbent_obj.total,
                            incumbent_obj.tardiness,
                            incumbent_obj.imbalance,
                            incumbent_obj.preference_loss,
                        )
                        reward = self.settings.reward_global_best
                    elif candidate_obj.total < before_current_obj.total - self.settings.objective_tolerance:
                        reward = self.settings.reward_current_improvement
                    else:
                        reward = self.settings.reward_accepted_non_improvement
                else:
                    self._rollback(checkpoint, audit)
                    checkpoint_restored = True
                    current, current_obj = before_current, before_current_obj

            # Stage all iteration bookkeeping before the final clock read.  The
            # staged values become visible only if objective recomputation, SA,
            # rollback/acceptance, reward accounting and a possible segment
            # weight update all finish no later than the deadline.
            next_iterations = counters.iterations + 1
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
            iteration_finished_ns = self.clock()
            if iteration_finished_ns > hard_deadline_ns:
                if not checkpoint_restored:
                    self._rollback(checkpoint, audit)
                    checkpoint_restored = True
                current, current_obj = before_current, before_current_obj
                incumbent, incumbent_obj = before_incumbent, before_incumbent_obj
                weights = list(before_weights)
                segment_scores = list(before_scores)
                segment_uses = list(before_uses)
                counters.checks = before_checks
                counters.pools = before_pools
                del all_pool_hashes[before_pool_hash_count:]
                timed_out = True
                break
            if pending_incumbent_history is not None:
                incumbent_history.append(
                    (iteration_finished_ns - start_ns, *pending_incumbent_history)
                )
            counters.iterations = next_iterations
            weights = next_weights
            segment_scores = next_scores
            segment_uses = next_uses

        return SearchResult(
            incumbent=incumbent,
            incumbent_objective=incumbent_obj,
            current=current,
            current_objective=current_obj,
            counters=SearchCounters(counters.checks, counters.iterations, counters.pools),
            operator_weights=tuple(weights),
            completed_iteration_index=counters.iterations,
            timed_out=timed_out,
            pool_hashes=tuple(all_pool_hashes),
            timing=(
                SearchTiming(
                    start_ns=start_ns,
                    admission_deadline_ns=admission_deadline_ns,
                    hard_deadline_ns=hard_deadline_ns,
                    last_operation_started_ns=audit.last_operation_started_ns,
                    last_operation_finished_ns=audit.last_operation_finished_ns,
                    rollback_count=audit.rollback_count,
                    rollback_elapsed_ns=audit.rollback_elapsed_ns,
                    rollback_finished_ns=audit.rollback_finished_ns,
                )
                if audit is not None
                else None
            ),
            improvement_history=tuple(incumbent_history),
        )
