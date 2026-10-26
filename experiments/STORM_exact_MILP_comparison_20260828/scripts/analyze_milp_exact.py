# -*- coding: utf-8 -*-
"""Analysis + pre-registered gates for the Gurobi long-run validation
(plan v2, 2026-08-27).  Reads 추가실험3/gurobi_7200_결과/runs.jsonl.

Pair verdicts (plan §7), Stage 0 completion criteria, Stage A/B/C->D gates
(plan §5) are coded here so that stage progression is decided by fixed rules.
Usage: py analyze_milp_exact.py [--runs path]
"""
import argparse
import collections
import json
import os
import statistics as st

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RESULTS = os.path.abspath(os.path.join(ROOT, "..", "..", "추가실험3", "gurobi_7200_결과"))
CP = ("300", "900", "1800", "3600", "7200")


def _nodefile_from_log(r):
    """Re-derive nodefile_used from the saved Gurobi log (early rows were
    flagged by the parameter echo line 'NodefileStart 32')."""
    lf = r.get("log_file")
    if not lf:
        return r.get("nodefile_used")
    p = os.path.join(RESULTS, lf)
    if not os.path.exists(p):
        return r.get("nodefile_used")
    for l in open(p, encoding="utf-8", errors="replace"):
        s = l.strip()
        if s.startswith(("Set parameter", "NodefileStart", "NodefileDir")):
            continue
        if "nodes to disk" in s or "odefile" in s or "node file" in s:
            return True
    return False


def load(path):
    rows = {}
    if not os.path.exists(path):
        return rows
    for l in open(path, encoding="utf-8"):
        l = l.strip()
        if l:
            r = json.loads(l)
            r["nodefile_used"] = _nodefile_from_log(r)
            rows[(r["suite"], r["instance"], r["model"])] = r   # terminal row
    return rows


def fmt(v, nd=1):
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:,.{nd}f}"
    return str(v)


def gap_pct(r):
    g = r.get("rel_gap")
    return None if g is None else 100.0 * g


def closed_gap(r):
    """Gap for gate counting (plan §5):
      - proved INFEASIBLE  -> 0   (exact, closed result)
      - incumbent found    -> relative MIP gap (%)
      - no incumbent at the time limit -> 100 (unresolved; must count
        AGAINST progression, never be dropped from the median)
      - technical failure rows -> None (excluded, reported separately)"""
    if r.get("status") == "INFEASIBLE":
        return 0.0
    if r.get("status") in ("START_NOT_MAPPABLE", "NO_COMMON_START", "ERROR"):
        return None
    g = gap_pct(r)
    return 100.0 if g is None else g


def table(rows, suite):
    print(f"\n### {suite} — 결과 표 (plan §10)")
    print(f"{'inst':14} {'arm':3} {'status':12} {'objective':>12} {'bound':>12} {'gap%':>7} "
          f"{'time':>7} {'nodes':>9} {'work':>8} {'chk':5} {'start':6}")
    for (s, inst, model), r in sorted(rows.items(), key=lambda kv: (kv[1].get("n", 0), kv[1].get("rho", 0), kv[1].get("rep", 0), kv[0][2])):
        if s != suite:
            continue
        print(f"{inst:14} {model:3} {str(r.get('status')):12} {fmt(r.get('objective'),0):>12} "
              f"{fmt(r.get('best_bound'),0):>12} {fmt(gap_pct(r),2):>7} {fmt(r.get('solve_time')):>7} "
              f"{fmt(r.get('nodes'),0):>9} {fmt(r.get('work'),1):>8} "
              f"{str(r.get('checker_feasible')):5} {str(r.get('warm_start_accepted')):6}")


def pairs_of(rows, suite):
    by = collections.defaultdict(dict)
    for (s, inst, model), r in rows.items():
        if s == suite:
            by[inst][model] = r
    return {i: d for i, d in by.items() if "KL" in d and "2L" in d}


