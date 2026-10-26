#!/usr/bin/env python3
"""계산량 공정성 실험 D 실행기 v4.1 (친구 머신용).

D1 strict wall-clock (주 검증):
  두 arm 모두 동일 엔진(YR_16, _KLVL=1/_KMAX=6) - 차이는 표현 변환뿐.
  전체 예산 60.0초를 부모 프로세스가 OS 수준에서 강제한다:
    0        탐색 프로세스 spawn (인스턴스 로드·전처리 포함)
    55.0s    소프트 마감 (탐색 프로세스 내부 워치독, 우아한 종료 시도)
    57.0s    하드 마감 (부모가 OS kill - C 확장 실행 중이어도 종료됨)
    60.0s    검증 마감 (검증 프로세스도 부모가 kill; 미완이면 실패 행)
  incumbent와 계측값은 탐색 중 sidecar 파일에 원자적으로 계속 기록되므로
  어느 시점에 kill돼도 직전 최선해가 남는다. 검증까지 총 60.0초를 넘거나
  검증 결과가 infeasible이면 성공 행이 아니라 실패 행으로 기록된다 -
  60초 초과 성공 행과 infeasible 성공 행은 존재할 수 없다.
D1ext (주효과 재측정):
  D1과 동일한 strict 프로토콜을 확장 세트 40개 전체 x 시드 1-20에 적용.
  기존 +2.49% 주효과(40개 x 20시드, 2L=BEST 엔진)를 동일 YR_16 엔진·
  동일 시드 수 조건에서 matched 재추정한다 (약 4.4시간).
D2 고정 질의 예산 진단 (보조):
  인스턴스별 Q* = D1 2L feasibility-query 시드 중앙값. 두 arm 모두 질의
  수가 Q*에 닿는 즉시 하드 종료(래퍼가 예외 발생 - 동기적, 정확).
  주의: 질의당 비용은 표현마다 다르므로 이는 fixed-work가 아니라
  fixed-query 진단이다. CPU time·후보 수를 함께 기록해 보고한다.

실패 정책: 모든 실행 결과는 성공·실패와 무관하게 terminal row로 기록·보존
된다. 재실행 시 실패 행도 완료로 취급하며(재시도 없음), 명시적으로
--retry-failed 를 준 경우에만 실패 행을 다시 돌린다. 분석기는 실패
수·사유·재시도 수를 모두 보고한다.

pair-slot: 한 job = (인스턴스, 시드)의 두 arm을 같은 워커 슬롯에서 연속
실행, 시드 홀짝으로 순서 교대 - 병렬 부하 잡음을 paired 수준에서 상쇄.
벽시계 실험이므로 워커 수는 물리 P-코어 수 이하 권장(기본 6).

사용법 (instance_generator/experiments/ 에 두고):
    python fairness_local.py d1 --smoke          # 1인스턴스x2arm 계측 점검
    python fairness_local.py d1 --workers 6      # 층화 16개 (교차 층위)
    python fairness_local.py d1ext180 --stage1 --workers 6
                                       # 주 실험 1단계: 불안정 8개 x 20시드 (~2.7h)
    python fairness_local.py d1ext180 --verify-stage1
                                       # 1단계 완결성 판정 (목적함수 미출력)
    python fairness_local.py d1ext180 --workers 6
                                       # 통과 시 나머지 32개 이어서 (~10.7h)
    python fairness_local.py d1ext240 --workers 6
                                       # 1단계 실패 시 격상: 40개 전체 @240초
    python fairness_local.py d2 --workers 6      # D1 완전 종료 후에만
    python fairness_local.py d1 --retry-failed   # 실패 행 명시적 재시도
옵션: --with-best-ref  BEST 엔진 2L 참조 arm(2L_ref) 추가 - 엔진 차이
      자체를 측정하는 진단용(응답서한 소재). 기본 꺼짐.
전제: OGC 2026/YR_16 (및 참조 arm 사용 시 BEST), benchmark/klevel_ext·
calib·scale 압축 해제, train/prob_*.json, 같은 폴더에 transforms.py,
fair_search_one.py, fair_check_one.py.
산출물: fairness_d1.jsonl / fairness_d2.jsonl (smoke는 fairness_smoke_d1/d2.jsonl)
집계:   python analyze_fairness.py
"""
import argparse, glob, hashlib, json, os, statistics, sys, tempfile, time
import multiprocessing as mp
import subprocess

