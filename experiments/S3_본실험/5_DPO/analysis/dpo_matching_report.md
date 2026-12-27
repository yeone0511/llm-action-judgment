# DPO 쌍 매칭 및 엔진·LLM 비교 결과

분석 완료. 추가 API 호출·엔진 실행·다수결 재계산 없이 기존 자료만 읽었다.

## 실제 입력과 스키마

- 물리형: `공유_S3_본실험/1_장면/main_physics_1121_cut.jsonl`. `scene_id`, `sample_id`, `scene`, `action`, `engine_result.is_success`, `engine_result.filter_passed`.
- 유효 물리 샘플 605개, filter_passed 제외 91개. st_=계산형/쌓기, dy_=충돌형/굴리기, dm_=충돌형/도미노. 분류는 기존 rejudge.py와 동일.
- LLM: `공유_S3_본실험/2_판정결과/all_<model>_majority.jsonl` 4개. 물리형은 `majority_is_success`와 유일한 `majority_results[].success`의 일치를 검사했다. 규칙형은 행동 원문별 `majority_results[].success`와 `fail_reason`을 사용했다.
- 규칙형: `1_장면/`에는 별도 원본 파일이 없다. 본수집 각 모델의 `rule_<model>.jsonl`의 `source_log`로 10월 원본 로그의 동일 episode·agent step을 찾고, 실행 전 prompt의 observation 해시가 state_id와 일치하며 validate 행동·엔진 라벨·실패 코드가 일치하는지 확인했다.
- 규칙형 100상태를 원본까지 추적했다. validate는 상태 한 줄 내부에서만 사용한다. 원본 log와 majority validate를 대조했고 4개 모델·3회 반복의 validate 증거도 모두 동일했다. 반복별 LLM 결과는 선호 라벨로 읽지 않았다.
- 입력별 경로와 SHA-256은 `input_manifest.json`, 원문 prompt·observation·episode·step 출처는 `pairs/contexts.jsonl`에 보존했다. 두 번째 검수 자료는 사용하지 않았다.

## 최종 매칭 기준

- 쌍 정책: `all_success_x_failure`. 물리형은 같은 scene_id, 규칙형은 같은 state_id 내부의 모든 성공 × 실패. 서로 다른 행동만 연결하며 장면·모델을 섞지 않는다.
- 실패 정책: `all_failures`. success=true인 행동은 chosen, success=false인 행동은 rejected다. 엔진과 4개 모델의 기존 다수결 라벨에 같은 기준을 적용한다.
- 실패 사유에 따른 제외 조건은 모두 제거했다. goal_not_met, invalid_action, 기타 코드 또는 null이어도 success=false이면 포함한다. fail_reason은 원문 보존용이며 쌍 생성에 사용하지 않는다.
- 예전 오라클 chosen 고정 및 Observation+rejected 단위 중복 제거 대신, 이번 요청의 명시적 성공×실패 비교에 맞춰 모든 성공 후보와 각 ordered pair를 보존했다. 장면 간 합치거나 oracle 행동으로 강제하지 않는다.
- 물리형의 기존 유효성 필터(filter_passed)는 유지했다. 이는 실패 사유 필터와 별개이며 분석 대상 샘플은 수정 전과 같다.
- 예전 형식문서의 실패 코드 제한은 이번 프로젝트에서 확정한 기준으로 대체했다. 수정 전 코드와 결과는 previous_documented_physical_errors.zip에 보존했다.

## 사전 테스트

```json
{
  "physical_10": {
    "file": "공유_S1(1116)/physics/physics_samples_12.jsonl",
    "available_rows": 12,
    "selection": "first 10 physical rows, original order, unmodified",
    "selected_sample_ids": [
      "st_0001_a1",
      "st_0001_a2",
      "st_0002_a1",
      "st_0002_a2",
      "dy_0001_a1",
      "dy_0001_a2",
      "dy_0002_a1",
      "dy_0002_a2",
      "dy_0003_a1",
      "dy_0003_a2"
    ],
    "samples": 10,
    "scenes": 5,
    "filtered": 0,
    "expected_pairs": 5,
    "actual_pairs": 5,
    "passed": true,
    "note": "Dedicated 10-row file absent; first 10 of documented 12-row sample used."
  },
  "october_rule": {
    "file": "공유_S1(1116)/13_llm_pipeline/rejudge/2026-10-22/pilot_anthropic_low.jsonl",
    "states": 200,
    "duplicate_repeat_rows_not_counted": 40,
    "expected_pairs": 5089,
    "actual_pairs": 5089,
    "passed": true,
    "note": "Only frozen engine validate used; no majority recomputation."
  }
}
```

