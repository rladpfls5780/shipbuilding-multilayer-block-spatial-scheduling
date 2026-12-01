"""Input-only calendar bound shared by initialization and candidate generation."""

from __future__ import annotations

from .model import SearchProblem


def calendar_horizon(problem: SearchProblem) -> int:
    """Return max release + sum processing under the integer-date contract.

    This bound admits a serial construction whenever every block fits a bay.
    Event-time compression also preserves an optimum within this bound; see
    proofs/CALENDAR_HORIZON.md.  Due dates and objective values are not inputs.
    """

    if not problem.blocks:
        raise ValueError("calendar horizon requires at least one block")
    max_release = 0
    total_processing = 0
    for block_id, block in enumerate(problem.blocks):
        release = block["release_time"]
        processing = block["processing_time"]
        if type(release) is not int or release < 0:
            raise ValueError(f"block {block_id} release must be a nonnegative integer")
        if type(processing) is not int or processing < 1:
            raise ValueError(f"block {block_id} processing must be a positive integer")
        max_release = max(max_release, release)
        total_processing += processing
    return max_release + total_processing


__all__ = ["calendar_horizon"]
