"""上线前的负对照。任何可能接触上游的路径均已替换或指向临时本机服务。"""
import io
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import urllib.error
import urllib.request

import pytest

ROOT = Path(__file__).resolve().parents[1]
B = ROOT / 'bench'
sys.path.insert(0, str(B))
import bench, external_suite, grade_runs, integrity, isolation, provenance, run_bench  # noqa: E402


def cli(script, *args):
    return subprocess.run([sys.executable, '-X', 'utf8', str(B / script), *map(str, args)],
                          capture_output=True, encoding='utf-8', timeout=45)


def test_explicit_missing_config_is_never_created(tmp_path):
    missing = tmp_path / 'typo.json'
    p = cli('bench.py', '--config', missing, 'suites')
    assert p.returncode == 2 and not missing.exists() and '--config' in p.stderr


def test_duplicate_json_key_refused(tmp_path):
    path = tmp_path / 'c.json'
    path.write_text('{"stages":{"stage1":{"rep_to":1,"rep_to":100}}}')
    with pytest.raises(SystemExit, match='rep_to'):
        run_bench.load_cfg(path)


@pytest.fixture
def trial(tmp_path, monkeypatch):
    td = tmp_path / 'tasks' / 'T'
    (td / 'workspace').mkdir(parents=True)
    task = {'task_id': 'T', 'prompt': '1+1', 'source': 'self', 'dimension': 'unit', 'role': 'main', 'grader': 'exact_int'}
    (td / 'task.json').write_text(json.dumps(task), encoding='utf-8')
    cfg = {'model': 'm', 'arms': {'std': {'profile': 'p', 'proxy_port': 8720}}, 'seed': 1,
           'dsh_command': [sys.executable], 'smoke_tasks': ['T'], 'grading': 'manual', 'pre_repeats': 1,
           'stages': {'stage1': {'rep_from': 0, 'rep_to': 1}}, 'final_stage': 'stage1',
           'upstream': 'http://127.0.0.1:1', 'work_root': str(tmp_path / 'w'), 'state_root': str(tmp_path / 's'),
           'dsh_home': str(tmp_path / 'h'), 'provider_health_probes': 1}
    calls = []
    monkeypatch.setattr(bench, 'ROOT', str(tmp_path))
    monkeypatch.setattr(bench, 'TASKS', str(td.parent))
    monkeypatch.setattr(bench, 'CONFIG', str(tmp_path / 'config.json'))
    monkeypatch.setattr(bench, 'cfg_load', lambda: cfg)
    monkeypatch.setattr(bench, 'health_gate', lambda c: calls.append('health') or False)
    monkeypatch.setattr(bench, 'probe_upstream', lambda *a: pytest.fail('unexpected periodic probe'))
    monkeypatch.setattr(bench.usage_proxy, 'start', lambda *a, **kw: pytest.fail('unexpected proxy'))
    monkeypatch.setattr(bench, 'run_precheck', lambda *a: [])
    return SimpleNamespace(cfg=cfg, calls=calls, root=tmp_path, tasks=td.parent, out=tmp_path / 'runs',
                           args=SimpleNamespace(arms=None, slots=1, no_gate=False, unverified=False))


def dispatch(t, step='stage1'):
    try:
        if step == 'smoke':
            return bench.cmd_smoke(t.args)
        if step == 'pre':
            return bench.cmd_pre(t.args)
        return bench.cmd_stage(t.args, step)
    except SystemExit as err:
        return err.code if isinstance(err.code, int) else 2


def seed(t, status='ok'):
    t.out.mkdir(exist_ok=True)
    cfg = run_bench.prepare_experiment(t.cfg)
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(t.tasks / 'T')))
    r = {'arm': 'std', 'task_id': 'T', 'task_sha': sha, 'rep': 0, 'rid': 'A', 'ts': 1, 'status': status,
         'host': isolation.host_platform(t.cfg), 'experiment': cfg['_experiment'], 'graded': status != 'provider_error',
         'plan': provenance.plan_stamp(cfg, ['T'])}
    integrity.append_jsonl(str(t.out / 'attempts_x.jsonl'), r)
    return r


@pytest.mark.parametrize('step', ['smoke', 'pre', 'stage1'])
def test_no_probe_before_setup(trial, step):
    assert dispatch(trial, step) != 0
    assert not trial.calls


