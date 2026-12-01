# CIE 본 실험 실행 순서 및 중단 규칙

> **상태: 결과 확인 전 동결본(Protocol 1.0-preoutcome).** 아래 규칙을 바꾸면 영향받은 gate부터 다시 수행한다. 각 gate의 통과 여부는 해당 증거 파일로 판단한다.

## 1. 고정 목적

- **목표**: 층별 형상을 보존해 확보한 배치 기회를 유지하면서, 반복 실행가능성 검사 비용을 줄인다.
- **방법**: 모든 층을 보존하는 시간 확장 점유 표현(M1)과 증분 갱신·질의 재사용·비트팩 판정(M2)을 결합한다.
- **검증 사슬**: 표현 차이 → 판정 정확성 → Merge의 보수성 → M2 판정 동일성 → 검사 비용 감소 → 탐색 기회 증가 → 일정 품질.
- 뒤 단계는 앞 단계의 완료 기준을 통과한 뒤에만 시작한다.

## 2. 기준 자료

| 항목 | 고정 값 |
|---|---|
| 문제정의서 | OGC 2026 Problem Statement v1.1, SHA-256 `5A952AA4C1F12E7C6AD67B85F9FEDB838286B5EDD826731282DC85368E6BA32E` |
| 공식 검사기 | `ogc2026/baseline/utils.py`, SHA-256 `D45AAEAFDCE8BF80D59D097F655C43313A4951BED43B6628E3B1CF62D4876A94` |
| 형상 감사 manifest | `instances_manifest.json`, SHA-256 `7158AA47C9AB49DE3E778F76089142D70D7B2166DEF71CDF756A7C773C95EE4B` |
| 동결된 형상 감사 세트 | 16개, set SHA-256 `76bf6f5f1720628e7e4eeee1479c232dad48b340734c1e45f936798ef2684b90` |
| Raster | `R=2 cells/m`, 셀 크기 `0.5 m × 0.5 m`, 양의 교차면적만 점유 |
| 체류기간 | `[ENTRY, EXIT)` |
| 같은 날 작업 | 모든 EXIT 후 모든 ENTRY; 각 작업군은 blocker DAG의 결정적 위상정렬 |
| Full | 입력의 모든 층을 개별 band로 보존 |
| Merge | 최하층 보존, 상부 층의 raster mask를 셀 단위 OR로 병합 |

- Full의 전역 band 수는 `H=max_i L_i`다. 모든 block은 `h=0,…,H-1`을 공유하며, 원래 layer가 없는 band의 mask는 빈 집합이다.
- Merge의 전역 band 수는 `min(H,2)`다. `h=0`은 최하층이고, `h=1`은 존재하는 모든 상부 layer mask의 셀 단위 OR다.

## 3. 단계별 실행 순서

### G0. 계약 동결

- `RasterEval` evaluator는 생성 시 입력 문제를 중첩 구조까지 복사해 읽기 전용 snapshot으로 고정하고, instance hash, raster 규약 hash와 표현 mask hash에 결합한다. 판정 중 전체 context를 다시 hash하지 않는다.
- `RasterEval(rep, state, proposal)`의 입력, 반환값과 실패 상태를 확정한다.
- `state`는 block의 bay, 위치, 방향, ENTRY, EXIT만 포함한다.
- Search adapter는 후보 block을 먼저 제거한다. `RasterEval`에는 proposal의 block ID가 없고 선택한 표현에서 실행 가능한 base state만 전달한다.
- 각 날짜와 bay에서 EXIT graph와 ENTRY graph를 따로 만든다.
- survivor blocker가 있거나 graph에 cycle이 있으면 후보를 거부한다.
- 위상정렬의 동률은 block ID로 해소한다.
- 허용 결과는 `accepted=true`, candidate를 반영한 `post_state`와 `EventOrder(date,bay,kind,block_ids)`의 정렬된 tuple을 반환한다. `kind`는 EXIT 또는 ENTRY이며 정렬 순서는 날짜, EXIT 우선, bay ID 순이다. 빈 작업군은 생략한다.
- 거부 결과는 `accepted=false`, `post_state=None`, 빈 `EventOrder` tuple과 하나의 reject code를 반환한다. 입력 state의 canonical digest는 호출 전후 같아야 한다.
- 정상 거부의 우선순위는 C0, C1, 중간 날짜 event 차단, EXIT survivor 차단, EXIT cycle, ENTRY survivor 차단, ENTRY cycle 순이다. 계약 위반은 정상 거부가 아니라 즉시 중단하는 오류다.
- **완료 기준**: 형식 계약, 직렬화 규칙과 오류 처리 규칙이 문서와 테스트에서 한 가지 의미만 갖는다.

