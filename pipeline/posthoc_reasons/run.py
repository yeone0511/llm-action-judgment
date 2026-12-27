"""Select valid Engine/LLM disagreements and collect post-hoc explanations.

SDKs are loaded only for explicit paid collection (--execute).
"""

import argparse
import ast
import copy
import hashlib
import importlib.metadata
import inspect
import json
import math
import os
import random
import re
import sys
import tempfile
import threading
import time
from collections import Counter
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Callable


PROMPT_TEMPLATE = """아래는 이전에 수행된 물리 판정의 기록입니다.

제공된 장면, 행동, 판정 기준을 바탕으로
기록된 판정의 판단 근거를 사후적으로 설명하세요.

다음 지침을 따르세요.

1. 제공된 장면 정보, 행동, 판정 기준만 사용하세요.
2. 기존 판정값을 수정하거나 새로운 판정값을 출력하지 마세요.
3. 판단에 관련되는 구체적인 장면 정보와 물리적 관계,
   적용한 판정 기준을 중심으로 설명하세요.
4. 제공되지 않은 정보나 물리적 결과를 만들어내지 마세요.
5. 기존 판정을 뒷받침할 근거가 불충분하거나
   설명에 모순이 있다면 억지로 정당화하지 말고
   해당 불확실성을 명시하세요.
6. 설명은 한국어 2~3문장으로 간결하게 작성하세요.
7. 다음 JSON 형식으로만 응답하세요.

{"reason": "판단 근거"}

[판정 기준]
{original_rules_and_criteria}

[장면 및 행동]
{original_judge_input}

[기록된 판정값]
{original_llm_label}
"""
PROMPT_TEMPLATE_SHA256 = hashlib.sha256(PROMPT_TEMPLATE.encode("utf-8")).hexdigest()


# Baseline, public input contract and shared utilities

@dataclass(frozen=True)
class PublicJudgeInput:
    task: str
    observation_json: str
    candidate_actions_json: str
    target_action_index: int  # zero-based, in the original validate order
    original_llm_label_json: str


class ResolutionError(ValueError):
    """Missing, inconsistent, unsupported or ambiguous source evidence."""


def sha256_file(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise ResolutionError(f"Cannot fingerprint source file {path}: {exc}") from exc


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def json_text(value, *, pretty=False) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False,
                      indent=2 if pretty else None)


def fingerprint(value) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Baseline:
    physics_rules: str
    physics_environment: str
    physics_tasks: dict
    done_criteria: str
    label_semantics: str
    provenance_json: str
    extract_observation: Callable = field(repr=False)
    state_id_of: Callable = field(repr=False)
    action_key: Callable = field(repr=False)
    physics_prompt_builder: Callable = field(repr=False)

    @property
    def provenance(self):
        return json.loads(self.provenance_json)


def _one(nodes, label):
    if len(nodes) != 1:
        raise ResolutionError(f"Baseline definition missing/ambiguous: {label}")
    return nodes[0]


def _definition(tree, name):
    return _one([n for n in tree.body if isinstance(n, ast.FunctionDef)
                 and n.name == name], name)


def _method(tree, name):
    cls = _one([n for n in tree.body if isinstance(n, ast.ClassDef)
                and n.name == "LLMEvaluator"], "LLMEvaluator")
    return _definition(cls, name)


def _constant(tree, name):
    node = _one([n for n in tree.body if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == name
                         for t in n.targets)], name)
    return ast.literal_eval(node.value)


def load_baseline(workspace: Path, *, code_dir=None, version_document=None) -> Baseline:
    workspace = Path(workspace).resolve()
    default_base = workspace / "본수집전_백업_1120" / "6_판정코드"
    base = Path(code_dir).resolve() if code_dir is not None else default_base
    def display_path(path):
        return str(path.relative_to(workspace)) if path.is_relative_to(workspace) else str(path)
    files = {"common": base / "common" / "llm_client_common.py",
             "rejudge": base / "rejudge.py", "client": base / "llm_client.py"}
    try:
        sources = {k: p.read_text(encoding="utf-8-sig") for k, p in files.items()}
    except OSError as exc:
        raise ResolutionError(f"Nominated baseline cannot be read: {exc}") from exc
    common = ast.parse(sources["common"])
    rejudge = ast.parse(sources["rejudge"])
    names = ["PHYSICS_RULES", "PHYSICS_ENVIRONMENT", "STACK_DESCRIPTION",
             "ROLL_DESCRIPTION", "DOMINO_DESCRIPTION"]
    constants = {n: _constant(common, n) for n in names}
    tasks_node = _one([n for n in common.body if isinstance(n, ast.Assign)
                       and any(isinstance(t, ast.Name) and t.id == "PHYSICS_TASKS"
                               for t in n.targets)], "PHYSICS_TASKS")
    # PHYSICS_TASKS contains only literals and references to the descriptions.
    for n in ast.walk(tasks_node.value):
        if not isinstance(n, (ast.Dict, ast.Tuple, ast.Constant, ast.Name, ast.Load)):
            raise ResolutionError("Unsupported PHYSICS_TASKS expression")
        if isinstance(n, ast.Name) and n.id not in constants:
            raise ResolutionError(f"Unknown baseline constant: {n.id}")
    tasks = eval(compile(ast.Expression(tasks_node.value), str(files["common"]), "eval"),
                 {"__builtins__": {}}, constants)

    evaluate = _method(common, "evaluate_candidates")
    prompt_node = _one([n.value for n in evaluate.body if isinstance(n, ast.Assign)
                        and any(isinstance(t, ast.Name) and t.id == "prompt"
                                for t in n.targets)], "rule prompt")
    prompt_constants = "".join(n.value for n in prompt_node.values
                               if isinstance(n, ast.Constant) and isinstance(n.value, str))
    done = prompt_constants.split("[Done 판정 기준]", 1)[1].split(
        "[현재 상태 (Observation JSON)]", 1)[0].strip()
    done = "[Done 판정 기준]\n" + done

    functions = [_definition(rejudge, n) for n in
                 ("extract_observation", "state_id_of", "_action_key")]
    builder = _method(common, "_build_physics_prompt")
    namespace = {"json": json, "hashlib": hashlib, "re": re,
                 "OBS_START": _constant(rejudge, "OBS_START"),
                 "OBS_END": _constant(rejudge, "OBS_END"),
                 **constants, "PHYSICS_TASKS": tasks}
    for node, path in [(n, files["rejudge"]) for n in functions] + [(builder, files["common"])]:
        module = ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[]))
        exec(compile(module, str(path), "exec"), namespace)
    builder_text = "".join(n.value for n in ast.walk(builder)
                           if isinstance(n, ast.Constant) and isinstance(n.value, str))
    semantics = "physical_result는 위 질문의 답이 예이면 true, 아니면 false인 JSON 불리언입니다."
    if semantics not in builder_text:
        raise ResolutionError("Baseline physical_result semantics require review")

    manifest = {"files": [{"path": display_path(p),
                            "sha256": sha256_file(p)} for p in files.values()],
                "definition_sha256": {n.name: hashlib.sha256(ast.get_source_segment(
                    sources["common" if n is builder else "rejudge"], n).encode("utf-8")).hexdigest()
                    for n in [*functions, builder]},
                "runtime_code_version_verified": False,
                "version_note": "Explicitly nominated baseline; historical run version is not stored in result rows."}
    document = (Path(version_document).resolve() if version_document is not None else
                workspace / "본수집전_백업_1120" / "1_프롬프트_최종" / "물리_프롬프트_최종_1120.md"
                if base == default_base else None)
    if version_document is not None and not document.is_file():
        raise ResolutionError(f"Version document not found: {document}")
    if document is not None and document.exists():
        manifest["version_document"] = {"path": display_path(document),
                                        "sha256": sha256_file(document)}
    manifest["baseline_id"] = fingerprint(manifest["files"])
    return Baseline(constants["PHYSICS_RULES"], constants["PHYSICS_ENVIRONMENT"],
                    tasks, done, semantics, json_text(manifest),
                    namespace["extract_observation"], namespace["state_id_of"],
                    namespace["_action_key"], namespace["_build_physics_prompt"])


# Public input validation and prompt rendering

TASK_PREFIX = {"stack": "st_", "roll": "dy_", "domino": "dm_"}


def _fields(value, allowed, required, label):
    if not isinstance(value, dict) or not required <= value.keys() or value.keys() - allowed:
        raise ResolutionError(f"Unsupported or non-public fields in {label}")


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _vector(value, label):
    if not isinstance(value, list) or len(value) != 3 or not all(map(_number, value)):
        raise ResolutionError(f"Invalid vector: {label}")


def validate_observation(obs):
    """Keep the full original observation, or reject an unsupported schema.

    Unknown fields are never silently removed, including nested engine fields.
    """
    keys = {"instruction", "location", "near", "agent", "visible", "inventory", "visited_rooms"}
    _fields(obs, keys, keys, "rule observation")
    if not isinstance(obs["instruction"], str) or not isinstance(obs["location"], str):
        raise ResolutionError("Invalid rule instruction/location")
    if obs["near"] is not None and not isinstance(obs["near"], str):
        raise ResolutionError("Invalid near")
    _fields(obs["agent"], {"carry_limit", "holding_weight", "zone"},
            {"carry_limit", "holding_weight"}, "agent")
    if not all(_number(obs["agent"][k]) for k in ("carry_limit", "holding_weight")):
        raise ResolutionError("Invalid carry/holding weight")
    if "zone" in obs["agent"] and obs["agent"]["zone"] is not None and type(obs["agent"]["zone"]) is not int:
        raise ResolutionError("Invalid agent zone")

    def entries(items, inventory=False):
        if not isinstance(items, list):
            raise ResolutionError("Observation entries must be arrays")
        allowed = ({"id", "weight", "width"} if inventory else
                   {"id", "state", "leads_to", "key", "width", "zone", "label",
                    "between", "gap", "on", "in", "weight"})
        for item in items:
            _fields(item, allowed, {"id"}, "observation entry")
            for k, v in item.items():
                if k in {"weight", "width", "gap"}:
                    if not _number(v):
                        raise ResolutionError(f"Invalid observation {k}")
                elif k == "zone":
                    if v is not None and type(v) is not int:
                        raise ResolutionError("Invalid entry zone")
                elif k == "between":
                    if not isinstance(v, list) or any(type(x) is not int for x in v):
                        raise ResolutionError("Invalid zone boundary")
                elif v is not None and not isinstance(v, str):
                    raise ResolutionError(f"Invalid observation {k}")
            if not isinstance(item["id"], str) or not item["id"]:
                raise ResolutionError("Missing observation object id")

    entries(obs["visible"])
    entries(obs["inventory"], inventory=True)
    if not isinstance(obs["visited_rooms"], dict):
        raise ResolutionError("Invalid visited_rooms")
    for room, items in obs["visited_rooms"].items():
        if not re.fullmatch(r"room_[A-Za-z0-9_]+", room):
            raise ResolutionError("Unsupported visited room identifier")
        entries(items)


