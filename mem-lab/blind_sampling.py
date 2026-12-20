"""Build the calibration set from public replay data. Never read the offline answers."""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import secrets
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from public_replay import BENCH, SUITES, load_suites, read_json, read_retrievals, retrieval_failed

LAB = Path(__file__).resolve().parent
RUNS = Path(os.environ.get('DSH_MEM_LAB_RUNS') or LAB / 'runs').expanduser().resolve()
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
PUBLIC_FIELDS = ('question_type', 'question', 'required_facts', 'forbidden_terms')
REVIEW_RULES_VERSION = 2
# Hard source/infrastructure markers only. These are never ordinary answer text.
HARD_FINGERPRINT = re.compile(
    r'(?i)(?:bridge-sessions|<\!--|\.jsonl(?![a-z0-9])|mb-[0-9a-f]{5,}|memos_|episodeId|'
    r'mem-[a-z0-9]+-[a-z0-9]+|libraryId|lib_[a-f0-9]{6,}|view=snippet|source_kind|'
    r'想起来了|有点像是这一段|最近这一段还有这些事|出处：会话|你记得的事|〔事实:|'
    r'source_system|source_qid|FUTURE_CANARY|q_core_fg_|q_audit_cross|opencode-go|'
    r'pilot-(?:memsearch|memos|fish|rofm|memu|keeper|dream|hippo|meow|lingshu|neo4j|mnemon|reme|suzu|pmem|openai-proxy)(?![a-z0-9])'
    r')'
)
# Ambiguous tokens that are legitimate in free text (URLs, 'DeepSeek', the
# English word 'dream', plugin names used as ordinary words). They never abort
# an export; hits are recorded in the private review queue for a human to
# inspect. URLs and Windows drive paths are deliberately not patterns at all.
SOFT_FINGERPRINT = re.compile(
    r'(?i)(?:\bdeepseek\b|\bpilot-[a-z0-9-]+|'
    + '|'.join(r'\b' + re.escape(name.split('-')[0]) + r'\b' for name in SYSTEMS) + r')'
)
# Backward-compatible name: only hard markers are enforced by check_blind.
FINGERPRINT = HARD_FINGERPRINT
BLIND_FIELDS = ('question', 'retrieved_context', 'model_answer', 'required_facts', 'forbidden_terms')


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _iter_text_fields(data):
    """Yield (field, text) only for the item fields that can reach reviewers."""
    if isinstance(data, str):
        yield 'text', data
        return
    if isinstance(data, dict):
        rows = data.get('items') if isinstance(data.get('items'), list) else None
        if rows is not None:
            for i, row in enumerate(rows):
                if not isinstance(row, dict):
                    continue
                for field in BLIND_FIELDS:
                    value = row.get(field)
                    if isinstance(value, str):
                        yield f'items[{i}].{field}', value
                    elif isinstance(value, list):
                        for j, v in enumerate(value):
                            if isinstance(v, str):
                                yield f'items[{i}].{field}[{j}]', v
            return
        for field in BLIND_FIELDS:
            value = data.get(field)
            if isinstance(value, str):
                yield field, value
            elif isinstance(value, list):
                for j, v in enumerate(value):
                    if isinstance(v, str):
                        yield f'{field}[{j}]', v


def scan_blind(data):
    """Return {'hard': [...], 'soft': [...]} hits for the scannable fields only."""
    hard, soft = [], []
    for field, text in _iter_text_fields(data):
        for m in HARD_FINGERPRINT.finditer(text):
            hard.append({'field': field, 'marker': m.group(0)[:80]})
        for m in SOFT_FINGERPRINT.finditer(text):
            soft.append({'field': field, 'marker': m.group(0)[:80]})
    return {'hard': hard, 'soft': soft}


def check_blind(data):
    """Reject hard source markers. Soft/ambiguous hits are returned for review."""
    hits = scan_blind(data)
    if hits['hard']:
        markers = sorted({h['marker'] for h in hits['hard']})[:8]
        raise ValueError('Source or infrastructure marker in blind data: ' + ', '.join(markers) + '. Review before export.')
    return hits['soft']


def _request_texts(payload):
    out = []
    for message in payload.get('messages', []) if isinstance(payload, dict) else []:
        if isinstance(message, dict) and isinstance(message.get('content'), str):
            out.append(message['content'])
    return out


