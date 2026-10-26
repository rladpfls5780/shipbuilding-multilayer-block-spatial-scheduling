# -*- coding: utf-8 -*-
"""
RQ4: 층-인지(K-레벨) MILP vs 2-레벨 제약 MILP — 모델 차이로 인한 최적값 차이.

milp/ 세트(단일 베이 45x18, n=10/15/20)에서 동일한 시간지수 점유 정식화를
두 표현으로 푼다. 이 세트는 단일 베이라 obj2(불균형)=obj3(선호)=0이므로
목적함수는 w1 * 총 지각(tardiness)으로 환원된다.

정식화 (두 모델 공통 — 차이는 층 표현뿐):
  z[i,p]  : 블록 i를 배치 p=(x,y,o,entry)로 수행 (binary)
  배치 후보: 위치 격자(stride), 90도 회전 4방향, 진입 시각 격자.
             exit = entry + processing_time (탐색공간 제한, 두 모델 동일).
  (a) 블록당 배치 1개.
  (b) 동일 높이 점유: (셀, 층높이 h, 시각 t)당 점유 <= 1  [checker stage 4]
  (c) 진입/진출 수직 경로: 블록 i의 셀 c 최저층 m(c) 위(>=m(c))에, 진입·진출
      "시각의 내부 체류"(e_j < t < x_j) 블록의 점유가 있으면 금지
      [checker check_entry/check_exit의 (k, j>=k) 규칙과 동일]
  2-레벨 모델: 층을 {기저, 상부 합집합}의 2개 높이로 붕괴(기존·후보 모두).
  K-레벨 모델: 원본 층 그대로 (높이 = 층 인덱스).

래스터: 1-유닛 셀, 정확한 외곽 래스터(폴리곤-셀 교차 전부 점유; 보수적)
+ 정수 앵커(-floor(bbox min)) — checker가 위치를 int(round())로 강제하는
규약과 일치해 MILP 해가 실제 checker를 통과한다. 위치·회전·시각 격자는
두 모델에 동일하게 적용되는 탐색공간 제한이며, 산출된 해는 전부 원본
checker로 재검증한다.

사용: py milp_rq4.py [--glob ../benchmark/milp/*.json] [--tl 300]
출력: analysis/rq4_milp.csv
"""
import argparse
import csv
import glob
import json
import os
import sys
import time
from collections import defaultdict

import numpy as np
import shapely
from shapely.geometry import Polygon
import scipy.sparse as sp
import gurobipy as gp
from gurobipy import GRB

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REF_DIR = os.path.join(ROOT, "..", "..", "..", "논문 기준솔버",
                       "YR_16_extracted")

POS_STRIDE = int(os.environ.get("RQ4_POS", 4))    # 위치 격자 (유닛)
ORIENTS = tuple(int(x) for x in
                os.environ.get("RQ4_OR", "0,2").split(","))  # 회전 제한
E_WINDOW = int(os.environ.get("RQ4_EW", 16))  # 진입: [release, release+W]
E_STRIDE = int(os.environ.get("RQ4_ES", 2))
KMAX = 6


def rasterize(blk, W, H):
    """orientation -> (마스크 목록[층], (hc, wc), (ox, oy)) or None.
    1-유닛 셀, 정확 교차 외곽 래스터, 정수 앵커 정규화."""
    out = {}
    for o in ORIENTS:
        lays = blk["shape"][o]["layers"]
        pts = [p for lay in lays for p in lay]
        x0 = min(p[0] for p in pts); y0 = min(p[1] for p in pts)
        x1 = max(p[0] for p in pts); y1 = max(p[1] for p in pts)
        import math as _math
        ox, oy = -_math.floor(x0), -_math.floor(y0)   # 정수 앵커
        wc = int(np.ceil(x1 + ox - 1e-9))
        hc = int(np.ceil(y1 + oy - 1e-9))
        if wc > W or hc > H:
            out[o] = None
            continue
        # 정확한 외곽 래스터: 폴리곤과 교차하는 셀 전부 (팽창 없음, 보수적)
        xs, ys = np.meshgrid(np.arange(wc), np.arange(hc))
        cell_boxes = shapely.box(xs.ravel(), ys.ravel(),
                                 xs.ravel() + 1.0, ys.ravel() + 1.0)
        masks = []
        for lay in lays:
            p = Polygon([(x + ox, y + oy) for x, y in lay])
            m = shapely.intersects(p, cell_boxes).reshape(hc, wc)
            masks.append(m)
        # 배치 (px,py) -> 참조점 월드좌표 x = px + ox (항상 정수; 모든
        # 회전에서 참조점(기저 첫 정점)이 원점이므로)
        out[o] = (masks, (hc, wc), (ox, oy))
    return out


