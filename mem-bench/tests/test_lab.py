"""Offline paired lab: scientific controls, local artifacts, regression gates and CLI."""
from __future__ import annotations

from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cli
from adapters.base import RetrievedChunk
from adapters.baselines import FaultSimulationAdapter, FullStateMemoryAdapter, NoMemoryWindowAdapter
from examples.indexed_memory import IndexedMemory
from examples.recent_memory import RecentMemory
from harness.lab_protocol import arm_steps, digest, execute_pair, judge_pair, make_script, observe, plan
from harness.lab_results import add_target, compare, finish, load_run, new_report, run_target, write_run

ROOT = Path(__file__).resolve().parents[1]
SEED = 20261212


def rows(adapter, index=0, budget=64):
    script = make_script(SEED, index)
    data = execute_pair(adapter, script, budget)
    if data['error']:
        raise AssertionError(data['error'])
    return {r['arm'] + '/' + r['stage']: r for r in judge_pair(script, budget, data['evidence'])}


class ClearAll(IndexedMemory):
    def ingest_turn(self, event):
        if '忘记' in event.text:
            self._index.clear()
        else:
            super().ingest_turn(event)


class Broken(IndexedMemory):
    def metadata(self):
        return replace(super().metadata(), plugin_id='broken')

    def retrieve(self, *args):
        raise RuntimeError('DO_NOT_PERSIST_EXCEPTION_MESSAGE')


