#!/usr/bin/env python3
"""隐藏答案打包：把每道题的 hidden/（标准答案、隐藏测试、金标准表格）合进一个混淆过的 tasks/_answers.bin。

为什么：DSH 以 danger-full-access 运行时，agent 能读整台电脑。答案若以明文放在 tasks/<题>/hidden/，
它“顺手 grep 一下”就能看到。打包 + 简单异或混淆后，grep/unzip 都找不到；判分时才临时解出一题的答案，判完立即删除。
这只是防“顺手看到”，不是加密；真想作弊的人读本文件就能解开。

用法：python answers.py pack   <tasks_dir>    # 把各题 hidden/ 收进 _answers.bin 并删除 hidden/
      python answers.py unpack <tasks_dir>    # 反过来（维护题目时用）
"""
import contextlib, io, json, os, re, shutil, stat, sys, tempfile, uuid, zipfile

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

# 答案包默认随仓库发布（和 SWE-bench 把 test_patch 一起发是同一套逻辑：被测 agent 在 docker 隔离下
# 看不到这个包）。要让答案离开代码树：DSHB_ANSWERS 指向外部副本；要换混淆键：DSHB_KEY（换键后需重打包）。
KEY = (os.environ.get("DSHB_KEY") or "DSH-Bench-v1|20261103|not-a-secret").encode()
PACK = "_answers.bin"
CLEANUP_DIR = ".answers_cleanup"
_OFFICE_PROMPTS = ("任务说明.md", "prompt.md", "PROMPT.md", "instructions.md", "README.md")


class PackEntryError(ValueError):
    """答案包条目名/类型不合法：绝对路径、盘符、..、NUL、反斜杠、链接等（审计 G-F05）。"""


def member_parts(name, *, min_parts=1):
    """把 ZIP 成员名拆成安全的相对路径段；任何可能逃出目标目录的写法一律拒绝。

    拒绝 NUL、反斜杠、绝对路径（/ 开头、// UNC）、Windows 盘符（C:）、空段、"." 与 ".." 段。
    返回的每段都只是普通文件名/目录名；调用方再逐级 no-follow 落盘（见 _write_member）。"""
    if not isinstance(name, str) or not name or "\x00" in name:
        raise PackEntryError("条目名为空或含 NUL")
    if "\\" in name:
        raise PackEntryError(f"条目名含反斜杠：{name!r}")
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        raise PackEntryError(f"条目名是绝对路径/盘符：{name!r}")
    parts = name.split("/")
    if parts[-1] == "":
        raise PackEntryError(f"条目名以 / 结尾（目录条目或空文件名）：{name!r}")
    for p in parts:
        if p in ("", ".", ".."):
            raise PackEntryError(f"条目名含空段、. 或 ..：{name!r}")
        if re.match(r"^[A-Za-z]:", p):
            raise PackEntryError(f"条目名段含盘符：{name!r}")
    if len(parts) < min_parts:
        raise PackEntryError(f"条目名缺少题号段：{name!r}")
    return parts


def _check_zipinfo(info):
    """拒绝链接/设备等非普通文件条目（ZIP external_attr 高 16 位是 Unix mode；0 表示未记录）。"""
    mode = (info.external_attr >> 16) & 0xFFFF
    kind = stat.S_IFMT(mode)
    if kind and kind not in (stat.S_IFREG, stat.S_IFDIR):
        raise PackEntryError(f"条目不是普通文件（mode={oct(mode)}）：{info.filename!r}")
    if info.filename.endswith("/"):
        raise PackEntryError(f"条目是目录：{info.filename!r}")
    if stat.S_ISLNK(mode):
        raise PackEntryError(f"条目是符号链接：{info.filename!r}")
    return info


def _safe_members(z):
    """校验并列出整个包：[(ZipInfo, parts)]；任一恶意/畸形条目都让整包拒绝（fail closed）。"""
    out = []
    for info in z.infolist():
        _check_zipinfo(info)
        out.append((info, member_parts(info.filename, min_parts=2)))
    return out


