# STORM Gurobi 7,200초 Exact Validation 실험 설계 v2

작성일: 2026-08-27

개정 내용: tiny exact proof set, root-relaxation 진단, 정량적 단계 진행 게이트, 공통 warm-start 300초 기준선, 300~7,200초 수렴 궤적 기록을 필수화하였다.

## 1. 실험 목적

현재 원고의 Gurobi 실험은 single-bay exact set의 layer-aware 모형과 2L-constrained 모형을 인스턴스당 300초 동안 비교한다. 현재 결과는 다음과 같다.

- 양 모형 모두 incumbent를 찾은 7개 인스턴스: layer-aware 기준 3승·2무·2패
- layer-aware만 incumbent를 찾은 인스턴스: 2개
- 나머지 9개 인스턴스: 양 모형 모두 incumbent 없음
- incumbent를 찾은 실행의 잔여 MIP gap: 49~79%
- 모든 incumbent는 공식 checker를 통과하고 checker objective와 Gurobi objective가 일치

이 결과는 MILP formulation과 checker의 정합성을 점검하는 데는 유효하지만, 어느 표현의 최적 목적함수가 우수한지 판단하기에는 부족하다. 본 후속 실험의 목적은 제한시간을 7,200초로 확대하고 공통 feasible MIP start를 제공하여 다음을 확인하는 것이다.

1. 적어도 작은 인스턴스에서 양 모형의 최적성을 증명할 수 있는가?
2. 최적성이 증명될 때 이론적 포함관계인 `KL optimum ≤ 2L optimum`이 구현에서도 확인되는가?
3. 최적성이 증명되지 않더라도 bound와 gap이 충분히 축소되는가?
4. 장시간에도 gap이 유지된다면 병목이 시간 부족인지 formulation의 약한 relaxation 및 대칭성인지 구분할 수 있는가?

## 2. 비교 모형

### 2.1 2L-constrained

블록의 다층 형상을 base layer와 모든 upper layer의 합집합으로 보수적으로 축약한 표현을 사용한다. 이 표현에서 feasible한 해는 원본 layer-aware 표현에서도 feasible하다.

### 2.2 Layer-aware

모든 실제 layer의 점유 형상을 구분하는 full K-level 표현을 사용한다. Layer-aware 모형의 feasible set은 2L-constrained 모형의 feasible set을 포함한다.

따라서 최적해가 모두 증명되면 다음 관계가 반드시 성립해야 한다.

```text
Optimal objective(layer-aware) <= Optimal objective(2L-constrained)
```

최적성이 증명되지 않은 best incumbent는 이 관계를 만족하지 않을 수 있으며, 이는 모형의 이론적 열세가 아니라 제한시간 내 MIP 탐색 편차다.

## 3. 공통 실행 조건

| 항목 | 설정 |
|---|---|
| Gurobi 버전 | 13.0.2 |
| TimeLimit | 7,200초 |
| Threads | 12 |
| Seed | 고정값 1 |
| MIPGap | `1e-4` |
| MIPGapAbs | 스케일링 후 목적함수 적분성이 증명된 경우에만 `0.5`, 그렇지 않으면 설정하지 않음 |
| Presolve, cuts, heuristics | 두 모형 모두 동일한 기본 설정 |
| MIPFocus | 기본값 유지; `MIPFocus=3`은 별도 sensitivity에서만 사용 |
| 실행 방식 | 한 시점에 한 모형만 실행하는 직렬 paired 실행 |
| 비교 순서 | replicate 또는 instance별로 arm 순서를 교대 |
| checker | 기존 원고와 동일한 공식 checker |
| 재시도 | 선택 재시도 금지 |
| 하드웨어 | 기존 원고와 동일한 전용 머신 |

실험 중 다른 고부하 작업을 수행하지 않는다. 실행 전 solver, formulation builder, instance, checker의 SHA-256을 기록한다.

모든 장기 실행은 300, 900, 1,800, 3,600, 7,200초 시점의 incumbent, best bound, gap, node 수, work units를 callback 또는 로그 파서로 저장한다. 최종 값만 기록하는 실행은 완료된 실험으로 인정하지 않는다.

## 4. 공통 MIP Start

### 4.1 원칙

두 모형에는 동일한 2L-feasible 해를 MIP start로 제공한다.

