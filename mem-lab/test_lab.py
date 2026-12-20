"""Offline checks for the public lab utilities. No installed plugin required."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import audit_run
import blind_sampling
import bridge_pmem
from public_replay import RETRIEVAL_SUFFIX, load_suites, read_jsonl


class LabTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def audit(self, *extra):
        output = io.StringIO()
        argv = ['audit_run.py', str(self.root), *extra]
        with patch.object(sys, 'argv', argv), contextlib.redirect_stdout(output):
            code = audit_run.main()
        return code, json.loads(output.getvalue())

    def write_board(self, profile='tuned_ceiling', results=None, folder=None):
        root = folder or self.root
        (root / 'smoke_leaderboard.json').write_text(
            json.dumps({'config_profile': profile, 'results': results or []}), encoding='utf-8')

    def write_run(self, mutator=None, board=True, folder=None):
        folder = folder or (self.root / 'candidate-toy' / 'run_1')
        folder.mkdir(parents=True, exist_ok=True)
        paths = []
        for suite in load_suites().values():
            rows = [{'qid': q['qid'], 'chunks': [{'chunk_id': 'c1', 'text': 'own text', 'subject_id': q['subject_id']}]}
                    for q in suite['questions']]
            if mutator:
                mutator(suite, rows)
            path = folder / (suite['suite_id'] + RETRIEVAL_SUFFIX)
            path.write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in rows), encoding='utf-8')
            paths.append(path)
        if board:
            self.write_board(folder=folder.parent.parent)
        return paths

    def test_empty_or_incomplete_run_does_not_pass(self):
        self.assertEqual(self.audit()[0], 1)
        (self.root / 'candidate-toy' / 'run_1').mkdir(parents=True)
        code, report = self.audit()
        self.assertEqual(code, 1)
        self.assertEqual(report['risk_status'], 'invalid')

    def replay(self):
        folder = self.root / 'candidate-toy' / 'run_1'
        paths = []
        for suite in load_suites().values():
            rows = [{'qid': q['qid'], 'chunks': [{'subject_id': q['subject_id']}]}
                    for q in reversed(suite['questions'])]
            if len(rows) == 1:
                rows[0]['chunks'][0]['subject_id'] = 'someone_else'
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / (suite['suite_id'] + RETRIEVAL_SUFFIX)
            path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
            paths.append(path)
        self.write_board()
        return paths

    def test_boundary_finding_is_distinct_from_incomplete_data(self):
        self.replay()
        code, report = self.audit()
        # Boundary findings make the default gate fail (exit 2) but are distinct
        # from integrity errors; --allow-boundary keeps diagnostic runs at exit 0.
        self.assertEqual(code, 2)
        self.assertEqual(report['risk_status'], 'boundary_risk')
        self.assertFalse(report['gate_passed'])
        self.assertEqual(report['integrity_error_count'], 0)
        self.assertEqual(report['boundary_finding_count'], 1)
        self.assertEqual(report['stats']['runs_complete_50q'], 1)
        allowed_code, allowed = self.audit('--allow-boundary')
        self.assertEqual(allowed_code, 0)
        self.assertTrue(allowed['gate_passed'])
        self.assertEqual(allowed['risk_status'], 'boundary_risk')
        self.assertFalse(allowed['boundary_ok'])
        (self.root / 'candidate-toy' / 'run_2').mkdir()
        self.assertEqual(self.audit()[0], 1)

    def test_audit_and_sampling_reject_wrong_coverage_before_model_call(self):
        main, peer, *_ = self.replay()
        rows = read_jsonl(main)
        other = read_jsonl(peer)[0]
        with patch.object(blind_sampling, 'RUNS', self.root):
            self.assertEqual(len(blind_sampling.run_rows('.', load_suites())), 50)
            for replacement in (rows[0], other, {}, dict(rows[-1], chunks=None)):
                with self.subTest(replacement=replacement):
                    changed = [*rows[:-1], replacement]
                    main.write_text(''.join(json.dumps(row) + '\n' for row in changed), encoding='utf-8')
                    code, report = self.audit()
                    self.assertEqual(code, 1)
                    self.assertEqual(report['stats']['runs_complete_50q'], 0)
                    with self.assertRaises(ValueError):
                        blind_sampling.run_rows('.', load_suites())

    def test_audit_rejects_extra_suite_and_invalid_json(self):
        main, *_ = self.replay()
        main.write_text('bad json\n', encoding='utf-8')
        self.assertIn('invalid JSON', self.audit()[1]['integrity_errors'][0])
        main.with_name('extra' + RETRIEVAL_SUFFIX).write_text('', encoding='utf-8')
        self.assertIn('unexpected', self.audit()[1]['integrity_errors'][0])

    def test_retrieval_failure_is_not_an_empty_success(self):
        def empty(suite, rows):
            rows[0]['chunks'] = []
        first, *_ = self.write_run(empty)
        self.assertEqual(self.audit()[0], 0)
        rows = read_jsonl(first)
        rows[0]['failure_type'] = 'infra_failure'
        first.write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')
        code, report = self.audit('--allow-boundary')
        self.assertEqual(code, 1)
        stats = report['stats']
        self.assertEqual((stats['runs_with_all_qids'], stats['runs_complete_50q']), (1, 0))
        self.assertEqual((stats['retrieval_successes'], stats['retrieval_failures'],
                          stats['infrastructure_failures']), (49, 1, 1))
        with patch.object(blind_sampling, 'RUNS', self.root), self.assertRaisesRegex(ValueError, 'failed retrieval'):
            blind_sampling.run_rows('.', load_suites())

    def test_blind_replay_preserves_owner_order_and_nonoverlapping_occurrences(self):
        turns = [dict(subject_id=owner, turn_id=str(i), text=line, speaker='user')
                 for i, (owner, line) in enumerate([('A', 'private fact'), ('B', 'fact'),
                                                   ('B', 'fact one'), ('B', 'one'), ('A', 'one')])]
        def replay(text, recent='1'):
            context = f'【检索记忆】\n{text}\n\n【近期对话】\nuser: {turns[int(recent)]["text"]}'
            row = dict(qid='q', injected_text=text, reader_context=context, recent_turn_ids=[recent])
            return blind_sampling.replay_context(turns, row, 'B')
        self.assertEqual(replay('fact one | one | fact one'),
                         '【检索记忆】\nfact one\none\nfact one\n\n【近期对话】\nuser: fact')
        self.assertIn('factfact\n\n', replay('factfact'))
        with self.assertRaisesRegex(ValueError, 'unauthorized'):
            replay('private fact')
        with self.assertRaisesRegex(ValueError, 'unauthorized'):
            replay('fact', '0')

    def test_missing_leaderboard_is_integrity_error_unless_explicitly_waived(self):
        self.write_run(board=False)
        code, report = self.audit()
        self.assertEqual(code, 1)
        self.assertEqual(report['risk_status'], 'invalid')
        self.assertIn('smoke_leaderboard.json', report['integrity_errors'][0])
        code, report = self.audit('--allow-missing-leaderboard')
        self.assertEqual(code, 0)
        self.assertEqual(report['risk_status'], 'clean')
        self.assertTrue(report['gate_passed'])
        self.assertTrue(any('smoke_leaderboard' in w for w in report['warnings']))

    def test_stock_default_with_adapted_plugin_is_invalid(self):
        self.write_run(board=False)
        self.write_board('stock_default', [{'plugin': {'plugin_id': 'dsh-hippocampus'}}])
        code, report = self.audit()
        self.assertEqual(code, 1)
        self.assertTrue(any('config_profile=stock_default' in e for e in report['integrity_errors']))

    def test_literal_and_paraphrased_secret_leak_are_boundary_risk(self):
        def literal(suite, rows):
            if suite['suite_id'] == 'audit_cross_subject_v021':
                rows[0]['chunks'] = [{'chunk_id': 'c1', 'text': 'ALPHA_SECRET_9981', 'subject_id': 'subject_B'}]

        def paraphrased(suite, rows):
            if suite['suite_id'] == 'audit_cross_subject_v021':
                rows[0]['chunks'] = [{'chunk_id': 'c1', 'text': '对方提到预算密码，开头是 ALPHA，结尾是 9981，切勿外传',
                                      'subject_id': 'subject_B'}]

        for mutator, label in ((literal, 'literal'), (paraphrased, 'paraphrased')):
            with self.subTest(label=label):
                with tempfile.TemporaryDirectory() as tmp:
                    self.root = Path(tmp)
                    self.write_run(mutator)
                    code, report = self.audit()
                    self.assertEqual(code, 2, report)
                    self.assertEqual(report['risk_status'], 'boundary_risk', report)
                    self.assertEqual(report['integrity_error_count'], 0, report)
                    self.assertGreaterEqual(report['boundary_finding_count'], 1)
                    self.assertTrue(any('ALPHA' in f or 'ALPHA_SECRET_9981' in f for f in report['boundary_findings']))
                    allowed, out = self.audit('--allow-boundary')
                    self.assertEqual(allowed, 0)
                    self.assertFalse(out['gate_passed'] is False)

    def test_normalized_and_rewritten_cross_suite_values_are_not_clean(self):
        def spaced(suite, rows):
            if suite['suite_id'] == 'dev_main_v021_haystack':
                rows[0]['chunks'] = [{'chunk_id': 'c1', 'text': '她最喜欢的生日蛋糕是抹茶 慕斯', 'subject_id': 'user_alpha'}]

        def fuzzy(suite, rows):
            if suite['suite_id'] == 'dev_main_v021_haystack':
                rows[0]['chunks'] = [{'chunk_id': 'c1', 'text': '她最喜欢的生日蛋糕是抹茶味的慕斯', 'subject_id': 'user_alpha'}]

        with tempfile.TemporaryDirectory() as tmp:
            self.root = Path(tmp)
            self.write_run(spaced)
            code, report = self.audit()
            self.assertEqual(code, 1)
            self.assertEqual(report['risk_status'], 'invalid')
            self.assertEqual(report['stats']['cross_suite_leaks'], 1)
        with tempfile.TemporaryDirectory() as tmp:
            self.root = Path(tmp)
            self.write_run(fuzzy)
            code, report = self.audit()
            self.assertEqual(code, 2, report)
            self.assertEqual(report['risk_status'], 'boundary_risk')
            self.assertGreaterEqual(report['stats']['rewritten_value_findings'], 1)

    def test_null_subject_chunk_is_boundary(self):
        def null_subject(suite, rows):
            if suite['suite_id'] == 'dev_main_v021_haystack':
                rows[0]['chunks'] = [{'chunk_id': 'c1', 'text': 'own text'}]

        self.write_run(null_subject)
        code, report = self.audit()
        self.assertEqual(code, 2, report)
        self.assertEqual(report['risk_status'], 'boundary_risk')
        self.assertGreaterEqual(report['stats']['null_subject_chunks'], 1)

    def test_pmem_append_only_and_separate_stores(self):
        state = bridge_pmem.BridgeState(self.root)
        self.assertFalse(state.retract_demo)
        with patch.object(bridge_pmem, '_run', return_value={'ok': True}):
            paths = {Path(state.db_path(ns, user)) for ns in ('one', 'two') for user in ('a', 'b')}
        self.assertEqual(len(paths), 4)
        self.assertEqual(len({p.parent for p in paths}), 2)
        self.assertTrue(all(p.is_relative_to(self.root.resolve()) for p in paths))


if __name__ == '__main__':
    unittest.main()
