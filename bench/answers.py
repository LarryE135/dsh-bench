#!/usr/bin/env python3
"""隐藏答案打包：把每道题的 hidden/（标准答案、隐藏测试、金标准表格）合进一个混淆过的 tasks/_answers.bin。

为什么：DSH 以 danger-full-access 运行时，agent 能读整台电脑。答案若以明文放在 tasks/<题>/hidden/，
它“顺手 grep 一下”就能看到。打包 + 简单异或混淆后，grep/unzip 都找不到；判分时才临时解出一题的答案，判完立即删除。
这只是防“顺手看到”，不是加密；真想作弊的人读本文件就能解开。

用法：python answers.py pack   <tasks_dir>    # 把各题 hidden/ 收进 _answers.bin 并删除 hidden/
      python answers.py unpack <tasks_dir>    # 反过来（维护题目时用）
"""
import contextlib, io, json, os, shutil, sys, tempfile, zipfile

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

# 答案包默认随仓库发布（和 SWE-bench 把 test_patch 一起发是同一套逻辑：被测 agent 在 docker 隔离下
# 看不到这个包）。要让答案离开代码树：DSHB_ANSWERS 指向外部副本；要换混淆键：DSHB_KEY（换键后需重打包）。
KEY = (os.environ.get("DSHB_KEY") or "DSH-Bench-v1|20261103|not-a-secret").encode()
PACK = "_answers.bin"


def _xor(b):
    if not b:
        return b""
    k = KEY
    n = len(k)
    # 按块用 C 层大整数异或：与逐字节异或逐位一致，但 22 MB 答案包从 ~2.5s 降到 ~15ms
    chunk = n * 65536
    out = bytearray(len(b))
    full_key = k * 65536
    full_int = int.from_bytes(full_key, "big")
    for off in range(0, len(b), chunk):
        part = b[off:off + chunk]
        if len(part) == chunk:
            ki = full_int
        else:
            q, r = divmod(len(part), n)
            ki = int.from_bytes(k * q + k[:r], "big")
        out[off:off + len(part)] = (int.from_bytes(part, "big") ^ ki).to_bytes(len(part), "big")
    return bytes(out)


_CACHE = {}


def _load(tasks_dir):
    # 22.7 MB 的包整体 XOR 一次要 1.2 s（纯 Python 逐字节），而判分是「每题一次 view()」。
    # 660 次作答的复评原来要花约 13 分钟在解密上（审计 P3-1）。按 (路径, mtime, 大小) 缓存。
    p = os.environ.get("DSHB_ANSWERS") or os.path.join(tasks_dir, PACK)
    if not os.path.exists(p):
        return None
    st = os.stat(p)
    key = (os.path.abspath(p), st.st_mtime_ns, st.st_size)
    z = _CACHE.get(key)
    if z is None:
        try:
            z = zipfile.ZipFile(io.BytesIO(_xor(open(p, "rb").read())))
        except zipfile.BadZipFile:
            raise SystemExit("答案包解不开：DSHB_KEY 与打包时用的键不一致，或 _answers.bin 损坏。" + chr(10) +
                             "  用 `python bench/answers.py pack tasks` 按当前键重新打包（会覆盖原文件）。")
        _CACHE.clear()
        _CACHE[key] = z
    return z


