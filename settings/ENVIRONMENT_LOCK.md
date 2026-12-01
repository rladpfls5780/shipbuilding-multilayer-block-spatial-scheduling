# G6·G8 실험 환경 기록

> **상태: G6 동결 후보 확정.** 이 파일 자체는 환경 명세다. 실제 동결 시점과 실행 파일 hash는 각 gate의 사전 동결 manifest가 확정한다.

단위시험과 계획된 정식 실험은 다음 한 대의 컴퓨터에서 수행한다.

| 항목 | 값 |
|---|---|
| OS | Windows 11, build 22631 |
| CPU | Intel Core i7-14700 |
| CPU cores | 20 physical, 28 logical |
| Memory | 68,470,398,976 bytes installed/visible at audit time |
| Power plan | Balanced (`381b4222-f694-41f0-9685-ff5bb260df2e`) |
| Python | 3.12.3, conda-forge build |
| NumPy | 2.3.1 |
| Shapely | 2.1.2 |
| SciPy | 1.17.1 |
| NetworkX | 3.6.1 |

- 단위시험 명령: `python -B -m unittest discover -s tests\unit -v`
- G6 순서: `freeze_g6_protocol.py` → `generate_g6_traces.py` → `audit_g6_trace_freeze.py` → `run_g6_equivalence.py` → `run_g6_benchmark.py` → `verify_g6_results.py`.
- 속도 실험 process는 `OMP_NUM_THREADS=1`, `MKL_NUM_THREADS=1`, `OPENBLAS_NUM_THREADS=1`, `NUMEXPR_NUM_THREADS=1`, `PYTHONHASHSEED=0`으로 고정한다.
- 속도 반복은 새 process에서 9회 수행하고 Reference/M2의 선후를 교대한다. 별도 warm-up replay 1회는 측정값에 포함하지 않는다.
- timer는 `time.perf_counter_ns`를 사용한다. 실행 중 자동 업데이트, 동기화와 사용자 foreground 작업을 중지하고 동일 전원 계획을 유지한다.
- Immutable local mask catalog는 모든 block–orientation을 미리 materialize한다. 생성시간은 별도 기록한다.
- 각 방법의 warm-up 뒤 translated-mask memoization과 evaluator-local mutable cache를 비운다. Local mask catalog만 유지한다.
- 검사 QPS에는 trace I/O·로그·digest 검증을 제외하고 state 갱신, cache 구성·조회, graph·bit 판정과 rollback을 포함한다.
- 같은 컴퓨터와 같은 환경에서 320개 계획 run을 수행한다.
- 환경이 바뀌면 speed 실험과 wall-clock 최적화 실험은 처음부터 다시 수행한다.
