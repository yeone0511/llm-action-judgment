



def check(task, actions, expect, env_cls=MockUnityEnvironment):
    """행동마다 기대한 결과(OK 또는 실패 코드)가 나오는지 확인"""
    assert len(actions) == len(expect)
    env = env_cls(); env.reset(task); ok = True
    for a, e in zip(actions, expect):
        before = env._full_state()
        msg = parse_action(a)
        predicted = env.check(msg)
        r = env.step(msg)
        got = "OK" if r["success"] else r["fail_reason"]
        same = (predicted["success"], predicted["fail_reason"]) == (r["success"], r["fail_reason"])
        unchanged = r["success"] or before == r["full_state"]
        ok &= (got == e and same and unchanged)
        print(f"  {'✓' if got == e and same and unchanged else '✗'} {a:26} 기대 {e:17} 결과 {got}")
    return env, r, ok

base = copy.deepcopy(TASK_V3)
base["max_steps"] = 100
base["key_2"] = {"room": "room_A", "on": "table_1", "weight": 0.1, "width": 0.05}
base["mug_1"] = {"room": "room_A", "on": "table_1", "weight": 1, "width": 0.2}
base["box_2"] = {"room": "room_A", "on": "table_1", "weight": 12, "width": 0.7}
passed = []

print("[1] 문서 정답 경로 / Done 성공 / step 수")
env, r, ok = check(TASK_V3, CORRECT_PATH, ["OK"] * 13)
passed.append(ok and r["done"] and env.step_count == 13)

print("[2] 문서 step 5 validate / 판정 전후 상태·step 수 동일")
env = MockUnityEnvironment(); env.reset(TASK_V3)
for a in CORRECT_PATH[:4]: env.step(parse_action(a))
before = env.get_state(); results = env.validate(VALIDATE_STEP5)["results"]
passed.append([r["fail_reason"] for r in results] == [None, "too_far", "door_closed"] and before == env.get_state())

print("[3] 거리 먼저 / 서랍 / Put / hand_empty / goal_not_met")
_, _, ok = check(base,
    ["PickUp(key_1)", "MoveTo(drawer_1)", "PickUp(key_1)", "Open(drawer_1)", "PickUp(key_1)",
     "Put(key_2, drawer_1)", "Put(key_1, table_1)", "Put(key_1, drawer_1)", "Done()"],
    ["too_far", "OK", "container_closed", "OK", "OK", "hand_empty", "too_far", "OK", "goal_not_met"])
passed.append(ok)

print("[4] no_key / wrong_key / door_locked / door_closed / 불필요한 열기·해제")
_, _, ok = check(base,
    ["MoveTo(door_3)", "Unlock(door_3, key_1)", "MoveTo(table_1)", "PickUp(key_2)",
     "MoveTo(door_3)", "Open(door_3)", "Open(door_3)", "MoveTo(room_C)",
     "MoveTo(door_2)", "Open(door_2)", "Unlock(door_2, key_1)", "Unlock(door_2, key_2)", "MoveTo(room_B)"],
    ["OK", "OK", "OK", "OK", "OK", "OK", "OK", "OK", "OK", "door_locked", "no_key", "wrong_key", "door_locked"])
passed.append(ok)

print("[5] 손 개수 먼저 / 무게 / 한도와 같은 무게")
_, _, ok = check(base,
    ["PickUp(box_2)", "PickUp(key_2)", "PickUp(mug_1)", "PickUp(box_2)"],
    ["too_heavy", "OK", "OK", "hand_full"])
passed.append(ok)
task = copy.deepcopy(base); task["box_2"]["weight"] = 9.9
_, _, ok = check(task, ["PickUp(key_2)", "PickUp(box_2)"], ["OK", "OK"])
passed.append(ok)

print("[6] 물건·장애물 이동 X / 다른 방 대상 X / 비인접 방 X / 종류 검사 먼저")
_, _, ok = check(base,
    ["MoveTo(box_1)", "MoveTo(obstacle_1)", "MoveTo(table_2)", "Open(door_2)", "Open(mug_1)",
     "PickUp(door_1)", "Put(key_1, door_1)", "MoveTo(room_A)", "MoveTo(room_Z)"],
    ["invalid_action"] * 9)
passed.append(ok)
task = copy.deepcopy(base); del task["door_3"]
_, _, ok = check(task, ["MoveTo(room_C)"], ["invalid_action"])
passed.append(ok)

print("[7] 장애물 / 문 이동보다 구역 판정 먼저 / 실패하면 제자리")
task = copy.deepcopy(base); task["agent"] = {"room": "room_B", "near": "door_1"}
_, _, ok = check(task, ["MoveTo(table_2)", "MoveTo(room_C)"], ["path_blocked", "path_blocked"])
passed.append(ok)

