#!/usr/bin/env python3
"""Analyse EB (prespecified in protocol_EB.md).

Contrasts (positive values favor Full; lower objective is better):
  P1  primary            Full vs K2 on the 55 changed-geometry instances
  S1  secondary          Full vs F2D on all 104 instances      (Holm over S1 and S2)
  S2  secondary          Full vs FS on all 104 instances
  N1  negative control   Full vs K2 on the 49 identical-geometry instances
  supporting             Full vs K2 on all 104; every contrast by instance set and geometry;
                         FS vs F2D; availability and computation per arm

Cell value: 100 (Z[reference] - Z[Full]) / Z[reference] for one (instance, seed) in which both
runs were accepted; 0 when both objectives are 0; undefined (left out and counted) when only
the reference objective is 0.  Instance value: median over valid seeds (at least 5 of 10).
Inference uses instance values: median, stratified bootstrap 95% CI (strata: instance set),
two-sided exact Wilcoxon signed-rank test (zeros omitted), exact sign test.

usage
  python analyze_eb.py full
  python analyze_eb.py dryrun
Outputs results/<suite>_analysis.json, _summary.md, _instances.csv.
"""
from __future__ import annotations

import argparse
import csv
import statistics
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

import eb_common as C
from eb_common import ec

EPS = 1e-12
FULL = "Full_packed"


def holm(pvalues):
    order = sorted(range(len(pvalues)), key=lambda i: pvalues[i])
    adjusted = [1.0] * len(pvalues)
    running = 0.0
    m = len(pvalues)
    for rank, idx in enumerate(order):
        running = max(running, min(1.0, (m - rank) * pvalues[idx]))
        adjusted[idx] = running
    return adjusted


def stratified_bootstrap_ci(values, strata, reps, seed):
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


def wtl(values):
    return [sum(v > EPS for v in values), sum(abs(v) <= EPS for v in values),
            sum(v < -EPS for v in values)]


def summarize(values, strata, reps, seed, tests=True):
    out = {"n_instances": len(values),
           "median": statistics.median(values) if values else None,
           "bootstrap_95_ci": stratified_bootstrap_ci(values, strata, reps, seed),
           "wins_ties_losses": wtl(values)}
    if tests and values:
        p, n_eff = ec.exact_wilcoxon(values)
        ps, ns = ec.exact_sign_test(values)
        out.update({"exact_wilcoxon_two_sided_p": p, "wilcoxon_nonzero_n": n_eff,
                    "exact_sign_two_sided_p": ps, "sign_nonzero_n": ns})
    return out


def decision(res, p):
    lo, hi = res["bootstrap_95_ci"]
    if p is None or lo is None:
        return "not_supported"
    if p < 0.05 and lo > 0:
        return "supported"
    if p < 0.05 and hi < 0:
        return "reversed"
    return "not_supported"


def gap(z_ref, z_full):
    if z_ref > 0:
        return 100.0 * (z_ref - z_full) / z_ref
    if z_ref == 0 and z_full == 0:
        return 0.0
    return None


