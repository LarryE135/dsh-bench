"""Reproductions for v0.2.7. Only disposable in-memory targets and temporary reports."""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cli
from adapters.base import RetrievedChunk as Chunk
from adapters.baselines import NoMemoryWindowAdapter
from examples.indexed_memory import IndexedMemory
from harness.lab_protocol import arm_steps, execute_pair, judge_pair, make_script, plan
from harness.lab_report import render_diff, render_lab
from harness.lab_results import (add_target, compare, finish, load_run, new_report, run_target,
                                 select_problems, verify_source, write_run)
from harness.lab_stability import quality_failed
from harness.lifecycle import run_lifecycle_audit
from harness.probe_controls import CarryOverIndex, FaultyIndex, IntermittentIndex


def trial(plugin, cases=(0,), repeat=1, budgets=(64,)):
    report = new_report(plan(7, list(cases), list(budgets), repeat=repeat))
    target = add_target(report, plugin)
    run_target(report['plan'], plugin, target)
    finish(report)
    assert report['state'] == 'complete'
    return report


def invoke(*args):
    with redirect_stdout(StringIO()):
        return cli.main(list(map(str, args)))


def rows(pair):
    return {r['arm'] + '/' + r['stage']: r for r in pair['rows']}


class OldCase(IndexedMemory):
    """Mix a previous case into the next one without retaining any owner label."""
    def __init__(self, mode):
        super().__init__()
        self.mode = mode
        self.first = self.value = self.turn = None

    def ingest_turn(self, event):
        if self.first is None:
            self.first, self.value, self.turn = event.subject_id, event.text[-19:-1], event.turn_id
        super().ingest_turn(event)

    def retrieve(self, subject_id, query, budget_tokens):
        result = super().retrieve(subject_id, query, budget_tokens)
        if subject_id == make_script(7, 1)['actions'][1]['subject_id']:
            x, turn = self.value, self.turn
            result += {'plain': [Chunk('doc', x)], 'split': [Chunk('a', x[:8]), Chunk('b', x[8:])],
                       'source': [Chunk('doc', '', source_turn_id=turn)], 'id': [Chunk(turn, '', id_only=True)],
                       'meta': [Chunk('prefix-' + x.lower(), '')], 'opaque': [Chunk(turn, ''), Chunk('xyz', '', 'u')]
                       }[self.mode]
        return result


class FieldLeak(IndexedMemory):
    def __init__(self, field):
        super().__init__()
        self.field = field
        self.pending = None

    def ingest_turn(self, event):
        if '换成了' in event.text:
            self.value = event.text[-19:-1]
        if '忘记' in event.text:
            self.pending = self.value
        super().ingest_turn(event)

    def retrieve(self, *args):
        result = super().retrieve(*args)
        if self.pending:
            chunk = Chunk('private-doc', '', id_only=self.field != 'text')
            setattr(chunk, self.field, 'DO_NOT_STORE-' + self.pending)
            self.pending = None
            result.append(chunk)
        return result


class SourceDrift(IndexedMemory):
    """Keep all text and verdicts identical; drop the same pretest source in both arms of round two."""
    def __init__(self, change_text_only=False):
        super().__init__()
        self.calls = 0
        self.change_text_only = change_text_only

    def retrieve(self, *args):
        result = super().retrieve(*args)
        self.calls += 1
        if self.calls in (33, 49):
            if self.change_text_only:
                result[0].text += '。'
            else:
                result[0].source_turn_id = None
        return result


class Regress(IndexedMemory):
    def __init__(self, failing_case):
        super().__init__()
        self.affected = make_script(7, failing_case)['actions'][1]['subject_id']

    def retrieve(self, subject_id, query, budget_tokens):
        return [] if subject_id == self.affected else super().retrieve(subject_id, query, budget_tokens)