from fair_manifest import (EXPECTED_SOLVER_MD5, EXPECTED_CHECKER_MD5,
                           EXPECTED_ENGINE_SHA, EXPECTED_CHECKER_SHA,
                           ENGINE_FILES, EXT40, EXT8, PROB4, SHAL4,
                           STAGE8, SEEDS_D1EXT, INSTANCE_SHA)

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def _first(*cands):
    for c in cands:
        if c and os.path.isdir(c):
            return os.path.abspath(c)
    return None


YR16 = _first(os.path.join(ROOT, 'YR_16'), os.path.join(ROOT, '..', 'YR_16'))
BEST = _first(os.path.join(ROOT, 'smoke_run'), os.path.join(ROOT, '..', 'BEST'))
if YR16 is None:
    raise SystemExit('YR_16 폴더를 찾을 수 없습니다')
if BEST is None:
    raise SystemExit('BEST 폴더를 찾을 수 없습니다 - 고정 심판(checker)이 '
                     'BEST로 명세되어 있어 대체 불가')
REFEREE = BEST                  # 고정 심판: BEST checker (대체 없음)
BEN = os.path.join(ROOT, 'benchmark')

# 동일 엔진 원칙: 두 arm 모두 YR_16 + 동일 설정, 차이는 표현 변환뿐.
COMMON = dict(solver_dir=YR16, nest=True, res=2,
              overrides={'_KLVL': 1, '_KMAX': 6})
ARMS = {
    'KL': dict(COMMON, transform='none'),
    '2L': dict(COMMON, transform='k2'),
}
# 선택 참조 arm (--with-best-ref): 기존 본실험의 2L 구현(BEST 엔진).
ARM_REF = dict(solver_dir=BEST, transform='k2', nest=True, res=2)

# 표본 정의는 fair_manifest.py가 정본이다.

# 스위트별 strict 예산 (soft, hard, check, final) - spawn 기준 상대초.
# strict-60: 대화형 예산(스트레스 실험). strict-180: 동일 규모(150블록·3bay)
# 공식 평가 시간 제한에 맞춘 주 품질 예산. strict-240: 180 실패 시의
# 사전 등록 격상 경로.
PROTO = {
    'fair_d1':       (55.0, 57.0, 59.8, 60.0),
    'fair_d1ext':    (55.0, 57.0, 59.8, 60.0),
    'fair_d1ext180': (170.0, 174.0, 179.5, 180.0),
    'fair_d1ext240': (230.0, 234.0, 239.5, 240.0),
}
D2_CAP, D2_CHECK = 280.0, 60.0               # D2 안전 상한 / 검증 상한
SEEDS_D1, SEEDS_D2 = 10, 5


def build_instances(train_dir):
    paths, missing = [], []
    for name in EXT8:
        p = os.path.join(BEN, 'klevel_ext', name + '.json')
        (paths if os.path.isfile(p) else missing).append(p)
    for sub, name in SHAL4:
        p = os.path.join(BEN, sub, name + '.json')
        (paths if os.path.isfile(p) else missing).append(p)
    for name in PROB4:
        p = os.path.join(train_dir, name + '.json') if train_dir else name
        (paths if train_dir and os.path.isfile(p) else missing).append(p)
    if missing:
        raise SystemExit('인스턴스 누락:\n  ' + '\n  '.join(map(str, missing))
                         + '\n(train 경로는 --train-dir 로 지정)')
    return paths


def latest_rows(path):
    """terminal row 정책: (instance, arm, seed)별 마지막 행. 재시도 수 포함."""
    rows, retries = {}, 0
    if os.path.exists(path):
        for l in open(path):
            l = l.strip()
            if not l:
                continue
            r = json.loads(l)
            key = (r['instance'], r['arm'], r['seed'])
            if key in rows:
                retries += 1
            rows[key] = r
    return rows, retries


