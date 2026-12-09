#!/usr/bin/env python3
"""打包体检：检查 zip 本身和题包内部是否自洽（不跑模型）。

查这些事：
  1. 压缩包里每个非 ASCII 文件名都置了 UTF-8 标志位（0x800）——否则解压出来就是乱码，
     office-self-organize 这种按精确路径比对的题会两个臂一起全错；
  2. 每道题的 hidden/ 都在 _answers.bin 里（缺了就是“判分器必崩”，会被当成坏题剔除）；
  3. manifest 与实际题目目录一致（题数、role）；
  4. 每道题的题面都能渲染、模板变量都填上了；
  5. 版本一致：README 的「版本：」行、下载示例里的 dsh-bench-vX.Y.Z、标题 vX.Y 与 CHANGELOG 顶部条目都和 VERSION 一致（下游 #7）；
  6. 第三方许可证全文（LICENSES/）都在，打成 zip 后也都在（审计 S-23）；
  7. README / THIRD-PARTY-DATA 里的题量口径与实际题目一致（随包 170 = 候选池 160 + 插件压测 10，+ C-Eval 8 = 178，下游 #14）。

另有发版门禁：python tools/check_package.py --require-ci-green <提交> --repo <owner/repo>
  核对该提交上 ci.yml 已有一次全部 job 成功的运行（release.yml 调用，门禁不弱于 CI）。

用法：python tools/check_package.py [--zip dsh-bench-v<版本>.zip] [--pkg <包目录>] [--versions-only]
"""
import argparse, csv, json, os, re, sys, urllib.request, zipfile

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)


def check_zip(path):
    bad = []
    z = zipfile.ZipFile(path)
    infos = z.infolist()
    nonascii = [i for i in infos if any(ord(c) > 127 for c in i.filename)]
    for i in nonascii:
        if not (i.flag_bits & 0x800):
            bad.append(f"未置 UTF-8 标志位：{i.filename!r}")
    utf8_ok = len(nonascii) - len(bad)
    print(f"  zip 条目 {len(infos)}，非 ASCII 名 {len(nonascii)}，其中标志位正确 {utf8_ok}")
    return bad


REQUIRED_LICENSES = ("LICENSE", "NOTICE", "THIRD-PARTY-DATA.md", "LICENSES/Apache-2.0.txt",
                     "LICENSES/MIT-Exercism.txt", "LICENSES/MIT-MMLU-Pro.txt", "LICENSES/CC-BY-SA-4.0.txt")
LICENSE_MARKERS = {"LICENSES/Apache-2.0.txt": "Apache License", "LICENSES/MIT-Exercism.txt": "Permission is hereby granted",
                   "LICENSES/MIT-MMLU-Pro.txt": "Permission is hereby granted",
                   "LICENSES/CC-BY-SA-4.0.txt": "Attribution-ShareAlike 4.0 International"}


def _read(pkg, rel):
    with open(os.path.join(pkg, *rel.split("/")), encoding="utf-8") as f:
        return f.read()


def check_versions(pkg, release=False):
    """README / CHANGELOG 与 VERSION 一致（下游 #7）。release=True（发版时）还要求 CHANGELOG 顶部就是该版本，
    不能还是 Unreleased。"""
    bad = []
    try:
        ver = _read(pkg, "VERSION").strip()
        readme = _read(pkg, "README.md")
    except OSError as ex:
        return [f"读不到 VERSION / README.md：{ex}"]
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[.-][A-Za-z0-9]+)*", ver):
        bad.append(f"VERSION 格式不对：{ver!r}")
    m = re.search(r"^版本：`([^`]+)`", readme, re.M)
    if not m:
        bad.append("README.md 缺少「版本：`X.Y.Z`」这一行")
    elif m.group(1) != ver:
        bad.append(f"README.md 写的版本是 {m.group(1)}，VERSION 是 {ver}")
    for other in sorted(set(re.findall(r"dsh-bench-v(\d+\.\d+\.\d+[0-9A-Za-z.-]*?)(?:\.zip|/|\s|`|$)", readme)) - {ver}):
        bad.append(f"README.md 的下载/目录示例写的是 dsh-bench-v{other}，与 VERSION {ver} 不一致")
    t = re.search(r"^# DSH-Bench v(\d+(?:\.\d+)*)", readme, re.M)
    if t and not (ver == t.group(1) or ver.startswith(t.group(1) + ".")):
        bad.append(f"README.md 标题版本 v{t.group(1)} 与 VERSION {ver} 不一致")
    try:
        heads = re.findall(r"^## +v?(\S+)", _read(pkg, "CHANGELOG.md"), re.M)
        if release and heads and heads[0].lower().startswith("unreleased"):
            bad.append(f"CHANGELOG.md 顶部还是 Unreleased：发 {ver} 前先把它改成「## {ver}」")
        versioned = next((h for h in heads if re.match(r"\d", h)), None)
        if versioned and versioned != ver:
            bad.append(f"CHANGELOG.md 最新版本条目是 {versioned}，VERSION 是 {ver}")
    except OSError:
        pass
    return bad