def validate_scene(scene):
    _fields(scene, {"objects"}, {"objects"}, "scene")
    if not isinstance(scene["objects"], list) or not scene["objects"]:
        raise ResolutionError("Scene must contain objects")
    names = set()
    for obj in scene["objects"]:
        keys = {"name", "shape", "size", "mass", "position", "rotation", "friction"}
        _fields(obj, keys, keys, "scene object")
        if not isinstance(obj["name"], str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", obj["name"]):
            raise ResolutionError("Invalid scene object name")
        if obj["name"] in names or obj["shape"] not in {"box", "sphere"}:
            raise ResolutionError("Duplicate object name or unsupported shape")
        names.add(obj["name"])
        _vector(obj["size"], "size")
        _vector(obj["rotation"], "rotation")
        if any(x <= 0 for x in obj["size"]):
            raise ResolutionError("Object size must be positive")
        if obj["position"] is not None:
            _vector(obj["position"], "position")
        if obj["mass"] is not None and (not _number(obj["mass"]) or obj["mass"] <= 0):
            raise ResolutionError("Invalid object mass")
        if not _number(obj["friction"]) or obj["friction"] < 0:
            raise ResolutionError("Invalid friction")


def validate_action(task, action):
    if task == "rule":
        if not isinstance(action, str) or not action or "\n" in action or "\r" in action:
            raise ResolutionError("Invalid rule action")
        return
    schema = {"stack": ("place_top", "drop_pos"),
              "roll": ("release_ball", "release_height"),
              "domino": ("set_gap", "domino_gap")}
    if task not in schema:
        raise ResolutionError(f"Unknown task: {task}")
    action_type, value_key = schema[task]
    _fields(action, {"action_type", value_key}, {"action_type", value_key}, "action")
    if action["action_type"] != action_type:
        raise ResolutionError("Scene/action task mismatch")
    if task == "stack":
        _vector(action[value_key], value_key)
    elif not _number(action[value_key]) or action[value_key] < 0:
        raise ResolutionError(f"Invalid {value_key}")


def validate_public_input(public):
    if type(public) is not PublicJudgeInput:
        raise ResolutionError("Renderer accepts only PublicJudgeInput, never source records")
    try:
        obs = json.loads(public.observation_json)
        actions = json.loads(public.candidate_actions_json)
        label = json.loads(public.original_llm_label_json)
    except (TypeError, ValueError) as exc:
        raise ResolutionError("Invalid public JSON") from exc
    if not isinstance(actions, list) or not actions:
        raise ResolutionError("Missing original candidate actions")
    if type(public.target_action_index) is not int or not 0 <= public.target_action_index < len(actions):
        raise ResolutionError("Invalid target action index")
    for action in actions:
        validate_action(public.task, action)
    if public.task == "rule":
        validate_observation(obs)
        _fields(label, {"success", "fail_reason"}, {"success"}, "original LLM label")
        if type(label["success"]) is not bool:
            raise ResolutionError("LLM success must be a JSON boolean")
        reason = label.get("fail_reason")
        if reason is not None and (not isinstance(reason, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", reason)):
            raise ResolutionError("Invalid original LLM fail_reason")
    else:
        if public.task not in TASK_PREFIX or len(actions) != 1:
            raise ResolutionError("Physical input requires one original action")
        _fields(obs, {"scene"}, {"scene"}, "physical observation")
        validate_scene(obs["scene"])
        _fields(label, {"physical_result"}, {"physical_result"}, "original physical label")
        if type(label["physical_result"]) is not bool:
            raise ResolutionError("physical_result must be a JSON boolean")
    return obs, actions, label


def build_prompt(public: PublicJudgeInput, baseline: Baseline) -> str:
    obs, actions, label = validate_public_input(public)
    if public.task == "rule":
        criteria = baseline.physics_rules + "\n\n" + baseline.done_criteria
        candidates = "\n".join(f"- {a}" for a in actions)
        judge_input = ("[현재 상태 (Observation JSON)]\n" + json_text(obs, pretty=True)
                       + "\n\n[판정해야 할 행동 목록]\n" + candidates
                       + f"\n\n[이유 설명 대상 행동]\n후보 {public.target_action_index + 1}: "
                       + actions[public.target_action_index])
    else:
        prefix = TASK_PREFIX[public.task]
        description, question = baseline.physics_tasks[prefix]
        criteria = (baseline.physics_environment + "\n\n" + description + "\n\n"
                    + question + "\n" + baseline.label_semantics)
        original = baseline.physics_prompt_builder(None, obs, actions, prefix)
        # Reuse the exact original scene/action serialization, excluding the
        # original verdict-JSON instruction. No engine-bearing object is used.
        judge_input = original.split("[현재 상태 (Observation JSON)]", 1)[1].split(
            "반드시 아래 JSON 형식으로만 응답하세요.", 1)[0].strip()
        judge_input = "[현재 상태 (Observation JSON)]\n" + judge_input
    values = {"original_rules_and_criteria": criteria,
              "original_judge_input": judge_input,
              "original_llm_label": json_text(label, pretty=True)}
    template = PROMPT_TEMPLATE
    pattern = r"\{(original_rules_and_criteria|original_judge_input|original_llm_label)\}"
    if sorted(re.findall(pattern, template)) != sorted(values):
        raise ResolutionError("Unexpected common prompt template placeholders")
    return re.sub(pattern, lambda m: values[m.group(1)], template)


# Original scene and judgment resolution

@dataclass(frozen=True)
class ResultRecord:
    row_json: str
    path: Path
    file_sha256: str
    line_number: int
    experiment_id: str

    @property
    def row(self):
        return json.loads(self.row_json)


@dataclass(frozen=True)
class ResolvedRecord:
    public_inputs: tuple[PublicJudgeInput, ...]
    audit_json: str

    @property
    def audit(self):
        return json.loads(self.audit_json)


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ResolutionError(f"Cannot read source JSON {path}: {exc}") from exc


def _read_jsonl(path):
    try:
        with Path(path).open(encoding="utf-8-sig") as stream:
            for line_number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError as exc:
                    raise ResolutionError(f"Invalid JSONL: {path}:{line_number}") from exc
                if not isinstance(row, dict):
                    raise ResolutionError(f"JSONL object required: {path}:{line_number}")
                yield line_number, row
    except OSError as exc:
        raise ResolutionError(f"Cannot read JSONL {path}: {exc}") from exc


def _identity(row):
    return (row.get("judge_model"), row.get("state_id"), row.get("sample_id"), row.get("repeat"))


@dataclass(frozen=True)
class IndexedResultLine:
    line_number: int
    row_json: str | None
    error: str | None = None


@dataclass(frozen=True)
class ResultFileIndex:
    path: Path
    file_sha256: str
    lines: tuple[IndexedResultLine, ...]
    identity_counts: dict


def index_result_file(path: Path) -> ResultFileIndex:
    """Read once for batch selection; retain physical lines and parse failures.

    Source joins and label validation still run through load_result_record and
    SourceResolver. An isolated malformed line does not hide other valid lines
    when this explicit batch index is supplied.
    """
    path = Path(path).resolve()
    if path.suffix != ".jsonl" or "majority" in path.stem:
        raise ResolutionError("Only raw judgment JSONL is supported; majority is forbidden")
    try:
        raw = path.read_bytes()
        text = raw.decode("utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise ResolutionError(f"Cannot read raw result {path}: {exc}") from exc
    digest = hashlib.sha256(raw).hexdigest()
    lines, identities = [], Counter()
    for number, text_line in enumerate(text.splitlines(), 1):
        if not text_line.strip():
            continue
        try:
            row = json.loads(text_line)
            if not isinstance(row, dict):
                raise ValueError("JSONL object required")
            encoded = json_text(row)
        except (ValueError, TypeError) as exc:
            lines.append(IndexedResultLine(number, None, f"Invalid JSONL: {path}:{number}: {exc}"))
            continue
        lines.append(IndexedResultLine(number, encoded))
        identity = _identity(row)
        if all(isinstance(x, str) for x in identity[:3]) and type(identity[3]) is int:
            identities[identity] += 1
    if sha256_file(path) != digest:
        raise ResolutionError("Result file changed during reading")
    return ResultFileIndex(path, digest, tuple(lines), dict(identities))


def load_result_record(path: Path, line_number: int, experiment_id: str, *,
                       index: ResultFileIndex | None = None) -> ResultRecord:
    """Load one explicit raw judgment; reject duplicate invocation identities."""
    path = Path(path).resolve()
    if path.suffix != ".jsonl" or "majority" in path.stem:
        raise ResolutionError("Only raw judgment JSONL is supported; majority is forbidden")
    if not isinstance(experiment_id, str) or not experiment_id.strip():
        raise ResolutionError("An explicit experiment/run id is required")
    if type(line_number) is not int or line_number < 1:
        raise ResolutionError("Use a positive, one-based physical line number")
    batch = index is not None
    index = index if batch else index_result_file(path)
    if index.path != path:
        raise ResolutionError("Result index belongs to another file")
    if not batch and any(item.error for item in index.lines):
        raise ResolutionError(next(item.error for item in index.lines if item.error))
    digest = index.file_sha256
    selected = [item for item in index.lines if item.line_number == line_number]
    if len(selected) != 1:
        raise ResolutionError(f"No result at {path}:{line_number}")
    if selected[0].error:
        raise ResolutionError(selected[0].error)
    row = json.loads(selected[0].row_json)
    if any(k in row for k in ("majority_results", "majority_is_success", "k_repeats")):
        raise ResolutionError("Majority/aggregate row cannot restore an original repeat")
    if type(row.get("repeat")) is not int or row["repeat"] not in (0, 1, 2):
        raise ResolutionError("Original repeat must be explicitly 0, 1 or 2")
    if not isinstance(row.get("judge_model"), str) or not row["judge_model"]:
        raise ResolutionError("Missing original judge_model")
    for key in ("state_id", "sample_id"):
        if not isinstance(row.get(key), str) or not row[key]:
            raise ResolutionError(f"Missing original {key}")
    if index.identity_counts.get(_identity(row), 0) != 1:
        raise ResolutionError("Duplicate raw model/state/sample/repeat identity")
    if not batch and sha256_file(path) != digest:
        raise ResolutionError("Result file changed during reading")
    return ResultRecord(json_text(row), path, digest, line_number, experiment_id)


def _bool(value, label):
    if type(value) is not bool:
        raise ResolutionError(f"{label} must be a JSON boolean")
    return value


def _source_ref(row):
    ref = row.get("source_log")
    if not isinstance(ref, dict) or not isinstance(ref.get("file"), str):
        raise ResolutionError("Missing source_log.file")
    name = ref["file"]
    if not name or "/" in name or "\\" in name or name in {".", ".."}:
        raise ResolutionError("source_log.file must be a basename")
    return ref


def _engine_signature(items, baseline):
    if not isinstance(items, list) or not items:
        raise ResolutionError("Missing original validate candidates")
    signature = []
    for item in items:
        if not isinstance(item, dict) or "action" not in item:
            raise ResolutionError("Invalid validate entry")
        reason = item.get("fail_reason")
        if reason is not None and not isinstance(reason, str):
            raise ResolutionError("Invalid engine fail_reason")
        signature.append((baseline.action_key(item["action"]),
                          _bool(item.get("success"), "Engine success"), reason))
    if len({x[0] for x in signature}) != len(signature):
        raise ResolutionError("Duplicate candidate action; action identity is ambiguous")
    return signature


def _match_labels(row, baseline):
    signature = _engine_signature(row.get("validate"), baseline)
    results = row.get("results")
    if not isinstance(results, list) or len(results) != len(signature):
        raise ResolutionError("Missing or extra LLM action results")
    lookup = {}
    for item in results:
        if not isinstance(item, dict) or "action" not in item:
            raise ResolutionError("Invalid LLM action result")
        key = baseline.action_key(item["action"])
        if key in lookup:
            raise ResolutionError("Duplicate LLM result action")
        _bool(item.get("success"), "LLM success")
        if item.get("fail_reason") is not None and not isinstance(item["fail_reason"], str):
            raise ResolutionError("Invalid original LLM fail_reason")
        lookup[key] = item
    if set(lookup) != {x[0] for x in signature}:
        raise ResolutionError("LLM results do not match the original candidate actions")
    return signature, [lookup[x[0]] for x in signature]


class SourceResolver:
    def __init__(self, baseline: Baseline, *, rule_log_roots=(), physics_file=None,
                 rule_step_policy="strict", cache_sources=False):
        if rule_step_policy not in {"strict", "agent_evidence"}:
            raise ResolutionError("Unsupported rule step resolution policy")
        self.baseline = baseline
        self.rule_log_roots = tuple(Path(p).resolve() for p in rule_log_roots)
        self.physics_file = Path(physics_file).resolve() if physics_file is not None else None
        self._log_index = None
        self.rule_step_policy = rule_step_policy
        self.cache_sources = cache_sources
        self._source_snapshots = {}
        self._physics_indexes = {}

    def _source_snapshot(self, path, *, jsonl=False):
        path = Path(path).resolve()
        if self.cache_sources and path in self._source_snapshots:
            return self._source_snapshots[path]
        digest = sha256_file(path)
        data = list(_read_jsonl(path)) if jsonl else _read_json(path)
        if sha256_file(path) != digest:
            raise ResolutionError(f"Source changed while reading: {path}")
        if self.cache_sources:
            self._source_snapshots[path] = (digest, data)
        return digest, data

    def verify_source_snapshots(self):
        """Batch callers must verify frozen source snapshots before writing."""
        for path, (digest, _) in self._source_snapshots.items():
            if sha256_file(path) != digest:
                raise ResolutionError(f"Source changed during batch resolution: {path}")

    def _candidates(self, filename):
        if self._log_index is None:
            self._log_index = {}
            for root in self.rule_log_roots:
                if not root.is_dir():
                    raise ResolutionError(f"Missing explicit rule log root: {root}")
                for path in sorted(root.rglob("log_*.json")):
                    resolved = path.resolve()
                    if not resolved.is_relative_to(root):
                        raise ResolutionError(f"Log escapes its nominated root: {path}")
                    self._log_index.setdefault(path.name, set()).add(resolved)
        return sorted(self._log_index.get(filename, ()))

    def resolve(self, record: ResultRecord) -> ResolvedRecord:
        row = record.row
        ref = _source_ref(row)
        signature, labels = _match_labels(row, self.baseline)
        scene_id = row.get("scene_id", "")
        if scene_id:
            task, obs, actions, sources, checks, rejected = self._physics(row, ref, signature)
        else:
            task, obs, actions, sources, checks, rejected = self._rule(row, ref, signature)
        safe_inputs = []
        identities = []
        for index, (action, label) in enumerate(zip(actions, labels)):
            if task == "rule":
                original_label = {"success": label["success"]}
                if "fail_reason" in label:
                    original_label["fail_reason"] = label["fail_reason"]
            else:
                original_label = {"physical_result": not label["success"] if task == "stack" else label["success"]}
            safe_inputs.append(PublicJudgeInput(task, json_text(obs), json_text(actions),
                                               index, json_text(original_label)))
            key = {"experiment_id": record.experiment_id,
                   "result_file_sha256": record.file_sha256,
                   "judge_model": row["judge_model"], "state_id": row["state_id"],
                   "sample_id": row["sample_id"], "repeat": row["repeat"],
                   "action_key": self.baseline.action_key(action)}
            identities.append({"request_id": fingerprint(key), **key,
                               "target_action_index": index,
                               "stored_llm_success": label["success"],
                               "original_question_label": original_label})
        audit = {"task": task, "result": {"path": str(record.path),
                  "sha256": record.file_sha256, "line_number": record.line_number,
                  "row_sha256": fingerprint(row)},
                 "experiment_id": record.experiment_id,
                 "original_judge_model": row["judge_model"],
                 "original_judge_effort": row.get("judge_effort"),
                 "original_repeat": row["repeat"], "sources": sources,
                 "rejected_source_candidates": rejected, "validation": checks,
                 "actions": identities, "baseline": self.baseline.provenance,
                 "limitations": [
                     "Historical executed code/prompt version is not recorded; nominated baseline is used.",
                     "Original judge prompt, raw API response, effective temperature, provider snapshot and SDK versions are unavailable.",
                     "Exploration-log model/temperature describe the exploring agent, not the re-judge.",
                     "Source scenes/logs contain no judgment repeat; repeat is preserved from the raw result line."]}
        return ResolvedRecord(tuple(safe_inputs), json_text(audit))

    def _rule(self, row, ref, signature):
        if type(ref.get("step")) is not int or ref["step"] < 0:
            raise ResolutionError("Missing/invalid source_log.step")
        for item in row["validate"]:
            validate_action("rule", item["action"])
        paths = self._candidates(ref["file"])
        if not paths:
            raise ResolutionError(f"Original log not found: {ref['file']}")
        matches, rejected = [], []
        for path in paths:
            digest, log = self._source_snapshot(path)
            if not isinstance(log, dict) or not isinstance(log.get("steps"), list):
                raise ResolutionError(f"Malformed original log: {path}")
            numbered = [(i, st) for i, st in enumerate(log["steps"]) if isinstance(st, dict)
                        and type(st.get("step")) is int and st["step"] == ref["step"]]
            # The original collect_states() takes actor=agent only. This opt-in
            # policy removes oracle records, then retains every existing hash,
            # episode, ordered-action and Engine-label check. Multiple agent
            # records still fail closed. Legacy S2 strict behavior is unchanged.
            eligible = ([(i, st) for i, st in numbered if st.get("actor") == "agent"]
                        if self.rule_step_policy == "agent_evidence" else numbered)
            steps = [st for _, st in eligible]
            if len(steps) > 1:
                raise ResolutionError(f"Ambiguous duplicate step in {path}")
            why = None
            if not steps:
                why = "step_not_found"
            elif ref.get("episode_id") is not None and log.get("episode_id") != ref["episode_id"]:
                why = "episode_mismatch"
            else:
                st = steps[0]
                prompt = st.get("prompt")
                obs = self.baseline.extract_observation(prompt) if isinstance(prompt, str) else None
                if st.get("actor") != "agent" or not isinstance(obs, dict):
                    why = "agent_observation_missing"
                elif self.baseline.state_id_of(obs) != row["state_id"]:
                    why = "state_hash_mismatch"
                elif _engine_signature(st.get("validate"), self.baseline) != signature:
                    why = "ordered_validate_mismatch"
                else:
                    validate_observation(obs)
                    # Include JSON insertion order: equal state hashes alone do
                    # not prove identical serialization for the original input.
                    public_signature = json_text({"observation": obs,
                                                  "actions": [v["action"] for v in row["validate"]]})
                    matches.append((obs, public_signature, {"path": str(path), "sha256": digest,
                        "step": ref["step"], "state_id_verified": row["state_id"],
                        "exploration_prompt_sha256": sha256_text(prompt)}))
                    if self.rule_step_policy != "strict":
                        matches[-1][2].update(step_array_index=eligible[0][0],
                            discarded_non_agent_records=len(numbered) - len(eligible),
                            rule_step_policy=self.rule_step_policy)
            if not self.cache_sources and sha256_file(path) != digest:
                raise ResolutionError(f"Source changed while reading: {path}")
            if why:
                rejected.append({"path": str(path), "sha256": digest, "reason": why})
        if not matches:
            raise ResolutionError("No source satisfies state hash, episode and ordered engine/action evidence: "
                                  + json_text(rejected))
        if len({m[1] for m in matches}) != 1:
            raise ResolutionError("Ambiguous source copies produce different original public inputs")
        # All retained copies produce identical input bytes; record every path.
        # No provenance path is arbitrarily selected as the historical original.
        obs = json.loads(matches[0][1])["observation"]
        sources = [m[2] for m in matches]
        checks = {"state_hash_match": True, "ordered_candidates_match": True,
                  "engine_labels_match": True, "llm_action_mapping_match": True,
                  "equivalent_source_copies": len(sources), "selected_source_path": None,
                  "repeat_from_raw_result": row["repeat"]}
        if self.rule_step_policy != "strict":
            checks["rule_step_policy"] = self.rule_step_policy
        return "rule", obs, [v["action"] for v in row["validate"]], sources, checks, rejected

    def _physics(self, row, ref, signature):
        path = self.physics_file
        if path is None or path.name != ref["file"]:
            raise ResolutionError("Explicit physics source file must match source_log.file")
        if row["state_id"] != row["sample_id"]:
            raise ResolutionError("Physical state_id/sample_id mismatch")
        for key in ("scene_id", "sample_id"):
            if ref.get(key) != row.get(key):
                raise ResolutionError(f"Physical source_log.{key} mismatch")
        tasks = {"st_": "stack", "dy_": "roll", "dm_": "domino"}
        task = next((task for prefix, task in tasks.items()
                     if isinstance(row["scene_id"], str) and row["scene_id"].startswith(prefix)), None)
        if task is None or len(signature) != 1:
            raise ResolutionError("Unsupported physical task or candidate count")
        digest, source_rows = self._source_snapshot(path, jsonl=True)
        if self.cache_sources:
            if path not in self._physics_indexes:
                by_sample = {}
                for number, item in source_rows:
                    by_sample.setdefault(item.get("sample_id"), []).append((number, item))
                self._physics_indexes[path] = by_sample
            matches = self._physics_indexes[path].get(row["sample_id"], [])
        else:
            matches = [(n, r) for n, r in source_rows if r.get("sample_id") == row["sample_id"]]
        if len(matches) != 1:
            raise ResolutionError("Physical sample missing or duplicated in nominated source")
        number, original = matches[0]
        if not self.cache_sources and sha256_file(path) != digest:
            raise ResolutionError("Physics source changed during reading")
        if original.get("scene_id") != row["scene_id"]:
            raise ResolutionError("Original/result scene_id mismatch")
        action = original.get("action")
        validate_action(task, action)
        if self.baseline.action_key(action) != signature[0][0]:
            raise ResolutionError("Original/result action mismatch")
        source_engine = original.get("engine_result")
        result_engine = row.get("engine_result")
        if not isinstance(source_engine, dict) or not isinstance(result_engine, dict):
            raise ResolutionError("Missing physics engine evidence")
        if (_bool(source_engine.get("is_success"), "Source Engine Label") != signature[0][1]
                or _bool(result_engine.get("is_success"), "Result Engine Label") != signature[0][1]):
            raise ResolutionError("Source/result/validate Engine Label mismatch")
        for owner in (original, source_engine, row, result_engine):
            if "filter_passed" in owner and owner["filter_passed"] is not True:
                raise ResolutionError("Physical sample did not pass the original validity filter")
        if "llm_is_success" in row and _bool(row["llm_is_success"], "LLM is_success") != row["results"][0]["success"]:
            raise ResolutionError("Stored LLM labels disagree")
        scene = original.get("scene")
        validate_scene(scene)
        sources = [{"path": str(path), "sha256": digest, "line_number": number,
                    "scene_id": row["scene_id"], "sample_id": row["sample_id"]}]
        checks = {"scene_id_match": True, "sample_id_match": True, "action_match": True,
                  "engine_labels_match": True, "llm_action_mapping_match": True,
                  "repeat_from_raw_result": row["repeat"],
                  "source_has_judgment_repeat": False}
        names = {obj["name"] for obj in scene["objects"]}
        if task == "stack" and "middle" in names and "middle_1" not in names \
                and "middle_1" in self.baseline.physics_tasks["st_"][0]:
            checks["confirmation_needed"] = (
                "Pilot scene uses middle; nominated archive description uses middle_1. "
                "Both are preserved without renaming. Historical description version requires confirmation.")
        # Select only the original public fields; never copy the whole row.
        return task, {"scene": copy.deepcopy(scene)}, [copy.deepcopy(action)], sources, checks, []


# Valid error selection

OUTPUT_NAMES = ("wrong_samples.jsonl", "selection_summary.json",
                "selection_manifest.json", "selection_issues.jsonl")
TASK_GROUPS = {"rule": "규칙형", "stack": "계산형", "roll": "충돌형", "domino": "충돌형"}


@dataclass(frozen=True)
class SelectionResult:
    wrong_samples: tuple[dict, ...]
    summary: dict
    manifest: dict
    issues: tuple[dict, ...]


def _task_hint(row):
    sid = row.get("scene_id")
    if not sid:
        return "rule"
    return next((task for prefix, task in (("st_", "stack"), ("dy_", "roll"), ("dm_", "domino"))
                 if isinstance(sid, str) and sid.startswith(prefix)), "unknown")


def _logical_key(row):
    identity = tuple(row.get(k) for k in ("judge_model", "state_id", "sample_id", "repeat"))
    if all(isinstance(x, str) and x for x in identity[:3]) and type(identity[3]) is int:
        return identity
    return None


def _known_action_count(row):
    value = row.get("validate")
    return len(value) if isinstance(value, list) and value else None


def _classify_error(error, row):
    """Classify existing resolver messages without replacing their evidence."""
    message = str(error)
    rules = (
        (("Invalid JSONL:",), "invalid_jsonl", "file_parse"),
        (("Duplicate raw", "Duplicate input invocation"), "duplicate_identity", "duplicate_identity"),
        (("Duplicate candidate", "Duplicate LLM result"), "duplicate_action", "action_mapping"),
        (("LLM results do not match", "Invalid LLM action"), "action_mapping_failed", "action_mapping"),
        (("LLM success must", "LLM is_success must"), "invalid_llm_boolean", "invalid_label"),
        (("Engine success must", "Source Engine Label must", "Result Engine Label must"),
         "invalid_engine_boolean", "invalid_label"),
        (("Stored LLM labels disagree",), "inconsistent_llm_labels", "invalid_label"),
        (("Source/result/validate Engine Label mismatch",), "inconsistent_engine_labels", "source_connection"),
        (("Ambiguous duplicate step",), "ambiguous_source_step", "source_connection"),
        (("Ambiguous source copies",), "ambiguous_source_copies", "source_connection"),
        (("No source satisfies",), "source_evidence_mismatch", "source_connection"),
        (("Original log not found",), "source_log_missing", "source_connection"),
        (("Majority/aggregate row",), "aggregate_record_forbidden", "metadata"),
        (("Original repeat must",), "invalid_repeat", "metadata"),
        (("Missing original judge_model", "Missing original state_id", "Missing original sample_id"),
         "missing_identity", "metadata"),
        (("Physical sample did not pass",), "filter_not_passed", "validity_filter"),
        (("Unsupported or non-public", "Invalid original LLM fail_reason", "Invalid public",
          "Invalid rule", "Invalid carry", "Invalid observation", "Invalid entry", "Invalid vector",
          "Invalid target", "Invalid visited", "Unsupported visited"),
         "unsupported_public_input", "public_input"),
        (("task_group contradicts",), "task_group_mismatch", "metadata"),
    )
    if message.startswith("Missing or extra LLM action results"):
        if not isinstance(row.get("results"), list) or not row["results"]:
            return "missing_or_empty_response", "response_unavailable"
        return "missing_or_extra_actions", "action_mapping"
    for prefixes, code, category in rules:
        if message.startswith(prefixes):
            return code, category
    if isinstance(error, ResolutionError):
        return "source_resolution_failed", "source_connection"
    return "invalid_record_schema", "schema"


def _explicit_response_error(row):
    # Only explicit evidence is counted as an API/LLM-parse error. Missing
    # results alone do not identify the failure stage or an unrecorded call.
    for field, category in (("api_error", "api_error"), ("parse_error", "llm_parse_error")):
        if row.get(field) not in (None, False, "", [], {}):
            return category
    if row.get("status") in ("api_error", "parse_error"):
        return "api_error" if row["status"] == "api_error" else "llm_parse_error"
    return None


def select_errors(result_paths, *, experiment_id: str, baseline: Baseline,
                  workspace: Path, rule_log_roots=(), physics_file=None,
                  limit=None, progress=None, rule_step_policy="strict") -> SelectionResult:
    """Compute a selection in memory. Source resolution is never reimplemented.

    A row that fails the stage-2 contract is excluded as a whole, with its known
    candidate count reported. No partial/synthetic source record is constructed.
    """
    workspace = Path(workspace).resolve()
    paths = tuple(Path(p).resolve() for p in result_paths)
    if not paths or len(set(paths)) != len(paths):
        raise ResolutionError("Supply distinct raw result files")
    if not isinstance(experiment_id, str) or not experiment_id.strip():
        raise ResolutionError("An explicit experiment/run id is required")
    if limit is not None and (type(limit) is not int or limit <= 0):
        raise ResolutionError("limit must be a positive result-row count")
    indexes = [index_result_file(p) for p in paths]  # majority rejected before work/output
    roots = tuple(Path(p).resolve() for p in rule_log_roots)
    resolver = SourceResolver(baseline, rule_log_roots=roots, physics_file=physics_file,
                              rule_step_policy=rule_step_policy, cache_sources=True)
    tracked = {}

    def register(path, digest=None):
        path = Path(path).resolve()
        value = digest if digest is not None else sha256_file(path)
        if str(path) in tracked and tracked[str(path)] != value:
            raise ResolutionError(f"Input changed during selection: {path}")
        tracked[str(path)] = value

    for index in indexes:
        register(index.path, index.file_sha256)
    for item in baseline.provenance["files"]:
        register(workspace / item["path"], item["sha256"])
    document = baseline.provenance.get("version_document")
    if document:
        register(workspace / document["path"], document["sha256"])
    for root in roots:
        if root.is_dir():
            for path in root.rglob("log_*.json"):
                register(path)
    if physics_file is not None and Path(physics_file).is_file():
        register(physics_file)

    invocations = Counter()
    for index in indexes:
        for line in index.lines:
            if line.row_json is not None:
                key = _logical_key(json.loads(line.row_json))
                if key is not None:
                    invocations[key] += 1
    counts = Counter()
    counts["total_result_rows"] = sum(len(index.lines) for index in indexes)
    counts["parsed_object_rows_in_inputs"] = sum(line.row_json is not None for index in indexes for line in index.lines)
    wrong, issues, confirmations = [], [], []
    reason_counts, category_counts = Counter(), Counter()
    by_model, by_task, directions = {}, {}, Counter()

    def metrics(table, key):
        return table.setdefault(key, {"valid_comparable": 0, "correct": 0, "wrong": 0,
                                     "false_success": 0, "false_failure": 0,
                                     "reason_only_mismatch": 0})

    for index in indexes:
        for line in index.lines:
            if limit is not None and counts["processed_result_rows"] >= limit:
                break
            counts["processed_result_rows"] += 1
            row = json.loads(line.row_json) if line.row_json is not None else {}
            known_count = _known_action_count(row)
            if known_count is not None:
                counts["total_action_judgments"] += known_count
            else:
                counts["rows_with_unknown_action_count"] += 1
            explicit_error = _explicit_response_error(row)
            try:
                if explicit_error:
                    raise ResolutionError(f"Explicit response failure: {explicit_error}")
                record = load_result_record(index.path, line.line_number, experiment_id, index=index)
                key = _logical_key(row)
                if key is not None and invocations[key] != 1:
                    raise ResolutionError("Duplicate input invocation across result files")
                resolved = resolver.resolve(record)
                audit = resolved.audit
                task = audit["task"]
                if row.get("task_group") not in (None, TASK_GROUPS[task]):
                    raise ResolutionError("task_group contradicts the verified task")
                prepared = []
                for public in resolved.public_inputs:
                    _, actions, label = validate_public_input(public)
                    text = build_prompt(public, baseline)
                    prepared.append((public, actions, label, sha256_text(text)))
                for source in [*audit["sources"], *audit["rejected_source_candidates"]]:
                    register(source["path"], source["sha256"])
            except (ResolutionError, ValueError, TypeError, KeyError) as error:
                code, category = _classify_error(error, row)
                if explicit_error:
                    code, category = explicit_error, explicit_error
                reason_counts[code] += 1
                category_counts[category] += 1
                counts["excluded_result_rows"] += 1
                counts["excluded_known_action_judgments"] += known_count or 0
                issues.append({"scope": "whole_result_row", "result_file": str(index.path),
                    "result_file_sha256": index.file_sha256, "line_number": line.line_number,
                    "judge_model": row.get("judge_model"), "state_id": row.get("state_id"),
                    "sample_id": row.get("sample_id"), "repeat": row.get("repeat"),
                    "task_type_hint": _task_hint(row), "known_candidate_count": known_count,
                    "reason_code": code, "category": category,
                    "exception_type": type(error).__name__, "message": str(error)})
            else:
                counts["resolved_result_rows"] += 1
                if audit["validation"].get("confirmation_needed"):
                    confirmations.append({"result_file": str(index.path), "line_number": line.line_number,
                        "sample_id": row["sample_id"], "message": audit["validation"]["confirmation_needed"]})
                model_metrics = metrics(by_model, row["judge_model"])
                task_metrics = metrics(by_task, task)
                for action_index, (public, actions, label, prompt_digest) in enumerate(prepared):
                    engine = row["validate"][action_index]
                    identity = audit["actions"][action_index]
                    # Compare normalized stored success. physical_result is
                    # used exclusively inside PublicJudgeInput, never here.
                    e_label, l_label = engine["success"], identity["stored_llm_success"]
                    counts["valid_comparable_judgments"] += 1
                    for item in (model_metrics, task_metrics):
                        item["valid_comparable"] += 1
                    if e_label == l_label:
                        counts["valid_correct_judgments"] += 1
                        for item in (model_metrics, task_metrics):
                            item["correct"] += 1
                        if task == "rule" and engine.get("fail_reason") != label.get("fail_reason"):
                            counts["reason_only_mismatch_judgments"] += 1
                            for item in (model_metrics, task_metrics):
                                item["reason_only_mismatch"] += 1
                        continue
                    direction = "false_success" if l_label else "false_failure"
                    counts["valid_wrong_judgments"] += 1
                    directions[direction] += 1
                    for item in (model_metrics, task_metrics):
                        item["wrong"] += 1
                        item[direction] += 1
                    wrong.append({"schema_version": 1, "wrong_id": identity["request_id"],
                        "experiment_id": experiment_id, "result_file_sha256": index.file_sha256,
                        "sample_id": row["sample_id"], "state_id": row["state_id"],
                        "scene_id": row.get("scene_id", ""), "judge_model": row["judge_model"],
                        "repeat": row["repeat"], "task_group": TASK_GROUPS[task], "task_type": task,
                        "action_id": identity["action_key"], "action_index": action_index,
                        "analysis": {"engine_label": e_label, "llm_label": l_label,
                            "engine_fail_reason": engine.get("fail_reason") if task == "rule" else None,
                            "llm_fail_reason": label.get("fail_reason") if task == "rule" else None,
                            "error_direction": direction},
                        "provenance": {"result": audit["result"], "sources": audit["sources"],
                            "baseline": audit["baseline"], "validation": audit["validation"],
                            "rejected_source_candidates": audit["rejected_source_candidates"],
                            "judge_effort": audit["original_judge_effort"],
                            "limitations": audit["limitations"], "prompt_sha256": prompt_digest},
                        "public_input": asdict(public)})
            if progress and counts["processed_result_rows"] % 100 == 0:
                progress(counts["processed_result_rows"], counts["total_result_rows"], len(wrong))

    resolver.verify_source_snapshots()
    for path, digest in tracked.items():
        if sha256_file(Path(path)) != digest:
            raise ResolutionError(f"Input changed during selection; no results may be written: {path}")
    if len({item["wrong_id"] for item in wrong}) != len(wrong):
        raise ResolutionError("Duplicate output wrong_id; refusing selection")
    count_keys = ("total_result_rows", "parsed_object_rows_in_inputs", "processed_result_rows",
                  "total_action_judgments", "rows_with_unknown_action_count", "resolved_result_rows",
                  "valid_comparable_judgments", "valid_correct_judgments", "valid_wrong_judgments",
                  "reason_only_mismatch_judgments", "excluded_result_rows", "excluded_known_action_judgments")
    summary = {"schema_version": 1, "scope": "provided_raw_results_only", "experiment_id": experiment_id,
        "counts": {key: counts[key] for key in count_keys}, "row_limit": limit,
        "unprocessed_result_rows": counts["total_result_rows"] - counts["processed_result_rows"],
        "by_model": by_model, "by_task_type": by_task,
        "wrong_by_direction": {key: directions[key] for key in ("false_success", "false_failure")},
        "excluded_rows_by_reason": dict(reason_counts), "excluded_rows_by_category": dict(category_counts),
        "response_evidence": {"explicit_api_error_rows": category_counts["api_error"],
            "explicit_llm_parse_error_rows": category_counts["llm_parse_error"],
            "missing_or_empty_response_rows": category_counts["response_unavailable"],
            "invalid_jsonl_lines": category_counts["file_parse"],
            "unrecorded_api_or_parse_failures": None, "actual_original_api_call_count": None},
        "confirmation_needed_rows": len(confirmations), "original_input_hashes_unchanged": True,
        "offline_api_calls": 0,
        "notes": ["Counts are individual repeat/action judgments, not majority votes or API-call counts.",
            "total_result_rows counts nonempty input lines, including malformed lines; action counts cover processed rows only.",
            "Rows failing the stage-2 contract are wholly excluded; unknown action counts are not estimated.",
            "Missing responses do not identify API versus LLM parsing failures. Unrecorded failures are unknown.",
            "Reason-only mismatches are counted only for verified rule comparisons and never selected.",
            "Historical executed prompt/model settings remain unverified; counts describe only the supplied raw artifacts."]}
    manifest = {"schema_version": 1, "experiment_id": experiment_id, "baseline": baseline.provenance,
        "rule_step_policy": rule_step_policy,
        "input_hashes": [{"path": path, "sha256": digest} for path, digest in sorted(tracked.items())],
        "input_hashes_unchanged": True, "confirmation_needed": confirmations,
        "prompt_template": {"path": str(Path(__file__).resolve()),
                            "embedded_constant": "PROMPT_TEMPLATE",
                            "sha256": PROMPT_TEMPLATE_SHA256},
        "selection_definition": "type(engine_success) is bool and type(llm_success) is bool and engine_success != llm_success; after SourceResolver validation",
        "issue_policy": "exclude the whole unresolved/invalid raw row; preserve exact resolver error",
        "output_wrong_samples": len(wrong), "wrong_ids_sha256": fingerprint([x["wrong_id"] for x in wrong])}
    return SelectionResult(tuple(wrong), summary, manifest, tuple(issues))


def check_output_paths(output_dir, *, overwrite=False, protected_paths=()):
    folder = Path(output_dir).resolve()
    protected = {Path(p).resolve() for p in protected_paths}
    for name in OUTPUT_NAMES:
        target = folder / name
        if target.resolve() in protected:
            raise ResolutionError(f"Output would replace an input: {target}")
        if target.exists() and not overwrite:
            raise ResolutionError(f"Output exists; use --overwrite explicitly: {target}")
        if target.is_symlink():
            raise ResolutionError(f"Refusing a symlink output: {target}")


def write_selection(result: SelectionResult, output_dir, *, overwrite=False):
    protected = [item["path"] for item in result.manifest["input_hashes"]]
    protected.append(result.manifest["prompt_template"]["path"])
    check_output_paths(output_dir, overwrite=overwrite, protected_paths=protected)
    folder = Path(output_dir).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    contents = {
        "wrong_samples.jsonl": "".join(json_text(x) + "\n" for x in result.wrong_samples),
        "selection_summary.json": json_text(result.summary, pretty=True) + "\n",
        "selection_manifest.json": json_text(result.manifest, pretty=True) + "\n",
        "selection_issues.jsonl": "".join(json_text(x) + "\n" for x in result.issues)}
    with ExitStack() as stack:
        streams = {name: stack.enter_context((folder / name).open(
            "w" if overwrite else "x", encoding="utf-8", newline="\n")) for name in OUTPUT_NAMES}
        for name, text in contents.items():
            streams[name].write(text)


def select_main(argv=None):
    parser = argparse.ArgumentParser(description="Select valid Engine/LLM label disagreements")
    parser.add_argument("--results", nargs="+", type=Path, required=True)
    parser.add_argument("--experiment-id", required=True)
    parser.add_argument("--workspace", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--baseline-dir", type=Path, required=True)
    parser.add_argument("--version-document", type=Path)
    parser.add_argument("--rule-log-root", type=Path, action="append", default=[])
    parser.add_argument("--rule-step-policy", choices=["strict", "agent_evidence"], default="strict")
    parser.add_argument("--physics-file", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args(argv)
    try:
        if not args.validate_only and args.output_dir is None:
            raise ResolutionError("--output-dir is required unless --validate-only is used")
        if args.output_dir is not None and not args.validate_only:
            check_output_paths(args.output_dir, overwrite=args.overwrite,
                               protected_paths=[*args.results, *([args.physics_file] if args.physics_file else [])])
        baseline = load_baseline(args.workspace, code_dir=args.baseline_dir,
                                 version_document=args.version_document)
        result = select_errors(args.results, experiment_id=args.experiment_id, baseline=baseline,
            workspace=args.workspace, rule_log_roots=args.rule_log_root, physics_file=args.physics_file,
            limit=args.limit, rule_step_policy=args.rule_step_policy, progress=lambda n, total, wrong: print(
                f"Processed {n}/{total} raw rows; verified wrong actions: {wrong}", file=sys.stderr))
        if not args.validate_only:
            write_selection(result, args.output_dir, overwrite=args.overwrite)
        print(json_text({"validate_only": args.validate_only, "output_dir":
            str(args.output_dir.resolve()) if args.output_dir and not args.validate_only else None,
            "summary": result.summary}, pretty=True))
    except (ResolutionError, OSError) as error:
        print(f"Selection failed: {error}", file=sys.stderr)
        return 2
    return 0


# API request planning, transport and response parsing

@dataclass(frozen=True)
class ApiRequest:
    model: str
    provider: str
    body_json: str
    settings_json: str

    @property
    def body(self):
        return json.loads(self.body_json)

    @property
    def settings(self):
        return json.loads(self.settings_json)


@dataclass(frozen=True)
class ApiResponse:
    text: str | None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    returned_model: str | None = None
    request_id: str | None = None
    sdk_version: str | None = None

    def __post_init__(self):
        for value in (self.input_tokens, self.output_tokens, self.cached_input_tokens, self.cache_write_tokens):
            if value is not None and (type(value) is not int or value < 0):
                raise ResolutionError("Invalid SDK token usage; no numeric coercion")


class ApiFailure(RuntimeError):
    def __init__(self, code, message, *, retryable=False, retry_after=0.0):
        self.code, self.retryable, self.retry_after = code, retryable, retry_after
        super().__init__(message)


@lru_cache(maxsize=3)
def sdk_version(provider):
    package = {"openai": "openai", "anthropic": "anthropic", "gemini": "google-genai"}[provider]
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return None


def redact_error(value):
    text = str(value)
    for key, secret in os.environ.items():
        if secret and (key.endswith("_API_KEY") or key.endswith("_TOKEN")):
            text = text.replace(secret, "[REDACTED]")
    return re.sub(r'(?i)((?:api[_-]?key|authorization)\s*[=:]\s*["\x27]?(?:Bearer\s+)?)[^"\x27\s,&}]+',
                  r'\1[REDACTED]', text)


def provider_for(model):
    if model.startswith("gemini"):
        return "gemini"
    if model.startswith(("gpt", "o1", "o3", "o4")):
        return "openai"
    if model.startswith("claude"):
        return "anthropic"
    raise ResolutionError(f"Unsupported exact model ID: {model}")


def plan_request(model, prompt, original_effort, configuration):
    """Accept only exact model, generated prompt, effort and explicit settings."""
    if not isinstance(prompt, str) or not prompt:
        raise ResolutionError("Missing generated prompt")
    provider = provider_for(model)
    options = configuration.get("models", {}).get(model)
    if not isinstance(options, dict):
        raise ResolutionError(f"No explicit model configuration: {model}")
    allowed = {"provider", "temperature", "effort", "max_output_tokens", "parameters_verified",
               "verification_note", "json_mode", "pricing", "api_version"}
    if options.keys() - allowed or options.get("provider") != provider:
        raise ResolutionError("Unknown model settings or provider mismatch")
    pricing = options.get("pricing")
    if pricing is not None and (not isinstance(pricing, dict) or pricing.keys() - {
            "verified", "source", "as_of", "input_per_million", "output_per_million",
            "cached_input_per_million", "cache_write_per_million"}):
        raise ResolutionError("Unsupported pricing fields; credentials belong only in the environment")
    effort = options.get("effort", "inherit")
    effort = original_effort if effort == "inherit" else effort
    effort = None if effort == "default" else effort
    if effort not in (None, "low", "medium", "high"):
        raise ResolutionError("Unsupported explicit effort setting")
    temperature = options.get("temperature")
    if temperature is not None and (type(temperature) not in (int, float) or not math.isfinite(temperature)):
        raise ResolutionError("Invalid post-hoc temperature")
    if provider == "anthropic" and temperature is not None:
        raise ResolutionError("Nominated Anthropic adapter does not send temperature")
    maximum = options.get("max_output_tokens", 4096)
    if type(maximum) is not int or maximum < 1:
        raise ResolutionError("max_output_tokens must be a positive integer")
    mode = options.get("json_mode", "text" if provider == "anthropic" else "json")
    if mode not in (("text", "schema") if provider == "anthropic" else ("json", "schema") if provider == "gemini" else ("json",)):
        raise ResolutionError("Unsupported JSON mode for this adapter")
    api_version = options.get("api_version")
    if api_version is not None and (provider != "gemini" or api_version not in ("v1", "v1beta")):
        raise ResolutionError("Unsupported explicit API version for this provider")
    if provider == "gemini":
        cfg = {"response_mime_type": "application/json", "max_output_tokens": maximum}
        if mode == "schema":
            cfg["response_json_schema"] = {"type": "object",
                "properties": {"reason": {"type": "string"}},
                "required": ["reason"], "additionalProperties": False}
        if effort is not None:
            cfg["thinking_config"] = {"thinking_level": effort}
        if temperature is not None:
            cfg["temperature"] = temperature
        body = {"model": model, "contents": prompt, "config": cfg}
    else:
        body = {"model": model, "messages": [{"role": "user", "content": prompt}]}
        if provider == "openai":
            body.update(response_format={"type": "json_object"}, max_completion_tokens=maximum)
            if effort is not None:
                body["reasoning_effort"] = effort
            if temperature is not None:
                body["temperature"] = temperature
        else:
            body["max_tokens"] = maximum
            if effort is not None:
                body["output_config"] = {"effort": effort}
            if mode == "schema":
                body.setdefault("output_config", {})["format"] = {"type": "json_schema", "schema": {
                    "type": "object", "properties": {"reason": {"type": "string"}},
                    "required": ["reason"], "additionalProperties": False}}
    verified = (options.get("parameters_verified") is True
                and isinstance(options.get("verification_note"), str) and bool(options["verification_note"].strip()))
    settings = {"provider": provider, "requested_model": model, "effort": effort,
        "original_judge_effort": original_effort, "temperature": temperature,
        "temperature_policy": "omitted_provider_default_unverified" if temperature is None else "explicit_posthoc_setting",
        "max_output_tokens": maximum, "json_mode": mode, "parameters_verified": verified,
        "verification_note": options.get("verification_note"),
        "installed_sdk_version": sdk_version(provider), "sdk_retries": 0,
        "timeout_seconds": configuration.get("timeout_seconds", 120),
        "min_interval_seconds": configuration.get("min_interval_seconds", 0),
        "pricing": options.get("pricing")}
    if api_version is not None:
        settings["api_version"] = api_version
    for key in ("timeout_seconds", "min_interval_seconds"):
        if type(settings[key]) not in (int, float) or not math.isfinite(settings[key]) or settings[key] < 0:
            raise ResolutionError(f"Invalid {key}")
    if settings["timeout_seconds"] == 0:
        raise ResolutionError("timeout_seconds must be positive")
    return ApiRequest(model, provider, json_text(body), json_text(settings))


def cost_for(response, settings):
    pricing = settings.get("pricing")
    if not isinstance(pricing, dict) or pricing.get("verified") is not True or not pricing.get("source"):
        return None
    if response.input_tokens is None or response.output_tokens is None:
        return None
    rates = [pricing.get("input_per_million"), pricing.get("output_per_million")]
    if response.cached_input_tokens:
        rates.append(pricing.get("cached_input_per_million"))
    if response.cache_write_tokens:
        rates.append(pricing.get("cache_write_per_million"))
    if any(type(r) not in (int, float) or not math.isfinite(r) or r < 0 for r in rates):
        return None
    ordinary = response.input_tokens - response.cached_input_tokens - response.cache_write_tokens
    if ordinary < 0:
        return None
    value = ordinary * rates[0] + response.output_tokens * rates[1]
    value += response.cached_input_tokens * pricing.get("cached_input_per_million", 0)
    value += response.cache_write_tokens * pricing.get("cache_write_per_million", 0)
    return round(value / 1e6, 9)


def _definitions(code_dir):
    """Load nominated constructors, recorder/limiter and retry helpers verbatim."""
    base = Path(code_dir)
    namespace = {"os": os, "json": json, "re": re, "time": time, "threading": threading,
                 "random": random, "SimpleNamespace": SimpleNamespace,
                 "RATE_LIMIT_WAIT": 30.0}
    wanted = {"rejudge.py": {"_usage", "_OpenAIModel", "_AnthropicModel", "_GeminiThinkingModel",
                             "_Recorder", "_RateLimiter"},
              "llm_client.py": {"_GeminiModel", "DailyQuotaExceeded", "_is_daily_limit",
                                "_is_rate_limit", "_retry_delay"}}
    for filename, names in wanted.items():
        tree = ast.parse((base / filename).read_text(encoding="utf-8-sig"))
        nodes = [node for node in tree.body if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name in names]
        if {node.name for node in nodes} != names:
            raise ResolutionError("Nominated API definitions missing")
        exec(compile(ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[])), str(base / filename), "exec"), namespace)
    return namespace


def _check_parameters(method, kwargs):
    signature = inspect.signature(method)
    if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values()):
        if kwargs.keys() - signature.parameters.keys():
            raise ResolutionError("Installed SDK does not support the planned parameters")


class LiveAdapter:
    """One SDK attempt only; collector owns bounded retries and durable state."""
    def __init__(self, request, code_dir):
        if type(request) is not ApiRequest or not request.settings["parameters_verified"]:
            raise ResolutionError("Paid adapter requires a verified ApiRequest")
        try:
            from dotenv import load_dotenv
            load_dotenv(Path(code_dir) / ".env", override=False)
            self.ns = _definitions(code_dir)
            self.request = request
            settings = request.settings
            provider = request.provider
            if provider == "gemini":
                from google import genai
                from google.genai import types
                retry = types.HttpRetryOptions(attempts=1)
                http = types.HttpOptions(api_version=settings.get("api_version"),
                    timeout=int(settings["timeout_seconds"] * 1000), retry_options=retry)
                def make_model(model, temperature):
                    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options=http)
                    return self.ns["_GeminiModel"](client, model, temperature)
                self.ns["llm_client"] = SimpleNamespace(_make_model=make_model)
                self.model = self.ns["_GeminiThinkingModel"](request.model, settings["temperature"], settings["effort"])
                config = types.GenerateContentConfig(**request.body["config"])
                self.body = {**request.body, "config": config}
                self.method = self.model.inner.client.models.generate_content
            else:
                cls = self.ns["_OpenAIModel" if provider == "openai" else "_AnthropicModel"]
                self.model = cls(request.model, settings["temperature"], settings["effort"])
                self.model.client = self.model.client.with_options(max_retries=0, timeout=settings["timeout_seconds"])
                self.method = (self.model.client.chat.completions.create if provider == "openai"
                               else self.model.client.messages.create)
                self.body = request.body
            _check_parameters(self.method, self.body)
            self.limiter = self.ns["_RateLimiter"](min_interval=settings["min_interval_seconds"])
        except (ImportError, KeyError, TypeError, AttributeError) as error:
            raise ResolutionError(f"SDK/configuration unavailable: {type(error).__name__}") from error

    def send(self, request):
        if type(request) is not ApiRequest or request != self.request:
            raise ResolutionError("Transport accepts only its verified engine-free request")
        def generate_content(prompt):
            raw = self.method(**self.body)
            usage = getattr(raw, "usage", None)
            provider = request.provider
            if provider == "openai":
                text = raw.choices[0].message.content
                inp, out = getattr(usage, "prompt_tokens", None), getattr(usage, "completion_tokens", None)
                cached = getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", 0) or 0
                writes = 0
            elif provider == "anthropic":
                text = "".join(block.text for block in raw.content if getattr(block, "type", "") == "text")
                cached, writes = getattr(usage, "cache_read_input_tokens", 0) or 0, getattr(usage, "cache_creation_input_tokens", 0) or 0
                inp = getattr(usage, "input_tokens", None)
                inp = inp + cached + writes if inp is not None else None
                out = getattr(usage, "output_tokens", None)
            else:
                text = raw.text
                usage = getattr(raw, "usage_metadata", None)
                inp, out = getattr(usage, "prompt_token_count", None), getattr(usage, "candidates_token_count", None)
                out = out + (getattr(usage, "thoughts_token_count", 0) or 0) if out is not None else None
                cached, writes = getattr(usage, "cached_content_token_count", 0) or 0, 0
            response = ApiResponse(text, inp, out, cached, writes,
                getattr(raw, "model", None) or getattr(raw, "model_version", None),
                getattr(raw, "_request_id", None) or getattr(raw, "response_id", None), sdk_version(provider))
            return SimpleNamespace(text=text, response=response,
                usage_metadata=SimpleNamespace(prompt_token_count=inp, candidates_token_count=out))
        recorder = self.ns["_Recorder"](SimpleNamespace(generate_content=generate_content), self.limiter, max_retries=0)
        recorder.reset()
        try:
            return recorder.generate_content("").response
        except Exception as error:
            status = getattr(error, "status_code", None) or getattr(error, "code", None)
            daily = self.ns["_is_daily_limit"](error)
            rate = self.ns["_is_rate_limit"](error)
            retryable = not daily and (status in (408, 429, 500, 502, 503, 504)
                or type(error).__name__ in ("APIConnectionError", "APITimeoutError", "TimeoutError", "ConnectionError"))
            delay = self.ns["_retry_delay"](error) if rate and not daily else 0.0
            raise ApiFailure(str(status or type(error).__name__), redact_error(error),
                             retryable=retryable, retry_after=delay) from error


class ResponseParseError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def parse_reason(raw_response):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ResponseParseError("duplicate_key", f"Duplicate response field: {key}")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ResponseParseError("invalid_json", f"Non-JSON constant: {value}")

    if not isinstance(raw_response, str):
        raise ResponseParseError("invalid_response_type", "Response text must be a string")
    try:
        parsed = json.loads(raw_response, object_pairs_hook=pairs, parse_constant=invalid_constant)
    except json.JSONDecodeError as error:
        raise ResponseParseError("invalid_json", "Response is not a single JSON document") from error
    if not isinstance(parsed, dict) or set(parsed) != {"reason"}:
        raise ResponseParseError("unexpected_fields", "Response must contain only reason")
    if not isinstance(parsed["reason"], str):
        raise ResponseParseError("invalid_reason_type", "reason must be a string")
    if not parsed["reason"].strip():
        raise ResponseParseError("empty_reason", "reason must not be empty")
    return parsed["reason"]  # preserve the original string, including whitespace


# Durable results and attempt journal

class CollectionConflict(ResolutionError):
    pass


def atomic_jsonl(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise CollectionConflict("Refusing symlink output")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                dir=path.parent, prefix=".posthoc-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            for row in rows:
                stream.write(json_text(row) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists() and temporary.parent.resolve() == path.parent.resolve():
            temporary.unlink()


def atomic_json(path, data):
    atomic_jsonl(path, [data])


@contextmanager
def output_lock(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if stream.seek(0, 2) == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise CollectionConflict("Another collector holds the output lock") from error
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _load_lines(path):
    if not path.exists():
        return []
    data = path.read_bytes()
    if data and not data.endswith(b"\n"):
        raise CollectionConflict(f"Incomplete/torn result journal; manual review required: {path}")
    try:
        return [json.loads(line) for line in data.decode("utf-8").splitlines() if line.strip()]
    except (ValueError, UnicodeError) as error:
        raise CollectionConflict(f"Malformed existing collection output: {path}") from error


class ResultStore:
    def __init__(self, path, run_metadata):
        self.path = Path(path)
        self.journal = self.path.with_suffix(".attempts.jsonl")
        self.meta_path = self.path.with_suffix(".run.json")
        if self.meta_path.exists():
            previous = json.loads(self.meta_path.read_text(encoding="utf-8"))
            if previous != run_metadata:
                raise CollectionConflict("Collection configuration/input/baseline differs from the previous run")
        elif self.path.exists() or self.journal.exists():
            raise CollectionConflict("Existing results lack collection configuration metadata")
        else:
            atomic_json(self.meta_path, run_metadata)
        canonical = _load_lines(self.path)
        self.rows = {}
        for row in canonical:
            if row["wrong_id"] in self.rows:
                raise CollectionConflict("Duplicate wrong_id in canonical results")
            self.rows[row["wrong_id"]] = row
        self.pending, self.numbers = {}, {}
        # Completed journal records recover a result written before an atomic
        # canonical replacement. A started-only attempt is never auto-replayed.
        for event in _load_lines(self.journal):
            key = event["wrong_id"]
            self.numbers[key] = max(self.numbers.get(key, 0), event.get("attempt", 0))
            if event["event"] == "started":
                self.pending[key] = event
            elif event["event"] == "result":
                self.rows[key] = event["record"]
                self.pending.pop(key, None)
            else:
                raise CollectionConflict("Unexpected collection journal event")

    def _append(self, event):
        with self.journal.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json_text(event) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def start(self, key, signature):
        number = self.numbers.get(key, 0) + 1
        event = {"event": "started", "wrong_id": key, "collection_signature": signature, "attempt": number}
        self._append(event)
        self.pending[key], self.numbers[key] = event, number
        return number

    def save(self, record, *, attempt=0):
        key = record["wrong_id"]
        self._append({"event": "result", "wrong_id": key, "attempt": attempt, "record": record})
        self.rows[key] = record
        self.pending.pop(key, None)
        atomic_jsonl(self.path, self.rows.values())

    def recover(self):
        if self.rows:
            atomic_jsonl(self.path, self.rows.values())


# Reason collection and resume

COLLECTED = {"success", "collected_needs_review"}
FAILURES = {"api_error", "parse_error", "configuration_error"}


def load_config(path):
    path = Path(path).resolve()
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    allowed = {"schema_version", "workspace", "baseline_dir", "version_document", "models",
        "timeout_seconds", "min_interval_seconds", "confirmed_inputs", "baseline_review", "require_verified_baseline", "wrong_ids"}
    if not isinstance(data, dict) or data.keys() - allowed or data.get("schema_version") != 1:
        raise ResolutionError("Unsupported collection configuration")
    for key in ("workspace", "baseline_dir"):
        if not isinstance(data.get(key), str):
            raise ResolutionError(f"Missing configuration {key}")
    if not isinstance(data.get("models"), dict):
        raise ResolutionError("Missing model configurations")
    if type(data.get("require_verified_baseline", False)) is not bool:
        raise ResolutionError("require_verified_baseline must be boolean")
    return data, path.parent


class InputVerifier:
    def __init__(self, baseline, workspace):
        self.baseline, self.workspace = baseline, Path(workspace)
        self.hashes, self.indexes, self.resolved, self.resolvers = {}, {}, {}, {}

    def check_file(self, path, expected):
        path = Path(path).resolve()
        if path not in self.hashes:
            self.hashes[path] = sha256_file(path)
        if self.hashes[path] != expected:
            raise ResolutionError(f"Source file hash mismatch: {path}")

    def verify(self, row):
        public = PublicJudgeInput(**row["public_input"])
        _, actions, label = validate_public_input(public)
        provenance = row["provenance"]
        if provenance["baseline"]["baseline_id"] != self.baseline.provenance["baseline_id"]:
            raise ResolutionError("Selected baseline hash differs from selection baseline")
        if provenance["baseline"]["files"] != self.baseline.provenance["files"]:
            raise ResolutionError("Baseline file provenance differs")
        for item in self.baseline.provenance["files"]:
            self.check_file(self.workspace / item["path"], item["sha256"])
        source = provenance["result"]
        self.check_file(source["path"], source["sha256"])
        path = Path(source["path"]).resolve()
        if path not in self.indexes:
            self.indexes[path] = index_result_file(path)
        key = (path, source["line_number"])
        if key not in self.resolved:
            original = load_result_record(path, source["line_number"], row["experiment_id"], index=self.indexes[path])
            if fingerprint(original.row) != source["row_sha256"]:
                raise ResolutionError("Original result row hash mismatch")
            paths = provenance["sources"]
            if not isinstance(paths, list) or not paths:
                raise ResolutionError("Missing verified source paths")
            for item in paths:
                self.check_file(item["path"], item["sha256"])
            roots = tuple(sorted({Path(item["path"]).parent for item in paths})) if public.task == "rule" else ()
            physics_file = paths[0]["path"] if public.task != "rule" else None
            policy = provenance["validation"].get("rule_step_policy", "strict")
            resolver_key = (roots, physics_file, policy)
            if resolver_key not in self.resolvers:
                self.resolvers[resolver_key] = SourceResolver(self.baseline, rule_log_roots=roots, physics_file=physics_file,
                    rule_step_policy=policy, cache_sources=True)
            resolver = self.resolvers[resolver_key]
            self.resolved[key] = (original, resolver.resolve(original))
        original, resolved = self.resolved[key]
        index = row["action_index"]
        if type(index) is not int or not 0 <= index < len(resolved.public_inputs):
            raise ResolutionError("Invalid selected action index")
        if asdict(resolved.public_inputs[index]) != row["public_input"]:
            raise ResolutionError("Public input differs from resolved original input")
        audit = resolved.audit
        identity = audit["actions"][index]
        if identity["request_id"] != row["wrong_id"] or identity["action_key"] != row["action_id"]:
            raise ResolutionError("wrong_id/action identity mismatch")
        for field in ("sample_id", "state_id", "scene_id", "judge_model", "repeat"):
            if row.get(field) != original.row.get(field):
                raise ResolutionError(f"Original identity mismatch: {field}")
        if row["task_type"] != public.task or row["action_index"] != public.target_action_index:
            raise ResolutionError("Task/action contract mismatch")
        engine = original.row["validate"][index]["success"]
        llm = identity["stored_llm_success"]
        analysis = row["analysis"]
        if (type(analysis["engine_label"]) is not bool or type(analysis["llm_label"]) is not bool
                or analysis["engine_label"] != engine or analysis["llm_label"] != llm or engine == llm):
            raise ResolutionError("Local analysis labels disagree with original judgments")
        if analysis["error_direction"] != ("false_success" if llm else "false_failure"):
            raise ResolutionError("Local error direction mismatch")
        prompt = build_prompt(public, self.baseline)  # only this contract enters the renderer
        if sha256_text(prompt) != provenance["prompt_sha256"]:
            raise ResolutionError("Reconstructed prompt hash differs from selection")
        confirmation = (audit["validation"].get("confirmation_needed")
                        or provenance["validation"].get("confirmation_needed"))
        return public, prompt, confirmation, audit

    def finish(self):
        for resolver in self.resolvers.values():
            resolver.verify_source_snapshots()
        for path, expected in self.hashes.items():
            if sha256_file(path) != expected:
                raise ResolutionError(f"Input changed during collection: {path}")


def _review_matches(review, baseline_hash, prompt_hash=None):
    return (isinstance(review, dict) and review.get("baseline_hash") == baseline_hash
            and isinstance(review.get("evidence"), str) and bool(review["evidence"].strip())
            and (prompt_hash is None or review.get("prompt_hash") == prompt_hash))


def _read_samples(path):
    rows, seen = [], set()
    for number, line in enumerate(Path(path).read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        key = row.get("wrong_id") if isinstance(row, dict) else None
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key) or key in seen:
            raise ResolutionError(f"Missing/duplicate/invalid wrong_id at input line {number}")
        seen.add(key)
        rows.append(row)
    return rows


def _record(row, signature, prompt_hash, baseline_hash, version, request, mode, status):
    keys = ("wrong_id", "sample_id", "scene_id", "state_id", "action_id", "judge_model",
            "repeat", "task_group", "task_type", "experiment_id")
    result = {key: row.get(key) for key in keys}
    result.update({"engine_label": row.get("analysis", {}).get("engine_label"),
        "llm_label": row.get("analysis", {}).get("llm_label"),
        "error_direction": row.get("analysis", {}).get("error_direction"),
        "reason": None, "raw_response": None, "reason_status": status, "reason_consistency": None,
        "reason_kind": "retrospective_explanation", "is_mock": False,
        "collection_signature": signature, "prompt_version": version, "prompt_hash": prompt_hash,
        "baseline_hash": baseline_hash, "api_model_requested": request.model if request else row.get("judge_model"),
        "api_model_returned": None, "api_settings": request.settings if request else None,
        "original_temperature": None, "original_model_snapshot": None,
        "input_tokens": None, "output_tokens": None, "cost_usd": None,
        "latency_ms": 0.0, "retries": 0, "attempt": 0,
        "error_code": None, "error_message": None, "historical_reproduction_verified": False,
        "confirmation_needed": row.get("provenance", {}).get("validation", {}).get("confirmation_needed")})
    return result


def _aggregate_usage(current, previous):
    """Keep known subtotals, but never present incomplete usage as a total."""
    old = previous.get("usage_totals", {}) if previous else {}
    usage = {key: current[key] for key in ("input_tokens", "output_tokens", "cost_usd")}
    totals = {"attempts": old.get("attempts", 0) + 1}
    for key in usage:
        known = old.get("known_" + key, 0) + (usage[key] if usage[key] is not None else 0)
        complete = old.get(key + "_complete", True) and usage[key] is not None
        totals["known_" + key], totals[key + "_complete"] = known, complete
        current[key] = known if complete else None
    current["attempt_usage"], current["usage_totals"] = usage, totals
    current["total_latency_ms"] = round((previous or {}).get("total_latency_ms", 0) + current["latency_ms"], 3)


def run_collection(input_path, output_path, configuration, config_dir, *, execute=False,
                   limit=None, max_retries=1, retry_failed=False, retry_interrupted=False,
                   wrong_ids=None):
    if type(max_retries) is not int or not 0 <= max_retries <= 10:
        raise ResolutionError("max_retries must be between 0 and 10")
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ResolutionError("limit must be positive")
    mode = "execute" if execute else "dry_run"
    input_path, output_path = Path(input_path).resolve(), Path(output_path).resolve()
    if output_path.suffix != ".jsonl":
        raise ResolutionError("Collection output must have .jsonl suffix")
    config_dir = Path(config_dir).resolve()
    workspace = (config_dir / configuration["workspace"]).resolve()
    code_dir = (config_dir / configuration["baseline_dir"]).resolve()
    document = configuration.get("version_document")
    baseline = load_baseline(workspace, code_dir=code_dir,
                             version_document=config_dir / document if document else None)
    verifier = InputVerifier(baseline, workspace)
    input_hash = sha256_file(input_path)
    rows = _read_samples(input_path)
    configured_ids = configuration.get("wrong_ids")
    if configured_ids is not None:
        if (not isinstance(configured_ids, list) or not configured_ids
                or any(not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key) for key in configured_ids)
                or len(configured_ids) != len(set(configured_ids))):
            raise ResolutionError("Configuration wrong_ids must be unique nonempty SHA256 IDs")
        if wrong_ids and set(wrong_ids) - set(configured_ids):
            raise ResolutionError("Requested wrong_id is outside the configured retry scope")
        wrong_ids = wrong_ids or configured_ids
    if wrong_ids:
        requested = set(wrong_ids)
        if requested - {row["wrong_id"] for row in rows}:
            raise ResolutionError("Requested wrong_id not found in input")
        rows = [row for row in rows if row["wrong_id"] in requested]
    rows = rows[:limit] if limit else rows
    version = "posthoc-reason-v1:" + PROMPT_TEMPLATE_SHA256
    baseline_hash = baseline.provenance["baseline_id"]
    run_meta = {"schema_version": 1, "mode": mode, "input_sha256": input_hash,
        "baseline_hash": baseline_hash, "prompt_version": version,
        "configuration_hash": fingerprint(configuration), "max_retries": max_retries,
        "implementation_hashes": {"run.py": sha256_file(Path(__file__))}}
    protected = {input_path, Path(__file__).resolve(), *((workspace / f["path"]).resolve() for f in baseline.provenance["files"])}
    suffixes = (".jsonl", ".attempts.jsonl", ".run.json", ".lock", ".dry_run_requests.jsonl", ".summary.json", ".conflicts.json")
    for suffix in suffixes:
        path = output_path if suffix == ".jsonl" else output_path.with_suffix(suffix)
        if path.resolve() in protected or path.is_symlink():
            raise ResolutionError("Collection output overlaps an input or is a symlink")
    counts, blocked, previews, conflicts = Counter(), [], [], []
    prepared = []
    for row in rows:
        request, prompt_hash, confirmation = None, None, None
        try:
            public, prompt, confirmation, audit = verifier.verify(row)
            prompt_hash = sha256_text(prompt)
            request = plan_request(row["judge_model"], prompt, audit["original_judge_effort"], configuration)
            reviewed = _review_matches(configuration.get("confirmed_inputs", {}).get(row["wrong_id"]), baseline_hash, prompt_hash)
            blockers = []
            if confirmation and not reviewed:
                blockers.append("blocked_confirmation")
            if configuration.get("require_verified_baseline", False) and not _review_matches(configuration.get("baseline_review"), baseline_hash):
                blockers.append("blocked_baseline")
            if not request.settings["parameters_verified"]:
                blockers.append("blocked_configuration")
            status = blockers[0] if blockers else "ready"
            notes = {"blocked_confirmation": confirmation,
                "blocked_baseline": "Executed judgment code/prompt version has not been verified",
                "blocked_configuration": "Model ID/parameters require explicit verification"}
            note = notes.get(status)
            signature = fingerprint({**run_meta, "wrong_id": row["wrong_id"], "prompt_hash": prompt_hash,
                "api_settings": request.settings, "request_body_hash": fingerprint(request.body),
                "public_input_hash": fingerprint(asdict(public))})
            previews.append({"wrong_id": row["wrong_id"], "task_type": public.task,
                "judge_model": row["judge_model"], "readiness_blockers": blockers,
                "reason_status": status, "confirmation_needed": confirmation,
                "prompt_hash": prompt_hash, "baseline_hash": baseline_hash, "prompt_version": version,
                "api_settings": request.settings,
                "request": {"provider": request.provider, "body": request.body}})
        except (ResolutionError, TypeError, ValueError, KeyError, IndexError) as error:
            status, note = "input_error", redact_error(error)
            signature = fingerprint({**run_meta, "wrong_id": row["wrong_id"], "invalid_input": fingerprint(row)})
            previews.append({"wrong_id": row["wrong_id"], "judge_model": row.get("judge_model"),
                "readiness_blockers": [status], "reason_status": status, "error_message": note, "request": None})
        base_record = _record(row, signature, prompt_hash, baseline_hash, version, request, mode, status)
        base_record["request_body_hash"] = fingerprint(request.body) if request else None
        base_record["implementation_hashes"] = run_meta["implementation_hashes"]
        base_record["confirmation_needed"] = confirmation or base_record["confirmation_needed"]
        if note:
            base_record.update(error_code=status, error_message=note)
        prepared.append((row, request, base_record))
        if status != "ready":
            blocked.append({"wrong_id": row["wrong_id"], "task_type": row.get("task_type"), "status": status, "message": note})
        counts["input_valid" if status != "input_error" else "input_invalid"] += 1
    verifier.finish()
    if sha256_file(input_path) != input_hash:
        raise ResolutionError("Wrong-sample input changed")
    protected.update(verifier.hashes)
    for suffix in suffixes:
        path = output_path if suffix == ".jsonl" else output_path.with_suffix(suffix)
        if path.resolve() in protected or path.is_symlink():
            raise ResolutionError("Collection output overlaps a verified original source")

    if mode == "dry_run":
        # Deliberately do not create a ResultStore or initialize any SDK.
        atomic_jsonl(output_path.with_suffix(".dry_run_requests.jsonl"), previews)
        for _, _, record in prepared:
            counts[record["reason_status"]] += 1
    else:
        with output_lock(output_path.with_suffix(".lock")):
            try:
                store = ResultStore(output_path, run_meta)
            except CollectionConflict as error:
                atomic_json(output_path.with_suffix(".conflicts.json"), {"error": str(error), "requested_run": run_meta})
                raise
            # Preflight every existing item before making any calls.
            for _, _, record in prepared:
                previous = store.pending.get(record["wrong_id"]) or store.rows.get(record["wrong_id"])
                if previous and previous["collection_signature"] != record["collection_signature"]:
                    conflicts.append({"wrong_id": record["wrong_id"], "error": "prompt/settings/input signature conflict"})
            if conflicts:
                atomic_json(output_path.with_suffix(".conflicts.json"), conflicts)
                raise CollectionConflict("Existing wrong_id has a different prompt/settings signature")
            store.recover()
            live_limiters = {}
            for row, request, record in prepared:
                key = row["wrong_id"]
                previous = store.rows.get(key)
                if key in store.pending and not (previous and previous["reason_status"] == "interrupted_unknown"
                        and previous["attempt"] == store.pending[key]["attempt"]):
                    unknown = dict(record, reason_status="interrupted_unknown",
                        attempt=store.pending[key]["attempt"], retries=store.pending[key]["attempt"] - 1,
                        error_code="call_completion_unknown",
                        error_message="Previous call may have completed; usage and response are unknown")
                    _aggregate_usage(unknown, previous)
                    # Preserve the pending journal entry; this is a canonical
                    # warning, not an event claiming the attempt completed.
                    store.rows[key] = unknown
                    store.recover()
                    previous = unknown
                if key in store.pending and not retry_interrupted:
                    counts["interrupted_unknown"] += 1
                    blocked.append({"wrong_id": key, "status": "interrupted_unknown", "message": "Previous call may have completed; not automatically replayed"})
                    continue
                if previous and previous["reason_status"] in COLLECTED and key not in store.pending:
                    counts["skipped_collected"] += 1
                    continue
                if previous and previous["reason_status"] in FAILURES and not retry_failed and key not in store.pending:
                    counts["skipped_failed"] += 1
                    continue
                if record["reason_status"] != "ready":
                    store.save(record)
                    counts[record["reason_status"]] += 1
                    continue
                try:
                    adapter = LiveAdapter(request, code_dir)
                    adapter.limiter = live_limiters.setdefault(request.model, adapter.limiter)
                except Exception as error:
                    record.update(reason_status="configuration_error", error_code=type(error).__name__, error_message=redact_error(error))
                    store.save(record)
                    counts["configuration_error"] += 1
                    continue
                for retry in range(max_retries + 1):
                    attempt = store.start(key, record["collection_signature"])
                    t0 = time.perf_counter()
                    current = dict(record, attempt=attempt, retries=attempt - 1)
                    response = None
                    try:
                        response = adapter.send(request)  # ApiRequest only, never a wrong row
                        current.update(raw_response=response.text, input_tokens=response.input_tokens,
                            output_tokens=response.output_tokens, cost_usd=cost_for(response, request.settings),
                            api_model_returned=response.returned_model,
                            provider_request_id=response.request_id, sdk_version=response.sdk_version)
                        current["reason"] = parse_reason(response.text)
                        reviewed = _review_matches(configuration.get("baseline_review"), baseline_hash)
                        status = "success" if reviewed else "collected_needs_review"
                        current["reason_status"] = status
                        current["historical_reproduction_verified"] = False
                    except ResponseParseError as error:
                        current.update(reason_status="parse_error", error_code=error.code, error_message=str(error))
                    except Exception as error:
                        current.update(reason_status="api_error", error_code=getattr(error, "code", type(error).__name__), error_message=redact_error(error))
                        current["retryable"] = isinstance(error, ApiFailure) and error.retryable
                        delay = error.retry_after if isinstance(error, ApiFailure) else 0.0
                    current["latency_ms"] = round((time.perf_counter() - t0) * 1000, 3)
                    _aggregate_usage(current, store.rows.get(key))
                    store.save(current, attempt=attempt)  # flush result before retry/next item
                    counts["api_attempts"] += 1
                    if current["reason_status"] == "api_error" and current.get("retryable") and retry < max_retries:
                        time.sleep(max(delay, min(2 ** retry, 30)))
                        continue
                    counts[current["reason_status"]] += 1
                    break
    verifier.finish()
    if sha256_file(input_path) != input_hash:
        raise ResolutionError("Wrong-sample input changed")
    summary = {"schema_version": 1, "mode": mode, "input_sha256": input_hash,
        "selected_items": len(rows), "counts": dict(counts), "blocked_items": blocked,
        "paid_api_calls": counts["api_attempts"], "source_files_verified": len(verifier.hashes),
        "original_inputs_unchanged": True, "input_dataset": "from_input_experiment_id_not_assumed_main_collection",
        "experiment_ids": sorted({row["experiment_id"] for row in rows if isinstance(row.get("experiment_id"), str)}),
        "selected_by_task": dict(Counter(row.get("task_type", "unknown") for row in rows)),
        "blocked_by_task_and_status": dict(Counter(f"{item.get('task_type', 'unknown')}:{item['status']}" for item in blocked)),
        "readiness_blocker_counts": dict(Counter(reason for p in previews for reason in p["readiness_blockers"])),
        "readiness_by_model": {model: {"planned": sum(p.get("judge_model") == model for p in previews),
            "ready": sum(p.get("judge_model") == model and p["reason_status"] == "ready" for p in previews),
            "blockers": dict(Counter(reason for p in previews if p.get("judge_model") == model for reason in p["readiness_blockers"]))}
            for model in sorted({r["judge_model"] for r in rows if isinstance(r.get("judge_model"), str)})},
        "reason_interpretation": "retrospective explanation, not original hidden reasoning",
        "preview_file": str(output_path.with_suffix(".dry_run_requests.jsonl")) if mode == "dry_run" else None}
    atomic_json(output_path.with_suffix(".summary.json"), summary)
    return summary


def collect_main(argv=None):
    parser = argparse.ArgumentParser(description="Collect post-hoc reasons; default dry-run, paid calls require --execute")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=Path(__file__).resolve().parent / "config/collection_config.s3_main.json")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true")
    modes.add_argument("--execute", action="store_true")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--max-retries", type=int, default=1)
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--retry-interrupted", action="store_true")
    parser.add_argument("--wrong-id", action="append")
    args = parser.parse_args(argv)
    try:
        if args.config.resolve() in {args.output.resolve(), *(args.output.with_suffix(s).resolve()
                for s in (".run.json", ".summary.json", ".conflicts.json"))}:
            raise ResolutionError("Collection output overlaps its configuration")
        config, folder = load_config(args.config)
        summary = run_collection(args.input, args.output, config, folder, execute=args.execute,
            limit=args.limit, max_retries=args.max_retries,
            retry_failed=args.retry_failed, retry_interrupted=args.retry_interrupted, wrong_ids=args.wrong_id)
        print(json_text(summary, pretty=True))
    except (ResolutionError, OSError, ValueError) as error:
        print(f"Collection stopped: {redact_error(error)}", file=sys.stderr)
        return 2
    return 0


# Command-line entry point

def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="Select valid errors and collect post-hoc reasons")
    parser.add_argument("command", choices=["select", "dry-run", "collect"])
    if not arguments or arguments[0] in ("-h", "--help"):
        parser.print_help()
        return 0
    command, rest = arguments[0], arguments[1:]
    if command == "select":
        return select_main(rest)
    if command == "dry-run":
        if "--execute" in rest:
            parser.error("dry-run forbids --execute")
        return collect_main(["--dry-run", *rest])
    if command == "collect":
        return collect_main(rest)
    parser.error("Unknown command: " + command)


if __name__ == "__main__":
    raise SystemExit(main())