### G1. 독립 oracle과 Reference 구현

- 독립 oracle은 작은 상태의 같은 날 작업 순서를 전수 열거한다.
- Reference는 Boolean 배열과 전체 재구성으로 canonical predicate를 계산한다.
- Full과 Merge 모두 같은 Reference 절차를 사용한다.
- **완료 기준**: 경계·충돌·same-day micro-case 전수 집합에서 oracle–Reference 불일치가 0이다.

### G2. 증명 L0–L1·P1–P2 완료

- L0: 고정 context와 유효 입력에서 `RasterEval` 결과와 reject code가 하나로 정해짐을 보인다.
- L1: survivor 차단이 없을 때 blocker DAG의 비순환성과 실행 가능한 같은 날 순서의 존재가 필요충분임을 보인다.
- P1: Full·Merge Reference가 `RasterEval`과 일치함을 보인다. 두 증명 방향 모두에서 후보 체류 중 발생하는 기존 EXIT와 ENTRY event의 실행 가능성을 다룬다.
- P2: Merge 허용이면 Full도 허용됨을 보인다.
- **완료 기준**: 각 전제, 결론, 구현 의무와 대응 테스트가 닫혀 있다.

### G3. M2 구현과 증명 P3 완료

- Contributor count, ENTRY/EXIT event record, bay version, interval·ENTRY·EXIT query cache, immutable-context placement memo와 bit-packed mask를 구현한다.
- Sparse field의 누락 key는 0 count·0 word·빈 event로 해석한다. Cache payload는 삽입 뒤 변경하지 않고, bay version은 상태 변경과 rollback 때마다 증가시켜 과거 값을 재사용하지 않는다.
- Blocker predicate는 두 block의 고정 배치 mask에만 의존한다. 따라서 block 제거는 남은 block 사이에 새 blocker나 graph edge를 만들지 않는다.
- Commit·remove·rollback은 관련 구조를 mutation 전에 preflight한다. 정상 완료 시 논리 상태와 증분 field가 함께 같은 목표 state를 나타내며, 시스템 강제 중단 뒤의 원자적 복구는 주장하지 않는다.
- Reference와 M2가 동일 context, state와 proposal에서 같은 허용 여부, reject code, `EventOrder`와 사후 state를 반환하게 한다.
- M2는 입력 state와 결합된 논리 state의 구조적 동일성을 직접 확인한다. SHA-256 digest는 provenance에 사용하며 state equality를 대신하지 않는다.
- Semantic state digest, 전체 재구성 field digest와 cache payload digest의 직렬화 규칙을 각각 고정한다. Cache와 version은 semantic state digest에서 제외한다.
- 16개 인스턴스×2개 표현×2개 seed에서 각각 512전이를 고정하여 정확히 64개 trace와 32,768전이를 검사한다. 부분 실행은 정식 gate 산출물과 분리한다.
- 구현 불변식 감사로서 query cache를 rebuilt state에서 fresh recomputation한 payload와 비교한다. Placement memo는 mask catalog에서 다시 구성하며 각 trace 끝에 전수 감사한다. 이 감사는 P3의 수리적 증명을 대체하지 않는다.
- **완료 기준**: 모든 계획 trace에서 결과, 단계별 semantic·count·packed-word·placement field, query cache, version과 padding 불일치가 0이고 P3 증명이 닫혀 있다.

### G4. 형상·strictness witness 감사

