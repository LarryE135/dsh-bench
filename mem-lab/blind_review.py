"""Pack-bound, independent reviews and explicit conflict resolution."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from blind_sampling import PUBLIC_FIELDS, check_blind, digest, samples, request_payload
from judges.calibration import compute_cohens_kappa

REVIEWER = re.compile(r'[A-Za-z0-9_-]{1,48}')
TYPES = {'answerable', 'partial', 'conflict', 'expired', 'false_premise', 'boundary'}
LABEL_FIELDS = {'gold_strict_pass', 'note'}
ITEM_FIELDS = {*PUBLIC_FIELDS, 'qid', 'retrieved_context', 'model_answer', *LABEL_FIELDS}
REVIEW_SCHEMA = 'blind-review-2'


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'Duplicate JSON field: {key}')
        result[key] = value
    return result


def _invalid_number(value):
    raise ValueError(f'Invalid JSON number: {value}')


def read_json(path):
    data = json.loads(Path(path).read_text(encoding='utf-8-sig'),
                      object_pairs_hook=_unique_fields, parse_constant=_invalid_number)
    if not isinstance(data, dict):
        raise ValueError(f'{path}: expected JSON object')
    return data


def write_new(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8', newline='\n') as out:
        json.dump(data, out, ensure_ascii=False, indent=2, allow_nan=False)
        out.write('\n')


def index_by_qid(items):
    if not isinstance(items, list):
        raise ValueError('Expected a list of items')
    indexed = {}
    for row in items:
        q = row.get('qid') if isinstance(row, dict) else None
        if not isinstance(q, str) or not q.strip() or q in indexed:
            raise ValueError('Missing or duplicate qid')
        indexed[q] = row
    return indexed


def validate_pack(pack, labeled=False):
    items = index_by_qid(pack.get('items'))
    if (len(items) < 50 or type(pack.get('total_items')) is not int or len(items) != pack['total_items']
            or pack.get('kappa_gate_threshold') != 0.75
            or pack.get('evidence_scope') != 'authorized_raw_dialogue_through_cutoff'):
        raise ValueError('Expected >=50 distinct items with authorized pre-cutoff dialogue')
    clean = []
    for qid, row in items.items():
        if (set(row) != ITEM_FIELDS or row['question_type'] not in TYPES
                or not re.fullmatch(r'blind_\d{3,}', qid)
                or any(not isinstance(row[k], str) or not row[k].strip()
                       for k in ('question', 'model_answer', 'retrieved_context'))
                or any(not isinstance(row[k], list) or any(not isinstance(v, str) or not v.strip() for v in row[k])
                       for k in ('required_facts', 'forbidden_terms'))):
            raise ValueError(f'{qid}: malformed review item')
        if row['question_type'] in ('answerable', 'partial') and not row['required_facts']:
            raise ValueError(f'{qid}: no required information to evaluate')
        if labeled:
            if type(row['gold_strict_pass']) is not bool or not isinstance(row['note'], str):
                raise ValueError(f'{qid}: missing explicit human decision')
        elif row['gold_strict_pass'] is not None or row['note'] != '':
            raise ValueError(f'{qid}: blind item already annotated')
        clean.append(dict(row, gold_strict_pass=None, note=''))
    if pack.get('pack_id') != 'blind_replay_' + digest(json.dumps(clean, sort_keys=True))[:16]:
        raise ValueError('The questions, answers or evidence differ from the frozen pack')
    if labeled:
        if len({it['gold_strict_pass'] for it in items.values()}) < 2:
            raise ValueError('Human labels must include both classes')
    else:
        if (set(pack) != {'pack_id', 'label_origin', 'total_items', 'kappa_gate_threshold', 'evidence_scope', 'items'}
                or pack['label_origin'] != ''):
            raise ValueError('Unexpected blind pack metadata')
        check_blind(pack)
    return items


def review_file(path, pack_id, pack_sha, questions):
    doc = read_json(path)
    rid = doc.get('reviewer_id')
    if (doc.get('schema') != REVIEW_SCHEMA or doc.get('pack_id') != pack_id
            or doc.get('pack_sha256') != pack_sha or not isinstance(rid, str) or not REVIEWER.fullmatch(rid)):
        raise ValueError(f'{path}: wrong review version, reviewer or frozen pack')
    rows = index_by_qid(doc.get('items'))
    if rows.keys() != questions.keys():
        raise ValueError(f'{path}: missing or foreign qid')
    for qid, row in rows.items():
        if (set(row) != {'qid', *LABEL_FIELDS} or type(row['gold_strict_pass']) is not bool
                or not isinstance(row['note'], str)):
            raise ValueError(f'{qid}: expected {{qid, gold_strict_pass: boolean, note: string}}')
    return {'reviewer_id': rid, 'sha256': sha256_file(path)}, rows


def compare(pack_path, reviewer_a, reviewer_b):
    pack = read_json(pack_path)
    questions = validate_pack(pack)
    sha = sha256_file(pack_path)
    a, left = review_file(reviewer_a, pack['pack_id'], sha, questions)
    b, right = review_file(reviewer_b, pack['pack_id'], sha, questions)
    if a['reviewer_id'].casefold() == b['reviewer_id'].casefold() or a['sha256'] == b['sha256']:
        raise ValueError('Two distinct reviewer IDs and exports required')
    labels = [[review[q]['gold_strict_pass'] for q in questions] for review in (left, right)]
    stats = compute_cohens_kappa(*labels)
    conflicts = []
    for qid in questions:
        if left[qid]['gold_strict_pass'] != right[qid]['gold_strict_pass']:
            conflicts.append({'qid': qid, 'a': left[qid], 'b': right[qid], 'decision': None, 'reason': ''})
    report = {'schema': 'blind-adjudication-2', 'pack_id': pack['pack_id'], 'pack_sha256': sha,
              'reviewers': [a, b], 'n': len(questions), 'agreed': len(questions) - len(conflicts),
              'agreement': stats.observed_agreement, 'cohens_kappa': stats.cohens_kappa,
              'kappa_status': stats.status, 'conflicts': conflicts}
    return report, pack, left, right


def cmd_diff(a):
    from make_blind_labeler import write_adjudication
    report, pack, _, _ = compare(a.pack, a.reviewer_a, a.reviewer_b)
    html = Path(a.out).with_suffix('.html')
    if html == Path(a.out) or html.exists():
        raise ValueError('Use a fresh JSON output name with no existing adjudication page')
    write_new(a.out, report)
    if report['conflicts']:
        write_adjudication(html, report, pack)
    print(f"agreement={report['agreed']}/{report['n']} conflicts={len(report['conflicts'])} "
          f"reviewer_kappa={report['cohens_kappa']} ({report['kappa_status']})")


def merged_review(a):
    report, pack, left, right = compare(a.pack, a.reviewer_a, a.reviewer_b)
    decisions = read_json(a.decisions) if a.decisions else report
    resolved = index_by_qid(decisions.get('conflicts'))
    if resolved.keys() != index_by_qid(report['conflicts']).keys():
        raise ValueError('Resolve exactly the disputed qids')
    for conflict in report['conflicts']:
        qid = conflict['qid']
        row = resolved[qid]
        if (type(row.get('decision')) is not bool or not isinstance(row.get('reason'), str)
                or not row['reason'].strip()):
            raise ValueError(f'{qid}: explicit decision and non-empty adjudication reason required')
        conflict.update(decision=row['decision'], reason=row['reason'])
    # Python equates booleans with 1 and 0. Browser JSON can express an integral
    # agreement as 1 instead of 1.0, but original reviewer labels must stay boolean.
    if (decisions != report or any(type(row[side]['gold_strict_pass']) is not bool
                                   for row in resolved.values() for side in ('a', 'b'))):
        raise ValueError('Changed conflict details or stale decisions for another pair of reviews')
    for item in pack['items']:
        qid = item['qid']
        notes = [f"{k}: {v[qid]['note']}" for k, v in (('A', left), ('B', right)) if v[qid]['note'].strip()]
        item['gold_strict_pass'] = left[qid]['gold_strict_pass']
        if qid in resolved:
            item['gold_strict_pass'] = resolved[qid]['decision']
            notes.append('裁决依据 ' + resolved[qid]['reason'].strip())
        item['note'] = '\n'.join(notes)
    pack['review'] = {k: v for k, v in report.items() if k != 'conflicts'}
    pack['review']['adjudicated_qids'] = list(resolved)
    # For a binary disagreement B is the opposite of A. Undisputed labels
    # are equal to the final decision. This is enough to reproduce pre-merge κ.
    pack['review']['disputed_a'] = {qid: left[qid]['gold_strict_pass'] for qid in resolved}
    pack['review']['items_sha256'] = digest(json.dumps(pack['items'], sort_keys=True))
    if a.decisions:
        pack['review']['decisions_sha256'] = sha256_file(a.decisions)
    validate_pack(pack, labeled=True)
    return pack


def cmd_merge(a):
    pack = merged_review(a)
    write_new(a.out, pack)
    total = len(pack['review']['adjudicated_qids'])
    print(f"Merged {len(pack['items'])} labels, {total} adjudications into {a.out}")


def require_review(pack):
    items = validate_pack(pack, labeled=True)
    proof = pack.get('review', {})
    if not isinstance(proof, dict):
        raise ValueError('Missing review record')
    reviewers = proof.get('reviewers', [])
    def valid_sha(value):
        return isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value)
    if (proof.get('schema') != 'blind-adjudication-2' or proof.get('pack_id') != pack['pack_id']
            or not valid_sha(proof.get('pack_sha256')) or proof.get('n') != len(items)
            or not isinstance(reviewers, list) or len(reviewers) != 2
            or any(not isinstance(r, dict) or not isinstance(r.get('reviewer_id'), str)
                   or not REVIEWER.fullmatch(r['reviewer_id']) or not valid_sha(r.get('sha256')) for r in reviewers)
            or len({r['reviewer_id'].casefold() for r in reviewers}) != 2
            or len({r['sha256'] for r in reviewers}) != 2
            or proof.get('items_sha256') != digest(json.dumps(pack['items'], sort_keys=True))):
        raise ValueError('Expected intact output from a two-reviewer merge')
    disputed = proof.get('disputed_a')
    if (not isinstance(disputed, dict) or any(type(v) is not bool for v in disputed.values())
            or not disputed.keys() <= items.keys()
            or proof.get('adjudicated_qids') != [q for q in items if q in disputed]
            or (disputed and not valid_sha(proof.get('decisions_sha256')))):
        raise ValueError('Missing or inconsistent adjudication record')
    a = [disputed.get(q, row['gold_strict_pass']) for q, row in items.items()]
    b = [not disputed[q] if q in disputed else row['gold_strict_pass'] for q, row in items.items()]
    stats = compute_cohens_kappa(a, b)
    if (proof.get('agreed') != len(items) - len(disputed)
            or proof.get('agreement') != stats.observed_agreement
            or proof.get('kappa_status') != stats.status or proof.get('cohens_kappa') != stats.cohens_kappa):
        raise ValueError('Reviewer agreement does not match the original binary decisions')
    return items


def audit_bundle(public):
    from make_blind_labeler import page, worksheet
    pack = read_json(public)
    validate_pack(pack)
    sha = sha256_file(public)
    folder = public.resolve().parent
    manifest = read_json(folder.with_name(folder.name + '-private') / 'blind_pack_sources.json')
    if manifest.get('pack_sha256') != sha or manifest.get('pack_id') != pack['pack_id']:
        raise ValueError('Source manifest does not match the frozen pack')
    model = manifest['answer_model']
    for (question, source), row, rec in zip(samples(manifest['seed']), pack['items'], manifest['items'], strict=True):
        payload = request_payload(question['question'], source['reader_context'], model)
        if (row != dict(question, model_answer=rec['model_answer'])
                or any(rec.get(k) != v for k, v in source.items()) or rec['model'] != model
                or rec['request_sha256'] != digest(json.dumps(payload, sort_keys=True))
                or rec['answer_sha256'] != digest(row['model_answer'])
                or min(rec['usage']['prompt_tokens'], rec['usage']['completion_tokens']) <= 0):
            raise ValueError(f'{row["qid"]}: replay or answer receipt mismatch')
    for name, expected in [('blind_review.html', page(pack, sha)), ('blind_review_worksheet.md', worksheet(pack))]:
        if (folder / name).read_text(encoding='utf-8') != expected:
            raise ValueError(f'{name}: stale or modified reviewer material')
    rows = pack['items']
    return {'pack_id': pack['pack_id'], 'sha256': sha, 'answer_model': model, 'unlabeled': len(rows),
            'types': dict(Counter(r['question_type'] for r in rows)),
            'distinct_answers': len({r['model_answer'] for r in rows})}


def cmd_assemble(a):
    pack = read_json(a.labeled)
    items = require_review(pack)
    if any(getattr(a, field, None) for field in ('reviewer_a', 'reviewer_b', 'decisions')):
        if not getattr(a, 'reviewer_a', None) or not getattr(a, 'reviewer_b', None):
            raise ValueError('Provide both original exports when checking the review records')
        if pack != merged_review(a):
            raise ValueError('Merged labels do not match the provided original review files')
    frozen = audit_bundle(Path(a.pack))
    if frozen['sha256'] != pack['review']['pack_sha256'] or frozen['pack_id'] != pack['pack_id']:
        raise ValueError('Labels belong to a different batch')
    pack['answer_model'] = frozen['answer_model']
    if not re.fullmatch(r'blind_human_two_reviewers(?:_[0-9]{8})?', a.label_origin):
        raise ValueError('Record actual independent human reviews with blind_human_two_reviewers[_YYYYMMDD]')
    pack['label_origin'] = a.label_origin
    write_new(a.out, pack)
    pos = sum(i['gold_strict_pass'] for i in items.values())
    print(f'pack={a.out} n={len(items)} pass={pos} fail={len(items)-pos} sha256={sha256_file(a.out)}')