def test_no_probe_when_locked(trial):
    trial.args.unverified = True
    lock = bench.RunLock(str(trial.out))
    assert lock.acquire()
    try:
        assert dispatch(trial) != 0 and not trial.calls
    finally:
        lock.release()


@pytest.mark.parametrize('status', ['ok', 'timeout', 'exit1', 'work_missing'])
def test_resume_needs_no_probe_or_worker(trial, status):
    seed(trial, status)
    if status == 'ok':
        integrity.append_jsonl(str(trial.out / 'usage_x.jsonl'), {'tag': 'A', 'status': 200, 'resp_model': 'm'})
    trial.args.unverified = True
    rc = dispatch(trial)
    assert not trial.calls
    assert (rc == 0) == (status != 'work_missing')


@pytest.mark.parametrize('change', [
    {'max_parallel': False}, {'max_parallel': 0}, {'slot_shards': -1}, {'provider_probe_s': 0},
    {'provider_retry': -1}, {'provider_health_probes': 0}, {'provider_fail_threshold': 0},
    {'grading': 'manul'}, {'isolation': 'dokcer'}, {'margin': float('nan')}, {'grade_time_scale': 0},
    {'base_arm': 'typo'}, {'dsh_version_pin': '0.0.0'}, {'final_stage': 'stage2'}, {'seed': None},
])
def test_invalid_launch_never_probes(trial, change):
    trial.cfg.update(change)
    trial.args.unverified = True
    assert dispatch(trial) != 0 and not trial.calls


@pytest.mark.parametrize('names', [['T', 'oops'], ['T', 'T'], 'T', ['T', 'U', 'V', 'W']])
def test_smoke_task_list_must_be_exact(trial, names):
    trial.cfg['smoke_tasks'] = names
    assert dispatch(trial, 'smoke') != 0 and not trial.calls


def test_filtered_only_is_not_silently_narrowed(trial):
    trial.args.only = ['T', 'typo']
    trial.args.batch = 'base'
    assert dispatch(trial) != 0 and not trial.calls


def test_new_answer_cap_counts_pending_only(trial, capsys):
    trial.args.unverified = True
    trial.args.max_new = 0
    seed(trial, 'provider_error')
    assert dispatch(trial) != 0 and not trial.calls
    assert '--max-new' in capsys.readouterr().out
    trial.args.max_new = 1
    assert dispatch(trial) != 0 and trial.calls == ['health']


@pytest.mark.parametrize('bad_rep', [False, 0.0, '0', None, -1])
def test_bad_repeat_cannot_trigger_a_paid_resume(trial, bad_rep):
    trial.args.unverified = True
    record = dict(seed(trial), rep=bad_rep)
    (trial.out / 'attempts_x.jsonl').write_text(json.dumps(record) + '\n', encoding='utf-8')
    assert dispatch(trial) != 0 and not trial.calls


@pytest.mark.parametrize('step', ['smoke', 'pre', 'stage1'])
def test_plan_is_offline_and_never_grades(trial, step, capsys):
    trial.args.unverified = True
    trial.args.plan = True
    assert dispatch(trial, step) == 0 and not trial.calls
    assert '待作答 1' in capsys.readouterr().out
    assert not list(trial.root.rglob('*.jsonl'))


def test_same_label_bad_stamp_is_not_evidence(trial):
    cfg = run_bench.prepare_experiment(dict(trial.cfg, _require_verified=True))
    path = Path(bench.verified_path(cfg['_experiment']['id']))
    path.parent.mkdir(parents=True)
    for value in ['{', '{}', '{"experiment_id":"wrong"}']:
        path.write_text(value)
        assert not bench.check_verified(cfg)
    dump = path.parent / 'std.dump.txt'
    dump.write_text('ok')
    bench.write_verified(cfg, str(path.parent), {'dsh_version': cfg['_experiment']['dsh_version']})
    assert bench.check_verified(cfg)
    assert not bench.check_verified(dict(cfg, arms={'std': {'expect': {'rules': 3}}}))
    dump.write_text('different')
    assert not bench.check_verified(cfg)


