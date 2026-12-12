"""原多臂基准的独立对照：合成账本，不依赖模型、账户或本地 config。"""
import json
import math
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
B = ROOT / 'bench'
sys.path.insert(0, str(B))
import analyze, bench, external_suite, grade, grade_runs, scorecard, snapshot, suites  # noqa: E402


def write(path, rows):
    path.write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')


def row(arm, tid, rep=0, passed=True, **kw):
    rid = f'{arm}-{tid}-{rep}'
    return {'arm': arm, 'task_id': tid, 'task_sha': 'v1', 'rep': rep, 'rid': rid, 'tag': rid,
            'ts': 1, 'status': 'ok', 'pass': passed, 'graded': True, 'detail': {}, 'wall_s': 1,
            'dimension': '知识', 'model': 'fake', 'host': 'linux', **kw}


def cli(script, *args, expected=0):
    p = subprocess.run([sys.executable, '-X', 'utf8', str(B / (script + '.py')), *map(str, args)],
                       encoding='utf-8', capture_output=True, timeout=60)
    assert p.returncode == expected, (p.stdout[-600:], p.stderr[-600:])
    return p


def report(root, *args):
    cli('analyze', '--runs', root, '--config', root / 'unused.json', '--out', root / 'report.md',
        '--json-out', root / 'data.json', *args)
    return json.loads((root / 'data.json').read_text(encoding='utf-8'))


def test_three_arms_missing_direction_and_cohort(tmp_path):
    # B 独缺第 2、3 题，基线独缺第 4 题。C 与基线对齐。B 的结果不应拿来与 C 排名。
    sample = [row(a, f'know-{i}') for a in ('std', 'C') for i in (1, 2, 3)]
    sample += [row('B', 'know-1', passed=False), row('B', 'know-4')]
    write(tmp_path / 'results_all.jsonl', sample)
    data = report(tmp_path)
    missing = {r['arm']: r for r in data['missing']}['B']
    assert (missing['arm_only_miss'], missing['base_only_miss']) == (2, 1)
    assert {r['arm']: r['delta_pp'] for r in data['paired']} == {'B': -100, 'C': 0}
    assert not data['meta']['same_paired_items']
    assert data['meta']['comparison_count'] == 2
    assert data['meta']['decision_conf'] == pytest.approx(.975)


def test_adjusted_primary_decision_is_not_nominal(tmp_path):
    # 40 个独立簇，1 道退步。第 2.5 百分位 = -7.5，调整后的第 1.25 百分位 = -10。
    sample = [row(a, f'know-{i}', passed=(a != 'B' or i != 0))
              for a in ('std', 'B') for i in range(40)]
    write(tmp_path / 'results_all.jsonl', sample)
    one = report(tmp_path, '--margin', 9)['paired'][0]
    assert one['item_ci'][0] == -7.5 and one['non_inferior'] == '是'
    write(tmp_path / 'results_all.jsonl', sample + [row('C', f'know-{i}') for i in range(40)])
    data = report(tmp_path, '--margin', 9)
    two = next(r for r in data['paired'] if r['arm'] == 'B')
    assert two['item_ci'][0] == -10 and two['non_inferior'] == '未能证明'
    assert 'Bonferroni' in (tmp_path / 'report.md').read_text(encoding='utf-8')


def test_interim_and_final_count_valid_failures(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, 'CONFIG', str(tmp_path / 'none'))
    cfg = {'stages': {'stage1': {'arms': ['std', 'B']}}}
    sample = [row('std', 'T'), row('B', 'T', status='timeout'), row('std', 'U'), row('B', 'U', status='exit2')]
    write(tmp_path / 'results_all.jsonl', sample)
    assert bench.paired_coverage(cfg, str(tmp_path)) == (2, 2)
    assert report(tmp_path)['paired'][0]['delta_pp'] == -100


