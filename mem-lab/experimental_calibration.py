"""Resumable, non-formal judge experiment. Only the offline report reads labels."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit

from blind_sampling import BENCH
from blind_review import read_json, sha256_file, validate_pack, write_new
from adapters.base import RawEvidenceTurn
from judges.calibration import FROZEN_KAPPA_GATE_THRESHOLD, compute_cohens_kappa
from judges.evaluators import QuestionSpec
from judges.llm_judge import (HTTPJudgeEngineAdapter, JudgeParseError, LINKED_JUDGE_PARSER_VERSION,
                              TwoStepHTTPJudgeClient, compute_judge_prompts_sha256)
from scoring.models import QuestionType
from scoring.strict_pass import evaluate_valid_and_strict_pass


def configuration(pack, model, retries):
    if not model.strip() or retries < 0:
        raise ValueError('Expected a judge model and nonnegative retry budget')
    files = ('judges/llm_judge.py', 'judges/requirements.py', 'judges/text_norm.py',
             'judges/judge_prompts.py', 'judges/calibration.py', 'adapters/text_facts.py',
             'scoring/strict_pass.py', 'scoring/models.py', 'scoring/eligibility.py')
    return dict(unlabeled_sha256=sha256_file(pack), judge_model=model, judge_temperature=0,
                judge_prompts_sha256=compute_judge_prompts_sha256(), retries=retries,
                judge_parser_version=LINKED_JUDGE_PARSER_VERSION, formal_eligible=False,
                implementation={name: sha256_file(BENCH / name) for name in files})


def save_new(path, data):
    """Publish an entire record once. A truncated file must never block resumption."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / 'record.json'
        write_new(staged, data)
        os.link(staged, path)


class TraceClient(TwoStepHTTPJudgeClient):
    """Bind the judge's raw responses to exact requests and replay without network."""
    def __init__(self, url, model, replay=None):
        super().__init__(url, judge_model=model)
        self.replay = replay
        self.calls = []
        self.transport_errors = []

    def _call(self, system_prompt, user_payload, run_id, group_id, stage):
        request = json.dumps([system_prompt, user_payload, run_id, group_id, stage], ensure_ascii=False)
        key = hashlib.sha256(request.encode()).hexdigest()
        if self.replay is not None:
            i = len(self.calls)
            if i >= len(self.replay) or self.replay[i]['request_sha256'] != key or self.replay[i]['stage'] != stage:
                raise ValueError(f'{group_id}: changed judge request')
            call = self.replay[i]
            if call.get('source') is not None:
                self.step_versions[stage] = call['version']
                self.step_version_sources[stage] = call['source']
            if 'envelope_error' in call:
                self.calls.append(call)
                raise JudgeParseError(call['envelope_error'])
        else:
            if not self.proxy_base_url:
                raise ValueError('Missing lab endpoint')
            for retry in range(3):
                try:
                    text = super()._call(system_prompt, user_payload, run_id, group_id, stage)
                    break
                except JudgeParseError as exc:
                    self.calls.append(dict(request_sha256=key, stage=stage, version=self.step_versions.get(stage),
                                           source=self.step_version_sources.get(stage), envelope_error=str(exc)))
                    raise
                except OSError as exc:
                    status = getattr(exc, 'code', None)
                    self.transport_errors.append(dict(stage=stage, status=status, error=type(exc).__name__))
                    if retry == 2 or status not in (None, 408, 429, 500, 502, 503, 504):
                        raise
                    time.sleep(3 * 2**retry)
            call = dict(request_sha256=key, stage=stage, version=self.step_versions.get(stage),
                        source=self.step_version_sources.get(stage), text=text)
        self.calls.append(call)
        return call['text']