def test_native_only_setup_must_repeat_the_offline_web_check(trial):
    cfg = run_bench.prepare_experiment(dict(trial.cfg, _require_verified=True))
    path = Path(bench.verified_path(cfg['_experiment']['id']))
    path.parent.mkdir(parents=True)
    (path.parent / 'std.dump.txt').write_text('ok')
    info = {'dsh_version': cfg['_experiment']['dsh_version']}
    bench.write_verified(cfg, str(path.parent), info)
    assert bench.check_verified(cfg)
    # 复原允许自定义 Web 开关时签发的通行证。题库、插件、profile 和导出文件都没变。
    binding = bench.setup_binding(cfg)
    rec = json.loads(path.read_bytes())
    rec['policy'] = provenance.digest(['local-probe-v4', binding['expect'], {
        k: binding[k] for k in ('suite_digest', 'allow_sha256', 'profile_content', 'docker_home_mount', 'preset_source')
    }])
    path.write_text(json.dumps(rec), encoding='utf-8')
    assert not bench.check_verified(cfg)
    trial.args.plan = True
    assert dispatch(trial, 'smoke') != 0 and dispatch(trial, 'stage1') != 0
    bench.write_verified(cfg, str(path.parent), info)
    assert dispatch(trial, 'smoke') == dispatch(trial, 'stage1') == 0
    assert not trial.calls


@pytest.mark.parametrize('bad', ['attempts_x', 'results_x', 'usage_x'])
def test_truncated_ledger_stops_paid_resume(trial, bad):
    trial.out.mkdir()
    (trial.out / (bad + '.jsonl')).write_bytes(b'{"rid":')
    trial.args.unverified = True
    assert dispatch(trial) != 0 and not trial.calls


@pytest.mark.parametrize('op', ['retry', 'forget', 'fix'])
@pytest.mark.parametrize('locker', ['run', 'grade'])
def test_maintenance_never_rewrites_an_active_ledger(trial, op, locker):
    seed(trial, 'provider_error')
    f = trial.out / 'attempts_x.jsonl'
    with f.open('ab') as handle:
        handle.write(b'{"rid":')
    old = f.read_bytes()
    if locker == 'grade':
        lock = grade_runs.grade_lock(str(trial.out))
        lock.__enter__()
    else:
        lock = bench.RunLock(str(trial.out))
        assert lock.acquire()
    try:
        cmd = {'retry': ['bench.py', 'retry', '--runs', trial.out],
               'forget': ['bench.py', 'forget', 'T', '--runs', trial.out],
               'fix': ['integrity.py', '--runs', trial.out, '--fix']}[op]
        p = cli(*cmd)
        assert p.returncode != 0 and 'Traceback' not in p.stderr and f.read_bytes() == old
    finally:
        lock.__exit__(None, None, None) if locker == 'grade' else lock.release()


def test_integrity_failure_preserves_input_on_backup_error(trial):
    seed(trial)
    f = trial.out / 'attempts_x.jsonl'
    with f.open('ab') as handle:
        handle.write(b'{"rid":')
    old = f.read_bytes()
    Path(str(f) + '.bad').mkdir()
    assert cli('integrity.py', '--runs', trial.out).returncode != 0
    assert cli('integrity.py', '--runs', trial.out, '--fix').returncode != 0
    assert f.read_bytes() == old


@pytest.mark.parametrize('protocol, body, expected', [
    ('deepseek', b'<html>Not a reply</html>', False), ('deepseek', b'{"error":"offline"}', False),
    ('deepseek', b'{"model":"other","content":[]}', False), ('deepseek', b'{"model":"m","content":[]}', True),
    ('openai', b'{"model":"m","choices":[]}', False), ('openai', b'{"model":"m","choices":[{"message":{}}]}', True),
])
def test_probe_rejects_false_200_and_wrong_model(monkeypatch, protocol, body, expected):
    reply = io.BytesIO(body)
    reply.status = 200
    monkeypatch.setattr(bench, 'upstream_key', lambda c: 'test')
    monkeypatch.setattr(urllib.request, 'build_opener', lambda *a: SimpleNamespace(open=lambda *a, **kw: reply))
    cfg = {'upstream': 'http://127.0.0.1:1', 'llm_provider': protocol, 'model_version_expected': 'm'}
    assert bench.probe_upstream(cfg)[0] is expected


@pytest.mark.parametrize('rc, err, expected', [(124, 'timeout', False), (1, 'ValidationError', False),
                                               (1, 'no such plugin', False), (0, 'ok', False),
                                               (1, 'ConnectionRefusedError', False), (1, 'fetch failed', False),
                                               (1, 'dsh: TRANSPORT: DeepSeek Messages transport failed', False)])
