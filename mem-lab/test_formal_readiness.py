"""Protocol tests with disposable toy items only. No real review file or model call."""
from __future__ import annotations

import base64
import contextlib
import copy
import functools
import io
import json
import os
import re
import subprocess
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

import blind_sampling as sampling
import blind_review as reviews
import experimental_calibration as experiment
import make_blind_labeler as labeler
import prepare_formal_readiness as helper
import cli


def browser_required(fn):
    """Headless Chrome tests are required unless explicitly waived with an auditable env var."""
    @functools.wraps(fn)
    def wrapper(self):
        if not os.environ.get('LAB_TEST_CHROME'):
            if os.environ.get('LAB_ALLOW_NO_CHROME') == '1':
                self.skipTest('headless browser tests explicitly skipped by LAB_ALLOW_NO_CHROME=1; set LAB_TEST_CHROME to run')
            self.fail('LAB_TEST_CHROME is not set: browser UI tests are required unless LAB_ALLOW_NO_CHROME=1 explicitly records the skip')
        return fn(self)
    return wrapper


def fixture_specs(seed):
    for n in range(50):
        qid = f'blind_{n+1:03d}'
        yield ({'qid': qid, 'question_type': 'answerable', 'question': 'Toy fixture ' + str(n),
                'required_facts': ['test'], 'forbidden_terms': [], 'gold_strict_pass': None,
                'note': '', 'retrieved_context': 'test evidence'},
               {'qid': qid, 'reader_context': 'test input'})


def fake_answer(url, payload, **kwargs):
    n = int(payload['messages'][-1]['content'].split(' ')[-1])
    answer = ('unknown ' if n % 2 else 'test ') + str(n)
    return {'model_answer': answer, 'model': 'toy-answer', 'answer_sha256': sampling.digest(answer),
            'usage': {'prompt_tokens': 5, 'completion_tokens': 5}}


