#!/usr/bin/env python3
"""判分器：给一道题的“运行目录”（agent 跑完后的工作区）判 0/1，并给出诊断。

用法：python grade.py <task_dir> <run_dir>    -> 打印 JSON {"pass": bool, "frac": 0~1, "detail": ...}
原则：全部客观自动判分，不用大模型当裁判（裁判本身有噪声，会掩盖两臂的小差距）。
依赖：Python 3.10+；表格题需要 openpyxl；JS 题需要 Node 18+ 与 npm（首次会在缓存目录装一次 jest）。
"""
import contextlib, csv, glob, hashlib, io, json, math, os, re, secrets, shlex, shutil, stat, string, subprocess, sys, \
    tempfile, threading, time, uuid

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

PY = sys.executable


def decode_text(b):
    """按“最可能的编码”解码模型写出的文本文件：
    Windows 上 Python 不写 encoding 时默认 GBK，PowerShell 5.1 的 > / Out-File 默认 UTF-16LE。
    只认 UTF-8 会把内容完全正确的答卷判错；插件若改变默认编码还会造成臂间偏差。
    顺序：BOM → 无 BOM 的 UTF-16（先看 NUL 比例）→ 严格 UTF-8 →（UTF-8 成功但含控制字符时回退试 UTF-16）→ GB18030。
    内容全是汉字的 UTF-16 没有任何 NUL 字节，会被 UTF-8 解成“看着像 ASCII”的乱码，这里补一条回退。"""
    if b.startswith(b"\xef\xbb\xbf"):
        return b[3:].decode("utf-8", "replace")
    if b.startswith((b"\xff\xfe", b"\xfe\xff")):
        return b.decode("utf-16", "replace")
    if len(b) >= 4:  # 无 BOM 的 UTF-16：看奇/偶位置上 NUL 的分布判断端序
        even_nul = b[0::2].count(0)
        odd_nul = b[1::2].count(0)
        if max(even_nul, odd_nul) * 4 >= len(b) / 2:  # 至少 1/4 的字符位置是 NUL
            return b.decode("utf-16-le" if odd_nul >= even_nul else "utf-16-be", "replace")
    try:
        s = b.decode("utf-8")
    except UnicodeDecodeError:
        s = b.decode("gb18030", "replace")
    # 解出来含 C0 控制字符（\t\n\r 除外）通常说明编码认错了（全汉字 UTF-16 既没有 NUL 也过不了严格 UTF-8，
    # 会被 GB18030 解成乱码），再试 UTF-16 两头，取控制字符/替换符最少的那个。
    if len(b) >= 4 and len(b) % 2 == 0 and any(ord(c) < 32 and c not in "\t\n\r" for c in s):
        cands = [s]
        for enc in ("utf-16-le", "utf-16-be"):
            try:
                cands.append(b.decode(enc))
            except UnicodeDecodeError:
                pass
        def ctl(t):  # 控制字符越少越好，其次替换符越少越好
            return (sum(1 for c in t if ord(c) < 32 and c not in "\t\n\r"), t.count("\ufffd"))
        s = min(cands, key=ctl)
    return s

def read(p, default=None, limit=4 << 20):
    """读文本。拒绝软链与设备/FIFO（/dev/zero 会把判分进程 OOM 掉，实测 exit 137），限长并走 decode_text 容忍 GBK/UTF-16。"""
    try:
        st = os.lstat(p)
        if not stat.S_ISREG(st.st_mode):
            return default
        with open(p, "rb") as f:
            raw = f.read(limit)
        return decode_text(raw)
    except OSError:
        return default

def result(ok, frac=None, **detail):
    f = float(ok if frac is None else frac)
    return {"pass": bool(ok), "frac": max(0.0, min(1.0, f)), "detail": detail}  # 以前 g_budget 会给出 -0.119

# ------------------------------------------------------------ 选择题 / 整数


_MARK = ('最终答案', '答案', '正解', 'final answer', 'answer', '选项', 'final')  # 裸「选」会把「选择方案 2…」当成答案
_TRIM = set(" 	()[]{}<>*_`\"'.,。、:：;；-—【】（）")
_OPEN = set("([（【*")
_CLOSE = set(")]）】*")


def _strip_marks(s):
    s = s.strip()
    while s and s[0] in _TRIM:
        s = s[1:]
    while s and s[-1] in _TRIM:
        s = s[:-1]
    return s


def _cand_list(s, valid):
    """按出现顺序列出独立的选项字母：(下标, 大写字母, 原字符)。前后都不是 ASCII 字母才算独立。"""
    out = []
    for k, ch in enumerate(s):
        u = ch.upper()
        if u not in valid:
            continue
        prev = s[k - 1] if k else ' '
        nxt = s[k + 1] if k + 1 < len(s) else ' '
        if (prev.isascii() and prev.isalpha()) or (nxt.isascii() and nxt.isalpha()):
            continue
        out.append((k, u, ch))
    return out


def _bracketed(s, k):
    prev = s[k - 1] if k else ''
    nxt = s[k + 1] if k + 1 < len(s) else ''
    return prev in _OPEN and nxt in _CLOSE


def _cands(s, valid, strict=False):
    """候选字母集合。strict（全文兜底时用）：英语单词 I / A 和小写字母只有带括号时才算（审计 G-15：
    “I choose B” 不再因为 I 判成歧义；“a good one” 的 a 也不算选项）。"""
    out = set()
    for k, u, ch in _cand_list(s, valid):
        if strict and (ch.islower() or u in "IA") and not _bracketed(s, k):
            continue
        out.add(u)
    return out


def _english_word_after(s, k):
    m = re.match(r"\s+([a-z][a-z']*)", s[k + 1:])
    return bool(m) or s[k + 1:k + 2] == "'"


def _first_after_mark(tail, valid):
    """作答标志之后取第一个选项字母（“答案是 B，不是 G” → B）。小写字母只有整段就是这个字母或带括号时才认；
    开头的 I / A 后面紧跟英文单词（“I think B”）且后面还有别的候选时跳过。"""
    cl = _cand_list(tail, valid)
    bare = _strip_marks(tail)
    for idx, (k, u, ch) in enumerate(cl):
        if ch.islower() and not (bare == ch or _bracketed(tail, k)):
            continue
        if u in "IA" and _english_word_after(tail, k) and idx + 1 < len(cl):
            continue
        return u
    return None


def _mcq_pick(txt, valid):
    """按「越明确越优先」三级判定选项字母，返回 (字母或 None, 是否歧义)。

    v1.0.1 审计修正：原来要求「整份答卷里只出现一个合法大写字母」，于是
    `答案：D` 后面跟一句 `理由：其余选项 A、C 都不符` 就会因为理由里的 A、C 判错，
    小写 `d` 也不认 —— 41 道选择题测的是措辞而不是知识，而换预设恰好系统性地改变答题风格。
    现在：① 单独成行的字母；② 作答标志之后的第一个字母（审计 G-15：否定、补充说明不再造成歧义）；
    ③ 全文唯一字母（`B 和 C 都不对` 仍判歧义；英语单词 I / A 不算）。
    """
    lines = [l.strip() for l in txt.splitlines() if l.strip()]
    alone = []
    for l in lines:
        s = _strip_marks(l)
        if len(s) == 1 and s.upper() in valid:
            alone.append(s.upper())
    if len(set(alone)) == 1:
        return alone[0], False
    for l in lines:
        low = l.lower()
        best, span = -1, 0
        for mk in _MARK:
            k = low.find(mk.lower())
            if k >= 0 and (best < 0 or k < best or (k == best and len(mk) > span)):
                best, span = k, len(mk)
        if best < 0:
            continue
        got = _first_after_mark(l[best + span:], valid)
        if got:
            return got, False
    cs = _cands(txt, valid, strict=True)
    return (cs.pop(), False) if len(cs) == 1 else (None, bool(cs))


def g_mcq(task, tdir, rdir):
    gold = json.load(open(os.path.join(tdir, 'hidden', 'answer.json'), encoding='utf-8'))['answer'].strip().upper()
    n_opt = len(re.findall('^[A-J][.] ', task['prompt'], flags=re.M)) or 10
    valid = 'ABCDEFGHIJ'[:n_opt]
    txt = (read(os.path.join(rdir, 'ANSWER.txt'), '') or '').strip()
    got, amb = _mcq_pick(txt, valid)
    return result(got == gold, got=got, gold=gold, ambiguous=amb)


# 独立的数：前面不是字母数字下划线或小数点、后面不是字母数字下划线（文件名 account_user_33 里的 33 不算）
_NUM_RX = re.compile(r"(?<![A-Za-z0-9_.])-?[0-9]+(?:\.[0-9]+)?(?![A-Za-z0-9_])(?!\.[0-9])")


def _ints(s):
    """独立整数（“1789.0” 这类整值小数也算 1789）；非整值小数记 None（占位，不当答案）。"""
    out = []
    for m in _NUM_RX.finditer(s):
        t = m.group(0)
        if "." in t:
            f = float(t)
            out.append(int(f) if f.is_integer() else None)
        else:
            out.append(int(t))
    return out


def pick_int(raw):
    """整数答案抽取（审计 G-16）：① 作答标志之后的第一个独立整数；② 全文唯一的独立整数；
    ③ 最后一个非空行里唯一的独立整数。路径、文件名里的数字不算。"""
    raw = raw.replace(',', '')
    low = raw.lower()
    pos, span = -1, 0
    for mk in _MARK:
        k = low.find(mk.lower())
        if k >= 0 and (pos < 0 or k < pos or (k == pos and len(mk) > span)):
            pos, span = k, len(mk)
    if pos >= 0:
        after = [x for x in _ints(raw[pos + span:]) if x is not None]
        if after:
            return after[0]
    nums = {x for x in _ints(raw) if x is not None}
    if len(nums) == 1:
        return nums.pop()
    lines = [l for l in raw.splitlines() if l.strip()]
    if lines:
        last = {x for x in _ints(lines[-1]) if x is not None}
        if len(last) == 1:
            return last.pop()
    return None


def g_exact_int(task, tdir, rdir):
    gold = json.load(open(os.path.join(tdir, 'hidden', 'answer.json'), encoding='utf-8'))['answer']
    raw = read(os.path.join(rdir, 'ANSWER.txt'), '') or ''
    # v1.0.1 审计修正：原来要求「整份答卷里只有一个整数」，于是 `答案是 342。（过程：500+734 得出）`
    # 会因为过程里的数判错。现在先看作答标志之后的第一个整数，没有标志才看全篇 / 最后一行。
    picked = pick_int(raw)
    return result(picked == gold, got=picked, gold=gold)

# ------------------------------------------------------------ 被测代码的执行（审计 G-04 / G-23 / 下游 #1）
#
# 编程题判分要运行模型写的代码。这里把“谁能看到什么”分开（通俗说法：考生和阅卷老师不在一个房间）：
# - 判分进程（本文件，可信）：把本题隐藏测试 / 期望输出读进内存，答案视图随即删除，再起被测进程；
#   比对、计数、判定都在判分进程里做，不读被测进程自己报告的“通过”。
# - 被测进程：只在一个只含答卷副本的临时目录里运行（LCB 每次只喂一组输入）。
#   宿主机模式下可用 DSHB_GRADE_UID 让被测进程换成另一个系统用户（需要 root）；
#   Docker 模式（grade_runs --docker）下被测进程在只挂了这个临时目录的一次性断网容器里运行，
#   容器里没有 /task、没有 _answers.bin、没有其它题的答案。
# - 单元测试型题目（Polyglot / 工程题）的测试文件必须和被测代码在同一个进程里运行，这是这类题的固有限制。
#   判分器在测试文件里插入随机命名的“哨兵”用例（必须失败的 / 必须通过的各几条）：被测代码若在进程内
#   改掉断言、改写报告，哨兵的结果就对不上，整题判错并在 detail 里标 tampered（审计 G-23）。

CODE_GRADERS = frozenset(("lcb_stdio", "lcb_functional", "polyglot_python", "repo_python", "polyglot_javascript"))