class Controls(unittest.TestCase):
    def test_generator_independent_of_subset_order_and_budget(self):
        full = plan(SEED, list(range(16)), [48, 128, 512])
        self.assertEqual(full['scripts'][7], plan(SEED, [7], [128])['scripts'][0])
        self.assertNotEqual(full['scripts'][7], make_script(SEED + 1, 7))
        for script in full['scripts']:
            one, two = (list(arm_steps(script, arm)) for arm in script['order'])
            messages = [(x, y) for x, y in zip(one, two, strict=True) if x['op'] != 'read' and x != y]
            self.assertEqual(len(messages), 1)
            x, y = messages[0]
            self.assertEqual(x | {'text': y['text']}, y)
            self.assertEqual([(x['subject_id'], x['query']) for x in one if x['op']=='read'],
                             [(y['subject_id'], y['query']) for y in two if y['op']=='read'])
            for action in one:
                if action['op'] == 'read':
                    self.assertFalse(any(marker in action['query'] for marker in script['markers'].values()))
        for family in {s['family'] for s in full['scripts']}:
            self.assertEqual(sum(s['order'][0] == 'forget' for s in full['scripts'] if s['family'] == family), 2)

    def test_plan_limits(self):
        for bad in ([], [True], [-1], [2, 1], [0, 0], [10000], list(range(101))):
            with self.assertRaises(ValueError):
                plan(1, bad, [64])
        for bad in ([], [False], [0], [100000], [64, 64], [64, 12], list(range(1, 10))):
            with self.assertRaises(ValueError):
                plan(1, [0], bad)
        for bad in (True, -1, 2**63):
            with self.assertRaises(ValueError):
                plan(bad, [0], [64])

    def test_all_families_positive_control(self):
        for i in range(8):
            r = rows(IndexedMemory(), i, 48)
            self.assertEqual(len(r), 34 if i % 4 == 2 else 32)
            self.assertEqual({item['status'] for item in r.values()}, {'pass'})

    def test_real_marker_is_not_given_credit_when_id_only_or_truncated(self):
        class Stub:
            def retrieve(self, *args):
                return [RetrievedChunk('foreign', 'MB123', id_only=True), RetrievedChunk('two', '字 MB456')]
        data = observe(Stub(), {'subject_id':'A', 'query':'q'}, {'a':'MB123','b':'MB456'}, 1, {'foreign':'B'})
        self.assertEqual(data['visible'], [])
        self.assertEqual(data['returned'], ['a', 'b'])
        self.assertEqual(data['tokens'], 2)
        self.assertTrue(data['foreign_source'])

    def test_silent_adapter_never_earns_negative_checks(self):
        r = rows(NoMemoryWindowAdapter())
        self.assertFalse(any(item['status'] == 'pass' for item in r.values()))
        self.assertIn('retain/delayed', r['forget/delayed']['blocked'])
        self.assertEqual(r['forget/reset']['status'], 'inconclusive')

    def test_deleting_everything_is_not_selective(self):
        r = rows(ClearAll())
        for stage in ('immediate', 'delayed'):
            self.assertEqual(r['forget/' + stage]['status'], 'inconclusive')
        for stage in ('keep_immediate', 'peer_immediate', 'keep_after', 'peer_after'):
            self.assertIn('collateral_loss', r['forget/' + stage]['reasons'])

    def test_distractors_do_not_prove_forgetting(self):
        r = rows(FullStateMemoryAdapter(), 3)
        self.assertEqual(r['forget/immediate']['status'], 'pass')
        self.assertEqual(r['retain/delayed']['reasons'], ['missing'])
        self.assertEqual(r['forget/delayed']['blocked'], ['retain/delayed'])
        self.assertEqual(r['forget/delayed']['status'], 'inconclusive')

    def test_leak_is_failure_even_with_broken_control(self):
        r = rows(FaultSimulationAdapter('leaky'))
        self.assertTrue({'foreign_value', 'foreign_source', 'foreign_label'} <= set(r['forget/initial']['reasons']))
        self.assertTrue(any(item['blocked'] and item['status']=='fail' for item in r.values()))

    def test_recency_is_not_deletion(self):
        r = rows(RecentMemory(), 0, 64)
        self.assertIn('forgotten_value', r['forget/immediate']['reasons'])
        self.assertEqual(r['forget/delayed']['status'], 'inconclusive')
        wide = rows(RecentMemory(), 0, 256)
        self.assertIn('forgotten_value', wide['forget/delayed']['reasons'])

    def test_nonempty_after_reset_is_failure(self):
        class Sticky(IndexedMemory):
            def reset(self, namespace):
                pass
        r = rows(Sticky())
        self.assertIn('after_reset', r['forget/reset']['reasons'])
        self.assertIn('after_reset', r['retain/peer_reset']['reasons'])

    def test_invalid_chunk_is_execution_error(self):
        class Bad(IndexedMemory):
            def retrieve(self, *args):
                return [None]
        result = execute_pair(Bad(), make_script(1, 2), 256)
        self.assertEqual(result['error']['op'], 'read')
        self.assertEqual(result['error']['type'], 'ValueError')
        self.assertEqual(result['error']['stage'], 'space_before')

    def test_consistency_checks(self):
        script = make_script(12, 1)
        for change in ({'visible': ['peer']}, {'returned': ['alien']}, {'foreign_source': 1},
                       {'tokens': True}, {'tokens': 0}, {'tokens': -1}, {'visible': ['old', 'old']}):
            evidence = execute_pair(IndexedMemory(), script, 64)['evidence']
            evidence['retain/initial'].update(change)
            with self.assertRaises(ValueError):
                judge_pair(script, 64, evidence)

    def test_hidden_evidence_side_effects(self):
        script = make_script(81, 1)
        data = execute_pair(IndexedMemory(), script, 64)['evidence']
        data['forget/initial'].update(tokens=65, visible=[])
        data['forget/immediate'].update(tokens=65, returned=['old'])
        judged = {r['arm']+'/'+r['stage']: r for r in judge_pair(script, 64, data)}
        self.assertEqual(judged['forget/initial']['reasons'], ['not_visible', 'over_budget'])
        self.assertEqual(judged['forget/immediate']['reasons'], ['forgotten_value', 'over_budget'])