def _open_new_file(root, parts, *, replace=False):
    """在 root 下逐级 no-follow 地建目录并打开最终文件，返回 fd。任何一级是软链都拒绝。"""
    root_real = os.path.realpath(root)
    cur = root_real
    for p in parts[:-1]:
        nxt = os.path.join(cur, p)
        try:
            st = os.lstat(nxt)
        except FileNotFoundError:
            os.mkdir(nxt, 0o700)
            st = os.lstat(nxt)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise PackEntryError(f"目标路径的父级不是普通目录（或为软链）：{nxt}")
        cur = nxt
    dst = os.path.join(cur, parts[-1])
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    if replace:
        try:
            st = os.lstat(dst)
        except FileNotFoundError:
            pass
        else:
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise PackEntryError(f"目标已存在且不是普通文件：{dst}")
        flags |= os.O_TRUNC
    else:
        flags |= os.O_EXCL
    fd = os.open(dst, flags, 0o600)
    real = os.path.realpath(dst)
    try:
        inside = os.path.commonpath([real, root_real]) == root_real
    except ValueError:
        inside = False
    if not inside:
        os.close(fd)
        raise PackEntryError(f"目标逃出视图目录：{dst}")
    return fd


def _write_member(root, parts, data, *, replace=False):
    fd = _open_new_file(root, parts, replace=replace)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def hidden_from_pack(tasks_dir, tid, *, use_env=True):
    """只读地从答案包取某题 hidden/ 的原始内容 {相对路径: bytes}；没有答案包返回 None。

    供外部套件指纹（审计 G-F08）在不解包、不落盘的前提下纳入隐藏测试/真值哈希。"""
    z = _load(tasks_dir, use_env=use_env)
    if z is None:
        return None
    out = {}
    for info, parts in _safe_members(z):
        if parts[0] == tid:
            out["/".join(parts[1:])] = z.read(info)
    return out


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


def _load(tasks_dir, *, use_env=True):
    # 22.7 MB 的包整体 XOR 一次要 1.2 s（纯 Python 逐字节），而判分是「每题一次 view()」。
    # 660 次作答的复评原来要花约 13 分钟在解密上（审计 P3-1）。按 (路径, mtime, 大小) 缓存。
    p = (os.environ.get("DSHB_ANSWERS") if use_env else None) or os.path.join(tasks_dir, PACK)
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
    # 若上次清理明文 hidden/ 时中断，专用暂存目录里只剩已归档成功的残留：重试时先清空残留，
    # 绝不把半删除状态误认为用户新一轮编辑的 hidden/
    cleanup_root = os.path.join(tasks_dir, CLEANUP_DIR)
    if os.path.isdir(cleanup_root):
        shutil.rmtree(cleanup_root)
    buf = io.BytesIO(); n = 0
    old = _load(tasks_dir)
    packed_hidden = []
    packed_entries = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if old:  # 保留已打包的题（增量加入新题，例如 GPQA）
            for info, parts in _safe_members(old):  # 旧包也按不可信输入处理（审计 G-F05）
                tid = parts[0]
                if tid.startswith(".") or not os.path.isdir(os.path.join(tasks_dir, tid)):
                    continue  # 题已从磁盘删掉（例如查出许可问题）：答案也要一起消失
                if not os.path.isdir(os.path.join(tasks_dir, tid, "hidden")):
                    z.writestr(info, old.read(info))
                    packed_entries.add(info.filename)
        for tid in sorted(os.listdir(tasks_dir)):
            if tid.startswith("."):
                continue
            hid = os.path.join(tasks_dir, tid, "hidden")
            if not os.path.isdir(hid):
                continue
            for root, _, files in os.walk(hid):
                for f in files:
                    full = os.path.join(root, f)
                    if os.path.islink(full) or not os.path.isfile(full):
                        raise PackEntryError(f"hidden/ 里只能打包普通文件（链接/设备一律拒绝）：{full}")
                    arc = f"{tid}/" + os.path.relpath(full, hid).replace(os.sep, "/")
                    member_parts(arc, min_parts=2)
                    z.write(full, arc)
                    packed_entries.add(arc)
            packed_hidden.append((tid, hid)); n += 1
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
    # 先把每个已归档的 hidden/ 原子移入专用暂存目录，再统一递归删除：
    # 即使删除中途中断，tasks/<题>/hidden/ 也已整体移出，不会残留“半删目录”并在下次 pack 时覆盖归档
    if packed_hidden:
        os.makedirs(cleanup_root, exist_ok=True)
        for tid, hid in packed_hidden:
            staged = os.path.join(cleanup_root, f"{tid}_{uuid.uuid4().hex[:8]}")
            os.rename(hid, staged)
        shutil.rmtree(cleanup_root)
    print(f"packed {n} tasks -> {PACK}")