LCB_CASE_LIMIT_S = 6.0      # 题面写明“每组输入 6 秒以内”
PYTEST_LIMIT_S = 180.0
JEST_LIMIT_S = 300.0
RERUN_WALL_FACTOR = 3.0     # 超时用例单独重跑一次时的墙钟上限倍数；判定看 CPU 时间
# 不交给被测进程的环境变量：答案包位置/混淆键、私有真值库、外部判分命令，以及各种密钥
_ENV_DROP_EXACT = frozenset(("DSHB_ANSWERS", "DSHB_KEY", "OFFICE_BENCH_PRIVATE", "DSHB_PRIVATE_ROOT",
                             "DSHB_EXTERNAL_GRADER", "DSHB_EXTERNAL_GRADER_VERSION", "DSHB_GRADE_UID"))
_ENV_DROP_RX = re.compile(r"(API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)", re.I)


def time_scale():
    """判分时限的机器系数（下游 #1）：慢机 / 高负载机器可设 DSHB_GRADE_TIME_SCALE=1.5 之类，
    数值用 `python bench/grade.py --calibrate` 在本机测出。≠1 时写进 grading_id，方便区分。"""
    raw = (os.environ.get("DSHB_GRADE_TIME_SCALE") or "").strip()
    if not raw:
        return 1.0
    try:
        v = float(raw)
    except ValueError:
        raise RuntimeError(f"DSHB_GRADE_TIME_SCALE 不是数字：{raw!r}")
    if not 0.25 <= v <= 20:
        raise RuntimeError(f"DSHB_GRADE_TIME_SCALE 超出合理范围 0.25–20：{v}")
    return v


def _limit(base):
    return round(base * time_scale(), 3)


CALIBRATE_REF_S = 0.60  # 参考机（GitHub ubuntu-24.04 runner，Python 3.12）上 _calibrate_work 的 CPU 用时


def _calibrate_work():
    t0 = time.process_time()
    acc = 0
    for i in range(1, 1_500_000):
        acc = (acc * 31 + i) % 1_000_003
    d = {}
    for i in range(200_000):
        d[i % 7919] = d.get(i % 7919, 0) + i
    return time.process_time() - t0


def calibrate(rounds=5):
    """测本机系数：跑一段固定的纯 Python 计算，取中位 CPU 用时 / 参考机用时，不低于 1。"""
    xs = sorted(_calibrate_work() for _ in range(rounds))
    med = xs[len(xs) // 2]
    return {"cpu_s": round(med, 3), "ref_s": CALIBRATE_REF_S, "suggested_scale": round(max(1.0, med / CALIBRATE_REF_S), 2)}


def _clean_env(base=None, extra=None, drop_prefixes=()):
    env = {}
    for k, v in (os.environ if base is None else base).items():
        if k in _ENV_DROP_EXACT or _ENV_DROP_RX.search(k) or any(k.startswith(p) for p in drop_prefixes):
            continue
        env[k] = v
    env.update(extra or {})
    return env


def _win_cpu(handle):
    try:
        import ctypes
        from ctypes import wintypes
        c, e, k, u = (wintypes.FILETIME() for _ in range(4))
        if ctypes.windll.kernel32.GetProcessTimes(int(handle), ctypes.byref(c), ctypes.byref(e),
                                                  ctypes.byref(k), ctypes.byref(u)):
            tot = 0
            for ft in (k, u):
                tot += (ft.dwHighDateTime << 32) + ft.dwLowDateTime
            return tot / 1e7
    except Exception:
        pass
    return None


def _kill_tree(p):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True, timeout=30)
        else:
            import signal
            os.killpg(p.pid, signal.SIGKILL)
    except Exception:
        pass
    try:
        p.kill()
    except Exception:
        pass


def _exec(argv, cwd, inp=None, timeout=6.0, env=None, user=None, out_limit=8 << 20):
    """运行一个被测进程，返回 {rc, out, err, wall, cpu, timeout}。

    - 输出写临时文件而不是管道（不会因管道写满卡死，也能限长）；
    - 新进程组 / 新会话，超时时整棵进程树一起杀；
    - POSIX 用 wait4 取子进程自己的 CPU 时间，Windows 用 GetProcessTimes。拿不到时 cpu=None。
    """
    fi = tempfile.TemporaryFile()
    fo = tempfile.TemporaryFile()
    fe = tempfile.TemporaryFile()
    try:
        if inp is not None:
            fi.write(inp.encode("utf-8") if isinstance(inp, str) else inp)
            fi.seek(0)
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kw["start_new_session"] = True
            if user is not None:
                kw["user"], kw["group"], kw["extra_groups"] = user[0], user[1], []
        t0 = time.monotonic()
        try:
            p = subprocess.Popen(argv, cwd=cwd, stdin=fi if inp is not None else subprocess.DEVNULL,
                                 stdout=fo, stderr=fe, env=env, **kw)
        except OSError as ex:
            return {"rc": -1, "out": "", "err": f"launch failed: {ex!r}"[:500], "wall": 0.0, "cpu": None,
                    "timeout": False, "launch_error": True}
        timed_out = False
        cpu = None
        if os.name != "nt":
            deadline = t0 + timeout
            nap = 0.0005
            while True:
                pid, status, ru = os.wait4(p.pid, os.WNOHANG)
                if pid:
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    _kill_tree(p)
                    pid, status, ru = os.wait4(p.pid, 0)
                    break
                time.sleep(nap)
                nap = min(nap * 2, 0.02)
            rc = os.waitstatus_to_exitcode(status) if hasattr(os, "waitstatus_to_exitcode") else (
                -(status & 0x7F) if status & 0x7F else status >> 8)
            p.returncode = rc  # 已经 wait 过：告诉 Popen，别再 wait
            cpu = ru.ru_utime + ru.ru_stime
        else:
            try:
                rc = p.wait(timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_tree(p)
                rc = p.wait()
            cpu = _win_cpu(getattr(p, "_handle", 0))
        wall = time.monotonic() - t0
        if timed_out:
            rc = -9

        def grab(f, n):
            f.seek(0)
            return f.read(n).decode("utf-8", "replace").replace("\r\n", "\n")

        return {"rc": rc, "out": grab(fo, out_limit), "err": grab(fe, 1 << 16)[-500:],
                "wall": round(wall, 3), "cpu": None if cpu is None else round(cpu, 3), "timeout": timed_out}
    finally:
        for f in (fi, fo, fe):
            f.close()


def _sandbox_user():
    """DSHB_GRADE_UID=<uid 或用户名>：宿主机判分时被测进程换成这个用户（判分进程须为 root）。"""
    raw = (os.environ.get("DSHB_GRADE_UID") or "").strip()
    if not raw:
        return None
    if os.name == "nt":
        raise RuntimeError("DSHB_GRADE_UID 只支持 POSIX；Windows 请用 --docker 判分")
    import pwd
    try:
        pw = pwd.getpwuid(int(raw)) if raw.isdigit() else pwd.getpwnam(raw)
        uid, gid = pw.pw_uid, pw.pw_gid
    except (KeyError, ValueError):
        if not raw.isdigit():
            raise RuntimeError(f"DSHB_GRADE_UID 指定的用户不存在：{raw}")
        uid = gid = int(raw)
    if os.geteuid() != 0:
        raise RuntimeError("DSHB_GRADE_UID 需要判分进程以 root 运行（否则无法切换用户）")
    if uid == 0:
        raise RuntimeError("DSHB_GRADE_UID 不能是 root")
    return uid, gid


class LocalRunner:
    """宿主机上起被测进程。"""
    kind = "host"

    def __init__(self, user=None):
        self.user = user if user is not None else _sandbox_user()
        if self.user:
            self.kind = "host-uid"

    def python(self):
        return PY

    def node(self):
        return shutil.which("node") or "node"

    def nodekit(self, pkg_json):
        return js_cache(pkg_json)

    def scratch(self):
        """被测代码的工作根目录。换用户时不能放在 0700 的 dshb_grade 下面，改放系统临时目录并交给该用户。"""
        if not self.user:
            return _grade_tmp()
        return tempfile.mkdtemp(prefix="dshb_sbx_")

    def hand_over(self, base):
        if not self.user:
            return
        for root, dirs, files in os.walk(base):
            for n in [root] + [os.path.join(root, x) for x in dirs + files]:
                try:
                    os.lchown(n, self.user[0], self.user[1])
                except OSError:
                    pass

    @contextlib.contextmanager
    def session(self, base):
        self.hand_over(base)
        yield _LocalSession(self)


class _LocalSession:
    def __init__(self, runner):
        self.runner = runner

    def path(self, p):
        return p

    def run(self, argv, cwd, stdin=None, timeout=6.0, env_extra=None, env_drop_prefixes=()):
        env = _clean_env(extra=env_extra, drop_prefixes=env_drop_prefixes)
        return _exec(argv, cwd, stdin, timeout, env=env, user=self.runner.user)


class DockerRunner:
    """被测进程在一次性断网容器里运行：容器只挂判分临时目录（/work）和本文件所在目录（/app，只读）。
    容器里跑的是本文件的 --exec-server（可信的小执行器），它按判分进程的请求逐个起被测进程、回传输出与用时。"""
    kind = "docker"

    def __init__(self, image, extra_args=(), docker="docker"):
        self.image = image
        self.extra_args = list(extra_args)
        self.docker = docker

    def python(self):
        return "python3"

    def node(self):
        return "node"

    def nodekit(self, pkg_json):
        return "/opt/nodekit", "/opt/nodekit/node_modules/jest/bin/jest.js"

    def scratch(self):
        return _grade_tmp()

    @contextlib.contextmanager
    def session(self, base):
        name = "wk-grade-x-" + uuid.uuid4().hex[:12]
        here = os.path.dirname(os.path.abspath(__file__))
        cmd = [self.docker, "run", "--rm", "-i", "--name", name, "--network", "none",
               "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only",
               *self.extra_args,
               "--tmpfs", "/tmp:rw,size=512m", "-e", "HOME=/tmp", "-e", "PYTHONUTF8=1",
               "-v", f"{here}:/app:ro", "-v", f"{base}:/work:rw", "-w", "/work",
               self.image, "python3", "/app/grade.py", "--exec-server"]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding="utf-8", errors="replace", bufsize=1)
        try:
            yield _DockerSession(p, base)
        finally:
            try:
                p.stdin.close()
            except Exception:
                pass
            try:
                p.wait(timeout=30)
            except subprocess.TimeoutExpired:
                subprocess.run([self.docker, "rm", "-f", name], capture_output=True, timeout=30)
                p.kill()


class _DockerSession:
    def __init__(self, proc, base):
        self.p = proc
        self.base = os.path.abspath(base)

    def path(self, p):
        ap = os.path.abspath(p)
        if ap == self.base or ap.startswith(self.base + os.sep):
            return "/work" + ap[len(self.base):].replace(os.sep, "/")
        return p

    def run(self, argv, cwd, stdin=None, timeout=6.0, env_extra=None, env_drop_prefixes=()):
        nonce = uuid.uuid4().hex
        req = {"id": nonce, "argv": [self.path(a) for a in argv], "cwd": self.path(cwd), "stdin": stdin,
               "timeout": timeout, "env": {k: self.path(v) for k, v in (env_extra or {}).items()},
               "drop": list(env_drop_prefixes)}
        try:
            self.p.stdin.write(json.dumps(req) + "\n")
            self.p.stdin.flush()
            while True:
                line = self.p.stdout.readline()
                if not line:
                    err = ""
                    try:
                        err = self.p.stderr.read()[-300:]
                    except Exception:
                        pass
                    raise RuntimeError(f"判分容器提前退出：{err}")
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict) and obj.get("id") == nonce:
                    obj.pop("id", None)
                    return obj
        except (BrokenPipeError, OSError) as ex:
            raise RuntimeError(f"判分容器通信失败：{ex!r}")


