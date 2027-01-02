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
import analyze, bench, external_suite, grade, grade_runs, integrity, provenance, scorecard, snapshot, suites  # noqa: E402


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


def planned_report(root, sample, margin=5, expected=None):
    # 只用于核对统计量的正对照：独立构造完整、预声明的实验。
    tids = sorted({r['task_id'] for r in sample})
    cfg = {'arms': {r['arm']: {} for r in sample}, 'final_stage': 'stage1', 'margin': margin,
           'model': 'fake', 'model_version_expected': expected,
           'stages': {'stage1': {'rep_from': 0, 'rep_to': max(r['rep'] for r in sample) + 1}}}
    config, suite = root / 'planned.json', root / 'planned-suite.json'
    config.write_text(json.dumps(cfg))
    suite.write_text(json.dumps({'task_ids': tids}))
    plan = provenance.plan_stamp(cfg, tids)
    exp = {'id': 'one', 'environment_id': 'env', 'dsh_version': '1', 'model': 'fake', 'model_version_expected': expected}
    write(root / 'results_all.jsonl', [dict(r, experiment=exp, plan=plan, grading_id='g', unverified=False, resampled=0)
                                       for r in sample])
    write(root / 'usage_all.jsonl', [dict(status=200, tag=r['rid'], input_tokens=1, output_tokens=1,
                                          resp_model=expected or 'fake') for r in sample])
    return ('--config', config, '--suite', suite, '--margin', margin)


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
    one = report(tmp_path, *planned_report(tmp_path, sample, 9))['paired'][0]
    assert one['item_ci'][0] == -7.5 and one['non_inferior'] == '是'
    data = report(tmp_path, *planned_report(tmp_path, sample + [row('C', f'know-{i}') for i in range(40)], 9))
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
    assert info['cluster_ci'] is None and info['p'] is None and info['n_clusters'] == 1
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
        (d / 'task.json').write_text(json.dumps(dict(task_id=tid, source='audit', role=role, grader='exact_int')))
        sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(d)))
        logs += [row('std', tid, i, passed=(tid != 'B'), task_sha=sha, unverified=False, resampled=0,
                     grading_id=grade_runs._expected_grading_id(d), experiment={'id': 'pre', 'model': 'fake'})
                 for i in (0, 1)]
    write(tmp_path / 'usage_std.jsonl', [dict(tag=r['rid'], status=200, resp_model='fake',
                                             input_tokens=10, output_tokens=1) for r in logs])
    fp = tmp_path / 'results_std_r0.jsonl'
    write(fp, logs)
    dst = tmp_path / 'cal.json'
    args = ('--tasks', tmp_path / 'tasks', '--runs', tmp_path, '--out', dst)
    cli('calibrate', *args)
    assert set(json.loads(dst.read_text(encoding='utf-8'))['pilot_passes']) == {'A', 'C'}
    write(fp, logs + [dict(logs[0], ts=2, graded=False)])
    cli('calibrate', *args, expected=2)


@pytest.mark.parametrize('batch, expected', [('base', 82), ('hard2', 16), ('plugin_v1', 10)])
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
    assert not (set(selected) & suites.DIAGNOSTIC_ONLY)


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
    assert pair['n_items'] == 32 and pair['delta_pp'] < 0
    assert '多份有效答卷' in ' '.join(pair['design_issues'])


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
    data = [row(a, f'T{i}') for a in ('std', 'B') for i in range(32)]
    args = planned_report(tmp_path, data, expected='pinned')
    usage = [dict(status=200, tag=r['rid'], input_tokens=1, output_tokens=1, resp_model='pinned') for r in data]
    usage[0]['resp_model'] = model
    write(tmp_path / 'usage_all.jsonl', usage)
    pair = report(tmp_path, *args)['paired'][0]
    assert '不下结论' in pair['non_inferior'] and '服务端模型' in ' '.join(pair['design_issues'])
    usage[0]['resp_model'] = 'pinned'
    write(tmp_path / 'usage_all.jsonl', usage)
    assert report(tmp_path, *args)['paired'][0]['non_inferior'] == '是'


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
    write(tmp_path / 'results_std_r0.jsonl', [row('std', 'T', r, False, task_sha=sha, unverified=False, resampled=0) for r in (0, 1)])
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


# 复查：用相同作答比较不同入口的结论，所有文件均在临时目录。
@pytest.mark.parametrize('n, std, candidate, margin', [(20, 14, 13, 5), (5, 5, 4, 20)])
def test_recheck_strict_margin_equality_is_not_a_win(tmp_path, n, std, candidate, margin):
    # 40 个独立题，候选臂每题恰好少过一遍；两个区间均恰在非劣界上。
    sample = [row(a, f'T{i}', r, passed=r < (std if a == 'std' else candidate))
              for a in ('std', 'B') for i in range(40) for r in range(n)]
    p = report(tmp_path, *planned_report(tmp_path, sample, margin))['paired'][0]
    assert p['item_ci'] == p['cluster_ci'] == [-margin, -margin]
    assert p['non_inferior'] == '未能证明'
    assert report(tmp_path, *planned_report(tmp_path, sample, margin + .001))['paired'][0]['non_inferior'] == '是'