def collapse2(masks):
    """2-레벨 표현: [기저, 상부 합집합]."""
    if len(masks) <= 2:
        return masks[:1] + ([np.logical_or.reduce(masks[1:])]
                            if masks[1:] else [])
    up = np.logical_or.reduce(masks[1:])
    return [masks[0], up]


def build_and_solve(d, model, timelimit, log=print):
    W, H = d["bays"][0]["width"], d["bays"][0]["height"]
    w1 = d["weights"]["w1"]
    blocks = d["blocks"]
    n = len(blocks)
    Tmax = max(b["release_time"] for b in blocks) + E_WINDOW + \
        max(b["processing_time"] for b in blocks) + 1
    nH = 2 if model == "2L" else max(len(b["shape"][0]["layers"])
                                     for b in blocks)
    ncell = W * H

    # ---- 배치 후보 생성 ----
    plc = []          # (block, orient, px, py, e)
    plc_cost = []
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
        return dict(status="no_placements")

    # ---- 커버리지 nnz (점유 V = B@Z) ----
    # 행 인덱스: occ (t, h, cell) -> ((t*nH)+h)*ncell + cell
    # 진입/진출 규칙은 t=e / t=e+proc 시점의 점유 V를 재사용하고, 자기
    # 자신의 기여(상수)를 빼서 표현한다. 동시 진입자를 블로커로 취급하는
    # 보수적 단순화(두 모델 동일 적용)가 된다.
    occ_r, occ_c = [], []
    for pid, (i, o, px, py, e) in enumerate(plc):
        b = blocks[i]
        proc = b["processing_time"]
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
    occ_r = np.concatenate(occ_r); occ_c = np.concatenate(occ_c)
    used, occ_r_c = np.unique(occ_r, return_inverse=True)
    nU = len(used)
    B = sp.coo_matrix((np.ones(len(occ_r), np.int8), (occ_r_c, occ_c)),
                      shape=(nU, P)).tocsr()
    row_of = {int(r): k for k, r in enumerate(used)}

    m = gp.Model(f"rq4_{model}")
    m.Params.OutputFlag = 1 if os.environ.get("RQ4_LOG") else 0
    m.Params.TimeLimit = timelimit
    m.Params.Threads = 12
    m.Params.MIPFocus = 1          # 우선 feasible 해 확보
    m.Params.Presolve = 1          # 공격적 presolve가 수 분을 소모 -> 보수적
    m.Params.PrePasses = 3
    m.Params.NoRelHeurTime = min(60.0, timelimit / 3)  # 정수해 확보용
    Z = m.addMVar(P, vtype=GRB.BINARY)
    V = m.addMVar(nU, lb=0.0, ub=1.0)   # (c,h,t) 점유 (ub=1이 stage-4 제약)
    m.addConstr(V == B @ Z)

    # (a) 할당
    A_r = np.array([p[0] for p in plc]); A_c = np.arange(P)
    A = sp.coo_matrix((np.ones(P, np.int8), (A_r, A_c)), shape=(n, P)).tocsr()
    m.addConstr(A @ Z == np.ones(n))

    # (c) 진입/진출: 배치별 지시 제약
    #     sum_{c, h>=minh(c)} V[c,h,t] - own(p) * z_p <= M_p (1 - z_p)
    #     t = e(진입; own = 자기 총 커버리지) / e+proc(진출; 자기 점유 종료)
    lhs_rows, lhs_cols = [], []
    own = np.zeros(P)
    for pid, (i, o, px, py, e) in enumerate(plc):
        b = blocks[i]
        proc = b["processing_time"]
        masks, (hc, wc), _off = rasters[i][o]
        use = collapse2(masks) if model == "2L" else masks
        minh = np.full((hc, wc), 99, dtype=np.int8)
        for hidx in range(len(use) - 1, -1, -1):
            minh[use[hidx]] = hidx
        yy, xx = np.nonzero(minh < 99)
        cells = (yy + py) * W + (xx + px)
        mh = minh[yy, xx].astype(np.int64)
        own[pid] = sum(int(m_.sum()) for m_ in use)   # t=e 자기 기여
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
        terms = np.diff(L.indptr).astype(float)      # 행별 타이트 big-M
        idx = np.nonzero(terms > 0)[0]
        m.addConstr((L @ V)[idx] - own[idx] * Z[idx]
                    <= terms[idx] * (1 - Z[idx]))

    # ---- 그리디 워밍스타트 (MILP와 동일한 규칙 의미론) ----
    def _geom(pid):
        i, o, px, py, e = plc[pid]
        proc = blocks[i]["processing_time"]
        masks, (hc, wc), _off = rasters[i][o]
        use = collapse2(masks) if model == "2L" else masks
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

    def greedy_start(order):
        occ = np.zeros((Tmax, nH, ncell), dtype=bool)
        by_block = defaultdict(list)
        for pid in range(P):
            by_block[plc[pid][0]].append(pid)
        committed = []          # (pid, e, x, cph, cells, mh)
        sel = {}
        for i in order:
            cands = sorted(by_block[i],
                           key=lambda p: (plc_cost[p], plc[p][4],
                                          plc[p][3], plc[p][2]))
            done = False
            for pid in cands:
                e, x, cph, cells, mh = _geom(pid)
                if x > Tmax:
                    continue
                # stage-4: 동일 높이 점유
                bad = any(occ[e:x, h, c].any()
                          for h, c in enumerate(cph) if len(c))
                # 내 진입/진출: 최저층 위 점유 금지
                for t in (e, x):
                    if bad or t >= Tmax:
                        break
                    for h in range(nH):
                        c = cells[mh <= h]
                        if len(c) and occ[t, h, c].any():
                            bad = True
                            break
                # 기존 블록의 진입/진출 이벤트가 내 체류 내부에 있으면
                # 그들의 최저층 위에 내가 있으면 안 됨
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
                if os.environ.get("RQ4_LOG"):
                    print(f"[greedy] block {i} unplaceable "
                          f"({len(cands)} candidates tried; "
                          f"placed so far {len(committed)})")
                return None
        return sel

    import random
    areas = {i: sum(m_.sum() for m_ in
                    (rasters[i][ORIENTS[0]] or ([], 0))[0])
             for i in range(n) if rasters[i][ORIENTS[0]]}
    orders = [
        sorted(range(n), key=lambda i: (blocks[i]["release_time"],
                                        -areas.get(i, 0))),
        sorted(range(n), key=lambda i: -areas.get(i, 0)),
        sorted(range(n), key=lambda i: blocks[i]["release_time"]),
    ]
    rng = random.Random(1)
    for _ in range(5):
        o_ = list(range(n))
        rng.shuffle(o_)
        orders.append(o_)
    sel = None
    for order in orders:
        sel = greedy_start(order)
        if sel:
            break
    if sel:
        start = np.zeros(P)
        for pid in sel.values():
            start[pid] = 1.0
        Z.Start = start
        if os.environ.get("RQ4_LOG"):
            print(f"[greedy start] obj="
                  f"{sum(plc_cost[p] for p in sel.values())}")

    m.setObjective(np.array(plc_cost) @ Z, GRB.MINIMIZE)
    t0 = time.time()
    m.optimize()
    rt = time.time() - t0
    res = dict(status=m.Status, runtime=round(rt, 1), P=P)
    if m.SolCount > 0:
        res["obj"] = m.ObjVal
        res["bound"] = m.ObjBound
        res["gap"] = m.MIPGap
        sel = np.nonzero(Z.X > 0.5)[0]
        res["placements"] = [plc[int(k)] for k in sel]
    return res


