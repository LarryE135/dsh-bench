"""Published scalar expressions are data only. Neither converter nor fidelity check executes JS."""
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'bench'), str(ROOT / 'tools')]
import bench  # noqa: E402
import preset_fidelity as pf  # noqa: E402
import preset_to_overlay as overlay  # noqa: E402

LEAN = 'flash-lean-ptc-v3-5'
EXPR = (ROOT / 'tests/fixtures/flash-compaction-alpha2.txt').read_text(encoding='utf-8').strip()


def make_row(preset, expr=EXPR):
    if preset != LEAN:
        expr = expr.replace(LEAN, preset).replace('return ur===ur?ur:0.25}', 'return ur===ur?ur:0.35}')
    return {'id': 'compaction-basic', 'config': 'JS:' + expr}


@pytest.mark.parametrize('host', ['0.4.0-rc.2', '0.4.1-alpha.2'])
@pytest.mark.parametrize('preset, ratio', [(LEAN, 0.25), (LEAN + '-balance', 0.35)])
def test_045_and_alpha1_share_identical_legacy_expression(host, preset, ratio):
    # Both releases shipped the same scalar for each preset.
    expr = (ROOT / 'tests/fixtures/flash-compaction-045-alpha1.txt').read_text(encoding='utf-8').strip()
    prows = {'compaction-basic': make_row(preset, expr)}
    rows, _, skipped = overlay.translate_preset(prows, host)
    assert rows[0]['config'] == dict(thresholdRatio=ratio, retainTokens=20000, auto=True, retainTail=True)
    dump = overlay.render_yaml(preset, 'preset.yml', rows, skipped)
    assert not pf.compare(prows, dump, {}, dsh_version=host)['mismatch']


@pytest.mark.parametrize('preset, ratio', [(LEAN, 0.25), (LEAN + '-balance', 0.35)])
@pytest.mark.parametrize('version, extra', [
    ('0.3.0-rc.4', {}),
    ('0.4.0-alpha.1', {'retainTail': True}),
    ('0.4.0-rc.1', {'retainTail': True}),
    ('0.4.0-rc.2', {'retainTail': False, 'quoteTokens': 5000}),
    ('0.4.0', {'retainTail': False, 'quoteTokens': 5000}),
    ('0.4.1-alpha.2', {'retainTail': False, 'quoteTokens': 5000}),
])
def test_published_compaction_defaults(preset, ratio, version, extra):
    prows = {'compaction-basic': make_row(preset)}
    rows, expect, skipped = overlay.translate_preset(prows, version)
    assert rows[0]['config'] == {'thresholdRatio': ratio, 'retainTokens': 20000, 'auto': True, **extra}
    assert expect['mustHave']['compaction-basic'] == f'thresholdRatio: {ratio}'
    text = overlay.render_yaml(preset, 'preset.yml', rows, skipped)
    for host in (version, None):
        assert not pf.compare(prows, text, {}, dsh_version=host)['mismatch']


def test_compaction_fidelity_rejects_stale_or_missing_budget():
    prows = {'compaction-basic': make_row(LEAN)}
    host = '0.4.0-rc.2'
    rows, _, skipped = overlay.translate_preset(prows, host)
    for overrides in [{'retainTail': True}, {'retainTail': False}, {'retainTail': False, 'quoteTokens': 6000}]:
        rows[0]['config'] = dict(thresholdRatio=0.25, auto=True, retainTokens=20000, **overrides)
        dump = overlay.render_yaml(LEAN, 'preset.yml', rows, skipped)
        assert any(rid == 'compaction-basic' for rid, _ in pf.compare(prows, dump, {}, dsh_version=host)['mismatch'])


@pytest.mark.parametrize('change', [
    lambda s: s.replace('r??20000', 'r??30000'),
    lambda s: s.replace('policy.quoteTokens = 5000', 'policy.quoteTokens = 42'),
    lambda s: s + ';other()',
])
def test_unknown_retention_logic_is_never_guessed(change):
    row = make_row(LEAN)
    row['config'] = change(row['config'])
    with pytest.raises(ValueError, match='compaction-basic'):
        overlay.translate_preset({'compaction-basic': row}, '0.4.0-rc.2')