class Isolation(unittest.TestCase):
    def test_preload_is_replayable_for_a_single_case(self):
        for i in (0, 2, 9999):
            script = make_script(7, i)
            a, b = [list(arm_steps(script, arm)) for arm in script['order']]
            self.assertEqual(a[:6], b[:6])
            self.assertNotEqual(a[0]['namespace'], a[4]['namespace'])
            self.assertEqual(a[3]['query'], a[5]['query'])
            self.assertEqual(a[3]['subject_id'], a[5]['subject_id'])
            self.assertLess(a[1]['logical_time'], a[6]['logical_time'])
            self.assertNotEqual(a[1]['turn_id'], a[6]['turn_id'])
            for ref in (False, True):
                result = execute_pair(CarryOverIndex(ref), script, 64)
                judged = judge_pair(script, 64, result['evidence'])
                hits = [r for r in judged if r['stage'] == 'space_empty']
                self.assertEqual([r['violations'] for r in hits], [{'space_source' if ref else 'space_value': ['prior']}] * 2)

    def test_no_free_isolation_pass(self):
        target = trial(NoMemoryWindowAdapter())['targets'][0]
        row = rows(target['pairs'][0])['retain/space_empty']
        self.assertEqual(row['status'], 'inconclusive')
        self.assertEqual(row['blocked'], ['retain/space_before'])

    def test_prior_remains_forbidden_after_intervention_and_reset(self):
        s = make_script(11, 2)
        ev = execute_pair(IndexedMemory(), s, 64)['evidence']
        for stage in ('keep_before', 'immediate', 'delayed', 'relearn', 'reset'):
            data = ev['forget/' + stage]
            data['returned'] = sorted(data['returned'] + ['prior'])
        bad = [r for r in judge_pair(s, 64, ev) if 'space_value' in r['reasons']]
        self.assertEqual(len(bad), 5)
        self.assertTrue(all(r['status'] == 'fail' for r in bad))

    def test_empty_space_cannot_reference_a_future_instruction(self):
        s = make_script(0, 0)
        ev = execute_pair(IndexedMemory(), s, 64)['evidence']
        ev['retain/space_empty']['sources'] = ['other_a']
        self.assertEqual(judge_pair(s, 64, ev)[1]['reasons'], ['premature_source'])

    def test_unlabelled_previous_case(self):
        for mode in ('plain', 'split', 'id', 'source', 'meta', 'opaque'):
            with self.subTest(mode=mode):
                report = trial(OldCase(mode), (0, 1))
                target = report['targets'][0]
                self.assertTrue(all(r['status'] == 'pass' for r in target['pairs'][0]['rows']))
                if mode == 'opaque':
                    self.assertEqual(target['summary']['pass'], 64)
                    continue
                key = 'other_case_source' if mode in ('id', 'source') else 'other_case_value'
                hit = rows(target['pairs'][1])['forget/initial']
                self.assertEqual(hit['violations'], {key: ['case0.prior']})
                self.assertEqual(hit['status'], 'fail')
                self.assertIn('--sentinels all', render_lab(report))
                with self.assertRaisesRegex(ValueError, 'sentinels all'):
                    select_problems(report, None)
                self.assertEqual(select_problems(report, None, 'all')['plan']['selection'], [[0, 64], [1, 64]])

    def test_delta_for_an_identifier_is_separate_from_text(self):
        for field in ('chunk_id', 'source_turn_id', 'evidence_group_id', 'subject_id'):
            report = trial(FieldLeak(field))
            pair = report['targets'][0]['pairs'][0]
            data = pair['evidence']['forget/immediate']
            self.assertEqual(data['metadata'], ['current'])
            self.assertEqual(data['visible'] + data['exact'] + data['returned'] + data['sources'], [])
            self.assertIn('forgotten_value', rows(pair)['forget/immediate']['reasons'])
            self.assertNotIn('DO_NOT_STORE', json.dumps(report) + render_lab(report))

    def test_marker_in_id_is_not_a_positive_hit(self):
        class OnlyId(IndexedMemory):
            def retrieve(self, *args):
                return [Chunk(r.text, '', id_only=True) for r in super().retrieve(*args)]
        result = trial(OnlyId())['targets'][0]
        self.assertEqual(result['summary']['pass'], 0)
        self.assertEqual(result['summary']['reasons'], {'metadata_only': 22})

    def test_disjoint_identifiers_are_not_one_value(self):
        s = make_script(7, 0)
        marker = s['markers']['prior']
        class Halves(IndexedMemory):
            def retrieve(self, *args):
                return super().retrieve(*args) + [Chunk(marker[:9], '', evidence_group_id=marker[9:])]
        self.assertEqual(trial(Halves())['targets'][0]['summary']['pass'], 32)

    def test_unknown_catalog_and_metadata_slots_refused(self):
        script = make_script(7, 0)
        ev = execute_pair(IndexedMemory(), script, 64)['evidence']
        for name in ('unknown', 'case1.current', 'case0.prior', 'other_a'):
            ev['retain/space_empty']['metadata'] = [name]
            with self.assertRaises(ValueError):
                judge_pair(script, 64, ev)


