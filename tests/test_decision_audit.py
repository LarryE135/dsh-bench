"""相同的配对结果，只改变计划、来源或完整性，核对正式判定是否降级。"""
import json
from pathlib import Path
import subprocess
import sys

import pytest

B = Path(__file__).resolve().parents[1] / 'bench'
sys.path.insert(0, str(B))
import provenance, snapshot  # noqa: E402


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
