# 규칙형 본수집 100장면 재현 및 두 번째 블라인드 검수

검증일: 2026-11-23 (Asia/Seoul). 원본 코드·로그·기존 결과는 읽기만 했으며 API 호출·재판정은 수행하지 않았다.

## 1. 재현 결과

- 재현 검증: 성공.
- 날짜별 7개 폴더: 파일 536개, 고유 상태 554개. 전체 재귀 조사: 파일 600개, 고유 상태 554개.
- 추출 100장면; L1 33, L2 33, L3 34; 후보 행동 1,022개.
- 기대값 554/100/33·33·34/1,022는 비교에만 사용했다. 맞추기 위한 상태 제외·seed 변경·추출 보정은 하지 않았다.

## 2. 코드 진입점과 원본 로직

- 진입점: `본수집전_백업_1120/6_판정코드/rejudge.py`의 `main()` (608행), 파일 끝의 `__main__` 호출.
- `extract_observation()` (111행).
- `state_id_of()` (121행).
- `_build_obs_index()` (125행).
- `collect_states()` (146행).
- `collect_states`는 입력 폴더 순서를 유지하고, 각 폴더 안의 `**/log_*.json`을 재귀 glob 후 문자열 정렬한다. 파일명에 dummy가 들어간 파일은 제외한다.
- agent step만 처리한다. prompt의 `[현재 상태 (Observation JSON)]`부터 `[선택 가능한 행동 목록]` 전까지를 JSON으로 읽는다. 실행한 action의 결과나 다음 step의 상태를 observation으로 사용하지 않는다.
- observation이 없거나 validate가 비어 있으면 제외한다. state_id는 `s_` + `SHA1(json.dumps(observation, sort_keys=True, ensure_ascii=False).encode("utf-8"))[:12]`이다. JSON 기본 구분자와 공백을 유지한다.
- 동일 state_id는 첫 출현의 level·source_log·observation·validate를 유지하고 n_occurrences만 증가시킨다. observation만 해시하므로 episode·파일명·options는 식별자에 포함되지 않는다.
- 샘플링 전 `(task_group, level or 0, state_id)`로 정렬한다. seed는 CLI 기본값이 아니라 `random.Random(42)`로 하드코딩돼 있다. --seed 인수는 없다.
- `--sample 100 --priority ""`: 우선 포함 집합은 빈 집합. 레벨마다 33개를 순서대로 rng.sample한 뒤 아직 뽑지 않은 전체 상태에서 1개를 추가한다. 마지막에 `(level or 0, state_id)`로 정렬한다. 추가 1개가 L3에서 나와 33/33/34가 됐다.
- 원본 step.options가 후보 행동 목록이고, 본수집 판정 시에는 첫 출현 validate의 action 목록을 사용한다. 두 목록의 문자열·순서를 장면마다 대조했다.
- 추출 스크립트는 AST로 원본 함수 및 main의 644–688행을 그대로 실행한다. 별도 샘플링 알고리즘을 작성하지 않았다. 모델 초기화·환경키 로드·출력 디렉터리 생성에 도달하는 원본 main 전체는 실행하지 않았다.

## 3. 실행 조건의 근거와 한계

- `README_백업내용.md`는 규칙형 본수집 장면을 이 10월 로그에서 뽑았다고 명시한다. 현재 rejudge.py와 rejudge.py.bak_1117은 바이트 단위로 동일하다.
- 프로젝트 내 실행 스크립트·텍스트 기록·관련 문서를 검색했으나, 실제 본수집 명령 원문이나 샘플링 옵션을 저장한 메타데이터는 찾지 못했다. 코드 예시는 본수집 실행 기록으로 간주하지 않았다.
- sample=100, priority=빈 문자열은 이번 작업에서 제공된 실행 조건을 적용했다. 당시 터미널 명령을 직접 입증한 것은 아니다. seed=42는 원본 코드로 확인했고, 동일 결과는 4개 모델과 사후 검증했다.
- 결과 메타데이터에서 4개 모델 모두 effort=low, k_repeats=3을 확인했다. 반복 수와 추론 수준은 장면 선정에 쓰이지 않는다. concurrency/RPM 등 당시 명령 인수는 확정할 수 없다.
- 원본 기본 priority는 too_big,too_heavy,path_blocked,hand_full,wrong_key,no_key,container_closed,door_locked이고, 기본 sample=None·repeats=1이다. 실제 제공 조건과 혼동하지 않았다.
- `공유_S3_본실험/1_장면`과 프로젝트 파일명·관련 문서에서 규칙형 100장면의 독립 저장 파일/선정 manifest는 발견하지 못했다. 모델 결과 및 5_DPO의 파생 contexts는 독립 선정 원본으로 사용하지 않았다.

