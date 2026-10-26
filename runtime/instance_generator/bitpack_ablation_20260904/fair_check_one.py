#!/usr/bin/env python3
"""검증 전용 프로세스 (fairness 실험 D). fairness_local.py가 spawn한다.

usage: python fair_check_one.py <jobfile.json>

sidecar의 incumbent를 원본 인스턴스에 대해 고정 심판으로 채점하고
stdout 마지막 줄에 결과 JSON을 출력한다. 부모가 검증 마감(60초 지점)에
OS 수준으로 kill할 수 있으며, 그 경우 부모가 실패 행을 기록한다.
"""
import importlib.util, json, os, sys, time

job = json.load(open(sys.argv[1]))
side = json.load(open(job['sidecar']))
prob = json.load(open(job['instance']))

if side.get('solution') is None:
    print(json.dumps({'ok': False, 'err': 'no incumbent in sidecar'}))
    sys.exit(0)

spec = importlib.util.spec_from_file_location(
    'ref_utils', os.path.join(os.path.abspath(job['referee_dir']), 'utils.py'))
ref = importlib.util.module_from_spec(spec)
sys.modules['ref_utils'] = ref
spec.loader.exec_module(ref)

t0 = time.time()
res = ref.check_feasibility(prob, side['solution'])
check_s = time.time() - t0

feas = bool(res.get('feasible', res.get('is_feasible')))
out = {'ok': True, 'feasible': feas,
       'objective': float(res.get('objective')) if feas else None,
       'obj1': res.get('obj1'), 'obj2': res.get('obj2'),
       'obj3': res.get('obj3'), 'check_s': round(check_s, 2)}
if not feas:
    out['violation'] = str(res.get('violations'))[:300]
print(json.dumps(out))
