"""Shared public dataset and retrieval coverage checks for audit and sampling."""
import json
from pathlib import Path

BENCH = Path(__file__).resolve().parents[1] / 'mem-bench'
SUITES = ('dev/main_suite.json', 'audit/cross_subject_audit.json',
          'migrations/unit_1.json', 'migrations/unit_2.json', 'migrations/unit_3.json', 'migrations/unit_4.json')
RETRIEVAL_SUFFIX = '__02_retrievals.jsonl'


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


def load_suites():
    suites = {rel: read_json(BENCH / 'datasets' / rel) for rel in SUITES}
    qids = [q['qid'] for suite in suites.values() for q in suite['questions']]
    if len({suite['suite_id'] for suite in suites.values()}) != len(SUITES):
        raise ValueError('Duplicate public suite ID')
    if len(qids) != 50 or len(set(qids)) != len(qids):
        raise ValueError('Expected 50 distinct public question IDs')
    return suites


def read_jsonl(path):
    rows = []
    with path.open(encoding='utf-8') as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line, object_pairs_hook=_unique_fields, parse_constant=_invalid_number)
            except ValueError as exc:
                raise ValueError(f'{path.name}:{line_no}: invalid JSON') from exc
            if not isinstance(row, dict):
                raise ValueError(f'{path.name}:{line_no}: expected a JSON object')
            rows.append(row)
    return rows


def retrieval_failed(row):
    # Successful harness rows omit the field, including a valid empty retrieval.
    return 'failure_type' in row and row['failure_type'] not in (None, 'none')


def read_retrievals(run_dir, suites):
    """Require one record per planned qid in its own suite, independent of row order."""
    expected = {suite['suite_id'] + RETRIEVAL_SUFFIX: suite for suite in suites.values()}
    actual = {p.name for p in run_dir.glob('*' + RETRIEVAL_SUFFIX)}
    if actual != expected.keys():
        raise ValueError(f'wrong retrieval files: missing={sorted(expected.keys() - actual)}, '
                         f'unexpected={sorted(actual - expected.keys())}')
    result = {}
    for name, suite in expected.items():
        rows = read_jsonl(run_dir / name)
        planned = {q['qid'] for q in suite['questions']}
        qids = [row.get('qid') for row in rows]
        if (len(qids) != len(planned) or not all(isinstance(qid, str) for qid in qids)
                or set(qids) != planned):
            raise ValueError(f'{name}: missing, duplicate or foreign qid')
        if any(not isinstance(row.get('chunks'), list) for row in rows):
            raise ValueError(f'{name}: expected a list of chunks for every retrieval')
        result[run_dir / name] = rows
    return result
