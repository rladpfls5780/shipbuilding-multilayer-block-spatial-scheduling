# -*- coding: utf-8 -*-
"""Gurobi long-run exact validation runner (plan v2, 2026-08-27).

Formulation: IDENTICAL to milp_rq4.py (same rasteriser, same candidate grid
POS_STRIDE / ORIENTS / E_WINDOW / E_STRIDE, same constraints (a)(b)(c), same
objective).  Only the solve protocol differs from the historical RQ4 runs:

  * common 2L-feasible MIP start given to BOTH arms (checker-verified,
    saved with SHA-256; KL receives exactly the same placement decisions)
  * Gurobi parameters per plan: TimeLimit, Threads=12, Seed=1, MIPGap=1e-4,
    MIPGapAbs=0.5 only when every placement cost is integral (recorded),
    everything else default (no MIPFocus / Presolve / NoRel overrides)
  * serial paired execution, arm order alternated by replicate parity
  * checkpoints at 300/900/1800/3600/7200 s via callback, incumbent trace,
    root-node bound after cuts, full Gurobi log + parameter dump per run
  * warm-start 300 s baseline (same start, same parameters) before long runs

Usage (instance_generator/experiments/):
  py milp_exact.py --stage 0 --phase baseline      # tiny set, 300 s
  py milp_exact.py --stage 0 --phase long          # tiny set, 7200 s
  py milp_exact.py --stage A --phase baseline|long # n=10 rho*=0.25
  py milp_exact.py --stage B|C|D ...
  options: --tl 7200 --baseline-tl 300 --dry --smoke
Output: 추가실험3/gurobi_7200_결과/runs.jsonl, logs/, starts/, params/
"""
import argparse
import glob
import hashlib
import importlib.util
import json
import math
import os
import platform
import re
import shutil
import sys
import tempfile
import time
from collections import defaultdict

import numpy as np
import scipy.sparse as sp
import gurobipy as gp
from gurobipy import GRB

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import milp_rq4 as RQ                                   # noqa: E402
from milp_rq4 import (rasterize, collapse2, to_solution,  # noqa: E402
                      POS_STRIDE, ORIENTS, E_WINDOW, E_STRIDE)

EXPERIMENT_VERSION = "gurobi_exact_v2_20260827"
RESULTS = os.path.abspath(os.path.join(ROOT, "..", "..", "추가실험3",
                                       "gurobi_7200_결과"))
REF_DIR = os.path.abspath(RQ.REF_DIR)
THREADS, SEED, MIPGAP = 12, 1, 1e-4
NODEFILE_START_GB = 32.0
# ASCII-only scratch dir for files written by Gurobi's C library (see solve())
GRB_TMP = os.path.join(tempfile.gettempdir(), "gurobi_exact_v2")
os.makedirs(os.path.join(GRB_TMP, "nodefiles"), exist_ok=True)
CHECKPOINTS = (300, 900, 1800, 3600, 7200)
ARM_NAME = {"KL": "layer-aware", "2L": "2L-constrained"}
STATUS = {1: "LOADED", 2: "OPTIMAL", 3: "INFEASIBLE", 4: "INF_OR_UNBD",
          5: "UNBOUNDED", 6: "CUTOFF", 7: "ITERATION_LIMIT", 8: "NODE_LIMIT",
          9: "TIME_LIMIT", 10: "SOLUTION_LIMIT", 11: "INTERRUPTED",
          12: "NUMERIC", 13: "SUBOPTIMAL", 14: "INPROGRESS",
          15: "USER_OBJ_LIMIT", 16: "WORK_LIMIT", 17: "MEM_LIMIT"}

STAGES = {
    "0": ("milp_tiny", "M_n*_d*_s*.json"),
    "A": ("milp", "M_n10_d25_s*.json"),
    "B": ("milp", "M_n10_d45_s*.json"),
    "C": ("milp", "M_n15_d*_s*.json"),
    "D": ("milp", "M_n20_d*_s*.json"),
}


