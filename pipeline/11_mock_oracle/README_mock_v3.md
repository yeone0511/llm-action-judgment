# Mock v3 — README

**개요**

형식 문서 v3와 Unity 세부 규칙을 기준으로, Unity 대신 행동을 실행하고 결과를 반환하는 Mock 환경

- 사용 템플릿: `10_templates/three_rooms_1.json`  
- 실행 환경: Python 3 노트북 (Jupyter 또는 VS Code)  
- 구현 파일: `mock_v3.ipynb`  
- 입력 형식: `reset`·`step`·`validate` JSON 메시지  
- 출력 형식: 행동 결과 JSON (`observation`, `full_state` 포함)  
- 구현·실행 예제·테스트를 노트북 하나에 포함하며 `.py` 파일 없이 실행

**입력 및 출력**

**입력**

- `three_rooms_1.json`: 방·문·가구·장애물의 고정 구조(사용 템플릿)  
- `reset`: 과제 JSON으로 환경 초기화  
- `step`: 행동 하나 실행  
- `validate`: 여러 행동을 실행하지 않고 성공·실패만 판정

과제에는 `template`, `instruction`, `goal`, `agent`, 객체 초기 상태 등을 지정합니다. `goal`은 `{"holding": "box_1"}` 또는 `{"on": ["box_1", "table_2"]}` 형식을 사용합니다.

**출력**

- `reset`·`step`: `success`, `fail_reason`, `message`, `done`, `observation`, `full_state`  
- `validate`: 행동별 판정 목록인 `results`  
- `generate_choices(observation)`: 행동 원문 목록

`observation`은 현재 방과 방문한 방의 정보이며, `full_state`는 방문하지 않은 방까지 포함한 전체 상태입니다.

**주요 함수**

- `MockUnityEnvironment(templates=템플릿경로)`: 환경 생성  
- `env.reset(task)`: 과제 시작  
- `env.step(message)`: 행동 실행  
- `env.validate(message)`: 행동 목록 판정  
- `env.handle(message)`: 메시지 type에 따라 reset·step·validate 호출  
- `env.check(message)` / `env.apply(message)`: 판정 / 실행  
- `parse_action("Open(drawer_1)")`: 행동 원문을 step 메시지로 변환  
- `generate_choices(observation)`: 선택지 생성  
- `env.get_state()` / `env.set_state(state)`: 오라클 탐색용 상태 저장·복원

**구현 규칙**

**이동·조작**

- MoveTo는 같은 방의 가구·서랍·문 또는 바로 이어진 방만 허용  
- 물건·장애물·현재 방으로 이동하면 `invalid_action`  
- 현재 near 대상으로 이동하면 성공하며 위치 변화 없음  
- PickUp은 거리 → 서랍 닫힘 → 손 개수 → 무게 순서로 검사  
- Put은 들고 있는지 → 거리 → 서랍 닫힘 → 크기 순서로 검사  
- 물건을 내려놓으면 해당 가구·서랍의 zone 반영

**무게·크기·장애물**

- 최대 2개까지 들 수 있으며 기본 무게 한도는 10kg  
- 무게 한도 초과 시 `too_heavy`  
- 문·장애물 틈·서랍 폭보다 물건이 크면 `too_big`  
- 두 물건의 폭은 합산하지 않고 가장 넓은 폭으로 비교  
- 다른 구역으로 가는 길의 gap이 0이면 `path_blocked`

**판정·출력**

- 실패하면 물리 상태 유지. 실행한 step 수는 증가  
- validate는 상태·step 수·종료 여부를 변경하지 않음  
- Done()을 step으로 실행하면 목표 미달이어도 종료  
- 닫힌 서랍 안 물건도 observation에 표시  
- key 없는 문은 `key: null`, 들고 있는 물건은 full\_state에 `held: true` 표시  
- 해당 없는 zone·zones는 생략하고, full\_state의 agent.zone은 없으면 null  
- 숫자는 소수 셋째 자리까지 반올림  
- 선택지는 상태로 걸러내지 않고 생성하며 순서를 무작위로 섞음

**검증 현황**

**완료**