def pair_verdicts(rows, suite):
    print(f"\n### {suite} — pair 판정 (plan §7)")
    out = collections.Counter()
    viol = []
    for inst, d in sorted(pairs_of(rows, suite).items()):
        kl, tl = d["KL"], d["2L"]
        ok, ot = kl.get("status") == "OPTIMAL", tl.get("status") == "OPTIMAL"
        if tl.get("status") == "INFEASIBLE" or kl.get("status") == "INFEASIBLE":
            if kl.get("status") == "INFEASIBLE" and tl.get("status") != "INFEASIBLE":
                out["kl_infeasible_ERROR"] += 1
                viol.append(inst)
                print(f"  {inst:14} !! KL INFEASIBLE but 2L {tl.get('status')} — feasible-set inclusion 위배 (formulation 오류 의심)")
            elif ok:
                out["2L_infeasible_KL_optimal"] += 1
                print(f"  {inst:14} 7.1' 2L INFEASIBLE on grid, KL OPTIMAL {kl['objective']:,.0f} "
                      f"-> strict dominance (2L feasible set empty, KL non-empty)")
            else:
                out["2L_infeasible_KL_open"] += 1
                print(f"  {inst:14} 2L INFEASIBLE on grid; KL {kl.get('status')} incumbent {fmt(kl.get('objective'),0)} "
                      f"bound {fmt(kl.get('best_bound'),0)}")
            continue
        if ok and ot:
            diff = tl["objective"] - kl["objective"]
            dom = kl["objective"] <= tl["objective"] + 1e-6
            out["both_optimal"] += 1
            if not dom:
                viol.append(inst)
            print(f"  {inst:14} 7.1 both OPTIMAL: KL* {kl['objective']:,.0f} vs 2L* {tl['objective']:,.0f} "
                  f"-> 2L*-KL* = {diff:+,.0f}  dominance {'OK' if dom else 'VIOLATION'}")
        elif ok or ot:
            out["one_optimal"] += 1
            o, u = (kl, tl) if ok else (tl, kl)
            note = ""
            if ot and kl.get("objective") is not None and kl.get("checker_feasible"):
                if kl["objective"] < tl["objective"] - 1e-6:
                    note = (f"  => exact: KL* <= {kl['objective']:,.0f} < 2L* {tl['objective']:,.0f} "
                            f"(KL incumbent feasible) -> KL strictly better, dominance OK")
                    out["one_optimal_KL_strictly_better"] += 1
                elif abs(kl["objective"] - tl["objective"]) < 1e-6:
                    note = "  => KL incumbent == 2L* ; KL* <= 2L* holds (dominance OK)"
            if ok and tl.get("objective") is not None and tl.get("best_bound") is not None:
                if tl["best_bound"] > kl["objective"] + 1e-6:
                    note = "  !! 2L bound > KL* -> dominance VIOLATION (formulation 오류 의심)"
                    viol.append(inst)
            print(f"  {inst:14} 7.2 {o['model']} OPTIMAL {o['objective']:,.0f}; {u['model']} incumbent "
                  f"{fmt(u.get('objective'),0)} bound {fmt(u.get('best_bound'),0)} gap {fmt(gap_pct(u),1)}%{note}")
        elif kl.get("objective") is None or tl.get("objective") is None:
            out["no_incumbent"] += 1
            print(f"  {inst:14} 7.4 incumbent 없음 (KL {kl.get('status')}, 2L {tl.get('status')}) "
                  f"— start accepted KL={kl.get('warm_start_accepted')} 2L={tl.get('warm_start_accepted')}")
        else:
            out["both_open"] += 1
            print(f"  {inst:14} 7.3 both open: KL {kl['objective']:,.0f} [bound {fmt(kl.get('best_bound'),0)}, gap {fmt(gap_pct(kl),1)}%] "
                  f"2L {tl['objective']:,.0f} [bound {fmt(tl.get('best_bound'),0)}, gap {fmt(gap_pct(tl),1)}%]")
    print(f"  집계: {dict(out)}" + (f"  !! dominance 위배: {viol}" if viol else ""))
    return out, viol


