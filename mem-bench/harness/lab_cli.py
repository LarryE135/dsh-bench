"""Orchestration for the standalone local lab. Keep scoring and external services opt-in."""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import tempfile
import webbrowser

from adapters.baselines import (FaultSimulationAdapter, FullStateMemoryAdapter,
                                NoMemoryWindowAdapter, StandardRAGAdapter)
from examples.indexed_memory import IndexedMemory
from examples.recent_memory import RecentMemory
from harness.lab_protocol import PROFILES, plan
from harness.lab_report import render_diff, render_lab
from harness.lab_results import (add_target, check_diff, compare, coordinates, finish, load_run, new_report, run_target,
                                 select_problems, verify_source, write_run)
from harness.lab_stability import quality_failed
from harness.pipeline import atomic_write_json
from harness.probe_controls import CarryOverIndex, IntermittentIndex

PRESETS = {"indexed": IndexedMemory, "recent": RecentMemory, "full": FullStateMemoryAdapter,
           "rag": StandardRAGAdapter, "empty": NoMemoryWindowAdapter,
           "leaky": lambda: FaultSimulationAdapter("leaky"),
           "carry": CarryOverIndex, "intermittent": IntermittentIndex}
ROOT = Path(__file__).resolve().parents[1]


def register(sub, adapter_args, resolve):
    lab = sub.add_parser("lab", help="Run paired synthetic diagnostics; no rubric scores")
    lab.add_argument("--profile", choices=PROFILES, default="quick")
    lab.add_argument("--repeat", type=int, default=1, help="Repeat the identical matrix 1..10 times on one instance")
    lab.add_argument("--seed", type=int, default=20261212)
    size = lab.add_mutually_exclusive_group()
    size.add_argument("--cases", type=int, help="First N cases (1..100)")
    size.add_argument("--case", type=int, help="Only this zero-based case (0..9999)")
    lab.add_argument("--budgets", nargs="+", type=int, help="1..8 distinct ascending token limits")
    retry = sub.add_parser("lab-retest", help="Rerun problem pairs and optional passing controls; provide one target")
    retry.add_argument("source", type=Path)
    retry.add_argument("--sentinels", default="0", metavar="N|all",
                       help="Also retest up to N passing coordinates, or all. Default: problems only")
    retry.add_argument("--before-id", help="Select the original plugin in a multi-plugin report")
    retry.add_argument("--allow-different", action="store_true", help="Intentionally switch to a different plugin ID")
    for p in (lab, retry):
        p.add_argument("--preset", action="append", choices=PRESETS, help="Built-in target (repeatable for lab)")
        adapter_args(p)
        p.set_defaults(func=lambda args: run_lab(args, resolve))
    diff = sub.add_parser("lab-diff", help="Compare two complete lab runs or targets")
    diff.add_argument("before", type=Path)
    diff.add_argument("after", type=Path)
    diff.add_argument("--before-id")
    diff.add_argument("--after-id")
    diff.add_argument("--allow-different", action="store_true", help="Explicitly allow a different plugin ID")
    diff.set_defaults(func=run_diff)
    check = sub.add_parser("lab-check", help="Exercise the local lab with clean and controlled failure cases")
    check.set_defaults(func=run_check)
    verify = sub.add_parser("lab-verify", help="Offline lab integrity and verdict check; never starts plugins")
    verify.add_argument("report", type=Path, help="Complete lab.json or its directory")
    verify.add_argument("--source", type=Path, help="Also check the exact retest selection and diff against this source")
    verify.add_argument("--strict", action="store_true", help="Also exit 1 on any non-pass or repeated evidence drift")
    verify.set_defaults(func=run_verify)
    for p in (lab, retry, diff):
        p.add_argument("--runs-dir", type=Path, help="New or empty directory; default: unique folder under work/lab")
        p.add_argument("--open-report", action="store_true", help="Open the local HTML when done")
        p.add_argument("--strict", action="store_true", help="Exit 1 on non-passes/drift (lab) or new issues/lost evidence/drift (diff)")


def _folder(folder, prefix):
    parent = (Path.cwd() / "work" / "lab" if folder is None else folder).resolve()
    if any(parent.is_relative_to(ROOT / sub) for sub in ("datasets", "spec", "examples", "adapters", "harness", "docs", "judges", "scoring", "tests", ".git")):
        raise ValueError("Do not write lab files into dataset, spec or plugin directories")
    if folder is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        parent.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=f"{stamp}-{prefix}-", dir=parent)).resolve()
    folder = parent
    folder.mkdir(parents=True, exist_ok=True)
    if any(folder.iterdir()):
        raise ValueError("Lab output directory is not empty; choose a new one")
    # Atomically claim explicitly shared paths before the first plugin call.
    (folder / ".lab-reserved").touch(exist_ok=False)
    return folder


