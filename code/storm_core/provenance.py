"""Canonical provenance helpers shared by pre-outcome and freeze gates."""

from __future__ import annotations

import csv
from hashlib import sha256
import json
from pathlib import Path


RUN_MATRIX_DESIGN_FIELDS = (
    "schema_version",
    "protocol_version",
    "global_run_order",
    "global_block_order",
    "williams_sequence_id",
    "within_block_position",
    "run_id",
    "instance_id",
    "dataset",
    "input_sha256",
    "num_blocks",
    "time_limit_s",
    "seed",
    "treatment",
    "config_id",
    "representation",
    "checking_method",
    "initial_solution_id",
)


def canonical_csv_projection_sha256(
    path: Path, fields: tuple[str, ...] = RUN_MATRIX_DESIGN_FIELDS
) -> str:
    """Hash selected CSV columns as ordered semantic rows, not file bytes."""

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = [field for field in fields if field not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"CSV projection fields are missing: {missing}")
        rows = [[row[field] for field in fields] for row in reader]

    if "run_id" in fields:
        index = fields.index("run_id")
        run_ids = [row[index] for row in rows]
        if len(run_ids) != len(set(run_ids)):
            raise ValueError("run_id must be unique in the run matrix")

    if "global_run_order" in fields:
        index = fields.index("global_run_order")
        observed = [int(row[index]) for row in rows]
        if observed != list(range(1, len(rows) + 1)):
            raise ValueError("global_run_order must be contiguous and match row order")

    payload = json.dumps(
        {"fields": list(fields), "rows": rows},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return sha256(payload).hexdigest()