def q_star(d1_path, insts, arms):
    """D2 게이트: 모든 인스턴스 x 2L x 시드 1-10이 성공 terminal row여야 함."""
    rows, _ = latest_rows(d1_path)
    names = [os.path.basename(p) for p in insts]
    missing, failed = [], []
    for name in names:
        for s in range(1, SEEDS_D1 + 1):
            r = rows.get((name, '2L', s))
            if r is None:
                missing.append((name, s))
            elif not r.get('ok') or not r.get('feasible'):
                failed.append((name, s, r.get('err', '?')[:40]))
    if missing or failed:
        msg = ['D2 게이트 불충족 - D1의 2L 그리드가 완전하지 않습니다.']
        if missing:
            msg.append('  미실행: %s' % missing[:8])
        if failed:
            msg.append('  실패 terminal row: %s' % failed[:8])
            msg.append('  (실패를 재시도하려면 d1 --retry-failed, '
                       '실패 원인 보고 후 제외 여부는 별도 합의)')
        raise SystemExit('\n'.join(msg))
    out = {}
    for name in names:
        v = [rows[(name, '2L', s)]['feasibility_queries']
             for s in range(1, SEEDS_D1 + 1)]
        out[name] = int(statistics.median(v))
    return out


def _fail_row(suite, inst, arm, seed, err, extra=None):
    row = {'ok': False, 'suite': suite, 'instance': os.path.basename(inst),
           'arm': arm, 'seed': seed, 'err': err,
           'ts': time.strftime('%Y-%m-%d %H:%M:%S')}
    row.update(extra or {})
    return row


