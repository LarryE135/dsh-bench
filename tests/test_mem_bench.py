"""Exercise the standalone memory CLI without mixing the two projects' imports."""
import json
import os
import re
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1] / "mem-bench"


def test_memory_docs_resolve_from_each_page():
    pages = [*ROOT.glob("*.md"), *(ROOT / "docs").rglob("*.md")]
    assert ROOT / "docs/README.md" in pages
    for page in pages:
        for target in re.findall(r"\]\(([^)#\s]+)", page.read_text(encoding="utf-8")):
            if ":" not in target:
                assert (page.parent / target).is_file(), (page.relative_to(ROOT), target)


@pytest.mark.skipif(sys.version_info < (3, 11), reason="mem-bench requires CPython 3.11+")
def test_memory_benchmark_offline_entrypoints(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("MEMBENCH_", "MEM_BENCH_"))}

    def run(*args):
        subprocess.run([sys.executable, "-X", "utf8", "-B", "cli.py", *args],
                       cwd=ROOT, env=env, check=True, timeout=90)

    run("check-modules", "--list")
    run("lab-check")
    dest = str(tmp_path / "记忆 实验")
    run("lab", "--preset", "indexed", "--case", "0", "--budgets", "64", "--strict", "--runs-dir", dest)
    run("lab-verify", dest, "--strict")


@pytest.mark.skipif(sys.version_info < (3, 11), reason="mem-bench requires CPython 3.11+")
def test_scoring_weight_mutation_n20_is_killed(tmp_path):
    """MT-F1：评分权重回归（总分 C 3/10→1/4、D 1/10→3/20）必须被 mem-bench 自有回归抓住。

    mutation_v26.py 只在临时副本里改 scoring/metrics_abcde.py 并先验证未变异基线全过；
    不修改仓库工作树。根 pytest 仍绿而 mem-bench 自有回归失败，正是审计的缺口，因此这里直接
    运行 mem-bench 自带的变异运行器并断言 KILLED（有断言失败，不是仅运行错误）。
    """
    out = tmp_path / "mutation-n20.json"
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("MEMBENCH_", "MEM_BENCH_"))}
    p = subprocess.run([sys.executable, "-X", "utf8", "-B", "tests/mutation_v26.py", "fast", "N20",
                        "--json", str(out)], cwd=ROOT, env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=600)
    assert p.returncode == 0, (p.stdout[-3000:], p.stderr[-3000:])
    assert "KILLED" in p.stdout and "SURVIVED" not in p.stdout
    data = json.loads(out.read_text(encoding="utf-8"))
    row = data["N20"]
    assert row["killed"] is True and row["failed"] > 0 and row["ran"] > 0, row