def test_setup_rejects_exit_without_local_post(trial, monkeypatch, rc, err, expected):
    seen = []
    monkeypatch.setattr(bench, 'sh', lambda *a, **kw: (rc, '', err))
    monkeypatch.setattr(isolation, 'materialize_patches', lambda c, a, s, base, *rest: seen.append(base) or [])
    assert bench.boot_probe(trial.cfg, 'std', str(trial.root))[0] is expected
    assert seen[0].startswith('http://127.0.0.1:')


def test_version_pin_is_not_a_substring():
    cfg = {'dsh_version_pin': '0.2.1'}
    bench.check_version(cfg, 'DSH 0.2.1')
    for v in ('DSH 0.2.10', 'DSH 0.2.1-rc.1', None):
        with pytest.raises(SystemExit):
            bench.check_version(cfg, v)


def test_gate_never_repeats_a_wrong_model_response(monkeypatch):
    calls = []
    monkeypatch.setattr(bench, 'probe_upstream', lambda c: calls.append(1) or (False, 200, 'wrong model'))
    monkeypatch.setattr(bench.time, 'sleep', lambda s: None)
    assert not bench.health_gate({}) and calls == [1]


def test_no_gate_still_limits_slots_but_has_no_probe_thread(tmp_path):
    g = bench.Gate({'_no_gate': True, 'max_parallel': 1}, str(tmp_path))
    try:
        assert not g._th.is_alive()
        g.wait()
        assert not g.sem.acquire(blocking=False)
        g.done()
        assert g.sem.acquire(blocking=False)
    finally:
        g.close()


@pytest.mark.parametrize('change', ['old', 'margin', 'stop', 'repeats', 'no_stop'])
def test_changed_plan_refuses_paid_resume(trial, change):
    seed(trial)
    trial.args.unverified = True
    if change == 'margin':
        trial.cfg['margin'] = 8
    elif change == 'old':
        path = trial.out / 'attempts_x.jsonl'
        data = json.loads(path.read_text(encoding='utf-8'))
        del data['plan']
        path.write_text(json.dumps(data), encoding='utf-8')
    elif change == 'no_stop':
        del trial.cfg['final_stage']
    elif change == 'repeats':
        trial.cfg['stages']['stage1']['rep_to'] = 2
    else:
        trial.cfg['final_stage'] = 'stage2'
        trial.cfg['stages']['stage2'] = {'rep_from': 1, 'rep_to': 2}
    assert dispatch(trial, 'stage2' if change == 'stop' else 'stage1') != 0
    assert not trial.calls


def test_subset_does_not_redefine_plan(trial, monkeypatch):
    other = trial.tasks / 'U'
    (other / 'workspace').mkdir(parents=True)
    task = json.loads((trial.tasks / 'T' / 'task.json').read_text())
    (other / 'task.json').write_text(json.dumps(dict(task, task_id='U')))
    captured = []
    monkeypatch.setattr(bench, 'run_slots', lambda cfg, *a, **kw: captured.append((cfg['_plan'], kw['only'])) or True)
    trial.args.plan = True
    trial.args.only = ['T']
    assert dispatch(trial) == 0
    assert captured == [(provenance.plan_stamp(trial.cfg, ['T', 'U']), {'T'})]


@pytest.mark.parametrize('first_active, resume_only', [(1, None), (2, ['U'])])
def test_shard_plan_survives_subset_and_resume(trial, first_active, resume_only):
    other = trial.tasks / 'U'
    (other / 'workspace').mkdir(parents=True)
    task = json.loads((trial.tasks / 'T' / 'task.json').read_text())
    (other / 'task.json').write_text(json.dumps(dict(task, task_id='U')))
    trial.cfg.update(slot_shards=2, max_parallel=1)
    cfg = run_bench.prepare_experiment(dict(trial.cfg, _active_shards=first_active,
                                            _plan=provenance.plan_stamp(trial.cfg, ['T', 'U'])))
    # Write a real slot record without a provider. Only the T shard has finished.
    run_bench.run_slot(cfg, 'std', [0], 'all', str(trial.tasks), str(trial.out), 8720, only={'T'}, dry_run=True)
    ledger = next(trial.out.glob('attempts_*.jsonl'))
    record = json.loads(ledger.read_text(encoding='utf-8'))
    assert record['status'] == 'dry'
    assert (record['slot_shards'], record['active_shards']) == (2, first_active)
    completed = dict(record, status='ok', graded=True, detail={'pending': True})
    ledger.write_text(json.dumps(completed) + '\n', encoding='utf-8')
    trial.args.unverified = True
    trial.args.only, trial.args.max_new = resume_only, 1
    trial.args.plan = True
    assert dispatch(trial) == 0 and not trial.calls
    trial.args.plan = False
    # The offline health stub stops the launch after the same successful preflight.
    assert dispatch(trial) != 0 and trial.calls == ['health']