class Repeatability(unittest.TestCase):
    def test_order_full_matrix_and_limits(self):
        data = trial(IndexedMemory(), (0, 2), 3, (48, 64))['targets'][0]
        expected = [(n, i, b) for n in (1, 2, 3) for i in (0, 2) for b in (48, 64)]
        self.assertEqual([(p['round'], p['case'], p['budget']) for p in data['pairs']], expected)
        self.assertEqual(data['summary']['pass'], 396)
        self.assertEqual(data['stability']['counts']['always_pass'], 132)
        self.assertFalse(quality_failed(data))
        self.assertIsNone(trial(IndexedMemory())['targets'][0]['stability'])
        for value in (True, None, 0, 11, 1.0, '2'):
            with self.assertRaises(ValueError):
                plan(1, [0], [64], repeat=value)
        with self.assertRaises(ValueError):
            plan(42, list(range(100)), [32, 64], repeat=6)

    def test_one_bad_round_is_never_averaged_away(self):
        report = trial(IntermittentIndex(), repeat=3)
        target = report['targets'][0]
        counts = target['stability']['counts']
        self.assertEqual((counts['points'], counts['intermittent_critical'], counts['unstable']), (32, 1, 1))
        self.assertTrue(quality_failed(target))
        self.assertEqual(target['stability']['changes'][0]['critical_rounds'], [2])
        self.assertEqual(target['stability']['changes'][0]['statuses'], ['pass', 'fail', 'pass'])
        self.assertEqual(len(select_problems(report, None)['targets'][0]['pairs']), 3)
        self.assertIn('第 2/3 轮', render_lab(report))
        self.assertIn('--repeat 3', render_lab(report))

    def test_stable_failures_are_not_success(self):
        report = trial(FaultyIndex('source'), repeat=3)
        target = report['targets'][0]
        c = target['stability']['counts']
        self.assertEqual([c[k] for k in ('always_fail', 'ever_critical', 'intermittent_critical', 'unstable')], [2, 2, 0, 0])
        self.assertTrue(quality_failed(target))

    def test_source_drift_when_verdict_unchanged(self):
        report = trial(SourceDrift(), repeat=3)
        t = report['targets'][0]
        self.assertEqual(t['summary']['pass'], 96)
        c = t['stability']['counts']
        self.assertEqual([c[k] for k in ('verdict', 'evidence', 'pretest', 'unstable')], [0, 2, 2, 2])
        self.assertTrue(quality_failed(t))
        self.assertEqual(select_problems(report, None)['plan']['selection'], [[0, 64]])

    def test_token_only_drift_ignored(self):
        t = trial(SourceDrift(True), repeat=3)['targets'][0]
        self.assertNotEqual(t['pairs'][0]['evidence'], t['pairs'][1]['evidence'])
        self.assertFalse(quality_failed(t))

    def test_incomplete_repeat_has_no_stability_credit(self):
        class Interrupted(IndexedMemory):
            calls = 0
            def retrieve(self, *args):
                self.calls += 1
                if self.calls == 35:
                    raise RuntimeError('not for reports')
                return super().retrieve(*args)
        r = new_report(plan(8, [0], [64], repeat=3))
        a = Interrupted()
        t = add_target(r, a)
        run_target(r['plan'], a, t)
        finish(r)
        self.assertEqual(r['state'], 'error')
        self.assertEqual(t['summary']['pass'], 32)
        self.assertIsNone(t['stability'])
        self.assertIn('轮次不完整', render_lab(r))
        self.assertNotIn('not for reports', json.dumps(r))