def run_arm(suite, inst, arm_name, arm_cfg, seed, qmap):
    """한 arm 실행: 탐색 프로세스(OS 수준 마감) + 검증 프로세스(마감)."""
    d1 = suite in PROTO
    fd, sidecar = tempfile.mkstemp(suffix='.side.json')
    os.close(fd)
    os.unlink(sidecar)
    job = dict(arm_cfg)
    job.update(instance=inst, seed=seed, referee_dir=REFEREE,
               mode='d1' if d1 else 'd2', sidecar=sidecar)
    T0 = time.time()
    if d1:
        t_soft_rel, t_hard_rel, t_chk_rel, t_fin = PROTO[suite]
        job['t_soft'] = T0 + t_soft_rel
        t_hard, t_check_end = T0 + t_hard_rel, T0 + t_chk_rel
    else:
        job['query_budget'] = qmap[os.path.basename(inst)]
        t_hard, t_check_end = T0 + D2_CAP, None
    fd, jobfile = tempfile.mkstemp(suffix='.job.json')
    with os.fdopen(fd, 'w') as f:
        json.dump(job, f)

    killed = False
    errlog = jobfile + '.err'
    try:
        with open(errlog, 'w') as ef:
            p = subprocess.Popen(
                [sys.executable,
                 os.path.join(HERE, 'fair_search_one.py'), jobfile],
                stdout=subprocess.DEVNULL, stderr=ef, text=True)
            try:
                p.wait(timeout=max(t_hard - time.time(), 0.1))
            except subprocess.TimeoutExpired:
                p.kill()       # 하드 마감: OS 수준 종료 (C 확장 중이어도)
                p.wait()
                killed = True
        search_end = time.time()

        try:
            side = json.load(open(sidecar))
        except Exception:
            err = open(errlog).read()[-400:] if os.path.exists(errlog) else ''
            return _fail_row(suite, inst, arm_name, seed,
                             'search produced no sidecar; ' + err,
                             {'stage': 'search-crash'})
        if side.get('solution') is None:
            return _fail_row(suite, inst, arm_name, seed,
                             'no incumbent before %s deadline'
                             % ('hard' if killed else 'soft'),
                             {'stage': 'construction',
                              'search_wall_s': round(search_end - T0, 2),
                              'status': 'killed' if killed else side['status']})

        # 검증 (별도 프로세스, 마감 강제)
        rem = (t_check_end - time.time()) if d1 else D2_CHECK
        if d1 and rem < 0.3:
            return _fail_row(suite, inst, arm_name, seed,
                             'no time left for verification',
                             {'stage': 'verification-window',
                              'search_wall_s': round(search_end - T0, 2)})
        c = subprocess.Popen([sys.executable,
                              os.path.join(HERE, 'fair_check_one.py'), jobfile],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True)
        try:
            cout, cerr = c.communicate(timeout=rem)
        except subprocess.TimeoutExpired:
            c.kill()
            c.communicate()
            return _fail_row(suite, inst, arm_name, seed,
                             'verification did not finish by %.0fs deadline'
                             % (t_fin if d1 else D2_CHECK),
                             {'stage': 'verification-timeout',
                              'search_wall_s': round(search_end - T0, 2)})
        try:
            chk = json.loads(cout.strip().splitlines()[-1])
        except Exception:
            return _fail_row(suite, inst, arm_name, seed,
                             'checker crashed: ' + (cerr or '')[-300:],
                             {'stage': 'checker'})
        if not chk.get('ok'):
            return _fail_row(suite, inst, arm_name, seed, chk.get('err', '?'))

        total_s = time.time() - T0
        diag = {'search_wall_s': round(search_end - T0, 2),
                'status': 'killed' if killed else side['status'],
                'feasibility_queries': side['feasibility_queries'],
                'total_s': round(total_s, 2)}
        if not chk['feasible']:
            return _fail_row(suite, inst, arm_name, seed,
                             'checker infeasible: ' + chk.get('violation', '?')[:200],
                             dict(diag, stage='infeasible'))
        if d1 and total_s > t_fin:
            return _fail_row(suite, inst, arm_name, seed,
                             'exceeded %.1fs total (deadline failure)' % t_fin,
                             dict(diag, stage='deadline'))
        events = side.get('events') or []
        ttfi = round(events[0][0], 2) if events else None
        ttb = None
        oi = side.get('objective_internal')
        if oi is not None:
            for t_rel, v in events:
                if v <= oi + 1e-9:
                    ttb = t_rel
                    break
        row = {
            'ok': True, 'suite': suite,
            'instance': os.path.basename(inst), 'arm': arm_name, 'seed': seed,
            'feasible': chk['feasible'], 'objective': chk['objective'],
            'obj1': chk.get('obj1'), 'obj2': chk.get('obj2'),
            'obj3': chk.get('obj3'), 'objective_internal': oi,
            'status': 'killed' if killed else side['status'],
            'search_wall_s': round(search_end - T0, 2),
            'spawn_overhead_s': round(side['t_proc0'] - T0, 2),
            'pre_s': side.get('pre_s'), 'cpu_s': side.get('cpu_s'),
            'peak_rss_mb': side.get('peak_rss_mb'),
            'check_s': chk.get('check_s'), 'total_s': round(total_s, 2),
            'iterations': side['iterations'],
            'feasibility_queries': side['feasibility_queries'],
            'cand_positions_found': side['cand_positions_found'],
            'scan_backend': side.get('scan_backend'),
            'feasibility_scan_s': side.get('feasibility_scan_s'),
            'time_to_first_incumbent_s': ttfi,
            'time_to_best_s': ttb, 'n_improvements': len(events),
            'transform': arm_cfg['transform'],
            'solver_md5': _md5(arm_cfg['solver_dir']),
            'checker_md5': _md5(REFEREE, 'utils.py'),
            'engine_sha': _build_sha(arm_cfg['solver_dir']),
            'checker_sha': _build_sha(REFEREE),
            'instance_sha': _sha256(inst),
            'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
        }
        if chk.get('violation'):
            row['violation'] = chk['violation']
        if d1:
            row['budget'] = t_fin
        else:
            row['query_budget'] = job['query_budget']
            row['cap'] = D2_CAP
            row['stop_reason'] = ('queries' if side['status'] == 'query_budget'
                                  else 'time_cap' if killed else 'complete')
        return row
    finally:
        for f in (jobfile, sidecar, errlog):
            try:
                os.unlink(f)
            except OSError:
                pass


_HASH = {}


def _md5(d, fn='solver.py'):
    key = (d, fn)
    if key not in _HASH:
        _HASH[key] = hashlib.md5(
            open(os.path.join(d, fn), 'rb').read()).hexdigest()
    return _HASH[key]


def _sha256(path):
    if path not in _HASH:
        _HASH[path] = hashlib.sha256(open(path, 'rb').read()).hexdigest()
    return _HASH[path]


def _build_sha(d):
    """solver.py+myalgorithm.py+utils.py 결합 SHA-256 (manifest와 동일 규약)."""
    key = (d, '__build__')
    if key not in _HASH:
        h = hashlib.sha256()
        for fn in ENGINE_FILES:
            h.update(fn.encode())
            h.update(open(os.path.join(d, fn), 'rb').read())
        _HASH[key] = h.hexdigest()
    return _HASH[key]