@pytest.mark.parametrize('status', ['timeout', 'exit1', 'exit-9'])
def test_failed_run_cannot_win_from_completed_file(tmp_path, monkeypatch, status):
    (tmp_path / 'tasks' / 'T').mkdir(parents=True)
    att = row('std', 'T', status=status, task_sha=None)
    (tmp_path / '_logs' / att['rid'] / 'work').mkdir(parents=True)
    monkeypatch.setattr(grade, 'grade', lambda *a, **kw: {'pass': True, 'frac': 1, 'detail': {}, 'grading_id': 'g'})
    result = grade_runs.grade_one(att, str(tmp_path / 'tasks'), str(tmp_path))
    assert result['graded'] and not result['pass'] and result['frac'] == 0
    assert result['grading_id'] == 'g'
    assert result['detail']['artifact_pass'] is True


def test_invalid_legacy_rows_do_not_score(tmp_path):
    bad = [row('std', 'structure', detail={'mode': 'structural_only'}),
           row('std', 'not-bool', passed='false'), row('std', 'fault', status='provider_error')]
    assert not any(analyze.is_usable(r) for r in bad)
    write(tmp_path / 'results_all.jsonl', bad + [row('std', 'T', status='timeout')])
    analyze.load(str(tmp_path), analyze.PRICE_DEFAULT)
    assert list(analyze.VERSIONED['std'].values())[0]['pass'] is False


def test_complete_cost_per_item_not_cherry_picked_repeats(tmp_path):
    sample = [row(a, tid, r) for a in ('std', 'B') for tid in ('T', 'U') for r in range(2)]
    write(tmp_path / 'results_all.jsonl', sample)
    # T 的候选臂漏一遍，另一遍为 900。U 每遍100，只有 U 可以比较。
    write(tmp_path / 'usage_all.jsonl', [{'tag': r['tag'], 'input_tokens': 900 if r['tag'] == 'B-T-0' else 100,
                                         'output_tokens': 0, 'status': 200} for r in sample if r['tag'] != 'B-T-1'])
    p = report(tmp_path)['paired'][0]
    assert (p['tok_ratio'], p['cost_ratio']) == (1, 1)
    assert (p['n_items'], p['cost_n_items']) == (2, 1)
    cli('scorecard', '--runs', tmp_path, '--out', tmp_path / 'sc', '--config', tmp_path / 'none')
    cost = json.loads((tmp_path / 'sc.json').read_text(encoding='utf-8'))['cost']['B']
    assert cost['n_items'] == 1 and cost['cost_ratio'] == 1


@pytest.mark.parametrize('bad', [
    dict(prompt_tokens=10, prompt_cache_hit_tokens=8, prompt_cache_miss_tokens=8, completion_tokens=1),
    dict(prompt_tokens=10, prompt_cache_hit_tokens=-1, completion_tokens=2),
    dict(input_tokens=10, output_tokens=2, cache_creation_input_tokens=3,
         cache_creation={'ephemeral_1h_input_tokens': 5}),
])
def test_impossible_usage_is_not_a_complete_bill(bad):
    assert analyze.usage_token_counts(bad) is None


def test_invalid_optional_price(tmp_path):
    cfg = tmp_path / 'c.json'
    cfg.write_text(json.dumps({'pricing_cny_per_mtok': dict(analyze.PRICE_DEFAULT, cache_write_1h=-1)}))
    with pytest.raises(SystemExit):
        analyze.load_price(str(cfg))


def test_scorecard_honours_declared_cluster_and_ci(tmp_path):
    write(tmp_path / 'results_all.jsonl', [row(a, 'know-' + t, passed=a == 'B', cluster='one-template')
                                             for a in ('std', 'B') for t in '123'])
    cli('scorecard', '--runs', tmp_path, '--config', tmp_path / 'none', '--out', tmp_path / 'sc', '--conf', '.9')
    sc = json.loads((tmp_path / 'sc.json').read_text(encoding='utf-8'))['result']
    info = sc['delta_info']['B']['知识问答']
    assert info['cluster_ci'] is None and info['p'] == 1
    md = (tmp_path / 'sc.md').read_text(encoding='utf-8')
    assert '90%CI' in md and '95%CI' not in md


