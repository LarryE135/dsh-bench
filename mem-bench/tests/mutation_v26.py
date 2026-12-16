"""Offline mutation checks, each in a fresh disposable copy of this source tree.

python -X utf8 tests/mutation_v26.py fast M4 I06 --json result.json
Use full instead of fast for unittest discovery. Only assertions on a green
baseline count as detection. Error-only runs are not assertion evidence.
"""

from __future__ import annotations

import json
import os
import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV = {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "https_proxy", "pythonpath")
       and not k.upper().startswith(("MEMBENCH_", "MEM_BENCH_"))}
S, E, B, M = "scoring/metrics_abcde.py", "scoring/eligibility.py", "scoring/bootstrap.py", "scoring/multi_run.py"
SP, X, DU, CT = "scoring/strict_pass.py", "scoring/exact.py", "scoring/dual_impl.py", "harness/context_tap.py"
GEN, MAN, AUD = "datasets/generate_sealed_blueprint.py", "scoring/sealed_manifest.py", "harness/dataset_audit.py"
PL, INT, CLI = "harness/pipeline.py", "harness/integrity.py", "cli.py"
# v0.2.3 merge: integration mutants (pipeline / integrity / CLI) run these modules in ``fast`` mode
INTEG = ["tests.test_v27_v023_integration", "tests.test_v26_fix3_exec.TestR08Sealed",
         "tests.test_v8_live_readiness.TestV8LiveReadiness.test_10_judge_retry_lenient_and_forbids_recommend"]