- G4는 G3 통과 뒤 시작한다. 예산은 `runs/gates/G4/pilot/`의 outcome-blind runtime pilot에서 evaluator 결과를 저장하지 않고 정했다.
- 16개 인스턴스와 5개 seed를 사용한다. 각 instance–seed는 빈 상태에서 시작하며 최대 40개 base state와 20,000개 proposal을 평가한다.
- 각 base에서 geometry-guided proposal은 최대 250개, general proposal은 최대 250개 생성한다. 각 stream은 최대 10,000번 raw draw하며, guided shortfall은 general 또는 중복 proposal로 채우지 않는다.
- 20,000개는 정확한 실행량이 아니라 상한이다. Confirmed witness, 모든 block 배치 완료 또는 materialized stream 안의 공통 확장안 부재가 발생하면 일찍 종료한다.
- 위치 `x,y`는 cell index가 아니라 정수 문제 좌표다. Mask는 각각 `R×x`, `R×y` cell만큼 이동한다.
- 각 `(instance_id, seed, base_index, stream_kind)`는 SHA-256으로 분리한 PCG64 substream을 사용한다. 한 base의 draw 수와 판정 결과는 다른 base나 인스턴스의 proposal 순서를 바꾸지 않는다.
- Guided stream은 C1 차이를 목표로 한다. 현재 base의 resident, 미배치 candidate와 상부 원래 band `h`를 대상으로 `Merge upper mask − candidate Full band h`의 cell을 resident Full band `h`의 cell에 맞춘다. 정수 문제 좌표로 환산되지 않는 정렬, C0 위반과 겹치는 체류기간을 만들 수 없는 조합은 버린다.
- General domain은 미배치 block, 모든 입력 orientation과 bay, 공통 C0를 만족하는 정수 문제 좌표와 적법한 날짜쌍의 유한 집합이다. `H=max_due+max_processing`이라 두고 entry는 `[release_i,min(max_due,H−p_i)]`, exit는 `[entry+p_i,H]`에서 선택한다. 두 구간은 양 끝을 포함한다.
- 두 stream은 proposal을 `(block_id,orientation_index,bay_id,x_coordinate,y_coordinate,entry,exit)`로 직렬화하여 중복을 제거한다. Guided stream의 tuple은 general stream에서 제외한다. Guided 뒤에 general을 잇고 전체 stream을 첫 판정 전에 직렬화하여 hash한다. 판정 결과는 proposal의 생성·삭제·재정렬에 사용하지 않는다.
- 모든 proposal은 Full–M2와 Merge–M2로 screening한다. `Merge accept, Full reject`는 P2 위반이므로 즉시 gate 실패다.
- `Full accept, Merge reject` 후보는 두 Reference와 독립 certifier로 다시 확인한다. 하나라도 다른 결과를 반환하면 해당 seed를 `failed`로 종료하며 다른 후보로 대체하지 않는다.
- Confirmed witness가 없으면 stream 순서상 첫 `Full accept, Merge accept` proposal을 다음-base 후보로 삼는다. 두 Reference가 모두 허용하고 같은 post-state를 반환할 때만 두 M2 state에 commit한다.
- 독립 certifier는 raw polygon을 별도로 rasterize하며 `masks.py`, `reference.py`, `accelerated.py`, `same_day.py`를 호출하지 않는다. 같은 날 작업은 blocker DAG를 직접 만들고 acyclicity와 최소-ID 위상순서를 확인한다.
- Full 허용 certificate는 공통 base의 두 표현 실행 가능성, post-state의 C0·C1, 모든 중간 event, endpoint DAG와 전체 `EventOrder`를 포함한다. Merge 거부 certificate는 canonical reject priority에 따른 충돌 cell 또는 각 edge의 cell 근거를 포함한 directed cycle을 저장한다.
- Seed terminal status는 `witness_found`, `attempt_cap_reached`, `base_cap_reached`, `state_complete`, `no_common_extension`, `failed` 중 하나다.
- G4 PASS는 80개 instance–seed terminal record가 모두 있고 `failed`나 확인 불일치가 없음을 뜻한다. Witness 발견 자체는 G4 PASS 조건이 아니다.
- 한 인스턴스에서 하나 이상의 seed가 confirmed witness를 가지면 `witness_confirmed`다. 다섯 seed가 모두 정상 종료하고 confirmed witness가 없을 때만 `not_confirmed_within_budget`이다. 실패나 누락 seed가 있으면 `incomplete`다.
- 부분 상태 witness는 후보 허용관계의 엄격한 차이만 입증하며 완성 일정 집합의 엄격 포함을 자동으로 뜻하지 않는다.
- 전체 confirmed witness가 0개이면 배치 기회 존재 주장과 품질 주 추론을 중단하고 G5를 `SKIPPED_BY_RULE`로 기록한다. G6은 계속할 수 있다. G7–G8을 계속하면 검사 처리량과 일정 결과는 기술 결과로만 보고한다. 결과 확인 뒤 witness 예산을 확대하지 않는다.
- 정식 실행은 배타적 lock을 잡은 뒤 고유 staging 폴더에만 기록한다. 이전 `g4_summary.json`은 다른 산출물보다 먼저 정식 경로에서 제거하고 이전·중단 산출물은 `_stale/`에 격리한다. Terminal record, 검색 manifest와 certificate를 모두 다시 열어 hash·상태·교차 참조를 확인하고, 실행 시작 때의 계획·코드·선행 gate hash가 종료 때에도 같은지 재검사한 뒤 `g4_summary.json`을 마지막에 공개한다.
- **완료 기준**: 80개 terminal record, mask·state·proposal·stream·certificate hash와 검색 분류를 목적값을 보기 전에 동결한다.

