"""Checker-neutral search-call trace used by the pre-run equivalence gate."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json


def _state_digest(state) -> str:
    payload = [list(item.canonical_tuple()) for item in state]
    return sha256(
        json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class AdapterEvent:
    operation: str
    candidate: tuple[int, ...] | None
    feasible: bool | None
    reason: str
    before_state_sha256: str
    after_state_sha256: str

    def canonical_record(self) -> list[object]:
        return [
            self.operation,
            list(self.candidate) if self.candidate is not None else None,
            self.feasible,
            self.reason,
            self.before_state_sha256,
            self.after_state_sha256,
        ]


class RecordingAdapter:
    """Delegate unchanged while recording normalized state transitions."""

    def __init__(self, delegate) -> None:
        self.delegate = delegate
        self.events: list[AdapterEvent] = []

    @property
    def state(self):
        return self.delegate.state

    def assert_complete_feasible(self, assignments, problem):
        return self.delegate.assert_complete_feasible(assignments, problem)

    def checkpoint(self):
        before = _state_digest(self.state)
        result = self.delegate.checkpoint()
        after = _state_digest(self.state)
        self.events.append(
            AdapterEvent("checkpoint", None, None, "", before, after)
        )
        return result

    def rollback(self, checkpoint):
        before = _state_digest(self.state)
        result = self.delegate.rollback(checkpoint)
        after = _state_digest(self.state)
        self.events.append(
            AdapterEvent("rollback", None, None, "", before, after)
        )
        return result

    def remove(self, block_id):
        before = _state_digest(self.state)
        removed = self.delegate.remove(block_id)
        after = _state_digest(self.state)
        self.events.append(
            AdapterEvent(
                "remove", removed.canonical_tuple(), True, "", before, after
            )
        )
        return removed

    def _candidate_call(self, operation, candidate):
        before = _state_digest(self.state)
        result = getattr(self.delegate, operation)(candidate)
        after = _state_digest(self.state)
        self.events.append(
            AdapterEvent(
                operation,
                candidate.canonical_tuple(),
                result.feasible,
                result.reason,
                before,
                after,
            )
        )
        return result

    def evaluate(self, candidate):
        return self._candidate_call("evaluate", candidate)

    def commit(self, candidate):
        return self._candidate_call("commit", candidate)

    def canonical_events(self) -> tuple[tuple[object, ...], ...]:
        return tuple(tuple(event.canonical_record()) for event in self.events)
