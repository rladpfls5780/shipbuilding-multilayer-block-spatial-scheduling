#!/usr/bin/env python3
"""RA4 (protocol_RA.md, RA-1.0): placement opportunity independent of search.

For each K2 final schedule of the post hoc placement-count rerun (EA; 40 extension instances x seeds 1-5), the
occupancy field is rebuilt twice with every block placed as scheduled: once with the K2 geometry and once with the
Full geometry. Each placed block is then removed in turn and the positions of its scheduled orientation in its bay
that the engine accepts at its scheduled entry and exit days are listed under each geometry (State.feasible_positions,
Boolean-array path, limit 0, as in the E4 diagnostic). Read-only inputs; rows go to ra4_rows/, the summary to
ra4_summary.json and ra4_summary.md.

Run:  PYTHONDONTWRITEBYTECODE=1 python3 ra4_opportunity.py --start 0 --stop 20
      PYTHONDONTWRITEBYTECODE=1 python3 ra4_opportunity.py --summarize
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PAPER = HERE.parent
EA_DIR = PAPER / "STORM_EA_full_only_mechanism_20261007"
sys.path.insert(0, str(EA_DIR))
import ea_common as C          # noqa: E402
import analyze_ea as A         # noqa: E402

RUNTIME = (PAPER.parent / "scratch" / "fairness_D_v43_smoke_runtime" / "instance_generator" /
           "bitpack_ablation_20260904")
BLOCKS = EA_DIR / "results" / "ea_main_k2_full_strict180_blocks"
ROWS = HERE / "ra4_rows"


def build_state(solver, geom, sched):
    blocks = list(geom.multi)
    st = solver.State(geom.prob, blocks)
    if not st.usek:
        raise SystemExit("K-level mode inactive")
    opos_of = {}
    for bid in sorted(sched, key=lambda b: (sched[b][4], b)):
        bay, x, y, oi, entry, ex = sched[bid]
        info, opos, single = geom.record(bid, oi)
        if single:
            blocks[bid] = info
        opos_of[bid] = opos
        st.add(bid, bay, x, y, opos, entry, ex)
    return st, blocks, opos_of


def accepted(solver, st, blocks, opos_of, bid, sched):
    bay, x, y, oi, entry, ex = sched[bid]
    opos = opos_of[bid]
    st.remove(bid)
    st.ensure_T(ex)
    o = blocks[bid].orients[opos]
    solver._ensure_packed(o)
    solver._USE_NUMBA = False
    eng = st.feasible_positions(bay, o, entry, ex, limit=0)
    solver._USE_NUMBA = True
    acc = set() if eng is None else set(zip((int(v) for v in eng[0]), (int(v) for v in eng[1])))
    st.add(bid, bay, x, y, opos, entry, ex)
    n_layers = len(o.mlv) if o.mlv is not None else 1
    return acc, n_layers


def analyse(tools, label, seed, entry_obj, cache):
    solver, transforms, paths = tools["solver"], tools["transforms"], tools["paths"]
    if label not in cache:
        prob = json.loads((paths["benchmark"] / (label + ".json")).read_text(encoding="utf-8"))
        cache[label] = (A.Geometry(solver, transforms.apply_transform(prob, "k2")),
                        A.Geometry(solver, transforms.apply_transform(prob, "none")))
    g_k2, g_full = cache[label]
    sched = A.parse_solution(entry_obj["sidecar"]["solution"])
    st_k, bl_k, op_k = build_state(solver, g_k2, sched)
    st_f, bl_f, op_f = build_state(solver, g_full, sched)
    rows = []
    for bid in sorted(sched):
        x, y = int(sched[bid][1]), int(sched[bid][2])
        a_k, _ = accepted(solver, st_k, bl_k, op_k, bid, sched)
        a_f, nl = accepted(solver, st_f, bl_f, op_f, bid, sched)
        rows.append({"instance": label, "seed": seed, "block": bid, "layers_full": nl,
                     "n_acc_k2": len(a_k), "n_acc_full": len(a_f), "n_full_only": len(a_f - a_k),
                     "subset_ok": a_k <= a_f, "sched_in_k2": (x, y) in a_k, "sched_in_full": (x, y) in a_f})
    return rows


def run(start, stop):
    tools = A.load_tools(RUNTIME)
    entries = C.load_block_entries(BLOCKS)
    ROWS.mkdir(parents=True, exist_ok=True)
    for label in list(C.LABELS)[start:stop]:
        target = ROWS / ("%s.csv" % label)
        if target.exists():
            print("skip", label, flush=True)
            continue
        cache, rows = {}, []
        for (lab, seed), pair in sorted(entries.items()):
            if lab != label:
                continue
            k2 = [e for e in pair if e["row"]["arm"].startswith("K2")]
            assert len(k2) == 1, (lab, seed)
            rows += analyse(tools, lab, seed, k2[0], cache)
        tmp = target.with_suffix(".tmp")
        with open(tmp, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        tmp.replace(target)
        bad = sum(1 for r in rows if not (r["subset_ok"] and r["sched_in_k2"] and r["sched_in_full"]))
        print("done", label, len(rows), "rows; checks failed:", bad, flush=True)


def summarize():
    files = sorted(ROWS.glob("X_*.csv"))
    per_sched = {}
    fails = 0
    nrows = 0
    for p in files:
        for r in csv.DictReader(open(p, encoding="utf-8")):
            nrows += 1
            ok = r["subset_ok"] == "True" and r["sched_in_k2"] == "True" and r["sched_in_full"] == "True"
            if not ok:
                fails += 1
                continue
            per_sched.setdefault((r["instance"], int(r["seed"])), []).append((int(r["n_acc_k2"]), int(r["n_acc_full"])))
    sched_stats = {}
    for key, bl in per_sched.items():
        nk = sum(a for a, _ in bl)
        nf = sum(b for _, b in bl)
        ratios = [b / a for a, b in bl if a > 0]
        sched_stats[key] = {
            "share_blocks_more": sum(1 for a, b in bl if b > a) / len(bl),
            "pooled_full_only_share": (1 - nk / nf) if nf > 0 else 0.0,
            "median_ratio": statistics.median(ratios) if ratios else float("nan"),
            "share_k2_zero_full_pos": sum(1 for a, b in bl if a == 0 and b > 0) / len(bl),
        }
    metrics = ("share_blocks_more", "pooled_full_only_share", "median_ratio", "share_k2_zero_full_pos")
    inst = {}
    for (lab, seed), s in sched_stats.items():
        inst.setdefault(lab, []).append(s)
    inst_val = {lab: {m: statistics.median(s[m] for s in ss) for m in metrics} for lab, ss in inst.items()}
    out = {"protocol": "RA-1.0", "rows": nrows, "check_failures": fails, "schedules": len(sched_stats),
           "instances": len(inst_val), "summary": {}}
    lines = ["# RA4 results (ra4_opportunity.py)", "",
             "- rows %d, check failures %d, schedules %d, instances %d" % (nrows, fails, len(sched_stats), len(inst_val))]
    for stratum, sel in (("all", lambda l: True), ("four-layer", lambda l: "_d4_" in l), ("six-layer", lambda l: "_d6_" in l)):
        out["summary"][stratum] = {}
        for m in metrics:
            v = [inst_val[l][m] for l in inst_val if sel(l)]
            out["summary"][stratum][m] = {"median": statistics.median(v), "min": min(v), "max": max(v), "n": len(v)}
        s = out["summary"][stratum]
        lines.append("- %s (n=%d): blocks with added positions %.1f%% [%.1f, %.1f]; Full-accepted positions not "
                     "accepted under K2 %.1f%% [%.1f, %.1f]; median per-block ratio %.2f [%.2f, %.2f]; blocks with no "
                     "K2 position but a Full position %.1f%% [%.1f, %.1f]" % (
                         stratum, s["share_blocks_more"]["n"],
                         100 * s["share_blocks_more"]["median"], 100 * s["share_blocks_more"]["min"], 100 * s["share_blocks_more"]["max"],
                         100 * s["pooled_full_only_share"]["median"], 100 * s["pooled_full_only_share"]["min"], 100 * s["pooled_full_only_share"]["max"],
                         s["median_ratio"]["median"], s["median_ratio"]["min"], s["median_ratio"]["max"],
                         100 * s["share_k2_zero_full_pos"]["median"], 100 * s["share_k2_zero_full_pos"]["min"], 100 * s["share_k2_zero_full_pos"]["max"]))
    out["instance_values"] = inst_val
    (HERE / "ra4_summary.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    (HERE / "ra4_summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--stop", type=int, default=40)
    ap.add_argument("--summarize", action="store_true")
    a = ap.parse_args()
    if a.summarize:
        summarize()
    else:
        run(a.start, a.stop)