@pytest.mark.parametrize('second', [False, True])
def test_recheck_same_missing_repeat_is_not_complete_billing(tmp_path, second):
    stages = {'stage1': {'rep_from': 0, 'rep_to': 1 if second else 2}}
    if second:
        stages['stage2'] = {'rep_from': 1, 'rep_to': 2}
    cfg = tmp_path / 'plan.json'
    cfg.write_text(json.dumps({'arms': {'std': {}, 'B': {}}, 'stages': stages}))
    suite = tmp_path / 'suite.json'
    suite.write_text(json.dumps({'task_ids': ['T', 'U']}))
    sample = [row(a, tid, r) for a in ('std', 'B') for tid in ('T', 'U') for r in range(2)
              if (tid, r) != ('T', 1)]
    write(tmp_path / 'results_all.jsonl', sample)
    write(tmp_path / 'usage_all.jsonl', [dict(tag=x['tag'], input_tokens=900 if x['tag'] == 'B-T-0' else 100,
                                               output_tokens=0) for x in sample])
    args = ('--config', cfg, '--suite', suite)
    p = report(tmp_path, *args)['paired'][0]
    assert p['design_issues'] and (p['cost_n_items'], p['tok_ratio'], p['cost_ratio']) == (1, 1, 1)
    cli('scorecard', '--runs', tmp_path, '--out', tmp_path / 'sc', *args)
    c = json.loads((tmp_path / 'sc.json').read_text(encoding='utf-8'))['cost']['B']
    assert (c['n_items'], c['cost_ratio']) == (1, 1)


def test_recheck_snapshot_roundtrip_does_not_upgrade_excluded_baseline(tmp_path):
    sample = [row(a, f'T{i}', unverified=False, resampled=0) for a in ('std', 'B') for i in range(32)]
    args = planned_report(tmp_path, sample)
    exp = json.loads((tmp_path / 'results_all.jsonl').read_text().splitlines()[0])['experiment']
    write(tmp_path / 'attempts_std.jsonl', [row('std', 'extra', passed=None, experiment=exp)])
    before = report(tmp_path, *args[:2])
    assert '不下结论' in before['paired'][0]['non_inferior']
    path = tmp_path / 'base.json'
    snapshot.export_snapshot(str(tmp_path), 'std', path)
    after = report(tmp_path, *args[:2], '--baseline', path)
    assert after['paired'][0]['non_inferior'] == before['paired'][0]['non_inferior']
    assert after['health'] == before['health']
    # 另取不含该记录的子集时，排除标记也须随题单筛选。
    suite = tmp_path / 'suite.json'
    suite.write_text(json.dumps({'task_ids': [f'T{i}' for i in range(32)]}))
    assert report(tmp_path, *args[:2], '--baseline', path, '--suite', suite)['paired'][0]['non_inferior'] == '是'


def test_recheck_snapshot_preserves_retry_timeline(tmp_path):
    rec = row('std', 'T', wall_s=100, attempts_wall_s=[40, 100], queue_s=30, backoff_s=90)
    write(tmp_path / 'results_all.jsonl', [rec, row('B', 'T')])
    write(tmp_path / 'usage_all.jsonl', [dict(tag=rec['tag'], input_tokens=2, output_tokens=3, dur_s=60)])
    before = report(tmp_path)['diagnostics']['std']
    path = tmp_path / 'base.json'
    snapshot.export_snapshot(str(tmp_path), 'std', path)
    after = report(tmp_path, '--baseline', path)['diagnostics']['std']
    assert before['local_p50'] == 80 and before == after


@pytest.mark.parametrize('field', ['task_sha', 'experiment', 'model', 'arm'])
def test_recheck_snapshot_inconsistent_metadata(tmp_path, field):
    write(tmp_path / 'results_all.jsonl', [row('std', f'T{i}', experiment={'id': 'one'}) for i in range(2)])
    path = tmp_path / 'base.json'
    snap = snapshot.export_snapshot(str(tmp_path), 'std', path)
    snap['records'][0][field] = {'id': 'other'} if field == 'experiment' else 'other'
    path.write_text(json.dumps(snap), encoding='utf-8')
    with pytest.raises(SystemExit, match='快照'):
        snapshot.load_snapshot(path)


def test_recheck_cost_cannot_join_shared_tag_across_experiments(tmp_path):
    sample = [row(a, 'T', experiment={'id': 'one'}) for a in ('std', 'B')]
    write(tmp_path / 'results_all.jsonl', sample + [dict(sample[1], experiment={'id': 'two'})])
    write(tmp_path / 'usage_all.jsonl', [dict(tag=r['tag'], input_tokens=100, output_tokens=0,
                                               resp_model='m') for r in sample + sample[1:]])
    data = report(tmp_path, '--experiment', 'one')
    p = data['paired'][0]
    assert p['n_items'] == 1 and p['cost_n_items'] == 0 and p['cost_ratio'] is None
    assert data['meta']['served_models']['B'] == []
    assert any('tag' in w for w in data['meta']['warnings'])