def _write_text_lf(path, text):
    # Python 3.9 兼容：Path.write_text(newline=...) 从 3.10 才支持。
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _publish(folder, html, auto_open):
    dest = folder / "index.html"
    tmp = dest.with_suffix(".tmp")
    _write_text_lf(tmp, html)
    tmp.replace(dest)
    (folder / ".lab-reserved").unlink(missing_ok=True)
    print(f"[REPORT] {dest}", flush=True)
    if auto_open:
        try:
            if not webbrowser.open(dest.as_uri()):
                print("[WARN] Open the local HTML report manually.")
        except (OSError, webbrowser.Error):
            print("[WARN] Open the local HTML report manually.")


def _workload(args):
    count, defaults = PROFILES[args.profile]
    if args.cases is not None:
        count = args.cases
        if not 1 <= count <= 100:
            raise ValueError("Use --cases 1..100")
    cases = [args.case] if args.case is not None else list(range(count))
    return plan(args.seed, cases, args.budgets or defaults, repeat=args.repeat)


def run_lab(args, resolve):
    custom = args.adapter or args.plugin_subprocess or args.plugin_url
    prior = None
    if args.plugin_url is not None and not args.plugin_url.strip():
        raise ValueError("Empty plugin URL")
    if not args.plugin_subprocess and (args.plugin_path or args.plugin_env or args.plugin_jail != "auto"):
        raise ValueError("--plugin-path, --plugin-env and --plugin-jail require --plugin-subprocess")
    if not args.plugin_url and (args.state_mapping is not None or args.plugin_id != "custom-http-plugin"
                                or args.plugin_version != "0.1.0" or args.plugin_commit != "unpinned"):
        raise ValueError("HTTP metadata and --state-mapping require --plugin-url")
    if any(not value.strip() for value in [*args.adapter, *args.plugin_subprocess, *args.plugin_path,
                                           args.plugin_id, args.plugin_version, args.plugin_commit]):
        raise ValueError("Empty plugin selector, path or metadata")
    keys = [item.partition("=")[0] for item in args.plugin_env]
    if any("=" not in item or not item.partition("=")[0].strip() for item in args.plugin_env) or len(set(keys)) != len(keys):
        raise ValueError("Use unique --plugin-env KEY=VALUE entries")
    if args.cmd == "lab-retest":
        if len(args.preset or []) + len(args.adapter) + len(args.plugin_subprocess) + bool(args.plugin_url) != 1:
            raise ValueError("Retest requires exactly one explicit target; no plugins are loaded from the old report")
        option = args.sentinels
        if option != "all" and not (option.isascii() and option.isdecimal() and len(option) <= 3):
            raise ValueError("Use --sentinels 0..800 or all")
        prior = select_problems(load_run(args.source), args.before_id, option if option == "all" else int(option))
        if prior is None:
            print("[SKIP] No problem or sentinel coordinates selected. No plugins run or artifacts written.")
            return 0
        workload = prior["plan"]
    else:
        workload = _workload(args)
    if args.preset and custom:
        raise ValueError("Use presets OR external plugins, not both")
    presets = args.preset or ([] if custom else ["indexed", "recent", "full"])
    if len(set(presets)) != len(presets):
        raise ValueError("Duplicate lab preset")
    if os.environ.get("MEM_BENCH_STORAGE_DIR") and ({"full", "leaky"}.intersection(presets) or args.adapter):
        raise ValueError("Unset MEM_BENCH_STORAGE_DIR before using these local adapters; reset clears storage")
    folder = _folder(args.runs_dir, "run")
    size = sum(1 for _ in coordinates(workload))
    print(f"[LAB] {size} coordinates x {workload['repeat']} round(s) | {workload['budgets']} tokens | {folder}", flush=True)
    report = new_report(workload)
    if prior:
        scope = prior["coverage"]
        report["source"] = {"content_sha256": prior["content_sha256"], "id": prior["targets"][0]["id"], "coverage": scope}
        n = len(scope["sentinels"])
        print(f"[SCOPE] problems={size-n} sentinels={n} omitted={scope['parent_pairs']-size} parent={scope['parent_pairs']}")
    write_run(folder, report)
    phase = "startup"
    try:
        targets = [(PRESETS[name](), name) for name in presets]
        if custom:
            print("[WARN] Diagnostics reset and write data. Use trusted test instances only.", flush=True)
            targets = [(ad, None) for ad, _ in resolve(args, args._resources)]
        if not targets:
            raise ValueError("No lab target")
        ready = [(ad, add_target(report, ad, name)) for ad, name in targets]
        if prior and not args.allow_different and ready[0][1]["id"] != report["source"]["id"]:
            phase = "different_plugin_id"
            print("[FAIL] Plugin ID changed. Use --allow-different only for an intentional comparison.")
            raise ValueError("Plugin ID mismatch")
        phase = "execute"
        for adapter, target in ready:
            pid = target["id"]

            def progress(n, total):
                if n == 1 or n == total or n % max(1, total // 8) == 0:
                    print(f"  {pid} | {n}/{total} pairs", flush=True)

            run_target(workload, adapter, target, progress)
            write_run(folder, report)
            summary = target["summary"]
            print(f"[RESULT] {pid} | " + " ".join(f"{k}={v}" for k, v in summary.items() if k != "reasons"))
            if target["stability"]:
                print("[STABILITY] " + " ".join(f"{k}={v}" for k, v in target["stability"]["counts"].items()))
            if summary["execution_errors"]:
                item = target["pairs"][-1]
                print(f"[ERROR] round={item['round']} case={item['case']} budget={item['budget']} | {item['error']}")
        finish(report)
    except KeyboardInterrupt:
        finish(report, interrupted=True)
        print("[STOP] Interrupted. Saved completed pairs and available partial evidence separately.")
    except BaseException as exc:
        # SystemExit from an in-process --adapter used to escape this handler,
        # leaving lab.json in state=running and returning the adapter's exit
        # code.  Convert every non-KeyboardInterrupt BaseException into a
        # recorded error so the CLI returns 2 and still publishes a report.
        if isinstance(exc, GeneratorExit):
            raise
        finish(report)
        report["state"] = "error"
        report["error"] = {"phase": phase, "type": type(exc).__name__}
        print(f"[ERROR] Lab {phase}: {type(exc).__name__}. Check selector, metadata and configuration.")
    write_run(folder, report)
    if prior and report["state"] == "complete":
        result = compare(prior, load_run(folder), allow_different=args.allow_different)
        atomic_write_json(folder / "diff.json", result)
        _write_text_lf(folder / "changes.html", render_diff(result))
        print("[RETEST] " + " ".join(f"{k}={v}" for k, v in result["counts"].items()))
    _publish(folder, render_lab(report), args.open_report)
    if report["state"] != "complete":
        return 130 if report["state"] == "interrupted" else 2
    return int(args.strict and any(quality_failed(t) for t in report["targets"]))


def run_check(_args):
    from harness.probe_controls import calibration
    checks = calibration()
    for name, passed in checks.items():
        print(f"[{'PASS' if passed else 'FAIL'}] lab control: {name}")
    return int(not all(checks.values()))


def run_verify(args):
    run = load_run(args.report)
    if args.source is not None:
        original = verify_source(run, load_run(args.source))
        result = compare(original, run, allow_different=True)
        folder = args.report if args.report.is_dir() else args.report.parent
        check_diff(folder / "diff.json", result)
        print(f"[OK] Retest scope and diff match source: {len(run['plan']['selection'])} coordinates x {run['plan']['repeat']} round(s)")
    elif "source" in run:
        if args.strict:
            raise ValueError("Strict retest verification requires --source to verify the parent scope and diff.json")
        print("[NOTE] Use --source to also verify parent, selection and diff.json.")
    print(f"[OK] Recomputed {run['plan']['protocol']} | {len(run['targets'])} target(s) | {run['content_sha256']}")
    for target in run["targets"]:
        s = target["summary"]
        drift = (target["stability"] or {}).get("counts", {}).get("unstable", "not tested")
        print(f"  {target['id']} | unstable={drift} pass={s['pass']} fail={s['fail']} inconclusive={s['inconclusive']}")
    return int(args.strict and any(quality_failed(t) for t in run["targets"]))


def run_diff(args):
    result = compare(load_run(args.before), load_run(args.after), args.before_id, args.after_id, args.allow_different)
    folder = _folder(args.runs_dir, "diff")
    atomic_write_json(folder / "diff.json", result)
    _publish(folder, render_diff(result), args.open_report)
    print("[DIFF] " + " ".join(f"{k}={v}" for k, v in result["counts"].items()))
    return int(args.strict and any(result["counts"][k] for k in ("review", "new_unstable", "expanded_unstable")))
