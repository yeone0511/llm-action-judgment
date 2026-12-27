"""원본 rejudge.py의 함수와 샘플링 AST를 그대로 실행하는 오프라인 재현 도구.

실행: python -B extract_rule_100.py
검증만: python -B extract_rule_100.py --check
기존 산출물이 있으면 쓰기를 거부한다. Python 표준 라이브러리만 사용한다.
"""
import argparse
import ast
import contextlib
import csv
import glob
import hashlib
import io
import json
import platform
import random
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace

OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[2]
CODE = ROOT / '본수집전_백업_1120/6_판정코드/rejudge.py'
RAW = ROOT / '본수집전_백업_1120/2_샘플/규칙형_10월로그'
RESULTS = ROOT / '공유_S3_본실험/2_판정결과'
MODELS = ('claude-sonnet-5-5', 'gemini-3.1-flash-lite',
          'gemini-3.1-pro-preview', 'gpt-5.6-terra')
FIELDS = ['state_id', 'level', 'observation', 'action',
          'human_success', 'human_fail_reason', 'review_note']


def rel(path):
    return path.relative_to(ROOT).as_posix()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def original_logic():
    """모듈 import/main/API/클라이언트 초기화 없이 필요한 원본 AST만 실행."""
    tree = ast.parse(CODE.read_text(encoding='utf-8-sig'))
    names = {'extract_observation', 'state_id_of', '_build_obs_index', 'collect_states'}
    funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
    start = next(i for i, n in enumerate(main.body)
                 if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                 and isinstance(n.value.func, ast.Name) and n.value.func.id == 'collect_states')
    end = next(i for i, n in enumerate(main.body)
               if isinstance(n, ast.Assign)
               and any(isinstance(t, ast.Name) and t.id == 'ids' for t in n.targets))
    # collect_states 호출부터 정렬, 원본 --sample 블록, --limit 블록까지 변경 없이 사용.
    replay = ast.FunctionDef(
        name='replay',
        args=ast.arguments(posonlyargs=[], args=[ast.arg(arg='args')],
                           kwonlyargs=[], kw_defaults=[], defaults=[]),
        body=main.body[start:end] + [ast.Return(value=ast.Tuple(
            elts=[ast.Name(id=x, ctx=ast.Load()) for x in ('states', 'n_files', 'skipped')],
            ctx=ast.Load()))], decorator_list=[])
    module = ast.fix_missing_locations(ast.Module(body=funcs + [replay], type_ignores=[]))
    ns = dict(json=json, hashlib=hashlib, Path=Path, glob=glob, random=random,
              Counter=Counter, PIPELINE_DIR=CODE.parent,
              OBS_START='[현재 상태 (Observation JSON)]', OBS_END='[선택 가능한 행동 목록]')
    exec(compile(module, str(CODE), 'exec'), ns)
    return ns, {n.name: n.lineno for n in funcs}, main.body[start].lineno, main.body[end-1].end_lineno