@pytest.mark.parametrize('field', ['slot_shards', 'max_parallel', 'slots_per_arm'])
def test_changed_conditions_rejected_before_preview_or_health(trial, field, capsys):
    trial.args.unverified = True
    record = dict(seed(trial, 'provider_error'), **{field: 3})
    (trial.out / 'attempts_x.jsonl').write_text(json.dumps(record) + '\n', encoding='utf-8')
    for preview in (True, False):
        trial.args.plan = preview
        assert dispatch(trial) != 0 and not trial.calls
        assert field in capsys.readouterr().out


def test_changed_task_is_not_a_new_paid_slot(trial):
    seed(trial)
    trial.args.unverified = True
    (trial.tasks / 'T' / 'workspace' / 'change.txt').write_text('changed', encoding='utf-8')
    assert dispatch(trial) != 0 and not trial.calls


def test_mixed_platform_blocks_new_stage_before_gate(trial):
    trial.cfg['final_stage'] = 'stage2'
    trial.cfg['stages']['stage2'] = {'rep_from': 1, 'rep_to': 2}
    row = dict(seed(trial), host='elsewhere')
    (trial.out / 'attempts_x.jsonl').write_text(json.dumps(row), encoding='utf-8')
    trial.args.unverified = True
    assert dispatch(trial, 'stage2') != 0 and not trial.calls


@pytest.mark.parametrize('traffic', [[], [{'tag': 'A', 'status': 200}]])
def test_missing_model_proof_does_not_trigger_paid_repair(trial, traffic):
    seed(trial)
    for row in traffic:
        integrity.append_jsonl(str(trial.out / 'usage_x.jsonl'), row)
    trial.args.unverified = True
    trial.args.max_new = 0
    assert dispatch(trial) != 0 and not trial.calls


@pytest.mark.parametrize('provider, path, match', [
    ('deepseek', '/anthropic/v1/messages', True), ('openai', '/v1/chat/completions', True),
    ('anthropic', '/v1/messages?beta=true', True), ('deepseek', '/other', False),
    ('deepseek', '/anthropic/v1/messages', False),
])
def test_boot_probe_must_observe_a_local_model_post(trial, monkeypatch, provider, path, match):
    trial.cfg['llm_provider'] = provider
    ports = []
    def launch(cmd, timeout, env):
        from urllib.parse import urlsplit
        url = urlsplit(ports[0])
        assert url.hostname == '127.0.0.1'
        req = urllib.request.Request('http://' + url.netloc + path, data=json.dumps({
            'model': 'm' if match or path == '/other' else 'wrong', 'stream': True,
            'messages': [{'role': 'user', 'content': cmd[-1]}]}).encode(),
            headers={'Content-Type': 'application/json'})
        try:
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=3)
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
            message = json.loads(exc.read())['error']['message']
            return 1, json.dumps({'type': 'final', 'reason': {'kind': 'error', 'error': {
                'message': message, 'code': 'INVALID_REQUEST', 'status': 400}}}), ''
        except urllib.error.URLError:
            return 1, '', 'dsh: TRANSPORT: DeepSeek Messages transport failed'
        pytest.fail('offline boot endpoint unexpectedly succeeded')
    monkeypatch.setattr(bench, 'sh', launch)
    monkeypatch.setattr(isolation, 'materialize_patches', lambda c, a, s, base, *rest: ports.append(base) or [])
    assert bench.boot_probe(trial.cfg, 'std', str(trial.root))[0] is match