@pytest.mark.parametrize('base', ['std', 'absent'])
def test_recheck_disjoint_report_still_writes_diagnostics(tmp_path, monkeypatch, base):
    runs = tmp_path / 'runs'
    runs.mkdir()
    write(runs / 'results_all.jsonl', [row('std', 'T'), row('B', 'U')])
    monkeypatch.setattr(bench, 'ROOT', str(tmp_path))
    monkeypatch.setattr(bench, 'CONFIG', str(tmp_path / 'cfg.json'))
    monkeypatch.setattr(bench, 'cfg_load', lambda: {'base_arm': base})
    (tmp_path / 'scorecard.json').write_text('{"result":{"stale_scorecard":true}}')
    assert bench.cmd_report(SimpleNamespace()) == 0
    data = json.loads((runs / '_report_data.json').read_text(encoding='utf-8'))
    assert data['paired'] == [] and not data['meta']['same_runs']
    assert 'stale_scorecard' not in (tmp_path / 'report.html').read_text(encoding='utf-8')


def legacy_exact_task(tmp_path):
    task = tmp_path / 'tasks' / 'T'
    (task / 'hidden').mkdir(parents=True)
    (task / 'task.json').write_text(json.dumps(dict(task_id='T', source='audit', grader='exact_int', prompt='one')))
    (task / 'hidden' / 'answer.json').write_text('{"answer":1}')
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(task)))
    record = row('std', 'T', task_sha=sha, grading_id='old')
    return task, record


def test_recheck_regrade_missing_legacy_work_is_not_success(tmp_path):
    task, record = legacy_exact_task(tmp_path)
    dest = tmp_path / 'results_std_r0.jsonl'
    write(dest, [record])
    args = ('--tasks', task.parent, '--runs', tmp_path)
    p = cli('grade_runs', *args, '--regrade', expected=1)
    assert '归档' in p.stdout
    assert json.loads(next(tmp_path.glob('_regrade_backup_*/results_std_r0.jsonl')).read_text()) == record
    assert not analyze.load(str(tmp_path), analyze.PRICE_DEFAULT)
    work = tmp_path / '_logs' / record['rid'] / 'work'
    work.mkdir(parents=True)
    (work / 'ANSWER.txt').write_text('0')
    cli('grade_runs', *args)
    result = json.loads(dest.read_text(encoding='utf-8'))
    assert result['grading_id'] != 'old' and result['graded'] and result['pass'] is False


def test_recheck_regrade_keeps_unrelated_raw_lines(tmp_path):
    task, record = legacy_exact_task(tmp_path)
    work = tmp_path / '_logs' / record['rid'] / 'work'
    work.mkdir(parents=True)
    (work / 'ANSWER.txt').write_text('1')
    dest = tmp_path / 'results_std_r0.jsonl'
    raw = b'{"task_id": "unrelated"}\n[1,2]\n{"partial":"\xe4\xb8\n'
    dest.write_bytes(json.dumps(record).encode() + b'\n' + raw)
    original = dest.read_bytes()
    p = cli('grade_runs', '--tasks', task.parent, '--runs', tmp_path, '--regrade')
    assert '损坏行' in p.stderr
    assert dest.read_bytes().startswith(raw)
    assert next(tmp_path.glob('_regrade_backup_*/results_std_r0.jsonl')).read_bytes() == original
    # 离线重评不会把坏行变成通过正式门槛的账本。
    with pytest.raises(SystemExit, match='损坏'):
        integrity.require_intact(str(tmp_path))


def test_recheck_pending_repeat_is_not_billed_even_without_plan(tmp_path):
    sample = [row(a, tid) for a in ('std', 'B') for tid in ('T', 'U')]
    write(tmp_path / 'results_all.jsonl', sample)
    write(tmp_path / 'attempts_all.jsonl', [row(a, 'T', 1, passed=None) for a in ('std', 'B')])
    write(tmp_path / 'usage_all.jsonl', [dict(tag=x['tag'], input_tokens=100, output_tokens=0) for x in sample])
    p = report(tmp_path)['paired'][0]
    assert p['cost_n_items'] == p['wall_n_items'] == 1 and p['design_issues']


def test_recheck_old_snapshot_without_exclusions_is_descriptive_only(tmp_path):
    write(tmp_path / 'results_all.jsonl', [row(a, f'T{i}', unverified=False, resampled=0)
                                            for a in ('std', 'B') for i in range(32)])
    path = tmp_path / 'base.json'
    snap = snapshot.export_snapshot(str(tmp_path), 'std', path)
    for field in ('excluded', 'n_excluded', 'suite_digest_kind'):
        snap.pop(field)
    snap['suite_sha256'] = 'old-layout'
    path.write_text(json.dumps(snap), encoding='utf-8')
    p = report(tmp_path, '--baseline', path)['paired'][0]
    assert p['delta_pp'] == 0 and '不下结论' in p['non_inferior']


def test_recheck_partial_api_timing_cannot_be_a_total(tmp_path):
    sample = [row('std', t, wall_s=120) for t in ('T', 'U')]
    write(tmp_path / 'results_all.jsonl', sample)
    write(tmp_path / 'usage_all.jsonl', [dict(tag=sample[0]['tag'], input_tokens=1, output_tokens=1, dur_s=20),
                                         dict(tag=sample[1]['tag'], input_tokens=1, output_tokens=1, dur_s=35),
                                         dict(tag=sample[1]['tag'], input_tokens=1, output_tokens=1)])
    d = report(tmp_path)['diagnostics']['std']
    assert d['timed_runs'] == 1 and d['n_runs'] == 2 and d['local_p50'] == 100
    import html_report
    assert 'dg.has_api_timing ? dg.local_h : o.wall_h' not in html_report.HTML_TEMPLATE


