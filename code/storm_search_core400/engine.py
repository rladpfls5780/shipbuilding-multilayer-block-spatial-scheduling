"""Frozen ALNS shell with the common CORE400 layer-aware pool."""

from __future__ import annotations

from collections import Counter

from storm_core import MaskFactory
from storm_search.engine import ALNSEngine

from .candidates import LayerRepairSettings, materialize_core400_candidate_pool


class Core400ALNSEngine(ALNSEngine):
    """Use one candidate rule for A, B and C; only representation/checker vary."""

    def __init__(
        self,
        *,
        masks: MaskFactory,
        representation: str,
        layer_settings: LayerRepairSettings | None = None,
        **kwargs,
    ) -> None:
        super().__init__(**kwargs)
        if representation not in ("full", "merge"):
            raise ValueError("representation must be 'full' or 'merge'")
        self.masks = masks
        self.representation = representation
        self.layer_settings = layer_settings or LayerRepairSettings()
        self._candidate_streams: Counter[str] = Counter()
        self._selected_streams: Counter[str] = Counter()
        self._stream_by_assignment: dict[tuple[int, ...], str] = {}
        self._pools_with_layer = 0

    def _pool(
        self,
        *,
        incumbent,
        original,
        pair_label,
        repair_stage,
        iteration,
        deadline_ns,
        counters,
    ):
        pool = materialize_core400_candidate_pool(
            problem=self.problem,
            incumbent=incumbent,
            original=original,
            settings=self.settings,
            layer_settings=self.layer_settings,
            masks=self.masks,
            representation=self.representation,
            run_seed=self.run_seed,
            iteration=iteration,
            operator_pair=pair_label,
            repair_stage=repair_stage,
            deadline_ns=deadline_ns,
            clock=self.clock,
        )
        if pool.complete:
            counters.pools += 1
            present = False
            for candidate in pool.candidates:
                self._candidate_streams[candidate.stream] += 1
                self._stream_by_assignment[
                    candidate.assignment.canonical_tuple()
                ] = candidate.stream
                present = present or candidate.stream == "layer_cross_band"
            self._pools_with_layer += int(present)
        return pool

    def _commit_selected(
        self,
        selected,
        admission_deadline_ns,
        hard_deadline_ns,
        counters,
        audit,
    ):
        status = super()._commit_selected(
            selected,
            admission_deadline_ns,
            hard_deadline_ns,
            counters,
            audit,
        )
        if status == "ok":
            assignment = selected[1]
            stream = self._stream_by_assignment.get(
                assignment.canonical_tuple(), "unknown"
            )
            self._selected_streams[stream] += 1
        return status

    def diagnostics(self) -> dict[str, object]:
        return {
            "representation": self.representation,
            "candidate_streams": dict(sorted(self._candidate_streams.items())),
            "selected_streams": dict(sorted(self._selected_streams.items())),
            "pools_with_layer": self._pools_with_layer,
        }