@pytest.mark.parametrize("declaration", [
    {"tools": [{"name": "web_fetch"}]},
    {"tools": [{"function": {"name": "web_search"}}]},
    {"tools": [{"name": "run_code", "description": "tools.web_fetch(url)"}]},
    {"system": [{"text": "SDK\n```ts\ntools.web_search: (args: {})"}]},
    {"messages": [{"role": "developer", "content": [{"type": "text", "text": "\ntools.web_fetch: (url)"}]}]},
])
def test_common_web_ban_applies_to_main_model_request(trial, monkeypatch, declaration):
    bases = []
    def launch(cmd, timeout, env):
        payload = {"model": "m", **declaration}
        payload["messages"] = [*payload.get("messages", []), {"role": "user", "content": cmd[-1]}]
        req = urllib.request.Request(bases[-1] + "/v1/messages", data=json.dumps(payload).encode())
        with pytest.raises(urllib.error.HTTPError) as info:
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=3)
        return 1, json.loads(info.value.read())["error"]["message"], ""
    monkeypatch.setattr(bench, "sh", launch)
    monkeypatch.setattr(isolation, "materialize_patches", lambda c, a, s, base, *rest: bases.append(base) or [])
    trial.cfg["common_patches"] = ["overlays/common.patch.yml"]
    ok, message = bench.boot_probe(trial.cfg, "std", str(trial.root))
    assert not ok and "tool-web" in message
    trial.cfg["common_patches"] = []
    # 没有公共覆盖层时也不得从主请求向模型提供联网工具。
    ok, message = bench.boot_probe(trial.cfg, "std", str(trial.root))
    assert not ok and "tool-web" in message


def test_user_examples_and_similarly_named_tools_do_not_count():
    import launch_probe
    assert not launch_probe.exposes_web_tools({
        "messages": [{"role": "user", "content": "tools.web_search: (args)"}],
        "system": "tools.web_fetcher(url)\nmytools.web_search(args)",
    })
    assert launch_probe.exposes_web_tools({"system": "tools.web_fetch"})


def test_smoke_only_counts_structured_tool_events(trial):
    log = trial.out / '_logs' / 'rid'
    (log / 'work').mkdir(parents=True)
    (trial.out / '_map.jsonl').write_text('{"rid":"rid","arm":"std"}\n', encoding='utf-8')
    (log / 'work' / 'answer.txt').write_text('{"toolName":"run_code"}', encoding='utf-8')
    (log / 'stderr.txt').write_text('{"name":"bash"}', encoding='utf-8')
    rows = [{'type': 'status', 'name': 'ignore'}, {'type': 'tool_use', 'toolName': 'read', 'callId': 'c'},
            {'type': 'tool_result', 'toolName': 'read', 'callId': 'c'}, {'type': 'final', 'tool': 'write'}]
    (log / 'events.jsonl').write_text(''.join(json.dumps(x) + '\n' for x in rows), encoding='utf-8')
    assert bench.tool_surface(str(trial.out), {'rid'}) == {'std': {'read': 1}}
    (log / 'session').mkdir()
    (log / 'session' / 'x.jsonl').write_text('{"type":"tool/call","data":{"name":"ops_read"}}\n', encoding='utf-8')
    # 审计 RT-01：session/ 在 agent 可写目录——不能覆盖宿主捕获的 events.jsonl 工具面，也不能在 events 缺失时充当 smoke 依据
    assert bench.tool_surface(str(trial.out), {'rid'}) == {'std': {'read': 1}}
    (log / 'events.jsonl').unlink()
    assert bench.tool_surface(str(trial.out), {'rid'}) == {'std': {}}


def test_setup_failure_before_profile_creation_revokes_previous_pass(trial, monkeypatch):
    cfg = run_bench.prepare_experiment(dict(trial.cfg, _require_verified=True))
    out = trial.out / '_setup'
    out.mkdir(parents=True)
    (out / 'std.dump.txt').write_text('ready', encoding='utf-8')
    bench.write_verified(cfg, str(out), {'dsh_version': cfg['_experiment']['dsh_version']})
    assert bench.check_verified(cfg)
    monkeypatch.setattr(bench, 'copy_credentials', lambda *a: None)
    monkeypatch.setattr(bench, 'sh', lambda *a, **k: (1, '', 'startup failed'))
    with pytest.raises(SystemExit, match='version'):
        bench.cmd_setup(trial.args)
    assert not bench.check_verified(cfg)
    assert not trial.calls


@pytest.mark.parametrize('mode', ['auxiliary', 'no_echo', 'exit_zero', 'invalid_config'])
def test_local_handshake_is_bound_to_primary_prompt_and_error(trial, monkeypatch, mode):
    seen = []
    def launch(cmd, timeout, env):
        assert env['DEEPSEEK_API_KEY'] != 'not-for-probes'
        text = 'title for the session' if mode == 'auxiliary' else cmd[-1]
        req = urllib.request.Request(seen[0] + '/v1/messages', data=json.dumps({
            'model': 'm', 'messages': [{'role': 'user', 'content': text}]}).encode())
        with pytest.raises(urllib.error.HTTPError) as info:
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=3)
        assert info.value.code == 400
        marker = json.loads(info.value.read())['error']['message']
        return (0 if mode == 'exit_zero' else 1, '' if mode == 'no_echo' else marker,
                'ValidationError' if mode == 'invalid_config' else '')
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'not-for-probes')
    monkeypatch.setattr(bench, 'sh', launch)
    monkeypatch.setattr(isolation, 'materialize_patches', lambda c, a, s, base, *rest: seen.append(base) or [])
    assert not bench.boot_probe(trial.cfg, 'std', str(trial.root))[0]


