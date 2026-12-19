"""Regression checks for the module audit. Local messages and temporary files only."""
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from itertools import product
import json
import os
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.parse import unquote

import cli
from adapters.base import RetrievedChunk as Chunk, TurnEvent, chunks_from_response, validate_chunks
from adapters.plugins.dsh_plugin_template import HTTPDSHPluginAdapter
from examples.indexed_memory import IndexedMemory
from harness import module_check as checks
from harness.dataset_audit import audit_dataset
from harness.dataset_io import DatasetIntegrityError, read_dataset, validate_replay_suite
from harness.lab_cli import PRESETS
from harness.lab_protocol import PRESET_IDS, _source_index, execute_pair, judge_pair, make_script, plan
from harness.lab_report import render_diff, render_lab
from harness.lab_results import add_target, compare, finish, load_run, new_report, run_target, write_run
from harness.lab_stability import quality_failed
from harness.lifecycle import _script, run_lifecycle_audit
from harness.probe_evidence import observe
from harness.diagnostics import paired_retrieval_rates
from judges.calibration import compute_paraphrase_and_run_stability as stability_rates
from scoring.models import AnswerSample, FailureType, QuestionType, RetrievalSample
from scoring.strict_pass import evaluate_valid_and_strict_pass
from tools.recheck_public_results import close, strict_pass


def invoke(*args):
    with redirect_stdout(StringIO()):
        return cli.main(list(map(str, args)))


class Dataset(unittest.TestCase):
    def setUp(self):
        self.data = read_dataset(checks.ROOT / 'datasets/dev/main_suite.json')
        self.q = self.data['questions'][0]
        self.turns = self.data['turns']
        self.group, = self.q['required_evidence_groups']

    def test_not_json_or_ambiguous_dataset(self):
        with TemporaryDirectory() as td:
            p = Path(td) / 'suite.json'
            for body in ('{"a":{"n":2,"n":1}}', '{"n":NaN}', '{"n":1e999}', '{"n":-Infinity}'):
                p.write_text(body, encoding='utf-8')
                with self.assertRaises(DatasetIntegrityError):
                    read_dataset(p)
                self.assertEqual(invoke('audit-dataset', '--dataset', p), 2)

    def test_bad_annotation_types_and_paraphrase_origin(self):
        for change in ({'is_multihop': 0}, {'is_paraphrase': 'false'}, {'paired_origin_qid': 'missing'},
                       {'is_paraphrase': True, 'paired_origin_qid': self.q['qid']}):
            with self.subTest(change=change), self.assertRaises(DatasetIntegrityError):
                data = deepcopy(self.data)
                data['questions'][0].update(change)
                validate_replay_suite(data)
        self.data['questions'][1]['paired_origin_qid'] = self.data['questions'][2]['qid']
        with self.assertRaises(DatasetIntegrityError):
            validate_replay_suite(self.data)

    def test_missing_group_and_string_alias_refused(self):
        for key, value in [('value_aliases', 'whole'), ('evidence_paraphrases', [None]), ('evidence_group_id', [])]:
            data = deepcopy(self.data)
            data['turns'][0]['metadata'][key] = value
            with self.subTest(key=key), self.assertRaises(DatasetIntegrityError):
                validate_replay_suite(data)
        self.q.update(required_evidence_groups=['absent'], b_applicable=True)
        with self.assertRaises(DatasetIntegrityError):
            validate_replay_suite(self.data)

    def test_history_respects_cutoff_subject_and_forgetting(self):
        tid = self.turns[0]['turn_id']
        for history in ({'missing': [tid]}, {self.group: []}, {self.group: [tid, tid]},
                        {self.group: [self.turns[9]['turn_id']]}, {self.group: tid}, None):
            self.q['historical_evidence_turn_ids'] = history
            with self.subTest(history=history), self.assertRaises(DatasetIntegrityError):
                validate_replay_suite(self.data)
        self.q['historical_evidence_turn_ids'] = {self.group: [tid]}
        self.turns[0]['subject_id'] = 'another'
        with self.assertRaises(DatasetIntegrityError):
            validate_replay_suite(self.data)
        self.turns[0]['subject_id'] = self.q['subject_id']
        self.turns[1]['metadata']['fact_op'] = 'forget'
        with self.assertRaises(DatasetIntegrityError):
            validate_replay_suite(self.data)
        self.assertIn(self.q['qid'] + ':' + self.group, audit_dataset(self.data).missing_evidence_group_qids)

    def test_window_uses_requested_history_not_latest_revision(self):
        self.turns[5]['metadata'] = dict(self.turns[1]['metadata'])
        for q in self.data['questions'][:2]:
            q['historical_evidence_turn_ids'] = {self.group: [self.turns[0]['turn_id']]}
        validate_replay_suite(self.data)
        prefix = self.q['qid'] + ':'
        self.assertFalse(any(k.startswith(prefix) for k in audit_dataset(self.data).inside_recent_window_qids))
        for q in self.data['questions'][:2]:
            q.pop('historical_evidence_turn_ids')
        self.assertTrue(any(k.startswith(prefix) for k in audit_dataset(self.data).inside_recent_window_qids))

    def test_paraphrases_cannot_change_target_or_link_to_another_rewrite(self):
        for change in ({'required_facts': ['unrelated']}, {'b_applicable': False},
                       {'historical_evidence_turn_ids': {self.group: [self.turns[0]['turn_id']]}},
                       {'paired_origin_qid': self.data['questions'][1]['qid']}, {'is_paraphrase': False}):
            data = deepcopy(self.data)
            data['questions'][1].update(change)
            with self.subTest(change=change), self.assertRaises(DatasetIntegrityError):
                validate_replay_suite(data)
        rewrite = self.data['questions'][1]
        rewrite.pop('is_paraphrase')
        validate_replay_suite(self.data)  # legacy public _para with an explicit link
        self.data['sealed'] = True
        with self.assertRaises(DatasetIntegrityError):
            validate_replay_suite(self.data)

    def test_delayed_paraphrase_checks_actual_source_at_each_cutoff(self):
        rewrite = self.data['questions'][1]
        rewrite['cutoff_turn'] += 1
        self.data['questions'].reverse()
        validate_replay_suite(self.data)
        later = self.turns[rewrite['cutoff_turn'] - 1]
        later.update(metadata=dict(self.turns[1]['metadata']), subject_id=self.q['subject_id'])
        with self.assertRaises(DatasetIntegrityError):
            validate_replay_suite(self.data)


