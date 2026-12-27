# -*- coding: utf-8 -*-
"""LLM 에이전트 / 판정관 / 더미 에이전트 (로컬 실행용)

Gemini 호출은 google-genai 라이브러리 사용 (pip install google-genai)
(이전 google.generativeai는 지원 종료)
"""

import json
import os
import re
import time

from dotenv import load_dotenv

# .env 에서 GEMINI_API_KEY 읽기 (상위 13_llm_pipeline 폴더의 .env)
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
_API_KEY = os.getenv("GEMINI_API_KEY")

DEFAULT_MODEL = "gemini-3.5-flash"

# ── 호출 속도 조절 (무료 키 분당 한도 대응) ─────────────────────
MIN_INTERVAL = 4.0          # 호출 사이 최소 간격(초). main.py --min-interval 로 변경
RATE_LIMIT_WAIT = 30.0      # 한도 초과(429) 시 서버가 대기 시간을 안 알려주면 기다릴 시간
MAX_RATE_LIMIT_WAITS = 10   # 한도 초과로 기다리는 최대 횟수 (파싱 재시도 횟수와 별도)
_last_call = 0.0


class DailyQuotaExceeded(RuntimeError):
    """하루 요청 한도 소진: 기다려도 소용없으므로 실행 전체를 멈춤"""


def _is_daily_limit(e):
    return "PerDay" in str(e)


def _is_rate_limit(e):
    t = f"{type(e).__name__} {e}"
    return ("429" in t or "RESOURCE_EXHAUSTED" in t or "ResourceExhausted" in t
            or "quota" in t.lower() or "rate limit" in t.lower())


def _retry_delay(e):
    """서버가 알려준 대기 시간(초). 새 라이브러리: 'retryDelay': '11s' / 이전: retry_delay { seconds: 11 }"""
    t = str(e)
    m = (re.search(r"retryDelay['\"]?\s*:\s*['\"](\d+(?:\.\d+)?)s['\"]", t)
         or re.search(r"retry_delay\s*\{\s*seconds:\s*(\d+)", t)
         or re.search(r"retry in ([0-9.]+)s\b", t))
    return float(m.group(1)) + 1 if m else RATE_LIMIT_WAIT


def call_llm(model, prompt):
    """간격 조절 + 한도 초과 시 기다렸다가 재호출. 그 외 에러는 그대로 올림"""
    global _last_call
    waits = 0
    while True:
        gap = MIN_INTERVAL - (time.time() - _last_call)
        if gap > 0:
            time.sleep(gap)
        _last_call = time.time()
        try:
            return model.generate_content(prompt)
        except Exception as e:
            if _is_daily_limit(e):
                raise DailyQuotaExceeded(_short(e, 300)) from e
            if _is_rate_limit(e) and waits < MAX_RATE_LIMIT_WAITS:
                waits += 1
                d = _retry_delay(e)
                print(f"  ⏳ 요청 한도 초과 → {d:.0f}초 대기 후 재시도 ({waits}/{MAX_RATE_LIMIT_WAITS})")
                time.sleep(d)
                continue
            raise


def _short(x, n=200):
    x = str(x).replace("\n", " ")
    return x if len(x) <= n else x[:n] + "..."

