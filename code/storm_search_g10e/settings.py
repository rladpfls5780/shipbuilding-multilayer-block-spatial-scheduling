"""Settings for the additive G10E screened paired candidate layer."""

from __future__ import annotations

from dataclasses import dataclass

from storm_search.settings import SearchSettings

from .model import G10EPolicy


@dataclass(frozen=True, slots=True)
class G10ECandidateSettings:
    base: SearchSettings
    augmentation_slots: int = 16

    def __post_init__(self) -> None:
        if self.augmentation_slots != 16:
            raise ValueError("the preregistered G10E design requires 16 paired slots")


def validate_g10e_policy(value: str) -> G10EPolicy:
    if value not in ("targeted", "shared"):
        raise ValueError("candidate_policy must be targeted or shared")
    return value  # type: ignore[return-value]


__all__ = ["G10ECandidateSettings", "G10EPolicy", "validate_g10e_policy"]
