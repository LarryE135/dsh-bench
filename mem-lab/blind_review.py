"""Pack-bound, independent reviews and explicit conflict resolution."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from blind_sampling import PUBLIC_FIELDS, check_blind, digest, samples, request_payload, valid_usage
from public_replay import read_json
from judges.calibration import compute_cohens_kappa

REVIEWER = re.compile(r'[A-Za-z0-9_-]{1,48}')
TYPES = {'answerable', 'partial', 'conflict', 'expired', 'false_premise', 'boundary'}
LABEL_FIELDS = {'gold_strict_pass', 'note'}
ITEM_FIELDS = {*PUBLIC_FIELDS, 'qid', 'retrieved_context', 'model_answer', *LABEL_FIELDS}
REVIEW_SCHEMA = 'blind-review-2'
SHA_RE = re.compile(r'[a-f0-9]{64}')


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def canonical_digest(doc):
    """Stable content hash of a review export, independent of file formatting."""
    raw = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return digest(raw)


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


def _validate_review_doc(doc, pack_id, pack_sha, expected_reviewer=None):
    if not isinstance(doc, dict):
        raise ValueError('Reviewer export must be a JSON object')
    rid = doc.get('reviewer_id')
    if (doc.get('schema') != REVIEW_SCHEMA or doc.get('pack_id') != pack_id
            or doc.get('pack_sha256') != pack_sha or not isinstance(rid, str) or not REVIEWER.fullmatch(rid)):
        raise ValueError('wrong review version, reviewer or frozen pack')
    if expected_reviewer is not None and rid != expected_reviewer:
        raise ValueError('reviewer export id does not match recorded provenance')
    rows = index_by_qid(doc.get('items'))
    for qid, row in rows.items():
        if (set(row) != {'qid', *LABEL_FIELDS} or type(row['gold_strict_pass']) is not bool
                or not isinstance(row['note'], str)):
            raise ValueError(f'{qid}: expected {{qid, gold_strict_pass: boolean, note: string}}')
    return rid, rows


def review_file(path, pack_id, pack_sha, questions):
    doc = read_json(path)
    rid, rows = _validate_review_doc(doc, pack_id, pack_sha)
    if rows.keys() != questions.keys():
        raise ValueError(f'{path}: missing or foreign qid')
    return {'reviewer_id': rid, 'sha256': sha256_file(path), 'content_sha256': canonical_digest(doc)}, rows


def _report_from_docs(items, doc_a, doc_b, reviewers):
    """Rebuild the adjudication report purely from two original exports."""
    rows_a = index_by_qid(doc_a['items'])
    rows_b = index_by_qid(doc_b['items'])
    if rows_a.keys() != items.keys() or rows_b.keys() != items.keys():
        raise ValueError('Reviewer exports do not match the frozen pack qids')
    if rows_a is rows_b or canonical_digest(doc_a) == canonical_digest(doc_b):
        raise ValueError('Two distinct reviewer exports required')
    labels = [[rows[q]['gold_strict_pass'] for q in items] for rows in (rows_a, rows_b)]
    stats = compute_cohens_kappa(*labels)
    conflicts = []
    for qid in items:
        if rows_a[qid]['gold_strict_pass'] != rows_b[qid]['gold_strict_pass']:
            conflicts.append({'qid': qid, 'a': rows_a[qid], 'b': rows_b[qid], 'decision': None, 'reason': ''})
    report = {'schema': 'blind-adjudication-2', 'pack_id': None, 'pack_sha256': None,
              'reviewers': reviewers, 'n': len(items), 'agreed': len(items) - len(conflicts),
              'agreement': stats.observed_agreement, 'cohens_kappa': stats.cohens_kappa,
              'kappa_status': stats.status, 'conflicts': conflicts}
    return report, rows_a, rows_b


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
    """Rebuild the merged pack from BOTH original exports (and decisions when disputed)."""
    if not getattr(a, 'reviewer_a', None) or not getattr(a, 'reviewer_b', None):
        raise ValueError('Both original reviewer exports are required: --reviewer-a and --reviewer-b')
    pack = read_json(a.pack)
    items = validate_pack(pack)
    sha = sha256_file(a.pack)
    doc_a, doc_b = read_json(a.reviewer_a), read_json(a.reviewer_b)
    rid_a, _ = _validate_review_doc(doc_a, pack['pack_id'], sha)
    rid_b, _ = _validate_review_doc(doc_b, pack['pack_id'], sha)
    if rid_a.casefold() == rid_b.casefold() or sha256_file(a.reviewer_a) == sha256_file(a.reviewer_b):
        raise ValueError('Two distinct reviewer IDs and exports required')
    info_a = {'reviewer_id': rid_a, 'sha256': sha256_file(a.reviewer_a), 'content_sha256': canonical_digest(doc_a)}
    info_b = {'reviewer_id': rid_b, 'sha256': sha256_file(a.reviewer_b), 'content_sha256': canonical_digest(doc_b)}
    report, left, right = _report_from_docs(items, doc_a, doc_b, [info_a, info_b])
    report['pack_id'], report['pack_sha256'] = pack['pack_id'], sha
    decisions_doc = read_json(a.decisions) if a.decisions else None
    source = decisions_doc if decisions_doc is not None else report
    resolved = index_by_qid(source.get('conflicts'))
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
    if (decisions_doc is not None and decisions_doc != report) or any(
            type(row[side]['gold_strict_pass']) is not bool for row in resolved.values() for side in ('a', 'b')):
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
    # Provenance: embed the original export documents and their file/content
    # hashes so require_review / registry / verify can rebuild the merge later.
    pack['review']['originals_sha256'] = [info_a['sha256'], info_b['sha256']]
    pack['review']['reviewers'] = [{**info_a, 'export': doc_a}, {**info_b, 'export': doc_b}]
    if decisions_doc is not None:
        pack['review']['decisions_sha256'] = sha256_file(a.decisions)
        pack['review']['decisions_content_sha256'] = canonical_digest(decisions_doc)
        pack['review']['decisions'] = decisions_doc
    validate_pack(pack, labeled=True)
    return pack


def cmd_merge(a):
    pack = merged_review(a)
    write_new(a.out, pack)
    total = len(pack['review']['adjudicated_qids'])
    print(f"Merged {len(pack['items'])} labels, {total} adjudications into {a.out}")


def _valid_sha(value):
    return isinstance(value, str) and SHA_RE.fullmatch(value) is not None


def _check_external_originals(pack, proof, reviewers, reviewer_a, reviewer_b, decisions):
    if reviewer_a or reviewer_b or decisions:
        if not reviewer_a or not reviewer_b:
            raise ValueError('Provide both original reviewer exports together (--reviewer-a and --reviewer-b)')
        for path, expected in ((reviewer_a, reviewers[0]), (reviewer_b, reviewers[1])):
            doc = read_json(path)
            _validate_review_doc(doc, pack['pack_id'], proof['pack_sha256'], expected_reviewer=expected['reviewer_id'])
            if sha256_file(path) != expected['sha256']:
                raise ValueError('Provided original review files do not match the recorded provenance (hash mismatch)')
            if canonical_digest(doc) != expected['content_sha256']:
                raise ValueError('Provided original review files do not match the recorded provenance (content mismatch)')
        if decisions:
            if not _valid_sha(proof.get('decisions_sha256')):
                raise ValueError('No adjudication export is recorded for this pack')
            doc = read_json(decisions)
            if sha256_file(decisions) != proof['decisions_sha256'] or canonical_digest(doc) != proof.get('decisions_content_sha256'):
                raise ValueError('Adjudication file does not match the recorded provenance')
        elif proof.get('decisions') is not None or proof.get('adjudicated_qids'):
            raise ValueError('Adjudication export required to verify disputed labels')


def require_review(pack, reviewer_a=None, reviewer_b=None, decisions=None):
    items = validate_pack(pack, labeled=True)
    proof = pack.get('review', {})
    if not isinstance(proof, dict):
        raise ValueError('Missing review record')
    reviewers = proof.get('reviewers', [])
    if (proof.get('schema') != 'blind-adjudication-2' or proof.get('pack_id') != pack['pack_id']
            or not _valid_sha(proof.get('pack_sha256')) or proof.get('n') != len(items)
            or not isinstance(reviewers, list) or len(reviewers) != 2
            or any(not isinstance(r, dict) or not isinstance(r.get('reviewer_id'), str)
                   or not REVIEWER.fullmatch(r['reviewer_id']) or not _valid_sha(r.get('sha256'))
                   or not _valid_sha(r.get('content_sha256')) or not isinstance(r.get('export'), dict)
                   for r in reviewers)
            or len({r['reviewer_id'].casefold() for r in reviewers}) != 2
            or len({r['sha256'] for r in reviewers}) != 2
            or len({r['content_sha256'] for r in reviewers}) != 2
            or proof.get('originals_sha256') != [r['sha256'] for r in reviewers]
            or proof.get('items_sha256') != digest(json.dumps(pack['items'], sort_keys=True))):
        raise ValueError('Expected intact output from a two-reviewer merge with recorded original exports')
    # Validate the embedded original exports and rebuild the merge from scratch.
    docs = []
    for r in reviewers:
        rid, rows = _validate_review_doc(r['export'], pack['pack_id'], proof['pack_sha256'], expected_reviewer=r['reviewer_id'])
        if rows.keys() != items.keys():
            raise ValueError('Recorded reviewer export does not match the frozen pack qids')
        if canonical_digest(r['export']) != r['content_sha256']:
            raise ValueError('Recorded reviewer export content hash mismatch')
        docs.append((rid, rows))
    meta = [{k: r[k] for k in ('reviewer_id', 'sha256', 'content_sha256')} for r in reviewers]
    report, rows_a, rows_b = _report_from_docs(items, reviewers[0]['export'], reviewers[1]['export'], meta)
    report['pack_id'], report['pack_sha256'] = pack['pack_id'], proof['pack_sha256']
    if (proof.get('agreed') != report['agreed'] or proof.get('agreement') != report['agreement']
            or proof.get('kappa_status') != report['kappa_status'] or proof.get('cohens_kappa') != report['cohens_kappa']):
        raise ValueError('Reviewer agreement does not match the original binary decisions')
    disputed = proof.get('disputed_a')
    if (not isinstance(disputed, dict) or any(type(v) is not bool for v in disputed.values())
            or not disputed.keys() <= items.keys()
            or proof.get('adjudicated_qids') != [q for q in items if q in disputed]):
        raise ValueError('Missing or inconsistent adjudication record')
    for conflict in report['conflicts']:
        qid = conflict['qid']
        if rows_a[qid]['gold_strict_pass'] != disputed.get(qid):
            raise ValueError('Recorded disputed labels do not match reviewer A export')
        if rows_b[qid]['gold_strict_pass'] == rows_a[qid]['gold_strict_pass']:
            raise ValueError('Recorded conflict is not a disagreement between the original exports')
    decisions_doc = proof.get('decisions')
    if disputed:
        if (not isinstance(decisions_doc, dict) or not _valid_sha(proof.get('decisions_sha256'))
                or canonical_digest(decisions_doc) != proof.get('decisions_content_sha256')):
            raise ValueError('Missing or inconsistent adjudication record')
        resolved = index_by_qid(decisions_doc.get('conflicts'))
        if resolved.keys() != index_by_qid(report['conflicts']).keys():
            raise ValueError('Adjudication record does not resolve exactly the disputed qids')
        for conflict in report['conflicts']:
            row = resolved[conflict['qid']]
            if type(row.get('decision')) is not bool or not isinstance(row.get('reason'), str) or not row['reason'].strip():
                raise ValueError(f'{conflict["qid"]}: explicit decision and non-empty adjudication reason required')
            conflict.update(decision=row['decision'], reason=row['reason'])
        if decisions_doc != report:
            raise ValueError('Adjudication record does not match the original reviewer exports')
    elif decisions_doc is not None:
        if (not _valid_sha(proof.get('decisions_sha256')) or canonical_digest(decisions_doc) != proof.get('decisions_content_sha256')
                or decisions_doc != report):
            raise ValueError('Adjudication record does not match the original reviewer exports')
    _check_external_originals(pack, proof, reviewers, reviewer_a, reviewer_b, decisions)
    resolved = index_by_qid(decisions_doc.get('conflicts')) if isinstance(decisions_doc, dict) else {}
    for qid, row in items.items():
        la, lb = rows_a[qid]['gold_strict_pass'], rows_b[qid]['gold_strict_pass']
        notes = [f"{k}: {v[qid]['note']}" for k, v in (('A', rows_a), ('B', rows_b)) if v[qid]['note'].strip()]
        if qid in disputed:
            decision = resolved[qid]['decision']
            if row['gold_strict_pass'] != decision:
                raise ValueError(f'{qid}: final label does not match the adjudicated decision')
            notes.append('裁决依据 ' + resolved[qid]['reason'].strip())
        elif la != lb or row['gold_strict_pass'] != la:
            raise ValueError(f'{qid}: final label does not match the original reviewer exports')
        if row['note'] != '\n'.join(notes):
            raise ValueError(f'{qid}: merged notes do not match the original reviewer exports')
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
                or not valid_usage(rec.get('usage'))):
            raise ValueError(f'{row["qid"]}: replay or answer receipt mismatch')
    version = manifest.get('review_rules_version', 1)
    for name, expected in [('blind_review.html', page(pack, sha, version=version)),
                           ('blind_review_worksheet.md', worksheet(pack, version=version))]:
        if (folder / name).read_text(encoding='utf-8') != expected:
            raise ValueError(f'{name}: stale or modified reviewer material')
    rows = pack['items']
    return {'pack_id': pack['pack_id'], 'sha256': sha, 'answer_model': model, 'unlabeled': len(rows),
            'types': dict(Counter(r['question_type'] for r in rows)),
            'distinct_answers': len({r['model_answer'] for r in rows})}


def cmd_assemble(a):
    if not getattr(a, 'reviewer_a', None) or not getattr(a, 'reviewer_b', None):
        raise ValueError('Original reviewer exports are required: pass --reviewer-a and --reviewer-b to assemble')
    pack = read_json(a.labeled)
    require_review(pack, reviewer_a=a.reviewer_a, reviewer_b=a.reviewer_b, decisions=getattr(a, 'decisions', None))
    rebuilt = merged_review(a)
    if pack != rebuilt:
        raise ValueError('Merged labels do not match the provided original review files')
    frozen = audit_bundle(Path(a.pack))
    if frozen['sha256'] != pack['review']['pack_sha256'] or frozen['pack_id'] != pack['pack_id']:
        raise ValueError('Labels belong to a different batch')
    pack['answer_model'] = frozen['answer_model']
    if not re.fullmatch(r'blind_human_two_reviewers(?:_[0-9]{8})?', a.label_origin):
        raise ValueError('Record actual independent human reviews with blind_human_two_reviewers[_YYYYMMDD]')
    pack['label_origin'] = a.label_origin
    write_new(a.out, pack)
    pos = sum(i['gold_strict_pass'] for i in pack['items'])
    print(f'pack={a.out} n={len(pack["items"])} pass={pos} fail={len(pack["items"])-pos} sha256={sha256_file(a.out)}')