@pytest.mark.parametrize('etype, code, ok', [('final', 'TRANSPORT', True), ('status', 'TRANSPORT', False),
                                              ('final', 'INVALID_REQUEST', False)])
def test_docker_offline_probe_only_accepts_terminal_transport_error(trial, monkeypatch, etype, code, ok):
    trial.cfg['isolation'] = 'docker'
    def launch(cmd, timeout, env):
        assert cmd[cmd.index('--network') + 1] == 'none'
        return 1, json.dumps({'type': etype, 'reason': {'kind': 'error', 'error': {
            'code': code, 'message': 'DeepSeek Messages transport failed'}}}), ''
    monkeypatch.setattr(bench, 'sh', launch)
    assert bench.boot_probe(trial.cfg, 'std', str(trial.root))[0] is ok


@pytest.mark.parametrize('mode', ['plan', 'pending', 'done'])
def test_missing_js_cache_blocks_only_new_js_answers(trial, monkeypatch, mode, capsys):
    path = trial.tasks / 'T' / 'task.json'
    task = json.loads(path.read_text())
    path.write_text(json.dumps(dict(task, grader='polyglot_javascript')))
    monkeypatch.setenv('DSHB_NODEKIT', str(trial.root / 'absent'))
    trial.args.unverified = True
    trial.args.plan = mode == 'plan'
    if mode == 'done':
        seed(trial, 'timeout')
    rc = dispatch(trial)
    assert not trial.calls
    assert (rc != 0) == (mode == 'pending')
    assert ('Jest' in capsys.readouterr().out) == (mode != 'done')


@pytest.mark.parametrize('terminal', ['ok', 'timeout', 'exit1', 'work_missing'])
def test_clock_skew_never_bills_a_completed_cell_again(trial, terminal):
    # 先失败，校时后已有答卷的 ts 反而更小。不得根据时间戳重抽，也不能静默复活旧成绩。
    fault = seed(trial, 'provider_error')
    answer = dict(fault, rid='B', ts=0.5, status=terminal, graded=terminal != 'work_missing')
    integrity.append_jsonl(str(trial.out / 'attempts_y.jsonl'), answer)
    trial.args.unverified = True
    assert dispatch(trial) != 0 and not trial.calls
    # 核对后明确移出供应商失败记录，旧的有效答卷仍占位。
    opts = SimpleNamespace(runs='runs', status='provider_error', dry_run=False, purge_logs=False)
    assert bench.cmd_retry(opts) == 0
    trial.args.plan = True
    trial.args.max_new = 0
    assert dispatch(trial) == 0 and not trial.calls


@pytest.mark.parametrize('status', ['archive_error', 'unknown', 'ok', 'exit1'])
def test_uncertain_terminal_never_relaunches_automatically(trial, status):
    row = dict(seed(trial), status=status, graded=False)
    path = trial.out / 'attempts_x.jsonl'
    path.write_text(json.dumps(row) + '\n', encoding='utf-8')
    trial.args.unverified = True
    assert dispatch(trial) != 0 and not trial.calls
    opts = SimpleNamespace(runs='runs', status=status, dry_run=False, purge_logs=False, i_know_this_biases=False)
    assert bench.cmd_retry(opts) == 2 and path.read_text().strip() == json.dumps(row)
    opts.i_know_this_biases = True
    assert bench.cmd_retry(opts) == 0
    assert run_bench.forgotten_counts(str(trial.out), 'std', row['experiment']['id'], {'T': row['task_sha']}) == {('T', 0): 1}