def unpack(tasks_dir):
    z = _load(tasks_dir)
    # 先整包校验、读出全部内容，再逐级 no-follow 落盘：任何越界条目在写第一个字节前就拒绝（审计 G-F05）
    members = [(parts, z.read(info)) for info, parts in _safe_members(z)]
    for parts, data in members:
        _write_member(tasks_dir, [parts[0], "hidden", *parts[1:]], data, replace=True)
    os.remove(os.path.join(tasks_dir, PACK))
    _CACHE.clear()
    print("unpacked —— 注意：_answers.bin 已被删除、答案现在是 tasks/<题>/hidden/ 明文；"
          "改完题务必 python bench/answers.py pack <tasks_dir> 收回，否则会把答案一起发出去")


@contextlib.contextmanager
def view(tdir):
    """给判分器一个只读题目目录视图：
    - 标准题（含 task.json）：明文 hidden/ 已存在就直接用；否则从 _answers.bin 临时解出这一题，用完删掉；
    - 外部办公清单题（task_manifest.json + inputs/，无 task.json）：按办公布局拷出清单、题面与 inputs/
      到只读临时视图，供 Docker 容器内运行内置 office_structural 判分器且不暴露宿主机其它目录。
    """
    tdir = os.path.abspath(tdir)
    is_standard = os.path.isfile(os.path.join(tdir, "task.json"))
    is_office = (not is_standard) and os.path.isfile(os.path.join(tdir, "task_manifest.json")) and os.path.isdir(os.path.join(tdir, "inputs"))
    if is_standard and os.path.isdir(os.path.join(tdir, "hidden")):
        yield tdir; return
    # 每次直接在系统临时目录里建唯一的 0700 私有视图（审计 G-F10：不再共用固定名 /tmp/dshb_grade，
    # 避免别的本地用户预建软链/可写目录来劫持或偷看隐藏答案）
    tmp = tempfile.mkdtemp(prefix="dshb_grade_view_")
    try:
        if is_office:
            mf_src = os.path.join(tdir, "task_manifest.json")
            try:
                mf = json.load(open(mf_src, encoding="utf-8"))
                if isinstance(mf, dict) and not mf.get("task_id"):
                    mf["task_id"] = os.path.basename(tdir)
                with open(os.path.join(tmp, "task_manifest.json"), "w", encoding="utf-8") as f:
                    json.dump(mf, f, ensure_ascii=False, indent=2)
            except Exception:
                shutil.copy(mf_src, os.path.join(tmp, "task_manifest.json"))
            for pname in _OFFICE_PROMPTS:
                pp = os.path.join(tdir, pname)
                if os.path.isfile(pp):
                    shutil.copy(pp, os.path.join(tmp, pname))
                    break
            shutil.copytree(os.path.join(tdir, "inputs"), os.path.join(tmp, "inputs"))
            yield tmp
            return
        if not is_standard:
            raise FileNotFoundError(f"无法识别的题目目录布局（缺少 task.json 或 task_manifest.json+inputs/）：{tdir}")
        z = _load(os.path.dirname(tdir)); tid = os.path.basename(tdir)
        member_parts(tid, min_parts=1)
        shutil.copy(os.path.join(tdir, "task.json"), tmp)
        if os.path.isdir(os.path.join(tdir, "workspace")):  # 少数判分器要对照原始输入
            shutil.copytree(os.path.join(tdir, "workspace"), os.path.join(tmp, "workspace"))
        if z:
            for info, parts in _safe_members(z):
                if parts[0] == tid:
                    _write_member(tmp, ["hidden", *parts[1:]], z.read(info))
        yield tmp
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("用法：python answers.py pack|unpack <tasks_dir>")
        sys.exit(2)
    {"pack": pack, "unpack": unpack}[sys.argv[1]](sys.argv[2])
