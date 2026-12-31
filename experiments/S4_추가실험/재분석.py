"""논문 수정에 쓴 재분석 두 가지. API 호출 없이 공개된 결과 파일만 읽는다.

1. 5.2절: 오답률 차이의 장면 단위 부트스트랩 95% 신뢰구간 (10,000회, seed 42)과 Fisher 정확 검정
2. 표 A-8: 필터에서 제외한 91개 문항을 포함한 잘못된 학습 쌍, 뒤바뀐 쌍의 비율

실행: python 재분석.py   (numpy, scipy 필요)
"""
import json
from collections import defaultdict
from itertools import product
from pathlib import Path

import numpy as np
from scipy.stats import fisher_exact

EXP = Path(__file__).resolve().parents[1]
MAIN, EX91 = EXP / "S3_본실험", EXP / "S4_추가실험" / "필터제외_91문항"
MODELS = {  # 논문 표기: (본실험 파일 이름, 제외 문항 파일 이름)
    "Claude": ("claude-sonnet-5-5", "claude"),
    "Gemini Pro": ("gemini-3.1-pro-preview", "gempro"),
    "GPT": ("gpt-5.6-terra", "gpt"),
    "Flash-Lite": ("gemini-3.1-flash-lite", "flash"),
}


def read(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def action_value(action):
    for key in ("drop_pos", "release_height", "gap", "spacing"):
        if key in action:
            v = action[key]
            return v[0] if isinstance(v, list) else v
    return next(v for k, v in action.items() if k != "action_type")


# 물리 과제의 정답
truth, scenes = {}, defaultdict(list)
for d in read(MAIN / "1_장면" / "main_physics_1121_cut.jsonl"):
    e = d["engine_result"]
    truth[d["sample_id"]] = (d["scene_id"], e["is_success"])
    if e.get("filter_passed"):
        scenes[d["scene_id"]].append((action_value(d["action"]), e["is_success"], d["sample_id"]))

# 경계 인접: 행동 값으로 정렬했을 때 바로 앞이나 뒤 문항의 정답이 다른 문항
near = {}
for items in scenes.values():
    items.sort()
    for k, (_, y, sid) in enumerate(items):
        near[sid] = any(0 <= j < len(items) and items[j][1] != y for j in (k - 1, k + 1))


def task_of(sid):
    return "Stacking" if sid.startswith("st") else "Collision"


def majority(d):
    return d["majority_results"][0]["success"]


rng = np.random.default_rng(42)


def compare(rows, name):
    """rows: (장면, 조건 해당 여부, 오답 여부)"""
    a = [w for _, f, w in rows if f]
    b = [w for _, f, w in rows if not f]
    if not a or not b:
        return
    p = fisher_exact([[sum(a), len(a) - sum(a)], [sum(b), len(b) - sum(b)]])[1]
    g = defaultdict(lambda: [0, 0, 0, 0])
    for s, f, w in rows:
        g[s][0 if f else 2] += w
        g[s][1 if f else 3] += 1
    G = np.array(list(g.values()))
    T = G[rng.integers(0, len(G), (10000, len(G)))].sum(1)
    T = T[(T[:, 1] > 0) & (T[:, 3] > 0)]
    lo, hi = np.percentile(T[:, 0] / T[:, 1] - T[:, 2] / T[:, 3], [2.5, 97.5]) * 100
    same = (p < 0.05) == (lo > 0 or hi < 0)
    print(f"{name:32s} {sum(a)}/{len(a)} vs {sum(b)}/{len(b)}  p={p:.4f}  "
          f"차이 95% CI [{lo:.1f}, {hi:.1f}]%p  {'판단 같음' if same else '판단 다름'}")


print("[1] 장면 단위 부트스트랩")
for m, (full, _) in MODELS.items():
    J = read(MAIN / "2_판정결과" / f"phys_{full}_majority.jsonl")
    for task in ("Stacking", "Collision"):
        R = [d for d in J if task_of(d["sample_id"]) == task]
        wrong = [majority(d) != truth[d["sample_id"]][1] for d in R]
        compare([(d["scene_id"], near[d["sample_id"]], w) for d, w in zip(R, wrong)], f"경계 인접 {task} {m}")
        compare([(d["scene_id"], not d["is_unanimous"], w) for d, w in zip(R, wrong)], f"판정 흔들림 {task} {m}")
for m, (full, _) in MODELS.items():
    rows = []
    for d in read(MAIN / "2_판정결과" / f"rule_{full}_majority.jsonl"):
        y = {x["action"]: x["success"] for x in d["validate"]}
        for x in d["majority_results"]:
            v = x["vote_detail"]
            rows.append((d["state_id"], min(v["true"], v["false"]) > 0, x["success"] != y[x["action"]]))
    compare(rows, f"판정 흔들림 Rule {m}")


def pairs(judged):
    """judged: (장면, LLM 라벨, 정답). LLM이 성공, 실패로 본 행동을 짝지어 정답과 비교한다."""
    g = defaultdict(list)
    for s, l, y in judged:
        g[s].append((l, y))
    n = wrong = flipped = 0
    for v in g.values():
        for a, b in product([y for l, y in v if l], [y for l, y in v if not l]):
            n += 1
            wrong += not (a and not b)
            flipped += (not a) and b
    return n, wrong, flipped


print("\n[2] 잘못된 학습 쌍: 필터 통과 문항 -> 제외 문항 포함 (쌍, 잘못된 쌍 비율, 뒤바뀐 쌍 비율)")
for task, short in (("Stacking", "stack"), ("Collision", "coll")):
    for m, (full, ex) in MODELS.items():
        base = [d for d in read(MAIN / "2_판정결과" / f"phys_{full}_majority.jsonl") if task_of(d["sample_id"]) == task]
        extra = read(EX91 / f"ex91_{short}_{ex}_majority.jsonl")
        f = lambda R: pairs([(truth[d["sample_id"]][0], majority(d), truth[d["sample_id"]][1]) for d in R])
        out = [f"{n} {100 * w / n:.1f}% {100 * fl / n:.1f}%" for n, w, fl in (f(base), f(base + extra))]
        print(f"{task:10s} {m:11s} {out[0]:>18s} -> {out[1]}")
