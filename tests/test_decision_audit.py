"""相同的配对结果，只改变计划、来源或完整性，核对正式判定是否降级。"""
import json
from pathlib import Path
import subprocess
import sys

import pytest

B = Path(__file__).resolve().parents[1] / 'bench'
sys.path.insert(0, str(B))
import analyze, bench, external_suite, provenance, run_bench, scorecard, snapshot  # noqa: E402


def dataset(root, *, stop='stage1', repeats=1):
    cfg = {'arms': {'std': {}, 'B': {}}, 'model': 'm', 'final_stage': stop, 'base_arm': 'std', 'margin': 5,
           'stages': {'stage1': {'rep_from': 0, 'rep_to': 1}, 'stage2': {'rep_from': 1, 'rep_to': 2}}}
    tids = [f'T{i}' for i in range(32)]
    (root / 'suite.json').write_text(json.dumps({'task_ids': tids}))
    exp = {'id': 'test', 'environment_id': 'env', 'dsh_version': '1.0.0', 'model': 'm'}
    stamp = provenance.plan_stamp(cfg, tids)
    rows = [{'arm': arm, 'task_id': t, 'rep': r, 'task_sha': 'sha', 'grading_id': 'grader', 'host': 'linux',
             'rid': f'{arm}-{t}-{r}', 'model': 'm', 'experiment': exp.copy(), 'ts': 1, 'pass': True, 'graded': True,
             'detail': {}, 'dimension': 'unit', 'wall_s': 2, 'status': 'ok', 'unverified': False, 'resampled': 0,
             'plan': stamp} for t in tids for arm in cfg['arms'] for r in range(repeats)]
    return cfg, rows