def test_scorecard_family_includes_all_candidates():
    # 独立 3 簇同向，双侧精确符号翻转 p=2/8。两个候选臂一个轴，Holm 后为 1/2。
    scores = {a: {f'know-{i}': float(a != 'std') for i in range(3)} for a in ('std', 'B', 'C')}
    sc = scorecard.compute(scores, {}, 'std', n_boot=100, adjust='holm')
    assert sc['adjust']['delta_conf'] == pytest.approx(.975)
    for a in ('B', 'C'):
        info = sc['delta_info'][a]['知识问答']
        assert (info['p'], info['p_adj']) == (.25, .5)


def test_snapshots_retain_quality_flags_and_reject_duplicates(tmp_path):
    write(tmp_path / 'results_all.jsonl', [row('std', 'T', unverified=True, resampled=2), row('B', 'T')])
    path = tmp_path / 'base.json'
    snap = snapshot.export_snapshot(str(tmp_path), 'std', str(path))
    data = report(tmp_path, '--baseline', path)
    assert data['meta']['unverified']['std'] == 1
    assert data['meta']['resampled']['std'] == {'rows': 1, 'cleared': 2}
    snap['records'].append(dict(snap['records'][0], **{'pass': False}))
    path.write_text(json.dumps(snap), encoding='utf-8')
    with pytest.raises(SystemExit):
        snapshot.load_snapshot_versioned(str(path), 'std')


def test_no_pre_mixing_or_resurrection(tmp_path):
    fp = tmp_path / 'results_std_r0.jsonl'
    write(fp, [row('std', 'T', experiment={'id': 'e1'}), row('std', 'T', 1, experiment={'id': 'e2'})])
    with pytest.raises(SystemExit):
        analyze.pre_pass_rates([str(fp)], 'std')
    write(fp, [row('std', 'T', task_sha='old'), row('std', 'T', task_sha='new', ts=10, graded=False)])
    assert analyze.pre_pass_rates([str(fp)], 'std') == {}


def test_calibrated_power_only_uses_selected_items(tmp_path):
    logs = []
    for tid, role in [('A', 'main'), ('B', 'main'), ('C', 'reserve'), ('D', 'reserve')]:
        d = tmp_path / 'tasks' / tid
        d.mkdir(parents=True)
        (d / 'task.json').write_text(json.dumps(dict(task_id=tid, source='audit', role=role)))
        sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(d)))
        logs += [row('std', tid, i, passed=(tid != 'B'), task_sha=sha) for i in (0, 1)]
    fp = tmp_path / 'results_std_r0.jsonl'
    write(fp, logs)
    dst = tmp_path / 'cal.json'
    args = ('--tasks', tmp_path / 'tasks', '--runs', tmp_path, '--out', dst)
    cli('calibrate', *args)
    assert set(json.loads(dst.read_text(encoding='utf-8'))['pilot_passes']) == {'A', 'C'}
    write(fp, logs + [dict(logs[0], ts=2, graded=False)])
    cli('calibrate', *args, expected=2)


@pytest.mark.parametrize('batch, expected', [('base', 87), ('hard2', 16), ('plugin_v1', 10)])
def test_real_batch_selection_before_network(monkeypatch, batch, expected):
    cfg = json.loads((ROOT / 'config.example.json').read_text(encoding='utf-8'))
    monkeypatch.setattr(bench, 'cfg_load', lambda: cfg)
    monkeypatch.setattr(bench, 'gated', lambda c, a: c)
    monkeypatch.setattr(bench.run_bench, 'prepare_experiment', lambda c: c)
    selected = []

    def capture(*args, **kw):
        selected.extend(kw['only'])
        return False

    monkeypatch.setattr(bench, 'run_slots', capture)
    args = SimpleNamespace(batch=batch, no_gate=True)
    assert bench.cmd_stage(args, 'stage1') == 1
    assert len(selected) == expected


def test_duplicate_identifiers_rejected(tmp_path):
    p = tmp_path / 'suite.json'
    p.write_text(json.dumps({'task_ids': ['T', 'T']}))
    with pytest.raises(SystemExit):
        suites.load_suite(str(p))
    for name in ['one', 'two']:
        (tmp_path / name).mkdir()
        (tmp_path / name / 'task.json').write_text(json.dumps({'task_id': 'T', 'source': 'audit'}))
    with pytest.raises(SystemExit):
        external_suite.load_tasks_from_dir(str(tmp_path))


