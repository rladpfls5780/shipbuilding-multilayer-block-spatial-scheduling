#!/usr/bin/env python3
"""탐색 전용 프로세스 (fairness 실험 D). fairness_local.py가 spawn한다.

usage: python fair_search_one.py <jobfile.json>

이 프로세스는 탐색만 한다 - 검증은 부모가 fair_check_one.py로 별도 실행.
부모가 hard deadline에 OS 수준으로 kill할 수 있으므로, 최선해와 계측값을
sidecar 파일에 계속 기록한다(개선 시점마다 + 1초 심박, 원자적 교체).
따라서 어느 시점에 죽어도 sidecar에는 직전 incumbent와 계측이 남는다.

job 필드: instance, solver_dir, referee_dir(미사용), transform, nest, res,
  overrides, seed, mode(d1|d2), sidecar(경로),
  t_soft(epoch; d1 소프트 마감 - 비동기 예외로 우아한 조기 종료 시도),
  query_budget(d2 전용; feasibility-query 수가 닿는 즉시 하드 종료)

sidecar 스키마(JSON 1개):
  status        searching | done | soft_enforced | query_budget
  objective_internal, solution   현재 incumbent (없으면 null)
  iterations, feasibility_queries, cand_positions_found
  events        [[t_rel, obj], ...] 개선 이벤트 (time-to-best 계산용)
  pre_s, cpu_s, t_proc0, solve_s(종료 시)
"""
import ctypes, json, math, os, sys, threading, time

import numpy as np
from numba import njit

HERE = os.path.dirname(os.path.abspath(__file__))
job = json.load(open(sys.argv[1]))
SIDECAR = job['sidecar']
t_proc0 = time.time()

prob = json.load(open(job['instance']))
sys.path.insert(0, os.path.abspath(job['solver_dir']))
import solver  # noqa: E402
sys.path.insert(0, HERE)
from transforms import apply_transform  # noqa: E402

tprob = apply_transform(prob, job.get('transform', 'none'))
solver._RES = int(job.get('res', 2))
solver._NEST = bool(job.get('nest', True))
SCAN_BACKEND = job.get('scan_backend')
if SCAN_BACKEND not in ('packed', 'boolean', 'sparse_cell'):
    raise ValueError('scan_backend must be packed, boolean, or sparse_cell')
if not getattr(solver, '_HAS_NUMBA', False):
    raise RuntimeError('Numba is required so non-scan acceleration is identical')
# Keep all non-scan acceleration enabled in both arms.  The wrapper below
# changes _USE_NUMBA only for the duration of feasible_positions().
solver._USE_NUMBA = True
for k, v in (job.get('overrides') or {}).items():
    setattr(solver, k, v)


class _Enforce(BaseException):
    """마감 신호. 솔버의 광역 except Exception에 삼켜지지 않도록
    BaseException 상속 (양 솔버 모두 bare except 없음 확인)."""


# --- sidecar ---------------------------------------------------------------
_LOCK = threading.Lock()
STATE = {'status': 'searching', 'objective_internal': None, 'solution': None,
         'iterations': 0, 'feasibility_queries': 0, 'cand_positions_found': 0,
         'events': [], 'pre_s': None, 'cpu_s': 0.0, 't_proc0': t_proc0,
         'solve_s': None, 'peak_rss_mb': None,
         'scan_backend': SCAN_BACKEND, 'feasibility_scan_s': 0.0}


