"""규칙 과제 1,022개 문항의 정답(오라클)을 별도로 구현한 규칙과 대조한다.

부록 B.2의 규칙과 판정 우선순위만 보고 작성했으며 오라클 코드는 사용하지 않는다.
실행: 저장소 최상위 폴더에서  python check_rule_labels.py
"""
import json, re, unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def find(name):
    for p in ROOT.rglob("*.jsonl"):
        if unicodedata.normalize("NFC", p.name) == name:
            return p
    raise SystemExit(f"파일을 찾을 수 없음: {name}")


def judge(o, action):
    """(성공 여부, 실패 사유)를 반환한다."""
    kind, args = re.match(r"(\w+)\((.*)\)$", action).groups()
    args = [a.strip() for a in args.split(",") if a.strip()]
    vis = {v["id"]: v for v in o["visible"]}
    inv = {v["id"]: v for v in o["inventory"]}
    my_zone = o["agent"].get("zone")
    obstacles = [v for v in o["visible"] if v["id"].startswith("obstacle")]
    widest = max([v.get("width", 0) for v in inv.values()] or [0])

    def is_near(t):
        v = vis.get(t, {})
        return t == o["near"] or o["near"] in (v.get("on"), v.get("in"))

    def blocked(t):
        z = vis.get(t, {}).get("zone")
        if z and my_zone and z != my_zone and obstacles:
            gap = obstacles[0]["gap"]
            if gap == 0:
                return "path_blocked"
            if widest > gap:
                return "too_big"
        return None

    def fail(reason):
        return False, reason

    ok = (True, None)

    if kind == "Done":
        item = re.search(r"에 있는 (\w+?)[을를] ", o["instruction"])[1]
        dest = re.search(r"의 (\w+?)(?:으)?로 옮겨", o["instruction"])
        if dest is None:
            return ok if item in inv else fail("goal_not_met")
        seen = list(o["visible"]) + [x for xs in o["visited_rooms"].values() for x in xs]
        placed = any(x["id"] == item and x.get("on") == dest[1] for x in seen)
        return ok if item not in inv and placed else fail("goal_not_met")

    if kind == "MoveTo" and args[0].startswith("room"):
        door = next(v for v in o["visible"]
                    if v["id"].startswith("door") and v["leads_to"] == args[0])
        if blocked(door["id"]):
            return fail(blocked(door["id"]))
        if door["state"] == "locked":
            return fail("door_locked")
        if door["state"] == "closed":
            return fail("door_closed")
        return fail("too_big") if widest > door["width"] else ok
    if kind == "MoveTo":
        return fail(blocked(args[0])) if blocked(args[0]) else ok

    target = args[-1] if kind == "Put" else args[0]
    if not is_near(target):
        return fail("too_far")
    v = vis[target]
    if kind == "PickUp":
        if v.get("in") and vis[v["in"]]["state"] == "closed":
            return fail("container_closed")
        if len(inv) >= 2:
            return fail("hand_full")
        if o["agent"]["holding_weight"] + v["weight"] > o["agent"]["carry_limit"] + 1e-9:
            return fail("too_heavy")
        return ok
    if kind == "Open":
        return fail("door_locked") if v["state"] == "locked" else ok
    if kind == "Unlock":
        return ok if v["state"] != "locked" or v["key"] == args[1] else fail("wrong_key")
    if kind == "Put":
        if target.startswith("drawer"):
            if v["state"] == "closed":
                return fail("container_closed")
            if inv[args[0]]["width"] > v["width"]:
                return fail("too_big")
        return ok
    raise ValueError(action)


def main():
    scenes = {}
    for line in open(find("rule_100_scenes_blind.jsonl"), encoding="utf-8"):
        d = json.loads(line)
        obs = d["observation"]
        scenes[d["state_id"]] = obs if isinstance(obs, dict) else json.loads(obs)
    total = same = 0
    for line in open(find("all_claude-sonnet-5-5.jsonl"), encoding="utf-8"):
        d = json.loads(line)
        if d.get("task_group") != "규칙형" or d["repeat"] != 0:
            continue
        for item in d["validate"]:  # validate = 오라클 정답
            total += 1
            oracle = (item["success"], item["fail_reason"])
            mine = judge(scenes[d["state_id"]], item["action"])
            same += mine == oracle
            if mine != oracle:
                print("불일치", d["state_id"], item["action"], "오라클", oracle, "검사 코드", mine)
    print(f"일치 {same}/{total}")


if __name__ == "__main__":
    main()
