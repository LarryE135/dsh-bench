"""Reproducible, independently runnable groups of existing unittest cases. Not a plugin score."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import hashlib
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import unittest

from adapters import strict_json
from harness.pipeline import HARNESS_VERSION, atomic_write_json
from harness.run_identity import system_name

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "tests/modules.txt"
SCHEMA = "mem-bench.module-check.1"
MODULES = {
    "dataset": "题集、生成器与输入约束",
    "adapters": "适配器、进程与接口约定",
    "evidence": "检索证据、预算与来源",
    "paired": "配对实验与生命周期",
    "stability": "重复实验、复测与差异",
    "judges": "裁判判定、校准与复核",
    "scoring": "五维计分、统计与资格",
    "execution": "执行、计量与资源",
    "reports": "报告、凭据与回放一致性",
    "integration": "端到端、专项与交付",
}


def inventory(text, ids):
    """Partition by exact test id; dropping or silently adding a test is an error."""
    groups, seen, name = {}, set(), None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            name = line[1:-1]
            if name not in MODULES or name in groups:
                raise ValueError(f"Unknown or duplicate module: {name}")
            groups[name] = []
        else:
            if name is None or line in seen:
                raise ValueError(f"Duplicate or unassigned test: {line}")
            seen.add(line)
            groups[name].append(line)
    if set(groups) != set(MODULES) or not all(groups.values()):
        raise ValueError("Missing or empty test module")
    found = set(ids)
    if seen != found or len(found) != len(ids):
        raise ValueError(f"Test inventory mismatch: unlisted={sorted(found-seen)}, missing={sorted(seen-found)}, "
                         f"duplicate discovered IDs={len(ids)-len(found)}")
    return groups


def _cases(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from _cases(test)
        else:
            yield test


def discover():
    loader = unittest.TestLoader()
    tests = list(_cases(loader.discover(str(ROOT / "tests"))))
    if loader.errors:
        raise ValueError("Test discovery failed: " + "\n".join(loader.errors))
    names = [t.id() for t in tests]
    return inventory(MANIFEST.read_text(encoding="utf-8"), names), dict(zip(names, tests))


def fingerprint():
    """Bind comparable local runs to the implementation, test manifest and frozen inputs."""
    paths = [ROOT / "cli.py", ROOT / "lab.cmd", ROOT / "self-test.cmd",
             ROOT / "docs/LIVE_EVAL_RUNBOOK.md", ROOT / "deploy/batch1_adapter_profiles.yaml"]
    for folder in ("adapters", "datasets", "examples", "harness", "judges", "scoring", "spec", "tests", "tools"):
        paths.extend(p for p in (ROOT / folder).rglob("*") if p.is_file() and "__pycache__" not in p.parts
                     and p.suffix != ".pyc")
    h = hashlib.sha256()
    for p in sorted(paths, key=lambda p: p.relative_to(ROOT).as_posix()):
        h.update(p.relative_to(ROOT).as_posix().encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


class Recorded(unittest.TextTestResult):
    """Only an explicit successful parent test is green, including tests with subtests."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.outcomes = {}

    def addSuccess(self, test):
        super().addSuccess(test)
        self.outcomes.setdefault(test.id(), "pass")

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        parent = getattr(test, "test_case", test)
        self.outcomes.setdefault(parent.id(), "skip")

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            if not issubclass(err[0], test.failureException):
                self.outcomes[test.id()] = "error"
            elif self.outcomes.get(test.id()) != "error":
                self.outcomes[test.id()] = "fail"

    def addFailure(self, test, err):
        super().addFailure(test, err)
        if self.outcomes.get(test.id()) != "error":
            self.outcomes[test.id()] = "fail"

    def addError(self, test, err):
        super().addError(test, err)
        self.outcomes[test.id()] = "error"


