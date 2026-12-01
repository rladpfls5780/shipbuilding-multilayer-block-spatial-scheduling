"""Explicit A/B/C adapter construction without a hidden Full sidecar."""

from __future__ import annotations

from typing import Literal, Mapping, Sequence

from storm_core import MaskFactory
from storm_search.g7_adapter import ReferenceSearchAdapter
from storm_search.model import Assignment, SearchProblem
from storm_search_dynamic.adapter import DynamicM2SearchAdapter


Representation = Literal["full", "merge"]
CheckingMethod = Literal["reference", "m2"]


def build_core400_adapter(
    *,
    problem_data: Mapping[str, object],
    search_problem: SearchProblem,
    representation: Representation,
    checking_method: CheckingMethod,
    initial: Sequence[Assignment],
    mask_factory: MaskFactory,
) -> ReferenceSearchAdapter | DynamicM2SearchAdapter:
    """Build exactly the checker named by the experimental cell.

    Merge+M2 owns only a Merge evaluator.  In particular, this factory never
    constructs a Full screening evaluator or any synchronized sidecar state.
    """

    if checking_method == "reference":
        return ReferenceSearchAdapter(
            problem_data=problem_data,
            search_problem=search_problem,
            representation=representation,
            initial=initial,
            mask_factory=mask_factory,
        )
    if checking_method == "m2":
        return DynamicM2SearchAdapter(
            problem_data=problem_data,
            search_problem=search_problem,
            representation=representation,
            initial=initial,
            mask_factory=mask_factory,
        )
    raise ValueError("checking_method must be 'reference' or 'm2'")
