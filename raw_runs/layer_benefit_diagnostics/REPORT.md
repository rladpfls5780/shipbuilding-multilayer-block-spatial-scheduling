# Stage 1 — A/4T 최종 일정의 Merge 재검사

- 검사: repaired CORE240 A/4T 48개. Full Boolean 재검사 48/48 통과.
- Merge 거부: 43/48개, 16/16개 인스턴스에서 발생.
- 거부 블록 쌍: 일정별 중복 제거 후 합계 218쌍. 일정당 최소/중앙/최대 0/4/12쌍.
- 원인별 일정 수: C1 43, C2 42, 작업 순서 순환 41. 원인은 중복될 수 있으므로 합산하지 않는다.
- 저장된 작업 순서를 그대로 재생할 때 Merge 거부: 43/48. 순서만 바꾸면 허용되는 추가 사례: 0개.

## 일정별 결과

거부 쌍은 방향·날짜·원인 중복을 없앤 무순서 블록 쌍이다. C2 상세 인증서는 이동 블록과 잔류 블록의 방향 및 사건 날짜를 보존한다. 작업 순서 쌍은 순환 강연결성분 내부의 선행 간선에 해당하는 쌍이다. 단순히 다른 작업을 기다리는 블록이나 일반 선행 간선은 거부로 세지 않는다.

| 인스턴스 | seed | Merge 거부 | 전체 쌍 | C1 쌍 | C2 쌍 | 순환 쌍 |
|---|---:|---:|---:|---:|---:|---:|
| final_practice/prob_15 | 52001 | 1 | 3 | 3 | 2 | 1 |
| final_practice/prob_15 | 52002 | 1 | 3 | 3 | 2 | 2 |
| final_practice/prob_15 | 52003 | 1 | 1 | 1 | 1 | 1 |
| final_practice/prob_18 | 52001 | 1 | 2 | 2 | 2 | 2 |
| final_practice/prob_18 | 52002 | 1 | 3 | 3 | 3 | 2 |
| final_practice/prob_18 | 52003 | 0 | 0 | 0 | 0 | 0 |
| final_practice/prob_23 | 52001 | 1 | 10 | 10 | 10 | 6 |
| final_practice/prob_23 | 52002 | 1 | 11 | 11 | 11 | 7 |
| final_practice/prob_23 | 52003 | 1 | 9 | 9 | 9 | 5 |
| final_practice/prob_31 | 52001 | 1 | 2 | 2 | 2 | 2 |
| final_practice/prob_31 | 52002 | 1 | 3 | 3 | 3 | 3 |
| final_practice/prob_31 | 52003 | 1 | 2 | 2 | 2 | 2 |
| final_practice/prob_35 | 52001 | 1 | 8 | 8 | 8 | 5 |
| final_practice/prob_35 | 52002 | 1 | 12 | 12 | 11 | 9 |
| final_practice/prob_35 | 52003 | 1 | 9 | 9 | 9 | 5 |
| final_practice/prob_38 | 52001 | 1 | 6 | 6 | 6 | 4 |
| final_practice/prob_38 | 52002 | 1 | 6 | 6 | 6 | 4 |
| final_practice/prob_38 | 52003 | 1 | 6 | 6 | 6 | 3 |
| final_practice/prob_39 | 52001 | 1 | 2 | 2 | 2 | 1 |
| final_practice/prob_39 | 52002 | 1 | 3 | 3 | 2 | 3 |
| final_practice/prob_39 | 52003 | 0 | 0 | 0 | 0 | 0 |
| final_practice/prob_5 | 52001 | 0 | 0 | 0 | 0 | 0 |
| final_practice/prob_5 | 52002 | 0 | 0 | 0 | 0 | 0 |
| final_practice/prob_5 | 52003 | 1 | 3 | 3 | 3 | 3 |
| final_practice/prob_8 | 52001 | 1 | 7 | 7 | 7 | 6 |
| final_practice/prob_8 | 52002 | 1 | 7 | 7 | 7 | 3 |
| final_practice/prob_8 | 52003 | 1 | 6 | 6 | 6 | 4 |
| train/prob_10 | 52001 | 1 | 6 | 6 | 5 | 5 |
| train/prob_10 | 52002 | 1 | 5 | 5 | 4 | 3 |
| train/prob_10 | 52003 | 1 | 3 | 3 | 3 | 1 |
| train/prob_14 | 52001 | 1 | 6 | 6 | 4 | 5 |
| train/prob_14 | 52002 | 1 | 7 | 7 | 6 | 6 |
| train/prob_14 | 52003 | 1 | 8 | 8 | 6 | 5 |
| train/prob_24 | 52001 | 1 | 4 | 4 | 4 | 3 |
| train/prob_24 | 52002 | 1 | 2 | 2 | 2 | 0 |
| train/prob_24 | 52003 | 1 | 1 | 1 | 1 | 0 |
| train/prob_26 | 52001 | 0 | 0 | 0 | 0 | 0 |
| train/prob_26 | 52002 | 1 | 1 | 1 | 0 | 1 |
| train/prob_26 | 52003 | 1 | 4 | 4 | 4 | 4 |
| train/prob_32 | 52001 | 1 | 6 | 6 | 5 | 4 |
| train/prob_32 | 52002 | 1 | 3 | 3 | 3 | 2 |
| train/prob_32 | 52003 | 1 | 3 | 3 | 2 | 2 |
| train/prob_40 | 52001 | 1 | 9 | 9 | 9 | 3 |
| train/prob_40 | 52002 | 1 | 7 | 7 | 7 | 1 |
| train/prob_40 | 52003 | 1 | 6 | 6 | 5 | 1 |
| train/prob_9 | 52001 | 1 | 3 | 3 | 2 | 3 |
| train/prob_9 | 52002 | 1 | 6 | 6 | 5 | 5 |
| train/prob_9 | 52003 | 1 | 4 | 4 | 3 | 3 |