def test_recheck_malformed_repeat_does_not_collapse_into_rep_zero(tmp_path):
    write(tmp_path / 'results_all.jsonl', [row('std', 'T'), row('B', 'T'), row('B', 'T', rep=False, ts=10)])
    p = cli('analyze', '--runs', tmp_path, '--config', tmp_path / 'none', expected=2)
    assert 'rep' in p.stderr


@pytest.mark.parametrize('wall', [None, -1, True, 'invalid'])
def test_recheck_incomplete_wall_time_is_not_zero_or_a_total(tmp_path, wall):
    sample = [row(a, t, wall_s=wall if (a, t) == ('std', 'T') else 5) for a in ('std', 'B') for t in ('T', 'U')]
    if wall is None:
        sample[0].pop('wall_s')
    write(tmp_path / 'results_all.jsonl', sample)
    write(tmp_path / 'usage_all.jsonl', [dict(tag=r['tag'], input_tokens=1, output_tokens=2, dur_s=2) for r in sample])
    path = tmp_path / 'base.json'
    snapshot.export_snapshot(str(tmp_path), 'std', path)
    for args in [(), ('--baseline', path)]:
        data = report(tmp_path, *args)
        p = data['paired'][0]
        assert (p['n_items'], p['wall_n_items'], p['wall_ratio'], p['cost_n_items']) == (2, 1, 1, 2)
        ov = next(o for o in data['overview'] if o['arm'] == 'std')
        assert ov['wall_h'] is None and ov['wall_ok'] == 1
        assert data['diagnostics']['std']['timed_runs'] == 1


def test_recheck_partial_model_metadata_roundtrips_but_cannot_certify(tmp_path):
    sample = [row(a, f'T{i}', unverified=False, resampled=0) for a in ('std', 'B') for i in range(32)]
    sample[0].pop('model')
    write(tmp_path / 'results_all.jsonl', sample)
    path = tmp_path / 'base.json'
    snapshot.export_snapshot(str(tmp_path), 'std', path)
    _, records = snapshot.load_snapshot(path)
    assert records['T0', 0]['model'] is None and records['T1', 0]['model'] == 'fake'
    for args in [(), ('--baseline', path)]:
        p = report(tmp_path, *args)['paired'][0]
        assert p['delta_pp'] == 0 and '不下结论' in p['non_inferior']


def test_recheck_all_pending_replaces_stale_html_with_diagnostics(tmp_path, monkeypatch):
    runs = tmp_path / 'runs'
    runs.mkdir()
    write(runs / 'attempts_pending.jsonl', [row('std', 'T', passed=None)])
    monkeypatch.setattr(bench, 'ROOT', str(tmp_path))
    monkeypatch.setattr(bench, 'CONFIG', str(tmp_path / 'none'))
    monkeypatch.setattr(bench, 'cfg_load', lambda: {'base_arm': 'std'})
    page = tmp_path / 'report.html'
    page.write_text('stale_report')
    assert bench.cmd_report(SimpleNamespace()) == 1
    text = page.read_text(encoding='utf-8')
    assert 'stale_report' not in text and '尚无对应评分' in text


def test_recheck_success_without_http_status_is_not_pinned_evidence(tmp_path):
    exp = {'id': 'one', 'model_version_expected': 'm'}
    sample = [row(a, f'T{i}', experiment=exp) for a in ('std', 'B') for i in range(32)]
    write(tmp_path / 'results_all.jsonl', sample)
    usage = [dict(tag=r['tag'], status=200, input_tokens=2, output_tokens=1, resp_model='m') for r in sample]
    usage[0].pop('status')
    write(tmp_path / 'usage_all.jsonl', usage)
    p = report(tmp_path)['paired'][0]
    assert '不下结论' in p['non_inferior'] and p['cost_n_items'] == 32


@pytest.mark.parametrize('status', ['ok', 'timeout'])
def test_recheck_plain_grade_recovers_after_two_infrastructure_failures(tmp_path, status):
    task, record = legacy_exact_task(tmp_path)
    record.update(status=status, detail={'grader_error': 'temporarily unavailable'})
    record['pass'] = None
    dest = tmp_path / 'results_std_r0.jsonl'
    write(dest, [record])
    args = ('--tasks', task.parent, '--runs', tmp_path)
    cli('grade_runs', *args, expected=1)
    assert json.loads(dest.read_text(encoding='utf-8'))['status'] == 'work_missing'
    work = tmp_path / '_logs' / record['rid'] / 'work'
    work.mkdir(parents=True)
    (work / 'ANSWER.txt').write_text('1')
    cli('grade_runs', *args)
    result = json.loads(dest.read_text(encoding='utf-8'))
    assert result['rid'] == record['rid'] and result['status'] == status
    assert result['graded'] and result['pass'] == (status == 'ok')
    if status == 'timeout':
        assert result['detail']['artifact_pass'] is True


