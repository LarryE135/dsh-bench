#!/usr/bin/env python3
"""从 CHANGELOG.md 截取某个版本的变更段，生成 GitHub Release 正文（release.yml 调用）。

正文结构（与已发布 Release 的写法一致）：
  1. 标题与「下载与校验」：dsh-bench-vX.Y.Z.zip、`sha256sum -c SHA256SUMS.txt`、解压与 doctor 命令；
  2. 升级须知：README 里有「从 … 升级到 X.Y.Z」小节就带上它；没有时，若 CHANGELOG 该版本段里有标题含「升级」的
     小节，就把那一节提到前面；
  3. CHANGELOG 里 `## X.Y.Z` 到下一个 `## ` 之间的全部内容（标题允许后接「 — 日期 · 说明」）。

找不到该版本段、段为空、或 CHANGELOG 顶部还是 Unreleased 时以非 0 退出并打印原因（发版必须先写好变更记录）。
正文超过 GitHub 上限（125000 字符）时在行边界截断，补齐未闭合的代码块，并附 CHANGELOG 链接。
README 小节里的相对链接改写成指向该标签的绝对链接，Release 页面上才能点开。

用法：python tools/release_notes.py --version X.Y.Z [--out notes.md] [--repo owner/repo]
只用标准库，兼容 Python 3.9。
"""
import argparse
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
GITHUB_BODY_LIMIT = 125000
DEFAULT_REPO = "LarryE135/dsh-bench"
FENCE_RX = re.compile(r"^ {0,3}(`{3,}|~{3,})")
DATE_RX = re.compile(r"\d{4}-\d{2}-\d{2}")


class NotesError(Exception):
    """生成失败：消息直接给发版的人看。"""


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read().replace("\r\n", "\n")


def _headings(lines, level):
    """返回 (行号, 标题文字)；跳过代码块里的行。level=2 只认 `## `，level=3 认 `### `。"""
    out, fence = [], None
    prefix = "#" * level + " "
    for i, line in enumerate(lines):
        m = FENCE_RX.match(line)
        if m:
            mark = m.group(1)
            if fence is None:
                fence = mark[0] * len(mark)
            elif mark[0] == fence[0] and len(mark) >= len(fence) and not line.strip()[len(mark):].strip():
                fence = None
            continue
        if fence is None and line.startswith(prefix):
            out.append((i, line[len(prefix):].strip()))
    return out


def _version_head_rx(version):
    # 「## 1.3.1」「## v1.3.1」「## 1.3.1 — 2026-12-09 · 说明」「## 1.0.0（2026-11-10）· 说明」；不把 1.3.10 当 1.3.1
    return re.compile(r"^v?" + re.escape(version) + r"(?=$|[\s（(·—–-])")


def changelog_section(text, version):
    """返回 (date, title, body)。顶部是 Unreleased、找不到、或段为空时抛 NotesError。"""
    lines = text.split("\n")
    heads = _headings(lines, 2)
    if not heads:
        raise NotesError("CHANGELOG.md 里没有任何「## 版本」标题")
    if heads[0][1].lower().lstrip("[").startswith("unreleased"):
        raise NotesError(f"CHANGELOG.md 顶部还是 Unreleased（「## {heads[0][1]}」）：发 {version} 前先把它改成「## {version}」")
    rx = _version_head_rx(version)
    for n, (idx, head) in enumerate(heads):
        if rx.match(head):
            end = heads[n + 1][0] if n + 1 < len(heads) else len(lines)
            body = "\n".join(lines[idx + 1:end]).strip("\n")
            if not body.strip():
                raise NotesError(f"CHANGELOG.md 的「## {head}」段是空的")
            rest = head[rx.match(head).end():]
            dm = DATE_RX.search(rest)
            date = dm.group(0) if dm else None
            title = DATE_RX.sub("", rest)
            title = re.sub(r"[（(]\s*[)）]", "", title)
            title = re.sub(r"^[\s·—–:：-]+", "", title).strip()
            return date, title, body
    raise NotesError(f"CHANGELOG.md 里找不到「## {version}」段")


