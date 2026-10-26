from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import statistics
import sys
import time
from pathlib import Path

import numpy as np
from numba import njit


ROOT = Path(r"C:\Users\USER\Desktop\OGC 2026")
PACKAGE = ROOT / "논문준비" / "STORM_E2_E4_experiment_package_v1_20260904"
RUNTIME = ROOT / "scratch" / "fairness_D_v43_smoke_runtime" / "instance_generator" / "bitpack_ablation_20260904"
OUTPUT_DIR = ROOT / "논문준비" / "STORM_matched_cellwise_kernel_20260909"
DENSITIES = (0.0, 0.001, 0.0025, 0.005, 0.01, 0.02)
BATCHES = 8
CALLS = 64
LIMIT = 192


@njit(cache=False, fastmath=False)
def scan_cell_k(occs, masks, active, nlv, r_base, nrow, c_base, ncol,
                resolution, mh, mw, out_r, out_c, limit):
    """Compiled cell-by-cell counterpart to the packed row-major kernel."""
    count = 0
    for jr in range(nrow):
        rr = r_base + resolution * jr
        for col_index in range(ncol):
            cc = c_base + resolution * col_index
            feasible = True
            for level in range(nlv):
                if active[level] == 0:
                    continue
                for row in range(mh):
                    for col in range(mw):
                        if masks[level, row, col] and occs[level, rr + row, cc + col]:
                            feasible = False
                            break
                    if not feasible:
                        break
                if not feasible:
                    break
            if feasible:
                out_r[count] = jr
                out_c[count] = col_index
                count += 1
                if count >= limit:
                    return count
    return count


@njit(cache=False, fastmath=False)
def scan_sparse_cell_k(occs, levels, mask_rows, mask_cols, r_base, nrow,
                       c_base, ncol, resolution, out_r, out_c, limit):
    """Compiled reference that visits only occupied mask cells."""
    count = 0
    for jr in range(nrow):
        rr = r_base + resolution * jr
        for col_index in range(ncol):
            cc = c_base + resolution * col_index
            feasible = True
            for index in range(levels.shape[0]):
                if occs[levels[index], rr + mask_rows[index], cc + mask_cols[index]]:
                    feasible = False
                    break
            if feasible:
                out_r[count] = jr
                out_c[count] = col_index
                count += 1
                if count >= limit:
                    return count
    return count


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_modules():
    sys.path.insert(0, str(PACKAGE))
    import experiment_common as ec

    _fairness_runtime, paths = ec.load_fairness_runtime(RUNTIME)
    sys.path.insert(0, str(paths["engine"]))
    import solver

    spec = importlib.util.spec_from_file_location("matched_transforms", paths["runtime"] / "transforms.py")
    transforms = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(transforms)
    return ec, paths, solver, transforms


def case_seed(label: str, representation: str, case_index: int, global_seed: int) -> int:
    token = f"{label}|{representation}|{case_index}|{global_seed}"
    return int.from_bytes(hashlib.sha256(token.encode("ascii")).digest()[:8], "little")


def set_fixed_state(state, rng, bay, entry, exit_day, density):
    width, height = state.bays[bay]
    rows = state.R * height
    cols = state.ww[bay] * 64
    physical_cols = state.R * width
    for level in range(state.K):
        residence = rng.random((exit_day - entry, rows, cols)) < density
        boundary = rng.random((exit_day - entry, rows, cols)) < density * 0.35
        residence[:, :, physical_cols:] = False
        boundary[:, :, physical_cols:] = False
        packed_residence = np.packbits(residence, axis=2, bitorder="little").view(np.uint64)
        packed_boundary = np.packbits(boundary, axis=2, bitorder="little").view(np.uint64)
        state.gL[bay][level][entry:exit_day] = packed_residence[:, :, :state.ww[bay]]
        state.gbL[bay][level][entry:exit_day] = packed_boundary[:, :, :state.ww[bay]]
    state._occ_ver[bay] += 1
    state._occ_cache.clear()