def check_licenses(pkg, z=None):
    """第三方许可证全文在仓库里、也在 zip 里（审计 S-23）。"""
    bad = []
    for rel in REQUIRED_LICENSES:
        path = os.path.join(pkg, *rel.split("/"))
        if not os.path.isfile(path) or os.path.getsize(path) < 200:
            bad.append(f"缺少许可文件或内容过短：{rel}")
        elif rel in LICENSE_MARKERS and LICENSE_MARKERS[rel] not in _read(pkg, rel):
            bad.append(f"{rel} 不是预期的许可证原文")
    if z is not None:
        tops = sorted({n.split("/")[0] for n in z.namelist() if "/" in n})
        prefix = (tops[0] + "/") if tops else ""
        names = set(z.namelist())
        lost = [rel for rel in REQUIRED_LICENSES if prefix + rel not in names]
        if lost:
            bad.append(f"zip 里缺许可文件：{lost}")
    return bad


def task_counts(pkg):
    """随包题数、候选池（main+reserve）、插件压测、只披露题号的题，以及完整题单。"""
    rows = list(csv.DictReader(open(os.path.join(pkg, "manifest", "manifest.csv"), encoding="utf-8-sig")))
    shipped = len(rows)
    pool = sum(r.get("role") in ("main", "reserve") for r in rows)
    try:
        up = json.load(open(os.path.join(pkg, "manifest", "upstream.json"), encoding="utf-8"))
        tasks = up.get("tasks") if isinstance(up, dict) else up
        withheld = len(tasks or [])
    except (OSError, ValueError):
        withheld = 0
    own = sum("CC0" in (r.get("license") or "") for r in rows)
    return {"shipped": shipped, "pool": pool, "suite": shipped - pool, "withheld": withheld, "full": shipped + withheld,
            "self": own, "third_party": shipped + withheld - own}


def check_counts(pkg):
    """题量口径（下游 #14 / 审计 S-18）：README 与 THIRD-PARTY-DATA 里出现的「N 道」只能是这几个数。"""
    bad = []
    try:
        c = task_counts(pkg)
    except OSError as ex:
        return [f"读不到 manifest：{ex}"]
    required = {c["shipped"], c["pool"], c["full"]}
    allowed = required | {c["third_party"]}
    for rel in ("README.md", "THIRD-PARTY-DATA.md"):
        try:
            text = _read(pkg, rel)
        except OSError:
            continue
        for n in sorted({int(x) for x in re.findall(r"(?<![\d.])(1\d\d) *道", text)} - allowed):
            bad.append(f"{rel} 写了「{n} 道」，与实际口径不符（随包 {c['shipped']} = 候选池 {c['pool']} + 插件压测 {c['suite']}，"
                       f"完整题单 {c['full']}）")
        for need in sorted(required):
            if str(need) not in text:
                bad.append(f"{rel} 没有写到 {need} 这个口径数（随包 {c['shipped']} / 候选池 {c['pool']} / 完整 {c['full']}）")
    return bad