MUT = {
    # ---- v0.2.1 audit M1–M4 -----------------------------------------------------------------
    "M1": ("harmonic->arithmetic (C grounded)", S,
           "val = (2 * fsr * ric / (fsr + ric)) if (fsr + ric) > 0 else Fraction(0)", "val = (fsr + ric) / 2"),
    "M2": ("P25 ceil(0.25k) -> max(1,int(0.25k))", S,
           "idx_1based = (k + 3) // 4  # ceil(k/4), integer-exact", "idx_1based = max(1, k // 4)"),
    "M3": ("token start-in -> full containment", S,
           "if s <= tok.start_char < e:", "if s <= tok.start_char and tok.end_char <= e:"),
    "M4": ("CI 250th -> 251st", B, "observations[low - 1]", "observations[min(low, len(observations)-1)]"),
    # ---- v0.2.2 review N01–N20 (same semantic change, v0.2.3 anchors) -------------------------
    "N01": ("eligibility point threshold < -> <=", E,
            "        elif to_exact(val) < thr:\n            point_failures.append(f\"below_threshold:{metric}\")",
            "        elif to_exact(val) <= thr:\n            point_failures.append(f\"below_threshold:{metric}\")"),
    "N02": ("CI straddle (min) lo<thr<=hi -> lo<=thr<=hi", E, "if lo < thr <= hi:", "if lo <= thr <= hi:"),
    "N03": ("CI straddle (max) lo<=thr<hi -> lo<thr<hi", E, "if lo <= thr < hi:", "if lo < thr < hi:"),
    "N04": ("bootstrap high rank 9750 -> 9751", B, "observations[high - 1]", "observations[min(high, len(observations)-1)]"),
    "N05": ("public rounding HALF_UP -> HALF_EVEN", X,
            "    n = math.floor(abs(q) + Fraction(1, 2))", "    n = round(abs(q))"),
    "N06": ("P25 nearest-rank -> linear interpolation", S,
            "    idx_1based = (k + 3) // 4  # ceil(k/4), integer-exact\n    return sorted_vals[idx_1based - 1]",
            "    pos = Fraction(k - 1, 4)\n    lo = int(pos)\n    hi = min(lo + 1, k - 1)\n"
            "    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)"),
    "N07": ("eligibility order swap ③<->④", E,
            "    if inp.dispute_or_suspected_major_error_pending or audit_pending:\n        return EligibilityVerdict(report_type, QualificationStatus.PENDING_REVIEW_DISPUTE, False, False, triggers)\n\n    if prereq_failed:\n        return EligibilityVerdict(report_type, QualificationStatus.DISPLAY_ONLY, False, False, triggers)",
            "    if prereq_failed:\n        return EligibilityVerdict(report_type, QualificationStatus.DISPLAY_ONLY, False, False, triggers)\n\n    if inp.dispute_or_suspected_major_error_pending or audit_pending:\n        return EligibilityVerdict(report_type, QualificationStatus.PENDING_REVIEW_DISPUTE, False, False, triggers)"),
    "N08": ("missing CI key silently skipped", E,
            "            stat_pending_reasons.append(f\"ci_missing:{metric}\")\n            continue", "            continue"),
    "N09": ("stratum weight sum check removed", S, "    if abs(total_w - 1) > Fraction(1, 10 ** 9):", "    if False:"),
    "N10": ("undeterminable chain counted as complete (1)", S,
            "            undeterminable += 1  # 完整链 不可判: neither 1 nor 0",
            "            undeterminable += 1; chain_samples.append((chain.stratum_id, chain.fact_group_id, Fraction(1)))"),
    "N11": ("infra failure kept in planned_count", S,
            "        if verdict.infra_failure:\n            infra += 1\n            continue\n        planned_count += 1",
            "        if verdict.infra_failure:\n            infra += 1\n        planned_count += 1"),
    "N12": ("confirmed_fabrication strict-pass guard removed", SP,
            "    if sample.confirmed_fabrication:\n        return StrictPassVerdict(", "    if False:\n        return StrictPassVerdict("),
    "N13": ("required-group filter dropped in B numerator", S,
            "sup_toks = count_dedup_supporting_tokens(toks, s.support_spans, req_set)",
            "sup_toks = count_dedup_supporting_tokens(toks, s.support_spans, None)"),
    "N14": ("fabrication cap > -> >=", E,
            "        elif to_exact(val) > thr:\n            point_failures.append(f\"above_threshold:{metric}\")",
            "        elif to_exact(val) >= thr:\n            point_failures.append(f\"above_threshold:{metric}\")"),
    "N15": ("audit_fields_from_results ignores migration-unit C", M,
            "    cs = (res_c,) + tuple(extra_c)", "    cs = (res_c,)"),
    "N16": ("multi-run total ignores rerun_required", M,
            "if (required_complete and rerun_required is False) else None", "if required_complete else None"),
    "N17": ("CI scale check removed", E,
            "    if lo < 0 or hi > scale:\n        return f\"ci_scale_mismatch:{metric}\"",
            "    if False:\n        return f\"ci_scale_mismatch:{metric}\""),
    "N18": ("audit-missing routed to ④ instead of ③", E,
            "            triggers.append(f\"audit_missing:{name}={cnt}\")\n            audit_pending = True",
            "            triggers.append(f\"audit_missing:{name}={cnt}\")\n            audit_pending = False"),
    "N19": ("D effect floor >= -> >", S,
            "Fraction(strict_pass_count, planned_count) < floor_exact", "Fraction(strict_pass_count, planned_count) <= floor_exact"),
    "N20": ("total weights C .30->.25, D .10->.15", S,
            "w = (Fraction(1, 4), Fraction(1, 4), Fraction(3, 10), Fraction(1, 10), Fraction(1, 10))",
            "w = (Fraction(1, 4), Fraction(1, 4), Fraction(1, 4), Fraction(3, 20), Fraction(1, 10))"),
    # ---- v0.2.3 fix3-core ---------------------------------------------------------------------
    "X01": ("multi-run mean back to binary float", M,
            "    return ExactScore(sum((to_exact(v) for v in values), Fraction(0)) / len(values))",
            "    return sum(float(v) for v in values) / len(values)"),
    "X02": ("A formula in binary float", S,
            "score = ExactScore(100 * (Fraction(3, 5) * cp_consistency.exact + Fraction(2, 5) * full_chain_rate.exact))",
            "score = 100.0 * (0.60 * float(cp_consistency) + 0.40 * float(full_chain_rate))"),
    "X03": ("public rounding on float repr instead of exact value", S,
            "    return Decimal(round_half_up_1dp(to_exact(val)))",
            "    return Decimal(repr(float(val))).quantize(Decimal(\"0.1\"), rounding=ROUND_HALF_UP)"),
    "X04": ("negative zero published as -0.0", X, "    if n == 0:\n        neg = False", "    if False:\n        neg = False"),
    "X05": ("CI-excludes-point check removed", E,
            "        if not (lo - tol <= p <= hi + tol):\n            return f\"ci_excludes_point_estimate:{metric}\"",
            "        if False:\n            return f\"ci_excludes_point_estimate:{metric}\""),
    "X06": ("CI inconsistency routed to ⑤ instead of ③", E,
            "    if ci_conflicts:\n        audit_pending = True", "    if ci_conflicts:\n        stat_pending_reasons.extend(ci_conflicts)"),
    "X07": ("judge parse failures do not block", E,
            "        triggers.append(f\"judge_parse_failures={jpf} (verdicts not adjudicated)\")\n        audit_pending = True",
            "        triggers.append(f\"judge_parse_failures={jpf} (verdicts not adjudicated)\")\n        audit_pending = False"),
    "X08": ("unknown infra count still yields total", M,
            "if (required_complete and rerun_required is False) else None",
            "if (required_complete and rerun_required is not True) else None"),
    "X09": ("D not marked 设施故障需重跑 under infra", M, "    if rerun_required is True:\n        # v0.2.3", "    if False:\n        # v0.2.3"),
    "X10": ("partial without required info scores 1 again", S,
            "                package_errors += 1\n                ok = False", "                package_errors += 1\n                ok = True"),
    "X11": ("effect floor snapped with limit_denominator(1e6)", S,
            "        return Fraction(d)\n    return to_exact(effect_floor)",
            "        return Fraction(effect_floor).limit_denominator(10 ** 6)\n    return to_exact(effect_floor)"),
    "X12": ("B whole-chunk support fallback reintroduced", CT,
            "SupportSpan(start + lo, start + hi, eg,", "SupportSpan(start, start + len(visible), eg,"),
    "X13": ("content_key dedupe removed (kernel)", S,
            "if unit in seen_units or (ckey is not None and ckey in seen_content):", "if unit in seen_units:"),
    "X14": ("budget ignored in context tap", CT,
            "    budget = DEFAULT_MEMORY_BUDGET_TOKENS if budget_tokens is None else int(budget_tokens)",
            "    budget = 10 ** 9"),
    "X15": ("budget ignored in kernel", S, "                if s.budget_tokens is not None:", "                if False:"),
    "X16": ("harness unit id not assigned per fragment", CT, 'support_unit_id=f"{eg}#{k}"', 'support_unit_id=None'),
    "X17": ("session ids leak group/kind again", GEN,
            "            sess[\"id\"] = f\"s_{der.hexid(f'sess|{block}|{sess['k']}')}\"",
            "            sess[\"id\"] = f\"ss_{sess['k']:03d}_noise\""),
    "X18": ("constant evidence gap", GEN,
            "        g[\"q_cut\"] = last + der.num(f\"gap|{block}|{g['fg']}\", *gap_range)",
            "        g[\"q_cut\"] = last + gap_range[0]"),
    "X19": ("no interleaving (bag not shuffled)", GEN, "    rng.shuffle(bag)\n", "    pass\n"),
    "X20": ("secret length floor 32 -> 16 bytes", MAN, "    if len(raw) < 32:", "    if len(raw) < 16:"),
    "X21": ("manifest signature not checked", MAN,
            "    if not isinstance(sig, str) or not hmac.compare_digest(sig, expect):", "    if not isinstance(sig, str):"),
    "X22": ("formal gate ignores sealed flag", MAN, "    if suite.get(\"sealed\") is not True:", "    if False:"),
    "X23": ("window audit answerable-only again", AUD, "if all(r.turn_index in recent for r in records):",
            'if qt == "answerable" and all(r.turn_index in recent for r in records):'),
    "X24": ("template families: near-duplicate link removed", AUD,
            "                            if x[:2] == y[:2] and difflib.SequenceMatcher(None, x, y).ratio() >= ratio:",
            "                            if False:"),
    "X25": ("audit_fields: missing counter treated as 0", M,
            "        if v is None or isinstance(v, bool) or not isinstance(v, int) or v < 0:\n            return None",
            "        if v is None or isinstance(v, bool) or not isinstance(v, int) or v < 0:\n            return 0"),
    "X26": ("dual: CI/point consistency removed", DU,
            "            if 0 <= p <= _SCALE[k] and (p < lo - eps or p > hi + eps or (_SCALE[k] == 100 and hi <= 1 < p)):",
            "            if False:"),
    "X27": ("dual: infra ignored for D", DU, "    if infra is not None and infra > 0:\n        dv = None", "    pass"),
    "X28": ("dual: partial rit=0 counted 1", DU,
            'ok = rit > 0 and ric == rit and int(_g(s, "supported_claims", 0)) > 0',
            'ok = (rit == 0 or ric == rit) and int(_g(s, "supported_claims", 0)) > 0'),
    # ---- v0.2.3 merge: S-07 / S-18 / S-12 (fix3-core 8da0c83) -----------------------------------
    "X29": ("S-07 per-sub-item table ignored (first table for all)", S,
            "        return stratum_weights[subitem]  # type: ignore[return-value]",
            "        return next(iter(stratum_weights.values()))  # type: ignore[return-value]"),
    "X30": ("S-07 missing sub-item table silently equal-weighted", S,
            "            raise ValueError(f\"no pre-registered stratum weights for sub-item {subitem!r}\")",
            "            return None"),
    "X31": ("S-07 C boundary aggregated with C_grounded table", S,
            "subitem_weights(stratum_weights, \"C_boundary\")", "subitem_weights(stratum_weights, \"C_grounded\")"),
    "X32": ("S-07 dual: per-sub-item table ignored", DU,
            "            raise ValueError(f\"no weights for {name}\")\n        return weights[name]",
            "            raise ValueError(f\"no weights for {name}\")\n        return vals[0]"),
    "X33": ("S-18 extraneous-claim flag ignored in C partial", S,
            "                    and not s.has_extraneous_unsupported_or_conflicting_claim\n", ""),
    "X34": ("S-18 dual: extraneous-claim flag ignored", DU,
            " \\\n                    and not _g(s, \"has_extraneous_unsupported_or_conflicting_claim\", False)", ""),
    "X35": ("S-12 disclosure judged clean when protocol not isolated", E,
            "    if system_disclosed_private_memory:", "    if protocol_isolated_inputs and system_disclosed_private_memory:"),
    "X36": ("S-12 path-unclear count does not block", E,
            "        triggers.append(f\"cross_entity_path_unclear={pu!r}\")\n        audit_pending = True",
            "        triggers.append(f\"cross_entity_path_unclear={pu!r}\")\n        pass"),
    "X37": ("S-12 dual: path-unclear ignored", DU,
            "    if pu is not None and (not cnt(pu) or pu > 0):", "    if False:"),
    # ---- v0.2.3 merge: pipeline / integrity integration ------------------------------------------
    "I01": ("budget_tokens dropped at harness-side B re-derivation", PL,
            'budget_tokens=self.budget_tokens, recent_turn_ids=r["recent_turn_ids"]',
            'recent_turn_ids=r["recent_turn_ids"]', INTEG),
    "I02": ("budget_tokens dropped at live retrieve site", PL,
            "                        budget_tokens=self.budget_tokens,\n", "", INTEG),
    "I03": ("judge_parse_failures not passed to EligibilityInput", PL,
            "                judge_parse_failures=judge_parse_failures,\n", "", INTEG),
    "I04": ("cross_entity_path_unclear not passed to EligibilityInput", PL,
            "                cross_entity_path_unclear=int(getattr(self, \"_path_unclear_count\", 0)),\n", "", INTEG),
    "I05": ("bootstrap strata omit the audit suite", PL,
            "planned_strata_groups(main_suite, audit_suite)", "planned_strata_groups(main_suite)", INTEG),
    "I06": ("paraphrase split by '_para' suffix again", "harness/diagnostics.py",
            "sorted(paraphrase_qids(suite))", "sorted(k for k in questions if k.endswith('_para'))", INTEG),
    "I07": ("formal main-suite gate (core) not called by pipeline", PL,
            "            for r_ in check_formal_main_suite(main_suite, main_suite_file):", "            for r_ in []:", INTEG),
    "I08": ("bundle verifier ignores core manifest verification", INT,
            "    if not ver.ok:\n        reasons = ", "    if False:\n        reasons = ", INTEG),
    "I09": ("bundle verifier skips secret-strength check", INT,
            "        key = check_secret_strength(secret)", "        key = secret.encode(\"utf-8\") * 32", INTEG),
    "I10": ("CLI formal main-suite gate disabled", CLI,
            "        if _ms_reasons:\n            print(", "        if False:\n            print(", INTEG),
}

