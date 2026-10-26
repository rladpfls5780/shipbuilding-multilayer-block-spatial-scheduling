from __future__ import annotations

import hashlib
import importlib.util
import json
import random
import statistics
import sys
import time
from pathlib import Path

import numpy as np


ROOT = Path(r"C:\Users\USER\Desktop\OGC 2026")
PACKAGE = ROOT / "논문준비" / "STORM_E2_E4_experiment_package_v1_20260904"
RUNTIME = (
    ROOT
    / "scratch"
    / "fairness_D_v43_smoke_runtime"
    / "instance_generator"
    / "bitpack_ablation_20260904"
)
OUT_DIR = ROOT / "논문준비" / "incremental_occupancy_validation_20260908"
EXPECTED_SOLVER_MD5 = "f1f9ff791df9ddbbd2c8f4934d6b431e"
GLOBAL_SEED = 20260908
CYCLES_PER_INSTANCE = 25


def md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def same_positions(left, right) -> bool:
    if left is None or right is None:
        return left is None and right is None
    return np.array_equal(left[0], right[0]) and np.array_equal(left[1], right[1])


def load_runtime():
    sys.path.insert(0, str(PACKAGE))
    import experiment_common as ec

    _runtime, paths = ec.load_fairness_runtime(RUNTIME)
    solver_path = paths["engine"] / "solver.py"
    if md5(solver_path) != EXPECTED_SOLVER_MD5:
        raise RuntimeError(f"unexpected solver MD5: {md5(solver_path)}")
    sys.path.insert(0, str(paths["engine"]))
    import solver

    spec = importlib.util.spec_from_file_location(
        "incremental_audit_transforms", paths["runtime"] / "transforms.py"
    )
    transforms = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(transforms)
    return ec, paths, solver, transforms, solver_path


def build_state(solver, problem, blocks, placements):
    state = solver.State(problem, blocks)
    for bid in sorted(placements):
        state.add(bid, *placements[bid])
    return state


def assert_state_equal(left, right, label):
    scalar_names = ("tard_sum", "pref_sum", "entry_sum")
    for name in scalar_names:
        if getattr(left, name) != getattr(right, name):
            raise AssertionError(
                f"{label}: scalar mismatch {name}: "
                f"{getattr(left, name)!r} != {getattr(right, name)!r}"
            )
    for name in ("loads", "dem_loads"):
        if not np.allclose(getattr(left, name), getattr(right, name), rtol=0, atol=1e-9):
            raise AssertionError(f"{label}: numeric structure mismatch {name}")
    for name in ("exits", "place"):
        if getattr(left, name) != getattr(right, name):
            raise AssertionError(f"{label}: structure mismatch {name}")
    active_horizon = max((p[5] for p in left.place.values()), default=0)
    for bay in range(left.n_bays):
        if not np.array_equal(left.free[bay][:active_horizon], right.free[bay][:active_horizon]):
            raise AssertionError(f"{label}: free mismatch bay={bay}")
        for level in range(left.K):
            if not np.array_equal(
                left.gL[bay][level][:active_horizon],
                right.gL[bay][level][:active_horizon],
            ):
                raise AssertionError(f"{label}: gL mismatch bay={bay} level={level}")
            if not np.array_equal(
                left.gbL[bay][level][:active_horizon],
                right.gbL[bay][level][:active_horizon],
            ):
                raise AssertionError(f"{label}: gbL mismatch bay={bay} level={level}")


def time_rebuild(solver, problem, blocks, placements):
    start = time.perf_counter_ns()
    rebuilt = build_state(solver, problem, blocks, placements)
    return rebuilt, time.perf_counter_ns() - start


