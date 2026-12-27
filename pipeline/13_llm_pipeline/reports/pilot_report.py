# -*- coding: utf-8 -*-
"""탐색 로그 / 재판정 결과 → 논문·보고용 표 (Markdown)

같은 숫자를 언제든 다시 계산할 수 있게 하려는 스크립트 (재현용).
API 호출 없음, Unity 불필요.

실행 예:
    # 탐색 로그 요약 (폴더 여러 개 가능, 폴더마다 따로 표)
    python pilot_report.py logs LLM_logs/2026-10-17_pilot LLM_logs/2026-10-19_pilot2
    # 재판정 결과 요약 (파일 여러 개 가능)
    python pilot_report.py judge rejudge/rejudge_gemini-3.1-pro-preview_low.jsonl
    # 파일로 저장
    python pilot_report.py logs LLM_logs/2026-10-17_pilot > report_pilot1.md
"""

import argparse
import glob
import json
from collections import Counter, defaultdict
from pathlib import Path

# 물리적 실수 코드 (DPO rejected 후보, 형식 문서 5번 표)
PHYS = {"door_locked", "door_closed", "container_closed", "no_key", "wrong_key", "too_far",
        "hand_full", "hand_empty", "too_heavy", "too_big", "path_blocked"}
GEOM = {"too_big", "path_blocked"}           # 기하 판정 (나머지는 규칙 판정)
RARE = ["too_big", "too_heavy", "hand_full", "wrong_key", "no_key", "container_closed",
        "door_locked", "path_blocked"]       # 판정 표본에서 따로 셀 유형
OBS_START, OBS_END = "[현재 상태 (Observation JSON)]", "[선택 가능한 행동 목록]"


def obs_key(prompt):
    if not prompt or OBS_START not in prompt:
        return None
    return prompt.split(OBS_START, 1)[1].split(OBS_END, 1)[0].strip()


def table(header, rows):
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def pct(a, b):
    return f"{a / b:.1%}" if b else "-"


# ───────────────── 탐색 로그 ─────────────────
def load_logs(d):
    logs = []
    for f in sorted(glob.glob(str(Path(d) / "**" / "log_*.json"), recursive=True)):
        if "dummy" in Path(f).name:
            continue
        logs.append(json.loads(Path(f).read_text(encoding="utf-8")))
    return logs