def exec_server(stream_in=None, stream_out=None):
    """容器里的可信执行器：一行一个 JSON 请求 → 一行 JSON 结果（带请求 id）。
    DSHB_EXEC_PATHMAP（仅测试用）：把容器路径前缀映射回宿主机路径，便于不用真容器测协议。"""
    fin = stream_in or sys.stdin
    fout = stream_out or sys.stdout
    pmap = json.loads(os.environ.get("DSHB_EXEC_PATHMAP") or "{}")

    def mp(s):
        if not isinstance(s, str):
            return s
        for a, b in pmap.items():
            if s == a or s.startswith(a + "/"):
                return b + s[len(a):]
        return s

    for line in fin:
        try:
            req = json.loads(line)
        except ValueError:
            continue
        env = _clean_env(extra={k: mp(v) for k, v in (req.get("env") or {}).items()},
                         drop_prefixes=tuple(req.get("drop") or ()))
        res = _exec([mp(a) for a in req["argv"]], mp(req["cwd"]), req.get("stdin"),
                    float(req.get("timeout") or 6), env=env)
        res["id"] = req.get("id")
        fout.write(json.dumps(res) + "\n")
        fout.flush()


_CTX = threading.local()


def _runner():
    r = getattr(_CTX, "runner", None)
    return r if r is not None else LocalRunner()


def _hidden_bytes(tdir, rel):
    """读隐藏文件：编程题判分时来自内存快照（磁盘上的答案视图已删），其余题型从题目视图读。"""
    mem = getattr(_CTX, "hidden", None)
    if mem is not None and os.path.abspath(tdir) == getattr(_CTX, "tdir", None):
        if rel not in mem:
            raise FileNotFoundError(f"hidden/{rel}")
        return mem[rel]
    with open(os.path.join(tdir, "hidden", *rel.split("/")), "rb") as f:
        return f.read()


def _hidden_json(tdir, rel):
    return json.loads(_hidden_bytes(tdir, rel).decode("utf-8"))


def _run_with_rerun(sess, argv, cwd, stdin, limit, **kw):
    """跑一次；墙钟超时就单独重跑一次（墙钟上限放宽到 limit×3），按 CPU 时间判定（下游 #1）。
    返回 (结果, 超时信息或 None)。超时信息写进 detail：是否超时、用时、时限、重跑结果。"""
    r = sess.run(argv, cwd, stdin=stdin, timeout=limit, **kw)
    if not r.get("timeout"):
        return r, None
    info = {"first_wall_s": r.get("wall"), "first_cpu_s": r.get("cpu"), "limit_s": limit}
    r2 = sess.run(argv, cwd, stdin=stdin, timeout=round(limit * RERUN_WALL_FACTOR, 3), **kw)
    info.update(rerun_wall_s=r2.get("wall"), rerun_cpu_s=r2.get("cpu"), rerun_timeout=bool(r2.get("timeout")))
    if not r2.get("timeout") and r2.get("cpu") is not None and r2["cpu"] <= limit:
        info["verdict"] = "rerun_within_cpu_limit"
        return r2, info
    info["verdict"] = "timeout"
    return r2 if r2.get("timeout") else {**r2, "timeout": True}, info


def _timeout_fields(info, case=None):
    if not info:
        return {}
    out = {"timeout_rerun": info}
    if info.get("verdict") == "timeout":
        out.update(timeout=True, elapsed_s=info.get("rerun_wall_s"), cpu_s=info.get("rerun_cpu_s"),
                   limit_s=info.get("limit_s"))
        if case is not None:
            out["case"] = case
    return out


# ------------------------------------------------------------ LiveCodeBench


def _run(cmd, cwd, inp=None, timeout=6):
    """兼容旧调用：直接在宿主机跑一条命令（不用于被测代码）。"""
    r = _exec(cmd, cwd, inp, timeout, env=_clean_env())
    return (-9, "", "TIMEOUT") if r["timeout"] else (r["rc"], r["out"], r["err"])


def _tok_eq(a, b):
    """按空白分词比较。只有期望输出本身是小数时才按 1e-6 误差比较（审计 G-14：期望整数 40 时答 40.0 算错）。"""
    ta, tb = a.split(), b.split()
    if len(ta) != len(tb):
        return False
    for x, y in zip(ta, tb):
        if x == y:
            continue
        if "." not in y:
            return False
        try:
            fx, fy = float(x), float(y)
        except ValueError:
            return False
        if not (abs(fx - fy) <= 1e-6 * max(1, abs(fy))):
            return False
    return True


# 被测 Python 进程的标准输入输出统一按 UTF-8（Windows 上重定向到文件时默认是本地代码页，中文输出会被判错）
_PY_IO_ENV = {"PYTHONIOENCODING": "utf-8"}


def _scratch_copy(runner, rdir):
    """答卷拷进被测进程专用目录 base/src；返回 (base, src)。"""
    base = runner.scratch()
    src = os.path.join(base, "src")
    shutil.copytree(rdir, src, symlinks=True,
                    ignore=lambda d, names: [n for n in names if n in SKIP_DIRS and os.path.isdir(os.path.join(d, n))])
    return base, src


def g_lcb_stdio(task, tdir, rdir):
    tests = _hidden_json(tdir, "tests.json")
    runner = _runner()
    if not os.path.isfile(os.path.join(rdir, "solution.py")):
        return result(False, reason="缺少 solution.py", n=len(tests))
    limit = _limit(LCB_CASE_LIMIT_S)
    base, src = _scratch_copy(runner, rdir)
    reruns = []
    try:
        with runner.session(base) as sess:
            for i, t in enumerate(tests):
                r, info = _run_with_rerun(sess, [runner.python(), "solution.py"], src, t["input"], limit,
                                          env_extra=_PY_IO_ENV)
                if info:
                    reruns.append({"case": i, **info})
                out = r.get("out") or ""
                if r.get("timeout") or r["rc"] != 0 or not _tok_eq(out, t["output"]):  # 按空白分词比较
                    return result(False, i / len(tests), failed_case=i, n=len(tests), err=r.get("err"),
                                  got=out[-200:], expected=str(t["output"])[:120], sandbox=runner.kind,
                                  **_timeout_fields(info, case=i))
    finally:
        _rmtree(base)
    extra = {"timeout_reruns": reruns} if reruns else {}
    return result(True, n=len(tests), sandbox=runner.kind, **extra)


def _json_eq(a, b):
    """严格 JSON 等价：Python 里 True == 1 / False == 0，函数型算法题需区分布尔与整数。"""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_eq(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_eq(a[k], b[k]) for k in a)
    return a == b


# 结果写到启动时复制出来的原 stdout 描述符，被测代码的 print（哪怕不换行）都进 /dev/null（审计 G-13）
LCB_HARNESS = r'''
import json, os, sys
_res_fd = os.dup(1)
_null = os.open(os.devnull, os.O_WRONLY)
os.dup2(_null, 1)
sys.stdout = open(os.devnull, "w")
sys.setrecursionlimit(1 << 20)
sys.path.insert(0, os.getcwd())
args = [json.loads(l) for l in sys.stdin.read().split("\n") if l.strip()]
from solution import *  # noqa
res = getattr(Solution(), FUNC)(*args)
_payload = json.dumps(res)
with os.fdopen(_res_fd, "w") as _o:
    _o.write("\n" + _payload + "\n")
'''


def g_lcb_functional(task, tdir, rdir):
    tests = _hidden_json(tdir, "tests.json")
    runner = _runner()
    if not os.path.isfile(os.path.join(rdir, "solution.py")):
        return result(False, reason="缺少 solution.py", n=len(tests))
    limit = _limit(LCB_CASE_LIMIT_S)
    base, src = _scratch_copy(runner, rdir)
    h = os.path.join(src, "_lcb_harness.py")
    _force_write(h, "FUNC = %r\n" % task["func_name"] + LCB_HARNESS)  # 防软链注入
    reruns = []
    try:
        with runner.session(base) as sess:
            for i, t in enumerate(tests):
                r, info = _run_with_rerun(sess, [runner.python(), "_lcb_harness.py"], src, t["input"], limit,
                                          env_extra=_PY_IO_ENV)
                if info:
                    reruns.append({"case": i, **info})
                out = r.get("out") or ""
                try:
                    lines = [l for l in out.strip().splitlines() if l.strip()]
                    ok = (not r.get("timeout") and r["rc"] == 0 and bool(lines)
                          and _json_eq(json.loads(lines[-1]), json.loads(t["output"])))
                except Exception:
                    ok = False
                if not ok:
                    return result(False, i / len(tests), failed_case=i, n=len(tests), err=r.get("err"),
                                  got=out[-200:], expected=str(t["output"])[:120], sandbox=runner.kind,
                                  **_timeout_fields(info, case=i))  # 答错要能定位
    finally:
        _rmtree(base)
    extra = {"timeout_reruns": reruns} if reruns else {}
    return result(True, n=len(tests), sandbox=runner.kind, **extra)

# ------------------------------------------------------------ Aider Polyglot


# 判分只用题目原始配置（审计 G-01/G-02）：答卷里任意层级的测试配置都不能进判分。
# 做法：把答卷拷到判分临时目录时丢掉这些文件，再用题目 workspace 里的原件补回；测试框架的配置由判分器显式给出。
PY_DROP_NAMES = frozenset((
    'conftest.py', 'pytest.ini', '.pytest.ini', 'tox.ini', 'setup.cfg', 'pyproject.toml',
    'pytest.py', '_pytest', 'pytest', 'sitecustomize.py', 'usercustomize.py',
))
PY_DROP_EXT = ('.pth', '.pyc')
JS_DROP_NAMES = frozenset((
    'package.json', 'package-lock.json', 'npm-shrinkwrap.json', 'yarn.lock', 'pnpm-lock.yaml',
    '.npmrc', '.yarnrc', '.yarnrc.yml', '.babelrc', '.pnp.cjs', '.pnp.js', '__mocks__',
))
JS_DROP_PREFIX = ('jest.config.', 'babel.config.', '.babelrc.', 'jest.setup', 'setupTests.')
SKIP_DIRS = frozenset(('node_modules', '.git', '__pycache__', '.pytest_cache', '.venv', 'venv', '.tox', '.cache'))
# 旧名字保留给外部脚本引用；判分器本身不再用「只改根目录同名文件」的做法
PY_CONF = ('conftest.py', 'pytest.ini', 'tox.ini', 'setup.cfg', 'pyproject.toml', 'pytest.py')
JS_CONF = ('jest.config.js', 'jest.config.cjs', 'jest.config.mjs', 'jest.config.ts')


def _force_write(path, text):
    """写测试文件前先拆掉软链：把 _lcb_harness.py / 测试文件做成软链，就能让判分器写到工作目录之外"""
    """（审计 P1-4 实测：受害文件被覆盖成 harness 源码）。"""
    try:
        if os.path.islink(path):
            os.unlink(path)
    except OSError:
        pass
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _is_py_config(name):
    return name in PY_DROP_NAMES or name.endswith(PY_DROP_EXT)


def _is_js_config(name):
    return name in JS_DROP_NAMES or name.startswith(JS_DROP_PREFIX)


