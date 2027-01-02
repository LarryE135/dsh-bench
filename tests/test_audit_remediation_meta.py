"""审计修复回归：发布打包（MT-F2）、题量口径（MT-F3）、保真放行表（MT-F4）、
版本门禁（MT-F6）、构建可复现配置（MT-F7）与 CI/发版工作流（MT-F1/MT-F2）的静态/动态校验。

打包用例在 tmp_path 里构造迷你 Git 仓库，不读写真实仓库历史；N20 评分权重变异回归见
tests/test_mem_bench.py（运行 mem-bench 自带的 mutation_v26.py fast N20，只在临时副本里变异）。
"""
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import types
import zipfile

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
import check_package  # noqa: E402
import pack_package  # noqa: E402
import release_notes  # noqa: E402


# ---------------------------------------------------------------- helpers

def sha(data):
    return hashlib.sha256(data).hexdigest()


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def init_git(src):
    git(src, "init", "-q")
    git(src, "config", "user.email", "audit@example.invalid")
    git(src, "config", "user.name", "audit")
    git(src, "add", "-A")
    git(src, "update-index", "--chmod=+x", "run.sh")
    git(src, "commit", "-qm", "fixture")


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Path.write_text(newline=...) 是 Python 3.10+；CI 仍覆盖 3.9。
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def make_meta_pkg(tmp_path):
    """最小口径包：真实 VERSION/README/THIRD-PARTY-DATA/docs/design.md/manifest/fidelity_allow.yml 的副本。"""
    pkg = tmp_path / "pkg"
    pkg.mkdir(parents=True)
    for name in ("VERSION", "README.md", "CHANGELOG.md", "THIRD-PARTY-DATA.md"):
        shutil.copy(ROOT / name, pkg / name)
    shutil.copytree(ROOT / "manifest", pkg / "manifest")
    (pkg / "docs").mkdir()
    shutil.copy(ROOT / "docs" / "design.md", pkg / "docs" / "design.md")
    (pkg / "bench").mkdir()
    shutil.copy(ROOT / "bench" / "fidelity_allow.yml", pkg / "bench" / "fidelity_allow.yml")
    return pkg


def wf(name):
    return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))


def job_runs(job):
    return "\n".join(str(step.get("run", "")) for step in job.get("steps", []))


# ---------------------------------------------------------------- MT-F3 题量口径

def test_mt_f3_task_counts_include_self_composition():
    c = check_package.task_counts(str(ROOT))
    assert (c["shipped"], c["pool"], c["diagnostic"], c["suite"], c["full"]) == (228, 155, 5, 68, 236)
    assert (c["self"], c["self_v1"], c["self_plugin"], c["self_agent"], c["self_v3"], c["self_v4"], c["self_v5"], c["self_v6"], c["self_v7"], c["self_main"]) == (122, 54, 10, 12, 18, 8, 8, 8, 4, 31)
    assert c["self_v1"] + c["self_plugin"] + c["self_agent"] + c["self_v3"] + c["self_v4"] + c["self_v5"] + c["self_v6"] + c["self_v7"] == c["self"]
    assert check_package.check_counts(str(ROOT)) == []


def test_mt_f3_older_release_predating_v7(tmp_path):
    # pack_package --ref must still accept releases that shipped no agent_v7 batch.
    manifest = (ROOT / "manifest/manifest.csv").read_text(encoding="utf-8-sig").splitlines(True)
    write(tmp_path / "manifest/manifest.csv", "".join(row for row in manifest if ",agent_v7," not in row))
    row = "| 自建题 | 31（全量 118 = 54 道 v1 办公/长任务 + 10 道插件压测 + 12 道 agent_v2 + 18 道 agent_v3 + 8 道 agent_v4 + 8 道 agent_v5 + 8 道 agent_v6） | CC0 |"
    write(tmp_path / "docs/design.md", row)
    assert check_package.task_counts(str(tmp_path))["self_v7"] == 0
    assert check_package.check_counts(str(tmp_path)) == []
    write(tmp_path / "docs/design.md", row.replace("8 道 agent_v6", "8 道 agent_v6 + 4 道 agent_v7"))
    assert any("agent_v7" in b for b in check_package.check_counts(str(tmp_path)))


def test_mt_f3_design_md_stale_self_total_is_caught(tmp_path):
    pkg = make_meta_pkg(tmp_path)
    design = pkg / "docs" / "design.md"
    good = design.read_text(encoding="utf-8")
    assert "全量 122 = 54 道 v1 办公/长任务 + 10 道插件压测 + 12 道 agent_v2 + 18 道 agent_v3 + 8 道 agent_v4 + 8 道 agent_v5 + 8 道 agent_v6 + 4 道 agent_v7" in good
    stale = good.replace("全量 122 = 54 道 v1 办公/长任务 + 10 道插件压测 + 12 道 agent_v2 + 18 道 agent_v3 + 8 道 agent_v4 + 8 道 agent_v5 + 8 道 agent_v6 + 4 道 agent_v7", "全量 54")
    assert stale != good
    design.write_text(stale, encoding="utf-8")
    bad = check_package.check_counts(str(pkg))
    assert any("自建全量" in b and "54" in b for b in bad), bad
    assert any("没有写到自建全量 122" in b for b in bad), bad
    # 主测自建数写错也要报
    design.write_text(good.replace("| 自建题 | 31（", "| 自建题 | 32（"), encoding="utf-8")
    assert any("主测自建题数" in b or "32" in b for b in check_package.check_counts(str(pkg)))
    # 只写对总数、漏掉拆分口径也不行
    design.write_text(good.replace("全量 122 = 54 道 v1 办公/长任务 + 10 道插件压测 + 12 道 agent_v2 + 18 道 agent_v3 + 8 道 agent_v4 + 8 道 agent_v5 + 8 道 agent_v6 + 4 道 agent_v7", "全量 122"), encoding="utf-8")
    bad = check_package.check_counts(str(pkg))
    assert any("自建 v1 题数 54" in b or "插件压测题数 10" in b for b in bad), bad


