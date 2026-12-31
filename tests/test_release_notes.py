"""tools/release_notes.py：从 CHANGELOG.md 截取当前版本段生成 Release 正文。"""
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
import release_notes as rn  # noqa: E402

CHANGELOG = """# 变更记录

## 2.1.0 — 2027-01-05 · 新增甲乙丙

本版新增甲。

### 新功能

- 甲
- 乙

```text
## 这一行在代码块里，不是下一段
```

## 2.0.0 — 旧版

- 旧内容

## 1.0.0（2026-11-10）· 首个公开定版

- 最早
"""

README = """# DSH-Bench v2.1

版本：`2.1.0`

## 3. 跑起来

### 从 2.0.0 升级到 2.1.0

详见 [CHANGELOG.md](CHANGELOG.md) 与 [官网](https://example.com/x)、[上文](#3-跑起来)。

- **先重评**：`grade --regrade`。

## 4. 配置速查

不该出现在正文里。
"""


def run_cli(tmp_path, *args):
    return subprocess.run([sys.executable, str(TOOLS / "release_notes.py"), "--pkg", str(tmp_path), *args],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def write_pkg(tmp_path, changelog, readme=None):
    (tmp_path / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    if readme is not None:
        (tmp_path / "README.md").write_text(readme, encoding="utf-8")


def test_extracts_only_requested_section():
    notes = rn.build_notes("2.1.0", CHANGELOG, None, repo="o/r")
    assert "本版新增甲。" in notes and "- 乙" in notes
    assert "## 这一行在代码块里，不是下一段" in notes  # 代码块里的 ## 不算段尾
    assert "旧内容" not in notes and "最早" not in notes
    assert "## 2.1.0 变更记录（2027-01-05）" in notes
    # 下载与校验段
    assert "## DSH-Bench v2.1.0（解压即用完整测试包）" in notes
    assert "**`dsh-bench-v2.1.0.zip`**" in notes
    assert "sha256sum -c SHA256SUMS.txt" in notes
    assert "unzip dsh-bench-v2.1.0.zip && cd dsh-bench-v2.1.0" in notes
    assert notes.index("sha256sum") < notes.index("本版新增甲。")


@pytest.mark.parametrize("head,date,title", [
    ("## 2.1.0", None, ""),
    ("## v2.1.0", None, ""),
    ("## 2.1.0 — 2027-01-05", "2027-01-05", ""),
    ("## 2.1.0 — 2027-01-05 · 修复若干问题", "2027-01-05", "修复若干问题"),
    ("## 2.1.0（2027-01-05）· 修复若干问题", "2027-01-05", "修复若干问题"),
    ("## 2.1.0 — 只有说明", None, "只有说明"),
])
def test_heading_variants_with_date(head, date, title):
    text = f"# 变更记录\n\n{head}\n\n- 内容\n\n## 2.0.0\n\n- 旧\n"
    got = rn.changelog_section(text, "2.1.0")
    assert got == (date, title, "- 内容")
    notes = rn.build_notes("2.1.0", text)
    assert ("## 2.1.0 变更记录（%s）" % date if date else "## 2.1.0 变更记录\n") in notes


def test_version_prefix_does_not_match_longer_version():
    text = "## 1.3.10 — 新\n\n- 十\n\n## 1.3.1 — 旧\n\n- 一\n"
    _, _, body = rn.changelog_section(text, "1.3.1")
    assert body.strip() == "- 一"


def test_missing_section_fails(tmp_path):
    with pytest.raises(rn.NotesError, match="找不到「## 3.0.0」"):
        rn.build_notes("3.0.0", CHANGELOG)
    write_pkg(tmp_path, CHANGELOG)
    p = run_cli(tmp_path, "--version", "3.0.0", "--out", str(tmp_path / "notes.md"))
    assert p.returncode != 0
    assert "找不到" in p.stderr.decode("utf-8")
    assert not (tmp_path / "notes.md").exists()


def test_empty_section_fails():
    with pytest.raises(rn.NotesError, match="空的"):
        rn.build_notes("2.1.0", "## 2.1.0 — 2027-01-05\n\n   \n\n## 2.0.0\n\n- 旧\n")


def test_bad_version_fails():
    with pytest.raises(rn.NotesError, match="格式不对"):
        rn.build_notes("v2.1.0", CHANGELOG)


@pytest.mark.parametrize("top", ["## Unreleased", "## [Unreleased]", "## unreleased — 待发"])
def test_unreleased_on_top_fails(tmp_path, top):
    text = CHANGELOG.replace("## 2.1.0", top + "\n\n- 待发\n\n## 2.1.0", 1)
    with pytest.raises(rn.NotesError, match="Unreleased"):
        rn.build_notes("2.1.0", text)
    write_pkg(tmp_path, text)
    p = run_cli(tmp_path, "--version", "2.1.0")
    assert p.returncode != 0 and "Unreleased" in p.stderr.decode("utf-8")


def test_readme_upgrade_section_included_with_absolute_links():
    notes = rn.build_notes("2.1.0", CHANGELOG, README, repo="o/r")
    assert "## 从 2.0.0 升级到 2.1.0" in notes
    assert "- **先重评**：`grade --regrade`。" in notes
    assert "[CHANGELOG.md](https://github.com/o/r/blob/v2.1.0/CHANGELOG.md)" in notes
    assert "[官网](https://example.com/x)" in notes and "[上文](#3-跑起来)" in notes
    assert "不该出现在正文里" not in notes
    assert notes.index("升级到 2.1.0") < notes.index("## 2.1.0 变更记录")
    # README 的升级小节只对应它写明的目标版本
    assert "升级到" not in rn.build_notes("2.0.0", CHANGELOG, README)


def test_changelog_upgrade_subsection_hoisted_when_readme_has_none():
    text = ("## 2.1.0 — 2027-01-05\n\n### 新功能\n\n- 甲\n\n### 从 2.0.0 升级\n\n- 先重评\n\n"
            "### 已知残留\n\n- 无\n\n## 2.0.0\n\n- 旧\n")
    notes = rn.build_notes("2.1.0", text, "# 空 README\n")
    assert notes.count("先重评") == 1
    assert notes.index("## 从 2.0.0 升级") < notes.index("## 2.1.0 变更记录")
    assert "### 新功能" in notes and "### 已知残留" in notes


def test_long_body_truncated_with_changelog_link(tmp_path):
    lines = "\n".join(f"- 第 {i} 条：" + "很长的说明" * 20 for i in range(3000))
    text = f"## 2.1.0 — 2027-01-05\n\n{lines}\n\n```bash\n" + "echo x\n" * 5000 + "```\n\n## 2.0.0\n\n- 旧\n"
    notes = rn.build_notes("2.1.0", text, repo="o/r")
    assert len(notes) <= rn.GITHUB_BODY_LIMIT
    assert "已截断" in notes and "https://github.com/o/r/blob/v2.1.0/CHANGELOG.md" in notes
    assert "sha256sum -c SHA256SUMS.txt" in notes  # 截掉的是尾部，下载段还在
    # 截在代码块中间时要补上闭合围栏
    small = rn.build_notes("2.1.0", text, repo="o/r", limit=len(rn.build_notes("2.1.0", text, limit=10 ** 9)) - 200)
    head = small.split("\n---\n\n正文超过")[0]
    assert head.count("```") % 2 == 0
    # 不超长时原样输出、不加截断说明
    assert "已截断" not in rn.build_notes("2.1.0", CHANGELOG)
    # CLI 同样截断
    write_pkg(tmp_path, text)
    out = tmp_path / "notes.md"
    p = run_cli(tmp_path, "--version", "2.1.0", "--out", str(out), "--limit", "5000")
    assert p.returncode == 0, p.stderr
    body = out.read_text(encoding="utf-8")
    assert len(body) <= 5000 and "已截断" in body


def test_cli_writes_utf8_file(tmp_path):
    write_pkg(tmp_path, CHANGELOG, README)
    out = tmp_path / "sub" / "notes.md"
    p = run_cli(tmp_path, "--version", "2.1.0", "--out", str(out), "--repo", "o/r")
    assert p.returncode == 0, p.stderr
    assert out.read_bytes().decode("utf-8") == rn.build_notes("2.1.0", CHANGELOG, README, repo="o/r")


def test_split_downloads_follow_packaged_suites_not_changelog_wording(tmp_path):
    write_pkg(tmp_path, CHANGELOG, README)
    (tmp_path / "VERSION").write_text("2.1.0\n", encoding="utf-8")
    (tmp_path / "suites").mkdir()
    for suite in ("agent-focus", "agent-v7"):
        (tmp_path / "suites" / (suite + ".json")).write_text("{}", encoding="utf-8")
        run = run_cli(tmp_path, "--version", "2.1.0")
        assert run.returncode == 0
        notes = run.stdout.decode("utf-8")
        for suffix in ("-test.zip", "-grader.zip", ".zip"):
            assert f"dsh-bench-v2.1.0{suffix}" in notes
        assert ("agent-v7" in notes) == (suite == "agent-v7")
    # An older tag must not inherit download instructions from the current tree.
    assert b"-grader.zip" not in run_cli(tmp_path, "--version", "2.0.0").stdout


def test_current_repo_version_generates_notes(tmp_path):
    """仓库自己的 CHANGELOG：顶部是 Unreleased 时（开发期）脚本拒绝；去掉 Unreleased 段后能为 VERSION 生成正文。"""
    ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").replace("\r\n", "\n")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    heads = [h for _, h in rn._headings(changelog.split("\n"), 2)]
    if heads and heads[0].lower().startswith("unreleased"):
        with pytest.raises(rn.NotesError, match="Unreleased"):
            rn.build_notes(ver, changelog, readme)
        start = changelog.index("## " + heads[0])
        end = changelog.index("## " + heads[1])
        changelog = changelog[:start] + changelog[end:]
    notes = rn.build_notes(ver, changelog, readme)
    assert f"dsh-bench-v{ver}.zip" in notes and f"## {ver} 变更记录" in notes
    assert len(notes) <= rn.GITHUB_BODY_LIMIT


def test_release_workflow_uses_generated_notes():
    wf = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "--generate-notes" not in wf
    assert "tools/release_notes.py" in wf and "--notes-file" in wf


def _fence_balanced(text):
    """独立校验：每段围栏成对，闭合行与开围栏同字符、长度不短于开围栏且后面只有空白。"""
    fence = None
    for line in text.split("\n"):
        m = rn.FENCE_RX.match(line)
        if not m:
            continue
        mark = m.group(1)
        if fence is None:
            fence = mark
        elif mark[0] == fence[0] and len(mark) >= len(fence) and not line.strip()[len(mark):].strip():
            fence = None
    return fence is None


@pytest.mark.parametrize("ticks", [3, 4, 8, 10, 12, 20])
@pytest.mark.parametrize("limit", [300, 1000, 3000])
def test_truncate_long_code_fences_stays_valid_and_within_limit(ticks, limit):
    """MT-F5：合法长围栏（尤其 12 个反引号）截断时不能 AssertionError，且补齐同长度围栏。"""
    fence = "`" * ticks
    inner = "```python\nprint('内层示例')\n```\n" if ticks > 3 else ""
    body = ("## 2.1.0 — 2027-01-05\n\n正文段落。\n\n" + fence + "text\n" + inner
            + ("echo 很长的说明\n" * 700) + fence + "\n\n## 2.0.0\n\n- 旧\n")
    out = rn.build_notes("2.1.0", body, repo="o/r", limit=limit)
    assert isinstance(out, str) and len(out) <= limit
    assert "已截断" in out and "https://github.com/o/r/blob/v2.1.0/CHANGELOG.md" in out
    head = out.split("\n---\n\n正文超过")[0]
    assert _fence_balanced(head), head[-400:]
    # 截断说明之后不再有未闭合围栏；整份正文也必须平衡
    assert _fence_balanced(out)


def test_truncate_cut_inside_opening_fence_line_is_valid():
    """截断点落在开围栏行中间（整行放不下）时只保留截断说明，不产生半个围栏。"""
    body = "`" * 300 + "\n" + "x" * 5000
    out = rn.truncate(body, 250, "https://example.com/c")
    assert len(out) <= 250 and _fence_balanced(out)
    assert "`" * 50 not in out  # 没有把被切了一半的开围栏行留下来
    assert "已截断" in out


def test_truncate_limit_too_small_raises_notes_error_not_assertion():
    with pytest.raises(rn.NotesError, match="太小"):
        rn.truncate("x" * 1000, 20, "https://example.com/c")


def test_truncate_exact_limit_not_truncated_and_long_fence_closure_length():
    prefix = "## 2.1.0\n\n正文\n\n"
    fence = "`" * 12
    body = prefix + fence + "text\n" + ("echo x\n" * 400) + fence + "\n"
    full = rn.truncate(body, len(body), "u")
    assert full == body and "已截断" not in full
    out = rn.truncate(body, 1000, "u")
    head = out.split("\n\n---\n\n正文超过")[0]
    assert len(out) <= 1000 and _fence_balanced(head)
    # 截在 12 反引号围栏内部时，最后一行必须是 12 个反引号的闭合围栏（不是 3 个）
    assert head.split("\n")[-1] == fence