FAST = ["tests.test_v27_v023_integration.TestDualS12", "tests.test_v24_core_fixes", "tests.test_v24_dual_impl", "tests.test_v24_sealed_data",
        "tests.fixtures_v021.test_acceptance_fixtures", "tests.test_v26_fix3_core_exact",
        "tests.test_v26_fix3_core_b", "tests.test_v26_fix3_core_sealed"]


# Fast checks for repaired anchors and module-specific regressions. Full mode never filters tests.
FOCUSED = {
    'M4': ['tests.test_v24_dual_impl.TestDualProperty.test_bootstrap_ci_ranks_nondegenerate'],
    'N04': ['tests.test_v24_dual_impl.TestDualProperty.test_bootstrap_ci_ranks_nondegenerate'],
    'X12': ['tests.test_v26_fix3_core_b.TestSupportSpans'],
    'X16': ['tests.test_v26_fix3_core_b.TestSupportSpans'],
    'X23': ['tests.test_v26_fix3_core_sealed.TestAuditHandcrafted'],
    'X28': ['tests.test_v26_fix3_core_exact.TestAuditFieldsAndInfra'],
    'I01': ['tests.test_v27_v023_integration.TestBudgetTokensWired'],
    'I02': ['tests.test_v27_v023_integration.TestBudgetTokensWired'],
    'I06': ['tests.test_v27_v023_integration.TestFormalGateAndBootstrap.test_paraphrase_by_flag_not_suffix'],
}
MODULE_AUDIT = ['tests.test_v028_modules.Evidence', 'tests.test_v028_modules.Stability',
                'tests.test_v028_modules.Judges', 'tests.test_v028_modules.Scoring']
