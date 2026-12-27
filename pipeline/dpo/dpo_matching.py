"""Offline DPO pairing for the inspected S3 schemas. Standard library only.

No judge/engine modules are imported. Repeated results supply provenance and
frozen validate evidence only; LLM preferences use existing majority fields.
"""
import argparse
import csv
import hashlib
import io
import json
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

MODELS = ('claude-sonnet-5-5', 'gpt-5.6-terra',
          'gemini-3.1-pro-preview', 'gemini-3.1-flash-lite')
GROUPS = ('계산형', '충돌형', '규칙형')
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def boolean(value):
    if type(value) is not bool:
        raise ValueError(f'JSON boolean required, got {value!r}')
    return value


def state_id(observation):
    # Exact algorithm in archived rejudge.py (including default JSON spaces).
    text = json.dumps(observation, sort_keys=True, ensure_ascii=False)
    return 's_' + hashlib.sha1(text.encode('utf-8')).hexdigest()[:12]


def observation_from_prompt(prompt):
    start, end = '[현재 상태 (Observation JSON)]', '[선택 가능한 행동 목록]'
    if not isinstance(prompt, str) or start not in prompt or end not in prompt:
        return None
    return json.loads(prompt.split(start, 1)[1].split(end, 1)[0].strip())


class Inputs:
    def __init__(self, root):
        self.root = root
        self.hashes = {}
        self.cache = {}

    def read(self, path):
        path = Path(path).resolve()
        if path not in self.cache:
            raw = path.read_bytes()
            self.hashes[path] = hashlib.sha256(raw).hexdigest()
            self.cache[path] = raw
        return self.cache[path]

    def ref(self, path, **extra):
        path = Path(path).resolve()
        self.read(path)
        return {'file': path.relative_to(self.root).as_posix(), **extra}

    def rows(self, path):
        return [(n, json.loads(line)) for n, line in
                enumerate(self.read(path).decode('utf-8-sig').splitlines(), 1) if line.strip()]

    def verify(self):
        for path, expected in self.hashes.items():
            if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError(f'Input changed during execution: {path}')

    def manifest(self):
        return [{'path': p.relative_to(self.root).as_posix(), 'sha256': h}
                for p, h in sorted(self.hashes.items())]


def actions_by_key(items):
    if not isinstance(items, list) or not items:
        raise ValueError('Nonempty candidate list required')
    result = {}
    for index, item in enumerate(items):
        key = canonical(item['action'])
        if key in result:
            raise ValueError('Ambiguous duplicate candidate action')
        boolean(item['success'])
        result[key] = (index, item)
    return result


def engine_signature(items):
    return {k: (v['success'], v.get('fail_reason'))
            for k, (_, v) in actions_by_key(items).items()}


@dataclass(frozen=True)
class Candidate:
    uid: str
    context: tuple
    subtype: str
    action: object
    engine: object
    reason: object
    source: dict


def physical_candidates(rows, path, inputs):
    candidates, contexts, filtered = [], {}, 0
    seen = set()
    for number, row in rows:
        eng = row['engine_result']
        if any(owner.get('filter_passed', True) is not True for owner in (row, eng)):
            filtered += 1
            continue
        success = boolean(eng['is_success'])
        sid, uid = row['scene_id'], row['sample_id']
        subtype = {'st': '쌓기', 'dy': '굴리기', 'dm': '도미노'}[sid.split('_')[0]]
        group = '계산형' if sid.startswith('st_') else '충돌형'
        key = (group, sid)
        obs = {'scene_id': sid, 'scene': row['scene']}
        if key in contexts and canonical(contexts[key]['observation']) != canonical(obs):
            raise ValueError(f'Physical scene differs within scene_id: {sid}')
        if uid in seen:
            raise ValueError(f'Duplicate sample_id: {uid}')
        seen.add(uid)
        contexts.setdefault(key, {'observation': obs, 'subtype': subtype, 'level': None})
        candidates.append(Candidate(uid, key, subtype, row['action'], success,
                                    eng.get('fail_reason'), inputs.ref(path, line=number)))
    return candidates, contexts, filtered