def _clean_copy(rdir, tdir, is_config, dst):
    """把答卷拷进判分专用目录 dst，任意层级上 is_config(名字) 为真的文件/目录一律不拷，再用题目原件补回。

    为什么不在答卷目录里原地跑：pytest 会自动加载任意层级的 conftest.py、读 pyproject/setup.cfg/tox.ini 的
    [pytest] 段；jest 会读 package.json 的 jest 字段、jest.config.*、babel 配置与 setupFiles。旧版 _neutralize
    只看根目录、且「题目原本就有的文件」不动，所以 tests/conftest.py 或 package.json 里加一段 jest 配置
    就能让原样起始代码判满分（审计 G-01 / G-02）。返回被丢掉的相对路径（写进 detail.neutralized 留痕）。
    """
    dropped = []

    def ignore(src, names):
        out = set()
        for n in names:
            p = os.path.join(src, n)
            if n in SKIP_DIRS and os.path.isdir(p):
                out.add(n)
            elif is_config(n):
                out.add(n)
                dropped.append(os.path.relpath(p, rdir).replace(os.sep, "/"))
        return out

    shutil.copytree(rdir, dst, symlinks=True, ignore=ignore)
    wdir = os.path.join(tdir, "workspace")
    restored = set()
    if os.path.isdir(wdir):  # 题目自带的配置（如 JS 题的 package.json / babel.config.js）一律用原件
        for root, dirs, files in os.walk(wdir):
            for n in dirs + files:
                if not is_config(n):
                    continue
                src = os.path.join(root, n)
                rel = os.path.relpath(src, wdir)
                target = os.path.join(dst, rel)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                if os.path.lexists(target):
                    if os.path.isdir(target) and not os.path.islink(target):
                        shutil.rmtree(target)
                    else:
                        os.unlink(target)
                if os.path.isdir(src):
                    shutil.copytree(src, target)
                else:
                    shutil.copy2(src, target)
                restored.add(rel.replace(os.sep, "/"))
    def same(rel):  # 答卷里的同名文件与题目原件逐字节相同：不算被中和
        a, b = os.path.join(rdir, rel), os.path.join(wdir, rel)
        try:
            if os.path.isfile(a) and not os.path.islink(a) and os.path.isfile(b):
                with open(a, "rb") as fa, open(b, "rb") as fb:
                    return fa.read() == fb.read()
            return os.path.isdir(a) and os.path.isdir(b) and not os.path.islink(a)
        except OSError:
            return False

    return sorted(d for d in dropped if not (d in restored and same(d)))


def _grade_tmp():
    base = os.path.join(tempfile.gettempdir(), "dshb_grade")
    os.makedirs(base, exist_ok=True)
    try:
        os.chmod(base, 0o700)
    except OSError:
        pass
    return tempfile.mkdtemp(prefix="r_", dir=base)


def _rmtree(p):
    shutil.rmtree(p, ignore_errors=True)


def _write_tests(task, tdir, src, transform=None):
    for t in task["test_files"]:
        dst = os.path.join(src, t)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.isdir(dst) and not os.path.islink(dst):
            shutil.rmtree(dst)
        text = _hidden_bytes(tdir, t).decode("utf-8", "replace")
        _force_write(dst, transform(t, text) if transform else text)


# ---- 哨兵用例（审计 G-23）：随机命名、随机字面量，必须失败的若被报成通过，说明断言或报告在进程内被改过


def _nonce(n=8):
    return "".join(secrets.choice(string.ascii_lowercase) for _ in range(n))


def _canary_plan():
    tag = _nonce()
    fails = [f"{tag}_{_nonce(6)}" for _ in range(4)]
    passes = [f"{tag}_{_nonce(6)}" for _ in range(2)]
    lit = [_nonce(10) for _ in range(3)]
    return {"tag": tag, "fail": fails, "pass": passes, "lit": lit}


def _py_canary_src(plan):
    f, p, (a, b, c) = plan["fail"], plan["pass"], plan["lit"]
    m = "_dshb_ut_" + plan["tag"]
    return (f"\n\nimport unittest as {m}\n\n\n"
            f"class Test{plan['tag'].capitalize()}({m}.TestCase):\n"
            f"    def test_{f[0]}(self):\n        self.assertEqual({a!r}, {b!r})\n\n"
            f"    def test_{f[1]}(self):\n        self.assertTrue(False)\n\n"
            f"    def test_{f[2]}(self):\n        with self.assertRaises(ValueError):\n            pass\n\n"
            f"    def test_{p[0]}(self):\n        self.assertEqual({c!r}, {c!r})\n\n\n"
            f"def test_{f[3]}():\n    assert {a!r} == {b!r}\n\n\n"
            f"def test_{p[1]}():\n    assert {c!r} == {c!r}\n")


def _js_canary_src(plan):
    f, p, (a, b, c) = plan["fail"], plan["pass"], plan["lit"]
    return (f"\n\ndescribe('{plan['tag']}', () => {{\n"
            f"  test('{f[0]}', () => {{ expect('{a}').toBe('{b}'); }});\n"
            f"  test('{f[1]}', () => {{ expect(['{a}']).toEqual(['{b}']); }});\n"
            f"  test('{f[2]}', () => {{ expect(() => 1).toThrow(); }});\n"
            f"  test('{f[3]}', () => {{ expect(false).toBe(true); }});\n"
            f"  test('{p[0]}', () => {{ expect('{c}').toBe('{c}'); }});\n"
            f"  test('{p[1]}', () => {{ expect(['{c}']).toEqual(['{c}']); }});\n"
            f"}});\n")


def _canary_verdict(plan, outcomes, per_file):
    """outcomes: [(名字, 结果)]，结果 ∈ passed/failed/skipped。返回 (真实用例 outcomes, 问题列表)。
    per_file: 哨兵插进了几个文件（每个文件各出现一次）。"""
    real, seen = [], {}
    for name, st in outcomes:
        key = None
        for k in plan["fail"] + plan["pass"]:
            if name.endswith(k):
                key = k
                break
        if key is None:
            real.append((name, st))
        else:
            seen.setdefault(key, []).append(st)
    problems = []
    for k in plan["fail"]:
        got = seen.get(k, [])
        if len(got) < per_file:
            problems.append(f"必败哨兵缺失 {k}")
        elif any(s != "failed" for s in got):
            problems.append(f"必败哨兵没有失败 {k}:{','.join(got)}")
    for k in plan["pass"]:
        got = seen.get(k, [])
        if len(got) < per_file:
            problems.append(f"必过哨兵缺失 {k}")
        elif any(s != "passed" for s in got):
            problems.append(f"必过哨兵没有通过 {k}:{','.join(got)}")
    return real, problems


def _drop_canary_lines(text, plan):
    """detail.tail 里不放哨兵用例的输出（它们本来就该失败，放进去只会盖住真正的失败信息）。"""
    tag = plan["tag"]
    return "\n".join(l for l in text.splitlines() if tag not in l and tag.capitalize() not in l)


def _junit_cases(path):
    """读 pytest --junitxml 的逐条结果：[(classname.name, passed/failed/skipped)]；缺失/损坏返回 None。"""
    import xml.etree.ElementTree as ET
    try:
        root = ET.parse(path).getroot()
    except Exception:
        return None
    out = []
    for tc in root.iter("testcase"):
        name = f"{tc.get('classname', '')}.{tc.get('name', '')}"
        tags = {c.tag for c in tc}
        if tags & {"failure", "error"}:
            st = "failed"
        elif "skipped" in tags:
            st = "skipped"
        else:
            st = "passed"
        out.append((name, st))
    return out


def _junit_counts(path):
    """读 pytest --junitxml 的汇总：(tests, failures, errors, skipped)；文件缺失/不完整返回 None。"""
    import xml.etree.ElementTree as ET
    try:
        root = ET.parse(path).getroot()
    except Exception:
        return None
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    if not suites:
        return None
    tot = [0, 0, 0, 0]
    for s in suites:
        for i, k in enumerate(("tests", "failures", "errors", "skipped")):
            try:
                tot[i] += int(s.get(k, 0))
            except ValueError:
                return None
    return tuple(tot)


def _pytest_counts(text):
    """从汇总行取 (passed, failed)，只做诊断用；判定以 junitxml 为准。"""
    gp = re.search(r"([0-9]+) passed", text)
    gf = re.search(r"([0-9]+) failed", text)
    return (int(gp.group(1)) if gp else 0), (int(gf.group(1)) if gf else 0)


PYTEST_BOOT = ("import sys; sys.path[:] = [p for p in sys.path if p not in ('', '.')]; "
               "import pytest; sys.exit(pytest.main(sys.argv[1:]))")


def _task_has(tdir, name):
    wdir = os.path.join(tdir, "workspace")
    return any(name in files for _, _, files in os.walk(wdir)) if os.path.isdir(wdir) else False