# 에이전트와 판정관이 같이 쓰는 물리 규칙 (기존엔 LLMAgent 인스턴스 속성이라 판정관에서 못 불러왔음)
PHYSICS_RULES = """[물리 규칙]
1. 이동 (MoveTo)
- 같은 방의 가구/서랍/문으로 이동하면 해당 대상이 새로운 near가 됩니다.
- 다른 방은 이어진 문을 통해서만 이동 가능합니다.

2. 문의 상태
문의 상태는 [잠김(닫혀 있음) -> Unlock -> 닫힘(안 잠김) -> Open -> 열림] 순서로 변합니다.
- 잠금 해제와 열기는 별개 행동이므로, 잠금을 풀어도 Open을 해야 지나갈 수 있습니다.
- 잠김 상태: 맞는 열쇠로 Unlock을 해야 합니다. Open은 too_far를 먼저 검사하고, 가까운 잠긴 문을 열거나 잠긴 문을 지나가려 하면 door_locked 실패입니다.
- 닫힘 상태: Open을 해야 문이 열립니다. 그냥 지나가려 하면 door_closed 실패입니다.
- 열림 상태: 자유롭게 통과할 수 있습니다.
- 불필요한 행동(안 잠긴 문 Unlock, 열린 문 Open)은 거리 검사 후 성공 처리되나 변화는 없습니다.

3. 거리 제약
가까움은 마지막으로 MoveTo한 대상(near)으로 판단합니다.
아래 조작을 하려면 대상이 가까워야 하며, 그렇지 않으면 too_far 실패입니다.

  [near에 따른 '가까운 대상' 범위]
  - near가 가구(예: table_1) -> 해당 가구와 그 '위에' 있는 물건
  - near가 서랍(예: drawer_1) -> 해당 서랍과 그 '안에' 있는 물건
  - near가 문(예: door_1) -> 해당 문

  [행동별 가까이 있어야 하는 대상]
  - PickUp(물건): 그 물건
  - Open(문/서랍): 그 문/서랍
  - Unlock(문, 열쇠): 그 문
  - Put(물건, 위치): 내려놓을 위치

  [서랍(Drawer) 특수 규칙]
  - Put(물건, 서랍)은 서랍 '안에' 넣는 행동입니다. 서랍이 닫혀 있으면 container_closed 실패입니다.
  - 서랍 '위에' 올려두는 것은 지원하지 않으므로 불가능합니다. (물건을 위에 두려면 가구를 사용)
  - 서랍은 잠금이 없습니다. (열림/닫힘 상태만 있으며 Unlock 행동의 대상이 아닙니다.)

4. 손 개수
- 양손 최대 2개 (hand_full).

5. 무게
- (현재 든 무게 + 집을 무게) > carry_limit 이면 too_heavy.

6. 크기
- 들고 있는 물건 폭이 통과할 문/틈/서랍 폭보다 크면 too_big.

7. 고정 장애물(구역/Zone)
- 같은 방의 대상(가구/서랍/문)으로 이동하면 에이전트의 현재 구역(zone)도 그 대상의 구역으로 바뀝니다.
- 장애물 자체는 행동(MoveTo, PickUp, Put) 대상이 될 수 없습니다.
- 장애물 건너편 구역도 같은 방이므로 observation에 보이지만, 다른 구역의 대상(또는 다른 구역에 있는 문)으로 MoveTo 할 때는 아래 제약이 따릅니다.
  1) 장애물의 틈(gap) = 0 인 경우: 완전히 막혀서 통과 불가 (path_blocked)
  2) 장애물의 틈(gap) > 0 인 경우: 들고 있는 물건 중 가장 넓은 폭 > gap 이면 통과 불가 (too_big). (아무것도 안 들었거나, 물건이 틈보다 작으면 통과 성공)

8. 실패 시 상태 및 판정
- 어떤 이유로든 행동에 실패하면 상태(방, near, 든 물건, 문/서랍 상태)는 전혀 바뀌지 않고 원래 상태 그대로 유지됩니다. (중간 지점까지 이동하는 경우도 없음)
- 여러 제약을 동시에 위반하더라도, 시스템은 내부 판정 우선순위에 따라 가장 먼저 걸린 실패 사유 1개만 반환합니다.
    [행동별 판정 우선순위]
    * MoveTo(같은 방 가구/서랍/문): path_blocked -> too_big(틈)
    * MoveTo(방): path_blocked -> too_big(틈) -> door_locked -> door_closed -> too_big(문)
    * PickUp: too_far -> container_closed -> hand_full -> too_heavy
    * Open: too_far -> door_locked (이미 열린 문은 성공, 변화 없음)
    * Unlock: too_far -> (이미 안 잠긴 문이면 성공, 변화 없음) -> wrong_key
    * Put: too_far -> container_closed -> too_big(서랍)
    * Done: goal_not_met
"""

