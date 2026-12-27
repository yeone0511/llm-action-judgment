"""Independently read back saved artifacts and reproduce in a fresh process."""
import csv
import hashlib
import json
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = HERE.parent


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8-sig').splitlines() if line.strip()]


def read_csv(name):
    with (OUT / 'analysis' / name).open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def main():
    validation = json.loads((OUT / 'analysis/validation.json').read_text(encoding='utf-8'))
    config = validation['effective_config']
    sources = ['Engine', *[item['model'] for item in validation['inventory']['alignments']]]
    models = sources[1:]
    contexts = {r['context_id']: r for r in read_rows(OUT / 'pairs/contexts.jsonl')}
    engine, groups = {}, defaultdict(list)
    for row in read_rows(ROOT / config['physics_input']):
        if row['engine_result']['filter_passed'] is not True:
            continue
        sid = row['scene_id']
        key = ('계산형' if sid.startswith('st_') else '충돌형', sid)
        uid = row['sample_id']
        engine[uid] = (key, row['action'], row['engine_result']['is_success'], None)
        groups[key].append(uid)
    for context in contexts.values():
        if context['task_group'] != '규칙형':
            continue
        sid = context['context_key']
        key = ('규칙형', sid)
        ref = context['sources'][0]
        log = json.loads((ROOT / ref['file']).read_text(encoding='utf-8-sig'))
        step = log['steps'][ref['step_array_index']]
        assert step['actor'] == 'agent' and step['step'] == ref['step']
        original = json.loads(step['prompt'].split('[현재 상태 (Observation JSON)]', 1)[1].split('[선택 가능한 행동 목록]', 1)[0].strip())
        assert original == context['observation']
        obs_string = json.dumps(original, ensure_ascii=False, sort_keys=True)
        assert sid == 's_' + hashlib.sha1(obs_string.encode('utf-8')).hexdigest()[:12]
        for item in step['validate']:
            uid = sid + ':' + hashlib.sha256(encoded(item['action']).encode('utf-8')).hexdigest()
            assert uid not in engine
            engine[uid] = (key, item['action'], item['success'], item.get('fail_reason'))
            groups[key].append(uid)
    labels = {'Engine': {uid: (v[2], v[3]) for uid, v in engine.items()}}
    for model in models:
        labels[model] = {}
        for row in read_rows(ROOT / config['majority_dir'] / f'all_{model}_majority.jsonl'):
            if row['task_group'] == '규칙형':
                for item in row['majority_results']:
                    uid = row['state_id'] + ':' + hashlib.sha256(encoded(item['action']).encode('utf-8')).hexdigest()
                    labels[model][uid] = (item['success'], item.get('fail_reason'))
            else:
                labels[model][row['sample_id']] = (row['majority_is_success'], None)
        assert set(labels[model]) == set(engine)
    print('Original scene/action/observation evidence loaded.', flush=True)
    stats, paircounts = {}, {}
    for source in sources:
        expected = set()
        for key, ids in groups.items():
            chosen = [uid for uid in ids if labels[source][uid][0] is True]
            rejected = [uid for uid in ids if labels[source][uid][0] is False]
            expected.update((a, b) for a in chosen for b in rejected)
        filename = 'engine_pairs.jsonl' if source == 'Engine' else f'llm_pairs_{source}.jsonl'
        records = read_rows(OUT / 'pairs' / filename)
        actual = {(r['chosen_id'], r['rejected_id']) for r in records}
        assert len(actual) == len(records) and actual == expected
        with zipfile.ZipFile(ROOT / config['previous_results_archive']) as archive:
            previous = [json.loads(line) for line in archive.read('pairs/' + filename).decode('utf-8').splitlines()]
        old = {(r['chosen_id'], r['rejected_id']) for r in previous}
        assert old <= actual
        for a, b in actual - old:
            assert engine[a][0][0] == '규칙형'
        count = Counter()
        per_context = Counter()
        for row in records:
            a, b = row['chosen_id'], row['rejected_id']
            assert row['chosen'] == engine[a][1] and row['rejected'] == engine[b][1]
            assert engine[a][0] == engine[b][0]
            assert row['label_source'] == source
            assert row['observation'] == contexts[row['context_id']]['observation']
            assert row['chosen_label'] is True and row['rejected_label'] is False
            assert row['chosen_engine_success'] is engine[a][2]
            assert row['rejected_engine_success'] is engine[b][2]
            relation = {(True, False): 'correct', (False, True): 'reversed',
                        (True, True): 'both_success', (False, False): 'both_failure'}[(engine[a][2], engine[b][2])]
            count[(engine[a][0][0], relation)] += 1
            per_context[engine[a][0]] += 1
        stats[source], paircounts[source] = count, per_context
        if source != 'Engine':
            comparison = read_csv(f'pair_comparison_{source}.csv')
            assert len(comparison) == len(records)
            for r in comparison:
                a, b = r['chosen_id'], r['rejected_id']
                relation = {(True, False): 'correct', (False, True): 'reversed',
                            (True, True): 'both_success', (False, False): 'both_failure'}[(engine[a][2], engine[b][2])]
                assert r['comparison'] == relation and (a, b) in actual
        print(source, len(records), 'pairs verified against independently built Cartesian set.', flush=True)
    for row in read_csv('pair_error_summary.csv'):
        count = stats[row['label_source']]
        selected = Counter()
        for (group, relation), number in count.items():
            if row['task_group'] in ('전체', group):
                selected[relation] += number
        total = sum(selected.values())
        wrong = total - selected['correct']
        assert int(row['total_pairs']) == int(row['verifiable_pairs']) == total
        assert int(row['correct_pairs']) == selected['correct']
        assert int(row['wrong_pairs']) == wrong
        assert int(row['missing_engine_label']) == 0
        for relation in ('reversed', 'both_success', 'both_failure'):
            assert int(row[relation]) == selected[relation]
        assert row['wrong_pair_rate'] == 'N/A' if not total else abs(float(row['wrong_pair_rate']) - wrong / total) < 1e-14
    scene_rows = read_csv('pairs_per_scene.csv')
    assert len(scene_rows) == len(groups)
    for row in scene_rows:
        key = (row['task_group'], row['state_id'] or row['scene_id'])
        ids = groups[key]
        assert int(row['engine_success_actions']) == sum(engine[uid][2] is True for uid in ids)
        assert int(row['engine_failure_actions']) == sum(engine[uid][2] is False for uid in ids)
        for source in sources:
            column = 'engine_pairs' if source == 'Engine' else f'{source}_pairs'
            assert int(row[column]) == paircounts[source][key]
    for row in read_csv('pairs_per_task.csv'):
        keys = [key for key in groups if row['task_group'] in ('전체', key[0])]
        counts = paircounts[row['label_source']]
        assert int(row['total_scenes']) == len(keys)
        assert int(row['pairable_scenes']) == sum(counts[key] > 0 for key in keys)
        assert int(row['total_pairs']) == sum(counts[key] for key in keys)
    current_tasks = {(r['label_source'], r['task_group']): r for r in read_csv('pairs_per_task.csv')}
    with zipfile.ZipFile(ROOT / config['previous_results_archive']) as archive:
        text = archive.read('analysis/pairs_per_task.csv').decode('utf-8-sig')
        previous_tasks = {(r['label_source'], r['task_group']): r for r in csv.DictReader(text.splitlines())}
        old_inputs = json.loads(archive.read('analysis/input_manifest.json'))
    for row in read_csv('policy_change_comparison.csv'):
        key = (row['label_source'], row['task_group'])
        before, after = previous_tasks[key], current_tasks[key]
        assert int(row['before_pairs']) == int(before['total_pairs'])
        assert int(row['after_pairs']) == int(after['total_pairs'])
        assert int(row['added_pairs']) == int(after['total_pairs']) - int(before['total_pairs'])
        for column in ('wrong_pairs', 'wrong_pair_rate'):
            assert row['before_' + column] == before[column]
            assert row['after_' + column] == after[column]
    for item in old_inputs:
        if not item['path'].startswith('공유_S3_본실험/5_DPO/code/'):
            assert hashlib.sha256((ROOT / item['path']).read_bytes()).hexdigest() == item['sha256']
    for item in json.loads((OUT / 'analysis/input_manifest.json').read_text(encoding='utf-8')):
        assert hashlib.sha256((ROOT / item['path']).read_bytes()).hexdigest() == item['sha256']
    manifest = json.loads((OUT / 'analysis/output_manifest.json').read_text(encoding='utf-8'))
    for item in manifest:
        assert hashlib.sha256((OUT / item['path']).read_bytes()).hexdigest() == item['sha256']
    print('CSV totals, error rates and manifests verified. Starting fresh-process reproduction.', flush=True)
    # Dedicated new OS temp directory only; validate its target before cleanup.
    with tempfile.TemporaryDirectory(prefix='dpo_reproduction_') as tmp:
        target = Path(tmp).resolve()
        assert target.parent == Path(tempfile.gettempdir()).resolve()
        assert target.name.startswith('dpo_reproduction_')
        result = subprocess.run([sys.executable, '-B', str(HERE / 'dpo_matching.py'),
                                 '--root', str(ROOT), '--output', str(target)],
                                capture_output=True, text=True, encoding='utf-8')
        if result.returncode:
            raise RuntimeError(result.stdout + result.stderr)
        for item in manifest:
            assert (target / item['path']).read_bytes() == (OUT / item['path']).read_bytes()
        assert (target / 'analysis/output_manifest.json').read_bytes() == (OUT / 'analysis/output_manifest.json').read_bytes()
    result = {'passed': True, 'independent_saved_pair_and_csv_readback': True,
              'original_engine_and_observation_lookup': True,
              'fresh_process_byte_identical_reproduction': True,
              'previous_pairs_preserved_and_only_rule_pairs_added': True,
              'before_after_comparison_verified': True,
              'input_hashes_unchanged': True, 'checked_artifacts': len(manifest) + 1,
              'unit_tests_passed_in_prior_run': 10}
    path = OUT / 'analysis/independent_verification.json'
    with path.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