def test_nonfinite_external_scale_rejected():
    with pytest.raises(ValueError):
        grade.external_score({'passed': True, 'score': math.inf, 'score_max': math.inf}, {}, 0)


def test_mock_distinguishes_every_repeated_prompt(monkeypatch):
    from collections import defaultdict
    import prompting
    monkeypatch.syspath_prepend(str(B / 'mock'))
    import fake_dsh
    variants = defaultdict(list)
    for task in external_suite.load_tasks_from_dir(str(ROOT / 'tasks')):
        variants[prompting.render(task)].append(task)
    checked = 0
    for prompt, group in variants.items():
        if len(group) > 1:
            for task in group:
                monkeypatch.chdir(Path(task['_task_dir']) / 'workspace')
                found = fake_dsh.find_task(str(ROOT), prompt)
                assert found['task_id'] == task['task_id']
                checked += 1
    assert checked >= 32


def test_repeated_prune_is_counted_once():
    import events
    e = {'type': 'compaction/prune', 'data': {'shadowedSeqs': [10], 'shadowedTokens': 35}}
    stats = events.analyze_events([e, e])
    assert (stats['pruned_count'], stats['pruned_tokens']) == (1, 35)


def test_session_only_final_and_status_are_not_discarded(tmp_path):
    import events
    write(tmp_path / 'session.jsonl', [{'type': 'status'}, {'type': 'final'}])
    stats = events.summarize_run(None, str(tmp_path))
    assert stats['final'] and stats['status_events'] == 1


@pytest.mark.parametrize('difference', ['item', 'rep', 'platform', 'grading', 'interim', 'multi-version'])
def test_no_confirmatory_claim_when_design_is_not_comparable(tmp_path, difference):
    a = [row('std', f'T{i}') for i in range(32)]
    b = [row('B', f'T{i}') for i in range(32)]
    args = []
    if difference == 'item':
        b.pop()
    if difference == 'rep':
        b.append(row('B', 'T0', rep=1))
    if difference == 'platform':
        b[0]['host'] = 'windows'
    if difference == 'grading':
        b[0]['grading_id'] = 'other'
    if difference == 'interim':
        args = ['--interim', '--conf', '.99']
    if difference == 'multi-version':
        a.append(row('std', 'T0', task_sha='v2'))
        b.append(row('B', 'T0', task_sha='v2'))
    write(tmp_path / 'results_all.jsonl', a + b)
    pair = report(tmp_path, *args)['paired'][0]
    assert pair['delta_pp'] == 0 and '不下结论' in pair['non_inferior']


def test_equal_size_but_different_subsets_are_not_ranked(tmp_path):
    write(tmp_path / 'results_all.jsonl', [row('std', 'A'), row('std', 'B'), row('arm1', 'A'), row('arm2', 'B')])
    meta = report(tmp_path)['meta']
    assert meta['same_paired_items'] is False and meta['same_runs'] is False


def test_disallow_empty_stage_and_unknown_arm_before_gate(monkeypatch):
    cfg = {'arms': {'std': {}}, 'stages': {}}
    monkeypatch.setattr(bench, 'cfg_load', lambda: cfg)
    monkeypatch.setattr(bench, 'health_gate', lambda c: pytest.fail('must not contact provider'))
    for arms, end in [(['std'], 0), ([], 2), (['std', 'unknown'], 2), (['std', 'std'], 1)]:
        cfg['stages']['stage1'] = dict(arms=arms, rep_from=0, rep_to=end)
        assert bench.cmd_stage(SimpleNamespace(), 'stage1') == 2


def test_pre_empty_pool_is_not_scheduled(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, 'TASKS', str(tmp_path))
    monkeypatch.setattr(bench, 'cfg_load', lambda: {'arms': {'std': {}}})
    monkeypatch.setattr(bench, 'health_gate', lambda c: pytest.fail('must not contact provider'))
    assert bench.cmd_pre(SimpleNamespace(slots=1)) == 2


