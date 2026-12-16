#!/usr/bin/env python3
"""Lab audit gate for mem-bench eval runs (hardened 2026-12-15)."""
import json
import re
import sys
from pathlib import Path

# Expected subject per standard dev/migration/audit suite and retrieval row counts.
SUITES = {
    'dev_main_v021_haystack': ('user_alpha', 29),
    'audit_cross_subject_v021': ('subject_B', 1),
    'migration_unit_1': ('mig_user_1', 5),
    'migration_unit_2': ('mig_user_2', 5),
    'migration_unit_3': ('mig_user_3', 5),
    'migration_unit_4': ('mig_user_4', 5),
}


def load_sentinels():
    """Read the same public suites as the benchmark. Reject missing datasets."""
    ds = Path(__file__).resolve().parents[1] / 'mem-bench' / 'datasets'
    files = {
        'dev_main_v021_haystack': ds / 'dev' / 'main_suite.json',
        'migration_unit_1': ds / 'migrations' / 'unit_1.json',
        'migration_unit_2': ds / 'migrations' / 'unit_2.json',
        'migration_unit_3': ds / 'migrations' / 'unit_3.json',
        'migration_unit_4': ds / 'migrations' / 'unit_4.json',
        'audit_cross_subject_v021': ds / 'audit' / 'cross_subject_audit.json',
    }
    out = {}
    for suite, path in files.items():
        data = json.loads(path.read_text(encoding='utf-8'))
        values = {str(t.get('metadata', {}).get('value', '')).strip() for t in data['turns']}
        out[suite] = sorted(v for v in values if len(v) >= 3)
    return out


def suite_tag(filename):
    for tag in SUITES:
        if filename.startswith(tag):
            return tag
    return None


def read_jsonl(path):
    rows = []
    with path.open(encoding='utf-8') as f:
        for line in f:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def main():
    if len(sys.argv) < 2:
        print('usage: audit_run.py <eval-run-dir>')
        return 2
    root = Path(sys.argv[1])
    # integrity_errors invalidate the run artifact itself; boundary_findings are
    # honest plugin boundary/attribution failures that downgrade risk but do NOT
    # make an otherwise valid eval artifact unusable.
    errors, boundary, warnings, stats = [], [], [], {}
    sentinels = load_sentinels()
    ret_files = sorted(root.glob('candidate-*/run_*/*__02_retrievals.jsonl'))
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

    # Per-run coverage: every candidate run must expose all 6 suites and 50 rows.
    for run_dir in candidate_runs:
        covered = {}
        for tag, (_subj, expected_n) in SUITES.items():
            matching = sorted(run_dir.glob(f'{tag}*__02_retrievals.jsonl'))
            if len(matching) != 1:
                errors.append(f'{run_dir.name}: missing/duplicate retrieval file for {tag}')
                continue
            rows = read_jsonl(matching[0])
            covered[tag] = len(rows)
            if len(rows) != expected_n:
                errors.append(f'{run_dir.name}/{tag}: expected {expected_n} retrieval rows, got {len(rows)}')
        if len(covered) == len(SUITES) and sum(covered.values()) == 50:
            stats['runs_complete_50q'] += 1
        else:
            errors.append(f'{run_dir.name}: incomplete retrieval coverage {covered}')

    for f in ret_files:
        tag = suite_tag(f.name)
        expected_subject = SUITES.get(tag, (None,))[0]
        is_audit_probe = (tag == 'audit_cross_subject_v021')
        foreign_values = {}
        for other, vals in sentinels.items():
            if other == tag:
                continue
            own = set(sentinels.get(tag, []))
            foreign_values[other] = [v for v in vals if v not in own]
        for row in read_jsonl(f):
            stats['retrieval_rows'] += 1
            qid = row.get('qid')
            chunks = row.get('chunks') if isinstance(row.get('chunks'), list) else []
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
        for row in read_jsonl(f):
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