def analyse(mode):
    C.verify_e9_reference()
    suite = C.suite_name(mode)
    results_path = C.results_dir(mode)
    blocks = C.load_block_entries(C.block_dir(mode))
    if mode == "full" and not (results_path / ("%s_completion.json" % suite)).is_file():
        raise SystemExit("run not complete")
    rows = [e["row"] for entries in blocks.values() for e in entries]
    seeds = sorted({s for _, s in blocks}) if mode != "full" else list(range(1, C.RUNS["seeds"] + 1))
    present = {label for label, _ in blocks}
    labels = [l for l in C.LABELS if mode == "full" or l in present]
    reps = C.ANALYSIS["bootstrap_reps"] if mode == "full" else 2000
    seed0 = C.ANALYSIS["bootstrap_seed"]
    min_seeds = C.ANALYSIS["min_valid_seeds_per_instance"] if mode == "full" else 1
    by = {(r.get("label"), r.get("arm"), r.get("seed")): r for r in rows}

    def ok_obj(label, arm, seed):
        row = by.get((label, arm, seed))
        if row is None or row.get("ok") is not True or row.get("feasible") is not True:
            return None
        return float(row["objective"])

    def population(name):
        if name == "all":
            return labels
        return [l for l in labels if C.INSTANCES[l]["geometry"] == name]

    def strata(keys):
        return [C.INSTANCES[l]["set"] for l in keys]

    def contrast(name, reference, pop, offset, tests=True, comparison=FULL):
        per, excluded, undefined = {}, {}, 0
        for label in population(pop):
            vals = []
            for seed in seeds:
                zr, zc = ok_obj(label, reference, seed), ok_obj(label, comparison, seed)
                if zr is None or zc is None:
                    continue
                value = gap(zr, zc)
                if value is None:
                    undefined += 1
                    continue
                vals.append(value)
            if len(vals) >= min_seeds:
                per[label] = {"median": statistics.median(vals), "n_seeds": len(vals), "values": vals}
            else:
                excluded[label] = len(vals)
        keys = [l for l in population(pop) if l in per]
        values = [per[l]["median"] for l in keys]
        res = summarize(values, strata(keys), reps, seed0 + offset, tests)
        res.update({"reference": reference, "comparison": comparison, "population": pop,
                    "excluded_instances": excluded, "undefined_cells": undefined,
                    "per_instance": {l: {"median": per[l]["median"], "n_seeds": per[l]["n_seeds"]}
                                     for l in keys}})
        res["by_set"] = {}
        for k, s in enumerate(("OGC", "calib", "scale", "esicup")):
            sk = [l for l in keys if C.INSTANCES[l]["set"] == s]
            if sk:
                res["by_set"][s] = summarize([per[l]["median"] for l in sk], [s] * len(sk),
                                             reps, seed0 + offset + 10 + k, tests)
        return res, per

    out = {"suite": suite, "mode": mode, "status": C.MANIFEST["status"],
           "protocol_version": C.MANIFEST["protocol_version"], "labels": labels,
           "seeds": seeds, "min_valid_seeds_per_instance": min_seeds, "rows": len(rows),
           "failures": sum(r.get("ok") is not True for r in rows)}

    arms = {}
    for arm in C.ARMS:
        arm_rows = [r for r in rows if r.get("arm") == arm]
        ok = [r for r in arm_rows if r.get("ok") is True and r.get("feasible") is True]

        def med(field, values=None):
            vals = values if values is not None else [r[field] for r in ok if r.get(field) is not None]
            return statistics.median(vals) if vals else None
        arms[arm] = {
            "planned": len(labels) * len(seeds), "terminal": len(arm_rows), "accepted": len(ok),
            "failure_stages": dict(Counter(r.get("stage") for r in arm_rows if r.get("ok") is not True)),
            "accepted_by_set": dict(Counter(r.get("set") for r in ok)),
            "median_iterations": med("iterations"),
            "median_scan_qps": med(None, [r["feasibility_queries"] / max(r["feasibility_scan_s"], EPS)
                                          for r in ok if r.get("feasibility_scan_s")]),
            "median_time_to_first_incumbent_s": med("time_to_first_incumbent_s"),
            "median_peak_rss_mb": med("peak_rss_mb"),
            "median_total_s": med("total_s"),
        }
    out["arms"] = arms

    p1, p1_per = contrast("P1", "K2_packed", "changed", 0)
    p1["decision"] = decision(p1, p1.get("exact_wilcoxon_two_sided_p"))
    keys = list(p1["per_instance"])
    inst_p = [ec.exact_wilcoxon(p1_per[l]["values"])[0] for l in keys]
    adj = holm(inst_p) if inst_p else []
    cls = Counter()
    for label, a in zip(keys, adj):
        m = p1_per[label]["median"]
        cls["full_better" if (a < 0.05 and m > 0) else
            "k2_better" if (a < 0.05 and m < 0) else "not_significant"] += 1
    p1["holm_instance_outcomes"] = dict(cls)
    out["P1_full_vs_k2_changed"] = p1

    s1, _ = contrast("S1", "F2D_packed", "all", 100)
    s2, _ = contrast("S2", "FS_packed", "all", 200)
    ps = [s.get("exact_wilcoxon_two_sided_p") for s in (s1, s2)]
    if all(p is not None for p in ps):
        h = holm(ps)
        for s, ph in zip((s1, s2), h):
            s["holm_secondary_p"] = ph
            s["reading"] = decision(s, ph)
    for s, name in ((s1, "S1_full_vs_f2d_all"), (s2, "S2_full_vs_fs_all")):
        s["by_geometry"] = {}
        for k, geo in enumerate(("changed", "identical")):
            gk = [l for l in s["per_instance"] if C.INSTANCES[l]["geometry"] == geo]
            s["by_geometry"][geo] = summarize([s["per_instance"][l]["median"] for l in gk],
                                              strata(gk), reps, seed0 + 300 + k, True)
        out[name] = s

    n1, _ = contrast("N1", "K2_packed", "identical", 400)
    out["N1_full_vs_k2_identical"] = n1
    sup, _ = contrast("SUP", "K2_packed", "all", 500)
    out["supporting_full_vs_k2_all"] = sup
    fsf, _ = contrast("FSF", "FS_packed", "all", 600, comparison="F2D_packed")
    fsf["note"] = "positive values favor F2D over FS"
    out["supporting_f2d_vs_fs_all"] = fsf

    out["analysed"] = time.strftime("%Y-%m-%d %H:%M:%S")
    out["tool_sha256"] = {name: ec.sha256(C.HERE / name)
                          for name in ("eb_manifest.json", "eb_common.py", "run_eb.py", "analyze_eb.py")}
    stem = str(results_path / suite)
    ec.write_json(stem + "_analysis.json", out)
    with open(stem + "_instances.csv", "w", newline="", encoding="utf-8") as sink:
        writer = csv.writer(sink)
        names = [("P1_full_vs_k2_changed", "full_vs_k2"), ("S1_full_vs_f2d_all", "full_vs_f2d"),
                 ("S2_full_vs_fs_all", "full_vs_fs"), ("N1_full_vs_k2_identical", "full_vs_k2_identical")]
        writer.writerow(["label", "set", "geometry", "n_blocks", "l_max"] + [n for _, n in names])
        for label in labels:
            item = C.INSTANCES[label]
            values = []
            for key, _ in names:
                v = out[key]["per_instance"].get(label)
                values.append("" if v is None else "%.4f" % v["median"])
            writer.writerow([label, item["set"], item["geometry"], item["n_blocks"], item["l_max"]] + values)
    write_summary(stem + "_summary.md", out)
    print("analysis written: %s_analysis.json; P1 %s" % (stem, p1["decision"]), flush=True)
    return out


