#!/usr/bin/env python3
"""Offline reviews, live replay export and evaluator-controlled judge registration."""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import secrets
from pathlib import Path

from blind_sampling import BENCH, RUNS, export_blind
from blind_review import cmd_assemble, cmd_diff, cmd_merge, read_json, require_review, sha256_file, write_new
from harness.publication import judge_configuration
from judges import calibration_registry as reg
from judges.calibration import FROZEN_KAPPA_GATE_THRESHOLD, compute_cohens_kappa
from judges.llm_judge import HTTPJudgeEngineAdapter, LINKED_JUDGE_PARSER_VERSION, compute_judge_prompts_sha256

DEFAULT = RUNS / 'formal-readiness'


def check_report(pack_path, report, judge_url, reviewer_a=None, reviewer_b=None, decisions=None):
    pack = read_json(pack_path)
    # Verifies the embedded original reviewer exports, their hashes and the
    # reconstructed merge; optional paths re-check the on-disk original files.
    rows = require_review(pack, reviewer_a=reviewer_a, reviewer_b=reviewer_b, decisions=decisions)
    if not re.fullmatch(r'blind_human_two_reviewers(?:_[0-9]{8})?', pack.get('label_origin', '')):
        raise ValueError('Missing independent blind review provenance')
    expected = {
        'pack_id': pack['pack_id'], 'label_origin': pack['label_origin'],
        'calibration_pack_sha256': sha256_file(pack_path),
        'judge_engine': 'HTTPJudgeEngineAdapter', 'judge_parse_mode': 'strict',
        'judge_parser_version': LINKED_JUDGE_PARSER_VERSION,
        'judge_prompts_sha256': compute_judge_prompts_sha256(), 'answer_model': pack['answer_model'],
        'threshold': FROZEN_KAPPA_GATE_THRESHOLD, 'parse_error_count': 0,
        'engine_parse_failures': 0, 'gate_passed': True, 'judge_temperature': 0.0,
    }
    for key, value in expected.items():
        if report.get(key) != value or type(report[key]) is not type(value):
            raise ValueError(f'Report mismatch: {key} must equal {value!r}')
    for reason in report.get('formal_gate_ineligible_reasons', []):
        if reason != 'pack_sha256_not_in_signed_registry' and not reason.startswith('calibration registry file missing: '):
            raise ValueError(f'Unresolved calibration issue: {reason}')
    version = report.get('judge_model_version')
    if (any(not isinstance(report.get(k), str) or not report[k].strip()
            for k in ('judge_model', 'judge_model_version', 'answer_model'))
            or version != report.get('observed_judge_version')):
        raise ValueError('Judge revision missing or inconsistent')
    engine = HTTPJudgeEngineAdapter(judge_url, answer_model=report['answer_model'],
                                    judge_model=report['judge_model'], judge_model_version=version)
    engine.require_supported_fact_links()
    config = judge_configuration(BENCH, engine)
    for k in ('environment_sha256', 'endpoint_sha256'):
        if report.get('judge_' + k) != config[k]:
            raise ValueError(f'Judge {k} differs from the calibration run')
    reviews = report.get('deployment_reviews')
    if not isinstance(reviews, list) or [r.get('qid') for r in reviews] != list(rows):
        raise ValueError('Deployment reviews do not match the calibration pack')
    stages = ('judge_step1', 'judge_step2')
    for review in reviews:
        attempts = review.get('attempts')
        last = attempts[-1] if attempts else {}
        if (last.get('accepted') is not True or last.get('versions') != dict.fromkeys(stages, version)
                or (version == report['judge_model'] and last.get('sources') != dict.fromkeys(stages, 'model_version'))):
            raise ValueError('Missing accepted two-step deployment evidence')
    gold = [r['gold_strict_pass'] for r in rows.values()]
    counts = {'pass': sum(gold), 'fail': len(gold) - sum(gold)}
    if report.get('gold_class_counts') != counts:
        raise ValueError('Report class counts differ from the reviewed pack')
    mismatches = report.get('mismatches')
    if not isinstance(mismatches, list):
        raise ValueError('Report lacks mismatch audit')
    flipped = set()
    for row in mismatches:
        qid = row['qid']
        if (qid in flipped or qid not in rows or row.get('gold') is not rows[qid]['gold_strict_pass']
                or row.get('pred') is not (not row['gold'])):
            raise ValueError('Inconsistent mismatch audit')
        flipped.add(qid)
    stats = compute_cohens_kappa([v ^ (q in flipped) for q, v in zip(rows, gold)], gold)
    cal = report.get('calibration', {})
    kappa = cal.get('cohens_kappa')
    if (cal.get('sample_size') != len(rows) or not stats.passes_calibration_gate
            or type(kappa) not in (int, float) or not FROZEN_KAPPA_GATE_THRESHOLD <= kappa <= 1
            or abs(kappa - stats.cohens_kappa) > 1e-12):
        raise ValueError('Sample size or Cohen kappa differs from the judgment audit or fails the gate')
    return engine