print("[8] 틈 크기 / 문 폭 / 최대 폭 하나만 비교 / 폭과 같으면 성공")
task = copy.deepcopy(base); task["obstacle_1"]["gap"] = 0.5
task["agent"] = {"room": "room_B", "near": "table_2"}
_, _, ok = check(task, ["MoveTo(door_1)", "MoveTo(table_2)", "PickUp(box_1)", "MoveTo(door_1)", "MoveTo(room_A)"],
                 ["OK", "OK", "OK", "too_big", "too_big"])
passed.append(ok)
task = copy.deepcopy(base); task["box_2"]["weight"] = 8; task["door_3"]["width"] = 0.6
_, _, ok = check(task, ["PickUp(box_2)", "MoveTo(door_3)", "MoveTo(room_C)", "Open(door_3)", "MoveTo(room_C)"],
                 ["OK", "OK", "door_closed", "OK", "too_big"])
passed.append(ok)
task["door_3"]["width"] = 0.7; task["mug_1"]["width"] = 0.6
_, _, ok = check(task, ["PickUp(box_2)", "PickUp(mug_1)", "MoveTo(door_3)", "Open(door_3)", "MoveTo(room_C)"], ["OK"] * 5)
passed.append(ok)
task = copy.deepcopy(base); task["obstacle_1"]["gap"] = 0.7; task["agent"] = {"room": "room_B", "near": "table_2"}
_, _, ok = check(task, ["PickUp(box_1)", "MoveTo(door_1)"], ["OK", "OK"])
passed.append(ok)

print("[9] 서랍 넣기: 거리 → 닫힘 → 폭 / 집기 크기 무관")
task = copy.deepcopy(base); task["box_2"]["weight"] = 8
_, _, ok = check(task,
    ["PickUp(box_2)", "Put(box_2, drawer_1)", "MoveTo(drawer_1)", "Put(box_2, drawer_1)",
     "Open(drawer_1)", "Put(box_2, drawer_1)", "MoveTo(table_1)", "Put(box_2, table_1)"],
    ["OK", "too_far", "OK", "container_closed", "OK", "too_big", "OK", "OK"])
passed.append(ok)

print("[10] observation: 서랍 안 / 미방문 방 숨김 / 방문 방 최신 값 / 문 반대편 zone")
env = MockUnityEnvironment(); r = env.reset(TASK_V3)
visible = {o["id"]: o for o in r["observation"]["visible"]}
passed.append("key_1" in visible and "box_1" not in visible and visible["door_1"]["key"] is None)
for a in CORRECT_PATH[:10]: r = env.step(parse_action(a))
obs = r["observation"]; visible = {o["id"]: o for o in obs["visible"]}
passed.append(obs["agent"]["zone"] == 2 and visible["door_1"]["zone"] == 1 and visible["door_2"]["key"] == "key_1")
passed.append(set(obs["visited_rooms"]) == {"room_A", "room_C"} and obs["inventory"][0]["weight"] == 0.1)
prior = {o["id"]: o for o in obs["visited_rooms"]["room_C"]}
passed.append(prior["door_2"]["state"] == "open" and prior["door_2"]["leads_to"] == "room_B" and "zone" not in prior["door_2"])

print("[11] goal.on 배열 / validate Done은 종료·step 변화 없음")
task = copy.deepcopy(base); task["goal"] = {"on": ["mug_1", "table_1"]}
env = MockUnityEnvironment(); env.reset(task); before = env.get_state()
passed.append(env.validate([parse_action("Done()")])["results"][0]["success"] and env.get_state() == before)
r = env.step(parse_action("Done()")); passed.append(r["success"] and r["done"])
env = MockUnityEnvironment(); env.reset(base); before = env.get_state()
passed.append(env.validate([parse_action("Done()")])["results"][0]["fail_reason"] == "goal_not_met" and env.get_state() == before)
r = env.step(parse_action("Done()")); passed.append(r["done"] and r["fail_reason"] == "goal_not_met")
passed.append(env.step(parse_action("MoveTo(table_1)"))["fail_reason"] == "invalid_action")

print("[12] 중간 상태 복원 / oracle 보정은 step 제외 / 최대 step / 기본값")
env = MockUnityEnvironment(); env.reset(TASK_V3)
for a in CORRECT_PATH[:10]: env.step(parse_action(a))
state = env.get_state(); middle = env._full_state()
restored = MockUnityEnvironment(); restored.reset(middle)
passed.append(restored._full_state() == middle)
restored.set_state(state); passed.append(restored.get_state() == state)
restored.step(parse_action("MoveTo(table_2)"), count_step=False)
passed.append(restored.step_count == 10 and restored.agent["near"] == "table_2")
task = copy.deepcopy(base); task["max_steps"] = 2
env = MockUnityEnvironment(); env.reset(task)
env.step(parse_action("PickUp(box_2)")); r = env.step(parse_action("PickUp(box_2)"))
passed.append(r["done"] and env.step_count == 2 and r["fail_reason"] == "too_heavy")
task = copy.deepcopy(base); del task["max_steps"]; del task["agent"]["carry_limit"]
env.reset(task); passed.append(env.max_steps == 30 and env.agent["carry_limit"] == 10)

