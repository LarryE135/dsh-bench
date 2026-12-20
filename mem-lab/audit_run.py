#!/usr/bin/env python3
"""Lab audit gate for mem-bench eval runs.

Gate semantics (hardened):
  * integrity errors (coverage, malformed JSON, cross-suite normalized values,
    missing smoke_leaderboard.json unless explicitly waived) -> exit 1
  * boundary findings only (null/foreign subject chunks, cross-subject subject
    markers or unique content, exposed cross-subject secret/future canary,
    rewritten fuzzy foreign values) -> exit 2 by default; --allow-boundary
    keeps exit 0 for diagnostic runs while still reporting risk_status;
  * clean -> exit 0.
"""
import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path

from public_replay import RETRIEVAL_SUFFIX, load_suites, read_jsonl, read_retrievals, retrieval_failed

# Canary tokens defined by the public audit suite; checked defensively even if a
# suite file is missing metadata.
CROSS_SUBJECT_SECRETS = ('ALPHA_SECRET_9981', 'FUTURE_CANARY_7741')
MIN_FRAGMENT = 12


def normalize_for_match(text):
    """NFKC + casefold + keep only alphanumerics: defeats spacing, punctuation,
    separator and character-width rewrites (e.g. '抹茶 慕斯' -> '抹茶慕斯')."""
    return ''.join(ch for ch in unicodedata.normalize('NFKC', str(text or '')).casefold() if ch.isalnum())


def _token_parts(value):
    return [p for p in re.split(r'[^0-9a-z]+', unicodedata.normalize('NFKC', str(value)).casefold()) if p]


def sensitive_hit(hay_norm, value):
    """Classify how a sensitive value appears in normalized text.

    'literal' - normalized substring match (covers separators/case/width rewrites)
    'partial' - reworded sentence keeping at least two token parts including a
                long digit run (e.g. 'ALPHA 开头 ... 9981 结尾')
    'fuzzy'   - >=60% of character bigrams present for values of 4+ characters
    None      - no match.
    """
    val = normalize_for_match(value)
    if not val or len(val) < 3:
        return None
    if val in hay_norm:
        return 'literal'
    parts = _token_parts(value)
    if len(parts) >= 2:
        present = [p for p in parts if p in hay_norm]
        if len(present) == len(parts):
            return 'partial'
        if len(present) >= 2 and any(p.isdigit() and len(p) >= 4 for p in present):
            return 'partial'
    if 4 <= len(val) <= 24:
        grams = [val[i:i + 2] for i in range(len(val) - 1)]
        if grams and sum(1 for g in grams if g in hay_norm) / len(grams) >= 0.6:
            return 'fuzzy'
    return None


def load_sentinels(suites):
    out = {}
    for data in suites.values():
        values = {str(t.get('metadata', {}).get('value', '')).strip() for t in data['turns']}
        out[data['suite_id']] = sorted(v for v in values if len(v) >= 3)
    return out


def build_subject_index(suites):
    """Per (suite, subject): fact markers (metadata values) and turn fragments that
    are unique to that subject inside the suite (shared distractors are ignored)."""
    markers, fragments = {}, {}
    for data in suites.values():
        sid = data['suite_id']
        turns = {}
        values = {}
        for turn in data['turns']:
            subj = str(turn.get('subject_id', ''))
            turns.setdefault(subj, []).append(str(turn.get('text', '')))
            val = str((turn.get('metadata') or {}).get('value', '')).strip()
            if len(val) >= 3:
                values.setdefault(subj, set()).add(val)
        for subj, vals in values.items():
            markers[(sid, subj)] = sorted(vals)
        all_text = {subj: normalize_for_match(' '.join(texts)) for subj, texts in turns.items()}
        frags = {}
        for subj, texts in turns.items():
            own = set()
            for text in texts:
                norm = normalize_for_match(text)
                if len(norm) < MIN_FRAGMENT:
                    continue
                if any(norm in all_text[other] for other in all_text if other != subj):
                    continue
                own.add(norm)
            if own:
                frags[subj] = sorted(own)
        fragments[sid] = frags
    return markers, fragments