def main(check=False):
    targets = [OUT / name for name in ('rule_100_scenes_blind.jsonl',
               'rule_100_review_blind.csv', 'extraction_report.md')]
    if not check and any(p.exists() for p in targets):
        raise FileExistsError('기존 파일 덮어쓰기 금지. 검증만 하려면 --check를 사용하세요.')
    paths = sorted(RAW.rglob('log_*.json'))
    model_paths = [RESULTS / f'all_{model}_majority.jsonl' for model in MODELS]
    backup = CODE.with_name('rejudge.py.bak_1117')
    inputs = [CODE, backup, *paths, *model_paths,
              *[RESULTS / f'rule_{model}.jsonl' for model in MODELS]]
    before = {p: sha(p) for p in inputs}
    ns, lines, sample_start, sample_end = original_logic()
    folders = sorted(p for p in (RAW / 'LLM_logs').iterdir()
                     if p.is_dir() and p.name.startswith('2026-10-'))
    args = SimpleNamespace(log_dirs=[str(p) for p in folders], task_group='규칙형',
                           log_root=None, sample=100, priority='', limit=None)
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        selected, file_count, skipped = ns['replay'](args)
    # 모델 결과를 열기 전에 원본 코드로 선정 완료. 전체 루트도 같은 함수로 대조한다.
    seven, _, _ = ns['collect_states'](args.log_dirs)
    all_states, all_count, all_skipped = ns['collect_states']([str(RAW)])
    ids = {s['state_id'] for s in selected}
    universe = {s['state_id'] for s in seven}
    all_by_id = {s['state_id']: s for s in all_states}
    errors = []
    if len(selected) != 100 or len(ids) != len(selected):
        errors.append('재현 결과가 중복 없는 100장면이 아님')
    if universe != set(all_by_id):
        errors.append('7개 폴더와 전체 루트의 고유 상태 집합이 다름')
    # 정렬 전 집합뿐 아니라 선택에 쓰이는 level/observation/행동도 동일해야 한다.
    full_equivalent = all(s['level'] == all_by_id[s['state_id']]['level']
        and s['observation'] == all_by_id[s['state_id']]['observation']
        and [v['action'] for v in s['validate']] ==
            [v['action'] for v in all_by_id[s['state_id']]['validate']] for s in seven)
    if not full_equivalent:
        errors.append('7개 폴더와 전체 루트의 상태별 level/observation/행동 불일치')
    print(stdout.getvalue(), end='', flush=True)

    by_id = defaultdict(list)
    collision = defaultdict(set)
    filenames = defaultdict(list)
    content_hashes = defaultdict(list)
    inventory = defaultdict(Counter)
    schema_top, schema_step, obs_keys = set(), set(), set()
    valid_count = 0
    duplicate_steps = []
    for p in paths:
        directory = p.parent.relative_to(RAW).as_posix()
        inv = inventory[directory]
        inv['files'] += 1
        filenames[p.name].append(p)
        content_hashes[before[p]].append(p)
        log = json.loads(p.read_text(encoding='utf-8-sig'))
        schema_top.update(log)
        if 'dummy' in p.name:
            inv['dummy_files'] += 1
            continue
        seen_steps = Counter()
        for index, st in enumerate(log.get('steps', [])):
            schema_step.update(st)
            inv[f"actor_{st.get('actor')}"] += 1
            if st.get('actor') != 'agent':
                continue
            seen_steps[st.get('step')] += 1
            obs = ns['extract_observation'](st.get('prompt', ''))
            if obs is None:
                inv['no_obs'] += 1
                continue
            if not st.get('validate'):
                inv['no_validate'] += 1
                continue
            sid = ns['state_id_of'](obs)
            obs_keys.update(obs)
            inv['valid'] += 1
            valid_count += 1
            record = dict(path=p, index=index, episode_id=log.get('episode_id'),
                          step=st.get('step'), level=log.get('level'), observation=obs,
                          options=st.get('options'), actions=[v['action'] for v in st['validate']])
            by_id[sid].append(record)
            collision[(p.name, log.get('episode_id'), st.get('step'))].add(sid)
        duplicate_steps.extend((rel(p), step) for step, count in seen_steps.items() if count > 1)

    scenes = []
    alternative_options = 0
    selected_collisions = []
    for s in selected:
        sid = s['state_id']
        src = s['source_log']
        # 원본 collect_states와 동일한 파일 순서로 첫 출현을 사용한다.
        candidates = [r for r in by_id[sid]
                      if r['path'].parent in folders]
        r = candidates[0]
        if (r['path'].name, r['episode_id'], r['step']) != (
                src['file'], src['episode_id'], src['step']):
            errors.append(f'{sid}: 원본 함수의 첫 출현 참조와 불일치')
        options = [v['action'] for v in s['validate']]
        if r['observation'] != s['observation'] or r['options'] != options or r['actions'] != options:
            errors.append(f'{sid}: observation/options/validate.action 불일치')
        if len(set(map(canonical, options))) != len(options):
            errors.append(f'{sid}: 동일 상태 내 중복 행동')
        if any(x['observation'] != s['observation'] for x in by_id[sid]):
            errors.append(f'{sid}: observation 해시 충돌')
        alternative_options += len({canonical(x['options']) for x in by_id[sid]}) > 1
        key = (src['file'], src['episode_id'], src['step'])
        if len(collision[key]) > 1:
            selected_collisions.append((sid, key, sorted(collision[key])))
        scenes.append(dict(state_id=sid, level=s['level'], observation=s['observation'],
            options=options, source_log=dict(directory=rel(r['path'].parent),
            file=r['path'].name, path=rel(r['path']), episode_id=r['episode_id'],
            step=r['step'], step_index=r['index'])))
    scene_map = {s['state_id']: s for s in scenes}
    model_checks = []
    for model, p in zip(MODELS, model_paths):
        rows = [json.loads(x) for x in p.read_text(encoding='utf-8-sig').splitlines() if x.strip()]
        rows = [r for r in rows if r.get('task_group') == '규칙형']
        counts = Counter(r['state_id'] for r in rows)
        missing, extra = sorted(ids - set(counts)), sorted(set(counts) - ids)
        duplicates = {sid: n for sid, n in counts.items() if n > 1}
        bad_actions, bad_levels = [], []
        for row in rows:
            sid = row['state_id']
            if sid not in scene_map:
                continue
            # 판정값을 사용하지 않고 행동 문자열과 순서만 대조.
            if any([v['action'] for v in row.get(key, [])] != scene_map[sid]['options']
                   for key in ('validate', 'majority_results')):
                bad_actions.append(sid)
            if row.get('level') != scene_map[sid]['level']:
                bad_levels.append(sid)
        raw_rows = [json.loads(x) for x in (RESULTS / f'rule_{model}.jsonl').read_text(
                    encoding='utf-8-sig').splitlines() if x.strip()]
        source_bad = []
        for row in raw_rows:
            sid = row['state_id']
            scene = scene_map.get(sid)
            if scene is None or any(row.get('source_log', {}).get(k) != scene['source_log'][k]
                                    for k in ('file', 'episode_id', 'step')):
                source_bad.append(sid)
            elif [v['action'] for v in row['validate']] != scene['options']:
                source_bad.append(sid)
        raw_ids = {r['state_id'] for r in raw_rows}
        if missing or extra or duplicates or bad_actions or bad_levels or source_bad or raw_ids != ids:
            errors.append(f'{model}: 결과와 재현 장면/행동/출처 불일치')
        model_checks.append(dict(model=model, rows=len(rows), unique=len(counts), missing=missing,
            extra=extra, duplicates=duplicates, actions=bad_actions, levels=bad_levels,
            raw_rows=len(raw_rows), sources=sorted(set(source_bad)),
            repeats=sorted({r.get('k_repeats') for r in rows}),
            effort=sorted({r.get('judge_effort') for r in rows})))
    if any(sha(p) != digest for p, digest in before.items()):
        raise RuntimeError('검증 도중 입력 파일 변경 감지: 산출물 저장 중단')

    review_rows = [dict(state_id=s['state_id'], level=s['level'],
        observation=json.dumps(s['observation'], ensure_ascii=False), action=a,
        human_success='', human_fail_reason='', review_note='') for s in scenes for a in s['options']]
    json_text = ''.join(json.dumps(s, ensure_ascii=False) + '\n' for s in scenes)
    csv_buffer = io.StringIO(newline='')
    writer = csv.DictWriter(csv_buffer, fieldnames=FIELDS)
    writer.writeheader()
    writer.writerows(review_rows)
    csv_text = csv_buffer.getvalue()
    levels = Counter(s['level'] for s in selected)
    duplicate_names = {name: ps for name, ps in filenames.items() if len(ps) > 1}
    ambiguous = {k: v for k, v in collision.items() if len(v) > 1}
    hashes = '\n'.join(f'{rel(p)}\t{before[p]}' for p in paths)
    raw_digest = hashlib.sha256(hashes.encode('utf-8')).hexdigest()
    table = ['| 로그 위치(규칙형_10월로그 기준) | JSON | dummy 파일 | agent step | observation 없음 | 유효 출현 |',
             '|---|---:|---:|---:|---:|---:|']
    table += [f"| {d} | {v['files']} | {v['dummy_files']} | {v['actor_agent']} | {v['no_obs']} | {v['valid']} |"
              for d, v in sorted(inventory.items())]
    model_table = ['| 모델 | 규칙형 줄/고유 상태 | 누락/추가/중복 | 행동 불일치 | 출처 불일치 |',
                   '|---|---:|---|---:|---:|']
    model_table += [f"| {m['model']} | {m['rows']}/{m['unique']} | {len(m['missing'])}/{len(m['extra'])}/{len(m['duplicates'])} | {len(m['actions'])} | {len(m['sources'])} |"
                    for m in model_checks]
    report = [
        '# 규칙형 본수집 100장면 재현 및 두 번째 블라인드 검수', '',
        '검증일: 2026-11-23 (Asia/Seoul). 원본 코드·로그·기존 결과는 읽기만 했으며 API 호출·재판정은 수행하지 않았다.', '',
        '## 1. 재현 결과', '',
        f"- 재현 검증: {'성공' if not errors else '실패 — 블라인드 파일 생성 중단'}.",
        f'- 날짜별 7개 폴더: 파일 {file_count}개, 고유 상태 {len(seven)}개. 전체 재귀 조사: 파일 {all_count}개, 고유 상태 {len(all_states)}개.',
        f'- 추출 {len(selected)}장면; L1 {levels[1]}, L2 {levels[2]}, L3 {levels[3]}; 후보 행동 {len(review_rows):,}개.',
        '- 기대값 554/100/33·33·34/1,022는 비교에만 사용했다. 맞추기 위한 상태 제외·seed 변경·추출 보정은 하지 않았다.',
        '', '## 2. 코드 진입점과 원본 로직', '',
        f'- 진입점: `{rel(CODE)}`의 `main()` (608행), 파일 끝의 `__main__` 호출.',
        *[f'- `{name}()` ({line}행).' for name, line in sorted(lines.items(), key=lambda x:x[1])],
        '- `collect_states`는 입력 폴더 순서를 유지하고, 각 폴더 안의 `**/log_*.json`을 재귀 glob 후 문자열 정렬한다. 파일명에 dummy가 들어간 파일은 제외한다.',
        '- agent step만 처리한다. prompt의 `[현재 상태 (Observation JSON)]`부터 `[선택 가능한 행동 목록]` 전까지를 JSON으로 읽는다. 실행한 action의 결과나 다음 step의 상태를 observation으로 사용하지 않는다.',
        '- observation이 없거나 validate가 비어 있으면 제외한다. state_id는 `s_` + `SHA1(json.dumps(observation, sort_keys=True, ensure_ascii=False).encode("utf-8"))[:12]`이다. JSON 기본 구분자와 공백을 유지한다.',
        '- 동일 state_id는 첫 출현의 level·source_log·observation·validate를 유지하고 n_occurrences만 증가시킨다. observation만 해시하므로 episode·파일명·options는 식별자에 포함되지 않는다.',
        '- 샘플링 전 `(task_group, level or 0, state_id)`로 정렬한다. seed는 CLI 기본값이 아니라 `random.Random(42)`로 하드코딩돼 있다. --seed 인수는 없다.',
        '- `--sample 100 --priority ""`: 우선 포함 집합은 빈 집합. 레벨마다 33개를 순서대로 rng.sample한 뒤 아직 뽑지 않은 전체 상태에서 1개를 추가한다. 마지막에 `(level or 0, state_id)`로 정렬한다. 추가 1개가 L3에서 나와 33/33/34가 됐다.',
        '- 원본 step.options가 후보 행동 목록이고, 본수집 판정 시에는 첫 출현 validate의 action 목록을 사용한다. 두 목록의 문자열·순서를 장면마다 대조했다.',
        f'- 추출 스크립트는 AST로 원본 함수 및 main의 {sample_start}–{sample_end}행을 그대로 실행한다. 별도 샘플링 알고리즘을 작성하지 않았다. 모델 초기화·환경키 로드·출력 디렉터리 생성에 도달하는 원본 main 전체는 실행하지 않았다.',
        '', '## 3. 실행 조건의 근거와 한계', '',
        '- `README_백업내용.md`는 규칙형 본수집 장면을 이 10월 로그에서 뽑았다고 명시한다. 현재 rejudge.py와 rejudge.py.bak_1117은 바이트 단위로 동일하다.',
        '- 프로젝트 내 실행 스크립트·텍스트 기록·관련 문서를 검색했으나, 실제 본수집 명령 원문이나 샘플링 옵션을 저장한 메타데이터는 찾지 못했다. 코드 예시는 본수집 실행 기록으로 간주하지 않았다.',
        '- sample=100, priority=빈 문자열은 이번 작업에서 제공된 실행 조건을 적용했다. 당시 터미널 명령을 직접 입증한 것은 아니다. seed=42는 원본 코드로 확인했고, 동일 결과는 4개 모델과 사후 검증했다.',
        '- 결과 메타데이터에서 4개 모델 모두 effort=low, k_repeats=3을 확인했다. 반복 수와 추론 수준은 장면 선정에 쓰이지 않는다. concurrency/RPM 등 당시 명령 인수는 확정할 수 없다.',
        '- 원본 기본 priority는 too_big,too_heavy,path_blocked,hand_full,wrong_key,no_key,container_closed,door_locked이고, 기본 sample=None·repeats=1이다. 실제 제공 조건과 혼동하지 않았다.',
        '- `공유_S3_본실험/1_장면`과 프로젝트 파일명·관련 문서에서 규칙형 100장면의 독립 저장 파일/선정 manifest는 발견하지 못했다. 모델 결과 및 5_DPO의 파생 contexts는 독립 선정 원본으로 사용하지 않았다.',
        '', '## 4. 전체 로그 조사', '', *table, '',
        f'- 전체 하위 디렉터리 {len(list(RAW.rglob("*/")))}개. JSON {len(paths)}개 외 desktop.ini {len(list(RAW.rglob("*.ini")))}개. 날짜별 폴더는 정확히 7개다. LLM_logs 바로 아래 로그 및 LLM_logs_teammate도 조사했다.',
        f'- 7개 폴더 제외 통계: `{json.dumps(skipped, ensure_ascii=False)}`. 전체 재귀 제외 통계: `{json.dumps(all_skipped, ensure_ascii=False)}`. dummy는 파일 수, no_obs/no_validate는 agent step 수다.',
        f'- 전체 유효 agent 출현 {valid_count:,}개에서 동일 상태 중복 출현 {valid_count-len(all_states):,}개를 원본 함수 방식으로 통합했다. 원본 고유 상태 레벨 분포: `{dict(sorted(Counter(s["level"] for s in all_states).items()))}`.',
        f'- 7개 폴더와 전체 루트의 state_id 집합·상태별 level·observation·첫 행동 목록 동일: {full_equivalent}. 따라서 추가 위치를 조사해도 선정 모집단과 추출 결과에 변화가 없다.',
        f'- 같은 이름이 여러 폴더에 있는 파일명 {len(duplicate_names)}종. 바이트 내용이 완전히 같은 로그 그룹 {sum(len(v)>1 for v in content_hashes.values())}개. 원본 코드는 파일을 먼저 중복 제거하지 않고 상태 단위로 합친다.',
        f'- JSON 최상위 공통 용도: episode_id/level/seed/model/steps. 관측된 최상위 키: `{sorted(schema_top)}`.',
        f'- step은 actor/step/prompt/options/validate/action/success/fail_reason 등을 포함한다. 관측된 step 키: `{sorted(schema_step)}`.',
        '- validate는 action·success·fail_reason 객체 배열이다. 블라인드 산출물에는 action 문자열만 사용했다. observation은 dict, options는 행동 문자열 배열이다.',
        f'- observation에 실제 있는 키: `{sorted(obs_keys)}`.',
        '', '## 5. 4개 모델 교차 검증', '', *model_table, '',
        '- `all_<모델>_majority.jsonl`에서 task_group=규칙형만 읽었다. 동일한 원본 추출 집합과 각 모델을 직접 비교했으므로 모델 간 집합도 동일하다.',
        '- 각 장면의 validate.action 및 majority_results.action을 원본 options와 순서까지 비교했다. 성공값·실패 사유·투표수·정확도는 비교 기준이나 선정 기준으로 사용하지 않았다.',
        '- majority 파일에는 source_log/observation이 없어 observation은 원본 prompt에서 직접 확인했다. 별도 `rule_<모델>.jsonl`의 모든 반복 행에서 state_id·source_log(file/episode_id/step)·행동 목록도 대조했다.',
        *[f"- {m['model']}: 원시 반복 {m['raw_rows']}행, k={m['repeats']}, effort={m['effort']}." for m in model_checks],
        '', '## 6. 중복·모호성 및 observation/options', '',
        f'- 같은 `(파일명, episode_id, step)`에 서로 다른 state_id가 존재하는 키 {len(ambiguous)}개. 이 중 선정 장면 관련 항목 {len(selected_collisions)}개.',
        '- 파일명만으로 observation을 복원하는 원본 _build_obs_index는 동명 파일을 덮어쓸 수 있으므로 사용하지 않았다. 원본 정렬 순서의 첫 출현 파일 전체 경로 + agent step 배열 index + observation 해시로 연결했다.',
        f'- 같은 observation이 출현 위치에 따라 서로 다른 options 순서를 갖는 선정 상태 {alternative_options}개. 원본 코드가 유지하는 첫 출현의 options를 그대로 사용했다. 다른 출현과 합치거나 재정렬하지 않았다.',
        f'- 같은 파일 내부에 agent step 번호가 반복된 항목 {len(duplicate_steps)}개. 선정 상태에서는 전체 경로와 0부터 시작하는 step_index도 저장한다.',
        f'- 모든 선정 상태에서 observation 해시, 원본 options, validate.action, level, 원본 첫 출현 참조를 확인했다. 미해결 오류 {len(errors)}개.',
        '', '## 7. 산출물 및 사용 방법', '',
        '- `rule_100_scenes_blind.jsonl`: 상태당 한 줄. state_id, level, observation, options, source_log만 저장한다. source_log.path/directory는 프로젝트 루트 기준 상대 경로이며 step_index는 steps 배열의 0-based 위치다.',
        '- `rule_100_review_blind.csv`: 후보 행동당 한 줄. Excel에서 한글을 읽을 수 있도록 UTF-8 BOM으로 저장한다. observation 셀은 JSON 문자열이다. human_success/human_fail_reason/review_note는 모두 빈칸이다.',
        '- 검수자는 CSV의 observation과 action을 읽고 빈 검수 열만 직접 작성한다. state_id와 action은 유지한다. 100장면 전체를 검수하며 첫 번째 인간 검수 결과나 엔진/모델 결과는 참조하지 않는다.',
        '- 두 데이터 파일에는 엔진 라벨, LLM 판정, 다수결, 첫 인간 검수, 정답 여부를 추측하는 파생 지표를 넣지 않았다. 검수자에게는 CSV 또는 블라인드 JSONL만 전달한다. 출처 참조는 원본 추적용이다.',
        '- `extract_rule_100.py`: 표준 라이브러리만 사용하는 재현 스크립트. 기존 파일을 덮어쓰지 않는다. 프로젝트 루트에서 다음과 같이 기존 산출물을 검증할 수 있다:', '',
        '```powershell', 'python -B "공유_S3_본실험/4_검수/규칙형_두번째검수/extract_rule_100.py" --check', '```', '',
        '## 8. 재현 식별 정보', '',
        f'- Python {platform.python_version()}. 원본 코드 SHA-256: `{before[CODE]}`.',
        f'- 전체 원본 로그 manifest SHA-256: `{raw_digest}` (프로젝트 상대 경로순으로 `경로\\t파일 SHA-256`을 LF로 연결한 UTF-8 바이트).',
        *[f'- `{p.name}` SHA-256: `{before[p]}`.' for p in model_paths],
        f'- JSONL 예상 SHA-256: `{hashlib.sha256(json_text.encode("utf-8")).hexdigest()}`.',
        f'- CSV 예상 SHA-256: `{hashlib.sha256(csv_text.encode("utf-8-sig")).hexdigest()}`.',
        '- 원본 코드·로그·검증에 사용한 결과 파일의 읽기 전후 SHA-256을 비교해 변경이 없음을 확인했다.',
        '', '### 모호한 출처 사례(라벨 제외)', '',
        *[f'- `{sid}`: `{key[0]}`, episode=`{key[1]}`, step={key[2]}; 동명 참조의 state_id={others}. 블라인드 JSONL의 전체 path/step_index/hash로 구분.'
          for sid, key, others in selected_collisions],
        '', '### 오류 상세', '', *(errors or ['없음.']), '']
    report_text = '\n'.join(report)
    if check:
        if errors:
            raise RuntimeError('\n'.join(errors))
        if targets[0].read_bytes() != json_text.encode('utf-8'):
            raise RuntimeError('기존 JSONL과 재현 결과 불일치')
        if targets[1].read_bytes() != csv_text.encode('utf-8-sig'):
            raise RuntimeError('기존 CSV와 재현 결과 불일치')
        print(f'검증 통과: {len(scenes)}장면 / {len(review_rows)}행동 / 4개 모델 일치; 파일 쓰기 없음')
        return
    if errors:
        with targets[2].open('x', encoding='utf-8', newline='') as f:
            f.write(report_text)
        raise RuntimeError('교차 검증 실패. 보고서만 저장함: ' + '; '.join(errors))
    for path, content, encoding in zip(targets, (json_text, csv_text, report_text),
                                        ('utf-8', 'utf-8-sig', 'utf-8')):
        with path.open('x', encoding=encoding, newline='') as f:
            f.write(content)
    print(f'생성 완료: {len(scenes)}장면 / {len(review_rows)}행동 / 4개 모델 일치')


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--check', action='store_true', help='기존 산출물 재현 검증만 수행; 쓰기 없음')
    main(ap.parse_args().check)