def test_recheck_orphan_work_missing_is_not_a_successful_grade(tmp_path):
    task, record = legacy_exact_task(tmp_path)
    lost = dict(record, status='work_missing', graded=False, detail={'grader_error': 'work_missing'})
    dest = tmp_path / 'results_std_r0.jsonl'
    write(dest, [lost])
    cli('grade_runs', '--tasks', task.parent, '--runs', tmp_path, expected=2)
    assert json.loads(dest.read_text(encoding='utf-8')) == lost


@pytest.mark.parametrize("fault", ["clean", "unverified", "resampled", "multiple", "model", "plan", "excluded"])
def test_v140_scorecard_inference_matches_design(tmp_path, monkeypatch, fault):
    tids = [f"know-{i}" for i in range(30)]
    sample = [row(a, tid, passed=(a != "std" or i % 3 != 0), cluster=f"cluster-{i // 3}")
              for a in ("std", "B", "C") for i, tid in enumerate(tids)]
    flags = planned_report(tmp_path, sample)
    path, usage = tmp_path / "results_all.jsonl", tmp_path / "usage_all.jsonl"
    rs = [json.loads(line) for line in path.read_text().splitlines()]
    # C remains in the plan even though not a single C answer has arrived.
    rs = [r for r in rs if r["arm"] != "C"]
    if fault == "unverified":
        rs[-1]["unverified"] = True
    if fault == "resampled":
        rs[-1]["resampled"] = 1
    if fault == "multiple":
        rs.append(dict(rs[-1], rid="another", ts=.5))
    if fault == "plan":
        del rs[-1]["plan"]
    if fault == "model":
        write(usage, [dict(r, resp_model="different" if r["tag"] == rs[-1]["rid"] else "fake")
                      for r in map(json.loads, usage.read_text().splitlines())])
    if fault == "excluded":
        rs[-1]["graded"] = False
    write(path, rs)
    monkeypatch.setattr(scorecard, "plot", lambda *args: None)
    monkeypatch.setattr(sys, "argv", ["scorecard.py", "--runs", str(tmp_path), "--out", str(tmp_path / "card"),
                                     "--adjust", "holm", *map(str, flags)])
    assert scorecard.main() == 0
    card = json.loads((tmp_path / "card.json").read_bytes())
    result = card["result"]
    assert result["adjust"]["n_tests"] == 2 and result["adjust"]["delta_conf"] == pytest.approx(.975)
    info = result["delta_info"]["B"]["知识问答"]
    if fault == "clean":
        assert info["p"] == pytest.approx(2/1024) and info["p_adj"] == pytest.approx(4/1024)
        assert info["ci"] and info["cluster_ci"] and card["cost"]["B"]["value_index"] is not None
    else:
        assert "B" in card["design_issues"] and "B" in card["inference_suppressed_arms"]
        assert all(info[k] is None for k in ("p", "p_adj", "ci", "cluster_ci"))
        assert card["cost"]["B"]["value_index"] is None and card["cost"]["B"]["cost_ci"] is None


@pytest.mark.parametrize("fault", ["unverified", "resampled", "unknown", "multiple", "conflict"])
def test_v140_dirty_pilots_cannot_change_selection_or_power(tmp_path, fault):
    tdir = tmp_path / "tasks" / "T"
    tdir.mkdir(parents=True)
    source = tdir / "task.json"
    source.write_text(json.dumps(dict(task_id="T", source="test", role="main")))
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(tdir)))
    logs = [row("std", "T", r, task_sha=sha, resampled=0, unverified=False) for r in (0, 1)]
    if fault == "unknown":
        del logs[0]["unverified"]
    elif fault in ("unverified", "resampled"):
        logs[0][fault] = True if fault == "unverified" else 1
    elif fault == "multiple":
        logs.append(dict(logs[0], rid="new", ts=2))
    else:
        logs.append(dict(logs[0], **{"pass": False}))
    write(tmp_path / "results_std_r0.jsonl", logs)
    before, dst = source.read_bytes(), tmp_path / "selection.json"
    for mode in ("--dry", "--apply"):
        cli("calibrate", "--tasks", tdir.parent, "--runs", tmp_path, "--out", dst, mode, expected=2)
        assert source.read_bytes() == before and not dst.exists()
    with pytest.raises(SystemExit):
        analyze.pre_pass_rates(tmp_path, "std")
    cli("sample_size", "--pre", tmp_path, expected=2)