def check_blind_request(payload):
    """Validate the prompt BEFORE any paid model call; hard markers abort with no receipt written."""
    hard, soft = [], []
    for text in _request_texts(payload):
        for m in HARD_FINGERPRINT.finditer(text):
            hard.append(m.group(0)[:80])
        for m in SOFT_FINGERPRINT.finditer(text):
            soft.append(m.group(0)[:80])
    if hard:
        raise ValueError('Source or infrastructure marker in blind request; no model call made: ' + ', '.join(sorted(set(hard))[:8]))
    return soft


def run_rows(name, suites):
    candidates = [p for p in (RUNS / name).glob('candidate-*') if p.is_dir()]
    if len(candidates) != 1:
        raise ValueError(f'{name}: expected exactly one candidate')
    rows = {}
    for records in read_retrievals(candidates[0] / 'run_1', suites).values():
        for row in records:
            if retrieval_failed(row):
                raise ValueError(f'{name}: failed retrieval {row["qid"]}')
            rows[row['qid']] = row
    return rows


def replay_context(turns, row, subject_id):
    """Only send verbatim, complete public lines found in the *injected* budget.
    Preserve order and the original recent window. Drop truncated text and wrappers.
    Never fall back to candidate_text, which can include over-budget content.
    """
    injected = row['injected_text']
    header = f'【检索记忆】\n{injected}\n\n【近期对话】\n'
    if not row['reader_context'].startswith(header):
        raise ValueError(f'{row["qid"]}: unexpected reader format')
    window = row['reader_context'][len(header):]
    by_id = {t['turn_id']: t for t in turns if t['subject_id'] == subject_id}
    if not subject_id or any(k not in by_id for k in row['recent_turn_ids']):
        raise ValueError(f'{row["qid"]}: unauthorized recent dialogue')
    recent = [by_id[k] for k in row['recent_turn_ids']]
    if window != '\n'.join(f"{t['speaker']}: {t['text']}" for t in recent):
        raise ValueError(f'{row["qid"]}: recent window does not match the public replay')
    # Match each span once, longest first at a shared start. Check ownership before
    # discarding wrappers so a foreign line cannot be reduced to an authorized suffix.
    authorized = {t['text'] for t in by_id.values()}
    sentences = sorted({t['text'] for t in turns if t['text']}, key=lambda s: (-len(s), s))
    parts, end = [], 0
    if sentences:
        for match in re.finditer('|'.join(map(re.escape, sentences)), injected):
            if match.group() not in authorized:
                raise ValueError(f'{row["qid"]}: unauthorized retrieved dialogue')
            if parts and match.start() > end:
                parts.append('\n')
            parts.append(match.group())
            end = match.end()
    cleaned = ''.join(parts)
    result = f'【检索记忆】\n{cleaned}\n\n【近期对话】\n{window}'
    check_blind(result)
    return result


def samples(seed):
    suites = load_suites()
    questions = {q['qid']: (rel, suite, q) for rel, suite in suites.items() for q in suite['questions']}
    rng = random.Random(seed)
    allocation = list(SYSTEMS) * 5
    if len(questions) != len(allocation):
        raise ValueError('Expected 50 public questions')
    rng.shuffle(allocation)
    pairs = list(zip(sorted(questions), allocation))
    rng.shuffle(pairs)
    if any(len({name for _, name in pairs[i::10]}) == 1 for i in range(10)):
        raise ValueError('Periodic source assignment. Use another seed.')
    rows = {name: run_rows(name, suites) for name in SYSTEMS}
    for n, (qid, name) in enumerate(pairs, 1):
        rel, suite, q = questions[qid]
        row = rows[name][qid]
        context = replay_context(suite['turns'][:q['cutoff_turn']], row, q['subject_id'])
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


def valid_usage(usage):
    return isinstance(usage, dict) and all(type(usage.get(k)) is int and usage[k] > 0
                                           for k in ('prompt_tokens', 'completion_tokens'))


