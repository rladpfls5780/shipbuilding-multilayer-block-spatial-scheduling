"""Rollback-safe finalization for the G10H hot query ledger.

The ordinary :class:`~storm_search_g10e.audit.G10EQueryLedger` transaction is
enough while an iteration is running, but the hot timing gate has one extra
requirement: it must be able to apply a commit, include the resulting public
ledger in the timed audit, and still undo that commit if the final clock read
crosses the wall deadline.  This module adds that narrow reversible boundary
without changing query admission or accounting in G10E.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Mapping, Sequence

from storm_search_g10e.audit import (
    QUERY_CATEGORIES,
    G10EQueryLedger,
    QueryBreakdown,
    QueryCategory,
    QueryLedgerSnapshot,
)


G10H_LEDGER_FINALIZATION_SCHEMA = "storm-g10h-ledger-finalization-v1"
G10H_FINAL_AUDIT_SCHEMA = "storm-g10h-hot-audit-v1"

_FrozenRows = tuple[tuple[QueryCategory, tuple[int, int, int]], ...]


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def public_ledger_sha256(snapshot: QueryLedgerSnapshot) -> str:
    """Hash the exact public projection of one query-ledger snapshot."""

    if not isinstance(snapshot, QueryLedgerSnapshot):
        raise TypeError("snapshot must be a QueryLedgerSnapshot")
    return sha256(_canonical_bytes(snapshot.public_record())).hexdigest()


def final_audit_sha256(
    audit_record: Mapping[str, object], snapshot: QueryLedgerSnapshot
) -> str:
    """Bind a hot-audit record to the exact finalized public query ledger."""

    if not isinstance(audit_record, Mapping):
        raise TypeError("audit_record must be a mapping")
    payload = {
        "schema": G10H_FINAL_AUDIT_SCHEMA,
        "audit_record": dict(audit_record),
        "query_ledger": snapshot.public_record(),
    }
    return sha256(_canonical_bytes(payload)).hexdigest()


def _freeze_rows(
    source: Mapping[QueryCategory, Sequence[int]],
) -> _FrozenRows:
    if set(source) != set(QUERY_CATEGORIES):
        raise ValueError("query category inventory differs from G10E")
    frozen: list[tuple[QueryCategory, tuple[int, int, int]]] = []
    for category in QUERY_CATEGORIES:
        row = tuple(source[category])
        if len(row) != 3 or any(type(value) is not int for value in row):
            raise ValueError("query counter rows need three integers")
        frozen.append((category, (row[0], row[1], row[2])))
    return tuple(frozen)


def _thaw_rows(source: _FrozenRows) -> dict[QueryCategory, list[int]]:
    return {category: list(row) for category, row in source}


def _rows_mapping(source: _FrozenRows) -> dict[QueryCategory, tuple[int, int, int]]:
    return {category: row for category, row in source}


def _snapshot(executed: _FrozenRows, retained: _FrozenRows) -> QueryLedgerSnapshot:
    return QueryLedgerSnapshot(
        QueryBreakdown.from_mapping(_rows_mapping(executed)),
        QueryBreakdown.from_mapping(_rows_mapping(retained)),
    )


def _add_rows(left: _FrozenRows, right: _FrozenRows) -> _FrozenRows:
    left_rows = _rows_mapping(left)
    right_rows = _rows_mapping(right)
    return tuple(
        (
            category,
            tuple(
                left_rows[category][index] + right_rows[category][index]
                for index in range(3)
            ),
        )
        for category in QUERY_CATEGORIES
    )  # type: ignore[return-value]


@dataclass(frozen=True, slots=True)
class PreparedLedgerCommit:
    """One-owner, one-use projection of the pending iteration's commit."""

    owner_identity: int
    generation: int
    projected_snapshot: QueryLedgerSnapshot
    projected_public_sha256: str
    seal_sha256: str

    def public_record(self) -> dict[str, object]:
        return self.projected_snapshot.public_record()


@dataclass(frozen=True, slots=True)
class _PreparedState:
    token: PreparedLedgerCommit
    expected_seal_sha256: str
    expected_projected_snapshot: QueryLedgerSnapshot
    expected_projected_public_sha256: str
    executed: _FrozenRows
    retained: _FrozenRows
    pending: _FrozenRows
    projected_retained: _FrozenRows
    phase: str