def test_v140_display_rounding_small_p_and_unbounded_ratios(tmp_path):
    # 33/80, +1.25 points and a zero-heavy baseline. Use a second arm with 40 positive sign flips.
    sample = [row(a, f"know-{i}", passed=i < correct, cluster=f"c{i}")
              for a, correct in (("std", 33), ("B", 34), ("C", 73)) for i in range(80)]
    flags = planned_report(tmp_path, sample)
    write(tmp_path / "usage_all.jsonl", [
        dict(status=200, tag=r["rid"], input_tokens=0 if r["arm"] == "std" and i else 500000,
             output_tokens=0, resp_model="fake") for i, r in enumerate(sample)])
    cli("analyze", "--runs", tmp_path, "--out", tmp_path / "report.md", "--json-out", tmp_path / "report.json", *flags)
    data = json.loads((tmp_path / "report.json").read_bytes())
    md = (tmp_path / "report.md").read_text("utf8")
    base = next(x for x in data["overview"] if x["arm"] == "std")
    pairs = {x["arm"]: x for x in data["paired"]}
    assert base["acc_display"] == "41.2%" and "41.2%" in md
    assert pairs["B"]["delta_display"] == "+1.2" and "| +1.2 |" in md
    assert pairs["C"]["mcnemar_p_display"] == "1.82e-12" and "p=1.82e-12" in md
    for key in ("tok", "cost"):
        assert "+∞" in pairs["B"][key + "_ci_display"] and pairs["B"][key + "_display"] in md

    # Exercise the report's actual JS table formatters with the embedded JSON, without a browser.
    import html_report
    import shutil
    html = html_report.render_html(data)
    if not shutil.which("node"):
        return
    script = html.split("<script>", 1)[1].split("</script>", 1)[0]
    payload = html.split('id="report-data" type="application/json">', 1)[1].split("</script>", 1)[0]
    js = """
const DATA = JSON.parse(require("fs").readFileSync(0, "utf8")).report;
const paired = DATA.paired, BASE = DATA.meta.base, decisionPct = 95, CUR = "CNY", tables = {};
const document = { getElementById: () => ({appendChild() {}}) };
function buildTable(id, title, columns, rows) { tables[id] = rows; }
function el(tag, attrs) { return attrs.text; }
"""
    js += script[script.index("function fmt("):script.index("const themeSel")]
    js += script[script.index("const pairedHost"):script.index("const hlHost")]
    js += "console.log(JSON.stringify(tables))"
    rendered = subprocess.run(["node", "-e", js], input=payload, encoding="utf8",
                              capture_output=True, check=True, timeout=15)
    tables = json.loads(rendered.stdout)
    assert next(r for r in tables["overview-tbl"] if r[0] == "std")[2] == "41.2%"
    cells = {r[0]: r for r in tables["paired-tbl"]}
    assert cells["B"][2] == "+1.2" and "p=1.82e-12" in cells["C"][6]
    assert all("+∞" in text for text in cells["B"][8:10])


def test_v140_single_arm_scorecard_preserves_baseline_ci_unless_conflicted(tmp_path, monkeypatch):
    sample = [row("std", f"know-{i}", passed=(i % 2 == 0), cluster=f"c{i}", unverified=False, resampled=0, host="linux")
              for i in range(10)]
    write(tmp_path / "results_all.jsonl", sample)
    monkeypatch.setattr(scorecard, "plot", lambda *args: None)
    monkeypatch.setattr(sys, "argv", ["scorecard.py", "--runs", str(tmp_path), "--out", str(tmp_path / "card")])
    assert scorecard.main() == 0
    card = json.loads((tmp_path / "card.json").read_bytes())
    assert card["result"]["ci"]["std"]["知识问答"] is not None
    # Single-arm quality faults (unverified / resampled / score conflict) suppress baseline CI.
    for mutated in (
        [dict(sample[0], unverified=True), *sample[1:]],
        [dict(sample[0], resampled=1), *sample[1:]],
        [*sample, dict(sample[0], **{"pass": not sample[0]["pass"]})],
    ):
        write(tmp_path / "results_all.jsonl", mutated)
        assert scorecard.main() == 0
        card2 = json.loads((tmp_path / "card.json").read_bytes())
        assert card2["result"]["ci"]["std"]["知识问答"] is None


def test_v140_three_arm_scorecard_avoids_false_rubric_mismatch_on_clean_pair(tmp_path, monkeypatch):
    tids = [f"know-{i}" for i in range(30)]
    sample = [row(a, tid, passed=(a != "std" or i % 3 != 0), cluster=f"cluster-{i // 3}")
              for a in ("std", "B", "C") for i, tid in enumerate(tids)]
    flags = planned_report(tmp_path, sample)
    path = tmp_path / "results_all.jsonl"
    rs = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    # Drop 10 tasks from C only; std and B remain 30/30 complete with identical grading_id.
    rs = [r for r in rs if not (r["arm"] == "C" and int(r["task_id"].split("-")[1]) >= 20)]
    write(path, rs)
    monkeypatch.setattr(scorecard, "plot", lambda *args: None)
    monkeypatch.setattr(sys, "argv", ["scorecard.py", "--runs", str(tmp_path), "--out", str(tmp_path / "card"),
                                     "--adjust", "holm", *map(str, flags)])
    assert scorecard.main() == 0
    card = json.loads((tmp_path / "card.json").read_bytes())
    b_issues = "；".join(card["design_issues"].get("B", []))
    c_issues = "；".join(card["design_issues"].get("C", []))
    assert "评分标准不一致" not in b_issues
    assert "计划题单有 10 题未能配对" not in b_issues
    assert "20/30" in b_issues
    assert "计划题单有 10 题未能配对" in c_issues
    # When B has misaligned repeats on tasks outside C's 20-task intersection, the note reports 2/30 (not 0/20).
    rs_mis = list(rs) + [dict(r, rep=1, rid=r["rid"] + "-r1") for r in rs
                         if r["arm"] == "B" and r["task_id"] in ("know-28", "know-29")]
    write(path, rs_mis)
    assert scorecard.main() == 0
    card_mis = json.loads((tmp_path / "card.json").read_bytes())
    notes_txt = "\n".join(card_mis["notes"])
    assert "2/30" in notes_txt and "有 0/20 道" not in notes_txt


