"""Original M1-M4 comparison, using the maintained anchors and isolated worker."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

if __package__:
    from .mutation_v26 import MUT, ROOT, _trial, compare_outcomes
else:
    from mutation_v26 import MUT, ROOT, _trial, compare_outcomes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', type=Path)
    args = parser.parse_args()
    if args.json and args.json.exists():
        parser.error('Choose a new output file')
    legacy = ['tests.fixtures_v021.test_acceptance_fixtures'] + sorted(
        'tests.' + p.stem for p in (ROOT / 'tests').glob('test_v*.py')
        if 2 <= int(p.stem.split('_')[1][1:]) <= 23)
    suites = {'legacy': legacy, 'v24': ['tests.test_v24_dual_impl', 'tests.test_v24_core_fixes']}
    results = []
    try:
        baseline = {k: _trial(mods) for k, mods in suites.items()}
        for clean in baseline.values():
            compare_outcomes(clean, clean)
        for mid in ('M1', 'M2', 'M3', 'M4'):
            row = {'mutation': mid + ' ' + MUT[mid][0]}
            for name, mods in suites.items():
                stats = compare_outcomes(baseline[name], _trial(mods, mid))
                row.update({name + '_' + key: value for key, value in stats.items()})
            row['killed'] = row['v24_killed']
            print(mid, 'KILLED' if row['killed'] else 'SURVIVED', flush=True)
            results.append(row)
        if args.json:
            with args.json.open('x', encoding='utf-8') as out:
                json.dump(results, out, indent=2)
        return 0 if all(r['killed'] for r in results) else 1
    except (OSError, ValueError, SyntaxError, subprocess.TimeoutExpired) as exc:
        print(f'[INVALID] {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
