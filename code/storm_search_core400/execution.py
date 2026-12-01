"""Construction-inclusive wall-clock execution for CORE400 cells."""

from __future__ import annotations

from dataclasses import dataclass
import math
import time
from typing import Sequence

from storm_core import MaskFactory
from storm_search.g7_runtime import ExternalStartClock
from storm_search.model import Assignment, SearchProblem, SearchResult, canonical_assignments
from storm_search.settings import SearchSettings

from .adapter import build_core400_adapter
from .candidates import LayerRepairSettings
from .engine import Core400ALNSEngine


@dataclass(frozen=True, slots=True)
class Core400WallClockBudget:
    start_ns: int
    admission_deadline_ns: int
    hard_deadline_ns: int

    @classmethod
    def from_seconds(
        cls,
        limit_s: float,
        *,
        clock=time.perf_counter_ns,
    ) -> "Core400WallClockBudget":
        if not math.isfinite(limit_s) or limit_s <= 10.0:
            raise ValueError("limit_s must be finite and greater than 10 seconds")
        nominal_ns = int(limit_s * 1e9)
        guard_ns = int(math.ceil(max(10.0, 0.02 * limit_s)) * 1e9)
        start = clock()
        return cls(start, start + nominal_ns - guard_ns, start + nominal_ns)

    @property
    def nominal_ns(self) -> int:
        return self.hard_deadline_ns - self.start_ns

    @property
    def admission_ns(self) -> int:
        return self.admission_deadline_ns - self.start_ns


@dataclass(frozen=True, slots=True)
class Core400WallClockResult:
    budget: Core400WallClockBudget
    initial: tuple[Assignment, ...]
    search_result: SearchResult | None
    phase: str
    construction_finished_ns: int
    finished_ns: int
    search_diagnostics: dict[str, object]
    mechanism_snapshot: dict[str, object] | None

    @property
    def incumbent(self) -> tuple[Assignment, ...]:
        if self.search_result is None:
            return self.initial
        return self.search_result.incumbent

    @property
    def hard_deadline_overrun_ns(self) -> int:
        return max(0, self.finished_ns - self.budget.hard_deadline_ns)


def execute_core400_wall_clock(
    *,
    problem_data: dict,
    search_problem: SearchProblem,
    initial: Sequence[Assignment],
    settings: SearchSettings,
    representation: str,
    checking_method: str,
    run_seed: int,
    budget: Core400WallClockBudget,
    layer_settings: LayerRepairSettings | None = None,
    clock=time.perf_counter_ns,
    max_completed_iterations: int | None = None,
) -> Core400WallClockResult:
    """Charge mask, checker and engine construction to one absolute budget."""

    if not (
        type(budget.start_ns) is int
        and budget.start_ns < budget.admission_deadline_ns < budget.hard_deadline_ns
    ):
        raise ValueError("invalid wall-clock budget")
    state = canonical_assignments(initial)
    expected = tuple(range(len(search_problem.blocks)))
    if tuple(item.block_id for item in state) != expected:
        raise ValueError("initial schedule must assign every block exactly once")

    observed = clock()
    if observed >= budget.admission_deadline_ns:
        return Core400WallClockResult(
            budget, state, None, "setup_expired", observed, observed, {}, None
        )
    masks = MaskFactory(problem_data)
    observed = clock()
    if observed >= budget.admission_deadline_ns:
        return Core400WallClockResult(
            budget, state, None, "setup_expired", observed, observed, {}, None
        )
    adapter = build_core400_adapter(
        problem_data=problem_data,
        search_problem=search_problem,
        representation=representation,  # type: ignore[arg-type]
        checking_method=checking_method,  # type: ignore[arg-type]
        initial=state,
        mask_factory=masks,
    )
    engine = Core400ALNSEngine(
        problem=search_problem,
        adapter=adapter,
        settings=settings,
        run_seed=run_seed,
        clock=ExternalStartClock(budget.start_ns, clock),
        masks=masks,
        representation=representation,
        layer_settings=layer_settings,
    )
    constructed = clock()
    if constructed >= budget.admission_deadline_ns:
        return Core400WallClockResult(
            budget, state, None, "setup_expired", constructed, constructed, {}, None
        )
    result = engine.run(
        state,
        time_limit_ns=budget.nominal_ns,
        admission_time_limit_ns=budget.admission_ns,
        max_completed_iterations=max_completed_iterations,
    )
    finished = clock()
    phase = "completed" if finished <= budget.hard_deadline_ns else "overrun"
    snapshot = None
    if hasattr(adapter, "mechanism_snapshot"):
        snapshot = adapter.mechanism_snapshot().canonical_record()
    return Core400WallClockResult(
        budget,
        state,
        result,
        phase,
        constructed,
        finished,
        engine.diagnostics(),
        snapshot,
    )
