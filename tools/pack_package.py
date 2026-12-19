#!/usr/bin/env python3
"""打包工具：生成「解压即用」的跨平台发布压缩包，连空目录一起打入，置好 UTF-8 标志位与 Unix +x 权限。

为什么单独写一个：
  1. 通用 zip 工具常丢掉空目录或漏置非 ASCII 文件名的 UTF-8 标志位（0x800），导致跨平台解压后乱码或运行崩；
  2. 在 Windows 上打包时，普通 zip 不会给 run.sh 写 Unix 可执行位（0755），macOS/Linux 解压后 `./run.sh` 会报 Permission denied；
  3. 自动剔除本机配置、运行产物与受限第三方题（know-ceval-* / know-gpqa-*），并调用 check_package.py 复验
     （含版本一致性与 LICENSES/ 第三方许可证全文是否随包）。

用法（在包根目录下）：
  python tools/pack_package.py --out dist/dsh-bench-v<VERSION>.zip --sha256   # 不给 --out 时按 VERSION 命名
  默认读取 HEAD，可通过 --ref 选择标签或提交；无 Git 时使用 --release-manifest。
"""
import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
ROOT_ONLY_SKIP = {
    "config.json", "report.md", "report.html", "interim.md", "disagreements.md",
    "scorecard.png", "scorecard.md", "scorecard.json", "final_ids.json",
}
SKIP_DIRS = {
    "__pycache__", ".git", ".pytest_cache", "runs", "runs_pre", "runs_smoke",
    "raw", "dist", "baselines", ".venv", "venv", ".idea", ".vscode",
}
SKIP_TASK_PREFIXES = ("know-ceval-", "know-gpqa-")


def _zip_entry(path, timestamp, mode):
    entry = zipfile.ZipInfo(path, date_time=timestamp)
    entry.create_system = 3
    entry.external_attr = mode << 16
    return entry


def _safe_path(path):
    if (not path or any(part in ("", ".", "..") for part in path.split("/"))
            or any(c in path for c in ('\\', ':', '\0'))):
        raise ValueError(f"不安全的包内路径：{path!r}")
    return PurePosixPath(path)


def _excluded(path):
    parts = path.parts
    dirs = parts[:-1]
    if SKIP_DIRS.intersection(dirs):
        return True
    if parts[0] == "tasks" and len(parts) > 1:
        return parts[1].startswith(SKIP_TASK_PREFIXES)
    return ((len(parts) == 1 and path.name in ROOT_ONLY_SKIP)
            or parts == ("manifest", "final_ids.json")
            or path.name.endswith((".pyc", ".bad", ".tmp"))
            or path.name.startswith(("._", "~$")))


