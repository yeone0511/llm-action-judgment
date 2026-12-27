import copy
import json
import math
import re
from pathlib import Path
from decimal import Decimal

FURNITURE_PREFIXES = ("table", "shelf", "desk", "counter")


class MockUnityEnvironment:
    # ===== 규칙 설정 (형식문서 v3) =====
    MAX_HOLD = 2              # 최대로 들 수 있는 개수 (hand_full)
    DEFAULT_MAX_STEPS = 30    # task에 max_steps가 없을 때 기본값
    DEFAULT_CARRY_LIMIT = 10  # 들 수 있는 무게 합 (kg)

    def __init__(self, templates=None, ignore_new_constraints=False):
        # templates: Unity 담당이 공유한 템플릿 목록 (생략 시 task 자체로 검사)
        # ignore_new_constraints: L3 확인용, 장애물·폭·무게만 무시
        self.templates = copy.deepcopy(templates)
        self.ignore_new_constraints = ignore_new_constraints
        self.objects = {}
        self.rooms = set()
        self.agent = {}
        self.instruction = ""
        self.goal = {}
        self.template = None
        self.level = None
        self.seed = None
        self.max_steps = self.DEFAULT_MAX_STEPS
        self.step_count = 0
        self.done = False
        self.visited_rooms = set()
        self.started = False

    # =========================================================
    # 1. 과제 시작 (reset)
    # =========================================================
    def reset(self, task):
        """task 또는 reset 메시지를 받아 초기 결과를 반환 (입력 원본은 바꾸지 않음)"""
        if isinstance(task, dict) and task.get("type") == "reset":
            task = task.get("task")
        if not isinstance(task, dict):
            raise ValueError("reset에는 task 딕셔너리가 필요합니다")

        # 잘못된 과제가 들어와도 기존 환경은 유지
        candidate = type(self)(self.templates, self.ignore_new_constraints)
        candidate._load_task(copy.deepcopy(task))
        self.__dict__.update(candidate.__dict__)
        return self._result(True, None, "과제가 시작되었습니다")

    def _load_task(self, task):
        self.template = task.pop("template", None)
        self.level = task.pop("level", None)
        self.seed = task.pop("seed", None)
        self.instruction = task.pop("instruction", "")
        self.goal = task.pop("goal", {})
        self.max_steps = task.pop("max_steps", self.DEFAULT_MAX_STEPS)
        agent = task.pop("agent", {})
        self.agent = {
            "room": agent.get("room"), "near": agent.get("near"), "zone": None,
            "holding": list(agent.get("holding", [])),
            "carry_limit": agent.get("carry_limit", self.DEFAULT_CARRY_LIMIT),
        }
        if self.templates is not None:
            templates = self.templates
            if isinstance(templates, (str, Path)):
                templates = json.loads(Path(templates).read_text(encoding="utf-8"))
            if isinstance(templates, list):
                templates = {t["template"]: t for t in templates}
            elif "template" in templates:
                templates = {templates["template"]: templates}
            self.templates = templates
            if self.template not in templates:
                raise ValueError(f"등록되지 않은 template: {self.template}")
            fixed = {}
            for group in ("doors", "furniture", "obstacles"):
                fixed.update(templates[self.template].get(group, {}))
            for oid, values in fixed.items():
                supplied = task.setdefault(oid, {})
                for field, value in values.items():
                    if field in supplied and supplied[field] != value:
                        raise ValueError(f"template과 {oid}.{field}가 다릅니다")
                    supplied.setdefault(field, copy.deepcopy(value))
        self.objects = task  # 메타 정보·agent를 뺀 나머지 항목은 전부 물건
        self._fill_defaults()
        self._check_task()
        self.agent["zone"] = self._zone_of(self.agent["near"], self.agent["room"])
        self._sync_holding()
        self.visited_rooms = {self.agent["room"]}
        self.started = True

    def _fill_defaults(self):
        """문서에 명시된 기본값만 채우기 (가구 자동 생성·문 연결 추정은 v3에서 삭제)"""
        for oid, o in self.objects.items():
            if not isinstance(o, dict):
                raise ValueError(f"{oid}의 상태는 딕셔너리여야 합니다")
            kind = self._type(oid)
            if kind == "door":
                o.setdefault("open", False)
                o.setdefault("locked", False)
                o.setdefault("key", None)
                o.setdefault("zones", {})
            elif kind == "drawer":
                o.setdefault("open", False)
            if kind in ("key", "item"):
                place = o.get("on", o.get("in"))
                if place in self.objects:
                    o.setdefault("room", self.objects[place].get("room"))
                    if "zone" in self.objects[place]:
                        o.setdefault("zone", self.objects[place]["zone"])
                if oid in self.agent["holding"]:
                    o["held"] = True
                    o.pop("on", None)
                    o.pop("in", None)
                    o["room"] = self.agent["room"]

        self.rooms = {o["room"] for o in self.objects.values() if "room" in o}
        if self.agent["room"]:
            self.rooms.add(self.agent["room"])
        for oid, o in self.objects.items():
            if self._type(oid) == "door":
                self.rooms.update(o.get("connects", []))

    def _check_task(self):
        """입력의 모순은 바로 알림 (reset 입력 오류는 ValueError, 행동 실패와 구분)"""
        if not isinstance(self.template, str) or not self.template:
            raise ValueError("template은 필수입니다")
        if not isinstance(self.agent["room"], str) or not self.agent["room"].startswith("room_"):
            raise ValueError("agent.room에는 room_로 시작하는 방 ID가 필요합니다")
        if type(self.max_steps) is not int or self.max_steps <= 0:
            raise ValueError("max_steps는 양의 정수입니다")
        self._number(self.agent["carry_limit"], "carry_limit")
        if len(self.agent["holding"]) > self.MAX_HOLD or len(set(self.agent["holding"])) != len(self.agent["holding"]):
            raise ValueError("holding은 중복 없이 최대 2개입니다")
        pairs, obstacles = set(), {}
        for oid, o in self.objects.items():
            kind = self._type(oid)
            if kind == "door":
                connects = o.get("connects", [])
                if len(connects) != 2 or len(set(connects)) != 2:
                    raise ValueError(f"{oid}: connects에는 서로 다른 2개의 방이 필요합니다")
                if any(not isinstance(r, str) or not r.startswith("room_") for r in connects):
                    raise ValueError(f"{oid}: connects는 방 ID로 지정해주세요")
                pair = frozenset(connects)
                if pair in pairs:
                    raise ValueError("같은 두 방을 잇는 문은 최대 1개입니다")
                pairs.add(pair)
                if o["locked"] and o["open"]:
                    raise ValueError(f"{oid}: 잠긴 문은 닫혀 있어야 합니다")
                if o["locked"] and (o["key"] not in self.objects or self._type(o["key"]) != "key"):
                    raise ValueError(f"{oid}: 잠긴 문의 key가 필요합니다")
                self._number(o.get("width"), f"{oid}.width", positive=True)
            else:
                if o.get("room") not in self.rooms:
                    raise ValueError(f"{oid}: room이 필요합니다")
                if kind == "drawer":
                    if o.get("locked"):
                        raise ValueError("서랍은 잠금이 없습니다")
                    self._number(o.get("width"), f"{oid}.width", positive=True)
                elif kind == "obstacle":
                    room = o["room"]
                    if room in obstacles or o.get("between") != [1, 2]:
                        raise ValueError("방당 장애물 1개, between=[1, 2]만 지원합니다")
                    obstacles[room] = oid
                    self._number(o.get("gap"), f"{oid}.gap")
                    if not isinstance(o.get("label"), str):
                        raise ValueError(f"{oid}.label이 필요합니다")
                elif kind in ("key", "item"):
                    self._number(o.get("weight"), f"{oid}.weight")
                    self._number(o.get("width"), f"{oid}.width", positive=True)
                    held = oid in self.agent["holding"]
                    if bool(o.get("held")) != held:
                        raise ValueError(f"{oid}: held와 holding이 다릅니다")
                    if not held:
                        if ("on" in o) == ("in" in o):
                            raise ValueError(f"{oid}: on 또는 in 한 개만 필요합니다")
                        place = o.get("on", o.get("in"))
                        expected = "furniture" if "on" in o else "drawer"
                        if place not in self.objects or self._type(place) != expected:
                            raise ValueError(f"{oid}: 잘못된 배치 위치 {place}")
                        parent = self.objects[place]
                        if o["room"] != parent["room"] or o.get("zone") != parent.get("zone"):
                            raise ValueError(f"{oid}: 위치의 room/zone과 일치해야 합니다")
        for oid in self.agent["holding"]:
            if oid not in self.objects or self._type(oid) not in ("key", "item"):
                raise ValueError(f"집을 수 없는 holding: {oid}")
        for room in obstacles:
            for oid, o in self.objects.items():
                if self._type(oid) == "obstacle" or o.get("held"):
                    continue
                if self._in_room(oid, room) and self._zone_of(oid, room) not in (1, 2):
                    raise ValueError(f"{oid}: {room} 쪽 zone이 필요합니다")
        near = self.agent["near"]
        if near is not None and (near not in self.objects or self._type(near) not in ("door", "drawer", "furniture") or not self._in_room(near, self.agent["room"])):
            raise ValueError("agent.near는 현재 방의 가구·서랍·문이어야 합니다")
        if self.agent["room"] in obstacles and near is None:
            raise ValueError("장애물이 있는 시작 방에는 agent.near가 필요합니다")
        if "holding" in self.goal:
            obj = self.goal["holding"]
            if obj not in self.objects or self._type(obj) not in ("key", "item"):
                raise ValueError("goal.holding에는 들 수 있는 물건 ID가 필요합니다")
        elif "on" in self.goal:
            pair = self.goal["on"]
            if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(x, str) for x in pair):
                raise ValueError('goal.on은 ["apple_1", "table_1"] 형식입니다')
            obj, place = pair
            if obj not in self.objects or self._type(obj) not in ("key", "item") or place not in self.objects or self._type(place) != "furniture":
                raise ValueError("goal.on의 물건·가구를 확인해주세요")
        else:
            raise ValueError("goal에는 holding 또는 on이 필요합니다")
        self._check_template()

    def _check_template(self):
        """공유 템플릿을 받았을 때만 고정 구조·폭·gap을 대조"""
        if self.templates is None:
            return
        templates = self.templates
        if isinstance(templates, dict) and "template" in templates:
            templates = {templates["template"]: templates}
        elif isinstance(templates, list):
            templates = {t["template"]: t for t in templates}
        if self.template not in templates:
            raise ValueError(f"등록되지 않은 template: {self.template}")
        template = templates[self.template]
        if set(template["rooms"]) != self.rooms:
            raise ValueError("template과 방 목록이 다릅니다")
        fixed = {}
        for group in ("doors", "furniture", "obstacles"):
            fixed.update(template.get(group, {}))
        actual = {oid for oid in self.objects if self._type(oid) in ("door", "drawer", "furniture", "obstacle")}
        if set(fixed) != actual:
            raise ValueError("template과 고정 대상 목록이 다릅니다")
        for oid, values in fixed.items():
            for field, value in values.items():
                if self.objects[oid].get(field) != value:
                    raise ValueError(f"template과 {oid}.{field}가 다릅니다")

    # =========================================================
    # 2. 행동 판정 (check) / 실행 (apply) / step / validate
    # =========================================================
    def check(self, msg):
        """현재 상태에서 판정만 하기 (상태·step 수·종료 여부는 바꾸지 않음)"""
        if not self.started or self.done:
            return self._judgment(False, "invalid_action", "시작 전이거나 이미 종료된 과제입니다")
        if not isinstance(msg, dict):
            return self._judgment(False, "invalid_action", "행동은 JSON 객체여야 합니다")
        action, t = msg.get("action"), msg.get("target")
        if not isinstance(action, str):
            return self._judgment(False, "invalid_action", "행동 이름이 필요합니다")
        handlers = {"MoveTo": self._check_move_to, "PickUp": self._check_pick_up,
                    "Open": self._check_open, "Unlock": self._check_unlock,
                    "Put": self._check_put, "Done": self._check_finish}
        if action not in handlers:
            return self._judgment(False, "invalid_action", f"알 수 없는 행동: {action}")
        if action == "Done":
            if any(k in msg for k in ("target", "tool", "place")):
                return self._judgment(False, "invalid_action", "Done에는 인자가 없습니다")
        else:
            if not isinstance(t, str) or (t not in self.objects and not (action == "MoveTo" and t in self.rooms)):
                return self._judgment(False, "invalid_action", f"존재하지 않는 대상: {t}")
            if "tool" in msg and action != "Unlock" or "place" in msg and action != "Put":
                return self._judgment(False, "invalid_action", "행동과 인자 종류가 맞지 않습니다")
        return handlers[action](msg)

    def apply(self, msg, count_step=True):
        """판정 후 성공한 행동만 반영 (외부에서 받은 판정은 믿지 않고 다시 판정)"""
        result = self.check(msg)
        if not self.started or self.done:
            return self._result(**result)
        if count_step:
            self.step_count += 1
        action, t = (msg.get("action"), msg.get("target")) if isinstance(msg, dict) else (None, None)
        if result["success"]:
            if action == "MoveTo":
                if t in self.rooms:
                    door = self._door_between(self.agent["room"], t)
                    self.agent["room"] = t
                    self.agent["near"] = door
                    self.visited_rooms.add(t)
                else:
                    self.agent["near"] = t
                self.agent["zone"] = self._zone_of(self.agent["near"], self.agent["room"])
                self._sync_holding()
            elif action == "PickUp":
                self.objects[t]["held"] = True
                self.objects[t].pop("on", None)
                self.objects[t].pop("in", None)
                self.agent["holding"].append(t)
                self._sync_holding()
            elif action == "Open":
                self.objects[t]["open"] = True
            elif action == "Unlock":
                self.objects[t]["locked"] = False  # Open은 따로 필요
            elif action == "Put":
                place = msg["place"]
                o = self.objects[t]
                o.pop("held", None)
                o.pop("on", None)
                o.pop("in", None)
                o["room"] = self.agent["room"]
                o.pop("zone", None)
                if self._zone_of(place, self.agent["room"]) is not None:
                    o["zone"] = self._zone_of(place, self.agent["room"])
                o["in" if self._type(place) == "drawer" else "on"] = place
                self.agent["holding"].remove(t)
        if action == "Done" and result["fail_reason"] != "invalid_action":
            self.done = True  # 목표 미달성도 바로 종료 (물리 상태는 그대로)
        elif self.step_count >= self.max_steps:
            self.done = True
            result["message"] += " (최대 스텝 도달로 종료)"
        return self._result(**result)

    def step(self, msg, count_step=True):
        """step 메시지 실행. 오라클 보정 행동은 count_step=False (agent step만 셈)"""
        return self.apply(msg, count_step=count_step)

    def validate(self, msg):
        """validate 메시지 또는 행동 목록의 전체 판정 (모두 같은 현재 상태 기준)"""
        actions = msg.get("actions") if isinstance(msg, dict) else msg
        if not isinstance(actions, list):
            raise ValueError("validate.actions는 목록이어야 합니다")
        results = []
        for action in actions:
            entry = {k: copy.deepcopy(action[k]) for k in ("action", "target", "tool", "place") if isinstance(action, dict) and k in action}
            entry.update(self.check(action))
            results.append(entry)
        return {"results": results}

    def handle(self, msg):
        """통신용 입구: reset / step / validate / ping / debug"""
        kind = msg.get("type")
        if kind == "reset":
            return self.reset(msg)
        if kind == "step":
            return self.step(msg)
        if kind == "validate":
            return self.validate(msg)
        if kind == "ping":
            return {"success": True, "message": "pong"}  # ping/debug 응답 세부 모양은 Mock용
        if kind == "debug":
            return {"objects": sorted(self.objects)}
        raise ValueError(f"알 수 없는 메시지 type: {kind}")

    # ---------------- 행동별 규칙 (3-9 우선순위) ----------------
    def _check_move_to(self, msg):
        t = msg["target"]
        room = self.agent["room"]
        if t in self.rooms:
            if t == room:
                return self._judgment(False, "invalid_action", "현재 방으로 이동할 수 없습니다")
            door = self._door_between(room, t)
            if door is None:
                return self._judgment(False, "invalid_action", f"{t}는 바로 이어진 방이 아닙니다")
            result = self._check_cross_zone(door)
            if result is not None:
                return result
            o = self.objects[door]
            if o["locked"]:
                return self._judgment(False, "door_locked", f"{door}이 잠겨 있어 지나갈 수 없습니다")
            if not o["open"]:
                return self._judgment(False, "door_closed", f"{door}이 닫혀 있어 지나갈 수 없습니다")
            if not self.ignore_new_constraints and self._holding_width() > o["width"]:
                return self._judgment(False, "too_big", f"들고 있는 물건이 {door}의 폭보다 큽니다")
            return self._judgment(True, None, f"{door}을 지나 {t}로 이동해 문 앞에 섰습니다")
        if self._type(t) not in ("door", "drawer", "furniture") or not self._in_this_room(t):
            return self._judgment(False, "invalid_action", f"{t}은 현재 방의 이동 대상이 아닙니다")
        result = self._check_cross_zone(t)
        return result if result is not None else self._judgment(True, None, f"{t} 앞으로 이동했습니다")

    def _check_pick_up(self, msg):
        t = msg["target"]
        o = self.objects[t]
        if self._type(t) not in ("key", "item") or o.get("held") or not self._in_this_room(t):
            return self._judgment(False, "invalid_action", f"{t}은 현재 방에서 집을 수 있는 물건이 아닙니다")
        if self._too_far(t):
            return self._judgment(False, "too_far", f"{t}이 너무 멀리 있습니다")
        if "in" in o and not self.objects[o["in"]]["open"]:
            return self._judgment(False, "container_closed", f"{o['in']}이 닫혀 있습니다")
        if len(self.agent["holding"]) >= self.MAX_HOLD:
            return self._judgment(False, "hand_full", f"이미 {self.MAX_HOLD}개를 들고 있습니다")
        if not self.ignore_new_constraints and sum((Decimal(str(self.objects[oid]["weight"])) for oid in self.agent["holding"]), Decimal(0)) + Decimal(str(o["weight"])) > Decimal(str(self.agent["carry_limit"])):
            return self._judgment(False, "too_heavy", f"{t}을 집으면 들 수 있는 무게를 넘습니다")
        return self._judgment(True, None, f"{t}을 집었습니다")

    def _check_open(self, msg):
        t = msg["target"]
        if self._type(t) not in ("door", "drawer") or not self._in_this_room(t):
            return self._judgment(False, "invalid_action", f"{t}은 이 방에서 열 수 없습니다")
        if self._too_far(t):
            return self._judgment(False, "too_far", f"{t}이 너무 멀리 있습니다")
        if self.objects[t].get("locked"):
            return self._judgment(False, "door_locked", f"{t}이 잠겨 있습니다")
        return self._judgment(True, None, f"{t}을 열었습니다")  # 이미 열려 있어도 성공

    def _check_unlock(self, msg):
        t, tool = msg["target"], msg.get("tool")
        o = self.objects[t]
        if self._type(t) != "door" or not self._in_this_room(t):
            return self._judgment(False, "invalid_action", f"{t}은 이 방에서 잠금 해제할 수 없습니다")
        if tool is not None and (not isinstance(tool, str) or tool not in self.objects or self._type(tool) != "key"):
            return self._judgment(False, "invalid_action", "Unlock의 tool은 열쇠여야 합니다")
        if self._too_far(t):
            return self._judgment(False, "too_far", f"{t}이 너무 멀리 있습니다")
        if not o["locked"]:
            return self._judgment(True, None, f"{t}은 이미 잠겨 있지 않습니다")
        if tool not in self.agent["holding"]:
            return self._judgment(False, "no_key", "열쇠를 들고 있지 않습니다")
        if o["key"] != tool:
            return self._judgment(False, "wrong_key", f"{tool}은 {t}의 열쇠가 아닙니다")
        return self._judgment(True, None, f"{t}의 잠금을 해제했습니다")

    def _check_put(self, msg):
        t, place = msg["target"], msg.get("place")
        if self._type(t) not in ("key", "item") or not isinstance(place, str) or place not in self.objects or self._type(place) not in ("furniture", "drawer") or not self._in_this_room(place) or not self._in_this_room(t):
            return self._judgment(False, "invalid_action", "Put의 물건·위치 종류나 방이 맞지 않습니다")
        if t not in self.agent["holding"]:
            return self._judgment(False, "hand_empty", f"{t}을 들고 있지 않습니다")
        if self._too_far(place):
            return self._judgment(False, "too_far", f"{place}이 너무 멀리 있습니다")
        if self._type(place) == "drawer":
            if not self.objects[place]["open"]:
                return self._judgment(False, "container_closed", f"{place}이 닫혀 있습니다")
            if not self.ignore_new_constraints and self.objects[t]["width"] > self.objects[place]["width"]:
                return self._judgment(False, "too_big", f"{t}이 {place}의 입구 폭보다 큽니다")
        return self._judgment(True, None, f"{t}을 {place}에 내려놓았습니다")

    def _check_finish(self, msg):
        if self._goal_met():
            return self._judgment(True, None, "목표를 달성했습니다")
        return self._judgment(False, "goal_not_met", "목표를 달성하지 못했습니다")

    def _goal_met(self):
        if "holding" in self.goal:
            return self.goal["holding"] in self.agent["holding"]
        if "on" in self.goal:
            obj, place = self.goal["on"]
            return not self.objects[obj].get("held") and self.objects[obj].get("on") == place
        return False

    # =========================================================
    # 3. 결과 만들기 (시험지 / 답안지 분리)
    # =========================================================
    @staticmethod
    def _judgment(success, fail_reason, message):
        return {"success": success, "fail_reason": fail_reason, "message": message}

    def _result(self, success, fail_reason, message):
        """형식문서의 결과 형식으로 묶기"""
        return {
            "success": success, "fail_reason": fail_reason, "message": message,
            "done": self.done,
            "observation": _round_numbers(self._observation()) if self.started else {},  # 시험지: LLM용
            "full_state": self._full_state() if self.started else {},    # 답안지: 오라클용
        }

    def _observation(self):
        """현재 방 + 방문했던 다른 방 (닫힌 서랍·장애물 너머도 보임)"""
        agent = {"carry_limit": self.agent["carry_limit"], "holding_weight": self._holding_weight()}
        if self.agent["zone"] is not None:
            agent["zone"] = self.agent["zone"]
        return {
            "instruction": self.instruction, "location": self.agent["room"],
            "near": self.agent["near"], "agent": agent,
            "visible": self._visible_in_room(self.agent["room"]),
            "inventory": [{"id": oid, "weight": self.objects[oid]["weight"], "width": self.objects[oid]["width"]} for oid in self.agent["holding"]],
            "visited_rooms": {room: self._visible_in_room(room) for room in sorted(self.visited_rooms) if room != self.agent["room"]},
        }

    def _visible_in_room(self, room):
        visible = []
        has_obstacle = self._obstacle_in(room) is not None
        for oid, o in self.objects.items():
            if o.get("held") or not self._in_room(oid, room):
                continue
            kind = self._type(oid)
            entry = {"id": oid}
            if kind == "door":
                entry.update(state="locked" if o["locked"] else "open" if o["open"] else "closed",
                             leads_to=next(r for r in o["connects"] if r != room), key=o["key"], width=o["width"])
            elif kind == "drawer":
                entry.update(state="open" if o["open"] else "closed", width=o["width"])
            elif kind in ("key", "item"):
                for field in ("on", "in", "weight", "width"):
                    if field in o:
                        entry[field] = copy.deepcopy(o[field])
            elif kind == "obstacle":
                for field in ("label", "between", "gap"):
                    entry[field] = copy.deepcopy(o[field])
            if has_obstacle and kind != "obstacle":
                entry["zone"] = self._zone_of(oid, room)
            visible.append(entry)
        return visible

    def _full_state(self):
        """reset의 task와 같은 구조 + 현재 값 (중간 상태를 그대로 reset에 전달 가능)"""
        state = {"template": self.template, "level": self.level, "seed": self.seed,
                 "instruction": self.instruction, "goal": copy.deepcopy(self.goal),
                 "max_steps": self.max_steps, "agent": copy.deepcopy(self.agent)}
        state.update(copy.deepcopy(self.objects))
        for oid, obj in self.objects.items():
            out = state[oid]
            if self._type(oid) == "door":
                zones = {r: z for r, z in out.get("zones", {}).items()
                         if r in out["connects"] and self._obstacle_in(r) is not None and z in (1, 2)}
                if zones:
                    out["zones"] = zones
                else:
                    out.pop("zones", None)
            elif self._obstacle_in(out.get("room")) is None or not out.get("zone"):
                out.pop("zone", None)
        return _round_numbers(state)

    def get_state(self):
        """탐색용 전체 스냅샷 (step 수·종료 여부·방문 기록도 보관)"""
        return copy.deepcopy(self.__dict__)

    def set_state(self, state):
        """get_state()로 얻은 스냅샷 복원 (신뢰할 수 있는 내부 데이터용)"""
        self.__dict__ = copy.deepcopy(state)

    # =========================================================
    # 4. 내부 도우미 함수
    # =========================================================
    @staticmethod
    def _type(oid):
        prefix = oid.split("_")[0]
        if prefix in ("door", "drawer", "key", "obstacle"):
            return prefix
        return "furniture" if prefix in FURNITURE_PREFIXES else "item"

    @staticmethod
    def _number(value, name, positive=False):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 or (positive and value == 0):
            raise ValueError(f"{name}: 유한한 {'양수' if positive else '0 이상 숫자'}가 필요합니다")

    def _in_room(self, oid, room):
        o = self.objects[oid]
        return room in o["connects"] if self._type(oid) == "door" else o.get("room") == room

    def _in_this_room(self, oid):
        return self._in_room(oid, self.agent["room"])

    def _zone_of(self, oid, room):
        if oid is None or self._obstacle_in(room) is None:
            return None
        o = self.objects[oid]
        return o.get("zones", {}).get(room) if self._type(oid) == "door" else o.get("zone")

    def _obstacle_in(self, room):
        return next((oid for oid, o in self.objects.items() if self._type(oid) == "obstacle" and o["room"] == room), None)

    def _check_cross_zone(self, target):
        """구역 그래프: 같은 구역은 바로 이동, 다른 구역은 gap만 통과 가능"""
        if self.ignore_new_constraints:
            return None
        obstacle = self._obstacle_in(self.agent["room"])
        if obstacle is None or self.agent["zone"] == self._zone_of(target, self.agent["room"]):
            return None
        gap = self.objects[obstacle]["gap"]
        if gap == 0:
            return self._judgment(False, "path_blocked", f"{obstacle}이 {target}로 가는 길을 막고 있습니다")
        if self._holding_width() > gap:
            return self._judgment(False, "too_big", f"들고 있는 물건이 {obstacle}의 틈보다 큽니다")
        return None

    def _door_between(self, a, b):
        return next((oid for oid, o in self.objects.items() if self._type(oid) == "door" and set(o["connects"]) == {a, b}), None)

    def _is_near(self, oid):
        near = self.agent["near"]
        o = self.objects[oid]
        return near is not None and (near == oid or o.get("on") == near or o.get("in") == near)

    def _too_far(self, oid):
        return not self._is_near(oid)

    def _holding_weight(self):
        return float(sum((Decimal(str(self.objects[oid]["weight"])) for oid in self.agent["holding"]), Decimal(0)))

    def _holding_width(self):
        return max((self.objects[oid]["width"] for oid in self.agent["holding"]), default=0)

    def _sync_holding(self):
        """들고 있는 물건의 room·zone도 현재 에이전트 위치와 맞춤"""
        for oid in self.agent["holding"]:
            o = self.objects[oid]
            o["room"] = self.agent["room"]
            o.pop("zone", None)
            if self.agent["zone"] is not None:
                o["zone"] = self.agent["zone"]