def main():
    ec, paths, solver, transforms, solver_path = load_runtime()
    solver._RES = 2
    solver._NEST = True
    solver._KLVL = 1
    solver._KMAX = 6
    solver._USE_NUMBA = True
    if not getattr(solver, "_HAS_NUMBA", False):
        raise RuntimeError("Numba packed scan is unavailable")

    rows = []
    mutation_ns = []
    rebuild_ns = []
    total_queries = 0
    total_mutations = 0
    self_exclusion_checks = 0
    boundary_checks = 0
    cache_checks = 0

    for instance_index, instance in enumerate(ec.INSTANCES):
        source = paths["benchmark"] / f"{instance}.json"
        original = json.loads(source.read_text(encoding="utf-8"))
        problem = transforms.apply_transform(original, "none")
        blocks = solver.preprocess(problem)
        state = solver.event_greedy(problem, blocks, D=3, rng=random.Random(GLOBAL_SEED + instance_index))
        if len(state.place) != len(blocks):
            raise AssertionError(f"{instance}: incomplete initial schedule")
        rebuilt = build_state(solver, problem, blocks, state.place)
        assert_state_equal(state, rebuilt, f"{instance}: initial")

        rng = random.Random(GLOBAL_SEED * 1000 + instance_index)
        instance_mutations = 0
        instance_queries = 0
        for cycle in range(CYCLES_PER_INSTANCE):
            bid = rng.choice(sorted(state.place))
            old = state.place[bid]
            bay, x, y, opos, entry, ex = old
            orient = blocks[bid].orients[opos]

            state.occ_window_k(bay, entry, ex)
            start = time.perf_counter_ns()
            saved = state.remove(bid)
            mutation_ns.append(time.perf_counter_ns() - start)
            total_mutations += 1
            instance_mutations += 1

            rebuilt, elapsed = time_rebuild(solver, problem, blocks, state.place)
            rebuild_ns.append(elapsed)
            assert_state_equal(state, rebuilt, f"{instance}: remove {cycle}")
            for level in range(state.K):
                if not np.array_equal(
                    state.occ_window_k(bay, entry, ex)[level],
                    rebuilt.occ_window_k(bay, entry, ex)[level],
                ):
                    raise AssertionError(f"{instance}: cache mismatch after remove {cycle}")
            cache_checks += 1

            solver._USE_NUMBA = True
            packed = state.feasible_positions(bay, orient, entry, ex, limit=0)
            solver._USE_NUMBA = False
            cellwise = state.feasible_positions(bay, orient, entry, ex, limit=0)
            solver._USE_NUMBA = True
            if not same_positions(packed, cellwise):
                raise AssertionError(f"{instance}: scan mismatch after remove {cycle}")
            total_queries += 1
            instance_queries += 1
            if packed is None:
                raise AssertionError(f"{instance}: original placement disappeared after self-removal")
            coords = list(zip(map(int, packed[0]), map(int, packed[1])))
            if (x, y) not in coords:
                raise AssertionError(f"{instance}: original coordinate not feasible after self-removal")
            self_exclusion_checks += 1

            width, height = state.bays[bay]
            lx0, ly0, lx1, ly1 = orient.bbox
            for cx, cy in coords:
                if cx + lx0 < -1e-9 or cy + ly0 < -1e-9:
                    raise AssertionError(f"{instance}: candidate below bay boundary")
                if cx + lx1 > width + 1e-9 or cy + ly1 > height + 1e-9:
                    raise AssertionError(f"{instance}: candidate above bay boundary")
            boundary_checks += len(coords)

            new_x, new_y = coords[(cycle * 17 + instance_index) % len(coords)]
            start = time.perf_counter_ns()
            state.add(bid, bay, new_x, new_y, opos, entry, ex)
            mutation_ns.append(time.perf_counter_ns() - start)
            total_mutations += 1
            instance_mutations += 1
            rebuilt, elapsed = time_rebuild(solver, problem, blocks, state.place)
            rebuild_ns.append(elapsed)
            assert_state_equal(state, rebuilt, f"{instance}: add {cycle}")
            for level in range(state.K):
                if not np.array_equal(
                    state.occ_window_k(bay, entry, ex)[level],
                    rebuilt.occ_window_k(bay, entry, ex)[level],
                ):
                    raise AssertionError(f"{instance}: cache mismatch after add {cycle}")
            cache_checks += 1

        rows.append(
            {
                "instance": instance,
                "blocks": len(blocks),
                "cycles": CYCLES_PER_INSTANCE,
                "mutations": instance_mutations,
                "candidate_queries": instance_queries,
                "status": "PASS",
            }
        )
        print(f"[{instance_index + 1:02d}/{len(ec.INSTANCES)}] {instance}: PASS", flush=True)

    ratios = [r / max(m, 1) for r, m in zip(rebuild_ns, mutation_ns)]
    summary = {
        "status": "PASS",
        "solver_path": str(solver_path),
        "solver_md5": md5(solver_path),
        "global_seed": GLOBAL_SEED,
        "instances": len(rows),
        "cycles_per_instance": CYCLES_PER_INSTANCE,
        "mutations_checked": total_mutations,
        "candidate_queries_compared": total_queries,
        "self_exclusion_checks": self_exclusion_checks,
        "boundary_coordinates_checked": boundary_checks,
        "cache_windows_compared": cache_checks,
        "median_incremental_mutation_us": statistics.median(mutation_ns) / 1000,
        "median_full_rebuild_ms": statistics.median(rebuild_ns) / 1_000_000,
        "median_rebuild_to_incremental_ratio": statistics.median(ratios),
        "scope": (
            "Deterministic implementation audit on the 20 six-layer extension instances. "
            "Timing is descriptive and is not an inferential solver-performance result."
        ),
        "per_instance": rows,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "incremental_occupancy_validation.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    report = f"""# Incremental occupancy validation

Status: **{summary['status']}**

- Solver MD5: `{summary['solver_md5']}`
- Sample: {summary['instances']} six-layer extension instances
- Deterministic add/remove cycles: {summary['cycles_per_instance']} per instance
- Incremental mutations compared with full reconstruction: {summary['mutations_checked']}
- Packed/cellwise candidate-list comparisons: {summary['candidate_queries_compared']}
- Remove-before-query self-exclusion checks: {summary['self_exclusion_checks']}
- Cache-window comparisons after mutation: {summary['cache_windows_compared']}
- Returned candidate coordinates checked against bay boundaries: {summary['boundary_coordinates_checked']}

After every remove and add operation, the incremental occupancy arrays, movement-boundary
arrays, free-area vectors, objective accumulators, exit lists, and placements matched a fresh
reconstruction from the current schedule exactly.  Every packed candidate list matched the
cellwise reference in both membership and order.  After removing a block, its previous
coordinate was feasible again, confirming that relocation queries do not collide with the
block's former placement.  Cache-derived conflict masks matched full reconstruction after
each mutation.

The observed timing ratio is descriptive only: the median full-state reconstruction took
{summary['median_rebuild_to_incremental_ratio']:.1f} times the median single-slice incremental
mutation.  It is not used as a new paper-level performance estimand.
"""
    (OUT_DIR / "incremental_occupancy_validation.md").write_text(report, encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "per_instance"}, indent=2))


if __name__ == "__main__":
    main()