def ci_verdict(expected_jobs, runs, jobs_by_run, sha):
    """纯判定：在 sha 上找一次 ci.yml 运行，要求 conclusion=success、全部 job 成功且覆盖 ci.yml 里的每个 job。
    返回 (ok, 说明)。"""
    cands = [r for r in runs if r.get("head_sha") == sha and r.get("status") == "completed"]
    if not cands:
        return False, f"提交 {sha[:12]} 上还没有跑完的 ci 运行：先在该提交上跑 CI（push 或 workflow_dispatch）并等它全绿再发版"
    reasons = []
    for run in sorted(cands, key=lambda r: r.get("run_number") or 0, reverse=True):
        rid = run.get("id")
        if run.get("conclusion") != "success":
            reasons.append(f"run {rid} 结论是 {run.get('conclusion')}")
            continue
        jobs = jobs_by_run.get(rid) or []
        not_ok = [j.get("name") for j in jobs if j.get("conclusion") != "success"]
        missing = [n for n in expected_jobs if not any(j.get("name") == n or str(j.get("name", "")).startswith(n + " (")
                                                         for j in jobs)]
        if not_ok or missing:
            reasons.append(f"run {rid}：未成功的 job {not_ok}，缺少的 job {missing}")
            continue
        return True, f"ci run {rid}（{run.get('html_url', '')}）在 {sha[:12]} 上全部 {len(jobs)} 个 job 成功"
    return False, "；".join(reasons)


def ci_expected_jobs(pkg):
    import yaml
    with open(os.path.join(pkg, ".github", "workflows", "ci.yml"), encoding="utf-8") as f:
        wf = yaml.safe_load(f)
    return [j.get("name") or k for k, j in (wf.get("jobs") or {}).items()]


def _gh(url, token):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                                               **({"Authorization": f"Bearer {token}"} if token else {})})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def require_ci_green(pkg, sha, repo, token, api="https://api.github.com"):
    runs = _gh(f"{api}/repos/{repo}/actions/workflows/ci.yml/runs?head_sha={sha}&per_page=50", token).get("workflow_runs", [])
    jobs = {}
    for r in runs:
        if r.get("head_sha") == sha and r.get("conclusion") == "success":
            jobs[r["id"]] = _gh(f"{api}/repos/{repo}/actions/runs/{r['id']}/jobs?per_page=100", token).get("jobs", [])
    return ci_verdict(ci_expected_jobs(pkg), runs, jobs, sha)


