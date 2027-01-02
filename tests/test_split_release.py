"""Inspect the actual distributions and move answer artifacts between isolated CLI processes."""
from collections import Counter
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "bench"), str(ROOT / "tools")]
import answers, exchange, external_suite, grade_runs, handoff, pack_package, pack_split, prompting, suites  # noqa: E402


def cli(root, *args, ok=True, script="exchange.py"):
    p = subprocess.run([sys.executable, "-X", "utf8", str(root / "bench" / script), *args],
                       cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=90)
    assert (p.returncode == 0) == ok, (p.stdout, p.stderr)
    return p.stdout + p.stderr


@pytest.fixture(scope="module")
def kits(tmp_path_factory):
    def read(path):
        return b"a" * 40 if path == "SOURCE_COMMIT" else (ROOT / path).read_bytes()

    side = tmp_path_factory.mktemp("packs")
    pair = pack_split.build(read, side / "build")
    again = pack_split.build(read, side / "again")
    for path, other in zip(pair, again):
        assert path.read_bytes() == other.read_bytes()
        with zipfile.ZipFile(path) as z:
            z.extractall(side)
    return tuple(side / path.stem for path in pair)


@pytest.mark.parametrize("version, commit", [
    ("1.4.0", "052fc03dbab1fa9d6246b5ae21d8fbc32e1bc403"),
    ("1.4.1", "6ad8aa9e4b2174657e657f254b5c0a390bb3ca40"),
    ("1.5.0", "513dd8f1e5a1c1a5d16ae51f0e18b53dc61dede5"),
])
def test_legacy_split_release(tmp_path, version, commit):
    # Extracted releases and shallow clones may lack the historical sources.
    tag = f"v{version}"
    ref = "refs/tags/" + tag
    if not (ROOT / ".git").exists() or subprocess.run(
            ["git", "show-ref", "--quiet", "--verify", ref], cwd=ROOT).returncode:
        pytest.skip(f"requires {tag} in a Git checkout")
    assert pack_package._source_commit(ROOT, ref) == commit
    full = tmp_path / f"dsh-bench-{tag}.zip"
    pack_package.pack(ROOT, full, ref=commit)
    with zipfile.ZipFile(full) as z:
        code = (full.stem + "/bench/", full.stem + "/tools/", full.stem + "/VERSION")
        z.extractall(tmp_path, [p for p in z.namelist() if p.startswith(code)])
        rebuilt = pack_split.build(lambda path: z.read(f"{full.stem}/{path}"), tmp_path / "rebuilt")
    # Run the original packer in a fresh process to avoid reusing current modules.
    subprocess.run([sys.executable, "-B", "-X", "utf8", "tools/pack_split.py", "--zip", full],
                   cwd=tmp_path / full.stem, check=True, timeout=90)
    assert {kit.stem for kit in rebuilt} == {full.stem + "-test", full.stem + "-grader"}
    for kit in rebuilt:
        assert kit.read_bytes() == (tmp_path / kit.name).read_bytes()
        with zipfile.ZipFile(kit) as z:
            z.extractall(tmp_path)
            assert sum(p.endswith("/task.json") for p in z.namelist()) == (12 if version == "1.5.0" else 8)
        assert commit in cli(tmp_path / kit.stem, "verify")


def test_current_split_requires_v7(tmp_path):
    def read(path):
        if path == "SOURCE_COMMIT":
            return b"a" * 40
        if path == "suites/agent-v7.json":
            raise KeyError(path)
        return (ROOT / path).read_bytes()

    with pytest.raises(KeyError, match="agent-v7"):
        pack_split.build(read, tmp_path)


def test_unknown_split_layout(tmp_path):
    def read(path):
        if path == "SOURCE_COMMIT":
            return b"a" * 40
        if path == "VERSION":
            return b"99.0.0"
        return (ROOT / path).read_bytes()

    with pytest.raises(ValueError, match="对应版本"):
        pack_split.build(read, tmp_path)
    assert not list(tmp_path.glob("*.zip"))


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("missing, reason", [
    ("suites/agent-v7.json", "agent-v7"),
    ("prompts/code_repo.md", "code_repo"),
    ("tasks/code-repo-switchboard-24/task.json", "题目与题单不符"),
])
def test_incomplete_split_manifest(kits, tmp_path, index, missing, reason):
    # An older packer can write consistent hashes for an incomplete kit.
    root = tmp_path / "kit"
    shutil.copytree(kits[index], root)
    manifest = root / "distribution.json"
    info = json.loads(manifest.read_bytes())
    del info["files"][missing]
    (root / missing).unlink()
    manifest.write_bytes(pack_split.encode(info))
    assert reason in cli(root, "verify", ok=False)
    if index == 0 and missing == "suites/agent-v7.json":
        assert reason in cli(root, "suites", script="bench.py", ok=False)


