"""Frozen, representation-neutral ALNS search shell for Gate G4B.

The package deliberately contains no concrete Full, Merge, Reference, or M2
adapter.  Gate G7 supplies those adapters without changing this search shell.
"""

from .engine import ALNSEngine
from .model import Assignment, FeasibilityAdapter, SearchProblem, SearchResult
from .settings import SearchSettings, load_settings

__all__ = [
    "ALNSEngine",
    "Assignment",
    "FeasibilityAdapter",
    "SearchProblem",
    "SearchResult",
    "SearchSettings",
    "load_settings",
]