@pytest.mark.parametrize('host, entry', [
    ('0.3.0-rc.4', 'tool-executor'),
    ('0.4.0-rc.2', 'tool-registry'),
    ('0.4.1-alpha.2', 'tool-registry'),
])
def test_balance_rules_and_ptc_follow_the_headless_host(host, entry):
    preset = LEAN + '-balance'
    prows = {
        'persona': {'id': 'persona', 'config': {'suffix': 'FLASH BALANCE RULES\n1. Be accurate.'}},
        'tool-presentation': {'id': 'tool-presentation', 'name': 'dsh-flash-presets/hybrid'},
        'compaction-basic': make_row(preset),
    }
    rows, expect, skipped = overlay.translate_preset(prows, host)
    assert [r['id'] for r in rows if r['id'].startswith('tool-')] == [entry + '-native', entry + '-ptc']
    assert expect['marker'] == 'FLASH BALANCE RULES' and expect['rules'] == 1 and expect['ptc']
    dump = overlay.render_yaml(preset, 'preset.yml', rows, skipped)
    dump += '- id: llm-deepseek\n  config:\n    baseURL: http://127.0.0.1:8700\n'
    assert not pf.compare(prows, dump, {}, dsh_version=host)['mismatch']
    cfg = {'arms': {'flash': {'expect': expect, 'proxy_port': 8700}}}
    assert not [msg for passed, msg in bench.canary(cfg, 'flash', dump) if not passed]


def test_stale_executor_patch_cannot_mask_native_registry():
    dump = ('- id: tool-executor-native\n  disabled: true\n- id: tool-executor-ptc\n  disabled: false\n'
            '- id: tool-registry-native\n  disabled: false\n- id: tool-registry-ptc\n  disabled: true\n')
    assert not pf.ptc_on(dump) and not bench.ptc_on(dump)


def test_setup_binds_compaction_defaults_for_flash_only(tmp_path, monkeypatch):
    monkeypatch.setattr(bench.provenance, 'suite_digest', lambda *_: 'tasks')
    monkeypatch.setattr(bench.provenance, 'profile_content_digest', lambda *_: {})
    path = tmp_path / 'policies.json'
    monkeypatch.setattr(pf, 'FLASH_COMPACTION', str(path))
    path.write_bytes(b'{}')
    cfg = {'arms': {'flash': {'profile': 'headless', 'preset': LEAN}}}
    plain = {'arms': {'std': {'profile': 'headless'}}}
    first, other = bench.setup_policy(cfg), bench.setup_policy(plain)
    path.write_bytes(b'{"new":{}}')
    assert first != bench.setup_policy(cfg)
    assert other == bench.setup_policy(plain)


@pytest.mark.parametrize('arm, ptc', [('std', False), ('ptc', True)])
@pytest.mark.parametrize('host', ['0.4.0-rc.2', '0.4.1-alpha.2'])
def test_stock_headless_controls_are_opt_in_and_checked_against_factory(arm, ptc, host):
    cfg = json.loads((ROOT / 'configs/plugin-ab.example.json').read_bytes())
    control = cfg['arms'][arm]
    assert control['expect']['headlessControl'] is True
    dump = '\n'.join((ROOT / path).read_text(encoding='utf-8') for path in control['patches'])
    assert pf.ptc_on(dump) is ptc
    assert not any('tool-executor-' in rid or 'workflow' in rid for rid in pf.split_rows(dump))
    rows = {'tool-document': {'id': 'tool-document', 'name': '@deepseek-ai/dsh-tool-document'}}
    if ptc:
        rows['tool-registry-ptc'] = {'id': 'tool-registry-ptc', 'name': '@deepseek-ai/dsh-tool-registry-ptc'}
    native = {rid: {'id': rid} for rid in pf.REGISTRIES}
    factory = {**native, 'tool-subagent': pf.parse_entry(pf.split_rows(dump)['tool-subagent'])}
    kw = dict(factory=factory, dsh_version=host)
    assert pf.compare(rows, dump, {}, **kw)['mismatch']
    kw['headless_control'] = control['preset']
    accepted = pf.compare(rows, dump, {}, **kw)
    assert not accepted['mismatch'] and accepted['absent-in-headless'][0][0] == 'tool-document'
    assert pf.compare(rows, dump.replace('disabled: false', 'disabled: true'), {}, **kw)['mismatch']
    assert pf.compare(rows, dump, {}, **dict(kw, factory={**factory, **rows}))['mismatch']
    rows['tool-document']['config'] = {'changed': True}
    assert pf.compare(rows, dump, {}, **kw)['mismatch']
    for bad in ({'factory': None}, {'dsh_version': '0.4.2'}, {'headless_control': LEAN}):
        with pytest.raises(ValueError, match='headlessControl'):
            pf.compare(rows, dump, {}, **dict(kw, **bad))


def test_control_scope_separates_experiments():
    cfg = {'arms': {'std': {'preset': 'standard'}}}
    def identity():
        return bench.provenance.experiment(cfg, '0.4.0-rc.2', 'offline')['id']
    default = identity()
    cfg['arms']['std']['expect'] = {'headlessControl': False}
    assert identity() == default
    cfg['arms']['std']['expect']['headlessControl'] = True
    assert identity() != default