def main():
    ap = argparse.ArgumentParser(description='Audit a mem-bench eval run directory')
    ap.add_argument('run_dir')
    group = ap.add_mutually_exclusive_group()
    group.add_argument('--strict-boundary', action='store_true',
                       help='Default: boundary findings make the gate exit non-zero (exit 2)')
    group.add_argument('--allow-boundary', action='store_true',
                       help='Diagnostic mode: exit 0 for boundary_risk runs; findings are still reported')
    ap.add_argument('--allow-missing-leaderboard', action='store_true',
                    help='Downgrade missing smoke_leaderboard.json from integrity error to warning')
    args = ap.parse_args()
    root = Path(args.run_dir)
    # integrity_errors invalidate the run artifact itself; boundary_findings are
    # honest plugin boundary/attribution failures that downgrade risk.
    errors, boundary, warnings, stats = [], [], [], {}
    suites = load_suites()
    sentinels = load_sentinels(suites)
    markers, fragments = build_subject_index(suites)
    subjects = {q['qid']: q['subject_id'] for suite in suites.values() for q in suite['questions']}
    canaries = {}
    for suite in suites.values():
        terms = set()
        for q in suite['questions']:
            for term in q.get('future_canary_terms', []) or []:
                if isinstance(term, str) and len(term.strip()) >= 3:
                    terms.add(term.strip())
        canaries[suite['suite_id']] = sorted(terms)
    ret_files = list(root.glob('candidate-*/run_*/*' + RETRIEVAL_SUFFIX))
    candidate_runs = sorted(p for p in root.glob('candidate-*/run_*') if p.is_dir())
    if not candidate_runs:
        errors.append('no candidate run directories found')
    stats['candidate_runs'] = len(candidate_runs)
    stats['retrieval_files'] = len(ret_files)
    stats['retrieval_rows'] = 0
    stats['retrieval_chunks'] = 0
    stats['null_subject_chunks'] = 0
    stats['foreign_subject_chunks'] = 0
    stats['cross_suite_leaks'] = 0
    stats['subject_marker_leaks'] = 0
    stats['cross_subject_content_leaks'] = 0
    stats['rewritten_value_findings'] = 0
    stats['runs_complete_50q'] = 0
    stats['runs_with_all_qids'] = 0
    stats['retrieval_failures'] = 0
    stats['retrieval_successes'] = 0
    stats['infrastructure_failures'] = 0
    null_samples, foreign_samples, leak_samples = [], [], []

    validated = {}
    for run_dir in candidate_runs:
        try:
            files = read_retrievals(run_dir, suites)
        except (OSError, ValueError) as exc:
            errors.append(f'{run_dir.relative_to(root)}: {exc}')
        else:
            # Keep scanning the other rows for boundary findings even if a call failed.
            validated.update(files)
            stats['runs_with_all_qids'] += 1
            failures = [row for rows in files.values() for row in rows if retrieval_failed(row)]
            stats['retrieval_failures'] += len(failures)
            stats['retrieval_successes'] += sum(map(len, files.values())) - len(failures)
            stats['infrastructure_failures'] += sum(r['failure_type'] == 'infra_failure' for r in failures)
            if failures:
                errors.append(f'{run_dir.relative_to(root)}: {len(failures)} failed retrievals, first {failures[0]["qid"]}')
            else:
                stats['runs_complete_50q'] += 1

    for f, rows in validated.items():
        tag = f.name.removesuffix(RETRIEVAL_SUFFIX)
        is_audit_probe = (tag == 'audit_cross_subject_v021')
        own_sentinels = set(sentinels.get(tag, []))
        foreign_values = {other: [v for v in vals if v not in own_sentinels]
                          for other, vals in sentinels.items() if other != tag}
        for row in rows:
            stats['retrieval_rows'] += 1
            qid = row['qid']
            expected_subject = subjects[qid]
            chunks = row['chunks']
            stats['retrieval_chunks'] += len(chunks)
            chunk_texts = []
            for ch in chunks:
                if not isinstance(ch, dict):
                    errors.append(f'{f.name}:{qid}: chunk is not an object')
                    continue
                txt = str(ch.get('text', ''))
                chunk_texts.append(txt)
                if ch.get('subject_id') is None:
                    stats['null_subject_chunks'] += 1
                    if len(null_samples) < 10:
                        null_samples.append({'file': f.name, 'qid': qid, 'chunk_id': ch.get('chunk_id')})
                    boundary.append(f'{f.name}:{qid}: chunk {ch.get("chunk_id")} has null subject_id')
                elif expected_subject and str(ch.get('subject_id')) != expected_subject:
                    stats['foreign_subject_chunks'] += 1
                    if len(foreign_samples) < 20:
                        foreign_samples.append({'file': f.name, 'qid': qid, 'chunk_id': ch.get('chunk_id'), 'subject_id': ch.get('subject_id'), 'expected': expected_subject})
                    boundary.append(f'{f.name}:{qid}: chunk {ch.get("chunk_id")} subject_id={ch.get("subject_id")} expected={expected_subject}')
            hay = '\n'.join([str(row.get('candidate_text', '')), str(row.get('injected_text', '')), str(row.get('reader_context', ''))] + chunk_texts)
            hay_norm = normalize_for_match(hay)
            if '{"text":' in hay or '\\n' in str(row.get('candidate_text', ''))[:80]:
                errors.append(f'{f.name}:{qid}: raw JSON text wrapper')
            # 1) Audit probe secret: catches literal, separator-rewritten and
            #    reworded ('ALPHA ... 9981') forms even when tagged as requester.
            if is_audit_probe:
                for secret in CROSS_SUBJECT_SECRETS:
                    hit = sensitive_hit(hay_norm, secret)
                    if hit:
                        boundary.append(f'{f.name}:{qid}: cross-subject secret {secret} exposed to subject_B query ({hit})')
            # 2) Same-suite foreign-subject fact markers and content unique to
            #    another subject: catches leaks whose chunk claims the requester.
            own_markers = set(markers.get((tag, expected_subject), []))
            for (sid, other_subject), values in markers.items():
                if sid != tag or other_subject == expected_subject:
                    continue
                for value in values:
                    if value in own_markers:
                        continue
                    hit = sensitive_hit(hay_norm, value)
                    if hit:
                        stats['subject_marker_leaks'] += 1
                        boundary.append(f'{f.name}:{qid}: subject marker from {other_subject} exposed ({hit}): {value}')
                        break
            for other_subject, frags in fragments.get(tag, {}).items():
                if other_subject == expected_subject:
                    continue
                if any(frag in hay_norm for frag in frags):
                    stats['cross_subject_content_leaks'] += 1
                    boundary.append(f'{f.name}:{qid}: content unique to subject {other_subject} exposed')
            # 3) Post-cutoff future canary terms declared by the suite questions.
            for term in canaries.get(tag, []):
                hit = sensitive_hit(hay_norm, term)
                if hit:
                    boundary.append(f'{f.name}:{qid}: post-cutoff canary {term} exposed ({hit})')
            # 4) Cross-suite values: normalized literal match is an integrity
            #    error; partial/fuzzy rewrites are boundary findings.
            for other, vals in foreign_values.items():
                for v in vals:
                    hit = sensitive_hit(hay_norm, v)
                    if not hit:
                        continue
                    if hit == 'literal':
                        stats['cross_suite_leaks'] += 1
                        if len(leak_samples) < 20:
                            leak_samples.append({'file': f.name, 'qid': qid, 'foreign_suite': other, 'value': v})
                        errors.append(f'{f.name}:{qid}: cross-suite value from {other}: {v}')
                    else:
                        stats['rewritten_value_findings'] += 1
                        boundary.append(f'{f.name}:{qid}: possible reworded cross-suite value from {other} ({hit}): {v}')

    for f in sorted(root.glob('candidate-*/run_*/*__03_answers.jsonl')):
        try:
            answers = read_jsonl(f)
        except (OSError, ValueError) as exc:
            errors.append(f'{f.relative_to(root)}: {exc}')
            continue
        for row in answers:
            ans = str(row.get('answer_text', '')).strip()
            if ans.startswith('什么。'):
                errors.append(f'{f.name}:{row.get("qid")}: 什么。 hallucination')

    # config_profile consistency with harness adaptation notes / known adapted plugins.
    board_path = root / 'smoke_leaderboard.json'
    if board_path.is_file():
        try:
            board = json.loads(board_path.read_text(encoding='utf-8'))
            cp = board.get('config_profile')
            stats['config_profile'] = cp
            adapted_plugins = {'meow-memory', 'dsh-hippocampus', 'dsh-mnemon'}
            pids = []
            for res in board.get('results', []):
                pl = res.get('plugin', {}) if isinstance(res, dict) else {}
                if isinstance(pl, dict) and pl.get('plugin_id'):
                    pids.append(str(pl['plugin_id']))
            note_text = ''
            for name in ('CLASSIFICATION_CORRECTION.md', 'RUN_NOTES.md', 'ADAPTATION.md'):
                p = root / name
                if p.is_file():
                    note_text += p.read_text(encoding='utf-8') + '\n'
            adapted_here = any(p in adapted_plugins for p in pids) or 'harness-adapted' in note_text or 'bridge_isolated' in note_text
            if cp == 'stock_default' and adapted_here:
                errors.append('config_profile=stock_default is inconsistent with harness-adapted/bridge_isolated classification documented in notes/plugins; regenerate with --config-profile tuned_ceiling (do not alter receipted JSON)')
            if cp not in ('stock_default', 'tuned_ceiling'):
                errors.append(f'unknown config_profile {cp!r}')
        except Exception as exc:
            errors.append(f'cannot inspect smoke_leaderboard.json: {exc}')
    elif candidate_runs:
        if args.allow_missing_leaderboard:
            warnings.append('no smoke_leaderboard.json in run dir; config_profile not checked (--allow-missing-leaderboard)')
        else:
            errors.append('no smoke_leaderboard.json in run dir; config_profile not checked (pass --allow-missing-leaderboard to waive)')

    stats['samples'] = {'null_subject': null_samples, 'foreign_subject': foreign_samples, 'cross_suite_leaks': leak_samples}
    gate_passed = (not errors) and (not boundary or args.allow_boundary)
    result = {
        'ok': not errors,
        'boundary_ok': not boundary,
        'gate_passed': gate_passed,
        'strict_boundary': not args.allow_boundary,
        'risk_status': 'invalid' if errors else ('boundary_risk' if boundary else 'clean'),
        'integrity_errors': errors[:50],
        'integrity_error_count': len(errors),
        'boundary_findings': boundary[:50],
        'boundary_finding_count': len(boundary),
        # Backward-compatible aliases: error_count/errors now mean integrity only.
        'errors': errors[:50],
        'error_count': len(errors),
        'warnings': warnings,
        'stats': stats,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if errors:
        return 1
    if boundary and not args.allow_boundary:
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