def prepared_query(state, orient, bay, entry, exit_day, solver):
    width, height = state.bays[bay]
    lx0, ly0, lx1, ly1 = orient.bbox
    x_lo = max(0, math.ceil(-lx0 - 1e-9))
    x_hi = math.floor(width - lx1 + 1e-9)
    y_lo = max(0, math.ceil(-ly0 - 1e-9))
    y_hi = math.floor(height - ly1 + 1e-9)
    if x_lo > x_hi or y_lo > y_hi:
        return None
    mh, mw = orient.mask.shape
    state.ensure_T(exit_day)
    resolution = state.R
    height_cells, width_cells = resolution * height, resolution * width
    r_base = resolution * y_lo + orient.oy
    c_base = resolution * x_lo + orient.ox
    nrow = min(y_hi - y_lo, (height_cells - mh - r_base) // resolution) + 1
    ncol = min(x_hi - x_lo, (width_cells - mw - c_base) // resolution) + 1
    solver._ensure_packed(orient)
    packed_occupancy = state.occ_window_k(bay, entry, exit_day)
    nlv = int(orient.mshL.shape[0])
    cell_occupancy = np.stack([
        solver._unpack_rows(packed_occupancy[level], width_cells)
        for level in range(nlv)
    ])
    masks = np.ascontiguousarray(orient.mlv[:nlv], dtype=np.bool_)
    active = np.ascontiguousarray(orient.lvc[:nlv], dtype=np.int64)
    active_masks = masks & active[:, None, None].astype(np.bool_)
    levels, mask_rows, mask_cols = np.nonzero(active_masks)
    cap = min(nrow * ncol, LIMIT)
    return {
        "x_lo": x_lo, "y_lo": y_lo, "mh": mh, "mw": mw,
        "r_base": r_base, "c_base": c_base, "nrow": nrow, "ncol": ncol,
        "resolution": resolution, "nlv": nlv, "cap": cap,
        "packed_occupancy": packed_occupancy,
        "cell_occupancy": cell_occupancy, "masks": masks, "active": active,
        "levels": np.ascontiguousarray(levels, dtype=np.int64),
        "mask_rows": np.ascontiguousarray(mask_rows, dtype=np.int64),
        "mask_cols": np.ascontiguousarray(mask_cols, dtype=np.int64),
    }


def call_packed(query, orient, solver, out_r, out_c):
    return solver._scan_pk_k(
        query["packed_occupancy"], orient.mshL, orient.wms, query["nlv"],
        query["r_base"], query["nrow"], query["c_base"], query["ncol"],
        query["resolution"], query["mh"], orient.log2r, out_r, out_c, query["cap"])


def call_cell(query, out_r, out_c):
    return scan_cell_k(
        query["cell_occupancy"], query["masks"], query["active"], query["nlv"],
        query["r_base"], query["nrow"], query["c_base"], query["ncol"],
        query["resolution"], query["mh"], query["mw"], out_r, out_c, query["cap"])


def call_sparse_cell(query, out_r, out_c):
    return scan_sparse_cell_k(
        query["cell_occupancy"], query["levels"], query["mask_rows"], query["mask_cols"],
        query["r_base"], query["nrow"], query["c_base"], query["ncol"],
        query["resolution"], out_r, out_c, query["cap"])


def benchmark_call(function, calls):
    start = time.perf_counter_ns()
    result = None
    for _ in range(calls):
        result = function()
    return (time.perf_counter_ns() - start) / calls, result


def run():
    ec, paths, solver, transforms = load_modules()
    manifest = ec.MANIFEST
    global_seed = manifest["e2"]["rng_seed"]
    solver._RES = 2
    solver._NEST = True
    solver._KLVL = 1
    solver._KMAX = 6
    rows = []
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    for instance_index, label in enumerate(ec.INSTANCES):
        original = json.loads((paths["benchmark"] / f"{label}.json").read_text(encoding="utf-8"))
        for representation in ("K2", "Full"):
            transform = "k2" if representation == "K2" else "none"
            problem = transforms.apply_transform(original, transform)
            blocks = solver.preprocess(problem)
            for case_index in range(12):
                state = solver.State(problem, blocks)
                seed = case_seed(label, representation, case_index, global_seed)
                rng = np.random.default_rng(seed)
                bay = (instance_index + case_index) % state.n_bays
                block = blocks[(seed + 17 * case_index) % len(blocks)]
                orient = block.orients[(seed // 17 + case_index) % len(block.orients)]
                latest = max(0, state.T - block.proc - 1)
                span = max(1, latest + 1)
                entry = min(latest, max(0, block.release + ((3 * case_index) % span)))
                exit_day = entry + block.proc
                state.ensure_T(exit_day)
                density = DENSITIES[case_index % len(DENSITIES)]
                set_fixed_state(state, rng, bay, entry, exit_day, density)
                query = prepared_query(state, orient, bay, entry, exit_day, solver)
                if query is None:
                    rows.append({
                        "instance": label, "representation": representation,
                        "case": case_index, "density": density,
                        "candidate_count": 0, "candidate_order_exact": True,
                        "timed": False, "exclusion_reason": "empty geometric candidate lattice",
                    })
                    print(f"[{len(rows)}/480] {label} {representation} case={case_index} no-lattice", flush=True)
                    continue

                packed_r = np.empty(query["cap"], dtype=np.int64)
                packed_c = np.empty(query["cap"], dtype=np.int64)
                cell_r = np.empty(query["cap"], dtype=np.int64)
                cell_c = np.empty(query["cap"], dtype=np.int64)
                sparse_r = np.empty(query["cap"], dtype=np.int64)
                sparse_c = np.empty(query["cap"], dtype=np.int64)

                packed_n = call_packed(query, orient, solver, packed_r, packed_c)
                cell_n = call_cell(query, cell_r, cell_c)
                sparse_n = call_sparse_cell(query, sparse_r, sparse_c)
                if (packed_n != cell_n or packed_n != sparse_n
                        or not np.array_equal(packed_r[:packed_n], cell_r[:cell_n])
                        or not np.array_equal(packed_c[:packed_n], cell_c[:cell_n])
                        or not np.array_equal(packed_r[:packed_n], sparse_r[:sparse_n])
                        or not np.array_equal(packed_c[:packed_n], sparse_c[:sparse_n])):
                    raise RuntimeError(f"candidate mismatch {label} {representation} {case_index}")

                times = {"packed": [], "compiled_cell": [], "compiled_sparse_cell": []}
                for batch in range(BATCHES):
                    orders = (
                        ("packed", "compiled_cell", "compiled_sparse_cell"),
                        ("compiled_cell", "compiled_sparse_cell", "packed"),
                        ("compiled_sparse_cell", "packed", "compiled_cell"),
                    )
                    order = orders[(instance_index + case_index + batch) % len(orders)]
                    for arm in order:
                        if arm == "packed":
                            elapsed, count = benchmark_call(lambda: call_packed(query, orient, solver, packed_r, packed_c), CALLS)
                        elif arm == "compiled_cell":
                            elapsed, count = benchmark_call(lambda: call_cell(query, cell_r, cell_c), CALLS)
                        else:
                            elapsed, count = benchmark_call(lambda: call_sparse_cell(query, sparse_r, sparse_c), CALLS)
                        if count != packed_n:
                            raise RuntimeError(f"timed result drift {label} {representation} {case_index}")
                        times[arm].append(elapsed)

                dense_ratio = statistics.median(times["compiled_cell"]) / statistics.median(times["packed"])
                sparse_ratio = statistics.median(times["compiled_sparse_cell"]) / statistics.median(times["packed"])
                rows.append({
                    "instance": label, "representation": representation, "case": case_index,
                    "density": density, "candidate_count": int(packed_n),
                    "candidate_order_exact": True, "timed": True, "timed_batches": BATCHES,
                    "calls_per_batch": CALLS,
                    "packed_ns_per_call": times["packed"],
                    "compiled_cell_ns_per_call": times["compiled_cell"],
                    "compiled_sparse_cell_ns_per_call": times["compiled_sparse_cell"],
                    "compiled_cell_over_packed": dense_ratio,
                    "compiled_sparse_cell_over_packed": sparse_ratio,
                })
                print(f"[{len(rows)}/480] {label} {representation} case={case_index} sparse_ratio={sparse_ratio:.3f}", flush=True)

    per_instance = []
    for label in ec.INSTANCES:
        dense_ratios = [row["compiled_cell_over_packed"] for row in rows
                        if row["instance"] == label and row.get("timed")]
        sparse_ratios = [row["compiled_sparse_cell_over_packed"] for row in rows
                         if row["instance"] == label and row.get("timed")]
        per_instance.append({
            "instance": label,
            "median_dense_cell_ratio": statistics.median(dense_ratios),
            "median_sparse_cell_ratio": statistics.median(sparse_ratios),
        })
    dense_values = [row["median_dense_cell_ratio"] for row in per_instance]
    sparse_values = [row["median_sparse_cell_ratio"] for row in per_instance]
    labels = [row["instance"] for row in per_instance]
    analysis = {
        "status": "PASS",
        "scope": "prepared-kernel comparison; occupancy conversion and output allocation excluded",
        "matching_controls": ["all kernels compiled", "same candidate order", "same early-stop limit", "same prepared occupancy window", "sparse baseline visits occupied mask cells only"],
        "states": len(rows),
        "timed_scan_eligible_states": sum(bool(row.get("timed")) for row in rows),
        "empty_lattice_states": sum(not bool(row.get("timed")) for row in rows),
        "instances": len(per_instance), "candidate_order_exact": True,
        "median_dense_cell_over_packed": statistics.median(dense_values),
        "dense_stratified_bootstrap_95_ci": ec.stratified_bootstrap_median_ci(dense_values, labels, 100000, 20260909),
        "median_sparse_cell_over_packed": statistics.median(sparse_values),
        "sparse_stratified_bootstrap_95_ci": ec.stratified_bootstrap_median_ci(sparse_values, labels, 100000, 20260909),
        "per_instance": per_instance,
        "runner_sha256": sha256(Path(__file__)),
        "source_build": manifest["expected_build"],
        "started": started, "finished": time.strftime("%Y-%m-%d %H:%M:%S"),
        "environment": ec.environment_snapshot(),
    }
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with (OUTPUT_DIR / "matched_kernel.jsonl").open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    (OUTPUT_DIR / "matched_kernel_analysis.json").write_text(json.dumps(analysis, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(analysis, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.parse_args()
    run()
