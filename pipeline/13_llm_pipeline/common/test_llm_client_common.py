# -*- coding: utf-8 -*-
"""공통 판정관 연동 확인. 정답률 평가가 아니라 모의 응답의 파싱·변환 테스트.

실행: python -B test_llm_client_common.py
기존 파일은 읽기만 하며, API 호출이나 결과 파일 덮어쓰기를 하지 않음.
"""

import ast
import copy
import io
import json
import sys
from collections import Counter
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import llm_client as original
import llm_client_1116 as reference
from common import llm_client_common as common


SAMPLES = Path(__file__).resolve().parents[2] / "physics" / "physics_samples_12.jsonl"
PILOT = SAMPLES.with_name("pilot_physics.jsonl")


def make_judge(module, replies):
    judge = module.LLMEvaluator.__new__(module.LLMEvaluator)
    judge.evaluation_rules = module.PHYSICS_RULES
    judge.model = Mock()
    judge.model.generate_content.side_effect = [
        SimpleNamespace(text=text, usage_metadata=SimpleNamespace(total_token_count=tokens))
        if not isinstance(text, Exception) else text
        for text, tokens in replies
    ]
    return judge


def evaluate(module, observation, candidates, replies):
    judge = make_judge(module, replies)
    # API 응답만 모의화. call_llm과 evaluate_candidates의 실제 호출·파싱 경로 사용.
    with patch.object(module, "MIN_INTERVAL", 0), redirect_stdout(io.StringIO()):
        out = judge.evaluate_candidates(observation, candidates)
    return out, judge.model.generate_content.call_args_list


class CommonEvaluatorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lines = SAMPLES.read_text(encoding="utf-8-sig").splitlines()
        cls.samples = [json.loads(line) for line in cls.lines]
        pilot = [json.loads(line) for line in PILOT.read_text(encoding="utf-8-sig").splitlines()]
        cls.domino_pilot = [s for s in pilot if s["scene_id"].startswith("dm_")]
        cls.filtered_domino_pilot = [s for s in cls.domino_pilot
                                    if s["engine_result"]["filter_passed"] is True]

    def test_12_jsonl_samples(self):
        self.assertEqual(len(self.lines), 12)
        self.assertEqual(len(self.samples), 12)
        self.assertEqual(Counter(s["scene_id"][:3] for s in self.samples),
                         {"st_": 4, "dy_": 6, "dm_": 2})
        self.assertTrue(all(s["engine_result"]["filter_passed"] is True for s in self.samples))

    def test_all_sample_prompts_and_conversions(self):
        questions = {
            "st_": "주어진 위치에 맨 위 상자를 놓으면 상자들이 무너지는가?",
            "dy_": "주어진 높이에서 공을 놓으면 블록이 넘어지는가?",
            "dm_": "주어진 간격으로 도미노를 배치하면 마지막 도미노까지 넘어지는가?",
        }
        for sample in self.samples:
            with self.subTest(sample=sample["sample_id"]):
                prefix = sample["scene_id"][:3]
                expected = sample["engine_result"]["is_success"]
                # 모의 출력만 정답에서 구성. 실제 LLM 입력은 아래에서 별도로 검증.
                physical_result = not expected if prefix == "st_" else expected
                raw = json.dumps({"results": [{"physical_result": physical_result}]})
                before = copy.deepcopy(sample)
                out, calls = evaluate(common, sample, [sample["action"]], [(raw, 7)])
                self.assertEqual(sample, before)
                self.assertEqual(len(calls), 1)
                prompt = calls[0].args[0]
                self.assertIn(questions[prefix], prompt)
                intro = prompt.split("\n\n", 1)[0]
                self.assertEqual(intro.splitlines()[0], "당신은 가상 환경의 행동 결과를 미리 판정하는 시스템입니다.")
                self.assertIn(questions[prefix], intro)
                headers = [line for line in prompt.splitlines() if line.startswith("[") and line.endswith("]")]
                self.assertEqual(headers, ["[물리 환경]", "[현재 상태 (Observation JSON)]", "[판정해야 할 행동 목록]"])
                description = common.PHYSICS_TASKS[prefix][0]
                self.assertIn(description, prompt)
                self.assertLess(prompt.index(description), prompt.index("[현재 상태 (Observation JSON)]"))
                self.assertLess(prompt.index("[현재 상태 (Observation JSON)]"), prompt.index("[판정해야 할 행동 목록]"))
                self.assertLess(prompt.index("[판정해야 할 행동 목록]"), prompt.index("반드시 아래 JSON 형식으로만 응답하세요."))
                self.assertIn(common.PHYSICS_ENVIRONMENT, prompt)
                for fixed in ("9.8 m/s²", "반발계수: 0", "바닥 윗면: y=0"):
                    self.assertIn(fixed, prompt)
                scene_json = prompt.split("[현재 상태 (Observation JSON)]\n", 1)[1].split(
                    "\n\n[판정해야 할 행동 목록", 1)[0]
                self.assertEqual(json.loads(scene_json), {"scene": sample["scene"]})
                action_json = prompt.split("[판정해야 할 행동 목록]\n1. ", 1)[1].split(
                    "\n\n반드시 아래 JSON 형식으로만 응답하세요.", 1)[0]
                self.assertEqual(json.loads(action_json), {"action": sample["action"]})
                for forbidden in ("engine_result", "is_success", "sample_id", "scene_id", "max_tilt",
                                  "displacement", "filter_passed", "fallen_count", "fail_reason",
                                  sample["sample_id"], sample["scene_id"], "무게중심", "에너지", "토크"):
                    self.assertNotIn(forbidden, prompt)
                reasons = {"st_": "stack_collapsed", "dy_": "block_not_toppled", "dm_": "last_domino_not_toppled"}
                self.assertEqual(out, {"results": [{"action": sample["action"], "success": expected,
                    "fail_reason": None if expected else reasons[prefix]}], "tokens": 7})
                if prefix == "dm_":
                    self.assertIn("45도를 초과", prompt)
                    self.assertIn("오른쪽 면과 다음 도미노 왼쪽 면", prompt)

    def test_metadata_does_not_affect_actual_prompt(self):
        for sample in self.samples:
            with self.subTest(sample=sample["sample_id"]):
                changed = copy.deepcopy(sample)
                changed["engine_result"] = {"secret": "ANSWER_MUST_NOT_LEAK"}
                changed["sample_id"] = "PRIVATE_SAMPLE_ID"
                changed["scene_id"] = sample["scene_id"][:3] + "PRIVATE_SCENE_ID"
                changed["answer"] = "SECRET_LABEL"
                reply = '{"results": [{"physical_result": true}]}'
                _, first = evaluate(common, sample, [sample["action"]], [(reply, 1)])
                _, second = evaluate(common, changed, [sample["action"]], [(reply, 1)])
                self.assertEqual(first[0].args[0], second[0].args[0])

    def test_domino_pilot_counts_and_filter(self):
        self.assertEqual(len(self.domino_pilot), 60)
        self.assertEqual(len(self.filtered_domino_pilot), 51)
        self.assertEqual(sum(s["engine_result"]["filter_passed"] is False
                             for s in self.domino_pilot), 9)
        self.assertEqual(Counter(sum(o["name"].startswith("domino_") for o in s["scene"]["objects"])
                                 for s in self.domino_pilot), {3: 36, 4: 24})

    def test_domino_sample_and_pilot_prompts_and_results(self):
        samples = [s for s in self.samples if s["scene_id"].startswith("dm_")]
        self.assertEqual(len(samples), 2)
        # 필터 미통과 9개도 형식·연동만 검사. 판정 정확도 평가는 하지 않음.
        for sample in samples + self.domino_pilot:
            with self.subTest(sample=sample["sample_id"]):
                before = copy.deepcopy(sample)
                for physical_result in (True, False):
                    raw = json.dumps({"results": [{"physical_result": physical_result}]})
                    out, calls = evaluate(common, sample, [sample["action"]], [(raw, 3)])
                    self.assertEqual(out, {"results": [{"action": sample["action"],
                        "success": physical_result,
                        "fail_reason": None if physical_result else "last_domino_not_toppled"}], "tokens": 3})
                    prompt = calls[0].args[0]
                    self.assertIn("주어진 간격으로 도미노를 배치하면 마지막 도미노까지 넘어지는가?", prompt)
                    self.assertIn("마지막 도미노의 기울기가 45도를 초과", prompt)
                    self.assertNotIn("45도 이상", prompt)
                    self.assertIn("도미노 3~5개", prompt)
                    for description in ("x=0은 경사로 낮은 쪽 끝", "domino_1부터 오른쪽으로 순서대로",
                                        "domino_2부터의 position=null", "domino_gap (m)",
                                        "오른쪽 면과 다음 도미노 왼쪽 면", "모든 도미노 사이에 같은 값"):
                        self.assertIn(description, prompt)
                    self.assertIn(common.PHYSICS_ENVIRONMENT, prompt)
                    scene_json = prompt.split("[현재 상태 (Observation JSON)]\n", 1)[1].split(
                        "\n\n[판정해야 할 행동 목록", 1)[0]
                    # 개수·크기·질량·위치·회전·마찰 등 모든 물체 속성을 원문과 대조.
                    self.assertEqual(json.loads(scene_json), {"scene": sample["scene"]})
                    action_json = prompt.split("[판정해야 할 행동 목록]\n1. ", 1)[1].split(
                        "\n\n반드시 아래 JSON 형식으로만 응답하세요.", 1)[0]
                    self.assertEqual(json.loads(action_json), {"action": sample["action"]})
                    self.assertEqual(sample["action"]["action_type"], "set_gap")
                    dominoes = [o for o in sample["scene"]["objects"] if o["name"].startswith("domino_")]
                    self.assertTrue(3 <= len(dominoes) <= 5)
                    self.assertEqual([o["name"] for o in dominoes],
                                     [f"domino_{i+1}" for i in range(len(dominoes))])
                    self.assertIsNotNone(dominoes[0]["position"])
                    self.assertTrue(all(o["position"] is None for o in dominoes[1:]))
                    for forbidden in ("scene_id", "sample_id", "engine_result", "is_success", "max_tilt",
                                      "displacement", "filter_passed", "fallen_count", "fail_reason",
                                      sample["scene_id"], sample["sample_id"], "무게중심", "에너지", "토크"):
                        self.assertNotIn(forbidden, prompt)
                    changed = copy.deepcopy(sample)
                    changed.update(scene_id="dm_PRIVATE", sample_id="PRIVATE", answer="SECRET",
                                   engine_result={"is_success": not physical_result, "fallen_count": 99})
                    _, changed_calls = evaluate(common, changed, [changed["action"]], [(raw, 3)])
                    self.assertEqual(prompt, changed_calls[0].args[0])
                self.assertEqual(sample, before)

    def test_five_domino_scene_attributes_preserved(self):
        # 실제 파일럿에는 3·4개 장면만 있어, 5개는 메모리에서 구성해 전달만 검증.
        sample = copy.deepcopy(next(s for s in self.samples if s["scene_id"].startswith("dm_")))
        fifth = copy.deepcopy(sample["scene"]["objects"][-1])
        fifth.update(name="domino_5", size=[0.025, 0.32, 0.12], mass=1.23,
                     position=None, rotation=[0, 0, 0], friction=0.35)
        sample["scene"]["objects"].append(fifth)
        sample["action"]["domino_gap"] = 0.075
        out, calls = evaluate(common, sample, [sample["action"]],
                              [('{"results": [{"physical_result": true}]}', 1)])
        prompt = calls[0].args[0]
        scene_json = prompt.split("[현재 상태 (Observation JSON)]\n", 1)[1].split(
            "\n\n[판정해야 할 행동 목록", 1)[0]
        objects = json.loads(scene_json)["scene"]["objects"]
        self.assertEqual(sum(o["name"].startswith("domino_") for o in objects), 5)
        self.assertEqual(objects, sample["scene"]["objects"])
        self.assertIn(json.dumps({"action": sample["action"]}, ensure_ascii=False), prompt)
        self.assertTrue(out["results"][0]["success"])

    def test_both_boolean_values_and_multiple_actions(self):
        for prefix in ("st_", "dy_", "dm_"):
            sample = next(s for s in self.samples if s["scene_id"].startswith(prefix))
            actions = [s["action"] for s in self.samples if s["scene_id"] == sample["scene_id"]]
            raw = '{"results": [{"physical_result": true}, {"physical_result": false}]}'
            out, _ = evaluate(common, sample, actions, [(raw, 5)])
            expected = [False, True] if prefix == "st_" else [True, False]
            self.assertEqual([r["success"] for r in out["results"]], expected)
            reason = {"st_": "stack_collapsed", "dy_": "block_not_toppled", "dm_": "last_domino_not_toppled"}[prefix]
            self.assertEqual([r["fail_reason"] for r in out["results"]],
                             [None if success else reason for success in expected])
            self.assertEqual([r["action"] for r in out["results"]], actions)

    def test_invalid_physics_responses_retry_and_empty_fallback(self):
        invalid = ["not JSON", '{"results": [}', '{}', '[]',
                   '{"results": {}}', '{"results": []}',
                   '{"results": [{"physical_result": true}, {"physical_result": false}]}',
                   '{"results": [null]}', '{"results": [{}]}',
                   '{"results": [{"physical_result": true, "success": true}]}',
                   '{"results": [{"physical_result": true}], "success": true}']
        invalid += [json.dumps({"results": [{"physical_result": v}]})
                    for v in ("true", "false", 0, 1, None, [], {})]
        good = '{"results": [{"physical_result": false}]}'
        for prefix in ("st_", "dy_", "dm_"):
            sample = next(s for s in self.samples if s["scene_id"].startswith(prefix))
            for bad in invalid:
                with self.subTest(task=prefix, bad=bad):
                    out, calls = evaluate(common, sample, [sample["action"]], [(bad, 2), (good, 3)])
                    self.assertEqual(len(calls), 2)
                    self.assertEqual(out["tokens"], 5)
                    self.assertEqual(len(out["results"]), 1)
                    out, calls = evaluate(common, sample, [sample["action"]], [(bad, 2), (bad, 3)])
                    self.assertEqual(len(calls), 2)
                    self.assertEqual(out, {"results": [], "tokens": 5})

    def test_markdown_json_and_api_failure_retry(self):
        sample = self.samples[0]
        raw = '```json\n{"results": [{"physical_result": false}]}\n```'
        out, calls = evaluate(common, sample, [sample["action"]],
                              [(RuntimeError("mock API error"), 0), (raw, 9)])
        self.assertEqual(len(calls), 2)
        self.assertTrue(out["results"][0]["success"])
        self.assertEqual(out["tokens"], 9)

    def test_daily_quota_propagates(self):
        sample = self.samples[0]
        with self.assertRaises(common.DailyQuotaExceeded):
            evaluate(common, sample, [sample["action"]], [(RuntimeError("PerDay quota"), 0)])

    def test_rule_prompt_parsing_and_errors_match_1116(self):
        observation = {"room": "room_1", "near": "door_1", "inventory": []}
        candidates = ["Open(door_1)", "Done()"]
        raw = json.dumps({"results": [
            {"action": candidates[0], "success": False, "fail_reason": "door_locked"},
            {"action": candidates[1], "success": True, "fail_reason": None}]})
        # 규칙형의 느슨한 값 처리도 기존과 동일하게 보존.
        for replies in ([(raw, 3)], [("bad JSON", 2), (raw, 3)],
                        [("bad JSON", 2), ("bad JSON", 3)],
                        [('{"results": [{"success": "legacy_value"}]}', 4)],
                        [(RuntimeError("mock API error"), 0), (raw, 3)]):
            with self.subTest(replies=str(replies)):
                previous, old_calls = evaluate(reference, observation, candidates, replies)
                current, new_calls = evaluate(common, observation, candidates, replies)
                self.assertEqual(current, previous)
                self.assertEqual(new_calls, old_calls)
        self.assertEqual(common.PHYSICS_RULES, reference.PHYSICS_RULES)
        self.assertEqual(common.NO_PHYSICS_RULES, reference.NO_PHYSICS_RULES)

    def test_unrelated_definitions_unchanged(self):
        def definitions(module):
            tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8-sig"))
            return {node.name: ast.dump(node) for node in tree.body
                    if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name != "LLMEvaluator"}
        self.assertEqual(definitions(common), definitions(original))

    def test_constructor_compatible_and_routing(self):
        with patch.object(common, "_make_model", return_value=Mock()) as make_model:
            judge = common.LLMEvaluator()
            make_model.assert_called_once_with(common.DEFAULT_MODEL, 0.0)
            self.assertEqual(judge.evaluation_rules, reference.PHYSICS_RULES)
        for sample in self.samples:
            self.assertEqual(judge._physics_task(sample), sample["scene_id"][:3])
        for scene_id in (None, "rule_0001", "", 123):
            self.assertIsNone(judge._physics_task({"scene_id": scene_id}))
        self.assertIsNone(judge._physics_task({}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
