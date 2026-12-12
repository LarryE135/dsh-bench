"""Exercise the standalone memory CLI without mixing the two projects' imports."""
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