def report(root, cfg, rows, *, frozen=False, extra=(), usage=None):
    (root / 'config.json').write_text(json.dumps(cfg))
    (root / 'results_x.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
    if usage is None:
        usage = [{'tag': r['rid'], 'resp_model': 'm', 'status': 200, 'input_tokens': 13, 'output_tokens': 1}
                 for r in rows]
    (root / 'usage_x.jsonl').write_text(''.join(json.dumps(u) + '\n' for u in usage))
    args = ['--config', root / 'config.json', '--suite', root / 'suite.json', '--runs', root,
            '--out', root / 'report.md', '--json-out', root / 'report.json']
    if frozen:
        snap = root / 'snap.json'
        snapshot.export_snapshot(str(root), 'std', snap, str(root / 'config.json'), str(root / 'suite.json'))
        args.extend(['--baseline', snap])
    p = subprocess.run([sys.executable, '-X', 'utf8', str(B / 'analyze.py'), *map(str, args), *extra],
                       capture_output=True, encoding='utf-8', timeout=45)
    assert p.returncode == 0, p.stderr
    return json.loads((root / 'report.json').read_text(encoding='utf-8'))['paired'][0]


@pytest.mark.parametrize('frozen', [False, True])
def test_second_stage_missing_from_every_arm(tmp_path, frozen):
    cfg, rows = dataset(tmp_path, stop='stage2')
    pair = report(tmp_path, cfg, rows, frozen=frozen)
    assert pair['delta_pp'] == 0 and '不下结论' in pair['non_inferior']
    assert 'stage2' in ' '.join(pair['design_issues']) and pair['cost_n_items'] == 0


@pytest.mark.parametrize('frozen', [False, True])
@pytest.mark.parametrize('stop, repeats', [('stage1', 1), ('stage2', 2)])
def test_declared_endpoints_can_finish(tmp_path, frozen, stop, repeats):
    cfg, rows = dataset(tmp_path, stop=stop, repeats=repeats)
    pair = report(tmp_path, cfg, rows, frozen=frozen)
    assert pair['non_inferior'] == '是' and pair['cost_n_items'] == 32 and not pair['design_issues']


@pytest.mark.parametrize('field', ['environment_id', 'dsh_version', 'unverified', 'resampled', 'grading_id', 'host', 'plan'])
def test_uniformly_unknown_is_not_equal_evidence(tmp_path, field):
    cfg, rows = dataset(tmp_path)
    for row in rows:
        record = row['experiment'] if field in row['experiment'] else row
        del record[field]
    pair = report(tmp_path, cfg, rows)
    assert '不下结论' in pair['non_inferior'] and pair['design_issues']


@pytest.mark.parametrize('change', ['stopping', 'narrow', 'arms', 'margin', 'both_empty', 'base', 'wrong_model'])
def test_changed_design_is_descriptive(tmp_path, change):
    cfg, rows = dataset(tmp_path, stop='stage2' if change == 'stopping' else 'stage1')
    extra = ()
    if change == 'stopping':
        cfg['final_stage'] = 'stage1'
    elif change == 'narrow':
        (tmp_path / 'suite.json').write_text(json.dumps({'task_ids': [f'T{i}' for i in range(31)]}))
    elif change == 'arms':
        cfg['arms']['C'] = {}
    elif change == 'margin':
        extra = ('--margin', '20')
    elif change == 'both_empty':
        cfg.clear()
    elif change == 'base':
        extra = ('--base', 'B')
    else:
        cfg['model'] = 'different'
    pair = report(tmp_path, cfg, rows, extra=extra)
    assert pair['delta_pp'] == 0 and '不下结论' in pair['non_inferior'] and pair['design_issues']


def test_damaged_line_cannot_disappear_from_frozen_baseline(tmp_path):
    cfg, rows = dataset(tmp_path)
    report(tmp_path, cfg, rows)
    with (tmp_path / 'usage_x.jsonl').open('ab') as f:
        f.write(b'{"tag":')
    with pytest.raises(SystemExit, match='损坏'):
        snapshot.export_snapshot(str(tmp_path), 'std', tmp_path / 'bad.json')


@pytest.mark.parametrize('frozen', [False, True])
@pytest.mark.parametrize('new_answer', [False, True])
def test_regrade_and_duplicate_answer_are_distinct(tmp_path, frozen, new_answer):
    cfg, rows = dataset(tmp_path)
    original = rows[0]
    rows.append(dict(original, rid='another' if new_answer else original['rid'], graded_at=3))
    pair = report(tmp_path, cfg, rows, frozen=frozen)
    assert (pair['non_inferior'] == '是') == (not new_answer)
    assert ('多份有效答卷' in ' '.join(pair['design_issues'])) == new_answer


@pytest.mark.parametrize('flag', [('--conf', '.8'), ('--min-clusters', '2'), ('--min-items', '1')])
def test_posthoc_thresholds_only_describe(tmp_path, flag):
    cfg, rows = dataset(tmp_path)
    pair = report(tmp_path, cfg, rows, extra=flag)
    assert '不下结论' in pair['non_inferior'] and '放宽' in ' '.join(pair['design_issues'])


def test_frozen_control_can_pair_with_new_experiment(tmp_path):
    cfg, rows = dataset(tmp_path)
    original = dict(cfg, arms={'std': {}, 'old': {}})
    cfg['arms']['std']['enabled'] = False
    for row in rows:
        frozen = row['arm'] == 'std'
        row['plan'] = provenance.plan_stamp(original if frozen else cfg, [f'T{i}' for i in range(32)])
        row['experiment']['id'] = 'original' if frozen else 'new'
    assert report(tmp_path, cfg, rows, frozen=True)['non_inferior'] == '是'
    rows[0]['plan']['margin'] = 9
    assert '不下结论' in report(tmp_path, cfg, rows, frozen=True)['non_inferior']


def test_extra_stage_when_stopping_early_is_not_billed(tmp_path):
    cfg, rows = dataset(tmp_path, stop='stage1', repeats=2)
    pair = report(tmp_path, cfg, rows)
    assert '不下结论' in pair['non_inferior'] and pair['cost_n_items'] == pair['wall_n_items'] == 0


def test_plan_is_canonical_and_keeps_private_settings_out(tmp_path):
    cfg, _ = dataset(tmp_path)
    first = provenance.plan_stamp(cfg, ['A', 'B'])
    other = dict(cfg, margin=5.0, upstream='https://should-not-appear.test', env={'private': 'should-not-appear'})
    assert provenance.digest(first) == provenance.digest(provenance.plan_stamp(other, ['B', 'A']))
    assert 'should-not-appear' not in json.dumps(first)


@pytest.mark.parametrize('frozen', [False, True])
@pytest.mark.parametrize('mode', ['no_logs', 'no_model', 'partial', 'different', 'all_failed', 'bad_state'])
def test_no_false_claim_on_unpinned_or_malformed_evidence(tmp_path, mode, frozen):
    cfg, rows = dataset(tmp_path)
    usage = [dict(tag=r['rid'], resp_model='m', status=200, input_tokens=10, output_tokens=2) for r in rows]
    if mode == 'no_logs':
        usage = []
    elif mode == 'no_model':
        del usage[0]['resp_model']
    elif mode == 'partial':
        usage.pop(0)
    elif mode == 'different':
        usage[0]['resp_model'] = 'other'
    elif mode == 'bad_state':
        rows[0]['resampled'] = 'unknown'
    else:
        for r in rows:
            r['status'] = 'exit1'
        usage = []
    pair = report(tmp_path, cfg, rows, frozen=frozen, usage=usage)
    assert pair['n_items'] == 32 and pair['delta_pp'] == 0
    assert '不下结论' in pair['non_inferior'] and pair['design_issues']


def test_isolated_timeout_remains_a_failure_without_response(tmp_path):
    cfg, rows = dataset(tmp_path)
    rows[1]['status'] = 'timeout'
    usage = [dict(tag=r['rid'], resp_model='m', status=200, input_tokens=10, output_tokens=2)
             for r in rows if r['status'] == 'ok']
    pair = report(tmp_path, cfg, rows, usage=usage)
    assert pair['n_items'] == 32 and pair['delta_pp'] < 0 and not pair['design_issues']
    assert pair['cost_n_items'] == 31


def test_direct_cli_reads_declared_control_and_margin(tmp_path):
    cfg, rows = dataset(tmp_path)
    cfg.update(base_arm='B', margin=2.5)
    stamp = provenance.plan_stamp(cfg, [r['task_id'] for r in rows])
    for r in rows:
        r['plan'] = stamp
    pair = report(tmp_path, cfg, rows)
    assert pair['arm'] == 'std' and pair['non_inferior'] == '是'
    assert pair['power']['base'] == 'B' and pair['power']['margin'] == 2.5


@pytest.mark.parametrize('frozen', [False, True])
def test_zero_success_control_has_no_assay_sensitivity(tmp_path, frozen):
    cfg, rows = dataset(tmp_path)
    for r in rows:
        r['pass'] = False
    pair = report(tmp_path, cfg, rows, frozen=frozen)
    assert pair['delta_pp'] == 0 and pair['cost_n_items'] == 32
    assert '不下结论' in pair['non_inferior'] and '基准臂无正确' in ' '.join(pair['design_issues'])


def card(root, monkeypatch, *, frozen=False, extra=()):
    args = ['scorecard.py', '--runs', root, '--config', root / 'config.json', '--suite', root / 'suite.json',
            '--out', root / 'card', '--adjust', 'holm', *extra]
    if frozen:
        args.extend(['--baseline', root / 'snap.json'])
    monkeypatch.setattr(sys, 'argv', list(map(str, args)))
    monkeypatch.setattr(scorecard, 'plot', lambda *args: None)
    assert scorecard.main() == 0
    return json.loads((root / 'card.json').read_bytes())


def responses(rows):
    return [dict(tag=r.get('tag') or r['rid'], status=200, resp_model='m', input_tokens=13, output_tokens=1)
            for r in rows]


def stage_ok(root, cfg, rows, monkeypatch, rep=0):
    tasks = [{'task_id': f'T{i}'} for i in range(32)]
    monkeypatch.setattr(run_bench, 'load_tasks', lambda *a, **kw: tasks)
    monkeypatch.setattr(external_suite, 'task_fingerprint', lambda *a: 'sha')
    return bench.stage_summary(dict(cfg, _experiment={'id': 'test'}, _plan=rows[0]['plan']),
                               [(arm, [rep]) for arm in cfg['arms']], str(root))


def check_decision(pair, sc, accepted):
    assert (pair['non_inferior'] == '是') is accepted
    assert pair['design_issues'] == sc['design_issues'].get('B', [])
    assert ('B' not in sc['inference_suppressed_arms']) is accepted
    info = next(iter(sc['result']['delta_info']['B'].values()))
    for key in ('ci', 'cluster_ci', 'p', 'p_adj'):
        assert (info[key] is not None) is accepted
    assert (sc['cost']['B']['value_index'] is not None) is accepted


@pytest.mark.parametrize('key', ['max_parallel', 'slots_per_arm', 'slot_shards'])
@pytest.mark.parametrize('mode', ['mixed', 'cross', 'frozen'])
def test_known_concurrency_drift_blocks_inference_and_wall(tmp_path, monkeypatch, mode, key):
    cfg, rows = dataset(tmp_path)
    for r in rows:
        r.update(max_parallel=6, slots_per_arm=2, slot_shards=2)
        if r['arm'] == 'std' and (mode != 'mixed' or r['task_id'] == 'T0'):
            # 同一实验标识也可能发生漂移。旧记录的嵌套字段应随快照保留。
            del r[key]
            r['concurrency'] = {key: 1}
    frozen = mode == 'frozen'
    pair = report(tmp_path, cfg, rows, frozen=frozen)
    check_decision(pair, card(tmp_path, monkeypatch, frozen=frozen), False)
    assert key in ' '.join(pair['design_issues'])
    assert pair['wall_n_items'] == 0 and pair['wall_ratio'] is None and pair['wall_display'] == '不可比'
    assert pair['cost_n_items'] == 32 and pair['delta_pp'] == 0


@pytest.mark.parametrize('case, expected', [
    ('concurrency', 0), ('timing', 31), ('different_windows', 31),
    ('equivalent_windows', 32), ('untimed_originals', 32),
])
def test_regrade_preserves_inference_and_timing_exclusions(tmp_path, monkeypatch, case, expected):
    import grade_runs

    cfg, rows = dataset(tmp_path)
    task = tmp_path / 'tasks' / 'T0'
    (task / 'hidden').mkdir(parents=True)
    (task / 'task.json').write_text(json.dumps(dict(task_id='T0', source='test', role='main', stratum='test',
                                                    grader='exact_int', prompt='one')), encoding='utf-8')
    (task / 'hidden' / 'answer.json').write_text('{"answer":1}', encoding='utf-8')
    for r in rows:
        r['max_parallel'] = 6
    for r in rows[:2]:
        r.update(task_sha=external_suite.task_fingerprint(external_suite.load_task_dir(task)),
                 grading_id=grade_runs._expected_grading_id(task))
        work = tmp_path / '_logs' / r['rid'] / 'work'
        work.mkdir(parents=True)
        (work / 'ANSWER.txt').write_text('1', encoding='utf-8')
    usage = responses(rows)
    if case == 'concurrency':
        del rows[0]['max_parallel']
        _ledger(tmp_path / 'attempts_x.jsonl', [grade_runs._as_attempt(rows[0])])
        rows[0]['run_conditions'] = {'max_parallel': 2}
    elif case == 'timing':
        rows.append(dict(rows[0], wall_s=222))
    elif case == 'untimed_originals':
        original = grade_runs._as_attempt(rows[0])
        del original['wall_s']
        _ledger(tmp_path / 'attempts_x.jsonl', [original, original])
    else:
        rows[0]['attempt_windows'] = [[1, 3]]
        end = 3.0 if case == 'equivalent_windows' else 4.0
        rows.append(dict(rows[0], attempt_windows=[[1.0, end]]))
    before = report(tmp_path, cfg, rows, usage=usage)
    assert before['wall_n_items'] == expected
    monkeypatch.setattr(sys, 'argv', ['grade_runs', '--tasks', str(task.parent), '--runs', str(tmp_path),
                                     '--host', '--prefix', 'T0', '--regrade'])
    assert grade_runs.main() == 0
    # T0 的两臂已由重评写入各自的结果文件。其余题保留在原合并文件中。
    rest = [json.loads(line) for line in (tmp_path / 'results_x.jsonl').read_bytes().splitlines()]
    assert len(rest) == 62
    for frozen in (False, True):
        pair = report(tmp_path, cfg, rest, frozen=frozen, usage=usage)
        assert pair['wall_n_items'] == expected and pair['cost_n_items'] == pair['n_items'] == 32
        assert pair['non_inferior'] == before['non_inferior']
        check_decision(pair, card(tmp_path, monkeypatch, frozen=frozen), case != 'concurrency')


def test_unknown_concurrency_and_partial_shards_are_not_conflicts(tmp_path, monkeypatch):
    cfg, rows = dataset(tmp_path)
    cfg.update(max_parallel=99, slot_shards=99)
    for i, r in enumerate(rows):
        r.update(slot_shards=2, slots_per_arm=2, active_shards=1 if i < 7 else 2)
        if r['arm'] == 'B' and i > 1:
            r['max_parallel'] = 6
    pair = report(tmp_path, cfg, rows, frozen=True)
    sc = card(tmp_path, monkeypatch, frozen=True)
    check_decision(pair, sc, True)
    assert pair['wall_n_items'] == 32 and pair['wall_ratio'] == 1
    meta = json.loads((tmp_path / 'report.json').read_bytes())['meta']
    assert meta['run_conditions'] == sc['run_conditions']
    assert meta['run_conditions']['std']['max_parallel']['value'] == '未记录'
    assert meta['run_conditions']['B']['max_parallel']['value'] == '6'
    for notes in (meta['warnings'], sc['notes']):
        assert any('max_parallel 1/32' in n for n in notes)
        assert not any('不可比' in n for n in notes)


@pytest.mark.parametrize('total, errors, accepted', [(65, 1, True), (101, 2, True), (100, 2, False), (66, 2, False)])
def test_stage_request_threshold_counts_retries_only_for_selected_answers(
        tmp_path, monkeypatch, capsys, total, errors, accepted):
    cfg, rows = dataset(tmp_path)
    rows[0]['tag'] = 'explicit'
    ok = responses(rows)
    # 失败后的同一份答卷重试成功。1/65 是合格对照，不能改成逐臂算 1/33。
    usage = [dict(tag=u['tag'], status=503) for u in ok[:errors]] + ok + [ok[0]] * (total - errors - len(ok))
    # 旧实验、被替代的失败答卷、题单外任务、显式 tag 对应的同名 rid 都不在本次范围。
    rows.extend([dict(rows[1], rid='history', experiment={'id': 'old'}),
                 dict(rows[1], rid='superseded', ts=0, status='provider_error', graded=False),
                 dict(rows[1], rid='unselected', task_id='extra')])
    for tag in ('history', 'superseded', 'unselected', rows[0]['rid']):
        usage.extend([dict(tag=tag, status=503 if accepted else 200)] * 100)
    extra = ('--experiment', 'test')
    pair = report(tmp_path, cfg, rows, usage=usage, extra=extra)
    assert stage_ok(tmp_path, cfg, rows, monkeypatch) is accepted
    assert f'{errors / total:.2%}' in capsys.readouterr().out
    assert '分臂汇总用于诊断' in (tmp_path / 'report.md').read_text(encoding='utf-8')
    check_decision(pair, card(tmp_path, monkeypatch, extra=extra), accepted)
    if not accepted:
        assert any(f'{errors}/{total}' in issue and '2%' in issue for issue in pair['design_issues'])


@pytest.mark.parametrize('rep', [0, 1])
def test_healthy_stage_cannot_dilute_incomplete_responses(tmp_path, monkeypatch, rep):
    cfg, rows = dataset(tmp_path, stop='stage2', repeats=2)
    ok = responses(rows)
    # 两阶段合算仅 2/130，但其中一阶段为 2/66。断流即使已返回 200 也算错误。
    usage = [dict(ok[rep], incomplete=True), dict(ok[rep + 2], status=429)] + ok
    pair = report(tmp_path, cfg, rows, usage=usage)
    assert not stage_ok(tmp_path, cfg, rows, monkeypatch, rep)
    assert stage_ok(tmp_path, cfg, rows, monkeypatch, 1 - rep)
    check_decision(pair, card(tmp_path, monkeypatch), False)
    assert any(f'stage{rep + 1}' in issue and '2/66' in issue for issue in pair['design_issues'])


@pytest.mark.parametrize('bad_arm', ['std', 'B'])
def test_frozen_request_quality_is_separate_for_different_experiments(tmp_path, monkeypatch, bad_arm):
    cfg, rows = dataset(tmp_path)
    for r in rows:
        if r['arm'] == 'std':
            r['experiment']['id'] = 'original'
    bad = next(r for r in rows if r['arm'] == bad_arm)
    usage = [dict(tag=bad['rid'], status=503)] + responses(rows)
    pair = report(tmp_path, cfg, rows, frozen=True, usage=usage)
    check_decision(pair, card(tmp_path, monkeypatch, frozen=True), False)
    assert any(bad['experiment']['id'] in issue and '1/33' in issue for issue in pair['design_issues'])


@pytest.mark.parametrize('unrelated', ['unplanned', 'different_stage'])
def test_unrelated_arm_cannot_block_clean_comparison(tmp_path, monkeypatch, unrelated):
    cfg, rows = dataset(tmp_path)
    for r in rows:
        r['max_parallel'] = 6
    other = [dict(r, arm='C', rid='C-' + r['rid'], max_parallel=1) for r in rows if r['arm'] == 'B']
    if unrelated == 'different_stage':
        cfg['final_stage'] = 'stage2'
        cfg['arms']['C'] = {}
        cfg['stages']['stage1']['arms'] = ['std', 'B']
        cfg['stages']['stage2']['arms'] = ['C']
        stamp = provenance.plan_stamp(cfg, [r['task_id'] for r in rows])
        for r in rows + other:
            r.update(plan=stamp, rep=1 if r['arm'] == 'C' else 0)
    usage = responses(rows + other) + [dict(tag=other[0]['rid'], status=503)] * 4
    pair = report(tmp_path, cfg, rows + other, usage=usage)
    sc = card(tmp_path, monkeypatch)
    check_decision(pair, sc, True)
    assert pair['wall_n_items'] == 32 and 'C' in sc['inference_suppressed_arms']


@pytest.mark.parametrize('retry_arm, extra, accepted', [('C', 0, False), ('B', 3, True)])
def test_all_planned_arms_share_stage_request_threshold(tmp_path, monkeypatch, retry_arm, extra, accepted):
    cfg, rows = dataset(tmp_path)
    cfg['arms']['C'] = {}
    rows += [dict(r, arm='C', rid='C-' + r['rid']) for r in rows if r['arm'] == 'B']
    stamp = provenance.plan_stamp(cfg, [r['task_id'] for r in rows])
    for r in rows:
        r.update(plan=stamp, max_parallel=1 if r['arm'] == 'C' else 6)
    ok = responses(rows)
    tag = next(r['rid'] for r in rows if r['arm'] == retry_arm)
    # 同计划的第三臂参与阶段请求对账，但该臂的并发差异不能污染 B 的墙钟比较。
    usage = [dict(tag=tag, status=503)] * 2 + ok + [ok[-1]] * extra
    pair = report(tmp_path, cfg, rows, usage=usage)
    assert stage_ok(tmp_path, cfg, rows, monkeypatch) is accepted
    check_decision(pair, card(tmp_path, monkeypatch), accepted)
    assert pair['wall_n_items'] == 32


def test_unknown_http_status_and_numeric_lookalike_do_not_count_as_2xx(tmp_path, monkeypatch):
    cfg, rows = dataset(tmp_path)
    ok = responses(rows)
    usage = ok + [dict(ok[0], status=200.0), dict(ok[1], status=None)]
    pair = report(tmp_path, cfg, rows, usage=usage)
    assert not stage_ok(tmp_path, cfg, rows, monkeypatch)
    check_decision(pair, card(tmp_path, monkeypatch), False)
    assert any('2/66' in issue for issue in pair['design_issues'])


def test_legacy_snapshot_without_request_counters_still_loads(tmp_path, monkeypatch):
    cfg, rows = dataset(tmp_path)
    report(tmp_path, cfg, rows, frozen=True)
    path = tmp_path / 'snap.json'
    frozen = json.loads(path.read_bytes())
    for r in frozen['records']:
        r['usage'].pop('requests')
    path.write_text(json.dumps(frozen), encoding='utf-8')
    pair = report(tmp_path, cfg, [r for r in rows if r['arm'] == 'B'], extra=('--baseline', str(path)))
    check_decision(pair, card(tmp_path, monkeypatch, frozen=True), True)


@pytest.mark.parametrize('fault', ['concurrency', 'upstream'])
def test_single_arm_card_checks_observed_conditions(tmp_path, monkeypatch, fault):
    cfg, rows = dataset(tmp_path)
    rows = [r for r in rows if r['arm'] == 'std']
    for r in rows:
        r['max_parallel'] = 6
    usage = responses(rows)
    if fault == 'concurrency':
        rows[0]['max_parallel'] = 1
    else:
        usage.insert(0, dict(usage[0], status=503))
    (tmp_path / 'config.json').write_text(json.dumps(cfg))
    for name, data in [('results_x', rows), ('usage_x', usage)]:
        (tmp_path / f'{name}.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in data))
    sc = card(tmp_path, monkeypatch)
    assert 'std' in sc['inference_suppressed_arms']
    assert all(ci is None for ci in sc['result']['ci']['std'].values())


def _ledger(path, rows):
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')


def test_snapshot_keeps_low_trust_counts_without_grader_details(tmp_path):
    cfg, rows = dataset(tmp_path)
    base = [r for r in rows if r['arm'] == 'std']
    base[0]['detail'] = {'high_trust': False, 'notes': 'private grader output'}
    base[1]['role'] = 'diagnostic'
    for frozen in (False, True):
        pair = report(tmp_path, cfg, rows, frozen=frozen)
        assert pair['n_items'] == 30 and '不下结论' in pair['non_inferior']
        health = json.loads((tmp_path / 'report.json').read_bytes())['health']
        h = next(r for r in health if r['arm'] == 'std')
        assert h['low_trust'] == h['blocked'] == 2
    assert 'private grader output' not in (tmp_path / 'snap.json').read_text(encoding='utf-8')


def test_snapshot_distinguishes_empty_peer_list_from_missing_evidence(tmp_path):
    cfg, rows = dataset(tmp_path)
    _ledger(tmp_path / 'results_x.jsonl', [r for r in rows if r['arm'] == 'std'])
    _ledger(tmp_path / 'usage_x.jsonl', responses(rows))
    path = tmp_path / 'snap.json'
    snap = snapshot.export_snapshot(str(tmp_path), 'std', path)
    assert snap['stage_peers'] == [] and snap['n_stage_peers'] == 0
    assert not snapshot.inference_issues(snap)
    snap['n_stage_peers'] = False
    path.write_text(json.dumps(snap), encoding='utf-8')
    with pytest.raises(SystemExit, match='阶段请求记录数'):
        snapshot.load_snapshot_versioned(path)


def test_legacy_snapshot_without_stage_evidence_is_descriptive(tmp_path, monkeypatch):
    cfg, ab = dataset(tmp_path)
    cfg['arms']['C'] = {}
    plan = provenance.plan_stamp(cfg, [r['task_id'] for r in ab])
    for row in ab:
        row['plan'] = plan
    b = [r for r in ab if r['arm'] == 'B']
    c = [dict(r, arm='C', rid='C-' + r['rid']) for r in b]
    usage = responses(ab + c) + [dict(tag=c[0]['rid'], status=503)] * 2
    live = report(tmp_path, cfg, ab + c, frozen=True, usage=usage)
    assert '2/98' in str(live['design_issues'])
    # 旧版已存排除清单，却没有同阶段其他臂的请求。仅带 B 回放会丢失 C 的失败。
    path = tmp_path / 'snap.json'
    snap = json.loads(path.read_bytes())
    for key in ('stage_peers', 'n_stage_peers'):
        del snap[key]
    path.write_text(json.dumps(snap), encoding='utf-8')
    pair = report(tmp_path, cfg, b, extra=('--baseline', str(path)))
    assert pair['n_items'] == pair['cost_n_items'] == 32 and pair['delta_pp'] == 0
    assert '原阶段请求证据' in str(pair['design_issues'])
    check_decision(pair, card(tmp_path, monkeypatch, frozen=True), False)
    _ledger(tmp_path / 'results_x.jsonl', [])
    assert 'std' in card(tmp_path, monkeypatch, frozen=True)['inference_suppressed_arms']


@pytest.mark.parametrize('state', ['pending', 'grader_error', 'graded', 'clean', 'log_error'])
def test_stage_includes_latest_third_arm_even_without_scores(tmp_path, monkeypatch, state):
    cfg, ab = dataset(tmp_path)
    cfg['arms']['C'] = {}
    stamp = provenance.plan_stamp(cfg, [r['task_id'] for r in ab])
    for r in ab:
        r['plan'] = stamp
    c = [dict(r, arm='C', rid='C-' + r['rid']) for r in ab if r['arm'] == 'B']
    attempts = tmp_path / 'attempts_C_r0.jsonl'
    # 一个被替换的故障和原答卷都在 attempts，补评不能把同一标签计两次。
    old = dict(c[0], ts=0, status='provider_error', graded=False, rid='history')
    _ledger(attempts, [old, *c])
    usage = responses(ab + c) + [{'tag': 'history', 'status': 503}] * 100
    if state == 'log_error':
        _ledger(tmp_path / 'usage_x.jsonl.errors.jsonl', [{'tag': c[0]['rid'], 'status': 503}])
    elif state != 'clean':
        usage += [{'tag': c[0]['rid'], 'status': 503}] * 2
    rows = list(ab)
    if state == 'graded':
        rows.extend(c)
    elif state == 'grader_error':
        rows.extend([dict(c[0], detail={'grader_error': 'offline'}), *c[1:]])
    pair = report(tmp_path, cfg, rows, usage=usage, frozen=True)
    sc = card(tmp_path, monkeypatch, frozen=True)
    if state == 'grader_error':
        # 评分卡另行核查全臂共同题，不能由覆盖不足的提示替代阶段错误率。
        assert '2/98' in str(sc['design_issues']['B']) and '31/32' in str(sc['design_issues']['B'])
        assert 'B' in sc['inference_suppressed_arms'] and sc['cost']['B']['value_index'] is None
    else:
        check_decision(pair, sc, state == 'clean')
    assert pair['n_items'] == pair['wall_n_items'] == pair['cost_n_items'] == 32
    health = json.loads((tmp_path / 'report.json').read_bytes())['health']
    observed = next(x for x in health if x['arm'] == 'C')
    assert observed['upstream_requests'] == (32 if state in ('clean', 'log_error') else 34)
    if state not in ('clean', 'log_error'):
        assert observed['upstream_errors'] == 2 and '2/98' in str(pair['design_issues'])
    if state == 'log_error':
        assert '写入失败' in str(pair['design_issues'])
    # 离线回放只带 B 的账本。快照需恢复 C 的请求，不可重新计入 B 的同一作答。
    attempts.unlink()
    replay = report(tmp_path, cfg, [r for r in ab if r['arm'] == 'B'], extra=('--baseline', str(tmp_path / 'snap.json')))
    assert replay['design_issues'] == pair['design_issues']
    check_decision(replay, card(tmp_path, monkeypatch, frozen=True), state == 'clean')


@pytest.mark.parametrize('mode', ['marker', 'recovered', 'shared_tag', 'tag_tie', 'old_marker', 'missing_tokens'])
def test_usage_disputes_survive_snapshot_without_changing_score_denominator(tmp_path, monkeypatch, mode):
    cfg, rows = dataset(tmp_path)
    r = rows[0]
    usage = responses(rows)
    if mode in ('marker', 'old_marker'):
        tag = r['rid'] if mode == 'marker' else 'unrelated'
        _ledger(tmp_path / 'usage_main.jsonl.errors.jsonl', [dict(tag=tag, status=503)])
    elif mode == 'recovered':
        usage.append(dict(usage[0], log_write_failed='disk full'))
    elif mode == 'shared_tag':
        r.update(status='timeout')
        rows.append(dict(r, rid='history', task_id='outside', tag=r['rid'], experiment={'id': 'old'}))
    elif mode == 'tag_tie':
        rows.append(dict(r, tag='other'))
        usage.append(dict(usage[0], tag='other', input_tokens=1000000))
    else:
        del usage[0]['output_tokens']
    accepted = mode in ('old_marker', 'missing_tokens')
    pair = report(tmp_path, cfg, rows, usage=usage, frozen=True)
    assert stage_ok(tmp_path, cfg, rows, monkeypatch) is accepted
    check_decision(pair, card(tmp_path, monkeypatch, frozen=True), accepted)
    assert pair['n_items'] == 32 and pair['cost_n_items'] == (32 if mode == 'old_marker' else 31)
    data = json.loads((tmp_path / 'report.json').read_bytes())
    obs = next(x for x in data['overview'] if x['arm'] == 'std')
    assert obs['usage_ok'] == pair['cost_n_items']
    assert obs['requests'] == 32 + int(mode == 'recovered') - int(mode in ('shared_tag', 'tag_tie'))
    if not accepted:
        assert ('归属' if mode in ('shared_tag', 'tag_tie') else '写入失败') in str(pair['design_issues'])


@pytest.mark.parametrize('key,change', [
    ('max_parallel', {'max_parallel': 8}),
    ('slots_per_arm', {'run_conditions': {'slots_per_arm': 1}}),
    ('slot_shards', {'concurrency': {'slot_shards': 10}}),
    ('unverified', {'unverified': True}), ('resampled', {'resampled': 1}),
    ('experiment', {'experiment': {'id': 'test', 'environment_id': 'a'}}),
    ('model', {'model': 'a'}), ('plan', {'plan': {}}), ('host', {'host': 'another'}),
])
def test_tied_latest_evidence_survives_freeze_in_either_order(tmp_path, monkeypatch, key, change):
    cfg, rows = dataset(tmp_path)
    for r in rows:
        r.update(max_parallel=6, slots_per_arm=2, slot_shards=2)
    usage = responses(rows)
    rows.append(dict(rows[0], **change))
    live = report(tmp_path, cfg, rows, usage=usage)
    assert not stage_ok(tmp_path, cfg, rows, monkeypatch)
    frozen = report(tmp_path, cfg, rows[::-1], usage=usage, frozen=True)
    assert not stage_ok(tmp_path, cfg, rows, monkeypatch)
    assert frozen['design_issues'] == live['design_issues'] and key in str(live['design_issues'])
    check_decision(frozen, card(tmp_path, monkeypatch, frozen=True), False)
    assert frozen['wall_n_items'] == (0 if key in ('max_parallel', 'slots_per_arm', 'slot_shards') else 32)
    assert frozen['cost_n_items'] == frozen['n_items'] == 32
    meta = json.loads((tmp_path / 'report.json').read_bytes())['meta']
    assert key in meta['evidence_conflicts'][0]['kinds']


def test_identical_latest_and_older_disputed_grade_do_not_poison_replay(tmp_path, monkeypatch):
    cfg, rows = dataset(tmp_path)
    for r in rows:
        r.update(max_parallel=6, graded_at=5)
    usage = responses(rows)
    rows += [rows[0].copy(), dict(rows[0], active_shards=1),
             dict(rows[0], graded_at=4, max_parallel=8, unverified=True, resampled=1)]
    pair = report(tmp_path, cfg, rows, usage=usage, frozen=True)
    assert stage_ok(tmp_path, cfg, rows, monkeypatch)
    check_decision(pair, card(tmp_path, monkeypatch, frozen=True), True)
    assert pair['wall_n_items'] == 32
    assert not json.loads((tmp_path / 'report.json').read_bytes())['meta']['evidence_conflicts']


@pytest.mark.parametrize('marker', [b'{"tag":', b'{}', b'{"tag": []}', b'{"tag":" "}'])
def test_unattributed_error_marker_prevents_inference(tmp_path, monkeypatch, marker):
    cfg, rows = dataset(tmp_path)
    _ledger(tmp_path / 'results_x.jsonl', rows)
    _ledger(tmp_path / 'usage_x.jsonl', responses(rows))
    (tmp_path / 'usage_x.jsonl.errors.jsonl').write_bytes(marker)
    assert not stage_ok(tmp_path, cfg, rows, monkeypatch)
    analyze.load(tmp_path, analyze.PRICE_DEFAULT)
    _, issues = analyze.comparison_conditions(analyze.VERSIONED)
    assert '写入失败' in str(issues)
    if marker == b'{"tag":':
        # CLI 还会在读取损坏账本时提前拒绝。
        with pytest.raises(SystemExit, match='损坏'):
            snapshot.export_snapshot(str(tmp_path), 'std', tmp_path / 'snap.json')
    else:
        pair = report(tmp_path, cfg, rows, frozen=True)
        sc = card(tmp_path, monkeypatch, frozen=True)
        assert '不下结论' in pair['non_inferior'] and '写入失败' in str(pair['design_issues'])
        assert 'B' in sc['inference_suppressed_arms'] and 'B' not in sc['cost']
        assert pair['n_items'] == 32 and pair['cost_n_items'] == 0


def test_replay_cannot_hide_retries_known_at_freeze(tmp_path, monkeypatch):
    cfg, rows = dataset(tmp_path)
    usage = responses(rows)
    before = report(tmp_path, cfg, rows, usage=usage + [dict(tag=rows[1]['rid'], status=503)] * 2, frozen=True)
    assert '2/66' in str(before['design_issues'])
    replay = report(tmp_path, cfg, rows, usage=usage, extra=('--baseline', str(tmp_path / 'snap.json')))
    check_decision(replay, card(tmp_path, monkeypatch, frozen=True), False)
    assert '计数冲突' in str(replay['design_issues'])


def test_platform_filter_does_not_resolve_same_answer_conflict(tmp_path):
    cfg, rows = dataset(tmp_path)
    usage = responses(rows)
    rows.append(dict(rows[0], host='windows'))
    pair = report(tmp_path, cfg, rows, usage=usage, extra=('--platform', 'linux'))
    assert 'host' in str(pair['design_issues']) and '不下结论' in pair['non_inferior']
    rows[-1].update(rid='independent')
    pair = report(tmp_path, cfg, rows, usage=usage, extra=('--platform', 'linux'))
    assert pair['non_inferior'] == '是'


@pytest.mark.parametrize('fault, reason', [
    ('plan_tie', '计划冲突'), ('wrong_interval', '计划冲突'), ('attempt_tie', '计划冲突'),
    ('missing_log', '成功响应'), ('only_503', '成功响应'),
    ('missing_model', '服务端模型'), ('other_model', '服务端模型'),
    ('different_plan', '计划冲突'), ('status_tie', '作答状态冲突'),
])
def test_stage_cannot_drop_a_disputed_peer(tmp_path, monkeypatch, fault, reason):
    cfg, ab = dataset(tmp_path)
    cfg['arms']['C'] = {}
    plan = provenance.plan_stamp(cfg, [r['task_id'] for r in ab])
    for r in ab:
        r['plan'] = plan
    b = [r for r in ab if r['arm'] == 'B']
    c = [dict(r, arm='C', rid='C-' + r['rid']) for r in b]
    rows = ab + c
    usage = responses(rows)
    first = c[0]
    if fault in ('plan_tie', 'attempt_tie'):
        copies = [first, dict(first, plan=None)]
        if fault == 'attempt_tie':
            _ledger(tmp_path / 'attempts_C.jsonl', copies)
        else:
            rows.append(copies[1])
        usage += [dict(tag=first['rid'], status=503)] * 2
    elif fault == 'wrong_interval':
        first['plan'] = dict(plan, schedule=dict(plan['schedule'], C=[['stage1', False, 1]]))
    elif fault == 'different_plan':
        first['plan'] = dict(plan, margin=7)
        usage += [dict(tag=first['rid'], status=503)] * 2
    elif fault == 'status_tie':
        rows.append(dict(first, status='timeout', **{'pass': False}))
        usage = [u for u in usage if u['tag'] != first['rid']]
    elif fault in ('missing_model', 'other_model'):
        usage[-1]['resp_model'] = 'other' if fault == 'other_model' else None
    else:
        usage = [u for u in usage if u['tag'] != first['rid']]
        if fault == 'only_503':
            # 只有一次失败，单看 1/96 也会错误通过。
            usage.append(dict(tag=first['rid'], status=503))
    live = report(tmp_path, cfg, rows, usage=usage)
    assert not stage_ok(tmp_path, cfg, rows, monkeypatch)
    check_decision(live, card(tmp_path, monkeypatch), False)
    assert reason in str(live['design_issues'])
    if fault in ('plan_tie', 'attempt_tie', 'different_plan'):
        assert '2/98' in str(live['design_issues'])
    frozen = report(tmp_path, cfg, rows[::-1], frozen=True, usage=usage)
    assert not stage_ok(tmp_path, cfg, rows, monkeypatch)
    (tmp_path / 'attempts_C.jsonl').unlink(missing_ok=True)
    replay = report(tmp_path, cfg, b, extra=('--baseline', str(tmp_path / 'snap.json')))
    assert replay['design_issues'] == frozen['design_issues'] == live['design_issues']
    check_decision(replay, card(tmp_path, monkeypatch, frozen=True), False)


@pytest.mark.parametrize('stages', [
    [['stage1', 0.0, 1]], [['stage1', False, 1]], [['stage1', -1, 1]], [['stage1', 0, 0]],
    [['stage1', 0, 1], ['stage2', 0, 2]], [['stage1', 0, 1], ['stage1', 1, 2]],
])
def test_stage_requires_an_unambiguous_integer_interval(tmp_path, monkeypatch, stages):
    cfg, rows = dataset(tmp_path)
    rows[0]['plan']['schedule']['std'] = stages
    live = report(tmp_path, cfg, rows)
    assert not stage_ok(tmp_path, cfg, rows, monkeypatch)
    frozen = report(tmp_path, cfg, rows, frozen=True)
    for pair in (live, frozen):
        assert '不下结论' in pair['non_inferior'] and '无效区间' in str(pair['design_issues'])
    check_decision(frozen, card(tmp_path, monkeypatch, frozen=True), False)


def test_result_does_not_erase_conflicting_original_attempts(tmp_path, monkeypatch):
    cfg, rows = dataset(tmp_path)
    original = dict(rows[0], max_parallel=6)
    copies = [original, dict(original, unverified=True, max_parallel=2)]
    for frozen in (False, True):
        _ledger(tmp_path / 'attempts_std.jsonl', copies)
        pair = report(tmp_path, cfg, rows, frozen=frozen)
        check_decision(pair, card(tmp_path, monkeypatch, frozen=frozen), False)
        assert all(k in str(pair['design_issues']) for k in ('unverified', 'max_parallel'))
        conflicts = json.loads((tmp_path / 'report.json').read_bytes())['meta']['evidence_conflicts']
        assert conflicts[0]['source'] == 'attempts' and conflicts[0]['n_records'] == 2
        assert pair['wall_n_items'] == 0 and not stage_ok(tmp_path, cfg, rows, monkeypatch)
        copies.reverse()
    _ledger(tmp_path / 'attempts_std.jsonl', [original, original])
    assert report(tmp_path, cfg, rows)['non_inferior'] == '是'


@pytest.mark.parametrize('key, value', [('unverified', True), ('max_parallel', 2), ('cluster', 'other'), ('task_sha', 'another'),
                                         ('leak_suspect', True), ('ts', 2), ('graded', False)])
def test_result_must_match_the_single_original_attempt(tmp_path, monkeypatch, key, value):
    cfg, rows = dataset(tmp_path)
    for r in rows:
        r['max_parallel'] = 6
    _ledger(tmp_path / 'attempts_std.jsonl', [dict(rows[0], **{key: value})])
    for frozen in (False, True):
        pair = report(tmp_path, cfg, rows, frozen=frozen)
        check_decision(pair, card(tmp_path, monkeypatch, frozen=frozen), False)
        assert key in str(pair['design_issues']) and not stage_ok(tmp_path, cfg, rows, monkeypatch)
        assert pair['wall_n_items'] == (0 if key == 'max_parallel' else 32)


def test_missing_score_condition_cannot_erase_a_known_attempt_limit(tmp_path):
    cfg, rows = dataset(tmp_path)
    rows[1]['max_parallel'] = 6
    _ledger(tmp_path / 'attempts_std.jsonl', [dict(rows[0], concurrency={'max_parallel': 2})])
    pair = report(tmp_path, cfg, rows, frozen=True)
    assert 'max_parallel' in str(pair['design_issues']) and pair['wall_n_items'] == 0
    assert '不下结论' in pair['non_inferior']


@pytest.mark.parametrize('contradiction, both', [('a', False), ('a', True), ('z', True)])
def test_tied_cluster_cannot_create_a_tenth_independent_cluster(tmp_path, monkeypatch, contradiction, both):
    cfg, rows = dataset(tmp_path)
    for row in rows:
        if both or row['arm'] == 'std':
            row['cluster'] = 'group' + str(int(row['task_id'][1:]) % 9)
    usage = responses(rows)
    rows.append(dict(rows[0], cluster=contradiction))
    for frozen in (False, True):
        pair = report(tmp_path, cfg, rows, frozen=frozen, usage=usage)
        assert 'cluster' in str(pair['design_issues'])
        if both:
            assert pair['n_clusters'] == 9
        check_decision(pair, card(tmp_path, monkeypatch, frozen=frozen), False)
        rows.reverse()


def test_frozen_peer_cannot_move_retries_to_another_planned_stage(tmp_path, monkeypatch):
    cfg, ab = dataset(tmp_path, stop='stage2', repeats=2)
    cfg['arms']['C'] = {}
    plan = provenance.plan_stamp(cfg, [r['task_id'] for r in ab])
    for r in ab:
        r['plan'] = plan
    c = [dict(r, arm='C', rid='C-' + r['rid']) for r in ab if r['arm'] == 'B']
    usage = responses(ab + c)
    usage.extend([dict(tag=c[0]['rid'], status=503)] * 2 + responses([c[1]]) * 4)
    live = report(tmp_path, cfg, ab + c, frozen=True, usage=usage)
    assert '2/98' in str(live['design_issues'])
    path = tmp_path / 'snap.json'
    snap = json.loads(path.read_bytes())
    peer = next(p for p in snap['stage_peers'] if p['tag'] == c[0]['rid'])
    assert peer['rep'] == 0 and peer['stage'] == 'stage1'
    peer['stage'] = 'stage2'
    path.write_text(json.dumps(snap))
    pair = report(tmp_path, cfg, [r for r in ab if r['arm'] == 'B'], extra=('--baseline', path))
    assert '计划冲突' in str(pair['design_issues']) and '2/98' in str(pair['design_issues'])
    check_decision(pair, card(tmp_path, monkeypatch, frozen=True), False)


def test_frozen_peer_status_cannot_be_rewritten_by_a_new_score(tmp_path, monkeypatch):
    cfg, rows = dataset(tmp_path)
    rows[1].update(status='timeout', **{'pass': False})
    original = report(tmp_path, cfg, rows, frozen=True)
    assert not original['design_issues'] and original['delta_pp'] < 0
    rows[1].update(status='ok', graded_at=10, **{'pass': True})
    pair = report(tmp_path, cfg, [r for r in rows if r['arm'] == 'B'], extra=('--baseline', tmp_path / 'snap.json'))
    assert '作答状态冲突' in str(pair['design_issues'])
    check_decision(pair, card(tmp_path, monkeypatch, frozen=True), False)


def test_legacy_diagnostic_snapshot_checks_original_digest_before_filtering(tmp_path):
    cfg, rows = dataset(tmp_path)
    report(tmp_path, cfg, rows, frozen=True)
    path = tmp_path / 'snap.json'
    snap = json.loads(path.read_bytes())
    diag = dict(snap['records'][0], task_id='code-poly-python-grep', rid='old-grep')
    snap['records'].append(diag)
    snap['n_records'] += 1
    snap['n_tasks'] += 1
    snap['suite_sha256'] = snapshot._suite_digest(snap['records'])
    path.write_text(json.dumps(snap), encoding='utf-8')
    with pytest.raises(SystemExit, match='无效或未判分'):
        snapshot.load_snapshot_versioned(path)
    del snap['stage_peers'], snap['n_stage_peers']
    path.write_text(json.dumps(snap), encoding='utf-8')
    meta, kept = snapshot.load_snapshot_versioned(path)
    assert len(kept) == 32 and meta['n_excluded'] == 1 and snapshot.inference_issues(meta)
    assert meta['excluded'][0]['task_id'] == diag['task_id']
    pair = report(tmp_path, cfg, rows, extra=('--baseline', str(path)))
    assert pair['n_items'] == 32 and '不下结论' in pair['non_inferior']
    diag['task_sha'] = 'edited'
    path.write_text(json.dumps(snap), encoding='utf-8')
    with pytest.raises(SystemExit, match='摘要'):
        snapshot.load_snapshot_versioned(path)


def test_status_does_not_count_stale_scores(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bench, 'ROOT', str(tmp_path))
    runs = tmp_path / 'runs'
    runs.mkdir()
    _, rows = dataset(tmp_path)
    _ledger(runs / 'results_x.jsonl', rows[:2])
    _ledger(runs / 'attempts_x.jsonl', rows[:2])
    _ledger(runs / '_regrade_failures.jsonl', [{'stale_score': provenance.digest(rows[0])}])
    bench.cmd_status(None)
    status = capsys.readouterr().out
    assert '1 份答卷待评分' in status and 'std 已跑' not in status and 'B 已跑 1 次、对 1' in status
    assert 'std 待评分 1 份，已评 0 次、对 0' in status


@pytest.mark.parametrize('container', ['experiment', 'run_conditions', 'concurrency'])
def test_resume_checks_nested_conditions(container):
    row = {'experiment': {'id': 'trial'}, 'arm': 'std', 'max_parallel': 6}
    row.setdefault(container, {})['max_parallel'] = 2
    errors = provenance.execution_conflicts([row], 'trial', {'max_parallel': 6}, {'std': 1}, 1)
    assert len(errors) == 1 and 'max_parallel' in errors[0]


def test_mixed_calibration_ids_use_the_configured_code_time_scale(tmp_path, monkeypatch):
    import os
    import shutil
    from types import SimpleNamespace
    import answers
    import grade_runs
    import outcomes

    monkeypatch.setenv('DSHB_GRADE_TIME_SCALE', '1')
    cfg, rows = dataset(tmp_path)
    cfg['grade_time_scale'] = 1.5
    tid = 'code-poly-python-grade-school'
    task = B.parent / 'tasks' / tid
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(task))
    with outcomes.grading_scale(1.5):
        for row, role in zip(rows[:2], ('main', None)):
            row.update(task_id=tid, task_sha=sha,
                       grading_id=grade_runs._expected_grading_id(task, calibration_role=role))
    assert rows[0]['grading_id'] != rows[1]['grading_id']
    tids = sorted({r['task_id'] for r in rows})
    (tmp_path / 'suite.json').write_text(json.dumps({'task_ids': tids}))
    plan = provenance.plan_stamp(cfg, tids)
    for row in rows:
        row['plan'] = plan
    pair = report(tmp_path, cfg, rows, frozen=True)
    assert pair['n_items'] == 32
    check_decision(pair, card(tmp_path, monkeypatch, frozen=True), True)
    assert os.environ['DSHB_GRADE_TIME_SCALE'] == '1'
    assert report(tmp_path, dict(cfg, grade_time_scale=1), rows)['n_items'] == 31

    pre = tmp_path / 'runs_pre'
    pre.mkdir()
    _ledger(pre / 'results_std_r0.jsonl', [rows[0], dict(rows[1], arm='std', rep=1)])
    _ledger(pre / 'usage_std.jsonl', responses(rows[:2]))
    with answers.view(task) as view:
        shutil.copytree(view, tmp_path / 'tasks' / tid)
    monkeypatch.setattr(bench, 'ROOT', str(tmp_path))
    monkeypatch.setattr(bench, 'TASKS', str(tmp_path / 'tasks'))
    config = tmp_path / 'pre.json'
    config.write_text(json.dumps(cfg))
    monkeypatch.setattr(bench, 'CONFIG', str(config))
    assert bench.cmd_calibrate(SimpleNamespace(dry=False, experiment=None)) == 0
    assert json.loads((tmp_path / 'manifest/final_ids.json').read_bytes())['pilot_passes'] == {tid: [True, True]}
    args = [sys.executable, '-B', '-X', 'utf8', str(B / 'sample_size.py'), '--pre', str(pre), '--sims', '2']
    assert subprocess.run([*args, '--time-scale', '1.5'], capture_output=True, timeout=45).returncode == 0
    assert subprocess.run(args, capture_output=True, timeout=45).returncode != 0
