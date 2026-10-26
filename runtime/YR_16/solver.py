"""
OGC 2026 - Spatial Block Scheduling Algorithm (v4.3 / YR_7)
===========================================================
Safe disjoint-footprint model + integer-grid occupancy bitmap search.
Multi-start greedy construction, SA ruin&recreate, deterministic polish,
final exact verification with the official utils.check_feasibility.

v4 engine upgrades (backbone unchanged):
- Bit-packed uint64 occupancy grids + word-parallel numba scan kernel
  (~3-8x faster feasibility queries -> ~3x more SA iterations).
- Exact-predicate rasterization (intersects & ~touches == area>0):
  closes the 1e-8 sliver hole that could produce utils-infeasible layouts
  (deterministic failure on train prob_33), and is 3x faster via a numpy
  supercover edge band + vectorized center tests.
- Density-adaptive resolution: congested (packing-bound) instances run the
  R=4 fine grid + contact-scored recreate; light (iteration-bound)
  instances keep R=2 with the fast engine.
- Extra volume-rule (area*proc ascending) construction variants for the
  overloaded regime.
- Model-hedge mp portfolio: on congested multilayer instances one worker
  runs the 2-level nesting model (overhang interlocking); the min-of-all
  selection keeps whichever model wins per instance.
- Fluid-relaxation temporal plan (aggregate area x time capacity): global
  start-day targets feed two plan-priority construction variants in the
  multistart pool (append-only, best-of selection bounds the downside).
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
_SOFT_NEST = False
_SNEST = 0.15
_SCORED_RECREATE = 24   # >0: contact-score this many candidates in _try_place_at
_SC_KCAP = 24        # scored-recreate candidate cap (applied when packing-bound)
_ORIENT_SORT = 0     # sort orientations low-profile-first at preprocess
_ORIENT_ALL = 0      # probe all orientations (not first-fit) in _try_place_at
_OPROF = 0.0         # low-profile orientation bonus in contact scoring
_BO2 = 0             # light instances: best-of-2 half-budget restarts
_NEST_DENS = 0.55    # density threshold for the 2-level nesting model
_NEST_TL = 600       # minimum timelimit for the 2-level nesting model
_CAL_OFF = 0         # 1: skip the preprocess-cost R demotion (experiments)
_FLUID = 1           # fluid-relaxation plan construction variants
_RESCUE = 0          # batch deadline-rescue operator
_BACKWARD = 0        # deadline-anchored backward construction variant
_COMPACT = 0         # global left-shift compaction finisher
_GUARD = 0           # capacity-guard construction variants
_ADMIT_VAR = 0       # free-admission variants; dormant
_CMPT = 1            # allow the long-limit compact() gate
_BSIM_G = 1.5        # exit-similarity bonus, mid-band strip class
_FLRUIN = 0          # fluid-plan-guided ruin; dormant
_WINOP = 0           # interior window-rebuild op; dormant
_WINOP_N = 300       # window-op n gate
_PSCALE = 1          # polish candidate-cap scale (large-n experiment)
_KCAP_FORCE = 0      # experiment: hard override for _SCORED_RECREATE
_LOTTO = 1           # wild worker track (random config per run)
_ANCH2 = 1           # hi-band (dens>=0.58, n>=200) second anchor worker
_P39D = 1            # w1-heavy p5band: retarget dead slots to R4+NEST
_TRB = 0             # anchored tardy-rebuild finisher (experiment)
_KLV = 1             # allow the K-level multilayer model gate
_KMAX = 4            # K-level cap (higher layers collapse into top)
_KLVL = 0            # K-level model active (set per-run in optimize)
_EGT = 1             # allow the P4-band endgame-on-tardy gate
_EGT_D = 0.48        # endgame-on-tardy density upper bound
_EG_TARDY = 0        # endgame on tardy states (set per-run, P4 band)
_P5FLIP = 1          # P5-band 2-layer all-R4 flip (prob_37 class)
_P4FLIP = 0          # P4-band R4-main flip; rejected, dormant
_XNEST = 0           # exit-extension nesting finisher; dormant
_NEST_DBG = bool(os.environ.get("OGC_NEST_DEBUG"))
_NSTAT = [0, 0, 0, 0, 0]   # tries, relax-hits, resolved, ext-fail, wins
_FORCE_RES = 0       # experiment hook: override resolution tier when >0
_TFITS_NEAR = 4      # dense-scan window in the entry-time search
_TFITS_STEP = 3      # coarse step after the dense window
_MS_FRAC = 0.30      # multistart share of the SA budget
_RESV_SCALE = 1.0    # finisher time-reserve scale
_SBOOST = 1.6        # ruin size boost cap
_REANCH = 1.0        # re-anchor threshold scale
_USE_NUMBA = False
try:
    from numba import njit as _njit

    @_njit(cache=False, fastmath=False)
    def _scan_pk(occ, occu, msh0, msh1, wms, use2, r_base, nrow,
                 c_base, ncol, R, mh, log2r, out_r, out_c, limit):
        """Bit-packed feasibility scan.

        occ/occu : (Hc, Ww) uint64 packed occupancy windows (base / upper)
        msh0/msh1: (P, mh, Wmax) uint64 pre-shifted mask words
        wms      : (P,) int64 valid word count per shift slot
        Candidate (jr, k) -> cells row r_base + R*jr, col c_base + R*k.
        Returns count; row-major (y asc, x asc) order like the legacy scan.
        """
        n = 0
        for jr in range(nrow):
            rr = r_base + R * jr
            for k in range(ncol):
                cc = c_base + R * k
                q = cc >> 6
                si = (cc & 63) >> log2r
                wm = wms[si]
                ok = True
                for i in range(mh):
                    ri = rr + i
                    for j in range(wm):
                        if (msh0[si, i, j] & occ[ri, q + j]) != np.uint64(0):
                            ok = False
                            break
                    if not ok:
                        break
                if ok and use2:
                    for i in range(mh):
                        ri = rr + i
                        for j in range(wm):
                            if (msh1[si, i, j] & occu[ri, q + j]) != np.uint64(0):
                                ok = False
                                break
                        if not ok:
                            break
                if ok:
                    out_r[n] = jr
                    out_c[n] = k
                    n += 1
                    if n >= limit:
                        return n
        return n

    @_njit(cache=False, fastmath=False)
    def _contact_pk(occ, xs, ys, br, bc, R, oy, ox, Hc, Wc, out):
        """Count occupied-or-wall border cells for each candidate position."""
        nb = br.shape[0]
        one = np.uint64(1)
        for t in range(xs.shape[0]):
            rb = R * ys[t] + oy
            cb = R * xs[t] + ox
            cnt = 0
            for u in range(nb):
                r = rb + br[u]
                c = cb + bc[u]
                if r < 0 or r >= Hc or c < 0 or c >= Wc:
                    cnt += 1
                elif (occ[r, c >> 6] >> np.uint64(c & 63)) & one:
                    cnt += 1
            out[t] = cnt
        return 0

    @_njit(cache=False, fastmath=False)
    def _scan_pk_k(occs, mshL, wms, nlv, r_base, nrow, c_base, ncol,
                   R, mh, log2r, out_r, out_c, limit):
        """K-level bit-packed feasibility scan.

        occs: (K, Hc, Ww) per-level combined occupancy (S|U|M)
        mshL: (L, P, mh, Wmax) pre-shifted masks per level
        """
        n = 0
        for jr in range(nrow):
            rr = r_base + R * jr
            for k in range(ncol):
                cc = c_base + R * k
                q = cc >> 6
                si = (cc & 63) >> log2r
                wm = wms[si]
                ok = True
                for h in range(nlv):
                    for i in range(mh):
                        ri = rr + i
                        for j in range(wm):
                            if (mshL[h, si, i, j] & occs[h, ri, q + j]) != np.uint64(0):
                                ok = False
                                break
                        if not ok:
                            break
                    if not ok:
                        break
                if ok:
                    out_r[n] = jr
                    out_c[n] = k
                    n += 1
                    if n >= limit:
                        return n
        return n

    _HAS_NUMBA = True
except Exception:
    _HAS_NUMBA = False


def _pack_rows(mask):
    """Pack a (h, w) bool mask into (h, ceil(w/64)) uint64 rows (little bit order)."""
    h, w = mask.shape
    wpad = ((w + 63) // 64) * 64
    if wpad != w:
        m = np.zeros((h, wpad), dtype=bool)
        m[:, :w] = mask
    else:
        m = np.ascontiguousarray(mask)
    return np.packbits(m, axis=1, bitorder="little").view(np.uint64)


def _unpack_rows(words, ncells):
    """Inverse of _pack_rows: (h, Ww) uint64 -> (h, ncells) bool."""
    u8 = np.ascontiguousarray(words).view(np.uint8)
    return np.unpackbits(u8, axis=1, bitorder="little")[:, :ncells].astype(bool)


def _shift_pack(base, s, ncells):
    """Shift packed rows left by s bits (cells), returning enough words."""
    h, w0 = base.shape
    out = np.zeros((h, w0 + 1), dtype=np.uint64)
    if s == 0:
        out[:, :w0] = base
    else:
        np.left_shift(base, np.uint64(s), out=out[:, :w0])
        out[:, 1:w0 + 1] |= np.right_shift(base, np.uint64(64 - s))
    wm = (s + ncells + 63) >> 6
    return np.ascontiguousarray(out[:, :wm])


def _ensure_packed(o):
    """Lazily build per-orientation pre-shifted packed masks for current _RES."""
    if o.msh0 is not None:
        return
    R = _RES
    log2r = R.bit_length() - 1
    P = 64 >> log2r
    mh, mw = o.mask.shape
    b0 = _pack_rows(o.mask0)
    b1 = _pack_rows(o.mask1)
    r0 = (o.ox % 64) % R
    shifts = [(R * m + r0) & 63 for m in range(P)]
    wms = np.array([(s + mw + 63) >> 6 for s in shifts], dtype=np.int64)
    wmax = int(wms.max())
    msh0 = np.zeros((P, mh, wmax), dtype=np.uint64)
    msh1 = np.zeros((P, mh, wmax), dtype=np.uint64)
    for m, s in enumerate(shifts):
        w = int(wms[m])
        msh0[m, :, :w] = _shift_pack(b0, s, mw)
        msh1[m, :, :w] = _shift_pack(b1, s, mw)
    o.msh0 = msh0
    o.msh1 = msh1
    o.wms = wms
    o.log2r = log2r
    if o.mlv is not None:
        L = len(o.mlv)
        mshL = np.zeros((L, P, mh, wmax), dtype=np.uint64)
        for h in range(L):
            if not o.mlv[h].any():
                continue
            bh = _pack_rows(o.mlv[h])
            for m, s in enumerate(shifts):
                w = int(wms[m])
                mshL[h, m, :, :w] = _shift_pack(bh, s, mw)
        o.mshL = mshL
        o.lvc = np.array([int(m.sum()) for m in o.mlv], dtype=np.int64)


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
                 "border", "soft_nest",
                 "cells", "cells0", "cells1",
                 "msh0", "msh1", "wms", "log2r", "brr", "brc",
                 "mlv", "mshL", "lvc")

    def __init__(self, mask, mask0, mask1, ox, oy, bbox, area,
                 soft_nest=0.0):
        self.mask = mask      # union (for contact heuristic)
        self.mask0 = mask0    # base level (layer 0)
        self.mask1 = mask1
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
        self.brr = np.ascontiguousarray(rr - 1, dtype=np.int64)
        self.brc = np.ascontiguousarray(cc - 1, dtype=np.int64)
        self.soft_nest = float(soft_nest)
        self.cells = int(mask.sum())
        self.cells0 = int(mask0.sum())
        self.cells1 = int(mask1.sum())
        self.msh0 = None
        self.msh1 = None
        self.wms = None
        self.log2r = 0
        self.mlv = None
        self.mshL = None      # K-mode: (L, P, mh, Wmax) packed masks
        self.lvc = None       # K-mode: per-level cell counts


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
    R = float(_RES)
    lx0, ly0, lx1, ly1 = bbox
    ox = math.floor(R * lx0 + 1e-9)
    oy = math.floor(R * ly0 + 1e-9)
    w = max(math.ceil(R * lx1 - 1e-9) - ox, 1)
    h = max(math.ceil(R * ly1 - 1e-9) - oy, 1)
    try:
        eb = np.zeros((h + 2, w + 2), dtype=bool)   # +1 halo each side
        geoms = getattr(poly, "geoms", [poly])
        for g in geoms:
            rings = [g.exterior] + list(g.interiors)
            for ring in rings:
                cs = np.asarray(ring.coords)
                cx = cs[:, 0] * R - ox
                cy = cs[:, 1] * R - oy
                for i in range(len(cs) - 1):
                    x1, y1, x2, y2 = cx[i], cy[i], cx[i + 1], cy[i + 1]
                    n = max(2, int(4.0 * max(abs(x2 - x1), abs(y2 - y1))) + 2)
                    ts = np.linspace(0.0, 1.0, n)
                    px = np.clip((x1 + (x2 - x1) * ts).astype(np.int64), -1, w)
                    py = np.clip((y1 + (y2 - y1) * ts).astype(np.int64), -1, h)
                    eb[py + 1, px + 1] = True
        d = eb.copy()
        d[1:, :] |= eb[:-1, :]
        d[:-1, :] |= eb[1:, :]
        d[:, 1:] |= eb[:, :-1]
        d[:, :-1] |= eb[:, 1:]
        d[1:, 1:] |= eb[:-1, :-1]
        d[1:, :-1] |= eb[:-1, 1:]
        d[:-1, 1:] |= eb[1:, :-1]
        d[:-1, :-1] |= eb[1:, 1:]
        edge = d[1:-1, 1:-1]
        out = np.zeros((h, w), dtype=bool)
        ney, nex = np.nonzero(~edge)
        if len(nex):
            cxs = (nex + ox + 0.5) / R
            cys = (ney + oy + 0.5) / R
            shapely.prepare(poly)
            out[ney, nex] = shapely.contains_xy(poly, cxs, cys)
        eey, eex = np.nonzero(edge)
        if len(eex):
            bx = (eex + ox) / R
            by = (eey + oy) / R
            cells = shapely.box(bx, by, bx + 1.0 / R, by + 1.0 / R)
            shapely.prepare(poly)
            hit = shapely.intersects(poly, cells) & ~shapely.touches(poly, cells)
            out[eey, eex] = hit
    except Exception:
        xs = (np.arange(w) + ox) / R
        ys = (np.arange(h) + oy) / R
        gx, gy = np.meshgrid(xs, ys)
        cells = shapely.box(gx.ravel(), gy.ravel(),
                            gx.ravel() + 1.0 / R, gy.ravel() + 1.0 / R)
        inter = shapely.area(shapely.intersection(cells, poly))
        out = (inter > 1e-8).reshape(h, w)
    return out, ox, oy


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
            soft_nest = 0.0
            if len(polys) > 1:
                stack_area = sum(float(p.area) for p in polys)
                soft_nest = max(0.0, stack_area - float(u.area)) / max(stack_area, 1e-9)
            if _NEST and _KLVL and len(polys) > 1:
                lay_polys = [_layer_poly(l) for l in shp["layers"]]
                L = min(len(lay_polys), _KMAX)
                grp = [[] for _ in range(L)]
                for hh, lp in enumerate(lay_polys):
                    if lp is not None and not lp.is_empty:
                        grp[min(hh, L - 1)].append(lp)
                mlv = []
                m0 = ox = oy = None
                for hh in range(L):
                    if not grp[hh]:
                        mlv.append(None)
                        continue
                    gu = shapely.unary_union(grp[hh])
                    mh_, ox2, oy2 = _rasterize(gu, u.bounds)
                    if m0 is None:
                        ox, oy = ox2, oy2
                    mlv.append(mh_)
                shp0 = next(m.shape for m in mlv if m is not None)
                for hh in range(L):
                    if mlv[hh] is None:
                        mlv[hh] = np.zeros(shp0, dtype=bool)
                    elif mlv[hh].shape != shp0:
                        mm = np.zeros(shp0, dtype=bool)
                        s0 = min(mlv[hh].shape[0], shp0[0])
                        s1 = min(mlv[hh].shape[1], shp0[1])
                        mm[:s0, :s1] |= mlv[hh][:s0, :s1]
                        mlv[hh] = mm
                m0 = mlv[0]
                m1 = np.zeros_like(m0)
                for hh in range(1, L):
                    m1 |= mlv[hh]
                mask = m0 | m1
            elif _NEST and len(polys) > 1:
                base = polys[0]
                m0, ox, oy = _rasterize(base, u.bounds)
                up = shapely.unary_union(polys[1:])
                m1, _, _ = _rasterize(up, u.bounds)
                if m1.shape != m0.shape:
                    mm = np.zeros_like(m0)
                    mm[:m1.shape[0], :m1.shape[1]] |= m1[:m0.shape[0], :m0.shape[1]]
                    m1 = mm
                mask = m0 | m1
                mlv = None
            else:
                mask, ox, oy = _rasterize(u, u.bounds)
                m0 = mask
                m1 = np.zeros_like(mask)
                mlv = None
            key = (ox, oy, mask.shape, mask.tobytes(), m0.tobytes())
            if key in seen:
                continue
            seen[key] = oi
            _o = OrientInfo(mask, m0, m1, ox, oy, u.bounds,
                            float(u.area), soft_nest=soft_nest)
            if _NEST and _KLVL:
                _o.mlv = mlv if mlv is not None else [m0]
            bi.orients.append(_o)
            bi.orient_ids.append(oi)
        if bi.orients and _ORIENT_SORT:
            order = sorted(range(len(bi.orients)),
                           key=lambda k: (bi.orients[k].mask.shape[0],
                                          bi.orients[k].cells0,
                                          bi.orient_ids[k]))
            bi.orients = [bi.orients[k] for k in order]
            bi.orient_ids = [bi.orient_ids[k] for k in order]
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
        self.log2r = R.bit_length() - 1
        self.usek = any(o.mlv is not None
                        for b in blocks for o in b.orients)
        self.K = (max((len(o.mlv) for b in blocks for o in b.orients
                       if o.mlv is not None), default=1) if self.usek else 0)
        self.use2 = (not self.usek) and any(o.cells1
                                            for b in blocks for o in b.orients)
        self.ww = [(R * w + 63) >> 6 for (w, h) in self.bays]
        self.g0 = [np.zeros((self.T, R * h, self.ww[j]), dtype=np.uint64)
                   for j, (w, h) in enumerate(self.bays)]
        if self.usek:
            self.gL = [[self.g0[j]] +
                       [np.zeros((self.T, R * h, self.ww[j]), dtype=np.uint64)
                        for _ in range(1, self.K)]
                       for j, (w, h) in enumerate(self.bays)]
            self.gbL = [[np.zeros((self.T, R * h, self.ww[j]), dtype=np.uint64)
                         for _ in range(self.K)]
                        for j, (w, h) in enumerate(self.bays)]
            self.g1 = self.gb = None
        elif self.use2:
            self.g1 = [np.zeros((self.T, R * h, self.ww[j]), dtype=np.uint64)
                       for j, (w, h) in enumerate(self.bays)]
            self.gb = [np.zeros((self.T, R * h, self.ww[j]), dtype=np.uint64)
                       for j, (w, h) in enumerate(self.bays)]
            self.gL = self.gbL = None
            self.g1 = self.g1
        else:
            self.g1 = self.gb = None
            self.gL = self.gbL = None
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
        self._occ_ver = [0] * self.n_bays
        self._occ_cache = {}
        horizon = max(b.due for b in blocks)
        cap = sum(w * h for (w, h) in self.bays) * max(horizon, 1)
        dem = sum(min(o.area for o in b.orients) * b.proc for b in blocks)
        rho = dem / max(cap, 1)
        self.congested = rho > 0.55
        procs = sorted(b.proc for b in blocks)
        med_proc = procs[len(procs) // 2]
        self.res_look = max(3, int(0.2 * med_proc))
        w_ratio = self.w1 / max(self.w3, 1)
        self.affinity = None
        if rho < 0.28 and med_proc < 10:
            self.typ = "A"
        elif rho > 0.48:
            self.typ = "B1"
        elif w_ratio < 15:
            self.typ = "B3"
        else:
            self.typ = "B2"
        self.has_multilayer = any(o.soft_nest > 1e-6
                                  for b in blocks for o in b.orients)
        self.use_soft_nest = (
            bool(_SOFT_NEST)
            and not _NEST
            and not self.tight_pref_skew
            and self.has_multilayer
            and self.typ in ("B1", "B2")
            and (self.congested or tight_lt5 >= 0.70)
        )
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
        ngrid = (2 * self.K) if self.usek else (3 if self.use2 else 1)
        proj = sum(newT * (self.R * h) * self.ww[j] * 8 * ngrid
                   for j, (w, h) in enumerate(self.bays))
        if proj > 3.0e9:
            raise MemoryError("occupancy horizon too large")
        if self.usek:
            for j in range(self.n_bays):
                w, h = self.bays[j]
                for hh in range(self.K):
                    for coll in (self.gL, self.gbL):
                        old_g = coll[j][hh]
                        g = np.zeros((newT, self.R * h, self.ww[j]),
                                     dtype=np.uint64)
                        g[:self.T] = old_g
                        coll[j][hh] = g
                self.g0[j] = self.gL[j][0]
                fr = np.full(newT, self.R * self.R * w * h, dtype=np.int32)
                fr[:self.T] = self.free[j]
                self.free[j] = fr
            self.T = newT
            return
        names = ("g0", "g1", "gb") if self.use2 else ("g0",)
        for j in range(self.n_bays):
            w, h = self.bays[j]
            for name in names:
                old_g = getattr(self, name)[j]
                g = np.zeros((newT, self.R * h, self.ww[j]), dtype=np.uint64)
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

    def add(self, bid, bay, x, y, opos, entry, ex=None):
        b = self.blocks[bid]
        o = b.orients[opos]
        if ex is None:
            ex = entry + b.proc
        self.ensure_T(ex)
        self._occ_ver[bay] += 1
        _ensure_packed(o)
        mh = o.mask.shape[0]
        r0, c0 = self.R * y + o.oy, self.R * x + o.ox
        q0 = c0 >> 6
        si = (c0 & 63) >> self.log2r
        wm = int(o.wms[si])
        m0 = o.msh0[si, :, :wm]
        if self.usek:
            for hh in range(len(o.lvc)):
                if o.lvc[hh] == 0:
                    continue
                mL = o.mshL[hh, si, :, :wm]
                self.gL[bay][hh][entry:ex, r0:r0 + mh, q0:q0 + wm] |= mL
                self.gbL[bay][hh][entry, r0:r0 + mh, q0:q0 + wm] |= mL
                self.gbL[bay][hh][ex - 1, r0:r0 + mh, q0:q0 + wm] |= mL
        else:
            self.g0[bay][entry:ex, r0:r0 + mh, q0:q0 + wm] |= m0
            if self.use2:
                if o.cells1:
                    self.g1[bay][entry:ex, r0:r0 + mh, q0:q0 + wm] |= o.msh1[si, :, :wm]
                self.gb[bay][entry, r0:r0 + mh, q0:q0 + wm] |= m0
                self.gb[bay][ex - 1, r0:r0 + mh, q0:q0 + wm] |= m0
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
        self._occ_ver[bay] += 1
        o = b.orients[opos]
        _ensure_packed(o)
        mh = o.mask.shape[0]
        r0, c0 = self.R * y + o.oy, self.R * x + o.ox
        q0 = c0 >> 6
        si = (c0 & 63) >> self.log2r
        wm = int(o.wms[si])
        nm0 = ~o.msh0[si, :, :wm]
        if self.usek:
            for hh in range(len(o.lvc)):
                if o.lvc[hh] == 0:
                    continue
                nmL = ~o.mshL[hh, si, :, :wm]
                self.gL[bay][hh][entry:ex, r0:r0 + mh, q0:q0 + wm] &= nmL
                self.gbL[bay][hh][entry, r0:r0 + mh, q0:q0 + wm] &= nmL
                self.gbL[bay][hh][ex - 1, r0:r0 + mh, q0:q0 + wm] &= nmL
        else:
            self.g0[bay][entry:ex, r0:r0 + mh, q0:q0 + wm] &= nm0
            if self.use2:
                if o.cells1:
                    self.g1[bay][entry:ex, r0:r0 + mh, q0:q0 + wm] &= ~o.msh1[si, :, :wm]
                self.gb[bay][entry, r0:r0 + mh, q0:q0 + wm] &= nm0
                self.gb[bay][ex - 1, r0:r0 + mh, q0:q0 + wm] &= nm0
        self.free[bay][entry:ex] += o.cells0
        self.loads[bay] -= b.workload
        self.dem_loads[bay] -= b.footday
        self.tard_sum -= max(0, ex - b.due)
        self.pref_sum -= b.smax - b.prefs[bay]
        self.entry_sum -= entry
        i = bisect.bisect_left(self.exits[bay], ex)
        self.exits[bay].pop(i)
        return (bay, x, y, opos, entry, ex)

    def _m0_clear(self, occ, o, r0, c0):
        """True when o's base mask at packed row/col (r0, c0) is disjoint
        from the packed 2-D occupancy `occ`."""
        _ensure_packed(o)
        mh = o.mask.shape[0]
        q0 = c0 >> 6
        si = (c0 & 63) >> self.log2r
        wm = int(o.wms[si])
        return not bool(np.any(occ[r0:r0 + mh, q0:q0 + wm]
                               & o.msh0[si, :, :wm]))

    def can_set_exit(self, bid, new_ex):
        """Feasibility of moving bid's exit day (delayed-exit nesting)."""
        b = self.blocks[bid]
        bay, x, y, opos, entry, ex = self.place[bid]
        if self.usek:
            return False
        if new_ex == ex:
            return True
        if new_ex < entry + b.proc:
            return False
        o = b.orients[opos]
        r0, c0 = self.R * y + o.oy, self.R * x + o.ox
        self.ensure_T(new_ex)
        if new_ex < ex:
            if self.use2:
                return self._m0_clear(self.g1[bay][new_ex - 1], o, r0, c0)
            return True
        occ = np.bitwise_or.reduce(self.g0[bay][ex:new_ex], axis=0)
        if self.use2:
            occ = occ | self.g1[bay][new_ex - 1]
        if not self._m0_clear(occ, o, r0, c0):
            return False
        if self.use2 and o.cells1:
            occ_u = (np.bitwise_or.reduce(self.g1[bay][ex:new_ex], axis=0)
                     | np.bitwise_or.reduce(self.gb[bay][ex:new_ex], axis=0))
            mh = o.mask.shape[0]
            q0 = c0 >> 6
            si = (c0 & 63) >> self.log2r
            wm = int(o.wms[si])
            if bool(np.any(occ_u[r0:r0 + mh, q0:q0 + wm]
                           & o.msh1[si, :, :wm])):
                return False
        return True

    def set_exit(self, bid, new_ex):
        """Move bid's exit day; caller checks can_set_exit first."""
        b = self.blocks[bid]
        bay, x, y, opos, entry, ex = self.place[bid]
        if new_ex == ex:
            return
        self.ensure_T(new_ex)
        self._occ_ver[bay] += 1
        o = b.orients[opos]
        _ensure_packed(o)
        mh = o.mask.shape[0]
        r0, c0 = self.R * y + o.oy, self.R * x + o.ox
        q0 = c0 >> 6
        si = (c0 & 63) >> self.log2r
        wm = int(o.wms[si])
        m0 = o.msh0[si, :, :wm]
        if new_ex > ex:
            self.g0[bay][ex:new_ex, r0:r0 + mh, q0:q0 + wm] |= m0
            if self.use2 and o.cells1:
                self.g1[bay][ex:new_ex, r0:r0 + mh, q0:q0 + wm] |= \
                    o.msh1[si, :, :wm]
            self.free[bay][ex:new_ex] -= o.cells0
        else:
            self.g0[bay][new_ex:ex, r0:r0 + mh, q0:q0 + wm] &= ~m0
            if self.use2 and o.cells1:
                self.g1[bay][new_ex:ex, r0:r0 + mh, q0:q0 + wm] &= \
                    ~o.msh1[si, :, :wm]
            self.free[bay][new_ex:ex] += o.cells0
        if self.use2:
            if ex - 1 > entry:
                self.gb[bay][ex - 1, r0:r0 + mh, q0:q0 + wm] &= ~m0
            if new_ex - 1 > entry:
                self.gb[bay][new_ex - 1, r0:r0 + mh, q0:q0 + wm] |= m0
        self.tard_sum += max(0, new_ex - b.due) - max(0, ex - b.due)
        i = bisect.bisect_left(self.exits[bay], ex)
        self.exits[bay].pop(i)
        bisect.insort(self.exits[bay], new_ex)
        self.place[bid] = (bay, x, y, opos, entry, new_ex)

    def occ_window_k(self, bay, entry, ex):
        """K-level occupancy (K,Hc,Ww): occ[h] = S_h | U_h | M_h."""
        key = ("k", bay, entry, ex, self._occ_ver[bay])
        occs = self._occ_cache.get(key)
        if occs is None:
            K = self.K
            gl = self.gL[bay]
            gb = self.gbL[bay]
            S = [np.bitwise_or.reduce(gl[h][entry:ex], axis=0)
                 for h in range(K)]
            Bm = [np.bitwise_or.reduce(gb[h][entry:ex], axis=0)
                  for h in range(K)]
            occs = np.empty((K,) + S[0].shape, dtype=np.uint64)
            hi = np.zeros_like(S[0])          # OR of levels > h at bounds
            lo = np.zeros_like(S[0])          # OR of marks   < h
            for h in range(K - 1, -1, -1):
                occs[h] = S[h] | hi
                hi = hi | gl[h][entry] | gl[h][ex - 1]
            for h in range(K):
                occs[h] = occs[h] | lo
                lo = lo | Bm[h]
            if len(self._occ_cache) > 192:
                self._occ_cache.clear()
            self._occ_cache[key] = occs
        return occs

    def occ_window(self, bay, entry, ex):
        """Packed (Hc, Ww) OR-window of base occupancy over [entry, ex)."""
        okey = (bay, entry, ex, self._occ_ver[bay])
        occ_b = self._occ_cache.get(okey)
        if occ_b is None:
            occ_b = np.bitwise_or.reduce(self.g0[bay][entry:ex], axis=0)
            if self.use2:
                occ_b = occ_b | self.g1[bay][entry] | self.g1[bay][ex - 1]
            if len(self._occ_cache) > 192:
                self._occ_cache.clear()
            self._occ_cache[okey] = occ_b
        return occ_b

    def occ_window_u(self, bay, entry, ex):
        ukey = ("u", bay, entry, ex, self._occ_ver[bay])
        occ_u = self._occ_cache.get(ukey)
        if occ_u is None:
            occ_u = (np.bitwise_or.reduce(self.g1[bay][entry:ex], axis=0)
                     | np.bitwise_or.reduce(self.gb[bay][entry:ex], axis=0))
            if len(self._occ_cache) > 192:
                self._occ_cache.clear()
            self._occ_cache[ukey] = occ_u
        return occ_u

    def feasible_positions(self, bay, o, entry, ex, limit=0):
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
        R = self.R
        Hc, Wc = R * H, R * W
        r_base = R * y_lo + o.oy
        c_base = R * x_lo + o.ox
        if r_base < 0 or c_base < 0:
            return None
        nrow = min(y_hi - y_lo, (Hc - mh - r_base) // R) + 1
        ncol = min(x_hi - x_lo, (Wc - mw - c_base) // R) + 1
        if nrow <= 0 or ncol <= 0:
            return None
        if self.usek:
            occs = self.occ_window_k(bay, entry, ex)
            _ensure_packed(o)
            nlv = int(o.mshL.shape[0])
            nmax = nrow * ncol
            cap = nmax if limit <= 0 else min(nmax, limit)
            out_r = np.empty(cap, dtype=np.int64)
            out_c = np.empty(cap, dtype=np.int64)
            if _USE_NUMBA:
                n = _scan_pk_k(occs, o.mshL, o.wms, nlv,
                               r_base, nrow, c_base, ncol, R, mh, o.log2r,
                               out_r, out_c, cap)
                if n == 0:
                    return None
                return x_lo + out_c[:n], y_lo + out_r[:n]
            conf = None
            for hh in range(nlv):
                if int(o.lvc[hh]) == 0:
                    continue
                full = _unpack_rows(occs[hh], Wc)
                sub = full[r_base:r_base + (nrow - 1) * R + mh,
                           c_base:c_base + (ncol - 1) * R + mw]
                win = np.lib.stride_tricks.sliding_window_view(
                    sub, (mh, mw))[::R, ::R]
                ch = (win & o.mlv[hh]).any(axis=(2, 3))
                conf = ch if conf is None else (conf | ch)
            free = ~conf if conf is not None else np.ones((nrow, ncol), bool)
            if not free.any():
                return None
            rows, cols = np.nonzero(free)
            if limit > 0 and len(rows) > limit:
                rows = rows[:limit]
                cols = cols[:limit]
            return x_lo + cols, y_lo + rows
        occ_b = self.occ_window(bay, entry, ex)
        use2 = bool(o.cells1)
        occ_u = self.occ_window_u(bay, entry, ex) if use2 else occ_b
        if _USE_NUMBA:
            _ensure_packed(o)
            nmax = nrow * ncol
            cap = nmax if limit <= 0 else min(nmax, limit)
            out_r = np.empty(cap, dtype=np.int64)
            out_c = np.empty(cap, dtype=np.int64)
            n = _scan_pk(occ_b, occ_u, o.msh0, o.msh1, o.wms, use2,
                         r_base, nrow, c_base, ncol, R, mh, o.log2r,
                         out_r, out_c, cap)
            if n == 0:
                return None
            xs = x_lo + out_c[:n]
            ys = y_lo + out_r[:n]
            return xs, ys
        occb_full = _unpack_rows(occ_b, Wc)
        sub = occb_full[r_base:r_base + (nrow - 1) * R + mh,
                        c_base:c_base + (ncol - 1) * R + mw]
        win = np.lib.stride_tricks.sliding_window_view(sub, (mh, mw))[::R, ::R]
        conf = (win & o.mask0).any(axis=(2, 3))
        if use2:
            occu_full = _unpack_rows(occ_u, Wc)
            sub_u = occu_full[r_base:r_base + (nrow - 1) * R + mh,
                              c_base:c_base + (ncol - 1) * R + mw]
            win_u = np.lib.stride_tricks.sliding_window_view(sub_u, (mh, mw))[::R, ::R]
            conf = conf | (win_u & o.mask1).any(axis=(2, 3))
        free = ~conf
        if not free.any():
            return None
        rows, cols = np.nonzero(free)   # row-major == (y, x) order
        if limit > 0 and len(rows) > limit:
            rows = rows[:limit]
            cols = cols[:limit]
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
                if self.feasible_positions(bay, po, t, t + b.proc,
                                           limit=1) is not None:
                    return True
                for k2, o2 in enumerate(b.orients):
                    if k2 == b.proxy:
                        continue
                    if self.feasible_positions(bay, o2, t, t + b.proc,
                                               limit=1) is not None:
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
                i += 1 if i < _TFITS_NEAR else _TFITS_STEP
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
                combined = np.bitwise_or.reduce(self.g0[bay][t:t + b.proc], axis=0)
                if self.usek:
                    for hh in range(1, self.K):
                        combined = combined | np.bitwise_or.reduce(
                            self.gL[bay][hh][t:t + b.proc], axis=0)
                elif self.use2:
                    combined = combined | np.bitwise_or.reduce(
                        self.g1[bay][t:t + b.proc], axis=0)
                comb_bool = None
                sim = None
                if _BSIM > 0:
                    sim = np.zeros((H2, W2), dtype=bool)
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
                    res = self.feasible_positions(bay, o, t, t + b.proc,
                                                  limit=_CAP)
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
                        xv = np.ascontiguousarray(xs[sel], dtype=np.int64)
                        yv = np.ascontiguousarray(ys[sel], dtype=np.int64)
                        nb = max(len(o.brr), 1)
                        if _USE_NUMBA and sim is None:
                            contact = np.empty(len(xv), dtype=np.int64)
                            _contact_pk(combined, xv, yv, o.brr, o.brc,
                                        self.R, o.oy, o.ox, H2, W2, contact)
                        else:
                            if comb_bool is None:
                                comb_bool = _unpack_rows(combined, W2)
                            br, bc = o.border
                            ir = self.R * yv[:, None] + o.oy + br[None, :]
                            ic = self.R * xv[:, None] + o.ox + bc[None, :]
                            wall = (ir < 0) | (ir >= H2) | (ic < 0) | (ic >= W2)
                            irc = np.clip(ir, 0, H2 - 1)
                            icc = np.clip(ic, 0, W2 - 1)
                            contact = (comb_bool[irc, icc] | wall).sum(axis=1)
                        cfrac = contact / nb
                        score = yv - _BETA * cfrac + 1e-3 * xv
                        if _OPROF > 0:
                            score = score + _OPROF * (o.mask.shape[0] / self.R)
                        if self.use_soft_nest and o.soft_nest > 0.0:
                            score = score - _SNEST * o.soft_nest * cfrac
                        if sim is not None:
                            csim = (sim[irc, icc] | wall).sum(axis=1) / nb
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
                    res = self.feasible_positions(bay, o, t, t + b.proc,
                                                  limit=1)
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
    kcap = _SCORED_RECREATE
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
        if kcap > 0 and _USE_NUMBA:
            W, H = st.bays[bay]
            H2, W2 = st.R * H, st.R * W
            loc = None
            combined = None
            for k, o in enumerate(b.orients):
                res = st.feasible_positions(bay, o, t, t + b.proc, limit=kcap)
                if res is None:
                    continue
                if combined is None:
                    combined = np.bitwise_or.reduce(
                        st.g0[bay][t:t + b.proc], axis=0)
                    if st.use2:
                        combined = combined | np.bitwise_or.reduce(
                            st.g1[bay][t:t + b.proc], axis=0)
                xv = np.ascontiguousarray(res[0], dtype=np.int64)
                yv = np.ascontiguousarray(res[1], dtype=np.int64)
                contact = np.empty(len(xv), dtype=np.int64)
                _contact_pk(combined, xv, yv, o.brr, o.brc,
                            st.R, o.oy, o.ox, H2, W2, contact)
                cfrac = contact / max(len(o.brr), 1)
                score = yv - _BETA * cfrac + 1e-3 * xv
                if _OPROF > 0:
                    score = score + _OPROF * (o.mask.shape[0] / st.R)
                i = int(np.argmin(score))
                cand = (float(score[i]), int(yv[i]), int(xv[i]), k)
                if loc is None or cand[0] < loc[0]:
                    loc = cand
            if loc is not None:
                sc = base + 1e-9 * loc[1]
                if sc < best_sc:
                    best_sc = sc
                    best = (bay, loc[2], loc[1], loc[3])
            continue
        if _ORIENT_ALL:
            loc2 = None
            for k, o in enumerate(b.orients):
                res = st.feasible_positions(bay, o, t, t + b.proc, limit=1)
                if res is None:
                    continue
                x0, y0 = int(res[0][0]), int(res[1][0])
                if loc2 is None or (y0, x0) < (loc2[0], loc2[1]):
                    loc2 = (y0, x0, k)
            if loc2 is not None:
                sc = base + 1e-9 * loc2[0]
                if sc < best_sc:
                    best_sc = sc
                    best = (bay, loc2[1], loc2[0], loc2[2])
            continue
        for k, o in enumerate(b.orients):
            res = st.feasible_positions(bay, o, t, t + b.proc, limit=1)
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


def fluid_targets(blocks, bays, eff=0.80, edd_mix=0.5):
    """Global temporal plan from the fluid (area x time) relaxation.

    Geometry is relaxed to an aggregate capacity of eff * sum(bay areas)
    per day.  Blocks are scheduled in EDD order at the earliest day whose
    whole processing window has fluid capacity left.  The resulting start
    days are lower-bound-flavoured targets: a block whose target is far in
    the future should NOT grab scarce space now, even if it is available.

    Returns a list target[i] = fluid start day of block i.
    """
    cap = eff * sum(w * h for (w, h) in bays)
    n = len(blocks)
    order = sorted(range(n), key=lambda i: (blocks[i].due,
                                            blocks[i].orients[0].area
                                            * blocks[i].proc))
    horizon = max(b.due for b in blocks) + max(b.proc for b in blocks)
    used = [0.0] * (4 * horizon + 64)
    targets = [0] * n
    for i in order:
        b = blocks[i]
        a = min(o.area for o in b.orients)
        if a > cap:
            targets[i] = b.release
            continue
        s = b.release
        limit = len(used) - b.proc - 1
        while s < limit:
            ok = True
            for t in range(s, s + b.proc):
                if used[t] + a > cap:
                    s = t + 1
                    ok = False
                    break
            if ok:
                break
        for t in range(s, min(s + b.proc, len(used))):
            used[t] += a
        targets[i] = s
    return targets


def event_greedy(prob_info, blocks, D=0, rng=None, jitter=0.0,
                 hard_deadline=None, spt=False, vol=False, plan=None,
                 guard=0.0, admit=True):
    """Time-major construction: at each event time, place queued blocks in
    (due-bucket, area-desc) order.  Far better packing coordination than
    block-major insertion in congested instances.

    plan: optional fluid-relaxation targets.  Admission control: a block is
    only offered for placement once its fluid start is within res_look days
    -- stops loose-slack blocks from grabbing space urgent blocks need."""
    st = State(prob_info, blocks)
    queue = set(range(len(blocks)))
    t = 0
    guard = 0
    while queue and guard < 100000:
        guard += 1
        if hard_deadline is not None and time.time() > hard_deadline:
            for i in sorted(queue, key=lambda i: blocks[i].due):
                st.insert_best(i, max_events=32)
            return st
        avail = [i for i in queue if blocks[i].release <= t]
        if avail:
            if plan is not None:
                L_ = st.res_look
                avail.sort(key=lambda i: (
                    0 if blocks[i].due - blocks[i].proc <= t + L_ else 1,
                    plan[i] // 3,
                    -blocks[i].orients[0].area))
            elif D == -1:
                def _regret(i):
                    ps = sorted(blocks[i].prefs)
                    return ps[-1] - (ps[-2] if len(ps) > 1 else 0)
                avail.sort(key=lambda i: (-_regret(i), -blocks[i].orients[0].area))
            elif vol:
                L_ = st.res_look
                avail.sort(key=lambda i: (
                    0 if blocks[i].due - blocks[i].proc <= t + L_ else 1,
                    (blocks[i].due // D if D > 0 else 0),
                    blocks[i].orients[0].area * blocks[i].proc))
            elif spt:
                L_ = st.res_look
                avail.sort(key=lambda i: (
                    0 if blocks[i].due - blocks[i].proc <= t + L_ else 1,
                    (blocks[i].due // D if D > 0 else 0),
                    blocks[i].proc,
                    -blocks[i].orients[0].area))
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
            if admit and guard > 0:
                L_g = 2 * st.res_look
                urgent = set(i for i in avail
                             if blocks[i].due - blocks[i].proc <= t + L_g)
                dem = sum(min(o.cells0 for o in blocks[i].orients)
                          * blocks[i].proc for i in urgent)
                st.ensure_T(t + L_g)
                free_w = sum(int(st.free[j][t:t + L_g].sum())
                             for j in range(st.n_bays))
                slack_room = free_w - guard * dem
                kept = []
                for i in avail:
                    if i in urgent:
                        kept.append(i)
                        continue
                    need = (min(o.cells0 for o in blocks[i].orients)
                            * min(blocks[i].proc, L_g))
                    if need <= slack_room:
                        kept.append(i)
                        slack_room -= need
                avail = kept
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


def backward_greedy(prob_info, blocks, rng=None, hard_deadline=None):
    """Deadline-anchored construction: blocks in decreasing-due order are
    placed at the LATEST on-time entry (due - proc), scanning a few earlier
    days when the on-time slot is spatially blocked.  Builds low-tardiness
    timetables directly on instances where the fluid bound says zero
    tardiness is capacity-feasible; runs as one multistart variant, so the
    best-of pool bounds the downside."""
    st = State(prob_info, blocks)
    order = sorted(range(len(blocks)),
                   key=lambda i: (-blocks[i].due, blocks[i].proc))
    leftovers = []
    for idx, bid in enumerate(order):
        if hard_deadline is not None and time.time() > hard_deadline:
            leftovers.extend(order[idx:])
            break
        b = blocks[bid]
        zt = max(b.release, b.due - b.proc)
        placed = False
        bay_order = sorted(range(st.n_bays), key=lambda j: st.pref_cost(b, j))
        for s in range(zt, max(b.release, zt - 12) - 1, -1):
            for bay in bay_order:
                for k, o in enumerate(b.orients):
                    res = st.feasible_positions(bay, o, s, s + b.proc, limit=1)
                    if res is not None:
                        st.add(bid, bay, int(res[0][0]), int(res[1][0]), k, s)
                        placed = True
                        break
                if placed:
                    break
            if placed:
                break
        if not placed:
            leftovers.append(bid)
    for bid in sorted(set(leftovers), key=lambda i: blocks[i].due):
        if bid not in st.place:
            st.insert_best(bid, max_events=32)
    return st


def construct(prob_info, blocks, order, hard_deadline=None):
    st = State(prob_info, blocks)
    for i, bid in enumerate(order):
        if hard_deadline is not None and time.time() > hard_deadline:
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
    typ = getattr(st, "typ", None)
    if typ == "B1":
        p_worst, p_tardy, p_pref, p_bal = 0.30, 0.35, 0.10, 0.10
    elif typ == "B3":
        p_worst, p_tardy, p_pref, p_bal = 0.30, 0.35, 0.10, 0.10
    elif typ == "B2":
        p_worst, p_tardy, p_pref, p_bal = 0.10, 0.30, 0.25, 0.15
    else:
        p_worst, p_tardy, p_pref, p_bal = 0.10, 0.30, 0.25, 0.15
    if st.w3 * st.pref_sum > 3.0 * st.w1 * st.tard_sum:
        p_worst, p_tardy, p_pref, p_bal = 0.10, 0.25, 0.30, 0.15

    def blockers_of(seed, cap):
        sb = placed[seed][0]
        blk = blocks[seed]
        pool = [bid for bid, (bay, x, y, o, e, xx) in placed.items()
                if bay == sb and e < placed[seed][5] and xx > blk.release
                and bid != seed]
        return rng.sample(pool, min(len(pool), cap))

    if strat < p_worst and tardy:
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


def fluid_ruin(st, rng, plan):
    """Ruin blocks lagging their fluid targets (dormant; rejected)."""
    blocks = st.blocks
    lag = []
    for bid, p in st.place.items():
        lg = p[4] - plan[bid]
        if lg > 0:
            lag.append((lg, bid))
    if not lag:
        return set()
    lag.sort(reverse=True)
    k = max(4, min(16, len(lag) // 8))
    pool = [bid for _, bid in lag[:3 * k]]
    rng.shuffle(pool)
    seeds = pool[:k]
    vict = set(seeds)
    for bid in seeds[:5]:
        b = blocks[bid]
        t0 = max(0, int(plan[bid]))
        t1 = t0 + b.proc
        bay = st.place[bid][0]
        for b2, p2 in st.place.items():
            if b2 != bid and p2[0] == bay and p2[4] < t1 and p2[5] > t0:
                vict.add(b2)
                if len(vict) >= 40:
                    return vict
    return vict


def window_ruin(st, rng):
    """Interior time-window rebuild (dormant; rejected at n=400)."""
    blocks = st.blocks
    procs = sorted(b.proc for b in blocks)
    W = max(4, 2 * procs[len(procs) // 2])
    tmax = max((p[5] for p in st.place.values()), default=1)
    t1 = rng.randint(0, max(0, tmax - W))
    t2 = t1 + W
    vict = [bid for bid, p in st.place.items() if t1 <= p[4] < t2]
    if len(vict) > 60:
        bay = rng.randrange(st.n_bays)
        sub = [bid for bid in vict if st.place[bid][0] == bay]
        vict = sub if 0 < len(sub) <= 60 else rng.sample(vict, 60)
    return set(vict)


def suffix_ruin(st, rng):
    """Temporal suffix ruin with a Levy-flight size distribution:
    mostly short cheap cascades, occasionally a long jump.  30% of cuts
    are aimed at the demand-pressure peak instead of a random point."""
    placed = st.place
    if not placed:
        return set()
    n = len(placed)
    u = rng.random()
    k = int(8.0 * (1.0 - u) ** (-1.0 / 1.3))
    k = max(6, min(k, int(n * 0.6)))
    if rng.random() < 0.30:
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
    bays = sorted(range(st.n_bays), key=lambda j: -b.prefs[j])
    bay = bays[0] if rng.random() < 0.7 or st.n_bays == 1 else rng.choice(bays)
    obst = [b2 for b2, p2 in placed.items()
            if b2 != bid and p2[0] == bay
            and p2[4] < s + b.proc and p2[5] > s]
    if len(obst) > 18:
        obst = rng.sample(obst, 18)
    vic = set(obst) | {bid}
    return vic, (bid, bay, s)


def rescue_ruin(st, rng):
    """Batch deadline rescue.  surgery_ruin frees ONE tardy block per move;
    when several blocks are jointly jammed, single rescues thrash.  This
    operator picks 3-8 tardy blocks, clears every occupant of their on-time
    windows in their target bays at once, re-places the tardy blocks FIRST
    at their latest on-time entries, then refills the rest.  Aimed at the
    mid-congestion regime where the fluid bound shows zero tardiness is
    capacity-feasible but greedy search strands 50-300 tardy days."""
    blocks = st.blocks
    placed = st.place
    tardy = sorted([bid for bid, p in placed.items()
                    if p[5] > blocks[bid].due],
                   key=lambda i: placed[i][5] - blocks[i].due, reverse=True)
    if not tardy:
        return set(), None
    K = min(len(tardy), 3 + rng.randrange(6))
    picks = tardy[:K] if rng.random() < 0.5 else rng.sample(tardy, K)
    vic = set(picks)
    plans = []
    for bid in picks:
        b = blocks[bid]
        s = max(b.release, b.due - b.proc)
        if rng.random() < 0.7:
            bay = max(range(st.n_bays), key=lambda j: b.prefs[j])
        else:
            bay = rng.randrange(st.n_bays)
        plans.append((bid, bay, s))
        obst = [b2 for b2, p2 in placed.items()
                if b2 not in vic and p2[0] == bay
                and p2[4] < s + b.proc and p2[5] > s]
        if len(obst) > 12:
            obst = rng.sample(obst, 12)
        vic.update(obst)
    if len(vic) > 64:
        keep = {bid for bid, _, _ in plans}
        extra = [v for v in vic if v not in keep]
        vic = keep | set(rng.sample(extra, 64 - len(keep)))
    return vic, plans


def xchg_pick(st, rng):
    """Occupant-exchange pairing.  Temporal mode: tardy block a paired with
    an earlier-entering, later-due block b.  Preference mode (B3): mispreferred
    a paired with an occupant b of a's favourite bay."""
    blocks = st.blocks
    placed = st.place
    if len(placed) < 2:
        return None
    pref_dom = st.w3 * st.pref_sum > 3.0 * st.w1 * st.tard_sum
    if st.typ == "B3" or pref_dom:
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
    elif op == "window":
        victims = window_ruin(st, rng)
    elif op == "fluid":
        _pl = getattr(st, "fluid_plan", None)
        victims = fluid_ruin(st, rng, _pl) if _pl is not None else \
            pick_victims(st, rng, scale)
    elif op == "orbit":
        victims, bay_bias = orbit_ruin(st, rng)
    elif op == "surgery":
        victims, plan = surgery_ruin(st, rng)
    elif op == "rescue":
        victims, plan = rescue_ruin(st, rng)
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
        pref_dom = st.w3 * st.pref_sum > 3.0 * st.w1 * st.tard_sum
        bay_a = (max(range(st.n_bays),
                     key=lambda j: blocks[xa].prefs[j])
                 if (st.typ == "B3" or pref_dom) else None)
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
    elif op == "rescue":
        rest = set(victims)
        for bid, tbay, ts in sorted(plan, key=lambda z: z[2]):
            b_t = blocks[bid]
            done = False
            for s2 in (ts, max(b_t.release, ts - 2), max(b_t.release, ts - 5)):
                if _try_place_at(st, b_t, s2, bias_bay=tbay):
                    done = True
                    break
                if s2 == b_t.release:
                    break
            if done:
                rest.discard(bid)
        recreate_eg(st, rest, rng)
    elif op in ("string", "eg", "suffix", "orbit", "window", "fluid"):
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
        st.add(bid, bay, x, y, o, e, xx)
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
            for bid in cands[:24 * _PSCALE]:
                if time.time() > deadline:
                    break
                old = st.objective()
                saved = st.remove(bid)
                ok = st.insert_best(bid)
                if ok and st.objective() < old - 1e-9:
                    improved = True
                else:
                    if bid in st.place:
                        st.remove(bid)
                    st.add(bid, saved[0], saved[1], saved[2], saved[3], saved[4],
                       saved[5])
        mis = [bid for bid, p in st.place.items()
               if blocks[bid].prefs[p[0]] < blocks[bid].smax]
        mis.sort(key=lambda i: -(blocks[i].smax - blocks[i].prefs[st.place[i][0]]))
        for bid in mis[:32 * _PSCALE]:
            if time.time() > deadline:
                break
            old = st.objective()
            saved = st.remove(bid)
            ok = st.insert_best(bid)
            if ok and st.objective() < old - 1e-9:
                improved = True
            else:
                if bid in st.place:
                    st.remove(bid)
                st.add(bid, saved[0], saved[1], saved[2], saved[3], saved[4],
                       saved[5])
        tardy = [bid for bid, p in st.place.items() if p[5] > blocks[bid].due]
        for bid in tardy[:24 * _PSCALE]:
            if time.time() > deadline:
                break
            old = st.objective()
            saved = st.remove(bid)
            ok = st.insert_best(bid)
            if ok and st.objective() < old - 1e-9:
                improved = True
            else:
                if bid in st.place:
                    st.remove(bid)
                st.add(bid, saved[0], saved[1], saved[2], saved[3], saved[4],
                       saved[5])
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
            ok = st.insert_best(bid, bay_filter=[pb])
            if ok and st.objective() < old_obj - 1e-9:
                improved = True
                continue
            if bid in st.place:
                st.remove(bid)
            st.add(bid, saved[0], saved[1], saved[2], saved[3], saved[4],
                       saved[5])
            pa = st.place[bid]
            partners = [b2 for b2, p2 in st.place.items()
                        if p2[0] == pb and p2[4] < pa[5] and p2[5] > pa[4]]
            partners.sort(key=lambda b2: blocks[b2].smax - blocks[b2].prefs[pb])
            done = False
            for b2 in partners[:6]:
                if time.time() > deadline:
                    return
                if bid not in st.place or b2 not in st.place or b2 == bid:
                    continue
                sa_ = st.remove(bid)
                sb_ = st.remove(b2)
                ok1 = st.insert_best(bid, bay_filter=[pb])
                ok2 = st.insert_best(b2)
                if ok1 and ok2 and st.objective() < old_obj - 1e-9:
                    improved = True
                    done = True
                    break
                for z in (bid, b2):
                    if z in st.place:
                        st.remove(z)
                st.add(bid, sa_[0], sa_[1], sa_[2], sa_[3], sa_[4], sa_[5])
                st.add(b2, sb_[0], sb_[1], sb_[2], sb_[3], sb_[4], sb_[5])
            if done:
                continue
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
                        ok = st.insert_best(bid, bay_filter=[j2])
                        if ok and st.objective() < old_obj - 1e-9 and (
                                best_state is None or st.objective() < best_state[0]):
                            best_state = (st.objective(), dict([(bid, st.place[bid])]))
                        if bid in st.place:
                            st.remove(bid)
                    if best_state is not None:
                        p = best_state[1][bid]
                        st.add(bid, p[0], p[1], p[2], p[3], p[4], p[5])
                        improved = True
                        moved = True
                        break
                    st.add(bid, saved[0], saved[1], saved[2], saved[3], saved[4],
                       saved[5])
                if not moved:
                    break
        if not improved:
            return


def compact(st, deadline, max_rounds=6):
    """Global left-shift compaction: in entry order, re-place each block at
    the earliest feasible entry in its OWN bay (any orientation).  Bay and
    workload stay fixed, so obj2/obj3 are unchanged and tardiness can only
    fall -- a monotone move.  Compacting also frees late-horizon space,
    which lets pull_to_zero / rescue passes that follow succeed more often.
    Terminates at a fixpoint (total entry sum strictly decreases)."""
    blocks = st.blocks
    for _ in range(max_rounds):
        moved = False
        for bid in sorted(st.place, key=lambda i: st.place[i][4]):
            if time.time() > deadline:
                return
            bay, x0, y0, k0, e0, ex0 = st.place[bid]
            b = blocks[bid]
            if e0 <= b.release:
                continue
            saved = st.remove(bid)
            cand_ts = [b.release] + [t for t in st.exit_events(bay, b.release)
                                     if t < e0]
            best = None
            for t in sorted(set(cand_ts)):
                if t >= e0:
                    break
                if int(st.free[bay][t:t + b.proc].min()) < min(
                        o.cells0 for o in b.orients):
                    continue
                for k, o in enumerate(b.orients):
                    res = st.feasible_positions(bay, o, t, t + b.proc, limit=1)
                    if res is not None:
                        best = (t, int(res[0][0]), int(res[1][0]), k)
                        break
                if best is not None:
                    break
            if best is not None:
                st.add(bid, bay, best[1], best[2], best[3], best[0])
                moved = True
            else:
                st.add(bid, saved[0], saved[1], saved[2], saved[3], saved[4],
                       saved[5])
        if not moved:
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
                        st.add(z, bay2, x2, y2, o2, e2, xx2)
                if done:
                    break
        if not improved:
            return


def _relaxed_positions(st, bay, o, entry, ex, limit=24):
    """Nest-candidate scan with the gb boundary check dropped."""
    if not _USE_NUMBA:
        return None
    W, H = st.bays[bay]
    lx0, ly0, lx1, ly1 = o.bbox
    x_lo = max(0, math.ceil(-lx0 - 1e-9))
    x_hi = math.floor(W - lx1 + 1e-9)
    y_lo = max(0, math.ceil(-ly0 - 1e-9))
    y_hi = math.floor(H - ly1 + 1e-9)
    if x_lo > x_hi or y_lo > y_hi:
        return None
    mh, mw = o.mask.shape
    st.ensure_T(ex)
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
    occ_b = st.occ_window(bay, entry, ex)
    occ_u = np.bitwise_or.reduce(st.g1[bay][entry:ex], axis=0)
    _ensure_packed(o)
    cap = min(nrow * ncol, limit)
    out_r = np.empty(cap, dtype=np.int64)
    out_c = np.empty(cap, dtype=np.int64)
    n = _scan_pk(occ_b, occ_u, o.msh0, o.msh1, o.wms, True,
                 r_base, nrow, c_base, ncol, R, mh, o.log2r,
                 out_r, out_c, cap)
    if n == 0:
        return None
    return x_lo + out_c[:n], y_lo + out_r[:n]


def _arr_overlap(ma, ra, ca, mb, rb, cb):
    """Boolean cell mask ma anchored at (ra, ca) vs mb at (rb, cb)."""
    ha, wa = ma.shape
    hb, wb = mb.shape
    r0, r1 = max(ra, rb), min(ra + ha, rb + hb)
    c0, c1 = max(ca, cb), min(ca + wa, cb + wb)
    if r0 >= r1 or c0 >= c1:
        return False
    return bool(np.any(ma[r0 - ra:r1 - ra, c0 - ca:c1 - ca]
                       & mb[r0 - rb:r1 - rb, c0 - cb:c1 - cb]))


def _masks_overlap(oa, ra, ca, ob, rb, cb):
    """oa.mask1 anchored at cell (ra, ca) vs ob.mask0 at (rb, cb)."""
    return _arr_overlap(oa.mask1, ra, ca, ob.mask0, rb, cb)


def _ext_blockers(st, b2, new_ex, cap=6):
    """Blocks preventing b2's exit extension to new_ex."""
    bay, x2, y2, k2, e2, xx2 = st.place[b2]
    o2 = st.blocks[b2].orients[k2]
    R = st.R
    rb, cb = R * y2 + o2.oy, R * x2 + o2.ox
    out = []
    for c, (bay3, x3, y3, k3, e3, xx3) in st.place.items():
        if bay3 != bay or c == b2:
            continue
        o3 = st.blocks[c].orients[k3]
        r3, c3 = R * y3 + o3.oy, R * x3 + o3.ox
        hit = (e3 < new_ex and xx3 > xx2
               and _arr_overlap(o2.mask0, rb, cb, o3.mask0, r3, c3))
        if not hit and o3.cells1 and e3 <= new_ex - 1 < xx3:
            hit = _arr_overlap(o2.mask0, rb, cb, o3.mask1, r3, c3)
        if hit:
            out.append(c)
            if len(out) > cap:
                break
    return out


def _resolve_nest(st, bay, o, x, y, t, xA):
    """Enumerate boundary-mark conflicts under o.mask1 for a placement at
    (x, y) over [t, xA).  Returns (ok, w1_cost, [(bid, old_ex, new_ex)]);
    ok=False when a conflict cannot be resolved by an exit extension
    (entry under the overhang, or a multi-layer partner)."""
    blocks = st.blocks
    R = st.R
    ra, ca = R * y + o.oy, R * x + o.ox
    cost = 0.0
    exts = []
    for b2, (bay2, x2, y2, k2, e2, xx2) in st.place.items():
        if bay2 != bay:
            continue
        in_e = t <= e2 < xA
        in_x = t <= xx2 - 1 < xA
        if not (in_e or in_x):
            continue
        o2 = blocks[b2].orients[k2]
        if not _masks_overlap(o, ra, ca, o2, R * y2 + o2.oy, R * x2 + o2.ox):
            continue
        if in_e or o2.cells1:
            return False, 0.0, ()
        new_ex = xA + 1
        cost += st.w1 * (max(0, new_ex - blocks[b2].due)
                         - max(0, xx2 - blocks[b2].due))
        exts.append((b2, xx2, new_ex))
    return True, cost, exts


def _nest_apply(st, bid, bay, o, k, x, y, t, exts, rng, evict):
    """Apply extensions (+evictions), place bid; rolls back on failure."""
    done = []
    evicted = {}
    good = True
    for b2, old_x2, nx in exts:
        ok = st.can_set_exit(b2, nx)
        if not ok and evict:
            bl = _ext_blockers(st, b2, nx)
            if 0 < len(bl) <= 6:
                for c in bl:
                    if c in st.place:
                        evicted[c] = st.remove(c)
                ok = st.can_set_exit(b2, nx)
        if ok:
            st.set_exit(b2, nx)
            done.append((b2, old_x2))
        else:
            good = False
            break
    if good:
        st.add(bid, bay, x, y, k, t)
        if evicted:
            recreate_eg(st, set(evicted), rng)
        return True, done, evicted
    for b2, old_x2 in reversed(done):
        st.set_exit(b2, old_x2)
    for c, sv in evicted.items():
        st.add(c, sv[0], sv[1], sv[2], sv[3], sv[4], sv[5])
    return False, None, None


def _nest_one(st, bid, rng):
    """Move tardy overhang block earlier via neighbour exit extension."""
    blocks = st.blocks
    b = blocks[bid]
    saved = st.place[bid]
    bay, x0, y0, k0, e0, ex0 = saved
    old_tard = max(0, ex0 - b.due)
    if old_tard <= 0:
        return False
    old_obj = st.objective()
    st.remove(bid)
    _NSTAT[0] += 1
    cand_ts = sorted({b.release,
                      *(t for t in st.exit_events(bay, b.release) if t < e0)})
    cand_ts = cand_ts[:12]
    for evict in (False, True):
        rbudget = 16                # _resolve_nest call budget per pass
        for t in cand_ts:
            if t >= e0 or rbudget <= 0:
                break
            xA = t + b.proc
            gain = st.w1 * (old_tard - max(0, xA - b.due))
            if gain <= 1e-9:
                break
            st.ensure_T(xA + 1)
            for k, o in enumerate(b.orients):
                if not o.cells1:
                    continue
                res = _relaxed_positions(st, bay, o, t, xA)
                if res is None:
                    continue
                _NSTAT[1] += 1
                pos = list(zip(res[0].tolist(), res[1].tolist()))
                pos = pos[:4] if evict else pos[:6]
                for x, y in pos:
                    rbudget -= 1
                    if rbudget < 0:
                        break
                    ok, cost, exts = _resolve_nest(st, bay, o, int(x),
                                                   int(y), t, xA)
                    if not ok or not exts or cost >= gain - 1e-9:
                        continue    # unresolvable or not worth it
                    _NSTAT[2] += 1
                    placed, done, evd = _nest_apply(
                        st, bid, bay, o, k, int(x), int(y), t, exts,
                        rng, evict)
                    if not placed:
                        _NSTAT[3] += 1
                        continue
                    if st.objective() < old_obj - 1e-9:
                        _NSTAT[4] += 1
                        if _NEST_DBG:
                            import sys as _s
                            _s.stderr.write(
                                "[nest] bid=%d t=%d<-%d exts=%d ev=%d\n"
                                % (bid, t, e0, len(exts), len(evd)))
                        return True
                    st.remove(bid)
                    for c in list(evd):
                        if c in st.place:
                            st.remove(c)
                    for b2, old_x2 in reversed(done):
                        st.set_exit(b2, old_x2)
                    for c, sv in evd.items():
                        st.add(c, sv[0], sv[1], sv[2], sv[3], sv[4], sv[5])
    st.add(bid, saved[0], saved[1], saved[2], saved[3], saved[4], saved[5])
    return False


def _tuck_one(st, bid):
    """Tuck tardy single-layer block under an overhang (delayed exit)."""
    blocks = st.blocks
    b = blocks[bid]
    saved = st.place[bid]
    bay, x0, y0, k0, e0, ex0 = saved
    old_tard = max(0, ex0 - b.due)
    if old_tard <= 0:
        return False
    st.remove(bid)
    _NSTAT[0] += 1
    min_cells = min((o.cells0 for o in b.orients if not o.cells1),
                    default=None)
    if min_cells is None:
        st.add(bid, saved[0], saved[1], saved[2], saved[3], saved[4],
               saved[5])
        return False
    cand_ts = sorted({b.release,
                      *(t for t in st.exit_events(bay, b.release) if t < e0)})
    budget = 24
    i = 0
    n_ts = len(cand_ts)
    while i < n_ts and budget > 0:
        t = cand_ts[i]
        i += 1 if i < 6 else 3      # dense head, coarse tail
        if t >= e0:
            break
        w0 = t + b.proc
        if w0 >= ex0:
            break
        exs = [w0]
        for xe in st.exit_events(bay, w0 - 1):
            if xe + 1 >= ex0:
                break
            if xe + 1 > w0:
                exs.append(xe + 1)
            if len(exs) >= 4:
                break
        for ex2 in exs:
            if max(0, ex2 - b.due) >= old_tard:
                continue
            st.ensure_T(ex2)
            if int(st.free[bay][t:ex2].min()) < min_cells:
                continue
            for k, o in enumerate(b.orients):
                if o.cells1 or o.cells0 > st.free[bay][t:ex2].min():
                    continue
                budget -= 1
                res = st.feasible_positions(bay, o, t, ex2, limit=1)
                if res is None:
                    if budget <= 0:
                        break
                    continue
                st.add(bid, bay, int(res[0][0]), int(res[1][0]), k, t, ex2)
                _NSTAT[4] += 1
                if _NEST_DBG:
                    import sys as _s
                    _s.stderr.write("[tuck] bid=%d t=%d<-%d ex=%d(+%d)\n"
                                    % (bid, t, e0, ex2, ex2 - w0))
                return True
            if budget <= 0:
                break
    st.add(bid, saved[0], saved[1], saved[2], saved[3], saved[4], saved[5])
    return False


def shrink_exits(st, deadline):
    """Pull tardy extended exits back when space clears (monotone)."""
    if not st.use2:
        return
    blocks = st.blocks
    for bid in list(st.place):
        if time.time() > deadline:
            return
        bay, x, y, k, e, ex = st.place[bid]
        b = blocks[bid]
        lo = e + b.proc
        if ex <= lo or ex <= b.due:
            continue
        for nx in range(lo, ex):
            if st.can_set_exit(bid, nx):
                st.set_exit(bid, nx)
                break


def nest_rescue(st, deadline, rng=None):
    """Exit-extension nesting finisher (2-level model, dormant)."""
    if not _XNEST or not st.use2 or not _USE_NUMBA:
        return
    if rng is None:
        rng = random.Random(1234)
    blocks = st.blocks
    for _round in range(4):
        if time.time() > deadline or st.tard_sum <= 0:
            return
        shrink_exits(st, deadline)
        tardy = sorted((bid for bid, p in st.place.items()
                        if p[5] > blocks[bid].due),
                       key=lambda i: -(st.place[i][5] - blocks[i].due))
        if not tardy:
            return
        improved = False
        for bid in tardy[:12]:
            if time.time() > deadline:
                break
            bb = blocks[bid]
            hit = False
            if any(not o.cells1 for o in bb.orients):
                hit = _tuck_one(st, bid)
            if not hit and any(o.cells1 for o in bb.orients):
                hit = _nest_one(st, bid, rng)
            if hit:
                improved = True
        if _NEST_DBG:
            import sys as _s
            _s.stderr.write("[nest_rescue] r=%d tardy=%d stat=%r\n"
                            % (_round, len(tardy), _NSTAT))
        if not improved:
            return


def tardy_rebuild(st, deadline, rng):
    """Anchored reconstruction: rebuild all tardy blocks plus the
    occupants of their on-time slots; keep only strict improvements."""
    blocks = st.blocks
    for _ in range(3):
        if time.time() > deadline:
            return
        tardy = sorted((bid for bid, p in st.place.items()
                        if p[5] > blocks[bid].due),
                       key=lambda i: -(st.place[i][5] - blocks[i].due))
        if not tardy:
            return
        vict = set(tardy[:120])
        cap = max(60, len(blocks) // 3)
        for bid in tardy:
            if len(vict) >= cap:
                break
            b = blocks[bid]
            zt = max(b.release, b.due - b.proc)
            bay = st.place[bid][0]
            for b2, p2 in st.place.items():
                if (b2 not in vict and p2[0] == bay
                        and p2[4] < zt + b.proc and p2[5] > zt):
                    vict.add(b2)
                    if len(vict) >= cap:
                        break
        old_obj = st.objective()
        saved = {bid: st.place[bid] for bid in vict}
        for bid in vict:
            st.remove(bid)
        recreate_eg(st, set(vict), rng)
        if st.objective() < old_obj - 1e-9:
            continue
        for bid in list(vict):
            if bid in st.place:
                st.remove(bid)
        for bid, (bay, x, y, o, e, xx) in saved.items():
            st.add(bid, bay, x, y, o, e, xx)
        return


def solve_single(prob_info, blocks, seed, deadline, relay=None,
                 recipe="full"):
    rng = random.Random(seed)
    best_place = None
    best_obj = float("inf")
    st = None

    gen = _order_variants(blocks, rng)
    t_ms_end = min(deadline, time.time() + _MS_FRAC * max(deadline - time.time(), 1))
    n_starts = 0
    try:
        if not _FLUID:
            raise ValueError("fluid disabled")
        bays_wh = [(int(b["width"]), int(b["height"]))
                   for b in prob_info["bays"]]
        plan80 = fluid_targets(blocks, bays_wh, eff=0.80)
        plan65 = fluid_targets(blocks, bays_wh, eff=0.65)
    except Exception:
        plan80 = plan65 = None
    if recipe == "anchor":
        eg_variants = [dict(D=0), dict(D=-1), dict(D=3), dict(D=6),
                       dict(D=3, spt=True)]
        if plan80 is not None:
            eg_variants.append(dict(plan=plan80))
        if _ADMIT_VAR:
            eg_variants.append(dict(D=0, admit=False))
    else:
        eg_variants = [dict(D=0), dict(D=-1), dict(D=3), dict(D=6),
                       dict(D=3, spt=True), dict(D=0, spt=True),
                       dict(D=3, vol=True), dict(D=0, vol=True),
                       dict(D=0, jitter=0.15)]
        if plan80 is not None:
            eg_variants.append(dict(plan=plan80))
            eg_variants.append(dict(plan=plan65))
        if _BACKWARD:
            eg_variants.append(dict(backward=True))
        if _GUARD:
            eg_variants.append(dict(guard=1.0))
            eg_variants.append(dict(D=3, spt=True, guard=1.2))
        if _ADMIT_VAR:
            eg_variants.append(dict(D=0, admit=False))
            eg_variants.append(dict(D=3, admit=False))
            if plan80 is not None:
                eg_variants.append(dict(plan=plan80, admit=False))
    ms_pool = []
    while n_starts < 30:
        try:
            if n_starts < len(eg_variants):
                kw = eg_variants[n_starts]
                if kw.get("backward"):
                    cand = backward_greedy(prob_info, blocks, rng=rng,
                                           hard_deadline=deadline - 0.5)
                else:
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
    if len(blocks) >= 200:
        t_end = deadline - _RESV_SCALE * min(10.0, 0.20 * span)
    elif len(blocks) >= 150:
        t_end = deadline - _RESV_SCALE * min(8.0, 0.16 * span)
    else:
        t_end = deadline - _RESV_SCALE * min(6.0, 0.12 * span)
    stall = 0
    if recipe == "anchor":
        ops = (("string", "eg", "block", "suffix") if st.tard_sum > 0
               else ("string", "eg", "block"))
        eps_shape = 0.0
    elif st.typ == "B1":
        ops = ("string", "eg", "block", "suffix", "orbit", "surgery",
               "rescue", "xchg")
        eps_shape = st.w1 / max(len(blocks) * 20.0, 1.0)
    elif st.typ == "B2" or (st.typ == "B3" and st.tard_sum > 0):
        ops = ("string", "eg", "block", "suffix", "orbit", "surgery",
               "rescue", "xchg")
        eps_shape = st.w1 / max(len(blocks) * 20.0, 1.0)
    elif st.tard_sum > 0:
        ops = ("string", "eg", "block", "suffix")
        eps_shape = 0.0
    else:
        ops = ("string", "eg", "block")
        eps_shape = 0.0
    if not _RESCUE:
        ops = tuple(o_ for o_ in ops if o_ != "rescue")
    if _WINOP and len(blocks) >= _WINOP_N and "window" not in ops:
        ops = ops + ("window",)
    if (_FLRUIN and plan80 is not None and st.tard_sum > 0
            and "fluid" not in ops):
        st.fluid_plan = plan80
        ops = ops + ("fluid",)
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
        if len(elites) > 6:
            best_fp = elites[0][1]
            head = elites[:4]
            tail = sorted(elites[4:],
                          key=lambda z: -_fpdist(z[1], best_fp))
            elites[:] = head + tail[:2]
    for mo_, mp_ in ms_pool:
        _note_elite(mo_, mp_)
    size_boost = min(_SBOOST, max(1.0, (len(blocks) / 150.0) ** 0.5))
    n_blk_ = len(blocks)
    re_anchor = int(_REANCH * (120 if n_blk_ < 150 else (90 if n_blk_ < 200 else 70)))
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
        if iter_budget is not None:
            frac = min(1.0, it / max(iter_budget, 1))
        else:
            frac = 1.0 - max(t_end - time.time(), 0) / span
        cool = (1.0 - frac) ** 2
        if d_ema is None:
            temp = st.w1 * 0.4 * cool + 1e-6
        else:
            floor = 0.05 * min(1.0, 4.0 * (1.0 - frac))
            temp = d_ema * (0.6 * cool + floor) + 1e-6
        scale = size_boost * (1.0 + 1.5 * frac * (stall > 40))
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
            if (recipe != "anchor" and relay is not None
                    and iter_budget is not None
                    and it == iter_budget // 2):
                try:
                    gb = relay.value
                except Exception:
                    gb = float("inf")
                if gb < best_obj / 1.3 and time.time() + 20 < t_end:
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
            elif stall > re_anchor and stall % (re_anchor + 1) == 0:
                cur = list(st.place.keys())
                for bid in cur:
                    st.remove(bid)
                for bid, (bay, x, y, o, e, xx) in best_place.items():
                    st.add(bid, bay, x, y, o, e, xx)
    cur = list(st.place.keys())
    for bid in cur:
        st.remove(bid)
    for bid, (bay, x, y, o, e, xx) in best_place.items():
        st.add(bid, bay, x, y, o, e, xx)
    rem = max(deadline - time.time(), 0.5)
    polish(st, time.time() + 0.40 * rem)
    if 0 < st.tard_sum:
        if _COMPACT:
            compact(st, min(deadline, time.time() + 2.0))
        pull_to_zero(st, time.time() + 0.30 * max(deadline - time.time(), 0.5), rng)
    if 0 < st.tard_sum:
        nest_rescue(st, time.time()
                    + min(5.0, 0.15 * max(deadline - time.time(), 0.5)), rng)
    if _TRB and 0 < st.tard_sum:
        tardy_rebuild(st, time.time()
                      + min(8.0, 0.2 * max(deadline - time.time(), 0.5)), rng)
    if st.tard_sum <= 0:
        endgame(st, time.time() + 0.35 * max(deadline - time.time(), 0.5))
    elif _EG_TARDY:
        endgame(st, time.time() + 0.25 * max(deadline - time.time(), 0.5))
    if st.objective() < best_obj:
        best_obj = st.objective()
        best_place = dict(st.place)
    for eo, _fp_, pl in list(elites):
        if time.time() > deadline - 0.5:
            break
        if abs(eo - best_obj) < 1e-6 and pl.keys() == best_place.keys():
            continue
        cur = list(st.place.keys())
        for bid in cur:
            st.remove(bid)
        for bid, (bay, x, y, o, e, xx) in pl.items():
            st.add(bid, bay, x, y, o, e, xx)
        polish(st, min(deadline, time.time() + 2.0))
        if 0 < st.tard_sum:
            if _COMPACT:
                compact(st, min(deadline, time.time() + 1.0))
            pull_to_zero(st, min(deadline, time.time() + 2.5), rng)
        if 0 < st.tard_sum:
            nest_rescue(st, min(deadline, time.time() + 1.5), rng)
        if st.tard_sum <= 0:
            endgame(st, min(deadline, time.time() + 3.0))
        elif _EG_TARDY:
            endgame(st, min(deadline, time.time() + 2.0))
        if st.objective() < best_obj:
            best_obj = st.objective()
            best_place = dict(st.place)
    if recipe != "anchor":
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
                if _COMPACT:
                    compact(cand, min(deadline, time.time() + 1.0))
                pull_to_zero(cand, min(deadline, time.time() + 2.5), rng)
            if 0 < cand.tard_sum:
                nest_rescue(cand, min(deadline, time.time() + 1.5), rng)
            if cand.tard_sum <= 0:
                endgame(cand, min(deadline, time.time() + 3.0))
            elif _EG_TARDY:
                endgame(cand, min(deadline, time.time() + 2.0))
            if cand.objective() < best_obj:
                best_obj = cand.objective()
                best_place = dict(cand.place)
                st = cand
    if st.objective() > best_obj + 1e-9:
        cur = list(st.place.keys())
        for bid in cur:
            st.remove(bid)
        for bid, (bay, x, y, o, e, xx) in best_place.items():
            st.add(bid, bay, x, y, o, e, xx)
    if st.objective() <= best_obj + 1e-9:
        return st.objective(), st.to_solution()
    cur = list(st.place.keys())
    for bid in cur:
        st.remove(bid)
    for bid, (bay, x, y, o, e, xx) in best_place.items():
        st.add(bid, bay, x, y, o, e, xx)
    return best_obj, st.to_solution()


def _worker(prob_info, seed, budget, q, res=2, nest=False, use_nb=False,
            soft_nest=False, beta=4.0, snest=0.15, simtol=3,
            relay=None, recipe="full", scored=0, bsim=None):
    try:
        global _RES, _NEST, _USE_NUMBA, _SOFT_NEST, _BETA, _SNEST, _SIMTOL
        global _SCORED_RECREATE, _BSIM
        if bsim is not None:
            _BSIM = float(bsim)
        _RES = res
        _NEST = nest
        _SOFT_NEST = soft_nest
        _BETA = float(beta)
        _SNEST = float(snest)
        _SIMTOL = int(simtol)
        _SCORED_RECREATE = int(scored)
        _USE_NUMBA = bool(use_nb and _HAS_NUMBA)
        t_dead = time.time() + budget
        blocks = preprocess(prob_info)
        obj, sol = solve_single(prob_info, blocks, seed, t_dead, relay=relay,
                                recipe=recipe)
        if os.environ.get("MPDBG"):
            import sys as _s
            print(f"[W {seed} {recipe} R{res} nest={int(nest)} "
                  f"kcap={scored}] {obj:.0f}", file=_s.stderr, flush=True)
        q.put((obj, sol))
    except Exception:
        try:
            q.put((float("inf"), None))
        except Exception:
            pass


def optimize(prob_info, timelimit=60):
    global _RES, _NEST, _SOFT_NEST, _SCORED_RECREATE

    def _shoelace0(v):
        s = 0.0
        n = len(v)
        for i in range(n):
            x1, y1 = v[i]
            x2, y2 = v[(i + 1) % n]
            s += x1 * y2 - x2 * y1
        return abs(s) * 0.5

    try:
        _bl = prob_info["blocks"]
        _cap0 = sum(b["width"] * b["height"] for b in prob_info["bays"])
        _hor0 = max(b["due_date"] for b in _bl)
        _dens0 = sum(_shoelace0(b["shape"][0]["layers"][0]) * b["processing_time"]
                     for b in _bl) / max(_cap0 * _hor0, 1)
    except Exception:
        _dens0 = 0.0
    _SOFT_NEST = False
    try:
        _nblk0 = len(prob_info["blocks"])
    except Exception:
        _nblk0 = 0
    _packing_bound = (_dens0 >= 0.36
                      or (_dens0 >= 0.32 and _nblk0 >= 150))
    if _packing_bound:
        if timelimit >= 180 or (timelimit >= 40 and _nblk0 < 130):
            _RES = 8
        elif timelimit >= 40:
            _RES = 4
        else:
            _RES = 2
    else:
        _RES = 4 if timelimit >= 900 else 2
    if _FORCE_RES:
        _RES = _FORCE_RES
    if _packing_bound:
        if timelimit >= 180 and _dens0 < 0.60:
            _SCORED_RECREATE = max(_SC_KCAP, 48)
        else:
            _SCORED_RECREATE = _SC_KCAP
    else:
        _SCORED_RECREATE = 0
    if _KCAP_FORCE > 0:                     # experiment override
        _SCORED_RECREATE = _KCAP_FORCE
    if _RES >= 4:
        try:
            _bays_ = prob_info["bays"]
            _hor_ = max(b["due_date"] for b in prob_info["blocks"]) * 2
            try:
                _mL_ = max(len(s.get("layers", [])) for b in prob_info["blocks"]
                           for s in b.get("shape", []))
            except Exception:
                _mL_ = 1
            _ng_ = (2 * min(_mL_, _KMAX)) if (_KLV and _packing_bound
                                              and timelimit >= 180
                                              and _mL_ >= 3) else 3
            _bytes_ = (sum(b["width"] * b["height"] for b in _bays_)
                       * _RES * _RES // 8 * _hor_ * _ng_)
            while _bytes_ > 1.5e9 and _RES > 2:
                _RES //= 2
                _bytes_ //= 4
        except Exception:
            _RES = 2

    global _USE_NUMBA
    _USE_NUMBA = bool(_HAS_NUMBA and timelimit >= 25)
    if _USE_NUMBA:
        try:
            _scan_pk(np.zeros((4, 2), dtype=np.uint64),
                     np.zeros((4, 2), dtype=np.uint64),
                     np.zeros((2, 2, 1), dtype=np.uint64),
                     np.zeros((2, 2, 1), dtype=np.uint64),
                     np.ones(2, dtype=np.int64), False, 0, 2, 0, 2,
                     1, 2, 0, np.empty(4, dtype=np.int64),
                     np.empty(4, dtype=np.int64), 4)
            _contact_pk(np.zeros((4, 2), dtype=np.uint64),
                        np.zeros(2, dtype=np.int64),
                        np.zeros(2, dtype=np.int64),
                        np.zeros(3, dtype=np.int64),
                        np.zeros(3, dtype=np.int64),
                        1, 0, 0, 4, 128, np.empty(2, dtype=np.int64))
            _scan_pk_k(np.zeros((2, 4, 2), dtype=np.uint64),
                       np.zeros((2, 2, 2, 1), dtype=np.uint64),
                       np.ones(2, dtype=np.int64), 2, 0, 2, 0, 2,
                       1, 2, 0, np.empty(4, dtype=np.int64),
                       np.empty(4, dtype=np.int64), 4)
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
        dens = dem / max(cap, 1)
        multi = sum(1 for b in blocks_
                    if any(len(s.get("layers", [])) > 1 for s in b.get("shape", [])))
        slacks = [b["due_date"] - b["release_time"] - b["processing_time"]
                  for b in blocks_]
        tight_ratio = sum(1 for s in slacks if s < 5) / max(len(slacks), 1)
        soft_nest_candidate = (
            timelimit >= 40
            and multi / max(len(blocks_), 1) >= 0.10
            and (dens >= 0.35 or tight_ratio >= 0.70)
        )
        _SOFT_NEST = False
        _NEST = ((dens > _NEST_DENS and timelimit >= _NEST_TL)
                 or (_packing_bound and timelimit >= 180))
        _nest_hedge = (_packing_bound and timelimit >= 40
                       and multi / max(len(blocks_), 1) >= 0.25)
        global _KLVL
        try:
            _maxL = max(len(s.get("layers", [])) for b in blocks_
                        for s in b.get("shape", []))
        except Exception:
            _maxL = 1
        _KLVL = 1 if (_KLV and _NEST and _packing_bound
                      and timelimit >= 180 and _maxL >= 3) else 0
    except Exception:
        _NEST = False
        _SOFT_NEST = False
        soft_nest_candidate = False
        _nest_hedge = False
    t_start = time.time()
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
        _SOFT_NEST = False
        soft_nest_candidate = False
        _RES = min(_RES, 2)
        _USE_NUMBA = False
    if _RES >= 4 and not _CAL_OFF:
        try:
            _bl_all = prob_info["blocks"]
            if timelimit >= 180 and len(_bl_all) > 12:
                _step = len(_bl_all) // 12
                _samp = [_bl_all[i * _step] for i in range(12)]
            else:
                _samp = _bl_all[:6]
            sample = {"blocks": _samp, "bays": prob_info["bays"]}
            t_c = time.time()
            preprocess(sample)
            est = (time.time() - t_c) / len(_samp) * len(_bl_all)
            budget_pp = (0.15 if _NEST else 0.10) * timelimit
            if est > budget_pp and _NEST and timelimit < _NEST_TL:
                _NEST = False
                est *= 0.55
            _r_pp = 0.14 if timelimit >= 180 else 0.10
            while est > _r_pp * timelimit and _RES > 2:
                _RES //= 2
                est /= 4.0
        except Exception:
            _RES = 2
            _NEST = False
    _p4_flip = bool(_P4FLIP and _packing_bound and timelimit >= 180
                    and _RES == 8 and _dens0 < 0.48)
    if _p4_flip:
        _RES = 4
        _SCORED_RECREATE = _SC_KCAP
    try:
        _mxl0 = max(len(s.get("layers", [])) for b in prob_info["blocks"]
                    for s in b.get("shape", []))
    except Exception:
        _mxl0 = 1
    try:
        _w13 = (prob_info["weights"]["w1"]
                / max(prob_info["weights"]["w3"], 1e-9))
    except Exception:
        _w13 = 99.0
    _p5_flip = bool(_P5FLIP and _packing_bound and timelimit >= 180
                    and _RES == 8 and 0.48 <= _dens0 < 0.58
                    and _mxl0 < 3 and _w13 < 15.0)
    if _p5_flip:
        _RES = 4
    global _BSIM
    if (_BSIM_G and _packing_bound and timelimit >= 180
            and 0.48 <= _dens0 < 0.58 and _mxl0 < 3):
        _BSIM = float(_BSIM_G)
    else:
        _BSIM = 0.0
    global _EG_TARDY
    _EG_TARDY = 1 if (_EGT and _packing_bound and timelimit >= 180
                      and _dens0 < _EGT_D) else 0
    global _COMPACT
    _COMPACT = 1 if (_CMPT and _packing_bound and timelimit >= 180) else 0
    n_blk = len(prob_info.get("blocks", []))
    est_check = 2.5e-4 * n_blk * n_blk + 1.0
    margin = max(4.5, 0.08 * min(timelimit, 300))
    deadline = t_start + timelimit - margin

    results = []
    used_mp = False
    procs = []
    try:
        import multiprocessing as mp
        n_workers = max(1, min(3, (os.cpu_count() or 1) - 1))
        if n_workers >= 2 and timelimit >= 30:
            methods = mp.get_all_start_methods()
            start_method = "fork" if "fork" in methods else "spawn"
            ctx = mp.get_context(start_method)
            q = ctx.Queue()
            relay_v = ctx.Value("d", float("inf"))
            mp_guard = 1.0 if start_method == "fork" else 2.5
            budget = (deadline - time.time()) - mp_guard
            _res_hedge = (_packing_bound and timelimit >= 40
                          and _RES == 4 and 130 <= _nblk0 < 200) or _p4_flip
            _r4_track = (_packing_bound and _RES == 8 and timelimit >= 180
                         and _nblk0 >= 130)
            _p4_band = _dens0 < 0.48
            _p5_band = 0.48 <= _dens0 < 0.58
            _wild = None
            if (_LOTTO and _packing_bound and timelimit >= 180
                    and _p4_band and _nblk0 >= 130):
                import os as _os
                _wrng = random.Random(int.from_bytes(_os.urandom(8), "big"))
                _pool = [
                    (4, True, 24, None, 4.0),    # v4.6 lucky-demote replica
                    (4, False, 24, None, 4.0),
                    (8, True, 96, None, 4.0),
                    (8, True, 24, None, 4.0),
                    (8, False, 48, None, 4.0),
                    (8, True, 48, None, 5.0),
                ]
                _wild = (_wrng.choice(_pool), _wrng.randrange(1, 10**6))
                if _os.environ.get("LOTTO_DBG"):
                    import sys as _s
                    print(f"[WILD] cfg={_wild[0]} seed={_wild[1]}",
                          file=_s.stderr, flush=True)
            _p39_div = (_P39D and _packing_bound and timelimit >= 180
                        and _p5_band and _w13 >= 60)
            configs = [
                ((1021, "full", False, 4.0, 0.10, 3, True, 4, 48, None)
                 if _p39_div else
                 (1000, "anchor", False, 4.0, 0.15, 3, _NEST, _RES,
                  _SCORED_RECREATE, None) if _wild is None else
                 (_wild[1], "full", False, _wild[0][4], 0.15, 3,
                  _wild[0][1], _wild[0][0], _wild[0][2], _wild[0][3])),
                (1007, "full", bool(soft_nest_candidate), 4.35, 0.08, 3, _NEST,
                 8 if _res_hedge else (4 if _r4_track else _RES),
                 48 if _p4_flip else (24 if (_r4_track and _p4_band)
                                      else _SCORED_RECREATE), None),
                ((1028, "full", False, 3.8, 0.20, 4, True, 4, 48, None)
                 if _p39_div else
                 (1021, "anchor", False, 4.0, 0.15, 3, _NEST, _RES,
                  _SCORED_RECREATE, None)
                 if (_ANCH2 and _packing_bound and timelimit >= 180
                     and _dens0 >= 0.58 and _nblk0 >= 200) else
                 (1014, "full", False, 3.65, 0.15, 4,
                  (not _NEST) if (_packing_bound and timelimit >= 40)
                  else _NEST,
                  4 if (_packing_bound and _RES == 8 and timelimit >= 180
                        and _p5_band) else _RES,
                  _SCORED_RECREATE, None)),
            ][:n_workers]
            procs = [ctx.Process(target=_worker,
                                 args=(prob_info, seed, budget, q, w_res, w_nest, _USE_NUMBA,
                                       sn, beta, snest, simtol, relay_v, recipe,
                                       w_kcap, w_bsim))
                     for seed, recipe, sn, beta, snest, simtol, w_nest, w_res,
                         w_kcap, w_bsim in configs]
            for p in procs:
                p.start()
            used_mp = True
            mp_start_method = start_method
    except Exception:
        used_mp = False

    blocks = preprocess(prob_info)
    par_deadline = deadline - ((1.0 if mp_start_method == "fork" else 2.5) if used_mp else 0.0)
    try:
        if _BO2 and not _packing_bound and par_deadline - time.time() >= 30.0:
            t_mid = time.time() + 0.5 * (par_deadline - time.time())
            obj0, sol0 = solve_single(prob_info, blocks, 20260702, t_mid,
                                      relay=(relay_v if used_mp else None))
            results.append((obj0, sol0))
            obj0b, sol0b = solve_single(prob_info, blocks, 20260709,
                                        par_deadline,
                                        relay=(relay_v if used_mp else None))
            results.append((obj0b, sol0b))
        else:
            obj0, sol0 = solve_single(prob_info, blocks, 20260702, par_deadline,
                                      relay=(relay_v if used_mp else None))
            results.append((obj0, sol0))
    except Exception:
        try:
            _USE_NUMBA = False
            _RES = min(_RES, 2)
            blocks = preprocess(prob_info)
            if time.time() < deadline - 3.0:
                obj0, sol0 = solve_single(prob_info, blocks, 20260703,
                                          deadline)
                results.append((obj0, sol0))
        except Exception:
            pass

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
    if time_left < 4.0:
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
    """Last-resort builder, feasible even if the raster model were broken.

    Each bay is divided into a fixed grid of rectangular slots sized to the
    largest block bounding box (+1 unit margin), so any two co-resident
    blocks have disjoint bounding boxes -- collision- and crane-safe by
    construction, independent of any rasterisation.  Each slot hosts one
    block at a time (serialised per slot), which parallelises the schedule
    across slots x bays and keeps worst-case tardiness bounded."""
    st = State(prob_info, blocks)

    binfo = []
    for b in blocks:
        best = None
        for k, o in enumerate(b.orients):
            lx0, ly0, lx1, ly1 = o.bbox
            bw = lx1 - lx0
            bh = ly1 - ly0
            if best is None or bw * bh < best[0] * best[1]:
                best = (bw, bh, k)
        binfo.append(best)

    slots = []
    bay_slots = [[] for _ in range(st.n_bays)]   # slot indices per bay
    for bay, (W, H) in enumerate(st.bays):
        ws = sorted(bw for (bw, bh, k) in binfo if bw <= W + 1e-9 and bh <= H + 1e-9)
        hs = sorted(bh for (bw, bh, k) in binfo if bw <= W + 1e-9 and bh <= H + 1e-9)
        if not ws:
            continue
        q = max(0, min(len(ws) - 1, int(0.8 * (len(ws) - 1))))
        sw = int(math.ceil(ws[q])) + 1
        sh = int(math.ceil(hs[q])) + 1
        sw = min(sw, int(W))
        sh = min(sh, int(H))
        nx = max(int(W) // sw, 1)
        ny = max(int(H) // sh, 1)
        for iy in range(ny):
            for ix in range(nx):
                si = len(slots)
                slots.append({"bay": bay, "x0": ix * sw, "y0": iy * sh,
                              "w": sw, "h": sh, "busy": []})
                bay_slots[bay].append(si)

    def _earliest(slot, b):
        entry = b.release
        changed = True
        while changed:
            changed = False
            for (a, e) in slot["busy"]:
                if entry < e and a < entry + b.proc:
                    entry = max(entry, e)
                    changed = True
        return entry

    for bid in sorted(range(len(blocks)),
                      key=lambda i: (blocks[i].due, blocks[i].proc)):
        b = blocks[bid]
        cands = []
        for si, slot in enumerate(slots):
            W, H = st.bays[slot["bay"]]
            for k, o in enumerate(b.orients):
                lx0, ly0, lx1, ly1 = o.bbox
                x = slot["x0"] + max(0, math.ceil(-lx0 - 1e-9))
                y = slot["y0"] + max(0, math.ceil(-ly0 - 1e-9))
                if (x + lx1 > slot["x0"] + slot["w"] + 1e-9
                        or y + ly1 > slot["y0"] + slot["h"] + 1e-9):
                    continue
                if x + lx1 > W + 1e-9 or y + ly1 > H + 1e-9:
                    continue
                cands.append((_earliest(slot, b), -b.prefs[slot["bay"]],
                              si, x, y, k, False))
                break
        if not cands:
            for bay, (W, H) in enumerate(st.bays):
                for k, o in enumerate(b.orients):
                    lx0, ly0, lx1, ly1 = o.bbox
                    x = max(0, math.ceil(-lx0 - 1e-9))
                    y = max(0, math.ceil(-ly0 - 1e-9))
                    if x > math.floor(W - lx1 + 1e-9):
                        continue
                    if y > math.floor(H - ly1 + 1e-9):
                        continue
                    entry = b.release
                    changed = True
                    while changed:
                        changed = False
                        for si in bay_slots[bay]:
                            for (a, e) in slots[si]["busy"]:
                                if entry < e and a < entry + b.proc:
                                    entry = max(entry, e)
                                    changed = True
                    cands.append((entry, -b.prefs[bay], bay, x, y, k, True))
                    break
        if not cands:
            continue
        entry, _negp, si, x, y, k, excl = min(cands)
        if excl:
            bay = si
            for sj in bay_slots[bay]:
                slots[sj]["busy"].append((entry, entry + b.proc))
        else:
            bay = slots[si]["bay"]
            slots[si]["busy"].append((entry, entry + b.proc))
        st.add(bid, bay, int(x), int(y), k, entry)
    return st.to_solution()


algorithm = optimize
