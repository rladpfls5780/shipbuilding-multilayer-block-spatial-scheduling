#!/usr/bin/env python3
"""E4 post hoc diagnostic for v31 (2026-10-11): how often do the crane entry/exit tests exclude
positions that pass the same-band overlap test in the final schedules of the post hoc rerun?

Read-only inputs: the frozen engine (YR_16/solver.py, md5 f1f9ff79...), the E9 instances and
settings, and the final K2/Full schedules saved by the post hoc placement-count rerun
(STORM_EA_full_only_mechanism_20261007/results/ea_main_k2_full_strict180_blocks).
Nothing in those folders is modified (run with PYTHONDONTWRITEBYTECODE=1).

For every placed block of a final schedule, the block is removed from the reconstructed
occupancy field and all positions of its scheduled orientation in its bay are scanned at its
scheduled entry and exit days.  The K-level occupancy window of the engine
(State.occ_window_k) is the cellwise OR of three terms per retained level h:
  S_h: residence occupancy at level h on the days of the window       (same-band overlap)
  U_h: occupancy of levels above h on the entry day and the last day  (the block's own path)
  M_h: entry/exit marks of levels below h on the days of the window   (other blocks' paths)
A position is overlap-free if it meets no S term, and accepted if it meets no term.  The
diagnostic counts overlap-free positions rejected by U or M, checks that the accepted set equals
State.feasible_positions (Boolean-array path), and checks that the scheduled position is accepted.
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
PAPER = HERE.parents[2]
EA_DIR = PAPER / "STORM_EA_full_only_mechanism_20261007"
sys.path.insert(0, str(EA_DIR))
import ea_common as C          # noqa: E402
import analyze_ea as A         # noqa: E402

RUNTIME = (PAPER.parent / "scratch" / "fairness_D_v43_smoke_runtime" / "instance_generator" /
           "bitpack_ablation_20260904")
BLOCKS = EA_DIR / "results" / "ea_main_k2_full_strict180_blocks"


def components(st, bay, entry, ex):
    K, gl, gb = st.K, st.gL[bay], st.gbL[bay]
    S = [np.bitwise_or.reduce(gl[h][entry:ex], axis=0) for h in range(K)]
    Bm = [np.bitwise_or.reduce(gb[h][entry:ex], axis=0) for h in range(K)]
    U, M = [None] * K, [None] * K
    hi = np.zeros_like(S[0])
    for h in range(K - 1, -1, -1):
        U[h] = hi.copy()
        hi = hi | gl[h][entry] | gl[h][ex - 1]
    lo = np.zeros_like(S[0])
    for h in range(K):
        M[h] = lo.copy()
        lo = lo | Bm[h]
    return S, U, M


def scan_geometry(st, bay, o):
    import math
    W, H = st.bays[bay]
    lx0, ly0, lx1, ly1 = o.bbox
    x_lo = max(0, math.ceil(-lx0 - 1e-9))
    x_hi = math.floor(W - lx1 + 1e-9)
    y_lo = max(0, math.ceil(-ly0 - 1e-9))
    y_hi = math.floor(H - ly1 + 1e-9)
    if x_lo > x_hi or y_lo > y_hi:
        return None
    mh, mw = o.mask.shape
    R = st.R
    Hc, Wc = R * H, R * W
    r_base = R * y_lo + o.oy
    c_base = R * x_lo + o.ox
    if r_base < 0 or c_base < 0:
        return None
    nrow = min(y_hi - y_lo, (Hc - mh - r_base) // R) + 1
    ncol = min(x_hi - x_lo, (Wc - mw - c_base) // R) + 1
    if nrow <= 0 or ncol <= 0:
        return None
    return dict(x_lo=x_lo, y_lo=y_lo, nrow=nrow, ncol=ncol, r_base=r_base, c_base=c_base,
                mh=mh, mw=mw, R=R, Wc=Wc)


def conflicts(solver, comp, o, g):
    conf = np.zeros((g["nrow"], g["ncol"]), dtype=bool)
    nlv = int(o.mshL.shape[0])
    R, mh, mw = g["R"], g["mh"], g["mw"]
    for hh in range(nlv):
        if int(o.lvc[hh]) == 0:
            continue
        full = solver._unpack_rows(comp[hh], g["Wc"])
        sub = full[g["r_base"]:g["r_base"] + (g["nrow"] - 1) * R + mh,
                   g["c_base"]:g["c_base"] + (g["ncol"] - 1) * R + mw]
        win = np.lib.stride_tricks.sliding_window_view(sub, (mh, mw))[::R, ::R]
        conf |= (win & o.mlv[hh]).any(axis=(2, 3))
    return conf


def analyse_schedule(tools, geom_cache, label, seed, arm, entry_obj):
    solver, transforms, paths = tools["solver"], tools["transforms"], tools["paths"]
    rep = "K2" if arm.startswith("K2") else "Full"
    key = (label, rep)
    if key not in geom_cache:
        prob = json.loads((paths["benchmark"] / (label + ".json")).read_text(encoding="utf-8"))
        tprob = transforms.apply_transform(prob, "k2" if rep == "K2" else "none")
        geom_cache[key] = A.Geometry(solver, tprob)
    geom = geom_cache[key]
    sched = A.parse_solution(entry_obj["sidecar"]["solution"])
    blocks = list(geom.multi)
    st = solver.State(geom.prob, blocks)
    if not st.usek:
        raise SystemExit("K-level mode inactive: %s %s" % (label, rep))
    opos_of = {}
    for bid in sorted(sched, key=lambda b: (sched[b][4], b)):
        bay, x, y, oi, entry, ex = sched[bid]
        info, opos, single = geom.record(bid, oi)
        if single:
            blocks[bid] = info
        opos_of[bid] = opos
        st.add(bid, bay, x, y, opos, entry, ex)
    rows = []
    for bid in sorted(sched):
        bay, x, y, oi, entry, ex = sched[bid]
        opos = opos_of[bid]
        st.remove(bid)
        st.ensure_T(ex)
        o = blocks[bid].orients[opos]
        solver._ensure_packed(o)
        g = scan_geometry(st, bay, o)
        S, U, M = components(st, bay, entry, ex)
        cS, cU, cM = conflicts(solver, S, o, g), conflicts(solver, U, o, g), conflicts(solver, M, o, g)
        free_s = ~cS
        free_all = ~(cS | cU | cM)
        solver._USE_NUMBA = False
        eng = st.feasible_positions(bay, o, entry, ex, limit=0)
        solver._USE_NUMBA = True
        eng_set = set() if eng is None else set(zip((int(v) for v in eng[0]), (int(v) for v in eng[1])))
        rr, cc = np.nonzero(free_all)
        mine = set(zip((int(g["x_lo"] + c) for c in cc), (int(g["y_lo"] + r) for r in rr)))
        st.add(bid, bay, x, y, opos, entry, ex)
        n_layers = len(o.mlv) if o.mlv is not None else 1
        rows.append({
            "instance": label, "seed": seed, "arm": arm, "rep": rep, "block": bid,
            "layers": n_layers, "bay": bay, "entry": entry, "exit": ex,
            "n_positions": int(g["nrow"] * g["ncol"]),
            "n_overlap_free": int(free_s.sum()),
            "n_accepted": int(free_all.sum()),
            "n_rej_U_only": int((free_s & cU & ~cM).sum()),
            "n_rej_M_only": int((free_s & cM & ~cU).sum()),
            "n_rej_U_and_M": int((free_s & cU & cM).sum()),
            "engine_match": mine == eng_set,
            "scheduled_accepted": (int(x), int(y)) in mine,
        })
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--stop", type=int, default=40)
    ap.add_argument("--out", default=str(HERE / "rows"))
    args = ap.parse_args()
    tools = A.load_tools(RUNTIME)
    entries = C.load_block_entries(BLOCKS)
    labels = list(C.LABELS)[args.start:args.stop]
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    geom_cache = {}
    for label in labels:
        target = out_dir / ("%s.csv" % label)
        if target.exists():
            print("skip", label, flush=True)
            continue
        rows = []
        for (lab, seed), pair in sorted(entries.items()):
            if lab != label:
                continue
            for entry_obj in pair:
                arm = entry_obj["row"]["arm"]
                rows += analyse_schedule(tools, geom_cache, lab, seed, arm, entry_obj)
        tmp = target.with_suffix(".tmp")
        with open(tmp, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        tmp.replace(target)
        bad = sum(1 for r in rows if not (r["engine_match"] and r["scheduled_accepted"]))
        print("done", label, len(rows), "rows; checks failed:", bad, flush=True)
        geom_cache.clear()


if __name__ == "__main__":
    main()