def resolve_proxy_token(token=None, token_file=None, url=None):
    """Resolve the local proxy bearer token: explicit arg, env, token file, or default file."""
    if token:
        return str(token).strip()
    env = os.environ.get('MEM_LAB_PROXY_TOKEN')
    if env and env.strip():
        return env.strip()
    candidates = []
    if token_file:
        candidates.append(str(token_file))
    if os.environ.get('MEM_LAB_PROXY_TOKEN_FILE'):
        candidates.append(os.environ['MEM_LAB_PROXY_TOKEN_FILE'])
    if url:
        m = re.fullmatch(r'http://127\.0\.0\.1:(\d+)', str(url).rstrip('/'))
        if m:
            candidates.append(str(RUNS / f'openai-proxy-{m.group(1)}.token'))
    candidates.append(str(RUNS / 'openai-proxy-18900.token'))
    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            value = path.read_text(encoding='utf-8').strip()
            if value:
                return value
    raise ValueError('Proxy bearer token not found: pass --token-file, set MEM_LAB_PROXY_TOKEN, or use the token file written by local_openai_proxy.mjs')


def fetch_answer(url, payload, token=None, token_file=None):
    headers = {'Content-Type': 'application/json', 'X-Bench-Stage': 'answer'}
    bearer = resolve_proxy_token(token=token, token_file=token_file, url=url)
    headers['Authorization'] = 'Bearer ' + bearer
    req = urllib.request.Request(url + '/v1/chat/completions', method='POST',
                                 data=json.dumps(payload).encode(),
                                 headers=headers)
    with net.urlopen(req, timeout=130) as response:
        body = json.load(response)
    choice = body['choices'][0]
    answer = choice['message']['content']
    usage = body.get('usage') or {}
    if (body.get('mem_bench_simulated') or body.get('model') != payload['model']
            or choice.get('finish_reason') != 'stop' or not isinstance(answer, str) or not answer.strip()
            or not valid_usage(usage)):
        raise ValueError('Incomplete, simulated, unmetered or wrong-model completion')
    # Ambiguous hits are queued for human review; only hard markers quarantine
    # the already-paid receipt. The caller persists the receipt before aborting.
    hits = scan_blind(answer)
    return {'model_answer': answer, 'model': body['model'], 'request_id': body.get('id'),
            'reported_revision': body.get('model_version'), 'usage': usage,
            'answer_sha256': digest(answer), 'received_at': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
            'blind_hard_hits': hits['hard'], 'blind_soft_hits': hits['soft']}


def complete(url, payload, token=None, token_file=None):
    for attempt in range(3):
        try:
            return fetch_answer(url, payload, token=token, token_file=token_file)
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def _queue_soft(manifest, qid, field, hits):
    queue = manifest.setdefault('review_queue', [])
    for hit in hits or []:
        entry = {'qid': qid, 'field': field, 'marker': hit.get('marker', ''), 'status': 'pending',
                 'reviewer': '', 'conclusion': ''}
        if not any(e.get('qid') == qid and e.get('field') == field and e.get('marker') == entry['marker'] for e in queue):
            queue.append(entry)


def _quarantine_pending(rec):
    # A hard-marker answer is never auto-released: the paid receipt stays in the
    # private manifest (so no repeat model call) and the batch is blocked until
    # a reviewer records a conclusion and starts a fresh batch. Soft hits never
    # block; they are listed in manifest['review_queue'] with reviewer/conclusion
    # fields for the human review record.
    return bool(rec.get('quarantine'))