def test_v140_calibration_file_requires_quality_attestation_in_sample_size(tmp_path):
    tasks_dir = tmp_path / "tasks"
    runs_dir = tmp_path / "runs_pre"
    runs_dir.mkdir()
    records = []
    for i in range(20):
        tid = f"know-t{i:02d}"
        tdir = tasks_dir / tid
        tdir.mkdir(parents=True)
        (tdir / "task.json").write_text(json.dumps({"task_id": tid, "source": "s", "role": "main",
                                                    "grader": "exact_int"}), encoding="utf-8")
        sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(tdir)))
        gid = grade_runs._expected_grading_id(tdir)
        for rep in (0, 1):
            records.append(row("std", tid, rep, passed=(rep == 0 or i < 10), task_sha=sha, unverified=False,
                               resampled=0, grading_id=gid, experiment={"id": "pre", "model": "fake"}))
    write(runs_dir / "results_std_r0.jsonl", records)
    write(runs_dir / "usage_std.jsonl", [dict(tag=r["rid"], status=200, resp_model="fake",
                                             input_tokens=10, output_tokens=1) for r in records])
    cal = tmp_path / "final_ids.json"
    cli("calibrate", "--tasks", tasks_dir, "--runs", runs_dir, "--out", cal)
    doc = json.loads(cal.read_text(encoding="utf-8"))
    assert doc["schema_version"] == 2 and doc["quality"]["verified"] is True
    # Valid v2 attested calibration passes sample_size --calibration.
    ok = cli("sample_size", "--calibration", cal, "--sims", 20)
    assert "题数 20" in ok.stdout
    # Legacy calibration file without quality metadata is refused.
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps({"final": doc["final"], "pilot_passes": doc["pilot_passes"]}), encoding="utf-8")
    cli("sample_size", "--calibration", legacy, "--sims", 20, expected=2)
    # Tampering pilot_passes, float schema_version, missing final, or extra pilot keys all fail validation.
    for name, bad in (
        ("tampered.json", {**doc, "pilot_passes": {**doc["pilot_passes"], "know-t00": [False, True]}}),
        ("float_ver.json", {**doc, "schema_version": 2.0}),
        ("no_final.json", {k: v for k, v in doc.items() if k != "final"}),
        ("extra_key.json", {**doc, "pilot_passes": {**doc["pilot_passes"], "know-extra": [True, True]}}),
    ):
        p = tmp_path / name
        p.write_text(json.dumps(bad), encoding="utf-8")
        cli("sample_size", "--calibration", p, "--sims", 20, expected=2)