def fmt(value, digits=2):
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return ("%." + str(digits) + "f") % value
    return str(value)


def write_summary(path, res):
    def line(name, r, p_key="exact_wilcoxon_two_sided_p"):
        lo, hi = r["bootstrap_95_ci"]
        return "- %s: median %s%% (95%% CI %s, %s), W/T/L %s, p = %s, n = %d, excluded %d, undefined cells %d" % (
            name, fmt(r["median"]), fmt(lo), fmt(hi), r["wins_ties_losses"], fmt(r.get(p_key), 4),
            r["n_instances"], len(r["excluded_instances"]), r["undefined_cells"])

    p1 = res["P1_full_vs_k2_changed"]
    lines = ["# EB summary (%s)" % res["suite"], "", "Status: %s." % res["status"], "",
             "## Availability", ""]
    for arm, a in res["arms"].items():
        lines.append("- %s: accepted %d of %d planned; failures %s; median iterations %s; "
                     "median peak RSS %s MB" % (arm, a["accepted"], a["planned"],
                                                a["failure_stages"] or "none",
                                                fmt(a["median_iterations"], 0),
                                                fmt(a["median_peak_rss_mb"], 0)))
    lines += ["", "## Primary (decision rule in protocol_EB.md)", "",
              line("P1 Full vs K2, 55 changed-geometry instances", p1),
              "- decision: %s; per-instance Holm outcomes %s" % (p1["decision"], p1["holm_instance_outcomes"])]
    for s, r in sorted(p1["by_set"].items()):
        lines.append("  - %s: median %s%%, n = %d" % (s, fmt(r["median"]), r["n_instances"]))
    lines += ["", "## Secondary (Holm over S1 and S2)", ""]
    for key, name in (("S1_full_vs_f2d_all", "S1 Full vs F2D, all 104"),
                      ("S2_full_vs_fs_all", "S2 Full vs FS, all 104")):
        r = res[key]
        lines.append(line(name, r) + "; Holm p = %s; reading %s" % (fmt(r.get("holm_secondary_p"), 4),
                                                                     r.get("reading")))
        for geo, g in r["by_geometry"].items():
            lines.append("  - %s geometry: median %s%%, n = %d" % (geo, fmt(g["median"]), g["n_instances"]))
    lines += ["", "## Negative control and supporting", "",
              line("N1 Full vs K2, 49 identical-geometry instances", res["N1_full_vs_k2_identical"]),
              line("Full vs K2, all 104 (supporting)", res["supporting_full_vs_k2_all"]),
              line("F2D vs FS, all 104 (positive favors F2D)", res["supporting_f2d_vs_fs_all"]), "",
              "This experiment measures the complete configuration on the broad benchmark. Differences "
              "from Table 2 (reference configuration, nominal 60 s) are not attributed to faster checking."]
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("full", "dryrun"))
    args = parser.parse_args()
    analyse(args.mode)


if __name__ == "__main__":
    main()