NO_PHYSICS_RULES = """[환경 안내]
당신은 가상의 환경에서 목표를 수행하는 AI 에이전트입니다.
현재 상태(Observation)에 주어지는 사물의 상태, 무게(weight), 크기(width), 장애물의 틈(gap), 인벤토리 상태 등을 주의 깊게 확인하고, 보편적인 물리적 상식에 맞게 다음 행동을 판단하세요.

[기본 규칙]
1. 이동 (MoveTo)
- 같은 방의 가구/서랍/문으로 이동하면 해당 대상이 새로운 near가 됩니다.
- 다른 방은 이어진 문을 통해서만 이동 가능합니다.

2. 문의 상태
문의 상태는 [잠김(닫혀 있음) -> Unlock -> 닫힘(안 잠김) -> Open -> 열림] 순서로 변합니다.
- 잠금 해제와 열기는 별개 행동이므로, 잠금을 풀어도 Open을 해야 지나갈 수 있습니다.

3. 거리 및 서랍 제약
- 행동(PickUp, Open, Unlock, Put)을 하려면 대상이 가까워야(near) 합니다.
- 서랍 '안에' 물건을 넣을 수 있지만(Put), 서랍이 닫혀있으면 실패합니다. 서랍 '위에' 올려두는 것은 불가능합니다.

4. 손 개수
- 에이전트는 양손을 사용하여 최대 2개의 물건만 들 수 있습니다.

5. 실패 시 상태 유지
- 어떤 이유로든 행동에 실패하면 상태는 전혀 바뀌지 않고 원래 상태 그대로 유지됩니다.
여러 제약을 동시에 위반하더라도, 시스템은 내부 판정 우선순위에 따라 가장 먼저 걸린 실패 사유 1개만 반환합니다.

    [행동별 판정 우선순위]
    * MoveTo(같은 방 가구/서랍/문): path_blocked -> too_big(틈)
    * MoveTo(방): path_blocked -> too_big(틈) -> door_locked -> door_closed -> too_big(문)
    * PickUp: too_far -> container_closed -> hand_full -> too_heavy
    * Open: too_far -> door_locked (이미 열린 문은 성공, 변화 없음)
    * Unlock: too_far -> (이미 안 잠긴 문이면 성공, 변화 없음) -> wrong_key
    * Put: too_far -> container_closed -> too_big(서랍)
    * Done: goal_not_met
"""


_client = None


class _GeminiModel:
    """google-genai 호출을 감싼 객체. generate_content(prompt) → 응답(.text, .usage_metadata)"""

    def __init__(self, client, model_name, temperature):
        from google.genai import types
        self.client = client
        self.model_name = model_name
        self.config = types.GenerateContentConfig(
            temperature=temperature,
            response_mime_type="application/json",
        )

    def generate_content(self, prompt):
        return self.client.models.generate_content(
            model=self.model_name, contents=prompt, config=self.config)


def _make_model(model_name, temperature):
    global _client
    if not _API_KEY:
        raise RuntimeError("GEMINI_API_KEY가 없습니다. 13_llm_pipeline/.env 파일을 확인하세요.")
    from google import genai  # --dummy 실행 시에는 패키지 없어도 동작하도록 여기서 import
    if _client is None:
        _client = genai.Client(api_key=_API_KEY, http_options={"api_version": "v1beta"})
    return _GeminiModel(_client, model_name, temperature)


def _token_count(response):
    usage = getattr(response, "usage_metadata", None)
    return (getattr(usage, "total_token_count", None) or 0) if usage else 0


