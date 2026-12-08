#!/usr/bin/env python3
"""打包工具：生成「解压即用」的跨平台发布压缩包，连空目录一起打入，置好 UTF-8 标志位与 Unix +x 权限。

为什么单独写一个：
  1. 通用 zip 工具常丢掉空目录或漏置非 ASCII 文件名的 UTF-8 标志位（0x800），导致跨平台解压后乱码或运行崩；
  2. 在 Windows 上打包时，普通 zip 不会给 run.sh 写 Unix 可执行位（0755），macOS/Linux 解压后 `./run.sh` 会报 Permission denied；
  3. 自动剔除本机配置、运行产物与受限第三方题（know-ceval-* / know-gpqa-*），并调用 check_package.py 复验。

用法（在包根目录下）：
  python tools/pack_package.py --out dist/dsh-bench-v1.2.0.zip --sha256
"""
import argparse
import hashlib
import os
import stat
import sys
import time
import zipfile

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
EXEC_FILES = {"run.sh"}


def _zip_time(path):
    st = os.stat(path)
    tm = time.localtime(st.st_mtime)
    if tm.tm_year < 1980:
        return (1980, 1, 1, 0, 0, 0)
    return (tm.tm_year, tm.tm_mon, tm.tm_mday, tm.tm_hour, tm.tm_min, tm.tm_sec)


def _add_dir(z, arcname, src_path):
    zi = zipfile.ZipInfo(arcname.rstrip("/") + "/", date_time=_zip_time(src_path))
    zi.create_system = 3  # Unix，确保 external_attr 权限在 macOS/Linux 解压生效
    zi.external_attr = (stat.S_IFDIR | 0o755) << 16
    z.writestr(zi, b"")


def _add_file(z, arcname, src_path, executable=False):
    zi = zipfile.ZipInfo(arcname, date_time=_zip_time(src_path))
    zi.create_system = 3
    zi.compress_type = zipfile.ZIP_DEFLATED
    mode = 0o755 if executable else 0o644
    zi.external_attr = (stat.S_IFREG | mode) << 16
    with open(src_path, "rb") as f:
        z.writestr(zi, f.read(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)


def pack(src, dst, top=None):
    top = top or os.path.splitext(os.path.basename(dst))[0]
    os.makedirs(os.path.dirname(os.path.abspath(dst)) or ".", exist_ok=True)
    n_dir = n_file = 0
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        _add_dir(z, top, src); n_dir += 1
        for root, dirs, files in os.walk(src):
            rel = os.path.relpath(root, src)
            if rel == "tasks":
                dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith(SKIP_TASK_PREFIXES))
            else:
                dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            if rel != ".":
                _add_dir(z, top + "/" + rel.replace(os.sep, "/"), root); n_dir += 1
            in_tasks = rel == "tasks" or rel.startswith("tasks" + os.sep)
            for f in sorted(files):
                if not in_tasks and (f.endswith((".pyc", ".bad", ".tmp")) or f.startswith(("._", "~$"))):
                    continue
                if rel == "." and f in ROOT_ONLY_SKIP:  # 只排除包根目录下的本机配置；tasks/ 里同名文件是题目的一部分
                    continue
                if rel == "manifest" and f == "final_ids.json":
                    continue
                p = os.path.join(root, f)
                rel_p = os.path.relpath(p, src).replace(os.sep, "/")
                _add_file(z, top + "/" + rel_p, p, executable=(rel_p in EXEC_FILES or rel_p.endswith(".sh")))
                n_file += 1
    return n_dir, n_file, top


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
    ap.add_argument("--sha256", action="store_true", help="在同目录生成 SHA256SUMS.txt")
    a = ap.parse_args()
    src = os.path.abspath(a.src)
    ver_file = os.path.join(src, "VERSION")
    ver = open(ver_file, encoding="utf-8").read().strip() if os.path.isfile(ver_file) else "dev"
    out = a.out or os.path.join(src, "dist", f"dsh-bench-v{ver}.zip")
    n_dir, n_file, top = pack(src, out, top=a.top)
    size_mb = os.path.getsize(out) / (1024 * 1024)
    print("packed %d 个目录条目 + %d 个文件 (%.2f MB) -> %s" % (n_dir, n_file, size_mb, out))
    bad = verify(out, top)
    sys.path.insert(0, HERE)
    import check_package
    with zipfile.ZipFile(out) as zf:
        bad += check_package.check_pkg(src, zf)
    if a.sha256:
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