class ReversibleG10HQueryLedger(G10EQueryLedger):
    """A G10E-compatible ledger with one reversible final commit.

    Normal query recording is inherited unchanged, so
    :class:`~storm_search_g10e.audit.G10EQueryGuard` can use this class
    directly.  Preparing a finalization freezes further recording until the
    token is cancelled, reverted, or released.
    """

    def __init__(self) -> None:
        super().__init__()
        self._g10h_owner_identity = id(self)
        self._g10h_generation = 0
        self._g10h_prepared: _PreparedState | None = None

    @property
    def finalization_active(self) -> bool:
        return self._g10h_prepared is not None

    def _require_idle(self) -> None:
        if self._g10h_prepared is not None:
            raise RuntimeError("a reversible ledger finalization is active")

    def begin_iteration(self) -> None:
        self._require_idle()
        super().begin_iteration()

    def record(self, category: QueryCategory, *, cache_hit: bool) -> None:
        self._require_idle()
        super().record(category, cache_hit=cache_hit)

    def commit_iteration(self) -> None:
        self._require_idle()
        super().commit_iteration()

    def rollback_iteration(self) -> None:
        self._require_idle()
        super().rollback_iteration()

    def _token_payload(
        self,
        *,
        generation: int,
        projected_public_sha256: str,
    ) -> dict[str, object]:
        return {
            "schema": G10H_LEDGER_FINALIZATION_SCHEMA,
            "owner_identity": self._g10h_owner_identity,
            "generation": generation,
            "projected_public_sha256": projected_public_sha256,
        }

    def _token_seal(self, token: PreparedLedgerCommit) -> str:
        return sha256(
            _canonical_bytes(
                self._token_payload(
                    generation=token.generation,
                    projected_public_sha256=public_ledger_sha256(
                        token.projected_snapshot
                    ),
                )
            )
        ).hexdigest()

    def prepare_commit(self) -> PreparedLedgerCommit:
        """Freeze recording and project the exact public post-commit state."""

        self._require_idle()
        if self._pending is None:
            raise RuntimeError("no query transaction is active")
        executed = _freeze_rows(self._executed)
        retained = _freeze_rows(self._retained)
        pending = _freeze_rows(self._pending)
        projected_retained = _add_rows(retained, pending)
        projected = _snapshot(executed, projected_retained)
        projected_hash = public_ledger_sha256(projected)
        payload = self._token_payload(
            generation=self._g10h_generation,
            projected_public_sha256=projected_hash,
        )
        seal = sha256(_canonical_bytes(payload)).hexdigest()
        token = PreparedLedgerCommit(
            owner_identity=self._g10h_owner_identity,
            generation=self._g10h_generation,
            projected_snapshot=projected,
            projected_public_sha256=projected_hash,
            seal_sha256=seal,
        )
        self._g10h_prepared = _PreparedState(
            token=token,
            expected_seal_sha256=seal,
            expected_projected_snapshot=projected,
            expected_projected_public_sha256=projected_hash,
            executed=executed,
            retained=retained,
            pending=pending,
            projected_retained=projected_retained,
            phase="prepared",
        )
        return token

    def _validate_token(
        self, token: PreparedLedgerCommit, *, phase: str
    ) -> _PreparedState:
        if not isinstance(token, PreparedLedgerCommit):
            raise TypeError("token must be a PreparedLedgerCommit")
        state = self._g10h_prepared
        if state is None:
            raise RuntimeError("the ledger finalization token is stale or consumed")
        if token.owner_identity != self._g10h_owner_identity:
            raise ValueError("the ledger finalization token has the wrong owner")
        if token is not state.token:
            raise ValueError("the ledger finalization token is not the prepared token")
        if token.generation != self._g10h_generation:
            raise ValueError("the ledger finalization token generation is stale")
        if state.phase != phase:
            raise RuntimeError(
                f"ledger finalization is {state.phase}, not {phase}"
            )
        actual_projected_hash = public_ledger_sha256(token.projected_snapshot)
        actual_seal = self._token_seal(token)
        if (
            token.projected_public_sha256 != actual_projected_hash
            or token.seal_sha256 != state.expected_seal_sha256
            or actual_seal != state.expected_seal_sha256
        ):
            raise ValueError("the ledger finalization token was tampered")
        return state

    def _verify_prepared_base(self, state: _PreparedState) -> None:
        if self._pending is None:
            raise ValueError("the pending ledger transaction disappeared")
        if _freeze_rows(self._executed) != state.executed:
            raise ValueError("executed query work changed after prepare")
        if _freeze_rows(self._retained) != state.retained:
            raise ValueError("retained query work changed after prepare")
        if _freeze_rows(self._pending) != state.pending:
            raise ValueError("pending query work changed after prepare")

    def _verify_applied_state(self, state: _PreparedState) -> None:
        if self._pending is not None:
            raise ValueError("an applied query commit regained a pending transaction")
        if _freeze_rows(self._executed) != state.executed:
            raise ValueError("executed query work changed during finalization")
        if _freeze_rows(self._retained) != state.projected_retained:
            raise ValueError("the applied retained ledger differs from its projection")
        actual = self.snapshot()
        if actual != state.token.projected_snapshot:
            raise ValueError("the applied public ledger differs from its projection")
        if _canonical_bytes(actual.public_record()) != _canonical_bytes(
            state.token.projected_snapshot.public_record()
        ):
            raise ValueError(
                "the applied public-ledger bytes differ from their projection"
            )

    def apply_commit(
        self, token: PreparedLedgerCommit
    ) -> QueryLedgerSnapshot:
        """Apply the projected commit and prove public byte equality."""

        state = self._validate_token(token, phase="prepared")
        self._verify_prepared_base(state)
        try:
            super().commit_iteration()
            self._verify_applied_state(state)
        except Exception:
            self._retained = _thaw_rows(state.retained)
            self._pending = _thaw_rows(state.pending)
            self._g10h_prepared = None
            self._g10h_generation += 1
            raise
        self._g10h_prepared = _PreparedState(
            token=state.token,
            expected_seal_sha256=state.expected_seal_sha256,
            expected_projected_snapshot=state.expected_projected_snapshot,
            expected_projected_public_sha256=(
                state.expected_projected_public_sha256
            ),
            executed=state.executed,
            retained=state.retained,
            pending=state.pending,
            projected_retained=state.projected_retained,
            phase="applied",
        )
        return self.snapshot()

    def revert_commit(
        self, token: PreparedLedgerCommit
    ) -> QueryLedgerSnapshot:
        """Undo an applied or finalized commit while preserving executed work.

        The original pending transaction is restored.  The caller may then
        call :meth:`rollback_iteration`, which discards only that pending work.
        """

        active = self._g10h_prepared
        if active is None:
            raise RuntimeError("the ledger finalization token is stale or consumed")
        if active.phase not in {"applied", "finalized"}:
            raise RuntimeError(
                f"ledger finalization is {active.phase}, not applied or finalized"
            )
        state = self._validate_token(token, phase=active.phase)
        self._verify_applied_state(state)
        self._retained = _thaw_rows(state.retained)
        self._pending = _thaw_rows(state.pending)
        if _freeze_rows(self._executed) != state.executed:
            raise AssertionError("revert changed executed query work")
        self._g10h_prepared = None
        self._g10h_generation += 1
        return self.snapshot()

    def cancel_prepare(
        self, token: PreparedLedgerCommit
    ) -> QueryLedgerSnapshot:
        """Cancel an unapplied projection and leave its transaction pending."""

        state = self._validate_token(token, phase="prepared")
        self._verify_prepared_base(state)
        self._g10h_prepared = None
        self._g10h_generation += 1
        return self.snapshot()

    def finalize_commit(
        self, token: PreparedLedgerCommit
    ) -> QueryLedgerSnapshot:
        """Finalize the public commit while retaining one rollback capsule.

        The returned snapshot may be hashed and audited inside the hot timing
        boundary.  Until :meth:`release_commit` consumes the token, the caller
        may still use :meth:`revert_commit` if the final clock read overruns.
        """

        state = self._validate_token(token, phase="applied")
        self._verify_applied_state(state)
        snapshot = self.snapshot()
        self._g10h_prepared = _PreparedState(
            token=state.token,
            expected_seal_sha256=state.expected_seal_sha256,
            expected_projected_snapshot=state.expected_projected_snapshot,
            expected_projected_public_sha256=(
                state.expected_projected_public_sha256
            ),
            executed=state.executed,
            retained=state.retained,
            pending=state.pending,
            projected_retained=state.projected_retained,
            phase="finalized",
        )
        return snapshot

    def release_commit(
        self, token: PreparedLedgerCommit
    ) -> None:
        """Consume a finalized rollback capsule using O(1) metadata only.

        Public byte equality was already proved by ``finalize_commit`` inside
        the timed boundary.  Release therefore performs no snapshot or hash
        work after the final clock decision.
        """

        if not isinstance(token, PreparedLedgerCommit):
            raise TypeError("token must be a PreparedLedgerCommit")
        state = self._g10h_prepared
        if state is None:
            raise RuntimeError("the ledger finalization token is stale or consumed")
        if token.owner_identity != self._g10h_owner_identity:
            raise ValueError("the ledger finalization token has the wrong owner")
        if token is not state.token:
            raise ValueError("the ledger finalization token is not the prepared token")
        if token.generation != self._g10h_generation:
            raise ValueError("the ledger finalization token generation is stale")
        if state.phase != "finalized":
            raise RuntimeError(
                f"ledger finalization is {state.phase}, not finalized"
            )
        if (
            token.projected_snapshot is not state.expected_projected_snapshot
            or token.projected_public_sha256
            != state.expected_projected_public_sha256
            or token.seal_sha256 != state.expected_seal_sha256
        ):
            raise ValueError("the ledger finalization token was tampered")
        self._g10h_prepared = None
        self._g10h_generation += 1


__all__ = [
    "G10H_FINAL_AUDIT_SCHEMA",
    "G10H_LEDGER_FINALIZATION_SCHEMA",
    "PreparedLedgerCommit",
    "ReversibleG10HQueryLedger",
    "final_audit_sha256",
    "public_ledger_sha256",
]