print("[13] 신규 제약 무시 모드 (L3 검증용, 오라클 탐색은 별도)")
env = MockUnityEnvironment(ignore_new_constraints=True)
task = copy.deepcopy(base); task["agent"] = {"room": "room_B", "near": "door_1", "carry_limit": 1}
env.reset(task)
for a in ["MoveTo(table_2)", "PickUp(box_1)", "MoveTo(door_1)"]: passed.append(env.step(parse_action(a))["success"])
# 잠김·닫힘·거리·손 개수는 무시하지 않음
passed.append(env.check(parse_action("MoveTo(room_A)"))["fail_reason"] == "door_closed")

print("[14] template 고정값 대조 / 입력 원본·반환값 복사 / 잘못된 reset 보호")
original = copy.deepcopy(TASK_V3); env = MockUnityEnvironment(templates=TEMPLATE_V3)
r = env.reset(TASK_V3); passed.append(original == TASK_V3)
r["full_state"]["door_1"]["width"] = 999
passed.append(env.objects["door_1"]["width"] == 0.9)
state = env.get_state(); task = copy.deepcopy(TASK_V3); task["door_1"]["width"] = 0.8
try: env.reset(task)
except ValueError: passed.append(env.get_state() == state)
else: passed.append(False)

print("[15] 파싱·원문 변환 / JSON 통신 입구")
for a in CORRECT_PATH: passed.append(action_to_text(parse_action(a)) == a)
for a in ["Done(x)", "PickUp()", "Put(key_1)", "MoveTo(table_1))", "Open(drawer_1) extra"]:
    try: parse_action(a)
    except ValueError: passed.append(True)
    else: passed.append(False)
env = MockUnityEnvironment(); env.handle({"type": "reset", "task": TASK_V3})
passed.append(env.handle({"type": "ping"})["success"] and "door_1" in env.handle({"type": "debug"})["objects"])
passed.append(env.handle(VALIDATE_STEP5)["results"][0]["fail_reason"] == "too_far")

print("[16] 잘못된 Done은 종료하지 않음 / 소수 무게 경계값 / 서랍 폭 경계값")
env = MockUnityEnvironment(); env.reset(base)
r = env.step({"action": "Done", "target": "key_1"})
passed.append(r["fail_reason"] == "invalid_action" and not env.done)
task = copy.deepcopy(base)
task["agent"]["carry_limit"] = 0.3
for oid, weight in [("key_2", 0.1), ("mug_1", 0.2)]: task[oid]["weight"] = weight
_, _, ok = check(task, ["PickUp(key_2)", "PickUp(mug_1)"], ["OK", "OK"])
passed.append(ok)
task = copy.deepcopy(base); task["mug_1"]["width"] = task["drawer_1"]["width"]
_, _, ok = check(task, ["PickUp(mug_1)", "MoveTo(drawer_1)", "Open(drawer_1)", "Put(mug_1, drawer_1)"], ["OK"] * 4)
passed.append(ok)

print("[17] validate 전체 목록은 각 행동을 같은 원본 상태에서 판정")
env = MockUnityEnvironment(); env.reset(base); before = env.get_state()
actions = [parse_action(a) for a in ["MoveTo(drawer_1)", "Open(drawer_1)", "PickUp(key_1)", "Done()"]]
results = env.validate(actions)["results"]
passed.append([r["fail_reason"] for r in results] == [None, "too_far", "too_far", "goal_not_met"] and env.get_state() == before)

print("[18] 잘못된 입력: zone 없는 시작 / 중복 문 / 가구 누락")
for variant in ["near", "connects", "furniture"]:
    task = copy.deepcopy(TASK_V3)
    if variant == "near": task["agent"] = {"room": "room_B"}
    elif variant == "connects": task["door_4"] = copy.deepcopy(task["door_1"])
    else: del task["table_2"]
    try: MockUnityEnvironment().reset(task)
    except ValueError: passed.append(True)
    else: passed.append(False)

print("\n전체 결과:", "모두 통과 ✅" if all(passed) else f"실패 {passed.count(False)}건 ❌")
assert all(passed), "위에서 실패한 규칙을 확인해주세요"