def _subsection(text, pred, level=3):
    """取第一个满足 pred(标题) 的 level 级小节，返回 (标题, 正文, 起止行) 或 None。小节到同级或更高级标题为止。"""
    lines = text.split("\n")
    heads = []
    for lv in range(1, level + 1):
        heads += [(i, lv, h) for i, h in _headings(lines, lv)]
    heads.sort()
    for n, (idx, lv, head) in enumerate(heads):
        if lv == level and pred(head):
            end = next((i for i, l2, _ in heads[n + 1:] if l2 <= level), len(lines))
            return head, "\n".join(lines[idx + 1:end]).strip("\n"), (idx, end)
    return None


def _absolutize_links(text, repo, tag):
    base = f"https://github.com/{repo}/blob/{tag}/"

    def fix(m):
        target = m.group(2)
        if re.match(r"^(?:[a-z][a-z0-9+.-]*:|#|/)", target, re.I):
            return m.group(0)
        return f"{m.group(1)}({base}{target})"

    return re.sub(r"(\[[^\]\n]*\])\(([^)\s]+)\)", fix, text)


def readme_upgrade(readme_text, version):
    """README 里「从 … 升级到 X.Y.Z」小节（任意 ##/### 级），返回 (标题, 正文) 或 None。"""
    rx = re.compile(r"^从\s*\S+\s*升级到\s*v?" + re.escape(version) + r"(?:\s|$|[（(])")
    for level in (2, 3, 4):
        found = _subsection(readme_text, lambda h: bool(rx.match(h)), level)
        if found and found[1].strip():
            return found[0], found[1]
    return None


def _open_fence(lines):
    """扫过整行，返回截断点处仍未闭合的围栏（开围栏的原样字符串）或 None。

    闭合围栏必须与开围栏同字符、长度不短于开围栏，且后面只能有空白——与 _headings 的判定一致。
    开围栏可以是任意长度（4 个、12 个反引号都合法），补齐时必须用同样长度的围栏。"""
    fence = None
    for line in lines:
        m = FENCE_RX.match(line)
        if not m:
            continue
        mark = m.group(1)
        if fence is None:
            fence = mark
        elif mark[0] == fence[0] and len(mark) >= len(fence) and not line.strip()[len(mark):].strip():
            fence = None
    return fence


def truncate(body, limit, link):
    """超长时在行边界截断，补齐未闭合代码块，并附完整 CHANGELOG 链接；保证结果不超过 limit。"""
    if len(body) <= limit:
        return body
    note = f"\n\n---\n\n正文超过 GitHub Release 的 {limit} 字符上限，以下已截断。完整变更记录见 [CHANGELOG.md]({link})。\n"
    if len(note) > limit:
        raise NotesError(f"上限 {limit} 太小，放不下截断说明")
    cut = body[:limit - len(note)]
    while True:
        # 只在完整行上截断：丢掉最后那行可能被切了一半的内容（可能是开围栏行本身）
        nl = cut.rfind("\n")
        kept = cut[:nl] if nl >= 0 else ""
        fence = _open_fence(kept.split("\n")) if kept else None
        closing = "\n" + fence if fence else ""
        out = kept.rstrip() + closing + note
        if len(out) <= limit:
            return out
        # 补齐的围栏（可能是 12 个反引号）把结果顶出上限：按超出量收缩截断点再算一次
        if not kept:
            return note  # 只有截断说明本身，已被上面的 len(note) <= limit 保证放得下
        over = len(out) - limit
        cut = kept[:max(0, len(kept) - over - 1)]