def _peak_rss_mb():
    try:
        import resource
        return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)
    except Exception:
        pass
    try:
        class _PMC(ctypes.Structure):
            _fields_ = [('cb', ctypes.c_uint32), ('PageFaultCount', ctypes.c_uint32),
                        ('PeakWorkingSetSize', ctypes.c_size_t),
                        ('WorkingSetSize', ctypes.c_size_t),
                        ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),
                        ('QuotaPagedPoolUsage', ctypes.c_size_t),
                        ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),
                        ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
                        ('PagefileUsage', ctypes.c_size_t),
                        ('PeakPagefileUsage', ctypes.c_size_t)]
        pmc = _PMC()
        pmc.cb = ctypes.sizeof(_PMC)
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        fn = k32.K32GetProcessMemoryInfo
        fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PMC), ctypes.c_uint32]
        fn.restype = ctypes.c_int
        if fn(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
            return round(pmc.PeakWorkingSetSize / 1048576.0, 1)
    except Exception:
        pass
    return None


def _flush():
    tmp = SIDECAR + '.tmp'
    with _LOCK:
        STATE['cpu_s'] = round(time.process_time(), 2)
        STATE['peak_rss_mb'] = _peak_rss_mb()
        blob = json.dumps(STATE)
    with open(tmp, 'w') as f:
        f.write(blob)
    os.replace(tmp, SIDECAR)          # 원자적 교체 (Windows 포함)


def _heartbeat():
    while STATE['status'] == 'searching':
        time.sleep(1.0)
        try:
            _flush()
        except Exception:
            pass


# --- 계측 래퍼 (양 arm 동일 적용, 솔버 수정 없음) ---------------------------
qbudget = int(job['query_budget']) if job.get('query_budget') else None
_orig_fp = solver.State.feasible_positions


@njit(cache=False, fastmath=False)
def _scan_sparse_cell_k(occs, levels, mask_rows, mask_cols, r_base, nrow,
                        c_base, ncol, resolution, out_r, out_c, limit):
    """Row-major sparse-cell scan with the packed kernel's early-stop rule."""
    count = 0
    for jr in range(nrow):
        rr = r_base + resolution * jr
        for col_index in range(ncol):
            cc = c_base + resolution * col_index
            feasible = True
            for index in range(levels.shape[0]):
                if occs[levels[index],
                        rr + mask_rows[index],
                        cc + mask_cols[index]]:
                    feasible = False
                    break
            if feasible:
                out_r[count] = jr
                out_c[count] = col_index
                count += 1
                if count >= limit:
                    return count
    return count


_SPARSE_MASK_CACHE = {}


def _sparse_mask_cells(orient, levels):
    key = (id(orient), levels)
    value = _SPARSE_MASK_CACHE.get(key)
    if value is None:
        masks = np.ascontiguousarray(orient.mlv[:levels], dtype=np.bool_)
        active = np.ascontiguousarray(orient.lvc[:levels], dtype=np.int64)
        active_masks = masks & active[:, None, None].astype(np.bool_)
        lev, rows, cols = np.nonzero(active_masks)
        value = tuple(np.ascontiguousarray(v, dtype=np.int64)
                      for v in (lev, rows, cols))
        _SPARSE_MASK_CACHE[key] = value
    return value


def _sparse_fp(self, bay, orient, entry, ex, limit=0):
    """Compiled sparse-cell counterpart using the same packed occupancy state."""
    if not self.usek:
        raise RuntimeError('E5 sparse_cell is defined for K-level states only')
    width, height = self.bays[bay]
    lx0, ly0, lx1, ly1 = orient.bbox
    x_lo = max(0, math.ceil(-lx0 - 1e-9))
    x_hi = math.floor(width - lx1 + 1e-9)
    y_lo = max(0, math.ceil(-ly0 - 1e-9))
    y_hi = math.floor(height - ly1 + 1e-9)
    if x_lo > x_hi or y_lo > y_hi:
        return None
    mh, mw = orient.mask.shape
    self.ensure_T(ex)
    resolution = self.R
    height_cells, width_cells = resolution * height, resolution * width
    r_base = resolution * y_lo + orient.oy
    c_base = resolution * x_lo + orient.ox
    if r_base < 0 or c_base < 0:
        return None
    nrow = min(y_hi - y_lo,
               (height_cells - mh - r_base) // resolution) + 1
    ncol = min(x_hi - x_lo,
               (width_cells - mw - c_base) // resolution) + 1
    if nrow <= 0 or ncol <= 0:
        return None

    solver._ensure_packed(orient)
    packed = self.occ_window_k(bay, entry, ex)
    levels = int(orient.mshL.shape[0])
    cache = getattr(self, '_e5_sparse_occ_cache', None)
    if cache is None:
        cache = {}
        self._e5_sparse_occ_cache = cache
    cache_key = (bay, entry, ex, self._occ_ver[bay], levels, width_cells)
    cells = cache.get(cache_key)
    if cells is None:
        cells = np.ascontiguousarray(np.stack([
            solver._unpack_rows(packed[level], width_cells)
            for level in range(levels)
        ]), dtype=np.bool_)
        if len(cache) >= 8:
            cache.clear()
        cache[cache_key] = cells

    lev, mask_rows, mask_cols = _sparse_mask_cells(orient, levels)
    maximum = nrow * ncol
    cap = maximum if limit <= 0 else min(maximum, limit)
    out_r = np.empty(cap, dtype=np.int64)
    out_c = np.empty(cap, dtype=np.int64)
    count = _scan_sparse_cell_k(
        cells, lev, mask_rows, mask_cols, r_base, nrow, c_base, ncol,
        resolution, out_r, out_c, cap)
    if count == 0:
        return None
    return x_lo + out_c[:count], y_lo + out_r[:count]


def _fp(self, *a, **k):
    STATE['feasibility_queries'] += 1
    t0 = time.perf_counter()
    old = solver._USE_NUMBA
    solver._USE_NUMBA = (SCAN_BACKEND != 'boolean')
    try:
        if SCAN_BACKEND == 'sparse_cell':
            res = _sparse_fp(self, *a, **k)
        else:
            res = _orig_fp(self, *a, **k)
    finally:
        solver._USE_NUMBA = old
        STATE['feasibility_scan_s'] += time.perf_counter() - t0
    if res is not None:
        try:
            STATE['cand_positions_found'] += len(res[0])
        except Exception:
            pass
    if qbudget is not None and STATE['feasibility_queries'] >= qbudget:
        raise _Enforce('query_budget')
    return res


solver.State.feasible_positions = _fp

if hasattr(solver, 'ruin_recreate'):
    _orig_rr = solver.ruin_recreate

    def _rr(*a, **k):
        STATE['iterations'] += 1
        return _orig_rr(*a, **k)
    solver.ruin_recreate = _rr

_best = [float('inf')]
_orig_obj = solver.State.objective


def _obj(self):
    v = _orig_obj(self)
    if v < _best[0]:
        _best[0] = v
        with _LOCK:
            STATE['objective_internal'] = float(v)
            STATE['events'].append([round(time.time() - t_proc0, 2), float(v)])
            try:
                STATE['solution'] = self.to_solution()
            except Exception:
                pass
        try:
            _flush()
        except Exception:
            pass
    return v


solver.State.objective = _obj

# --- 소프트 워치독 (d1): t_soft에 비동기 예외로 우아한 종료 시도 ------------
# 주의: C 확장 실행 중에는 즉시 전달되지 않을 수 있다 - 그래서 진짜 마감은
# 부모의 OS 수준 kill(t_hard)이고, 이 워치독은 가능하면 곱게 끝내는 장치다.
t_soft = job.get('t_soft')
if t_soft:
    def _fire():
        while STATE['status'] == 'searching':
            rem = t_soft - time.time()
            if rem <= 0:
                break
            time.sleep(min(rem, 0.2))
        if STATE['status'] == 'searching':
            ctypes.pythonapi.PyThreadState_SetAsyncExc(
                ctypes.c_ulong(_MAIN_TID), ctypes.py_object(_Enforce))
    _MAIN_TID = threading.get_ident()
    threading.Thread(target=_fire, daemon=True).start()

threading.Thread(target=_heartbeat, daemon=True).start()

# --- 탐색 ------------------------------------------------------------------
seed = int(job['seed'])
deadline = t_soft if t_soft else time.time() + 10 ** 7
status = 'done'
try:
    tp0 = time.time()
    blocks = solver.preprocess(tprob)
    STATE['pre_s'] = round(time.time() - tp0, 2)
    obj_i, sol = solver.solve_single(tprob, blocks, seed, deadline)
    with _LOCK:
        if obj_i is not None:
            STATE['objective_internal'] = float(obj_i)
            STATE['solution'] = sol
except _Enforce as e:
    status = 'query_budget' if str(e) == 'query_budget' else 'soft_enforced'
except TimeoutError:
    status = 'soft_enforced'

STATE['status'] = status
STATE['solve_s'] = round(time.time() - t_proc0, 2)
_flush()
