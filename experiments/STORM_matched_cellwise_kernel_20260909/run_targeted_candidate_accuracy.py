from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path

import numpy as np


ROOT = Path(r"C:\Users\USER\Desktop\OGC 2026")
SOURCE = ROOT / "논문준비" / "STORM_matched_cellwise_kernel_20260909"
RUNNER = SOURCE / "run_matched_cellwise_kernel.py"
OUTPUT = SOURCE / "targeted_candidate_accuracy.json"

CAPS = (1, 2, 7, 64, 192)


def load_runner():
    spec = importlib.util.spec_from_file_location("matched_runner", RUNNER)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def scan_all(runner, query, orient, solver, cap):
    q = dict(query)
    q["cap"] = cap
    outputs = {}
    for name, function in (
        ("packed", lambda r, c: runner.call_packed(q, orient, solver, r, c)),
        ("cell", lambda r, c: runner.call_cell(q, r, c)),
        ("sparse", lambda r, c: runner.call_sparse_cell(q, r, c)),
    ):
        out_r = np.empty(cap, dtype=np.int64)
        out_c = np.empty(cap, dtype=np.int64)
        count = int(function(out_r, out_c))
        outputs[name] = (count, tuple(zip(out_r[:count].tolist(), out_c[:count].tolist())))
    return outputs


def choose_geometry(blocks, bay_width, bay_height):
    choices = []
    for block in blocks:
        for orient in block.orients:
            lx0, ly0, lx1, ly1 = orient.bbox
            width = lx1 - lx0
            height = ly1 - ly0
            if width <= bay_width and height <= bay_height:
                choices.append((width * height, block.proc, block, orient))
    choices.sort(key=lambda item: (item[0], item[1]))
    return choices


def run():
    runner = load_runner()
    ec, paths, solver, transforms = runner.load_modules()
    solver._RES = 2
    solver._NEST = True
    solver._KLVL = 1
    solver._KMAX = 6
    records = []
    failures = []
    comparisons = 0
    started = time.strftime("%Y-%m-%d %H:%M:%S")

    for instance_index, label in enumerate(ec.INSTANCES):
        original = json.loads((paths["benchmark"] / f"{label}.json").read_text(encoding="utf-8"))
        for representation in ("K2", "Full"):
            problem = transforms.apply_transform(original, "k2" if representation == "K2" else "none")
            blocks = solver.preprocess(problem)
            probe = solver.State(problem, blocks)
            bay = max(range(probe.n_bays), key=lambda j: probe.bays[j][0] * probe.bays[j][1])
            bay_width, bay_height = probe.bays[bay]
            choices = choose_geometry(blocks, bay_width, bay_height)
            accepted = None

            for attempt, (_, _, block, orient) in enumerate(choices[:40]):
                state = solver.State(problem, blocks)
                latest = max(0, state.T - block.proc - 1)
                entry = min(latest, max(0, block.release))
                exit_day = entry + block.proc
                state.ensure_T(exit_day)
                query = runner.prepared_query(state, orient, bay, entry, exit_day, solver)
                if query is None or query["nrow"] * query["ncol"] < 193 or not len(query["levels"]):
                    continue
                level = int(query["levels"][0])
                mask_row = int(query["mask_rows"][0])
                mask_col = int(query["mask_cols"][0])
                candidate_offsets = {
                    (0, 0),
                    (0, min(1, int(query["ncol"]) - 1)),
                    (min(1, int(query["nrow"]) - 1), 0),
                    (min(3, int(query["nrow"]) - 1), min(3, int(query["ncol"]) - 1)),
                    (min(7, int(query["nrow"]) - 1), min(7, int(query["ncol"]) - 1)),
                }
                for row_offset, col_offset in candidate_offsets:
                    occupied_row = int(query["r_base"] + mask_row + row_offset)
                    occupied_col = int(query["c_base"] + mask_col + col_offset)
                    occupied_word, occupied_bit = divmod(occupied_col, 64)
                    state.gL[bay][level][entry, occupied_row, occupied_word] |= (
                        np.uint64(1) << np.uint64(occupied_bit)
                    )
                state._occ_ver[bay] += 1
                state._occ_cache.clear()
                query = runner.prepared_query(state, orient, bay, entry, exit_day, solver)
                assert query is not None and bool(query["cell_occupancy"].any())
                lattice_size = int(query["nrow"] * query["ncol"])
                full_outputs = scan_all(runner, query, orient, solver, lattice_size)
                if len(set(full_outputs.values())) != 1:
                    raise RuntimeError(f"full-scan mismatch: {label} {representation} attempt {attempt}")
                full_count, full_coords = full_outputs["packed"]
                blocked_count = lattice_size - full_count
                if full_count < 192 or blocked_count < 5:
                    continue

                cap_results = []
                for requested_cap in CAPS:
                    cap = min(requested_cap, lattice_size)
                    outputs = scan_all(runner, query, orient, solver, cap)
                    if len(set(outputs.values())) != 1:
                        raise RuntimeError(
                            f"cap mismatch: {label} {representation} attempt {attempt} cap {cap}"
                        )
                    count, coords = outputs["packed"]
                    expected_count = min(cap, full_count)
                    if count != expected_count or coords != full_coords[:expected_count]:
                        raise RuntimeError(
                            f"prefix mismatch: {label} {representation} attempt {attempt} cap {cap}"
                        )
                    cap_results.append({"cap": cap, "returned": count})
                    comparisons += 1

                accepted = {
                    "instance": label,
                    "representation": representation,
                    "attempt": attempt,
                    "lattice_positions": lattice_size,
                    "feasible_candidates": full_count,
                    "blocked_candidates": blocked_count,
                    "positive_occupancy_cells": int(query["cell_occupancy"].sum()),
                    "cap_results": cap_results,
                    "all_three_scans_exact": True,
                }
                records.append(accepted)
                break

            if accepted is None:
                failures.append({"instance": label, "representation": representation})

    expected_records = len(ec.INSTANCES) * 2
    summary = {
        "status": "PASS" if len(records) == expected_records and not failures else "FAIL",
        "purpose": "targeted candidate-order and return-cap correctness audit",
        "instances": len(ec.INSTANCES),
        "representations": ["K2", "Full"],
        "target_states": len(records),
        "cap_specific_comparisons": comparisons,
        "all_states_have_positive_occupancy": all(r["positive_occupancy_cells"] > 0 for r in records),
        "all_states_have_feasible_and_blocked_candidates": all(
            r["feasible_candidates"] >= 192 and r["blocked_candidates"] >= 5 for r in records
        ),
        "all_three_scans_exact": all(r["all_three_scans_exact"] for r in records),
        "failures": failures,
        "records": records,
        "runner_sha256": runner.sha256(RUNNER),
        "started": started,
        "finished": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    OUTPUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in summary.items() if key != "records"}, indent=2))
    if summary["status"] != "PASS":
        raise SystemExit(2)


if __name__ == "__main__":
    run()
