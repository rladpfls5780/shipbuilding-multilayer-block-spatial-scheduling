#!/usr/bin/env python3
"""Summarize rows/*.csv of diag_e4_crane.py (E4 post hoc diagnostic, v31).

Per block: overlap-free positions N_S, accepted positions N_A, and N_C = N_S - N_A, the
overlap-free positions rejected only because of the crane entry/exit tests (U and/or M).
Aggregation follows the article: a statistic per final schedule (instance, seed, arm), its
median over the five seeds of each instance, then the median (and range) over instances.
"""
import csv
import json
import statistics as st
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
rows = []
for p in sorted((HERE / "rows").glob("*.csv")):
    with open(p, encoding="utf-8") as fh:
        rows += list(csv.DictReader(fh))
for r in rows:
    for k in ("n_positions", "n_overlap_free", "n_accepted", "n_rej_U_only", "n_rej_M_only",
              "n_rej_U_and_M", "layers", "seed", "block"):
        r[k] = int(r[k])
    r["nc"] = r["n_overlap_free"] - r["n_accepted"]
    assert r["nc"] == r["n_rej_U_only"] + r["n_rej_M_only"] + r["n_rej_U_and_M"], r
    assert r["engine_match"] == "True" and r["scheduled_accepted"] == "True", r

def med(v):
    return st.median(v) if v else float("nan")

def per_schedule(rs):
    ns = sum(r["n_overlap_free"] for r in rs)
    nc = sum(r["nc"] for r in rs)
    shares = [r["nc"] / r["n_overlap_free"] for r in rs if r["n_overlap_free"] > 0]
    return {
        "blocks": len(rs),
        "frac_blocks_with_exclusion": sum(1 for r in rs if r["nc"] > 0) / len(rs),
        "median_block_share": med(shares),
        "pooled_share": nc / ns if ns else float("nan"),
        "share_U_only": sum(r["n_rej_U_only"] for r in rs) / nc if nc else float("nan"),
        "share_M_only": sum(r["n_rej_M_only"] for r in rs) / nc if nc else float("nan"),
        "share_U_and_M": sum(r["n_rej_U_and_M"] for r in rs) / nc if nc else float("nan"),
        "frac_multilayer_blocks_with_exclusion": (
            sum(1 for r in rs if r["layers"] > 1 and r["nc"] > 0) /
            max(1, sum(1 for r in rs if r["layers"] > 1))),
    }

out = {"n_rows": len(rows), "checks": "engine_match and scheduled_accepted hold for every block",
       "arms": {}}
for rep in ("Full", "K2"):
    sched = defaultdict(list)
    for r in rows:
        if r["rep"] == rep:
            sched[(r["instance"], r["seed"])].append(r)
    stats = {k: per_schedule(v) for k, v in sched.items()}
    inst = defaultdict(lambda: defaultdict(list))
    for (lab, seed), s in stats.items():
        for k, v in s.items():
            inst[lab][k].append(v)
    inst_med = {lab: {k: med(v) for k, v in d.items()} for lab, d in inst.items()}
    summary = {}
    for k in next(iter(inst_med.values())):
        vals = [d[k] for d in inst_med.values()]
        summary[k] = {"median": med(vals), "min": min(vals), "max": max(vals)}
    strata = {}
    for tag in ("_d4_", "_d6_"):
        sub = [d for lab, d in inst_med.items() if tag in lab]
        strata[tag.strip("_")] = {k: med([d[k] for d in sub]) for k in sub[0]}
    rs = [r for r in rows if r["rep"] == rep]
    nc_u = sum(r["n_rej_U_only"] for r in rs)
    nc_m = sum(r["n_rej_M_only"] for r in rs)
    nc_b = sum(r["n_rej_U_and_M"] for r in rs)
    nc = nc_u + nc_m + nc_b
    pooled = {"share_rejected_of_overlap_free": nc / sum(r["n_overlap_free"] for r in rs),
              "blocks_with_exclusion": sum(1 for r in rs if r["nc"] > 0) / len(rs),
              "composition_U_only": nc_u / nc, "composition_M_only": nc_m / nc,
              "composition_U_and_M": nc_b / nc}
    out["arms"][rep] = {"schedules": len(stats), "instances": len(inst_med),
                        "summary_over_instances": summary, "strata_medians": strata,
                        "pooled_over_all_schedules": pooled}

(HERE / "e4_summary.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
print(json.dumps(out, indent=1))
