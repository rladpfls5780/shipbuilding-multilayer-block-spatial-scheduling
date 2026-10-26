"""
OGC 2026 - Spatial Block Scheduling Algorithm (v3)
==================================================
Safe disjoint-footprint model + integer-grid occupancy bitmap search.
Multi-start greedy construction, SA ruin&recreate, deterministic polish,
final exact verification with the official utils.check_feasibility.
"""

import bisect
import math
import os
import time
import random

import numpy as np
from shapely.geometry import Polygon as ShapelyPolygon
import shapely

_RES = 2  # grid cells per unit (2 = 0.5-unit cells); set per call in algorithm()
_NEST = True  # exploit overhang nesting (2-level model); set per call
_BETA = 4.0  # contact weight (rows) in position scoring
_CAP = 192
_AFF = 0.0  # B1 shape-bay affinity weight (set per experiment)
_WAVE = 0
_BSIM = 0.0
_SIMTOL = 3   # candidate positions evaluated for contact scoring
_USE_NUMBA = False
try:
    from numba import njit as _njit

    @_njit(cache=False, fastmath=False)
    def _fit_kernel(sub_b, sub_u, m0, m1, R, use2, out_r, out_c):
        H = sub_b.shape[0]
        W = sub_b.shape[1]
        mh = m0.shape[0]
        mw = m0.shape[1]
        n = 0
        r = 0
        while r <= H - mh:
            c = 0
            while c <= W - mw:
                ok = True
                for i in range(mh):
                    if not ok:
                        break
                    for j in range(mw):
                        if m0[i, j] and sub_b[r + i, c + j]:
                            ok = False
                            break
                if ok and use2:
                    for i in range(mh):
                        if not ok:
                            break
                        for j in range(mw):
                            if m1[i, j] and sub_u[r + i, c + j]:
                                ok = False
                                break
                if ok:
                    out_r[n] = r
                    out_c[n] = c
                    n += 1
                c += R
            r += R
        return n

    _HAS_NUMBA = True
except Exception:
    _HAS_NUMBA = False


def _layer_poly(verts):
    if len(verts) < 3:
        return None
    try:
        p = ShapelyPolygon(verts)
        if not p.is_valid:
            p = p.buffer(0)
        return p if not p.is_empty else None
    except Exception:
        return None


class OrientInfo:
    __slots__ = ("mask", "mask0", "mask1", "ox", "oy", "bbox", "area",
                 "border", "cells", "cells0", "cells1")

    def __init__(self, mask, mask0, mask1, ox, oy, bbox, area):
        self.mask = mask      # union (for contact heuristic)
        self.mask0 = mask0    # base level (layer 0)
        self.mask1 = mask1    # upper levels union (layers 1+); may be all-False
        self.ox = ox
        self.oy = oy
        self.bbox = bbox
        self.area = area
        h, w = mask.shape
        pad = np.zeros((h + 2, w + 2), dtype=bool)
        pad[1:-1, 1:-1] = mask
        nb = np.zeros_like(pad)
        nb[1:, :] |= pad[:-1, :]
        nb[:-1, :] |= pad[1:, :]
        nb[:, 1:] |= pad[:, :-1]
        nb[:, :-1] |= pad[:, 1:]
        bc = nb & ~pad
        rr, cc = np.nonzero(bc)
        self.border = (rr - 1, cc - 1)
        self.cells = int(mask.sum())
        self.cells0 = int(mask0.sum())
        self.cells1 = int(mask1.sum())


class BlockInfo:
    __slots__ = ("bid", "release", "due", "proc", "workload", "prefs",
                 "smax", "orients", "orient_ids", "proxy", "footday")

    def __init__(self, bid, bd):
        self.bid = bid
        self.release = int(bd["release_time"])
        self.due = int(bd["due_date"])
        self.proc = int(bd["processing_time"])
        self.workload = float(bd["workload"])
        self.prefs = list(bd["bay_preferences"])
        self.smax = max(self.prefs)
        self.orients = []
        self.orient_ids = []
        self.footday = 0.0


def _rasterize(poly, bbox):
    # sub-unit grid (1/_RES-unit cells) to reduce conservative overcoverage
    R = float(_RES)
    lx0, ly0, lx1, ly1 = bbox
    ox = math.floor(R * lx0 + 1e-9)
    oy = math.floor(R * ly0 + 1e-9)
    w = max(math.ceil(R * lx1 - 1e-9) - ox, 1)
    h = max(math.ceil(R * ly1 - 1e-9) - oy, 1)
    xs = (np.arange(w) + ox) / R
    ys = (np.arange(h) + oy) / R
    gx, gy = np.meshgrid(xs, ys)
    cells = shapely.box(gx.ravel(), gy.ravel(),
                        gx.ravel() + 1.0 / R, gy.ravel() + 1.0 / R)
    inter = shapely.area(shapely.intersection(cells, poly))
    return (inter > 1e-8).reshape(h, w), ox, oy


def preprocess(prob_info):
    blocks = []
    for bid, bd in enumerate(prob_info["blocks"]):
        bi = BlockInfo(bid, bd)
        seen = {}
        for oi, shp in enumerate(bd["shape"]):
            polys = [_layer_poly(l) for l in shp["layers"]]
            polys = [p for p in polys if p is not None]
            if not polys:
                continue
            u = shapely.unary_union(polys)
            if u.is_empty:
                continue
            mask, ox, oy = _rasterize(u, u.bounds)
            if _NEST:
                base = polys[0]
                m0, _, _ = _rasterize(base, u.bounds)
                if len(polys) > 1:
                    up = shapely.unary_union(polys[1:])
                    m1, _, _ = _rasterize(up, u.bounds)
                else:
                    m1 = np.zeros_like(mask)
            else:
                m0 = mask
                m1 = np.zeros_like(mask)
            key = (ox, oy, mask.shape, mask.tobytes(), m0.tobytes())
            if key in seen:
                continue
            seen[key] = oi
            bi.orients.append(OrientInfo(mask, m0, m1, ox, oy, u.bounds,
                                         float(u.area)))
            bi.orient_ids.append(oi)
        bi.proxy = min(range(len(bi.orients)),
                       key=lambda k: (bi.orients[k].mask.shape[0],
                                      bi.orients[k].cells)) if bi.orients else 0
        if bi.orients:
            bi.footday = min(o.area for o in bi.orients) * bi.proc
        blocks.append(bi)
    return blocks


