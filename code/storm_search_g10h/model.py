"""Immutable evidence records for the G10H row-bitset planner."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Literal, Sequence

from storm_search.model import Assignment
from storm_search_g10e.model import CrossLayerWitness


def canonical_sha256(value: object) -> str:
    return sha256(
        json.dumps(
            value, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        ).encode("ascii")
    ).hexdigest()


def assignment_set_sha256(assignments: Sequence[Assignment]) -> str:
    return canonical_sha256(
        [list(item.canonical_tuple()) for item in sorted(assignments)]
    )


@dataclass(frozen=True, slots=True)
class G10HNTranscript:
    domain_sha256: str
    domain_size: int
    exclusion_sha256: str
    rng_binding_sha256: str
    status: Literal[
        "not_needed_t_empty", "selected", "exhausted_empty", "incomplete"
    ]
    draws: int
    accepted_raw_words: int
    rejected_raw_words: int
    rejected_prefix_count: int
    rejected_prefix_sha256: str
    selected_step: int | None
    selected_assignment: Assignment | None

    def __post_init__(self) -> None:
        for digest in (
            self.domain_sha256,
            self.exclusion_sha256,
            self.rng_binding_sha256,
            self.rejected_prefix_sha256,
        ):
            if len(digest) != 64:
                raise ValueError("G10H transcript hashes must be SHA-256 hex")
        counts = (
            self.domain_size,
            self.draws,
            self.accepted_raw_words,
            self.rejected_raw_words,
            self.rejected_prefix_count,
        )
        if any(value < 0 for value in counts):
            raise ValueError("G10H transcript counts must be nonnegative")
        if self.accepted_raw_words != self.draws:
            raise ValueError("every lazy permutation draw needs one accepted word")
        if (self.status == "selected") != (self.selected_assignment is not None):
            raise ValueError("only a selected transcript may carry an assignment")
        if self.status == "selected":
            if self.selected_step is None or self.selected_step != self.draws:
                raise ValueError("selected step and draw count disagree")
            if self.rejected_prefix_count != self.draws - 1:
                raise ValueError("selected N prefix must contain every prior draw")
        elif self.selected_step is not None:
            raise ValueError("an unselected transcript cannot carry a step")
        if self.status == "exhausted_empty" and not (
            self.draws == self.rejected_prefix_count == self.domain_size
        ):
            raise ValueError("exhausted N transcript must cover the complete domain")
        if self.draws > self.domain_size or self.rejected_prefix_count > self.draws:
            raise ValueError("N transcript exceeds its complete domain or draw prefix")
        if self.status == "not_needed_t_empty" and any(counts[1:]):
            raise ValueError("T-empty planning must not touch the N stream")

    def canonical_record(self) -> list[object]:
        return [
            self.domain_sha256,
            self.domain_size,
            self.exclusion_sha256,
            self.rng_binding_sha256,
            self.status,
            self.draws,
            self.accepted_raw_words,
            self.rejected_raw_words,
            self.rejected_prefix_count,
            self.rejected_prefix_sha256,
            self.selected_step,
            (
                list(self.selected_assignment.canonical_tuple())
                if self.selected_assignment is not None
                else None
            ),
        ]


@dataclass(frozen=True, slots=True)
class G10HTSelection:
    rng_binding_sha256: str
    selected_rank: int | None
    accepted_raw_words: int
    rejected_raw_words: int

    def __post_init__(self) -> None:
        if len(self.rng_binding_sha256) != 64:
            raise ValueError("T RNG binding must be a SHA-256 digest")
        if min(self.accepted_raw_words, self.rejected_raw_words) < 0:
            raise ValueError("T raw-word counts must be nonnegative")
        expected_accepted = int(self.selected_rank is not None)
        if self.accepted_raw_words != expected_accepted:
            raise ValueError("T selection must consume exactly one accepted raw word")
        if self.selected_rank is not None and self.selected_rank < 0:
            raise ValueError("selected T rank must be nonnegative")

    def canonical_record(self) -> list[object]:
        return [
            self.rng_binding_sha256,
            self.selected_rank,
            self.accepted_raw_words,
            self.rejected_raw_words,
        ]


@dataclass(frozen=True, slots=True)
class G10HPair:
    targeted_assignment: Assignment
    shared_assignment: Assignment
    witness: CrossLayerWitness

    def __post_init__(self) -> None:
        targeted = self.targeted_assignment
        shared = self.shared_assignment
        nonspatial = ("block_id", "bay_id", "orientation_index", "entry", "exit")
        if any(getattr(targeted, name) != getattr(shared, name) for name in nonspatial):
            raise ValueError("T and N must share every nonspatial field")
        if (targeted.x, targeted.y) == (shared.x, shared.y):
            raise ValueError("T and N must use different anchors")

    def canonical_record(self) -> list[object]:
        return [
            list(self.targeted_assignment.canonical_tuple()),
            list(self.shared_assignment.canonical_tuple()),
            self.witness.canonical_record(),
        ]


@dataclass(frozen=True, slots=True)
class G10HPlanStats:
    row_pair_iterations: int
    x_anchor_iterations: int
    geometry_row_pairs: int
    x_anchor_bit_operations: int
    unique_geometry_anchors: int
    c0_geometry_anchors: int
    targeted_anchor_count: int
    n_domain_size: int
    n_rejected_prefix_count: int
    screen_full_queries: int
    screen_candidate_merge_queries: int
    selected_reference_recheck_queries: int
    selected_m2_recheck_queries: int
    stopped_by_deadline: bool
    stopped_by_query_budget: bool

    def __post_init__(self) -> None:
        counts = self.canonical_record()[:-2]
        if any(type(value) is not int or value < 0 for value in counts):
            raise ValueError("G10H counters must be nonnegative integers")
        if self.c0_geometry_anchors > self.unique_geometry_anchors:
            raise ValueError("C0 anchors exceed geometry anchors")
        if self.geometry_row_pairs > self.row_pair_iterations:
            raise ValueError("eligible row pairs exceed all row-pair iterations")
        if self.x_anchor_bit_operations > self.x_anchor_iterations:
            raise ValueError("bit operations exceed all x-anchor iterations")
        if self.targeted_anchor_count > self.c0_geometry_anchors:
            raise ValueError("T anchors exceed screened geometry anchors")
        if self.n_rejected_prefix_count > self.n_domain_size:
            raise ValueError("N rejected prefix exceeds its domain")
        if self.stopped_by_deadline and self.stopped_by_query_budget:
            raise ValueError("only the first stop reason may be recorded")

    @property
    def stop_reason(self) -> Literal["budget", "timeout"] | None:
        if self.stopped_by_query_budget:
            return "budget"
        if self.stopped_by_deadline:
            return "timeout"
        return None

    def canonical_record(self) -> list[object]:
        return [
            self.row_pair_iterations,
            self.x_anchor_iterations,
            self.geometry_row_pairs,
            self.x_anchor_bit_operations,
            self.unique_geometry_anchors,
            self.c0_geometry_anchors,
            self.targeted_anchor_count,
            self.n_domain_size,
            self.n_rejected_prefix_count,
            self.screen_full_queries,
            self.screen_candidate_merge_queries,
            self.selected_reference_recheck_queries,
            self.selected_m2_recheck_queries,
            self.stopped_by_deadline,
            self.stopped_by_query_budget,
        ]


@dataclass(frozen=True, slots=True)
class G10HPlan:
    context_sha256: str
    descriptor_view_sha256: str
    parent_descriptor: tuple[int, int, int, int, int]
    targeted_assignments: tuple[Assignment, ...]
    targeted_witnesses: tuple[CrossLayerWitness, ...]
    targeted_set_sha256: str | None
    t_selection: G10HTSelection
    pair: G10HPair | None
    n_transcript: G10HNTranscript
    complete: bool
    stats: G10HPlanStats
    canonical_sha256: str

    @classmethod
    def build(
        cls,
        *,
        context_sha256: str,
        descriptor_view_sha256: str,
        parent_descriptor: tuple[int, int, int, int, int],
        targeted: Sequence[tuple[Assignment, CrossLayerWitness]],
        targeted_complete: bool,
        t_selection: G10HTSelection,
        pair: G10HPair | None,
        n_transcript: G10HNTranscript,
        complete: bool,
        stats: G10HPlanStats,
    ) -> "G10HPlan":
        frozen = tuple(sorted(targeted, key=lambda item: item[0].canonical_tuple()))
        assignments = tuple(item[0] for item in frozen) if targeted_complete else ()
        witnesses = tuple(item[1] for item in frozen) if targeted_complete else ()
        targeted_hash = assignment_set_sha256(assignments) if targeted_complete else None
        if targeted_complete and stats.targeted_anchor_count != len(assignments):
            raise ValueError("T count disagrees with the complete T set")
        selected_targeted_rank = t_selection.selected_rank
        if not targeted_complete and (
            assignments or witnesses or selected_targeted_rank is not None
        ):
            raise ValueError("an incomplete T scan cannot publish partial evidence")
        if selected_targeted_rank is not None and not (
            0 <= selected_targeted_rank < len(assignments)
        ):
            raise ValueError("selected T rank is outside the complete T set")
        if pair is not None:
            if not complete or selected_targeted_rank is None:
                raise ValueError("only a complete plan may publish a pair")
            if pair.targeted_assignment != assignments[selected_targeted_rank]:
                raise ValueError("pair T differs from its selected rank")
        payload = {
            "context_sha256": context_sha256,
            "descriptor_view_sha256": descriptor_view_sha256,
            "parent_descriptor": list(parent_descriptor),
            "targeted": [
                [list(assignment.canonical_tuple()), witness.canonical_record()]
                for assignment, witness in zip(assignments, witnesses, strict=True)
            ],
            "targeted_set_sha256": targeted_hash,
            "t_selection": t_selection.canonical_record(),
            "pair": pair.canonical_record() if pair else None,
            "n_transcript": n_transcript.canonical_record(),
            "complete": complete,
            "stats": stats.canonical_record(),
        }
        return cls(
            context_sha256,
            descriptor_view_sha256,
            parent_descriptor,
            assignments,
            witnesses,
            targeted_hash,
            t_selection,
            pair,
            n_transcript,
            complete,
            stats,
            canonical_sha256(payload),
        )


__all__ = [
    "G10HNTranscript",
    "G10HPair",
    "G10HPlan",
    "G10HPlanStats",
    "G10HTSelection",
    "assignment_set_sha256",
    "canonical_sha256",
]