### G4B. 탐색 구현·설정 사전 동결

- G4가 protocol상 완료된 뒤 첫 G5 목적값을 계산하기 전에 ALNS 연산자, 파라미터, 종료·deadline 계수 규칙과 코드·환경 hash를 별도 `g4b_search_settings_manifest.json`에 동결한다.
- 설정 개발에는 본 분석 16개와 G5 목적값을 사용하지 않는다. G7은 이 설정을 조정하지 않고 adapter 통합과 실행 bundle 검증만 수행한다.
- **완료 기준**: 설정 manifest가 G5보다 먼저 생성되고 이후 설정 변경은 관련 하위 결과를 모두 무효화한다.

### G5. 소규모 정확 비교

- G4B 설정 manifest가 동결된 뒤 목적값을 계산하기 전에 case manifest를 동결한다. `witness_confirmed` 인스턴스를 instance ID 순으로 정렬하고 아래의 폐쇄 기준을 차례로 적용한다. 8개 block 이하인 적격 사례 중 앞의 최대 4개를 사용하며, 건너뛴 instance ID와 사유를 모두 기록한다.
- 각 case는 strict witness의 candidate와 직접 blocker 및 같은 날 DAG의 선행·후행 폐쇄에 속한 block만 남긴다. 폐쇄가 8개 block을 넘으면 그 case는 exact 비교에 부적합하다고 기록하고 다음 instance ID로 이동한다.
- 각 retained block의 후보는 witness assignment 또는 proposal, 모든 입력 orientation에서 그 정수 문제 좌표 anchor를 상하좌우 1만큼 옮긴 위치(`R=2`에서 ±2 cells), witness에 나타난 모든 event date, 각 block의 release date와 최소 처리기간을 조합해 만든다. 동일 block 집합과 동일한 유한 후보집합을 Full과 Merge에 적용한다.
- 후보집합 생성 코드, source instance·witness ID, solver 이름·버전, Full·Merge model hash, 시간제한과 최적성 인증 규칙을 case manifest에 기록하고 hash를 고정한다.
- G4 전체 witness가 0개이면 G5를 `SKIPPED_BY_RULE`로 기록한다. Witness는 있으나 사전 폐쇄 규칙을 만족하는 사례가 없으면 `COMPLETED_NO_ELIGIBLE_CASE`로 기록한다. 두 상태는 G6을 차단하지 않으며 정확 비교의 양성 증거로 사용하지 않는다. 그 밖의 실패와 불완전 상태는 차단한다.
- Full과 Merge에 동일한 비공간 제약과 후보집합을 적용한다.
- **완료 기준**: 최적값 또는 상·하계 인증을 독립적으로 재현할 수 있다.