def cmd_registry(a):
    report = read_json(a.report)
    pack = read_json(a.pack)
    if not a.allow_rehearsal:
        check_report(a.pack, report, a.judge_url, reviewer_a=getattr(a, 'reviewer_a', None),
                     reviewer_b=getattr(a, 'reviewer_b', None), decisions=getattr(a, 'decisions', None))
    proof = pack.get('review', {}) if isinstance(pack.get('review'), dict) else {}
    entry = {
        'pack_sha256': sha256_file(a.pack), 'pack_path': str(Path(a.pack).resolve()),
        'label_origin': pack.get('label_origin'), 'formal_eligible': not a.allow_rehearsal,
        'kappa': report['calibration']['cohens_kappa'], 'sample_size': report['calibration']['sample_size'],
        'review_provenance': {
            'schema': proof.get('schema'),
            'originals_embedded': bool(proof.get('reviewers')),
            'reviewers': [{k: r.get(k) for k in ('reviewer_id', 'sha256', 'content_sha256')}
                          for r in proof.get('reviewers', []) if isinstance(r, dict)],
            'decisions_sha256': proof.get('decisions_sha256'),
        },
        **{field: report.get(field) for field in (*reg.JUDGE_ID_FIELDS, 'gold_class_counts',
           'judge_prompts_sha256', 'judge_environment_sha256', 'judge_endpoint_sha256')},
    }
    if not a.allow_rehearsal:
        issue = reg.validate_entry(entry) or reg.validate_formal_registration(
            entry, environment_sha256=entry['judge_environment_sha256'], endpoint_sha256=entry['judge_endpoint_sha256'])
        if issue:
            raise ValueError(issue)
    # A new file avoids altering the bytes covered by a previous signature.
    body = {'registry_version': reg.REGISTRY_VERSION, 'entries': []}
    if a.base_registry:
        body = read_json(a.base_registry)
        if body.get('registry_version') != reg.REGISTRY_VERSION or not isinstance(body.get('entries'), list):
            raise ValueError('Unexpected base registry format')
        if reg.find_entry(body['entries'], entry, entry['judge_prompts_sha256'], entry['pack_sha256']):
            raise ValueError('An entry for this deployment and pack already exists')
    body['entries'].append(entry)
    write_new(a.out, body)
    print(f"registry={a.out} sha256={sha256_file(a.out)} formal_entry={entry['formal_eligible']}")


def cmd_verify(a):
    from cli import _check_calibration_gate
    report = read_json(a.report)
    engine = check_report(a.pack, report, a.judge_url, reviewer_a=getattr(a, 'reviewer_a', None),
                          reviewer_b=getattr(a, 'reviewer_b', None), decisions=getattr(a, 'decisions', None))
    issue = _check_calibration_gate(Path(a.report), engine, Path(a.registry),
                                    frozenset([a.calibration_trust_sha256.lower()]), bind_registry=True)
    if issue:
        raise ValueError(issue)
    print(f'Verified {LINKED_JUDGE_PARSER_VERSION} report, signed registry, evaluator pin and local judge configuration.')


def signing_key(path):
    # The benchmark's Python signer is deliberately limited to development use.
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(path.read_text(encoding='utf-8').strip()))
    return key, key.public_key().public_bytes_raw()


