# G8 첫 배치 protocol mutation incident

## 판정

- 첫 G8 배치는 `ABORTED_PROTOCOL_MUTATION`으로 종결한다.
- 이 배치의 36개 완료 결과와 1개 fatal attempt는 incident 증거로만 보존한다.
- 이 배치의 어떤 목적값·counter·선택 attempt도 G9 또는 원고 분석에 사용하지 않는다.
- 동결된 320개 실행을 깨끗한 G8 경로에서 `--resume` 없이 전부 다시 실행한다.

## 발생 사실

- 첫 controller 시작: `2026-11-12T03:42:24.9566129Z`.
- fatal attempt 시작: `2026-11-12T07:34:04.937646Z`.
- G9 합성 검사 파일이 동결 source inventory 아래의 `tests/`에 생성된 시각: `2026-11-12T07:37:11Z`.
- fatal attempt 종료: `2026-11-12T07:42:08.402898Z`.
- controller 종료: `2026-11-12T07:42:24.729752Z`.
- 중단 시 상태: 37 attempts, 36 completed, 1 fatal.
- fatal 위치: global block 10, position 1, `final_practice-prob_15-s1109-merge_m2__attempt01`.
- 검색과 공식검사는 끝났지만 postflight에서 `G7 source inventory is incomplete or changed`가 발생했다.
- 원인은 실행 중 `tests/test_g9_analysis.py`를 추가하여 동결된 source set을 변경한 것이다.

## 복구와 결과 비열람

- G9 합성 검사는 `g9_preanalysis_tests/test_g9_analysis.py`로 이동했다.
- `schemas/README.md`는 동결 hash로 복원했다.
- G9 규칙은 첫 배치가 정상 완료되기 전, 그리고 부분 G8 목적값·counter를 해석하거나 실제 G9 분석을 실행하기 전에 동결했다.
- 중단 원인을 확인하기 위해 fatal terminal의 상태와 오류만 읽었다. 완료 attempt의 성능 결과는 설계 변경에 사용하지 않았다.
- 인스턴스, seed, 네 구성, 실행 순서, 초기해, 시간 제한, 탐색 설정과 통계 규칙은 바꾸지 않는다.

## 보존 증거

- 보관 위치: `runs/archive/G8_STOPPED_FATAL_20261112T074224Z/`.
- 보관 파일: G8 300개와 launch log 2개, 합계 302개·5,819,254 bytes.
- archive manifest SHA-256: `3f5323c0c68cc024a4060113c0b41ea3a47ca673891ca70dc5a5fef5ef56d51a`.
- 첫 G8 summary SHA-256: `d2dfdec5c0535a802eb4358b7fb8e98b1a31f60de1111781316a7dc55cec2880`.
- fatal terminal SHA-256: `1f73ef4437a88d0c7ea1d7337885c9bcc65b52e759b6e00b9da3f11c99c47a40`.
- G7R1 freeze SHA-256: `726095ed0e9d1d0ce9e31c6d274c7a7d12d9868e37ed976fae34fbc8ed427900`.
- frozen matrix SHA-256: `f699cb40da14794742f0e4613791026835a63c1907f759649c09e5e07e700e1c`.
- 보관 후 302개 파일의 크기와 SHA-256을 전수 재검증했고 불일치는 0개였다.
- source 복원 후 `prepare_g7_bundle.py verify`는 다시 `G7R1 verify: PASS`였다.

## 재실행 규칙

- 새 controller identity와 새 launch-log directory를 사용한다.
- `--resume`을 사용하지 않는다.
- 첫 배치 산출물과 새 배치 산출물을 합치지 않는다.
- 새 배치가 PASS하기 전에는 G9를 실행하지 않는다.
- 새 배치 실행 중 동결 source·설정·입력은 변경하지 않는다.
