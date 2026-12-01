"""Canonical, allocation-light digests for G3 state audits."""

from __future__ import annotations

from hashlib import sha256
from typing import Mapping

import numpy as np


def _update_int(digest, value: int) -> None:
    digest.update(int(value).to_bytes(8, byteorder="little", signed=True))


def _update_bytes(digest, value: bytes) -> None:
    _update_int(digest, len(value))
    digest.update(value)


def _update_array(digest, array: np.ndarray) -> None:
    canonical = np.ascontiguousarray(array.astype(array.dtype.newbyteorder("<"), copy=False))
    _update_bytes(digest, canonical.dtype.str.encode("ascii"))
    _update_int(digest, canonical.ndim)
    for extent in canonical.shape:
        _update_int(digest, extent)
    _update_bytes(digest, canonical.tobytes(order="C"))


def field_digest(
    counts: Mapping[tuple[int, int], np.ndarray],
    events: Mapping[tuple[int, int, str], set[int]],
) -> str:
    """Digest the complete contributor-count and event fields canonically."""

    digest = sha256(b"storm-field-v2\0")
    _update_int(digest, len(counts))
    for (bay_id, date), array in sorted(counts.items()):
        digest.update(b"C")
        _update_int(digest, bay_id)
        _update_int(digest, date)
        _update_array(digest, array)
    _update_int(digest, len(events))
    for (date, bay_id, kind), block_ids in sorted(events.items()):
        digest.update(b"E")
        _update_int(digest, date)
        _update_int(digest, bay_id)
        _update_bytes(digest, kind.encode("ascii"))
        ordered = tuple(sorted(block_ids))
        _update_int(digest, len(ordered))
        for block_id in ordered:
            _update_int(digest, block_id)
    return digest.hexdigest()


def array_mapping_digest(
    arrays: Mapping[tuple[int, int], np.ndarray], *, domain: bytes
) -> str:
    """Digest a sorted mapping from ``(bay, date)`` to dense arrays."""

    digest = sha256(domain + b"\0")
    _update_int(digest, len(arrays))
    for (bay_id, date), array in sorted(arrays.items()):
        _update_int(digest, bay_id)
        _update_int(digest, date)
        _update_array(digest, array)
    return digest.hexdigest()


def packed_placement_digest(placements: Mapping[int, object]) -> str:
    """Digest packed placements without allocating hexadecimal copies."""

    digest = sha256(b"storm-packed-placements-v2\0")
    _update_int(digest, len(placements))
    for block_id, placement in sorted(placements.items()):
        _update_int(digest, block_id)
        _update_int(digest, placement.bay_id)
        _update_int(digest, len(placement.cells))
        for band_cells in placement.cells:
            _update_int(digest, len(band_cells))
            cells = np.asarray(band_cells, dtype="<i8")
            digest.update(cells.tobytes(order="C"))
        _update_array(digest, placement.words)
    return digest.hexdigest()