@pytest.mark.parametrize("index", [0, 1])
def test_v7_incomplete_project_declaration(kits, tmp_path, index):
    root = tmp_path / "kit"
    shutil.copytree(kits[index], root)
    manifest = root / "distribution.json"
    info = json.loads(manifest.read_bytes())
    path = "tasks/code-repo-switchboard-24/task.json"
    task = json.loads((root / path).read_bytes())
    task["submission_files"].remove("gateway/views.py")
    (root / path).write_bytes(pack_split.encode(task))
    info["files"][path] = exchange.sha((root / path).read_bytes())
    manifest.write_bytes(pack_split.encode(info))
    assert "工程交付清单与源码不符" in cli(root, "verify", ok=False)
    if index == 0:
        assert "工程交付清单与源码不符" in cli(root, "suites", script="bench.py", ok=False)


def test_sample_size_preserves_test_kit(kits, tmp_path, monkeypatch):
    # 使用普通 CLI 的缓存设置，且不让一次写入污染共用分包的其他测试。
    root = shutil.copytree(kits[0], tmp_path / "kit")
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    monkeypatch.delenv("PYTHONPYCACHEPREFIX", raising=False)
    n = len(suites.load_suite("v2-core")["task_ids"])
    assert f"题数 {n}，" in cli(root, "--sims", "2", script="sample_size.py")
    assert not (root / "bench" / "__pycache__").exists()
    cli(root, "verify")