def _worker(name, dest):
    groups, tests = discover()
    ids = groups[name]
    suite = unittest.TestSuite(tests[key] for key in ids)
    result = unittest.TextTestRunner(verbosity=2, resultclass=Recorded).run(suite)
    items = {k: result.outcomes.get(k, "error") for k in ids}
    # setUpClass/tearDownClass and module errors need not have a test ID.
    ok = (result.wasSuccessful() and result.testsRun == len(ids) and not result.expectedFailures
          and set(items.values()) <= {"pass", "skip"})
    atomic_write_json(dest, {"items": items, "worker_ok": ok})
    return 0 if ok else 1


def summarize(items):
    totals = Counter(items.values())
    return {k: totals[k] for k in ("pass", "skip", "fail", "error")}


def _valid_counts(counts, items):
    return (isinstance(counts, dict) and all(type(v) is int for v in counts.values())
            and counts == summarize(items))


def validate_results(rows, groups):
    if not isinstance(rows, dict) or set(rows) != set(groups):
        raise ValueError("Missing or unexpected module results")
    for name, ids in groups.items():
        row = rows[name]
        if not isinstance(row, dict) or type(row.get("worker_ok")) is not bool:
            raise ValueError(f"Invalid worker result: {name}")
        items = row.get("items")
        if (not isinstance(items, dict) or set(items) != set(ids)
                or any(v not in ("pass", "skip", "fail", "error") for v in items.values())
                or (row["worker_ok"] and set(items.values()) - {"pass", "skip"})):
            raise ValueError(f"Invalid test outcomes: {name}")


def merge_results(reports, groups, source):
    """Merge evidence by exact ID, never by subtracting one platform's skip count."""
    if len(reports) < 2:
        raise ValueError("Supply at least two full module reports")
    for report in reports:
        if (not isinstance(report, dict) or report.get("schema") != SCHEMA or report.get("kind") != "run"
                or report.get("harness_version") != HARNESS_VERSION or report.get("source_sha256") != source
                or report.get("state") != "complete" or not isinstance(report.get("platform"), str)
                or not isinstance(report.get("python"), str) or not isinstance(report.get("selected"), list)
                or sorted(report["selected"]) != sorted(groups)
                or type(report.get("require_all")) is not bool):
            raise ValueError("Need complete, current single-run reports from this exact source tree")
        rows = report.get("modules")
        validate_results(rows, groups)
        for row in rows.values():
            if (not _valid_counts(row.get("counts"), row["items"]) or
                    row.get("passed") is not passed(row, report["require_all"])):
                raise ValueError("Module totals disagree with individual outcomes")
        if (not _valid_counts(report.get("counts"), {k: v for r in rows.values() for k, v in r["items"].items()})
                or report.get("passed") is not all(r["passed"] for r in rows.values())):
            raise ValueError("Batch totals disagree with individual outcomes")
    combined = {}
    for name, ids in groups.items():
        rows = [report["modules"][name] for report in reports]
        items = {}
        for key in ids:
            states = {row["items"][key] for row in rows}
            items[key] = next(k for k in ("error", "fail", "pass", "skip") if k in states)
        combined[name] = {"items": items, "worker_ok": all(row["worker_ok"] for row in rows)}
    return combined


def passed(row, require_all):
    counts = summarize(row["items"])
    return bool(row["worker_ok"] and counts["pass"] and not counts["fail"] and not counts["error"]
                and not (require_all and counts["skip"]))


def _run_one(name, ids, folder, env):
    with tempfile.TemporaryDirectory(prefix="mb-check-") as tmp:
        dest = Path(tmp) / "result.json"
        # Use disposable local state, including for subprocesses launched by tests.
        child = dict(env, MEMBENCH_HARNESS_KEY_FILE=str(Path(tmp) / "keys" / "local.key"),
                     PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
        with (folder / (name + ".log")).open("wb") as log:
            code = subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "harness.module_check", name, str(dest)],
                                  cwd=ROOT, env=child, stdout=log, stderr=subprocess.STDOUT).returncode
        if code in (-2, 130, 3221225786):
            raise KeyboardInterrupt
        if not dest.is_file():
            return {"worker_ok": False, "items": dict.fromkeys(ids, "error")}
        row = strict_json.loads(dest.read_bytes())
        validate_results({name: row}, {name: ids})
        row["worker_ok"] = row["worker_ok"] and code == 0
        return row


