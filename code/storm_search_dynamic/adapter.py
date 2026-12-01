"""Persistent transactional M2 binding for dynamic repair stages.

The adapter owns exactly one :class:`TransactionalAcceleratedEvaluator` for
its whole search run.  Repair-stage planners may borrow that evaluator through
``evaluator`` but must never replace it or bind it to an independently rebuilt
state.  Explicit mechanism snapshots provide the slower, end-to-end audit
surface; ordinary candidate evaluation keeps only constant-time mutation
guards on the hot path.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Mapping, Sequence

from storm_core import ContractViolation, MaskFactory
from storm_core.transactional import (
    TransactionalAcceleratedEvaluator,
    TransactionalCounters,
    TransactionalM2Checkpoint,
)
from storm_search.g7_adapter import (
    Representation,
    _AdapterContext,
    _check_result,
    _require_candidate_compatible,
    _require_complete,
    from_logical_assignment,
    from_logical_state,
    to_logical_state,
    to_proposal,
)
from storm_search.model import Assignment, CheckResult, SearchProblem


@dataclass(frozen=True, slots=True)
class M2MechanismSnapshot:
    """Immutable audit record of the live transactional M2 mechanism.

    The three field digests are computed only when this explicit snapshot is
    requested.  They are deliberately not recomputed around every candidate,
    because that would turn a constant-time stage guard into a full field scan.
    ``canonical_sha256`` excludes process-local object identities and is
    therefore stable for the same auditable mechanism record.
    """

    context_sha256: str
    state_sha256: str
    bay_versions: tuple[int, ...]
    cache_stats: tuple[tuple[str, int], ...]
    transaction_counters: TransactionalCounters
    active_checkpoint_count: int
    incremental_field_sha256: str
    incremental_word_field_sha256: str
    incremental_placement_sha256: str
    canonical_sha256: str

    def canonical_record(self) -> dict[str, object]:
        return {
            "active_checkpoint_count": self.active_checkpoint_count,
            "bay_versions": list(self.bay_versions),
            "cache_stats": [[key, value] for key, value in self.cache_stats],
            "context_sha256": self.context_sha256,
            "incremental_field_sha256": self.incremental_field_sha256,
            "incremental_placement_sha256": self.incremental_placement_sha256,
            "incremental_word_field_sha256": self.incremental_word_field_sha256,
            "state_sha256": self.state_sha256,
            "transaction_counters": self.transaction_counters.as_record(),
        }


def _snapshot_sha256(record: Mapping[str, object]) -> str:
    encoded = json.dumps(
        record,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")
    return sha256(encoded).hexdigest()


class DynamicM2SearchAdapter:
    """Frozen-search interface backed by one persistent transactional M2.

    ``evaluate`` is nonmutating.  Only ``remove``, successful ``commit`` and
    ``rollback`` may change the logical state or bay versions.  Checkpoints are
    opaque evaluator-owned capabilities, so the adapter passes them through
    without translating or recreating them.
    """

    checking_method = "m2"

    def __init__(
        self,
        *,
        problem_data: Mapping[str, object],
        search_problem: SearchProblem,
        representation: Representation,
        initial: Sequence[Assignment],
        mask_factory: MaskFactory | None = None,
    ) -> None:
        self._context = _AdapterContext(
            problem_data=problem_data,
            search_problem=search_problem,
            representation=representation,
            checking_method="m2",
        )
        self.representation = representation
        initial_canonical = _require_complete(initial, search_problem)
        _require_candidate_compatible(initial_canonical, search_problem)
        logical = to_logical_state(initial_canonical)
        evaluator = TransactionalAcceleratedEvaluator(
            dict(problem_data),
            representation,
            logical,
            mask_factory=mask_factory,
        )
        self._evaluator = evaluator
        self._evaluator_object_id = id(evaluator)
        self._evaluator_context_sha256 = evaluator.context_sha256

    def _require_owned_evaluator(self) -> TransactionalAcceleratedEvaluator:
        evaluator = self._evaluator
        if (
            type(evaluator) is not TransactionalAcceleratedEvaluator
            or id(evaluator) != self._evaluator_object_id
            or evaluator.context_sha256 != self._evaluator_context_sha256
        ):
            raise ContractViolation(
                "EVALUATOR_REPLACED",
                "the dynamic adapter's persistent transactional M2 was replaced",
            )
        return evaluator

    @property
    def evaluator(self) -> TransactionalAcceleratedEvaluator:
        """Borrow the exact live evaluator; ownership remains with the adapter."""

        return self._require_owned_evaluator()

    @property
    def state(self) -> tuple[Assignment, ...]:
        return from_logical_state(self._require_owned_evaluator().state)

    @property
    def context_sha256(self) -> str:
        return self._require_owned_evaluator().context_sha256

    @property
    def search_horizon(self) -> int:
        return self._context.search_horizon

    @property
    def operational_counters(self) -> TransactionalCounters:
        return self._require_owned_evaluator().transaction_counters

    def mechanism_snapshot(self) -> M2MechanismSnapshot:
        """Return an explicit slow audit of state, versions, fields and work."""

        evaluator = self._require_owned_evaluator()
        values: dict[str, object] = {
            "active_checkpoint_count": evaluator.active_checkpoint_count,
            "bay_versions": list(evaluator.bay_versions),
            "cache_stats": [
                [key, value] for key, value in sorted(evaluator.cache_stats.items())
            ],
            "context_sha256": evaluator.context_sha256,
            "incremental_field_sha256": evaluator.incremental_field_digest(),
            "incremental_placement_sha256": evaluator.incremental_placement_digest(),
            "incremental_word_field_sha256": (
                evaluator.incremental_word_field_digest()
            ),
            "state_sha256": evaluator.state.digest(),
            "transaction_counters": evaluator.transaction_counters.as_record(),
        }
        return M2MechanismSnapshot(
            context_sha256=str(values["context_sha256"]),
            state_sha256=str(values["state_sha256"]),
            bay_versions=tuple(evaluator.bay_versions),
            cache_stats=tuple(sorted(evaluator.cache_stats.items())),
            transaction_counters=evaluator.transaction_counters,
            active_checkpoint_count=evaluator.active_checkpoint_count,
            incremental_field_sha256=str(values["incremental_field_sha256"]),
            incremental_word_field_sha256=str(
                values["incremental_word_field_sha256"]
            ),
            incremental_placement_sha256=str(
                values["incremental_placement_sha256"]
            ),
            canonical_sha256=_snapshot_sha256(values),
        )

    def assert_complete_feasible(
        self, assignments: tuple[Assignment, ...], problem: SearchProblem
    ) -> None:
        self._context.assert_problem(problem)
        canonical = _require_complete(assignments, problem)
        _require_candidate_compatible(canonical, problem)
        evaluator = self._require_owned_evaluator()
        logical = to_logical_state(canonical)
        if logical != evaluator.state:
            raise ContractViolation(
                "ADAPTER_STATE_MISMATCH",
                "supplied complete state differs from the dynamic M2 adapter state",
            )
        evaluator.assert_internal_consistency()

    def checkpoint(self) -> TransactionalM2Checkpoint:
        return self._require_owned_evaluator().checkpoint()

    def rollback(self, checkpoint: object) -> None:
        if type(checkpoint) is not TransactionalM2Checkpoint:
            raise ContractViolation(
                "CHECKPOINT_TYPE_MISMATCH",
                "checkpoint was not made by transactional M2",
            )
        self._require_owned_evaluator().rollback(checkpoint)

    def remove(self, block_id: int) -> Assignment:
        removed = self._require_owned_evaluator().remove(block_id)
        return from_logical_assignment(removed)

    def evaluate(self, candidate: Assignment) -> CheckResult:
        evaluator = self._require_owned_evaluator()
        before_state = evaluator.state
        before_versions = evaluator.bay_versions
        before_counters = evaluator.transaction_counters
        result = evaluator.evaluate(evaluator.state, to_proposal(candidate))
        if (
            evaluator.state is not before_state
            or evaluator.bay_versions != before_versions
            or evaluator.transaction_counters != before_counters
        ):
            raise AssertionError("transactional M2 evaluate changed live state")
        return _check_result(result)

    def commit(self, candidate: Assignment) -> CheckResult:
        result = self._require_owned_evaluator().commit(to_proposal(candidate))
        return _check_result(result)


# The short name preserves the old adapter vocabulary inside the new namespace.
M2SearchAdapter = DynamicM2SearchAdapter


__all__ = [
    "DynamicM2SearchAdapter",
    "M2MechanismSnapshot",
    "M2SearchAdapter",
]