### G6. 판정 동일성·검사 비용 실험

- 구현 외부에서 canonical trace를 한 번 생성해 Reference와 M2에 같은 순서로 재생한다. Trace는 instance·representation마다 10,000개 `RasterEval` query를 포함한다.
- Trace generator는 고정 seed의 proposal stream을 untimed Reference에 적용해 snapshot, proposal, 예상 결과와 다음 base state를 기록한다. M2와 timing 결과는 trace 생성에 사용하지 않는다. Accept·reject 수와 reject code별 수를 trace manifest에 기록하고 hash를 측정 전에 고정한다.
- 두 구현은 같은 immutable mask를 읽은 뒤 빈 mutable state에서 시작한다. Trace I/O, 로그 저장과 digest 검증은 측정에서 제외하고, state 갱신, cache 구성·조회, graph·bit 판정과 rollback은 포함한다.
- 9개의 paired repeat를 수행한다. 각 repeat는 새 process에서 시작한다. 그 process 안에서 각 method는 timing 직전에 같은 trace를 1회 warm-up하고 mutable state를 다시 비운 뒤 측정한다. Reference→M2와 M2→Reference 순서를 repeat마다 번갈아 사용한다. 첫 순서는 동결된 UTF-8 정렬 instance 목록의 0-based 순번 짝·홀로 정한다. 16개 인스턴스 중 각 8개가 서로 다른 방법으로 시작하므로 전체 144개 pair는 Reference-first 72개와 M2-first 72개다. `perf_counter_ns`로 잰다.
- QPS는 완료한 `RasterEval` 호출 수를 replay 경과시간으로 나눈 값이다. 허용과 거부 호출을 모두 세며, 정확성 gate를 통과한 trace만 속도 분석에 사용한다.
- 공통 mask catalog 생성시간, mask를 이미 받은 Reference binding 시간과 M2 mutable-state 초기화시간을 각각 9회 측정해 중앙값을 보고한다. QPS timer에는 포함하지 않지만 본 최적화 실험의 wall-clock에는 모두 포함한다.
- 9개 paired repeat가 모두 유효해야 해당 인스턴스를 속도 요약에 포함한다. 한 repeat는 두 방법이 동결 trace 전체를 완료하고 동일성 검사를 통과하며 양의 경과시간과 QPS를 가질 때만 유효하다. 외부 중단은 원 기록을 보존한 채 동일 pair를 한 번만 재실행할 수 있다. 9개 유효 pair를 확보하지 못하면 값을 대체하지 않고 `valid/9`와 제외 사유를 보고한다.
- 정확성 replay와 속도 측정을 분리한다.
- 정확성 replay는 trace마다 결과 row를 완성한 뒤 해당 factory의 translated-mask와 local-mask method cache를 모두 비우고 trace-local evaluator를 해제한다. Trace 생성에서는 한 instance의 Full·Merge를 모두 만든 뒤 두 cache를 비운다. 이는 사용이 끝난 factory가 process-global method cache에 남아 메모리가 누적되는 것을 막는 terminal 수명 관리이며 판정식과 기록 결과를 바꾸지 않는다. 속도 측정의 warm-up과 timing 사이에는 translated-mask cache만 비워 immutable local-mask catalog를 유지한다.
- 표 5A는 G3의 64개 canonical transition trace 구현 감사를 보고하고, 표 5B만 G6의 별도 10,000-query 속도 trace를 보고한다. 두 panel의 trace를 같은 자료로 해석하지 않는다.
- **완료 기준**: 불일치 0, trace hash 고정, 반복 측정 원자료 저장.

### G7. 탐색 통합과 코드 동결

- Reference와 M2가 동일한 ALNS move, 초기 일정과 seed를 사용하도록 adapter를 붙인다.
- G4B에서 동결한 설정은 조정하지 않는다. 제외된 개발용 인스턴스로 adapter 통합만 확인한다.
- `experiment_plan.json`과 G0에 묶인 `runs/run_matrix.csv` 초안은 수정하지 않는다. 80개 초기 일정, 최종 320-run 행렬, 코드, 환경, 명령, seed와 config order를 별도 `runs/run_matrix_frozen.csv`와 `runs/gates/G7/g7_freeze_manifest.json`에 동결한다. Freeze manifest는 원 계획과 초안 행렬의 hash도 참조한다.
- **완료 기준**: 초기 일정 80개가 모두 공식 검사기를 통과하고 hash가 채워져 있으며, 최종 행렬 320행이 완전하고 전체 freeze manifest의 내부 hash가 일치한다.