def cmd_keygen(a):
    kd = Path(a.key_dir).expanduser().resolve()
    if kd.is_relative_to(BENCH.parent) or kd.is_relative_to(RUNS):
        raise ValueError('Keep evaluator keys outside benchmark repositories and run outputs')
    kd.mkdir(parents=True, exist_ok=True)
    seed_p = kd / 'evaluator_ed25519.seed'
    if not seed_p.exists():
        with os.fdopen(os.open(seed_p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
            f.write(secrets.token_hex(32) + '\n')
    _, pub = signing_key(seed_p)
    print(f'seed_file={seed_p} (keep private)')
    print(f'pubkey_hex={pub.hex()}')
    print(f'pubkey_sha256={hashlib.sha256(pub).hexdigest()}')


def cmd_sign(a):
    registry = Path(a.registry).resolve()
    key, pub = signing_key(Path(a.key_file).expanduser())
    pin = hashlib.sha256(pub).hexdigest()
    if pin != a.calibration_trust_sha256.lower():
        raise ValueError('Signing key does not match the evaluator pin')
    sigfile, pubfile = Path(str(registry) + '.sig'), registry.with_suffix('.pub')
    if sigfile.exists() or pubfile.exists():
        raise ValueError('Refusing to overwrite existing signature or public key')
    signature = key.sign(registry.read_bytes())
    sigfile.write_text(signature.hex() + '\n', encoding='utf-8')
    pubfile.write_text(pub.hex() + '\n', encoding='utf-8')
    _, error = reg.load_verified_registry(registry, frozenset([pin]))
    if error:
        raise ValueError(error)
    print(f'signed={registry} pubkey_sha256={pin}')


def cmd_export(a):
    from make_blind_labeler import build
    export_blind(a, build)


def cmd_audit(a):
    from blind_review import audit_bundle
    print(audit_bundle(Path(a.pack)))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='cmd', required=True)
    e = sub.add_parser('export-blind', help='Generate live answers through the lab proxy into a fresh batch')
    e.add_argument('--out-dir', required=True)
    e.add_argument('--answer-url', default='http://127.0.0.1:18900')
    e.add_argument('--answer-model', default='deepseek-v4.1-flash')
    e.add_argument('--seed', type=int)
    e.add_argument('--token-file', help='Bearer token file written by local_openai_proxy.mjs (default: runs/openai-proxy-<port>.token)')
    e.set_defaults(func=cmd_export)
    audit = sub.add_parser('audit-blind', help='Recompute replay, evidence and offline pages without a model call')
    audit.add_argument('--pack', default=DEFAULT / 'blind_pack_unlabeled.json')
    audit.set_defaults(func=cmd_audit)
    for command, func in (('diff', cmd_diff), ('merge', cmd_merge)):
        p = sub.add_parser(command)
        p.add_argument('--pack', default=DEFAULT / 'blind_pack_unlabeled.json')
        p.add_argument('--reviewer-a', required=True)
        p.add_argument('--reviewer-b', required=True)
        p.add_argument('--out', required=True)
        if command == 'merge':
            p.add_argument('--decisions', help='Required for any disagreement')
        p.set_defaults(func=func)
    s = sub.add_parser('assemble')
    s.add_argument('--pack', default=DEFAULT / 'blind_pack_unlabeled.json')
    s.add_argument('--labeled', required=True)
    s.add_argument('--reviewer-a', required=True, help='Original reviewer A export (rebuilt and hash-checked)')
    s.add_argument('--reviewer-b', required=True, help='Original reviewer B export (rebuilt and hash-checked)')
    s.add_argument('--decisions', help='Adjudication export required when the reviewers disagreed')
    s.add_argument('--out', required=True)
    s.add_argument('--label-origin', required=True)
    s.set_defaults(func=cmd_assemble)
    for name, func in (('registry', cmd_registry), ('verify', cmd_verify)):
        r = sub.add_parser(name)
        r.add_argument('--pack', required=True)
        r.add_argument('--report', required=True)
        r.add_argument('--judge-url', required=True)
        r.add_argument('--reviewer-a', help='Optional original A export to re-check on-disk hash/provenance')
        r.add_argument('--reviewer-b', help='Optional original B export to re-check on-disk hash/provenance')
        r.add_argument('--decisions', help='Optional adjudication export to re-check on-disk hash/provenance')
        if name == 'registry':
            r.add_argument('--out', required=True)
            r.add_argument('--base-registry')
            r.add_argument('--allow-rehearsal', action='store_true', help='Always mark entry ineligible')
        else:
            r.add_argument('--registry', required=True)
            r.add_argument('--calibration-trust-sha256', required=True)
        r.set_defaults(func=func)
    k = sub.add_parser('keygen')
    k.add_argument('--key-dir', required=True)
    k.set_defaults(func=cmd_keygen)
    g = sub.add_parser('sign')
    g.add_argument('--key-file', required=True)
    g.add_argument('--registry', required=True)
    g.add_argument('--calibration-trust-sha256', required=True)
    g.set_defaults(func=cmd_sign)
    args = ap.parse_args()
    try:
        args.func(args)
    except (ValueError, KeyError, TypeError, OSError, ImportError) as e:
        ap.error(str(e))


if __name__ == '__main__':
    main()