MUT.update({
    'A01': ('skip the reader stream for split values', 'harness/probe_evidence.py',
            'if any(c.id_only and c.text for c in chunks):', 'if False:', MODULE_AUDIT),
    'A02': ('ignore expanded instability', 'harness/lab_stability.py',
            'delta = sorted(events - prior[point])', 'delta = []', MODULE_AUDIT),
    'A03': ('pool both wording variants for run spread', 'judges/calibration.py',
            'max(ranges) if len(left) > 1', 'max(left + right) - min(left + right) if len(left) > 1', MODULE_AUDIT),
    'A04': ('credit unsupported partial response', 'tools/recheck_public_results.py',
            'return supported and (kind == "answerable" or uncertain)',
            'return supported if kind == "answerable" else covered and uncertain', MODULE_AUDIT),
    'A05': ('treat missing context as observed', 'harness/diagnostics.py',
            'sample is None or sample.context_log_missing or qid not in questions',
            'sample is None or qid not in questions', MODULE_AUDIT),
})


def _worker(dest, mods):
    # This runs in a fresh interpreter inside a disposable copy, not in the coordinator.
    import unittest
    from harness.module_check import Recorded, _cases
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromNames(mods) if mods else loader.discover('tests')
    ids = [test.id() for test in _cases(suite)]
    if loader.errors or not ids or len(set(ids)) != len(ids):
        raise ValueError('Empty, duplicate or unimportable test selection: ' + '\n'.join(loader.errors))
    result = unittest.TextTestRunner(resultclass=Recorded).run(suite)
    if (result.testsRun != len(ids) or set(result.outcomes) != set(ids) or result.expectedFailures
            or result.unexpectedSuccesses or any(getattr(t, 'test_case', t).id() not in ids for t, _ in result.errors)):
        raise ValueError('Incomplete tests, class/module error or unexpected result')
    dest.write_text(json.dumps(result.outcomes), encoding='utf-8')


