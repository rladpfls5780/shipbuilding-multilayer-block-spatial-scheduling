#!/usr/bin/env python3
"""Gate and analyze E9 (prespecified in protocol_E9.md).

usage
  python analyze_e9.py main            # full main suite
  python analyze_e9.py aux             # full aux suite
  python analyze_e9.py main --dryrun --input results_dryrun/<file>.jsonl
                                         # plumbing test, no seal/meta checks

Outputs results/<suite>_analysis.json and results/<suite>_summary.md.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import time
from collections import Counter
from pathlib import Path

import numpy as np

import run_e9 as runner
from run_e9 import MANIFEST, MANIFEST_PATH, ec

HERE = Path(__file__).resolve().parent
EPS = 1e-12


# --------------------------------------------------------------------------
# statistics helpers
# --------------------------------------------------------------------------
def main_stratum(label):
    match = re.search(r"_d(4|6)_o([HM])_r(35|50)_s", label)
    if not match:
        raise ValueError("cannot identify design stratum: " + label)
    return "d%s_o%s_r%s" % match.groups()


def depth_of(label):
    return main_stratum(label)[:2]


def stratified_bootstrap_ci(values, strata, reps, seed):
    if not values:
        return [float("nan"), float("nan")]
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


def holm(pvalues):
    """Holm step-down adjusted p-values, returned in the input order."""
    order = sorted(range(len(pvalues)), key=lambda i: pvalues[i])
    adjusted = [1.0] * len(pvalues)
    running = 0.0
    m = len(pvalues)
    for rank, idx in enumerate(order):
        running = max(running, min(1.0, (m - rank) * pvalues[idx]))
        adjusted[idx] = running
    return adjusted


def summarize(values, strata, reps, seed, with_tests=True):
    out = {
        "n_instances": len(values),
        "median": statistics.median(values) if values else None,
        "bootstrap_95_ci": stratified_bootstrap_ci(values, strata, reps, seed),
        "wins_ties_losses": wtl(values),
    }
    if with_tests:
        p, n_eff = ec.exact_wilcoxon(values)
        sp, sn = ec.exact_sign_test(values)
        out.update({"exact_wilcoxon_two_sided_p": p, "wilcoxon_nonzero_n": n_eff,
                    "exact_sign_two_sided_p": sp, "sign_nonzero_n": sn})
    return out


def support(summary, p_adjusted):
    lo, hi = summary["bootstrap_95_ci"]
    if p_adjusted < 0.05 and lo > 0:
        return "supported"
    if p_adjusted < 0.05 and hi < 0:
        return "reverse_supported"
    return "not_supported"


# --------------------------------------------------------------------------
# effect construction
# --------------------------------------------------------------------------
def relative(reference, treatment, scale):
    """Positive values favor the treatment (lower objective is better)."""
    if scale == "percent":
        return 100.0 * (reference - treatment) / reference
    return reference - treatment


def choose_scale(denominators):
    return "absolute" if any(d <= 0 for d in denominators) else "percent"


def instance_effects(labels, seeds, cell_fn, min_seeds):
    """cell_fn(label, seed) -> value or None.  Returns per-instance medians."""
    per_instance, excluded = {}, {}
    for label in labels:
        values = [v for v in (cell_fn(label, seed) for seed in seeds) if v is not None]
        if len(values) >= min_seeds:
            per_instance[label] = {"median": statistics.median(values),
                                   "n_seeds": len(values), "values": values}
        else:
            excluded[label] = len(values)
    return per_instance, excluded


def ok_obj(by, label, arm, seed):
    row = by.get((label, arm, seed))
    if row is None or row.get("ok") is not True or row.get("feasible") is not True:
        return None
    return float(row["objective"])


# --------------------------------------------------------------------------
def analyze(suite_key, rows, by, labels, seeds, dryrun, suite=None):
    suite = suite or runner.Suite(suite_key)
    cfg = suite.cfg
    reps = cfg["bootstrap_reps"] if not dryrun else 2000
    seed0 = cfg["bootstrap_seed"]
    min_seeds = max(1, math.ceil(len(seeds) / 2))
    strata_of = main_stratum if suite_key == "main" else (lambda label: "all")

    arms_summary = {}
    for arm in suite.arms:
        arm_rows = [r for r in rows if r.get("arm") == arm]
        ok_rows = [r for r in arm_rows if r.get("ok") is True and r.get("feasible") is True]
        arms_summary[arm] = {
            "terminal": len(arm_rows), "successful": len(ok_rows),
            "failure_stages": dict(Counter(r.get("stage") for r in arm_rows
                                           if r.get("ok") is not True)),
            "median_objective": statistics.median(r["objective"] for r in ok_rows) if ok_rows else None,
            "median_iterations": statistics.median(r["iterations"] for r in ok_rows) if ok_rows else None,
            "median_scan_qps": statistics.median(
                r["feasibility_queries"] / max(r["feasibility_scan_s"], EPS) for r in ok_rows)
            if ok_rows else None,
            "median_time_to_first_incumbent_s": statistics.median(
                r["time_to_first_incumbent_s"] for r in ok_rows) if ok_rows else None,
            "median_peak_rss_mb": statistics.median(r["peak_rss_mb"] for r in ok_rows) if ok_rows else None,
            "median_total_s": statistics.median(r["total_s"] for r in ok_rows) if ok_rows else None,
        }

    def gap_fn(backend, scale):
        def fn(label, seed):
            zk = ok_obj(by, label, "K2_" + backend, seed)
            zf = ok_obj(by, label, "Full_" + backend, seed)
            if zk is None or zf is None:
                return None
            return relative(zk, zf, scale)
        return fn

    def interaction_fn(reference, scale):
        def fn(label, seed):
            vals = {}
            for rep in ("K2", "Full"):
                zr = ok_obj(by, label, "%s_%s" % (rep, reference), seed)
                zp = ok_obj(by, label, "%s_packed" % rep, seed)
                if zr is None or zp is None:
                    return None
                vals[rep] = relative(zr, zp, scale)
            return vals["Full"] - vals["K2"]
        return fn

    def benefit_fn(rep, reference, scale):
        def fn(label, seed):
            zr = ok_obj(by, label, "%s_%s" % (rep, reference), seed)
            zp = ok_obj(by, label, "%s_packed" % rep, seed)
            if zr is None or zp is None:
                return None
            return relative(zr, zp, scale)
        return fn

    def denominators(arms):
        return [float(r["objective"]) for r in rows
                if r.get("arm") in arms and r.get("ok") is True]

    out = {"suite": suite_key, "labels": list(labels), "seeds": list(seeds),
           "min_valid_seeds_per_instance": min_seeds, "arms": arms_summary,
           "rows": len(rows), "failures": sum(r.get("ok") is not True for r in rows)}

    def block(name, fn, scale, tests=True, seed_offset=0, by_depth=False):
        per, excl = instance_effects(labels, seeds, fn, min_seeds)
        keys = [l for l in labels if l in per]
        values = [per[l]["median"] for l in keys]
        res = summarize(values, [strata_of(l) for l in keys], reps, seed0 + seed_offset, tests)
        res.update({"scale": scale, "excluded_instances": excl,
                    "per_instance": {l: {"median": per[l]["median"], "n_seeds": per[l]["n_seeds"]}
                                     for l in keys}})
        if by_depth and suite_key == "main":
            res["by_depth"] = {}
            for depth in ("d4", "d6"):
                dk = [l for l in keys if depth_of(l) == depth]
                dv = [per[l]["median"] for l in dk]
                res["by_depth"][depth] = summarize(dv, [strata_of(l) for l in dk], reps,
                                                   seed0 + seed_offset + (4 if depth == "d4" else 6),
                                                   tests)
        out[name] = res
        return res, per

    # P1 / aux primary: Full - K2 under packed
    scale_p1 = choose_scale(denominators({"K2_packed"}))
    p1, p1_per = block("P1_full_vs_k2_packed", gap_fn("packed", scale_p1), scale_p1,
                       seed_offset=0, by_depth=True)
    # per-instance Holm classification (seed-level exact Wilcoxon within instance)
    inst_p = {l: ec.exact_wilcoxon(p1_per[l]["values"])[0] for l in p1_per}
    keys = list(inst_p)
    adj = holm([inst_p[l] for l in keys])
    holm_cls = Counter()
    for l, a in zip(keys, adj):
        med = p1_per[l]["median"]
        holm_cls["full_better" if (a < 0.05 and med > 0) else
                 "k2_better" if (a < 0.05 and med < 0) else "not_significant"] += 1
    p1["holm_instance_outcomes"] = dict(holm_cls)

    if suite_key == "aux":
        p1["role"] = "supporting evidence (collection used during development)"
        return out

    # P2: interaction against Boolean reference (E4 definition)
    scale_p2 = choose_scale(denominators({"K2_boolean", "Full_boolean"}))
    p2, _ = block("P2_interaction_vs_boolean", interaction_fn("boolean", scale_p2), scale_p2,
                  seed_offset=10, by_depth=True)
    # co-primary Holm over P1 and P2
    pa = holm([p1["exact_wilcoxon_two_sided_p"], p2["exact_wilcoxon_two_sided_p"]])
    p1["holm_coprimary_p"], p2["holm_coprimary_p"] = pa
    p1["decision"] = support(p1, pa[0])
    p2["decision"] = support(p2, pa[1])

    # secondary (prespecified, descriptive inference)
    scale_s1 = choose_scale(denominators({"K2_sparse", "Full_sparse"}))
    block("S1_interaction_vs_sparse", interaction_fn("sparse", scale_s1), scale_s1,
          seed_offset=20, by_depth=True)
    scale_gs = choose_scale(denominators({"K2_sparse"}))
    block("S2a_full_vs_k2_sparse", gap_fn("sparse", scale_gs), scale_gs, seed_offset=30, by_depth=True)
    scale_gb = choose_scale(denominators({"K2_boolean"}))
    block("S2b_full_vs_k2_boolean", gap_fn("boolean", scale_gb), scale_gb, seed_offset=40, by_depth=True)
    for rep, off in (("K2", 50), ("Full", 60)):
        block("S3_%s_packed_vs_boolean" % rep, benefit_fn(rep, "boolean", scale_p2), scale_p2,
              tests=False, seed_offset=off)
        block("S3_%s_packed_vs_sparse" % rep, benefit_fn(rep, "sparse", scale_s1), scale_s1,
              tests=False, seed_offset=off + 5)
    # S4 computational ratios (instance medians of per-seed ratios)
    comp = {}
    for metric in ("iterations", "qps"):
        for backend in ("packed", "sparse", "boolean"):
            def fn(label, seed, metric=metric, backend=backend):
                rk = by.get((label, "K2_" + backend, seed))
                rf = by.get((label, "Full_" + backend, seed))
                if not (rk and rf and rk.get("ok") is True and rf.get("ok") is True):
                    return None
                if metric == "iterations":
                    return rf["iterations"] / max(rk["iterations"], EPS)
                qf = rf["feasibility_queries"] / max(rf["feasibility_scan_s"], EPS)
                qk = rk["feasibility_queries"] / max(rk["feasibility_scan_s"], EPS)
                return qf / max(qk, EPS)
            per, _ = instance_effects(labels, seeds, fn, min_seeds)
            comp["Full_over_K2_%s_%s" % (metric, backend)] = (
                statistics.median(v["median"] for v in per.values()) if per else None)
    out["S4_computational_ratios"] = comp
    return out


def fmt(x, nd=2):
    return "NA" if x is None or (isinstance(x, float) and math.isnan(x)) else ("%.*f" % (nd, x))


def write_summary(path, res):
    lines = ["# E9 %s summary" % res["suite"], "",
             "rows=%d failures=%d" % (res["rows"], res["failures"]), ""]
    for key in [k for k in res if k[:2] in ("P1", "P2", "S1", "S2", "S3")]:
        r = res[key]
        lo, hi = r["bootstrap_95_ci"]
        line = "- %s: median %s (95%% CI %s, %s), W/T/L %s" % (
            key, fmt(r["median"]), fmt(lo), fmt(hi), r["wins_ties_losses"])
        if "exact_wilcoxon_two_sided_p" in r:
            line += ", Wilcoxon p=%s, sign p=%s" % (fmt(r["exact_wilcoxon_two_sided_p"], 4),
                                                     fmt(r["exact_sign_two_sided_p"], 4))
        if "holm_coprimary_p" in r:
            line += ", Holm(P1,P2) p=%s -> %s" % (fmt(r["holm_coprimary_p"], 4), r["decision"])
        if "holm_instance_outcomes" in r:
            line += ", instance Holm %s" % r["holm_instance_outcomes"]
        lines.append(line)
        for depth, d in (r.get("by_depth") or {}).items():
            dlo, dhi = d["bootstrap_95_ci"]
            lines.append("    - %s: median %s (CI %s, %s), p=%s" % (
                depth, fmt(d["median"]), fmt(dlo), fmt(dhi),
                fmt(d.get("exact_wilcoxon_two_sided_p"), 4)))
    lines += ["", "## Arms", ""]
    for arm, a in res["arms"].items():
        lines.append("- %s: ok %d/%d, iters %s, qps %s, ttfi %s s, rss %s MB" % (
            arm, a["successful"], a["terminal"], fmt(a["median_iterations"], 0),
            fmt(a["median_scan_qps"], 0), fmt(a["median_time_to_first_incumbent_s"]),
            fmt(a["median_peak_rss_mb"], 0)))
    if "S4_computational_ratios" in res:
        lines += ["", "## Full/K2 ratios", ""]
        for k, v in res["S4_computational_ratios"].items():
            lines.append("- %s: %s" % (k, fmt(v, 3)))
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("suite", choices=("main", "aux"))
    parser.add_argument("--input", default=None)
    parser.add_argument("--dryrun", action="store_true")
    parser.add_argument("--finals-manifest", default=None, help="dryrun only")
    parser.add_argument("--instance-dir", default=None, help="dryrun only")
    args = parser.parse_args()
    if not args.dryrun and (args.finals_manifest or args.instance_dir):
        raise SystemExit("--finals-manifest/--instance-dir are dryrun-only")
    suite = runner.Suite(args.suite, args.finals_manifest, args.instance_dir)
    cfg = suite.cfg
    results = HERE / ("results_dryrun" if args.dryrun else "results")
    path = Path(args.input) if args.input else results / ("%s.jsonl" % cfg["suite"])
    rows = ec.load_jsonl(path)
    if args.dryrun:
        meta = json.loads(path.with_name(path.stem + "_run_meta.json").read_text(encoding="utf-8"))
        labels, seeds = tuple(meta["labels"]), tuple(meta["seeds"])
        budget, workers, suite_name = meta["budget_s"], meta["workers"], meta["suite"]
    else:
        labels, seeds = suite.labels, tuple(range(1, cfg["seeds"] + 1))
        budget, workers, suite_name = cfg["budget_s"], cfg["workers"], cfg["suite"]
    by, blocks, violations = runner.validate_rows(rows, suite, suite_name, labels, seeds,
                                                  budget, workers)
    if not args.dryrun:
        block_dir = path.with_name(path.stem + "_blocks")
        ledger = runner.load_block_rows(block_dir, len(suite.arms))
        if ec.canonical_sha(sorted(ledger, key=lambda r: (r["label"], r["seed"], r["order_position"]))) != \
                ec.canonical_sha(sorted(rows, key=lambda r: (r["label"], r["seed"], r["order_position"]))):
            violations.append("derived JSONL does not match the atomic block ledger")
        meta_path = path.with_name(path.stem + "_run_meta.json")
        seal_path = path.with_name(path.stem + "_completion.json")
        if not meta_path.is_file() or not seal_path.is_file():
            violations.append("run metadata or completion seal missing")
        else:
            seal = json.loads(seal_path.read_text(encoding="utf-8"))
            current = {p.name: ec.sha256(p) for p in sorted(block_dir.glob("*.json"))}
            if (seal.get("complete") is not True or seal.get("output_sha256") != ec.sha256(path) or
                    seal.get("block_sha256") != current or
                    seal.get("run_meta_sha256") != ec.sha256(meta_path) or
                    seal.get("manifest_sha256") != ec.sha256(MANIFEST_PATH)):
                violations.append("completion seal mismatch")
        expected = runner.expected_keys(suite, labels, seeds)
        if set(by) != expected:
            violations.append("grid mismatch: missing=%d extra=%d" %
                              (len(expected - set(by)), len(set(by) - expected)))
    print("E9 DATA GATE:", "PASS" if not violations else "FAIL")
    for item in violations[:40]:
        print(" -", item)
    if violations:
        raise SystemExit(2)
    res = analyze(args.suite, rows, by, labels, seeds, args.dryrun, suite)
    res.update({"source_path": str(path.resolve()), "source_sha256": ec.sha256(path),
                "manifest_sha256": ec.sha256(MANIFEST_PATH),
                "analysis_sha256": ec.sha256(__file__),
                "analyzed": time.strftime("%Y-%m-%d %H:%M:%S"), "dryrun": args.dryrun})
    out_json = results / ("%s_analysis.json" % cfg["suite"])
    ec.write_json(out_json, res)
    write_summary(results / ("%s_summary.md" % cfg["suite"]), res)
    print("wrote", out_json)


if __name__ == "__main__":
    main()