class RuleSources:
    def __init__(self, root, roots, inputs):
        self.inputs = inputs
        self.paths = defaultdict(list)
        for directory in roots:
            for path in sorted((root / directory).rglob('log_*.json')):
                if 'dummy' not in path.name.lower():
                    self.paths[path.name].append(path)

    def resolve(self, row):
        ref = row['source_log']
        matches = []
        for path in self.paths.get(ref['file'], []):
            log = json.loads(self.inputs.read(path).decode('utf-8-sig'))
            if log.get('episode_id') != ref.get('episode_id'):
                continue
            for index, step in enumerate(log.get('steps', [])):
                if step.get('actor') != 'agent' or step.get('step') != ref['step']:
                    continue
                obs = observation_from_prompt(step.get('prompt'))
                if obs is None or state_id(obs) != row['state_id']:
                    continue
                if engine_signature(step['validate']) != engine_signature(row['validate']):
                    continue
                matches.append((obs, step, self.inputs.ref(path, step=ref['step'],
                                step_array_index=index, episode_id=log['episode_id'])))
        if not matches:
            raise ValueError(f'Cannot resolve original state: {row["state_id"]} {ref}')
        if len({canonical(m[0]) for m in matches}) != 1:
            raise ValueError(f'Ambiguous observation: {row["state_id"]}')
        # Identical copies are recorded, never counted as extra observations.
        return matches[0][0], matches[0][1], [m[2] for m in matches]


def rule_candidates(row, ref, context):
    key = ('규칙형', row['state_id'])
    result = []
    for _, item in actions_by_key(row['validate']).values():
        uid = row['state_id'] + ':' + digest(item['action'])
        result.append(Candidate(uid, key, '규칙형', item['action'],
                                boolean(item['success']), item.get('fail_reason'),
                                {**ref, 'action_key': canonical(item['action'])}))
    return result


def eligible_failure(candidate, label, config):
    # Failure reasons are metadata only, for every task and label source.
    return label[0] is False


def paired_ids(candidates, labels, config):
    if config['pairing_policy'] != 'all_success_x_failure':
        raise ValueError('Unsupported pairing policy')
    grouped = defaultdict(list)
    for candidate in candidates:
        grouped[candidate.context].append(candidate)
    pairs = []
    for key, items in sorted(grouped.items()):
        chosen = sorted((c for c in items if labels.get(c.uid, (None,))[0] is True), key=lambda c: c.uid)
        rejected = sorted((c for c in items if c.uid in labels and
                           eligible_failure(c, labels[c.uid], config)), key=lambda c: c.uid)
        for a in chosen:
            for b in rejected:
                if a.uid == b.uid or canonical(a.action) == canonical(b.action):
                    raise ValueError(f'Identical preferred/rejected action: {key}')
                pairs.append((a.uid, b.uid))
    if len(pairs) != len(set(pairs)):
        raise ValueError('Duplicate pairs')
    return pairs


def classify(chosen_engine, rejected_engine):
    if type(chosen_engine) is not bool or type(rejected_engine) is not bool:
        return 'missing_engine_label'
    return {(True, False): 'correct', (False, True): 'reversed',
            (True, True): 'both_success', (False, False): 'both_failure'}[(chosen_engine, rejected_engine)]