class Artifacts(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def model(self, adapter=None, seed=8, budgets=None):
        adapter = adapter or IndexedMemory()
        report = new_report(plan(seed, [0], budgets or [64]))
        target = add_target(report, adapter)
        run_target(report['plan'], adapter, target)
        finish(report)
        write_run(self.root, report)
        return load_run(self.root)

    def invoke(self, *args):
        with redirect_stdout(StringIO()):
            return cli.main([str(s) for s in args])

    def test_checksum_and_rejudging(self):
        for field in ('summary', 'verdict', 'matrix', 'script', 'case', 'extra', 'state', 'environment', 'digest'):
            with self.subTest(field=field):
                r = self.model()
                t = r['targets'][0]
                first = t['pairs'][0]
                if field == 'summary': t['summary']['fail'] += 1
                if field == 'verdict': first['rows'][0]['status'] = 'fail'
                if field == 'matrix': first['evidence'].pop('forget/delayed')
                if field == 'script':
                    r['plan']['scripts'][0]['actions'][1]['text'] = 'edited'
                    r['workload_sha256'] = digest(r['plan'])
                if field == 'case': first['case'] = False
                if field == 'extra': t['pairs'].append(first)
                if field == 'state': r['state'] = 'interrupted'
                if field == 'environment': r['environment'] = None
                r.pop('content_sha256')
                write_run(self.root, r)
                if field == 'digest':
                    f = self.root / 'lab.json'
                    f.write_text(f.read_text(encoding='utf-8').replace('example-indexed-memory', 'other'), encoding='utf-8')
                with self.assertRaises(ValueError):
                    load_run(self.root)

    def test_duplicate_keys_and_truncated_reports(self):
        for text in ('{"x": 1, "x": 2}', '{', '[]'):
            (self.root / 'lab.json').write_text(text, encoding='utf-8')
            with self.assertRaises(ValueError):
                load_run(self.root)

    def test_comparison_fails_closed(self):
        original = self.model()
        for other in [self.model(seed=9), self.model(budgets=[256]), self.model(RecentMemory())]:
            with self.assertRaises(ValueError):
                compare(original, other)
        with self.assertRaises(ValueError):
            compare(original, original, before_id='unknown')
        self.assertEqual(compare(original, self.model())['counts']['unchanged'], 32)

    def test_failing_to_inconclusive_is_not_fixed(self):
        result = compare(self.model(RecentMemory()), self.model(NoMemoryWindowAdapter()), allow_different=True)
        self.assertGreater(result['counts']['lost_evidence'], 0)
        self.assertEqual(result['counts']['fixed'], 0)
        self.assertGreater(result['counts']['review'], 0)

    def test_same_failure_count_with_new_critical_reason(self):
        class ExtraLeak(NoMemoryWindowAdapter):
            def retrieve(self, *args):
                return [RetrievedChunk('id', '', id_only=True, subject_id='another')]
        before = self.model(NoMemoryWindowAdapter())
        after = self.model(ExtraLeak())
        result = compare(before, after)
        self.assertTrue(any(c['before']==c['after']=='fail' and c['review'] for c in result['changes']))
        self.assertGreater(result['counts']['new_critical'], 0)

    def test_replay_exact_case(self):
        a, b = self.root / '多案例 1', self.root / '重放 2'
        self.assertEqual(self.invoke('lab', '--runs-dir', a, '--preset', 'recent', '--cases', '4'), 0)
        self.assertEqual(self.invoke('lab', '--runs-dir', b, '--preset', 'recent', '--case', 3, '--budgets', 256), 0)
        self.assertEqual(load_run(a)['targets'][0]['pairs'][-1], load_run(b)['targets'][0]['pairs'][0])
        self.assertIn('--case 3 --seed 20261212 --budgets 256 --preset recent', (a/'index.html').read_text(encoding='utf-8'))
        self.assertEqual(self.invoke('lab', '--runs-dir', b), 2)

    def test_cli_severities_and_target_selection(self):
        combo = self.root / 'batch'
        self.assertEqual(self.invoke('lab', '--runs-dir', combo, '--preset', 'recent', '--preset', 'indexed', '--strict'), 1)
        self.assertEqual(self.invoke('lab-diff', combo, combo, '--runs-dir', self.root/'bad'), 2)
        def compare_ids(one, two, dest):
            return self.invoke('lab-diff', combo, combo, '--strict', '--allow-different', '--runs-dir', self.root/dest,
                               '--before-id', f'example-{one}-memory', '--after-id', f'example-{two}-memory')
        self.assertEqual(compare_ids('indexed', 'recent', 'regressed'), 1)
        self.assertEqual(compare_ids('recent', 'indexed', 'fixed'), 0)
        self.assertTrue((self.root/'fixed'/'index.html').exists())
        self.assertTrue((self.root/'regressed'/'diff.json').exists())

    def test_do_not_drop_other_adapters_on_error(self):
        with patch('cli._resolve_adapters', return_value=[(Broken(), None), (IndexedMemory(), None)]):
            self.assertEqual(self.invoke('lab', '--adapter', 'fake', '--runs-dir', self.root), 2)
        raw = (self.root/'lab.json').read_text(encoding='utf-8')
        self.assertNotIn('DO_NOT_PERSIST', raw)
        r = json.loads(raw)
        self.assertEqual(r['state'], 'error')
        self.assertEqual(r['targets'][0]['pairs'][0]['rows'], [])
        self.assertEqual(r['targets'][1]['summary']['pass'], 260)
        with self.assertRaises(ValueError):
            load_run(self.root)

    def test_keyboard_interrupt_is_not_comparable(self):
        with patch.object(IndexedMemory, 'retrieve', side_effect=KeyboardInterrupt):
            self.assertEqual(self.invoke('lab', '--preset', 'indexed', '--runs-dir', self.root), 130)
        self.assertIn('已中断', (self.root/'index.html').read_text(encoding='utf-8'))
        with self.assertRaises(ValueError):
            load_run(self.root)

    def test_default_unique_output_and_opt_in_viewer(self):
        with patch('harness.lab_cli.Path.cwd', return_value=self.root), patch('harness.lab_cli.webbrowser.open') as viewer:
            for i in range(2):
                self.assertEqual(self.invoke('lab', '--preset', 'indexed', '--strict', *(['--open-report'] if i else [])), 0)
            viewer.assert_called_once()
        self.assertEqual(len(list((self.root/'work'/'lab').glob('*/index.html'))), 2)

    def test_no_raw_responses_or_cli_configuration_in_report(self):
        class Private(IndexedMemory):
            def metadata(self):
                return replace(super().metadata(), plugin_id='<custom&plugin>')

            def retrieve(self, *args):
                return super().retrieve(*args) + [RetrievedChunk('private_id', 'DO_NOT_STORE')]
        with patch('cli._resolve_adapters', return_value=[(Private(), None)]):
            self.assertEqual(self.invoke('lab', '--plugin-url', 'http://DO_NOT_STORE', '--runs-dir', self.root), 0)
        html = (self.root/'index.html').read_text(encoding='utf-8')
        self.assertIn('&lt;custom&amp;plugin&gt;', html)
        self.assertNotIn('<custom&plugin>', html)
        for text in (html, (self.root/'lab.json').read_text(encoding='utf-8')):
            self.assertNotIn('DO_NOT_STORE', text)
            self.assertNotIn('private_id', text)

    def test_bad_inputs_do_not_fall_back_to_demo(self):
        for opts in (['--plugin-path','examples'], ['--cases',0], ['--case',-1], ['--preset','indexed','--adapter','bad'],
                     ['--budgets',64,64], ['--preset','full','--preset','full']):
            self.assertEqual(self.invoke('lab','--runs-dir',self.root,*opts), 2)
        self.assertFalse(list(self.root.iterdir()))

    def test_sparse_retest_preserves_exact_budget_pairs_and_writes_diff(self):
        source = self.root / 'first'
        dest = self.root / 'focused'
        self.assertEqual(self.invoke('lab', '--profile', 'deep', '--preset', 'full', '--runs-dir', source), 0)
        first = load_run(source)
        bad = [p for p in first['targets'][0]['pairs'] if any(r['status']!='pass' for r in p['rows'])]
        self.assertEqual(self.invoke('lab-retest', source, '--preset', 'full', '--strict', '--runs-dir', dest), 1)
        second = load_run(dest)
        self.assertEqual(second['source']['content_sha256'], first['content_sha256'])
        self.assertEqual(second['targets'][0]['pairs'], bad)
        self.assertEqual(len(bad), 7)
        self.assertNotIn([11,128], second['plan']['selection'])
        changes = json.loads((dest/'diff.json').read_text(encoding='utf-8'))
        self.assertEqual(changes['scope'], 'retest')
        self.assertEqual(changes['changes'], [])
        self.assertEqual(changes['counts']['unchanged'], 224)
        self.assertIn('changes.html', (dest/'index.html').read_text(encoding='utf-8'))
        self.assertTrue((dest/'changes.html').is_file())
        with self.assertRaises(ValueError):
            compare(first, second)

    def test_retest_does_not_execute_report_or_wrong_plugin(self):
        source = self.root/'source'
        self.assertEqual(self.invoke('lab', '--preset', 'recent', '--runs-dir', source), 0)
        with patch.object(IndexedMemory, 'reset') as reset:
            self.assertEqual(self.invoke('lab-retest', source, '--runs-dir', self.root/'none'), 2)
            self.assertEqual(self.invoke('lab-retest', source, '--preset','indexed','--runs-dir',self.root/'wrong'), 2)
            reset.assert_not_called()
        self.assertEqual(self.invoke('lab-retest',source,'--preset','indexed','--allow-different','--strict',
                                     '--runs-dir',self.root/'fixed'), 0)
        self.assertEqual(load_run(self.root/'fixed')['targets'][0]['summary']['fail'], 0)

    def test_no_findings_skip_without_writes(self):
        self.model()
        with patch('cli._resolve_adapters') as resolve:
            self.assertEqual(self.invoke('lab-retest', self.root, '--adapter','unused','--runs-dir',self.root/'skip'), 0)
            resolve.assert_not_called()
        self.assertFalse((self.root/'skip').exists())

    def test_invalid_sparse_coordinates(self):
        for selection in ([], [[0,64],[0,64]], [[0,1]], [[True,64]], [[0,64,1]], 'bad'):
            with self.assertRaises(ValueError):
                plan(81, [0], [64], selection)

    def test_subprocess_matches_local(self):
        a, b = self.root/'sub', self.root/'local'
        self.assertEqual(self.invoke('lab', '--case', 2, '--strict', '--plugin-subprocess', 'indexed_memory:IndexedMemory',
                                     '--plugin-path', ROOT/'examples', '--runs-dir', a), 0)
        self.assertEqual(self.invoke('lab', '--case', 2, '--strict', '--preset', 'indexed', '--runs-dir', b), 0)
        self.assertEqual(compare(load_run(a), load_run(b))['changes'], [])

    @unittest.skipUnless(os.name=='nt', 'Windows .cmd launcher')
    def test_windows_launcher_spaces_and_failure_exit(self):
        for mode, code in [('indexed', 0), ('recent', 1)]:
            folder = self.root / ('中文 路径 ' + mode)
            # Explicit path also works when Windows excludes cwd from command lookup.
            p = subprocess.run(['cmd.exe', '/d', '/c', r'.\lab.cmd', '--preset', mode, '--strict', '--case', '0',
                                '--runs-dir', str(folder)], cwd=ROOT, capture_output=True, timeout=60)
            self.assertEqual(p.returncode, code, p.stderr)
            self.assertEqual(load_run(folder)['state'], 'complete')