## 판정과 검증

- 주 판정은 동결된 `ReferenceEvaluator.validate_base`의 Merge dense Boolean 검사다. 원래 bay·위치·방향·반입일·반출일은 고정하고, 같은 날 가능한 작업 순서가 존재하는지를 검사한다.
- native 검사는 첫 위반에서 끝난다. 별도 원인 열거기는 모든 체류 교차, 사건별 잔류 블록 차단, 같은 날 순환 강연결성분을 기록한다. 이미 C1이 실패해도 나머지 원인을 함께 센다.
- 모든 원인 판정은 Boolean 연산과 셀 집합 교차를 대조했다. 두 방식은 raster mask 생성기를 공유하므로 독립적인 연속 형상 증명이라고 부르지 않는다.
- 원본 해·실행·검증·terminal·입력 hash를 고정 manifest와 대조했다. 원본 파일은 변경하지 않았다.
- 저장된 실제 작업 순서는 별도 셀 집합 재생으로 확인했다. 이 보조 결과를 가능한 순서의 존재 검사와 구분한다.
- 논리 회귀검사: 반열린 체류기간, 같은 날 EXIT 우선, Full-only 중첩 사례, 순환과 순환 후속 노드 구별. 모두 통과.
- 새 후보 생성이나 최적화 실행은 없다. 진단은 CPU 27, IDLE 우선순위, 순차 실행과 대기를 사용했다. 이는 동시 실행의 물리적 영향이 완전히 0이라는 증명은 아니다. 자원 사용은 `resources/`에 남긴다.

## 해석

Merge에서 거부된 최종 일정은 층 보존만 허용하는 배치를 실제로 사용한다. 이것만으로 Merge의 다른 일정보다 목적값이 우수하다고 말할 수는 없다. 기회가 최종해에 없었다는 설명과, 기회가 있어도 목적값 우위가 뚜렷하지 않다는 설명을 구분해야 한다.

## 파일

- [48개 일정별 수치](schedule_counts_final.csv)
- [요약 JSON](final_summary.json)
- [일정별 원인 인증서](details/)
- [실제 저장 작업 순서의 보조 재생](saved_order_replay.json)
- 재현: `python -B run_all.py`, `python -B saved_order_check.py`, `python -B finalize_report.py`.