## 4. 전체 로그 조사

| 로그 위치(규칙형_10월로그 기준) | JSON | dummy 파일 | agent step | observation 없음 | 유효 출현 |
|---|---:|---:|---:|---:|---:|
| LLM_logs | 3 | 3 | 0 | 0 | 0 |
| LLM_logs/2026-10-14_pilot | 15 | 0 | 156 | 0 | 156 |
| LLM_logs/2026-10-14_pilot_lite | 15 | 0 | 278 | 0 | 278 |
| LLM_logs/2026-10-14_sample | 6 | 3 | 28 | 0 | 28 |
| LLM_logs/2026-10-17_pilot | 140 | 0 | 1909 | 0 | 1909 |
| LLM_logs/2026-10-19_pilot2 | 180 | 0 | 1256 | 0 | 1256 |
| LLM_logs/2026-10-22_pilot2b | 90 | 0 | 744 | 0 | 744 |
| LLM_logs/2026-10-22_pilot2c | 90 | 0 | 650 | 0 | 650 |
| LLM_logs_teammate | 61 | 0 | 457 | 457 | 0 |

- 전체 하위 디렉터리 9개. JSON 600개 외 desktop.ini 10개. 날짜별 폴더는 정확히 7개다. LLM_logs 바로 아래 로그 및 LLM_logs_teammate도 조사했다.
- 7개 폴더 제외 통계: `{"dummy": 3, "no_obs": 0, "no_validate": 0, "filtered_out": 0}`. 전체 재귀 제외 통계: `{"dummy": 6, "no_obs": 457, "no_validate": 0, "filtered_out": 0}`. dummy는 파일 수, no_obs/no_validate는 agent step 수다.
- 전체 유효 agent 출현 5,021개에서 동일 상태 중복 출현 4,467개를 원본 함수 방식으로 통합했다. 원본 고유 상태 레벨 분포: `{1: 93, 2: 207, 3: 254}`.
- 7개 폴더와 전체 루트의 state_id 집합·상태별 level·observation·첫 행동 목록 동일: True. 따라서 추가 위치를 조사해도 선정 모집단과 추출 결과에 변화가 없다.
- 같은 이름이 여러 폴더에 있는 파일명 163종. 바이트 내용이 완전히 같은 로그 그룹 0개. 원본 코드는 파일을 먼저 중복 제거하지 않고 상태 단위로 합친다.
- JSON 최상위 공통 용도: episode_id/level/seed/model/steps. 관측된 최상위 키: `['env', 'episode_id', 'judge_tokens', 'level', 'max_steps', 'model', 'num_failures', 'num_oracle_steps', 'num_repeat_interventions', 'num_takeovers', 'oracle_path_length', 'prompt_condition', 'repeat_limit', 'repeat_window', 'result', 'retries_before_oracle', 'run', 'seed', 'steps', 'stuck_limit', 'takeover_steps', 'temperature', 'template', 'tokens', 'total_steps', 'variant']`.
- step은 actor/step/prompt/options/validate/action/success/fail_reason 등을 포함한다. 관측된 step 키: `['action', 'actor', 'agent_ms', 'choice', 'consecutive_failures', 'episode_id', 'fail_reason', 'llm_judge', 'mismatch', 'num_options', 'num_validated', 'options', 'oracle_action', 'oracle_valid', 'prompt', 'raw_response', 'retries', 'step', 'success', 'trigger', 'validate', 'validate_ms']`.
- validate는 action·success·fail_reason 객체 배열이다. 블라인드 산출물에는 action 문자열만 사용했다. observation은 dict, options는 행동 문자열 배열이다.
- observation에 실제 있는 키: `['agent', 'instruction', 'inventory', 'location', 'near', 'visible', 'visited_rooms']`.