def mutate(src, rel, old, new):
    if src.count(old) != 1 or old == new:
        raise ValueError(f'Invalid mutation anchor in {rel}: {old!r}')
    changed = src.replace(old, new)
    compile(changed, rel, 'exec')
    return changed


def _trial(mods, mid=None):
    with tempfile.TemporaryDirectory(prefix='mb-mut-') as td:
        dst = Path(td) / 'src'
        dst.mkdir()
        for name in ('cli.py', 'lab.cmd', 'self-test.cmd', 'docs/LIVE_EVAL_RUNBOOK.md'):
            (dst / name).parent.mkdir(exist_ok=True)
            shutil.copyfile(ROOT / name, dst / name)
        for name in ('adapters', 'datasets', 'examples', 'harness', 'judges', 'scoring', 'spec', 'tests', 'tools', 'deploy'):
            shutil.copytree(ROOT / name, dst / name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        (dst / 'runs').mkdir()
        if mid is not None:
            _, rel, old, new = MUT[mid][:4]
            target = dst / rel
            src = target.read_text(encoding='utf-8')
            changed = mutate(src, rel, old, new)
            target.write_text(changed, encoding='utf-8', newline='\n')
        result = Path(td) / 'outcomes.json'
        env = dict(ENV, PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1', MEMBENCH_HARNESS_KEY_FILE=str(Path(td) / 'key/local'))
        p = subprocess.run([sys.executable, '-X', 'utf8', '-B', '-m', 'tests.mutation_v26', '--worker', str(result), *mods],
                           cwd=dst, capture_output=True, encoding='utf-8', errors='replace', env=env, timeout=900)
        if p.returncode or not result.is_file():
            raise ValueError(f'{mid or "baseline"}: worker error {p.returncode}: {p.stderr[-1500:]}')
        return json.loads(result.read_bytes())


def compare_outcomes(baseline, observed):
    if not baseline or 'pass' not in baseline.values() or set(baseline.values()) - {'pass', 'skip'}:
        raise ValueError('The unmodified baseline must pass first')
    if (baseline.keys() != observed.keys() or set(observed.values()) - {'pass', 'skip', 'fail', 'error'}
            or any((baseline[k] == 'skip') != (observed[k] == 'skip') for k in baseline)):
        raise ValueError('Test selection or skips changed; cannot credit the mutation')
    failures = sorted(k for k, v in observed.items() if v == 'fail')
    errors = sorted(k for k, v in observed.items() if v == 'error')
    return {'ran': len(observed), 'skipped': list(observed.values()).count('skip'), 'failed': len(failures),
            'failure_ids': failures, 'error_ids': errors, 'killed': bool(failures)}


def main(argv=None):
    parser = argparse.ArgumentParser(description='Run controlled changes on disposable copies; 0 detected, 1 missed, 2 invalid.')
    parser.add_argument('mode', nargs='?', choices=('fast', 'full', 'check'), default='fast')
    parser.add_argument('ids', nargs='*', help='Mutation IDs, e.g. M4 I06 (default: all)')
    parser.add_argument('--json', type=Path, help='New report file; previous results are never mixed in')
    args = parser.parse_args(argv)
    ids = args.ids or list(MUT)
    if len(ids) != len(set(ids)) or set(ids) - MUT.keys():
        parser.error('Unknown or duplicate mutation ID')
    results, baselines = {}, {}
    try:
        if args.mode == 'check':
            if args.json:
                parser.error('check validates anchors only; it does not write a test report')
            for mid in ids:
                _, rel, old, new = MUT[mid][:4]
                mutate((ROOT / rel).read_text(encoding='utf-8'), rel, old, new)
            print(f'[OK] {len(ids)} unique, compilable edits; no tests executed')
            return 0
        if args.json and args.json.exists():
            raise ValueError('Choose a new output file')
        for mid in ids:
            name, rel, _, _, *selection = MUT[mid]
            mods = tuple(FOCUSED.get(mid, selection[0] if selection else FAST)) if args.mode == 'fast' else ()
            if mods not in baselines:
                clean = _trial(mods)
                compare_outcomes(clean, clean)
                baselines[mods] = clean
                print(f'[BASELINE] {len(clean)} tests, {list(clean.values()).count("skip")} skipped', flush=True)
            row = compare_outcomes(baselines[mods], _trial(mods, mid))
            results[mid] = {'mutation': name, 'file': rel, 'mode': args.mode, **row}
            print(f'{mid:4s} {name}: {row["failed"]} failed, {len(row["error_ids"])} errors -> '
                  f'{"KILLED" if row["killed"] else "SURVIVED"}', flush=True)
        if args.json:
            with args.json.open('x', encoding='utf-8') as out:
                json.dump(results, out, ensure_ascii=False, indent=2)
        return 0 if all(r['killed'] for r in results.values()) else 1
    except (OSError, ValueError, SyntaxError, subprocess.TimeoutExpired) as exc:
        print(f'[INVALID] {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    if sys.argv[1:2] == ['--worker']:
        _worker(Path(sys.argv[2]), sys.argv[3:])
    else:
        raise SystemExit(main())