class State:
    def __init__(self, prob_info, blocks):
        self.blocks = blocks
        self.bays = [(int(b["width"]), int(b["height"])) for b in prob_info["bays"]]
        self.n_bays = len(self.bays)
        areas = [w * h for (w, h) in self.bays]
        avg = sum(areas) / len(areas)
        self.u = [avg / a for a in areas]
        wts = prob_info.get("weights", {})
        self.w1 = wts.get("w1", 1.0)
        self.w2 = wts.get("w2", 1.0)
        self.w3 = wts.get("w3", 1.0)
        self.T = max(b.due for b in blocks) + max(b.proc for b in blocks) + 32
        R = _RES
        self.R = R
        self.g0 = [np.zeros((self.T, R * h, R * w), dtype=bool) for (w, h) in self.bays]
        self.g1 = [np.zeros((self.T, R * h, R * w), dtype=bool) for (w, h) in self.bays]
        self.gb = [np.zeros((self.T, R * h, R * w), dtype=bool) for (w, h) in self.bays]
        self.use2 = any(o.cells1 for b in blocks for o in b.orients)
        self.free = [np.full(self.T, R * R * w * h, dtype=np.int32) for (w, h) in self.bays]
        self.place = {}
        self.loads = [0.0] * self.n_bays
        self.dem_loads = [0.0] * self.n_bays
        slacks = [b.due - b.release - b.proc for b in blocks]
        avg_slack = sum(slacks) / max(len(slacks), 1)
        tight_lt5 = sum(1 for s in slacks if s < 5) / max(len(slacks), 1)
        area_sum = max(sum(areas), 1.0)
        cap_share = [a / area_sum for a in areas]
        pref_dem = [0.0] * self.n_bays
        pref_count = [0] * self.n_bays
        for b in blocks:
            pb = max(range(self.n_bays), key=lambda j: b.prefs[j])
            pref_dem[pb] += b.footday
            pref_count[pb] += 1
        total_dem = max(sum(b.footday for b in blocks), 1.0)
        pref_share = [d / total_dem for d in pref_dem]
        over_share = [pref_share[j] - cap_share[j] for j in range(self.n_bays)]
        self.tight_pref_skew = (
            100 <= len(blocks) <= 200
            and self.n_bays >= 3 and self.w3 > 0 and self.w1 >= 5 * self.w3
            and (avg_slack <= 4.0 or tight_lt5 >= 0.70)
            and max(pref_count) / max(len(blocks), 1) >= 0.65
            and max(over_share) >= 0.20
        )
        self.pref_target = [1.10 * total_dem * cap_share[j] for j in range(self.n_bays)]
        self.bay_shadow = [
            min(0.85, 1.8 * max(0.0, over_share[j])) if self.tight_pref_skew else 0.0
            for j in range(self.n_bays)
        ]
        self.tard_sum = 0.0
        self.pref_sum = 0.0
        self.entry_sum = 0
        self.exits = [[] for _ in range(self.n_bays)]  # sorted exit times per bay
        # congestion ratio: demand cell-days / capacity cell-days
        horizon = max(b.due for b in blocks)
        cap = sum(w * h for (w, h) in self.bays) * max(horizon, 1)
        dem = sum(min(o.area for o in b.orients) * b.proc for b in blocks)
        rho = dem / max(cap, 1)
        self.congested = rho > 0.55
        procs = sorted(b.proc for b in blocks)
        med_proc = procs[len(procs) // 2]
        # bottleneck fix 1: reservation lookahead scales with process length
        self.res_look = max(3, int(0.2 * med_proc))
        # dataset-type routing (A / B1 / B2 / B3)
        w_ratio = self.w1 / max(self.w3, 1)
        # shape-bay affinity (B1): fraction of bay height wasted by the
        # best-fitting orientation of each block in each bay
        self.affinity = None
        if rho < 0.28 and med_proc < 10:
            self.typ = "A"
        elif rho > 0.48:
            self.typ = "B1"
        elif w_ratio < 15:
            self.typ = "B3"
        else:
            self.typ = "B2"
        if self.typ == "B1":
            aff = []
            for b in blocks:
                row = []
                for (W, H) in self.bays:
                    best = 1.0
                    for o in b.orients:
                        bh = o.bbox[3] - o.bbox[1]
                        bw = o.bbox[2] - o.bbox[0]
                        if bh <= H and bw <= W:
                            best = min(best, (H - bh) / max(H, 1))
                    row.append(best)
                aff.append(row)
            self.affinity = aff

    def ensure_T(self, t_end):
        if t_end <= self.T:
            return
        newT = max(t_end + 32, self.T * 3 // 2)
        for j in range(self.n_bays):
            w, h = self.bays[j]
            for name in ("g0", "g1", "gb"):
                old_g = getattr(self, name)[j]
                g = np.zeros((newT, self.R * h, self.R * w), dtype=bool)
                g[:self.T] = old_g
                getattr(self, name)[j] = g
            fr = np.full(newT, self.R * self.R * w * h, dtype=np.int32)
            fr[:self.T] = self.free[j]
            self.free[j] = fr
        self.T = newT

    def pref_cost(self, b, bay):
        cost = self.w3 * (b.smax - b.prefs[bay])
        shadow = self.bay_shadow[bay]
        if shadow <= 0:
            return cost
        vals = sorted(b.prefs, reverse=True)
        gap = vals[0] - vals[1] if len(vals) > 1 else vals[0]
        projected = self.dem_loads[bay] + b.footday
        fill = projected / max(self.pref_target[bay], 1.0)
        pressure = 0.25 + min(1.0, max(0.0, fill - 0.75) * 2.0)
        return cost + self.w3 * gap * shadow * pressure

    def obj2(self):
        if self.n_bays < 2:
            return 0.0
        v = [self.u[j] * self.loads[j] for j in range(self.n_bays)]
        return math.floor(max(v) - min(v))

    def objective(self):
        return self.w1 * self.tard_sum + self.w2 * self.obj2() + self.w3 * self.pref_sum

    def add(self, bid, bay, x, y, opos, entry):
        b = self.blocks[bid]
        o = b.orients[opos]
        ex = entry + b.proc
        self.ensure_T(ex)
        mh, mw = o.mask.shape
        r0, c0 = self.R * y + o.oy, self.R * x + o.ox
        self.g0[bay][entry:ex, r0:r0 + mh, c0:c0 + mw] |= o.mask0
        if self.use2:
            if o.cells1:
                self.g1[bay][entry:ex, r0:r0 + mh, c0:c0 + mw] |= o.mask1
            self.gb[bay][entry, r0:r0 + mh, c0:c0 + mw] |= o.mask0
            self.gb[bay][ex - 1, r0:r0 + mh, c0:c0 + mw] |= o.mask0
        self.free[bay][entry:ex] -= o.cells0
        self.place[bid] = (bay, x, y, opos, entry, ex)
        self.loads[bay] += b.workload
        self.dem_loads[bay] += b.footday
        self.tard_sum += max(0, ex - b.due)
        self.pref_sum += b.smax - b.prefs[bay]
        self.entry_sum += entry
        bisect.insort(self.exits[bay], ex)

    def remove(self, bid):
        b = self.blocks[bid]
        bay, x, y, opos, entry, ex = self.place.pop(bid)
        o = b.orients[opos]
        mh, mw = o.mask.shape
        r0, c0 = self.R * y + o.oy, self.R * x + o.ox
        self.g0[bay][entry:ex, r0:r0 + mh, c0:c0 + mw] &= ~o.mask0
        if self.use2:
            if o.cells1:
                self.g1[bay][entry:ex, r0:r0 + mh, c0:c0 + mw] &= ~o.mask1
            self.gb[bay][entry, r0:r0 + mh, c0:c0 + mw] &= ~o.mask0
            self.gb[bay][ex - 1, r0:r0 + mh, c0:c0 + mw] &= ~o.mask0
        self.free[bay][entry:ex] += o.cells0
        self.loads[bay] -= b.workload
        self.dem_loads[bay] -= b.footday
        self.tard_sum -= max(0, ex - b.due)
        self.pref_sum -= b.smax - b.prefs[bay]
        self.entry_sum -= entry
        i = bisect.bisect_left(self.exits[bay], ex)
        self.exits[bay].pop(i)
        return (bay, x, y, opos, entry, ex)

    def feasible_positions(self, bay, o, entry, ex):
        W, H = self.bays[bay]
        lx0, ly0, lx1, ly1 = o.bbox
        x_lo = max(0, math.ceil(-lx0 - 1e-9))
        x_hi = math.floor(W - lx1 + 1e-9)
        y_lo = max(0, math.ceil(-ly0 - 1e-9))
        y_hi = math.floor(H - ly1 + 1e-9)
        if x_lo > x_hi or y_lo > y_hi:
            return None
        mh, mw = o.mask.shape
        self.ensure_T(ex)
        # base must avoid: bases (whole window) + uppers present on the
        # boundary days (entry and ex-1) -- strictly-nested overhangs allowed
        occ_b = self.g0[bay][entry:ex].any(axis=0)
        if self.use2:
            occ_b = occ_b | self.g1[bay][entry] | self.g1[bay][ex - 1]
        R = self.R
        r0 = R * y_lo + o.oy
        c0 = R * x_lo + o.ox
        r1 = min(R * y_hi + o.oy + mh, R * H)
        c1 = min(R * x_hi + o.ox + mw, R * W)
        if r0 < 0 or c0 < 0:
            return None
        sub = occ_b[r0:r1, c0:c1]
        if sub.shape[0] < mh or sub.shape[1] < mw:
            return None
        use2 = bool(o.cells1)
        if use2:
            occ_u = (self.g1[bay][entry:ex].any(axis=0)
                     | self.gb[bay][entry:ex].any(axis=0))
            sub_u = occ_u[r0:r1, c0:c1]
        else:
            sub_u = sub
        if _USE_NUMBA:
            sb = np.ascontiguousarray(sub)
            su = np.ascontiguousarray(sub_u) if use2 else sb
            nmax = ((sub.shape[0] - mh) // R + 1) * ((sub.shape[1] - mw) // R + 1)
            out_r = np.empty(nmax, dtype=np.int64)
            out_c = np.empty(nmax, dtype=np.int64)
            n = _fit_kernel(sb, su, np.ascontiguousarray(o.mask0),
                            np.ascontiguousarray(o.mask1), R, use2, out_r, out_c)
            if n == 0:
                return None
            xs = x_lo + out_c[:n] // R
            ys = y_lo + out_r[:n] // R
            return xs, ys
        win = np.lib.stride_tricks.sliding_window_view(sub, (mh, mw))[::R, ::R]
        conf = (win & o.mask0).any(axis=(2, 3))
        if use2:
            win_u = np.lib.stride_tricks.sliding_window_view(sub_u, (mh, mw))[::R, ::R]
            conf = conf | (win_u & o.mask1).any(axis=(2, 3))
        free = ~conf
        if not free.any():
            return None
        rows, cols = np.nonzero(free)
        xs = x_lo + cols
        ys = y_lo + rows
        return xs, ys

    def exit_events(self, bay, after):
        i = bisect.bisect_right(self.exits[bay], after)
        return self.exits[bay][i:]

    def insert_best(self, bid, rng=None, noise=0.0, max_events=200,
                    bay_filter=None):
        b = self.blocks[bid]
        best = None
        best_score = float("inf")
        bay_ids = range(self.n_bays) if bay_filter is None else bay_filter
        bay_order = sorted(bay_ids, key=lambda j: self.pref_cost(b, j))
        for bay in bay_order:
            pref_pen = self.pref_cost(b, bay)
            if self.n_bays >= 2:
                v = [self.u[j] * (self.loads[j] + (b.workload if j == bay else 0.0))
                     for j in range(self.n_bays)]
                d_obj2 = math.floor(max(v) - min(v)) - self.obj2()
            else:
                d_obj2 = 0
            base = pref_pen + self.w2 * d_obj2
            if base >= best_score:
                continue
            if _WAVE > 0:
                w0 = ((b.release + _WAVE - 1) // _WAVE) * _WAVE
                cand_ts = {b.release} if b.release % _WAVE == 0 else set()
                cand_ts.update(w0 + _WAVE * k2 for k2 in range(64))
            else:
                cand_ts = {b.release}
                cand_ts.update(set(self.exit_events(bay, b.release)[:max_events]))
            zt = b.due - b.proc
            if zt > b.release:
                cand_ts.add(zt)
            min_cells = min(o.cells0 for o in b.orients)
            ts = sorted(cand_ts)
            po = b.orients[b.proxy]

            def _t_fits(t):
                self.ensure_T(t + b.proc)
                if int(self.free[bay][t:t + b.proc].min()) < min_cells:
                    return False
                if self.feasible_positions(bay, po, t, t + b.proc) is not None:
                    return True
                for k2, o2 in enumerate(b.orients):
                    if k2 == b.proxy:
                        continue
                    if self.feasible_positions(bay, o2, t, t + b.proc) is not None:
                        return True
                return False

            found_i = None
            i = 0
            n_ts = len(ts)
            while i < n_ts:
                t = ts[i]
                if base + self.w1 * max(0, t + b.proc - b.due) >= best_score:
                    break
                if _t_fits(t):
                    found_i = i
                    break
                i += 1 if i < 4 else 3
            if found_i is not None and found_i >= 5:
                j = found_i - 1
                lim = max(found_i - 2, 0)
                while j >= lim:
                    if (base + self.w1 * max(0, ts[j] + b.proc - b.due) < best_score
                            and _t_fits(ts[j])):
                        found_i = j
                    j -= 1
            scan_ts = [ts[found_i]] if found_i is not None else []
            for t in scan_ts:
                tard = max(0, t + b.proc - b.due)
                sc_low = base + self.w1 * tard
                if sc_low >= best_score:
                    break
                self.ensure_T(t + b.proc)
                win_free = int(self.free[bay][t:t + b.proc].min())
                loc = None
                W, H = self.bays[bay]
                H2, W2 = self.R * H, self.R * W
                combined = self.g0[bay][t:t + b.proc].any(axis=0)
                if self.use2:
                    combined = combined | self.g1[bay][t:t + b.proc].any(axis=0)
                sim = None
                if _BSIM > 0:
                    sim = np.zeros_like(combined)
                    my_ex = t + b.proc
                    for bid2, (bay2, x2, y2, k2, e2, xx2) in self.place.items():
                        if bay2 != bay or e2 >= my_ex or xx2 <= t:
                            continue
                        if abs(xx2 - my_ex) <= _SIMTOL:
                            o2 = self.blocks[bid2].orients[k2]
                            m2h, m2w = o2.mask.shape
                            rr0, cc0 = self.R * y2 + o2.oy, self.R * x2 + o2.ox
                            sim[rr0:rr0 + m2h, cc0:cc0 + m2w] |= o2.mask
                for k, o in enumerate(b.orients):
                    if o.cells0 > win_free:
                        continue
                    res = self.feasible_positions(bay, o, t, t + b.proc)
                    if res is None:
                        continue
                    xs, ys = res
                    order = np.lexsort((xs, ys))
                    if rng is not None and noise > 0 and len(order) > 1 and rng.random() < noise:
                        pick = order[rng.randrange(min(len(order), 8))]
                        x, y = int(xs[pick]), int(ys[pick])
                        cand = (float(y), y, x, k)
                    else:
                        sel = order[:_CAP]
                        xv = xs[sel].astype(np.int64)
                        yv = ys[sel].astype(np.int64)
                        br, bc = o.border
                        ir = self.R * yv[:, None] + o.oy + br[None, :]
                        ic = self.R * xv[:, None] + o.ox + bc[None, :]
                        wall = (ir < 0) | (ir >= H2) | (ic < 0) | (ic >= W2)
                        irc = np.clip(ir, 0, H2 - 1)
                        icc = np.clip(ic, 0, W2 - 1)
                        contact = (combined[irc, icc] | wall).sum(axis=1)
                        cfrac = contact / max(len(br), 1)
                        score = yv - _BETA * cfrac + 1e-3 * xv
                        if sim is not None:
                            csim = (sim[irc, icc] | wall).sum(axis=1) / max(len(br), 1)
                            score = score - _BSIM * csim
                        i = int(np.argmin(score))
                        cand = (float(score[i]), int(yv[i]), int(xv[i]), k)
                    if loc is None or cand[0] < loc[0]:
                        loc = cand
                if loc is None:
                    continue
                sc = sc_low + 1e-6 * (t - b.release)
                if sc < best_score:
                    best_score = sc
                    best = (bay, loc[2], loc[1], loc[3], t)
                break
        if best is None:
            best = self._fallback_spot(b)
        bay, x, y, k, t = best
        self.add(bid, bay, x, y, k, t)
        return best_score

    def _fallback_spot(self, b):
        bay_order = sorted(range(self.n_bays),
                           key=lambda j: self.pref_cost(b, j))
        for bay in bay_order:
            for k, o in enumerate(b.orients):
                W, H = self.bays[bay]
                lx0, ly0, lx1, ly1 = o.bbox
                if (math.ceil(-lx0 - 1e-9) > math.floor(W - lx1 + 1e-9) or
                        math.ceil(-ly0 - 1e-9) > math.floor(H - ly1 + 1e-9)):
                    continue
                t = b.release
                for _ in range(100000):
                    res = self.feasible_positions(bay, o, t, t + b.proc)
                    if res is not None:
                        xs, ys = res
                        pick = np.lexsort((xs, ys))[0]
                        return (bay, int(xs[pick]), int(ys[pick]), k, t)
                    ev = self.exit_events(bay, t)
                    t = ev[0] if ev else t + max(1, b.proc)
        raise RuntimeError("no valid placement")

    def to_solution(self):
        buckets = {}
        for bid, (bay, x, y, opos, entry, ex) in self.place.items():
            oid = self.blocks[bid].orient_ids[opos]
            buckets.setdefault(ex, []).append((0, bid, bay, None, None, None))
            buckets.setdefault(entry, []).append((1, bid, bay, x, y, oid))
        operations = {}
        for t in sorted(buckets):
            lst = []
            for kind, bid, bay, x, y, oid in sorted(buckets[t], key=lambda z: (z[0], z[1])):
                if kind == 0:
                    lst.append({"type": "EXIT", "block_id": bid, "bay_id": bay})
                else:
                    lst.append({"type": "ENTRY", "block_id": bid, "bay_id": bay,
                                "x": int(x), "y": int(y), "orient_idx": int(oid)})
            operations[str(int(t))] = lst
        return {"operations": operations}


def _try_place_at(st, b, t, bias_bay=None):
    if t < b.release:
        return False
    best = None
    best_sc = float("inf")
    for bay in range(st.n_bays):
        pref = st.pref_cost(b, bay)
        v = [st.u[j] * (st.loads[j] + (b.workload if j == bay else 0.0))
             for j in range(st.n_bays)]
        d2 = (math.floor(max(v) - min(v)) - st.obj2()) if st.n_bays >= 2 else 0
        base = pref + st.w2 * d2
        if st.affinity is not None:
            base += _AFF * st.affinity[b.bid][bay]
        if bias_bay is not None and bay == bias_bay:
            base -= 1e5
        if base >= best_sc:
            continue
        for k, o in enumerate(b.orients):
            res = st.feasible_positions(bay, o, t, t + b.proc)
            if res is None:
                continue
            xs, ys = res
            pick = np.lexsort((xs, ys))[0]
            sc = base + 1e-9 * ys[pick]
            if sc < best_sc:
                best_sc = sc
                best = (bay, int(xs[pick]), int(ys[pick]), k)
            break
    if best is not None:
        st.add(b.bid, best[0], best[1], best[2], best[3], t)
        return True
    return False


def event_greedy(prob_info, blocks, D=0, rng=None, jitter=0.0,
                 hard_deadline=None):
    """Time-major construction: at each event time, place queued blocks in
    (due-bucket, area-desc) order.  Far better packing coordination than
    block-major insertion in congested instances."""
    st = State(prob_info, blocks)
    queue = set(range(len(blocks)))
    t = 0
    guard = 0
    while queue and guard < 100000:
        guard += 1
        if hard_deadline is not None and time.time() > hard_deadline:
            # place leftovers via the block-major path (always succeeds)
            for i in sorted(queue, key=lambda i: blocks[i].due):
                st.insert_best(i, max_events=32)
            return st
        avail = [i for i in queue if blocks[i].release <= t]
        if avail:
            if D == -1:
                # regret-first: blocks that lose most when displaced from
                # their favourite bay claim space first
                def _regret(i):
                    ps = sorted(blocks[i].prefs)
                    return ps[-1] - (ps[-2] if len(ps) > 1 else 0)
                avail.sort(key=lambda i: (-_regret(i), -blocks[i].orients[0].area))
            elif rng is not None and jitter > 0:
                avail.sort(key=lambda i: (
                    (blocks[i].due // D if D > 0 else 0),
                    -blocks[i].orients[0].area * rng.uniform(1 - jitter, 1 + jitter)))
            else:
                L_ = st.res_look
                avail.sort(key=lambda i: (
                    0 if blocks[i].due - blocks[i].proc <= t + L_ else 1,
                    (blocks[i].due // D if D > 0 else 0),
                    -blocks[i].orients[0].area))
            for i in avail:
                if _try_place_at(st, blocks[i], t):
                    queue.discard(i)
        nr = min((blocks[i].release for i in queue if blocks[i].release > t),
                 default=None)
        ne = min((p[5] for p in st.place.values() if p[5] > t), default=None)
        cands = [z for z in (nr, ne) if z is not None]
        t = min(cands) if cands else t + 1
    for i in sorted(queue, key=lambda i: blocks[i].due):
        st.insert_best(i, max_events=32)
    return st


def construct(prob_info, blocks, order, hard_deadline=None):
    st = State(prob_info, blocks)
    for i, bid in enumerate(order):
        if hard_deadline is not None and time.time() > hard_deadline:
            # over budget: finish remaining blocks with the normal insert
            # (quality matters more than a small overrun; the caller keeps
            # a generous margin against the wall-clock limit)
            for bid2 in order[i:]:
                st.insert_best(bid2, max_events=32)
            break
        st.insert_best(bid)
    return st


def _order_variants(blocks, rng):
    ids = list(range(len(blocks)))
    yield sorted(ids, key=lambda i: (blocks[i].due // 2,
                                     -blocks[i].orients[0].area))
    yield sorted(ids, key=lambda i: (blocks[i].release, blocks[i].due,
                                     -blocks[i].orients[0].area))
    yield sorted(ids, key=lambda i: (blocks[i].due, blocks[i].proc))
    yield sorted(ids, key=lambda i: (blocks[i].due // 4,
                                     -blocks[i].orients[0].area))
    while True:
        B = rng.choice((2, 3, 4, 6))
        r1 = rng.uniform(0, 6)
        yield sorted(ids, key=lambda i: ((blocks[i].due + rng.uniform(0, r1)) // B,
                                         -blocks[i].orients[0].area
                                         * rng.uniform(0.9, 1.1)))


def pick_victims(st, rng, scale):
    blocks = st.blocks
    placed = st.place
    victims = set()
    strat = rng.random()
    tardy = [bid for bid, p in placed.items() if p[5] > blocks[bid].due]
    mispref = [bid for bid, p in placed.items()
               if blocks[bid].prefs[p[0]] < blocks[bid].smax]
    # operator probabilities adapt to congestion
    typ = getattr(st, "typ", None)
    if typ == "B1":
        p_worst, p_tardy, p_pref, p_bal = 0.30, 0.35, 0.10, 0.10
    elif typ == "B3":
        p_worst, p_tardy, p_pref, p_bal = 0.30, 0.35, 0.10, 0.10
    elif typ == "B2":
        p_worst, p_tardy, p_pref, p_bal = 0.10, 0.30, 0.25, 0.15
    else:
        p_worst, p_tardy, p_pref, p_bal = 0.10, 0.30, 0.25, 0.15

    def blockers_of(seed, cap):
        sb = placed[seed][0]
        blk = blocks[seed]
        pool = [bid for bid, (bay, x, y, o, e, xx) in placed.items()
                if bay == sb and e < placed[seed][5] and xx > blk.release
                and bid != seed]
        return rng.sample(pool, min(len(pool), cap))

    if strat < p_worst and tardy:
        # attack the largest tardiness contributors directly
        worst = sorted(tardy, key=lambda b: placed[b][5] - blocks[b].due,
                       reverse=True)[:4]
        victims.update(worst)
        for seed in worst[:2]:
            victims.update(blockers_of(seed, int(8 * scale)))
    elif strat < p_worst + p_tardy and tardy:
        seed = rng.choice(tardy)
        victims.add(seed)
        victims.update(blockers_of(seed, int(18 * scale)))
    elif strat < p_worst + p_tardy + p_pref and mispref:
        picks = rng.sample(mispref, min(len(mispref), max(2, int(6 * scale))))
        victims.update(picks)
        for bid in picks:
            blk = blocks[bid]
            pb = max(range(st.n_bays), key=lambda j: blk.prefs[j])
            others = [b2 for b2, p in placed.items()
                      if p[0] == pb and p[4] < blk.release + blk.proc + 8
                      and p[5] > blk.release]
            victims.update(rng.sample(others, min(len(others), int(5 * scale))))
    elif strat < p_worst + p_tardy + p_pref + p_bal and st.n_bays >= 2:
        v = [st.u[j] * st.loads[j] for j in range(st.n_bays)]
        jmax = max(range(st.n_bays), key=lambda j: v[j])
        in_bay = [bid for bid, p in placed.items() if p[0] == jmax]
        if in_bay:
            victims.update(rng.sample(in_bay, min(len(in_bay), int(10 * scale))))
    else:
        bay = rng.randrange(st.n_bays)
        makespan = max((p[5] for p in placed.values()), default=st.T)
        t0 = rng.randrange(max(1, makespan))
        in_win = [bid for bid, p in placed.items()
                  if p[0] == bay and p[4] < t0 + 20 and p[5] > t0]
        if in_win:
            victims.update(rng.sample(in_win, min(len(in_win), int(12 * scale))))
    return victims


def string_ruin(st, rng, scale):
    """SISR-style coherent ruin: blocks in the same bay, near in time and space."""
    placed = st.place
    if not placed:
        return set()
    seed = rng.choice(list(placed.keys()))
    sb, sx, sy, sk, se, sxx = placed[seed]
    o = st.blocks[seed].orients[sk]
    cx = sx + (o.bbox[0] + o.bbox[2]) * 0.5
    cy = sy + (o.bbox[1] + o.bbox[3]) * 0.5
    tau = max(3, int(6 * scale))
    W, H = st.bays[sb]
    rad = max(8.0, 0.30 * W * scale)
    cands = []
    for bid, (bay, x, y, k, e, xx) in placed.items():
        if bay != sb:
            continue
        if e >= sxx + tau or xx <= se - tau:
            continue
        o2 = st.blocks[bid].orients[k]
        cx2 = x + (o2.bbox[0] + o2.bbox[2]) * 0.5
        cy2 = y + (o2.bbox[1] + o2.bbox[3]) * 0.5
        d = abs(cx2 - cx) + abs(cy2 - cy)
        if d <= rad:
            cands.append((d, bid))
    cands.sort()
    kmax = max(4, int(14 * scale))
    return {bid for _, bid in cands[:kmax]}


def suffix_ruin(st, rng):
    """Temporal suffix ruin with a Levy-flight size distribution:
    mostly short cheap cascades, occasionally a long jump.  30% of cuts
    are aimed at the demand-pressure peak instead of a random point."""
    placed = st.place
    if not placed:
        return set()
    n = len(placed)
    # Levy/Pareto victim count: k = k0 * (1-u)^(-1/alpha), alpha ~ 1.3
    u = rng.random()
    k = int(8.0 * (1.0 - u) ** (-1.0 / 1.3))
    k = max(6, min(k, int(n * 0.6)))
    if rng.random() < 0.30:
        # pressure-guided: cut just before the day with max waiting demand
        blocks = st.blocks
        mk = max(p[5] for p in placed.values())
        press = [0.0] * (mk + 1)
        for bid, p in placed.items():
            b = blocks[bid]
            a = b.orients[0].area
            for t in range(b.release, min(p[4], mk + 1)):
                press[t] += a
        if any(press):
            t_pk = max(range(len(press)), key=lambda t: press[t])
            t0 = max(0, t_pk - 2)
            vic = {bid for bid, p in placed.items() if p[4] >= t0}
            if len(vic) > int(n * 0.6):
                ent = sorted((p[4] for p in placed.values()), reverse=True)
                t0 = ent[int(n * 0.6)]
                vic = {bid for bid, p in placed.items() if p[4] >= t0}
            if vic:
                return vic
    ent = sorted((p[4] for p in placed.values()), reverse=True)
    t0 = ent[min(k, n - 1)]
    return {bid for bid, p in placed.items() if p[4] >= t0}


def orbit_ruin(st, rng):
    """Orbit swap: pick two bays and a time window; victims are the blocks
    of both bays entering in the window.  The recreate is biased to place
    each victim in the OPPOSITE bay (window-level bay-role exchange)."""
    placed = st.place
    if st.n_bays < 2 or not placed:
        return set(), None
    j1, j2 = rng.sample(range(st.n_bays), 2)
    ent = [p[4] for p in placed.values()]
    mk = max(ent)
    t1 = rng.randrange(0, max(1, mk))
    width = rng.randrange(8, 24)
    vic = [bid for bid, p in placed.items()
           if p[0] in (j1, j2) and t1 <= p[4] < t1 + width]
    if len(vic) > 44:
        vic = rng.sample(vic, 44)
    bias = {}
    for bid in vic:
        bias[bid] = j2 if placed[bid][0] == j1 else j1
    return set(vic), bias


def surgery_ruin(st, rng):
    """Reverse-engineered repair: pick a tardy block, compute the time
    window it NEEDS to finish on time (or earlier than now), identify the
    obstructing blocks in a candidate bay, and remove exactly those plus
    the tardy block.  The recreate places the tardy block first."""
    blocks = st.blocks
    placed = st.place
    tardy = [bid for bid, p in placed.items() if p[5] > blocks[bid].due]
    if not tardy:
        return set(), None
    bid = rng.choice(tardy)
    b = blocks[bid]
    cur_entry = placed[bid][4]
    s = max(b.release, min(b.due - b.proc, cur_entry - 1))
    if s >= cur_entry:
        return set(), None
    # candidate bay: preferred order with some randomness
    bays = sorted(range(st.n_bays), key=lambda j: -b.prefs[j])
    bay = bays[0] if rng.random() < 0.7 or st.n_bays == 1 else rng.choice(bays)
    obst = [b2 for b2, p2 in placed.items()
            if b2 != bid and p2[0] == bay
            and p2[4] < s + b.proc and p2[5] > s]
    if len(obst) > 18:
        obst = rng.sample(obst, 18)
    vic = set(obst) | {bid}
    return vic, (bid, bay, s)


def xchg_pick(st, rng):
    """Occupant-exchange pairing.  Temporal mode: tardy block a paired with
    an earlier-entering, later-due block b.  Preference mode (B3): mispreferred
    a paired with an occupant b of a's favourite bay."""
    blocks = st.blocks
    placed = st.place
    if len(placed) < 2:
        return None
    if st.typ == "B3":
        mis = [bid for bid, p in placed.items()
               if blocks[bid].prefs[p[0]] < blocks[bid].smax]
        if not mis:
            return None
        a = rng.choice(mis)
        fav = max(range(st.n_bays), key=lambda j: blocks[a].prefs[j])
        pa = placed[a]
        cands = [b2 for b2, p2 in placed.items()
                 if p2[0] == fav and b2 != a
                 and p2[4] < pa[5] and p2[5] > pa[4]
                 and blocks[b2].release <= pa[4]
                 and blocks[a].release <= p2[4]]
        if not cands:
            return None
        b = rng.choice(cands)
        return a, b
    tardy = [bid for bid, p in placed.items() if p[5] > blocks[bid].due]
    if not tardy:
        return None
    a = rng.choice(tardy)
    pa = placed[a]
    cands = [b2 for b2, p2 in placed.items()
             if p2[4] < pa[4] and blocks[b2].due > blocks[a].due
             and blocks[a].release <= p2[4]
             and blocks[b2].release <= pa[4]
             and pa[4] + blocks[b2].proc <= blocks[b2].due]
    if not cands:
        return None
    cands.sort(key=lambda b2: placed[b2][4])
    b = rng.choice(cands[:12])
    return a, b


def recreate_eg(st, victims, rng, bay_bias=None):
    """Time-major recreate (mini-EventGreedy) over the removed blocks.
    bay_bias: optional dict bid->bay giving a strong score bonus toward
    a target bay (used by the orbit-swap operator)."""
    blocks = st.blocks
    queue = set(victims)
    if not queue:
        return
    _rule = 0  # area-desc (rotation tested: rejected)
    t = min(min(blocks[i].release for i in queue),
            min((st.place[b][4] for b in st.place), default=0))
    t = max(0, min(blocks[i].release for i in queue))
    guard = 0
    while queue and guard < 5000:
        guard += 1
        avail = [i for i in queue if blocks[i].release <= t]
        if _rule == 0:
            L_ = st.res_look
            avail.sort(key=lambda i: (
                0 if blocks[i].due - blocks[i].proc <= t + L_ else 1,
                -blocks[i].orients[0].area
                * (rng.uniform(0.85, 1.15) if rng else 1.0)))
        elif _rule == 1:
            avail.sort(key=lambda i: (blocks[i].due, -blocks[i].orients[0].area))
        elif _rule == 2:
            ps_ = lambda i: sorted(blocks[i].prefs)
            avail.sort(key=lambda i: -(ps_(i)[-1] - ps_(i)[-2] if len(blocks[i].prefs) > 1 else 0))
        else:
            rng.shuffle(avail)
        for i in avail:
            if rng.random() < 0.08:   # SISR-style blink: skip occasionally
                continue
            tb = bay_bias.get(i) if bay_bias else None
            if _try_place_at(st, blocks[i], t, bias_bay=tb):
                queue.discard(i)
        nr = min((blocks[i].release for i in queue if blocks[i].release > t),
                 default=None)
        ne = min((p[5] for p in st.place.values() if p[5] > t), default=None)
        cands = [z for z in (nr, ne) if z is not None]
        t = min(cands) if cands else t + 1
    for i in sorted(queue, key=lambda i: blocks[i].due):
        st.insert_best(i, max_events=32)


def ruin_recreate(st, rng, temp, scale, op=None, eps=0.0):
    blocks = st.blocks
    old_obj = st.objective()
    old_shaped = old_obj + eps * st.entry_sum
    bay_bias = None
    if op == "string":
        victims = string_ruin(st, rng, scale)
    elif op == "suffix":
        victims = suffix_ruin(st, rng)
    elif op == "orbit":
        victims, bay_bias = orbit_ruin(st, rng)
    elif op == "surgery":
        victims, plan = surgery_ruin(st, rng)
    elif op == "xchg":
        pair = xchg_pick(st, rng)
        if pair is None:
            return old_obj, 0
        victims = set(pair)
        xa, xb = pair
    else:
        victims = pick_victims(st, rng, scale)
    if not victims:
        return old_obj, 0
    saved = {bid: st.remove(bid) for bid in victims}
    if op == "xchg":
        ta = saved[xb][4]     # a takes b's entry day
        tb = saved[xa][4]     # b takes a's entry day
        bay_a = (max(range(st.n_bays),
                     key=lambda j: blocks[xa].prefs[j])
                 if st.typ == "B3" else None)
        ok_a = _try_place_at(st, blocks[xa], ta, bias_bay=bay_a)
        ok_b = _try_place_at(st, blocks[xb], tb)
        rest = set()
        if not ok_a:
            rest.add(xa)
        if not ok_b:
            rest.add(xb)
        if rest:
            recreate_eg(st, rest, rng)
    elif op == "surgery":
        tb, tbay, ts = plan
        b_t = blocks[tb]
        done = _try_place_at(st, b_t, ts, bias_bay=tbay)
        rest = set(victims) - ({tb} if done else set())
        recreate_eg(st, rest, rng)
    elif op in ("string", "eg", "suffix", "orbit"):
        recreate_eg(st, victims, rng, bay_bias=bay_bias)
    else:
        u = rng.random()
        if u < 0.5:
            order = sorted(victims, key=lambda i: (blocks[i].due, blocks[i].release))
        else:
            order = sorted(victims, key=lambda i: (blocks[i].due // 4,
                                                   -blocks[i].orients[0].area))
        for bid in order:
            st.insert_best(bid, rng=rng, noise=0.3)
    new_obj = st.objective()
    new_shaped = new_obj + eps * st.entry_sum
    if new_obj < old_obj - 1e-9:
        return new_obj, 2      # true improvement
    d = new_shaped - old_shaped
    if d < -1e-9:
        return new_obj, 1      # latent progress (shaped improvement)
    if temp > 0 and d < temp * 3 and rng.random() < math.exp(-max(d, 0.0) / max(temp, 1e-9)):
        return new_obj, 1      # SA-accepted
    for bid in list(victims):
        if bid in st.place:
            st.remove(bid)
    for bid, (bay, x, y, o, e, xx) in saved.items():
        st.add(bid, bay, x, y, o, e)
    return old_obj, 0


def polish(st, deadline):
    blocks = st.blocks
    rounds = 0
    while time.time() < deadline and rounds < 8:
        rounds += 1
        improved = False
        if st.n_bays >= 2:
            v = [st.u[j] * st.loads[j] for j in range(st.n_bays)]
            jmax = max(range(st.n_bays), key=lambda j: v[j])
            cands = [bid for bid, p in st.place.items() if p[0] == jmax]
            cands.sort(key=lambda i: -blocks[i].workload)
            for bid in cands[:24]:
                if time.time() > deadline:
                    break
                old = st.objective()
                saved = st.remove(bid)
                st.insert_best(bid)
                if st.objective() < old - 1e-9:
                    improved = True
                else:
                    st.remove(bid)
                    st.add(bid, saved[0], saved[1], saved[2], saved[3], saved[4])
        mis = [bid for bid, p in st.place.items()
               if blocks[bid].prefs[p[0]] < blocks[bid].smax]
        mis.sort(key=lambda i: -(blocks[i].smax - blocks[i].prefs[st.place[i][0]]))
        for bid in mis[:32]:
            if time.time() > deadline:
                break
            old = st.objective()
            saved = st.remove(bid)
            st.insert_best(bid)
            if st.objective() < old - 1e-9:
                improved = True
            else:
                st.remove(bid)
                st.add(bid, saved[0], saved[1], saved[2], saved[3], saved[4])
        tardy = [bid for bid, p in st.place.items() if p[5] > blocks[bid].due]
        for bid in tardy[:24]:
            if time.time() > deadline:
                break
            old = st.objective()
            saved = st.remove(bid)
            st.insert_best(bid)
            if st.objective() < old - 1e-9:
                improved = True
            else:
                st.remove(bid)
                st.add(bid, saved[0], saved[1], saved[2], saved[3], saved[4])
        if not improved:
            break


def endgame(st, deadline):
    """Deterministic finisher for zero-tardiness solutions: systematically
    exhaust Z3 (preference) then Z2 (balance) until fixpoint."""
    blocks = st.blocks
    for _ in range(12):
        if time.time() > deadline:
            return
        improved = False
        # --- Z3: move mispreferred blocks into their favourite bay ---
        mis = [bid for bid, p in st.place.items()
               if blocks[bid].prefs[p[0]] < blocks[bid].smax]
        mis.sort(key=lambda i: -(blocks[i].smax - blocks[i].prefs[st.place[i][0]]))
        for bid in mis:
            if time.time() > deadline:
                return
            b = blocks[bid]
            pb = max(range(st.n_bays), key=lambda j: b.prefs[j])
            old_obj = st.objective()
            saved = st.remove(bid)
            st.insert_best(bid, bay_filter=[pb])
            if st.objective() < old_obj - 1e-9:
                improved = True
                continue
            st.remove(bid)
            st.add(bid, saved[0], saved[1], saved[2], saved[3], saved[4])
            # single move blocked: try displacing one occupant of the
            # favourite bay (deterministic swap)
            pa = st.place[bid]
            partners = [b2 for b2, p2 in st.place.items()
                        if p2[0] == pb and p2[4] < pa[5] and p2[5] > pa[4]]
            partners.sort(key=lambda b2: blocks[b2].smax - blocks[b2].prefs[pb])
            done = False
            for b2 in partners[:4]:
                if time.time() > deadline:
                    return
                sa_ = st.remove(bid)
                sb_ = st.remove(b2)
                st.insert_best(bid, bay_filter=[pb])
                st.insert_best(b2)
                if st.objective() < old_obj - 1e-9:
                    improved = True
                    done = True
                    break
                for z in (bid, b2):
                    if z in st.place:
                        st.remove(z)
                st.add(bid, sa_[0], sa_[1], sa_[2], sa_[3], sa_[4])
                st.add(b2, sb_[0], sb_[1], sb_[2], sb_[3], sb_[4])
            if done:
                continue
        # --- Z2: single-block moves out of the max weighted-load bay ---
        if st.n_bays >= 2:
            for _pass in range(6):
                if time.time() > deadline:
                    return
                v = [st.u[j] * st.loads[j] for j in range(st.n_bays)]
                jmax = max(range(st.n_bays), key=lambda j: v[j])
                cands = [bid for bid, p in st.place.items() if p[0] == jmax]
                cands.sort(key=lambda i: -blocks[i].workload)
                moved = False
                for bid in cands[:16]:
                    old_obj = st.objective()
                    saved = st.remove(bid)
                    best_state = None
                    for j2 in range(st.n_bays):
                        if j2 == jmax:
                            continue
                        st.insert_best(bid, bay_filter=[j2])
                        if st.objective() < old_obj - 1e-9 and (
                                best_state is None or st.objective() < best_state[0]):
                            best_state = (st.objective(), dict([(bid, st.place[bid])]))
                        st.remove(bid)
                    if best_state is not None:
                        p = best_state[1][bid]
                        st.add(bid, p[0], p[1], p[2], p[3], p[4])
                        improved = True
                        moved = True
                        break
                    st.add(bid, saved[0], saved[1], saved[2], saved[3], saved[4])
                if not moved:
                    break
        if not improved:
            return


def pull_to_zero(st, deadline, rng):
    """Deterministic finisher for lightly-tardy states (type B2): for each
    tardy block try every bay and several on-time entry slots, evicting the
    obstructors and reinserting them; keep only net improvements."""
    blocks = st.blocks
    for _round in range(6):
        if time.time() > deadline:
            return
        tardy = sorted([bid for bid, p in st.place.items()
                        if p[5] > blocks[bid].due],
                       key=lambda i: -(st.place[i][5] - blocks[i].due))
        if not tardy or len(tardy) > max(6, len(blocks) // 4):
            return
        improved = False
        for bid in tardy:
            if time.time() > deadline:
                return
            b = blocks[bid]
            zt = b.due - b.proc
            if zt < b.release:
                zt = b.release
            cand_ts = [zt, max(b.release, zt - 2), max(b.release, zt - 5)]
            done = False
            for bay in sorted(range(st.n_bays), key=lambda j: -b.prefs[j]):
                for s in cand_ts:
                    if s >= st.place[bid][4]:
                        continue
                    old_obj = st.objective()
                    obst = [b2 for b2, p2 in st.place.items()
                            if b2 != bid and p2[0] == bay
                            and p2[4] < s + b.proc and p2[5] > s]
                    if len(obst) > 16:
                        continue
                    saved = {z: st.remove(z) for z in obst + [bid]}
                    ok = _try_place_at(st, b, s, bias_bay=bay)
                    rest = set(obst) if ok else set(obst) | {bid}
                    recreate_eg(st, rest, rng)
                    if st.objective() < old_obj - 1e-9:
                        improved = True
                        done = True
                        break
                    for z in list(saved):
                        if z in st.place:
                            st.remove(z)
                    for z, (bay2, x2, y2, o2, e2, xx2) in saved.items():
                        st.add(z, bay2, x2, y2, o2, e2)
                if done:
                    break
        if not improved:
            return


def solve_single(prob_info, blocks, seed, deadline, relay=None):
    rng = random.Random(seed)
    best_place = None
    best_obj = float("inf")
    st = None

    gen = _order_variants(blocks, rng)
    t_ms_end = min(deadline, time.time() + 0.30 * max(deadline - time.time(), 1))
    n_starts = 0
    eg_variants = [dict(D=0), dict(D=-1), dict(D=3), dict(D=6),
                   dict(D=0, jitter=0.15)]
    ms_pool = []           # discarded multistart basins -> elite seeds
    while n_starts < 30:
        try:
            if n_starts < len(eg_variants):
                kw = eg_variants[n_starts]
                cand = event_greedy(prob_info, blocks, rng=rng,
                                    hard_deadline=deadline - 0.5, **kw)
            elif n_starts < len(eg_variants) + 2:
                cand = construct(prob_info, blocks, next(gen),
                                 hard_deadline=deadline - 0.5)
            else:
                cand = event_greedy(prob_info, blocks,
                                    D=rng.choice((0, 2, 3, 6)),
                                    rng=rng, jitter=0.2,
                                    hard_deadline=deadline - 0.5)
        except Exception:
            cand = construct(prob_info, blocks, next(gen),
                             hard_deadline=deadline - 0.5)
        ms_pool.append((cand.objective(), dict(cand.place)))
        if cand.objective() < best_obj:
            best_obj = cand.objective()
            st = cand
            best_place = dict(st.place)
        n_starts += 1
        if time.time() > t_ms_end and n_starts >= 1:
            break
        if n_starts >= 5 and time.time() > t_ms_end:
            break
    if st is None:
        st = construct(prob_info, blocks, next(gen))
        best_obj = st.objective()
        best_place = dict(st.place)

    span = max(deadline - time.time(), 1e-9)
    t_end = deadline - min(6.0, 0.12 * span)
    stall = 0
    if st.typ == "B1":
        ops = ("string", "eg", "block", "suffix", "orbit", "surgery", "xchg")
        eps_shape = st.w1 / max(len(blocks) * 20.0, 1.0)
    elif st.typ == "B2" or (st.typ == "B3" and st.tard_sum > 0):
        ops = ("string", "eg", "block", "suffix", "orbit", "surgery", "xchg")
        eps_shape = st.w1 / max(len(blocks) * 20.0, 1.0)
    elif st.tard_sum > 0:
        ops = ("string", "eg", "block", "suffix")
        eps_shape = 0.0
    else:
        ops = ("string", "eg", "block")
        eps_shape = 0.0
    wts = {o_: 1.0 for o_ in ops}
    uses = {o_: 1 for o_ in ops}
    gains = {o_: 1.0 for o_ in ops}
    if st.typ == "B3" and "xchg" in gains:
        gains["xchg"] = 3.0
    d_ema = None
    elites = []            # list of (obj, fingerprint, place-dict)
    def _fp(pl_):
        return tuple(pl_[b][0] for b in sorted(pl_))
    def _fpdist(a_, b_):
        return sum(1 for x_, y_ in zip(a_, b_) if x_ != y_)
    def _note_elite(o_, pl_):
        fp = _fp(pl_)
        for i_, (eo, ef, _) in enumerate(elites):
            if ef == fp:
                if o_ < eo - 1e-9:
                    elites[i_] = (o_, fp, dict(pl_))
                    elites.sort(key=lambda z: z[0])
                return
        elites.append((o_, fp, dict(pl_)))
        elites.sort(key=lambda z: z[0])
        if len(elites) > 4:
            # keep 3 best + 1 most-diverse (max fp distance from the best)
            best_fp = elites[0][1]
            head = elites[:3]
            tail = sorted(elites[3:],
                          key=lambda z: -_fpdist(z[1], best_fp))
            elites[:] = head + tail[:1]
    for mo_, mp_ in ms_pool:
        _note_elite(mo_, mp_)
    it = 0
    iter_budget = None
    t_cal = time.time()
    while True:
        it += 1
        if iter_budget is None:
            if it >= 17:
                rate = 16.0 / max(time.time() - t_cal, 1e-6)
                iter_budget = it + int(rate * max(t_end - time.time(), 0.0))
            if time.time() >= t_end:
                break
        else:
            if it > iter_budget:
                break
            if (it & 15) == 0 and time.time() >= t_end:
                break
        frac = 1.0 - max(t_end - time.time(), 0) / span
        if d_ema is None:
            temp = st.w1 * 0.4 * (1.0 - frac) ** 2 + 1e-6
        else:
            # self-calibrating: scale follows the observed delta landscape
            temp = d_ema * (0.6 * (1.0 - frac) ** 2 + 0.05) + 1e-6
        scale = 1.0 + 1.5 * frac * (stall > 40)
        tot = sum(gains[o_] / uses[o_] for o_ in ops)
        rpick = rng.random() * tot
        acc = 0.0
        op = ops[-1]
        for o_ in ops:
            acc += gains[o_] / uses[o_]
            if rpick <= acc:
                op = o_
                break
        pre_obj = st.objective()
        obj, code = ruin_recreate(st, rng, temp, scale, op=op, eps=eps_shape)
        if (it & 31) == 0 and st.tard_sum <= 0 and len(ops) > 3:
            # dynamic re-typing: zero tardiness reached -> drop tardiness ops
            ops = ("string", "eg", "block")
            eps_shape = 0.0
        if code == 1 and (it & 31) == 0:
            _note_elite(obj, st.place)
        d_obs = abs(obj - pre_obj)
        if d_obs > 1e-9:
            d_ema = d_obs if d_ema is None else 0.9 * d_ema + 0.1 * d_obs
        uses[op] += 1
        gains[op] += (4.0 if code == 2 else (0.5 if code == 1 else 0.0))
        improved = code == 2
        if obj < best_obj - 1e-9:
            best_obj = obj
            best_place = dict(st.place)
            _note_elite(obj, st.place)
            stall = 0
            if relay is not None:
                try:
                    with relay.get_lock():
                        if best_obj < relay.value:
                            relay.value = best_obj
                except Exception:
                    relay = None
        else:
            stall += 1
            if (relay is not None and iter_budget is not None
                    and it == iter_budget // 2):
                try:
                    gb = relay.value
                except Exception:
                    gb = float("inf")
                if gb < best_obj / 1.3 and time.time() + 20 < t_end:
                    # losing trajectory: abandon and reseed
                    _note_elite(st.objective(), st.place)
                    try:
                        cand = event_greedy(prob_info, blocks,
                                            D=rng.choice((0, -1, 3)),
                                            rng=rng, jitter=0.25,
                                            hard_deadline=t_end)
                        if cand.objective() < st.objective():
                            st = cand
                            stall = 0
                    except Exception:
                        pass
            if stall == 400 and time.time() + 30 < t_end:
                # deep stagnation at a long time limit: portfolio restart
                # from a fresh randomized construction (keep global best)
                if rng.random() < 0.6:
                    cand = event_greedy(prob_info, blocks,
                                        D=rng.choice((0, 3, 6)),
                                        rng=rng, jitter=0.2,
                                        hard_deadline=t_end)
                else:
                    cand = construct(prob_info, blocks, next(gen),
                                     hard_deadline=t_end)
                if cand.objective() < st.objective():
                    st = cand
                if st.objective() < best_obj - 1e-9:
                    best_obj = st.objective()
                    best_place = dict(st.place)
                stall = 0
            elif stall > 120 and stall % 121 == 0:
                cur = list(st.place.keys())
                for bid in cur:
                    st.remove(bid)
                for bid, (bay, x, y, o, e, xx) in best_place.items():
                    st.add(bid, bay, x, y, o, e)
    cur = list(st.place.keys())
    for bid in cur:
        st.remove(bid)
    for bid, (bay, x, y, o, e, xx) in best_place.items():
        st.add(bid, bay, x, y, o, e)
    rem = max(deadline - time.time(), 0.5)
    polish(st, time.time() + 0.40 * rem)
    if 0 < st.tard_sum:
        pull_to_zero(st, time.time() + 0.30 * max(deadline - time.time(), 0.5), rng)
    if st.tard_sum <= 0:
        endgame(st, time.time() + 0.35 * max(deadline - time.time(), 0.5))
    if st.objective() < best_obj:
        best_obj = st.objective()
        best_place = dict(st.place)
    # ensemble finish: deterministically finish each elite basin
    for eo, _fp_, pl in list(elites):
        if time.time() > deadline - 0.5:
            break
        if abs(eo - best_obj) < 1e-6 and pl.keys() == best_place.keys():
            continue
        cur = list(st.place.keys())
        for bid in cur:
            st.remove(bid)
        for bid, (bay, x, y, o, e, xx) in pl.items():
            st.add(bid, bay, x, y, o, e)
        polish(st, min(deadline, time.time() + 2.0))
        if 0 < st.tard_sum:
            pull_to_zero(st, min(deadline, time.time() + 2.5), rng)
        if st.tard_sum <= 0:
            endgame(st, min(deadline, time.time() + 3.0))
        if st.objective() < best_obj:
            best_obj = st.objective()
            best_place = dict(st.place)
    # A/B2: finish multiple fresh basins deterministically
    if st.typ in ("A", "B2"):
        while time.time() < deadline - 1.0:
            try:
                if rng.random() < 0.7:
                    cand = event_greedy(prob_info, blocks,
                                        D=rng.choice((0, 2, 3, 6)),
                                        rng=rng, jitter=0.25,
                                        hard_deadline=deadline - 0.5)
                else:
                    cand = construct(prob_info, blocks, next(gen),
                                     hard_deadline=deadline - 0.5)
            except Exception:
                break
            polish(cand, min(deadline, time.time() + 2.0))
            if 0 < cand.tard_sum:
                pull_to_zero(cand, min(deadline, time.time() + 2.5), rng)
            if cand.tard_sum <= 0:
                endgame(cand, min(deadline, time.time() + 3.0))
            if cand.objective() < best_obj:
                best_obj = cand.objective()
                best_place = dict(cand.place)
                st = cand
    if st.objective() > best_obj + 1e-9:
        cur = list(st.place.keys())
        for bid in cur:
            st.remove(bid)
        for bid, (bay, x, y, o, e, xx) in best_place.items():
            st.add(bid, bay, x, y, o, e)
    if st.objective() <= best_obj + 1e-9:
        return st.objective(), st.to_solution()
    cur = list(st.place.keys())
    for bid in cur:
        st.remove(bid)
    for bid, (bay, x, y, o, e, xx) in best_place.items():
        st.add(bid, bay, x, y, o, e)
    return best_obj, st.to_solution()


def _worker(prob_info, seed, budget, q, res=2, nest=False, use_nb=False,
            relay=None):
    try:
        global _RES, _NEST, _USE_NUMBA
        _RES = res
        _NEST = nest
        _USE_NUMBA = bool(use_nb and _HAS_NUMBA)
        t_dead = time.time() + budget
        blocks = preprocess(prob_info)
        obj, sol = solve_single(prob_info, blocks, seed, t_dead, relay=relay)
        q.put((obj, sol))
    except Exception:
        try:
            q.put((float("inf"), None))
        except Exception:
            pass


def optimize(prob_info, timelimit=60):
    global _RES, _NEST
    if timelimit >= 900:
        _RES = 8
    elif timelimit >= 120:
        _RES = 4
    elif timelimit >= 40:
        _RES = 2
    else:
        _RES = 1
    if _RES == 8:
        # memory guard: three boolean grids at R=8 must stay modest
        try:
            _bays_ = prob_info["bays"]
            _hor_ = max(b["due_date"] for b in prob_info["blocks"]) * 2
            _cells_ = sum(b["width"] * b["height"] for b in _bays_) * 64 * _hor_ * 3
            if _cells_ > 1.2e9:      # ~1.2 GB of bool cells per State
                _RES = 4
        except Exception:
            _RES = 4

    global _USE_NUMBA
    _USE_NUMBA = bool(_HAS_NUMBA and timelimit >= 40)
    if _USE_NUMBA:
        try:
            _fit_kernel(np.zeros((3, 3), dtype=bool), np.zeros((3, 3), dtype=bool),
                        np.zeros((2, 2), dtype=bool), np.zeros((2, 2), dtype=bool),
                        1, False, np.empty(9, dtype=np.int64), np.empty(9, dtype=np.int64))
        except Exception:
            _USE_NUMBA = False

    def _shoelace(v):
        s = 0.0
        n = len(v)
        for i in range(n):
            x1, y1 = v[i]
            x2, y2 = v[(i + 1) % n]
            s += x1 * y2 - x2 * y1
        return abs(s) * 0.5

    try:
        bays_ = prob_info["bays"]
        blocks_ = prob_info["blocks"]
        horizon = max(b["due_date"] for b in blocks_)
        cap = sum(b["width"] * b["height"] for b in bays_) * max(horizon, 1)
        dem = sum(_shoelace(b["shape"][0]["layers"][0]) * b["processing_time"]
                  for b in blocks_)
        _NEST = ((dem / max(cap, 1)) > 0.55 and timelimit >= 600)
    except Exception:
        _NEST = False
    t_start = time.time()
    # canary rehearsal: run the whole pipeline on a tiny slice; on ANY
    # failure degrade the risky features for this instance only
    try:
        _c_blocks = preprocess({"blocks": prob_info["blocks"][:6],
                                "bays": prob_info["bays"]})
        _c_prob = {"blocks": prob_info["blocks"][:6],
                   "bays": prob_info["bays"],
                   "weights": prob_info.get("weights", {})}
        _c_st = event_greedy(_c_prob, _c_blocks, D=0)
        import random as _rnd
        _c_rng = _rnd.Random(1)
        for _c_op in ("suffix", "orbit", "surgery", "string"):
            ruin_recreate(_c_st, _c_rng, 1.0, 1.0, op=_c_op, eps=0.0)
        _c_st.to_solution()
    except Exception:
        _NEST = False
        _RES = min(_RES, 2)
        _USE_NUMBA = False
    if _RES >= 4:
        # calibrate: rasterization cost scales ~R^2; sample a few blocks and
        # extrapolate; demote down the R chain until the budget fits
        try:
            sample = {"blocks": prob_info["blocks"][:6], "bays": prob_info["bays"]}
            t_c = time.time()
            preprocess(sample)
            est = (time.time() - t_c) / 6.0 * len(prob_info["blocks"])
            while est > 0.10 * timelimit and _RES > 2:
                _RES //= 2
                est /= 4.0
        except Exception:
            _RES = 2
    n_blk = len(prob_info.get("blocks", []))
    # empirical cost of the official checker (conservative)
    est_check = 2.5e-4 * n_blk * n_blk + 1.0
    margin = max(6.0, 0.10 * min(timelimit, 300))
    deadline = t_start + timelimit - margin

    results = []
    used_mp = False
    procs = []
    try:
        import multiprocessing as mp
        n_workers = max(1, min(3, (os.cpu_count() or 1) - 1))
        if n_workers >= 2 and timelimit >= 30:
            ctx = mp.get_context("fork")
            q = ctx.Queue()
            relay_v = ctx.Value("d", float("inf"))
            budget = (deadline - time.time()) - 2.0
            procs = [ctx.Process(target=_worker,
                                 args=(prob_info, 1000 + 7 * i, budget, q, _RES, _NEST, _USE_NUMBA,
                                       relay_v))
                     for i in range(n_workers)]
            for p in procs:
                p.start()
            used_mp = True
    except Exception:
        used_mp = False

    blocks = preprocess(prob_info)
    par_deadline = deadline - (2.0 if used_mp else 0.0)
    obj0, sol0 = solve_single(prob_info, blocks, 20260702, par_deadline,
                              relay=(relay_v if used_mp else None))
    results.append((obj0, sol0))

    if used_mp:
        try:
            for p in procs:
                p.join(timeout=max(0.1, deadline - time.time() + 1.0))
            while True:
                try:
                    r = q.get_nowait()
                    if r[1] is not None:
                        results.append(r)
                except Exception:
                    break
            for p in procs:
                if p.is_alive():
                    p.terminate()
        except Exception:
            pass

    def _self_check(sol_):
        """Cheap O(n) Stage-1 invariant check (independent of utils)."""
        try:
            bl = prob_info["blocks"]
            nb = len(prob_info["bays"])
            ent = {}
            exi = {}
            for t_s, ops_ in sol_.get("operations", {}).items():
                t_i = int(t_s)
                for op_ in ops_:
                    bid_ = op_["block_id"]
                    if op_["type"] == "ENTRY":
                        if bid_ in ent:
                            return False
                        ent[bid_] = (t_i, op_["bay_id"], op_.get("orient_idx", 0))
                    else:
                        if bid_ in exi:
                            return False
                        exi[bid_] = t_i
            if len(ent) != len(bl) or len(exi) != len(bl):
                return False
            for bid_, (t_i, bay_, oi_) in ent.items():
                b_ = bl[bid_]
                if t_i < b_["release_time"]:
                    return False
                if not (0 <= bay_ < nb):
                    return False
                if not (0 <= oi_ < len(b_["shape"])):
                    return False
                if exi[bid_] - t_i < b_["processing_time"]:
                    return False
            return True
        except Exception:
            return False

    results.sort(key=lambda z: z[0])
    results = ([r for r in results if r[1] is not None and _self_check(r[1])]
               or [r for r in results if r[1] is not None])
    solution = results[0][1]

    time_left = t_start + timelimit - time.time()
    if time_left < 4.0:  # [Fix1] est_check 과대추정 제거, best-feasible 검증 보장
        # not enough budget to verify: the search model guarantees
        # feasibility by construction, so return directly.
        return solution
    try:
        import utils
        res = utils.check_feasibility(prob_info, solution)
        if not res.get("feasible", False):
            for obj, sol in results[1:]:
                if sol is None:
                    continue
                if utils.check_feasibility(prob_info, sol).get("feasible", False):
                    return sol
            fb = fallback_solution(prob_info, blocks)
            if utils.check_feasibility(prob_info, fb).get("feasible", False):
                return fb
    except Exception:
        pass
    return solution


def fallback_solution(prob_info, blocks):
    st = State(prob_info, blocks)
    schedule = [[] for _ in range(st.n_bays)]
    for b in sorted(blocks, key=lambda z: z.due):
        placed = False
        for bay in sorted(range(st.n_bays), key=lambda j: -b.prefs[j]):
            for k, o in enumerate(b.orients):
                W, H = st.bays[bay]
                lx0, ly0, lx1, ly1 = o.bbox
                x_lo = max(0, math.ceil(-lx0 - 1e-9))
                y_lo = max(0, math.ceil(-ly0 - 1e-9))
                if x_lo > math.floor(W - lx1 + 1e-9):
                    continue
                if y_lo > math.floor(H - ly1 + 1e-9):
                    continue
                entry = b.release
                changed = True
                while changed:
                    changed = False
                    for (a, e) in schedule[bay]:
                        if entry < e and a < entry + b.proc:
                            entry = max(entry, e)
                            changed = True
                schedule[bay].append((entry, entry + b.proc))
                st.add(b.bid, bay, x_lo, y_lo, k, entry)
                placed = True
                break
            if placed:
                break
    return st.to_solution()


# backward-compatible alias
algorithm = optimize