def report_logs(d):
    logs = load_logs(d)
    print(f"\n## {Path(d).name} (로그 {len(logs)}개)\n")
    conds = sorted({l.get("prompt_condition", "full") for l in logs})
    meta = Counter((l.get("model"), l.get("retries_before_oracle"), l.get("stuck_limit"), l.get("temperature"))
                   for l in logs)
    print("실행 조건 (모델, 실패 후 오라클 개입까지 실패 수, stuck 기준, temperature): "
          + ", ".join(f"{k} ×{v}" for k, v in meta.items()) + "\n")

    # 1) 에피소드 결과
    rows = []
    for c in conds:
        L = [l for l in logs if l.get("prompt_condition", "full") == c]
        for lv in sorted({l["level"] for l in L}):
            g = [l for l in L if l["level"] == lv]
            res = Counter(l["result"] for l in g)
            agent = [s for l in g for s in l["steps"] if s["actor"] == "agent"]
            phys = [s for s in agent if not s["success"] and s["fail_reason"] in PHYS]
            rows.append([c, f"L{lv}", len(g), res.get("success", 0), res.get("goal_not_met", 0),
                         res.get("max_steps", 0), res.get("stuck", 0),
                         res.get("env_mismatch", 0) + res.get("api_error", 0) + res.get("unsolvable", 0),
                         len(agent), len(phys), f"{len(phys) / len(g):.2f}"])
    print("### 에피소드 결과\n")
    print(table(["조건", "레벨", "에피소드", "success", "goal_not_met", "max_steps", "stuck", "오류",
                 "에이전트 step", "물리 실패", "에피소드당"], rows))

    # 2) 수집 품질 / 시간·비용
    rows = []
    for c in conds:
        L = [l for l in logs if l.get("prompt_condition", "full") == c]
        agent = [s for l in L for s in l["steps"] if s["actor"] == "agent"]
        orc = [s for l in L for s in l["steps"] if s["actor"] == "oracle"]
        ov = Counter(s.get("oracle_valid") for s in agent)
        vms = [s["validate_ms"] for s in agent if "validate_ms" in s]
        ams = [s["agent_ms"] for s in agent if "agent_ms" in s]
        trig = Counter(s.get("trigger", "failure") for s in orc)
        rows.append([c, sum(l.get("tokens", 0) for l in L),
                     f"{sum(ams) / len(ams):.0f}" if ams else "-",
                     f"{sum(vms) / len(vms):.1f}" if vms else "-",
                     f"{sum(len(s['validate']) for s in agent) / max(len(agent), 1):.1f}",
                     trig.get("failure", 0), trig.get("repeat", 0), sum(1 for s in orc if not s["success"]),
                     f"{ov.get(True, 0)}/{len(agent)}" if any("oracle_valid" in s for s in agent) else "-",
                     sum(1 for s in agent if s.get("mismatch")), sum(1 for s in agent if s.get("retries", 0))])
    print("\n### 수집 품질 · 시간 · 비용\n")
    print(table(["조건", "탐색 토큰", "LLM 응답 ms", "엔진 판정 ms", "선택지 수", "오라클(실패)",
                 "오라클(반복)", "오라클 실패", "오라클 정답 엔진 성공", "번호·행동 불일치", "재질문"], rows))

    # 3) DPO 쌍 (중복 제거: 같은 조건 + 같은 상태 + 같은 행동)
    print("\n### DPO 쌍 (중복 제거 후)\n")
    rows = []
    for c in conds:
        L = [l for l in logs if l.get("prompt_condition", "full") == c]
        ag, va = {}, {}
        for l in L:
            for s in l["steps"]:
                if s["actor"] != "agent":
                    continue
                o = obs_key(s.get("prompt"))
                if not s["success"] and s["fail_reason"] in PHYS:
                    ag.setdefault((o, s["action"]), (s["fail_reason"], l["level"]))
                for v in s.get("validate", []):
                    if not v["success"] and v["fail_reason"] in PHYS and v["action"] != s["action"]:
                        va.setdefault((o, v["action"]), (v["fail_reason"], l["level"]))
        for k in list(va):
            if k in ag:
                del va[k]
        ar, vr = Counter(r for r, _ in ag.values()), Counter(r for r, _ in va.values())
        al = Counter(lv for _, lv in ag.values())
        rows.append([c, len(ag), " / ".join(f"L{k} {al[k]}" for k in sorted(al)),
                     ", ".join(f"{k} {v}" for k, v in ar.most_common()),
                     len(va), f"too_far {pct(vr['too_far'], len(va))}"])
    print(table(["조건", "agent 쌍", "레벨별", "실패 유형", "validate 쌍", "validate 중 too_far"], rows))

    # 4) 판정용 상태 (조건 합쳐서 고유 상태)
    states = {}
    for l in logs:
        for s in l["steps"]:
            if s["actor"] == "agent":
                states.setdefault(obs_key(s.get("prompt")), (l["level"], s.get("validate", [])))
    cand = Counter(v["fail_reason"] for _, val in states.values() for v in val if not v["success"])
    with_rare = Counter()
    for lv, val in states.values():
        if any((not v["success"]) and v["fail_reason"] in RARE for v in val):
            with_rare[lv] += 1
    print(f"\n### 판정용 고유 상태: {len(states)}개 "
          f"(레벨별 {dict(sorted(Counter(lv for lv, _ in states.values()).items()))})\n")
    print(table(["엔진 불가능 선택지 유형", "개수"], [[k, cand[k]] for k in RARE + ["too_far", "goal_not_met"]]))
    print(f"\n드문 유형 선택지가 있는 상태: {sum(with_rare.values())}개 (레벨별 {dict(sorted(with_rare.items()))})")


