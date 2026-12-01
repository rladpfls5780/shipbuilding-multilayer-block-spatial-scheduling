"""Exact recomputation of the official objective on any placed subset."""

from __future__ import annotations

import math
from typing import Sequence

from .model import Assignment, ObjectiveBreakdown, SearchProblem


def official_objective(
    problem: SearchProblem, assignments: Sequence[Assignment]
) -> ObjectiveBreakdown:
    """Recompute all three official components without incremental shortcuts.

    For repair ranking, ``assignments`` may be a placed subset.  The same
    formula is used, with absent blocks contributing zero.  Final complete
    states therefore receive exactly the official objective.
    """

    n_bays = len(problem.bays)
    if n_bays == 0:
        raise ValueError("the official objective requires at least one bay")
    bay_loads = [0.0] * n_bays
    tardiness = 0.0
    preference_loss = 0.0
    seen: set[int] = set()

    def finite(value: object, label: str) -> float:
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(f"official objective received non-finite {label}")
        return number

    for assignment in assignments:
        if assignment.block_id in seen:
            raise ValueError("objective input repeats a block")
        seen.add(assignment.block_id)
        block = problem.blocks[assignment.block_id]
        preferences = tuple(
            finite(value, f"block {assignment.block_id} bay preference")
            for value in block["bay_preferences"]
        )
        if not preferences:
            raise ValueError("bay_preferences cannot be empty")
        if not 0 <= assignment.bay_id < n_bays:
            raise ValueError("objective input has an invalid bay")
        tardiness += max(
            0.0,
            assignment.exit
            - finite(block["due_date"], f"block {assignment.block_id} due_date"),
        )
        bay_loads[assignment.bay_id] += finite(
            block["workload"], f"block {assignment.block_id} workload"
        )
        preference_loss += max(preferences) - preferences[assignment.bay_id]

    bay_areas = [
        finite(bay["width"], f"bay {index} width")
        * finite(bay["height"], f"bay {index} height")
        for index, bay in enumerate(problem.bays)
    ]
    if any(area <= 0.0 or not math.isfinite(area) for area in bay_areas):
        raise ValueError("every bay area must be positive and finite")
    average_area = sum(bay_areas) / n_bays
    scale = [average_area / area for area in bay_areas]
    if n_bays >= 2:
        imbalance = float(
            math.floor(
                max(
                    abs(scale[j] * bay_loads[j] - scale[k] * bay_loads[k])
                    for j in range(n_bays)
                    for k in range(n_bays)
                    if j != k
                )
            )
        )
    else:
        imbalance = 0.0
    w1 = finite(problem.weights.get("w1", 1.0), "w1")
    w2 = finite(problem.weights.get("w2", 1.0), "w2")
    w3 = finite(problem.weights.get("w3", 1.0), "w3")
    total = w1 * tardiness + w2 * imbalance + w3 * preference_loss
    if not all(
        math.isfinite(value)
        for value in (total, tardiness, imbalance, preference_loss)
    ):
        raise ValueError("official objective produced a non-finite component")
    return ObjectiveBreakdown(float(total), tardiness, imbalance, float(preference_loss))
