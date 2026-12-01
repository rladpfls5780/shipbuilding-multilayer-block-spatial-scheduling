"""Validated frozen search settings."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path


@dataclass(frozen=True, slots=True)
class SearchSettings:
    protocol_label: str
    destroy_operators: tuple[str, ...]
    repair_operators: tuple[str, ...]
    candidate_cap: int
    raw_draw_cap: int
    local_cap: int
    contact_cap: int
    segment_length: int
    reaction_factor: float
    weight_floor: float
    initial_weight: float
    reward_global_best: float
    reward_current_improvement: float
    reward_accepted_non_improvement: float
    reward_reject: float
    sa_initial_temperature: float
    sa_cooling: float
    sa_min_temperature: float
    objective_tolerance: float

    def __post_init__(self) -> None:
        if self.destroy_operators != ("D1_random", "D2_time_bay_related"):
            raise ValueError("destroy operator contract changed")
        if self.repair_operators != ("R1_greedy", "R2_regret2"):
            raise ValueError("repair operator contract changed")
        if (self.candidate_cap, self.raw_draw_cap) != (64, 640):
            raise ValueError("candidate materialization contract changed")
        if (self.local_cap, self.contact_cap) != (24, 24):
            raise ValueError("candidate stream caps changed")
        if self.segment_length != 50:
            raise ValueError("adaptive segment length changed")
        expected = (
            self.reaction_factor,
            self.weight_floor,
            self.initial_weight,
            self.reward_global_best,
            self.reward_current_improvement,
            self.reward_accepted_non_improvement,
            self.reward_reject,
            self.sa_initial_temperature,
            self.sa_cooling,
            self.sa_min_temperature,
            self.objective_tolerance,
        )
        frozen = (0.2, 0.05, 1.0, 6.0, 3.0, 1.0, 0.0, 0.02, 0.9995, 0.0001, 1e-9)
        if expected != frozen:
            raise ValueError("one or more frozen numeric search settings changed")
        if not self.protocol_label:
            raise ValueError("protocol_label cannot be empty")

    @property
    def operator_pairs(self) -> tuple[tuple[str, str], ...]:
        return tuple(
            (destroy, repair)
            for destroy in self.destroy_operators
            for repair in self.repair_operators
        )


def load_settings(path: str | Path) -> SearchSettings:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    adaptive = payload["adaptive_weights"]
    rewards = adaptive["rewards"]
    sa = payload["simulated_annealing"]
    candidates = payload["candidate_pool"]
    return SearchSettings(
        protocol_label=str(payload["protocol_label"]),
        destroy_operators=tuple(payload["destroy_operators"]),
        repair_operators=tuple(payload["repair_operators"]),
        candidate_cap=int(candidates["unique_candidate_cap"]),
        raw_draw_cap=int(candidates["raw_draw_cap"]),
        local_cap=int(candidates["local_cap"]),
        contact_cap=int(candidates["contact_cap"]),
        segment_length=int(adaptive["segment_length"]),
        reaction_factor=float(adaptive["reaction_factor"]),
        weight_floor=float(adaptive["weight_floor"]),
        initial_weight=float(adaptive["initial_pair_weight"]),
        reward_global_best=float(rewards["global_best"]),
        reward_current_improvement=float(rewards["current_improvement"]),
        reward_accepted_non_improvement=float(rewards["accepted_non_improvement"]),
        reward_reject=float(rewards["reject"]),
        sa_initial_temperature=float(sa["initial_temperature"]),
        sa_cooling=float(sa["cooling"]),
        sa_min_temperature=float(sa["minimum_temperature"]),
        objective_tolerance=float(sa["objective_tolerance"]),
    )
