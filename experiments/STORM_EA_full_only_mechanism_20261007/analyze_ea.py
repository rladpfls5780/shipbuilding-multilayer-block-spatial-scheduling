#!/usr/bin/env python3
"""Analyse EA (exploratory, post hoc; see protocol_EA.md).

For each (instance, seed) block in which both runs were accepted:

1. The final Full schedule is re-evaluated on the K2-transformed instance with the
   benchmark checker's own primitives (check_entry, check_exit, check_collisions,
   Bay.contains_block).  check_feasibility stops at the first failing stage; here every
   violation is collected, and the sequential replay does not drop an obstructed block,
   so one violation does not hide or cause others.  A conflict pair is two blocks that
   violate the K2 geometry together.
2. Full-only placements: the placements that must be undone for K2 to accept the schedule,
   found by a greedy cover of the conflict pairs (most remaining partners first).
3. Block level: tardiness of every block in the Full and the K2 schedule of the same
   instance and seed.
4. Within-schedule counterfactual: the Full-only placements are removed and the same blocks
   are reinserted one at a time by the solver's own best-insertion routine, once under the
   K2 geometry (repair) and once under the Full geometry (control); all other placements
   stay fixed.  repair - control is the objective increase attributable to forbidding the
   Full-only placements.

Validation (every block; any failure is reported, nothing is dropped silently):
   the K2 schedule has no violation on the K2 geometry and the Full schedule none on the
   Full geometry (the evaluator has no false positives on accepted schedules);
   on the K2 geometry the benchmark checker's verdict for the Full schedule agrees with the
   evaluator, and every block pair it names is among the evaluator's pairs;
   the remaining placements have no K2 violation; the repaired schedules are accepted by
   the benchmark checker (repair: K2 and original instance; control: original instance).

usage
  python analyze_ea.py full   [--workers 6]
  python analyze_ea.py dryrun [--workers 1]
Outputs results/<suite>_analysis.json, _summary.md, _per_run.csv, _conflicts.json.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
import math
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

import ea_common as C
from ea_common import ec

EPS = 1e-9
_TOOLS = {}


# --------------------------------------------------------------------------
# tools: benchmark checker, transforms, frozen solver with the E9 settings
# --------------------------------------------------------------------------
def _md5(path):
    return hashlib.md5(Path(path).read_bytes()).hexdigest()


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def load_tools(runtime_dir):
    if _TOOLS:
        return _TOOLS
    paths = ec.runtime_paths(runtime_dir)
    checker = Path(paths["checker"]) / "utils.py"
    engine = Path(paths["engine"]) / "solver.py"
    if _md5(checker) != C.BUILD["checker_md5"]:
        raise SystemExit("benchmark checker differs from the E9 build: " + str(checker))
    if _md5(engine) != C.BUILD["solver_md5"]:
        raise SystemExit("solver differs from the frozen build: " + str(engine))
    ref = _load_module("ea_benchmark_checker", checker)
    transforms = _load_module("ea_transforms", C.E9_DIR / "transforms.py")
    sys.path.insert(0, str(engine.parent))
    solver = _load_module("solver", engine)
    solver._RES = int(C.EXECUTION["res"])
    solver._NEST = bool(C.EXECUTION["nest"])
    for key, value in C.EXECUTION["overrides"].items():
        setattr(solver, key, value)
    if not getattr(solver, "_HAS_NUMBA", False):
        raise SystemExit("Numba is required, as in the E9 runs")
    solver._USE_NUMBA = True          # bit-packed scan, as in the packed arms
    _TOOLS.update(ref=ref, transforms=transforms, solver=solver, paths=paths)
    return _TOOLS


# --------------------------------------------------------------------------
# schedules and the all-violation evaluator
# --------------------------------------------------------------------------
def parse_solution(solution):
    """bid -> (bay, x, y, orient_idx, entry, exit), read as check_feasibility reads it."""
    rec = {}
    for t_str, ops in solution["operations"].items():
        t = int(t_str)
        for op in ops:
            item = rec.setdefault(op["block_id"], [None] * 6)
            if op["type"] == "ENTRY":
                item[0] = op["bay_id"]
                item[1] = int(round(op.get("x", 0)))
                item[2] = int(round(op.get("y", 0)))
                item[3] = op.get("orient_idx", 0)
                item[4] = t
            elif op["type"] == "EXIT":
                item[5] = t
    return {bid: tuple(v) for bid, v in rec.items()}


def all_violations(ref, prob, solution, sched, subset=None):
    """Every violation of check_feasibility stages 2-5 (records, not just the first stage).

    Record: (kind, mover, other, day, mover_layer, other_layer); other is None for a bay
    boundary or an ordering record.  subset restricts the schedule to those block ids.
    """
    ids = set(sched) if subset is None else set(subset)
    data = prob["blocks"]
    obj = {b: ref.Block(block_id=b, block_data=data[b], x=sched[b][1], y=sched[b][2],
                        orient_idx=sched[b][3]) for b in ids}
    bays = {}
    members = defaultdict(list)
    for b in sorted(ids):
        members[sched[b][0]].append(b)
    out = []
    for j, group in members.items():
        bay = bays.setdefault(j, ref.Bay.from_dict(prob["bays"][j], j))
        for i in group:
            a_i, e_i = sched[i][4], sched[i][5]
            present = [obj[k] for k in group if k != i and sched[k][4] < a_i < sched[k][5]]
            for o in ref.check_entry(bay, present, obj[i]):
                if o.existing_block.block_id == i:
                    out.append(("boundary", i, None, a_i, 0, 0))
                else:
                    out.append(("entry", i, o.existing_block.block_id, a_i, o.new_layer, o.exist_layer))
            present = [obj[k] for k in group if k == i or sched[k][4] < e_i < sched[k][5]]
            for o in ref.check_exit(bay, present, obj[i]):
                out.append(("exit", i, o.existing_block.block_id, e_i, o.new_layer, o.exist_layer))
            if not bay.contains_block(obj[i]):
                out.append(("boundary", i, None, a_i, 0, 0))
        for p_idx in range(len(group)):
            p = group[p_idx]
            for q in group[p_idx + 1:]:
                if sched[p][4] < sched[q][5] and sched[q][4] < sched[p][5]:
                    for r in ref.check_collisions(bay, [obj[p], obj[q]]):
                        out.append(("overlap", p, q, max(sched[p][4], sched[q][4]),
                                    r.layer_index, r.layer_index))
    present = defaultdict(set)
    for t_str in sorted(solution["operations"], key=int):
        ops = [op for op in solution["operations"][t_str] if op["block_id"] in ids]
        seen_entry = False
        for op in ops:
            if op["type"] == "EXIT" and seen_entry:
                out.append(("order", op["block_id"], None, int(t_str), 0, 0))
            if op["type"] == "ENTRY":
                seen_entry = True
        for op in ops:
            b = op["block_id"]
            j = sched[b][0]
            bay = bays.setdefault(j, ref.Bay.from_dict(prob["bays"][j], j))
            others = [obj[k] for k in present[j]]
            if op["type"] == "ENTRY":
                for o in ref.check_entry(bay, others, obj[b]):
                    if o.existing_block.block_id == b:
                        out.append(("boundary", b, None, int(t_str), 0, 0))
                    else:
                        out.append(("entry_seq", b, o.existing_block.block_id, int(t_str),
                                    o.new_layer, o.exist_layer))
                present[j].add(b)          # kept even when obstructed: no cascade
            else:
                for o in ref.check_exit(bay, others, obj[b]):
                    out.append(("exit_seq", b, o.existing_block.block_id, int(t_str),
                                o.new_layer, o.exist_layer))
                present[j].discard(b)
    return out


def conflict_pairs(records):
    pairs = {}
    for kind, a, b, day, k, j in records:
        if b is None:
            continue
        key = (min(a, b), max(a, b))
        pairs.setdefault(key, set()).add((kind, k, j))
    return pairs


_PAIR_PATTERNS = (re.compile(r"block (\d+) (?:entry|exit) obstructed by block (\d+)"),
                  re.compile(r"block (\d+) and block (\d+) collide"),
                  re.compile(r"(?:ENTRY|EXIT) block (\d+) obstructed by block (\d+)"))


_CASCADE = re.compile(r"EXIT block \d+ is not present")


def checker_pairs(violations):
    """Block pairs named by check_feasibility.  In its stage 5 an obstructed block is never
    added, so its later EXIT is reported as 'not present'; those follow-on messages name no
    pair and are skipped."""
    pairs, unpaired = set(), []
    for text in violations:
        if _CASCADE.search(text):
            continue
        for pattern in _PAIR_PATTERNS:
            match = pattern.search(text)
            if match:
                a, b = int(match.group(1)), int(match.group(2))
                pairs.add((min(a, b), max(a, b)))
                break
        else:
            unpaired.append(text)
    return pairs, unpaired


def greedy_cover(pairs, sched):
    """Placements to undo: most remaining partners first; ties to later entry, larger id."""
    adj = defaultdict(set)
    for a, b in pairs:
        adj[a].add(b)
        adj[b].add(a)
    cover = []
    while True:
        live = [b for b, nbrs in adj.items() if nbrs]
        if not live:
            return cover
        best = max(live, key=lambda b: (len(adj[b]), sched[b][4], b))
        cover.append(best)
        for other in list(adj[best]):
            adj[other].discard(best)
        adj[best].clear()


# --------------------------------------------------------------------------
# within-schedule counterfactual with the solver's own insertion routine
# --------------------------------------------------------------------------
class Geometry:
    """Solver pre-processing of one representation of one instance (shared by all seeds)."""

    def __init__(self, solver, prob):
        self.solver = solver
        self.prob = prob
        self.multi = solver.preprocess(prob)
        self._single = {}

    def record(self, bid, oi):
        """(BlockInfo, opos) for block bid fixed in orientation oi."""
        info = self.multi[bid]
        if oi in info.orient_ids:
            return info, info.orient_ids.index(oi), False
        key = (bid, oi)
        if key not in self._single:          # orientation merged with an identical raster
            block = {k: v for k, v in self.prob["blocks"][bid].items() if k != "shape"}
            block["shape"] = [self.prob["blocks"][bid]["shape"][oi]]
            one = {"bays": self.prob["bays"], "weights": self.prob.get("weights", {}),
                   "blocks": [block]}
            self._single[key] = self.solver.preprocess(one)[0]
        return self._single[key], 0, True


def reinsert(geom, sched, kept, order):
    solver = geom.solver
    blocks = list(geom.multi)
    st = solver.State(geom.prob, blocks)
    remap = {}
    for bid in sorted(kept, key=lambda b: (sched[b][4], b)):
        bay, x, y, oi, entry, ex = sched[bid]
        info, opos, single = geom.record(bid, oi)
        if single:
            blocks[bid] = info
            remap[bid] = oi
        st.add(bid, bay, x, y, opos, entry, ex)
    for bid in order:
        st.insert_best(bid)
    solution = st.to_solution()
    for ops in solution["operations"].values():
        for op in ops:
            if op["type"] == "ENTRY" and op["block_id"] in remap:
                op["orient_idx"] = int(remap[op["block_id"]])
    return solution


# --------------------------------------------------------------------------
# one (instance, seed) block
# --------------------------------------------------------------------------
def tardiness(prob, sched):
    return {b: max(0, sched[b][5] - prob["blocks"][b]["due_date"]) for b in sched}


def objective_parts(result):
    return {k: result.get(k) for k in ("objective", "obj1", "obj2", "obj3")}


def close(a, b):
    return a is not None and b is not None and abs(a - b) <= 1e-6 * max(1.0, abs(a), abs(b))


def analyse_pair(tools, prob, tprob, geoms, label, seed, full_entry, k2_entry):
    ref = tools["ref"]
    problems = []
    sol_f = full_entry["sidecar"]["solution"]
    sol_k = k2_entry["sidecar"]["solution"]
    row_f, row_k = full_entry["row"], k2_entry["row"]
    sched_f, sched_k = parse_solution(sol_f), parse_solution(sol_k)
    n = len(prob["blocks"])
    if set(sched_f) != set(range(n)) or set(sched_k) != set(range(n)):
        problems.append("schedule does not place every block exactly once")

    chk_f = ref.check_feasibility(prob, sol_f)
    chk_k = ref.check_feasibility(prob, sol_k)
    if not chk_f["feasible"] or not close(chk_f["objective"], row_f["objective"]):
        problems.append("Full schedule: checker result differs from the run row")
    if not chk_k["feasible"] or not close(chk_k["objective"], row_k["objective"]):
        problems.append("K2 schedule: checker result differs from the run row")
    chk_k_k2 = ref.check_feasibility(tprob, sol_k)
    if not chk_k_k2["feasible"]:
        problems.append("K2 schedule rejected on the K2 geometry")
    if all_violations(ref, tprob, sol_k, sched_k):
        problems.append("negative control: evaluator reports violations for the K2 schedule on K2")
    if all_violations(ref, prob, sol_f, sched_f):
        problems.append("positive control: evaluator reports violations for the accepted Full schedule")

    records = all_violations(ref, tprob, sol_f, sched_f)
    pairs = conflict_pairs(records)
    chk_f_k2 = ref.check_feasibility(tprob, sol_f)
    if bool(chk_f_k2["feasible"]) != (not records):
        problems.append("K2 verdict for the Full schedule disagrees with the evaluator")
    named, unpaired = checker_pairs(chk_f_k2.get("violations") or [])
    if not named <= set(pairs):
        problems.append("checker names pairs the evaluator missed: %s" % sorted(named - set(pairs))[:5])
    if unpaired:
        problems.append("checker violations without a block pair: %s" % unpaired[:3])
    if any(r[2] is None for r in records):
        problems.append("boundary or ordering record on the K2 geometry")

    layers = {b: len(prob["blocks"][b]["shape"][0]["layers"]) for b in range(n)}
    deep = {b for b in range(n) if layers[b] >= C.ANALYSIS["deep_block_min_layers"]}
    involved = {b for pair in pairs for b in pair}
    cover = greedy_cover(pairs, sched_f)
    kept = set(range(n)) - set(cover)
    if pairs and all_violations(ref, tprob, sol_f, sched_f, subset=kept):
        problems.append("remaining placements still violate the K2 geometry")
    kinds = Counter()
    for marks in pairs.values():
        layer_pairs = {(k, j) for _, k, j in marks}
        kinds["same_level" if any(k == j for k, j in layer_pairs) else "crane_path"] += 1

    t_f, t_k = tardiness(prob, sched_f), tardiness(prob, sched_k)
    diff = {b: t_k[b] - t_f[b] for b in range(n)}

    def mean(values):
        values = list(values)
        return statistics.fmean(values) if values else None

    inv_deep, oth_deep = involved & deep, deep - involved
    block_level = {
        "mean_tardiness_gain_involved_deep": mean(diff[b] for b in inv_deep),
        "mean_tardiness_gain_other_deep": mean(diff[b] for b in oth_deep),
        "mean_tardiness_gain_involved": mean(diff[b] for b in involved),
        "mean_tardiness_gain_other": mean(diff[b] for b in set(range(n)) - involved),
        "sum_tardiness_gain_involved": sum(diff[b] for b in involved),
        "sum_tardiness_gain_all": sum(diff.values()),
    }
    a, b = (block_level["mean_tardiness_gain_involved_deep"],
            block_level["mean_tardiness_gain_other_deep"])
    block_level["involved_minus_other_deep"] = (a - b) if a is not None and b is not None else None

    z_f, z_k = float(row_f["objective"]), float(row_k["objective"])
    out = {
        "label": label, "seed": seed, "depth": C.depth_of(label), "cell": C.design_cell(label),
        "n_blocks": n, "n_deep": len(deep),
        "full_only_placements": len(cover), "blocks_involved": len(involved),
        "conflict_pairs": len(pairs), "pairs_same_level": kinds["same_level"],
        "pairs_crane_path": kinds["crane_path"],
        "share_full_only": len(cover) / n, "share_involved": len(involved) / n,
        "share_deep_involved": (len(inv_deep) / len(deep)) if deep else None,
        "objective_full": z_f, "objective_k2": z_k,
        "gap_pct": 100.0 * (z_k - z_f) / z_k if z_k > 0 else None,
        "gap_abs": z_k - z_f,
        "tardiness_full": chk_f["obj1"], "tardiness_k2": chk_k["obj1"],
        "checker_stage_full_on_k2": chk_f_k2.get("stage"),
    }
    out.update(block_level)

    if cover:
        order = sorted(cover, key=lambda bid: (prob["blocks"][bid]["due_date"],
                                               prob["blocks"][bid]["release_time"], bid))
        sol_rk = reinsert(geoms["k2"], sched_f, kept, order)
        sol_rf = reinsert(geoms["full"], sched_f, kept, order)
        rk_k2 = ref.check_feasibility(tprob, sol_rk)
        rk = ref.check_feasibility(prob, sol_rk)
        rf = ref.check_feasibility(prob, sol_rf)
        if not (rk_k2["feasible"] and rk["feasible"] and close(rk_k2["objective"], rk["objective"])):
            problems.append("K2 repair not accepted by the benchmark checker")
        if not rf["feasible"]:
            problems.append("Full control not accepted by the benchmark checker")
        if rk["feasible"] and rf["feasible"]:
            z_rk, z_rf = float(rk["objective"]), float(rf["objective"])
            out.update({
                "objective_repair_k2": z_rk, "objective_control_full": z_rf,
                "repair_pct": 100.0 * (z_rk - z_f) / z_f if z_f > 0 else None,
                "control_pct": 100.0 * (z_rf - z_f) / z_f if z_f > 0 else None,
                "attributable_pct": 100.0 * (z_rk - z_rf) / z_f if z_f > 0 else None,
                "attributable_abs": z_rk - z_rf,
                "repair_tardiness_days": rk["obj1"] - chk_f["obj1"],
                "control_tardiness_days": rf["obj1"] - chk_f["obj1"],
                "attributable_tardiness_days": rk["obj1"] - rf["obj1"],
            })
    else:
        out.update({"objective_repair_k2": z_f, "objective_control_full": z_f,
                    "repair_pct": 0.0, "control_pct": 0.0, "attributable_pct": 0.0,
                    "attributable_abs": 0.0, "repair_tardiness_days": 0.0,
                    "control_tardiness_days": 0.0, "attributable_tardiness_days": 0.0})
    out["problems"] = problems
    detail = {"label": label, "seed": seed, "cover": cover,
              "pairs": [[a, b, sorted(list(m) for m in marks)] for (a, b), marks in sorted(pairs.items())]}
    return out, detail


def analyse_instance(task):
    """Worker: all accepted (instance, seed) blocks of one instance."""
    runtime_dir, label, items = task
    tools = load_tools(runtime_dir)
    path = Path(tools["paths"]["benchmark"]) / (label + ".json")
    if ec.sha256(path) != C.INSTANCE_SHA[label]:
        raise SystemExit("instance changed: " + label)
    prob = json.loads(path.read_text(encoding="utf-8"))
    tprob = tools["transforms"].apply_transform(prob, "k2")
    geoms = {"k2": Geometry(tools["solver"], tprob), "full": Geometry(tools["solver"], prob)}
    results, details = [], []
    for seed, full_entry, k2_entry in items:
        t0 = time.time()
        try:
            out, detail = analyse_pair(tools, prob, tprob, geoms, label, seed, full_entry, k2_entry)
        except Exception as exc:
            out = {"label": label, "seed": seed, "depth": C.depth_of(label),
                   "cell": C.design_cell(label),
                   "problems": ["analysis error: %s: %s" % (type(exc).__name__, exc)]}
            detail = {"label": label, "seed": seed, "error": out["problems"][0]}
        out["analysis_s"] = round(time.time() - t0, 2)
        results.append(out)
        details.append(detail)
    return results, details


def collect_tasks(blocks, runtime_dir):
    tasks, skipped = defaultdict(list), []
    for (label, seed), entries in sorted(blocks.items()):
        by_arm = {e["row"]["arm"]: e for e in entries}
        full, k2 = by_arm.get("Full_packed"), by_arm.get("K2_packed")
        if (full and k2 and full["row"].get("ok") is True and k2["row"].get("ok") is True
                and full.get("sidecar") and k2.get("sidecar")):
            tasks[label].append((seed, full, k2))
        else:
            skipped.append({"label": label, "seed": seed})
    return [(runtime_dir, label, items) for label, items in sorted(tasks.items())], skipped


def run_tasks(tasks, workers):
    results, details = [], []
    if workers <= 1:
        for task in tasks:
            r, d = analyse_instance(task)
            results += r
            details += d
        return results, details
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for r, d in pool.map(analyse_instance, tasks):
            results += r
            details += d
    return results, details


# --------------------------------------------------------------------------
# smoke self-check (called by run_ea.py smoke)
# --------------------------------------------------------------------------
def self_check(blocks, runtime_dir):
    tasks, skipped = collect_tasks(blocks, runtime_dir)
    results, _ = run_tasks(tasks, 1)
    problems = ["%s seed %s: %s" % (r["label"], r["seed"], p)
                for r in results for p in r.get("problems", [])]
    if skipped or not results:
        problems.append("smoke blocks without two accepted runs: %s" % skipped)
    return {"pass": not problems, "problems": problems,
            "blocks": [{k: r.get(k) for k in ("label", "seed", "full_only_placements",
                                               "blocks_involved", "conflict_pairs",
                                               "attributable_pct", "analysis_s")}
                       for r in results]}


# --------------------------------------------------------------------------
# summaries
# --------------------------------------------------------------------------
def stratified_bootstrap_ci(values, strata, reps, seed):
    """As in analyze_e9.py: medians of resamples drawn within design cells."""
    if not values:
        return [None, None]
    groups = {}
    for value, stratum in zip(values, strata):
        groups.setdefault(stratum, []).append(float(value))
    rng = np.random.default_rng(seed)
    arrays = [np.asarray(groups[key], dtype=float) for key in sorted(groups)]
    samples = np.empty(reps, dtype=float)
    for start in range(0, reps, 5000):
        count = min(5000, reps - start)
        chunks = [arr[rng.integers(0, len(arr), size=(count, len(arr)))] for arr in arrays]
        samples[start:start + count] = np.median(np.concatenate(chunks, axis=1), axis=1)
    return [float(np.quantile(samples, 0.025)), float(np.quantile(samples, 0.975))]


def summarize(per_instance, field, reps, seed, labels=None):
    keys = [l for l in (sorted(per_instance) if labels is None else labels)
            if l in per_instance and per_instance[l].get(field) is not None]
    values = [per_instance[l][field] for l in keys]
    if not values:
        return {"n_instances": 0, "median": None, "bootstrap_95_ci": [None, None]}
    return {
        "n_instances": len(values),
        "median": statistics.median(values),
        "bootstrap_95_ci": stratified_bootstrap_ci(values, [C.design_cell(l) for l in keys],
                                                   reps, seed),
        "positive_zero_negative": [sum(v > EPS for v in values), sum(abs(v) <= EPS for v in values),
                                   sum(v < -EPS for v in values)],
        "min": min(values), "max": max(values),
    }


def ranks(values):
    order = sorted(range(len(values)), key=lambda i: values[i])
    out = [0.0] * len(values)
    pos = 0
    while pos < len(order):
        end = pos + 1
        while end < len(order) and values[order[end]] == values[order[pos]]:
            end += 1
        for k in range(pos, end):
            out[order[k]] = (pos + end - 1) / 2.0 + 1.0
        pos = end
    return out


def spearman(x, y):
    if len(x) < 3:
        return None
    rx, ry = np.asarray(ranks(x)), np.asarray(ranks(y))
    if rx.std() == 0 or ry.std() == 0:
        return None
    return float(np.corrcoef(rx, ry)[0, 1])


def spearman_ci(x, y, reps, seed):
    rng = np.random.default_rng(seed)
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    vals = []
    for _ in range(reps):
        idx = rng.integers(0, len(x), size=len(x))
        value = spearman(list(x[idx]), list(y[idx]))
        if value is not None:
            vals.append(value)
    if not vals:
        return [None, None]
    return [float(np.quantile(vals, 0.025)), float(np.quantile(vals, 0.975))]


FIELDS = ("full_only_placements", "blocks_involved", "conflict_pairs", "share_full_only",
          "share_involved", "share_deep_involved", "pairs_same_level", "pairs_crane_path",
          "gap_pct", "repair_pct", "control_pct", "attributable_pct",
          "repair_tardiness_days", "control_tardiness_days", "attributable_tardiness_days",
          "involved_minus_other_deep", "mean_tardiness_gain_involved_deep",
          "mean_tardiness_gain_other_deep", "objective_full", "objective_k2")


def per_instance_medians(results, min_seeds, labels):
    by_label = defaultdict(list)
    for r in results:
        if not r.get("problems"):
            by_label[r["label"]].append(r)
    per, excluded = {}, {}
    for label in labels:
        rows = by_label.get(label, [])
        if len(rows) < min_seeds:
            excluded[label] = len(rows)
            continue
        item = {"n_seeds": len(rows)}
        for field in FIELDS:
            vals = [r[field] for r in rows if r.get(field) is not None]
            item[field] = statistics.median(vals) if vals else None
        item["schedules_with_full_only"] = sum(r["full_only_placements"] > 0 for r in rows)
        per[label] = item
    return per, excluded


def analyse(mode, runtime_dir, workers):
    C.verify_e9_reference()
    suite = C.suite_name(mode)
    results_path = C.results_dir(mode)
    blocks = C.load_block_entries(C.block_dir(mode))
    if mode == "full":
        completion = results_path / ("%s_completion.json" % suite)
        if not completion.is_file():
            raise SystemExit("run not complete: " + str(completion))
    tasks, skipped = collect_tasks(blocks, runtime_dir)
    print("EA analysis %s: blocks=%d analysable=%d skipped=%d workers=%d" %
          (mode, len(blocks), sum(len(t[2]) for t in tasks), len(skipped), workers), flush=True)
    t0 = time.time()
    results, details = run_tasks(tasks, workers)
    elapsed = time.time() - t0
    reps = C.ANALYSIS["bootstrap_reps"] if mode == "full" else 2000
    seed0 = C.ANALYSIS["bootstrap_seed"]
    seeds_planned = C.RUNS["seeds"] if mode == "full" else max([s for _, s in blocks] or [1])
    min_seeds = C.ANALYSIS["min_valid_seeds_per_instance"] if mode == "full" else 1
    planned_labels = C.LABELS if mode == "full" else tuple(sorted({l for l, _ in blocks}))
    per, excluded = per_instance_medians(results, min_seeds, planned_labels)

    rows = [e["row"] for entries in blocks.values() for e in entries]
    availability = {arm: {"planned": len(C.LABELS) * seeds_planned if mode == "full" else None,
                          "terminal": sum(r.get("arm") == arm for r in rows),
                          "accepted": sum(r.get("arm") == arm and r.get("ok") is True for r in rows),
                          "failure_stages": dict(Counter(r.get("stage") for r in rows
                                                         if r.get("arm") == arm and r.get("ok") is not True))}
                    for arm in C.ARMS}
    problem_rows = [{"label": r["label"], "seed": r["seed"], "problems": r["problems"]}
                    for r in results if r.get("problems")]

    summary = {}
    for offset, field in enumerate(FIELDS):
        summary[field] = summarize(per, field, reps, seed0 + offset)
        summary[field]["by_depth"] = {
            depth: summarize(per, field, reps, seed0 + 100 + offset,
                             [l for l in per if C.depth_of(l) == depth])
            for depth in ("d4", "d6")}

    observed_count = sum(1 for item in per.values() if (item["full_only_placements"] or 0) >= 1)
    attr = summary["attributable_pct"]
    observed = observed_count >= 21 if mode == "full" else None
    linked = (attr["median"] is not None and attr["median"] > 0 and
              attr["bootstrap_95_ci"][0] is not None and attr["bootstrap_95_ci"][0] > 0)
    reading = {"instances_with_full_only": observed_count, "observed": observed,
               "linked": linked,
               "branch": (1 if (observed and linked) else 2) if mode == "full" else None,
               "rule": C.ANALYSIS["reading_rule"]}

    e9 = json.loads((C.E9_DIR / "results" / "e9_main_depth_x_scan_strict180_analysis.json")
                    .read_text(encoding="utf-8"))
    e9_p1 = {l: v["median"] for l, v in e9["P1_full_vs_k2_packed"]["per_instance"].items()}
    keys = [l for l in per if per[l].get("share_full_only") is not None and l in e9_p1
            and per[l].get("gap_pct") is not None]
    association = {
        "n_instances": len(keys),
        "spearman_share_vs_e9_gap": spearman([per[l]["share_full_only"] for l in keys],
                                             [e9_p1[l] for l in keys]),
        "spearman_share_vs_ea_gap": spearman([per[l]["share_full_only"] for l in keys],
                                             [per[l]["gap_pct"] for l in keys]),
    }
    if len(keys) >= 3:
        association["spearman_share_vs_e9_gap_ci"] = spearman_ci(
            [per[l]["share_full_only"] for l in keys], [e9_p1[l] for l in keys],
            min(reps, 10000), seed0 + 500)
    reproduction = {
        "ea_gap_median": summary["gap_pct"]["median"],
        "e9_gap_median_same_instances": statistics.median([e9_p1[l] for l in keys]) if keys else None,
        "median_instance_difference_ea_minus_e9": statistics.median(
            [per[l]["gap_pct"] - e9_p1[l] for l in keys]) if keys else None,
    }

    out = {
        "suite": suite, "mode": mode, "status": C.MANIFEST["status"],
        "protocol_version": C.MANIFEST["protocol_version"],
        "availability": availability, "skipped_blocks": skipped,
        "analysed_blocks": len(results), "blocks_with_validation_problems": problem_rows,
        "min_valid_seeds_per_instance": min_seeds, "excluded_instances": excluded,
        "summary": summary, "reading": reading, "association": association,
        "reproduction_vs_e9": reproduction, "per_instance": per, "per_run": results,
        "analysis_wall_s": round(elapsed, 1),
        "tool_sha256": {name: ec.sha256(C.HERE / name)
                        for name in ("ea_manifest.json", "ea_common.py", "run_ea.py", "analyze_ea.py")},
        "analyzed": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    stem = results_path / suite
    ec.write_json(str(stem) + "_analysis.json", out)
    C.write_json_atomic(str(stem) + "_conflicts.json", details)
    with open(str(stem) + "_per_run.csv", "w", newline="", encoding="utf-8") as sink:
        fields = ["label", "seed", "depth", "cell", "n_blocks", "n_deep"] + list(FIELDS) + \
                 ["checker_stage_full_on_k2", "analysis_s"]
        writer = csv.DictWriter(sink, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for r in sorted(results, key=lambda r: (r["label"], r["seed"])):
            writer.writerow(r)
    write_summary(str(stem) + "_summary.md", out)
    print("analysis written: %s_analysis.json (%.0f s); branch %d; validation problems: %d" %
          (stem, elapsed, reading["branch"], len(problem_rows)), flush=True)
    return out


def fmt(value, digits=2):
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return ("%." + str(digits) + "f") % value
    return str(value)


def write_summary(path, res):
    s = res["summary"]

    def line(name, field, unit=""):
        item = s[field]
        lo, hi = item["bootstrap_95_ci"]
        text = "- %s: median %s%s (95%% CI %s, %s; n = %s)" % (
            name, fmt(item["median"]), unit, fmt(lo), fmt(hi), item["n_instances"])
        depth = item.get("by_depth", {})
        if depth:
            text += "; four-layer %s, six-layer %s" % (fmt(depth["d4"]["median"]),
                                                       fmt(depth["d6"]["median"]))
        return text

    lines = [
        "# EA summary (%s)" % res["suite"], "",
        "Status: %s. Descriptive only; no hypothesis is tested." % res["status"], "",
        "## Runs", "",
    ]
    for arm, a in res["availability"].items():
        lines.append("- %s: accepted %d of %d terminal (planned %s); failures %s" % (
            arm, a["accepted"], a["terminal"], a["planned"], a["failure_stages"] or "none"))
    lines += ["- analysed blocks: %d; blocks with validation problems: %d; excluded instances: %s" % (
        res["analysed_blocks"], len(res["blocks_with_validation_problems"]),
        res["excluded_instances"] or "none"), "",
        "## Instance medians over seeds, summarized over instances", "",
        line("Full-only placements per Full schedule", "full_only_placements"),
        line("blocks involved in K2 conflicts", "blocks_involved"),
        line("share of blocks in Full-only placements", "share_full_only"),
        line("share of deep blocks involved", "share_deep_involved"),
        line("conflict pairs at the same K2 level", "pairs_same_level"),
        line("conflict pairs on the crane path", "pairs_crane_path"),
        line("Full-K2 gap in this rerun (%)", "gap_pct"),
        line("repair under K2, objective increase (%)", "repair_pct"),
        line("control under Full, objective increase (%)", "control_pct"),
        line("attributable increase, repair - control (%)", "attributable_pct"),
        line("attributable increase in total tardiness (days)", "attributable_tardiness_days"),
        line("block-level tardiness gain, involved minus other deep blocks (days)",
             "involved_minus_other_deep"),
        "", "## Reading rule (fixed in protocol_EA.md)", "",
        "- instances whose median Full schedule has at least one Full-only placement: %d of %d -> observed: %s"
        % (res["reading"]["instances_with_full_only"], len(res["per_instance"]) + len(res["excluded_instances"]),
           res["reading"]["observed"]),
        "- attributable increase above zero (median and CI lower bound): %s" % res["reading"]["linked"],
        "- branch %s (applies to the full suite only)" % res["reading"]["branch"], "",
        "## Association and reproduction (descriptive)", "",
        "- Spearman, share of Full-only placements vs E9 instance gap: %s (95%% CI %s)" % (
            fmt(res["association"].get("spearman_share_vs_e9_gap")),
            [fmt(v) for v in res["association"].get("spearman_share_vs_e9_gap_ci", [None, None])]),
        "- Spearman, share vs this rerun's gap: %s" % fmt(res["association"].get("spearman_share_vs_ea_gap")),
        "- Full-K2 gap: this rerun %s%%, E9 %s%% (median instance difference %s)" % (
            fmt(res["reproduction_vs_e9"]["ea_gap_median"]),
            fmt(res["reproduction_vs_e9"]["e9_gap_median_same_instances"]),
            fmt(res["reproduction_vs_e9"]["median_instance_difference_ea_minus_e9"])),
    ]
    if res["blocks_with_validation_problems"]:
        lines += ["", "## Validation problems", ""]
        for item in res["blocks_with_validation_problems"]:
            lines.append("- %s seed %s: %s" % (item["label"], item["seed"], "; ".join(item["problems"])))
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("full", "dryrun"))
    parser.add_argument("--runtime-dir", default=str(C.DEFAULT_RUNTIME))
    parser.add_argument("--workers", type=int, default=None)
    args = parser.parse_args()
    workers = args.workers if args.workers is not None else (C.RUNS["workers"] if args.mode == "full" else 1)
    analyse(args.mode, args.runtime_dir, workers)


if __name__ == "__main__":
    main()