def trajectories(rows, suite):
    print(f"\n### {suite} — 300→900→1,800→3,600→7,200초 궤적 (obj / bound / gap%)")
    for (s, inst, model), r in sorted(rows.items()):
        if s != suite or not r.get("checkpoints"):
            continue
        cells = []
        for c in CP:
            v = r["checkpoints"].get(c)
            if not v:
                cells.append(f"{c}: -")
                continue
            o, b = v.get("obj"), v.get("bound")
            g = (100 * (o - b) / abs(o)) if (o is not None and b is not None and o) else None
            cells.append(f"{c}: {fmt(o,0)}/{fmt(b,0)}/{fmt(g,1)}%")
        print(f"  {inst:14} {model:3} " + " | ".join(cells))


def root_diag(rows, suite):
    print(f"\n### {suite} — Stage 0B root/model 진단")
    print(f"{'inst':14} {'arm':3} {'vars':>7} {'bin':>7} {'constr':>7} {'nnz':>9} {'presolve-rows/cols':>20} "
          f"{'rootLP':>10} {'start':>10} {'rootgap%':>8} {'rootcut bound':>13} {'warn':>4}")
    gaps = []
    for (s, inst, model), r in sorted(rows.items()):
        if s != suite:
            continue
        rg = r.get("root_gap")
        if rg is not None:
            gaps.append(100 * rg)
        pr = f"{r.get('presolve_removed_rows','-')}/{r.get('presolve_removed_cols','-')}"
        print(f"{inst:14} {model:3} {fmt(r.get('model_vars'),0):>7} {fmt(r.get('model_binvars'),0):>7} "
              f"{fmt(r.get('model_constrs'),0):>7} {fmt(r.get('model_nnz'),0):>9} {pr:>20} "
              f"{fmt(r.get('root_lp_objective'),0):>10} {fmt(r.get('warm_start_objective'),0):>10} "
              f"{fmt(None if rg is None else 100*rg,1):>8} {fmt(r.get('root_cut_bound'),0):>13} {fmt(r.get('n_warnings'),0):>4}")
    if gaps:
        hi = sum(1 for g in gaps if g >= 50)
        print(f"  root gap ≥50%: {hi}/{len(gaps)} (중앙값 {st.median(gaps):.1f}%) "
              f"→ {'formulation strengthening 우선 권고' if hi > len(gaps)/2 else '장기 실행 진행 가능'}")


def baseline_vs_long(rows, long_suite):
    print(f"\n### warm-start 300초 기준선 vs {long_suite} (paired, plan §8)")
    red = []
    for (s, inst, model), r in sorted(rows.items()):
        if s != long_suite:
            continue
        b = rows.get(("exact_baseline300", inst, model))
        if not b:
            continue
        gb, gl = gap_pct(b), gap_pct(r)
        ob, ol = b.get("objective"), r.get("objective")
        bb, bl = b.get("best_bound"), r.get("best_bound")
        imp = (100 * (ob - ol) / abs(ob)) if (ob and ol is not None) else None
        gr = (100 * (gb - gl) / gb) if (gb and gl is not None) else None
        if gr is not None:
            red.append(gr)
        print(f"  {inst:14} {model:3} obj {fmt(ob,0)}→{fmt(ol,0)} ({fmt(imp,2)}%)  gap {fmt(gb,1)}→{fmt(gl,1)}% "
              f"(감소율 {fmt(gr,0)}%)  bound {fmt(bb,0)}→{fmt(bl,0)}  status {b.get('status')}→{r.get('status')}")
    if red:
        print(f"  gap 감소율 중앙값 {st.median(red):.0f}% (n={len(red)})")
    return red