2L-constrained 표현은 원본 표현보다 보수적이므로, 2L에서 feasible한 해는 layer-aware에서도 feasible하다. 따라서 동일한 2L 해를 두 모형에 제공하면 다음 효과가 있다.

- 양 모형이 동일한 초기 incumbent에서 출발
- `no incumbent` 현상을 제거하거나 크게 줄임
- 7,200초를 feasible 해 발견보다 bound 개선과 최적성 증명에 집중
- warm-start 품질 차이로 인한 비교 편향 방지

### 4.2 MIP Start 수용 조건

- 동일한 bay, orientation, position, entry, exit 결정을 두 모형에 전달
- 두 모형의 후보 grid에 정확히 매핑되는 해만 사용
- 실행 전 공식 checker로 feasible 판정
- Gurobi log에서 MIP start 수용 여부와 초기 objective를 기록
- 어느 한 모형이 start를 거부하면 해당 pair를 기술적 실패로 표시하고 원인을 확인
- 한 arm에만 다른 start를 제공하지 않음

### 4.3 공통 warm-start 300초 기준선

기존 300초 결과가 warm start 없이 생성됐다면 7,200초 결과와 직접적인 시간 민감도 비교에 사용하지 않는다. 각 Stage의 장기 실행 전에 같은 공통 MIP start와 같은 Gurobi 설정으로 300초 기준선을 다시 측정한다.

- 300초 기준선과 7,200초 실행은 동일 instance·arm·start·parameter를 사용한다.
- 기존 원고의 300초 표는 역사적 결과로 보존하되, 장기 실험의 gap 감소율은 새 warm-start 300초 기준으로 계산한다.
- 새 300초 기준선도 공식 checker 검증과 전체 로그 저장을 거친다.

## 5. 단계별 실행 계획

single-bay exact set 18개와 두 모형을 모두 7,200초로 실행하면 최악의 직렬 실행시간은 약 72시간이다. 먼저 formulation correctness를 최적성까지 확인할 수 있는 tiny proof set을 실행하고, 기존 exact set은 정량적 게이트를 통과할 때만 확장한다.

### Stage 0A: Tiny exact proof set 생성 및 검증

```text
n in {5, 8}
rho* in {0.25, 0.45}
replicate = 1~3
```

- 총 인스턴스: 12개
- 총 실행 수: 12개 × 2모형 = 24회
- 역할: 품질 일반화가 아니라 formulation correctness와 optimal dominance의 exact proof
- 기존 generator의 동일 형상·시간창·목적함수 규칙을 사용하고 master seed와 생성 manifest를 고정
- 두 모형 모두 동일한 후보 position·orientation·entry-time grid 사용

Tiny set을 후속 결과에 맞춰 선택하지 않는다. 위의 전체 factor grid를 생성하고 성공 사례만 선별 보고하지 않는다.

### Stage 0B: Root-relaxation 및 모형 구조 진단

각 tiny instance와 Stage A instance의 두 모형에서 다음을 장기 실행 전에 측정한다.

- 변수 수, 이진변수 수, 제약 수, nonzero 수
- root LP objective
- 공통 warm-start objective
- root gap
- root cut 종료 후 best bound
- presolve 제거 변수·제약 수
- numerical warning, symmetry 정보, node-file 사용 여부

root gap이 대부분 50% 이상이거나 root cut 이후에도 bound가 거의 움직이지 않으면, 7,200초 brute-force 확장보다 formulation strengthening을 우선한다.

### Stage 0 완료 기준

- 모든 tiny instance에서 두 모형의 common MIP start가 수용되고 checker를 통과
- tiny set에서 양 모형 모두 OPTIMAL인 pair가 최소 6개 존재
- 최적 pair 모두에서 `layer-aware optimum <= 2L-constrained optimum` 성립
- 위 조건이 충족되지 않으면 Stage A 전에 formulation 또는 start mapping을 수정

### Stage A: 희소 n=10 인스턴스

```text
n = 10, rho* = 0.25, replicate 1~3
```

- 실행 수: 3개 × 2모형 = 6회
- 최악 실행시간: 12시간
- 각 실행 전에 동일 조건의 300초 warm-start 기준선 생성
- 목적: 기존 exact set에서 최적성 및 gap 수렴 가능성 확인

### Stage A 정량적 진행 게이트

다음 조건 중 하나 이상을 만족할 때만 Stage B로 진행한다.