# =========================================================
# 행동 문자열 → step 메시지 변환 (LLM 응답 처리용)
# =========================================================
def parse_action(text):
    """'Unlock(door_1, key_1)' → {"type": "step", "action": "Unlock", "target": "door_1", "tool": "key_1"}"""
    if not isinstance(text, str):
        raise ValueError("행동 원문은 문자열이어야 합니다")
    match = re.fullmatch(r"\s*([A-Za-z]+)\(([^()]*)\)\s*", text)
    if match is None:
        raise ValueError(f"행동 표기를 확인해주세요: {text}")
    name, raw_args = match.groups()
    args = [a.strip() for a in raw_args.split(",")] if raw_args.strip() else []
    counts = {"MoveTo": 1, "PickUp": 1, "Open": 1, "Unlock": 2, "Put": 2, "Done": 0}
    if name not in counts or len(args) != counts[name] or any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", a) for a in args):
        raise ValueError(f"행동 이름·인자 수·ID를 확인해주세요: {text}")
    msg = {"type": "step", "action": name}
    if args:
        msg["target"] = args[0]
    if len(args) == 2:
        msg["tool" if name == "Unlock" else "place"] = args[1]
    return msg


def action_to_text(msg):
    """step 메시지 → 로그·DPO에서 쓰는 행동 원문"""
    action = msg["action"]
    args = [] if action == "Done" else [msg["target"]]
    if action in ("Unlock", "Put"):
        args.append(msg["tool" if action == "Unlock" else "place"])
    text = f"{action}({', '.join(args)})"
    parse_action(text)  # 잘못된 이름·인자 조합은 바로 알림
    return text