def judge(item, config, url='', replay=None):
    qid = item['qid']
    q = QuestionSpec(qid, qid, 'calib', 'calib_user', 1, item['question'],
                     QuestionType(item['question_type']), [], item['required_facts'], item['forbidden_terms'])
    ev = [RawEvidenceTurn(chunk_id='c1', text=item['retrieved_context'], subject_id=q.subject_id)]
    engine = HTTPJudgeEngineAdapter(url, judge_model=config['judge_model'], max_retries=config['retries'])
    engine.require_supported_fact_links()
    client = TraceClient(url, config['judge_model'], replay)
    engine.client = client
    result = dict(qid=qid, configuration=config, calls=client.calls, transport_errors=client.transport_errors)
    try:
        sample, _ = engine.verify_answer_two_step(q, 'calib_run', item['model_answer'], ev, evidence_chunks=ev)
        verdict = evaluate_valid_and_strict_pass(sample)
        if not engine.observed_judge_version:
            raise JudgeParseError('Missing model identity')
        result.update(status='ok', pred=verdict.is_strict_pass, verdict=asdict(verdict), sample=asdict(sample))
    except (OSError, JudgeParseError) as exc:
        result.update(status='transport_error' if isinstance(exc, OSError) else 'parse_error',
                      pred=None, error=type(exc).__name__)
    result.update(review=engine.last_review, stats=engine.stats)
    return result


def checked_record(path, item, config):
    record = read_json(path)
    if record['configuration'] != config or record['qid'] != item['qid']:
        raise ValueError(f'{path}: different batch or judge configuration')
    if not isinstance(record.get('calls'), list) or not record['calls']:
        raise ValueError(f'{path}: missing judge responses')
    errors = record.get('transport_errors')
    if not isinstance(errors, list) or any(
            not isinstance(e, dict) or set(e) != {'stage', 'status', 'error'}
            or e['stage'] not in ('judge_step1', 'judge_step2') or not isinstance(e['error'], str)
            or (e['status'] is not None and type(e['status']) is not int) for e in errors):
        raise ValueError(f'{path}: malformed transport log')
    actual = judge(item, config, replay=record['calls'])
    actual['transport_errors'] = errors
    if json.dumps(actual, sort_keys=True) != json.dumps(record, sort_keys=True):
        raise ValueError(f'{path}: stored judgment differs from replay')
    return record


def collect(items, config, folder, url, workers):
    def one(item):
        qid = item['qid']
        path = folder / (qid + '.json')
        if path.exists():
            return checked_record(path, item, config)['status']
        result = judge(item, config, url)
        if result['status'] == 'transport_error':
            # Preserve evidence of interrupted attempts without treating it as a prediction.
            path = folder / 'interrupted' / f'{qid}-{time.time_ns()}.json'
        save_new(path, result)
        print(qid, result['status'], 'responses', len(result['calls']), flush=True)
        return result['status']

    pending = []
    for qid, item in items.items():
        if (folder / (qid + '.json')).exists():
            one(item)
        else:
            pending.append(item)
    if not pending:
        return
    if one(pending[0]) == 'transport_error':
        raise RuntimeError('Lab endpoint unavailable. Rerun with the same directory to resume.')
    with ThreadPoolExecutor(max_workers=workers) as pool:
        if 'transport_error' in list(pool.map(one, pending[1:])):
            raise RuntimeError('Missing network results. Resume with the same configuration.')