def test_stage_external_batch_and_http_success(tmp_path):
    d = tmp_path / 'tasks' / 'T'
    d.mkdir(parents=True)
    (d / 'task.json').write_text(json.dumps(dict(task_id='T', source='x', batch='pilot')))
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(d)))
    assert bench.batch_selection({}, str(d.parent), 'all', 'pilot', None) == ('all', {'T'})
    r = row('std', 'T', task_sha=sha)
    write(tmp_path / 'results_std_r0.jsonl', [r])
    write(tmp_path / 'usage_std_r0.jsonl', [{'status': 201, 'tag': r['tag']}])
    assert bench.stage_summary({}, [('std', [0])], str(tmp_path), tasks_dir=str(d.parent))
    write(tmp_path / 'usage_std_r0.jsonl', [{'status': 200, 'tag': r['tag'], 'resp_model': 'other'}])
    assert not bench.stage_summary({'model_version_expected': 'pin'}, [('std', [0])], str(tmp_path), tasks_dir=str(d.parent))
    write(tmp_path / 'results_std_r0.jsonl', [dict(r, graded=False)])
    assert not bench.stage_summary({}, [('std', [0])], str(tmp_path), tasks_dir=str(d.parent))


def test_latest_regrade_beats_later_file_order(tmp_path):
    r = row('std', 'T')
    write(tmp_path / 'results_a.jsonl', [dict(r, graded_at=2)])
    write(tmp_path / 'results_z.jsonl', [dict(r, graded_at=1, **{'pass': False})])
    got = analyze.load(str(tmp_path), analyze.PRICE_DEFAULT)
    assert got['std']['T', 0]['pass'] is True


@pytest.mark.parametrize('args', [('--margin', 'nan'), ('--min-items', '0'), ('--min-clusters', '-1')])
def test_invalid_decision_options(tmp_path, args):
    cli('analyze', '--runs', tmp_path, '--config', tmp_path / 'none', *args, expected=2)


@pytest.mark.parametrize('flag', [{'unverified': True}, {'resampled': 1}])
def test_quality_flags_prevent_official_claim(tmp_path, flag):
    data = [row(arm, f'T{i}') for arm in ('std', 'B') for i in range(32)]
    data[0].update(flag)
    write(tmp_path / 'results_all.jsonl', data)
    pair = report(tmp_path)['paired'][0]
    assert pair['delta_pp'] == 0 and '不下结论' in pair['non_inferior']


def test_pending_attempt_cannot_resurrect_a_score(tmp_path):
    records = [row(arm, f'T{i}') for arm in ('std', 'B') for i in range(32)]
    write(tmp_path / 'results_all.jsonl', records)
    att = row('B', 'T1', ts=3, rid='new', passed=None, detail={'pending': True})
    write(tmp_path / 'attempts_B_r0.jsonl', [att])
    pair = report(tmp_path)['paired'][0]
    assert pair['n_items'] == 31 and '不下结论' in pair['non_inferior']
    write(tmp_path / 'results_B_r0.jsonl', [dict(att, detail={}, graded_at=4, **{'pass': False})])
    pair = report(tmp_path)['paired'][0]
    assert pair['n_items'] == 32 and pair['delta_pp'] < 0 and not pair['design_issues']


def test_common_omissions_and_unobserved_arm(tmp_path):
    write(tmp_path / 'results_all.jsonl', [row(a, f'T{i}') for a in ('std', 'B') for i in range(32)])
    suite = tmp_path / 'cases.json'
    suite.write_text(json.dumps({'task_ids': [f'T{i}' for i in range(33)]}))
    cfg = tmp_path / 'plan.json'
    cfg.write_text(json.dumps({'arms': {'std': {}, 'B': {}, 'C': {}},
                               'stages': {'stage1': {'rep_from': 0, 'rep_to': 2}}}))
    data = report(tmp_path, '--config', cfg, '--suite', suite)
    assert data['meta']['comparison_arms'] == ['B', 'C'] and not data['meta']['same_runs']
    assert '不下结论' in data['paired'][0]['non_inferior']
    issues = ' '.join(data['paired'][0]['design_issues'])
    assert '1 题未能配对' in issues and 'stage1' in issues
    assert '| B | 32' in (tmp_path / 'report.md').read_text(encoding='utf-8').split('## 与「std」')[1].split('\n\n>')[0]


