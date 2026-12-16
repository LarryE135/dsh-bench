"""Build the calibration set from public replay data. Never read the offline answers."""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import secrets
import sys
import time
import urllib.request
from pathlib import Path

LAB = Path(__file__).resolve().parent
RUNS = Path(os.environ.get('DSH_MEM_LAB_RUNS') or LAB / 'runs').expanduser().resolve()
BENCH = LAB.parent / 'mem-bench'
sys.path.insert(0, str(BENCH))
from harness import net
from harness.pipeline import BenchmarkPipeline, atomic_write_json
from judges.judge_prompts import ANSWER_SYSTEM, ANSWER_USER_TEMPLATE
from judges.llm_judge import format_raw_dialogue

SYSTEMS = (
    'fish-eval-tuned', 'rofm-eval-tuned', 'lingshu-eval-tuned-fixed', 'memsearch-eval-unfiltered',
    'memu-eval-fixed', 'keeper-eval-fixed', 'dream-eval-fixed', 'memos-eval-fixed',
    'hippo-eval-tuned', 'meow-eval-tuned',
)
SUITES = ('dev/main_suite.json', 'audit/cross_subject_audit.json',
          'migrations/unit_1.json', 'migrations/unit_2.json', 'migrations/unit_3.json', 'migrations/unit_4.json')
PUBLIC_FIELDS = ('question_type', 'question', 'required_facts', 'forbidden_terms')
FINGERPRINT = re.compile(
    r'(?i)(?:pilot-|[a-z]:[\\/]|<\!--|session[:.]|\.jsonl|bridge-sessions|mb-[0-9a-f]{5}|'
    r'memos_|episodeId|mem-[a-z0-9]+-|libraryId|lib_[a-f0-9]+|view=snippet|source_kind|'
    r'想起来了|有点像是这一段|最近这一段还有这些事|出处：会话|你记得的事|〔事实:|'
    r'source_system|source_qid|FUTURE_CANARY|q_core_fg_|q_audit_cross|deepseek|opencode-go|'
    + '|'.join(r'\b' + name.split('-')[0] + r'\b' for name in SYSTEMS) + ')'
)


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def check_blind(data):
    if FINGERPRINT.search(json.dumps(data, ensure_ascii=False)):
        raise ValueError('Source or infrastructure marker in blind data. Review before export.')


def run_rows(name):
    candidates = list((RUNS / name).glob('candidate-*'))
    if len(candidates) != 1:
        raise ValueError(f'{name}: expected exactly one candidate')
    rows = {}
    for path in sorted(candidates[0].rglob('run_1/*__02_retrievals.jsonl')):
        for line in path.read_text(encoding='utf-8').splitlines():
            row = json.loads(line)
            if row['qid'] in rows or row.get('failure_type'):
                raise ValueError(f'{name}: duplicate or failed retrieval {row["qid"]}')
            rows[row['qid']] = row
    return rows


def replay_context(turns, row):
    """Only send verbatim, complete public lines found in the *injected* budget.
    Preserve order and the original recent window. Drop truncated text and wrappers.
    Never fall back to candidate_text, which can include over-budget content.
    """
    injected = row['injected_text']
    header = f'【检索记忆】\n{injected}\n\n【近期对话】\n'
    if not row['reader_context'].startswith(header):
        raise ValueError(f'{row["qid"]}: unexpected reader format')
    window = row['reader_context'][len(header):]
    by_id = {t['turn_id']: t for t in turns}
    recent = [by_id[k] for k in row['recent_turn_ids']]
    if window != '\n'.join(f"{t['speaker']}: {t['text']}" for t in recent):
        raise ValueError(f'{row["qid"]}: recent window does not match the public replay')
    sentences = {t['text'] for t in turns}
    matches = sorted((m.start(), line) for line in sentences
                     for m in re.finditer(re.escape(line), injected))
    cleaned = '\n'.join(line for _, line in matches)
    result = f'【检索记忆】\n{cleaned}\n\n【近期对话】\n{window}'
    check_blind(result)
    return result


def samples(seed):
    questions = {}
    for rel in SUITES:
        suite = json.loads((BENCH / 'datasets' / rel).read_text(encoding='utf-8'))
        for q in suite['questions']:
            if q['qid'] in questions:
                raise ValueError('Duplicate public qid')
            questions[q['qid']] = (rel, suite, q)
    rng = random.Random(seed)
    allocation = list(SYSTEMS) * 5
    if len(questions) != len(allocation):
        raise ValueError('Expected 50 public questions')
    rng.shuffle(allocation)
    pairs = list(zip(sorted(questions), allocation))
    rng.shuffle(pairs)
    if any(len({name for _, name in pairs[i::10]}) == 1 for i in range(10)):
        raise ValueError('Periodic source assignment. Use another seed.')
    rows = {name: run_rows(name) for name in SYSTEMS}
    for n, (qid, name) in enumerate(pairs, 1):
        rel, suite, q = questions[qid]
        row = rows[name][qid]
        context = replay_context(suite['turns'][:q['cutoff_turn']], row)
        # cli.py calibrate-judge interprets retrieved_context as its sole raw evidence block.
        evidence = BenchmarkPipeline._raw_evidence_for(suite, q['subject_id'], q['cutoff_turn'])
        if not evidence or row['recent_turn_ids'] != [t.chunk_id for t in evidence[-suite.get('recent_window_turns', 4):]]:
            raise ValueError(f'{qid}: recent dialogue does not match the authorized window at cutoff')
        item = {'qid': f'blind_{n:03d}', **{k: q[k] for k in PUBLIC_FIELDS},
                'retrieved_context': format_raw_dialogue(evidence),
                'gold_strict_pass': None, 'note': ''}
        check_blind(item)
        source = {'qid': item['qid'], 'source_system': name, 'source_qid': qid, 'suite': rel,
                  'run': 'run_1', 'raw_reader_sha256': digest(row['reader_context']),
                  'reader_context': context, 'evidence_sha256': digest(item['retrieved_context'])}
        yield item, source


