"""Transactional delta rollback for the incremental M2 evaluator.

This module deliberately leaves :mod:`storm_core.accelerated` unchanged.  It
adds an evaluator whose ordinary evaluation, commit and removal semantics are
identical to :class:`~storm_core.accelerated.AcceleratedEvaluator`, while a
rollback restores only assignments that differ from an evaluator-minted
checkpoint.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from weakref import ReferenceType, WeakValueDictionary, ref

import numpy as np

from .accelerated import AcceleratedEvaluator, PackedPlacement
from .contract import (
    ContractViolation,
    LogicalAssignment,
    LogicalState,
    Proposal,
    RasterEvalResult,
)
from .masks import MaskFactory, Representation


@dataclass(frozen=True, slots=True, weakref_slot=True)
class TransactionalM2Checkpoint:
    """Opaque, evaluator-owned checkpoint used by transactional rollback.

    A checkpoint is valid only while the evaluator that minted this exact
    object keeps it in its private issuance registry.  Consequently, copying
    the fields, replacing a field, replaying a consumed checkpoint, or using a
    checkpoint from another evaluator all fail before state mutation.
    """

    context_sha256: str
    state: LogicalState
    sequence: int
    state_sha256: str
    seal_sha256: str


@dataclass(frozen=True, slots=True)
class _CheckpointRecord:
    """Evaluator-owned rollback authority, separate from its public handle."""

    context_sha256: str
    state: LogicalState
    sequence: int
    state_sha256: str
    seal_sha256: str
    handle_ref: ReferenceType[TransactionalM2Checkpoint]


@dataclass(frozen=True, slots=True)
class _RollbackSnapshot:
    """Touched-field snapshot used only to make exceptional rollback atomic."""

    state: LogicalState
    state_sha256: str
    counts: dict[tuple[int, int], object | None]
    words: dict[tuple[int, int], object | None]
    events: dict[tuple[int, int, str], frozenset[int] | None]
    placements: dict[int, PackedPlacement | None]


@dataclass(frozen=True, slots=True)
class TransactionalCounters:
    """Auditable mutation work performed by one evaluator.

    ``add_cell_work`` and ``remove_cell_work`` count contributor updates retained
    by successful public mutations, one unit for each
    ``(date, band, raster-cell)`` increment or decrement.  They include ordinary
    commits/removals and completed rollback deltas, but not internally aborted
    work that is restored before return.  ``rollback_count`` counts successful
    rollbacks.
    ``rollback_changed_assignments`` is the cumulative number of distinct block
    IDs whose assignment differed at those rollbacks.  ``full_rebuild_count``
    counts actual calls to ``_rebuild_components`` while rollback is active.
    ``component_rebuild_calls_total`` counts every such call, including initial
    or explicit state binding and independent audits.  Comparing the total
    before and after a hot transaction distinguishes delta rollback from those
    intentional cold/audit rebuilds.
    """

    add_cell_work: int
    remove_cell_work: int
    rollback_count: int
    rollback_changed_assignments: int
    full_rebuild_count: int
    component_rebuild_calls_total: int

    def as_record(self) -> dict[str, int]:
        return {
            "add_cell_work": self.add_cell_work,
            "remove_cell_work": self.remove_cell_work,
            "rollback_count": self.rollback_count,
            "rollback_changed_assignments": self.rollback_changed_assignments,
            "full_rebuild_count": self.full_rebuild_count,
            "component_rebuild_calls_total": self.component_rebuild_calls_total,
        }


class TransactionalAcceleratedEvaluator(AcceleratedEvaluator):
    """M2 evaluator with evaluator-owned checkpoints and inverse-delta rollback."""

    backend_name = "transactional_incremental_versioned_bitpacked"
    _CHECKPOINT_SCHEMA = "storm-transactional-m2-checkpoint-v1"

    def __init__(
        self,
        problem: dict,
        representation: Representation,
        initial_state: LogicalState | None = None,
        *,
        mask_factory: MaskFactory | None = None,
    ) -> None:
        # These fields must exist before ``super().__init__`` because an initial
        # state binds through the virtual ``_rebuild_components`` method.
        self._transaction_component_rebuild_calls_total = 0
        self._transaction_rollback_full_rebuild_count = 0
        self._transaction_rollback_active = False
        super().__init__(
            problem,
            representation,
            initial_state,
            mask_factory=mask_factory,
        )
        self._transaction_checkpoint_registry: WeakValueDictionary[
            int, TransactionalM2Checkpoint
        ] = WeakValueDictionary()
        self._transaction_checkpoint_records: dict[int, _CheckpointRecord] = {}
        self._transaction_add_cell_work = 0
        self._transaction_remove_cell_work = 0
        self._transaction_rollback_count = 0
        self._transaction_rollback_changed_assignments = 0

    def _rebuild_components(self, state: LogicalState):
        """Instrument every real component rebuild without changing its result."""

        self._transaction_component_rebuild_calls_total += 1
        if self._transaction_rollback_active:
            self._transaction_rollback_full_rebuild_count += 1
        return super()._rebuild_components(state)

    @property
    def transaction_counters(self) -> TransactionalCounters:
        """Return an immutable snapshot of transaction work counters."""

        return TransactionalCounters(
            add_cell_work=self._transaction_add_cell_work,
            remove_cell_work=self._transaction_remove_cell_work,
            rollback_count=self._transaction_rollback_count,
            rollback_changed_assignments=(
                self._transaction_rollback_changed_assignments
            ),
            full_rebuild_count=self._transaction_rollback_full_rebuild_count,
            component_rebuild_calls_total=(
                self._transaction_component_rebuild_calls_total
            ),
        )

    @property
    def active_checkpoint_count(self) -> int:
        """Number of still-valid evaluator-minted checkpoints."""

        return len(self._transaction_checkpoint_records)

    @classmethod
    def _checkpoint_seal(
        cls,
        *,
        context_sha256: str,
        state_sha256: str,
        sequence: int,
    ) -> str:
        payload = {
            "context_sha256": context_sha256,
            "schema": cls._CHECKPOINT_SCHEMA,
            "sequence": sequence,
            "state_sha256": state_sha256,
        }
        encoded = json.dumps(
            payload,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")
        return sha256(encoded).hexdigest()

    @staticmethod
    def _cell_work(
        assignment: LogicalAssignment,
        placement: PackedPlacement,
    ) -> int:
        cells_per_date = sum(len(indices) for indices in placement.cells)
        return (assignment.exit - assignment.entry) * cells_per_date

    def _preflight_remove(self, assignment: LogicalAssignment) -> PackedPlacement:
        """Check the same sparse cells as M2 without a Python loop per cell."""

        placement = self._placements.get(assignment.block_id)
        if placement is None:
            raise ContractViolation("INTERNAL_STATE_MISMATCH", "placement is missing")
        indexed_bands = []
        for indices in placement.cells:
            cells = np.asarray(indices, dtype=np.intp)
            word_indices = cells // 64
            bit_masks = np.left_shift(np.uint64(1), (cells % 64).astype(np.uint64))
            indexed_bands.append((cells, word_indices, bit_masks))
        for date in range(assignment.entry, assignment.exit):
            counts = self._counts.get((assignment.bay_id, date))
            if counts is None:
                raise ContractViolation("INTERNAL_STATE_MISMATCH", "count field is missing")
            words = self._occupancy_words.get((assignment.bay_id, date))
            if words is None or words.shape != placement.words.shape:
                raise ContractViolation(
                    "INTERNAL_STATE_MISMATCH", "packed field is missing or malformed"
                )
            for band, (cells, word_indices, bit_masks) in enumerate(indexed_bands):
                if not cells.size:
                    continue
                if np.any(counts[band, cells] == 0):
                    raise ContractViolation("INTERNAL_STATE_MISMATCH", "count underflow")
                if np.any(np.bitwise_and(words[band, word_indices], bit_masks) == 0):
                    raise ContractViolation(
                        "INTERNAL_STATE_MISMATCH",
                        "packed occupancy is absent before remove",
                    )
        for event_key in (
            (assignment.entry, assignment.bay_id, "entry"),
            (assignment.exit, assignment.bay_id, "exit"),
        ):
            if assignment.block_id not in self._events.get(event_key, set()):
                raise ContractViolation(
                    "INTERNAL_STATE_MISMATCH", "event is missing before remove"
                )
        return placement

    def _remove_fields(self, assignment: LogicalAssignment, *, bump_version: bool) -> None:
        """Apply the scalar M2 removal exactly, including shared packed words."""

        placement = self._preflight_remove(assignment)
        indexed_bands = tuple(np.asarray(indices, dtype=np.intp) for indices in placement.cells)
        self._certified = False
        bay_id = assignment.bay_id
        for date in range(assignment.entry, assignment.exit):
            key = (bay_id, date)
            counts = self._counts[key]
            words = self._occupancy_words[key]
            for band, cells in enumerate(indexed_bands):
                if not cells.size:
                    continue
                # PackedPlacement validates unique sparse cell indices, so this
                # scatter updates every contributor exactly once.
                previous = counts[band, cells]
                counts[band, cells] = previous - 1
                cleared = cells[previous == 1]
                if cleared.size:
                    word_indices = cleared // 64
                    bits = np.left_shift(np.uint64(1), (cleared % 64).astype(np.uint64))
                    # Several cells commonly share one word. Buffered fancy-index
                    # &= would lose clears; ufunc.at accumulates every mask.
                    np.bitwise_and.at(words[band], word_indices, np.bitwise_not(bits))
            if not counts.any():
                del self._counts[key]
                del self._occupancy_words[key]
        for key in (
            (assignment.entry, bay_id, "entry"),
            (assignment.exit, bay_id, "exit"),
        ):
            movers = self._events[key]
            movers.remove(assignment.block_id)
            if not movers:
                del self._events[key]
        del self._placements[assignment.block_id]
        self._state = self._state.without(assignment.block_id)
        self._state_digest = self._state.digest()
        self._invalidate_audit_rebuild()
        self._certified = True
        if bump_version:
            self._bay_versions[bay_id] += 1
            self._invalidate_bay_cache(bay_id)

    def _add_fields(self, assignment: LogicalAssignment, *, bump_version: bool) -> None:
        """Apply the scalar M2 addition with repeated-word-safe vector updates."""

        placement = self._placement(assignment)
        self._preflight_add(assignment, placement)
        indexed_bands = tuple(np.asarray(indices, dtype=np.intp) for indices in placement.cells)
        self._certified = False
        bay_id = assignment.bay_id
        for date in range(assignment.entry, assignment.exit):
            key = (bay_id, date)
            # Avoid allocating and discarding a complete empty bay field when
            # another contributor has already materialized this date.
            counts = self._counts.get(key)
            if counts is None:
                counts = self._empty_counts(bay_id)
                self._counts[key] = counts
            words = self._occupancy_words.get(key)
            if words is None:
                words = self._empty_words(bay_id)
                self._occupancy_words[key] = words
            for band, cells in enumerate(indexed_bands):
                if not cells.size:
                    continue
                previous = counts[band, cells]
                counts[band, cells] = previous + 1
                occupied = cells[previous == 0]
                if occupied.size:
                    word_indices = occupied // 64
                    bits = np.left_shift(np.uint64(1), (occupied % 64).astype(np.uint64))
                    np.bitwise_or.at(words[band], word_indices, bits)
        self._events.setdefault((assignment.entry, bay_id, "entry"), set()).add(
            assignment.block_id
        )
        self._events.setdefault((assignment.exit, bay_id, "exit"), set()).add(
            assignment.block_id
        )
        self._placements[assignment.block_id] = placement
        self._state = self._state.with_assignment(assignment)
        self._state_digest = self._state.digest()
        self._invalidate_audit_rebuild()
        self._certified = True
        if bump_version:
            self._bay_versions[bay_id] += 1
            self._invalidate_bay_cache(bay_id)

    def checkpoint(self) -> TransactionalM2Checkpoint:
        """Mint an opaque checkpoint for this evaluator's current state."""

        self._assert_bound_state(self._state)
        self._checkpoint_sequence += 1
        sequence = self._checkpoint_sequence
        state_sha256 = self._state.digest()
        checkpoint = TransactionalM2Checkpoint(
            context_sha256=self._context_sha256,
            state=self._state,
            sequence=sequence,
            state_sha256=state_sha256,
            seal_sha256=self._checkpoint_seal(
                context_sha256=self._context_sha256,
                state_sha256=state_sha256,
                sequence=sequence,
            ),
        )
        owner_ref = ref(self)

        def retire_record(
            dead_handle: ReferenceType[TransactionalM2Checkpoint],
        ) -> None:
            owner = owner_ref()
            if owner is None:
                return
            record = owner._transaction_checkpoint_records.get(sequence)
            if record is not None and record.handle_ref is dead_handle:
                owner._transaction_checkpoint_records.pop(sequence, None)

        handle_ref = ref(checkpoint, retire_record)
        self._transaction_checkpoint_registry[sequence] = checkpoint
        self._transaction_checkpoint_records[sequence] = _CheckpointRecord(
            context_sha256=self._context_sha256,
            state=self._state,
            sequence=sequence,
            state_sha256=state_sha256,
            seal_sha256=checkpoint.seal_sha256,
            handle_ref=handle_ref,
        )
        return checkpoint

    def _validate_checkpoint(
        self, checkpoint: TransactionalM2Checkpoint
    ) -> _CheckpointRecord:
        if type(checkpoint) is not TransactionalM2Checkpoint:
            raise ContractViolation(
                "INVALID_CHECKPOINT_TYPE",
                "transactional rollback requires its exact checkpoint type",
            )
        if checkpoint.context_sha256 != self._context_sha256:
            raise ContractViolation("CHECKPOINT_CONTEXT_MISMATCH", "wrong evaluator context")
        if type(checkpoint.sequence) is not int or checkpoint.sequence <= 0:
            raise ContractViolation("CHECKPOINT_CHANGED", "invalid checkpoint sequence")
        issued = self._transaction_checkpoint_registry.get(checkpoint.sequence)
        record = self._transaction_checkpoint_records.get(checkpoint.sequence)
        if (
            issued is not checkpoint
            or record is None
            or record.handle_ref() is not checkpoint
        ):
            raise ContractViolation(
                "CHECKPOINT_NOT_ISSUED",
                "checkpoint is foreign, forged, expired, or already consumed",
            )
        if (
            checkpoint.context_sha256 != record.context_sha256
            or checkpoint.sequence != record.sequence
            or checkpoint.state is not record.state
            or checkpoint.state_sha256 != record.state_sha256
            or checkpoint.seal_sha256 != record.seal_sha256
        ):
            raise ContractViolation("CHECKPOINT_CHANGED", "checkpoint fields changed")
        if type(record.state) is not LogicalState:
            raise ContractViolation("CHECKPOINT_CHANGED", "checkpoint state type changed")
        actual_state_sha256 = record.state.digest()
        if actual_state_sha256 != record.state_sha256:
            raise ContractViolation("CHECKPOINT_CHANGED", "checkpoint state changed")
        expected_seal = self._checkpoint_seal(
            context_sha256=record.context_sha256,
            state_sha256=record.state_sha256,
            sequence=record.sequence,
        )
        if record.seal_sha256 != expected_seal:
            raise ContractViolation("CHECKPOINT_CHANGED", "checkpoint seal changed")
        self._assert_bound_state(self._state)
        return record

    def commit(self, proposal: Proposal) -> RasterEvalResult:
        """Commit through M2 and count only a successful contributor delta."""

        result = super().commit(proposal)
        if result.accepted:
            assignment = proposal.to_assignment()
            placement = self._placements[assignment.block_id]
            self._transaction_add_cell_work += self._cell_work(
                assignment, placement
            )
        return result

    def remove(self, block_id: int) -> LogicalAssignment:
        """Remove through M2 and count only a successful contributor delta."""

        assignment = self._state.get(block_id)
        if assignment is None:
            return super().remove(block_id)
        placement = self._placements.get(block_id)
        if placement is None:
            return super().remove(block_id)
        work = self._cell_work(assignment, placement)
        removed = super().remove(block_id)
        self._transaction_remove_cell_work += work
        return removed

    def _rollback_preflight(
        self,
        removals: tuple[LogicalAssignment, ...],
        additions: tuple[LogicalAssignment, ...],
    ) -> dict[int, PackedPlacement]:
        """Validate every changed assignment before the first field mutation."""

        for assignment in removals:
            self._preflight_remove(assignment)
        target_placements: dict[int, PackedPlacement] = {}
        for assignment in additions:
            code = self._nonspatial_code(assignment)
            if code is not None:
                raise ContractViolation(
                    "CHECKPOINT_NOT_VALIDATED",
                    f"checkpoint block {assignment.block_id}: {code}",
                )
            if not self._masks.fits_bay(self._representation, assignment):
                raise ContractViolation(
                    "CHECKPOINT_NOT_VALIDATED",
                    f"checkpoint block {assignment.block_id} violates C0",
                )
            target_placements[assignment.block_id] = self._placement(assignment)
        return target_placements

    def _capture_rollback_snapshot(
        self,
        removals: tuple[LogicalAssignment, ...],
        additions: tuple[LogicalAssignment, ...],
    ) -> _RollbackSnapshot:
        """Copy only fields a rollback delta is allowed to mutate."""

        assignments = removals + additions
        field_keys = {
            (assignment.bay_id, date)
            for assignment in assignments
            for date in range(assignment.entry, assignment.exit)
        }
        event_keys = {
            (assignment.entry, assignment.bay_id, "entry")
            for assignment in assignments
        }.union(
            {
                (assignment.exit, assignment.bay_id, "exit")
                for assignment in assignments
            }
        )
        block_ids = {assignment.block_id for assignment in assignments}
        return _RollbackSnapshot(
            state=self._state,
            state_sha256=self._state_digest,
            counts={
                key: (
                    self._counts[key].copy() if key in self._counts else None
                )
                for key in field_keys
            },
            words={
                key: (
                    self._occupancy_words[key].copy()
                    if key in self._occupancy_words
                    else None
                )
                for key in field_keys
            },
            events={
                key: (
                    frozenset(self._events[key]) if key in self._events else None
                )
                for key in event_keys
            },
            placements={
                block_id: self._placements.get(block_id)
                for block_id in block_ids
            },
        )

    @staticmethod
    def _restore_mapping_entries(mapping: dict, snapshot: dict) -> None:
        for key, value in snapshot.items():
            if value is None:
                mapping.pop(key, None)
            else:
                mapping[key] = value

    def _restore_after_failed_rollback(self, snapshot: _RollbackSnapshot) -> None:
        """Restore every touched component without a full-state rebuild."""

        try:
            self._restore_mapping_entries(self._counts, snapshot.counts)
            self._restore_mapping_entries(self._occupancy_words, snapshot.words)
            event_snapshot = {
                key: (set(value) if value is not None else None)
                for key, value in snapshot.events.items()
            }
            self._restore_mapping_entries(self._events, event_snapshot)
            self._restore_mapping_entries(self._placements, snapshot.placements)
            self._state = snapshot.state
            self._state_digest = snapshot.state_sha256
            self._invalidate_audit_rebuild()
            self._certified = True
        except Exception as restore_error:
            self._certified = False
            raise ContractViolation(
                "INTERNAL_STATE_MISMATCH",
                "rollback failed and its inverse delta could not be restored",
            ) from restore_error

    def rollback(self, checkpoint: TransactionalM2Checkpoint) -> None:
        """Restore a checkpoint by removing and adding only changed assignments.

        The operation validates its opaque checkpoint before mutation, stages
        all structural preflight work, applies removals before additions, and
        advances cache versions only after the complete delta succeeds.  Each
        touched bay advances once; untouched bay arrays, versions, and cache
        entries retain their object identities.
        """

        if self._transaction_rollback_active:
            raise ContractViolation(
                "ROLLBACK_REENTRANT", "transactional rollback cannot be re-entered"
            )
        self._transaction_rollback_active = True
        try:
            self._rollback_delta(checkpoint)
        finally:
            self._transaction_rollback_active = False

    def _rollback_delta(self, checkpoint: TransactionalM2Checkpoint) -> None:
        """Apply one validated inverse state delta; called only by ``rollback``."""

        record = self._validate_checkpoint(checkpoint)
        before_state = self._state
        before = {assignment.block_id: assignment for assignment in before_state.assignments}
        after = {
            assignment.block_id: assignment
            for assignment in record.state.assignments
        }
        changed_ids = tuple(
            sorted(
                block_id
                for block_id in set(before).union(after)
                if before.get(block_id) != after.get(block_id)
            )
        )
        removals = tuple(before[block_id] for block_id in changed_ids if block_id in before)
        additions = tuple(after[block_id] for block_id in changed_ids if block_id in after)
        target_placements = self._rollback_preflight(removals, additions)
        rollback_snapshot = self._capture_rollback_snapshot(removals, additions)

        remove_work = sum(
            self._cell_work(assignment, self._placements[assignment.block_id])
            for assignment in removals
        )
        add_work = sum(
            self._cell_work(assignment, target_placements[assignment.block_id])
            for assignment in additions
        )
        touched_bays = {
            assignment.bay_id for assignment in removals + additions
        }

        try:
            for assignment in removals:
                self._remove_fields(assignment, bump_version=False)
            for assignment in additions:
                self._add_fields(assignment, bump_version=False)
            if self._state != record.state:
                raise ContractViolation(
                    "INTERNAL_STATE_MISMATCH",
                    "rollback delta differs from checkpoint state",
                )
        except Exception:
            self._restore_after_failed_rollback(rollback_snapshot)
            raise

        self._state = record.state
        self._state_digest = record.state_sha256
        self._invalidate_audit_rebuild()
        self._certified = True
        for bay_id in sorted(touched_bays):
            self._bay_versions[bay_id] += 1
            self._invalidate_bay_cache(bay_id)

        self._transaction_add_cell_work += add_work
        self._transaction_remove_cell_work += remove_work
        self._transaction_rollback_count += 1
        self._transaction_rollback_changed_assignments += len(changed_ids)

        # A successful rollback consumes itself and every checkpoint minted
        # after it.  Older outer checkpoints remain valid for nested rollback.
        for sequence in tuple(self._transaction_checkpoint_records):
            if sequence >= record.sequence:
                self._transaction_checkpoint_registry.pop(sequence, None)
                self._transaction_checkpoint_records.pop(sequence, None)

