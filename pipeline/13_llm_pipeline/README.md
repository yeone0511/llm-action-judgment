# 13_llm_pipeline 변경 사항 (2026-10-22)

## main.py
- 실패 시 오라클 바로 개입 (`--retries 1` 기본)
- 반복 감지: 성공했지만 최근 6개 상태(`--repeat-window`)로 되돌아가는 일이 2번 연속(`--repeat-limit`)이면 오라클 개입
- stuck 종료 (`--stuck-limit 3`)
  - 같은 상태에서 같은 행동이 3번 실패하거나, 반복 개입을 3번 하고도 계속 반복하면 에피소드 종료
  - 목표를 이미 이룬 상태에서 Done을 안 고르고 맴돌았다면 결과를 `no_done`으로 기록
- takeover(오라클이 몇 step 대신 진행): 기능은 있지만 꺼 둠 (`--max-takeovers 0`)
- `--runs`: 같은 과제 반복 탐색 횟수 (기본 1)
- 로그에 추가된 항목: variant(변형 과제 이름), run, trigger(failure/repeat), oracle_valid, validate_ms, agent_ms, num_validated, num_repeat_interventions, stuck_limit, num_takeovers
- 로그 파일명: `log_{에피소드}_seed{seed}_{프롬프트조건}_{모델}.json`

## llm_client.py
- Done 기준 구체화 (2차 파일럿 2c부터)
  - "가져와": 물건이 인벤토리에 있으면 달성 (방 상관없음)
  - "옮겨 놓아": 지정한 가구 위에 있고 인벤토리에 없으면 달성

## 새 스크립트
- `rejudge.py`: 탐색 로그의 고유 상태를 다른 LLM(Gemini/OpenAI/Anthropic)으로 다시 판정 (Unity 불필요)
- `test_stuck.py`: Mock으로 stuck 종료 확인
- `inspect_tasks.py`: 과제마다 제약 상황이 들어 있는지 표로 확인

## 설치
- `python -m pip install -r requirements.txt`
- `.env`에 `GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` (`.env`는 저장소에 올리지 않기)