def pretests(root, config, inputs):
    results = {}
    path = root / config['physics_test_input']
    if not path.exists():
        raise FileNotFoundError(f'Physical pretest file missing: {path}')
    rows = inputs.rows(path)
    selected = rows[:config['physics_test_limit']]
    if len(selected) != 10:
        raise ValueError('Physical pretest requires 10 existing samples')
    candidates, contexts, filtered = physical_candidates(selected, path, inputs)
    labels = {c.uid: (c.engine, c.reason, c.source) for c in candidates}
    pairs = paired_ids(candidates, labels, config)
    expected = sum(sum(c.engine is True for c in candidates if c.context == key) *
                   sum(c.engine is False for c in candidates if c.context == key) for key in contexts)
    assert len(pairs) == expected
    byid = {c.uid: c for c in candidates}
    assert all(byid[a].context == byid[b].context and byid[a].engine is True
               and byid[b].engine is False for a, b in pairs)
    results['physical_10'] = {'file': inputs.ref(path)['file'], 'available_rows': len(rows),
        'selection': 'first 10 physical rows, original order, unmodified',
        'selected_sample_ids': [r['sample_id'] for _, r in selected],
        'samples': len(candidates), 'scenes': len(contexts), 'filtered': filtered,
        'expected_pairs': expected, 'actual_pairs': len(pairs), 'passed': True,
        'note': 'Dedicated 10-row file absent; first 10 of documented 12-row sample used.'}
    path = root / config['rule_test_input']
    if not path.exists():
        raise FileNotFoundError(f'October rule pretest file missing: {path}')
    states, duplicates, expected, total = {}, 0, 0, 0
    for number, row in inputs.rows(path):
        sid = row['state_id']
        if sid in states:
            assert engine_signature(states[sid]['validate']) == engine_signature(row['validate'])
            duplicates += 1
            continue
        states[sid] = row
        candidates = rule_candidates(row, inputs.ref(path, line=number), None)
        labels = {c.uid: (c.engine, c.reason, c.source) for c in candidates}
        pairs = paired_ids(candidates, labels, config)
        npos = sum(c.engine is True for c in candidates)
        nneg = sum(eligible_failure(c, labels[c.uid], config) for c in candidates)
        assert len(pairs) == npos * nneg
        lookup = {c.uid: c for c in candidates}
        assert all(lookup[a].context == lookup[b].context == ('규칙형', sid) for a, b in pairs)
        assert all(lookup[c.uid].action == item['action'] for c, item in zip(candidates, row['validate']))
        expected += npos * nneg
        total += len(pairs)
    results['october_rule'] = {'file': inputs.ref(path)['file'], 'states': len(states),
        'duplicate_repeat_rows_not_counted': duplicates, 'expected_pairs': expected,
        'actual_pairs': total, 'passed': expected == total,
        'note': 'Only frozen engine validate used; no majority recomputation.'}
    return results


def load_main(root, config, inputs):
    directory = root / config['majority_dir']
    models, rowrefs = {}, {}
    for model in MODELS:
        path = directory / f'all_{model}_majority.jsonl'
        rows = {}
        for number, row in inputs.rows(path):
            assert row['judge_model'] == model and row['k_repeats'] == 3
            key = row['state_id']
            if key in rows:
                raise ValueError(f'Duplicate majority state: {model} {key}')
            rows[key] = row
            rowrefs[(model, key)] = inputs.ref(path, line=number)
        models[model] = rows
    baseline = models[MODELS[0]]
    for model in MODELS:
        assert set(models[model]) == set(baseline), 'Model sample/state inventories differ'
    path = root / config['physics_input']
    candidates, contexts, filtered = physical_candidates(inputs.rows(path), path, inputs)
    physical = {c.uid: c for c in candidates}
    assert set(physical) == {r['sample_id'] for r in baseline.values() if r['task_group'] != '규칙형'}
    rules = {sid: r for sid, r in baseline.items() if r['task_group'] == '규칙형'}
    sources = RuleSources(root, config['rule_log_roots'], inputs)
    original_rule_records = {}
    # Raw rows provide source_log omitted by majority aggregation. Their LLM
    # results are deliberately never inspected or used for preferences.
    for model in MODELS:
        path = directory / f'rule_{model}.jsonl'
        raw = defaultdict(list)
        for number, row in inputs.rows(path):
            raw[row['state_id']].append((number, row))
        assert set(raw) == set(rules)
        for sid, records in raw.items():
            assert sorted(r['repeat'] for _, r in records) == [0, 1, 2]
            for _, row in records:
                assert engine_signature(row['validate']) == engine_signature(rules[sid]['validate'])
            refs = {canonical(r['source_log']) for _, r in records}
            assert len(refs) == 1
            if model == MODELS[0]:
                original_rule_records[sid] = (records[0][1], inputs.ref(path, line=records[0][0]))
            else:
                assert records[0][1]['source_log'] == original_rule_records[sid][0]['source_log']
    trace_count = 0
    for sid, row in sorted(rules.items()):
        raw, rawref = original_rule_records[sid]
        obs, step, refs = sources.resolve(raw)
        assert engine_signature(step['validate']) == engine_signature(row['validate'])
        key = ('규칙형', sid)
        contexts[key] = {'observation': obs, 'prompt': step['prompt'], 'sources': refs,
                         'subtype': '규칙형', 'level': row['level'], 'provenance_row': rawref}
        candidates.extend(rule_candidates(row, {**refs[0],
            'frozen_validate_copy': rowrefs[(MODELS[0], sid)]}, contexts[key]))
        trace_count += 1
    lookup = {c.uid: c for c in candidates}
    assert len(lookup) == len(candidates)
    labels = {'Engine': {c.uid: (c.engine, c.reason, c.source) for c in candidates}}
    alignments = []
    for model, rows in models.items():
        labels[model] = {}
        reordered, candidate_count = 0, 0
        for sid, row in rows.items():
            reference = baseline[sid]
            assert (row['task_group'], row['scene_id'], row['sample_id']) == (
                reference['task_group'], reference['scene_id'], reference['sample_id'])
            assert engine_signature(row['validate']) == engine_signature(reference['validate'])
            engmap = actions_by_key(row['validate'])
            llmmap = actions_by_key(row['majority_results'])
            if set(engmap) != set(llmmap):
                raise ValueError(f'Unmatched majority action: {model} {sid}')
            reordered += list(engmap) != list(llmmap)
            reordered += list(engmap) != list(actions_by_key(reference['validate']))
            if row['task_group'] != '규칙형':
                c = physical[row['sample_id']]
                assert row['state_id'] == c.uid and row['scene_id'] == c.context[1]
                assert row['task_group'] == c.context[0]
                assert len(llmmap) == 1 and canonical(c.action) in llmmap
                assert row['engine_result']['is_success'] is c.engine
                assert row['engine_result']['filter_passed'] is True
                assert engmap[canonical(c.action)][1]['success'] is c.engine
                item = llmmap[canonical(c.action)][1]
                label = boolean(row['majority_is_success'])
                assert label is item['success']
                labels[model][c.uid] = (label, item.get('fail_reason'), rowrefs[(model, sid)])
                candidate_count += 1
            else:
                for action_key, (_, item) in llmmap.items():
                    uid = sid + ':' + digest(item['action'])
                    assert uid in lookup and canonical(lookup[uid].action) == action_key
                    labels[model][uid] = (boolean(item['success']), item.get('fail_reason'), rowrefs[(model, sid)])
                    candidate_count += 1
        assert set(labels[model]) == set(lookup)
        alignments.append({'model': model, 'majority_rows': len(rows),
                           'candidate_count': candidate_count, 'reordered_lists': reordered,
                           'unmatched_actions': 0, 'duplicate_rows': 0})
    return candidates, contexts, labels, {'physics_filtered_rows': filtered,
        'physics_valid_samples': len(physical), 'rule_states_traced': trace_count,
        'rule_state_file_absent_in_1_장면': True, 'alignments': alignments}