def stage_gates(rows):
    print("\n" + "=" * 78)
    print("사전 등록 게이트 판정 (plan §5)")
    print("=" * 78)
    L = "exact_7200"
    # ---- Stage 0 완료 기준 ----
    p0 = {i: d for i, d in pairs_of(rows, L).items() if d["KL"]["n"] in (5, 8)}
    if p0:
        allrows = [r for d in p0.values() for r in d.values()]
        with_start = [r for r in allrows if r.get("common_start_available") is not False]
        no_start = sorted({r["instance"] for r in allrows if r.get("common_start_available") is False})
        starts_ok = all(r.get("warm_start_accepted") is True for r in with_start)
        chk_ok = all(r.get("checker_feasible") is True for r in allrows if r.get("objective") is not None)
        both = [i for i, d in p0.items() if d["KL"].get("status") == "OPTIMAL" and d["2L"].get("status") == "OPTIMAL"]
        strict = [i for i, d in p0.items() if d["2L"].get("status") == "INFEASIBLE" and d["KL"].get("status") == "OPTIMAL"]
        dom = all(p0[i]["KL"]["objective"] <= p0[i]["2L"]["objective"] + 1e-6 for i in both)
        ok = starts_ok and chk_ok and len(both) >= 6 and dom
        print(f"[Stage 0 완료 기준] start 수용 전부(공통 start 존재 인스턴스)={starts_ok}"
              + (f" [2L이 격자상 INFEASIBLE라 공통 start 부재: {no_start}]" if no_start else "")
              + f", checker 통과={chk_ok}, both-OPTIMAL pair {len(both)}/{len(p0)} (≥6 필요)"
              + (f" + 2L-INFEASIBLE/KL-OPTIMAL pair {len(strict)}" if strict else "")
              + f", dominance 전부 성립={dom} → "
              f"{'충족 — Stage A 진행 가능' if ok else '미충족 — Stage A 전에 formulation/start mapping 점검'}")
    else:
        print("[Stage 0] 7200초 결과 미도착")
    # ---- Stage A gate ----
    pA = {i: d for i, d in pairs_of(rows, L).items() if d["KL"]["n"] == 10 and abs(d["KL"]["rho"] - 0.25) < 1e-9}
    if pA:
        runs = [r for d in pA.values() for r in d.values()]
        both = sum(1 for d in pA.values() if d["KL"].get("status") == "OPTIMAL" and d["2L"].get("status") == "OPTIMAL")
        gaps = [gap_pct(r) for r in runs if gap_pct(r) is not None]
        le5 = sum(1 for g in gaps if g <= 5)
        red = []
        for r in runs:
            b = rows.get(("exact_baseline300", r["instance"], r["model"]))
            gb, gl = (gap_pct(b) if b else None), gap_pct(r)
            if gb and gl is not None:
                red.append(100 * (gb - gl) / gb)
        med_red = st.median(red) if red else None
        go = both >= 1 or le5 >= 4 or (med_red is not None and med_red >= 50)
        med_gap = st.median(gaps) if gaps else None
        # stop conditions
        stop = []
        if med_gap is not None and med_gap > 25:
            stop.append(f"최종 gap 중앙값 {med_gap:.1f}% > 25%")
        slow = 0
        for r in runs:
            cp = r.get("checkpoints") or {}
            c36, c72, c3 = cp.get("3600"), cp.get("7200"), cp.get("300")
            if c36 and c72 and c3 and c36.get("bound") is not None and c72.get("bound") is not None \
                    and c3.get("obj") is not None and c3.get("bound") is not None:
                init_gap = c3["obj"] - c3["bound"]
                if init_gap > 0 and (c72["bound"] - c36["bound"]) < 0.05 * init_gap and r.get("status") != "OPTIMAL":
                    slow += 1
        if runs and slow >= len(runs) / 2:
            stop.append(f"마지막 3,600초 bound 개선 < 초기 gap 5%: {slow}/{len(runs)}개")
        warn = sum(r.get("n_warnings") or 0 for r in runs)
        nf = sum(1 for r in runs if r.get("nodefile_used"))
        if warn >= 5 or nf:
            stop.append(f"numerical warning {warn}건 / node-file 사용 {nf}건")
        print(f"[Stage A 게이트] both-OPTIMAL {both}/{len(pA)} pair; gap≤5%: {le5}/{len(gaps)}; "
              f"300초 대비 gap 감소율 중앙값 {fmt(med_red,0)}%; 최종 gap 중앙값 {fmt(med_gap,1)}%")
        print(f"   진행 조건 충족: {go}   중단 조건: {stop if stop else '없음'}  → "
              f"{'Stage B 진행' if go and not stop else 'Stage B 중단 — formulation 강화 우선'}")
    # ---- Stage B gate (n=10 전체) ----
    p10 = {i: d for i, d in pairs_of(rows, L).items() if d["KL"]["n"] == 10}
    if len(p10) >= 6:
        both = sum(1 for d in p10.values() if d["KL"].get("status") == "OPTIMAL" and d["2L"].get("status") == "OPTIMAL")
        infeas = sum(1 for d in p10.values() if d["KL"].get("status") == "INFEASIBLE" and d["2L"].get("status") == "INFEASIBLE")
        gaps = [closed_gap(r) for d in p10.values() for r in d.values() if closed_gap(r) is not None]
        le10 = sum(1 for g in gaps if g <= 10)
        med = st.median(gaps) if gaps else None
        go = both >= 3 or le10 >= 8 or (med is not None and med <= 10)
        print(f"[Stage B 게이트→C] both-OPTIMAL {both}/6 (+ both-INFEASIBLE 증명 {infeas}/6, gap 0으로 집계); "
              f"gap≤10%: {le10}/12; 중앙값 {fmt(med,1)}% → {'Stage C 진행' if go else 'Stage C 중단'}")
    p15 = {i: d for i, d in pairs_of(rows, L).items() if d["KL"]["n"] == 15}
    if len(p15) >= 6:
        both = sum(1 for d in p15.values() if d["KL"].get("status") == "OPTIMAL" and d["2L"].get("status") == "OPTIMAL")
        infeas = sum(1 for d in p15.values() if d["KL"].get("status") == "INFEASIBLE" and d["2L"].get("status") == "INFEASIBLE")
        gaps = [closed_gap(r) for d in p15.values() for r in d.values() if closed_gap(r) is not None]
        med = st.median(gaps) if gaps else None
        go = both >= 1 or (med is not None and med <= 15)
        print(f"[Stage C 게이트→D] both-OPTIMAL {both}/6 (+ both-INFEASIBLE {infeas}/6); 중앙값 {fmt(med,1)}% → "
              f"{'Stage D 진행' if go else 'Stage D 중단'}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", default=os.path.join(RESULTS, "runs.jsonl"))
    a = ap.parse_args()
    rows = load(a.runs)
    if not rows:
        print("runs.jsonl 미도착:", a.runs)
        return
    suites = sorted({s for s, _, _ in rows})
    print(f"runs: {len(rows)} terminal rows, suites {suites}")
    fails = [r for r in rows.values() if r.get("status") in ("START_NOT_MAPPABLE", "NO_COMMON_START", "ERROR")]
    if fails:
        print(f"!! 기술적 실패 {len(fails)}건: " + ", ".join(f"{r['instance']}/{r['model']}/{r['suite']}: {r.get('status')}" for r in fails[:10]))
    ws_bad = [r for r in rows.values() if r.get("warm_start_accepted") is False]
    if ws_bad:
        print(f"!! MIP start 미수용 {len(ws_bad)}건: " + ", ".join(f"{r['instance']}/{r['model']}/{r['suite']}" for r in ws_bad[:10]))
    chk_bad = [r for r in rows.values() if r.get("objective") is not None and r.get("checker_feasible") is not True]
    if chk_bad:
        print(f"!! checker 불합격 incumbent {len(chk_bad)}건: " + ", ".join(f"{r['instance']}/{r['model']}" for r in chk_bad[:10]))
    for suite in suites:
        table(rows, suite)
        pair_verdicts(rows, suite)
        if suite == "exact_baseline300":
            root_diag(rows, suite)
        if suite.startswith("exact_") and suite not in ("exact_baseline300", "exact_smoke"):
            trajectories(rows, suite)
            baseline_vs_long(rows, suite)
    stage_gates(rows)


if __name__ == "__main__":
    main()