- 3 pair 중 최소 1 pair에서 양 모형 모두 OPTIMAL
- 6개 formulation 중 최소 4개가 최종 relative MIP gap 5% 이하
- warm-start 300초 기준선 대비 7,200초 최종 gap의 중앙값이 50% 이상 감소

다음 중 하나라도 해당하면 Stage B를 중단하고 formulation 강화를 우선한다.

- 6개 formulation의 최종 gap 중앙값이 25% 초과
- 마지막 3,600초 동안 best bound 개선이 초기 gap의 5% 미만
- 공통 MIP start가 수용됐는데도 node 탐색이 구조적으로 정체
- 반복적인 numerical warning 또는 메모리·node-file 병목 발생

### Stage B: 나머지 n=10 인스턴스

```text
n = 10, rho* = 0.45, replicate 1~3
```

- 실행 수: 3개 × 2모형 = 6회
- 누적 최악 실행시간: 24시간
- Stage A 게이트를 통과한 경우에만 실행
- 밀도 증가에 따른 root gap, 수렴 속도, 최적성 변화를 평가

### Stage B 정량적 진행 게이트

n=15로 진행하려면 n=10 전체에서 다음 중 하나를 만족해야 한다.

- 전체 6 pair 중 최소 3 pair에서 양 모형 모두 OPTIMAL
- 12개 formulation 중 최소 8개가 최종 gap 10% 이하
- 12개 formulation의 최종 gap 중앙값이 10% 이하

### Stage C: n=15 인스턴스

```text
n = 15, rho* in {0.25, 0.45}, replicate 1~3
```

- 실행 수: 6개 × 2모형 = 12회
- 추가 최악 실행시간: 24시간
- Stage B 게이트를 통과한 경우에만 실행

### Stage D: n=20 인스턴스

```text
n = 20, rho* in {0.25, 0.45}, replicate 1~3
```

- 실행 수: 6개 × 2모형 = 12회
- 추가 최악 실행시간: 24시간
- n=15에서 최종 gap 중앙값 15% 이하 또는 양 모형 OPTIMAL pair가 1개 이상일 때만 실행

## 6. 필수 기록 항목

각 실행에 대해 다음을 JSONL 또는 CSV로 저장한다.

- suite 및 experiment version
- instance name 및 SHA-256
- formulation arm (`2L-constrained`, `layer-aware`)
- n, `rho*`, replicate
- Gurobi version
- Threads, Seed, TimeLimit
- solver 및 formulation builder SHA-256
- checker SHA-256
- warm-start source 및 SHA-256
- warm-start accepted 여부
- warm-start objective
- model variables, binary variables, constraints, nonzeros
- presolve removed variables and constraints
- root LP objective
- root-cut best bound
- root gap
- Gurobi status
- incumbent objective
- best bound
- relative MIP gap
- absolute MIP gap
- solve time
- time to first incumbent
- time to best incumbent
- explored node count
- simplex/barrier iterations
- Gurobi work units
- peak memory 또는 node-file 사용량
- solution count
- 300·900·1,800·3,600·7,200초 checkpoint별 incumbent와 best bound
- 각 checkpoint의 gap, nodes, work units
- checker feasible 여부
- checker objective
- error 및 termination reason

Gurobi log 원본도 실행별로 보존한다.

## 7. 결과 판정

### 7.1 양 모형 모두 OPTIMAL

- layer-aware optimum과 2L-constrained optimum을 직접 비교한다.
- `layer-aware optimum <= 2L-constrained optimum` 관계를 확인한다.
- 관계가 위배되면 formulation 또는 objective 구현 오류로 판정한다.
- 차이가 양수이면 표현력 확대가 최적 목적함수에 주는 이득을 exact evidence로 보고할 수 있다.

### 7.2 한 모형만 OPTIMAL

- 미해결 모형의 incumbent와 best bound 구간을 함께 보고한다.
- incumbent 승패만으로 표현 우위를 주장하지 않는다.
- bound만으로 우열이 확정되는 경우에만 제한적 결론을 제시한다.

### 7.3 양 모형 모두 미해결

- best incumbent, best bound, MIP gap, node 수, work units를 기술통계로 보고한다.
- best incumbent의 단순 승패를 모형 품질 근거로 사용하지 않는다.
- 300초 대비 gap 축소와 incumbent 개선 정도를 장시간 계산의 진단 결과로 해석한다.

### 7.4 Incumbent 없음