def build_notes(version, changelog_text, readme_text=None, repo=DEFAULT_REPO, limit=GITHUB_BODY_LIMIT,
                *, suites=None):
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[.-][A-Za-z0-9]+)*", version):
        raise NotesError(f"版本号格式不对：{version!r}（应为 X.Y.Z，不带 v）")
    tag = "v" + version
    date, title, body = changelog_section(changelog_text, version)

    upgrade = readme_upgrade(readme_text, version) if readme_text else None
    if upgrade:
        up_head, up_body = upgrade[0], _absolutize_links(upgrade[1], repo, tag)
    else:
        found = _subsection(body, lambda h: "升级" in h, 3)
        if found and found[1].strip():
            up_head, up_body = found[0], found[1]
            lines = body.split("\n")
            s, e = found[2]
            body = "\n".join(lines[:s] + lines[e:]).strip("\n")
        else:
            up_head = up_body = None

    zip_name = f"dsh-bench-{tag}.zip"
    parts = [f"## DSH-Bench {tag}（解压即用完整测试包）", ""]
    if title:
        parts += [title if title[-1] in "。.！!？?" else title + "。", ""]
    # The release workflow has the matching source tree. Only fall back to
    # changelog hints when producing notes for another tag or a text fixture.
    if suites is None:
        suites = {name for name in ("agent-focus", "agent-v7") if f"`{name}`" in body}
    if "agent-focus" in suites:
        parts[0] = f"## DSH-Bench {tag}"
        guide = f"https://github.com/{repo}/blob/{tag}/docs/split-release.md"
        optional = "另可单独选跑 `agent-v7` 四题。" if "agent-v7" in suites else ""
        parts += [
            f"- 测试机下载 **`dsh-bench-{tag}-test.zip`**，先跑 4 题，可续跑到 8 题。{optional}",
            f"- 评分机下载 **`dsh-bench-{tag}-grader.zip`**，只接收导出的答卷，默认使用 Docker。",
            f"- [分机评测步骤]({guide})。单包校验可用 `sha256sum --ignore-missing -c SHA256SUMS.txt`。",
            "", "### 完整包（含评分材料，供开发与历史复现）", "",
        ]
    parts += [
        f"下载下方 **`{zip_name}`**：",
        "",
        "```bash",
        "sha256sum -c SHA256SUMS.txt          # 校验完整性（已下载全部附件时）",
        f"unzip {zip_name} && cd dsh-bench-{tag}",
        "pip install -r requirements.txt",
        "./run.sh doctor                      # Windows 用 run.bat",
        "```",
        "",
    ]
    if up_head:
        parts += [f"## {up_head}", "", up_body.strip("\n"), ""]
    parts += ["---", "", f"## {version} 变更记录" + (f"（{date}）" if date else ""), "", body.strip("\n"), ""]
    text = "\n".join(parts)
    link = f"https://github.com/{repo}/blob/{tag}/CHANGELOG.md"
    return truncate(text, limit, link)


def main(argv=None):
    ap = argparse.ArgumentParser(description="从 CHANGELOG.md 截取当前版本段，生成 GitHub Release 正文")
    ap.add_argument("--version", required=True, help="版本号 X.Y.Z（不带 v）")
    ap.add_argument("--out", help="输出文件；不给时写到标准输出")
    ap.add_argument("--pkg", default=PKG, help="仓库/包根目录（默认本脚本上一级）")
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY") or DEFAULT_REPO,
                    help="owner/repo，用于生成链接（默认取 GITHUB_REPOSITORY）")
    ap.add_argument("--limit", type=int, default=GITHUB_BODY_LIMIT, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    try:
        try:
            changelog = _read(os.path.join(a.pkg, "CHANGELOG.md"))
        except OSError as ex:
            raise NotesError(f"读不到 CHANGELOG.md：{ex}")
        try:
            readme = _read(os.path.join(a.pkg, "README.md"))
        except OSError:
            readme = None
        suites = None
        version_file = os.path.join(a.pkg, "VERSION")
        if os.path.isfile(version_file) and _read(version_file).strip() == a.version:
            suites = {name for name in ("agent-focus", "agent-v7")
                      if os.path.isfile(os.path.join(a.pkg, "suites", name + ".json"))}
        notes = build_notes(a.version, changelog, readme, repo=a.repo, limit=a.limit, suites=suites)
    except NotesError as ex:
        sys.stderr.buffer.write(f"release_notes: 生成失败：{ex}\n".encode("utf-8"))
        sys.stderr.flush()
        return 1
    data = notes.encode("utf-8")
    if a.out:
        d = os.path.dirname(os.path.abspath(a.out))
        os.makedirs(d, exist_ok=True)
        with open(a.out, "wb") as f:
            f.write(data)
        sys.stdout.flush()
        sys.stdout.buffer.write(f"release_notes: 已写入 {a.out}（{len(notes)} 字符）\n".encode("utf-8"))
        sys.stdout.flush()
    else:
        sys.stdout.flush()
        sys.stdout.buffer.write(data)
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
