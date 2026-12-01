"""Order-only adapter for the external official checker.

JSON object order is not part of a stored schedule's meaning.  The official
checker used by this campaign nevertheless links an EXIT only after it has
encountered the corresponding ENTRY while iterating the date mapping.  The
campaign writer serializes mapping keys lexicographically, so a saved schedule
may present date ``"16"`` before date ``"2"`` after reload.

This module creates an in-memory view whose date buckets are numerically
ordered.  It does not rewrite a stored solution, change any operation, or
reorder operations that occur on the same date.
"""
from __future__ import annotations

from copy import deepcopy
from functools import wraps
from typing import Any, Callable, Mapping


POLICY = "numeric-date-order-in-memory-v1"


def numeric_date_order_view(solution: Mapping[str, Any]) -> dict[str, Any]:
    """Return a detached, numerically date-ordered view of *solution*.

    Exact date-key spellings and each date bucket's operation-list order are
    preserved.  Ambiguous keys such as ``"2"`` and ``"02"`` are rejected
    because they denote the same numeric date.
    """

    if not isinstance(solution, Mapping):
        raise RuntimeError("solution must be a mapping")
    operations = solution.get("operations")
    if not isinstance(operations, Mapping):
        raise RuntimeError("solution operations must be a mapping")

    dated_keys: list[tuple[int, Any]] = []
    numeric_dates: set[int] = set()
    for key in operations:
        try:
            date = int(key)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"solution operation date is not an integer: {key!r}") from exc
        if date in numeric_dates:
            raise RuntimeError(
                f"solution contains duplicate numeric operation date {date}: "
                "date-key spellings are ambiguous"
            )
        numeric_dates.add(date)
        dated_keys.append((date, key))

    detached = deepcopy(dict(solution))
    detached_operations = detached["operations"]
    detached["operations"] = {
        key: detached_operations[key]
        for _, key in sorted(dated_keys, key=lambda item: item[0])
    }
    return detached


def wrap_official_checker(checker: Callable[[dict, dict], dict]) -> Callable[[dict, dict], dict]:
    """Wrap *checker* with the order-only in-memory schedule view."""

    if not callable(checker):
        raise TypeError("official checker must be callable")

    @wraps(checker)
    def ordered_checker(problem: dict, solution: dict) -> dict:
        return checker(problem, numeric_date_order_view(solution))

    setattr(ordered_checker, "operation_date_order_policy", POLICY)
    return ordered_checker