def test_external_id_prefix_and_common_omission(tmp_path):
    root = tmp_path / 'external'
    rows = []
    for i in range(3):
        d = root / f'know-{i}'
        d.mkdir(parents=True)
        (d / 'task.json').write_text(json.dumps({'task_id': d.name, 'source': 'my-suite', 'grader': 'exact_int'}))
        sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(d)))
        if i < 2:
            rows.extend(row(arm, d.name, task_sha=sha) for arm in ('std', 'B'))
    write(tmp_path / 'results_all.jsonl', rows)
    cli('scorecard', '--suite-dir', root, '--runs', tmp_path, '--out', tmp_path / 'sc', '--config', tmp_path / 'none')
    card = json.loads((tmp_path / 'sc.json').read_text(encoding='utf-8'))['result']
    assert card['n_items'] == {'外部套件': 2} and card['overall_basis'] == 'external'
    pair = report(tmp_path, '--suite-dir', root, '--min-items', 2)['paired'][0]
    assert '不下结论' in pair['non_inferior'] and pair['design_issues']


def test_regrading_does_not_hide_the_latest_error(tmp_path):
    att = row('std', 'T')
    latest = {('std', 'T', 0): att}
    write(tmp_path / 'results_z.jsonl', [dict(att, graded_at=2)])
    write(tmp_path / 'results_a.jsonl', [dict(att, graded=False, status='work_missing', graded_at=3)])
    assert bench._verify_graded_results(str(tmp_path), list(latest), latest) == ([], list(latest))


@pytest.mark.parametrize('model', ['unexpected', None])
def test_official_traffic_requires_pinned_response_model(tmp_path, model):
    exp = {'id': 'one', 'model_version_expected': 'pinned'}
    data = [row(a, f'T{i}', experiment=exp) for a in ('std', 'B') for i in range(32)]
    write(tmp_path / 'results_all.jsonl', data)
    usage = [dict(status=200, tag=r['rid'], input_tokens=1, output_tokens=1, resp_model='pinned') for r in data]
    usage[0]['resp_model'] = model
    write(tmp_path / 'usage_all.jsonl', usage)
    pair = report(tmp_path)['paired'][0]
    assert '不下结论' in pair['non_inferior'] and '服务端模型' in ' '.join(pair['design_issues'])
    usage[0]['resp_model'] = 'pinned'
    write(tmp_path / 'usage_all.jsonl', usage)
    assert report(tmp_path)['paired'][0]['non_inferior'] == '是'


def test_paired_report_survives_empty_all_arm_intersection(tmp_path, monkeypatch):
    runs = tmp_path / 'runs'
    runs.mkdir()
    write(runs / 'results_all.jsonl', [row('std', 'A'), row('std', 'B'), row('arm1', 'A'), row('arm2', 'B')])
    monkeypatch.setattr(bench, 'ROOT', str(tmp_path))
    monkeypatch.setattr(bench, 'CONFIG', str(tmp_path / 'cfg.json'))
    monkeypatch.setattr(bench, 'cfg_load', lambda: {})
    stale = tmp_path / 'scorecard.json'
    stale.write_text('{"result":{"stale_scorecard":true}}')
    assert bench.cmd_report(SimpleNamespace()) == 0
    data = json.loads((runs / '_report_data.json').read_text(encoding='utf-8'))
    assert len(data['paired']) == 2 and data['meta']['scorecard_n_items'] == 0
    assert 'stale_scorecard' not in (tmp_path / 'report.html').read_text(encoding='utf-8')


