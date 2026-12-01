"""Immutable records for the G10E screened paired candidate layer.

G10E keeps the frozen G10 implementation intact.  A slot is emitted only when
one parent descriptor has both a Full-only targeted anchor (``T``) and a
shared-space control anchor (``N``).  The two arms therefore differ only in
their integer ``x``/``y`` anchor.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256
import json
from typing import Literal, Sequence

from storm_search.model import Assignment


Cell = tuple[int, int]
CandidateOrigin = Literal["core", "augmentation"]
G10EPolicy = Literal["targeted", "shared"]


def _hash_payload(value: object) -> str:
    return sha256(
        json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode(
            "ascii"
        )
    ).hexdigest()


def _assignment_set_hash(assignments: Sequence[Assignment]) -> str:
    records = sorted(item.canonical_tuple() for item in assignments)
    return _hash_payload([list(record) for record in records])


@dataclass(frozen=True, slots=True)
class CrossLayerWitness:
    """One upper-band overlap formed by different physical layers.

    Full acceptance rules out a same-layer overlap.  The witness is therefore
    symmetric: either the candidate or the resident (or both) may contribute
    the cell only through upper-layer merging.
    """

    resident_assignment: tuple[int, ...]
    candidate_physical_layer: int
    resident_physical_layer: int
    candidate_local_cell: Cell
    resident_local_cell: Cell
    aligned_global_cell: Cell

    def __post_init__(self) -> None:
        if len(self.resident_assignment) != 7 or any(
            type(value) is not int for value in self.resident_assignment
        ):
            raise ValueError("resident assignment must be seven integers")
        if self.candidate_physical_layer <= 0 or self.resident_physical_layer <= 0:
            raise ValueError("cross-layer witness must use upper physical layers")
        if self.candidate_physical_layer == self.resident_physical_layer:
            raise ValueError("cross-layer witness requires distinct physical layers")
        for name, cell in (
            ("candidate local cell", self.candidate_local_cell),
            ("resident local cell", self.resident_local_cell),
            ("aligned global cell", self.aligned_global_cell),
        ):
            if len(cell) != 2 or any(type(value) is not int for value in cell):
                raise ValueError(f"{name} must contain two integers")

    def canonical_record(self) -> list[object]:
        return [
            list(self.resident_assignment),
            self.candidate_physical_layer,
            self.resident_physical_layer,
            list(self.candidate_local_cell),
            list(self.resident_local_cell),
            list(self.aligned_global_cell),
        ]


@dataclass(frozen=True, slots=True)
class DeltaPredicateResult:
    """Result of checking only constraints that can involve the candidate."""

    accepted: bool
    reject_code: str | None = None
    witness: CrossLayerWitness | None = None

    def __post_init__(self) -> None:
        if self.accepted:
            if self.reject_code is not None or self.witness is not None:
                raise ValueError("an accepted delta result cannot carry rejection data")
        elif not self.reject_code:
            raise ValueError("a rejected delta result requires a reject code")
        if self.witness is not None and self.reject_code != "C1_OVERLAP":
            raise ValueError("a Merge-extra witness only certifies C1_OVERLAP")


@dataclass(frozen=True, slots=True)
class ScreenedPairSlot:
    """A T/N pair with identical non-spatial fields and different anchors."""

    slot_id: int
    parent_core_index: int
    parent_assignment: Assignment
    targeted_assignment: Assignment
    shared_assignment: Assignment
    witness: CrossLayerWitness
    tie_priority: int = -1

    def __post_init__(self) -> None:
        if self.slot_id < 0 or self.parent_core_index < 0:
            raise ValueError("slot and parent indices must be nonnegative")
        if self.tie_priority < -1:
            raise ValueError("tie_priority is invalid")
        expected = self.parent_descriptor()
        for label, assignment in (
            ("targeted", self.targeted_assignment),
            ("shared", self.shared_assignment),
        ):
            observed = (
                assignment.block_id,
                assignment.bay_id,
                assignment.orientation_index,
                assignment.entry,
                assignment.exit,
            )
            if observed != expected:
                raise ValueError(f"{label} assignment changed a parent field")
        if (
            self.targeted_assignment.x,
            self.targeted_assignment.y,
        ) == (
            self.shared_assignment.x,
            self.shared_assignment.y,
        ):
            raise ValueError("T and N must use distinct anchors")

    def parent_descriptor(self) -> tuple[int, int, int, int, int]:
        item = self.parent_assignment
        return (
            item.block_id,
            item.bay_id,
            item.orientation_index,
            item.entry,
            item.exit,
        )

    def with_priority(self, priority: int) -> "ScreenedPairSlot":
        if priority < 0:
            raise ValueError("tie priority must be nonnegative")
        return replace(self, tie_priority=priority)

    def canonical_record(self) -> list[object]:
        return [
            self.slot_id,
            self.parent_core_index,
            list(self.parent_assignment.canonical_tuple()),
            list(self.targeted_assignment.canonical_tuple()),
            list(self.shared_assignment.canonical_tuple()),
            self.witness.canonical_record(),
            self.tie_priority,
        ]


@dataclass(frozen=True, slots=True)
class DescriptorScreenRecord:
    """Replayable outcome-free screen transcript for one unique descriptor."""

    descriptor: tuple[int, int, int, int, int]
    parent_core_index: int
    c0_domain_size: int
    excluded_core_count: int
    excluded_used_count: int
    anchors_considered: int
    full_pass_count: int
    targeted_count: int
    shared_count: int
    targeted_set_sha256: str
    shared_set_sha256: str
    complete: bool
    selected_targeted_rank: int | None = None
    selected_shared_rank: int | None = None
    selected_targeted_assignment: tuple[int, ...] | None = None
    selected_shared_assignment: tuple[int, ...] | None = None

    def __post_init__(self) -> None:
        if len(self.descriptor) != 5 or any(
            type(value) is not int for value in self.descriptor
        ):
            raise ValueError("descriptor must contain five integers")
        counts = (
            self.parent_core_index,
            self.c0_domain_size,
            self.excluded_core_count,
            self.excluded_used_count,
            self.anchors_considered,
            self.full_pass_count,
            self.targeted_count,
            self.shared_count,
        )
        if any(value < 0 for value in counts):
            raise ValueError("descriptor counters must be nonnegative")
        if self.anchors_considered + self.excluded_core_count + self.excluded_used_count > self.c0_domain_size:
            raise ValueError("descriptor screening exceeds its C0 domain")
        if self.full_pass_count > self.anchors_considered:
            raise ValueError("Full-pass count exceeds considered anchors")
        for digest in (self.targeted_set_sha256, self.shared_set_sha256):
            if len(digest) != 64:
                raise ValueError("descriptor set hash must be SHA-256 hex")
        selected = (
            self.selected_targeted_rank,
            self.selected_shared_rank,
            self.selected_targeted_assignment,
            self.selected_shared_assignment,
        )
        if any(value is None for value in selected) and any(
            value is not None for value in selected
        ):
            raise ValueError("descriptor selection metadata must be all present or absent")
        if self.selected_targeted_rank is not None:
            if not self.complete:
                raise ValueError("an incomplete descriptor cannot select a pair")
            if not 0 <= self.selected_targeted_rank < self.targeted_count:
                raise ValueError("targeted selection rank is outside its set")
            assert self.selected_shared_rank is not None
            if not 0 <= self.selected_shared_rank < self.shared_count:
                raise ValueError("shared selection rank is outside its set")
            for assignment in (
                self.selected_targeted_assignment,
                self.selected_shared_assignment,
            ):
                if assignment is None or len(assignment) != 7 or any(
                    type(value) is not int for value in assignment
                ):
                    raise ValueError("selected assignment must be seven integers")

    @classmethod
    def build(
        cls,
        *,
        descriptor: tuple[int, int, int, int, int],
        parent_core_index: int,
        c0_domain_size: int,
        excluded_core_count: int,
        excluded_used_count: int,
        anchors_considered: int,
        full_pass_count: int,
        targeted: Sequence[Assignment],
        shared: Sequence[Assignment],
        complete: bool,
        selected_targeted_rank: int | None = None,
        selected_shared_rank: int | None = None,
    ) -> "DescriptorScreenRecord":
        targeted_frozen = tuple(sorted(targeted, key=Assignment.canonical_tuple))
        shared_frozen = tuple(sorted(shared, key=Assignment.canonical_tuple))
        selected_targeted = (
            targeted_frozen[selected_targeted_rank].canonical_tuple()
            if selected_targeted_rank is not None
            else None
        )
        selected_shared = (
            shared_frozen[selected_shared_rank].canonical_tuple()
            if selected_shared_rank is not None
            else None
        )
        return cls(
            descriptor,
            parent_core_index,
            c0_domain_size,
            excluded_core_count,
            excluded_used_count,
            anchors_considered,
            full_pass_count,
            len(targeted_frozen),
            len(shared_frozen),
            _assignment_set_hash(targeted_frozen),
            _assignment_set_hash(shared_frozen),
            complete,
            selected_targeted_rank,
            selected_shared_rank,
            selected_targeted,
            selected_shared,
        )

    def canonical_record(self) -> list[object]:
        return [
            list(self.descriptor),
            self.parent_core_index,
            self.c0_domain_size,
            self.excluded_core_count,
            self.excluded_used_count,
            self.anchors_considered,
            self.full_pass_count,
            self.targeted_count,
            self.shared_count,
            self.targeted_set_sha256,
            self.shared_set_sha256,
            self.complete,
            self.selected_targeted_rank,
            self.selected_shared_rank,
            list(self.selected_targeted_assignment) if self.selected_targeted_assignment else None,
            list(self.selected_shared_assignment) if self.selected_shared_assignment else None,
        ]


@dataclass(frozen=True, slots=True)
class ScreenedPlanStats:
    requested_slots: int
    materialized_slots: int
    core_parent_count: int
    unique_descriptor_count: int
    screened_parent_count: int
    paired_parent_count: int
    anchors_considered: int
    full_accepted_anchors: int
    targeted_anchor_count: int
    shared_anchor_count: int
    screen_full_queries: int
    screen_candidate_merge_queries: int
    selected_reference_recheck_queries: int
    selected_m2_recheck_queries: int
    stopped_by_deadline: bool
    stopped_by_query_budget: bool

    def __post_init__(self) -> None:
        counts = (
            self.requested_slots,
            self.materialized_slots,
            self.core_parent_count,
            self.unique_descriptor_count,
            self.screened_parent_count,
            self.paired_parent_count,
            self.anchors_considered,
            self.full_accepted_anchors,
            self.targeted_anchor_count,
            self.shared_anchor_count,
            self.screen_full_queries,
            self.screen_candidate_merge_queries,
            self.selected_reference_recheck_queries,
            self.selected_m2_recheck_queries,
        )
        if any(value < 0 for value in counts):
            raise ValueError("plan counters must be nonnegative")
        if self.materialized_slots > self.requested_slots:
            raise ValueError("materialized slots exceed requested slots")
        if self.unique_descriptor_count > self.core_parent_count:
            raise ValueError("unique descriptors exceed core rows")
        if self.screened_parent_count > self.unique_descriptor_count:
            raise ValueError("screened parent count exceeds unique descriptors")
        if self.paired_parent_count > self.screened_parent_count:
            raise ValueError("paired parent count exceeds screened parents")
        if self.materialized_slots > self.paired_parent_count:
            raise ValueError("materialized slots exceed paired parents")
        if self.full_accepted_anchors > self.anchors_considered:
            raise ValueError("Full-accepted count exceeds screened anchors")
        if self.screen_full_queries != self.anchors_considered:
            raise ValueError("every considered anchor requires one Full screen")
        if self.screen_candidate_merge_queries > self.full_accepted_anchors:
            raise ValueError("local-Merge screens exceed Full-pass anchors")
        stopped = self.stopped_by_deadline or self.stopped_by_query_budget
        missing_merge = (
            self.full_accepted_anchors - self.screen_candidate_merge_queries
        )
        if missing_merge > int(stopped):
            raise ValueError(
                "only the final stopped Full-pass anchor may lack a Merge screen"
            )
        if self.stopped_by_deadline and self.stopped_by_query_budget:
            raise ValueError("a plan must preserve its first stop reason")

    @property
    def stop_reason(self) -> Literal["budget", "timeout"] | None:
        if self.stopped_by_query_budget:
            return "budget"
        if self.stopped_by_deadline:
            return "timeout"
        return None

    # Compatibility views consumed by the additive G10 engine subclass.  No
    # fallback exists: every materialized slot has one targeted T anchor.
    @property
    def geometry_eligible_parent_count(self) -> int:
        return self.paired_parent_count

    @property
    def raw_attempts(self) -> int:
        return self.anchors_considered

    @property
    def alignment_attempts(self) -> int:
        return self.anchors_considered

    @property
    def neutral_draw_attempts(self) -> int:
        return 0

    @property
    def guided_slots(self) -> int:
        return self.materialized_slots

    @property
    def neutral_fallback_slots(self) -> int:
        return 0


@dataclass(frozen=True, slots=True)
class ScreenedPairPlan:
    block_id: int
    slots: tuple[ScreenedPairSlot, ...]
    descriptor_records: tuple[DescriptorScreenRecord, ...]
    complete: bool
    stats: ScreenedPlanStats
    canonical_sha256: str

    @classmethod
    def build(
        cls,
        *,
        block_id: int,
        slots: Sequence[ScreenedPairSlot],
        descriptor_records: Sequence[DescriptorScreenRecord],
        complete: bool,
        stats: ScreenedPlanStats,
    ) -> "ScreenedPairPlan":
        frozen = tuple(slots)
        records = tuple(descriptor_records)
        if stats.materialized_slots != len(frozen):
            raise ValueError("plan stats do not match slot records")
        if [slot.slot_id for slot in frozen] != list(range(len(frozen))):
            raise ValueError("slot IDs must be contiguous")
        if sorted(slot.tie_priority for slot in frozen) != list(range(len(frozen))):
            raise ValueError("tie priorities must be a shared permutation")
        if any(slot.parent_assignment.block_id != block_id for slot in frozen):
            raise ValueError("a plan cannot mix repaired block IDs")
        if len({record.descriptor for record in records}) != len(records):
            raise ValueError("descriptor records cannot repeat a descriptor")
        if stats.screened_parent_count != sum(record.complete for record in records):
            raise ValueError("screened-parent count disagrees with descriptor records")
        payload = {
            "block_id": block_id,
            "complete": complete,
            "slots": [slot.canonical_record() for slot in frozen],
            "descriptor_records": [record.canonical_record() for record in records],
            "stats": [
                stats.requested_slots,
                stats.materialized_slots,
                stats.core_parent_count,
                stats.unique_descriptor_count,
                stats.screened_parent_count,
                stats.paired_parent_count,
                stats.anchors_considered,
                stats.full_accepted_anchors,
                stats.targeted_anchor_count,
                stats.shared_anchor_count,
                stats.screen_full_queries,
                stats.screen_candidate_merge_queries,
                stats.selected_reference_recheck_queries,
                stats.selected_m2_recheck_queries,
                stats.stopped_by_deadline,
                stats.stopped_by_query_budget,
            ],
        }
        return cls(block_id, frozen, records, complete, stats, _hash_payload(payload))


@dataclass(frozen=True, slots=True)
class G10ECandidate:
    assignment: Assignment
    rank_group: int
    tie_priority: int
    origin: CandidateOrigin
    source: str
    augmentation_slot: int | None = None
    matched_slot: ScreenedPairSlot | None = None

    def __post_init__(self) -> None:
        if self.rank_group != (0 if self.origin == "augmentation" else 1):
            raise ValueError("rank_group and origin disagree")
        if self.tie_priority < 0:
            raise ValueError("tie_priority must be nonnegative")
        if self.origin == "augmentation":
            if self.augmentation_slot is None or self.matched_slot is None:
                raise ValueError("augmentation candidates require slot metadata")
            if self.augmentation_slot != self.matched_slot.slot_id:
                raise ValueError("candidate and slot IDs disagree")
            if self.tie_priority != self.matched_slot.tie_priority:
                raise ValueError("candidate and slot priorities disagree")
            if self.source == "targeted":
                expected = self.matched_slot.targeted_assignment
            elif self.source == "shared":
                expected = self.matched_slot.shared_assignment
            else:
                raise ValueError("G10E augmentation source must be targeted or shared")
            if self.assignment != expected:
                raise ValueError("candidate assignment and selected arm disagree")
        elif self.augmentation_slot is not None or self.matched_slot is not None:
            raise ValueError("core candidates cannot carry slot metadata")

    @property
    def stratum(self) -> str:
        if self.origin == "core":
            return "core"
        return "T" if self.source == "targeted" else "N"

    def ranking_key(self, objective: float) -> tuple[float, int, int, tuple[int, ...]]:
        return (
            objective,
            self.rank_group,
            self.tie_priority,
            self.assignment.canonical_tuple(),
        )

    def canonical_record(self) -> list[object]:
        return [
            list(self.assignment.canonical_tuple()),
            self.rank_group,
            self.tie_priority,
            self.origin,
            self.source,
            self.augmentation_slot,
            self.matched_slot.canonical_record() if self.matched_slot else None,
        ]


@dataclass(frozen=True, slots=True)
class G10ECandidatePool:
    block_id: int
    candidates: tuple[G10ECandidate, ...]
    complete: bool
    raw_draws: int
    canonical_sha256: str
    core_sha256: str
    matched_plan: ScreenedPairPlan

    @property
    def plan_stats(self) -> ScreenedPlanStats:
        return self.matched_plan.stats

    @property
    def stop_reason(self) -> Literal["budget", "timeout"] | None:
        return self.matched_plan.stats.stop_reason

    @classmethod
    def build(
        cls,
        *,
        block_id: int,
        candidates: Sequence[G10ECandidate],
        complete: bool,
        raw_draws: int,
        core_sha256: str,
        matched_plan: ScreenedPairPlan,
    ) -> "G10ECandidatePool":
        frozen = tuple(candidates)
        keys = [item.assignment.canonical_tuple() for item in frozen]
        if len(keys) != len(set(keys)):
            raise ValueError("a G10E pool cannot repeat an assignment")
        if any(item.assignment.block_id != block_id for item in frozen):
            raise ValueError("a G10E pool cannot mix block IDs")
        seen_augmentation = False
        for item in frozen:
            if item.origin == "augmentation":
                seen_augmentation = True
            elif seen_augmentation:
                raise ValueError("the frozen core must remain the ordered prefix")
        if complete != matched_plan.complete:
            raise ValueError("pool and plan completeness disagree")
        payload = [item.canonical_record() for item in frozen]
        return cls(
            block_id,
            frozen,
            complete,
            raw_draws,
            _hash_payload(payload),
            core_sha256,
            matched_plan,
        )


__all__ = [
    "DeltaPredicateResult",
    "DescriptorScreenRecord",
    "G10ECandidate",
    "G10ECandidatePool",
    "G10EPolicy",
    "CrossLayerWitness",
    "ScreenedPairPlan",
    "ScreenedPairSlot",
    "ScreenedPlanStats",
]