def test_v140_overview_dimensions_scorecard_rounding_and_neg_inf(tmp_path):
    assert analyze._ratio_interval(float("-inf"), float("inf")) == "[-∞, +∞]"
    # Construct half-to-even boundary values:
    # 33/80 = 41.25% -> 41.2%; cost = 0.125 -> 0.12; output_cost_pct = 24.5% -> 24%.
    sample = [row(a, f"know-{i}", passed=i < correct, cluster=f"c{i}", wall_s=450.0 / 80)
              for a, correct in (("std", 33), ("B", 34)) for i in range(80)]
    flags = planned_report(tmp_path, sample)
    # Default prices (CNY/Mtok): input=2, output=8.
    # For 80 runs of std: want total cost = 0.125 CNY and output cost share = 24.5%:
    # output_cost = 0.125 * 0.245 = 0.030625 CNY -> output_tokens = 3828.125 -> use price override or exact counts:
    # With input_price=1, output_price=1 (custom config? No, default input=2, output=8):
    # input_tokens total = 47187.5 -> 0.094375 CNY; output_tokens total = 3828.125 -> 0.030625 CNY.
    # Multiply by 16? No, 80 runs: put exact tokens on run 0 and 0 on runs 1..79, and scale prices cleanly?
    # Even simpler: total cost = 0.1250 -> 50000 input tokens at 2/M = 0.10, plus 3125 output tokens at 8/M = 0.025 (20%).
    # To get output_cost_pct = 24.5% AND cost = 2.000: 1960000*2/1e6? Use 1510000 miss (3.02) + 122500 out (0.98) -> cost=4.00, out%=24.5%!
    # And for B: cost = 0.125 (50000 miss = 0.10 + 3125 out = 0.025).
    usage_rows = []
    for r in sample:
        if r["arm"] == "std" and r["task_id"] == "know-0":
            usage_rows.append(dict(status=200, tag=r["rid"], input_tokens=1510000, output_tokens=122500, resp_model="fake"))
        elif r["arm"] == "B" and r["task_id"] == "know-0":
            usage_rows.append(dict(status=200, tag=r["rid"], input_tokens=50000, output_tokens=3125, resp_model="fake"))
        else:
            usage_rows.append(dict(status=200, tag=r["rid"], input_tokens=0, output_tokens=0, resp_model="fake"))
    write(tmp_path / "usage_all.jsonl", usage_rows)
    cli("analyze", "--runs", tmp_path, "--out", tmp_path / "report.md", "--json-out", tmp_path / "report.json", *flags)
    cli("scorecard", "--runs", tmp_path, "--out", tmp_path / "card", *flags)
    data = json.loads((tmp_path / "report.json").read_bytes())
    sc = json.loads((tmp_path / "card.json").read_bytes())
    md = (tmp_path / "report.md").read_text("utf-8")
    ov = {x["arm"]: x for x in data["overview"]}
    assert ov["std"]["output_cost_pct"] == 24.5 and ov["std"]["output_cost_pct_display"] == "24%"
    assert ov["B"]["cost"] == 0.125 and ov["B"]["cost_display"] == "0.12"
    assert ov["B"]["wall_display"] == "0.12"
    assert "| 0.12 |" in md and "| 24% |" in md
    assert sc["result"]["axes_display"]["std"]["知识问答"] == "41.2"
    import html_report
    import shutil
    html = html_report.render_html(data, sc)
    if not shutil.which("node"):
        return
    script = html.split("<script>", 1)[1].split("</script>", 1)[0]
    payload = html.split('id="report-data" type="application/json">', 1)[1].split("</script>", 1)[0]
    js = """
const PAYLOAD = JSON.parse(require("fs").readFileSync(0, "utf8"));
const DATA = PAYLOAD.report, SC = PAYLOAD.scorecard;
const META = DATA.meta || {}, paired = DATA.paired, BASE = META.base, decisionPct = 95, CUR = "CNY", tables = {};
const armNames = (DATA.overview || []).map(o => o.arm), armColors = Object.fromEntries(armNames.map(a => [a, "#000"]));
const svgTexts = [];
const mkNode = () => ({ appendChild() {}, replaceChildren() {}, setAttribute() {} });
const document = { getElementById: () => mkNode() };
function buildTable(id, title, columns, rows) { tables[id] = rows; }
function el(tag, attrs) { const n = mkNode(); n.text = attrs?.text ?? ""; return n; }
function svgEl(tag, attrs, text) { if (tag === "text" && text != null) svgTexts.push(String(text)); return mkNode(); }
"""
    js += script[script.index("function fmt("):script.index("const themeSel")]
    js += script[script.index("const pairedHost"):script.index("const hlHost")]
    js += script[script.index("function renderAxes()"):script.index("// 8. Tab 3:")]
    js += "console.log(JSON.stringify({tables, svgTexts}))"
    rendered = subprocess.run(["node", "-e", js], input=payload, encoding="utf-8",
                              capture_output=True, check=True, timeout=15)
    out = json.loads(rendered.stdout)
    ov_rows = {r[0]: r for r in out["tables"]["overview-tbl"]}
    assert ov_rows["std"][14] == "24%"
    assert ov_rows["B"][9] == "0.12" and ov_rows["B"][10] == "0.12"
    assert "41.2%" in out["svgTexts"] and "41.3%" not in out["svgTexts"]
    dim_rows = out["tables"]["dims-tbl"]
    assert any("/ 0.12" in cell for row_cells in dim_rows for cell in row_cells)
    # Verify diagnostics & disagreements display strings follow Python half-to-even rounding too.
    dg = analyze.diagnostics({
        ("t0", 0): {"pass": True, "wall_s": 1.0, "usage": {"requests": 1, "tool_calls": 2, "compactions": 1, "peak_prompt": 100000, "first_prompt": 10000},
                    "events": {"tool_calls_ev": 2, "tool_dur_ms_total": 1125.0, "tool_errors": 0, "pruned_count": 8,
                               "reread_after_prune": 1, "compaction_events": 0, "compaction_dur_s": 0.0, "llm_retries": 0,
                               "tool_stats": {"read": {"calls": 2, "dur_ms": 1125.0, "errors": 0, "pruned": 0}}}},
        **{("t" + str(k), 0): {"pass": False, "wall_s": 1.0, "usage": {"requests": 1, "tool_calls": 1, "compactions": 1, "peak_prompt": 100000, "first_prompt": 10000},
                               "events": {}} for k in range(1, 8)},
    })
    assert dg["display"]["tools_per_turn"] == "1.12"
    assert dg["display"]["comp"] == "8 (12%)"
    assert dg["display"]["reread"] == "8 (12%)"
    assert dg["tool_stats"]["read"]["dur_s_display"] == "1.12"
    dis = analyze.build_disagreement_rows({
        "std": {("T", "s", i): {"task_id": "T", "task_sha": "s", "rep": i, "pass": i == 0, "dimension": "知识",
                                "usage": {"requests": 2 if i < 6 else 3, "peak_prompt": 2500}} for i in range(8)},
        "B": {("T", "s", i): {"task_id": "T", "task_sha": "s", "rep": i, "pass": i < 2, "dimension": "知识",
                              "usage": {"requests": 2, "peak_prompt": 2500}} for i in range(8)},
    }, "std")["B"]["rows"][0]
    assert dis["base_rate_display"] == "12%" and dis["delta_display"] == "+12"
    assert dis["base_turns_display"] == "2.2" and dis["base_peak_k_display"] == "2"