def test_split_allowlist_and_equivalence(kits, monkeypatch):
    test, grader = kits
    mini, focus, v7 = [suites.load_suite(name)["task_ids"] for name in exchange.SUITES]
    assert focus[:4] == mini and len(focus) == len(set(focus)) == 8
    assert len(v7) == 4 and len(set(focus + v7)) == 12
    for root in kits:
        cli(root, "verify")
        assert not any((root / d).exists() for d in ("tests", "tools", "runs", "mem-bench", "config.json"))
        assert {p.name for p in (root / "tasks").iterdir() if p.is_dir()} == set(focus + v7)
    for name in ("_answers.bin", "grade.py", "answers.py", "grade_runs.py", "hidden", "reference",
                 "golden.xlsx", "expected.json", "tests.json", "selftest.py"):
        assert not list(test.rglob(name)), name
    assert not (grader / "bench/usage_proxy.py").exists()
    for dependency in ("bench/request_quality.py", "bench/flash_compaction.json"):
        assert (test / dependency).read_bytes() == (ROOT / dependency).read_bytes()
        assert not (grader / dependency).exists()
    assert not (test / "suites/v2-core.json").exists()
    with zipfile.ZipFile(io.BytesIO(answers._xor((grader / "tasks/_answers.bin").read_bytes()))) as z:
        assert {n.split("/")[0] for n in z.namelist()} == set(focus + v7)
    for ids, revisions in ((mini, 1), (focus, 4), (v7, 2)):
        tasks = [external_suite.load_task_dir(test / "tasks" / tid) for tid in ids]
        assert sorted(Counter(t["dimension"] for t in tasks).values()) == [len(ids) // 4] * 4
        assert sum("revision_prompt" in t for t in tasks) == revisions
        assert len({t["cluster"] for t in tasks}) == len(ids)
        original = [prompting.render(t) for t in tasks]
        with monkeypatch.context() as mp:
            mp.setattr(prompting, "PROMPTS", str(test / "prompts"))
            assert [prompting.render(t) for t in tasks] == original
    names = cli(test, "suites", script="bench.py")
    assert all(suite in names for suite in exchange.SUITES)
    help_text = cli(test, "pre", "--help", script="bench.py")
    assert all(suite in help_text for suite in exchange.SUITES)
    assert "--batch" not in help_text and "--suite-dir" not in help_text
    cli(test, "pre", "--suite", "agent-v6", script="bench.py", ok=False)
    cli(test, "grade", script="bench.py", ok=False)
    cli(test, "score", ok=False)
    cli(grader, "export", ok=False)


def prepare(kits, folder, suite="agent-mini"):
    test, _ = kits
    runs = folder / "runs_pre"
    ledger, payload = [], {}
    cfg = folder / "cfg.json"
    cfg.write_text('{"base_arm":"std","pre_repeats":1,"api_key":"NEVER_SEND"}', encoding="utf-8")
    for i, (tid, (task, fp)) in enumerate(exchange.catalog(suite).items()):
        rid = f"{i:012x}"
        work = runs / "_logs" / rid / "work"
        work.mkdir(parents=True)
        (work / "private.log").write_bytes(b"NEVER_SEND")
        (work.parent / "session.json").write_bytes(b"NEVER_SEND")
        if task["grader"] == "repo_python":
            hidden = answers.hidden_from_pack(ROOT / "tasks", tid)
            for name in exchange.filenames(task):
                path = work / name
                path.parent.mkdir(exist_ok=True)
                (path.parent / "notes.py").write_bytes(b"NEVER_SEND")
                source = (ROOT / "tasks" / tid / "workspace" / name).read_bytes()
                payload[f"{rid}/{name}"] = hidden.get(f"reference/{name}", source)
                path.write_bytes(payload[f"{rid}/{name}"])
        elif task.get("revision_prompt"):
            name = "delivery.json"
            # A valid runner-sealed answer. A timeout still counts as a failure.
            obj = json.loads(answers.hidden_from_pack(ROOT / "tasks", tid)["expected.json"])["json"]
            payload[f"{rid}/{name}"] = json.dumps(obj).encode()
            (work / name).write_bytes(payload[f"{rid}/{name}"])
        ledger.append(dict(task_id=tid, rid=rid, rep=0, arm="std", model="model", task_sha=fp,
                           experiment={"id": "b" * 24, "upstream": "NEVER_SEND"}, status="ok", wall_s=1,
                           graded=True, events={"text": "NEVER_SEND"}, provider_msg="NEVER_SEND"))
    path = runs / "attempts_std_r0.jsonl"
    output = folder / "submission.zip"

    def export(rows, ok=True):
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return cli(test, "export", "--suite", suite, "--config", cfg, "--runs", runs, "--out", output, ok=ok)

    return ledger, export, output, payload


def test_cross_machine_grading(kits, tmp_path):
    _, grader = kits
    rows, export, output, payload = prepare(kits, tmp_path)
    rows[0]["status"] = "timeout"
    rows[1]["unverified"] = True
    export(rows)
    assert b"NEVER_SEND" not in output.read_bytes()
    with zipfile.ZipFile(output) as z:
        assert set(z.namelist()) == set(payload) | {"submission.json"}
    cli(grader, "score", output, "--check")
    scores = tmp_path / "scores.json"
    assert "分包目录外" in cli(grader, "score", output, "--host", "--out", grader / "scores.json", ok=False)
    assert "分包目录外" in cli(kits[0], "export", "--out", kits[0] / "mini.zip", ok=False)
    cli(grader, "score", output, "--host", "--out", scores)
    result = json.loads(scores.read_bytes())
    assert (result["total"], result["passed"], result["flagged"]) == (4, 1, True)
    assert result["entries"][0]["status"] == "timeout"
    for row in result["entries"]:
        tdir = ROOT / "tasks" / row["task_id"]
        assert row["grading_id"] == grade_runs._expected_grading_id(str(tdir))
        assert row["task_sha"] == external_suite.task_fingerprint(external_suite.load_task_dir(tdir))
        assert row["public_task_sha"] != row["task_sha"]
    assert "已存在" in cli(grader, "score", output, "--host", "--out", scores, ok=False)


def test_v7_project_submission(kits, tmp_path):
    _, grader = kits
    rows, export, output, payload = prepare(kits, tmp_path, "agent-v7")
    assert "0 份未交文件" in export(rows)
    assert b"NEVER_SEND" not in output.read_bytes()
    with zipfile.ZipFile(output) as z:
        assert set(z.namelist()) == set(payload) | {"submission.json"}
        assert len(payload) == 6
        doc = z.read("submission.json")
    scores = tmp_path / "v7.json"
    cli(grader, "score", output, "--host", "--out", scores)
    result = json.loads(scores.read_bytes())
    assert (result["passed"], result["total"]) == (4, 4)
    for row in result["entries"]:
        tdir = ROOT / "tasks" / row["task_id"]
        assert row["grading_id"] == grade_runs._expected_grading_id(str(tdir))

    short = tmp_path / "incomplete.zip"
    with zipfile.ZipFile(short, "w") as z:
        z.writestr("submission.json", doc)
        for name, data in payload.items():
            if not name.endswith("/gateway/views.py"):
                z.writestr(name, data)
    assert "摘要不符" in cli(grader, "score", short, "--check", ok=False)

    # A partial project is never a valid transfer, even with a matching partial digest.
    manifest = json.loads(doc)
    rid = rows[0]["rid"]
    part = {p: b for p, b in payload.items() if not p.endswith("/gateway/views.py")}
    hashes = {p.split("/", 1)[1]: exchange.sha(b) for p, b in part.items() if p.startswith(rid + "/")}
    for digest in (None, exchange.sha(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode())):
        manifest["entries"][0]["sha256"] = digest
        with zipfile.ZipFile(short, "w") as z:
            z.writestr("submission.json", json.dumps(manifest))
            for name, data in part.items():
                z.writestr(name, data)
        assert "摘要不符" in cli(grader, "score", short, "--check", ok=False)

    # A missing directory at hand-in is a failed answer, not a broken transfer.
    output.unlink()
    shutil.rmtree(tmp_path / "runs_pre" / "_logs" / rows[0]["rid"] / "work" / "gateway")
    assert "1 份未交文件" in export(rows)
    cli(grader, "score", output, "--host", "--out", tmp_path / "missing.json")
    missing = json.loads((tmp_path / "missing.json").read_bytes())
    assert (missing["passed"], missing["total"]) == (3, 4)


@pytest.mark.parametrize("index, fault", [
    (0, "missing"), (0, "parent_file"), (0, "directory"), (0, "oversize"),
    (3, "directory"), (3, "oversize"),
])
def test_v7_invalid_project_counts_as_one_missing_answer(kits, tmp_path, index, fault):
    rows, export, output, payload = prepare(kits, tmp_path, "agent-v7")
    row = rows[index]
    work = tmp_path / "runs_pre/_logs" / row["rid"] / "work"
    # views.py is unused by the reference but still required. It is collected last.
    source = work / ("gateway/views.py" if index == 0 else "reconcile.py")
    source.unlink()
    if fault == "parent_file":
        shutil.rmtree(source.parent)
        source.parent.write_bytes(b"NEVER_SEND")
    elif fault == "directory":
        source.mkdir()
        (source / "note.txt").write_bytes(b"NEVER_SEND")
    elif fault == "oversize":
        with source.open("wb") as f:
            f.truncate(handoff.MAX_FILE + 1)
    message = export(rows)
    assert "1 份未交文件" in message
    if fault != "missing":
        assert row["task_id"] in message and "按未交处理" in message
    assert b"NEVER_SEND" not in output.read_bytes()
    with zipfile.ZipFile(output) as z:
        kept = {name for name in payload if not name.startswith(row["rid"] + "/")}
        assert set(z.namelist()) == kept | {"submission.json"}
        assert json.loads(z.read("submission.json"))["entries"][index]["sha256"] is None
    cli(kits[1], "score", output, "--check")
    scores = tmp_path / "scores.json"
    cli(kits[1], "score", output, "--host", "--out", scores)
    doc = json.loads(scores.read_bytes())
    assert (doc["passed"], doc["total"]) == (3, 4)
    full = grade_runs.grade_one(dict(row, task_sha=None), str(ROOT / "tasks"), str(tmp_path / "runs_pre"))
    split = doc["entries"][index]
    assert full["pass"] is split["pass"] is False
    assert full["frac"] == split["frac"] == 0
    assert full["grading_id"] == split["grading_id"]


def test_v7_archive_errors_still_block_export(kits, tmp_path):
    rows, export, output, _ = prepare(kits, tmp_path, "agent-v7")
    work = tmp_path / "runs_pre/_logs" / rows[0]["rid"] / "work"
    assert "归档异常" in export([dict(rows[0], archive_issues=["work"]), *rows[1:]], ok=False)
    os.link(work / "gateway/service.py", tmp_path / "alias.py")
    assert "单独的普通文件" in export(rows, ok=False)
    assert not output.exists()


def test_v7_project_accepts_exact_file_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(handoff, "MAX_FILE", 4)
    path = tmp_path / "example.py"
    task = {"submission_files": [path.name]}
    path.write_bytes(b"pass")
    assert handoff.read_project(tmp_path, task) == {path.name: b"pass"}
    path.write_bytes(b"pass\n")
    with pytest.raises(handoff.InvalidDelivery, match="交付物过大"):
        handoff.read_project(tmp_path, task)


def test_v7_undeclared_dependencies(kits, tmp_path):
    rows, export, output, _ = prepare(kits, tmp_path, "agent-v7")
    runs = tmp_path / "runs_pre"
    for i, name in ((0, "gateway/service.py"), (3, "reconcile.py")):
        src = runs / "_logs" / rows[i]["rid"] / "work" / name
        src.rename(src.with_name("extra_implementation.py"))
        src.write_text("from " + ("." if i == 0 else "") + "extra_implementation import *\n", encoding="utf-8")
    assert "0 份未交文件" in export(rows)
    scores = tmp_path / "scores.json"
    cli(kits[1], "score", output, "--host", "--out", scores)
    doc = json.loads(scores.read_bytes())
    assert (doc["passed"], doc["total"]) == (2, 4)
    for i in (0, 3):
        full = grade_runs.grade_one(dict(rows[i], task_sha=None), str(ROOT / "tasks"), str(runs))
        assert full["pass"] is doc["entries"][i]["pass"] is False
        assert full["frac"] == doc["entries"][i]["frac"] == 0
        assert full["grading_id"] == doc["entries"][i]["grading_id"]


@pytest.mark.parametrize("files", [[], ["../bad.py"], ["p/q/x.py"], ["x.py", "X.py"], ["/tmp/a.py"], "x.py"])
def test_invalid_project_paths(files):
    with pytest.raises(ValueError, match="工程交付文件清单"):
        handoff.project_files({"submission_files": files})


def test_no_selective_export_or_mixing(kits, tmp_path):
    rows, export, output, _ = prepare(kits, tmp_path)
    assert "缺少" in export(rows[:-1], ok=False)
    assert "重复" in export(rows + rows[:1], ok=False)
    assert "缺少" in export([dict(rows[0], status="provider_error"), *rows[1:]], ok=False)
    assert "指纹" in export([dict(rows[0], task_sha="bad"), *rows[1:]], ok=False)
    assert "实验" in export([dict(rows[0], experiment={"id": "c" * 24}), *rows[1:]], ok=False)
    assert "归档" in export([dict(rows[0], leak_suspect=True), *rows[1:]], ok=False)
    assert "归档" in export([dict(rows[0], rid="f" * 12), *rows[1:]], ok=False)
    sealed = tmp_path / "runs_pre" / "_logs" / rows[2]["rid"] / "work" / "delivery.json"
    sealed.unlink()
    assert "封存" in export(rows, ok=False)
    assert not output.exists()


def test_reject_tampered_transfer(kits, tmp_path, monkeypatch):
    _, grader = kits
    rows, export, output, payload = prepare(kits, tmp_path)
    export(rows)
    with zipfile.ZipFile(output) as z:
        original = json.loads(z.read("submission.json"))
    monkeypatch.setattr(exchange, "ROOT", grader)
    info = exchange.verify("grader")
    name = next(iter(payload))
    for change in ("commit", "test_id", "version", "rep", "rid", "extra", "link", "hash", "missing", "fields"):
        doc = json.loads(json.dumps(original))
        row = doc["entries"][1]
        if change in ("commit", "test_id", "version"):
            doc[change] = "wrong"
        if change == "rep":
            row["rep"] = False
        if change == "rid":
            row["rid"] = doc["entries"][0]["rid"]
        if change == "fields":
            row["pass"] = True
        path = tmp_path / f"{change}.zip"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("submission.json", json.dumps(doc))
            if change == "extra":
                z.writestr("../outside", "unexpected")
            if change != "missing":
                member = zipfile.ZipInfo(name)
                if change == "link":
                    member.external_attr = stat.S_IFLNK << 16
                z.writestr(member, b"wrong" if change == "hash" else payload[name])
        with pytest.raises(ValueError):
            exchange.load_submission(path, info)
    assert not (tmp_path / "outside").exists()


def test_modified_distribution_rejected(kits, tmp_path):
    test, _ = kits
    copy = tmp_path / "kit"
    shutil.copytree(test, copy)
    p = copy / "prompts/common.md"
    before = p.read_bytes()
    p.write_bytes(before + b"!")
    assert "校验失败" in cli(copy, "verify", ok=False)
    p.write_bytes(before)
    (copy / "tasks/_answers.bin").write_bytes(b"collision")
    assert "额外" in cli(copy, "verify", ok=False)
    manifest = json.loads((copy / "distribution.json").read_bytes())
    assert manifest["files"]["prompts/common.md"] == hashlib.sha256(before).hexdigest()


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("extra", ["_answers.bin", "bench/unlisted_extra.py", "bench/hashlib.py", "extra/a"])
def test_v140_clean_tree_before_import(kits, tmp_path, index, extra):
    root = tmp_path / "kit"
    shutil.copytree(kits[index], root)
    dest = root / extra
    dest.parent.mkdir(exist_ok=True)
    dest.write_text("raise RuntimeError('module should never load')", encoding="utf8")
    assert "额外" in cli(root, "verify", ok=False)
    if not index:
        assert "额外" in cli(root, "suites", ok=False, script="bench.py")