def pack(tasks_dir):
    buf = io.BytesIO(); n = 0
    old = _load(tasks_dir)
    packed_hidden = []
    packed_entries = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if old:  # 保留已打包的题（增量加入新题，例如 GPQA）
            for info in old.infolist():
                tid = info.filename.split("/", 1)[0]
                if not os.path.isdir(os.path.join(tasks_dir, tid)):
                    continue  # 题已从磁盘删掉（例如查出许可问题）：答案也要一起消失
                if not os.path.isdir(os.path.join(tasks_dir, tid, "hidden")):
                    z.writestr(info, old.read(info))
                    packed_entries.add(info.filename)
        for tid in sorted(os.listdir(tasks_dir)):
            hid = os.path.join(tasks_dir, tid, "hidden")
            if not os.path.isdir(hid):
                continue
            for root, _, files in os.walk(hid):
                for f in files:
                    full = os.path.join(root, f)
                    arc = f"{tid}/" + os.path.relpath(full, hid).replace(os.sep, "/")
                    z.write(full, arc)
                    packed_entries.add(arc)
            packed_hidden.append(hid); n += 1
    payload = _xor(buf.getvalue())
    dst = os.path.join(tasks_dir, PACK)
    fd, tmp = tempfile.mkstemp(prefix=".answers_", suffix=".tmp", dir=tasks_dir)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        # 写盘后重读并校验 ZIP 完整性，确认所有收录条目均可解出后再原子替换并清理明文 hidden/
        with open(tmp, "rb") as vf:
            raw_back = vf.read()
        with zipfile.ZipFile(io.BytesIO(_xor(raw_back)), "r") as vz:
            bad_member = vz.testzip()
            if bad_member is not None:
                raise RuntimeError(f"新答案包校验失败（损坏成员：{bad_member}）")
            got_names = set(vz.namelist())
            if not packed_entries.issubset(got_names):
                raise RuntimeError("新答案包校验失败（缺少已打包条目）")
        os.replace(tmp, dst)
        _CACHE.clear()
    except Exception:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
        raise
    for hid in packed_hidden:
        shutil.rmtree(hid)
    print(f"packed {n} tasks -> {PACK}")


def unpack(tasks_dir):
    z = _load(tasks_dir)
    for info in z.infolist():
        tid, rel = info.filename.split("/", 1)
        dst = os.path.join(tasks_dir, tid, "hidden", rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True); open(dst, "wb").write(z.read(info))
    os.remove(os.path.join(tasks_dir, PACK))
    _CACHE.clear()
    print("unpacked —— 注意：_answers.bin 已被删除、答案现在是 tasks/<题>/hidden/ 明文；"
          "改完题务必 python bench/answers.py pack <tasks_dir> 收回，否则会把答案一起发出去")


@contextlib.contextmanager
def view(tdir):
    """给判分器一个“带 hidden/ 的题目目录”。明文 hidden/ 已存在就直接用；否则临时解出这一题，用完删掉。"""
    tdir = os.path.abspath(tdir)
    if os.path.isdir(os.path.join(tdir, "hidden")):
        yield tdir; return
    z = _load(os.path.dirname(tdir)); tid = os.path.basename(tdir)
    # 权限收到 0700：判分用的明文 hidden/ 不能给同机其他用户看（同用户的被测代码仍能读，
    # 这一条只有容器/沙箱才挡得住，见 docs/审计-v1.0.0.md 的 known issue）
    _base = os.path.join(tempfile.gettempdir(), "dshb_grade")
    os.makedirs(_base, exist_ok=True)
    try:
        os.chmod(_base, 0o700)
    except OSError:
        pass
    tmp = tempfile.mkdtemp(prefix="g_", dir=_base)
    try:
        shutil.copy(os.path.join(tdir, "task.json"), tmp)
        if os.path.isdir(os.path.join(tdir, "workspace")):  # 少数判分器要对照原始输入
            shutil.copytree(os.path.join(tdir, "workspace"), os.path.join(tmp, "workspace"))
        if z:
            for info in z.infolist():
                if info.filename.startswith(tid + "/"):
                    dst = os.path.join(tmp, "hidden", info.filename[len(tid) + 1:])
                    os.makedirs(os.path.dirname(dst), exist_ok=True); open(dst, "wb").write(z.read(info))
        yield tmp
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("用法：python answers.py pack|unpack <tasks_dir>")
        sys.exit(2)
    {"pack": pack, "unpack": unpack}[sys.argv[1]](sys.argv[2])