def test_uncertain_orphan_does_not_disappear_from_resume(trial):
    row = seed(trial)
    (trial.out / 'attempts_x.jsonl').unlink()  # 映射已落盘，答卷账本未写入
    mapping = {k: row[k] for k in ('arm', 'task_id', 'rep', 'task_sha', 'rid')}
    mapping['experiment_id'] = row['experiment']['id']
    integrity.append_jsonl(str(trial.out / '_map.jsonl'), mapping)
    integrity.append_jsonl(str(trial.out / 'usage_0.jsonl'), {'tag': 'A', 'status': 200, 'resp_model': 'm'})
    trial.args.unverified = True
    assert dispatch(trial) != 0 and not trial.calls
    # 明确作废的运行仍有映射和用量，但不是孤立请求。
    integrity.append_jsonl(str(trial.out / '_forgotten.jsonl'), row)
    assert dispatch(trial) != 0 and trial.calls == ['health']


@pytest.mark.parametrize('order', ['earlier_file', 'later_file'])
def test_older_provider_failure_allows_normal_resume(trial, order):
    fault = seed(trial, 'provider_error')
    answer = dict(fault, rid='B', ts=2, status='ok', graded=True)
    name = 'attempts_a.jsonl' if order == 'earlier_file' else 'attempts_z.jsonl'
    integrity.append_jsonl(str(trial.out / name), answer)
    trial.args.unverified = True
    trial.args.plan = True
    trial.args.max_new = 0
    assert dispatch(trial) == 0 and not trial.calls


@pytest.mark.parametrize('action', ['regrade', 'calibrate'])
def test_damaged_ledger_cannot_replace_previous_scores_or_selection(trial, action):
    row = seed(trial)
    fp = trial.out / 'results_std_r0.jsonl'
    integrity.append_jsonl(str(fp), dict(row, **{'pass': True}))
    old = fp.read_bytes()
    (trial.out / '_map.jsonl').write_bytes(b'{"rid":')
    new_list = trial.root / 'selection.json'
    cmd = (['grade_runs.py', '--regrade'] if action == 'regrade' else
           ['calibrate.py', '--out', new_list, '--repeats', '1', '--arm', 'std'])
    proc = cli(*cmd, '--runs', trial.out, '--tasks', trial.tasks)
    assert proc.returncode and '_map.jsonl' in proc.stderr
    assert fp.read_bytes() == old and not new_list.exists()


@pytest.mark.parametrize('lock_name', ['runs', 'runs_pre', '_launch.lock'])
def test_calibration_shares_launch_and_selection_locks(trial, monkeypatch, lock_name):
    monkeypatch.setattr(sys, 'argv', ['bench.py', 'calibrate'])
    monkeypatch.setattr(bench, 'cmd_calibrate', lambda a: pytest.fail('must not change an active selection'))
    if lock_name == '_launch.lock':
        lock = integrity.ledger_lock(str(trial.out / '_setup'), lock_name)
    else:
        lock = integrity.ledger_lock(str(trial.root / lock_name))
    with lock, pytest.raises(SystemExit, match='lock'):
        bench.main()


def test_v140_zero_pending_never_builds_periodic_gate(trial, monkeypatch):
    trial.cfg["provider_probe_s"] = 1.0
    seed(trial)
    integrity.append_jsonl(str(trial.out / "usage_x.jsonl"), {"tag": "A", "status": 200, "resp_model": "m"})
    trial.args.unverified = True
    trial.args.max_new = 0
    monkeypatch.setattr(bench, "Gate", lambda *a: pytest.fail("started periodic probes"))
    assert dispatch(trial) == 0 and not trial.calls


def test_v140_direct_run_slots_zero_pending_skips_gate_without_max_new(trial, monkeypatch):
    trial.cfg["provider_probe_s"] = 1.0
    seed(trial)
    cfg = dict(trial.cfg)  # neither _require_verified nor _max_new set
    monkeypatch.setattr(bench, "Gate", lambda *a: pytest.fail("direct run_slots built Gate with 0 pending"))
    assert bench.run_slots(cfg, [("std", [0])], "all", str(trial.out), tasks_dir=str(trial.tasks)) is True


def test_v140_execute_slots_without_pending_fails_closed(trial, monkeypatch):
    cfg = run_bench.prepare_experiment(dict(trial.cfg))
    monkeypatch.setattr(bench, "Gate", lambda *a: pytest.fail("_execute_slots built Gate without _pending"))
    monkeypatch.setattr(bench.usage_proxy, "start", lambda *a, **kw: pytest.fail("proxy started without _pending"))
    assert bench._execute_slots(cfg, [("std", [0])], "all", str(trial.out), None, str(trial.tasks),
                                False, None, [], {}, {}, {}, [{"task_id": "T"}]) is True