### G8. 본 최적화 실험

- 16개 × 4개 구성 × 5개 공통 seed를 한 컴퓨터에서 실행한다.
- instance–seed block 안에서 구성 실행 순서를 균형화한다.
- 입력 hash 검증과 파일 로딩을 끝낸 직후, 표현 mask와 checker를 만들기 전에 timer를 시작한다. wall-clock에는 mask·cache 구축과 탐색을 포함한다.
- deadline 뒤에는 새 후보 평가를 시작하지 않는다. deadline을 넘어 끝난 후보는 incumbent에 반영하지 않으며, 종료 시 보고하는 해는 deadline 이하 시각에 기록된 마지막 공식 검사 가능 incumbent다.
- 실행 가능성 검사 수와 완료 ALNS 반복 수는 deadline 이전에 끝난 작업만 센다. Deadline 뒤 끝난 후보나 반복은 두 탐색량 지표에도 포함하지 않는다.
- 일정 저장과 종료 뒤 공식 검증은 제한시간 밖에서 수행하되 별도 시간을 기록한다.
- 정상 종료, 완전한 산출물, 공식 검사 통과와 `wall_time_s ≤ time_limit_s + max(0.5 s, 0.002×time_limit_s)`를 모두 만족한 run만 valid다. 나머지는 원인과 함께 제외 상태로 보존하며 값 대체나 보간을 하지 않는다.
- 모든 시도에 `attempt_id`를 부여한다. 재실행은 `supersedes_attempt_id`와 `retry_reason`으로 바로 이전 시도를 연결하며 원 파일을 덮어쓰지 않는다. 계획된 `run_id`는 같은 instance–seed–configuration의 모든 시도에서 유지한다.
- 구현 오류가 원인이면 해당 code hash의 하위 단계 결과를 폐기하고 관련 gate부터 다시 수행한다. 외부 중단이 원인이면 원 실행을 보존한 채 해당 instance–seed의 네 구성 block 전체를 같은 사전 지정 순서로 한 번 재실행한다. 두 번째 외부 중단은 추가 재실행하지 않고 해당 block을 불완전으로 보고한다.
- 계획된 순수 제한시간 합은 32시간 40분이며, 검증·저장 오버헤드는 별도다.
- G4에서 confirmed witness가 0개였어도 G8을 실행할 수 있으나, 이 경우 Full–Merge 품질 주 추론은 하지 않고 검사 처리량과 일정 결과를 기술 결과로만 보고한다.
- **완료 기준**: 예정된 모든 run에 상태·로그·일정·검증 결과와 hash가 있다.

### G9. 통계·표·원고 동결

- Table 2–7을 보관 원자료에서 스크립트로 재계산한다.
- 품질 주 분석은 `witness_confirmed` 집합에서 Full–M2와 Merge–M2를 비교한다.
- 16개 전체와 `not_confirmed_within_budget`은 보조 진단으로 분리한다.
- 표 6의 M2/Reference 비율은 각 valid seed에서 먼저 계산한 비율의 중앙값이다. Reference counter가 0인 seed 비율은 `NA`이며 해당 비율의 인스턴스 요약을 불완전으로 표시한다. 모든 인스턴스에 valid 4구성 block 수, 분석 상태와 제외 사유를 남긴다.
- 목적값 표에는 공식 검사기로 재계산한 값만 사용한다. 인스턴스별 가중치가 다르므로 원 목적값은 같은 인스턴스 안에서만 비교한다.
- G5가 `SKIPPED_BY_RULE` 또는 `COMPLETED_NO_ELIGIBLE_CASE`이면 빈 정확 비교표를 만들지 않고 protocol에 따른 미수행 사유를 기록한다.
- exact sign test와 효과 방향은 결과를 보기 전 정한 규칙을 사용한다.
- **완료 기준**: 표 수치, 본문 수치, 공개 원자료와 재계산 결과가 일치한다.