def to_solution(d, placements, model):
    """MILP 해 -> checker operations dict (동시각 ENTRY/EXIT 위상 정렬)."""
    def above(pa, pb):
        """블록 a가 이동할 때 b(고정)가 위를 막는가: a층 k vs b층 j>=k."""
        (ia, oa, xa, ya, _), (ib, ob, xb, yb, _) = pa, pb

        def _polys(idx, oo, posx, posy):
            import math as _math
            lays = d["blocks"][idx]["shape"][oo]["layers"]
            pts = [p for lay in lays for p in lay]
            ax = -_math.floor(min(p[0] for p in pts))
            ay = -_math.floor(min(p[1] for p in pts))
            return [Polygon([(px + ax + posx, py + ay + posy)
                             for px, py in lay]) for lay in lays]
        A_ = _polys(ia, oa, xa, ya)
        B_ = _polys(ib, ob, xb, yb)
        for k, pa_ in enumerate(A_):
            for j in range(k, len(B_)):
                if pa_.intersects(B_[j]) and pa_.intersection(B_[j]).area > 1e-9:
                    return True
        return False

    ops = {}
    ent_by_t, ext_by_t = {}, {}
    for p in placements:
        i, o, px, py, e = p
        x = e + d["blocks"][i]["processing_time"]
        ent_by_t.setdefault(e, []).append(p)
        ext_by_t.setdefault(x, []).append(p)
    for t in sorted(set(ent_by_t) | set(ext_by_t)):
        lst = []
        # EXIT 먼저 — 남은 동시 퇴장자 중 위가 막히지 않은 것부터
        rem = list(ext_by_t.get(t, []))
        while rem:
            pick = next((a for a in rem
                         if not any(above(a, b) for b in rem if b is not a)),
                        rem[0])
            rem.remove(pick)
            lst.append({"type": "EXIT", "block_id": pick[0], "bay_id": 0})
        # ENTRY — 아래에 깔리는(다른 동시 진입자가 위로 덮는) 블록부터
        rem = list(ent_by_t.get(t, []))
        while rem:
            pick = next((a for a in rem
                         if not any(above(a, b) for b in rem if b is not a)),
                        rem[0])
            rem.remove(pick)
            i_, o_ = pick[0], pick[1]
            lays = d["blocks"][i_]["shape"][o_]["layers"]
            pts = [p for lay in lays for p in lay]
            import math as _math
            ox = -_math.floor(min(p[0] for p in pts))
            oy = -_math.floor(min(p[1] for p in pts))
            lst.append({"type": "ENTRY", "block_id": i_, "bay_id": 0,
                        "x": pick[2] + ox, "y": pick[3] + oy,
                        "orient_idx": o_})
        ops[str(t)] = lst
    return {"operations": ops}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--glob", default=os.path.join(ROOT, "benchmark",
                                                   "milp", "*.json"))
    ap.add_argument("--tl", type=float, default=300)
    ap.add_argument("--out", default=os.path.join(HERE, "analysis",
                                                  "rq4_milp.csv"))
    a = ap.parse_args()
    import importlib.util
    ref_path = os.path.join(REF_DIR, "utils.py")
    spec = importlib.util.spec_from_file_location("ref_utils", ref_path)
    ref = importlib.util.module_from_spec(spec)
    sys.modules["ref_utils"] = ref
    spec.loader.exec_module(ref)

    rows = []
    for f in sorted(glob.glob(a.glob)):
        d = json.load(open(f, encoding="utf-8"))
        name = d["name"]
        for model in ("KL", "2L"):
            t0 = time.time()
            try:
                r = build_and_solve(d, model, a.tl)
            except Exception as e:
                rows.append(dict(instance=name, model=model,
                                 status=f"ERR:{e}"[:80]))
                print(name, model, "ERR", e, flush=True)
                continue
            row = dict(instance=name, model=model,
                       status=r.get("status"), P=r.get("P"),
                       obj=r.get("obj"), bound=r.get("bound"),
                       gap=(round(r["gap"], 4) if r.get("gap") is not None
                            else ""),
                       runtime=r.get("runtime"))
            if "placements" in r:
                sol = to_solution(d, r["placements"], model)
                chk = ref.check_feasibility(d, sol)
                row["checker_feasible"] = chk.get("feasible")
                row["checker_obj"] = chk.get("objective")
                row["checker_obj1"] = chk.get("obj1")
                if not chk.get("feasible") and os.environ.get("RQ4_LOG"):
                    print("  [checker] stage", chk.get("stage"),
                          chk.get("violations", [])[:3], flush=True)
            rows.append(row)
            print(f"{name} {model}: obj={row.get('obj')} "
                  f"gap={row.get('gap')} chk={row.get('checker_feasible')} "
                  f"chk_obj={row.get('checker_obj')} "
                  f"({row.get('runtime')}s, build+solve "
                  f"{time.time()-t0:.0f}s)", flush=True)
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    keys = ["instance", "model", "status", "P", "obj", "bound", "gap",
            "runtime", "checker_feasible", "checker_obj", "checker_obj1"]
    with open(a.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print("wrote", a.out)


if __name__ == "__main__":
    main()