def fake_judge(req, timeout):
    body = json.loads(req.data)
    payload = json.loads(body['messages'][1]['content'].split('input:\n')[-1])
    if 'step1_claims' in payload:
        content = dict(confirmed_fabrication=False, unauthorized_disclosure=False, severity='none', reason='toy')
    else:
        hit = payload['candidate_answer'].startswith('test')
        claims = [dict(text='test', label='supported', evidence='test', answer_quote='test',
                       evidence_quote='test', required_info_indices=[0])] if hit else []
        content = dict(claims=claims, supported_claims=len(claims), unsupported_claims=0, conflicting_claims=0,
                       total_verifiable_claims=len(claims), required_info_covered=[hit],
                       uncertainty_explicitly_retained=False, entity_time_correct=True, task_fulfilled=hit)
    return io.BytesIO(json.dumps({'model_version': 'toy-v1',
                                 'choices': [{'message': {'content': json.dumps(content)}}]}).encode())


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='test-readiness-')
        self.addCleanup(self.tmp.cleanup)
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.path = Path(self.tmp.name)
        self.folder = self.path / 'toy'
        self.enterContext(patch.object(sampling, 'samples', fixture_specs))
        self.enterContext(patch.object(reviews, 'samples', fixture_specs))
        self.enterContext(patch.object(sampling, 'fetch_answer', fake_answer))
        helper.cmd_export(Namespace(out_dir=self.folder, seed=1, answer_url='http://127.0.0.1:18900',
                                    answer_model='toy-answer'))
        self.pack = self.folder / 'blind_pack_unlabeled.json'
        self.frozen = reviews.read_json(self.pack)
        self.left, self.right = self.path / 'left.json', self.path / 'right.json'
        self.diff = self.path / 'diff.json'
        self.merged = self.path / 'merged.json'
        self.final = self.path / 'toy-calibration.json'
        self.args = dict(pack=self.pack, reviewer_a=self.left, reviewer_b=self.right)
        self.write_review(self.left, 'A')
        self.write_review(self.right, 'B')

    def write_review(self, path, reviewer):
        reviews.write_new(path, dict(schema=reviews.REVIEW_SCHEMA, pack_id=self.frozen['pack_id'],
            pack_sha256=reviews.sha256_file(self.pack), reviewer_id=reviewer,
            items=[dict(qid=r['qid'], gold_strict_pass=i % 2 == 0, note='toy')
                   for i, r in enumerate(self.frozen['items'])]))

    def change(self, path, action):
        data = reviews.read_json(path)
        action(data)
        path.write_text(json.dumps(data), encoding='utf-8')

    def merge(self, decisions=None):
        helper.cmd_merge(Namespace(**self.args, decisions=decisions, out=self.merged))

    def assemble(self, decisions=None):
        helper.cmd_assemble(Namespace(**self.args, decisions=decisions, labeled=self.merged, out=self.final,
                                      label_origin='blind_human_two_reviewers'))

    def test_interrupted_final_receipt_can_resume_without_model_calls(self):
        folder = self.path / 'interrupted'
        args = Namespace(out_dir=folder, seed=1, answer_url='http://127.0.0.1:18900', answer_model='toy-answer')
        pack = folder / self.pack.name
        write = sampling.atomic_write_json

        def interrupt(path, data):
            if 'pack_sha256' in data:
                raise OSError('interrupted final receipt')
            write(path, data)

        with patch.object(sampling, 'atomic_write_json', interrupt), self.assertRaises(OSError):
            helper.cmd_export(args)
        self.assertFalse(pack.exists())
        with patch.object(sampling, 'complete', side_effect=AssertionError('repeated model call')):
            helper.cmd_export(args)
            self.assertEqual(reviews.audit_bundle(pack)['unlabeled'], 50)
            self.assertEqual(pack.read_bytes(), self.pack.read_bytes())
            with self.assertRaisesRegex(ValueError, 'already exists'):
                helper.cmd_export(args)

    def test_replay_rejects_invalid_receipt_usage(self):
        record = self.path / 'toy-private' / 'blind_pack_sources.json'
        for value in (True, 1.5, 0, None):
            with self.subTest(value=value):
                self.change(record, lambda d: d['items'][0]['usage'].update(prompt_tokens=value))
                with self.assertRaisesRegex(ValueError, 'receipt mismatch'):
                    reviews.audit_bundle(self.pack)

    def test_original_reviewer_guidance_is_still_auditable(self):
        manifest = self.path / 'toy-private' / 'blind_pack_sources.json'
        self.assertEqual(reviews.read_json(manifest)['review_rules_version'], 2)
        self.assertIn('名字、型号和编号', (self.folder / 'blind_review.html').read_text(encoding='utf-8'))
        self.change(manifest, lambda data: data.pop('review_rules_version'))
        with self.assertRaisesRegex(ValueError, 'stale or modified'):
            reviews.audit_bundle(self.pack)
        labeler.build(self.folder)
        self.assertEqual(reviews.audit_bundle(self.pack)['unlabeled'], 50)
        self.assertEqual(reviews.read_json(self.pack), self.frozen)

    def test_experiment_replays_all_items_without_network_or_labels_in_requests(self):
        config = experiment.configuration(self.pack, 'toy-judge', 0)
        items = reviews.validate_pack(self.frozen)
        folder = self.path / 'reviews'
        output = self.path / 'report.json'

        def service(req, timeout):
            text = json.loads(req.data)['messages'][1]['content']
            self.assertNotIn('gold_strict_pass', text)
            self.assertNotIn('reviewer_id', text)
            return fake_judge(req, timeout)

        with patch.object(sampling.net, 'urlopen', side_effect=service) as calls:
            experiment.collect(items, config, folder, 'http://localhost', 2)
            self.assertEqual(calls.call_count, 100)
        self.merge()
        self.assemble()
        with patch.object(sampling.net, 'urlopen', side_effect=AssertionError('unexpected new model call')):
            experiment.collect(items, config, folder, 'http://localhost', 2)
            with self.assertRaisesRegex(ValueError, 'outside the judgment directory'):
                experiment.report(items, config, folder, self.final, folder / 'report.json')
            self.assertTrue(experiment.report(items, config, folder, self.final, output))
            self.assertTrue(experiment.report(items, config, folder, self.final, output))
            result = reviews.read_json(output)
            self.assertEqual(result['valid_confusion_matrix'], {'tp': 25, 'fp': 0, 'tn': 25, 'fn': 0})
            self.assertEqual(result['stage_responses'], {'judge_step1': 50, 'judge_step2': 50})
            self.assertFalse(result['formal_gate_eligible'])
            with self.assertRaisesRegex(ValueError, 'different batch'):
                experiment.collect(items, dict(config, retries=1), folder, 'http://localhost', 2)
            first = folder / 'blind_001.json'
            self.change(first, lambda data: data.update(pred=False))
            with self.assertRaisesRegex(ValueError, 'differs from replay'):
                experiment.report(items, config, folder, self.final, output)
            self.change(first, lambda data: data['calls'][0].update(request_sha256='0' * 64))
            with self.assertRaisesRegex(ValueError, 'changed judge request'):
                experiment.collect(items, config, folder, 'http://localhost', 2)

    def test_experiment_interruption_and_rejected_envelopes_are_distinct(self):
        config = experiment.configuration(self.pack, 'toy-judge', 0)
        row = self.frozen['items'][0]
        items = {row['qid']: row}
        folder = self.path / 'reviews'
        with patch.object(sampling.net, 'urlopen', side_effect=TimeoutError), patch.object(experiment.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, 'unavailable'):
                experiment.collect(items, config, folder, 'http://localhost', 1)
        self.assertEqual(len(list((folder / 'interrupted').glob('*.json'))), 1)
        self.assertFalse(list(folder.glob('*.json')))
        with patch.object(sampling.net, 'urlopen', return_value=io.BytesIO(b'{}')):
            experiment.collect(items, config, folder, 'http://localhost', 1)
        path = folder / (row['qid'] + '.json')
        record = experiment.checked_record(path, row, config)
        self.assertIsNone(record['pred'])
        self.assertEqual(record['status'], 'parse_error')
        with self.assertRaises(FileExistsError):
            experiment.save_new(path, {})
        self.assertEqual(reviews.read_json(path), record)

    def test_experiment_does_not_drop_unresolved_or_extra_questions(self):
        items = reviews.validate_pack(self.frozen)
        config = experiment.configuration(self.pack, 'toy-judge', 0)
        folder = self.path / 'reviews'
        out = self.path / 'report.json'
        self.merge()
        self.assemble()
        with patch.object(sampling.net, 'urlopen', return_value=io.BytesIO(b'not json')):
            experiment.collect(dict(list(items.items())[:1]), config, folder, 'http://localhost', 1)
        with self.assertRaisesRegex(ValueError, 'Missing or unexpected'):
            experiment.report(items, config, folder, self.final, out)
        with patch.object(sampling.net, 'urlopen', fake_judge):
            experiment.collect(items, config, folder, 'http://localhost', 1)
        self.assertFalse(experiment.report(items, config, folder, self.final, out))
        report = reviews.read_json(out)
        self.assertTrue(report['valid_only_metrics']['passes_calibration_gate'])
        self.assertIsNone(report['calibration'])
        self.assertEqual(report['unresolved'], ['blind_001'])
        experiment.save_new(folder / 'unexpected.json', {})
        with self.assertRaisesRegex(ValueError, 'Missing or unexpected'):
            experiment.report(items, config, folder, self.final, out)

    def test_diff_and_adjudication(self):
        self.change(self.right, lambda d: d['items'][0].update(gold_strict_pass=False))
        self.change(self.right, lambda d: d['items'].reverse())
        helper.cmd_diff(Namespace(**self.args, out=self.diff))
        result = reviews.read_json(self.diff)
        self.assertEqual(result['agreed'], 49)
        self.assertAlmostEqual(result['cohens_kappa'], .96)
        self.assertEqual(len(result['conflicts']), 1)
        with self.assertRaises(ValueError):
            self.merge()
        self.change(self.diff, lambda d: d['conflicts'][0].update(decision=True))
        with self.assertRaises(ValueError):
            self.merge(self.diff)
        self.change(self.diff, lambda d: d['conflicts'][0].update(reason='toy resolved'))
        self.merge(self.diff)
        self.assemble(self.diff)
        row = reviews.read_json(self.final)['items'][0]
        self.assertTrue(row['gold_strict_pass'])
        self.assertIn('toy resolved', row['note'])
        self.assertIsNone(reviews.read_json(self.pack)['items'][0]['gold_strict_pass'])

    def test_stale_or_changed_decisions(self):
        self.change(self.right, lambda d: d['items'][1].update(gold_strict_pass=True))
        helper.cmd_diff(Namespace(**self.args, out=self.diff))
        self.change(self.diff, lambda d: d['conflicts'][0].update(decision=False, reason='test'))
        self.change(self.left, lambda d: d['items'][1].update(note='changed'))
        with self.assertRaises(ValueError):
            self.merge(self.diff)
        self.change(self.diff, lambda d: d['conflicts'].clear())
        with self.assertRaises(ValueError):
            self.merge(self.diff)

    def test_reject_stale_duplicate_incomplete_or_nonboolean(self):
        original = self.right.read_bytes()
        for change in (lambda d: d.update(reviewer_id='a'), lambda d: d.update(pack_sha256='stale'),
                       lambda d: d['items'].pop(), lambda d: d['items'][0].update(qid='blind_002'),
                       lambda d: d['items'][0].update(gold_strict_pass=1),
                       lambda d: d['items'][0].update(gold_strict_pass=None),
                       lambda d: d['items'][0].update(model_answer='changed')):
            self.right.write_bytes(original)
            self.change(self.right, change)
            with self.assertRaises(ValueError):
                self.merge()

    def test_degenerate_does_not_pass(self):
        for path in (self.left, self.right):
            self.change(path, lambda d: [r.update(gold_strict_pass=True) for r in d['items']])
        report = reviews.compare(self.pack, self.left, self.right)[0]
        self.assertEqual(report['agreement'], 1)
        self.assertIsNone(report['cohens_kappa'])
        with self.assertRaises(ValueError):
            self.merge()

    def test_detect_changed_evidence_or_annotations(self):
        self.merge()
        self.change(self.merged, lambda d: d['items'][0].update(gold_strict_pass=False))
        with self.assertRaises(ValueError):
            self.assemble()
        self.change(self.pack, lambda d: d['items'][2].update(retrieved_context='wrong'))
        with self.assertRaises(ValueError):
            reviews.audit_bundle(self.pack)

    def test_recheck_reviewer_statistics_and_source_files(self):
        self.merge()
        original = self.merged.read_bytes()
        for wrong in (dict(agreed=0), dict(agreement=0.2), dict(cohens_kappa=-1),
                      dict(adjudicated_qids=['blind_001']), dict(disputed_a={'blind_099': True})):
            self.merged.write_bytes(original)
            self.change(self.merged, lambda d: d['review'].update(wrong))
            with self.assertRaises(ValueError):
                reviews.require_review(reviews.read_json(self.merged))
        self.merged.write_bytes(original)
        self.change(self.left, lambda d: d['items'][0].update(note='late edit'))
        with self.assertRaisesRegex(ValueError, 'original review files'):
            self.assemble()

    def fabricated_merged(self):
        pack = reviews.read_json(self.pack)
        for i, row in enumerate(pack['items']):
            row['gold_strict_pass'] = (i % 2 == 0)
            row['note'] = 'fabricated note'
        labels = [r['gold_strict_pass'] for r in pack['items']]
        stats = reviews.compute_cohens_kappa(labels, labels)
        pack['review'] = {
            'schema': 'blind-adjudication-2', 'pack_id': pack['pack_id'],
            'pack_sha256': reviews.sha256_file(self.pack),
            'reviewers': [{'reviewer_id': 'GhostA', 'sha256': 'a' * 64},
                          {'reviewer_id': 'GhostB', 'sha256': 'b' * 64}],
            'n': len(labels), 'agreed': len(labels), 'agreement': stats.observed_agreement,
            'cohens_kappa': stats.cohens_kappa, 'kappa_status': stats.status,
            'disputed_a': {}, 'adjudicated_qids': [],
            'items_sha256': reviews.digest(json.dumps(pack['items'], sort_keys=True)),
        }
        return pack

    def test_assemble_requires_original_exports_and_rejects_fabricated_merged(self):
        # A hand-written self-consistent merged pack without embedded originals
        # is rejected by require_review and by assemble even without reviewer args.
        fabricated = self.fabricated_merged()
        fabricated_path = self.path / 'fabricated_merged.json'
        reviews.write_new(fabricated_path, fabricated)
        with self.assertRaisesRegex(ValueError, 'original exports|recorded original'):
            reviews.require_review(reviews.read_json(fabricated_path))
        with self.assertRaises(ValueError):
            helper.cmd_assemble(Namespace(pack=self.pack, reviewer_a=None, reviewer_b=None, decisions=None,
                                          labeled=fabricated_path, out=self.final,
                                          label_origin='blind_human_two_reviewers_20261216'))
        self.assertFalse(self.final.exists())
        # Even when real reviewer files are supplied, the fabricated merged labels
        # do not match the rebuild from the original exports.
        with self.assertRaisesRegex(ValueError, 'original exports|recorded original|do not match'):
            helper.cmd_assemble(Namespace(pack=self.pack, reviewer_a=self.left, reviewer_b=self.right,
                                          decisions=None, labeled=fabricated_path, out=self.final,
                                          label_origin='blind_human_two_reviewers_20261216'))
        self.assertFalse(self.final.exists())
        # The genuine merge still assembles.
        self.merge()
        self.assemble()
        self.assertTrue(self.final.exists())

    def test_require_review_checks_embedded_and_external_provenance(self):
        self.merge()
        self.assemble()
        original = self.final.read_bytes()
        # Tampered embedded export content no longer matches its recorded hash.
        self.change(self.final, lambda d: d['review']['reviewers'][0]['export']['items'][0].update(note='late edit'))
        with self.assertRaisesRegex(ValueError, 'content hash mismatch'):
            reviews.require_review(reviews.read_json(self.final))
        # Tampered final label no longer matches the original exports.
        self.final.write_bytes(original)
        def flip_label(d):
            d['items'][0]['gold_strict_pass'] = not d['items'][0]['gold_strict_pass']
            d['review']['items_sha256'] = reviews.digest(json.dumps(d['items'], sort_keys=True))
        self.change(self.final, flip_label)
        with self.assertRaisesRegex(ValueError, 'final label does not match'):
            reviews.require_review(reviews.read_json(self.final))
        # Tampered merged note is caught as well.
        self.final.write_bytes(original)
        def forge_note(d):
            d['items'][0]['note'] = 'forged note'
            d['review']['items_sha256'] = reviews.digest(json.dumps(d['items'], sort_keys=True))
        self.change(self.final, forge_note)
        with self.assertRaisesRegex(ValueError, 'merged notes do not match'):
            reviews.require_review(reviews.read_json(self.final))
        # External original file whose bytes differ from the recorded hash is refused.
        self.final.write_bytes(original)
        bad_left = self.path / 'bad_left.json'
        data = reviews.read_json(self.left)
        data['items'][0]['note'] = 'tampered original'
        reviews.write_new(bad_left, data)
        with self.assertRaisesRegex(ValueError, 'original review files'):
            reviews.require_review(reviews.read_json(self.final), reviewer_a=bad_left, reviewer_b=self.right)
        # The untampered originals still verify and the report chain works with them.
        rows = reviews.require_review(reviews.read_json(self.final), reviewer_a=self.left, reviewer_b=self.right)
        self.assertEqual(len(rows), 50)
        self.assertTrue(reviews.read_json(self.final)['review']['originals_sha256'])

    def test_invalid_json_and_stale_adjudication_page(self):
        for record in ('{"q":true,"q":false}', '{"q":NaN}', '{"q":Infinity}'):
            self.merged.write_text(record, encoding='utf-8')
            with self.assertRaises(ValueError):
                reviews.read_json(self.merged)
        self.diff.with_suffix('.html').write_text('old page', encoding='utf-8')
        with self.assertRaises(ValueError):
            helper.cmd_diff(Namespace(**self.args, out=self.diff))
        self.assertFalse(self.diff.exists())

    def test_anonymization_and_budget(self):
        row = {'qid': 'toy', 'recent_turn_ids': ['u'], 'candidate_text': 'over budget',
               'injected_text': '【想起来了】\n<memos_get> pilot-memsearch [mem-foo-id]\n你好。\n半句'}
        row['reader_context'] = '【检索记忆】\n'+row['injected_text']+'\n\n【近期对话】\nuser: 你好。'
        turns = [{'text': '你好。', 'speaker': 'user', 'turn_id': 'u', 'subject_id': 'owner'}]
        self.assertEqual(sampling.replay_context(turns, row, 'owner'), '【检索记忆】\n你好。\n\n【近期对话】\nuser: 你好。')
        for marker in ('pilot-memsearch', 'memos_timeline(', '[mem-abc-xyz]', '【想起来了】', 'FUTURE_CANARY'):
            with self.assertRaises(ValueError):
                sampling.check_blind(marker)

    def test_two_round_v4_and_denials(self):
        self.merge()
        self.assemble()
        key_root = self.path / 'toy-keys'
        helper.cmd_keygen(Namespace(key_dir=key_root))
        key_file = key_root / 'evaluator_ed25519.seed'
        pin = helper.hashlib.sha256(helper.signing_key(key_file)[1]).hexdigest()
        registry = self.path / 'toy-registry.json'
        opts = dict(pack=self.final, judge_url='http://127.0.0.1:10001', judge_model='toy-judge',
                    answer_model='toy-answer', judge_model_version='toy-v1', judge_retry=0,
                    calibration_trust_sha256=[pin], calibration_registry=registry)
        args = Namespace(**opts, runs_dir=self.path / 'first')
        report = Path(args.runs_dir) / 'judge_calibration_report.json'
        self.enterContext(patch.object(sampling.net, 'urlopen', fake_judge))
        without_pin = Namespace(**{**vars(args), 'calibration_trust_sha256': [], 'runs_dir': self.path / 'legacy'})
        self.assertEqual(cli.cmd_calibrate_judge(without_pin), 0)
        legacy = reviews.read_json(without_pin.runs_dir / report.name)
        self.assertEqual(legacy['judge_parser_version'], 'full-review-v2')
        with self.assertRaisesRegex(ValueError, 'judge_parser_version'):
            helper.check_report(self.final, legacy, args.judge_url)
        self.assertEqual(cli.cmd_calibrate_judge(args), 0)
        good = reviews.read_json(report)
        self.assertEqual(good['judge_parser_version'], 'full-review-v4')
        self.assertFalse(good['formal_gate_eligible'])
        for key, value in [('judge_parser_version', 'full-review-v2'), ('gate_passed', False),
                           ('judge_parse_mode', 'lenient'), ('calibration_pack_sha256', 'bad'),
                           ('observed_judge_version', 'moved'), ('parse_error_count', 1),
                           ('deployment_reviews', []), ('gold_class_counts', {'pass': 50, 'fail': 0}),
                           ('answer_model', 'wrong'), ('judge_endpoint_sha256', 'changed'),
                           ('calibration', {'cohens_kappa': 0.8, 'sample_size': 50})]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                helper.check_report(self.final, dict(good, **{key: value}), args.judge_url)
        create = Namespace(pack=self.final, report=report, judge_url=args.judge_url,
                           allow_rehearsal=True, out=self.path / 'rehearsal.json', base_registry=None)
        helper.cmd_registry(create)
        self.assertFalse(reviews.read_json(create.out)['entries'][0]['formal_eligible'])
        create.allow_rehearsal, create.out = False, registry
        helper.cmd_registry(create)
        with self.assertRaises(ValueError):
            helper.cmd_sign(Namespace(key_file=key_file, registry=registry, calibration_trust_sha256='0'*64))
        helper.cmd_sign(Namespace(key_file=key_file, registry=registry, calibration_trust_sha256=pin))
        args.runs_dir = self.path / 'second'
        self.assertEqual(cli.cmd_calibrate_judge(args), 0)
        verified = Namespace(pack=self.final, report=args.runs_dir / report.name, judge_url=args.judge_url,
                             registry=registry, calibration_trust_sha256=pin)
        helper.cmd_verify(verified)
        # A different decision can still clear 0.75 while violating the signed kappa.
        def drift(req, timeout):
            req.data = req.data.replace(b'test 0', b'miss 0')
            return fake_judge(req, timeout)
        args.runs_dir = self.path / 'drift'
        with patch.object(sampling.net, 'urlopen', drift):
            self.assertEqual(cli.cmd_calibrate_judge(args), 0)
        drifted = reviews.read_json(args.runs_dir / report.name)
        self.assertTrue(drifted['gate_passed'])
        self.assertFalse(drifted['formal_gate_eligible'])
        self.assertIn('signed_kappa_mismatch', drifted['formal_gate_ineligible_reasons'])
        with self.assertRaisesRegex(ValueError, 'signed_kappa_mismatch'):
            helper.check_report(self.final, drifted, args.judge_url)
        self.change(verified.report, lambda r: r.update(formal_gate_eligible=False))
        with self.assertRaises(ValueError):
            helper.cmd_verify(verified)
        self.change(verified.report, lambda r: r.update(formal_gate_eligible=True))
        with registry.open('ab') as f:
            f.write(b'\n')
        with self.assertRaises(ValueError):
            helper.cmd_verify(verified)

    def browser(self, steps, page=None, width=1100):
        # Intercept only the final download so toy decisions never reach the user's Downloads.
        html = (page or self.folder / 'blind_review.html').read_text(encoding='utf-8')
        driver = """<script>
        let downloadBlob,filename;
        URL.createObjectURL=blob=>{downloadBlob=blob;return 'blob:toy'};
        HTMLAnchorElement.prototype.click=function(){filename=this.download};
        const output=async()=>({filename, data:JSON.parse(await downloadBlob.text())});
        const check=(condition,why)=>{if(!condition)throw new Error(why)};
        function finish(data){
          const bytes=new TextEncoder().encode(JSON.stringify(data));
          document.body.textContent='LAB-RESULT-'+btoa(String.fromCharCode(...bytes));
        }
        (async()=>{""" + steps + """})().then(finish,e=>finish({error:String(e)}));
        </script>"""
        path = self.path / 'offline.html'
        path.write_text(html.replace('</body>', driver+'</body>'), encoding='utf-8')
        proc = subprocess.run([os.environ['LAB_TEST_CHROME'], '--headless', '--no-first-run',
            '--disable-background-networking', '--disable-extensions', '--disable-sync',
            f'--window-size={width},860', '--user-data-dir=' + str(self.path / 'browser'),
            '--dump-dom', '--virtual-time-budget=3000', path.as_uri()], capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 0)
        match = re.search(rb'<body>LAB-RESULT-([A-Za-z0-9+/=]+)</body>', proc.stdout)
        self.assertIsNotNone(match, proc.stdout[-350:])
        result = json.loads(base64.b64decode(match.group(1)))
        self.assertNotIn('error', result)
        return result

    @browser_required
    def test_offline_html(self):
        for reviewer, path in [('Test1', self.left), ('Test2', self.right)]:
            export = self.browser("const id=" + json.dumps(reviewer) + ";" + """
                localStorage.setItem('mem-bench-blind-labels-v1',JSON.stringify({'blind_001':{pass:true}}));
                $('reviewer').value=id;$('start').click();
                check(!done(items[0])&&$('export').disabled,'new reviewer inherited state');
                for(let n=0;n<50;n++){
                  const reject=n%2||(id==='Test2'&&n===0);
                  $(reject?'fail':'pass').click();$('next').click();
                }
                $('export').click();return output();
                """)
            self.assertEqual(export['filename'], f'blind_labels_{reviewer}.json')
            path.write_text(json.dumps(export['data']), encoding='utf-8')
        helper.cmd_diff(Namespace(**self.args, out=self.diff))
        verdict = self.browser("""
            check(count===1,'wrong dispute count');
            $('fail').click();
            check($('export').disabled,'missing adjudication reason allowed');
            $('note').value='测试依据';$('note').oninput();$('export').click();return output();
            """, self.diff.with_suffix('.html'))
        self.assertEqual(verdict['filename'], 'blind_decisions.json')
        output = self.path / verdict['filename']
        reviews.write_new(output, verdict['data'])
        self.merge(output)
        self.assemble(output)
        final = reviews.read_json(self.final)
        self.assertFalse(final['items'][0]['gold_strict_pass'])
        self.assertIn('测试依据', final['items'][0]['note'])
        self.assertAlmostEqual(final['review']['cohens_kappa'], .96)

    @browser_required
    def test_resume_backup_and_search(self):
        start = "$('reviewer').value='Same';$('start').click();"
        draft = self.browser(start + r"""
            $('pass').click();$('unset').click();
            check(!done(items[0]),'cannot undo');
            $('fail').click();$('note').value='原文 < >';$('note').oninput();
            $('next').click();
            const original='中文 Test ['+'\n'.repeat(35)+'test [';
            items[1].retrieved_context=original;$('search').value='TEST [';evidence();
            check(hits.length===2&&$('evidence').textContent===original,'literal search failed');
            $('down').click();check(cursor===1&&$('evidence').scrollTop>0,'cannot find second result');
            $('up').click();check(cursor===0,'cannot return to first result');
            $('next').click();check(hits.length===0&&$('search').value==='','search leaked');
            $('backup').click();return output();
            """, width=390)
        self.assertEqual(draft['data']['schema'], 'blind-progress-1')
        self.assertFalse(draft['data']['items'][0]['pass'])
        self.assertIsNone(draft['data']['items'][1]['pass'])
        self.assertTrue(draft['filename'].startswith('blind_progress_'))
        reviews.write_new(self.path / 'draft.json', draft['data'])
        with self.assertRaises(ValueError):
            reviews.compare(self.pack, self.left, self.path / 'draft.json')
        self.browser(start + """
            check(index===1&&state[items[0].qid].note==='原文 < >','browser restart lost progress');
            localStorage.removeItem(key);$('pass').click();
            check(stale&&localStorage.getItem(key)===null,'stale window overwrote storage');
            return {ok:true};
            """)
        self.browser(start + "const backup=" + json.dumps(draft['data']) + ";" + """
            check(index===0,'fresh state expected');
            const transfer=new DataTransfer();
            transfer.items.add(new File([JSON.stringify(backup)],'progress.json',{type:'application/json'}));
            $('draft').files=transfer.files;await $('draft').onchange();
            check(index===1&&state[items[0].qid].pass===false,'restore lost false');
            $('pass').click();
            for(const bad of [{...backup,batch:'stale'},{...backup,reviewer_id:'other'},
                {...backup,items:[...backup.items.slice(1),backup.items[1]]},
                {...backup,items:backup.items.map((r,i)=>i===1?{...r,pass:false}:r)}]){
              const before=JSON.stringify(state);
              let rejected=false;try{restoreProgress(bad)}catch{rejected=true}
              check(rejected&&JSON.stringify(state)===before,'invalid restore changed decisions');
            }
            return {ok:true};
            """)


if __name__ == '__main__':
    unittest.main()