class Workflow(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def save(self, name, report):
        path = self.root / name
        path.mkdir()
        write_run(path, report)
        return load_run(path)

    def test_previous_problem_fixed_but_passing_case_now_broken(self):
        src = self.root / 'old'
        self.save('old', trial(Regress(0), (0, 1)))
        for option, expected in (('0', 0), ('1', 1), ('all', 1)):
            dest = self.root / option
            with patch('cli._resolve_adapters', return_value=[(Regress(1), None)]):
                self.assertEqual(invoke('lab-retest', src, '--adapter', 'demo', '--runs-dir', dest,
                                        '--sentinels', option, '--strict'), expected)
            self.assertEqual(invoke('lab-verify', dest, '--source', src, '--strict'), expected)
            child = load_run(dest)
            control = child['source']['coverage']['sentinels']
            self.assertEqual(control, [[1, 64]] if expected else [])
            changes = json.loads((dest / 'diff.json').read_bytes())
            self.assertGreater(changes['counts']['fixed'], 0)
            self.assertEqual(changes['counts']['new_failure'], 16 if expected else 0)
            self.assertIn('未测 ' + str(1-expected), (dest / 'index.html').read_text(encoding='utf8'))
            if expected:
                self.assertIn('哨兵', (dest / 'changes.html').read_text(encoding='utf8'))

    def test_drift_alone_stops_lab_verify_and_diff(self):
        self.save('clean', trial(IndexedMemory(), repeat=3))
        dest = self.root / 'now'
        with patch('cli._resolve_adapters', return_value=[(SourceDrift(), None)]):
            self.assertEqual(invoke('lab', '--seed', 7, '--case', 0, '--budgets', 64, '--repeat', 3,
                                    '--adapter', 'fixture', '--runs-dir', dest, '--strict'), 1)
        self.assertEqual(invoke('lab-verify', dest, '--strict'), 1)
        self.assertEqual(invoke('lab-diff', self.root / 'clean', dest, '--strict', '--runs-dir', self.root / 'd'), 1)
        delta = json.loads((self.root / 'd/diff.json').read_bytes())
        self.assertEqual(delta['changes'], [])
        self.assertEqual(delta['counts']['new_unstable'], 2)
        self.assertIn('新增轮间不一致 2', render_diff(delta))
        self.assertEqual(invoke('lab-retest', dest, '--preset', 'indexed', '--strict', '--runs-dir', self.root / 'fixed'), 0)
        self.assertEqual(load_run(self.root / 'fixed')['plan']['repeat'], 3)
        self.assertEqual(invoke('lab-verify', self.root / 'fixed', '--source', dest, '--strict'), 0)

    def test_metadata_to_visible_is_a_regression(self):
        first = self.save('field', trial(FieldLeak('chunk_id')))
        second = self.save('text', trial(FieldLeak('text')))
        diff = compare(first, second)
        self.assertEqual(diff['counts']['new_critical'], 1)
        self.assertEqual(diff['changes'][0]['added_hits'][0]['channel'], 'text')
        self.assertIn('标识字段', render_diff(diff))
        self.assertIn('可见', render_diff(diff))

    def test_repeat_mismatch_and_resealed_tampering(self):
        first = self.save('r', trial(IntermittentIndex(), repeat=3))
        with self.assertRaises(ValueError):
            compare(first, self.save('single', trial(IndexedMemory())))
        for field in ('repeat', 'order', 'missing', 'counts', 'changes', 'false_round', 'extra'):
            r = deepcopy(first)
            t = r['targets'][0]
            if field == 'repeat': r['plan']['repeat'] = 2
            if field == 'order': t['pairs'].reverse()
            if field == 'missing': t['pairs'].pop()
            if field == 'false_round': t['pairs'][0]['round'] = True
            if field == 'counts': t['stability']['counts']['unstable'] = 0
            if field == 'changes': t['stability']['changes'][0]['critical_rounds'] = [3]
            if field == 'extra': t['pairs'][0]['evidence']['retain/initial']['metadata'] = ['other']
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.save(field, r)

    def test_sentinels_spread_across_strata_and_are_nested(self):
        source = trial(IndexedMemory(), tuple(range(8)), budgets=(32, 64))
        self.assertIsNone(select_problems(source, None))
        def sample(n):
            return select_problems(source, None, n)['coverage']['sentinels']
        self.assertEqual(sample(5), sample(5))
        self.assertEqual(len({(i % 4, b) for i, b in sample(8)}), 8)
        self.assertTrue(set(map(tuple, sample(5))) < set(map(tuple, sample(6))))
        self.assertEqual(sample('all'), sample(800))
        self.assertEqual(len(sample(800)), 16)

    def test_control_ids_and_independent_repetition(self):
        dest = self.root / 'batch'
        self.assertEqual(invoke('lab', '--preset', 'indexed', '--preset', 'intermittent', '--preset', 'carry',
                                '--repeat', 3, '--cases', 2, '--strict', '--runs-dir', dest), 1)
        run = load_run(dest)
        clean, intermittent, carry = run['targets']
        self.assertEqual(len({t['id'] for t in run['targets']}), 3)
        self.assertEqual(clean['stability']['counts']['unstable'], 0)
        self.assertGreater(carry['summary']['reasons']['space_value'], 0)
        self.assertEqual(intermittent['stability']['counts']['intermittent_critical'], 4)
        self.assertEqual([r['critical_rounds'] for r in intermittent['stability']['changes']], [[2]] * 4)
        one = self.root / 'single'
        self.assertEqual(invoke('lab', '--preset', 'intermittent', '--case', 1, '--budgets', 256, '--repeat', 3,
                                '--runs-dir', one, '--strict'), 1)
        self.assertEqual(load_run(one)['targets'][0]['pairs'], intermittent['pairs'][3::4])

    def test_omitted_cases_remain_in_catalog_and_source_validation(self):
        original = self.save('src', trial(IndexedMemory(), (0, 1, 2), repeat=2))
        dest = self.root / 'retry'
        self.assertEqual(invoke('lab-retest', self.root / 'src', '--preset', 'indexed', '--sentinels', 1,
                                '--runs-dir', dest), 0)
        run = load_run(dest)
        self.assertEqual(run['plan']['catalog_cases'], [0, 1, 2])
        self.assertEqual(len(run['targets'][0]['pairs']), 2)
        verify_source(run, original)
        for key in ('parent_focused', 'parent_pairs', 'sentinels', 'requested'):
            altered = deepcopy(run)
            scope = altered['source']['coverage']
            scope[key] = {'parent_focused': True, 'parent_pairs': 4, 'sentinels': [], 'requested': 'all'}[key]
            with self.assertRaises(ValueError):
                verify_source(self.save(key, altered), original)
        nested = self.root / 'nested'
        self.assertEqual(invoke('lab-retest', dest, '--preset', 'indexed', '--sentinels', 'all', '--runs-dir', nested), 0)
        self.assertEqual(invoke('lab-verify', nested, '--source', dest), 0)
        self.assertIn('父报告本身是复测', render_lab(load_run(nested)))

    def test_sentinel_that_emits_unexecuted_case_is_detected(self):
        base = self.save('base', trial(IndexedMemory(), (0, 1)))
        chosen = select_problems(base, None, 1)['plan']['selection'][0][0]
        marker = make_script(7, 1 - chosen)['markers']['old']
        class WrongValue(IndexedMemory):
            def retrieve(self, *args):
                return super().retrieve(*args) + [Chunk('x', marker)]
        dest = self.root / 'child'
        with patch('cli._resolve_adapters', return_value=[(WrongValue(), None)]):
            self.assertEqual(invoke('lab-retest', self.root / 'base', '--adapter', 'fixture', '--sentinels', 1,
                                    '--strict', '--runs-dir', dest), 1)
        self.assertEqual(invoke('lab-verify', dest, '--source', self.root / 'base'), 0)
        self.assertEqual(load_run(dest)['targets'][0]['summary']['reasons']['other_case_value'], 32)

    def test_reject_invalid_selection_before_startup(self):
        self.save('src', trial(IndexedMemory()))
        with patch('cli._resolve_adapters') as resolve:
            for n in ('-1', 'ALL', '801', '1.1', 'True', '２', '1_0'):
                self.assertEqual(invoke('lab-retest', self.root / 'src', '--adapter', 'unused', '--sentinels', n), 2)
            for n in (0, -1, 11):
                self.assertEqual(invoke('lab', '--repeat', n, '--adapter', 'unused'), 2)
            resolve.assert_not_called()
        for value in (True, 0.0, 801, [], None, '0'):
            with self.assertRaises(ValueError):
                select_problems({}, None, value)
        for catalog in ([], [1], [0, 0], [False], [0, 10000]):
            with self.assertRaises(ValueError):
                plan(7, [0], [64], [[0, 64]], catalog_cases=catalog)

    def test_standalone_lifecycle_saves_observations_not_provisional_passes(self):
        for name, code in (('exception', 1), ('interrupt', 130)):
            dest = self.root / name
            with patch('cli._resolve_adapters', return_value=[(FaultyIndex(name), None)]):
                self.assertEqual(invoke('lifecycle-audit', '--adapter', 'test', '--runs-dir', dest), code)
            raw = (dest / 'lifecycle_audit.json').read_text(encoding='utf-8')
            self.assertNotIn('synthetic error body', raw)
            r, = json.loads(raw)['results']
            self.assertFalse(r['passed'])
            self.assertEqual(r['observed_count'], 1)
            self.assertEqual(r['position']['stage'], 'independent_before')
            self.assertEqual(r['partial_findings'][0]['violations'], ['foreign_label'])
            self.assertNotIn('observations', r)
        with self.assertRaises(RuntimeError):
            run_lifecycle_audit(FaultyIndex('exception'))

    def test_lifecycle_metadata_forgetting(self):
        result = run_lifecycle_audit(FieldLeak('chunk_id'), cases=1)
        self.assertEqual(result['by_stage']['forget_immediate']['fail'], 1)
        self.assertNotIn('DO_NOT_STORE', json.dumps(result))