def report(items, config, folder, reference, output):
    if output.resolve().parent == folder.resolve():
        raise ValueError('Save the report outside the judgment directory')
    ref = read_json(reference)
    labels = validate_pack(ref, labeled=True)
    if list(labels) != list(items) or any(dict(labels[k], note='', gold_strict_pass=None) != v for k, v in items.items()):
        raise ValueError('Reference does not match the unlabeled review items')
    if {p.name for p in folder.glob('*.json')} != {qid + '.json' for qid in items}:
        raise ValueError('Missing or unexpected judgment files')
    rows, versions, stats, stages = [], set(), Counter(), Counter()
    for qid, item in items.items():
        path = folder / (qid + '.json')
        record = checked_record(path, item, config)
        if record['status'] == 'ok':
            versions.update(record['review']['deployment_versions'].values())
        stats.update(record['stats'])
        stages.update(call['stage'] for call in record['calls'])
        sample = record.get('sample', {})
        rows.append(dict(qid=qid, question_type=item['question_type'],
                         gold=labels[qid]['gold_strict_pass'], pred=record['pred'],
                         status=record['status'], sha256=sha256_file(path),
                         retries=record['stats']['retries_used'], transport_errors=len(record['transport_errors']),
                         required=sample.get('required_info_total'), covered=sample.get('required_info_covered'),
                         literal_veto_indices=record['review'].get('literal_veto_indices', []),
                         confirmed_fabrication=sample.get('confirmed_fabrication'),
                         unauthorized_disclosure=sample.get('has_unauthorized_disclosure'),
                         reason=record.get('verdict', {}).get('reason'), responses=len(record['calls'])))
    if len(versions) > 1:
        raise ValueError('Judge deployment changed across items')
    valid = [r for r in rows if r['status'] == 'ok']
    metrics = compute_cohens_kappa([r['pred'] for r in valid], [r['gold'] for r in valid]) if valid else None
    complete = len(valid) == len(rows)
    passed = bool(complete and metrics and metrics.passes_calibration_gate and not stats['parse_failures'])
    confusion = Counter(('t' if r['gold'] == r['pred'] else 'f') + ('p' if r['pred'] else 'n') for r in valid)
    positive = sum(r['gold'] for r in rows)
    reasons = ['experimental_only', 'no_verified_deployment_or_signed_registry']
    if ref['label_origin'].startswith('human_ai_'):
        reasons.append('mixed_human_ai_reference')
    result = dict(schema='experimental-calibration-1', configuration=config,
                  pack_id=ref['pack_id'], label_origin=ref['label_origin'],
                  reference_sha256=sha256_file(reference), formal_gate_eligible=False,
                  formal_gate_ineligible_reasons=reasons, observed_model=next(iter(versions), None),
                  threshold=FROZEN_KAPPA_GATE_THRESHOLD, stage_responses=dict(stages),
                  transport_errors=sum(r['transport_errors'] for r in rows),
                  parse_error_count=len(rows) - len(valid),
                  gold_class_counts={'pass': positive, 'fail': len(rows) - positive},
                  agreement_count=confusion['tp'] + confusion['tn'],
                  valid_confusion_matrix={key: confusion[key] for key in ('tp', 'fp', 'fn', 'tn')},
                  planned=len(rows), valid=len(valid), judge_stats=dict(stats),
                  numerical_gate_passed=passed, valid_only_metrics=asdict(metrics) if metrics else None,
                  calibration=asdict(metrics) if complete else None, items=rows,
                  unresolved=[r['qid'] for r in rows if r['pred'] is None],
                  mismatches=[r['qid'] for r in valid if r['gold'] != r['pred']])
    if output.exists():
        if json.dumps(read_json(output), sort_keys=True) != json.dumps(result, sort_keys=True):
            raise ValueError('Existing report does not match replay')
    else:
        save_new(output, result)
    print(json.dumps({k: result[k] for k in ('valid','calibration','unresolved','mismatches','numerical_gate_passed')}))
    return passed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pack', type=Path, required=True)
    parser.add_argument('--folder', type=Path, required=True)
    parser.add_argument('--judge-model', required=True)
    parser.add_argument('--judge-retry', type=int, default=8)
    commands = parser.add_subparsers(dest='action', required=True)
    run = commands.add_parser('run')
    run.add_argument('--judge-url', required=True)
    run.add_argument('--workers', type=int, choices=(1, 2, 3), default=1)
    offline = commands.add_parser('report')
    offline.add_argument('--reference', type=Path, required=True)
    offline.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    items = validate_pack(read_json(args.pack))
    config = configuration(args.pack, args.judge_model, args.judge_retry)
    if args.action == 'run':
        endpoint = urlsplit(args.judge_url)
        if (endpoint.scheme not in ('http', 'https') or endpoint.hostname not in ('127.0.0.1', '::1', 'localhost')
                or endpoint.username is not None or endpoint.query or endpoint.fragment):
            parser.error('Use a loopback lab proxy')
        collect(items, config, args.folder, args.judge_url, args.workers)
    elif not report(items, config, args.folder, args.reference, args.out):
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