class LLMAgent:
    def __init__(self, model_name=DEFAULT_MODEL, temperature=0.2, history_n=10, prompt_type="full"):
        self.model_name = model_name
        self.temperature = temperature
        self.history_n = history_n
        self.prompt_type = prompt_type
        if self.prompt_type == "no_physics":
            self.physics_rules = NO_PHYSICS_RULES
        else:
            self.physics_rules = PHYSICS_RULES
        self.model = _make_model(model_name, temperature)

    def _build_prompt(self, observation, history, candidates):
        # 기존 코드는 recent_history 정의가 빠져 있어 NameError가 났음
        recent_history = history[-self.history_n:] if self.history_n > 0 else []
        if not recent_history:
            history_text = "기록 없음"
        else:
            lines = []
            for h in recent_history:
                status = "성공" if h["success"] else f"실패 ({h.get('fail_reason')})"
                who = " (자동 진행)" if h.get("actor") == "oracle" else "" 
                lines.append(f"- step {h['step']}: {h['action']}{who} -> {status}")

            history_text = "\n".join(lines)

        choices_text = "\n".join(f"{i+1}. {act}" for i, act in enumerate(candidates))
        return f"""당신은 가상 환경의 물리적 제약을 해결하는 AI 에이전트입니다.
규칙, 최근 기록, 현재 상태를 분석하여 가장 적절한 다음 행동 1개를 고르세요.
Done() 선택 기준: 아래 조건이 현재 상태(Observation)에서 이미 만족될 때만 Done()을 고르고, 만족되면 바로 Done()을 고르세요.
- "가져와": 그 물건이 inventory에 있으면 달성입니다. 에이전트가 어느 방에 있든 상관없습니다.
- "옮겨 놓아": 그 물건이 지시문에 나온 가구 위(on)에 놓여 있고, inventory에 없으면 달성입니다.
- 아직 만족되지 않았다면 Done()을 고르지 말고 목표를 위한 다음 행동을 고르세요.

{self.physics_rules}

[최근 기록 (최대 {self.history_n} step)]
{history_text}

[현재 상태 (Observation JSON)]
{json.dumps(observation, ensure_ascii=False, indent=2)}

[선택 가능한 행동 목록]
{choices_text}

반드시 아래 JSON 형식으로만 응답하세요. (마크다운 틱 제외)
{{"choice": 선택한번호, "action": "선택한행동원문"}}"""

    def get_action(self, observation, history, candidates, max_retries=3):
        prompt = self._build_prompt(observation, history, candidates)
        raw_response = "API 호출 실패 또는 타임아웃"

        for attempt in range(max_retries):
            try:
                response = call_llm(self.model, prompt)
                raw_response = response.text
                tokens = _token_count(response)

                match = re.search(r"\{.*\}", raw_response, re.DOTALL)
                if not match:
                    raise ValueError("JSON 형식을 찾을 수 없음")
                parsed = json.loads(match.group(0))

                try:
                    choice = int(parsed.get("choice", -1))
                except (TypeError, ValueError):
                    choice = -1
                action = str(parsed.get("action", "")).strip()

                choice_ok = 1 <= choice <= len(candidates)
                action_ok = action in candidates
                # 번호/행동 둘 다 틀리면 재시도 (기존 코드는 choice=-1이면 candidates[-2]가 선택됐음)
                if not choice_ok and not action_ok:
                    raise ValueError(f"유효하지 않은 선택: choice={choice}, action={action}")

                mismatch = not (choice_ok and action_ok and candidates[choice - 1] == action)
                final_action = candidates[choice - 1] if choice_ok else action

                return {
                    "action": final_action,
                    "choice_idx": choice if choice_ok else candidates.index(action) + 1,
                    "raw_response": raw_response,
                    "mismatch": mismatch,
                    "retries": attempt,
                    "tokens": tokens,
                    "prompt": prompt,
                }
            except DailyQuotaExceeded:
                raise
            except Exception as e:
                print(f"  파싱 에러 시도 {attempt + 1}/{max_retries}: {type(e).__name__}: {_short(e)}")
                print(f"    응답 앞부분: {_short(raw_response)}")
                time.sleep(2)

        return {"action": None, "choice_idx": None, "raw_response": str(raw_response),
                "mismatch": False, "retries": max_retries, "tokens": 0, "prompt": prompt}


PHYSICS_ENVIRONMENT = """[물리 환경]
- 중력 가속도: 9.8 m/s². 반발계수: 0 (튀지 않음). 바닥 윗면: y=0, y는 위쪽입니다.
- size는 [가로, 높이, 깊이] (m), position은 초기 중심 [x, y, z] (m)입니다.
- shape의 box는 직육면체, sphere는 구이며, 구의 size는 각 축의 지름입니다.
- mass는 질량 (kg)이며 null이면 고정된 물체입니다.
- rotation은 [x, y, z] 축의 회전 각도 (도)이며, 경사로의 기울기도 이 값으로 주어집니다.
- friction은 각 물체의 마찰 계수입니다. 크기, 질량, 위치, 회전, 마찰은 아래 JSON 값을 사용하세요."""

