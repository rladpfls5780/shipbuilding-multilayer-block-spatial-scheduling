#!/usr/bin/env python3
"""RA-1.0 analyses RA1, RA2, RA3, RA5 and RA6 (protocol_RA.md). Read-only inputs; writes ra_stats.json and
ra_stats.md next to this script. Run: PYTHONDONTWRITEBYTECODE=1 python3 ra_stats.py"""
from __future__ import annotations

import collections
import json
import math
import statistics
import sys
from pathlib import Path

import numpy as np
from shapely.geometry import MultiPolygon, Polygon
from shapely.ops import unary_union

HERE = Path(__file__).resolve().parent
PAPER = HERE.parent
ROOT = PAPER.parent
EB = PAPER / "STORM_EB_broad_complete_config_20261007"
E9 = PAPER / "STORM_E9_unified_depth_checking_20261001"
EXT = ROOT / "scratch/fairness_D_v43_smoke_runtime/instance_generator/benchmark/klevel_ext"
AUX = ROOT / "결선 연습문제"
E2PKG = PAPER / "STORM_E2_E4_experiment_package_v1_20260904"
KERNEL = PAPER / "STORM_matched_cellwise_kernel_20260909/matched_kernel.jsonl"
SEED = 20261012
B = 10000

sys.path.insert(0, str(E2PKG))
import experiment_common as ec  # noqa: E402  (instance_stratum, stratified_bootstrap_median_ci)

OUT = {"protocol": "RA-1.0"}
MD = []


def md(s=""):
    MD.append(s)
    print(s, flush=True)


def load_jsonl(p):
    return [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]


def gap(z_ref, z_full):                      # analyze_eb.gap
    if z_ref > 0:
        return 100.0 * (z_ref - z_full) / z_ref
    if z_ref == 0 and z_full == 0:
        return 0.0
    return float("nan")


def rank(a):
    a = np.asarray(a, dtype=float)
    order = a.argsort(kind="mergesort")
    r = np.empty(len(a))
    r[order] = np.arange(1, len(a) + 1)
    for v in np.unique(a):
        m = a == v
        if m.sum() > 1:
            r[m] = r[m].mean()
    return r


def spearman(x, y):
    rx, ry = rank(x), rank(y)
    if rx.std() == 0 or ry.std() == 0:
        return float("nan")
    return float(np.corrcoef(rx, ry)[0, 1])


def spearman_ci(x, y, rng):
    x, y = np.asarray(x, float), np.asarray(y, float)
    n = len(x)
    vals = []
    for _ in range(B):
        i = rng.integers(0, n, n)
        v = spearman(x[i], y[i])
        if not math.isnan(v):
            vals.append(v)
    return [float(np.quantile(vals, 0.025)), float(np.quantile(vals, 0.975)), B - len(vals)]


def wtl(vals, eps=1e-12):
    return (sum(v > eps for v in vals), sum(abs(v) <= eps for v in vals), sum(v < -eps for v in vals))