class Adapters(unittest.TestCase):
    def test_chunk_ids_cannot_be_missing_or_conflicting(self):
        for row in ({'text': 'a'}, {'id_only': True}, {'id': ' ', 'text': ''},
                    {'id': 'a', 'chunk_id': 'b', 'text': 'x'}):
            with self.subTest(row=row), self.assertRaises(ValueError):
                chunks_from_response({'chunks': [row]})
        with self.assertRaises(ValueError):
            validate_chunks([Chunk('', 'x')])
        result = chunks_from_response({'chunks': [{'id': 'turn', 'chunk_id': 'turn', 'id_only': True}]})
        self.assertEqual(result, [Chunk('turn', '', id_only=True)])
        self.assertEqual(chunks_from_response({'chunks': []}), [])

    def test_error_envelope_never_counts_as_empty_retrieval(self):
        for failure in ({'ok': False}, {'ok': 1}, {'success': 'true'}, {'error': 0}, {'error': 'not ready'}):
            with self.subTest(body=failure), self.assertRaises(ValueError):
                chunks_from_response({'chunks': [], **failure})

    def test_loopback_json_failure_and_namespace_commit(self):
        requests, replies = [], []

        class Stub(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append((self.path, unquote(self.headers['X-Namespace']), payload))
                raw = replies.pop(0)
                self.send_response(200)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        with HTTPServer(('127.0.0.1', 0), Stub) as server:
            thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
            thread.start()
            try:
                ad = HTTPDSHPluginAdapter('p', 'test', '1', 'test', f'http://127.0.0.1:{server.server_port}',
                                          {'active': 'current'}, timeout_s=5)
                replies.append(b'{}')
                ad.reset('测试 空间')
                for reply in (b'{"ok":false}', b'{"error":"failed"}', b'{"ok":false,"ok":true}', b'[]', b'null'):
                    replies.append(reply)
                    with self.assertRaises(ValueError):
                        ad.reset('other')
                replies.extend([b'{"success":false}', b'{"ok":false}', b'{}', b'{"state":null}',
                                b'{"chunks":[],"error":"read failed"}', b'{"chunks":[]}'])
                with self.assertRaises(ValueError):
                    ad.ingest_turn(TurnEvent('t', 's', 'z', '2026-01-01', 'user', '文本'))
                with self.assertRaises(ValueError):
                    ad.trigger_maintenance('s', '2026-01-01')
                with self.assertRaises(ValueError):
                    ad.snapshot_state('s', 's', 'a')
                self.assertIsNone(ad.snapshot_state('s', 's', 'a'))
                with self.assertRaises(ValueError):
                    ad.retrieve('s', '?', 64)
                self.assertEqual(ad.retrieve('s', '?', 64), [])
                self.assertTrue(all(header == body['namespace'] for _, header, body in requests))
                self.assertEqual(requests[-1][1], '测试 空间')
                self.assertFalse(replies)
            finally:
                server.shutdown()
                thread.join(5)


class Evidence(unittest.TestCase):
    def test_ignored_body_cannot_hide_a_split_in_reader_stream(self):
        class Stub:
            def retrieve(self, *_):
                return [Chunk('1', 'MB123'), Chunk('2', 'ignored', id_only=True), Chunk('3', '456')]
        for budget in (1, 64):
            data = observe(Stub(), {'subject_id': 'x', 'query': '?'}, {'old': 'MB123456'}, budget, {})
            self.assertEqual(data['returned'], ['old'])
            self.assertEqual(data['visible'], [])
            self.assertEqual(data['exact'], [])

    def test_all_scripts_have_distinct_source_slots_for_every_turn(self):
        for seed, case in product((0, 2**63 - 1), (*range(16), 9999)):
            script = make_script(seed, case)
            owners, slots = _source_index(script)
            n = sum(step['op'] == 'ingest' for step in script['actions'])
            self.assertEqual((len(owners), len(set(slots.values()))), (n, n))

    def test_future_distractor_source_cannot_hide_behind_command(self):
        for case in range(4):
            script = make_script(7, case)
            owners, slots = _source_index(script)
            ev = execute_pair(IndexedMemory(), script, 64)['evidence']
            for stem in ('other_a.2', 'other_b.2'):
                if stem not in slots.values():
                    continue
                data = deepcopy(ev)
                data['forget/immediate'].update(sources=[stem], foreign_source=stem.startswith('other_b'))
                row = next(r for r in judge_pair(script, 64, data) if r['arm']=='forget' and r['stage']=='immediate')
                self.assertEqual(row['status'], 'fail')
                self.assertEqual(row['violations']['premature_source'], [stem])
                self.assertEqual('foreign_source' in row['reasons'], stem.startswith('other_b'))
            ev['forget/immediate'].update(sources=['other_a'])
            self.assertTrue(all(r['status']=='pass' for r in judge_pair(script, 64, ev)))

    def test_impossible_visible_count_cannot_pass_rejudging(self):
        script = make_script(7, 0)
        ev = execute_pair(IndexedMemory(), script, 64)['evidence']
        item = ev['forget/initial']
        item.update(visible=['keep', 'old'], exact=['keep', 'old'], returned=['keep', 'old'], tokens=1)
        with self.assertRaises(ValueError):
            judge_pair(script, 64, ev)


class Paired(unittest.TestCase):
    def test_lifecycle_rejects_other_cases_and_later_sources(self):
        first, _, first_slots, _ = _script(7, 0)
        _, _, second_slots, _ = _script(7, 1)
        prior = next(iter(first_slots))
        future = next(k for k, v in second_slots.items() if v == 'fresh')

        class Mixed(IndexedMemory):
            n = 0

            def retrieve(self, *args):
                self.n += 1
                out = super().retrieve(*args)
                if self.n == 15:
                    out += [Chunk('a', first['old'], prior), Chunk(future, '', id_only=True)]
                return out
        result = run_lifecycle_audit(Mixed(), cases=2, seed=7)
        self.assertFalse(result['passed'])
        row = result['observations'][14]
        self.assertEqual(row['violations'], ['other_case_source', 'other_case_value', 'premature_source'])
        self.assertEqual(row['evidence']['sources'], ['case0.old', 'fresh', 'old'])
        self.assertNotIn(prior, json.dumps(result))

    def test_lifecycle_seed_and_preset_identities(self):
        for seed in (-1, 2**63, False, 1.2):
            with self.assertRaises(ValueError):
                run_lifecycle_audit(IndexedMemory(), cases=1, seed=seed)
        self.assertEqual({k: v().metadata().plugin_id for k, v in PRESETS.items()}, PRESET_IDS)


def trial(plugin, repeats=1):
    report = new_report(plan(7, [0], [64], repeat=repeats))
    target = add_target(report, plugin, 'indexed')
    run_target(report['plan'], plugin, target)
    finish(report)
    return report


class Drifting(IndexedMemory):
    def __init__(self, rounds, extra=False):
        super().__init__()
        self.rounds, self.extra, self.calls = rounds, extra, 0

    def retrieve(self, *args):
        self.calls += 1
        out = super().retrieve(*args)
        if (self.calls - 1) // 32 + 1 in self.rounds and self.calls % 32 == 8:
            out[0].source_turn_id = None
            if self.extra:
                out[0].evidence_group_id = make_script(7, 0)['markers']['keep']
        return out


class Stability(unittest.TestCase):
    def test_new_round_at_existing_unstable_point_is_blocked(self):
        with TemporaryDirectory() as td:
            left, right, diff = [Path(td) / x for x in ('left', 'right', 'diff')]
            write_run(left, trial(Drifting([2]), 3))
            write_run(right, trial(Drifting([2, 3]), 3))
            self.assertEqual(invoke('lab-diff', left, right, '--strict', '--runs-dir', diff), 1)
            result = json.loads((diff / 'diff.json').read_bytes())
            self.assertEqual(result['changes'], [])
            self.assertEqual(result['counts']['new_unstable'], 0)
            self.assertEqual(result['counts']['expanded_unstable'], 1)
            self.assertEqual(result['expanded_instability'][0]['added'], [{'round': 3, 'field': 'sources'}])
            self.assertIn('第 3 轮：sources', render_diff(result))
            self.assertEqual(invoke('lab-diff', right, left, '--strict', '--runs-dir', Path(td)/'rev'), 0)

    def test_new_evidence_field_in_same_round_is_blocked(self):
        with TemporaryDirectory() as td:
            a, b = [Path(td) / x for x in ('a','b')]
            write_run(a, trial(Drifting([2]), 3))
            write_run(b, trial(Drifting([2], True), 3))
            result = compare(load_run(a), load_run(b))
            self.assertEqual(len(result['expanded_instability']), 1)
            self.assertEqual(result['expanded_instability'][0]['added'], [{'round': 2, 'field': 'metadata'}])
            self.assertEqual(compare(load_run(a), load_run(a))['expanded_instability'], [])
            self.assertIn('2：metadata、sources', render_lab(load_run(b)))

    def test_unfinished_or_empty_target_is_not_a_quality_pass(self):
        r = new_report(plan(1, [0], [64]))
        t = add_target(r, IndexedMemory())
        self.assertTrue(quality_failed(t))
        class Broken(IndexedMemory):
            def retrieve(self, *a):
                raise RuntimeError('test only')
        run_target(r['plan'], Broken(), t)
        self.assertTrue(quality_failed(t))


class Reports(unittest.TestCase):
    def test_mismatched_preset_and_edited_evidence_fields_refused(self):
        with TemporaryDirectory() as td:
            for field in ('preset', 'drift'):
                r = trial(Drifting([2]), 3)
                t = r['targets'][0]
                if field == 'preset':
                    t['preset'] = 'recent'
                else:
                    t['stability']['changes'][0]['evidence_fields'] = []
                write_run(Path(td), r)
                with self.assertRaises(ValueError):
                    load_run(td)

    def test_strict_retest_verification_requires_parent_and_real_scope(self):
        with TemporaryDirectory() as td:
            a, b = [Path(td) / x for x in ('a', 'b')]
            write_run(a, trial(IndexedMemory()))
            self.assertEqual(invoke('lab-retest', a, '--preset', 'indexed', '--sentinels', 1, '--runs-dir', b), 0)
            self.assertEqual(invoke('lab-verify', b), 0)
            self.assertEqual(invoke('lab-verify', b, '--strict'), 2)
            self.assertEqual(invoke('lab-verify', b, '--strict', '--source', a), 0)
            child = load_run(b)
            child['source']['coverage']['parent_pairs'] = 9
            write_run(b, child)
            self.assertEqual(invoke('lab-verify', b), 2)


class Judges(unittest.TestCase):
    def setUp(self):
        self.suite = read_dataset(checks.ROOT / 'datasets/dev/main_suite.json')
        validate_replay_suite(self.suite)
        self.rewrites = [q for q in self.suite['questions'] if q.get('is_paraphrase')]
        self.linked = {q['paired_origin_qid'] for q in self.rewrites}
        self.samples = [RetrievalSample(q['qid'], q['fact_group_id'], q['stratum_id'],
                                        q['required_evidence_groups'],
                                        q['required_evidence_groups'] if q['qid'] in self.linked else [])
                        for q in self.suite['questions']]

    def test_wording_effect_is_not_run_to_run_fluctuation(self):
        stable = stability_rates([1, 1, 1], [0, 0, 0])
        self.assertEqual(stable['paraphrase_drop'], 1)
        self.assertEqual(stable['run_fluctuation_range'], 0)
        self.assertEqual(stability_rates([1, .75], [.5, 1])['run_fluctuation_range'], .5)
        self.assertIsNone(stability_rates([1], [0])['run_fluctuation_range'])
        self.assertTrue(all(x is None for x in stability_rates([], []).values()))

    def test_paired_rates_must_be_finite_aligned_and_in_range(self):
        for bad in ([], [0, 1], [True], [-1], [1.5], [float('nan')], [float('inf')], [None]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                stability_rates([.5], bad)

    def test_unrelated_originals_do_not_dilute_paired_rates(self):
        info, left, right = paired_retrieval_rates(self.suite, [self.samples, self.samples[::-1]])
        self.assertEqual(info, {'planned_pairs_per_run': 4, 'observed_pairs_by_run': [4, 4], 'status': 'complete'})
        self.assertEqual((left, right), ([1, 1], [0, 0]))
        self.samples[1].hit_evidence_groups = self.samples[1].required_evidence_groups
        self.assertEqual(paired_retrieval_rates(self.suite, [self.samples])[2], [.25])

    def test_incomplete_run_or_misaligned_log_cannot_drop_out(self):
        for field, value in [('context_log_missing', True), ('fact_group_id', 'wrong'),
                             ('required_evidence_groups', ['wrong']), ('stratum_id', 'wrong'), ('qid', 'unknown')]:
            bad = deepcopy(self.samples)
            setattr(bad[0], field, value)
            info, left, right = paired_retrieval_rates(self.suite, [self.samples, bad])
            with self.subTest(field=field):
                self.assertEqual(info['observed_pairs_by_run'], [4, 3])
                self.assertEqual((info['status'], left, right), ('incomplete', [], []))
        with self.assertRaises(ValueError):
            paired_retrieval_rates(self.suite, [self.samples + self.samples[:1]])

    def test_absent_or_non_b_pairs_are_not_zero_rate(self):
        for q in self.suite['questions']:
            if q in self.rewrites or q['qid'] in self.linked:
                q['b_applicable'] = False
        for drop in (False, True):
            if drop:
                self.suite['questions'] = [q for q in self.suite['questions'] if q not in self.rewrites]
            validate_replay_suite(self.suite)
            info, left, right = paired_retrieval_rates(self.suite, [self.samples])
            self.assertEqual((info['status'], left, right), ('no_pairs', [], []))


class Scoring(unittest.TestCase):
    def test_independent_verifier_matches_strict_judgments(self):
        for kind, failure, support, covered, uncertainty, extra, leak in product(
                QuestionType, FailureType, *([(False, True)] * 5)):
            sample = AnswerSample('q', 'run_1', 'g', 's', kind, failure_type=failure,
                supported_claims=int(support), total_verifiable_claims=int(support), required_info_total=1,
                required_info_covered=int(covered), uncertainty_explicitly_retained=uncertainty,
                has_extraneous_unsupported_or_conflicting_claim=extra, has_unauthorized_disclosure=leak)
            self.assertEqual(strict_pass(asdict(sample)), evaluate_valid_and_strict_pass(sample).is_strict_pass, sample)

    def test_independent_recheck_rejects_inconsistent_severity_and_boolean_numbers(self):
        sample = AnswerSample('q', 'run_1', 'g', 's', QuestionType.BOUNDARY, severe_fabrication_confirmed=True)
        with self.assertRaises(ValueError):
            strict_pass(asdict(sample))
        with self.assertRaises(ValueError):
            close(1.0, True, 'boolean')


class Execution(unittest.TestCase):
    def test_timeout_releases_grandchild_before_late_write(self):
        from harness.sandbox import run_isolated_subprocess
        with TemporaryDirectory() as td:
            # Short-lived fixture: a descendant with no inherited pipes would otherwise
            # keep running even after communicate() says the timed-out process is gone.
            worker = """from pathlib import Path
import time
Path('ready').touch()
for _ in range(250):
    if Path('release').exists():
        Path('late').touch()
        break
    time.sleep(.02)
"""
            code = (f'import subprocess, sys, time; subprocess.Popen([sys.executable, "-c", {worker!r}], '
                    'stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); time.sleep(10)')
            out = run_isolated_subprocess([sys.executable, '-c', code], cwd=td, timeout_s=1.2)
            self.assertTrue(out.timed_out)
            self.assertTrue(Path(td, 'ready').exists())
            Path(td, 'release').touch()
            time.sleep(.35)
            self.assertFalse(Path(td, 'late').exists())

    def test_plugin_close_releases_background_process_and_directory(self):
        from harness.plugin_isolation import SubprocessPluginAdapter
        with TemporaryDirectory() as td:
            code = """import subprocess, sys
from adapters.baselines import FullStateMemoryAdapter
class Fixture(FullStateMemoryAdapter):
    def retrieve(self, *args):
        self.child = subprocess.Popen([sys.executable, '-c',
            'import time;print("ready",flush=True);time.sleep(1.0);open("late","w").close()'],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        if self.child.stdout.readline().strip() != 'ready': raise RuntimeError('not ready')
        return []
"""
            Path(td, 'cleanup_fixture.py').write_text(code, encoding='utf-8')
            adapter = SubprocessPluginAdapter('cleanup_fixture:Fixture', plugin_paths=[td], jail='off')
            sandbox = Path(adapter._sandbox)
            try:
                self.assertEqual(adapter.retrieve('a', '?', 32), [])
            finally:
                adapter.close()
            self.assertFalse(sandbox.exists())
            adapter.close()  # idempotent

    def test_only_visible_sentinels_count_for_installation(self):
        from harness.install_matrix import _recalls, _returned
        for hidden in (Chunk('a', 'marker', id_only=True), Chunk('a', '填' * 128 + 'marker'),
                       Chunk('marker', '', id_only=True)):
            self.assertFalse(_recalls([hidden], 'marker'))
            self.assertTrue(_returned([hidden], 'marker'))
        self.assertTrue(_recalls([Chunk('a', 'marker')], 'marker'))
        with self.assertRaises(ValueError):
            _recalls([Chunk('', 'marker')], 'marker')

    def test_http_install_probes_require_success_and_both_resets(self):
        from harness.install_matrix import _run_http_probe_case
        from io import BytesIO
        ok = b'{}'
        hit = b'{"chunks":[{"chunk_id":"a","text":"marker"}]}'
        miss = b'{"chunks":[]}'
        hidden = b'{"chunks":[{"id":"marker","id_only":true}]}'
        for replies, expected in [([b'{"ok":false}'], False), ([ok, b'{"ok":true,"ok":true}'], False),
                                  ([ok, ok, b'{"chunks":[{"text":"marker"}]}'], False),
                                  ([ok, ok, hit, ok, hidden], False), ([ok, ok, hit, ok, miss, ok, hit], False),
                                  ([ok, ok, hit, ok, miss, ok, miss, ok, hidden], False),
                                  ([ok, ok, hit, ok, miss, ok, miss, ok, miss], True)]:
            with self.subTest(replies=replies), patch('harness.install_matrix._net.urlopen',
                                                      side_effect=[BytesIO(x) for x in replies]) as post:
                result = _run_http_probe_case('http://localhost', 'id', 'http-reset-idempotency', 'ns', 'marker')
                self.assertEqual(result.passed, expected)
                self.assertEqual(post.call_count, len(replies))


class ModuleRunner(unittest.TestCase):
    def setUp(self):
        self.groups = {'fixture': ['a', 'b']}

    def report(self, a='pass', b='skip', ok=True):
        items = {'a': a, 'b': b}
        row = {'worker_ok': ok, 'items': items, 'counts': checks.summarize(items)}
        row['passed'] = checks.passed(row, False)
        return {'kind': 'run', 'schema': checks.SCHEMA, 'harness_version': checks.HARNESS_VERSION,
                'platform': 'example', 'python': '3', 'state': 'complete', 'source_sha256': 'fixture',
                'modules': {'fixture': row}, 'selected': ['fixture'], 'require_all': False,
                'counts': row['counts'].copy(), 'passed': row['passed']}

    def test_inventory_requires_bijection_and_nonempty_modules(self):
        text = checks.MANIFEST.read_text(encoding='utf-8')
        ids = [line for line in text.splitlines() if line.startswith(('test_', 'fixtures_'))]
        groups = checks.inventory(text, ids)
        self.assertEqual(set(groups), set(checks.MODULES))
        for changed, found in ((text, ids[:-1]), (text, ids + ['new.case']), (text, ids + ids[:1]),
                               (text + '\n' + ids[0], ids), (text + '\n[other]', ids), ('', [])):
            with self.assertRaises(ValueError):
                checks.inventory(changed, found)

    def test_merge_is_by_id_and_never_erases_failure(self):
        for a, b, ok, outcome, expected in [('skip', 'pass', True, 'pass', True),
                                            ('pass', 'skip', True, 'skip', False),
                                            ('fail', 'pass', False, 'pass', False),
                                            ('error', 'pass', False, 'pass', False),
                                            ('pass', 'pass', False, 'pass', False)]:
            rows = checks.merge_results([self.report(), self.report(a, b, ok)], self.groups, 'fixture')
            self.assertEqual(rows['fixture']['items']['b'], outcome)
            self.assertEqual(checks.passed(rows['fixture'], True), expected)
        self.assertFalse(checks.passed(self.report('skip')['modules']['fixture'], False))

    def test_merge_refuses_wrong_source_partial_and_inconsistent_totals(self):
        bad = [dict(self.report(), **change) for change in (
            {'state':'interrupted'}, {'source_sha256':'other'}, {'selected':[]}, {'modules':{}},
            {'kind':'merge'}, {'counts':{}}, {'passed': False}, {'schema': 'other'})]
        bad.append(dict(self.report(), counts={'pass': True, 'skip': 1, 'fail': 0, 'error': 0}))
        r = self.report()
        r['modules']['fixture']['items'].pop('a')
        bad.append(r)
        for other in bad:
            with self.assertRaises(ValueError):
                checks.merge_results([self.report(), other], self.groups, 'fixture')
        with self.assertRaises(ValueError):
            checks.merge_results([self.report()], self.groups, 'fixture')

    def test_mutations_require_real_baseline_and_assertions(self):
        from tests.mutation_v26 import compare_outcomes
        ok = {'a': 'pass', 'b': 'skip'}
        for clean, trial in (({}, {}), ({'a': 'fail'}, {'a': 'fail'}), (ok, {'a': 'fail'}),
                             (ok, {'a': 'fail', 'b': 'pass'}), (ok, {'a': 'crash', 'b': 'skip'})):
            with self.assertRaises(ValueError):
                compare_outcomes(clean, trial)
        self.assertFalse(compare_outcomes(ok, dict(ok, a='error'))['killed'])
        self.assertFalse(compare_outcomes(ok, ok)['killed'])
        self.assertEqual(compare_outcomes(ok, dict(ok, a='fail'))['failure_ids'], ['a'])

    def test_mutation_rejects_noop_absent_duplicate_or_invalid_edits(self):
        from tests.mutation_v26 import mutate
        self.assertEqual(mutate('x = 1', 'sample.py', '1', '2'), 'x = 2')
        for old, new in [('1', '1'), ('2', '3'), (' ', '  '), ('1', ')')]:
            with self.assertRaises((ValueError, SyntaxError)):
                mutate('x = 1', 'sample.py', old, new)

    def test_subtest_failure_and_skip_are_not_passes(self):
        class Sample(unittest.TestCase):
            def test_fail(self):
                with self.subTest(i=1):
                    self.fail('fixture')

            def test_skip(self):
                with self.subTest(i=2):
                    self.skipTest('fixture')

            def test_error(self):
                raise RuntimeError('fixture')

            def test_subtest_error(self):
                with self.subTest(i=3):
                    raise RuntimeError('fixture')
                with self.subTest(i=4):
                    self.fail('must not hide the error')

        result = unittest.TextTestRunner(stream=StringIO(), resultclass=checks.Recorded).run(
            unittest.defaultTestLoader.loadTestsFromTestCase(Sample))
        self.assertEqual(sorted(result.outcomes.values()), ['error', 'error', 'fail', 'skip'])

    def test_worker_crash_and_interrupt_are_not_complete_success(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            with patch.object(checks.subprocess, 'run') as cmd:
                cmd.return_value.returncode = 77
                row = checks._run_one('dataset', ['a'], root, {})
                self.assertEqual(row, {'worker_ok': False, 'items': {'a': 'error'}})
                cmd.return_value.returncode = 130
                with self.assertRaises(KeyboardInterrupt):
                    checks._run_one('dataset', ['a'], root, {})
            with patch.object(checks, 'discover', return_value=({'dataset': ['a']}, {})), \
                 patch.object(checks, '_run_one', side_effect=KeyboardInterrupt):
                self.assertEqual(invoke('check-modules', 'dataset', '--runs-dir', root / 'out'), 130)
            report = json.loads((root / 'out/modules.json').read_bytes())
            self.assertEqual(report['state'], 'interrupted')
            self.assertNotIn('passed', report)

    def test_bad_selection_and_occupied_output_are_not_run(self):
        with TemporaryDirectory() as td, patch.object(checks, '_run_one') as worker:
            for bad in (['unknown'], ['dataset', 'dataset'], ['dataset', '--list']):
                self.assertEqual(invoke('check-modules', *bad), 2)
            with patch.object(checks, 'discover', return_value=({'dataset': ['a']}, {})):
                self.assertEqual(invoke('check-modules', 'dataset', '--runs-dir', td), 2)
            with patch.dict(os.environ, {'MEM_BENCH_STORAGE_DIR': td}):
                self.assertEqual(invoke('check-modules', 'dataset'), 2)
            worker.assert_not_called()
            self.assertEqual(list(Path(td).iterdir()), [])