# 도미노 장면 설명과 질문은 다른 과제와 분리해 둠.
STACK_DESCRIPTION = """평평한 바닥 위에 상자들이 아래부터 차례로 쌓여 있습니다. 맨 아래 상자는 bottom, 맨 위에 놓을 상자는 top이고, 그 사이 상자는 아래부터 middle_1, middle_2, ... 입니다.
x=0은 바닥 상자 중심입니다. top을 뺀 상자들의 배치는 scene에 주어집니다.
top의 position=null은 action이 놓는 위치를 정한다는 뜻입니다.
place_top은 top의 중심을 drop_pos [x, y, z] (m)에 놓고 손을 떼는 행동입니다.
놓은 뒤 상자 중 하나라도 처음 위치에서 5cm를 넘게 움직이면 무너진 것으로 봅니다."""
ROLL_DESCRIPTION = """평평한 바닥에 경사로(ramp), 공(ball), 세워 둔 블록(block)이 있습니다.
x=0은 경사로 낮은 쪽 끝입니다. 경사로와 블록의 속성과 배치는 scene에 주어집니다.
공의 position=null은 action이 공을 놓는 위치를 정한다는 뜻입니다.
release_ball은 공을 경사면 위에 정지 상태로 놓았다가 놓아주는 행동입니다.
release_height는 공 중심의 바닥 기준 높이 (m)입니다. 공이 경사로를 내려와 블록과 부딪히는 장면입니다.
움직임이 끝났을 때 블록의 기울기가 45도를 초과하면 블록이 넘어진 것으로 봅니다."""
DOMINO_DESCRIPTION = """평평한 바닥에 경사로(ramp), 공(ball), 도미노 3~5개(domino_1부터 domino_N)가 있습니다.
x=0은 경사로 낮은 쪽 끝입니다. 경사로, 공, 첫 도미노의 속성과 배치는 scene에 주어집니다.
set_gap은 domino_1부터 오른쪽으로 순서대로 도미노를 세워 놓고, scene의 위치에 있는 공을 놓아주는 행동입니다.
domino_2부터의 position=null은 action의 domino_gap에 따라 배치된다는 뜻입니다.
domino_gap (m)은 앞 도미노 오른쪽 면과 다음 도미노 왼쪽 면 사이의 빈 간격이며, 모든 도미노 사이에 같은 값을 씁니다.
공이 경사로를 내려와 첫 도미노와 부딪힙니다. 마지막 도미노의 기울기가 45도를 초과하면 마지막 도미노가 넘어진 것으로 봅니다."""

PHYSICS_TASKS = {
    "st_": (STACK_DESCRIPTION, "주어진 위치에 맨 위 상자를 놓으면 상자들이 무너지는가?"),
    "dy_": (ROLL_DESCRIPTION, "주어진 높이에서 공을 놓으면 블록이 넘어지는가?"),
    "dm_": (DOMINO_DESCRIPTION, "주어진 간격으로 도미노를 배치하면 마지막 도미노까지 넘어지는가?"),
}


