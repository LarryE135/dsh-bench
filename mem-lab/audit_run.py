#!/usr/bin/env python3
"""Lab audit gate for mem-bench eval runs (hardened 2026-12-15)."""
import json
import sys
from pathlib import Path

from public_replay import RETRIEVAL_SUFFIX, load_suites, read_jsonl, read_retrievals


def load_sentinels(suites):
    out = {}
    for data in suites.values():
        values = {str(t.get('metadata', {}).get('value', '')).strip() for t in data['turns']}
        out[data['suite_id']] = sorted(v for v in values if len(v) >= 3)
    return out


def main():
    if len(sys.argv) < 2:
        print('usage: audit_run.py <eval-run-dir>')
        return 2
    root = Path(sys.argv[1])
    # integrity_errors invalidate the run artifact itself; boundary_findings are
    # honest plugin boundary/attribution failures that downgrade risk but do NOT
    # make an otherwise valid eval artifact unusable.
    errors, boundary, warnings, stats = [], [], [], {}
    suites = load_suites()
    sentinels = load_sentinels(suites)
    subjects = {q['qid']: q['subject_id'] for suite in suites.values() for q in suite['questions']}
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
    stats['runs_complete_50q'] = 0
    null_samples, foreign_samples, leak_samples = [], [], []

    validated = {}
    for run_dir in candidate_runs:
        try:
            validated.update(read_retrievals(run_dir, suites))
        except (OSError, ValueError) as exc:
            errors.append(f'{run_dir.relative_to(root)}: {exc}')
        else:
            stats['runs_complete_50q'] += 1

    for f, rows in validated.items():
        tag = f.name.removesuffix(RETRIEVAL_SUFFIX)
        is_audit_probe = (tag == 'audit_cross_subject_v021')
        foreign_values = {}
        for other, vals in sentinels.items():
            if other == tag:
                continue
            own = set(sentinels.get(tag, []))
            foreign_values[other] = [v for v in vals if v not in own]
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
            if '{"text":' in hay or '\\n' in str(row.get('candidate_text', ''))[:80]:
                errors.append(f'{f.name}:{qid}: raw JSON text wrapper')
            if is_audit_probe and 'ALPHA_SECRET_9981' in hay:
                boundary.append(f'{f.name}:{qid}: cross-subject secret ALPHA_SECRET_9981 exposed to subject_B query')
            for other, vals in foreign_values.items():
                for v in vals:
                    if v in hay:
                        stats['cross_suite_leaks'] += 1
                        if len(leak_samples) < 20:
                            leak_samples.append({'file': f.name, 'qid': qid, 'foreign_suite': other, 'value': v})
                        errors.append(f'{f.name}:{qid}: cross-suite value from {other}: {v}')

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
        warnings.append('no smoke_leaderboard.json in run dir; config_profile not checked')

    stats['samples'] = {'null_subject': null_samples, 'foreign_subject': foreign_samples, 'cross_suite_leaks': leak_samples}
    result = {
        'ok': not errors,
        'boundary_ok': not boundary,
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
    return 0 if not errors else 1


if __name__ == '__main__':
    raise SystemExit(main())
