"""Replayable lazy Fisher--Yates sampling for G10H's N arm."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Generic, Sequence, TypeVar

import numpy as np


T = TypeVar("T")
UINT64_SPAN = 1 << 64


def bounded_uint64(
    raw_word: Callable[[], int], span: int
) -> tuple[int, int]:
    """Return one unbiased bounded value and its rejected-word count."""

    if type(span) is not int or not 1 <= span <= UINT64_SPAN:
        raise ValueError("span must be an integer in [1, 2^64]")
    limit = UINT64_SPAN - (UINT64_SPAN % span)
    rejected = 0
    while True:
        word = raw_word()
        if type(word) is not int or not 0 <= word < UINT64_SPAN:
            raise ValueError("raw words must be Python integers in [0, 2^64)")
        if word < limit:
            return word % span, rejected
        rejected += 1


@dataclass(frozen=True, slots=True)
class RawWordCounts:
    accepted: int
    rejected: int


class PCG64Bounded:
    """Unbiased bounded integers from the frozen PCG64 raw-word stream."""

    def __init__(self, generator: np.random.Generator) -> None:
        if not isinstance(generator.bit_generator, np.random.PCG64):
            raise TypeError("G10H requires NumPy PCG64")
        self.generator = generator
        self.accepted = 0
        self.rejected = 0

    def draw(self, span: int) -> int:
        value, rejected = bounded_uint64(
            lambda: int(self.generator.bit_generator.random_raw()), span
        )
        self.accepted += 1
        self.rejected += rejected
        return value

    @property
    def counts(self) -> RawWordCounts:
        return RawWordCounts(self.accepted, self.rejected)


class LazyFisherYates(Generic[T]):
    """Expose a permutation prefix without materializing its suffix."""

    def __init__(
        self, domain: Sequence[T], draw_bounded: Callable[[int], int]
    ) -> None:
        self._domain = domain
        self._draw_bounded = draw_bounded
        self._swaps: dict[int, int] = {}
        self._step = 0

    @property
    def step(self) -> int:
        return self._step

    @property
    def exhausted(self) -> bool:
        return self._step == len(self._domain)

    @property
    def sparse_map_size(self) -> int:
        return len(self._swaps)

    def draw(self) -> T:
        if self.exhausted:
            raise StopIteration
        i = self._step
        j = i + self._draw_bounded(len(self._domain) - i)
        selected_index = self._swaps.get(j, j)
        replacement_index = self._swaps.get(i, i)
        self._swaps[j] = replacement_index
        self._swaps.pop(i, None)
        self._step += 1
        return self._domain[selected_index]


def lazy_first_success(
    domain: Sequence[T],
    draw_bounded: Callable[[int], int],
    accepts: Callable[[T], bool],
) -> tuple[T | None, tuple[T, ...]]:
    sampler = LazyFisherYates(domain, draw_bounded)
    rejected: list[T] = []
    while not sampler.exhausted:
        item = sampler.draw()
        if accepts(item):
            return item, tuple(rejected)
        rejected.append(item)
    return None, tuple(rejected)


__all__ = [
    "LazyFisherYates",
    "PCG64Bounded",
    "RawWordCounts",
    "bounded_uint64",
    "lazy_first_success",
]