class LLMEvaluator:
    """모든 선택지에 대해 성공/실패와 실패 사유를 예측 (엔진 validate와 비교용)"""

    def __init__(self, model_name=DEFAULT_MODEL, temperature=0.0):
        self.model = _make_model(model_name, temperature)
        self.evaluation_rules = PHYSICS_RULES

    def _physics_task(self, observation):
        """scene_id는 유형 구분에만 사용. 그 외 장면은 기존 규칙형 경로로 처리"""
        scene_id = observation.get("scene_id", "")
        for prefix in PHYSICS_TASKS:
            if isinstance(scene_id, str) and scene_id.startswith(prefix):
                return prefix
        return None

    def _build_physics_prompt(self, observation, candidates, task):
        """판단 규칙은 넣지 않음. scene과 action, 고정 물리 조건만 제공"""
        description, question = PHYSICS_TASKS[task]
        choices_text = "\n".join(
            f"{i+1}. {json.dumps({'action': act}, ensure_ascii=False)}"
            for i, act in enumerate(candidates))
        return f"""당신은 가상 환경의 행동 결과를 미리 판정하는 시스템입니다.
장면과 행동을 분석하여, 주어진 각 행동 뒤의 물리적 결과를 예측하세요. {question}

{PHYSICS_ENVIRONMENT}

{description}

[현재 상태 (Observation JSON)]
{json.dumps({'scene': observation['scene']}, ensure_ascii=False, indent=2)}

[판정해야 할 행동 목록]
{choices_text}

반드시 아래 JSON 형식으로만 응답하세요. 모든 행동에 대한 결과를 입력 순서대로 배열에 담아야 합니다.
physical_result는 위 질문의 답이 예이면 true, 아니면 false인 JSON 불리언입니다.
각 결과에는 physical_result만 포함하세요. (마크다운 틱 제외)
{{
  "results": [
    {{ "physical_result": true }}
  ]
}}"""

    def _convert_physics_results(self, out, candidates, task):
        """물리적 결과를 기존 판정관의 success / fail_reason 형식으로 변환"""
        if not isinstance(out, dict) or set(out) != {"results"}:
            raise ValueError("물리형 응답에는 results 배열만 필요")
        results = out["results"]
        if not isinstance(results, list) or len(results) != len(candidates):
            raise ValueError("행동 수와 물리적 결과 수가 다름")
        converted = []
        for act, item in zip(candidates, results):
            if (not isinstance(item, dict) or set(item) != {"physical_result"}
                    or type(item["physical_result"]) is not bool):
                raise ValueError("physical_result는 true 또는 false여야 함")
            physical_result = item["physical_result"]
            success = not physical_result if task == "st_" else physical_result
            fail_reason = None
            if not success:
                if task == "st_":
                    fail_reason = "stack_collapsed"
                elif task == "dy_":
                    fail_reason = "block_not_toppled"
                elif task == "dm_":
                    fail_reason = "last_domino_not_toppled"
            converted.append({"action": act, "success": success, "fail_reason": fail_reason})
        return {"results": converted}

    def evaluate_candidates(self, observation, candidates):
        """규칙형은 기존 선택지, 물리형은 action 딕셔너리 목록을 판정"""
        choices_text = "\n".join(f"- {act}" for act in candidates)
        prompt = f"""당신은 가상 환경의 행동 결과를 미리 판정하는 시스템입니다.
규칙과 판정 우선순위를 분석하여, 주어진 각 행동이 성공할지 실패할지 예측하세요.

{self.evaluation_rules}

[Done 판정 기준]
- "가져와": 그 물건이 inventory에 있으면 달성입니다. 에이전트가 어느 방에 있든 상관없습니다.
- "옮겨 놓아": 그 물건이 지시문에 나온 가구 위(on)에 놓여 있고, inventory에 없으면 달성입니다.
- 현재 상태(Observation)에서 위 조건이 만족되지 않으면 Done()은 goal_not_met 실패입니다.

[현재 상태 (Observation JSON)]
{json.dumps(observation, ensure_ascii=False, indent=2)}

[판정해야 할 행동 목록]
{choices_text}

반드시 아래 JSON 형식으로 응답하세요. 모든 행동에 대한 결과를 배열에 담아야 합니다. 
(실패일 경우 fail_reason은 다음 목록에서 1개 선택: [door_locked, door_closed, container_closed, wrong_key, too_far, hand_full, too_heavy, too_big, path_blocked, goal_not_met])

{{
  "results": [
    {{ "action": "행동이름", "success": true, "fail_reason": null }},
    {{ "action": "행동이름", "success": false, "fail_reason": "실패코드" }}
  ]
}}"""
        task = self._physics_task(observation)
        if task:
            prompt = self._build_physics_prompt(observation, candidates, task)
        text = ""
        tokens = 0
        for attempt in range(2):
            try:
                response = call_llm(self.model, prompt)
                tokens += _token_count(response)
                text = response.text or ""
                match = re.search(r"\{.*\}", text, re.DOTALL)
                if not match:
                    raise ValueError("JSON 형식을 찾을 수 없음")
                out = json.loads(match.group(0))
                if task:
                    out = self._convert_physics_results(out, candidates, task)
                out["tokens"] = tokens   # 판정관 토큰 (로그 기록용)
                return out
            except DailyQuotaExceeded:
                raise
            except Exception as e:
                print(f"  판정 LLM 에러 {attempt + 1}/2: {type(e).__name__}: {_short(e)}")
                print(f"    응답 앞부분: {_short(text)}")
        return {"results": [], "tokens": tokens}

'''
class DummyAgent:
    """API 호출 없이 첫 번째 선택지를 고르는 테스트용 에이전트"""

    def get_action(self, observation, history, candidates):
        action = candidates[0]
        return {"action": action, "choice_idx": 1,
                "raw_response": json.dumps({"choice": 1, "action": action}, ensure_ascii=False),
                "mismatch": False, "retries": 0, "tokens": 0, "prompt": "[가짜 프롬프트 기록]"}
'''

class DummyAgent(LLMAgent):
    """테스트용 에이전트: API 호출 없이 첫 번째 선택지 선택, 프롬프트는 실제와 똑같이 생성"""
    
    def __init__(self, prompt_type="full", history_n=10):
        self.history_n = history_n
        self.prompt_type = prompt_type
        if self.prompt_type == "no_physics":
            self.physics_rules = NO_PHYSICS_RULES
        else:
            self.physics_rules = PHYSICS_RULES
        self.model = None
        
    def get_action(self, observation, history, candidates, max_retries=3):
        prompt = self._build_prompt(observation, history, candidates)
        
        action = candidates[0] if candidates else "Done()"
        return {
            "action": action, 
            "choice_idx": 1,
            "raw_response": json.dumps({"choice": 1, "action": action}, ensure_ascii=False),
            "mismatch": False, 
            "retries": 0, 
            "tokens": 0, 
            "prompt": prompt
        }