- 공통 MIP start가 정상 수용됐다면 원칙적으로 발생하지 않아야 한다.
- 발생하면 MIP start mapping, start rejection, 모델 생성 오류를 우선 점검한다.
- 해당 실행만 임의로 재시도하지 않는다.

## 8. 300초 결과와의 비교

동일한 instance와 formulation에 대해 다음 변화를 paired 방식으로 계산한다.

- incumbent objective 개선율
- MIP gap 감소폭
- best bound 개선폭
- incumbent 발견 여부 변화
- OPTIMAL status 도달 여부
- 300초 이후 추가 계산의 한계수익

300초와 7,200초는 동일한 설정과 동일한 공통 MIP start를 사용한 경우에만 직접적인 시간 민감도 비교로 해석한다. 기존 300초 실험이 warm start 없이 수행됐다면 기존 표는 역사적 결과로만 남기고, 모든 장기 실행 대상에 대해 300초 셀을 공통 warm-start 조건으로 재측정한다.

각 실행의 gap 감소 궤적은 다음 시점으로 제시한다.

```text
300 -> 900 -> 1,800 -> 3,600 -> 7,200초
```

이 궤적으로 장시간 계산이 계속 bound를 개선하는지, 초기에 정체되어 formulation 강화가 필요한지를 판별한다.

## 9. 원고 반영 규칙

### 최적성 증명 사례가 확보된 경우

- 절 제목을 `Small-scale exact validation` 또는 `Small-scale MILP validation`으로 조정 가능
- 최적해가 증명된 instance 수를 명시
- 최적 목적함수, solve time, node 수를 표에 추가
- layer-aware feasible-set dominance가 최적 목적함수에서도 확인됐음을 제한된 작은 규모에서 보고
- tiny proof set과 기존 n=10 exact set의 역할을 분리하여 보고

### 최적성 증명 없이 gap만 감소한 경우

- 절 제목은 `Small-scale MILP formulation and feasibility check`로 유지
- 7,200초에서도 exact comparison이 어려웠음을 보고
- best-found 목적함수보다 gap 및 bound 결과를 중심으로 제시
- exact validation이라는 표현은 사용하지 않음

### n=10에서도 수렴하지 않는 경우

- brute-force 시간 확대의 효과가 제한적이라고 보고
- formulation strengthening을 future work로 제시
- symmetry breaking, valid inequalities, decomposition, column generation 또는 branch-and-check 필요성을 논의
- tiny proof set에서 확인된 formulation correctness와 현실 크기에서의 확장성 한계를 구분

## 10. 권장 결과 표

| n | rho* | Rep. | Arm | Status | Objective | Best bound | Gap (%) | Time (s) | Nodes | Work | Checker |
|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---:|---|
| 10 | 0.25 | 1 | 2L |  |  |  |  |  |  |  |  |
| 10 | 0.25 | 1 | KL |  |  |  |  |  |  |  |  |

본문에는 최적성 또는 주요 판정에 필요한 열만 제시하고, 전체 Gurobi 로그 지표는 부록 또는 공개 저장소에 제공한다.

## 11. 실험 실행 전 체크리스트

- [ ] 두 formulation builder의 objective 및 constraint 정의 대조
- [ ] 동일한 position, orientation, entry-time grid 확인
- [ ] tiny n=5/8 전체 factor grid 생성 및 manifest 고정
- [ ] 공통 2L-feasible MIP start 생성 및 checker 검증
- [ ] 두 arm에서 MIP start 수용 확인
- [ ] warm-start 조건의 300초 기준선 실행
- [ ] root LP 및 root-cut bound 진단
- [ ] model size 통계 기록
- [ ] 300·900·1,800·3,600·7,200초 checkpoint callback 검증
- [ ] Gurobi parameter dump 저장
- [ ] instance·solver·checker 해시 기록
- [ ] arm 실행 순서 교대 확인
- [ ] 다른 고부하 프로세스 종료
- [ ] 디스크 여유 및 node-file 경로 확인
- [ ] Stage 0 exact dominance 검증 통과
- [ ] Stage A/B 진행 게이트를 분석 코드에 고정
- [ ] Stage A 결과 판정 전 Stage B 자동 실행 금지

## 12. 참고 자료

- `C:\Users\USER\Desktop\OGC 2026\논문준비\STORM 논문 초안_개정_EN_실험결과포함.docx`
- 현재 원고 Section 7.6, Table 8
- 현재 원고 Appendix A의 time-indexed occupancy MILP