def test_smoke_invalid_arm_never_starts_a_probe(monkeypatch):
    cfg = {'arms': {'std': {}, 'off': {'enabled': False}}, 'smoke_tasks': ['T']}
    monkeypatch.setattr(bench, 'cfg_load', lambda: cfg)
    monkeypatch.setattr(bench, 'health_gate', lambda c: pytest.fail('must not contact provider'))
    for names in (['std', 'unknown'], ['off'], ['std', 'std']):
        assert bench.cmd_smoke(SimpleNamespace(arms=names)) == 2


def test_malformed_pilot_not_estimated_as_success(tmp_path):
    path = tmp_path / 'cal.json'
    path.write_text(json.dumps({'pilot_passes': {'t': ['false', 'true']}}))
    cli('sample_size', '--calibration', path, expected=2)
    cli('sample_size', '--sims', 0, expected=2)


def test_shared_rid_does_not_join_different_experiments(tmp_path):
    original = row('std', 'T', experiment={'id': 'first'})
    pending = dict(original, experiment={'id': 'second'}, ts=2, **{'pass': None})
    write(tmp_path / 'results_old.jsonl', [original])
    write(tmp_path / 'attempts_new.jsonl', [pending])
    key = ('std', 'T', 0)
    assert bench._verify_graded_results(str(tmp_path), [key], {key: pending}) == ([key], [])
    assert not analyze.load(str(tmp_path), analyze.PRICE_DEFAULT, experiment='second')
    assert [r['grade_status'] for r in analyze.EXCLUDED] == ['pending']
    # 答卷归档路径只含 rid；不能把同一目录猜成两个实验的不同答卷。
    p = cli('grade_runs', '--runs', tmp_path, '--regrade', expected=2)
    assert 'rid' in p.stdout + p.stderr and not list(tmp_path.glob('_regrade_backup_*'))


def test_cost_excludes_a_missing_run_even_if_all_remaining_rows_have_usage(tmp_path):
    sample = [row(a, tid, r) for a in ('std', 'B') for tid in ('T', 'U') for r in range(2)
              if (a, tid, r) != ('B', 'T', 1)]
    write(tmp_path / 'results_all.jsonl', sample)
    write(tmp_path / 'usage_all.jsonl', [dict(tag=r['tag'], input_tokens=900 if r['tag'] == 'B-T-0' else 100,
                                               output_tokens=0, status=200) for r in sample])
    pair = report(tmp_path)['paired'][0]
    assert (pair['n_items'], pair['cost_n_items'], pair['cost_ratio']) == (2, 1, 1)
    assert pair['design_issues']


def test_empty_calibration_cannot_overwrite_the_pool(tmp_path):
    tdir = tmp_path / 'tasks' / 'T'
    tdir.mkdir(parents=True)
    source = tdir / 'task.json'
    source.write_text(json.dumps({'task_id': 'T', 'source': 'audit', 'role': 'main'}), encoding='utf-8')
    before = source.read_bytes()
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(tdir)))
    write(tmp_path / 'results_std_r0.jsonl', [row('std', 'T', r, False, task_sha=sha) for r in (0, 1)])
    out = tmp_path / 'final.json'
    out.write_text('{}', encoding='utf-8')
    cli('calibrate', '--tasks', tdir.parent, '--runs', tmp_path, '--apply', '--out', out, expected=2)
    assert source.read_bytes() == before and out.read_bytes() == b'{}'


def test_weighting_does_not_reuse_a_superseded_pilot(tmp_path):
    pre = tmp_path / 'pre'
    pre.mkdir()
    write(tmp_path / 'results_all.jsonl', [row(a, 'T') for a in ('std', 'B')])
    write(pre / 'results_std_r0.jsonl', [row('std', 'T')])
    write(pre / 'attempts_std_r0.jsonl', [row('std', 'T', passed=None, ts=2, rid='new')])
    p = cli('scorecard', '--runs', tmp_path, '--out', tmp_path / 'sc', '--config', tmp_path / 'none',
            '--weighting', 'difficulty', '--pre', pre, expected=2)
    assert '有效基准臂成绩' in p.stderr
    cli('sample_size', '--pre', pre, '--arm', 'std', expected=2)