def test_mt_f3_self_claims_in_readme_and_third_party_are_caught(tmp_path):
    for i, (rel, old, new) in enumerate((
        ("THIRD-PARTY-DATA.md", "**122 道自建**", "**54 道自建**"),
        ("THIRD-PARTY-DATA.md", "| 自建（office / long-chain / long-needle / code-repo / code-algo / pipe-batch / long-evidence / know-case） | 122 |",
         "| 自建（office / long-chain / long-needle / code-repo / code-algo / pipe-batch / long-evidence / know-case） | 54 |"),
        ("THIRD-PARTY-DATA.md", "只发**自建 122 题 + 代码**", "只发**自建 54 题 + 代码**"),
        ("README.md", "自建", "自建 54 题\n\n自建"),
    )):
        pkg = make_meta_pkg(tmp_path / f"case-{i}")
        p = pkg / rel
        text = p.read_text(encoding="utf-8")
        assert old in text, (rel, old)
        p.write_text(text.replace(old, new, 1), encoding="utf-8")
        bad = check_package.check_counts(str(pkg))
        assert bad, (rel, old, new)
    assert "其余 19 道 SSB 题已逐格扫描" not in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------- MT-F6 版本门禁

def _versions_pkg(tmp_path):
    pkg = tmp_path / "versions"
    pkg.mkdir()
    shutil.copy(ROOT / "VERSION", pkg / "VERSION")
    shutil.copy(ROOT / "README.md", pkg / "README.md")
    shutil.copy(ROOT / "CHANGELOG.md", pkg / "CHANGELOG.md")
    return pkg


def test_mt_f6_missing_empty_or_unversioned_changelog_is_an_error(tmp_path):
    pkg = _versions_pkg(tmp_path)
    assert check_package.check_versions(str(pkg)) == []
    ver = (pkg / "VERSION").read_text(encoding="utf-8").strip()
    (pkg / "CHANGELOG.md").unlink()
    for release in (False, True):
        bad = check_package.check_versions(str(pkg), release=release)
        assert any("读不到 CHANGELOG.md" in b for b in bad), (release, bad)
    for content, needle in (("", "没有任何「## 版本」标题"), ("# empty\n", "没有任何「## 版本」标题"),
                            ("## Unreleased\n\n- 待发\n", "没有任何带版本号")):
        (pkg / "CHANGELOG.md").write_text(content, encoding="utf-8")
        for release in (False, True):
            bad = check_package.check_versions(str(pkg), release=release)
            assert any(needle in b for b in bad), (content, release, bad)
    # 顶部版本号不是 VERSION 且没有目标版本段
    (pkg / "CHANGELOG.md").write_text("## 1.0.0\n\n- 旧\n", encoding="utf-8")
    bad = check_package.check_versions(str(pkg), release=True)
    assert any("1.0.0" in b for b in bad) and any(ver in b for b in bad), bad
    # 合法的发布态：顶部就是 VERSION 对应段
    (pkg / "CHANGELOG.md").write_text(f"# 变更记录\n\n## {ver} — 2026-12-09\n\n- 内容\n", encoding="utf-8")
    assert check_package.check_versions(str(pkg), release=True) == []