def _round_numbers(value):
    """Normalize JSON numbers without changing internal comparison precision."""
    if isinstance(value, float):
        return round(value, 3)
    if isinstance(value, dict):
        return {k: _round_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_round_numbers(v) for v in value]
    return value


def generate_choices(observation, rng=None):
    """v3 section 7: type-based candidates; retain physically failing actions."""
    visible = observation["visible"]
    holding = observation["inventory"]
    kind = MockUnityEnvironment._type
    places = [o["id"] for o in visible if kind(o["id"]) in ("door", "drawer", "furniture")]
    choices = [f"MoveTo({p})" for p in places if p != observation["near"]]
    rooms = dict.fromkeys(o["leads_to"] for o in visible if kind(o["id"]) == "door")
    choices += [f"MoveTo({r})" for r in rooms]
    choices += [f"PickUp({o['id']})" for o in visible if kind(o["id"]) in ("item", "key")]
    choices += [f"Open({o['id']})" for o in visible if kind(o["id"]) in ("door", "drawer")]
    choices += [f"Unlock({o['id']}, {key['id']})" for o in visible if kind(o["id"]) == "door"
                for key in holding if kind(key["id"]) == "key"]
    choices += [f"Put({o['id']}, {p})" for o in holding for p in places if kind(p) in ("furniture", "drawer")]
    import random
    choices.append("Done()")
    (rng or random).shuffle(choices)
    return choices


