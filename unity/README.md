# embodied_AI — Unity 환경

졸업 논문(임바디드 에이전트 DPO 데이터 생성)의 Unity 환경 파트.
Python이 JSON 메시지(reset / step / validate)를 보내면, Unity가 형식 문서 v3 규칙대로 판정하고 결과(observation, full_state)를 돌려준다.

- 규칙: 형식 문서 v3 (노션이 원본)
- 템플릿: `three_rooms_1` (방 3개, room_B에 낮은 칸막이로 구역 1·2)

## 실행 방법

1. Unity에서 `SampleScene` 열고 **Play**
2. 콘솔에 `127.0.0.1:5055 에서 Python 연결을 기다리는 중`이 뜨면 준비 완료
3. Python 스크립트 실행 (같은 폴더에 `unity_env.py`, `mock_env.py` 필요)

| 스크립트 | 하는 일 |
| --- | --- |
| `python3 test_41.py` | v3 4-1 예시 과제를 정답 13 step으로 실행 (화면 확인용) |
| `python3 test_common.py` | 공통 테스트 4개 + 추가 규칙 확인 |
| `python3 run_hand_tasks.py hand_tasks/` | 손 과제 폴더 전체를 정답 경로로 실행 |

## 주요 스크립트

| 파일 | 역할 |
| --- | --- |
| `EnvServer.cs` | Python과 JSON 주고받기 (포트 5055) |
| `EnvManager.cs` | 판정·실행 (Check / Apply 분리), reset, observation, full_state, 연출 대기열 |
| `EnvObject.cs` | 문·서랍·가구·물건·장애물 상태 |
| `AgentState.cs` | 에이전트 상태 (방, near, 들고 있는 것, carry_limit) |
| `DoorVisual.cs` | 문(미닫이)·서랍 열림 연출 |

## EnvManager Inspector 설정

- **Use Geometry**: 켜면 경로·크기를 공간 계산(NavMesh, BoxCast)으로, 끄면 값 비교로 판정. 두 결과가 다르면 콘솔에 `[판정 불일치]`
- **Item Prefabs**: `key`, `apple`, `mug`, `box` 프리팹 (과제에 있는 물건만 생성)
- **Show Movement**: 끄면 연출 없이 빠르게 (대량 실행용)

## 씬 규칙 (꼭 지키기)

- `Environment`, `Items` 같은 묶음 폴더는 **Position (0,0,0), Rotation (0,0,0)**
- 문 구멍 폭 0.9, 서랍 칸 폭 0.4 → template 값과 같아야 Mock과 판정이 맞음
- 방·벽·장애물을 옮기면 **NavMesh 다시 Bake**
- 문은 `Door` 레이어 (NavMesh Bake에서 제외, NavMeshObstacle로 열림·닫힘 처리)
- 가구·칸막이에는 NavMeshModifier (Not Walkable)
- Cmd+Shift+F(Align With View)는 선택한 오브젝트를 옮기니 주의

## 진행 상황

- [x] v2: 통신, 행동 규칙 5개
- [x] v3 1차 (10/12): Check/Apply + validate, 방 3개 + 칸막이, 판정 우선순위, path_blocked / too_big / too_heavy, observation·full_state v3, reset(과제 물건만 생성), 연출(이동·미닫이 문·서랍·양손 들기)
  - test_41, test_common, 손 과제 통과
- [x] Mock v3와 일치성 테스트(판정·observation·full_state 전부 일치)
- [x] 연속 실행 테스트 (reset 반복, 속도)
- [x] 두 번째 템플릿 (좁은 문 0.6 / 틈 있는 장애물)
- [ ] 데모 영상

## 알아둘 것

- 장애물 틈(gap > 0)의 크기 판정은 아직 값 비교 (three_rooms_1은 gap 0이라 해당 없음)
- Mock과 맞춰볼 것: `MoveTo(지금 방)` → invalid_action / Put한 물건의 zone = 가구 zone / 빈 칸을 빼는지 null로 넣는지