def test_mt_f6_versions_only_cli_no_longer_false_green(tmp_path):
    pkg = _versions_pkg(tmp_path)
    (pkg / "CHANGELOG.md").unlink()
    env = {**os.environ, "PYTHONUTF8": "1"}
    for extra in ((), ("--release",)):
        p = subprocess.run([sys.executable, str(TOOLS / "check_package.py"), "--pkg", str(pkg),
                            "--versions-only", *extra], capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
        assert p.returncode == 1, p.stdout + p.stderr
        assert "版本一致性：通过" not in p.stdout
        assert "读不到 CHANGELOG.md" in p.stdout
    (pkg / "CHANGELOG.md").write_text("# empty\n", encoding="utf-8")
    p = subprocess.run([sys.executable, str(TOOLS / "check_package.py"), "--pkg", str(pkg), "--versions-only"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    assert p.returncode == 1 and "没有任何「## 版本」标题" in p.stdout


# ---------------------------------------------------------------- MT-F4 保真放行表

def _fidelity_doc():
    return yaml.safe_load((ROOT / "bench" / "fidelity_allow.yml").read_text(encoding="utf-8"))


def _write_fidelity(pkg, doc):
    (pkg / "bench" / "fidelity_allow.yml").write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False),
                                                      encoding="utf-8")


def test_mt_f4_repo_allowlist_entries_have_reason_and_until():
    assert check_package.check_fidelity_allow(str(ROOT)) == []
    assert check_package.check_fidelity_allow(str(ROOT), "0.2.2-rc.5") == []
    assert check_package.check_fidelity_allow(str(ROOT), "0.2.2") == []
    doc = _fidelity_doc()
    assert doc["sections"]
    for sec in doc["sections"]:
        for table in ("allow", "absent_allow"):
            for rid, ent in (sec.get(table) or {}).items():
                assert isinstance(ent, dict) and str(ent.get("reason") or "").strip(), (sec["id"], table, rid)
                assert re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?", str(ent.get("until") or "")), (sec["id"], table, rid)


@pytest.mark.parametrize("table", ["allow", "absent_allow"])
def test_mt_f4_missing_until_or_reason_is_rejected(tmp_path, table):
    pkg = make_meta_pkg(tmp_path)
    doc = _fidelity_doc()
    sec = doc["sections"][0]
    rid = next(iter(sec[table]))
    del sec[table][rid]["until"]
    _write_fidelity(pkg, doc)
    bad = check_package.check_fidelity_allow(str(pkg))
    assert any(table in b and rid in b and "until" in b for b in bad), bad
    # 空 until 也不行
    sec[table][rid]["until"] = "   "
    _write_fidelity(pkg, doc)
    assert any("until" in b for b in check_package.check_fidelity_allow(str(pkg)))
    # reason 缺失/空白不行
    sec[table][rid]["until"] = "0.3.0"
    sec[table][rid]["reason"] = " "
    _write_fidelity(pkg, doc)
    assert any("reason" in b for b in check_package.check_fidelity_allow(str(pkg)))


@pytest.mark.parametrize("until", ["next-release", "0.3", 0.3, "v0.3.0", "0.3.0-", "", None])
def test_mt_f4_malformed_until_is_rejected(tmp_path, until):
    pkg = make_meta_pkg(tmp_path)
    doc = _fidelity_doc()
    rid = next(iter(doc["sections"][0]["allow"]))
    doc["sections"][0]["allow"][rid]["until"] = until
    _write_fidelity(pkg, doc)
    bad = check_package.check_fidelity_allow(str(pkg))
    assert any("until" in b for b in bad), (until, bad)


def test_mt_f4_expiry_is_checked_against_explicit_dsh_version(tmp_path):
    pkg = make_meta_pkg(tmp_path)
    doc = _fidelity_doc()
    rid = next(iter(doc["sections"][0]["allow"]))
    # until 是 DSH 命名空间的复核上限，不是包 VERSION；当前表 until=0.3.0 对 0.2.2* 有效
    assert check_package.check_fidelity_allow(str(ROOT), "0.2.2-rc.5") == []
    doc["sections"][0]["allow"][rid]["until"] = "0.2.2"
    _write_fidelity(pkg, doc)
    assert check_package.check_fidelity_allow(str(pkg)) == []  # 不给 DSH 版本时不做静态过期判断
    assert check_package.check_fidelity_allow(str(pkg), "0.2.2-rc.5") == []  # 预发布 < 正式版
    expired = check_package.check_fidelity_allow(str(pkg), "0.2.2")
    assert any(rid in b and "已过期" in b for b in expired), expired
    doc["sections"][0]["allow"][rid]["until"] = "0.2.2-rc.5"
    _write_fidelity(pkg, doc)
    assert any("已过期" in b for b in check_package.check_fidelity_allow(str(pkg), "0.2.2-rc.5"))
    doc["sections"][0]["allow"][rid]["until"] = "0.3.0"
    doc["sections"][0]["absent_allow"]["tool-office"]["until"] = "0.2.2"
    _write_fidelity(pkg, doc)
    assert any("tool-office" in b and "已过期" in b
               for b in check_package.check_fidelity_allow(str(pkg), "0.2.2"))


def test_mt_f4_structural_errors_and_check_pkg_wires_it_in(tmp_path, monkeypatch):
    pkg = make_meta_pkg(tmp_path)
    doc = _fidelity_doc()
    doc["sections"][0]["allow"] = ["not-a-mapping"]
    _write_fidelity(pkg, doc)
    assert any("不是映射" in b for b in check_package.check_fidelity_allow(str(pkg)))
    doc = _fidelity_doc()
    doc["sections"][0]["deny_unknown"] = {}
    doc["sections"][0]["allow"]["tool-web"] = "只写字符串"
    _write_fidelity(pkg, doc)
    assert any("必须是带 reason 与 until 的映射" in b for b in check_package.check_fidelity_allow(str(pkg)))
    # 缺失文件/空 sections
    (pkg / "bench" / "fidelity_allow.yml").unlink()
    assert any("读不到 bench/fidelity_allow.yml" in b for b in check_package.check_fidelity_allow(str(pkg)))
    _write_fidelity(pkg, {"schema": 1, "sections": []})
    assert any("没有任何 sections" in b for b in check_package.check_fidelity_allow(str(pkg)))

    # check_pkg 必须调用 check_fidelity_allow：用最小假包隔离掉其它检查
    fpkg = tmp_path / "fake-pkg"
    (fpkg / "bench").mkdir(parents=True)
    (fpkg / "tasks" / "alpha" / "workspace").mkdir(parents=True)
    (fpkg / "manifest").mkdir()
    (fpkg / "tasks" / "alpha" / "task.json").write_text('{"role":"main"}', encoding="utf-8")
    (fpkg / "manifest" / "manifest.csv").write_text("task_id,role\nalpha,main\n", encoding="utf-8")
    (fpkg / "manifest" / "workspace_files.json").write_text('{"alpha": {}}', encoding="utf-8")
    doc = _fidelity_doc()
    doc["sections"][0]["allow"]["tool-web"].pop("until")
    (fpkg / "bench" / "fidelity_allow.yml").write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")
    monkeypatch.setitem(sys.modules, "answers", types.SimpleNamespace(
        _load=lambda tasks: types.SimpleNamespace(namelist=lambda: ["alpha"])))
    monkeypatch.setitem(sys.modules, "prompting", types.SimpleNamespace(render=lambda task: "交付要求：\n无变量"))
    monkeypatch.setattr(check_package, "check_versions", lambda *a, **k: [])
    monkeypatch.setattr(check_package, "check_licenses", lambda *a, **k: [])
    monkeypatch.setattr(check_package, "check_counts", lambda *a, **k: [])
    bad = check_package.check_pkg(str(fpkg))
    assert any("tool-web" in b and "until" in b for b in bad), bad
    # 修好 until 后同一假包只剩文件清单问题为空（真实口径下应通过）
    doc["sections"][0]["allow"]["tool-web"]["until"] = "0.3.0"
    (fpkg / "bench" / "fidelity_allow.yml").write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")
    assert check_package.check_pkg(str(fpkg)) == []
    (fpkg / "manifest" / "manifest.csv").write_text("task_id\nalpha\n", encoding="utf-8")
    assert any("role" in msg for msg in check_package.check_pkg(str(fpkg)))



# ---------------------------------------------------------------- MT-F2 发布打包回归

EXCLUDED = {
    "config.json": "ROOT_CONFIG_MARKER",
    "report.md": "ROOT_REPORT_MARKER",
    "runs/run.jsonl": "RUNS_MARKER",
    "tasks/know-ceval-x/workspace/secret.txt": "CEVAL_MARKER",
    "tasks/know-gpqa-x/workspace/secret.txt": "GPQA_MARKER",
    "tasks/alpha/runs/leak.txt": "NESTED_RUNS_MARKER",
    "pkg/__pycache__/mod.pyc": "PYC_MARKER",
    "dist/out.zip": "DIST_MARKER",
    "manifest/final_ids.json": "FINAL_IDS_MARKER",
    "notes/~$tmp.docx": "TMPDOC_MARKER",
    "notes/._resource": "APPLE_MARKER",
    "docs/old.bad": "EXCLUDED_DOC_BAD_MARKER",
    "docs/x.tmp": "EXCLUDED_DOC_TMP_MARKER",
}
INCLUDED = {
    "VERSION": "9.9.9\n",
    "run.sh": "#!/bin/sh\necho ok\n",
    "docs/readme.md": "doc\n",
    "tasks/alpha/workspace/说明.txt": "INCLUDED_NONASCII_MARKER 中文",
    "tasks/alpha/workspace/config.json": "{\"keep\": true} INCLUDED_CONFIG_MARKER",
    "tasks/alpha/workspace/keep.txt": "INCLUDED_MARKER",
    "tasks/alpha/final_ids.json": "[\"alpha\"]\n",
    "tasks/beta/workspace/data.bin": "BETA_MARKER",
    # 任务工作区里的 .tmp / .bad 是题目素材（仓库里 32 个），必须保留，不能被打包排除规则误删
    "tasks/alpha/workspace/scratch.tmp": "TASK_TMP_MARKER",
    "tasks/alpha/workspace/lib_cache.tmp": "TASK_CACHE_MARKER",
    "tasks/alpha/workspace/notes.bad": "TASK_BAD_MARKER",
}


def make_git_pkg(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    for rel, text in {**INCLUDED, **EXCLUDED}.items():
        write(src / rel, text)
    init_git(src)
    head = git(src, "rev-parse", "HEAD").stdout.decode("ascii").strip()
    return src, head


def test_mt_f2_safe_path_and_excluded_rules():
    good = ["run.sh", "tasks/alpha/workspace/config.json", "docs/design.md", "说明/文件.txt"]
    assert [str(pack_package._safe_path(p)) for p in good] == good
    for bad in ("", "/etc/passwd", "a/../b", "../x", "a/./b", "a//b", "a\\b", "C:/x", "//server/share", "a\x00b", "."):
        with pytest.raises(ValueError, match="不安全的包内路径"):
            pack_package._safe_path(bad)
    must_exclude = list(EXCLUDED)
    assert pack_package._excluded(pack_package._safe_path("manifest/final_ids.json")) is True
    # 任务工作区里的 config.json / final_ids.json 是题目文件，不能排除
    for keep in ("tasks/alpha/workspace/config.json", "tasks/alpha/final_ids.json", "tasks/alpha/workspace/keep.txt",
                 "tasks/alpha/workspace/scratch.tmp", "tasks/alpha/workspace/lib_cache.tmp",
                 "tasks/alpha/workspace/notes.bad", "run.sh", "docs/readme.md"):
        assert pack_package._excluded(pack_package._safe_path(keep)) is False, keep
    for rel in must_exclude:
        assert pack_package._excluded(pack_package._safe_path(rel)) is True, rel


def test_mt_f2_pack_is_deterministic_and_has_expected_permissions_and_contents(tmp_path):
    src, head = make_git_pkg(tmp_path)
    out1 = tmp_path / "one" / "dsh-bench-v9.9.9.zip"
    out2 = tmp_path / "two" / "dsh-bench-v9.9.9.zip"
    top = "dsh-bench-v9.9.9"
    n1 = pack_package.pack(src, out1, top=top)
    n2 = pack_package.pack(src, out2, top=top)
    assert n1 == n2 and n1[0] >= 5 and n1[2] == top
    assert out1.read_bytes() == out2.read_bytes()
    assert pack_package.sha256_file(out1) == pack_package.sha256_file(out2)
    with zipfile.ZipFile(out1) as z:
        infos = z.infolist()
        names = [i.filename for i in infos]
        nameset = set(names)
        assert all(n.startswith(top + "/") for n in names)
        assert len(names) == len(nameset)
        # 固定的 1980 时间戳、目录/普通文件类型位、可执行位
        for i in infos:
            assert i.date_time == (1980, 1, 1, 0, 0, 0), i.filename
            mode = i.external_attr >> 16
            if i.filename.endswith("/"):
                assert stat.S_ISDIR(mode) and (mode & 0o777) == 0o755, i.filename
            else:
                want_mode = 0o755 if i.filename.endswith("/run.sh") else 0o644
                assert stat.S_ISREG(mode) and (mode & 0o777) == want_mode, i.filename
        assert (next(i for i in infos if i.filename == top + "/run.sh").external_attr >> 16) & 0o111
        # 非 ASCII 文件名置 UTF-8 标志位
        shu = next(i for i in infos if i.filename.endswith("说明.txt"))
        assert shu.flag_bits & 0x800
        assert z.read(shu.filename) == INCLUDED["tasks/alpha/workspace/说明.txt"].encode("utf-8")
        assert z.read(top + "/SOURCE_COMMIT") == (head + "\n").encode("ascii")
        # 目录条目都写出来（含每个题目的 workspace/）
        assert top + "/tasks/alpha/workspace/" in nameset
        assert top + "/tasks/beta/workspace/" in nameset
        # 排除项：名字与内容都不能出现在包里
        for rel, marker in EXCLUDED.items():
            assert top + "/" + rel not in nameset, rel
            assert all(marker.encode("utf-8") not in z.read(n) for n in names if not n.endswith("/")), rel
        for rel in INCLUDED:
            assert top + "/" + rel in nameset, rel
        assert "INCLUDED_MARKER" in z.read(top + "/tasks/alpha/workspace/keep.txt").decode("utf-8")
        # 不含明文 hidden/、runs/、密钥/私钥/环境文件
        joined = "\n".join(names).lower()
        for bad in ("/hidden/", "/runs/", "/runs_pre/", "/raw/", "/baselines/", "/private/", "/secret/", ".key", ".env", "id_rsa", "id_ed25519"):
            assert bad not in joined, bad
        assert not any(n.startswith(top + "/hidden/") for n in names)
        assert not any("/hidden" in n for n in names)
    assert pack_package.verify(str(out1), top) == []


def test_mt_f2_release_manifest_mode_and_rejections(tmp_path):
    src = tmp_path / "msrc"
    src.mkdir()
    write(src / "VERSION", "9.9.9\n")
    write(src / "run.sh", "#!/bin/sh\necho ok\n")
    write(src / "tasks" / "alpha" / "workspace" / "说明.txt", "中文")
    paths = ["VERSION", "run.sh", "tasks/alpha/workspace/说明.txt"]
    manifest = {rel: sha((src / rel).read_bytes()) for rel in paths}
    # 被排除的条目即使不在源码里/哈希是假的也会被跳过
    manifest["runs/not-there.txt"] = "0" * 64
    manifest["tasks/know-ceval-x/workspace/secret.txt"] = "1" * 64
    mpath = tmp_path / "manifest.json"
    mpath.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "mout" / "dsh-bench-v9.9.9.zip"
    top = "dsh-bench-v9.9.9"
    n_dir, n_file, got_top = pack_package.pack(src, out, top=top, manifest=str(mpath))
    assert got_top == top and n_file == 3
    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
        assert top + "/run.sh" in names and top + "/tasks/alpha/workspace/说明.txt" in names
        assert top + "/SOURCE_COMMIT" not in names  # 清单模式不加 Git 信息；发布时由外部写 SOURCE_COMMIT.txt
        assert not any("not-there" in n or "know-ceval" in n for n in names)
    assert pack_package.verify(str(out), top) == []

    def bad_manifest(entries, tag):
        p = tmp_path / (tag + ".json")
        p.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
        return p

    with pytest.raises(ValueError, match="包含 VERSION"):
        list(pack_package._manifest_files(src, bad_manifest({"run.sh": sha((src / "run.sh").read_bytes())}, "no-ver")))
    wrong = dict(manifest)
    wrong["run.sh"] = "f" * 64
    with pytest.raises(ValueError, match="SHA-256 不匹配"):
        list(pack_package._manifest_files(src, bad_manifest(wrong, "wrong-hash")))
    with pytest.raises(ValueError, match="不是普通文件"):
        list(pack_package._manifest_files(src, bad_manifest({"VERSION": manifest["VERSION"], "tasks": "0" * 64}, "not-file")))
    with pytest.raises(ValueError, match="不安全的包内路径"):
        list(pack_package._manifest_files(src, bad_manifest({"VERSION": manifest["VERSION"], "../escape": "0" * 64}, "unsafe")))


def test_mt_f2_manifest_rejects_symlinks(tmp_path):
    src = tmp_path / "symsrc"
    src.mkdir()
    write(src / "VERSION", "9.9.9\n")
    try:
        os.symlink(src / "VERSION", src / "link.txt")
    except (OSError, NotImplementedError) as ex:
        pytest.skip(f"symlink creation not permitted: {ex}")
    mpath = tmp_path / "m.json"
    mpath.write_text(json.dumps({"VERSION": sha((src / "VERSION").read_bytes()),
                                 "link.txt": sha((src / "VERSION").read_bytes())}), encoding="utf-8")
    with pytest.raises(ValueError, match="不支持链接或联接"):
        list(pack_package._manifest_files(src, mpath))


def test_mt_f2_archive_symlink_is_rejected(tmp_path):
    p = tmp_path / "sym.zip"
    zi = zipfile.ZipInfo("top/link")
    zi.create_system = 3
    zi.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(p, "w") as z:
        z.writestr(zi, "target")
    with zipfile.ZipFile(p) as z:
        with pytest.raises(ValueError, match="符号链接"):
            list(pack_package._archive_files(z))


def _raw_zip(path, entries):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data, mode in entries:
            zi = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            zi.create_system = 3
            zi.external_attr = mode << 16
            z.writestr(zi, data)


def test_mt_f2_verify_failure_paths(tmp_path):
    top = "pkg"
    # 缺 run.sh
    p = tmp_path / "no-run.zip"
    _raw_zip(p, [(top + "/", b"", stat.S_IFDIR | 0o755), (top + "/tasks/a/", b"", stat.S_IFDIR | 0o755),
                 (top + "/tasks/a/workspace/", b"", stat.S_IFDIR | 0o755), (top + "/tasks/a/workspace/x.txt", b"x", stat.S_IFREG | 0o644)])
    bad = pack_package.verify(str(p), top)
    assert any("run.sh" in b for b in bad), bad
    # run.sh 没有可执行位
    p = tmp_path / "no-exec.zip"
    _raw_zip(p, [(top + "/", b"", stat.S_IFDIR | 0o755), (top + "/run.sh", b"#!/bin/sh\n", stat.S_IFREG | 0o644)])
    assert any("可执行权限位" in b for b in pack_package.verify(str(p), top))
    # 有任务目录但缺 workspace/ 目录条目
    p = tmp_path / "no-ws.zip"
    _raw_zip(p, [(top + "/", b"", stat.S_IFDIR | 0o755), (top + "/run.sh", b"#!/bin/sh\n", stat.S_IFREG | 0o755),
                 (top + "/tasks/a/", b"", stat.S_IFDIR | 0o755)])
    bad = pack_package.verify(str(p), top)
    assert any("缺 workspace/ 目录条目" in b and "a" in b for b in bad), bad


def test_mt_f2_verify_rejects_missing_utf8_flag(tmp_path, monkeypatch):
    top = "pkg"
    p = tmp_path / "noflag.zip"
    orig = zipfile.ZipInfo._encodeFilenameFlags

    def broken(self):
        return self.filename.encode("utf-8"), self.flag_bits & ~0x800

    monkeypatch.setattr(zipfile.ZipInfo, "_encodeFilenameFlags", broken)
    try:
        _raw_zip(p, [(top + "/", b"", stat.S_IFDIR | 0o755), (top + "/run.sh", b"#!/bin/sh\n", stat.S_IFREG | 0o755),
                     (top + "/tasks/a/", b"", stat.S_IFDIR | 0o755), (top + "/tasks/a/workspace/", b"", stat.S_IFDIR | 0o755),
                     (top + "/tasks/a/workspace/说明.txt", b"x", stat.S_IFREG | 0o644)])
    finally:
        monkeypatch.setattr(zipfile.ZipInfo, "_encodeFilenameFlags", orig)
    bad = pack_package.verify(str(p), top)
    assert any("UTF-8 标志位" in b for b in bad), bad


def test_mt_f2_check_zip_rejects_plaintext_hidden_runs_and_keys(tmp_path):
    top = "pkg"
    d = stat.S_IFDIR | 0o755
    f = stat.S_IFREG | 0o644
    p = tmp_path / "dirty.zip"
    _raw_zip(p, [
        (top + "/", b"", d), (top + "/run.sh", b"#!/bin/sh\n", stat.S_IFREG | 0o755),
        (top + "/tasks/a/hidden/", b"", d), (top + "/tasks/a/hidden/tests.json", b"{}", f),
        (top + "/runs/run.jsonl", b"{}", f), (top + "/server.key", b"k", f),
        (top + "/.env", b"SECRET=1", f), (top + "/id_rsa", b"k", f),
        (top + "/mem-bench/deploy/plugin_isolation.env.example", b"template", f),
    ])
    bad = check_package.check_zip(str(p))
    text = "\n".join(bad)
    for needle in ("hidden", "runs/run.jsonl", "server.key", "/.env", "id_rsa"):
        assert needle in text, (needle, bad)
    # 合法的 .env.example 模板、任务工作区 config.json 不误报
    clean = tmp_path / "clean.zip"
    _raw_zip(clean, [(top + "/", b"", d), (top + "/run.sh", b"#!/bin/sh\n", stat.S_IFREG | 0o755),
                     (top + "/tasks/a/workspace/", b"", d), (top + "/tasks/a/workspace/config.json", b"{}", f),
                     (top + "/mem-bench/deploy/plugin_isolation.env.example", b"template", f)])
    assert check_package.check_zip(str(clean)) == []


def test_mt_f2_main_writes_sha256sums_only_on_success(tmp_path, monkeypatch):
    src = tmp_path / "main-src"
    src.mkdir()
    write(src / "VERSION", "9.9.9\n")
    write(src / "run.sh", "#!/bin/sh\necho ok\n")
    write(src / "tasks" / "alpha" / "workspace" / "说明.txt", "中文")
    top = "dsh-bench-v9.9.9"
    paths = ["VERSION", "run.sh", "tasks/alpha/workspace/说明.txt"]
    manifest = {rel: sha((src / rel).read_bytes()) for rel in paths}
    mpath = tmp_path / "m.json"
    mpath.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(check_package, "check_pkg", lambda pkg, z=None, release=False: [])
    out = tmp_path / "out" / "dsh-bench-v9.9.9.zip"
    monkeypatch.setattr(sys, "argv", [str(TOOLS / "pack_package.py"), "--src", str(src), "--out", str(out),
                                      "--top", top, "--release-manifest", str(mpath), "--sha256"])
    assert pack_package.main() == 0
    sums = (out.parent / "SHA256SUMS.txt").read_text(encoding="utf-8")
    assert sums == f"{pack_package.sha256_file(out)}  {out.name}\n"

    # 失败路径（缺 run.sh 可执行位）不能写 SHA256SUMS.txt
    bad_src = tmp_path / "bad-src"
    bad_src.mkdir()
    write(bad_src / "VERSION", "9.9.9\n")
    write(bad_src / "tasks" / "alpha" / "workspace" / "x.txt", "x")
    bad_m = {"VERSION": sha((bad_src / "VERSION").read_bytes()),
             "tasks/alpha/workspace/x.txt": sha((bad_src / "tasks/alpha/workspace/x.txt").read_bytes())}
    bm = tmp_path / "bm.json"
    bm.write_text(json.dumps(bad_m), encoding="utf-8")
    out2 = tmp_path / "out2" / "dsh-bench-v9.9.9.zip"
    monkeypatch.setattr(sys, "argv", [str(TOOLS / "pack_package.py"), "--src", str(bad_src), "--out", str(out2),
                                      "--top", top, "--release-manifest", str(bm), "--sha256"])
    assert pack_package.main() == 1
    assert not (out2.parent / "SHA256SUMS.txt").exists()


# ---------------------------------------------------------------- MT-F7 构建可复现性

def test_mt_f7_versions_are_pinned_and_documented():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    dockerfile = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    ci_text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    # README 的离线验收版本 = Dockerfile 默认 = CI 构建参数；不能再默认 latest
    assert "0.2.2-rc.5" in readme
    assert "ARG DSH_VERSION=0.2.2-rc.5" in dockerfile
    assert "DSH_VERSION=latest" not in dockerfile
    assert "--build-arg DSH_VERSION=0.2.2-rc.5" in ci_text
    assert "ARG NODE_IMAGE=node:24-bookworm-slim" in dockerfile and "FROM ${NODE_IMAGE}" in dockerfile
    # pip 直接依赖在 Dockerfile 与 requirements.txt 都有上界/精确版本
    assert "ARG PYTEST_VERSION=8.4.2" in dockerfile and "pytest==${PYTEST_VERSION}" in dockerfile
    assert "ARG OPENPYXL_VERSION=3.1.5" in dockerfile and "openpyxl==${OPENPYXL_VERSION}" in dockerfile
    reqs = [ln.split("#", 1)[0].strip() for ln in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()]
    reqs = [r for r in reqs if r]
    assert reqs
    for req in reqs:
        assert ("<" in req or "==" in req), req
    for name in ("openpyxl", "pytest", "pyyaml", "matplotlib", "zstandard"):
        assert any(r.startswith(name) for r in reqs), name
    # nodekit 直接依赖精确版本，不用 ^ / ~ / >= 漂移
    deps = json.loads((ROOT / "docker" / "nodekit-package.json").read_text(encoding="utf-8"))["devDependencies"]
    assert deps
    for name, ver in deps.items():
        assert re.fullmatch(r"\d+\.\d+\.\d+", ver), (name, ver)
    # 可复现性说明文档存在且被 README 引用
    doc = ROOT / "docker" / "README.md"
    assert doc.is_file() and "0.2.2-rc.5" in doc.read_text(encoding="utf-8")
    assert "docker/README.md" in readme


# ---------------------------------------------------------------- MT-F1 / MT-F2 工作流门禁

def test_mt_f1_ci_runs_full_mem_bench_matrix_and_strict_merge():
    doc = wf("ci.yml")
    jobs = doc["jobs"]
    bench = [j for j in jobs.values() if "cli.py check-modules" in job_runs(j) and "--list" not in job_runs(j)]
    assert bench, "ci.yml 缺少运行 mem-bench 全量 check-modules 的 job"
    assert any("ubuntu" in str(j.get("strategy", {}).get("matrix", {}).get("os", "")) and
               "windows" in str(j.get("strategy", {}).get("matrix", {}).get("os", "")) for j in bench), bench
    names = check_package.ci_expected_jobs(str(ROOT))
    for j in bench:
        assert j.get("name") in names
    merged = [j for j in jobs.values() if "--merge" in job_runs(j)]
    assert merged and any("--require-all" in job_runs(j) for j in merged)
    for j in merged:
        text = job_runs(j)
        assert "modules.json" in text and "state" in text and "passed" in text
        assert "counts" in text and "skip" in text and "fail" in text and "error" in text
        assert j.get("needs")


def test_mt_f1_release_depends_on_and_validates_mem_bench():
    doc = wf("release.yml")
    jobs = doc["jobs"]
    build = jobs["build-and-publish"]
    needs = build.get("needs")
    needs = [needs] if isinstance(needs, str) else list(needs or [])
    bench = [k for k, j in jobs.items() if "cli.py check-modules" in job_runs(j) and "--list" not in job_runs(j)]
    assert bench, "release.yml 没有自行运行 mem-bench 全量回归的 job"
    assert any("ubuntu" in str(jobs[k].get("strategy", {}).get("matrix", {}).get("os", "")) and
               "windows" in str(jobs[k].get("strategy", {}).get("matrix", {}).get("os", "")) for k in bench)
    merged = [k for k, j in jobs.items() if "--merge" in job_runs(j)]
    assert merged, "release.yml 没有合并两端 mem-bench 报告的 job"
    for k in bench + merged:
        assert k in needs, (k, needs)
    merge_text = job_runs(jobs[merged[0]])
    assert "--require-all" in merge_text and "modules.json" in merge_text
    for token in ("state", "passed", "counts", "skip", "fail", "error", "inputs", "Linux", "Windows"):
        assert token in merge_text, token
    # build job 不能只靠 needs：要在发布前步骤里显式复验同一套打包门禁
    build_runs = job_runs(build)
    assert "python tools/check_package.py --versions-only --release" in build_runs
    assert "python tools/pack_package.py" in build_runs and "--sha256" in build_runs
    assert "python tools/check_package.py --zip" in build_runs
    assert "sha256sum -c SHA256SUMS.txt" in build_runs


def test_mt_f2_ci_actually_packs_and_release_reuses_gate():
    ci = wf("ci.yml")
    jobs = ci["jobs"]
    pack_jobs = [j for j in jobs.values() if "python tools/pack_package.py" in job_runs(j)]
    assert pack_jobs, "CI 必须实际调用 pack_package.py 打包"
    text = job_runs(pack_jobs[0])
    assert text.count("python tools/pack_package.py") >= 2, "CI 要打包两次比对确定性"
    assert "cmp " in text and "sha256sum -c SHA256SUMS.txt" in text and "python tools/check_package.py --zip" in text
    assert "pytest -q tests/" in job_runs(pack_jobs[0])
    rel = wf("release.yml")
    build_runs = job_runs(rel["jobs"]["build-and-publish"])
    assert "python tools/pack_package.py" in build_runs
    assert "python tools/check_package.py --zip" in build_runs
    assert "sha256sum -c SHA256SUMS.txt" in build_runs
    assert build_runs.count("python tools/pack_package.py") >= 2, "release 复用同一确定性门禁"



# ---------------------------------------------------------------- 跨域文档口径（RT-05/RT-09/RT-10/S-F5/C-F01/CI）

def test_cross_domain_docs_match_final_behavior():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    contrib = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    design = (ROOT / "docs" / "design.md").read_text(encoding="utf-8")
    # RT-09：包内路径（block 与 suspect）开跑前直接拒绝
    assert "开跑前直接拒绝" in readme
    # RT-05：密钥不再声称只靠 -e 名字覆盖所有凭据；extra_headers/userinfo 走宿主私有 0600 文件
    assert "只以 `-e 名字` 经 docker CLI 进程环境传递" in readme
    assert "0600" in readme and "Config.Args" in readme
    assert "当前路由的密钥只以 `-e 名字` 传递" not in readme
    # RT-10：通行证/实验 id 绑定已安装插件与预设内容、放行表、题集/题面指纹
    for key in ("已安装插件/预设内容", "放行表", "题集/题面指纹"):
        assert key in readme, key
    # S-F5：综合分口径与 design.md / scorecard.py 一致
    assert "只对本次有题的内置维度等权平均" in readme and "不按题数加权" in readme
    assert "只平均本次有题的内置维度" in design and "等权、不按题数加权" in design
    assert "4 个内置维度各 25%" not in (ROOT / "bench" / "scorecard.py").read_text(encoding="utf-8")
    # MT-F4：until 语义（DSH 命名空间、复核上限、到期 fail-closed）
    assert "DSH 版本命名空间" in readme and "fail-closed" in readme
    # C-F01：不再保留不实的「其余 19 道已逐格扫描」结论
    assert "其余 19 道 SSB 题已逐格扫描，没有同类问题" not in changelog
    assert "并未逐格扫描其余 19 道" in changelog
    # CI 声明与实际一致：不再声称「所有检查均在 CI 自动运行」，改为准确列举 CI 与本地边界
    assert "所有检查均在 GitHub Actions CI" not in contrib
    assert "CI 实际跑什么" in contrib and "CI 不替代的本地/发布检查" in contrib
    assert "mutation_v26.py fast N20" in contrib
    assert "--tasks 44 --three-arm" in contrib
    # mem-lab 结果边界
    assert "作者自报" in readme and "未独立复核" in readme