def csv_bytes(rows, fields=None):
    stream = io.StringIO(newline='')
    fields = fields or list(rows[0])
    writer = csv.DictWriter(stream, fields, lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode('utf-8-sig')


def jsonl_bytes(rows):
    return ''.join(json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n'
                   for row in rows).encode('utf-8')


def summarize(source, group, pairs, lookup):
    counts = Counter(classify(lookup[a].engine, lookup[b].engine) for a, b in pairs)
    wrong = sum(counts[k] for k in ('reversed', 'both_success', 'both_failure'))
    valid = len(pairs) - counts['missing_engine_label']
    assert counts['correct'] + wrong + counts['missing_engine_label'] == len(pairs)
    return {'label_source': source, 'task_group': group, 'total_pairs': len(pairs),
        'verifiable_pairs': valid, 'correct_pairs': counts['correct'], 'wrong_pairs': wrong,
        'reversed': counts['reversed'], 'both_success': counts['both_success'],
        'both_failure': counts['both_failure'], 'missing_engine_label': counts['missing_engine_label'],
        'wrong_pair_rate': wrong / valid if valid else 'N/A'}


def build_artifacts(candidates, contexts, labels, config):
    lookup = {c.uid: c for c in candidates}
    allpairs = {source: paired_ids(candidates, lab, config) for source, lab in labels.items()}
    output, summary, tasks, scene_rows = {}, [], [], []
    counts = {s: Counter(lookup[a].context for a, _ in pairs) for s, pairs in allpairs.items()}
    grouped = defaultdict(list)
    for c in candidates:
        grouped[c.context].append(c)
    for key, items in sorted(grouped.items()):
        for source, lab in labels.items():
            expected = sum(lab[c.uid][0] is True for c in items) * sum(
                eligible_failure(c, lab[c.uid], config) for c in items)
            assert counts[source][key] == expected, (source, key, expected)
        row = {'task_group': key[0], 'subtype': contexts[key]['subtype'],
            'level': contexts[key]['level'],
            'scene_id': key[1] if key[0] != '규칙형' else '',
            'state_id': key[1] if key[0] == '규칙형' else '',
            'engine_success_actions': sum(c.engine is True for c in items),
            'engine_failure_actions': sum(c.engine is False for c in items),
            'engine_pairs': counts['Engine'][key]}
        row.update({f'{m}_pairs': counts[m][key] for m in MODELS})
        scene_rows.append(row)
    for source, pairs in allpairs.items():
        records, comparison = [], []
        for a, b in pairs:
            chosen, rejected = lookup[a], lookup[b]
            key = chosen.context
            assert key == rejected.context
            assert labels[source][a][0] is True and labels[source][b][0] is False
            context_id = digest(list(key))
            record = {'pair_id': digest([source, key, a, b]), 'task_group': key[0],
                'subtype': chosen.subtype, 'label_source': source, 'context_id': context_id,
                'scene_id': key[1] if key[0] != '규칙형' else None,
                'state_id': key[1] if key[0] == '규칙형' else None,
                'chosen': chosen.action, 'rejected': rejected.action,
                'chosen_id': a, 'rejected_id': b,
                'chosen_label': True, 'rejected_label': False,
                'chosen_engine_success': chosen.engine, 'rejected_engine_success': rejected.engine,
                'chosen_engine_source': chosen.source, 'rejected_engine_source': rejected.source,
                'chosen_label_source': labels[source][a][2], 'rejected_label_source': labels[source][b][2],
                'rejected_fail_reason': labels[source][b][1],
                'observation': contexts[key]['observation']}
            records.append(record)
            if source != 'Engine':
                comparison.append({'pair_id': record['pair_id'], 'task_group': key[0],
                    'subtype': chosen.subtype, 'scene_id': record['scene_id'], 'state_id': record['state_id'],
                    'chosen_id': a, 'rejected_id': b,
                    'chosen_action': canonical(chosen.action), 'rejected_action': canonical(rejected.action),
                    'chosen_engine_success': chosen.engine, 'rejected_engine_success': rejected.engine,
                    'comparison': classify(chosen.engine, rejected.engine)})
        filename = 'engine_pairs.jsonl' if source == 'Engine' else f'llm_pairs_{source}.jsonl'
        output['pairs/' + filename] = jsonl_bytes(records)
        if source != 'Engine':
            fields = ['pair_id', 'task_group', 'subtype', 'scene_id', 'state_id', 'chosen_id',
                      'rejected_id', 'chosen_action', 'rejected_action', 'chosen_engine_success',
                      'rejected_engine_success', 'comparison']
            output[f'analysis/pair_comparison_{source}.csv'] = csv_bytes(comparison, fields)
        for group in (*GROUPS, '전체'):
            selected = [(a, b) for a, b in pairs if group == '전체' or lookup[a].context[0] == group]
            result = summarize(source, group, selected, lookup)
            if source != 'Engine':
                summary.append(result)
            keys = [key for key in grouped if group == '전체' or key[0] == group]
            assert len(selected) == sum(counts[source][key] for key in keys)
            tasks.append({'label_source': source, 'task_group': group,
                'total_scenes': len(keys), 'pairable_scenes': sum(counts[source][key] > 0 for key in keys),
                **{k: v for k, v in result.items() if k not in ('label_source', 'task_group')}})
    output['analysis/pair_error_summary.csv'] = csv_bytes(summary)
    output['analysis/pairs_per_task.csv'] = csv_bytes(tasks)
    output['analysis/pairs_per_scene.csv'] = csv_bytes(scene_rows)
    output['pairs/contexts.jsonl'] = jsonl_bytes({'context_id': digest(list(key)),
        'task_group': key[0], 'context_key': key[1], **context} for key, context in sorted(contexts.items()))
    return output, summary, tasks


def policy_comparison(root, config, inputs, tasks):
    path = root / config['previous_results_archive']
    with zipfile.ZipFile(io.BytesIO(inputs.read(path))) as archive:
        text = archive.read('analysis/pairs_per_task.csv').decode('utf-8-sig')
    previous = {(r['label_source'], r['task_group']): r for r in csv.DictReader(io.StringIO(text))}
    comparison = []
    for row in tasks:
        old = previous[(row['label_source'], row['task_group'])]
        comparison.append({'label_source': row['label_source'], 'task_group': row['task_group'],
            'before_pairs': int(old['total_pairs']), 'after_pairs': row['total_pairs'],
            'added_pairs': row['total_pairs'] - int(old['total_pairs']),
            'before_wrong_pairs': int(old['wrong_pairs']), 'after_wrong_pairs': row['wrong_pairs'],
            'before_wrong_pair_rate': old['wrong_pair_rate'],
            'after_wrong_pair_rate': row['wrong_pair_rate']})
    return comparison


def report(config, pretest, inventory, summary, tasks, comparison):
    lines = ['# DPO 쌍 매칭 및 엔진·LLM 비교 결과', '',
        '분석 완료. 추가 API 호출·엔진 실행·다수결 재계산 없이 기존 자료만 읽었다.', '',
        '## 실제 입력과 스키마', '',
        f'- 물리형: `{config["physics_input"]}`. `scene_id`, `sample_id`, `scene`, `action`, `engine_result.is_success`, `engine_result.filter_passed`.',
        f'- 유효 물리 샘플 {inventory["physics_valid_samples"]}개, filter_passed 제외 {inventory["physics_filtered_rows"]}개. st_=계산형/쌓기, dy_=충돌형/굴리기, dm_=충돌형/도미노. 분류는 기존 rejudge.py와 동일.',
        '- LLM: `공유_S3_본실험/2_판정결과/all_<model>_majority.jsonl` 4개. 물리형은 `majority_is_success`와 유일한 `majority_results[].success`의 일치를 검사했다. 규칙형은 행동 원문별 `majority_results[].success`와 `fail_reason`을 사용했다.',
        '- 규칙형: `1_장면/`에는 별도 원본 파일이 없다. 본수집 각 모델의 `rule_<model>.jsonl`의 `source_log`로 10월 원본 로그의 동일 episode·agent step을 찾고, 실행 전 prompt의 observation 해시가 state_id와 일치하며 validate 행동·엔진 라벨·실패 코드가 일치하는지 확인했다.',
        f'- 규칙형 {inventory["rule_states_traced"]}상태를 원본까지 추적했다. validate는 상태 한 줄 내부에서만 사용한다. 원본 log와 majority validate를 대조했고 4개 모델·3회 반복의 validate 증거도 모두 동일했다. 반복별 LLM 결과는 선호 라벨로 읽지 않았다.',
        '- 입력별 경로와 SHA-256은 `input_manifest.json`, 원문 prompt·observation·episode·step 출처는 `pairs/contexts.jsonl`에 보존했다. 두 번째 검수 자료는 사용하지 않았다.', '',
        '## 최종 매칭 기준', '',
        f'- 쌍 정책: `{config["pairing_policy"]}`. 물리형은 같은 scene_id, 규칙형은 같은 state_id 내부의 모든 성공 × 실패. 서로 다른 행동만 연결하며 장면·모델을 섞지 않는다.',
        f'- 실패 정책: `{config["rule_failure_policy"]}`. success=true인 행동은 chosen, success=false인 행동은 rejected다. 엔진과 4개 모델의 기존 다수결 라벨에 같은 기준을 적용한다.',
        '- 실패 사유에 따른 제외 조건은 모두 제거했다. goal_not_met, invalid_action, 기타 코드 또는 null이어도 success=false이면 포함한다. fail_reason은 원문 보존용이며 쌍 생성에 사용하지 않는다.',
        '- 예전 오라클 chosen 고정 및 Observation+rejected 단위 중복 제거 대신, 이번 요청의 명시적 성공×실패 비교에 맞춰 모든 성공 후보와 각 ordered pair를 보존했다. 장면 간 합치거나 oracle 행동으로 강제하지 않는다.',
        '- 물리형의 기존 유효성 필터(filter_passed)는 유지했다. 이는 실패 사유 필터와 별개이며 분석 대상 샘플은 수정 전과 같다.',
        '- 예전 형식문서의 실패 코드 제한은 이번 프로젝트에서 확정한 기준으로 대체했다. 수정 전 코드와 결과는 previous_documented_physical_errors.zip에 보존했다.', '',
        '## 사전 테스트', '',
        '```json', json.dumps(pretest, ensure_ascii=False, indent=2), '```',
        '', '12개 물리 샘플 중 앞 10개를 원본 순서로 사용했다. 별도 10개 파일은 없었다. 여러 성공·실패 조합, 한쪽 라벨만 있는 장면 제외, 행동 순서 변경, 중복/모호한 행동 거부, 엄격한 bool, 오류 3종과 엔진 라벨 누락은 합성 단위 테스트로 추가 검증했다. 합성 자료는 본수집에 섞지 않았다.', '',
        '## 후보 대응 확인', '',
        '| 모델 | majority 행 | 후보 행동 | 순서 차이 | 연결 불가 | 중복 행 |',
        '|---|---:|---:|---:|---:|---:|']
    for item in inventory['alignments']:
        lines.append('| ' + ' | '.join(str(item[k]) for k in
            ('model','majority_rows','candidate_count','reordered_lists','unmatched_actions','duplicate_rows')) + ' |')
    lines += ['', '행동 배열 순서에 의존하지 않는다. 물리형은 sample_id+원본 action, 규칙형은 state_id+원문 action의 SHA-256으로 연결한다. dict 키 순서만 정규화하며 문자열 공백이나 대소문자는 수정하지 않는다.', '',
        '## 과제 및 모델별 쌍 수', '',
        '| 라벨 출처 | 과제 | 전체 장면 | 쌍 가능 장면 | 생성 쌍 |', '|---|---|---:|---:|---:|']
    for item in tasks:
        lines.append(f'| {item["label_source"]} | {item["task_group"]} | {item["total_scenes"]} | {item["pairable_scenes"]} | {item["total_pairs"]} |')
    lines += ['', '## 잘못된 쌍 비율과 오류 유형', '',
        '`wrong_pair_rate = (reversed + both_success + both_failure) / verifiable_pairs`. 엔진 원본 boolean 둘 중 하나라도 없으면 missing_engine_label로 별도 분류한다. 분모가 0이면 N/A다. 아래 비율은 퍼센트, CSV는 0~1 비율이다.', '',
        '| 모델 | 과제 | 전체 | 검증 가능 | 정상 | 오류 | reversed | both_success | both_failure | 비교 불가 | 오류율 |',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for item in summary:
        values = [str(item[k]) for k in ('label_source','task_group','total_pairs','verifiable_pairs','correct_pairs','wrong_pairs','reversed','both_success','both_failure','missing_engine_label')]
        rate = item['wrong_pair_rate']
        lines.append('| ' + ' | '.join(values + ['N/A' if rate == 'N/A' else f'{rate:.2%}']) + ' |')
    lines += ['', '## 수정 전후 비교', '',
        '수정 전은 documented_physical_errors, 최종 결과는 all_failures다. 전체 및 과제별 비교는 policy_change_comparison.csv에 기록했다.', '',
        '| 출처 | 수정 전 쌍 | 최종 쌍 | 추가 쌍 | 수정 전 오류율 | 최종 오류율 |',
        '|---|---:|---:|---:|---:|---:|']
    for row in comparison:
        if row['task_group'] == '전체':
            before = row['before_wrong_pair_rate']
            after = row['after_wrong_pair_rate']
            before = 'N/A' if before == 'N/A' else f'{float(before):.2%}'
            after = 'N/A' if after == 'N/A' else f'{after:.2%}'
            lines.append(f'| {row["label_source"]} | {row["before_pairs"]} | {row["after_pairs"]} | {row["added_pairs"]} | {before} | {after} |')
    lines += ['', '## 누락·중복 및 한계', '',
        '- 실패 사유로 제외된 행동은 0건이다. 제외 목록 CSV와 이제 실패 행동 수와 동일한 적격 rejected 수 열은 최종 산출물에서 제거했다. 수정 전 버전은 보존 ZIP에 있다.']
    lines += ['', '- 누락된 majority 행, 연결 불가/모호한 행동, 서로 다른 상태/장면, 중복 sample/state/action, 엔진 증거 불일치가 있으면 전체 적용을 중단하도록 구현했다. 이번 입력에서는 모두 0건이다. 후보의 순서 차이는 위 표에 기록했다.',
        '- 물리 원본 prompt는 제공되지 않아 만들지 않았다. 원본 scene을 observation으로 보존했다. 규칙형 prompt는 원본 탐색 prompt이며 재판정 요청 원문이라고 주장하지 않는다.',
        '- 이 결과는 선호 쌍 구축과 비교용 자료다. 쌍 파일에는 검증용 엔진 라벨과 출처가 포함되므로 학습 시 prompt 입력에는 observation/chosen/rejected 등 필요한 필드만 사용한다.',
        '- 오류율은 모든 조합을 세는 쌍 가중 지표다. 후보가 많은 상태의 기여가 크다. 실패 사유 제외 없이 생성된 모든 쌍을 분모에 포함하고 엔진 라벨 누락만 비교 불가로 분리한다.', '',
        '## 자동 검증 및 재현', '',
        '- 실제 물리 10개·10월 규칙형 사전 테스트가 본수집 처리 전에 통과했다.',
        '- 동일 scene/state, 원문 행동·식별자 대응, 해당 출처 chosen=true/rejected=false, majority 전용 사용, 중복 쌍 없음, 전체/그룹/장면 합계, 정상+오류+누락=전체, 오류 유형 합계를 검사했다.',
        '- 전체 쌍·CSV·context를 메모리에서 두 번 독립 생성하여 바이트 단위 동일성을 확인했다. 입력 SHA-256을 쓰기 전 다시 검사하여 원본 불변도 확인했다. validation.json에 결과를 기록한다.',
        '- 전체 파일 경로와 SHA-256은 output_manifest.json에 기록했다. code/README.md의 명령으로 빈 새 폴더에 재실행하고 manifest 해시를 비교할 수 있다. 기존 출력이 있으면 덮어쓰지 않고 중단한다.', '',
        '출력: `공유_S3_본실험/5_DPO/pairs/`, `analysis/`. 실행 코드는 `code/`에 있다.', '']
    return '\n'.join(lines).encode('utf-8')


def execute(root, out, config_path):
    inputs = Inputs(root)
    config = json.loads(inputs.read(config_path).decode('utf-8-sig'))
    assert config['rule_failure_policy'] == 'all_failures'
    for filename in ('dpo_matching.py', 'test_dpo_matching.py', 'verify_outputs.py', 'README.md'):
        inputs.read(HERE / filename)
    for source in config['policy_sources']:
        inputs.read(root / source)
    # Required gate: real-data pretests run before loading main collection.
    pretest = pretests(root, config, inputs)
    candidates, contexts, labels, inventory = load_main(root, config, inputs)
    output, summary, tasks = build_artifacts(candidates, contexts, labels, config)
    again, _, _ = build_artifacts(candidates, contexts, labels, config)
    assert output == again, 'Nondeterministic serialization'
    comparison = policy_comparison(root, config, inputs, tasks)
    output['analysis/policy_change_comparison.csv'] = csv_bytes(comparison)
    output['analysis/dpo_matching_report.md'] = report(config, pretest, inventory, summary, tasks, comparison)
    validation = {'passed': True, 'input_unchanged': True,
        'byte_identical_regeneration': True, 'pretests_before_main': True,
        'same_context_pairs': True, 'strict_labels': True, 'majority_only': True,
        'action_identity_verified': True, 'no_duplicate_pairs': True,
        'scene_task_totals_match': True, 'error_partition_matches': True,
        'four_models_complete': True, 'inventory': inventory, 'pretests': pretest,
        'effective_config': config}
    output['analysis/validation.json'] = (json.dumps(validation, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    output['analysis/input_manifest.json'] = (json.dumps(inputs.manifest(), ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    manifest = [{'path': name, 'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}
                for name, data in sorted(output.items())]
    output['analysis/output_manifest.json'] = (json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    conflicts = [str(out / name) for name in output if (out / name).exists()]
    if conflicts:
        raise FileExistsError('Refusing to overwrite existing files: ' + ', '.join(conflicts))
    inputs.verify()
    for name, data in sorted(output.items()):
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as stream:
            stream.write(data)
    for item in manifest:
        assert hashlib.sha256((out / item['path']).read_bytes()).hexdigest() == item['sha256']
    print(json.dumps({'output': str(out), 'files': len(output), 'pretests': pretest,
                      'overall': [s for s in summary if s['task_group'] == '전체']}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--output', type=Path, default=HERE.parent)
    parser.add_argument('--config', type=Path, default=HERE / 'config.json')
    args = parser.parse_args()
    execute(args.root.resolve(), args.output.resolve(), args.config.resolve())