def _git(src, *args):
    return subprocess.run(["git", "-C", str(src), *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def _source_commit(src, ref):
    root = Path(os.fsdecode(_git(src, "rev-parse", "--show-toplevel").stdout.rstrip(b"\r\n"))).resolve()
    if root != src:
        raise ValueError("源码目录必须是 Git 工作树根目录，或提供 --release-manifest")
    return _git(src, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").stdout.decode("ascii").strip()


def _manifest_files(src, manifest_path):
    """A source tree without Git can supply an explicit path -> sha256 inventory."""
    with open(manifest_path, encoding="utf-8") as f:
        manifest = json.load(f)
    if not isinstance(manifest, dict) or "VERSION" not in manifest:
        raise ValueError("发布清单必须是包含 VERSION 的路径到 SHA-256 映射")
    for name, expected in sorted(manifest.items()):
        rel = _safe_path(name)
        if _excluded(rel):
            continue
        path = src.joinpath(*rel.parts)
        for parent in (path, *path.parents):
            if parent == src:
                break
            if parent.is_symlink() or getattr(parent.lstat(), "st_file_attributes", 0) & 0x400:
                raise ValueError(f"发布清单不支持链接或联接：{name}")
        if not path.is_file():
            raise ValueError(f"发布清单条目不是普通文件：{name}")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"发布清单 SHA-256 不匹配：{name}")
        yield rel, data, 0o755 if rel.suffix == ".sh" else 0o644


def _archive_files(archive):
    for info in archive.infolist():
        if info.is_dir():
            continue
        rel = _safe_path(info.filename)
        if _excluded(rel):
            continue
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            raise ValueError(f"发布包不支持符号链接：{rel}")
        yield rel, archive.read(info), 0o755 if (mode & 0o111 or rel.suffix == ".sh") else 0o644


def _write_package(dst, top, files, timestamp):
    _safe_path(top)
    if "/" in top:
        raise ValueError("顶层目录必须是单个名称")
    dirs = {"."}
    n_file = 0
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.writestr(_zip_entry(top + "/", timestamp, stat.S_IFDIR | 0o755), b"")
        for rel, data, mode in files:
            for parent in reversed(rel.parents):
                if str(parent) not in dirs:
                    dirs.add(str(parent))
                    z.writestr(_zip_entry(f"{top}/{parent}/", timestamp, stat.S_IFDIR | 0o755), b"")
            z.writestr(_zip_entry(f"{top}/{rel}", timestamp, stat.S_IFREG | mode), data,
                       compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
            n_file += 1
    return len(dirs), n_file, top


def pack(src, dst, top=None, *, ref="HEAD", manifest=None):
    src = Path(src).resolve()
    dst = Path(dst)
    top = top or dst.stem
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dshb-release-", dir=dst.parent) as tmp:
        staged = Path(tmp) / "package.zip"
        timestamp = (1980, 1, 1, 0, 0, 0)
        if manifest:
            result = _write_package(staged, top, _manifest_files(src, manifest), timestamp)
        else:
            commit = _source_commit(src, ref)
            archive = Path(tmp) / "source.zip"
            _git(src, "archive", "--format=zip", f"--output={archive}", commit)
            with zipfile.ZipFile(archive) as z:
                def files():
                    yield from _archive_files(z)
                    if "SOURCE_COMMIT" in z.namelist():
                        raise ValueError("SOURCE_COMMIT 为发布包保留文件名")
                    yield PurePosixPath("SOURCE_COMMIT"), (commit + "\n").encode("ascii"), 0o644
                result = _write_package(staged, top, files(), timestamp)
        os.replace(staged, dst)
    return result


def verify(dst, top):
    with zipfile.ZipFile(dst) as z:
        infos = z.infolist()
        names = {i.filename for i in infos}
        na = [i for i in infos if any(ord(c) > 127 for c in i.filename)]
        flag_bad = [i.filename for i in na if not (i.flag_bits & 0x800)]
        tasks = [n for n in names if n.startswith(top + "/tasks/") and n.endswith("/") and n.count("/") == 3]
        no_ws = [d.rstrip("/").split("/")[-1] for d in tasks if d + "workspace/" not in names]
        run_sh = next((i for i in infos if i.filename == top + "/run.sh"), None)
        run_sh_exec = bool(run_sh and ((run_sh.external_attr >> 16) & 0o111))
    print("  zip 条目 %d，非 ASCII 名 %d（未置 UTF-8 标志位 %d）" % (len(names), len(na), len(flag_bad)))
    print("  题目目录 %d 个，缺 workspace/ 的 %d 个，run.sh 可执行位=%s" % (len(tasks), len(no_ws), run_sh_exec))
    bad = []
    if flag_bad:
        bad.append("未置 UTF-8 标志位：" + str(flag_bad[:5]))
    if no_ws:
        bad.append("缺 workspace/ 目录条目：" + str(no_ws[:5]))
    if not run_sh_exec:
        bad.append("run.sh 缺少 Unix 可执行权限位（0755）")
    return bad


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", default=PKG)
    ap.add_argument("--out", default=None)
    ap.add_argument("--top", default=None, help="压缩包内顶层目录名（默认与输出 zip 同名）")
    source = ap.add_mutually_exclusive_group()
    source.add_argument("--ref", help="从指定 Git 提交打包，默认 HEAD")
    source.add_argument("--release-manifest", help="无 Git 源码的发布清单（相对路径到 SHA-256 的 JSON 对象）")
    ap.add_argument("--sha256", action="store_true", help="在同目录生成 SHA256SUMS.txt")
    a = ap.parse_args()
    src = os.path.abspath(a.src)
    try:
        ref = a.ref or "HEAD"
        if a.release_manifest:
            ver = Path(src, "VERSION").read_text(encoding="utf-8").strip()
        else:
            ref = _source_commit(Path(src).resolve(), ref)
            ver = _git(src, "show", ref + ":VERSION").stdout.decode("utf-8").strip()
        out = a.out or os.path.join(src, "dist", f"dsh-bench-v{ver}.zip")
        n_dir, n_file, top = pack(src, out, top=a.top, ref=ref, manifest=a.release_manifest)
    except (OSError, ValueError, subprocess.CalledProcessError) as ex:
        ap.error(f"无法从指定提交或发布清单打包：{ex}")
    size_mb = os.path.getsize(out) / (1024 * 1024)
    print("packed %d 个目录条目 + %d 个文件 (%.2f MB) -> %s" % (n_dir, n_file, size_mb, out))
    bad = verify(out, top)
    sys.path.insert(0, HERE)
    import check_package
    bad += check_package.check_zip(out)  # 审计 MT-F2：实际产物不得含明文 hidden/、runs/、密钥/环境文件
    with tempfile.TemporaryDirectory(prefix="dshb-check-") as extracted, zipfile.ZipFile(out) as zf:
        zf.extractall(extracted)
        bad += check_package.check_pkg(os.path.join(extracted, top), zf)
    if a.sha256 and not bad:
        digest = sha256_file(out)
        sum_path = os.path.join(os.path.dirname(os.path.abspath(out)), "SHA256SUMS.txt")
        with open(sum_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(f"{digest}  {os.path.basename(out)}\n")
        print(f"  sha256: {digest} -> {sum_path}")
    for b in bad[:20]:
        print("  ✘ " + b)
    print("打包体检：" + ("通过" if not bad else f"有问题（{len(bad)} 项）"))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