# ------------------------------------------------------------------ instances and features
def load_instance(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def features(d):
    pairs = over = 0
    num = 0.0
    lay = []
    for blk in d["blocks"]:
        layers = [Polygon(p).buffer(0) for p in blk["shape"][0]["layers"]]
        lay.append(len(layers))
        for z in range(len(layers) - 1):
            pairs += 1
            over += layers[z + 1].difference(layers[z]).area > 0.01
        num += unary_union(layers).area * blk["processing_time"]
    load = num / (sum(x["width"] * x["height"] for x in d["bays"]) * max(b_["due_date"] for b_ in d["blocks"]))
    return {"plan_view_load": load, "share_3plus": sum(1 for x in lay if x >= 3) / len(lay),
            "overhang_pair_share": (over / pairs) if pairs else 0.0, "n_blocks": len(lay), "lmax": max(lay)}


eb_files = {}
for s in ("OGC", "calib", "scale", "esicup"):
    for p in sorted((EB / "instances" / s).glob("*.json")):
        eb_files[p.name] = (s, p)
FEAT = {}
for name, (s, p) in eb_files.items():
    FEAT[name] = dict(features(load_instance(p)), set=s)
ext_files = {p.name: p for p in sorted(EXT.glob("X_*.json"))}
for name, p in ext_files.items():
    FEAT[name] = dict(features(load_instance(p)), set="extension")
aux_files = {p.name: p for p in sorted(AUX.glob("prob_*.json"))}
AUXFEAT = {name: dict(features(load_instance(p)), set="auxiliary") for name, p in aux_files.items()}

# ------------------------------------------------------------------ runs -> instance-median gaps
eb = load_jsonl(EB / "results/eb_broad_complete_strict180.jsonl")
z = collections.defaultdict(dict)
for r in eb:
    assert r["ok"] and r["feasible"]
    z[(r["instance"], int(r["seed"]))][r["arm"]] = float(r["objective"])
EBGAP = {c: collections.defaultdict(list) for c in ("K2", "F2D", "FS")}
for (inst, seed), d in z.items():
    for c in ("K2", "F2D", "FS"):
        EBGAP[c][inst].append(gap(d[c + "_packed"], d["Full_packed"]))
EBMED = {c: {i: statistics.median(v) for i, v in g.items()} for c, g in EBGAP.items()}
changed = sorted(i for i in EBMED["K2"] if FEAT[i]["lmax"] > 2)
identical = sorted(i for i in EBMED["K2"] if FEAT[i]["lmax"] <= 2)


def e9_gaps(path, insts=None):
    zz = collections.defaultdict(dict)
    for r in load_jsonl(path):
        if r["arm"] in ("K2_packed", "Full_packed"):
            assert r["ok"] and r["feasible"]
            zz[(r["instance"], int(r["seed"]))][r["arm"]] = float(r["objective"])
    g = collections.defaultdict(list)
    for (inst, seed), d in zz.items():
        g[inst].append(gap(d["K2_packed"], d["Full_packed"]))
    return {i: statistics.median(v) for i, v in g.items()}, {i: len(v) for i, v in g.items()}


E9MED, E9N = e9_gaps(E9 / "results/e9_main_depth_x_scan_strict180.jsonl")
AUXMED, AUXN = e9_gaps(E9 / "results/e9_aux_deep9_packed_strict180.jsonl")

# ------------------------------------------------------------------ RA1
md("# RA-1.0 results (ra_stats.py)")
md()
md("## RA1. Official and committee-generated instances")
ogc = sorted(i for i in EBMED["K2"] if FEAT[i]["set"] == "OGC")
ra1 = {}
for c in ("K2", "F2D", "FS"):
    v = [EBMED[c][i] for i in ogc]
    ra1["OGC40_Full_" + c] = {"median": statistics.median(v), "W/T/L": wtl(v), "n": len(v)}
    md("- OGC 40, Full–%s: median %+.2f%%, positive/zero/negative %s" % (c, statistics.median(v), wtl(v)))
ogc_changed = [i for i in ogc if FEAT[i]["lmax"] > 2]
v7 = [EBMED["K2"][i] for i in ogc_changed]
ra1["OGC_changed7_Full_K2"] = {"median": statistics.median(v7), "W/T/L": wtl(v7), "values": dict(zip(ogc_changed, v7))}
md("- OGC changed geometry (%d): median %+.2f%%, W/T/L %s" % (len(v7), statistics.median(v7), wtl(v7)))
v9 = [AUXMED[i] for i in sorted(AUXMED)]
md("- Auxiliary deep (%d, E9 companion): median %+.2f%%, W/T/L %s" % (len(v9), statistics.median(v9), wtl(v9)))
v16 = v7 + v9
ra1["committee16"] = {"median": statistics.median(v16), "W/T/L": wtl(v16), "n": len(v16),
                      "aux_values": {i: AUXMED[i] for i in sorted(AUXMED)}}
md("- Committee-generated changed geometry, pooled (16): median %+.2f%%, W/T/L %s (descriptive; 10 or 20 seeds)"
   % (statistics.median(v16), wtl(v16)))
loads16 = [FEAT[i]["plan_view_load"] for i in ogc_changed] + [AUXFEAT[i]["plan_view_load"] for i in sorted(AUXMED)]
ra1["committee16_plan_view_load"] = {"median": statistics.median(loads16), "min": min(loads16), "max": max(loads16)}
md("- Plan-view load of these 16: median %.2f [%.2f, %.2f]" % (statistics.median(loads16), min(loads16), max(loads16)))
OUT["RA1"] = ra1

# ------------------------------------------------------------------ RA2
md()
md("## RA2. Instance features and the size of the gain (Spearman rho, bootstrap 95% interval)")
rng = np.random.default_rng(SEED)
FEATS = ("plan_view_load", "share_3plus", "overhang_pair_share", "n_blocks", "lmax")
pops = {"P1_EB_changed55_Full_K2": (changed, EBMED["K2"]),
        "P2_EB_all104_Full_F2D": (sorted(EBMED["F2D"]), EBMED["F2D"]),
        "P3_E9_extension40_Full_K2_packed": (sorted(E9MED), E9MED)}
ra2 = {}
for pname, (insts, gmap) in pops.items():
    y = [gmap[i] for i in insts]
    ra2[pname] = {"n": len(insts), "median_gap": statistics.median(y), "rho": {}}
    md("- %s (n=%d, median gap %+.2f%%):" % (pname, len(insts), statistics.median(y)))
    for f in FEATS:
        x = [FEAT[i][f] for i in insts]
        if len(set(x)) < 2:
            ra2[pname]["rho"][f] = None
            md("    %-20s constant in this population" % f)
            continue
        rho = spearman(x, y)
        lo, hi, bad = spearman_ci(x, y, rng)
        ra2[pname]["rho"][f] = {"rho": rho, "ci": [lo, hi], "undefined_resamples": bad}
        md("    %-20s rho %+.2f [%+.2f, %+.2f]" % (f, rho, lo, hi))
    if pname.startswith(("P1", "P2")):
        loads = np.array([FEAT[i]["plan_view_load"] for i in insts])
        q1, q2 = np.quantile(loads, [1 / 3, 2 / 3])
        terts = []
        for lo_, hi_, lab in ((-np.inf, q1, "low"), (q1, q2, "mid"), (q2, np.inf, "high")):
            sel = [g for g, l in zip(y, loads) if (l > lo_ and l <= hi_)]
            ls = [l for l in loads if (l > lo_ and l <= hi_)]
            terts.append({"tertile": lab, "n": len(sel), "load_range": [float(min(ls)), float(max(ls))],
                          "median_gap": statistics.median(sel), "W/T/L": wtl(sel)})
            md("    load tertile %-4s n=%2d load [%.2f, %.2f] median gap %+.2f%% W/T/L %s"
               % (lab, len(sel), min(ls), max(ls), statistics.median(sel), wtl(sel)))
        ra2[pname]["tertiles"] = terts
    sets = collections.Counter(FEAT[i]["set"] for i in insts)
    ra2[pname]["sets"] = dict(sets)
    for s in sorted(sets):
        sv = [gmap[i] for i in insts if FEAT[i]["set"] == s]
        sl = [FEAT[i]["plan_view_load"] for i in insts if FEAT[i]["set"] == s]
        md("    set %-9s n=%2d median gap %+.2f%%, plan-view load median %.2f" % (s, len(sv), statistics.median(sv), statistics.median(sl)))
OUT["RA2"] = ra2
OUT["features"] = {i: FEAT[i] for i in sorted(FEAT)}
OUT["features_auxiliary"] = AUXFEAT

# ------------------------------------------------------------------ RA3
md()
md("## RA3. Instance size and computational behavior (EB, medians of instance medians)")
per = collections.defaultdict(lambda: collections.defaultdict(list))
for r in eb:
    a = r["arm"].replace("_packed", "")
    q = r["feasibility_queries"] / r["search_wall_s"] if r["search_wall_s"] > 0 else float("nan")
    per[(r["instance"], a)]["iterations"].append(r["iterations"])
    per[(r["instance"], a)]["qps"].append(q)
    per[(r["instance"], a)]["rss"].append(r["peak_rss_mb"])
    per[(r["instance"], a)]["ttfi"].append(r["time_to_first_incumbent_s"])
itr = collections.defaultdict(list)
iters = {}
for r in eb:
    iters[(r["instance"], int(r["seed"]), r["arm"])] = r["iterations"]
for (inst, seed, arm), it in iters.items():
    if arm == "Full_packed":
        k = iters[(inst, seed, "K2_packed")]
        itr[inst].append(it / k if k > 0 else float("nan"))
groups = collections.defaultdict(list)
for i in EBMED["K2"]:
    groups[FEAT[i]["n_blocks"]].append(i)
ra3 = {}
md("| blocks | instances (changed) | iterations K2 / Full | queries/s K2 / Full | RSS MB K2 / Full | TTFI s K2 / Full | Full/K2 iteration ratio | Full–K2 gap (changed) |")
md("|---|---|---|---|---|---|---|---|")
for nb in sorted(groups):
    insts = groups[nb]
    row = {"instances": len(insts), "changed": sum(1 for i in insts if i in changed)}
    for m in ("iterations", "qps", "rss", "ttfi"):
        for a in ("K2", "Full"):
            row[m + "_" + a] = statistics.median(statistics.median(per[(i, a)][m]) for i in insts)
    row["iter_ratio"] = statistics.median(statistics.median(itr[i]) for i in insts)
    ch = [EBMED["K2"][i] for i in insts if i in changed]
    row["gap_changed"] = statistics.median(ch) if ch else None
    ra3[nb] = row
    md("| %d | %d (%d) | %.0f / %.0f | %.0f / %.0f | %.0f / %.0f | %.1f / %.1f | %.2f | %s |" % (
        nb, row["instances"], row["changed"], row["iterations_K2"], row["iterations_Full"], row["qps_K2"],
        row["qps_Full"], row["rss_K2"], row["rss_Full"], row["ttfi_K2"], row["ttfi_Full"], row["iter_ratio"],
        ("%+.2f%%" % row["gap_changed"]) if ch else "—"))
md()
md("Scale set only:")
scale = [i for i in EBMED["K2"] if FEAT[i]["set"] == "scale"]
sg = collections.defaultdict(list)
for i in scale:
    sg[FEAT[i]["n_blocks"]].append(i)
ra3_scale = {}
for nb in sorted(sg):
    insts = sg[nb]
    row = {m + "_" + a: statistics.median(statistics.median(per[(i, a)][m]) for i in insts)
           for m in ("iterations", "qps", "rss", "ttfi") for a in ("K2", "Full")}
    row["iter_ratio"] = statistics.median(statistics.median(itr[i]) for i in insts)
    ch = [EBMED["K2"][i] for i in insts if i in changed]
    row["gap_changed"] = statistics.median(ch) if ch else None
    row["n"] = len(insts)
    ra3_scale[nb] = row
    md("- %d blocks (n=%d): iterations K2 %.0f / Full %.0f; queries/s %.0f / %.0f; RSS %.0f / %.0f MB; "
       "Full/K2 iteration ratio %.2f; Full–K2 gap %s" % (nb, len(insts), row["iterations_K2"], row["iterations_Full"],
                                                         row["qps_K2"], row["qps_Full"], row["rss_K2"], row["rss_Full"],
                                                         row["iter_ratio"], ("%+.2f%%" % row["gap_changed"]) if ch else "—"))
OUT["RA3"] = {"by_blocks": ra3, "scale_set": ra3_scale}

# ------------------------------------------------------------------ RA5
md()
md("## RA5. Fixed-work subsets (instance-level medians; stratified bootstrap, 100,000 resamples)")
kern = load_jsonl(KERNEL)
timed_key = {(r["instance"], r["representation"], r["case"]): bool(r.get("timed")) for r in kern}


def inst_summary(rows, ratio_fn, keep):
    by = collections.defaultdict(list)
    for r in rows:
        if keep(r):
            by[r["instance"]].append(ratio_fn(r))
    labels = sorted(by)
    vals = [statistics.median(by[l]) for l in labels]
    if not vals:
        return None
    ci = ec.stratified_bootstrap_median_ci(vals, labels, 100000, SEED)
    return {"instances": len(labels), "states": sum(len(by[l]) for l in labels),
            "median": statistics.median(vals), "ci": ci}


ra5 = {}
kr = lambda r: r["compiled_sparse_cell_over_packed"]
ra5["kernel_all_timed"] = inst_summary(kern, kr, lambda r: r.get("timed"))
ra5["kernel_feasible"] = inst_summary(kern, kr, lambda r: r.get("timed") and r.get("candidate_count", 0) > 0)
ra5["kernel_timed_no_feasible"] = inst_summary(kern, kr, lambda r: r.get("timed") and r.get("candidate_count", 0) == 0)
e2 = load_jsonl(E2PKG / "results/e2_fixed_work.jsonl")
cr = lambda r: statistics.median(r["boolean_ns_per_call"]) / statistics.median(r["packed_ns_per_call"])
ra5["complete_all"] = inst_summary(e2, cr, lambda r: True)
ra5["complete_with_candidates"] = inst_summary(e2, cr, lambda r: timed_key.get((r["instance"], r["representation"], r["case"]), False))
ra5["complete_feasible"] = inst_summary(e2, cr, lambda r: r["packed_candidate_count"] > 0)
for k, v in ra5.items():
    if v:
        md("- %-26s instances %2d states %3d median %.2f [%.2f, %.2f]" % (k, v["instances"], v["states"], v["median"], v["ci"][0], v["ci"][1]))
# cache-hit fields in run records
keys = set()
for p in [EB / "results/eb_broad_complete_strict180.jsonl", E9 / "results/e9_main_depth_x_scan_strict180.jsonl",
          PAPER / "STORM_EA_full_only_mechanism_20261007/results/ea_main_k2_full_strict180.jsonl"]:
    for r in load_jsonl(p)[:50]:
        keys |= set(r)
for p in sorted(PAPER.glob("STORM_E7_*/**/*.jsonl")) + sorted(PAPER.glob("STORM_E8_*/**/*.jsonl")):
    try:
        for r in load_jsonl(p)[:20]:
            keys |= set(r)
    except Exception:
        pass
cache_keys = sorted(k for k in keys if "cache" in k.lower() or "hit" in k.lower())
ra5["cache_fields"] = cache_keys
md("- cache-hit fields in run records: %s" % (cache_keys if cache_keys else "none (not recorded)"))
OUT["RA5"] = ra5

# ------------------------------------------------------------------ RA6
md()
md("## RA6. Convex-hull replacement (transforms.py rule: MultiPolygon or holes -> convex hull)")


def needs_hull(geom):
    return isinstance(geom, MultiPolygon) or not isinstance(geom, Polygon) or bool(list(geom.interiors))


def hull_stats(files):
    k2_n = k2_h = all_n = all_h = 0
    k2_add, all_add = [], []
    for p in files:
        d = load_instance(p)
        for blk in d["blocks"]:
            layers = [Polygon(l) for l in blk["shape"][0]["layers"]]
            if len(layers) >= 2:
                u = unary_union(layers)
                all_n += 1
                if needs_hull(u):
                    all_h += 1
                    all_add.append((u.convex_hull.area - u.area) / u.area)
            if len(layers) >= 3:
                u = unary_union(layers[1:])
                k2_n += 1
                if needs_hull(u):
                    k2_h += 1
                    k2_add.append((u.convex_hull.area - u.area) / u.area)
    return {"k2_blocks_3plus": k2_n, "k2_hull": k2_h, "k2_share": (k2_h / k2_n) if k2_n else None,
            "k2_added_area_median": statistics.median(k2_add) if k2_add else None,
            "multilayer_blocks": all_n, "union_hull": all_h, "union_share": (all_h / all_n) if all_n else None,
            "union_added_area_median": statistics.median(all_add) if all_add else None}


ra6 = {}
for lab, files in (("extension", list(ext_files.values())), ("OGC", [p for n, (s, p) in eb_files.items() if s == "OGC"]),
                   ("calib", [p for n, (s, p) in eb_files.items() if s == "calib"]),
                   ("scale", [p for n, (s, p) in eb_files.items() if s == "scale"]),
                   ("esicup", [p for n, (s, p) in eb_files.items() if s == "esicup"]),
                   ("auxiliary", list(aux_files.values()))):
    st = hull_stats(files)
    ra6[lab] = st
    md("- %-9s K2 terminal band replaced: %s of %d blocks with >=3 layers (%s), added area median %s; "
       "union of all layers replaced: %s of %d multi-layer blocks (%s), added area median %s" % (
           lab, st["k2_hull"], st["k2_blocks_3plus"], ("%.1f%%" % (100 * st["k2_share"])) if st["k2_share"] is not None else "—",
           ("%.1f%%" % (100 * st["k2_added_area_median"])) if st["k2_added_area_median"] is not None else "—",
           st["union_hull"], st["multilayer_blocks"], ("%.1f%%" % (100 * st["union_share"])) if st["union_share"] is not None else "—",
           ("%.1f%%" % (100 * st["union_added_area_median"])) if st["union_added_area_median"] is not None else "—"))
OUT["RA6"] = ra6

(HERE / "ra_stats.json").write_text(json.dumps(OUT, indent=1, ensure_ascii=False, default=float), encoding="utf-8")
(HERE / "ra_stats.md").write_text("\n".join(MD) + "\n", encoding="utf-8")
print("written ra_stats.json, ra_stats.md")