def request_payload(question, context, model):
    return {'model': model, 'temperature': 0, 'messages': [
        {'role': 'system', 'content': ANSWER_SYSTEM},
        {'role': 'user', 'content': ANSWER_USER_TEMPLATE.format(injected_context=context, question=question)},
    ]}


def fetch_answer(url, payload):
    req = urllib.request.Request(url + '/v1/chat/completions', method='POST',
                                 data=json.dumps(payload).encode(),
                                 headers={'Content-Type': 'application/json', 'X-Bench-Stage': 'answer'})
    with net.urlopen(req, timeout=130) as response:
        body = json.load(response)
    choice = body['choices'][0]
    answer = choice['message']['content']
    usage = body.get('usage') or {}
    if (body.get('mem_bench_simulated') or body.get('model') != payload['model']
            or choice.get('finish_reason') != 'stop' or not isinstance(answer, str) or not answer.strip()
            or any(type(usage.get(k)) is not int or usage[k] <= 0 for k in ('prompt_tokens', 'completion_tokens'))):
        raise ValueError('Incomplete, simulated, unmetered or wrong-model completion')
    check_blind(answer)
    return {'model_answer': answer, 'model': body['model'], 'request_id': body.get('id'),
            'reported_revision': body.get('model_version'), 'usage': usage,
            'answer_sha256': digest(answer), 'received_at': time.strftime('%Y-%m-%dT%H:%M:%S%z')}


def complete(url, payload):
    for attempt in range(3):
        try:
            return fetch_answer(url, payload)
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def export_blind(args):
    out = Path(args.out_dir).resolve()
    private = out.with_name(out.name + '-private')
    out.mkdir(parents=True, exist_ok=True)
    private.mkdir(parents=True, exist_ok=True)
    public = out / 'blind_pack_unlabeled.json'
    record = private / 'blind_pack_sources.json'
    if public.exists():
        raise ValueError('A review pack already exists. Choose a new --out-dir for a fresh batch.')
    url = args.answer_url.rstrip('/')
    if not re.fullmatch(r'http://127\.0\.0\.1:\d+', url):
        raise ValueError('Use the local lab proxy URL')
    if record.exists():
        manifest = json.loads(record.read_text(encoding='utf-8'))
        if (manifest['answer_model'] != args.answer_model or manifest['url'] != url
                or (args.seed is not None and args.seed != manifest['seed'])):
            raise ValueError('Cannot change settings during a resumed export')
    else:
        manifest = {'seed': args.seed if args.seed is not None else secrets.randbits(128),
                    'answer_model': args.answer_model, 'url': url, 'items': []}
    specs = list(samples(manifest['seed']))
    completed = manifest['items']
    result = []
    for i, (item, source) in enumerate(specs):
        payload = request_payload(item['question'], source['reader_context'], args.answer_model)
        source['request_sha256'] = digest(json.dumps(payload, sort_keys=True))
        if i < len(completed):
            rec = completed[i]
            if (any(rec.get(k) != v for k, v in source.items()) or rec['answer_sha256'] != digest(rec['model_answer'])
                    or rec['model'] != args.answer_model):
                raise ValueError('Changed input or completion in the private resume file')
        else:
            answer = complete(url, payload)
            rec = {**source, **answer}
            completed.append(rec)
            atomic_write_json(record, manifest)
            print(f'[{i+1}/{len(specs)}] {item["qid"]} received', flush=True)
        result.append({**item, 'model_answer': rec['model_answer']})
    if len(completed) != len(result) or len({row['model_answer'] for row in result}) < len(result) // 2:
        raise ValueError('Unexpected count or repeated completions. Review the private batch.')
    batch = digest(json.dumps(result, sort_keys=True))[:16]
    pack = {'pack_id': 'blind_replay_' + batch, 'label_origin': '', 'total_items': len(result),
            'kappa_gate_threshold': 0.75, 'evidence_scope': 'authorized_raw_dialogue_through_cutoff',
            'items': result}
    check_blind(pack)
    atomic_write_json(public, pack)
    manifest.update(pack_id=pack['pack_id'], pack_sha256=hashlib.sha256(public.read_bytes()).hexdigest())
    atomic_write_json(record, manifest)
    print(f'Exported {len(result)} unlabeled items to {public}')
