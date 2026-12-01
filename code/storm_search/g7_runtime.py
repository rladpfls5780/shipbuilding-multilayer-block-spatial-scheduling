"""G7 integration helpers without changes to the frozen search engine.

The run worker must read/validate input files first, record perf_counter_ns(),
then construct masks and the checker.  Pass a fresh ExternalStartClock to the
engine exactly once so initialization uses the same wall-clock budget.
"""

from __future__ import annotations

import time
from typing import Sequence

from .calendar import calendar_horizon
from .candidates import _valid_bbox, _valid_timing
from .model import Assignment, Clock, SearchProblem, canonical_assignments


class ExternalStartClock:
    """Anchor the engine's first clock read to the worker's earlier start.

    This is a one-run adapter.  Do not consume it before ALNSEngine.run(), and
    do not reuse it for a second run.  Every subsequent read uses the real
    monotonic clock; mask/checker construction and initial-state validation
    therefore cannot give the search additional time.
    """

    def __init__(self, start_ns: int, now: Clock = time.perf_counter_ns) -> None:
        if type(start_ns) is not int or start_ns < 0:
            raise ValueError("external start must be a nonnegative integer")
        self.start_ns = start_ns
        self._now = now
        self._first = True

    def __call__(self) -> int:
        if self._first:
            self._first = False
            return self.start_ns
        return self._now()


def validate_initial_candidate_compatibility(
    problem: SearchProblem, assignments: Sequence[Assignment]
) -> None:
    """Check that every initial assignment can be restored by frozen search.

    This is an integration precondition, not a new problem constraint or a
    feasibility certificate.  The frozen candidate factory validates the
    original assignment against its finite horizon and all-layer bounding
    box.  A schedule can be problem-feasible yet fail this compatibility test.
    Full/Merge and official-checker validation remain separately required.
    """

    state = canonical_assignments(assignments)
    if tuple(item.block_id for item in state) != tuple(range(len(problem.blocks))):
        raise ValueError("initial schedule must assign every block exactly once")
    if not problem.blocks:
        raise ValueError("initial schedule needs at least one block")
    horizon = calendar_horizon(problem)
    for assignment in state:
        if not _valid_timing(problem, assignment, horizon):
            raise ValueError(
                f"block {assignment.block_id} cannot re-enter the frozen "
                f"candidate domain: timing outside horizon {horizon}"
            )
        if not _valid_bbox(problem, assignment):
            raise ValueError(
                f"block {assignment.block_id} cannot re-enter the frozen "
                "candidate domain: invalid all-layer bounding-box placement"
            )