## 4. 즉시 중단 조건

- 문제정의·공식 검사기와 canonical predicate가 다름.
- G1 최소 사례에서 expected 결과, 독립 oracle과 Reference의 허용 여부, reject code, `EventOrder` 또는 사후 state가 다름.
- G3·G6 transition replay에서 Reference와 M2의 허용 여부, reject code, `EventOrder`, 사후 state, semantic state 또는 field가 다르거나 M2 cache payload와 rebuilt state의 fresh recomputation이 다름.
- Merge mask가 대응 Full mask의 셀을 하나라도 잃음.
- padding bit가 0이 아니거나 contributor count가 음수·overflow 상태가 됨.
- rollback 뒤 logical state digest가 trial 전과 다름.
- 입력, 코드, trace 또는 config hash가 실행 중 바뀜.
- 최종 일정이 독립 검사기를 통과하지 못함.

중단 원인은 수정 후 관련 gate부터 다시 수행한다. 이미 생성한 하위 단계 결과는 재사용하지 않는다.

## 5. 결과를 보기 전 고정할 통계 규칙

- 통계 단위는 인스턴스다.
- 같은 인스턴스·seed를 짝지어 비교한다. 인스턴스 index는 block index `i`와 구분해 `n`으로 쓴다. 품질의 seed 효과는 `g_{n,s}=200(F^{Merge,M2}_{n,s}-F^{Full,M2}_{n,s})/(|F^{Merge,M2}_{n,s}|+|F^{Full,M2}_{n,s}|)`로 정의한다. 두 목적값이 모두 0이면 동률 0으로 둔다.
- 공식 검사기로 재계산한 목적값 차이의 절댓값이 `10^-6` 이하이면 그 seed pair를 수치상 동률로 두고 `g_{n,s}=0`으로 기록한다.
- 한 인스턴스의 품질 효과 `g_n`은 다섯 valid paired seed의 `g_{n,s}` 중앙값이다. 5개 pair가 모두 valid일 때만 주 검정과 주 표에 포함한다. 하나라도 invalid 또는 누락이면 원인과 이용 가능한 효과를 별도 기술 표에 보고한다.
- 속도 반복 효과는 `η_{n,b}=log(QPS^{M2}_{n,b}/QPS^{Reference}_{n,b})`이고, 인스턴스 효과 `η_n`은 사전 지정한 반복의 중앙값이다. QPS가 0이거나 replay가 불완전하면 invalid다.
- 품질의 추론 범위는 목적값을 보기 전에 동결한 `witness_confirmed` 집합이다. 16개 형상 감사 세트와 `not_confirmed_within_budget` 결과는 기술적 보조 분석이다. 속도 분석은 정확성 replay를 통과한 16개 형상 감사 세트에 한정한다.
- 품질 검정의 귀무가설은 비동률 `witness_confirmed` 인스턴스에서 Full 우세와 Merge 우세의 확률이 각각 0.5라는 것이다. `α=0.05`의 양측 exact binomial sign test를 사용하며 동률은 제외한다. 주 검정은 하나이므로 다중비교 보정은 적용하지 않는다.
- 비동률 인스턴스가 6개 미만이면 검정을 수행하지 않고 `p=NA`로 두며, 개별 효과, 중앙값과 부호 수만 보고한다.
- 보조 2×2 진단은 같은 instance–seed의 네 구성이 모두 valid인 5개 block이 남은 인스턴스만 사용한다. 각 seed에서 M2의 symmetric Full gain과 Reference의 symmetric Full gain의 차이를 먼저 계산하고, 그 다섯 차이의 중앙값을 인스턴스 interaction으로 보고한다. 이 진단에는 가설검정을 적용하지 않는다.
- Invalid, 누락, 0 분모와 동률 규칙은 실행 전 `schemas/README.md`에도 동일하게 기록한다. 계획된 표본 수, valid 수와 비동률 수를 모두 보고한다.