- 공통 테스트 4개 모두 실제 `10_templates/three_rooms_1.json` 기준으로 통과  
- 파일이 없으면 `FileNotFoundError`로 중단하며 내장 템플릿으로 대체하지 않음  
- 사용한 템플릿의 절대 경로 출력  
- 테스트 9개 및 기존 규칙 검사 18개 그룹 통과  
- 프로젝트 루트와 `11_mock_oracle` 폴더 양쪽에서 전체 노트북 실행 확인

| 공통 테스트 | 결과 |
| :---- | :---- |
| 정답 13 step 실행 | 성공 |
| step 5 validate | 문서 4-3과 동일한 성공·실패 판정 |
| step 5 선택지 | 13개 |
| room\_B 구역 1 → MoveTo(table\_2) | path\_blocked |

&nbsp;

폭·gap을 바꾸는 경계값 등 별도 규칙 검사는 가상 과제로 수행합니다.

**미완료**

- 실제 Unity와 동일 입력·출력 비교  
- 과제 생성기의 전체 생성 과제에 대한 reset 호환성 검사  
- 오라클 기반 해결 가능 여부 및 최단 경로 검증

&nbsp;

&nbsp;

**실행 방법**

1. 프로젝트 루트 또는 `11_mock_oracle` 폴더에서 Jupyter·VS Code 실행  
2. `mock_v3.ipynb`를 열고 Python 3 커널 선택  
3. 모두 실행(Run All)으로 구현·예제·테스트 실행  
4. 출력된 템플릿 경로와 테스트 통과 결과 확인  
5. 마지막 JSON 메시지 예제를 수정해 원하는 요청 실행

예제 입력:

```py
env = MockUnityEnvironment(templates=TEMPLATE)
env.reset(TASK_V3)
env.handle({"type": "validate", "actions": [{"action": "PickUp", "target": "key_1"}]})
```

&nbsp;

출력:

```json
{"results":[{"action":"PickUp","target":"key_1","success":false,"fail_reason":"too_far","message":"key_1이 너무 멀리 있습니다"}]}
```

같은 에피소드에서 행동을 이어가려면 reset 없이 `env.handle(message)`를 호출합니다. 초기 예제 과제는 노트북의 `TASK_V3`와 `example_task_v3.json`에 있습니다.

—

**사용 예제**

노트북의 구현 셀을 먼저 실행한 뒤 새 코드 셀에서 사용합니다. 아래는 `11_mock_oracle` 폴더에서 실행하는 예시입니다. 프로젝트 루트에서 실행할 경우 파일 경로를 조정하세요.

```py
import json
from pathlib import Path

# 1. 실제 템플릿과 과제 파일 불러오기
# 다른 생성 과제를 검사하려면 example_task_v3.json을 해당 파일 경로로 변경
with Path("example_task_v3.json").open(encoding="utf-8") as f:
    data = json.load(f)
task = data.get("task", data)  # {"task": {...}}와 task 자체 형식 모두 처리

env = MockUnityEnvironment(templates="../10_templates/three_rooms_1.json")

# 2. reset: 과제 시작 및 초기 상태 확인
result = env.reset(task)
print(result["success"])      # 초기화 성공 여부
print(result["observation"])  # LLM에 공개할 정보
print(result["full_state"])   # 전체 환경 상태

# 3. step: 행동 실행 (아래 행동은 기본 예제 과제 기준)
result = env.step(parse_action("MoveTo(drawer_1)"))
print(result["success"], result["fail_reason"], result["done"])
# 기본 예제 출력: True None False

# 4. validate: 실행하지 않고 판정만 받기
result = env.validate({
    "actions": [
        {"action": "Open", "target": "drawer_1"},
        {"action": "PickUp", "target": "key_1"}
    ]
})
print([(r["success"], r["fail_reason"]) for r in result["results"]])
# 기본 예제 출력: [(True, None), (False, 'container_closed')]
# Open은 판정만 했으므로 서랍은 여전히 닫혀 있음
```

&nbsp;

생성 과제의 reset 호환성만 확인하려면 1\~2번까지만 실행하고 `result["success"]`가 True인지 확인합니다. 예외가 발생하면 해당 과제와 오류 메시지를 기록하세요. reset 성공은 초기화 가능 여부를 뜻하며, 과제를 해결할 수 있다는 뜻은 아닙니다.