# ───────────────── 재판정 결과 ─────────────────
def report_judge(files):
    print("\n## 재판정 결과\n")
    rows, lvrows, frrows = [], [], []
    for f in files:
        R = [json.loads(x) for x in Path(f).read_text(encoding="utf-8").splitlines() if x.strip()]
        name = f"{R[0].get('judge_model')} ({R[0].get('judge_effort', '-')})" if R else Path(f).name
        r0 = [r for r in R if r.get("repeat", 0) == 0]
        c = Counter()
        lv_imp, lv_miss = Counter(), Counter()
        fr = defaultdict(Counter)
        for r in r0:
            llm = {x.get("action"): x for x in r.get("results", [])}
            for v in r["validate"]:
                p = llm.get(v["action"])
                if p is None or p.get("success") not in (True, False):
                    c["형식"] += 1
                    continue
                done = v["action"].startswith("Done")
                key = "done_" if done else ""
                if p["success"] == v["success"]:
                    c[key + "agree"] += 1
                elif v["success"] is False:
                    c[key + "miss"] += 1
                else:
                    c[key + "over"] += 1
                if not done and v["success"] is False:
                    lv_imp[r["level"]] += 1
                    lv_miss[r["level"]] += p["success"] is True
                    fr[v["fail_reason"]]["n"] += 1
                    fr[v["fail_reason"]]["miss"] += p["success"] is True
        n = c["agree"] + c["miss"] + c["over"]
        imp = sum(lv_imp.values())
        pos = n - imp
        # 일관성
        by = defaultdict(list)
        for r in R:
            by[r["state_id"]].append(r)
        rep = [v for v in by.values() if len(v) > 1]
        ch = tot = 0
        for v in rep:
            for a in [x["action"] for x in v[0]["validate"]]:
                vals = {str(next((x.get("success") for x in r["results"] if x.get("action") == a), None)) for r in v}
                tot += 1
                ch += len(vals) > 1
        cost = sum(r.get("cost_usd") or 0 for r in R)
        lat = [r.get("latency_ms") for r in R if r.get("latency_ms")]
        rows.append([name, len(r0), n, pct(c["agree"], n), pct(c["miss"], imp), pct(c["over"], pos),
                     c["done_agree"] + c["done_miss"] + c["done_over"], c["형식"],
                     f"{ch}/{tot}", f"${cost:.2f}", f"{sum(lat) / len(lat) / 1000:.1f}s" if lat else "-"])
        lvrows.append([name] + [f"{lv_miss[k]}/{lv_imp[k]} ({pct(lv_miss[k], lv_imp[k])})" for k in (1, 2, 3)])
        g = [fr[k] for k in fr if k in GEOM]
        rl = [fr[k] for k in fr if k not in GEOM]
        frrows.append([name, f"{sum(x['miss'] for x in rl)}/{sum(x['n'] for x in rl)}",
                       f"{sum(x['miss'] for x in g)}/{sum(x['n'] for x in g)}"]
                      + [f"{fr[k]['miss']}/{fr[k]['n']}" for k in ("too_big", "too_heavy", "hand_full", "wrong_key",
                                                                   "path_blocked", "too_far")])
    print("Done()은 물리 판정이 아니라서 주 지표에서 뺌 (Done 판정 수는 따로 표시)\n")
    print(table(["판정 모델", "상태", "판정 행동", "일치율", "Miss Rate", "Over Rate", "Done 판정",
                 "형식 오류", "반복 시 바뀜", "비용", "평균 응답"], rows))
    print("\n### 레벨별 Miss (엔진 불가능 중 LLM이 가능이라고 한 비율)\n")
    print(table(["판정 모델", "L1", "L2", "L3"], lvrows))
    print("\n### 실패 유형별 Miss\n")
    print(table(["판정 모델", "규칙", "기하", "too_big", "too_heavy", "hand_full", "wrong_key",
                 "path_blocked", "too_far"], frrows))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["logs", "judge"])
    ap.add_argument("paths", nargs="+")
    a = ap.parse_args()
    if a.mode == "logs":
        for d in a.paths:
            report_logs(d)
    else:
        report_judge(a.paths)