def run_pair(args):
    """한 (인스턴스, 시드) pair 실행. JSONL 기록은 부모가 단독 수행한다
    (다중 프로세스 append의 원자성 문제 회피) - 여기서는 행만 반환."""
    suite, inst, seed, arm_names, qmap, arms_all = args
    if len(arms_all) == 2:
        order = ['2L', 'KL'] if seed % 2 else ['KL', '2L']   # 정확히 5:5 교대
    else:
        base = ['2L', 'KL', '2L_ref']
        rot = seed % len(base)      # 3-arm: 시드별 순환(각 arm이 각 위치 순회)
        order = base[rot:] + base[:rot]
    lines = []
    for arm in [x for x in order if x in arm_names]:
        try:
            row = run_arm(suite, inst, arm, arms_all[arm], seed, qmap)
        except Exception as e:
            row = _fail_row(suite, inst, arm, seed, 'runner error: %r' % e)
        lines.append(json.dumps(row))
    return lines


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('suite', choices=['d1', 'd1ext', 'd1ext180', 'd1ext240', 'd2'])
    ap.add_argument('--workers', type=int, default=6,
                    help='물리 P-코어 수 이하 권장 (벽시계 실험)')
    ap.add_argument('--seeds', type=int, default=None)
    ap.add_argument('--train-dir', default=None)
    ap.add_argument('--smoke', action='store_true',
                    help='1인스턴스 x 2arm x 1시드 계측 점검 (별도 파일)')
    ap.add_argument('--stage1', action='store_true',
                    help='d1ext180/240 1단계: 가장 불안정했던 8개 x 20시드만 실행 '
                         '(같은 파일에 기록 - 통과 후 본 명령으로 이어서 32개)')
    ap.add_argument('--verify-stage1', action='store_true',
                    help='1단계 완결성 확인만 출력 (목적함수는 출력하지 않음). '
                         '통과 시 PASS marker를 생성 - 본 실행의 전제 조건')
    ap.add_argument('--resume-stage1', action='store_true',
                    help='중단된 1단계를 이어서 실행 (기존 파일 존재 허용)')
    ap.add_argument('--retry-failed', action='store_true',
                    help='실패 terminal row를 명시적으로 재시도')
    ap.add_argument('--with-best-ref', action='store_true',
                    help='BEST 엔진 2L 참조 arm(2L_ref) 추가 (진단용)')
    ap.add_argument('--dry', action='store_true',
                    help='실행 계획만 출력하고 종료')
    ap.add_argument('--allow-build-mismatch', action='store_true',
                    help='manifest와 다른 솔버/checker 빌드로 강행 (비권장)')
    a = ap.parse_args()

    e_sha, c_sha = _build_sha(YR16), _build_sha(REFEREE)
    print('빌드 검증: YR_16 engine sha %s / BEST checker sha %s'
          % (e_sha[:12], c_sha[:12]))
    if e_sha != EXPECTED_ENGINE_SHA or c_sha != EXPECTED_CHECKER_SHA:
        msg = ('엔진/checker 빌드(3파일 결합 SHA-256)가 manifest와 다릅니다:\n'
               '  engine  %s (기대 %s)\n  checker %s (기대 %s)'
               % (e_sha[:16], EXPECTED_ENGINE_SHA[:16],
                  c_sha[:16], EXPECTED_CHECKER_SHA[:16]))
        if a.allow_build_mismatch:
            print('!! 경고(무시하고 진행): ' + msg)
        else:
            raise SystemExit(msg + '\n(의도된 변경이면 --allow-build-mismatch)')

    arms_all = dict(ARMS)
    if a.with_best_ref:
        arms_all['2L_ref'] = ARM_REF

    train = a.train_dir or _first(os.path.join(ROOT, '..', 'train'),
                                  os.path.join(ROOT, 'train'))
    if a.smoke:
        if a.suite.startswith('d1ext'):
            raise SystemExit('smoke는 d1/d2로 실행하세요 (프로토콜 동일)')
        insts = [os.path.join(BEN, 'calib', 'C_L_n100_s1.json')]
        seeds = [1]
        OUT = os.path.join(HERE, 'fairness_smoke_%s.jsonl' % a.suite)
    elif a.suite in ('d1ext180', 'd1ext240'):
        names = STAGE8 if a.stage1 else EXT40
        missing = [n for n in names
                   if not os.path.isfile(os.path.join(BEN, 'klevel_ext', n + '.json'))]
        if missing:
            raise SystemExit('klevel_ext 인스턴스 누락: %s' % missing)
        insts = [os.path.join(BEN, 'klevel_ext', n + '.json') for n in names]
        seeds = list(range(1, (a.seeds or SEEDS_D1EXT) + 1))
        OUT = os.path.join(HERE, 'fairness_%s.jsonl' % a.suite)
        MARK = OUT + '.stage1pass.json'
        REQ_FIELDS = ('time_to_first_incumbent_s', 'peak_rss_mb', 'cpu_s',
                      'feasibility_queries', 'total_s')
        if a.verify_stage1:
            rows, retries = latest_rows(OUT)
            lim = PROTO['fair_' + a.suite][3]
            exp_suite = 'fair_' + a.suite
            expect = {(n + '.json', arm, sd) for n in STAGE8
                      for arm in ('KL', '2L')
                      for sd in range(1, SEEDS_D1EXT + 1)}
            bad, miss = [], []
            extras = sorted(set(rows) - expect)
            for key in sorted(expect):
                r = rows.get(key)
                if r is None:
                    miss.append(key)
                    continue
                why = None
                if not r.get('ok'):
                    why = str(r.get('err', r.get('stage', '?')))[:40]
                elif not r.get('feasible'):
                    why = 'infeasible'
                elif (r.get('total_s') or 0) > lim:
                    why = 'over limit'
                elif r.get('suite') != exp_suite:
                    why = 'suite mismatch: %s' % r.get('suite')
                elif r.get('budget') != lim:
                    why = 'budget mismatch: %s' % r.get('budget')
                elif r.get('engine_sha') != EXPECTED_ENGINE_SHA \
                        or r.get('checker_sha') != EXPECTED_CHECKER_SHA:
                    why = 'build sha mismatch'
                elif r.get('instance_sha') != INSTANCE_SHA.get(key[0][:-5]):
                    why = 'instance sha mismatch'
                else:
                    for fld in REQ_FIELDS:
                        if r.get(fld) is None:
                            why = 'missing field: ' + fld
                            break
                if why:
                    bad.append(key + (why,))
            print('1단계 완결성: 기대 %d셀, 미실행 %d, 부적합 %d, '
                  '기대 밖 추가 %d, 재시도 %d'
                  % (len(expect), len(miss), len(bad), len(extras), retries))
            for x in (miss[:5] + bad[:10] + extras[:5]):
                print('  ', x)
            if miss or bad or extras or retries:
                if a.suite == 'd1ext240':
                    print('판정: FAIL - strict-240에서도 완결 실패. 사전 규칙상 '
                          '추가 격상 없이 프로토콜 실패로 중단하고 결과를 그대로 '
                          '보고할 것 (선택 재시도 금지)')
                else:
                    print('판정: FAIL - 사전 등록 규정에 따라 선택 재시도 없이 '
                          'strict-240으로 40개 전체 재실행 (suite: d1ext240)')
                sys.exit(1)
            _raw = open(OUT, 'rb').read()
            with open(MARK, 'w') as f:
                json.dump({'stage1_bytes': len(_raw),
                           'stage1_prefix_sha256':
                               hashlib.sha256(_raw).hexdigest(),
                           'cells': len(expect),
                           'passed_at': time.strftime('%Y-%m-%d %H:%M:%S')}, f)
            print('판정: PASS - marker 기록(%s). 같은 명령(--stage1 제거)으로 '
                  '나머지 32개 이어서 실행' % os.path.basename(MARK))
            sys.exit(0)
        if a.stage1:
            if os.path.exists(MARK):
                raise SystemExit('1단계는 이미 PASS 판정됨(marker 존재) - '
                                 '본 실행으로 진행하세요')
            if os.path.exists(OUT) and not a.resume_stage1:
                raise SystemExit('기존 출력 파일이 있습니다: %s\n'
                                 '이전 실행과의 혼입을 막기 위해 중단합니다. '
                                 '중단된 1단계를 잇는 경우에만 --resume-stage1, '
                                 '아니면 파일을 옮기고 다시 시작하세요' % OUT)
        else:
            # 본 실행: 최초·재개·--dry를 가리지 않고 매번, 1단계 구간
            # (marker에 기록된 바이트 길이의 prefix)의 SHA-256을 읽기 전용으로
            # 재검사한다. marker는 여기서 절대 변경되지 않는다.
            if not os.path.exists(MARK):
                raise SystemExit('1단계 PASS marker가 없습니다 - 순서: '
                                 '--stage1 실행 -> --verify-stage1 (PASS) -> 본 실행')
            mark = json.load(open(MARK))
            n1 = int(mark.get('stage1_bytes', -1))
            if n1 <= 0 or not os.path.exists(OUT) \
                    or os.path.getsize(OUT) < n1:
                raise SystemExit('출력 파일이 1단계 PASS 시점보다 작거나 없습니다 - '
                                 '--verify-stage1 재판정 후 진행하세요')
            with open(OUT, 'rb') as f:
                prefix = f.read(n1)
            if hashlib.sha256(prefix).hexdigest() != mark.get('stage1_prefix_sha256'):
                raise SystemExit('1단계 구간(파일 앞 %d바이트)이 PASS 시점과 '
                                 '다릅니다 - 오염 가능성, 실행 차단. '
                                 '--verify-stage1 재판정 필요' % n1)
    elif a.suite == 'd1ext':
        found = {os.path.basename(f)[:-5]
                 for f in glob.glob(os.path.join(BEN, 'klevel_ext', '*.json'))}
        if found != set(EXT40):
            raise SystemExit('klevel_ext 폴더가 manifest EXT40과 다릅니다.\n'
                             '  누락: %s\n  추가: %s'
                             % (sorted(set(EXT40) - found)[:6],
                                sorted(found - set(EXT40))[:6]))
        insts = [os.path.join(BEN, 'klevel_ext', n + '.json') for n in EXT40]
        seeds = list(range(1, (a.seeds or SEEDS_D1EXT) + 1))
        OUT = os.path.join(HERE, 'fairness_d1ext.jsonl')
    else:
        insts = build_instances(train)
        seeds = list(range(1, (a.seeds or (SEEDS_D1 if a.suite == 'd1'
                                           else SEEDS_D2)) + 1))
        OUT = os.path.join(HERE, 'fairness_%s.jsonl' % a.suite)
    suite = 'fair_' + a.suite

    qmap = None
    if a.suite == 'd2':
        d1_path = os.path.join(HERE, 'fairness_d1.jsonl')
        if a.smoke:
            rows, _ = latest_rows(d1_path)
            qmap = {os.path.basename(insts[0]): 20000}
        else:
            qmap = q_star(d1_path, insts, arms_all)

    rows, _ = latest_rows(OUT)
    jobs = []
    for path in insts:
        name = os.path.basename(path)
        for s in seeds:
            pend = []
            for arm in arms_all:
                r = rows.get((name, arm, s))
                if r is None or (a.retry_failed and not r.get('ok')):
                    pend.append(arm)
            if pend:
                jobs.append((suite, path, s, pend, qmap, arms_all))
    per_pair = len(arms_all) * (150 if a.suite == 'd2'
                                else PROTO['fair_' + a.suite][3])
    print('%s: %d쌍(pair) 실행 예정 (terminal row %d 스킵), 워커 %d 기준 약 %.1f시간'
          % (suite, len(jobs), len(rows), a.workers,
             len(jobs) * per_pair / max(a.workers, 1) / 3600))
    if a.dry:
        try:
            for j in jobs[:20]:
                print('  ', os.path.basename(j[1]), 's%d' % j[2], j[3])
        except OSError:
            pass
        sys.exit(0)
    if not jobs:
        print('실행할 것이 없습니다. (실패 재시도는 --retry-failed)')
        sys.exit(0)
    with mp.Pool(a.workers) as p, open(OUT, 'a') as out_f:
        for k, lines in enumerate(p.imap_unordered(run_pair, jobs)):
            for line in lines:              # JSONL 기록은 부모 단독 (원자성)
                out_f.write(line + '\n')
            out_f.flush()
            print('pair done %d/%d' % (k + 1, len(jobs)), flush=True)
    print('ALL DONE - %s 회수 요망' % os.path.basename(OUT))
