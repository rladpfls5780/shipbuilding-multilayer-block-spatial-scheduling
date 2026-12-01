"""SHA-256 domain-separated NumPy PCG64 streams."""

from __future__ import annotations

from hashlib import sha256

import numpy as np


def separated_rng(
    *,
    protocol: str,
    instance_sha256: str,
    run_seed: int,
    purpose: str,
    iteration: int,
    operator_pair: str = "-",
    repair_stage: int = -1,
    block_id: int = -1,
) -> np.random.Generator:
    fields = (
        protocol,
        instance_sha256,
        str(run_seed),
        purpose,
        str(iteration),
        operator_pair,
        str(repair_stage),
        str(block_id),
    )
    digest = sha256("|".join(fields).encode("utf-8")).digest()
    seed = int.from_bytes(digest[:16], "big", signed=False)
    return np.random.Generator(np.random.PCG64(seed))