def sha256_file(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def load_checker():
    spec = importlib.util.spec_from_file_location(
        "ref_utils", os.path.join(REF_DIR, "utils.py"))
    ref = importlib.util.module_from_spec(spec)
    sys.modules["ref_utils"] = ref
    spec.loader.exec_module(ref)
    return ref


# --------------------------------------------------------------------------
# formulation (verbatim semantics of milp_rq4.build_and_solve, split into
# build / start / solve so the same model object can receive a MIP start)
# --------------------------------------------------------------------------
def build(d, model):
    W, H = d["bays"][0]["width"], d["bays"][0]["height"]
    w1 = d["weights"]["w1"]
    blocks = d["blocks"]
    n = len(blocks)
    Tmax = max(b["release_time"] for b in blocks) + E_WINDOW + \
        max(b["processing_time"] for b in blocks) + 1
    nH = 2 if model == "2L" else max(len(b["shape"][0]["layers"])
                                     for b in blocks)
    ncell = W * H
    plc, plc_cost = [], []
    rasters = [rasterize(b, W, H) for b in blocks]
    for i, b in enumerate(blocks):
        rel, proc, due = b["release_time"], b["processing_time"], b["due_date"]
        etimes = list(range(rel, rel + E_WINDOW + 1, E_STRIDE))
        for o in ORIENTS:
            r = rasters[i][o]
            if r is None:
                continue
            (masks, (hc, wc), _off) = r
            for py in range(0, H - hc + 1, POS_STRIDE):
                for px in range(0, W - wc + 1, POS_STRIDE):
                    for e in etimes:
                        plc.append((i, o, px, py, e))
                        plc_cost.append(w1 * max(0, e + proc - due))
    P = len(plc)
    if P == 0:
        raise RuntimeError("no placements")
    occ_r, occ_c = [], []
    for pid, (i, o, px, py, e) in enumerate(plc):
        proc = blocks[i]["processing_time"]
        masks, (hc, wc), _off = rasters[i][o]
        use = collapse2(masks) if model == "2L" else masks
        ts_occ = np.arange(e, min(e + proc, Tmax))
        for hidx, m_ in enumerate(use):
            yy, xx = np.nonzero(m_)
            if not len(yy):
                continue
            cells = (yy + py) * W + (xx + px)
            base = (ts_occ[:, None] * nH + hidx) * ncell + cells[None, :]
            occ_r.append(base.ravel().astype(np.int64))
            occ_c.append(np.full(base.size, pid, dtype=np.int32))
    occ_r = np.concatenate(occ_r)
    occ_c = np.concatenate(occ_c)
    used, occ_r_c = np.unique(occ_r, return_inverse=True)
    nU = len(used)
    B = sp.coo_matrix((np.ones(len(occ_r), np.int8), (occ_r_c, occ_c)),
                      shape=(nU, P)).tocsr()
    row_of = {int(r): k for k, r in enumerate(used)}

    m = gp.Model(f"exact_{model}")
    Z = m.addMVar(P, vtype=GRB.BINARY, name="z")
    V = m.addMVar(nU, lb=0.0, ub=1.0, name="v")
    m.addConstr(V == B @ Z)
    A_r = np.array([p[0] for p in plc])
    A = sp.coo_matrix((np.ones(P, np.int8), (A_r, np.arange(P))),
                      shape=(n, P)).tocsr()
    m.addConstr(A @ Z == np.ones(n))
    lhs_rows, lhs_cols = [], []
    own = np.zeros(P)
    for pid, (i, o, px, py, e) in enumerate(plc):
        proc = blocks[i]["processing_time"]
        masks, (hc, wc), _off = rasters[i][o]
        use = collapse2(masks) if model == "2L" else masks
        minh = np.full((hc, wc), 99, dtype=np.int8)
        for hidx in range(len(use) - 1, -1, -1):
            minh[use[hidx]] = hidx
        yy, xx = np.nonzero(minh < 99)
        cells = (yy + py) * W + (xx + px)
        mh = minh[yy, xx].astype(np.int64)
        own[pid] = sum(int(m_.sum()) for m_ in use)
        for t in (e, e + proc):
            if t >= Tmax:
                continue
            for hidx in range(nH):
                for cc in cells[mh <= hidx]:
                    k = row_of.get(int((t * nH + hidx) * ncell + cc))
                    if k is not None:
                        lhs_rows.append(pid)
                        lhs_cols.append(k)
    if lhs_rows:
        L = sp.coo_matrix((np.ones(len(lhs_rows)),
                           (np.array(lhs_rows), np.array(lhs_cols))),
                          shape=(P, nU)).tocsr()
        terms = np.diff(L.indptr).astype(float)
        idx = np.nonzero(terms > 0)[0]
        m.addConstr((L @ V)[idx] - own[idx] * Z[idx]
                    <= terms[idx] * (1 - Z[idx]))
    m.setObjective(np.array(plc_cost, dtype=float) @ Z, GRB.MINIMIZE)
    m.update()
    return dict(m=m, Z=Z, plc=plc, plc_cost=plc_cost, rasters=rasters, P=P,
                nU=nU, Tmax=Tmax, nH=nH, W=W, H=H, ncell=ncell, blocks=blocks,
                n=n, model=model)


import inspect  # noqa: E402
FORMULATION_SHA = sha256_bytes(inspect.getsource(build).encode("utf-8"))


# --------------------------------------------------------------------------
# common 2L-feasible MIP start
# --------------------------------------------------------------------------
def greedy_2L(ctx):
    """milp_rq4.greedy_start with the 2L rule semantics (nH = 2)."""
    plc, plc_cost, rasters, blocks = ctx["plc"], ctx["plc_cost"], ctx["rasters"], ctx["blocks"]
    Tmax, nH, ncell, W, P, n = ctx["Tmax"], 2, ctx["ncell"], ctx["W"], ctx["P"], ctx["n"]

    def _geom(pid):
        i, o, px, py, e = plc[pid]
        proc = blocks[i]["processing_time"]
        masks, (hc, wc), _off = rasters[i][o]
        use = collapse2(masks)
        cph = []
        for m_ in use:
            yy, xx = np.nonzero(m_)
            cph.append((yy + py) * W + (xx + px))
        minh = np.full((hc, wc), 99, dtype=np.int8)
        for hidx in range(len(use) - 1, -1, -1):
            minh[use[hidx]] = hidx
        yy, xx = np.nonzero(minh < 99)
        cells = (yy + py) * W + (xx + px)
        mh = minh[yy, xx].astype(np.int64)
        return e, e + proc, cph, cells, mh

    by_block = defaultdict(list)
    for pid in range(P):
        by_block[plc[pid][0]].append(pid)

    def attempt(order):
        occ = np.zeros((Tmax, nH, ncell), dtype=bool)
        committed, sel = [], {}
        for i in order:
            cands = sorted(by_block[i], key=lambda p: (plc_cost[p], plc[p][4],
                                                       plc[p][3], plc[p][2]))
            done = False
            for pid in cands:
                e, x, cph, cells, mh = _geom(pid)
                if x > Tmax:
                    continue
                bad = any(occ[e:x, h, c].any() for h, c in enumerate(cph) if len(c))
                for t in (e, x):
                    if bad or t >= Tmax:
                        break
                    for h in range(nH):
                        c = cells[mh <= h]
                        if len(c) and occ[t, h, c].any():
                            bad = True
                            break
                if not bad:
                    for (_q, eq, xq, cphq, cq, mhq) in committed:
                        for t in (eq, xq):
                            if not (e <= t < x):
                                continue
                            for h in range(nH):
                                cc = cq[mhq <= h]
                                if len(cc) and h < len(cph) and len(cph[h]):
                                    if np.isin(cph[h], cc).any():
                                        bad = True
                                        break
                            if bad:
                                break
                        if bad:
                            break
                if bad:
                    continue
                for h, c in enumerate(cph):
                    if len(c):
                        occ[e:x, h, c] = True
                committed.append((pid, e, x, cph, cells, mh))
                sel[i] = pid
                done = True
                break
            if not done:
                return None
        return sel

    import random
    areas = {i: sum(m_.sum() for m_ in (rasters[i][ORIENTS[0]] or ([], 0))[0])
             for i in range(n) if rasters[i][ORIENTS[0]]}
    orders = [
        sorted(range(n), key=lambda i: (blocks[i]["release_time"], -areas.get(i, 0))),
        sorted(range(n), key=lambda i: -areas.get(i, 0)),
        sorted(range(n), key=lambda i: blocks[i]["release_time"]),
    ]
    rng = random.Random(1)
    for _ in range(5):
        o_ = list(range(n))
        rng.shuffle(o_)
        orders.append(o_)
    for order in orders:
        sel = attempt(order)
        if sel:
            return [plc[pid] for pid in sel.values()]
    return None


def gurobi_2L_feasible(d, tl, logpath):
    """Fallback start source: short 2L feasibility search (MIPFocus=1)."""
    ctx = build(d, "2L")
    m = ctx["m"]
    m.Params.OutputFlag = 1
    m.Params.LogToConsole = 0
    tmp = os.path.join(GRB_TMP, os.path.basename(logpath))
    m.Params.LogFile = tmp
    m.Params.TimeLimit = tl
    m.Params.Threads = THREADS
    m.Params.Seed = SEED
    m.Params.MIPFocus = 1
    m.Params.NoRelHeurTime = min(120.0, tl / 3)
    m.optimize()
    m.Params.LogFile = ""
    try:
        shutil.copyfile(tmp, logpath)
    except OSError:
        pass
    status = STATUS.get(m.Status, str(m.Status))
    if m.SolCount == 0:
        return None, status
    sel = np.nonzero(ctx["Z"].X > 0.5)[0]
    return [ctx["plc"][int(k)] for k in sel], status


def ensure_start(d, name, ref, start_dir, log_dir):
    """Return (placements, meta) - cached in starts/<name>.json.
    placements is None when no 2L-feasible solution exists on the candidate
    grid (search_status INFEASIBLE) or none was found (TIME_LIMIT)."""
    path = os.path.join(start_dir, f"{name}.json")
    if os.path.exists(path):
        blob = json.load(open(path, encoding="utf-8"))
        if blob.get("placements") is None:
            return None, blob
        return [tuple(p) for p in blob["placements"]], blob
    ctx = build(d, "2L")
    t0 = time.time()
    pl = greedy_2L(ctx)
    source = "greedy_2L (milp_rq4 rule semantics, 2L model)"
    search_status = "greedy"
    if pl is None:
        pl, search_status = gurobi_2L_feasible(
            d, 600, os.path.join(log_dir, f"{name}_start_search.log"))
        source = "gurobi_2L_feasibility_search (MIPFocus=1, 600 s, Threads=12, Seed=1)"
    if pl is None:
        blob = dict(instance=name, placements=None, source=source,
                    search_status=search_status,
                    error=("2L model INFEASIBLE on candidate grid - no 2L-feasible start exists"
                           if search_status == "INFEASIBLE" else
                           f"no 2L-feasible start found ({search_status})"))
        json.dump(blob, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        return None, blob
    cost = {p: c for p, c in zip(ctx["plc"], ctx["plc_cost"])}
    obj = float(sum(cost[tuple(p)] for p in pl))
    sol = to_solution(d, pl, "2L")
    chk = ref.check_feasibility(d, sol)
    blob = dict(instance=name, placements=[list(p) for p in pl], objective=obj,
                source=source, gen_s=round(time.time() - t0, 1),
                checker_feasible=bool(chk.get("feasible")),
                checker_objective=chk.get("objective"),
                checker_stage=chk.get("stage"),
                grid=dict(POS_STRIDE=POS_STRIDE, ORIENTS=list(ORIENTS),
                          E_WINDOW=E_WINDOW, E_STRIDE=E_STRIDE))
    raw = json.dumps(blob, ensure_ascii=False, sort_keys=True).encode("utf-8")
    blob["sha256"] = sha256_bytes(raw)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(blob, f, ensure_ascii=False, indent=1)
    return [tuple(p) for p in pl], blob


# --------------------------------------------------------------------------
# log parsing
# --------------------------------------------------------------------------
def nodefile_used(text):
    """True only if Gurobi reports actually writing nodes to disk; the
    parameter echo lines (Set parameter ... / NodefileStart 32) are excluded."""
    for l in text.splitlines():
        s = l.strip()
        if s.startswith(("Set parameter", "NodefileStart", "NodefileDir")):
            continue
        if "nodes to disk" in s or "odefile" in s or "node file" in s:
            return True
    return False


def parse_log(text):
    g = {}
    pres = re.findall(r"Presolve removed (\d+) rows and (\d+) columns", text)
    if pres:   # progress lines repeat every 5 s; the last one is the final count
        g["presolve_removed_rows"], g["presolve_removed_cols"] = int(pres[-1][0]), int(pres[-1][1])
    mm = re.search(r"Presolve time: ([\d.]+)s", text)
    if mm:
        g["presolve_s"] = float(mm[1])
    mm = re.search(r"Presolved: (\d+) rows, (\d+) columns, (\d+) nonzeros", text)
    if mm:
        g["presolved_rows"], g["presolved_cols"], g["presolved_nnz"] = int(mm[1]), int(mm[2]), int(mm[3])
    mm = re.search(r"Root relaxation: objective ([-+\d.eE]+), (\d+) iterations, ([\d.]+) seconds", text)
    if mm:
        g["root_lp_objective"], g["root_lp_iters"], g["root_lp_s"] = float(mm[1]), int(mm[2]), float(mm[3])
    elif re.search(r"Root relaxation: cutoff", text):
        g["root_lp_objective"] = "cutoff"
    mm = re.search(r"User MIP start produced solution with objective ([-+\d.eE]+)", text)
    if mm:
        g["warm_start_accepted"] = True
        g["warm_start_log_objective"] = float(mm[1])
    elif re.search(r"User MIP start did not produce a new incumbent", text):
        g["warm_start_accepted"] = False
        g["warm_start_log_objective"] = None
    if re.search(r"User MIP start violates", text):
        g["warm_start_accepted"] = False
        g["warm_start_violates"] = True
    mm = re.search(r"Processed MIP start in ([\d.]+) seconds", text)
    if mm:
        g["warm_start_processed_s"] = float(mm[1])
    g["warnings"] = [l.strip() for l in text.splitlines() if "Warning" in l][:8]
    g["n_warnings"] = sum(1 for l in text.splitlines() if "Warning" in l)
    g["symmetry_lines"] = [l.strip() for l in text.splitlines() if "ymmetr" in l][:4]
    g["nodefile_used"] = nodefile_used(text)
    mm = re.search(r"Explored (\d+) nodes \((\d+) simplex iterations\) in ([\d.]+) seconds \(([\d.]+) work units\)", text)
    if mm:
        g["log_nodes"], g["log_simplex_iters"], g["log_time_s"], g["log_work"] = int(mm[1]), int(mm[2]), float(mm[3]), float(mm[4])
    return g


# --------------------------------------------------------------------------
# one solve
# --------------------------------------------------------------------------
def solve(d, name, model, start, start_meta, timelimit, suite, ref, paths,
          checkpoints=CHECKPOINTS):
    t_build = time.time()
    ctx = build(d, model)
    build_s = time.time() - t_build
    m, Z, plc, plc_cost = ctx["m"], ctx["Z"], ctx["plc"], ctx["plc_cost"]
    # Gurobi's C I/O cannot open non-ASCII (Korean) paths on Windows -> write
    # log / prm / node files to an ASCII temp dir, then copy into the results
    # folder after the run (Python handles the Unicode destination).
    stem = f"{name}_{model}_tl{int(timelimit)}"
    logpath = os.path.join(paths["logs"], stem + ".log")
    prmpath = os.path.join(paths["params"], stem + ".prm")
    tmp_log = os.path.join(GRB_TMP, stem + ".log")
    tmp_prm = os.path.join(GRB_TMP, stem + ".prm")
    for p in (logpath, tmp_log):
        if os.path.exists(p):
            os.unlink(p)
    integral = all(float(c).is_integer() for c in plc_cost)
    m.Params.OutputFlag = 1
    m.Params.LogToConsole = 0
    m.Params.LogFile = tmp_log
    m.Params.TimeLimit = timelimit
    m.Params.Threads = THREADS
    m.Params.Seed = SEED
    m.Params.MIPGap = MIPGAP
    if integral:
        m.Params.MIPGapAbs = 0.5
    m.Params.NodefileStart = NODEFILE_START_GB
    m.Params.NodefileDir = os.path.join(GRB_TMP, "nodefiles")
    m.write(tmp_prm)
    shutil.copyfile(tmp_prm, prmpath)

    row = dict(
        suite=suite, experiment_version=EXPERIMENT_VERSION,
        instance=name, instance_sha256=paths["inst_sha"][name],
        arm=ARM_NAME[model], model=model, **parse_name(name),
        gurobi_version=".".join(map(str, gp.gurobi.version())),
        threads=THREADS, seed=SEED, timelimit=timelimit, mipgap=MIPGAP,
        mipgapabs=(0.5 if integral else None), objective_integral=integral,
        builder_sha256=paths["builder_sha"], formulation_base_sha256=paths["rq4_sha"],
        formulation_sha256=FORMULATION_SHA,   # sha256 of build() source only
        checker_sha256=paths["checker_sha"], checker_dir=REF_DIR,
        grid=dict(POS_STRIDE=POS_STRIDE, ORIENTS=list(ORIENTS),
                  E_WINDOW=E_WINDOW, E_STRIDE=E_STRIDE),
        warm_start_source=start_meta.get("source"),
        warm_start_sha256=start_meta.get("sha256"),
        warm_start_objective=start_meta.get("objective"),
        warm_start_checker_objective=start_meta.get("checker_objective"),
        model_vars=m.NumVars, model_binvars=m.NumBinVars,
        model_constrs=m.NumConstrs, model_nnz=m.NumNZs, placements=ctx["P"],
        build_s=round(build_s, 1), log_file=os.path.relpath(logpath, RESULTS),
        prm_file=os.path.relpath(prmpath, RESULTS),
        host=platform.node(), ts=time.strftime("%Y-%m-%d %H:%M:%S"),
    )
    # ---- common MIP start (identical placement decisions for both arms) ----
    if start is None:
        # no 2L-feasible start exists/was found: both arms run symmetrically
        # WITHOUT a start (never a different start for one arm only)
        row.update(warm_start_mapped=None, common_start_available=False,
                   warm_start_source="none: " + str(start_meta.get("error")),
                   start_search_status=start_meta.get("search_status"))
    else:
        row["common_start_available"] = True
        pid_of = {p: k for k, p in enumerate(plc)}
        try:
            sv = np.zeros(ctx["P"])
            for p in start:
                sv[pid_of[tuple(p)]] = 1.0
            Z.Start = sv
            row["warm_start_mapped"] = True
        except KeyError as e:
            row.update(warm_start_mapped=False, status="START_NOT_MAPPABLE",
                       error=f"start placement not in candidate grid: {e}",
                       termination_reason="technical failure (start mapping)")
            return row

    # ---- callback: checkpoints / incumbent trace / root bound after cuts ----
    cps = sorted(set(c for c in checkpoints if c < timelimit))
    rec = dict(cp={}, inc=[], root_bound=None, root_bound_t=None)

    def cb(mdl, where):
        if where == GRB.Callback.MIPSOL:
            rec["inc"].append((round(mdl.cbGet(GRB.Callback.RUNTIME), 2),
                               mdl.cbGet(GRB.Callback.MIPSOL_OBJ)))
        elif where == GRB.Callback.MIP:
            rt = mdl.cbGet(GRB.Callback.RUNTIME)
            for c in cps:
                if c not in rec["cp"] and rt >= c:
                    ob = mdl.cbGet(GRB.Callback.MIP_OBJBST)
                    bd = mdl.cbGet(GRB.Callback.MIP_OBJBND)
                    rec["cp"][c] = dict(
                        t=round(rt, 1),
                        obj=(None if ob >= 1e99 else ob),
                        bound=(None if abs(bd) >= 1e99 else bd),
                        nodes=mdl.cbGet(GRB.Callback.MIP_NODCNT),
                        work=mdl.cbGet(GRB.Callback.WORK),
                        solcnt=mdl.cbGet(GRB.Callback.MIP_SOLCNT))
        elif where == GRB.Callback.MIPNODE:
            if mdl.cbGet(GRB.Callback.MIPNODE_NODCNT) == 0:
                bd = mdl.cbGet(GRB.Callback.MIPNODE_OBJBND)
                if abs(bd) < 1e99:
                    rec["root_bound"] = bd
                    rec["root_bound_t"] = round(mdl.cbGet(GRB.Callback.RUNTIME), 2)

    t0 = time.time()
    try:
        m.optimize(cb)
    except Exception as e:  # noqa: BLE001
        row.update(status="ERROR", error=repr(e)[:300],
                   termination_reason="exception during optimize")
        return row
    rt = time.time() - t0
    m.Params.LogFile = ""          # close the log so it can be copied
    try:
        shutil.copyfile(tmp_log, logpath)
    except OSError:
        logpath = tmp_log
    st = m.Status
    row.update(status=STATUS.get(st, str(st)), status_code=st,
               solve_time=round(m.Runtime, 2), wall_s=round(rt, 2),
               nodes=m.NodeCount, simplex_iters=m.IterCount,
               barrier_iters=m.BarIterCount, work=m.Work,
               sol_count=m.SolCount, open_nodes=m.OpenNodeCount)
    try:
        row["max_mem_gb"] = round(m.MaxMemUsed, 3)
    except Exception:  # noqa: BLE001
        row["max_mem_gb"] = None
    bound = m.ObjBound
    row["best_bound"] = None if abs(bound) >= 1e99 else bound
    row["root_cut_bound"] = rec["root_bound"]
    row["root_cut_bound_t"] = rec["root_bound_t"]
    row["incumbent_trace"] = rec["inc"]
    if m.SolCount > 0:
        row["objective"] = m.ObjVal
        row["rel_gap"] = m.MIPGap
        row["abs_gap"] = (m.ObjVal - bound) if abs(bound) < 1e99 else None
        best = m.ObjVal
        hits = [t for t, v in rec["inc"] if v <= best + 1e-6]
        row["time_to_first_incumbent"] = rec["inc"][0][0] if rec["inc"] else 0.0
        row["time_to_best_incumbent"] = (hits[0] if hits else
                                         (0.0 if abs(best - (start_meta.get("objective") or -1)) < 1e-6 else None))
        sel = np.nonzero(Z.X > 0.5)[0]
        pl = [plc[int(k)] for k in sel]
        row["final_placements"] = [list(p) for p in pl]
        sol = to_solution(d, pl, model)
        chk = ref.check_feasibility(d, sol)
        row["checker_feasible"] = bool(chk.get("feasible"))
        row["checker_objective"] = chk.get("objective")
        row["checker_obj1"] = chk.get("obj1")
        row["checker_stage"] = chk.get("stage")
        row["checker_matches_gurobi"] = (chk.get("objective") is not None and
                                         abs(float(chk["objective"]) - m.ObjVal) < 1e-6)
    else:
        row.update(objective=None, rel_gap=None, abs_gap=None,
                   time_to_first_incumbent=None, time_to_best_incumbent=None,
                   checker_feasible=None, checker_objective=None)
    # final checkpoint = end of run (recorded even if the run ended early)
    cp = {str(k): v for k, v in sorted(rec["cp"].items())}
    cp[str(int(timelimit))] = dict(t=round(m.Runtime, 1), obj=row["objective"],
                                   bound=row["best_bound"], nodes=m.NodeCount,
                                   work=m.Work, solcnt=m.SolCount, final=True)
    row["checkpoints"] = cp
    # log-derived fields
    try:
        g = parse_log(open(logpath, encoding="utf-8", errors="replace").read())
    except Exception:  # noqa: BLE001
        g = {}
    row.update(g)
    if "warm_start_accepted" not in row:
        row["warm_start_accepted"] = None
    rlp = g.get("root_lp_objective")
    ws = start_meta.get("objective")
    if isinstance(rlp, float) and ws:
        row["root_gap"] = (ws - rlp) / abs(ws) if ws else None
    else:
        row["root_gap"] = None
    row["termination_reason"] = row["status"]
    return row


def parse_name(name):
    mm = re.match(r"M_n(\d+)_d(\d+)_s(\d+)", name)
    return dict(n=int(mm[1]), rho=int(mm[2]) / 100.0, rep=int(mm[3]))


# --------------------------------------------------------------------------
def load_done(path):
    done = {}
    if os.path.exists(path):
        for l in open(path, encoding="utf-8"):
            l = l.strip()
            if l:
                r = json.loads(l)
                if r.get("status") == "NO_COMMON_START":
                    continue      # legacy event row (v1 of this runner) - not a solve
                done[(r["suite"], r["instance"], r["model"], float(r["timelimit"]))] = r
    return done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", required=True, choices=sorted(STAGES))
    ap.add_argument("--phase", default="baseline", choices=["baseline", "long"])
    ap.add_argument("--tl", type=float, default=7200)
    ap.add_argument("--baseline-tl", type=float, default=300)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--smoke", action="store_true",
                    help="first instance only, short limit, dense checkpoints, separate suite")
    a = ap.parse_args()

    paths = dict(logs=os.path.join(RESULTS, "logs"),
                 starts=os.path.join(RESULTS, "starts"),
                 params=os.path.join(RESULTS, "params"),
                 nodefiles=os.path.join(RESULTS, "nodefiles"))
    for p in paths.values():
        os.makedirs(p, exist_ok=True)
    out = os.path.join(RESULTS, "runs_smoke.jsonl" if a.smoke else "runs.jsonl")
    paths["builder_sha"] = sha256_file(os.path.abspath(__file__))
    paths["rq4_sha"] = sha256_file(os.path.join(HERE, "milp_rq4.py"))
    paths["checker_sha"] = sha256_file(os.path.join(REF_DIR, "utils.py"))

    sub, pat = STAGES[a.stage]
    files = sorted(glob.glob(os.path.join(ROOT, "benchmark", sub, pat)),
                   key=lambda f: (parse_name(os.path.basename(f))["n"],
                                  parse_name(os.path.basename(f))["rho"],
                                  parse_name(os.path.basename(f))["rep"]))
    if not files:
        raise SystemExit(f"no instances for stage {a.stage}: {sub}/{pat}")
    paths["inst_sha"] = {os.path.basename(f)[:-5]: sha256_file(f) for f in files}
    if a.smoke:
        files = files[:1]
        tl = a.tl if a.tl < 7200 else 60
        checkpoints = (10, 20, 40)
        suite = "exact_smoke"
    else:
        tl = a.baseline_tl if a.phase == "baseline" else a.tl
        checkpoints = CHECKPOINTS
        suite = "exact_baseline300" if a.phase == "baseline" else f"exact_{int(a.tl)}"
    done = load_done(out)
    ref = load_checker()

    plan = []
    for f in files:
        name = os.path.basename(f)[:-5]
        rep = parse_name(name)["rep"]
        order = ["2L", "KL"] if rep % 2 == 1 else ["KL", "2L"]   # alternate by replicate
        for model in order:
            if (suite, name, model, float(tl)) not in done:
                plan.append((f, name, model))
    print(f"stage {a.stage} / {suite}: {len(plan)} runs pending "
          f"(tl={tl}s, {len(done)} rows already in {os.path.basename(out)}); "
          f"worst case {len(plan)*tl/3600:.1f} h serial", flush=True)
    print(f"builder sha {paths['builder_sha'][:12]}  rq4 sha {paths['rq4_sha'][:12]}  "
          f"checker sha {paths['checker_sha'][:12]}  gurobi {gp.gurobi.version()}", flush=True)
    if a.dry:
        for f, name, model in plan:
            print("  ", name, model)
        return
    for k, (f, name, model) in enumerate(plan, 1):
        d = json.load(open(f, encoding="utf-8"))
        start, meta = ensure_start(d, name, ref, paths["starts"], paths["logs"])
        if start is not None and not meta.get("checker_feasible"):
            # a start that fails the official checker must never be used
            meta = dict(meta, error="common start failed checker", search_status="CHECKER_FAIL")
            start = None
        if start is None:
            print(f"[{k}/{len(plan)}] {name} {model} tl={tl}s  NO common start "
                  f"({meta.get('error')}) -> symmetric run without start", flush=True)
        else:
            print(f"[{k}/{len(plan)}] {name} {model} tl={tl}s  start obj={meta['objective']} "
                  f"({meta['source'][:20]}) ...", flush=True)
        row = solve(d, name, model, start, meta, tl, suite, ref, paths, checkpoints)
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"      -> {row.get('status')} obj={row.get('objective')} bound={row.get('best_bound')} "
              f"gap={row.get('rel_gap')} t={row.get('solve_time')}s nodes={row.get('nodes')} "
              f"chk={row.get('checker_feasible')} start_acc={row.get('warm_start_accepted')}", flush=True)
    print("ALL DONE ->", out)


if __name__ == "__main__":
    main()