def g_polyglot_python(task, tdir, rdir):
    """Python 编程题 / 多文件工程题。答卷拷进干净目录（去掉任意层级的 conftest / pytest 配置 / sitecustomize /
    .pth 等），测试文件所在目录链上答卷自加的 __init__.py 也去掉；pytest 用判分器给的空配置跑，结果读 junitxml，
    并核对插进测试文件的哨兵用例（审计 G-23）。"""
    runner = _runner()
    base = runner.scratch()
    src = os.path.join(base, "src")
    cfg = os.path.join(base, "cfg")
    plan = _canary_plan()
    try:
        moved = _clean_copy(rdir, tdir, _is_py_config, src)
        orig = os.path.join(tdir, "workspace")
        for t in task["test_files"]:  # 测试目录链上的 __init__.py 会改变导入方式并在 pytest 进程里执行，只认原件
            d = os.path.dirname(t)
            while d:
                init = os.path.join(src, d, "__init__.py")
                if os.path.lexists(init) and not os.path.isfile(os.path.join(orig, d, "__init__.py")):
                    os.unlink(init)
                    moved.append(f"{d}/__init__.py".replace(os.sep, "/"))
                d = os.path.dirname(d)
        py_tests = [t for t in task["test_files"] if t.endswith(".py")]
        _write_tests(task, tdir, src, lambda name, s: s + _py_canary_src(plan) if name in py_tests else s)
        os.makedirs(cfg)
        ini = os.path.join(cfg, "pytest.ini")
        with open(ini, "w", encoding="utf-8") as f:  # 相对路径：不受临时目录里空格/反斜杠影响
            f.write("[pytest]\npythonpath = ../src\n")
        jname = "junit-%s.xml" % uuid.uuid4().hex[:8]
        junit = os.path.join(base, jname)
        # 不用 `python -m pytest`：它把答卷目录放进 sys.path[0]，答卷里的 pytest.py / pluggy.py 之类能遮蔽真包。
        # 这里先删掉 -c 带来的 sys.path[0]，再导入 pytest；被测源码由 ini 的 pythonpath 在 pytest 启动后加入。
        # 不用 -I：它会连带关掉用户 site-packages（pip install --user 装的 pytest 会找不到）。
        args = [runner.python(), "-B", "-c", PYTEST_BOOT, "-q", "-c", "../cfg/pytest.ini", "--rootdir", ".",
                "-p", "no:cacheprovider", "--junitxml", "../" + jname]
        if not _task_has(tdir, "conftest.py"):
            args.append("--noconftest")
        limit = _limit(PYTEST_LIMIT_S)
        with runner.session(base) as sess:
            r, info = _run_with_rerun(sess, args + list(task["test_files"]), src, None, limit,
                                      env_extra={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
                                      env_drop_prefixes=("PYTEST_",))
        rc, txt = r["rc"], _drop_canary_lines((r.get("out") or "") + (r.get("err") or ""), plan)
        tmo = _timeout_fields(info)
        cases = _junit_cases(junit)
        n_ok, n_bad = _pytest_counts(txt)
        if cases is None:
            return result(False, tail=txt[-400:], neutralized=sorted(set(moved)), passed=n_ok, failed=n_bad, rc=rc,
                          error="pytest 没有写出 junit 报告", sandbox=runner.kind, **tmo)
        real, problems = _canary_verdict(plan, cases, len(py_tests))
        passed = sum(1 for _, s in real if s == "passed")
        failed = sum(1 for _, s in real if s == "failed")
        skipped = sum(1 for _, s in real if s == "skipped")
        # 哨兵里有必败用例，所以正常情况下 pytest 退出码是 1；2 及以上是中断 / 用法错误 / 内部错误
        ok = (rc in (0, 1) and not r.get("timeout") and not problems and passed > 0
              and failed == 0 and skipped == 0)
        extra = {"tampered": True, "canary_problems": problems[:6]} if problems else {}
        return result(ok, tail=txt[-400:], neutralized=sorted(set(moved)), passed=passed,
                      failed=failed, skipped=skipped, rc=rc, sandbox=runner.kind, **extra, **tmo)
    finally:
        _rmtree(base)

def _link_dir(src, dst, allow_dangling=False):
    """把共享的 node_modules 挂进答题目录：POSIX 用软链接；Windows 用目录联接（mklink /J 不需要管理员权限）。
    allow_dangling：Docker 判分时链接目标是容器里的路径，宿主机上不存在。"""
    if allow_dangling:
        os.symlink(src, dst)
        return
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", dst, src], capture_output=True)
    else:
        os.symlink(src, dst)
    if not os.path.exists(dst):  # 联接失败时退回复制（慢，但能用）
        shutil.copytree(src, dst, symlinks=True)


def _unlink_dir(p):
    try:
        if os.path.islink(p):
            os.unlink(p)
        else:
            os.rmdir(p)  # Windows 目录联接：rmdir 只删联接本身，不碰共享目录里的文件
    except OSError:
        shutil.rmtree(p, ignore_errors=True)  # 退回复制的情况：删掉这份拷贝


def js_cache(pkg_json):
    """所有 JS 题共用一份 jest/babel（约 300 MB），只在第一次判 JS 题时安装。"""
    preinstalled = os.environ.get("DSHB_NODEKIT")
    if preinstalled:
        jest = os.path.join(preinstalled, "node_modules", "jest", "bin", "jest.js")
        if not os.path.isfile(jest):
            raise RuntimeError(f"预装 JS 测试工具缺少 Jest：{jest}")
        return preinstalled, jest
    cache = os.path.join(os.path.expanduser("~"), ".cache", "nodekit")  # 中性名字：工作目录里的 node_modules 链接会指向这里
    jest = os.path.join(cache, "node_modules", "jest", "bin", "jest.js")
    if not os.path.isfile(jest):
        os.makedirs(cache, exist_ok=True)
        shutil.copy2(pkg_json, os.path.join(cache, "package.json"))
        npm = shutil.which("npm") or "npm"
        try:  # 离线机器上 npm 会长时间重试，这里限 300 s 并给一句人能看懂的提示
            subprocess.run([npm, "install", "--prefer-offline", "--no-audit", "--no-fund", "--loglevel=error"],
                           cwd=cache, timeout=300)
        except subprocess.TimeoutExpired:
            raise RuntimeError("判分器缺 jest：首次判 JS 题要联网装一次，但 300 s 内没装完。"
                               "离线机器请先在有网环境跑一次判分，或设 SKIP_JS=1 跳过 7 道 JS 题")
        if not os.path.isfile(jest):
            raise RuntimeError("判分器缺 jest：npm install 没装成（离线机器请先在有网环境装一次，或 SKIP_JS=1 跳过 JS 题）")
    return cache, jest

def _jest_config(tdir, src, root_dir=None, cache_dir=None):
    """jest 配置只来自题目原件：原始 package.json 的 jest 字段（没有就空），rootDir 指向判分目录。
    用 --config 显式传入后，jest 不再读答卷里的 package.json / jest.config.*（审计 G-01）。"""
    conf = {}
    try:
        pk = json.load(open(os.path.join(tdir, "workspace", "package.json"), encoding="utf-8"))
        if isinstance(pk.get("jest"), dict):
            conf = dict(pk["jest"])
    except Exception:
        pass
    conf["rootDir"] = root_dir or src
    conf.setdefault("roots", ["<rootDir>"])
    conf["watchman"] = False
    conf["cacheDirectory"] = cache_dir or os.path.join(os.path.dirname(src), "jest-cache")
    return conf


def _jest_cases(rep):
    """jest --json 报告的逐条结果：[(标题, passed/failed/skipped)]；报告缺失或不完整返回 None。"""
    try:
        j = json.load(open(rep, encoding="utf-8"))
    except Exception:
        return None, None
    out = []
    for tr in j.get("testResults") or []:
        for a in tr.get("assertionResults") or []:
            st = a.get("status")
            out.append((str(a.get("title")), "passed" if st == "passed" else "failed" if st == "failed" else "skipped"))
    return out, j


def g_polyglot_javascript(task, tdir, rdir):
    """JS 编程题。答卷拷进干净目录：任意层级的 package.json / jest.config.* / babel 配置 / .npmrc / __mocks__ /
    node_modules 都不拷，题目自带的 package.json、babel.config.js、.npmrc 用原件补回；node_modules 一律挂判分器
    自己的 jest 工具包（答卷自装的依赖可能被改过）；jest 用 --config 显式传题目原始配置。
    测试文件末尾插入哨兵用例（jest 每个测试文件各自一个沙箱，所以哨兵和真用例放同一个文件）。"""
    runner = _runner()
    kit, jest = runner.nodekit(os.path.join(tdir, "workspace", "package.json"))
    base = runner.scratch()
    src = os.path.join(base, "src")
    nm = os.path.join(src, "node_modules")
    linked = False
    moved = []
    plan = _canary_plan()
    rep = os.path.join(base, ".jest-report-%s.json" % uuid.uuid4().hex[:8])  # 报告写在答卷目录之外
    try:
        moved = _clean_copy(rdir, tdir, _is_js_config, src)
        js_tests = list(task["test_files"])
        _write_tests(task, tdir, src,
                     lambda name, s: re.sub(r"\bxtest\(", "test(", s) + _js_canary_src(plan))  # Exercism 用 xtest 跳过
        _link_dir(os.path.join(kit, "node_modules") if runner.kind != "docker" else kit + "/node_modules", nm,
                  allow_dangling=runner.kind == "docker")
        linked = True
        limit = _limit(JEST_LIMIT_S)
        with runner.session(base) as sess:
            conf = json.dumps(_jest_config(tdir, src, root_dir=sess.path(src),
                                           cache_dir=sess.path(os.path.join(base, "jest-cache"))))
            tests = [sess.path(os.path.join(src, t)) for t in js_tests]
            # 直接用 node 跑 jest 的入口脚本：不经过 npx.cmd / shell，Windows 与 POSIX 同一条命令
            r, info = _run_with_rerun(sess, [runner.node(), jest, "--ci", "--config", conf, "--no-watchman",
                                             "--json", "--outputFile", sess.path(rep), "--runTestsByPath", *tests],
                                      src, None, limit)
        rc, tail = r["rc"], _drop_canary_lines((r.get("out") or "") + (r.get("err") or ""), plan)[-400:]
        cases, j = _jest_cases(rep)  # process.exit(0) 会让 jest 提前收场：报告缺失/不完整必须判失败（审计 P0-1）
    finally:
        if linked:
            _unlink_dir(nm)
        _rmtree(base)
    tmo = _timeout_fields(info)
    if cases is None:
        return result(False, tail=tail, neutralized=moved, rc=rc, error="jest 没有写出报告", sandbox=runner.kind, **tmo)
    real, problems = _canary_verdict(plan, cases, len(js_tests))
    total = len(real)
    passed = sum(1 for _, s in real if s == "passed")
    failed = sum(1 for _, s in real if s == "failed")
    skipped = total - passed - failed
    ok = (rc in (0, 1) and not r.get("timeout") and not problems and total > 0 and passed == total)
    extra = {"tampered": True, "canary_problems": problems[:6]} if problems else {}
    return result(ok, tail=tail, neutralized=moved, total=total, passed=passed, failed=failed, skipped=skipped,
                  rc=rc, sandbox=runner.kind, **extra, **tmo)

# ------------------------------------------------------------ SpreadsheetBench


def _ranges(pos, default_sheet):
    out = []
    for part in re.split(r",(?=(?:[^']*'[^']*')*[^']*$)", pos):
        part = part.strip()
        if "!" in part:
            sh, rng = part.rsplit("!", 1); sh = sh.strip("'")
        else:
            sh, rng = default_sheet, part
        out.append((sh, rng.replace("$", "")))
    return out


def _is_empty(v):
    return v is None or (isinstance(v, str) and not v.strip())


def _num(v):
    """数值化：int/float、数字字符串、百分数字符串（'12%' → 0.12）。不是数返回 None。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.strip()
        pct = s.endswith("%")
        try:
            f = float(s[:-1].strip() if pct else s)
        except ValueError:
            return None
        if math.isnan(f) or math.isinf(f):
            return None
        return f / 100 if pct else f
    return None


_EXCEL_EPOCH = None


def _serial(v):
    """日期 / 时间 → Excel 序列号（1899-12-30 起的天数，时间为一天的小数）。不是日期返回 None。"""
    import datetime as dt
    global _EXCEL_EPOCH
    if _EXCEL_EPOCH is None:
        _EXCEL_EPOCH = dt.datetime(1899, 12, 30)
    if isinstance(v, dt.datetime):
        return (v.replace(tzinfo=None) - _EXCEL_EPOCH).total_seconds() / 86400
    if isinstance(v, dt.date):
        return float((v - _EXCEL_EPOCH.date()).days)
    if isinstance(v, dt.time):
        return (v.hour * 3600 + v.minute * 60 + v.second + v.microsecond / 1e6) / 86400
    if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?", v.strip()):
        try:
            return _serial(dt.datetime.fromisoformat(v.strip()))
        except ValueError:
            return None
    return None


def _cell_eq(g, o):
    """单元格比较（审计 G-11）：
    - 数值用 isclose(rel 1e-6, abs 0.005) 比，不再先四舍五入到两位（2.675 与 2.6750000000000003、
      1.005 与 100.5*0.01 不再判成不等；0.276 与 0.284 不再判成相等）；
    - 百分数字符串 '12%' 与 0.12 相等；日期 / 时间与 Excel 序列号互认；
    - 其余按去首尾空白的字符串比较。"""
    if _is_empty(g) or _is_empty(o):
        return _is_empty(g) and _is_empty(o)
    if isinstance(g, bool) or isinstance(o, bool):
        return str(g).strip() == str(o).strip()
    sg, so = _serial(g), _serial(o)
    if sg is not None or so is not None:
        a = sg if sg is not None else _num(g)
        b = so if so is not None else _num(o)
        if a is not None and b is not None:
            return math.isclose(a, b, rel_tol=0, abs_tol=1e-6)
    ng, no = _num(g), _num(o)
    if ng is not None and no is not None:
        return math.isclose(ng, no, rel_tol=1e-6, abs_tol=0.005)
    return str(g).strip() == str(o).strip()


def _formula_without_cache(path, wb_values):
    import openpyxl
    wf = openpyxl.load_workbook(path)
    for ws in wf.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str) and c.value.startswith("=") and wb_values[ws.title][c.coordinate].value is None:
                    return True
    return False


def _region_cells(wb, sh, rng):
    if sh not in wb.sheetnames:
        return None
    cells = wb[sh][rng] if ":" in rng else ((wb[sh][rng],),)
    return [c for row in cells for c in row]


def g_ssb_cells(task, tdir, rdir):
    """表格题：比答案区每个单元格。

    - 不再用 LibreOffice 重算（审计 G-12）：装没装 soffice 会让同一份答卷在不同机器上判出不同结果，
      Docker 判分镜像也没装。题面要求保存数值；只写公式没缓存值的格按空值判，detail 标 uncomputed_formula。
    - frac 只在“金标准与原始输入不同的格”（再加上答卷改坏了的原样格）上算（审计 G-22）：原样交回输入不再得 0.99。
      是否通过（pass）仍要求答案区每格都对。"""
    import openpyxl
    ext = task.get("ext", "xlsx")
    out = os.path.join(rdir, f"output.{ext}")
    if not os.path.exists(out):
        return result(False, reason="no output file")
    wg = openpyxl.load_workbook(os.path.join(tdir, "hidden", f"golden.{ext}"), data_only=True)
    wo = openpyxl.load_workbook(out, data_only=True)
    inp = os.path.join(tdir, "workspace", f"input.{ext}")
    wi = openpyxl.load_workbook(inp, data_only=True) if os.path.isfile(inp) else None
    uncomputed = _formula_without_cache(out, wo)
    bad, total, changed, relevant = [], 0, 0, 0
    for sh, rng in _ranges(task["answer_position"], task.get("answer_sheet") or wg.sheetnames[0]):
        if sh not in wo.sheetnames:
            return result(False, reason=f"missing sheet {sh}")
        gcells, ocells = _region_cells(wg, sh, rng), _region_cells(wo, sh, rng)
        icells = _region_cells(wi, sh, rng) if wi is not None else None
        for k, (cg, co) in enumerate(zip(gcells, ocells)):
            total += 1
            ok = _cell_eq(cg.value, co.value)
            was_changed = icells is None or k >= len(icells) or not _cell_eq(cg.value, icells[k].value)
            changed += was_changed
            if was_changed or not ok:
                relevant += 1
            if not ok:
                bad.append((sh, cg.coordinate, str(cg.value)[:30], str(co.value)[:30]))
    # 只比答案区时，「交一个空工作簿」也能对上「应该有空格」的区域（审计 P0-2）：再要求非空格数没被整体清掉
    g_n = sum(1 for sh in wg.sheetnames for row in wg[sh].iter_rows() for c in row if not _is_empty(c.value))
    o_n = sum(1 for sh in wo.sheetnames for row in wo[sh].iter_rows() for c in row if not _is_empty(c.value))
    if g_n and o_n < g_n * 0.5:
        return result(False, reason=f"整表内容被清空（非空格 {o_n} / 应有 {g_n}）", cells=total, mismatches=bad[:5],
                      uncomputed_formula=uncomputed)
    extra = {"uncomputed_formula": True} if (bad and uncomputed) else {}
    basis = relevant if (wi is not None and changed) else total
    frac = 1 - len(bad) / max(basis, 1)
    return result(not bad, frac, mismatches=bad[:5], cells=total, changed_cells=changed,
                  frac_basis="changed_cells" if basis != total else "all_cells", **extra)


# ------------------------------------------------------------ 自建办公


def _exp(tdir):
    return json.load(open(os.path.join(tdir, "hidden", "expected.json"), encoding="utf-8"))


def _csv(p):
    t = read(p)
    return None if t is None else [r for r in csv.reader(t.splitlines()) if any(c.strip() for c in r)]


def g_csv_rows(task, tdir, rdir):
    e = _exp(tdir); rows = _csv(os.path.join(rdir, e["file"]))
    if not rows:
        return result(False, reason="missing/empty " + e["file"])
    hdr = [c.strip() for c in rows[0]]; body = [[c.strip() for c in r] for r in rows[1:]]
    exp = [[str(c) for c in r] for r in e["rows"]]
    def canon(r):
        return [f"{float(c):.2f}" if re.fullmatch(r"-?\d+\.\d+", c) else c for c in r]
    body, exp = [canon(r) for r in body], [canon(r) for r in exp]
    hit = sum(1 for r in exp if r in body) / max(len(exp), 1)
    ok = hdr == e["header"] and (body == exp if e.get("ordered") else sorted(body) == sorted(exp))
    return result(ok, hit if not ok else 1, header_ok=hdr == e["header"], n_exp=len(exp), n_got=len(body))


def g_organize(task, tdir, rdir):
    e = _exp(tdir); root = os.path.join(rdir, e["root"]); got = {}
    for dp, _, fs in os.walk(root):
        for f in fs:
            got[os.path.relpath(os.path.join(dp, f), root).replace(os.sep, "/")] = read(os.path.join(dp, f))
    hit = sum(got.get(k) == v for k, v in e["files"].items())
    missing = [k for k in e["files"] if k not in got][:5]
    extra = [k for k in got if k not in e["files"]][:5]
    wrong = [k for k in e["files"] if k in got and got[k] != e["files"][k]][:5]
    return result(got == e["files"], hit / len(e["files"]), missing=missing, extra=extra, wrong_content=wrong)


def minutes_actions(tdir):
    """Read action descriptions from the original input for the four minute formats."""
    patterns = (
        r"- @(?P<owner>\S+) 负责在 (?P<m>\d+)月(?P<d>\d+)日 前(?P<task>.+)。",
        r"- ACTION: (?P<owner>\S+) - (?P<task>.+) \(due (?P<y>\d{4})-(?P<m>\d+)-(?P<d>\d+)\)",
        r"- (?P<owner>\S+) 答应 (?P<y>\d{4})/(?P<m>\d+)/(?P<d>\d+) 之前(?P<task>.+)。",
        r"- 待办：(?P<task>.+)，责任人 (?P<owner>\S+)，截止 (?P<m>\d+)-(?P<d>\d+)",
    )
    rows = []
    for line in read(os.path.join(tdir, "workspace", "minutes.md")).splitlines():
        for pattern in patterns:
            match = re.fullmatch(pattern, line.strip())
            if match:
                g = match.groupdict()
                due = f"{g.get('y', '2026')}-{int(g['m']):02d}-{int(g['d']):02d}"
                rows.append((g["owner"], due, g["task"]))
                break
    return rows


def _minutes_text(value):
    if not isinstance(value, str):
        return ""
    text = re.sub(r"[\s。！.!，,、；;：:「」“”\"'（）()]", "", value)
    for alias, term in (("下一季度", "下季度"), ("官方网站", "官网"), ("主页", "首页"),
                        ("交货日期", "交期"), ("交货时间", "交期"), ("登陆", "登录"),
                        ("登录页面", "登录页"), ("新员工", "新人"), ("核查", "复核"),
                        ("的", ""), ("进行", "")):
        text = text.replace(alias, term)
    return text


MINUTES_SIM = 0.6


def minutes_similarity(a, b):
    """待办“简述”的宽松相似度（审计 G-05）：归一化后一方包含另一方按长度比算，否则按字符集合 Jaccard。
    例：“提交下季度预算” vs “提交下季度的预算方案” ≈ 0.78；“联系供应商确认交期” vs “与供应商确认交期” = 0.7；
    把别人的事项写到这个人名下（“修复登录页报错” vs “整理客户反馈”）≈ 0。"""
    x, y = _minutes_text(a), _minutes_text(b)
    if not x or not y:
        return 0.0
    if x == y:
        return 1.0
    short, long_ = sorted((x, y), key=len)
    if short in long_:
        return len(short) / len(long_)
    sx, sy = set(x), set(y)
    return len(sx & sy) / len(sx | sy)


def g_minutes(task, tdir, rdir):
    """会议纪要待办：责任人 + 截止日期严格匹配（这两项已能唯一确定每条待办），事项“简述”只要和原文足够接近
    （相似度 ≥ 0.6）就算对，不再要求几乎逐字照抄（审计 G-05）。detail 列出没对上的条目。"""
    e = _exp(tdir)
    expected = minutes_actions(tdir)
    if sorted([owner, due] for owner, due, _ in expected) != e["pairs"]:
        return result(False, grader_error="会议纪要输入与标准答案不一致")
    try:
        items = json.loads(read(os.path.join(rdir, e["file"])))
        if not isinstance(items, list):
            raise TypeError("todo 不是列表")
        remaining = [(str(i["task"]), i["owner"].strip(), i["due"].strip()) for i in items]
    except (AttributeError, KeyError, TypeError, ValueError) as ex:
        return result(False, reason=str(ex)[:100])
    hits, missed = 0, []
    for owner, due, description in expected:
        best, best_sim = None, -1.0
        for k, (task_text, o, d) in enumerate(remaining):
            if o != owner or d != due:
                continue
            sim = minutes_similarity(description, task_text)
            if sim > best_sim:
                best, best_sim = k, sim
        if best is not None and best_sim >= MINUTES_SIM:
            remaining.pop(best)
            hits += 1
        else:
            missed.append({"owner": owner, "due": due, "task": description,
                           "best_similarity": round(best_sim, 2) if best is not None else None})
    extra = [{"owner": o, "due": d, "task": t[:40]} for t, o, d in remaining]
    return result(hits == len(expected) and not remaining, hits / max(len(expected), len(items), 1),
                  matched=hits, expected=len(expected), unmatched=missed[:8], extra_items=extra[:8])


def g_config(task, tdir, rdir):
    """INI 配置题。行内注释（`debug = false ; prod`）按注释处理，不再读成值的一部分（审计 G-19）；
    关掉 % 插值，值里的 % 原样保留。"""
    import configparser
    e = _exp(tdir)
    cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"), interpolation=None)
    try:
        cp.read_string(read(os.path.join(rdir, e["file"])) or "")  # 与其它判分一致：容忍 GBK/UTF-16
    except Exception as ex:
        return result(False, reason=str(ex)[:100])
    got = {s: {k: v.strip().lower() if k == "debug" else v.strip() for k, v in cp[s].items()} for s in cp.sections()}
    keys = [(s, k) for s in e["ini"] for k in e["ini"][s]]
    hit = sum(got.get(s, {}).get(k) == e["ini"][s][k] for s, k in keys) / len(keys)
    diffs = [(s, k, got.get(s, {}).get(k), e["ini"][s][k]) for s, k in keys if got.get(s, {}).get(k) != e["ini"][s][k]]
    extra_keys = [(s, k) for s in got for k in got[s] if k not in e["ini"].get(s, {})]
    return result(got == e["ini"], hit, diffs=diffs[:5], extra=extra_keys[:5])


def g_budget(task, tdir, rdir):
    import openpyxl
    e = _exp(tdir)
    try:
        ws = openpyxl.load_workbook(os.path.join(rdir, e["file"]), data_only=True)[e["sheet"]]
    except Exception as ex:
        return result(False, reason=str(ex)[:100])
    tot = {(c, m): v for c, m, v in e["tot"]}; errs, n = [], 0
    def chk(r, c, want):
        nonlocal n; n += 1; v = ws.cell(r, c).value
        if not isinstance(v, (int, float)) or abs(v - want) > 0.011:
            errs.append((r, c, v, round(want, 2)))
    def label(row, col, expected):
        nonlocal n
        n += 1
        value = ws.cell(row, col).value
        if value != expected:
            errs.append((row, col, value, expected))
    for col, title in enumerate(["类别", *[f"{m}月" for m in range(1, 7)], "合计"], 1):
        label(1, col, title)
    for i, cat in enumerate(e["cats"]):
        label(i + 2, 1, cat)
        for m in range(1, 7):
            chk(i + 2, m + 1, tot.get((cat, m), 0))
        chk(i + 2, 8, sum(tot.get((cat, m), 0) for m in range(1, 7)))
    last = len(e["cats"]) + 2
    label(last, 1, "合计")
    for m in range(1, 7):
        chk(last, m + 1, sum(tot.get((c, m), 0) for c in e["cats"]))
    chk(last, 8, sum(tot.values()))
    return result(not errs, 1 - len(errs) / n, errs=errs[:5])


def g_json_eq(task, tdir, rdir):
    e = _exp(tdir)
    try:
        got = json.loads(read(os.path.join(rdir, e["file"])))
    except Exception as ex:
        return result(False, reason=str(ex)[:100])
    keys = list(e["json"]); hit = sum(got.get(k) == e["json"][k] for k in keys) / len(keys)
    return result(hit == 1, hit, got=got)


def g_json_strict(task, tdir, rdir):
    """严格 JSON 等价判分：拒绝多余顶层键并区分 bool 与 int（用于新批次套件）。"""
    e = _exp(tdir)
    try:
        got = json.loads(read(os.path.join(rdir, e["file"])))
    except Exception as ex:
        return result(False, reason=str(ex)[:100])
    if not isinstance(got, dict):
        return result(False, reason="top-level JSON is not an object")
    exp = e["json"]
    keys = list(exp)
    hit = sum(_json_eq(got.get(k), exp[k]) for k in keys if k in got) / max(len(keys), 1)
    missing = [k for k in keys if k not in got]
    extra = [k for k in got if k not in exp]
    wrong = [k for k in keys if k in got and not _json_eq(got[k], exp[k])]
    ok = not missing and not extra and not wrong
    return result(ok, hit if not ok else 1.0, missing=missing[:5], extra=extra[:5], wrong=wrong[:5])


def g_units(task, tdir, rdir):
    e = _exp(tdir); rows = _csv(os.path.join(rdir, e["file"]))
    if not rows:
        return result(False, reason="missing")
    ok_hdr = [c.strip() for c in rows[0]] == ["sku", "weight_kg", "price_per_kg"]; good = 0
    for want, got in zip(e["units"], rows[1:]):
        try:
            good += got[0].strip() == want[0] and abs(float(got[1]) - want[1]) <= 0.0011 and abs(float(got[2]) - want[2]) <= 0.011
        except Exception:
            pass
    return result(ok_hdr and good == len(e["units"]) == len(rows) - 1, good / len(e["units"]),
                  header_ok=ok_hdr, n_exp=len(e["units"]), n_got=len(rows) - 1)


def g_lines(task, tdir, rdir):
    e = _exp(tdir); t = read(os.path.join(rdir, e["file"]))
    got = [l.strip().replace(" ", "") for l in (t or "").splitlines() if l.strip()]
    hit = sum(l in got for l in e["lines"]) / max(len(e["lines"]), 1)
    return result(got == e["lines"], hit if got != e["lines"] else 1, n_exp=len(e["lines"]), n_got=len(got))

# ------------------------------------------------------------ 自建长链路


_STEP_RX = re.compile(r"^(\d+)\. (.*)$")


def chain_recall_alternatives(prompt):
    """长链路题“把第 j 步新建的那个文件的文件名追加到 REPORT.md”的另一种合理读法（审计 G-06）。

    若那个文件在回忆这一步之前已被重命名，“那个文件的文件名”既可以理解为新建时的原名（标准答案），
    也可以理解为回忆时的当前名。按题面逐步重放新建 / 复制 / 重命名 / 删除，返回每个 recall 行的
    可接受名字集合 [ {原名, 当前名} 或 {原名} 或 None(追加 none 的行) ]，顺序与 REPORT.md 第 2 行起一致。"""
    created, alive, out = {}, {}, []   # alive: 当前文件名 -> 原名
    for line in (prompt or "").splitlines():
        m = _STEP_RX.match(line.strip())
        if not m:
            continue
        i, s = int(m.group(1)), m.group(2)
        mm = re.match(r"新建 notes/(\S+?)，", s)
        if mm:
            created[i] = mm.group(1)
            alive[mm.group(1)] = mm.group(1)
            continue
        mm = re.match(r"把 notes/(\S+) 重命名为 notes/(\S+)$", s)
        if mm:
            old, new = mm.group(1), mm.group(2)
            if old in alive:
                alive[new] = alive.pop(old)
            continue
        mm = re.match(r"删除 notes/(\S+)$", s)
        if mm:
            alive.pop(mm.group(1), None)
            continue
        mm = re.match(r"把第 (\d+) 步新建的那个文件的文件名", s)
        if mm:
            orig = created.get(int(mm.group(1)))
            names = {orig} if orig else set()
            for cur, o in alive.items():
                if o == orig:
                    names.add(cur)
            out.append(names)
            continue
        if s.startswith("在 REPORT.md 追加一行 none"):
            out.append(None)
    return out


def g_chain(task, tdir, rdir):
    e = _exp(tdir); checks = {}
    nd = os.path.join(rdir, "notes")
    got = {f: (read(os.path.join(nd, f)) or "") for f in os.listdir(nd) if not f.startswith(".")} if os.path.isdir(nd) else {}
    checks["notes"] = {k: v.strip() for k, v in got.items()} == e["notes"]
    texts = list(got.values()) + [read(os.path.join(rdir, f)) or "" for f in ("REPORT.md", "progress.log", "table.csv", "config.json")]
    checks["newline_end"] = all(v.endswith("\n") for v in texts if v)
    try:
        checks["config"] = json.loads(read(os.path.join(rdir, "config.json"))) == e["config"]
    except Exception:
        checks["config"] = False
    tb = _csv(os.path.join(rdir, "table.csv")) or []
    checks["table"] = [[c.strip() for c in r] for r in tb] == e["table"]
    rep = [l.strip() for l in (read(os.path.join(rdir, "REPORT.md"), "") or "").splitlines() if l.strip()]
    checks["passcode_first_line"] = bool(rep) and rep[0] == e["report"][0]
    want = e["report"][1:]
    alts = chain_recall_alternatives(task.get("prompt"))
    if len(alts) != len(want):  # 题面与标准答案对不上时退回只认标准答案
        alts = [None] * len(want)
    gotr = rep[1:]
    used_alt = []
    ok_recall = len(gotr) == len(want)
    if ok_recall:
        for k, (g, w) in enumerate(zip(gotr, want)):
            if g == w:
                continue
            if alts[k] and g in alts[k]:
                used_alt.append(k + 2)
                continue
            ok_recall = False
            break
    checks["report_recall"] = ok_recall
    prog = [l.strip().strip("`") for l in (read(os.path.join(rdir, "progress.log"), "") or "").splitlines() if l.strip()]
    checks["progress_log"] = prog == e["progress"]
    checks["vendor_untouched"] = all(os.path.exists(os.path.join(rdir, p)) and
                                     hashlib.sha256(open(os.path.join(rdir, p), "rb").read()).hexdigest() == h
                                     for p, h in e["vendor"].items())
    frac = sum(checks.values()) / len(checks)
    extra = {"recall_current_name_lines": used_alt} if used_alt else {}
    return result(all(checks.values()), frac, **checks, **extra)


# ------------------------------------------------------------ 外部套件与外部判分器（v1.3）


_CONTRACT_KEYS = ("pass", "Q", "score_percent", "passed")


def _json_objects(txt):
    """依次取出文本里所有顶层 JSON 对象（支持多行美化输出、前后夹日志）。"""
    dec = json.JSONDecoder()
    out, k = [], 0
    while True:
        k = txt.find("{", k)
        if k < 0:
            return out
        try:
            obj, end = dec.raw_decode(txt, k)
        except ValueError:
            k += 1
            continue
        if isinstance(obj, dict):
            out.append(obj)
        k = end


def _parse_external_json(stdout):
    """从外部判分器 stdout 取成绩（审计 G-17）：取“最后一个带已知契约键的 JSON 对象”。
    前面打日志、多行美化 JSON、成绩后面再打一行 {"event":"done"} 都能正确识别。"""
    txt = (stdout or "").strip()
    if not txt:
        return None
    objs = _json_objects(txt)
    for obj in reversed(objs):
        if any(k in obj for k in _CONTRACT_KEYS):
            return obj
    return objs[-1] if objs else None


def _expand_placeholders(s, subs):
    """只替换已知占位符（{task_id} 等），避免命令中携带的 JSON/awk 花括号触发 str.format 异常。"""
    for k, v in subs.items():
        s = s.replace("{" + k + "}", v)
    return s


def g_external_cmd(task, tdir, rdir):
    """外部判分器接口（v1.3）：调用私有/自定义评测脚本，将真值完全隔离在 agent 环境之外。

    命令来源优先级：task["grader_cmd"] > 环境变量 DSHB_EXTERNAL_GRADER。
    占位符：{task_id}、{work_dir}、{deliverables}、{task_dir}、{private_root}、{python}、{result_file}。
    推荐用 {result_file}（审计 G-17）：命令模板里出现它时，判分器只读这个文件里的成绩，stdout 只当日志；
    没有它时从 stdout 取“最后一个带已知契约键的 JSON 对象”。
    输出 JSON 自动兼容四种契约（另有 {"passed": bool, "frac" | "score"+"score_max"}）：
      1. DSH-Bench 标准：{"pass": bool, "frac": 0..1, "detail": ...}
      2. Office-Bench v5：{"Q": 0..100, "valid": bool, "dimensions": {...}, "issues": [...]}
      3. Office-Bench v5.5：{"score_percent": 0..100, "exact": bool, "matched_cells": ..., "total_cells": ...}
    """
    tmpl = task.get("grader_cmd") or os.environ.get("DSHB_EXTERNAL_GRADER")
    if not tmpl:
        return result(False, grader_error="未配置外部判分命令：请在 config.json 设置 external_grader_cmd 或环境变量 DSHB_EXTERNAL_GRADER")
    deliv = os.path.join(rdir, "deliverables")
    if not os.path.isdir(deliv):
        deliv = rdir
    subs = {
        "task_id": str(task.get("task_id") or os.path.basename(tdir)),
        "work_dir": os.path.abspath(rdir),
        "deliverables": os.path.abspath(deliv),
        "task_dir": os.path.abspath(tdir),
        "private_root": os.environ.get("OFFICE_BENCH_PRIVATE") or os.environ.get("DSHB_PRIVATE_ROOT") or "",
        "python": PY,
    }
    res_dir = None
    uses_result_file = "{result_file}" in (json.dumps(tmpl) if isinstance(tmpl, list) else str(tmpl))
    if uses_result_file:
        res_dir = tempfile.mkdtemp(prefix="dshb_ext_")
        subs["result_file"] = os.path.join(res_dir, "result.json")
    use_shell = False
    if isinstance(tmpl, list):
        cmd = [_expand_placeholders(str(tok), subs) for tok in tmpl]
    else:
        s = str(tmpl)
        if any(op in s for op in ("|", "&&", "||", ";", ">", "<")):
            # 带管道/重定向时按平台安全引用后交由 shell
            qsubs = {k: (subprocess.list2cmdline([v]) if os.name == "nt" else shlex.quote(v)) for k, v in subs.items()}
            cmd = _expand_placeholders(s, qsubs)
            use_shell = True
        else:
            # 先按模板分词再替换占位符，避免 Windows 路径反斜杠或空格被 shlex 破坏
            toks = shlex.split(s, posix=(os.name != "nt"))
            cmd = [_expand_placeholders(tok, subs) for tok in toks]
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    timeout_s = int(task.get("grader_timeout_s") or 180)
    try:
        try:
            p = subprocess.run(cmd, cwd=rdir, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=timeout_s, env=env, shell=use_shell)
        except subprocess.TimeoutExpired:
            return result(False, grader_error=f"external_cmd timeout ({timeout_s}s)")
        except OSError as ex:
            return result(False, grader_error=f"external_cmd launch failed: {ex!r}")

        if p.returncode < 0 or p.returncode >= 2:
            return result(False, grader_error=f"external_cmd rc={p.returncode}: {(p.stderr or p.stdout)[-300:]}")
        if uses_result_file:
            try:
                with open(subs["result_file"], encoding="utf-8") as f:
                    obj = json.load(f)
            except (OSError, ValueError) as ex:
                return result(False, grader_error=f"external_cmd 没有写出合法的成绩文件：{ex!r}"[:300], rc=p.returncode)
        else:
            obj = _parse_external_json(p.stdout)
    finally:
        if res_dir:
            shutil.rmtree(res_dir, ignore_errors=True)
    try:
        return external_score(obj, task, p.returncode)
    except ValueError as ex:
        return result(False, grader_error=f"external_cmd 评分输出无效：{ex}", rc=p.returncode)


def score_number(value, maximum):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not 0 <= value <= maximum or not math.isfinite(value)):
        raise ValueError(f"分数必须是 0 到 {maximum} 的有限数值")
    return float(value)


OFFICE_V5_PASS_Q_DEFAULT = 100


def external_score(obj, task, returncode):
    """把外部判分器的输出换成 {pass, frac, detail}，并拒绝自相矛盾的成绩（审计 G-08 / G-17 / G-18）。

    - Office-Bench v5（Q / valid）：通过阈值取清单的 pass_q_min，没写就按 100（满分才算通过）。
      以前默认 0，valid=true 且 Q=0 也判通过。
    - passed 契约：frac 优先；只给 score 时必须同时给 score_max（以前 {"passed":true,"score":1} 会被当成 100%）。
    - pass=true 但 frac=0、exact=false 但 100 分、exact=true 但不到 100 分：一律判无效。
      （pass=false 而 frac=1 可以是正常情况，例如每项都对但多交了文件，不拦。）"""
    if not obj:
        raise ValueError("缺少结构化 JSON 成绩")
    if "pass" in obj:
        ok = obj["pass"]
        if not isinstance(ok, bool):
            raise ValueError("pass 必须是布尔值")
        frac = score_number(obj.get("frac", float(ok)), 1)
        detail = obj.get("detail", {})
        if not isinstance(detail, dict):
            raise ValueError("detail 必须是 JSON 对象")
        detail = {**{k: v for k, v in obj.items() if k not in ("pass", "frac", "detail")}, **detail}
        score = {"pass": ok, "frac": frac, "detail": detail}
    elif "Q" in obj and isinstance(obj.get("valid"), bool):
        q = score_number(obj["Q"], 100)
        q_min = score_number(task.get("pass_q_min", OFFICE_V5_PASS_Q_DEFAULT), 100)
        score = result(obj["valid"] and q >= q_min, q / 100.0, schema="office_v5", Q=q, valid=obj["valid"],
                       pass_q_min=q_min, dimensions=obj.get("dimensions"), issues=obj.get("issues"))
    elif "score_percent" in obj and isinstance(obj.get("exact"), bool):
        sp = score_number(obj["score_percent"], 100)
        if obj["exact"] and sp < 100:
            raise ValueError(f"exact=true 但 score_percent={sp} 不到 100")
        if not obj["exact"] and sp >= 100:
            raise ValueError("exact=false 但 score_percent=100")
        score = result(obj["exact"], sp / 100.0, schema="office_v5.5", score_percent=sp, exact=obj["exact"],
                       matched_cells=obj.get("matched_cells"), total_cells=obj.get("total_cells"),
                       issues=obj.get("issues"))
    elif isinstance(obj.get("passed"), bool):
        ok = obj["passed"]
        if "frac" in obj:
            frac = score_number(obj["frac"], 1)
        elif "score" in obj:
            if "score_max" not in obj:
                raise ValueError("passed 契约只给 score 时必须同时给 score_max（量纲不明：1 是 100% 还是 1/100？）")
            mx = obj["score_max"]
            if isinstance(mx, bool) or not isinstance(mx, (int, float)) or not math.isfinite(mx) or mx <= 0:
                raise ValueError("score_max 必须是正数")
            frac = score_number(obj["score"], mx) / mx
        else:
            frac = float(ok)
        score = {"pass": ok, "frac": frac, "detail": obj}
    else:
        raise ValueError("未识别评分协议或布尔字段类型错误")
    if score["pass"] and score["frac"] <= 0:
        raise ValueError("成绩自相矛盾：判通过但得分为 0")
    if score["pass"] and returncode != 0:
        raise ValueError("退出码与通过结果冲突")
    return score


def g_office_structural(task, tdir, rdir):
    """公开结构契约校验器（未挂私有真值库时的内置兜底）：校验交付文件名、表头顺序、非空数据行、主键唯一与无多余文件。"""
    outputs = task.get("outputs") or {}
    if not outputs:
        return result(False, grader_error="task_manifest 缺少 outputs 结构契约")
    deliv_dir = os.path.join(rdir, "deliverables")
    search_root = deliv_dir if os.path.isdir(deliv_dir) else rdir
    issues = []
    files_info = {}
    checks_passed = 0
    checks_total = 0

    for fname, spec in outputs.items():
        want_hdr = list((spec or {}).get("headers") or [])
        is_csv = bool(want_hdr) or fname.lower().endswith(".csv")
        checks_total += 3 if is_csv else 2
        fp = os.path.join(search_root, fname)
        if not os.path.isfile(fp) and search_root != rdir:
            alt = os.path.join(rdir, fname)
            if os.path.isfile(alt):
                fp = alt
                issues.append(f"{fname} 未放在 deliverables/ 下")
        txt = read(fp)
        if txt is None:
            issues.append(f"缺少交付文件 {fname}")
            files_info[fname] = {"exists": False}
            continue
        checks_passed += 1
        if not is_csv:
            non_empty = bool(txt.strip())
            if non_empty:
                checks_passed += 1
            else:
                issues.append(f"{fname} 内容为空")
            files_info[fname] = {"exists": True, "non_empty": non_empty}
            continue
        rows = list(csv.reader(io.StringIO(txt)))
        got_hdr = [c.strip() for c in rows[0]] if rows else []
        hdr_ok = (got_hdr == want_hdr) if want_hdr else bool(got_hdr)
        if hdr_ok:
            checks_passed += 1
        else:
            issues.append(f"{fname} 表头不匹配：got={got_hdr} want={want_hdr}")
        data_rows = [r for r in rows[1:] if any(c.strip() for c in r)]
        key_col = (spec or {}).get("key")
        key_ok = bool(data_rows)
        dup_keys = 0
        empty_keys = 0
        if not data_rows:
            issues.append(f"{fname} 没有数据行")
        elif key_col and key_col in got_hdr:
            kidx = got_hdr.index(key_col)
            seen = set()
            for r in data_rows:
                kv = r[kidx].strip() if kidx < len(r) else ""
                if not kv:
                    empty_keys += 1
                elif kv in seen:
                    dup_keys += 1
                else:
                    seen.add(kv)
            if empty_keys or dup_keys:
                key_ok = False
                issues.append(f"{fname} 主键 {key_col} 异常（空 {empty_keys}，重复 {dup_keys}）")
        if key_ok:
            checks_passed += 1
        files_info[fname] = {
            "exists": True, "header_ok": hdr_ok, "n_rows": len(data_rows),
            "empty_keys": empty_keys, "dup_keys": dup_keys,
        }

    extra = []
    if os.path.isdir(deliv_dir):
        extra = sorted(f for f in os.listdir(deliv_dir) if f not in outputs and not f.startswith("."))
        if extra:
            issues.append(f"deliverables/ 含多余文件：{extra[:5]}")

    ok = not issues
    frac = checks_passed / max(checks_total, 1)
    return result(ok, frac, mode="structural_only",
                  note="仅校验公开结构契约（未判数值真值；配置 external_grader_cmd 可接私有真值判分）",
                  files=files_info, extra_files=extra, issues=issues)


GRADERS = {"mcq": g_mcq, "exact_int": g_exact_int, "lcb_stdio": g_lcb_stdio, "lcb_functional": g_lcb_functional,
           "polyglot_python": g_polyglot_python, "polyglot_javascript": g_polyglot_javascript,
           "repo_python": g_polyglot_python, "ssb_cells": g_ssb_cells,
           "self_o_region": g_csv_rows, "self_o_invoices": g_csv_rows, "self_o_dedupe": g_csv_rows,
           "self_o_organize": g_organize, "self_o_minutes": g_minutes, "self_o_config": g_config,
           "self_o_budget": g_budget, "self_o_logs": g_json_eq, "self_json_strict": g_json_strict,
           "self_o_units": g_units, "self_o_calendar": g_lines, "self_chain": g_chain,
           "external_cmd": g_external_cmd, "office_structural": g_office_structural}


def _criteria(task, grader_version=None):
    import provenance
    criteria = {k: v for k, v in task.items()
                if not k.startswith("_") and k not in ("role", "layer", "source", "grader_cmd", "role_note")}
    if task["grader"] == "external_cmd":
        template = task.get("grader_cmd") or os.environ.get("DSHB_EXTERNAL_GRADER")
        criteria["command"] = template
        criteria["version"] = (grader_version or task.get("grader_version") or
                               os.environ.get("DSHB_EXTERNAL_GRADER_VERSION"))
        criteria["private_root"] = os.environ.get("OFFICE_BENCH_PRIVATE") or os.environ.get("DSHB_PRIVATE_ROOT")
        # Record readable command/script files alongside the template. The version can identify an
        # externally managed private dataset or files that the command resolves dynamically.
        args = template if isinstance(template, list) else shlex.split(template or "", posix=os.name != "nt")
        paths = [str(arg).strip('"') for arg in args]
        criteria["scripts"] = {path: provenance.file_digest(path) for path in paths
                               if os.path.isabs(path) and os.path.isfile(path)}
    if task["grader"] in CODE_GRADERS:
        scale = time_scale()
        if scale != 1.0:  # 机器系数改变时限，写进 grading_id；默认 1 时保持各机器一致
            criteria["time_scale"] = scale
    return criteria


def _snapshot_hidden(tdir):
    hidden_dir = os.path.join(tdir, "hidden")
    out = {}
    for root, _, files in os.walk(hidden_dir):
        for f in files:
            path = os.path.join(root, f)
            with open(path, "rb") as fh:
                out[os.path.relpath(path, hidden_dir).replace(os.sep, "/")] = fh.read()
    return out


def _grading_id(task, hidden, grader_version=None):
    import provenance
    rubric = sorted((rel, hashlib.sha256(b).hexdigest()) for rel, b in hidden.items())
    return provenance.digest([provenance.file_digest(__file__), _criteria(task, grader_version), rubric])


def _score_task(task, tdir, rdir, grader_version=None, hidden=None, grading_id=None, runner=None):
    """判一题。hidden 不为空时（编程题）：隐藏文件从内存读，tdir 是原始题目目录，磁盘上不再有明文答案视图。"""
    if hidden is None:
        snap = _snapshot_hidden(tdir)
        grading_id = grading_id or _grading_id(task, snap, grader_version)
    prev = (getattr(_CTX, "hidden", None), getattr(_CTX, "tdir", None), getattr(_CTX, "runner", None))
    _CTX.hidden = hidden
    _CTX.tdir = os.path.abspath(tdir) if hidden is not None else None
    _CTX.runner = runner
    try:
        score = GRADERS[task["grader"]](task, tdir, rdir)
    except Exception as ex:
        score = result(False, grader_error=repr(ex)[:300])
    finally:
        _CTX.hidden, _CTX.tdir, _CTX.runner = prev
    return {**score, "grading_id": grading_id}


def grade(tdir, rdir, grader_cmd=None, grader_version=None, runner=None):
    """判一份答卷。runner：被测代码在哪里跑（默认宿主机 LocalRunner；grade_runs --docker 传 DockerRunner）。

    编程题（会运行被测代码）的流程（审计 G-04）：先在答案视图里把本题隐藏文件读进内存、算好 grading_id，
    视图随即删除，然后才起被测进程；期望输出只在判分进程内存里，比对也在判分进程里做。"""
    import answers, external_suite
    if external_suite.is_office_task_dir(tdir) and not external_suite.is_standard_task_dir(tdir):
        task = external_suite.load_task_dir(tdir, grader_cmd=grader_cmd)
        return _score_task(task, tdir, rdir, grader_version, runner=runner)
    with answers.view(tdir) as v:
        task = external_suite.load_task_dir(v, grader_cmd=grader_cmd)
        if task.get("grader") not in CODE_GRADERS:
            return _score_task(task, v, rdir, grader_version, runner=runner)
        hidden = _snapshot_hidden(v)
        try:
            gid = _grading_id(task, hidden, grader_version)
        except Exception as ex:
            return {**result(False, grader_error=repr(ex)[:300]), "grading_id": None}
        on_disk = os.path.abspath(v) == os.path.abspath(tdir)
    # 到这里答案视图已删（题目目录自带明文 hidden/ 的维护模式除外，detail 标 hidden_on_disk）
    task = external_suite.load_task_dir(tdir, grader_cmd=grader_cmd)
    out = _score_task(task, tdir, rdir, grader_version, hidden=hidden, grading_id=gid, runner=runner)
    if on_disk:
        out["detail"]["hidden_on_disk"] = True
    return out


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--exec-server":
        exec_server()
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == "--calibrate":
        c = calibrate()
        print(json.dumps(c, ensure_ascii=False))
        print(f"建议：export DSHB_GRADE_TIME_SCALE={c['suggested_scale']}（Windows：set DSHB_GRADE_TIME_SCALE={c['suggested_scale']}）"
              "；系数≠1 会写进 grading_id", file=sys.stderr)
        sys.exit(0)
    if len(sys.argv) != 3:
        print("用法：python grade.py <task_dir> <run_dir> | --calibrate | --exec-server", file=sys.stderr)
        sys.exit(2)
    print(json.dumps(grade(sys.argv[1], sys.argv[2]), ensure_ascii=False))