def check_pkg(pkg, z=None):
    bad = []
    bad += check_versions(pkg)
    bad += check_licenses(pkg, z)
    bad += check_counts(pkg)
    sys.path.insert(0, os.path.join(pkg, "bench"))
    import answers, prompting
    tasks = os.path.join(pkg, "tasks")
    zz = answers._load(tasks)
    packed = {n.split("/", 1)[0] for n in (zz.namelist() if zz else [])}
    tids = [d for d in sorted(os.listdir(tasks)) if os.path.isdir(os.path.join(tasks, d))]
    missing = [t for t in tids if t not in packed]
    if missing:
        bad.append(f"这些题没有答案包：{missing[:5]}")
    leaked = [t for t in tids if os.path.isdir(os.path.join(tasks, t, "hidden"))]
    if leaked:
        bad.append(f"这些题的 hidden/ 还是明文（应已 pack 掉）：{leaked[:5]}")
    nws = [t for t in tids if not os.path.isdir(os.path.join(tasks, t, "workspace"))]
    if nws:
        bad.append(f"这些题没有 workspace/ 目录（早期打包曾因此丢掉 24 个空目录，run_slot 会崩、整槽停机）：{nws[:5]}")
    # 逐题核对 workspace 文件清单与内容指纹（早期打包曾把 10 道长链路题的 workspace/config.json 当成
    # “本机配置”排除掉了，题目照样能跑，但 config 检查项变成不可能做对，长任务维度整体失真）
    fl_path = os.path.join(pkg, "manifest", "workspace_files.json")
    flist = json.load(open(fl_path, encoding="utf-8")) if os.path.exists(fl_path) else None
    if flist is None:
        bad.append("缺 manifest/workspace_files.json（逐题文件清单），无法确认题目文件齐全")
    else:
        import hashlib
        for t in tids:
            w = os.path.join(tasks, t, "workspace"); want = flist.get(t, {})
            have = {}
            for dp, dn, fn in os.walk(w):
                for f in fn:
                    fp = os.path.join(dp, f)
                    have[os.path.relpath(fp, w).replace(os.sep, "/")] = hashlib.sha256(open(fp, "rb").read()).hexdigest()[:16]
            lost = sorted(set(want) - set(have)); extra = sorted(set(have) - set(want))
            changed = sorted(k for k in set(want) & set(have) if want[k] != have[k])
            if lost or extra or changed:
                bad.append(f"{t}: 题目文件与清单不符 缺{lost[:3]} 多{extra[:3]} 改{changed[:3]}")
        if z is not None:
            tops = sorted({n.split("/")[0] for n in z.namelist() if "/" in n})
            pre = (tops[0] + "/") if tops else ""
            zn = set(z.namelist())
            zlost = [f"{t}/{f}" for t, fs in flist.items() for f in fs if f"{pre}tasks/{t}/workspace/{f}" not in zn]
            if zlost:
                bad.append(f"zip 里缺题目文件 {len(zlost)} 个，例如 {zlost[:3]}（检查打包脚本的排除规则）")
    rows = list(csv.DictReader(open(os.path.join(pkg, "manifest", "manifest.csv"), encoding="utf-8-sig")))
    if {r["task_id"] for r in rows} != set(tids):
        bad.append("manifest 与题目目录不一致（先跑 python bench/bench.py manifest）")
    for t in tids:
        tp = os.path.join(tasks, t, "task.json")
        try:
            task = json.load(open(tp, encoding="utf-8"))
            txt = prompting.render(task)
            if "{" in txt.split("交付要求：")[-1]:
                bad.append(f"{t}: 交付模板有没填上的变量")
        except Exception as ex:
            bad.append(f"{t}: 题面渲染失败 {ex!r}"[:160])
    if z is not None:
        tops = sorted({n.split("/")[0] for n in z.namelist() if "/" in n})
        prefix = (tops[0] + "/") if tops else ""
        names = set(z.namelist())
        nodir = [t for t in tids if f"{prefix}tasks/{t}/workspace/" not in names]
        if nodir:
            bad.append(f"zip 里缺 workspace/ 目录条目（空目录被丢）：{nodir[:5]}；用 python tools/pack_package.py 重新打包")
    print(f"  题目 {len(tids)} 道，答案包覆盖 {len(packed)} 道，manifest {len(rows)} 行")
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", default=None)
    ap.add_argument("--pkg", default=PKG)
    ap.add_argument("--versions-only", action="store_true", help="只核对版本一致性（README / CHANGELOG / VERSION）")
    ap.add_argument("--release", action="store_true", help="发版模式：CHANGELOG 顶部不能还是 Unreleased")
    ap.add_argument("--require-ci-green", metavar="SHA", help="发版门禁：该提交上 ci.yml 必须已有一次全部 job 成功的运行")
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"))
    a = ap.parse_args()
    if a.require_ci_green:
        if not a.repo:
            ap.error("--require-ci-green 需要 --repo owner/name（或 GITHUB_REPOSITORY）")
        ok, why = require_ci_green(a.pkg, a.require_ci_green, a.repo, os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"))
        print(("✔ " if ok else "✘ ") + why)
        return 0 if ok else 1
    if a.versions_only:
        bad = check_versions(a.pkg, release=a.release)
        for b in bad:
            print("  ✘ " + b)
        print("版本一致性：" + ("通过" if not bad else f"{len(bad)} 个问题"))
        return 0 if not bad else 1
    z = zipfile.ZipFile(a.zip) if a.zip else None
    bad = []
    if z is not None:
        bad += check_zip(a.zip)
    bad += check_pkg(a.pkg, z)
    for b in bad[:20]:
        print("  ✘ " + b)
    print("打包体检：" + ("通过" if not bad else f"{len(bad)} 个问题"))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
