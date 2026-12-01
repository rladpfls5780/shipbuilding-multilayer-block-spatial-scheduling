#!/usr/bin/env python3
"""Verify one stored schedule with the organizer checker and a fresh internal rebuild."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from hashlib import sha256
import importlib.util
import json
import math
import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[name] = "1"
os.environ["PYTHONHASHSEED"] = "0"
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "code"))

from official_checker_order_adapter import wrap_official_checker  # noqa: E402

from storm_core import MaskFactory  # noqa: E402
from storm_search.model import Assignment, SearchProblem  # noqa: E402
from storm_search.objective import official_objective  # noqa: E402
from storm_search_core400.adapter import build_core400_adapter  # noqa: E402


def digest(path: Path) -> str:
    result = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def load_official_checker(path: Path):
    if not path.is_file():
        raise FileNotFoundError(f"official checker not found: {path}")
    spec = importlib.util.spec_from_file_location("ogc2026_official_checker", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load official checker: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    checker = getattr(module, "check_feasibility", None)
    if not callable(checker):
        raise AttributeError("official checker does not define check_feasibility")
    return wrap_official_checker(checker)


def assignments_from_solution(solution: dict, block_count: int) -> tuple[Assignment, ...]:
    """Recover one complete logical state from the published operation list."""

    operations_by_date = solution.get("operations")
    if not isinstance(operations_by_date, dict):
        raise ValueError("solution.operations must be a date-to-operation-list mapping")
    entries: dict[int, tuple[int, int, int, int, int]] = {}
    exits: dict[int, tuple[int, int]] = {}
    for date_text, operations in operations_by_date.items():
        date = int(date_text)
        if not isinstance(operations, list):
            raise ValueError(f"operations for day {date} must be a list")
        for operation in operations:
            block_id = int(operation["block_id"])
            kind = operation["type"]
            if kind == "ENTRY":
                if block_id in entries:
                    raise ValueError(f"block {block_id} has more than one ENTRY")
                entries[block_id] = (
                    int(operation["bay_id"]),
                    int(operation["x"]),
                    int(operation["y"]),
                    int(operation["orient_idx"]),
                    date,
                )
            elif kind == "EXIT":
                if block_id in exits:
                    raise ValueError(f"block {block_id} has more than one EXIT")
                exits[block_id] = (int(operation["bay_id"]), date)
            else:
                raise ValueError(f"unknown operation type: {kind!r}")

    expected = set(range(block_count))
    if set(entries) != expected or set(exits) != expected:
        missing_entry = sorted(expected - set(entries))
        missing_exit = sorted(expected - set(exits))
        extra = sorted((set(entries) | set(exits)) - expected)
        raise ValueError(
            "solution must contain exactly one ENTRY and EXIT per block; "
            f"missing ENTRY={missing_entry}, missing EXIT={missing_exit}, extra={extra}"
        )

    assignments = []
    for block_id in range(block_count):
        bay_id, x, y, orientation, entry = entries[block_id]
        exit_bay_id, exit_day = exits[block_id]
        if bay_id != exit_bay_id:
            raise ValueError(f"block {block_id} uses different ENTRY and EXIT bays")
        assignments.append(
            Assignment(block_id, bay_id, x, y, orientation, entry, exit_day)
        )
    return tuple(assignments)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance", type=Path, required=True, help="Organizer-supplied OGC instance JSON")
    parser.add_argument("--solution", type=Path, required=True, help="Stored operation-list solution JSON")
    parser.add_argument("--official-checker", type=Path, required=True, help="Separately obtained OGC checker Python file")
    parser.add_argument("--representation", choices=("full", "merge"), required=True)
    args = parser.parse_args(argv)

    data = read_json(args.instance)
    solution = read_json(args.solution)
    official_checker = load_official_checker(args.official_checker)
    official_report = official_checker(data, solution)
    if official_report.get("feasible") is not True or official_report.get("violations"):
        raise RuntimeError(f"organizer checker rejected the schedule: {official_report}")
    instance_sha256 = digest(args.instance)
    assignments = assignments_from_solution(solution, len(data["blocks"]))
    problem = SearchProblem.from_mapping(args.instance.stem, instance_sha256, data)

    # The full-state-reconstruction checker rebuilds translated masks, daily
    # occupancy, and operation-order graphs from the supplied complete state.
    adapter = build_core400_adapter(
        problem_data=data,
        search_problem=problem,
        representation=args.representation,
        checking_method="reference",
        initial=assignments,
        mask_factory=MaskFactory(data),
    )
    adapter.assert_complete_feasible(assignments, problem)
    objective = official_objective(problem, assignments)
    if not math.isclose(
        objective.total,
        float(official_report["objective"]),
        rel_tol=1e-12,
        abs_tol=1e-6,
    ):
        raise RuntimeError("internal objective differs from the organizer checker")
    result = {
        "status": "PASS",
        "feasible": True,
        "representation": args.representation,
        "instance_sha256": instance_sha256,
        "solution_sha256": digest(args.solution),
        "official_checker_sha256": digest(args.official_checker),
        "blocks": len(assignments),
        "objective": asdict(objective),
        "official_objective": float(official_report["objective"]),
        "checker": "organizer checker plus dense Boolean full-state reconstruction",
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
