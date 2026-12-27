# 오라클 — README

**개요**

현재 전체 상태와 목표를 받아 BFS로 최단 행동 경로를 찾습니다. 주어진 LLM 파이프라인의 선택지 생성 함수를 사용하며, 실제 Mock v3 규칙으로 성공하는 행동만 탐색합니다.

- 구현 파일: `oracle.ipynb`  
- 주요 함수: `oracle(full_state, goal=None)`  
- 선택지 함수: `generate_action_candidates(observation)`  
- 필요 파일: `mock_v3.ipynb`, `10_templates/three_rooms_1.json`  
- 반환값: `solvable`, `next_action`, `path_length`, `path`

**실행 방법**

프로젝트 루트 또는 `11_mock_oracle`에서 `oracle.ipynb`를 열고 Python 3 커널로 모두 실행합니다. Mock 구현은 노트북에서 자동으로 읽으며, Mock의 예제·테스트 셀은 실행하지 않습니다. 템플릿 파일이 없으면 오류로 중단합니다.

**입력 및 출력 예시**

노트북 실행 후 현재 Mock의 전체 상태와 목표를 전달합니다.

```py
plan = oracle(result["full_state"], result["full_state"]["goal"])
print(plan)
```

&nbsp;

문서의 step 5 상태(열쇠를 들고 door\_3 앞)에서 결과:

```json
{"solvable": true, "next_action": "Open(door_3)", "path_length": 9, "path": ["Open(door_3)", "MoveTo(room_C)", "MoveTo(door_2)", "Unlock(door_2, key_1)", "Open(door_2)", "MoveTo(room_B)", "MoveTo(table_2)", "PickUp(box_1)", "Done()"]}
```

&nbsp;

풀 수 없는 과제:

```json
{"solvable": false, "next_action": null, "path_length": null, "path": []}
```

&nbsp;

`task` 자체나 `{"task": {...}, "answer": {...}}` 형식도 입력할 수 있습니다. goal 인자를 생략하면 입력의 goal을 사용합니다.

**탐색 규칙**

- 최단 경로 길이에 마지막 `Done()`을 포함합니다.  
- 같은 길이의 경로가 여러 개면 행동 원문 알파벳 순으로 선택합니다.  
- 무작위로 섞인 선택지를 정렬해 탐색하므로 선택지 순서에 영향을 받지 않습니다.  
- 입력 상태와 호출한 Mock 환경을 변경하지 않습니다.  
- 목표를 이미 달성한 경우 다음 행동은 `Done()`, 경로 길이는 1입니다.  
- 최단 경로는 물리적 해결 가능성 기준입니다. max\_steps는 탐색에 적용하지 않으며, 파이프라인에서 남은 step 수와 path\_length를 비교해야 합니다.  
- `max_states`로 탐색 상태 수를 제한할 수 있습니다. 한도 도달 시 RuntimeError를 발생시키며 `solvable: false`로 잘못 판정하지 않습니다.

**검증 현황**

실제 템플릿으로 6개 테스트를 모두 통과했습니다.

| 검사 | 결과 |
| :---- | :---- |
| 4-1 초기 과제 | 최단 경로 13 step, Mock 실행 성공 |
| 문서 step 5 상태 | 다음 행동 Open(door\_3), 남은 경로 9 step |
| step 5 선택지 및 validate | 13개, 문서 4-3 판정과 일치 |
| room\_B 구역 1 → table\_2 | path\_blocked |
| 해결 불가능 수동과제5 | solvable: false |
| 알파벳 순·입력 보존·목표 달성·탐색 한도 | 통과 |

&nbsp;

수동과제 1\~5의 BFS 길이는 각각 13, 4, 11, 13, 해결 불가능입니다. 찾은 성공 경로는 모두 Mock에서 재실행했습니다.

수동과제3의 제공 답안은 12 step이지만 실제 최단 경로는 11 step입니다. 열린 door\_2 앞으로 이동하지 않고 room\_B로 바로 이동할 수 있습니다. 원본 과제·답안은 수정하지 않았습니다.

4-1에서 알파벳 순으로 선택한 경로는 문서 예시와 순서가 다를 수 있으며, 길이는 동일한 13 step입니다. 문서 step 5 검사는 문서가 지정한 상태를 별도로 구성해 확인합니다.

**아직 안 되는 것**

- 실제 Unity 및 LLM 파이프라인과의 연결 검증은 미실행입니다.  
- BFS는 상태 수가 큰 과제에서 메모리·시간이 많이 필요할 수 있습니다.