## 5. 4개 모델 교차 검증

| 모델 | 규칙형 줄/고유 상태 | 누락/추가/중복 | 행동 불일치 | 출처 불일치 |
|---|---:|---|---:|---:|
| claude-sonnet-5-5 | 100/100 | 0/0/0 | 0 | 0 |
| gemini-3.1-flash-lite | 100/100 | 0/0/0 | 0 | 0 |
| gemini-3.1-pro-preview | 100/100 | 0/0/0 | 0 | 0 |
| gpt-5.6-terra | 100/100 | 0/0/0 | 0 | 0 |

- `all_<모델>_majority.jsonl`에서 task_group=규칙형만 읽었다. 동일한 원본 추출 집합과 각 모델을 직접 비교했으므로 모델 간 집합도 동일하다.
- 각 장면의 validate.action 및 majority_results.action을 원본 options와 순서까지 비교했다. 성공값·실패 사유·투표수·정확도는 비교 기준이나 선정 기준으로 사용하지 않았다.
- majority 파일에는 source_log/observation이 없어 observation은 원본 prompt에서 직접 확인했다. 별도 `rule_<모델>.jsonl`의 모든 반복 행에서 state_id·source_log(file/episode_id/step)·행동 목록도 대조했다.
- claude-sonnet-5-5: 원시 반복 300행, k=[3], effort=['low'].
- gemini-3.1-flash-lite: 원시 반복 300행, k=[3], effort=['low'].
- gemini-3.1-pro-preview: 원시 반복 300행, k=[3], effort=['low'].
- gpt-5.6-terra: 원시 반복 300행, k=[3], effort=['low'].

## 6. 중복·모호성 및 observation/options

- 같은 `(파일명, episode_id, step)`에 서로 다른 state_id가 존재하는 키 410개. 이 중 선정 장면 관련 항목 22개.
- 파일명만으로 observation을 복원하는 원본 _build_obs_index는 동명 파일을 덮어쓸 수 있으므로 사용하지 않았다. 원본 정렬 순서의 첫 출현 파일 전체 경로 + agent step 배열 index + observation 해시로 연결했다.
- 같은 observation이 출현 위치에 따라 서로 다른 options 순서를 갖는 선정 상태 33개. 원본 코드가 유지하는 첫 출현의 options를 그대로 사용했다. 다른 출현과 합치거나 재정렬하지 않았다.
- 같은 파일 내부에 agent step 번호가 반복된 항목 0개. 선정 상태에서는 전체 경로와 0부터 시작하는 step_index도 저장한다.
- 모든 선정 상태에서 observation 해시, 원본 options, validate.action, level, 원본 첫 출현 참조를 확인했다. 미해결 오류 0개.

## 7. 산출물 및 사용 방법

- `rule_100_scenes_blind.jsonl`: 상태당 한 줄. state_id, level, observation, options, source_log만 저장한다. source_log.path/directory는 프로젝트 루트 기준 상대 경로이며 step_index는 steps 배열의 0-based 위치다.
- `rule_100_review_blind.csv`: 후보 행동당 한 줄. Excel에서 한글을 읽을 수 있도록 UTF-8 BOM으로 저장한다. observation 셀은 JSON 문자열이다. human_success/human_fail_reason/review_note는 모두 빈칸이다.
- 검수자는 CSV의 observation과 action을 읽고 빈 검수 열만 직접 작성한다. state_id와 action은 유지한다. 100장면 전체를 검수하며 첫 번째 인간 검수 결과나 엔진/모델 결과는 참조하지 않는다.
- 두 데이터 파일에는 엔진 라벨, LLM 판정, 다수결, 첫 인간 검수, 정답 여부를 추측하는 파생 지표를 넣지 않았다. 검수자에게는 CSV 또는 블라인드 JSONL만 전달한다. 출처 참조는 원본 추적용이다.
- `extract_rule_100.py`: 표준 라이브러리만 사용하는 재현 스크립트. 기존 파일을 덮어쓰지 않는다. 프로젝트 루트에서 다음과 같이 기존 산출물을 검증할 수 있다:

```powershell
python -B "공유_S3_본실험/4_검수/규칙형_두번째검수/extract_rule_100.py" --check
```

## 8. 재현 식별 정보

- Python 3.12.4. 원본 코드 SHA-256: `50397e9249917c7758c6917c36d6c339374891c405283107dd60393f990a1f70`.
- 전체 원본 로그 manifest SHA-256: `ab18e264688400c8ace02b71e3f3116c4671c3d5a0c036174d981a0ac019dda8` (프로젝트 상대 경로순으로 `경로\t파일 SHA-256`을 LF로 연결한 UTF-8 바이트).
- `all_claude-sonnet-5-5_majority.jsonl` SHA-256: `fffb43692dc2a31d08d35a105640355bf3af926cc1f7dbb110882ad117609b24`.
- `all_gemini-3.1-flash-lite_majority.jsonl` SHA-256: `cab714dd40d49dbf4903ee87b302ad39476ddc698d32fbc676198cc3b5eb2904`.
- `all_gemini-3.1-pro-preview_majority.jsonl` SHA-256: `1976bf477a5b3c5b8c391b26eda7829eeea1c35bcd25d8a2ba51fdcc009b9975`.
- `all_gpt-5.6-terra_majority.jsonl` SHA-256: `93120d378613281d841950e3434e4d1c069e5b732cde37be141fb6b522f4d436`.
- JSONL 예상 SHA-256: `191fa793a5fdd39f558e8fd2e158fe46760113ae33c20510df1c5869dfbbfc29`.
- CSV 예상 SHA-256: `b539ab0e472d71c0f2e22975b3551adda13284b3740be17329f006a1d1820714`.
- 원본 코드·로그·검증에 사용한 결과 파일의 읽기 전후 SHA-256을 비교해 변경이 없음을 확인했다.

### 모호한 출처 사례(라벨 제외)