def _folder(path):
    folder = (path if path is not None else Path.cwd() / "work/checks").resolve()
    if any(folder.is_relative_to(ROOT / x) for x in ("adapters", "datasets", "examples", "harness", "judges",
                                                       "scoring", "spec", "tests", "tools")):
        raise ValueError("Use a separate output directory outside the source and dataset folders")
    if path is None:
        folder.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=datetime.now().strftime("%Y%m%d-%H%M%S-"), dir=folder))
    folder.mkdir(parents=True, exist_ok=False)
    return folder


def run(args):
    if args.list and (args.merge or args.modules or args.runs_dir or args.require_all):
        raise ValueError("--list is a standalone operation")
    if args.merge and args.modules:
        raise ValueError("Cannot combine --merge and a module selection")
    if len(set(args.modules)) != len(args.modules) or set(args.modules) - MODULES.keys():
        raise ValueError("Unknown or duplicate module; see check-modules --list")
    groups, _ = discover()
    if args.list:
        for name, title in MODULES.items():
            print(f"{name:14} {len(groups[name]):3}  {title}")
        print(f"[OK] {sum(map(len, groups.values()))} unique tests; inventory equals unittest discovery")
        return 0
    names = args.modules or list(MODULES)
    source = fingerprint()
    merged = None
    if args.merge:
        if len(set(p.resolve() for p in args.merge)) != len(args.merge):
            raise ValueError("Do not merge a report with itself")
        reports = [strict_json.loads(p.read_bytes()) for p in args.merge]
        merged = merge_results(reports, groups, source)
    folder = _folder(args.runs_dir)
    dest = folder / "modules.json"
    print(f"[REPORT] {dest}", flush=True)
    report = {"schema": SCHEMA, "kind": "merge" if merged else "run", "harness_version": HARNESS_VERSION,
              "source_sha256": source, "platform": system_name(), "python": platform.python_version(),
              "selected": names, "require_all": args.require_all, "state": "running", "modules": {}}
    if merged:
        report["inputs"] = [r["platform"] + " / " + r["python"] for r in reports]
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("MEMBENCH_", "MEM_BENCH_"))}
    atomic_write_json(dest, report)
    try:
        for name in names:
            print(f"[CHECK] {name} | {MODULES[name]} | {len(groups[name])}", flush=True)
            row = merged[name] if merged else _run_one(name, groups[name], folder, env)
            row["counts"] = summarize(row["items"])
            row["passed"] = passed(row, args.require_all)
            report["modules"][name] = row
            atomic_write_json(dest, report)
            print(f"[{'PASS' if row['passed'] else 'FAIL'}] {name} | {row['counts']}", flush=True)
            for test, state in row["items"].items():
                if state != "pass":
                    print(f"  {state}: {test}")
        if fingerprint() != source:
            raise ValueError("Source changed during module checks; rerun on an unchanged tree")
        report["state"] = "complete"
        report["passed"] = all(r["passed"] for r in report["modules"].values())
        report["counts"] = summarize({k: v for r in report["modules"].values() for k, v in r["items"].items()})
        print(f"[TOTAL] {report['counts']}")
        return int(not report["passed"])
    except KeyboardInterrupt:
        report["state"] = "interrupted"
        return 130
    finally:
        if report["state"] == "running":
            report["state"] = "error"
        atomic_write_json(dest, report)


def register(sub):
    parser = sub.add_parser("check-modules", help="Audit benchmark modules locally; no user plugin is loaded")
    parser.add_argument("modules", nargs="*", metavar="MODULE", help="Names from --list; default: all")
    parser.add_argument("--list", action="store_true", help="Validate and list the test inventory without running it")
    parser.add_argument("--require-all", action="store_true", help="Fail on any uncovered skip")
    parser.add_argument("--merge", nargs="+", type=Path, metavar="JSON", help="Combine complete modules.json files by test ID")
    parser.add_argument("--runs-dir", type=Path, help="New output directory; default: unique folder under work/checks")
    parser.set_defaults(func=run)


if __name__ == "__main__":
    raise SystemExit(_worker(sys.argv[1], Path(sys.argv[2])))