12개 물리 샘플 중 앞 10개를 원본 순서로 사용했다. 별도 10개 파일은 없었다. 여러 성공·실패 조합, 한쪽 라벨만 있는 장면 제외, 행동 순서 변경, 중복/모호한 행동 거부, 엄격한 bool, 오류 3종과 엔진 라벨 누락은 합성 단위 테스트로 추가 검증했다. 합성 자료는 본수집에 섞지 않았다.

## 후보 대응 확인

| 모델 | majority 행 | 후보 행동 | 순서 차이 | 연결 불가 | 중복 행 |
|---|---:|---:|---:|---:|---:|
| claude-sonnet-5-5 | 705 | 1627 | 0 | 0 | 0 |
| gpt-5.6-terra | 705 | 1627 | 0 | 0 | 0 |
| gemini-3.1-pro-preview | 705 | 1627 | 0 | 0 | 0 |
| gemini-3.1-flash-lite | 705 | 1627 | 0 | 0 | 0 |

행동 배열 순서에 의존하지 않는다. 물리형은 sample_id+원본 action, 규칙형은 state_id+원문 action의 SHA-256으로 연결한다. dict 키 순서만 정규화하며 문자열 공백이나 대소문자는 수정하지 않는다.

## 과제 및 모델별 쌍 수

| 라벨 출처 | 과제 | 전체 장면 | 쌍 가능 장면 | 생성 쌍 |
|---|---|---:|---:|---:|
| Engine | 계산형 | 54 | 54 | 356 |
| Engine | 충돌형 | 62 | 62 | 311 |
| Engine | 규칙형 | 100 | 100 | 2548 |
| Engine | 전체 | 216 | 216 | 3215 |
| claude-sonnet-5-5 | 계산형 | 54 | 54 | 357 |
| claude-sonnet-5-5 | 충돌형 | 62 | 35 | 175 |
| claude-sonnet-5-5 | 규칙형 | 100 | 100 | 2522 |
| claude-sonnet-5-5 | 전체 | 216 | 189 | 3054 |
| gpt-5.6-terra | 계산형 | 54 | 54 | 357 |
| gpt-5.6-terra | 충돌형 | 62 | 43 | 222 |
| gpt-5.6-terra | 규칙형 | 100 | 100 | 2535 |
| gpt-5.6-terra | 전체 | 216 | 197 | 3114 |
| gemini-3.1-pro-preview | 계산형 | 54 | 53 | 342 |
| gemini-3.1-pro-preview | 충돌형 | 62 | 18 | 83 |
| gemini-3.1-pro-preview | 규칙형 | 100 | 100 | 2546 |
| gemini-3.1-pro-preview | 전체 | 216 | 171 | 2971 |
| gemini-3.1-flash-lite | 계산형 | 54 | 23 | 138 |
| gemini-3.1-flash-lite | 충돌형 | 62 | 54 | 286 |
| gemini-3.1-flash-lite | 규칙형 | 100 | 94 | 2185 |
| gemini-3.1-flash-lite | 전체 | 216 | 171 | 2609 |

## 잘못된 쌍 비율과 오류 유형

`wrong_pair_rate = (reversed + both_success + both_failure) / verifiable_pairs`. 엔진 원본 boolean 둘 중 하나라도 없으면 missing_engine_label로 별도 분류한다. 분모가 0이면 N/A다. 아래 비율은 퍼센트, CSV는 0~1 비율이다.