def export_blind(args, build):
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
    token_file = getattr(args, 'token_file', None)
    if record.exists():
        manifest = read_json(record)
        if (manifest['answer_model'] != args.answer_model or manifest['url'] != url
                or (args.seed is not None and args.seed != manifest['seed'])):
            raise ValueError('Cannot change settings during a resumed export')
    else:
        manifest = {'seed': args.seed if args.seed is not None else secrets.randbits(128),
                    'answer_model': args.answer_model, 'url': url, 'items': [], 'review_queue': []}
    specs = list(samples(manifest['seed']))
    # Build and validate every prompt BEFORE the first paid call. A hard marker
    # in any item aborts here with no model call and no receipt written.
    prepared = []
    for item, source in specs:
        payload = request_payload(item['question'], source['reader_context'], args.answer_model)
        source['request_sha256'] = digest(json.dumps(payload, sort_keys=True))
        soft_req = check_blind_request(payload)
        prepared.append((item, source, payload, soft_req))
    completed = manifest['items']
    result = []
    for i, (item, source, payload, soft_req) in enumerate(prepared):
        if i < len(completed):
            rec = completed[i]
            if (any(rec.get(k) != v for k, v in source.items()) or rec.get('answer_sha256') != digest(rec.get('model_answer', ''))
                    or rec['model'] != args.answer_model or not valid_usage(rec.get('usage'))):
                raise ValueError('Changed input or completion in the private resume file')
            if 'blind_hard_hits' not in rec or 'blind_soft_hits' not in rec:
                # Receipts written by an older exporter (or a test double) are
                # scanned here so a hard marker can never slip into the pack.
                rescanned = scan_blind(str(rec.get('model_answer', '')))
                rec['blind_hard_hits'] = rescanned['hard']
                rec['blind_soft_hits'] = rescanned['soft']
                if rescanned['hard'] and not isinstance(rec.get('quarantine'), dict):
                    rec['quarantine'] = {'hard_hits': rescanned['hard'], 'review_status': 'pending', 'reviewer': '', 'conclusion': ''}
                    atomic_write_json(record, manifest)
            if _quarantine_pending(rec):
                raise ValueError(f'{item["qid"]}: paid answer is quarantined for hard marker review; receipt preserved, no new model call')
        else:
            # fetch_answer resolves the proxy token before opening the connection;
            # a missing token therefore fails before any paid call and writes no receipt.
            answer = complete(url, payload, token_file=token_file)
            rec = {**source, **answer}
            if 'blind_hard_hits' not in rec or 'blind_soft_hits' not in rec:
                rescanned = scan_blind(str(rec.get('model_answer', '')))
                rec['blind_hard_hits'] = rescanned['hard']
                rec['blind_soft_hits'] = rescanned['soft']
            hard = rec.get('blind_hard_hits') or []
            if hard:
                rec['quarantine'] = {'hard_hits': hard, 'review_status': 'pending', 'reviewer': '', 'conclusion': ''}
            completed.append(rec)
            _queue_soft(manifest, item['qid'], 'request', soft_req)
            _queue_soft(manifest, item['qid'], 'model_answer', rec.get('blind_soft_hits') or [])
            # Persist the paid receipt immediately, including quarantined answers:
            # a retry must never pay for the same completion twice.
            atomic_write_json(record, manifest)
            if hard:
                raise ValueError(f'{item["qid"]}: model answer contains hard infrastructure marker(s) {sorted({h["marker"] for h in hard})[:5]}; paid receipt saved and quarantined for review, no repeat model call')
            print(f'[{i+1}/{len(specs)}] {item["qid"]} received', flush=True)
        _queue_soft(manifest, item['qid'], 'request', soft_req)
        _queue_soft(manifest, item['qid'], 'model_answer', rec.get('blind_soft_hits') or [])
        result.append({**item, 'model_answer': rec['model_answer']})
    if len(completed) != len(result) or len({row['model_answer'] for row in result}) < len(result) // 2:
        raise ValueError('Unexpected count or repeated completions. Review the private batch.')
    batch = digest(json.dumps(result, sort_keys=True))[:16]
    pack = {'pack_id': 'blind_replay_' + batch, 'label_origin': '', 'total_items': len(result),
            'kappa_gate_threshold': 0.75, 'evidence_scope': 'authorized_raw_dialogue_through_cutoff',
            'items': result}
    check_blind(pack)
    # The public JSON is the completion marker. If any earlier write fails,
    # the same command can reuse the receipts and finish without new model calls.
    with tempfile.TemporaryDirectory(dir=out, prefix='.export-') as temp:
        stage = Path(temp)
        staged_pack = stage / public.name
        atomic_write_json(staged_pack, pack)
        build(stage)
        manifest.update(pack_id=pack['pack_id'], pack_sha256=hashlib.sha256(staged_pack.read_bytes()).hexdigest(),
                        review_rules_version=REVIEW_RULES_VERSION)
        atomic_write_json(record, manifest)
        for name in ('blind_review.html', 'blind_review_worksheet.md'):
            (stage / name).replace(out / name)
        staged_pack.replace(public)
    print(f'Exported {len(result)} unlabeled items to {public}')