- `s_5c0959770935`: `log_ep_L1_027_seed8002_full_gemini-3.1-flash-lite.json`, episode=`ep_L1_027`, step=3; 동명 참조의 state_id=['s_5c0959770935', 's_7ba51f6f835b', 's_e7ed2d6c538b']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_e7ed2d6c538b`: `log_ep_L1_027_seed8002_full_gemini-3.1-flash-lite.json`, episode=`ep_L1_027`, step=3; 동명 참조의 state_id=['s_5c0959770935', 's_7ba51f6f835b', 's_e7ed2d6c538b']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_0b42dcd422c0`: `log_ep_L2_019_seed2020_full_gemini-3.1-flash-lite.json`, episode=`ep_L2_019`, step=13; 동명 참조의 state_id=['s_0b42dcd422c0', 's_2dea237c9948', 's_95dc41b286d7', 's_bafba4b6262f']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_160a07f9df88`: `log_ep_L2_007_seed2007_full_gemini-3.1-flash-lite.json`, episode=`ep_L2_007`, step=19; 동명 참조의 state_id=['s_160a07f9df88', 's_528cc885d4dd', 's_6190b77c26ac', 's_95dc41b286d7']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_1e242f7b1253`: `log_ep_L2_007_seed2007_full_gemini-3.1-flash-lite.json`, episode=`ep_L2_007`, step=11; 동명 참조의 state_id=['s_1e242f7b1253', 's_bafba4b6262f', 's_fb0b8d45ef78']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_1e4fa4c221d5`: `log_ep_L2_001_seed2001_gemini-3.5-flash.json`, episode=`ep_L2_001`, step=12; 동명 참조의 state_id=['s_1e4fa4c221d5', 's_6190b77c26ac']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_1e937b14a669`: `log_ep_L2_019_seed2020_full_gemini-3.1-flash-lite.json`, episode=`ep_L2_019`, step=10; 동명 참조의 state_id=['s_1e242f7b1253', 's_1e937b14a669', 's_fb0b8d45ef78', 's_ff25e4edf047']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_6190b77c26ac`: `log_ep_L2_001_seed2001_gemini-3.5-flash.json`, episode=`ep_L2_001`, step=13; 동명 참조의 state_id=['s_6190b77c26ac', 's_645b6539c45f']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_63b792c7e22f`: `log_ep_L2_014_seed2014_full_gemini-3.1-flash-lite.json`, episode=`ep_L2_014`, step=10; 동명 참조의 state_id=['s_5ac08731c6e0', 's_63b792c7e22f']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_6d1495520c52`: `log_ep_L2_005_seed2005_no_physics_gemini-3.1-flash-lite.json`, episode=`ep_L2_005`, step=12; 동명 참조의 state_id=['s_6d1495520c52', 's_7caabebc33ab']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_760cf895b3f9`: `log_ep_L2_019_seed2020_full_gemini-3.1-flash-lite.json`, episode=`ep_L2_019`, step=14; 동명 참조의 state_id=['s_1e242f7b1253', 's_760cf895b3f9', 's_95dc41b286d7', 's_bafba4b6262f']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_78376da4c80b`: `log_ep_L2_021_seed2022_full_gemini-3.1-flash-lite.json`, episode=`ep_L2_021`, step=9; 동명 참조의 state_id=['s_78376da4c80b', 's_f2845eae08ea']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_ba89e7d4a71b`: `log_ep_L2_019_seed2020_full_gemini-3.1-flash-lite.json`, episode=`ep_L2_019`, step=12; 동명 참조의 state_id=['s_95dc41b286d7', 's_982cd154f31f', 's_ba89e7d4a71b', 's_bafba4b6262f']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_bb204b3ffc57`: `log_ep_L2_009_seed2009_full_gemini-3.1-flash-lite.json`, episode=`ep_L2_009`, step=6; 동명 참조의 state_id=['s_06ccd72cebbd', 's_bb204b3ffc57']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_ebed849da8f9`: `log_ep_L2_006_seed2006_full_gemini-3.1-flash-lite.json`, episode=`ep_L2_006`, step=2; 동명 참조의 state_id=['s_d3c3a5fcb56e', 's_ebed849da8f9']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_388815b49246`: `log_ep_L3_026_seed11001_full_gemini-3.1-flash-lite.json`, episode=`ep_L3_026`, step=7; 동명 참조의 state_id=['s_388815b49246', 's_87da9daab5fa']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_6a00bee38ae2`: `log_ep_L3_028_seed11003_full_gemini-3.1-flash-lite.json`, episode=`ep_L3_028`, step=4; 동명 참조의 state_id=['s_2b2353ec9e79', 's_6a00bee38ae2']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_98655c44e745`: `log_ep_L3_026_seed11001_full_gemini-3.1-flash-lite.json`, episode=`ep_L3_026`, step=8; 동명 참조의 state_id=['s_32183bd29cf2', 's_98655c44e745']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_9f42d111375b`: `log_ep_L3_001_seed3001_gemini-3.5-flash.json`, episode=`ep_L3_001`, step=10; 동명 참조의 state_id=['s_32483855b171', 's_9f42d111375b']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_aef53a8cd92d`: `log_ep_L3_003_seed3003_full_gemini-3.1-flash-lite.json`, episode=`ep_L3_003`, step=6; 동명 참조의 state_id=['s_46b09c382da0', 's_aef53a8cd92d']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_cae790560aaf`: `log_ep_L3_028_seed11003_full_gemini-3.1-flash-lite.json`, episode=`ep_L3_028`, step=3; 동명 참조의 state_id=['s_7c8ab9a146b2', 's_cae790560aaf']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.
- `s_ea44462e53f9`: `log_ep_L3_005_seed3005_no_physics_gemini-3.1-flash-lite.json`, episode=`ep_L3_005`, step=6; 동명 참조의 state_id=['s_5c2da5e01fbd', 's_ea44462e53f9']. 블라인드 JSONL의 전체 path/step_index/hash로 구분.

### 오류 상세

없음.