| 모델 | 과제 | 전체 | 검증 가능 | 정상 | 오류 | reversed | both_success | both_failure | 비교 불가 | 오류율 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| claude-sonnet-5-5 | 계산형 | 357 | 357 | 349 | 8 | 0 | 0 | 8 | 0 | 2.24% |
| claude-sonnet-5-5 | 충돌형 | 175 | 175 | 107 | 68 | 2 | 25 | 41 | 0 | 38.86% |
| claude-sonnet-5-5 | 규칙형 | 2522 | 2522 | 2466 | 56 | 8 | 32 | 16 | 0 | 2.22% |
| claude-sonnet-5-5 | 전체 | 3054 | 3054 | 2922 | 132 | 10 | 57 | 65 | 0 | 4.32% |
| gpt-5.6-terra | 계산형 | 357 | 357 | 349 | 8 | 0 | 0 | 8 | 0 | 2.24% |
| gpt-5.6-terra | 충돌형 | 222 | 222 | 119 | 103 | 10 | 28 | 65 | 0 | 46.40% |
| gpt-5.6-terra | 규칙형 | 2535 | 2535 | 1492 | 1043 | 147 | 462 | 434 | 0 | 41.14% |
| gpt-5.6-terra | 전체 | 3114 | 3114 | 1960 | 1154 | 157 | 490 | 507 | 0 | 37.06% |
| gemini-3.1-pro-preview | 계산형 | 342 | 342 | 326 | 16 | 1 | 6 | 9 | 0 | 4.68% |
| gemini-3.1-pro-preview | 충돌형 | 83 | 83 | 46 | 37 | 1 | 10 | 26 | 0 | 44.58% |
| gemini-3.1-pro-preview | 규칙형 | 2546 | 2546 | 2433 | 113 | 9 | 46 | 58 | 0 | 4.44% |
| gemini-3.1-pro-preview | 전체 | 2971 | 2971 | 2805 | 166 | 11 | 62 | 93 | 0 | 5.59% |
| gemini-3.1-flash-lite | 계산형 | 138 | 138 | 69 | 69 | 0 | 69 | 0 | 0 | 50.00% |
| gemini-3.1-flash-lite | 충돌형 | 286 | 286 | 177 | 109 | 12 | 43 | 54 | 0 | 38.11% |
| gemini-3.1-flash-lite | 규칙형 | 2185 | 2185 | 1227 | 958 | 113 | 255 | 590 | 0 | 43.84% |
| gemini-3.1-flash-lite | 전체 | 2609 | 2609 | 1473 | 1136 | 125 | 367 | 644 | 0 | 43.54% |


## 누락·중복 및 한계

- 실패 사유로 제외된 행동은 0건이다. 제외 목록 CSV와 이제 실패 행동 수와 동일한 적격 rejected 수 열은 최종 산출물에서 제거했다. 수정 전 버전은 보존 ZIP에 있다.

- 누락된 majority 행, 연결 불가/모호한 행동, 서로 다른 상태/장면, 중복 sample/state/action, 엔진 증거 불일치가 있으면 전체 적용을 중단하도록 구현했다. 이번 입력에서는 모두 0건이다. 후보의 순서 차이는 위 표에 기록했다.
- 물리 원본 prompt는 제공되지 않아 만들지 않았다. 원본 scene을 observation으로 보존했다. 규칙형 prompt는 원본 탐색 prompt이며 재판정 요청 원문이라고 주장하지 않는다.
- 이 결과는 선호 쌍 구축과 비교용 자료다. 쌍 파일에는 검증용 엔진 라벨과 출처가 포함되므로 학습 시 prompt 입력에는 observation/chosen/rejected 등 필요한 필드만 사용한다.
- 오류율은 모든 조합을 세는 쌍 가중 지표다. 후보가 많은 상태의 기여가 크다. 실패 사유 제외 없이 생성된 모든 쌍을 분모에 포함하고 엔진 라벨 누락만 비교 불가로 분리한다.

## 자동 검증 및 재현

- 실제 물리 10개·10월 규칙형 사전 테스트가 본수집 처리 전에 통과했다.
- 동일 scene/state, 원문 행동·식별자 대응, 해당 출처 chosen=true/rejected=false, majority 전용 사용, 중복 쌍 없음, 전체/그룹/장면 합계, 정상+오류+누락=전체, 오류 유형 합계를 검사했다.
- 전체 쌍·CSV·context를 메모리에서 두 번 독립 생성하여 바이트 단위 동일성을 확인했다. 입력 SHA-256을 쓰기 전 다시 검사하여 원본 불변도 확인했다. validation.json에 결과를 기록한다.
- 전체 파일 경로와 SHA-256은 output_manifest.json에 기록했다. code/README.md의 명령으로 빈 새 폴더에 재실행하고 manifest 해시를 비교할 수 있다. 기존 출력이 있으면 덮어쓰지 않고 중단한다.

출력: `공유_S3_본실험/5_DPO/pairs/`, `analysis/`. 실행 코드는 `code/`에 있다.
