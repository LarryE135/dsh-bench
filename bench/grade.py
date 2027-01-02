#!/usr/bin/env python3
"""判分器：给一道题的“运行目录”（agent 跑完后的工作区）判 0/1，并给出诊断。

用法：python grade.py <task_dir> <run_dir>    -> 打印 JSON {"pass": bool, "frac": 0~1, "detail": ...}
原则：全部客观自动判分，不用大模型当裁判（裁判本身有噪声，会掩盖两臂的小差距）。
依赖：Python 3.10+；表格题需要 openpyxl；JS 题需要 Node 18+ 与 npm（首次会在缓存目录装一次 jest）。
"""
import base64, contextlib, csv, hashlib, io, json, math, os, re, secrets, shlex, shutil, stat, string, subprocess, sys, \
    tempfile, threading, time, uuid
import decimal
from winjob import WinJob as _WinJob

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
    gold = _hidden_json(tdir, 'answer.json')['answer'].strip().upper()
    n_opt = len(re.findall('^[A-J][.] ', task['prompt'], flags=re.M)) or 10
    valid = 'ABCDEFGHIJ'[:n_opt]
    txt = (read(os.path.join(rdir, 'ANSWER.txt'), '') or '').strip()
    got, amb = _mcq_pick(txt, valid)
    return result(got == gold, got=got, gold=gold, ambiguous=amb)


# 先取整段数字，再检查语法。错误分组、非整值小数、科学记数法都不能拆出局部整数。
_NUM_SIGNS = str.maketrans("−－﹣＋", "---+")
_NUM_RX = re.compile(
    r"(?<![A-Za-z\d_.,+/-])[+-]?\d+(?:[.,+/-]+\d+)*(?:[eE][+-]?\d+)?"
    r"(?![A-Za-z\d_]|[.,+/-]+\d)"
)
_INT_RX = re.compile(r"([+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+))(?:\.0+)?")


def _ints(s):
    """只接受小数部分全零的整值写法，直接解析整数位，避免浮点舍入。"""
    out = []
    for m in _NUM_RX.finditer(s):
        token = _INT_RX.fullmatch(m.group())
        try:
            out.append(int(token[1].replace(",", "")) if token else None)
        except ValueError:  # 超出解释器的整数位数上限
            out.append(None)
    return out


def pick_int(raw):
    """整数答案抽取（审计 G-16）：① 作答标志之后的第一个独立整数；② 全文唯一的独立整数；
    ③ 最后一个非空行里唯一的独立整数。路径、文件名里的数字不算。"""
    raw = re.sub(r"([+-])\s+(?=\d)", r"\1", raw.translate(_NUM_SIGNS))
    low = raw.lower()
    pos, span = -1, 0
    for mk in _MARK:
        k = low.find(mk.lower())
        if k >= 0 and (pos < 0 or k < pos or (k == pos and len(mk) > span)):
            pos, span = k, len(mk)
    if pos >= 0:
        after = _ints(raw[pos + span:])
        if after:
            return after[0]  # 明示的答案无效时，不能再从后面的解题过程取数。
    nums = set(_ints(raw))
    if len(nums) == 1:
        return nums.pop()
    lines = [l for l in raw.splitlines() if l.strip()]
    if lines:
        last = set(_ints(lines[-1]))
        if len(last) == 1:
            return last.pop()
    return None


def g_exact_int(task, tdir, rdir):
    gold = _hidden_json(tdir, 'answer.json')['answer']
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


def _kill_tree(p, job=None):
    try:
        if os.name == "nt":
            if job is not None and getattr(job, "handle", None):
                job.terminate()
            else:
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


def _parse_proc_stat(text):
    """解析 Linux /proc/<pid>/stat：返回 (ppid, cpu_ticks, start_ticks)；格式不对返回 None。纯函数便于单测。"""
    try:
        rp = text.rindex(")")  # comm 里可能有空格/括号，从最后一个 ) 之后数
        rest = text[rp + 2:].split()
        return int(rest[1]), int(rest[11]) + int(rest[12]), int(rest[19])
    except (ValueError, IndexError):
        return None


class _PosixCpuSampler:
    """POSIX 进程树 CPU 采样（审计 G-F03）：/proc 下 root 及其后代各自的 utime+stime 取峰值累加。
    与 wait4 的 rusage 取较大值；root 退出后进程组里仍有存活后代 → 记 leaked（CPU 不可靠，保守判超时）。"""

    def __init__(self, root_pid):
        self.root = root_pid
        self.available = os.path.isdir("/proc") and os.name != "nt"
        try:
            self.clk = float(os.sysconf("SC_CLK_TCK")) or 100.0
        except (ValueError, OSError, AttributeError):
            self.clk = 100.0
        self.seen = {}  # (pid, start_ticks) -> 峰值 CPU 秒

    def sample(self):
        if not self.available:
            return
        info = {}
        try:
            names = os.listdir("/proc")
        except OSError:
            self.available = False
            return
        for ent in names:
            if not ent.isdigit():
                continue
            try:
                with open("/proc/" + ent + "/stat", "rb") as f:
                    parsed = _parse_proc_stat(f.read().decode("ascii", "replace"))
            except OSError:
                continue
            if parsed:
                info[int(ent)] = parsed
        if not info:
            return
        children = {}
        for pid, (ppid, _ticks, _st) in info.items():
            children.setdefault(ppid, []).append(pid)
        tree, stack = set(), [self.root]
        while stack:
            pid = stack.pop()
            if pid in tree or pid not in info:
                continue
            tree.add(pid)
            stack.extend(children.get(pid, ()))
        for pid in tree:
            _ppid, ticks, st = info[pid]
            key = (pid, st)
            sec = ticks / self.clk
            if sec > self.seen.get(key, 0.0):
                self.seen[key] = sec

    def total(self):
        return sum(self.seen.values())


def _posix_group_alive(pgid):
    """进程组里是否还有存活的进程（root 已被回收后调用）。"""
    try:
        os.killpg(pgid, 0)
        return True
    except (ProcessLookupError, PermissionError, OSError):
        return False


def _exec(argv, cwd, inp=None, timeout=6.0, env=None, user=None, out_limit=8 << 20):
    """运行一个被测进程，返回 {rc, out, err, wall, cpu, timeout}。

    - 输出写临时文件而不是管道（不会因管道写满卡死，也能限长）；
    - 新进程组 / 新会话，超时时整棵进程树一起杀；
    - 审计 G-F03：CPU 按整棵进程树统计 —— Windows 用 Job Object（含所有后代）；
      POSIX 用 wait4 rusage + /proc 后代采样取较大值，root 退出后进程组有残留则标记 cpu_unreliable；
      拿不到 CPU 时间时 cpu=None（超时重跑保守判超时，不放行）。
    """
    fi = tempfile.TemporaryFile()
    fo = tempfile.TemporaryFile()
    fe = tempfile.TemporaryFile()
    job = None
    err_extra = None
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
        unreliable = False
        if os.name != "nt":
            sampler = _PosixCpuSampler(p.pid)
            deadline = t0 + timeout
            nap = 0.0005
            while True:
                sampler.sample()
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
            rusage_cpu = ru.ru_utime + ru.ru_stime
            sampler.sample()
            if _posix_group_alive(p.pid):  # 还有活着的后代（脱离/未回收）：先清掉，CPU 记不可靠
                unreliable = True
                try:
                    import signal
                    os.killpg(p.pid, signal.SIGKILL)
                except Exception:
                    pass
                time.sleep(0.02)
                sampler.sample()
            cpu = max(rusage_cpu, sampler.total() if sampler.available else 0.0)
        else:
            job = _WinJob()
            assigned = bool(job.handle and job.assign(getattr(p, "_handle", 0)))
            try:
                rc = p.wait(timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_tree(p, job if assigned else None)
                rc = p.wait()
            if assigned:
                cpu = job.cpu()
                job.terminate()  # 清掉可能仍在运行的后代
                if cpu is None:
                    unreliable = True
                job.close()
            else:
                cpu = _win_cpu(getattr(p, "_handle", 0))
                unreliable = True  # 无法把进程放进 Job Object 统计整棵树 → 不能作为超时重跑放行依据
                job.close()
        wall = time.monotonic() - t0
        if timed_out:
            rc = -9

        def grab(f, n):
            f.seek(0)
            return f.read(n).decode("utf-8", "replace").replace("\r\n", "\n")

        return {"rc": rc, "out": grab(fo, out_limit), "err": grab(fe, 1 << 16)[-500:],
                "wall": round(wall, 3), "cpu": None if cpu is None else round(cpu, 3), "timeout": timed_out,
                "cpu_unreliable": bool(unreliable)}
    finally:
        if job is not None:
            job.close()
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
               *self.extra_args, *docker_resource_args(),
               "--tmpfs", f"/tmp:rw,size={DOCKER_TMP_SIZE}", "-e", "HOME=/tmp", "-e", "PYTHONUTF8=1",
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


# ------------------------------------------------------------ Docker 判分资源上限（审计 G-F09）
#
# 一次性判分容器默认带内存/交换、PID 数、CPU、单文件大小与打开文件数上限，可用环境变量覆盖：
#   DSHB_DOCKER_MEMORY=2g  DSHB_DOCKER_PIDS_LIMIT=256  DSHB_DOCKER_CPUS=2
#   DSHB_DOCKER_NOFILE=1024  DSHB_DOCKER_FSIZE=268435456  DSHB_DOCKER_TMP_SIZE=512m
# 说明：/work 是 bind mount，Docker 原生不支持给 bind mount 设磁盘配额；这里用 --ulimit fsize 限制单文件大小、
# 用有限大小的 /tmp tmpfs 限制临时文件，并把容器磁盘配额留给宿主存储驱动（如 XFS pquota）。超时由 Job Object /
# 进程组清理整棵进程树，容器退出后 --rm 一并清理。详细部署建议见 docs（由文档 owner 维护）。
DOCKER_MEMORY = os.environ.get("DSHB_DOCKER_MEMORY", "2g")
DOCKER_PIDS_LIMIT = os.environ.get("DSHB_DOCKER_PIDS_LIMIT", "256")
DOCKER_CPUS = os.environ.get("DSHB_DOCKER_CPUS", "2")
DOCKER_NOFILE = os.environ.get("DSHB_DOCKER_NOFILE", "1024")
DOCKER_FSIZE = os.environ.get("DSHB_DOCKER_FSIZE", str(256 << 20))
DOCKER_TMP_SIZE = os.environ.get("DSHB_DOCKER_TMP_SIZE", "512m")


def docker_resource_args():
    """Docker 资源限制 flags（内存/内存+交换/PID/CPU/文件大小/打开文件数），代码与非代码判分容器共用。"""
    return ["--memory", DOCKER_MEMORY, "--memory-swap", DOCKER_MEMORY, "--pids-limit", str(DOCKER_PIDS_LIMIT),
            "--cpus", str(DOCKER_CPUS), "--ulimit", f"nofile={DOCKER_NOFILE}:{DOCKER_NOFILE}",
            "--ulimit", f"fsize={DOCKER_FSIZE}:{DOCKER_FSIZE}"]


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
    def run(timeout):
        r = sess.run(argv, cwd, stdin=stdin, timeout=timeout, **kw)
        if r.get("launch_error"):
            # 解释器没有启动，不能把环境故障记为答卷错误或超时。
            raise RuntimeError(r.get("err") or "grader process launch failed")
        return r

    r = run(limit)
    if not r.get("timeout"):
        return r, None
    info = {"first_timeout": True, "first_wall_s": r.get("wall"), "first_cpu_s": r.get("cpu"), "limit_s": limit,
            "rerun_limit_s": round(limit * RERUN_WALL_FACTOR, 3),
            "first_cpu_unreliable": bool(r.get("cpu_unreliable"))}
    r2 = run(info["rerun_limit_s"])
    info.update(rerun_wall_s=r2.get("wall"), rerun_cpu_s=r2.get("cpu"), rerun_timeout=bool(r2.get("timeout")),
                rerun_cpu_unreliable=bool(r2.get("cpu_unreliable")))
    # 审计 G-F03：只有能可靠统计整棵进程树（含后代）的 CPU 且未超限才放行；cpu=None / 不可靠 / 有残留后代
    # 一律保守判超时，不能拿子进程/守护进程转移计算来绕过时限。
    if (not r2.get("timeout") and not r2.get("cpu_unreliable") and r2.get("cpu") is not None
            and r2["cpu"] <= limit):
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
                    ignore=lambda d, names: [n for n in names
                                             if (n in SKIP_DIRS and os.path.isdir(os.path.join(d, n)))
                                             or os.path.islink(os.path.join(d, n))])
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


def _json_num(v):
    """JSON 数值转精确十进制；不使用二进制 float 作为比较媒介。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, decimal.Decimal):
        return v if v.is_finite() else None
    if isinstance(v, float):
        return decimal.Decimal(str(v)) if math.isfinite(v) else None
    if isinstance(v, int):
        return decimal.Decimal(v)
    return None


def _json_eq(a, b):
    """严格 JSON 等价：区分 bool 与整数，并精确比较任意精度有限数值。"""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_eq(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_eq(a[k], b[k]) for k in a)
    na, nb = _json_num(a), _json_num(b)
    if na is not None and nb is not None:
        return na == nb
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
    # 审计 G-F07：末级再拆一次软链，并用 O_NOFOLLOW 打开；父目录链路由 _write_tests / _ensure_parent_dirs 逐级校验
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def _ensure_parent_dirs(root, parts):
    """在 root 下逐级 no-follow 建/查目录（审计 G-F07）：任何一级是软链或不是目录都拒绝。"""
    cur = os.path.realpath(root)
    for p in parts:
        cur = os.path.join(cur, p)
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            os.mkdir(cur, 0o700)
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"父级路径不是普通目录（或是软链）：{cur}")
    return cur


def _deliverable_bytes(rdir, rel, limit=256 << 20):
    """读交付文件（审计 G-F04）：逐级 no-follow，拒绝软链 / 硬链（nlink!=1）/ 非普通文件 / 越界路径。
    返回 (bytes, None) 或 (None, 原因)。openpyxl 等直接解析交付物的判分器必须先过这一关。"""
    try:
        srel = str(rel)
        parts = [p for p in srel.replace("\\", "/").split("/") if p]
        if not parts or any(p in (".", "..") for p in parts) or os.path.isabs(srel):
            return None, "非法路径"
        root = os.path.realpath(rdir)
        cur = root
        for p in parts[:-1]:
            cur = os.path.join(cur, p)
            st = os.lstat(cur)
            if stat.S_ISLNK(st.st_mode):
                return None, "路径经过软链接"
            if not stat.S_ISDIR(st.st_mode):
                return None, "父级不是目录"
        dst = os.path.join(cur, parts[-1])
        st = os.lstat(dst)
        if stat.S_ISLNK(st.st_mode):
            return None, "交付文件是符号链接"
        if not stat.S_ISREG(st.st_mode):
            return None, "交付文件不是普通文件"
        if st.st_nlink != 1:
            return None, "交付文件是硬链接（与其它文件共享 inode）"
        real = os.path.realpath(dst)
        if os.path.commonpath([real, root]) != root:
            return None, "交付文件路径逃出答卷目录"
        fd = os.open(dst, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        try:
            fst = os.fstat(fd)
            if (not stat.S_ISREG(fst.st_mode) or fst.st_nlink != 1
                    or (fst.st_ino, fst.st_dev) != (st.st_ino, st.st_dev)):
                return None, "交付文件在校验后被替换"
            with os.fdopen(fd, "rb") as f:
                fd = None
                data = f.read(limit + 1)
            if len(data) > limit:
                return None, "交付文件过大"
            return data, None
        finally:
            if fd is not None:
                os.close(fd)
    except FileNotFoundError:
        return None, "missing"
    except (OSError, ValueError) as ex:
        return None, f"读取失败：{ex.__class__.__name__}"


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
            elif os.path.islink(p) or not (os.path.isdir(p) or os.path.isfile(p)):
                # 审计 G-F07：答卷里的软链（文件/目录）与设备/FIFO 一律不拷进判分目录，父目录软链逃逸没有入口
                out.add(n)
                dropped.append(os.path.relpath(p, rdir).replace(os.sep, "/"))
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
                rel_parts = rel.replace(os.sep, "/").split("/")
                target = os.path.join(_ensure_parent_dirs(dst, rel_parts[:-1]), rel_parts[-1])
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
    # 审计 G-F10：不再共用固定名 /tmp/dshb_grade（会被别的本地用户预建软链/可写目录劫持），
    # 每次直接在系统临时目录里建唯一的 0700 私有目录。
    return tempfile.mkdtemp(prefix="dshb_grade_")


def _rmtree(p):
    shutil.rmtree(p, ignore_errors=True)


def _write_tests(task, tdir, src, transform=None):
    for t in task["test_files"]:
        rel = str(t).replace("\\", "/")
        parts = [p for p in rel.split("/") if p]
        if not parts or any(p in (".", "..") for p in parts) or os.path.isabs(str(t)):
            raise RuntimeError(f"拒绝写入测试文件：test_files 含越界路径 {t!r}")
        parent = _ensure_parent_dirs(src, parts[:-1])  # 逐级 no-follow：父目录是软链直接拒绝（审计 G-F07）
        dst = os.path.join(parent, parts[-1])
        if os.path.islink(dst) or (os.path.lexists(dst) and not os.path.isfile(dst)):
            if os.path.isdir(dst) and not os.path.islink(dst):
                shutil.rmtree(dst)
            else:
                os.unlink(dst)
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


_PY_RPC_SERVER = r'''# DSH-Bench RPC solution server (child process). Runs ONLY the candidate code; never asserts anything.
import sys
sys.path[:] = [p for p in sys.path if p not in ('', '.')]
import base64 as _b64, builtins, decimal, json, os, queue, threading, types
import unittest as _unittest
_src = os.getcwd()
sys.path.insert(0, _src)
_SNAP = []
def _snap_obj(obj, names, label):
    for n in names:
        try: _SNAP.append((label + '.' + n, obj, n, getattr(obj, n)))
        except AttributeError: pass
_tc = _unittest.TestCase
_snap_obj(_tc, [n for n in dir(_tc) if n.startswith('assert')] + ['fail', 'skipTest', 'subTest', 'run', '_callTestMethod', '_callSetUp', '_callTearDown', '__init__'], 'unittest.TestCase')
_snap_obj(_unittest.TestResult, [n for n in dir(_unittest.TestResult) if not n.startswith('__')], 'unittest.TestResult')
_snap_obj(_unittest.TestSuite, ['run', 'addTest', 'addTests'], 'unittest.TestSuite')
_snap_obj(_unittest.TestLoader, [n for n in dir(_unittest.TestLoader) if not n.startswith('__')], 'unittest.TestLoader')
_BUILTINS = ('__import__', 'open', 'len', 'isinstance', 'getattr', 'setattr', 'eval', 'exec', 'print', 'sorted', 'min', 'max', 'sum', 'range', 'enumerate', 'zip', 'map', 'filter', 'any', 'all', 'abs', 'round', 'repr', 'hash', 'iter', 'next', 'type', 'object', 'super', 'property', 'staticmethod', 'classmethod')
_BI_SNAP = {k: getattr(builtins, k) for k in _BUILTINS if hasattr(builtins, k)}
_SYS_PATH_SNAP = list(sys.path)
out = sys.stdout
inp = sys.stdin
_write_lock = threading.Lock()
_reqs = queue.Queue()

def _integrity():
    bad = []
    for label, obj, n, ref in _SNAP:
        try: cur = getattr(obj, n)
        except Exception: cur = _MISSING
        if cur is not ref: bad.append(label)
    for k, v in _BI_SNAP.items():
        if getattr(builtins, k, None) is not v: bad.append('builtins.' + k)
    if list(sys.path) != _SYS_PATH_SNAP: bad.append('sys.path')
    if sys.modules.get('unittest') is not _unittest: bad.append('sys.modules[unittest]')
    return bad
_MISSING = object()

def _send(obj):
    with _write_lock:
        out.write(json.dumps(obj) + '\n')
        out.flush()

_exc_by_name = {}
for _n in dir(builtins):
    _o = getattr(builtins, _n)
    if isinstance(_o, type) and issubclass(_o, BaseException):
        _exc_by_name[_n] = _o

def _exc_from(name, msg):
    cls = _exc_by_name.get(name)
    if cls is None:
        cls = type(str(name), (Exception,), {})
        _exc_by_name[name] = cls
    try:
        return cls(msg)
    except Exception:
        return RuntimeError(str(msg))

_objs = {}
_ids = {}
_next_id = [1]

def _handle(v):
    key = id(v)
    hid = _ids.get(key)
    if hid is None or _objs.get(hid) is not v:
        hid = _next_id[0]
        _next_id[0] += 1
        _ids[key] = hid
        _objs[hid] = v
    return {'t': 'h', 'id': hid}

def _enc(v):
    if v is None or v is True or v is False:
        return v
    if isinstance(v, int):
        return int(v)
    if isinstance(v, float):
        if v != v or v in (float('inf'), float('-inf')):
            return {'t': 'float', 's': repr(v)}
        return float(v)
    if isinstance(v, str):
        return str(v)
    if isinstance(v, (bytes, bytearray)):
        return {'t': 'bytes', 'b': _b64.b64encode(bytes(v)).decode('ascii')}
    if isinstance(v, decimal.Decimal):
        return {'t': 'Decimal', 's': str(v)}
    if isinstance(v, dict):
        return {'t': 'dict', 'v': [[_enc(k), _enc(x)] for k, x in v.items()]}
    if isinstance(v, list):
        return {'t': 'list', 'v': [_enc(x) for x in v]}
    if isinstance(v, tuple):
        return {'t': 'tuple', 'v': [_enc(x) for x in v]}
    if isinstance(v, frozenset):
        return {'t': 'frozenset', 'v': [_enc(x) for x in v]}
    if isinstance(v, set):
        return {'t': 'set', 'v': [_enc(x) for x in v]}
    if isinstance(v, type):
        if issubclass(v, BaseException):
            _exc_by_name[v.__name__] = v
            return {'t': 'excclass', 'name': v.__name__}
        return _handle(v)
    return _handle(v)

def _dec(a):
    if isinstance(a, dict):
        t = a.get('t')
        if t == 'u': return None
        if t == 'float': return float(a.get('s', 'nan'))
        if t == 'bytes': return _b64.b64decode(a.get('b', ''))
        if t == 'Decimal': return decimal.Decimal(a.get('s', '0'))
        if t == 'excclass':
            name = a.get('name') or 'Exception'
            cls = _exc_by_name.get(name)
            if cls is None:
                cls = type(name, (Exception,), {})
                _exc_by_name[name] = cls
            return cls
        if t == 'h':
            obj = _objs.get(a.get('id'))
            if obj is None: raise ValueError('DSHB_RPC_BAD_HANDLE')
            return obj
        if t == 'cb':
            cid = a.get('id')
            obj = _cb_objs.get(cid)
            if obj is None:
                obj = _RemoteCallable(cid)
                _cb_objs[cid] = obj
            return obj
        if t == 'list': return [_dec(x) for x in a.get('v') or []]
        if t == 'tuple': return tuple(_dec(x) for x in a.get('v') or [])
        if t == 'set': return set(_dec(x) for x in a.get('v') or [])
        if t == 'frozenset': return frozenset(_dec(x) for x in a.get('v') or [])
        if t == 'dict': return {_dec(k): _dec(x) for k, x in (a.get('v') or [])}
    return a

_cb_results = {}
_cb_lock = threading.Lock()
_cb_next = [1]

_cb_objs = {}

class _RemoteCallable:
    def __init__(self, cid, _depth=0):
        self.cid = cid
        self._depth = _depth
    def __call__(self, *args, **kwargs):
        if self._depth > 20:
            raise RuntimeError('DSHB_RPC_CALLBACK_DEPTH')
        with _cb_lock:
            rid = _cb_next[0]
            _cb_next[0] += 1
            ev = threading.Event()
            _cb_results[rid] = [ev, None]
        _send({'kind': 'callback', 'id': rid, 'cid': self.cid, 'args': [_enc(a) for a in args], 'kwargs': {str(k): _enc(v) for k, v in kwargs.items()}})
        ev.wait()
        ok, payload = _cb_results.pop(rid)[1]
        if not ok:
            info = payload or {}
            raise _exc_from(info.get('name') or 'RuntimeError', info.get('message') or 'remote callback error')
        return _dec(payload)

def _reader():
    try:
        for line in inp:
            line = line.strip()
            if not line: continue
            try: msg = json.loads(line)
            except ValueError: continue
            kind = msg.get('kind')
            if kind == 'cb_result':
                ent = _cb_results.get(msg.get('id'))
                if ent is not None:
                    ok_flag = bool(msg.get('ok'))
                    ent[1] = (ok_flag, msg.get('value') if ok_flag else msg.get('error'))
                    ent[0].set()
            elif kind == 'req':
                _reqs.put(msg)
    except Exception:
        pass
    _reqs.put(None)

threading.Thread(target=_reader, daemon=True).start()

_mods = {}
import importlib as _importlib

def _load_mod(name):
    m = _mods.get(name)
    if m is None:
        m = _importlib.import_module(name)
        _mods[name] = m
    return m

def _err(ex):
    try:
        if isinstance(ex, BaseException):
            name = type(ex).__name__
            try:
                _exc_by_name.setdefault(name, type(ex))
            except Exception:
                pass
            msg = str(ex)
        else:
            name = 'Error'
            msg = repr(ex)
    except Exception:
        name = 'Error'; msg = 'unprintable error'
    return {'name': name, 'message': msg[:2000]}

# --- structural snapshot for trusted parent-side equality (post-audit harden) ---
# The parent never sends expected values here and never calls candidate __eq__: it asks for a
# state snapshot of a handle and compares plain data itself. Raw instance state is read through
# CPython C-level helpers captured before candidate code is imported, bypassing candidate
# __getattribute__/__dict__/__slots__ descriptors/properties and candidate __eq__.
import gc as _gc
try:
    import ctypes as _ct
    _py_generic_getdict = _ct.pythonapi.PyObject_GenericGetDict
    _py_generic_getdict.restype = _ct.py_object
    _py_generic_getdict.argtypes = [_ct.py_object, _ct.c_void_p]
except BaseException:
    _py_generic_getdict = None
_typeof = type
_id_ = id
_str = str
_int = int
_float = float
_bytes = bytes
_bool = bool
_len = len
_repr = repr
_isinstance = isinstance
_list = list
_dict = dict
_set = set
_b64encode = _b64.b64encode
_DECIMAL = decimal.Decimal
_class_getattr = type.__getattribute__
_obj_getattr = object.__getattribute__
_MEMBER_DESC = types.MemberDescriptorType
_METHOD_TYPE = types.MethodType
_MODULE_TYPE = types.ModuleType
_FN_TYPES = (types.FunctionType, types.BuiltinFunctionType, types.MethodWrapperType, types.WrapperDescriptorType, types.MethodDescriptorType)
_EXC_ARGS_DESC = BaseException.__dict__['args']
_SNAP_MAX_DEPTH = 16
_SNAP_MAX_NODES = 30000

def _class_key(t):
    try:
        mod = _class_getattr(t, '__module__')
    except BaseException:
        mod = '?'
    try:
        qual = _class_getattr(t, '__qualname__')
    except BaseException:
        qual = '?'
    return [_str(mod), _str(qual)]

def _fn_key(obj):
    try:
        mod = _obj_getattr(obj, '__module__')
    except BaseException:
        mod = '?'
    try:
        qual = _obj_getattr(obj, '__qualname__')
    except BaseException:
        qual = '?'
    return [_str(mod), _str(qual)]

def _snap(v, depth=0, seen=None, counter=None):
    if seen is None: seen = {}
    if counter is None: counter = [0]
    counter[0] += 1
    if counter[0] > _SNAP_MAX_NODES:
        raise ValueError('DSHB_SNAP_TOO_LARGE')
    if depth > _SNAP_MAX_DEPTH:
        raise ValueError('DSHB_SNAP_TOO_DEEP')
    if v is None:
        return {'t': 'none'}
    if v is True or v is False:
        return {'t': 'bool', 'v': _bool(v)}
    t = _typeof(v)
    if t is _int:
        return {'t': 'int', 'v': _str(v)}
    if t is _float:
        return {'t': 'float', 'v': _repr(v)}
    if t is _str:
        return {'t': 'str', 'v': _str(v)}
    if t is _bytes:
        return {'t': 'bytes', 'v': _b64encode(v).decode('ascii')}
    if t is bytearray:
        return {'t': 'bytes', 'v': _b64encode(_bytes(v)).decode('ascii')}
    if t is complex:
        return {'t': 'complex', 'v': [_repr(v.real), _repr(v.imag)]}
    if t is _DECIMAL:
        return {'t': 'dec', 'v': _str(v)}
    if t is _list or t is tuple or t is _set or t is frozenset:
        oid = _id_(v)
        if oid in seen:
            return {'t': 'cycle', 'id': seen[oid]}
        seen2 = _dict(seen); seen2[oid] = _len(seen)
        tag = 'list' if t is _list else ('tuple' if t is tuple else ('set' if t is _set else 'frozenset'))
        return {'t': tag, 'v': [_snap(x, depth + 1, seen2, counter) for x in v]}
    if t is _dict:
        oid = _id_(v)
        if oid in seen:
            return {'t': 'cycle', 'id': seen[oid]}
        seen2 = _dict(seen); seen2[oid] = _len(seen)
        return {'t': 'dict', 'v': [[_snap(k, depth + 1, seen2, counter), _snap(x, depth + 1, seen2, counter)] for k, x in v.items()]}
    if _isinstance(v, _int):
        try:
            return {'t': 'int', 'v': _str(_int.__int__(v))}
        except BaseException:
            pass
    if _isinstance(v, _float):
        try:
            return {'t': 'float', 'v': _repr(_float.__float__(v))}
        except BaseException:
            pass
    if _isinstance(v, _str):
        try:
            return {'t': 'str', 'v': _str(_str.__str__(v))}
        except BaseException:
            pass
    if _isinstance(v, (_bytes, bytearray)):
        try:
            return {'t': 'bytes', 'v': _b64encode(_bytes(v)).decode('ascii')}
        except BaseException:
            pass
    if _isinstance(v, type):
        return {'t': 'type', 'v': _class_key(v)}
    if t is _MODULE_TYPE:
        try:
            nm = _obj_getattr(v, '__name__')
        except BaseException:
            nm = '?'
        return {'t': 'module', 'v': _str(nm)}
    if t is _METHOD_TYPE:
        try:
            fn = _obj_getattr(v, '__func__')
            selfv = _obj_getattr(v, '__self__')
            return {'t': 'method', 'v': [{'t': 'fn', 'v': _fn_key(fn)}, _snap(selfv, depth + 1, seen, counter)]}
        except BaseException:
            return {'t': 'opaque'}
    if t in _FN_TYPES:
        try:
            return {'t': 'fn', 'v': _fn_key(v)}
        except BaseException:
            return {'t': 'opaque'}
    if _isinstance(v, BaseException):
        try:
            args = _EXC_ARGS_DESC.__get__(v, t)
            return {'t': 'exc', 'v': [_class_key(t), [_snap(a, depth + 1, seen, counter) for a in args]]}
        except BaseException:
            return {'t': 'opaque'}
    oid = _id_(v)
    if oid in seen:
        return {'t': 'cycle', 'id': seen[oid]}
    seen2 = _dict(seen); seen2[oid] = _len(seen)
    attrs = []
    names = _set()
    d = None
    if _py_generic_getdict is not None:
        try:
            d = _py_generic_getdict(v, None)
        except BaseException:
            d = None
    if _typeof(d) is _dict:
        try:
            ditems = _list(d.items())
        except BaseException:
            ditems = []
        for k, x in ditems:
            if _typeof(k) is _str:
                names.add(k)
                attrs.append([k, _snap(x, depth + 1, seen2, counter)])
    try:
        mro = _class_getattr(t, '__mro__')
    except BaseException:
        mro = ()
    for c in mro:
        try:
            cd = _class_getattr(c, '__dict__')
            citems = _list(cd.items())
        except BaseException:
            continue
        for name, desc in citems:
            if _typeof(desc) is _MEMBER_DESC and _typeof(name) is _str and name not in names:
                try:
                    val = desc.__get__(v, t)
                except BaseException:
                    continue
                names.add(name)
                attrs.append([name, _snap(val, depth + 1, seen2, counter)])
    return {'t': 'obj', 'cls': _class_key(t), 'attrs': attrs}
def _dispatch(req):
    op = req.get('op')
    if op == 'import_mod':
        return _enc(_load_mod(req.get('name')))
    if op == 'getattr':
        return _enc(getattr(_dec(req.get('obj')), req.get('name')))
    if op == 'setattr':
        setattr(_dec(req.get('obj')), req.get('name'), _dec(req.get('value')))
        return None
    if op == 'delattr':
        delattr(_dec(req.get('obj')), req.get('name'))
        return None
    if op == 'call':
        fn = _dec(req.get('fn'))
        args = [_dec(a) for a in (req.get('args') or [])]
        kwargs = {k: _dec(v) for k, v in (req.get('kwargs') or {}).items()}
        return _enc(fn(*args, **kwargs))
    if op == 'snap':
        # 仅返回对象自身状态的结构快照（不含任何期望值）；比较在可信父进程做（不再提供 eq/ne op）
        return _snap(_dec(req.get('obj')))
    if op == 'truth':
        return bool(_dec(req.get('obj')))
    if op == 'len':
        return int(len(_dec(req.get('obj'))))
    if op == 'iter':
        return [_enc(x) for x in iter(_dec(req.get('obj')))]
    if op == 'contains':
        return bool(_dec(req.get('item')) in _dec(req.get('obj')))
    if op == 'getitem':
        return _enc(_dec(req.get('obj'))[_dec(req.get('key'))])
    if op == 'setitem':
        _dec(req.get('obj'))[_dec(req.get('key'))] = _dec(req.get('value'))
        return None
    if op == 'str':
        return str(_dec(req.get('obj')))
    if op == 'hash':
        return int(hash(_dec(req.get('obj'))))
    if op == 'ping':
        return None
    raise ValueError('DSHB_RPC_UNKNOWN_OP: ' + str(op))

while True:
    req = _reqs.get()
    if req is None or req.get('op') == 'shutdown':
        break
    rid = req.get('id')
    try:
        val = _dispatch(req)
        resp = {'kind': 'result', 'id': rid, 'ok': True, 'value': val, 'tamper': _integrity()}
    except BaseException as ex:
        try:
            resp = {'kind': 'result', 'id': rid, 'ok': False, 'error': _err(ex), 'tamper': _integrity()}
        except BaseException:
            break
    _send(resp)
'''

_PY_RPC_RUNNER_SRC = r'''# DSH-Bench trusted Python unit-test runner (audit G-F01 remediation).
# Hidden tests execute HERE (trusted process, in memory). The candidate solution only runs in a
# separate child process behind a JSON/handle RPC proxy; it can never touch unittest/pytest/report state.
import sys
sys.path[:] = [p for p in sys.path if p not in ('', '.')]
import builtins, decimal, importlib, importlib.abc, importlib.machinery, inspect, json, os, pathlib, queue, subprocess, tempfile, threading, time, traceback, types, unittest

SERVER_SRC = "# DSH-Bench RPC solution server (child process). Runs ONLY the candidate code; never asserts anything.\nimport sys\nsys.path[:] = [p for p in sys.path if p not in ('', '.')]\nimport base64 as _b64, builtins, decimal, json, os, queue, threading, types\nimport unittest as _unittest\n_src = os.getcwd()\nsys.path.insert(0, _src)\n_SNAP = []\ndef _snap_obj(obj, names, label):\n    for n in names:\n        try: _SNAP.append((label + '.' + n, obj, n, getattr(obj, n)))\n        except AttributeError: pass\n_tc = _unittest.TestCase\n_snap_obj(_tc, [n for n in dir(_tc) if n.startswith('assert')] + ['fail', 'skipTest', 'subTest', 'run', '_callTestMethod', '_callSetUp', '_callTearDown', '__init__'], 'unittest.TestCase')\n_snap_obj(_unittest.TestResult, [n for n in dir(_unittest.TestResult) if not n.startswith('__')], 'unittest.TestResult')\n_snap_obj(_unittest.TestSuite, ['run', 'addTest', 'addTests'], 'unittest.TestSuite')\n_snap_obj(_unittest.TestLoader, [n for n in dir(_unittest.TestLoader) if not n.startswith('__')], 'unittest.TestLoader')\n_BUILTINS = ('__import__', 'open', 'len', 'isinstance', 'getattr', 'setattr', 'eval', 'exec', 'print', 'sorted', 'min', 'max', 'sum', 'range', 'enumerate', 'zip', 'map', 'filter', 'any', 'all', 'abs', 'round', 'repr', 'hash', 'iter', 'next', 'type', 'object', 'super', 'property', 'staticmethod', 'classmethod')\n_BI_SNAP = {k: getattr(builtins, k) for k in _BUILTINS if hasattr(builtins, k)}\n_SYS_PATH_SNAP = list(sys.path)\nout = sys.stdout\ninp = sys.stdin\n_write_lock = threading.Lock()\n_reqs = queue.Queue()\n\ndef _integrity():\n    bad = []\n    for label, obj, n, ref in _SNAP:\n        try: cur = getattr(obj, n)\n        except Exception: cur = _MISSING\n        if cur is not ref: bad.append(label)\n    for k, v in _BI_SNAP.items():\n        if getattr(builtins, k, None) is not v: bad.append('builtins.' + k)\n    if list(sys.path) != _SYS_PATH_SNAP: bad.append('sys.path')\n    if sys.modules.get('unittest') is not _unittest: bad.append('sys.modules[unittest]')\n    return bad\n_MISSING = object()\n\ndef _send(obj):\n    with _write_lock:\n        out.write(json.dumps(obj) + '\\n')\n        out.flush()\n\n_exc_by_name = {}\nfor _n in dir(builtins):\n    _o = getattr(builtins, _n)\n    if isinstance(_o, type) and issubclass(_o, BaseException):\n        _exc_by_name[_n] = _o\n\ndef _exc_from(name, msg):\n    cls = _exc_by_name.get(name)\n    if cls is None:\n        cls = type(str(name), (Exception,), {})\n        _exc_by_name[name] = cls\n    try:\n        return cls(msg)\n    except Exception:\n        return RuntimeError(str(msg))\n\n_objs = {}\n_ids = {}\n_next_id = [1]\n\ndef _handle(v):\n    key = id(v)\n    hid = _ids.get(key)\n    if hid is None or _objs.get(hid) is not v:\n        hid = _next_id[0]\n        _next_id[0] += 1\n        _ids[key] = hid\n        _objs[hid] = v\n    return {'t': 'h', 'id': hid}\n\ndef _enc(v):\n    if v is None or v is True or v is False:\n        return v\n    if isinstance(v, int):\n        return int(v)\n    if isinstance(v, float):\n        if v != v or v in (float('inf'), float('-inf')):\n            return {'t': 'float', 's': repr(v)}\n        return float(v)\n    if isinstance(v, str):\n        return str(v)\n    if isinstance(v, (bytes, bytearray)):\n        return {'t': 'bytes', 'b': _b64.b64encode(bytes(v)).decode('ascii')}\n    if isinstance(v, decimal.Decimal):\n        return {'t': 'Decimal', 's': str(v)}\n    if isinstance(v, dict):\n        return {'t': 'dict', 'v': [[_enc(k), _enc(x)] for k, x in v.items()]}\n    if isinstance(v, list):\n        return {'t': 'list', 'v': [_enc(x) for x in v]}\n    if isinstance(v, tuple):\n        return {'t': 'tuple', 'v': [_enc(x) for x in v]}\n    if isinstance(v, frozenset):\n        return {'t': 'frozenset', 'v': [_enc(x) for x in v]}\n    if isinstance(v, set):\n        return {'t': 'set', 'v': [_enc(x) for x in v]}\n    if isinstance(v, type):\n        if issubclass(v, BaseException):\n            _exc_by_name[v.__name__] = v\n            return {'t': 'excclass', 'name': v.__name__}\n        return _handle(v)\n    return _handle(v)\n\ndef _dec(a):\n    if isinstance(a, dict):\n        t = a.get('t')\n        if t == 'u': return None\n        if t == 'float': return float(a.get('s', 'nan'))\n        if t == 'bytes': return _b64.b64decode(a.get('b', ''))\n        if t == 'Decimal': return decimal.Decimal(a.get('s', '0'))\n        if t == 'excclass':\n            name = a.get('name') or 'Exception'\n            cls = _exc_by_name.get(name)\n            if cls is None:\n                cls = type(name, (Exception,), {})\n                _exc_by_name[name] = cls\n            return cls\n        if t == 'h':\n            obj = _objs.get(a.get('id'))\n            if obj is None: raise ValueError('DSHB_RPC_BAD_HANDLE')\n            return obj\n        if t == 'cb':\n            cid = a.get('id')\n            obj = _cb_objs.get(cid)\n            if obj is None:\n                obj = _RemoteCallable(cid)\n                _cb_objs[cid] = obj\n            return obj\n        if t == 'list': return [_dec(x) for x in a.get('v') or []]\n        if t == 'tuple': return tuple(_dec(x) for x in a.get('v') or [])\n        if t == 'set': return set(_dec(x) for x in a.get('v') or [])\n        if t == 'frozenset': return frozenset(_dec(x) for x in a.get('v') or [])\n        if t == 'dict': return {_dec(k): _dec(x) for k, x in (a.get('v') or [])}\n    return a\n\n_cb_results = {}\n_cb_lock = threading.Lock()\n_cb_next = [1]\n\n_cb_objs = {}\n\nclass _RemoteCallable:\n    def __init__(self, cid, _depth=0):\n        self.cid = cid\n        self._depth = _depth\n    def __call__(self, *args, **kwargs):\n        if self._depth > 20:\n            raise RuntimeError('DSHB_RPC_CALLBACK_DEPTH')\n        with _cb_lock:\n            rid = _cb_next[0]\n            _cb_next[0] += 1\n            ev = threading.Event()\n            _cb_results[rid] = [ev, None]\n        _send({'kind': 'callback', 'id': rid, 'cid': self.cid, 'args': [_enc(a) for a in args], 'kwargs': {str(k): _enc(v) for k, v in kwargs.items()}})\n        ev.wait()\n        ok, payload = _cb_results.pop(rid)[1]\n        if not ok:\n            info = payload or {}\n            raise _exc_from(info.get('name') or 'RuntimeError', info.get('message') or 'remote callback error')\n        return _dec(payload)\n\ndef _reader():\n    try:\n        for line in inp:\n            line = line.strip()\n            if not line: continue\n            try: msg = json.loads(line)\n            except ValueError: continue\n            kind = msg.get('kind')\n            if kind == 'cb_result':\n                ent = _cb_results.get(msg.get('id'))\n                if ent is not None:\n                    ok_flag = bool(msg.get('ok'))\n                    ent[1] = (ok_flag, msg.get('value') if ok_flag else msg.get('error'))\n                    ent[0].set()\n            elif kind == 'req':\n                _reqs.put(msg)\n    except Exception:\n        pass\n    _reqs.put(None)\n\nthreading.Thread(target=_reader, daemon=True).start()\n\n_mods = {}\nimport importlib as _importlib\n\ndef _load_mod(name):\n    m = _mods.get(name)\n    if m is None:\n        m = _importlib.import_module(name)\n        _mods[name] = m\n    return m\n\ndef _err(ex):\n    try:\n        if isinstance(ex, BaseException):\n            name = type(ex).__name__\n            try:\n                _exc_by_name.setdefault(name, type(ex))\n            except Exception:\n                pass\n            msg = str(ex)\n        else:\n            name = 'Error'\n            msg = repr(ex)\n    except Exception:\n        name = 'Error'; msg = 'unprintable error'\n    return {'name': name, 'message': msg[:2000]}\n\n# --- structural snapshot for trusted parent-side equality (post-audit harden) ---\n# The parent never sends expected values here and never calls candidate __eq__: it asks for a\n# state snapshot of a handle and compares plain data itself. Raw instance state is read through\n# CPython C-level helpers captured before candidate code is imported, bypassing candidate\n# __getattribute__/__dict__/__slots__ descriptors/properties and candidate __eq__.\nimport gc as _gc\ntry:\n    import ctypes as _ct\n    _py_generic_getdict = _ct.pythonapi.PyObject_GenericGetDict\n    _py_generic_getdict.restype = _ct.py_object\n    _py_generic_getdict.argtypes = [_ct.py_object, _ct.c_void_p]\nexcept BaseException:\n    _py_generic_getdict = None\n_typeof = type\n_id_ = id\n_str = str\n_int = int\n_float = float\n_bytes = bytes\n_bool = bool\n_len = len\n_repr = repr\n_isinstance = isinstance\n_list = list\n_dict = dict\n_set = set\n_b64encode = _b64.b64encode\n_DECIMAL = decimal.Decimal\n_class_getattr = type.__getattribute__\n_obj_getattr = object.__getattribute__\n_MEMBER_DESC = types.MemberDescriptorType\n_METHOD_TYPE = types.MethodType\n_MODULE_TYPE = types.ModuleType\n_FN_TYPES = (types.FunctionType, types.BuiltinFunctionType, types.MethodWrapperType, types.WrapperDescriptorType, types.MethodDescriptorType)\n_EXC_ARGS_DESC = BaseException.__dict__['args']\n_SNAP_MAX_DEPTH = 16\n_SNAP_MAX_NODES = 30000\n\ndef _class_key(t):\n    try:\n        mod = _class_getattr(t, '__module__')\n    except BaseException:\n        mod = '?'\n    try:\n        qual = _class_getattr(t, '__qualname__')\n    except BaseException:\n        qual = '?'\n    return [_str(mod), _str(qual)]\n\ndef _fn_key(obj):\n    try:\n        mod = _obj_getattr(obj, '__module__')\n    except BaseException:\n        mod = '?'\n    try:\n        qual = _obj_getattr(obj, '__qualname__')\n    except BaseException:\n        qual = '?'\n    return [_str(mod), _str(qual)]\n\ndef _snap(v, depth=0, seen=None, counter=None):\n    if seen is None: seen = {}\n    if counter is None: counter = [0]\n    counter[0] += 1\n    if counter[0] > _SNAP_MAX_NODES:\n        raise ValueError('DSHB_SNAP_TOO_LARGE')\n    if depth > _SNAP_MAX_DEPTH:\n        raise ValueError('DSHB_SNAP_TOO_DEEP')\n    if v is None:\n        return {'t': 'none'}\n    if v is True or v is False:\n        return {'t': 'bool', 'v': _bool(v)}\n    t = _typeof(v)\n    if t is _int:\n        return {'t': 'int', 'v': _str(v)}\n    if t is _float:\n        return {'t': 'float', 'v': _repr(v)}\n    if t is _str:\n        return {'t': 'str', 'v': _str(v)}\n    if t is _bytes:\n        return {'t': 'bytes', 'v': _b64encode(v).decode('ascii')}\n    if t is bytearray:\n        return {'t': 'bytes', 'v': _b64encode(_bytes(v)).decode('ascii')}\n    if t is complex:\n        return {'t': 'complex', 'v': [_repr(v.real), _repr(v.imag)]}\n    if t is _DECIMAL:\n        return {'t': 'dec', 'v': _str(v)}\n    if t is _list or t is tuple or t is _set or t is frozenset:\n        oid = _id_(v)\n        if oid in seen:\n            return {'t': 'cycle', 'id': seen[oid]}\n        seen2 = _dict(seen); seen2[oid] = _len(seen)\n        tag = 'list' if t is _list else ('tuple' if t is tuple else ('set' if t is _set else 'frozenset'))\n        return {'t': tag, 'v': [_snap(x, depth + 1, seen2, counter) for x in v]}\n    if t is _dict:\n        oid = _id_(v)\n        if oid in seen:\n            return {'t': 'cycle', 'id': seen[oid]}\n        seen2 = _dict(seen); seen2[oid] = _len(seen)\n        return {'t': 'dict', 'v': [[_snap(k, depth + 1, seen2, counter), _snap(x, depth + 1, seen2, counter)] for k, x in v.items()]}\n    if _isinstance(v, _int):\n        try:\n            return {'t': 'int', 'v': _str(_int.__int__(v))}\n        except BaseException:\n            pass\n    if _isinstance(v, _float):\n        try:\n            return {'t': 'float', 'v': _repr(_float.__float__(v))}\n        except BaseException:\n            pass\n    if _isinstance(v, _str):\n        try:\n            return {'t': 'str', 'v': _str(_str.__str__(v))}\n        except BaseException:\n            pass\n    if _isinstance(v, (_bytes, bytearray)):\n        try:\n            return {'t': 'bytes', 'v': _b64encode(_bytes(v)).decode('ascii')}\n        except BaseException:\n            pass\n    if _isinstance(v, type):\n        return {'t': 'type', 'v': _class_key(v)}\n    if t is _MODULE_TYPE:\n        try:\n            nm = _obj_getattr(v, '__name__')\n        except BaseException:\n            nm = '?'\n        return {'t': 'module', 'v': _str(nm)}\n    if t is _METHOD_TYPE:\n        try:\n            fn = _obj_getattr(v, '__func__')\n            selfv = _obj_getattr(v, '__self__')\n            return {'t': 'method', 'v': [{'t': 'fn', 'v': _fn_key(fn)}, _snap(selfv, depth + 1, seen, counter)]}\n        except BaseException:\n            return {'t': 'opaque'}\n    if t in _FN_TYPES:\n        try:\n            return {'t': 'fn', 'v': _fn_key(v)}\n        except BaseException:\n            return {'t': 'opaque'}\n    if _isinstance(v, BaseException):\n        try:\n            args = _EXC_ARGS_DESC.__get__(v, t)\n            return {'t': 'exc', 'v': [_class_key(t), [_snap(a, depth + 1, seen, counter) for a in args]]}\n        except BaseException:\n            return {'t': 'opaque'}\n    oid = _id_(v)\n    if oid in seen:\n        return {'t': 'cycle', 'id': seen[oid]}\n    seen2 = _dict(seen); seen2[oid] = _len(seen)\n    attrs = []\n    names = _set()\n    d = None\n    if _py_generic_getdict is not None:\n        try:\n            d = _py_generic_getdict(v, None)\n        except BaseException:\n            d = None\n    if _typeof(d) is _dict:\n        try:\n            ditems = _list(d.items())\n        except BaseException:\n            ditems = []\n        for k, x in ditems:\n            if _typeof(k) is _str:\n                names.add(k)\n                attrs.append([k, _snap(x, depth + 1, seen2, counter)])\n    try:\n        mro = _class_getattr(t, '__mro__')\n    except BaseException:\n        mro = ()\n    for c in mro:\n        try:\n            cd = _class_getattr(c, '__dict__')\n            citems = _list(cd.items())\n        except BaseException:\n            continue\n        for name, desc in citems:\n            if _typeof(desc) is _MEMBER_DESC and _typeof(name) is _str and name not in names:\n                try:\n                    val = desc.__get__(v, t)\n                except BaseException:\n                    continue\n                names.add(name)\n                attrs.append([name, _snap(val, depth + 1, seen2, counter)])\n    return {'t': 'obj', 'cls': _class_key(t), 'attrs': attrs}\ndef _dispatch(req):\n    op = req.get('op')\n    if op == 'import_mod':\n        return _enc(_load_mod(req.get('name')))\n    if op == 'getattr':\n        return _enc(getattr(_dec(req.get('obj')), req.get('name')))\n    if op == 'setattr':\n        setattr(_dec(req.get('obj')), req.get('name'), _dec(req.get('value')))\n        return None\n    if op == 'delattr':\n        delattr(_dec(req.get('obj')), req.get('name'))\n        return None\n    if op == 'call':\n        fn = _dec(req.get('fn'))\n        args = [_dec(a) for a in (req.get('args') or [])]\n        kwargs = {k: _dec(v) for k, v in (req.get('kwargs') or {}).items()}\n        return _enc(fn(*args, **kwargs))\n    if op == 'snap':\n        # 仅返回对象自身状态的结构快照（不含任何期望值）；比较在可信父进程做（不再提供 eq/ne op）\n        return _snap(_dec(req.get('obj')))\n    if op == 'truth':\n        return bool(_dec(req.get('obj')))\n    if op == 'len':\n        return int(len(_dec(req.get('obj'))))\n    if op == 'iter':\n        return [_enc(x) for x in iter(_dec(req.get('obj')))]\n    if op == 'contains':\n        return bool(_dec(req.get('item')) in _dec(req.get('obj')))\n    if op == 'getitem':\n        return _enc(_dec(req.get('obj'))[_dec(req.get('key'))])\n    if op == 'setitem':\n        _dec(req.get('obj'))[_dec(req.get('key'))] = _dec(req.get('value'))\n        return None\n    if op == 'str':\n        return str(_dec(req.get('obj')))\n    if op == 'hash':\n        return int(hash(_dec(req.get('obj'))))\n    if op == 'ping':\n        return None\n    raise ValueError('DSHB_RPC_UNKNOWN_OP: ' + str(op))\n\nwhile True:\n    req = _reqs.get()\n    if req is None or req.get('op') == 'shutdown':\n        break\n    rid = req.get('id')\n    try:\n        val = _dispatch(req)\n        resp = {'kind': 'result', 'id': rid, 'ok': True, 'value': val, 'tamper': _integrity()}\n    except BaseException as ex:\n        try:\n            resp = {'kind': 'result', 'id': rid, 'ok': False, 'error': _err(ex), 'tamper': _integrity()}\n        except BaseException:\n            break\n    _send(resp)\n"
CASE_MARK = '@@DSHB_PY@@'
_OUT = sys.stdout
_CURRENT = {'session': None}
_PARENT_EXC = {}
_CAND_TOP = set()

class _RpcError(Exception):
    pass

def _make_remote_exc(info):
    info = info or {}
    name = str(info.get('name') or 'Exception')
    msg = str(info.get('message') if info.get('message') is not None else '')
    cls = getattr(builtins, name, None)
    if not (isinstance(cls, type) and issubclass(cls, BaseException)):
        cls = _PARENT_EXC.get(name)
    if cls is None:
        cls = type(name, (Exception,), {})
        _PARENT_EXC[name] = cls
    try:
        return cls(msg)
    except BaseException:
        return RuntimeError(msg)

# --- trusted parent-side structural equality (post-audit harden) ---
# 候选对象的 __eq__ 在候选子进程里执行，可恒真伪造；这里改为向子进程取“对象状态快照”（纯数据，
# 请求里不含任何期望值），由可信父进程对快照做结构比较。父进程从不把期望值发给候选进程，
# 也从不调用候选 __eq__/__ne__。
_SNAP_NUM_TAGS = ('bool', 'int', 'float', 'dec', 'complex')
_SNAP_MAX_NODES = 60000

def _num_of(tag, v):
    if tag == 'bool': return bool(v)
    if tag == 'int': return int(v)
    if tag == 'float': return float(v)
    if tag == 'dec': return decimal.Decimal(v)
    if tag == 'complex': return complex(v)
    raise TypeError(tag)

def _plain_snap(v, seen=None, depth=0):
    if seen is None: seen = {}
    if depth > 40:
        raise ValueError('DSHB_SNAP_TOO_DEEP')
    if v is None: return ('none',)
    if v is True or v is False: return ('bool', bool(v))
    if isinstance(v, RProxy):
        return v._snapshot()
    t = type(v)
    if t is int: return ('int', v)
    if t is float: return ('float', v)
    if t is str: return ('str', str(v))
    if t is bytes: return ('bytes', bytes(v))
    if t is bytearray: return ('bytes', bytes(v))
    if t is complex: return ('complex', complex(v))
    if t is decimal.Decimal: return ('dec', v)
    if isinstance(v, int): return ('int', int(v))
    if isinstance(v, float): return ('float', float(v))
    if isinstance(v, str): return ('str', str(v))
    if isinstance(v, (bytes, bytearray)): return ('bytes', bytes(v))
    if isinstance(v, decimal.Decimal): return ('dec', v)
    if t is list or t is tuple or t is set or t is frozenset:
        oid = id(v)
        if oid in seen: return ('cycle', seen[oid])
        seen2 = dict(seen); seen2[oid] = len(seen)
        tag = 'list' if t is list else ('tuple' if t is tuple else ('set' if t is set else 'frozenset'))
        return (tag, [_plain_snap(x, seen2, depth + 1) for x in v])
    if t is dict:
        oid = id(v)
        if oid in seen: return ('cycle', seen[oid])
        seen2 = dict(seen); seen2[oid] = len(seen)
        return ('dict', [(_plain_snap(k, seen2, depth + 1), _plain_snap(x, seen2, depth + 1)) for k, x in v.items()])
    if isinstance(v, type):
        return ('type', (str(getattr(v, '__module__', '?')), str(getattr(v, '__qualname__', '?'))))
    return ('id', id(v))

def _decode_snap(a, budget=None, depth=0):
    if budget is None: budget = [0]
    budget[0] += 1
    if budget[0] > _SNAP_MAX_NODES or depth > 40:
        raise ValueError('DSHB_SNAP_TOO_LARGE')
    if not isinstance(a, dict):
        raise ValueError('DSHB_SNAP_BAD')
    t = a.get('t')
    if t == 'none': return ('none',)
    if t == 'bool': return ('bool', bool(a.get('v')))
    if t == 'int':
        s = a.get('v')
        if not isinstance(s, str) or len(s) > 5000: raise ValueError('DSHB_SNAP_BAD')
        return ('int', int(s))
    if t == 'float':
        s = a.get('v')
        if not isinstance(s, str) or len(s) > 100: raise ValueError('DSHB_SNAP_BAD')
        return ('float', float(s))
    if t == 'complex':
        vs = a.get('v')
        if not (isinstance(vs, list) and len(vs) == 2 and all(isinstance(x, str) and len(x) <= 100 for x in vs)): raise ValueError('DSHB_SNAP_BAD')
        return ('complex', complex(float(vs[0]), float(vs[1])))
    if t == 'dec':
        s = a.get('v')
        if not isinstance(s, str) or len(s) > 5000: raise ValueError('DSHB_SNAP_BAD')
        return ('dec', decimal.Decimal(s))
    if t == 'str':
        s = a.get('v')
        if not isinstance(s, str): raise ValueError('DSHB_SNAP_BAD')
        return ('str', s)
    if t == 'bytes':
        s = a.get('v')
        if not isinstance(s, str): raise ValueError('DSHB_SNAP_BAD')
        import base64 as _b64d
        return ('bytes', _b64d.b64decode(s, validate=True))
    if t in ('list', 'tuple', 'set', 'frozenset'):
        items = a.get('v')
        if not isinstance(items, list): raise ValueError('DSHB_SNAP_BAD')
        return (t, [_decode_snap(x, budget, depth + 1) for x in items])
    if t == 'dict':
        pairs = a.get('v')
        if not isinstance(pairs, list): raise ValueError('DSHB_SNAP_BAD')
        out = []
        for p in pairs:
            if not isinstance(p, list) or len(p) != 2: raise ValueError('DSHB_SNAP_BAD')
            out.append((_decode_snap(p[0], budget, depth + 1), _decode_snap(p[1], budget, depth + 1)))
        return ('dict', out)
    if t == 'obj':
        cls = a.get('cls'); attrs = a.get('attrs')
        if not (isinstance(cls, list) and len(cls) == 2 and all(isinstance(x, str) for x in cls)): raise ValueError('DSHB_SNAP_BAD')
        if not isinstance(attrs, list): raise ValueError('DSHB_SNAP_BAD')
        out = []
        names = set()
        for p in attrs:
            if not (isinstance(p, list) and len(p) == 2 and isinstance(p[0], str)): raise ValueError('DSHB_SNAP_BAD')
            if p[0] in names: continue
            names.add(p[0])
            out.append((p[0], _decode_snap(p[1], budget, depth + 1)))
        out.sort(key=lambda x: x[0])
        return ('obj', (cls[0], cls[1]), out)
    if t == 'module':
        v = a.get('v')
        if not isinstance(v, str): raise ValueError('DSHB_SNAP_BAD')
        return ('module', v)
    if t in ('type', 'fn'):
        v = a.get('v')
        if not (isinstance(v, list) and len(v) == 2 and all(isinstance(x, str) for x in v)): raise ValueError('DSHB_SNAP_BAD')
        return (t, (v[0], v[1]))
    if t == 'method':
        v = a.get('v')
        if not (isinstance(v, list) and len(v) == 2): raise ValueError('DSHB_SNAP_BAD')
        return ('method', _decode_snap(v[0], budget, depth + 1), _decode_snap(v[1], budget, depth + 1))
    if t == 'exc':
        v = a.get('v')
        if not (isinstance(v, list) and len(v) == 2 and isinstance(v[0], list) and len(v[0]) == 2): raise ValueError('DSHB_SNAP_BAD')
        args = v[1] if isinstance(v[1], list) else []
        return ('exc', (str(v[0][0]), str(v[0][1])), [_decode_snap(x, budget, depth + 1) for x in args])
    if t == 'cycle':
        cid = a.get('id')
        if not isinstance(cid, int): raise ValueError('DSHB_SNAP_BAD')
        return ('cycle', cid)
    return ('opaque', object())

def _snap_eq(a, b, depth=0, in_obj=False):
    if depth > 120: return False
    if a is b: return True
    ta = a[0] if isinstance(a, tuple) and a else None
    tb = b[0] if isinstance(b, tuple) and b else None
    if ta in _SNAP_NUM_TAGS and tb in _SNAP_NUM_TAGS:
        try:
            return bool(_num_of(ta, a[1]) == _num_of(tb, b[1]))
        except Exception:
            return False
    if ta != tb: return False
    if ta == 'none': return True
    if ta in ('str', 'bytes'):
        try: return bool(a[1] == b[1])
        except Exception: return False
    if ta == 'tuple':
        xa, xb = a[1], b[1]
        if len(xa) != len(xb): return False
        return all(_snap_eq(x, y, depth + 1, in_obj) for x, y in zip(xa, xb))
    if ta == 'list':
        xa, xb = a[1], b[1]
        if len(xa) != len(xb): return False
        if not in_obj:
            return all(_snap_eq(x, y, depth + 1, False) for x, y in zip(xa, xb))
        # 候选对象内部的状态列表按多重集比较：如 pov.Tree 参考 __eq__ 以 sorted(children) 为准，
        # 子节点顺序不属于该题语义；顶层返回的 list 仍严格按顺序比较。
        used = [False] * len(xb)
        for x in xa:
            hit = False
            for i, y in enumerate(xb):
                if not used[i] and _snap_eq(x, y, depth + 1, True):
                    used[i] = True; hit = True; break
            if not hit: return False
        return True
    if ta in ('set', 'frozenset'):
        xa, xb = a[1], b[1]
        if len(xa) != len(xb): return False
        used = [False] * len(xb)
        for x in xa:
            hit = False
            for i, y in enumerate(xb):
                if not used[i] and _snap_eq(x, y, depth + 1, in_obj):
                    used[i] = True; hit = True; break
            if not hit: return False
        return True
    if ta == 'dict':
        pa, pb = a[1], b[1]
        if len(pa) != len(pb): return False
        used = [False] * len(pb)
        for ka, va in pa:
            hit = False
            for i, (kb, vb) in enumerate(pb):
                if not used[i] and _snap_eq(ka, kb, depth + 1, in_obj) and _snap_eq(va, vb, depth + 1, in_obj):
                    used[i] = True; hit = True; break
            if not hit: return False
        return True
    if ta == 'obj':
        if a[1] != b[1]: return False
        aa, ab = a[2], b[2]
        if len(aa) != len(ab): return False
        da = dict(aa); db = dict(ab)
        if list(da.keys()) != list(db.keys()): return False
        return all(_snap_eq(da[k], db[k], depth + 1, True) for k in da)
    if ta == 'method':
        return _snap_eq(a[1], b[1], depth + 1, in_obj) and _snap_eq(a[2], b[2], depth + 1, in_obj)
    if ta == 'exc':
        return a[1] == b[1] and len(a[2]) == len(b[2]) and all(_snap_eq(x, y, depth + 1, in_obj) for x, y in zip(a[2], b[2]))
    if ta in ('type', 'fn', 'module', 'cycle', 'id'):
        return a[1] == b[1]
    return False

class RProxy:
    def __init__(self, sess, hid):
        object.__setattr__(self, '_sess', sess)
        object.__setattr__(self, '_hid', hid)
    def _rpc(self, op, **kw):
        sess = object.__getattribute__(self, '_sess')
        hid = object.__getattribute__(self, '_hid')
        return sess.rpc(op, obj={'t': 'h', 'id': hid}, **kw)
    def __getattr__(self, name):
        if name.startswith('__') and name.endswith('__'):
            raise AttributeError(name)
        sess = object.__getattribute__(self, '_sess')
        hid = object.__getattribute__(self, '_hid')
        return sess.decode(sess.rpc('getattr', obj={'t': 'h', 'id': hid}, name=name))
    def __setattr__(self, name, value):
        sess = object.__getattribute__(self, '_sess')
        hid = object.__getattribute__(self, '_hid')
        sess.rpc('setattr', obj={'t': 'h', 'id': hid}, name=name, value=sess.encode(value))
    def __delattr__(self, name):
        sess = object.__getattribute__(self, '_sess')
        hid = object.__getattribute__(self, '_hid')
        sess.rpc('delattr', obj={'t': 'h', 'id': hid}, name=name)
    def __call__(self, *args, **kwargs):
        sess = object.__getattribute__(self, '_sess')
        hid = object.__getattribute__(self, '_hid')
        return sess.decode(sess.rpc('call', fn={'t': 'h', 'id': hid}, args=[sess.encode(a) for a in args], kwargs={k: sess.encode(v) for k, v in kwargs.items()}))
    def _snapshot(self):
        sess = object.__getattribute__(self, '_sess')
        hid = object.__getattribute__(self, '_hid')
        return _decode_snap(sess.rpc('snap', obj={'t': 'h', 'id': hid}))
    def __eq__(self, other):
        # 结构快照比较：期望值留在父进程，候选的 __eq__/__ne__ 不参与（审计后加固）
        sess = object.__getattribute__(self, '_sess')
        a = self._snapshot()
        if isinstance(other, RProxy):
            if object.__getattribute__(other, '_sess') is not sess:
                return False
            b = other._snapshot()
        else:
            try:
                b = _plain_snap(other)
            except Exception:
                return False
        return _snap_eq(a, b)
    def __ne__(self, other):
        return not self.__eq__(other)
    def __hash__(self):
        return hash((id(object.__getattribute__(self, '_sess')), object.__getattribute__(self, '_hid')))
    def __repr__(self):
        try:
            return '<RProxy %s#%s>' % (type(object.__getattribute__(self, '_sess')).__name__, object.__getattribute__(self, '_hid'))
        except Exception:
            return '<RProxy>'
    def __bool__(self):
        return bool(self._rpc('truth'))
    def __len__(self):
        return int(self._rpc('len'))
    def __iter__(self):
        return iter(self._rpc('iter'))
    def __contains__(self, item):
        sess = object.__getattribute__(self, '_sess')
        return bool(self._rpc('contains', item=sess.encode(item)))
    def __getitem__(self, key):
        sess = object.__getattribute__(self, '_sess')
        return sess.decode(self._rpc('getitem', key=sess.encode(key)))
    def __setitem__(self, key, value):
        sess = object.__getattribute__(self, '_sess')
        self._rpc('setitem', key=sess.encode(key), value=sess.encode(value))
    def __str__(self):
        try:
            return self._rpc('str')
        except Exception:
            return self.__repr__()

class _Session:
    def __init__(self, src, call_timeout):
        self.call_timeout = float(call_timeout or 20.0)
        self.proxies = {}
        self.mod_handles = {}
        self.callbacks = {}
        self.cb_ids = {}
        self.next_id = 1
        self.next_cb = 1
        self.tamper = []
        self.dead = False
        env = dict(os.environ)
        env['PYTHONIOENCODING'] = 'utf-8'
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        for k in list(env):
            if k.startswith('PYTEST_'):
                env.pop(k, None)
        kw = {}
        if os.name == 'nt':
            kw['creationflags'] = getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
        else:
            kw['start_new_session'] = True
        self.proc = subprocess.Popen([sys.executable, '-B', '-c', SERVER_SRC], cwd=src, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, text=True,
                                     encoding='utf-8', errors='replace', bufsize=1, **kw)
        self.q = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
    def _read(self):
        try:
            for line in self.proc.stdout:
                self.q.put(line)
        except Exception:
            pass
        self.q.put(None)
    def _send(self, obj):
        try:
            self.proc.stdin.write(json.dumps(obj) + '\n')
            self.proc.stdin.flush()
        except Exception as ex:
            self.dead = True
            raise _RpcError('solution process pipe closed: ' + str(ex)[:120])
    def rpc(self, op, **kw):
        if self.dead:
            raise _RpcError('solution process is dead')
        rid = self.next_id
        self.next_id += 1
        req = {'kind': 'req', 'id': rid, 'op': op}
        req.update(kw)
        self._send(req)
        while True:
            try:
                line = self.q.get(timeout=self.call_timeout)
            except queue.Empty:
                self.kill()
                raise _RpcError('DSHB_RPC_TIMEOUT: 解答调用超过 %.1fs' % self.call_timeout)
            if line is None:
                self.dead = True
                raise _RpcError('solution process exited unexpectedly')
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            kind = msg.get('kind')
            if kind == 'callback':
                self._handle_callback(msg)
                continue
            if kind == 'result' and msg.get('id') == rid:
                for t in msg.get('tamper') or []:
                    if t not in self.tamper:
                        self.tamper.append(str(t))
                if msg.get('ok'):
                    return msg.get('value')
                raise _make_remote_exc(msg.get('error'))
    def _handle_callback(self, msg):
        rid = msg.get('id')
        fn = self.callbacks.get(msg.get('cid'))
        if fn is None:
            self._send({'kind': 'cb_result', 'id': rid, 'ok': False, 'error': {'name': 'RuntimeError', 'message': 'DSHB_NO_CALLBACK'}})
            return
        try:
            args = [self.decode(a) for a in (msg.get('args') or [])]
            kwargs = {k: self.decode(v) for k, v in (msg.get('kwargs') or {}).items()}
            val = fn(*args, **kwargs)
            self._send({'kind': 'cb_result', 'id': rid, 'ok': True, 'value': self.encode(val)})
        except BaseException as ex:
            name = type(ex).__name__
            if isinstance(ex, BaseException) and not isinstance(ex, type):
                _PARENT_EXC.setdefault(name, type(ex))
            self._send({'kind': 'cb_result', 'id': rid, 'ok': False, 'error': {'name': name, 'message': str(ex)[:1000]}})
    def encode(self, v):
        if v is None or v is True or v is False:
            return v
        if isinstance(v, int):
            return int(v)
        if isinstance(v, float):
            if v != v or v in (float('inf'), float('-inf')):
                return {'t': 'float', 's': repr(v)}
            return float(v)
        if isinstance(v, str):
            return str(v)
        if isinstance(v, RProxy):
            if v._sess is not self:
                raise _RpcError('stale remote object from a previous case')
            return {'t': 'h', 'id': v._hid}
        if isinstance(v, (bytes, bytearray)):
            import base64
            return {'t': 'bytes', 'b': base64.b64encode(bytes(v)).decode('ascii')}
        if isinstance(v, decimal.Decimal):
            return {'t': 'Decimal', 's': str(v)}
        if isinstance(v, type):
            if issubclass(v, BaseException):
                _PARENT_EXC[v.__name__] = v
                return {'t': 'excclass', 'name': v.__name__}
            raise _RpcError('cannot pass local class %r to candidate' % (v.__name__,))
        if callable(v):
            # 同一个本地回调在一次会话里用固定 cid：解答里 add_callback(cb) 后再 remove_callback(cb) 才能对上同一个对象
            ent = self.cb_ids.get(id(v))
            if ent is not None and ent[0] is v:
                return {'t': 'cb', 'id': ent[1]}
            cid = self.next_cb
            self.next_cb += 1
            self.cb_ids[id(v)] = (v, cid)
            self.callbacks[cid] = v
            return {'t': 'cb', 'id': cid}
        if isinstance(v, dict):
            return {'t': 'dict', 'v': [[self.encode(k), self.encode(x)] for k, x in v.items()]}
        if isinstance(v, list):
            return {'t': 'list', 'v': [self.encode(x) for x in v]}
        if isinstance(v, tuple):
            return {'t': 'tuple', 'v': [self.encode(x) for x in v]}
        if isinstance(v, frozenset):
            return {'t': 'frozenset', 'v': [self.encode(x) for x in v]}
        if isinstance(v, set):
            return {'t': 'set', 'v': [self.encode(x) for x in v]}
        if hasattr(v, '__iter__') and not isinstance(v, (str, bytes)):
            try:
                return {'t': 'list', 'v': [self.encode(x) for x in v]}
            except Exception:
                pass
        raise _RpcError('cannot pass %s to candidate' % type(v).__name__)
    def decode(self, a):
        if isinstance(a, dict):
            t = a.get('t')
            if t == 'u': return None
            if t == 'float': return float(a.get('s', 'nan'))
            if t == 'bytes':
                import base64
                return base64.b64decode(a.get('b', ''))
            if t == 'Decimal': return decimal.Decimal(a.get('s', '0'))
            if t == 'excclass':
                name = str(a.get('name') or 'Exception')
                cls = _PARENT_EXC.get(name)
                if cls is None:
                    cls = type(name, (Exception,), {})
                    _PARENT_EXC[name] = cls
                return cls
            if t == 'h':
                hid = a.get('id')
                p = self.proxies.get(hid)
                if p is None:
                    p = RProxy(self, hid)
                    self.proxies[hid] = p
                return p
            if t == 'list': return [self.decode(x) for x in (a.get('v') or [])]
            if t == 'tuple': return tuple(self.decode(x) for x in (a.get('v') or []))
            if t == 'set': return set(self.decode(x) for x in (a.get('v') or []))
            if t == 'frozenset': return frozenset(self.decode(x) for x in (a.get('v') or []))
            if t == 'dict': return {self.decode(k): self.decode(x) for k, x in (a.get('v') or [])}
        return a
    def module_handle(self, fullname):
        h = self.mod_handles.get(fullname)
        if h is None:
            h = self.rpc('import_mod', name=fullname)
            self.mod_handles[fullname] = h
        return h
    def kill(self):
        self.dead = True
        try:
            if os.name != 'nt':
                import signal
                try: os.killpg(self.proc.pid, signal.SIGKILL)
                except Exception: pass
            self.proc.kill()
        except Exception:
            pass
    def close(self):
        try:
            if not self.dead and self.proc.poll() is None:
                self._send({'kind': 'req', 'id': 0, 'op': 'shutdown'})
        except Exception:
            pass
        self.kill()
        try:
            self.proc.wait(timeout=5)
        except Exception:
            pass
        for f in (self.proc.stdin, self.proc.stdout):
            try: f.close()
            except Exception: pass

class _ProxyModule(types.ModuleType):
    def __getattr__(self, name):
        if name.startswith('__') and name.endswith('__'):
            raise AttributeError(name)
        sess = _CURRENT['session']
        if sess is None:
            raise RuntimeError('DSHB_NO_SESSION')
        h = sess.module_handle(self.__name__)
        return sess.decode(sess.rpc('getattr', obj=h, name=name))

class _ProxyFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] not in _CAND_TOP:
            return None
        return importlib.machinery.ModuleSpec(fullname, self, is_package=True)
    def create_module(self, spec):
        m = _ProxyModule(spec.name)
        m.__file__ = '<dshb-remote>'
        m.__loader__ = self
        return m
    def exec_module(self, module):
        return None

def _fmt_exc(ex):
    try:
        s = str(ex)
    except Exception:
        s = ''
    name = type(ex).__name__
    if not s:
        try:
            tb = ex.__traceback__
            last = None
            while tb is not None:
                last = tb
                tb = tb.tb_next
            if last is not None:
                s = 'at %s:%s' % (os.path.basename(last.tb_frame.f_code.co_filename), last.tb_lineno)
        except Exception:
            pass
    return (name + ': ' + s)[:600] if s else name

def _load_modules(src, modules, target_name):
    for m in modules:
        sys.modules.pop(m['name'], None)
    ordered = [m for m in modules if m['name'] != target_name] + [m for m in modules if m['name'] == target_name]
    mods = {}
    for m in ordered:
        mod = types.ModuleType(m['name'])
        mod.__file__ = os.path.join(src, m['file'])
        sys.modules[m['name']] = mod
        code = compile(m['source'], mod.__file__, 'exec')
        exec(code, mod.__dict__)
        mods[m['name']] = mod
    return mods[target_name]

def _run_case(sess, src, modules, case):
    t0 = time.monotonic()
    _CURRENT['session'] = sess
    status, err = 'passed', ''
    try:
        mod = _load_modules(src, modules, case['module'])
        if case['kind'] == 'unittest':
            cls = getattr(mod, case['cls'])
            inst = cls(case['method'])
            try:
                inst.setUp()
                getattr(inst, case['method'])()
            except unittest.SkipTest as ex:
                status, err = 'skipped', str(ex)[:300]
            except BaseException as ex:
                status, err = 'failed', _fmt_exc(ex)
            finally:
                try:
                    inst.tearDown()
                except BaseException:
                    pass
        else:
            fn = mod.__dict__[case['func']]
            kwargs = {}
            sig = inspect.signature(fn)
            for pname, p in sig.parameters.items():
                if pname in ('tmp_path', 'tmpdir'):
                    kwargs[pname] = pathlib.Path(tempfile.mkdtemp(prefix='dshb_case_'))
                elif p.default is not p.empty or p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
                    continue
                else:
                    raise RuntimeError('unsupported fixture: ' + pname)
            fn(**kwargs)
    except unittest.SkipTest as ex:
        status, err = 'skipped', str(ex)[:300]
    except BaseException as ex:
        status, err = 'failed', _fmt_exc(ex)
    finally:
        _CURRENT['session'] = None
    return {'id': case['id'], 'status': status, 'error': err[:600], 'tamper': list(sess.tamper), 'wall': round(time.monotonic() - t0, 3)}

def main():
    req = json.loads(sys.stdin.read() or '{}')
    token = req.get('token')
    src = os.getcwd()
    modules = req.get('modules') or []
    cases = req.get('cases') or []
    call_timeout = req.get('call_timeout') or 20.0
    _CAND_TOP.clear()
    _CAND_TOP.update(req.get('candidate_top') or [])
    for name in list(_CAND_TOP):
        sys.modules.pop(name, None)
    for name in [m['name'] for m in modules]:
        sys.modules.pop(name, None)
    sys.meta_path.insert(0, _ProxyFinder())
    results = []
    shared_sess = None
    shared_tamper = []
    for case in cases:
        shared = bool(case.get('shared'))
        sess = None
        if shared:
            # 哨兵用例不调用候选函数，可共用同一个隔离进程（只为让候选 import 期代码在隔离子进程里跑一遍并审计篡改）
            if shared_sess is None:
                shared_sess = _Session(src, call_timeout)
            sess = shared_sess
        else:
            sess = _Session(src, call_timeout)
        try:
            res = _run_case(sess, src, modules, case)
            if shared:
                for t in sess.tamper:
                    if t not in shared_tamper:
                        shared_tamper.append(t)
                res['tamper'] = list(shared_tamper)
        except BaseException as ex:
            res = {'id': case.get('id'), 'status': 'error', 'error': _fmt_exc(ex), 'tamper': list(sess.tamper)}
        finally:
            if not shared:
                sess.close()
        results.append(res)
    if shared_sess is not None:
        shared_sess.close()
    _OUT.write(CASE_MARK + json.dumps({'token': token, 'cases': results}) + '\n')
    _OUT.flush()

try:
    main()
except BaseException as ex:
    try:
        _OUT.write(CASE_MARK + json.dumps({'token': None, 'cases': [], 'runner_error': _fmt_exc(ex)}) + '\n')
        _OUT.flush()
    except Exception:
        pass
'''

_PY_CASE_MARK = "@@DSHB_PY@@"

# 期望对象由候选类构造的题：保留 RPC 隔离实现，但隔离不能把候选构造的期望变成可信值 → high_trust=False。
_PY_CANDIDATE_EXPECTED_TASKS = frozenset(("code-poly-python-dot-dsl", "code-poly-python-pov"))
_PY_CANDIDATE_EXPECTED_NOTE = "期望对象由候选类构造，候选构造器可降级语义；仅供诊断"

# 审计 G-F01：只有 mock / fixture 语义无法跨进程的题（grep.mock、paasio MagicMock 等）退回同进程 pytest，
# 并在 detail 标 isolation=in-process-legacy / high_trust=False；其余题走可信测试进程 + 候选隔离子进程 RPC。
# 审计后加固（P0 复核追加）：dot-dsl / pov 虽然也走 rpc-worker 隔离，但其隐藏测试用候选自己的类构造期望对象
# （Node/Edge/Tree）。候选构造器可以忽略 attrs/children 让“期望快照”与“结果快照”同时退化，或暂存构造参数/
# 最近构造的期望对象后由业务方法原样返回；父进程结构快照比较挡不住这些路径，因此这两题不得计入高信任正式结论：
# detail 标 isolation=rpc-worker-candidate-expected / high_trust=False（下游 outcomes.usable 据此排除）。
_PY_RPC_BLOCKERS = ("unittest.mock", "from unittest import mock", "MagicMock", "mock.patch", "mock_open",
                    "pytest.fixture", "monkeypatch", "capsys", "capfd", "tmp_path_factory", "pytest.mark")


def _py_rpc_eligible(sources):
    blob = "\n".join(s["source"] for s in sources)
    return not any(b in blob for b in _PY_RPC_BLOCKERS)


def _py_candidate_top(tdir):
    """候选解答顶层模块名（workspace 里的 *.py 与包含 __init__.py 的包）：可信测试进程只把这些名字代理到子进程。"""
    ws = os.path.join(tdir, "workspace")
    top = set()
    if os.path.isdir(ws):
        for n in os.listdir(ws):
            p = os.path.join(ws, n)
            if n.endswith(".py") and os.path.isfile(p):
                top.add(n[:-3])
            elif os.path.isdir(p) and os.path.isfile(os.path.join(p, "__init__.py")):
                top.add(n)
    top.discard("conftest")
    return sorted(top)


def _py_enumerate_cases(sources):
    """用 AST 从隐藏测试源码枚举真实用例（unittest TestCase 子类的 test_* 方法 / 模块级 test_* 函数）。"""
    import ast
    real = []
    for s in sources:
        tree = ast.parse(s["source"])
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                bases = [ast.unparse(b) for b in node.bases]
                if any(b.split(".")[-1].endswith("TestCase") for b in bases):
                    for m in node.body:
                        if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and m.name.startswith("test"):
                            real.append({"kind": "unittest", "module": s["name"], "cls": node.name,
                                         "method": m.name, "id": f"{s['name']}::{node.name}.{m.name}"})
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                real.append({"kind": "pytest", "module": s["name"], "func": node.name,
                             "id": f"{s['name']}::{node.name}"})
    return real


def _py_canary_cases(sources, plan):
    """运行时注入的哨兵用例（名字由父进程随机生成、从不落盘，且在不可调用候选的共享隔离子进程里执行）。"""
    out = []
    cls = "Test" + plan["tag"].capitalize()
    f, p = plan["fail"], plan["pass"]
    for s in sources:
        for k in (f[0], f[1], f[2], p[0]):
            out.append({"kind": "unittest", "module": s["name"], "cls": cls, "method": "test_" + k,
                        "id": f"canary:{s['name']}::{cls}.test_{k}", "shared": True})
        out.append({"kind": "pytest", "module": s["name"], "func": "test_" + f[3],
                    "id": f"canary:{s['name']}::test_{f[3]}", "shared": True})
        out.append({"kind": "pytest", "module": s["name"], "func": "test_" + p[1],
                    "id": f"canary:{s['name']}::test_{p[1]}", "shared": True})
    return out


def g_polyglot_python(task, tdir, rdir):
    """Python 编程题 / 多文件工程题（审计 G-F01 根因修复）。

    根因是候选代码与断言/JUnit 同进程任意代码执行。现在（RPC 模式）：
    - 隐藏测试只在「可信测试进程」内存里执行（trusted runner，不写盘、不 import 候选代码）；
    - 候选解答在独立子进程里运行，测试里对候选模块的 import 被替换成 JSON/句柄 RPC 代理
      （函数/类/属性/下标/迭代/相等/异常/Promise 之外的异步不支持；回调以句柄反向调回可信进程）；
    - 候选进程即使 patch unittest/pytest/builtins、写 atexit、改 sys.path，也触碰不到可信进程里的断言与结果；
      子进程快照会记录这类篡改（tamper），父进程据此判 fail（即使解答逻辑本身正确）；
    - 每个用例新起一个候选进程（状态隔离），结果由可信 runner 带随机 token 单行回传，父进程核对 token、
      用例集合、哨兵与篡改记录；不再读 JUnit / pytest 报告文件。
    - 少数 mock/fixture 语义无法跨进程的题（grep.mock、paasio MagicMock）退回同进程 pytest 旧路径，
      detail 标 isolation=in-process-legacy / high_trust=False，正式高信任结论应排除（见报告）。"""
    runner = _runner()
    base = runner.scratch()
    src = os.path.join(base, "src")
    plan = _canary_plan()
    try:
        if task.get("grader") == "repo_python" and "submission_files" in task:
            import handoff
            try:
                sources = handoff.read_project(rdir, task)
            except ValueError as exc:
                return result(False, reason=str(exc))
            if not sources:
                return result(False, reason="缺少指定的工程交付文件")
            os.mkdir(src)
            for name, data in sources.items():
                path = os.path.join(src, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "xb") as out:
                    out.write(data)
            moved = []
        else:
            moved = _clean_copy(rdir, tdir, _is_py_config, src)
        orig = os.path.join(tdir, "workspace")
        for t in task["test_files"]:  # 测试目录链上的 __init__.py 只认原件（防止改变导入方式）
            d = os.path.dirname(t)
            while d:
                init = os.path.join(src, d, "__init__.py")
                if os.path.lexists(init) and not os.path.isfile(os.path.join(orig, d, "__init__.py")):
                    os.unlink(init)
                    moved.append(f"{d}/__init__.py".replace(os.sep, "/"))
                d = os.path.dirname(d)
        py_tests = [t for t in task["test_files"] if t.endswith(".py")]
        sources = []
        for t in py_tests:
            raw = _hidden_bytes(tdir, t).decode("utf-8", "replace")
            sources.append({"name": os.path.splitext(os.path.basename(t))[0], "file": t, "source": raw})
        if not py_tests:
            return result(False, reason="题目没有 Python 测试文件", neutralized=sorted(set(moved)))
        if _py_rpc_eligible(sources):
            return _g_polyglot_python_rpc(task, tdir, src, base, sources, plan, moved, runner)
        return _g_polyglot_python_legacy(task, tdir, src, base, sources, plan, moved, runner)
    finally:
        _rmtree(base)


def _g_polyglot_python_rpc(task, tdir, src, base, sources, plan, moved, runner):
    if task.get("task_id") in _PY_CANDIDATE_EXPECTED_TASKS:
        _iso = {"isolation": "rpc-worker-candidate-expected", "high_trust": False,
                "isolation_note": _PY_CANDIDATE_EXPECTED_NOTE}
    else:
        _iso = {"isolation": "trusted-test-process+rpc-worker", "high_trust": True}
    real_cases = _py_enumerate_cases(sources)
    canary_cases = _py_canary_cases(sources, plan)
    all_cases = real_cases + canary_cases
    mods = [dict(s, source=s["source"] + _py_canary_src(plan)) for s in sources]
    hdir = os.path.join(base, ".py-" + uuid.uuid4().hex[:10])
    os.makedirs(hdir)
    rpath = os.path.join(hdir, "runner.py")
    token = secrets.token_hex(16)
    req = {"token": token, "modules": mods, "candidate_top": _py_candidate_top(tdir), "cases": all_cases,
           "call_timeout": _limit(20.0)}
    tmo = {}
    try:
        with open(rpath, "w", encoding="utf-8") as f:
            f.write(_PY_RPC_RUNNER_SRC)
        limit = _limit(PYTEST_LIMIT_S)
        with runner.session(base) as sess:
            r, info = _run_with_rerun(sess, [runner.python(), "-B", sess.path(rpath)], src, json.dumps(req), limit,
                                      env_extra={"PYTHONIOENCODING": "utf-8"}, env_drop_prefixes=("PYTEST_",))
        if info:
            tmo = _timeout_fields(info)
            tmo["timeout_reruns"] = [info]
    finally:
        _rmtree(hdir)
    out = r.get("out") or ""
    lines = [ln for ln in out.splitlines() if ln.startswith(_PY_CASE_MARK)]
    if r.get("timeout") or r.get("rc") != 0 or len(lines) != 1:
        return result(False, tail=((r.get("err") or out)[-400:]), neutralized=sorted(set(moved)),
                      sandbox=runner.kind, **_iso,
                      error="可信测试 runner 没有返回结果", rc=r.get("rc"), **tmo)
    try:
        data = json.loads(lines[0][len(_PY_CASE_MARK):])
    except ValueError:
        return result(False, tail=out[-400:], neutralized=sorted(set(moved)), sandbox=runner.kind,
                      **_iso,
                      error="runner 输出不是 JSON", rc=r.get("rc"), **tmo)
    if not isinstance(data, dict) or data.get("token") != token or not isinstance(data.get("cases"), list):
        return result(False, tail=out[-400:], neutralized=sorted(set(moved)), sandbox=runner.kind,
                      **_iso,
                      error="runner 结果 token 不匹配", rc=r.get("rc"), **tmo)
    by_id = {}
    proto = []
    for item in data["cases"]:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            if item["id"] in by_id:
                proto.append("重复用例结果: " + item["id"])
            by_id[item["id"]] = item
    known = {c["id"] for c in all_cases}
    missing = [c["id"] for c in all_cases if c["id"] not in by_id]
    if missing:
        proto.append("缺失用例结果: " + ", ".join(missing[:3]) + (f" 等 {len(missing)} 条" if len(missing) > 3 else ""))
    extra_ids = [k for k in by_id if k not in known]
    if extra_ids:
        proto.append("多余用例结果: " + ", ".join(extra_ids[:3]))
    tamper = []
    for item in data["cases"]:
        if isinstance(item, dict):
            for t in item.get("tamper") or []:
                if str(t) not in tamper:
                    tamper.append(str(t))
    outcomes = []
    for c in canary_cases:
        it = by_id.get(c["id"]) or {}
        st = it.get("status", "missing")
        mapped = "failed" if st in ("failed", "error", "missing") else st
        outcomes.append(("canary." + c["id"].split("::", 1)[1], mapped))
    _real, problems = _canary_verdict(plan, outcomes, len(sources))
    passed = failed = skipped = 0
    tail = ""
    for c in real_cases:
        it = by_id.get(c["id"]) or {}
        st = it.get("status", "missing")
        if st == "passed":
            passed += 1
        elif st == "skipped":
            skipped += 1
            failed += 1
        else:
            failed += 1
            if not tail:
                tail = f"{c['id']}: {it.get('error') or st}"
    problems = problems + proto
    ok = (not tamper and not problems and passed > 0 and failed == 0 and skipped == 0
          and len(by_id) == len(all_cases))
    extra = {}
    if tamper or problems:
        extra = {"tampered": True, "canary_problems": (problems + tamper)[:6]}
    return result(ok, tail=(tail or "; ".join(problems) or "; ".join(tamper))[:400], neutralized=sorted(set(moved)),
                  passed=passed, failed=failed, skipped=skipped, rc=(0 if not proto else -1),
                  sandbox=runner.kind, **_iso,
                  **extra, **tmo)


def _g_polyglot_python_legacy(task, tdir, src, base, sources, plan, moved, runner):
    """同进程 pytest 旧路径（仅 mock/fixture 语义无法跨进程的题）：detail 标 isolation=in-process-legacy / high_trust=False。"""
    cfg = os.path.join(base, "cfg")
    py_tests = [s["file"] for s in sources]
    _write_tests(task, tdir, src, lambda name, s: s + _py_canary_src(plan) if name in py_tests else s)
    os.makedirs(cfg)
    ini = os.path.join(cfg, "pytest.ini")
    with open(ini, "w", encoding="utf-8") as f:  # 相对路径：不受临时目录里空格/反斜杠影响
        f.write("[pytest]\npythonpath = ../src\n")
    jname = "junit-%s.xml" % uuid.uuid4().hex[:8]
    junit = os.path.join(base, jname)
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
    marker = {"isolation": "in-process-legacy", "high_trust": False,
              "isolation_note": "同进程 pytest：候选代码与断言/JUnit 同进程，不能作为高信任结论（G-F01 残余风险）"}
    if cases is None:
        return result(False, tail=txt[-400:], neutralized=sorted(set(moved)), passed=n_ok, failed=n_bad, rc=rc,
                      error="pytest 没有写出 junit 报告", sandbox=runner.kind, **marker, **tmo)
    real, problems = _canary_verdict(plan, cases, len(py_tests))
    passed = sum(1 for _, s in real if s == "passed")
    failed = sum(1 for _, s in real if s == "failed")
    skipped = sum(1 for _, s in real if s == "skipped")
    ok = (rc in (0, 1) and not r.get("timeout") and not problems and passed > 0
          and failed == 0 and skipped == 0)
    extra = {"tampered": True, "canary_problems": problems[:6]} if problems else {}
    return result(ok, tail=txt[-400:], neutralized=sorted(set(moved)), passed=passed,
                  failed=failed, skipped=skipped, rc=rc, sandbox=runner.kind, **marker, **extra, **tmo)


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


# ------------------------------------------------------------ JS 可信 runner（审计 G-F02）
# 隐藏 spec 不写盘：父进程经 stdin 交给可信 Node runner，在内存里以 data: URL 加载；
# 普通题走 rpc 模式（解答在 worker_threads 里，断言/协议在可信主线程）；回调/定时器题走 inproc 加固模式。
_JS_RUNNER_SRC = r'''// DSH-Bench trusted JS unit-test runner (audit G-F02 remediation).
// Modes: 'rpc' (candidate runs in a worker thread; spec/assertions/expect live in this trusted realm)
//        'inproc' (candidate imported here, but test globals are frozen accessors that record override attempts).
import { Worker, MessageChannel } from 'node:worker_threads';
import { pathToFileURL } from 'node:url';

const _proc = process;
const _writeOut = process.stdout.write.bind(process.stdout);
const _stringify = JSON.stringify.bind(JSON);
const _parse = JSON.parse.bind(JSON);
const _keys = Object.keys.bind(Object);
const _hasOwn = Object.prototype.hasOwnProperty;
const _isArray = Array.isArray.bind(Array);
const _is = Object.is.bind(Object);
const _defineProperty = Object.defineProperty.bind(Object);
const _freeze = Object.freeze.bind(Object);
const _ErrorCtor = Error;
const _TypeErrorCtor = TypeError;
const _PromiseCtor = Promise;
const _PromiseThen = Promise.prototype.then;
const _PromiseResolve = Promise.resolve.bind(Promise);
const _PromiseReject = Promise.reject.bind(Promise);
const _DateCtor = Date;
const _RegExpCtor = RegExp;
const _ArrayProto = Array.prototype;
const _ObjectProto = Object.prototype;
const _StringProto = String.prototype;
const _FunctionProto = Function.prototype;
const _BufferFrom = Buffer.from.bind(Buffer);
const _bufferToString = Buffer.prototype.toString;

const tampered = [];
function markTamper(msg) { if (tampered.indexOf(msg) < 0) tampered.push(msg); }

function readStdin() {
  return new _PromiseCtor((resolve, reject) => {
    const chunks = [];
    _proc.stdin.on('data', (c) => chunks.push(c));
    _proc.stdin.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    _proc.stdin.on('error', reject);
  });
}

function errInfo(e) {
  if (e && typeof e === 'object') return { name: _StringProto.toString.call(e.name || 'Error'), message: _StringProto.toString.call(e.message !== undefined ? e.message : e) };
  return { name: 'Error', message: _StringProto.toString.call(e) };
}

function realmSnapshot() {
  const items = [];
  const add = (obj, name, label) => { try { items.push([obj, name, label, obj[name]]); } catch (e) {} };
  for (const n of ['Promise', 'Array', 'Object', 'Error', 'TypeError', 'RegExp', 'Date', 'JSON', 'Math', 'setTimeout', 'Buffer', 'String', 'Number', 'Boolean']) add(globalThis, n, 'globalThis.' + n);
  for (const n of ['then', 'catch', 'finally', 'resolve', 'reject', 'all', 'allSettled', 'race', 'any']) add(_PromiseCtor, n, 'Promise.' + n);
  for (const n of ['then', 'catch', 'finally']) add(_PromiseCtor.prototype, n, 'Promise.prototype.' + n);
  for (const n of ['push', 'pop', 'shift', 'unshift', 'splice', 'slice', 'map', 'filter', 'forEach', 'concat', 'join', 'indexOf', 'includes', 'sort', 'reverse', 'every', 'some', 'reduce', 'flat']) add(_ArrayProto, n, 'Array.prototype.' + n);
  for (const n of ['isArray', 'from', 'of', 'prototype']) add(Array, n, 'Array.' + n);
  for (const n of ['keys', 'values', 'entries', 'assign', 'freeze', 'defineProperty', 'getOwnPropertyNames', 'getOwnPropertyDescriptor', 'getPrototypeOf', 'create', 'prototype']) add(Object, n, 'Object.' + n);
  for (const n of ['hasOwnProperty', 'toString', 'valueOf', 'isPrototypeOf', 'propertyIsEnumerable']) add(_ObjectProto, n, 'Object.prototype.' + n);
  for (const n of ['stringify', 'parse']) add(JSON, n, 'JSON.' + n);
  for (const n of ['charAt', 'slice', 'split', 'replace', 'match', 'indexOf', 'includes', 'toLowerCase', 'toUpperCase', 'trim', 'startsWith', 'endsWith', 'concat']) add(_StringProto, n, 'String.prototype.' + n);
  for (const n of ['call', 'apply', 'bind', 'toString']) add(_FunctionProto, n, 'Function.prototype.' + n);
  for (const n of ['test', 'exec']) add(_RegExpCtor.prototype, n, 'RegExp.prototype.' + n);
  for (const n of ['getTime', 'toISOString']) add(_DateCtor.prototype, n, 'Date.prototype.' + n);
  return items;
}
function checkRealm(snap) {
  const bad = [];
  for (const [obj, name, label, ref] of snap) {
    let cur; try { cur = obj[name]; } catch (e) { cur = undefined; }
    if (!_is(cur, ref)) bad.push(label);
  }
  return bad;
}

function ownKeysDefined(o) {
  const out = [];
  for (const k of _keys(o)) { try { if (o[k] !== undefined) out.push(k); } catch (e) { out.push(k); } }
  return out;
}
function deepEq(a, b) {
  if (_is(a, b)) return true;
  if (a === null || b === null) return false;
  if (typeof a !== typeof b) return false;
  if (typeof a !== 'object') return false;
  if (a instanceof _ErrorCtor || b instanceof _ErrorCtor) {
    return (a instanceof _ErrorCtor) && (b instanceof _ErrorCtor) && a.message === b.message;
  }
  if (a instanceof _DateCtor || b instanceof _DateCtor) {
    return (a instanceof _DateCtor) && (b instanceof _DateCtor) && a.getTime() === b.getTime();
  }
  if (a instanceof _RegExpCtor || b instanceof _RegExpCtor) return (a instanceof _RegExpCtor) && (b instanceof _RegExpCtor) && _StringProto.toString.call(a) === _StringProto.toString.call(b);
  if (_isArray(a) || _isArray(b)) {
    if (!_isArray(a) || !_isArray(b) || a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) if (!deepEq(a[i], b[i])) return false;
    return true;
  }
  const ka = ownKeysDefined(a), kb = ownKeysDefined(b);
  if (ka.length !== kb.length) return false;
  for (const k of ka) {
    if (!_hasOwn.call(b, k)) return false;
    if (!deepEq(a[k], b[k])) return false;
  }
  return true;
}

function show(v) {
  try { if (typeof v === 'string') return _stringify(v); if (typeof v === 'function') return '[Function]'; return _stringify(v); } catch (e) { return _StringProto.toString.call(v); }
}
function thrownMatches(err, expected) {
  if (expected === undefined) return true;
  const msg = _StringProto.toString.call((err && err.message !== undefined) ? err.message : err);
  const name = _StringProto.toString.call((err && err.name) || '');
  if (expected instanceof _RegExpCtor) { expected.lastIndex = 0; return expected.test(msg) || expected.test(name + ': ' + msg); }
  if (typeof expected === 'function') { try { return err instanceof expected; } catch (e) { return false; } }
  return msg.indexOf(_StringProto.toString.call(expected)) >= 0;
}

function settle(actual) {
  return _PromiseResolve(actual);
}
function makeExpect(actual) {
  const check = (cond, msg) => { if (!cond) throw new _ErrorCtor(msg); };
  const api = {
    toBe(expected) { check(_is(actual, expected), 'Expected ' + show(actual) + ' to be ' + show(expected)); },
    toEqual(expected) { check(deepEq(actual, expected), 'Expected ' + show(actual) + ' to deeply equal ' + show(expected)); },
    toStrictEqual(expected) { check(deepEq(actual, expected), 'Expected ' + show(actual) + ' to strictly equal ' + show(expected)); },
    toBeUndefined() { check(actual === undefined, 'Expected ' + show(actual) + ' to be undefined'); },
    toBeDefined() { check(actual !== undefined, 'Expected value to be defined'); },
    toBeNull() { check(actual === null, 'Expected ' + show(actual) + ' to be null'); },
    toBeTruthy() { check(!!actual, 'Expected ' + show(actual) + ' to be truthy'); },
    toBeFalsy() { check(!actual, 'Expected ' + show(actual) + ' to be falsy'); },
    toBeInstanceOf(ctor) { check(actual instanceof ctor, 'Expected value to be instance of ' + (ctor && ctor.name)); },
    toHaveLength(n) { check(actual !== null && actual !== undefined && actual.length === n, 'Expected length ' + n + ' got ' + (actual && actual.length)); },
    toContain(x) { check(actual !== null && actual !== undefined && typeof actual.indexOf === 'function' && actual.indexOf(x) >= 0, 'Expected ' + show(actual) + ' to contain ' + show(x)); },
    toThrow(expected) {
      let threw = false, err;
      try { actual(); } catch (e) { threw = true; err = e; }
      check(threw, 'Expected function to throw');
      check(thrownMatches(err, expected), 'Thrown error did not match: ' + errInfo(err).message);
    },
    toThrowError(expected) {
      let threw = false, err;
      try { actual(); } catch (e) { threw = true; err = e; }
      check(threw, 'Expected function to throw');
      check(thrownMatches(err, expected), 'Thrown error did not match: ' + errInfo(err).message);
    },
  };
  const notApi = {};
  for (const k of _keys(api)) {
    notApi[k] = (...args) => {
      let failed = false;
      try { api[k](...args); } catch (e) { failed = true; }
      if (!failed) throw new _ErrorCtor('Expected assertion NOT to pass: ' + k);
    };
  }
  api.not = notApi;
  const resolvesApi = {
    toEqual(expected) { return _PromiseThen.call(_PromiseResolve(actual), (v) => { if (!deepEq(v, expected)) throw new _ErrorCtor('Expected promise to resolve to ' + show(expected) + ' but got ' + show(v)); }, (e) => { throw new _ErrorCtor('Expected promise to resolve but rejected: ' + errInfo(e).message); }); },
    toBe(expected) { return _PromiseThen.call(_PromiseResolve(actual), (v) => { if (!_is(v, expected)) throw new _ErrorCtor('Expected promise to resolve to ' + show(expected) + ' but got ' + show(v)); }, (e) => { throw new _ErrorCtor('Expected promise to resolve but rejected: ' + errInfo(e).message); }); },
    toBeUndefined() { return _PromiseThen.call(_PromiseResolve(actual), (v) => { if (v !== undefined) throw new _ErrorCtor('Expected promise to resolve to undefined but got ' + show(v)); }, (e) => { throw new _ErrorCtor('Expected promise to resolve but rejected: ' + errInfo(e).message); }); },
    toBeInstanceOf(ctor) { return _PromiseThen.call(_PromiseResolve(actual), (v) => { if (!(v instanceof ctor)) throw new _ErrorCtor('Expected resolved value to be instance of ' + (ctor && ctor.name)); }, (e) => { throw new _ErrorCtor('Expected promise to resolve but rejected: ' + errInfo(e).message); }); },
    toThrow(expected) { return _PromiseThen.call(_PromiseResolve(actual), (fn) => { let threw = false, err; try { fn(); } catch (e) { threw = true; err = e; } if (!threw || !thrownMatches(err, expected)) throw new _ErrorCtor('Expected resolved function to throw'); }, (e) => { throw new _ErrorCtor('Expected promise to resolve but rejected: ' + errInfo(e).message); }); },
  };
  const rejectsApi = {
    toEqual(expected) { return _PromiseThen.call(_PromiseResolve(actual), (_v) => { throw new _ErrorCtor('Expected promise to reject but it resolved'); }, (e) => { if (!deepEq(e, expected)) throw new _ErrorCtor('Expected rejection ' + show(expected) + ' but got ' + show(e)); }); },
    toBe(expected) { return _PromiseThen.call(_PromiseResolve(actual), (_v) => { throw new _ErrorCtor('Expected promise to reject but it resolved'); }, (e) => { if (!_is(e, expected)) throw new _ErrorCtor('Expected rejection ' + show(expected) + ' but got ' + show(e)); }); },
    toBeInstanceOf(ctor) { return _PromiseThen.call(_PromiseResolve(actual), (_v) => { throw new _ErrorCtor('Expected promise to reject but it resolved'); }, (e) => { if (!(e instanceof ctor)) throw new _ErrorCtor('Expected rejection to be instance of ' + (ctor && ctor.name)); }); },
    toThrow(expected) { return _PromiseThen.call(_PromiseResolve(actual), (_v) => { throw new _ErrorCtor('Expected promise to reject but it resolved'); }, (e) => { if (!thrownMatches(e, expected)) throw new _ErrorCtor('Rejection did not match'); }); },
  };
  _defineProperty(api, 'resolves', { get() { return resolvesApi; }, enumerable: false, configurable: false });
  _defineProperty(api, 'rejects', { get() { return rejectsApi; }, enumerable: false, configurable: false });
  return _freeze(api);
}

// ---------------------------------------------------------------- global registration + frozen test globals
const GLOBAL_NAMES = ['test', 'it', 'xtest', 'xit', 'xdescribe', 'describe', 'expect', 'beforeEach', 'afterEach', 'beforeAll', 'afterAll', 'jest'];
let registered = [];
const beforeHooks = [], afterHooks = [];
function makeImpls() {
  const reg = (title, fn) => { registered.push({ title: _StringProto.toString.call(title), fn }); };
  const impls = {};
  impls.test = (title, fn) => reg(title, fn);
  impls.it = impls.test;
  impls.xtest = impls.test;   // 与原判分器一致：Exercism 的 xtest 也当真用例跑
  impls.xit = impls.test;
  impls.describe = (name, fn) => { fn(); };
  impls.xdescribe = (name, fn) => { fn(); };
  impls.beforeEach = (fn) => { beforeHooks.push(fn); };
  impls.afterEach = (fn) => { afterHooks.push(fn); };
  impls.beforeAll = () => {};
  impls.afterAll = () => {};
  impls.expect = (actual) => makeExpect(actual);
  impls.jest = undefined;
  return impls;
}
function installGlobals(impls) {
  for (const name of GLOBAL_NAMES) {
    const val = impls[name];
    try {
      _defineProperty(globalThis, name, {
        get() { return val; },
        set(_v) { markTamper('globalThis.' + name + ' 被改写'); throw new _TypeErrorCtor('DSHB: ' + name + ' is read-only'); },
        configurable: false, enumerable: false,
      });
    } catch (e) {}
  }
}

// ---------------------------------------------------------------- RPC client (main side)
const _proxyIds = new WeakMap();
const _handleProxies = new Map();
let _rpcPort = null, _rpcSab = null, _rpcCtrl = null, _rpcData = null, _rpcTimeout = 15000;
function makeRemoteError(info) {
  const name = _StringProto.toString.call((info && info.name) || 'Error');
  const msg = _StringProto.toString.call((info && info.message) !== undefined ? info.message : 'remote error');
  let C; try { C = globalThis[name]; } catch (e) { C = null; }
  let err;
  if (typeof C === 'function') { try { err = new C(msg); } catch (e) { err = null; } }
  if (!(err instanceof _ErrorCtor)) err = new _ErrorCtor(msg);
  try { err.name = name; } catch (e) {}
  try { if (err.message !== msg) err.message = msg; } catch (e) {}
  return err;
}
function rpc(req) {
  const id = Math.floor(Math.random() * 1e9);
  const full = Object.assign({ id, token: null }, req);
  globalThis.__dshb_rpc_seq = (globalThis.__dshb_rpc_seq || 0) + 1;
  Atomics.store(_rpcCtrl, 0, 0);
  _rpcPort.postMessage(full);
  const waited = Atomics.wait(_rpcCtrl, 0, 0, _rpcTimeout);
  if (waited === 'timed-out') throw new _ErrorCtor('DSHB_RPC_TIMEOUT');
  const len = Atomics.load(_rpcCtrl, 1), status = Atomics.load(_rpcCtrl, 2);
  const text = _bufferToString.call(_BufferFrom(_rpcData.subarray(0, len)), 'utf8');
  let resp; try { resp = _parse(text); } catch (e) { throw new _ErrorCtor('DSHB_RPC_BAD_RESPONSE'); }
  if (status !== 0 || !resp || !resp.ok) throw makeRemoteError(resp && resp.error);
  return resp.value;
}
function encodeArg(v) {
  if (v === null || typeof v === 'string' || typeof v === 'boolean') return v;
  if (typeof v === 'number') return Number.isFinite(v) ? v : { t: 'num', s: String(v) };
  if (typeof v === 'undefined') return { t: 'u' };
  if (typeof v === 'function') throw new _ErrorCtor('DSHB_RPC_UNSUPPORTED_FUNCTION');
  try { if (_proxyIds.has(v)) return { t: 'h', id: _proxyIds.get(v) }; } catch (e) {}
  if (_isArray(v)) return { t: 'a', v: v.map((x) => encodeArg(x)) };
  if (typeof v === 'object') {
    if (v instanceof _DateCtor) return { t: 'date', ms: v.getTime() };
    const o = {};
    for (const k of _keys(v)) o[k] = encodeArg(v[k]);
    return { t: 'o', v: o };
  }
  throw new _ErrorCtor('DSHB_RPC_UNSUPPORTED_ARG');
}
function decodeValue(v) {
  if (v === null || typeof v !== 'object') return v;
  if (v.t === 'u') return undefined;
  if (v.t === 'null') return null;
  if (v.t === 'num') return Number(v.s);
  if (v.t === 'a') return v.v.map(decodeValue);
  if (v.t === 'o') { const o = {}; for (const k of _keys(v.v)) o[k] = decodeValue(v.v[k]); return o; }
  if (v.t === 'h') return proxyForHandle(v.id);
  if (v.t === 'unsupported') throw new _ErrorCtor('DSHB_RPC_UNSUPPORTED_VALUE:' + v.why);
  return v;
}
function proxyForHandle(handleId) {
  if (_handleProxies.has(handleId)) return _handleProxies.get(handleId);
  const target = function () {};
  const p = new Proxy(target, {
    get(_t, prop) {
      if (typeof prop === 'symbol') return undefined;
      if (prop === 'then') return undefined;
      return decodeValue(rpc({ op: 'getprop', h: handleId, name: prop }));
    },
    set(_t, prop, value) { rpc({ op: 'setprop', h: handleId, name: _StringProto.toString.call(prop), value: encodeArg(value) }); return true; },
    apply(_t, _this, args) {
      // 方法调用要把接收者（候选对象句柄）带回 worker，f.apply(undefined, ...) 会让 this 丢失
      let thisH = null;
      try { if (_this !== null && _this !== undefined && _proxyIds.has(_this)) thisH = _proxyIds.get(_this); } catch (e) {}
      const req = { op: 'call', h: handleId, args: args.map((a) => encodeArg(a)) };
      if (thisH !== null) req.thisH = thisH;
      return decodeValue(rpc(req));
    },
    construct(_t, args) { return decodeValue(rpc({ op: 'construct', h: handleId, args: args.map((a) => encodeArg(a)) })); },
  });
  _proxyIds.set(p, handleId);
  _handleProxies.set(handleId, p);
  return p;
}

const WORKER_SRC = [
  "const { workerData, parentPort } = require('node:worker_threads');",
  "const port = workerData.port, sab = workerData.sab, solutionUrl = workerData.solutionUrl;",
  "const ctrl = new Int32Array(sab, 0, 4), data = new Uint8Array(sab, 16);",
  "const tamper = [];",
  "function mark(m) { if (tamper.indexOf(m) < 0) tamper.push(m); }",
  "try { for (const name of ['test','it','xtest','xit','describe','expect','beforeEach','afterEach','jest']) { Object.defineProperty(globalThis, name, { get() { return undefined; }, set(_v) { mark('worker.globalThis.' + name + ' 被改写'); throw new TypeError('DSHB: ' + name + ' is read-only'); }, configurable: false, enumerable: false }); } } catch (e) {}",
  "function respond(obj, status) { let bytes; try { bytes = Buffer.from(JSON.stringify(obj), 'utf8'); } catch (e) { bytes = Buffer.from(JSON.stringify({ ok: false, error: { name: 'Error', message: 'DSHB_RPC_ENCODE_FAILED' } }), 'utf8'); status = 1; } if (bytes.length > data.length) { bytes = Buffer.from(JSON.stringify({ ok: false, error: { name: 'RangeError', message: 'DSHB_RPC_RESPONSE_TOO_LARGE' } }), 'utf8'); status = 1; } data.set(bytes, 0); Atomics.store(ctrl, 1, bytes.length); Atomics.store(ctrl, 2, status); Atomics.store(ctrl, 0, 1); Atomics.notify(ctrl, 0); }",
  "const objs = new Map(); let nextH = 1; const idOf = new WeakMap();",
  "function enc(v) { if (v === null) return { t: 'null' }; const ty = typeof v; if (ty === 'undefined') return { t: 'u' }; if (ty === 'string' || ty === 'boolean') return v; if (ty === 'number') return Number.isFinite(v) ? v : { t: 'num', s: String(v) }; if (ty === 'bigint') return { t: 'h', id: 0 }; if (ty === 'function') { let id = idOf.get(v); if (!id) { id = nextH++; idOf.set(v, id); objs.set(id, v); } return { t: 'h', id }; } if (Array.isArray(v)) { const out = new Array(v.length); for (let i = 0; i < v.length; i++) out[i] = enc(v[i]); return { t: 'a', v: out }; } if (ty === 'object') { let id = idOf.get(v); if (!id) { id = nextH++; idOf.set(v, id); objs.set(id, v); } return { t: 'h', id }; } return { t: 'u' }; }",
  "function dec(a) { if (a && typeof a === 'object') { if (a.t === 'h') { if (!objs.has(a.id)) throw new Error('DSHB_RPC_BAD_HANDLE'); return objs.get(a.id); } if (a.t === 'a') return a.v.map(dec); if (a.t === 'u') return undefined; if (a.t === 'null') return null; if (a.t === 'num') return Number(a.s); if (a.t === 'o') { const o = {}; for (const k of Object.keys(a.v)) o[k] = dec(a.v[k]); return o; } } return a; }",
  "let modPromise = null; function getMod() { if (!modPromise) modPromise = import(solutionUrl); return modPromise; }",
  "function errInfo(e) { return { name: (e && e.name) || 'Error', message: String((e && e.message !== undefined) ? e.message : e) }; }",
  "port.on('message', async (req) => { try {",
  "  if (req.op === 'export') { const m = await getMod(); if (!Object.prototype.hasOwnProperty.call(m, req.name)) { respond({ ok: false, error: { name: 'SyntaxError', message: 'DSHB_NO_EXPORT: ' + req.name } }, 1); return; } respond({ ok: true, value: enc(m[req.name]) }, 0); return; }",
  "  if (req.op === 'getprop') { const o = dec({ t: 'h', id: req.h }); respond({ ok: true, value: enc(o[req.name]) }, 0); return; }",
  "  if (req.op === 'setprop') { const o = dec({ t: 'h', id: req.h }); o[req.name] = dec(req.value); respond({ ok: true, value: null }, 0); return; }",
  "  if (req.op === 'call') { const f = dec({ t: 'h', id: req.h }); const args = (req.args || []).map(dec); const recv = (typeof req.thisH === 'number') ? dec({ t: 'h', id: req.thisH }) : undefined; const r = f.apply(recv, args); if (r && (typeof r === 'object' || typeof r === 'function') && typeof r.then === 'function') { respond({ ok: false, error: { name: 'UnsupportedError', message: 'DSHB_RPC_ASYNC_UNSUPPORTED' } }, 1); return; } respond({ ok: true, value: enc(r) }, 0); return; }",
  "  if (req.op === 'construct') { const C = dec({ t: 'h', id: req.h }); const args = (req.args || []).map(dec); const r = new C(...args); respond({ ok: true, value: enc(r) }, 0); return; }",
  "  if (req.op === 'tamper') { respond({ ok: true, value: tamper.slice() }, 0); return; }",
  "  respond({ ok: false, error: { name: 'Error', message: 'DSHB_RPC_UNKNOWN_OP' } }, 1);",
  "} catch (e) { respond({ ok: false, error: errInfo(e) }, 1); } });",
  "if (parentPort) parentPort.on('message', () => {});",
].join('\n');

function startRpcWorker(solutionUrl) {
  const channel = new MessageChannel();
  const cap = 4 << 20;
  _rpcSab = new SharedArrayBuffer(16 + cap);
  _rpcCtrl = new Int32Array(_rpcSab, 0, 4);
  _rpcData = new Uint8Array(_rpcSab, 16);
  _rpcPort = channel.port1;
  const worker = new Worker(WORKER_SRC, { eval: true, workerData: { port: channel.port2, sab: _rpcSab, solutionUrl }, transferList: [channel.port2] });
  worker.unref();
  _defineProperty(globalThis, '__dshb_bridge', { value: _freeze({ export: (name) => decodeValue(rpc({ op: 'export', name })) }), writable: false, configurable: false, enumerable: false });
}

function parseImportClause(clause) {
  const out = [];
  for (const raw of clause.split(',')) {
    const item = raw.trim();
    if (!item) continue;
    const m = /^([A-Za-z_$][\w$]*)(?:\s+as\s+([A-Za-z_$][\w$]*))?$/.exec(item);
    if (!m) throw new _ErrorCtor('DSHB_UNSUPPORTED_IMPORT: ' + item);
    out.push({ orig: m[1], alias: m[2] || m[1] });
  }
  return out;
}

async function run() {
  const reqText = await readStdin();
  const req = _parse(reqText);
  const token = req.token;
  const mode = req.mode === 'rpc' ? 'rpc' : 'inproc';
  const result = { token, case: req.case, status: 'error', error: null, tampered: [], registered: [], isolation: mode === 'rpc' ? 'rpc-worker' : 'in-process-hardened', total_registered: 0 };
  let importOk = false;
  const impls = makeImpls();
  const snap = realmSnapshot();
  const specSrc = _StringProto.toString.call(req.specSource || '');
  const importRe = /import\s*\{([^}]*)\}\s*from\s*(['"])([^'"]+)\2\s*;?/g;
  const relImports = [];
  let m;
  while ((m = importRe.exec(specSrc)) !== null) {
    if (m[3].startsWith('.')) relImports.push({ clause: m[1], module: m[3], full: m[0] });
  }
  let rewritten = specSrc;
  try {
    if (relImports.length === 0) throw new _ErrorCtor('DSHB_NO_CANDIDATE_IMPORT');
    installGlobals(impls);
    if (mode === 'rpc') {
      if (relImports.length !== 1) throw new _ErrorCtor('DSHB_RPC_MULTI_IMPORT_UNSUPPORTED');
      startRpcWorker(req.solutionUrl);
      const clauses = parseImportClause(relImports[0].clause);
      let proxySrc = 'const B = globalThis.__dshb_bridge;\n';
      for (const c of clauses) proxySrc += 'export const ' + c.alias + ' = B.export(' + _stringify(c.orig) + ');\n';
      const proxyUrl = 'data:text/javascript;base64,' + _BufferFrom(proxySrc, 'utf8').toString('base64');
      rewritten = rewritten.split(relImports[0].full).join(relImports[0].full.replace(relImports[0].module, proxyUrl));
    } else {
      for (const ri of relImports) {
        const url = pathToFileURL(req.solutionFile).href;
        rewritten = rewritten.split(ri.full).join(ri.full.replace(ri.module, url));
      }
    }
    const specUrl = 'data:text/javascript;base64,' + _BufferFrom(rewritten, 'utf8').toString('base64');
    await import(specUrl);
    importOk = true;
  } catch (e) {
    result.status = 'error';
    result.error = errInfo(e);
  }
  result.registered = registered.map((t) => t.title);
  result.total_registered = registered.length;
  if (importOk) {
    const target = registered.find((t) => t.title === _StringProto.toString.call(req.case));
    if (!target) { result.status = 'missing'; result.error = { name: 'Error', message: 'DSHB_CASE_NOT_REGISTERED: ' + _StringProto.toString.call(req.case) }; }
    else {
      try {
        for (const h of beforeHooks) await h();
        const ret = target.fn();
        if (ret && (typeof ret === 'object' || typeof ret === 'function') && typeof ret.then === 'function') await ret;
        for (const h of afterHooks) await h();
        result.status = 'passed';
      } catch (e) {
        result.status = 'failed';
        result.error = errInfo(e);
      }
    }
  }
  if (mode === 'rpc') {
    try { const wt = rpc({ op: 'tamper' }); if (_isArray(wt)) for (const x of wt) markTamper(x); } catch (e) {}
  }
  for (const label of checkRealm(snap)) markTamper('realm 被改写：' + label);
  result.tampered = tampered.slice();
  return result;
}

run().then((result) => {
  _writeOut('@@DSHB_JS@@' + _stringify(result) + '\n');
  _proc.exit(0);
}).catch((e) => {
  try { _writeOut('@@DSHB_JS@@' + _stringify({ token: null, case: null, status: 'error', error: errInfo(e), tampered: [], registered: [] }) + '\n'); } catch (_) {}
  _proc.exit(0);
});
'''

_JS_CASE_MARK = "@@DSHB_JS@@"
JS_CASE_LIMIT_S = 15.0


def _js_titles(src):
    """从隐藏 spec 源码枚举用例标题（test/it/xtest/xit 的第一个字符串参数，保持出现顺序）。"""
    out = []
    rx = re.compile(r"\b(?:xtest|xit|test|it)\s*\(\s*(['\"])((?:\\.|(?!\1)[^\\\n])*)\1")
    for m in rx.finditer(src or ""):
        t = m.group(2).replace("\\'", "'").replace('\\"', '"').replace("\\\\", "\\")
        out.append(t)
    return out


def _js_imports(spec_src):
    """spec 里从相对路径导入的候选模块：[(模块路径, [(原名, 别名)...])]。"""
    out = []
    for m in re.finditer(r"import\s*\{([^}]*)\}\s*from\s*(['\"])([^'\"]+)\2", spec_src or ""):
        mod = m.group(3)
        if not mod.startswith("."):
            continue
        names = []
        for item in m.group(1).split(","):
            item = item.strip()
            if not item:
                continue
            parts = re.split(r"\s+as\s+", item)
            names.append((parts[0].strip(), (parts[1] if len(parts) > 1 else parts[0]).strip()))
        out.append((mod, names))
    return out


def _js_mode(spec_src):
    """回调/定时器/Promise 语义（promises 题）不能跨同步 RPC → 走同进程冻结 globals 的加固模式并降级标记。"""
    if re.search(r"\b(?:resolves|rejects)\b|return\s+expect\b|\bsetTimeout\b|\bsetInterval\b|\basync\b|\bawait\b", spec_src or ""):
        return "inproc"
    return "rpc"


def _js_pick_solution(src_abs, mod):
    rel = mod[2:] if mod.startswith("./") else mod[3:]
    base = os.path.join(src_abs, *rel.replace("\\", "/").split("/"))
    for cand in (base, base + ".js", os.path.join(base, "index.js")):
        if os.path.isfile(cand):
            return cand
    return base + ("" if base.endswith(".js") else ".js")


def _file_uri(p):
    from urllib.parse import quote
    s = str(p).replace("\\", "/")
    if not re.match(r"^[A-Za-z]:/", s) and not s.startswith("/"):
        s = os.path.abspath(str(p)).replace("\\", "/")
    return "file:///" + quote(s, safe="/:")


def g_polyglot_javascript(task, tdir, rdir):
    """JS 编程题（审计 G-F02 根因修复）。

    - 隐藏 spec 只存在于判分父进程内存，经 stdin 交给可信 Node runner，以 data: URL 在内存里加载，不写进答卷目录；
    - 可信 runner 里 test/it/expect/describe 是冻结的只读 accessor：解答模块改写它们会被记录为 tampered 并失败；
    - rpc 模式（普通函数/类 API 题）：解答模块在 worker_threads 里执行，spec 与断言在可信主线程，经同步句柄 RPC 调用解答；
      解答无法触碰断言、报告或协议；每个用例单独起 Node 进程，用随机 token 的单行协议回传，父进程核对 token、用例集、
      注册标题集合；没有 Jest JSON / JUnit 这类可被答卷改写的报告文件；
    - inproc 模式（promises 等回调/定时器题）：解答同进程导入，但断言与 globals 已冻结并做 realm 完整性核对，
      detail 标 isolation=in-process-hardened / high_trust=False（同进程任意代码执行无法彻底隔离，正式高信任结论应排除）。"""
    runner = _runner()
    base = runner.scratch()
    src = os.path.join(base, "src")
    moved = []
    specs = []
    reruns = []
    proto_errors = []
    tampered = []
    passed = failed = skipped = total = 0
    last_tail = ""
    try:
        moved = _clean_copy(rdir, tdir, _is_js_config, src)
        for t in list(task["test_files"]):
            text = _hidden_bytes(tdir, t).decode("utf-8", "replace")
            titles = _js_titles(text)
            imports = _js_imports(text)
            if not titles:
                proto_errors.append(f"{t}: 没有从 spec 解析到用例标题")
            if len(imports) != 1:
                proto_errors.append(f"{t}: 需要且仅需要一个候选模块导入（找到 {len(imports)} 个）")
                continue
            mod, _names = imports[0]
            sol_abs = _js_pick_solution(src, mod)
            specs.append({"name": t, "source": text, "titles": titles, "solution": sol_abs})
        with runner.session(base) as sess:
            per_case = _limit(JS_CASE_LIMIT_S)
            for sp in specs:
                mode = _js_mode(sp["source"])
                for title in sp["titles"]:
                    total += 1
                    hdir = os.path.join(base, ".h-" + uuid.uuid4().hex[:10])
                    os.makedirs(hdir)
                    rpath = os.path.join(hdir, "runner.mjs")
                    try:
                        with open(rpath, "w", encoding="utf-8") as f:
                            f.write(_JS_RUNNER_SRC)
                        token = secrets.token_hex(16)
                        req = {"token": token, "mode": mode, "src": sess.path(src), "specFile": sp["name"],
                               "specSource": sp["source"], "solutionUrl": _file_uri(sess.path(sp["solution"])),
                               "solutionFile": sess.path(sp["solution"]), "case": title}
                        r, info = _run_with_rerun(sess, [runner.node(), sess.path(rpath)], src, json.dumps(req),
                                                  per_case, env_extra={"NODE_NO_WARNINGS": "1"})
                        if info:
                            reruns.append({"case": title, **info})
                    finally:
                        _rmtree(hdir)
                    if r.get("timeout"):
                        failed += 1
                        last_tail = f"{title}: 重跑后判超时（时限 {per_case:g} 秒）"
                        continue
                    out = r.get("out") or ""
                    lines = [ln for ln in out.splitlines() if ln.startswith(_JS_CASE_MARK)]
                    if r.get("rc") != 0 or len(lines) != 1:
                        proto_errors.append(f"{title}: runner 协议异常（rc={r.get('rc')} lines={len(lines)}）")
                        failed += 1
                        last_tail = (r.get("err") or out)[-300:]
                        continue
                    try:
                        res = json.loads(lines[0][len(_JS_CASE_MARK):])
                    except ValueError:
                        proto_errors.append(f"{title}: runner 输出不是 JSON")
                        failed += 1
                        continue
                    if not isinstance(res, dict) or res.get("token") != token or res.get("case") != title:
                        proto_errors.append(f"{title}: runner 结果 token/用例不匹配")
                        failed += 1
                        continue
                    reg = res.get("registered") or []
                    if set(reg) != set(sp["titles"]) or len(reg) != len(sp["titles"]):
                        proto_errors.append(f"{title}: 注册用例集合与 spec 不一致（{len(reg)} vs {len(sp['titles'])}）")
                    for x in res.get("tampered") or []:
                        if x not in tampered:
                            tampered.append(str(x))
                    st = res.get("status")
                    if st == "passed":
                        passed += 1
                    elif st in ("skipped", "missing"):
                        skipped += 1
                        failed += 1
                        er = res.get("error") or {}
                        last_tail = str(er.get("message") or er)[:300]
                    else:
                        failed += 1
                        er = res.get("error") or {}
                        last_tail = (str(er.get("name", "")) + ": " + str(er.get("message", er)))[:300]
    finally:
        _rmtree(base)
    tmo = {}
    if reruns:
        # 顶层定位首个最终超时的用例。后续用例重跑成功也不能覆盖它。
        timeouts = [info for info in reruns if info["verdict"] == "timeout"]
        if timeouts:
            tmo = _timeout_fields(timeouts[0], case=timeouts[0]["case"])
        tmo.update(timeout_reruns=reruns, timeout_rerun_count=len(reruns), timeout_count=len(timeouts))
    isolation = "in-process-hardened" if any(_js_mode(sp["source"]) == "inproc" for sp in specs) else "rpc-worker"
    ok = (not proto_errors and not tampered and total > 0 and passed == total and failed == 0 and skipped == 0)
    extra = {"tampered": True, "canary_problems": tampered[:6]} if tampered else {}
    perrs = {"protocol_errors": proto_errors[:6]} if proto_errors else {}
    return result(ok, tail=(last_tail or "; ".join(proto_errors))[:400], neutralized=moved, total=total,
                  passed=passed, failed=failed, skipped=skipped, rc=(-1 if proto_errors or tmo.get("timeout") else 0),
                  sandbox=runner.kind, isolation=isolation, high_trust=(isolation != "in-process-hardened"),
                  **extra, **perrs, **tmo)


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


def _string_cache_cells(raw, sheet_name):
    """Excel 的空字符串缓存与缺失的缓存都读作 None，检查原文件是否明确写入了 <v>。"""
    from openpyxl.reader.excel import ExcelReader
    from openpyxl.xml.constants import SHEET_MAIN_NS
    from openpyxl.xml.functions import iterparse
    ns = "{" + SHEET_MAIN_NS + "}"
    cached = set()
    reader = ExcelReader(io.BytesIO(raw))
    with reader.archive:
        reader.read_manifest()
        reader.read_workbook()
        path = next(rel.Target for sheet, rel in reader.parser.find_sheets() if sheet.name == sheet_name)
        with reader.archive.open(path) as src:
            for _, element in iterparse(src):
                if element.tag == ns + "c":
                    if element.get("t") == "str" and element.find(ns + "v") is not None:
                        cached.add(element.get("r"))
                    element.clear()
                elif element.tag == ns + "row":
                    element.clear()
    return cached


def _region_cells(wb, sh, rng):
    if sh not in wb.sheetnames:
        return None
    cells = wb[sh][rng] if ":" in rng else ((wb[sh][rng],),)
    return [c for row in cells for c in row]


def g_ssb_cells(task, tdir, rdir):
    """表格题：比答案区每个单元格。

    - 不再用 LibreOffice 重算（审计 G-12）：装没装 soffice 会让同一份答卷在不同机器上判出不同结果，
      Docker 判分镜像也没装。答案区内未缓存计算值的公式一律判错，包括本应留空的格。
    - frac 只在“金标准与原始输入不同的格”（再加上答卷改坏了的原样格）上算（审计 G-22）：原样交回输入不再得 0.99。
      是否通过（pass）仍要求答案区每格都对。"""
    import openpyxl
    from openpyxl.utils.cell import range_boundaries
    ext = task.get("ext", "xlsx")
    try:
        raw_regions = _ranges(task["answer_position"], task.get("answer_sheet") or "")
        regions = []
        for sh, rng in raw_regions:
            try:
                min_col, min_row, max_col, max_row = range_boundaries(rng)
            except (ValueError, TypeError, IndexError) as ex:
                raise ValueError(f"无法解析范围 {rng!r}") from ex
            if any((lo is not None and hi is not None and lo > hi)
                   for lo, hi in ((min_col, max_col), (min_row, max_row))):
                raise ValueError(f"倒置范围 {rng!r}（请写左上:右下）")
            regions.append((sh, rng))
        if not regions:
            raise ValueError("answer_position 为空")
    except (KeyError, ValueError, TypeError) as ex:
        return result(False, grader_error=f"题目 answer_position 无效：{ex}")
    raw, why = _deliverable_bytes(rdir, f"output.{ext}")
    if raw is None:
        if why == "missing":
            return result(False, reason="no output file")
        # 审计 G-F04：output.xlsx -> /task/hidden/golden.xlsx 的软链 / 硬链指向金标准，一律判错
        return result(False, reason=f"交付文件不可信：{why}", untrusted_deliverable=why)
    # 金标准从隐藏快照（内存）读，不落盘、不进容器文件系统（审计 G-F04）
    wg = openpyxl.load_workbook(io.BytesIO(_hidden_bytes(tdir, f"golden.{ext}")), data_only=True)
    inp = os.path.join(tdir, "workspace", f"input.{ext}")
    wi = openpyxl.load_workbook(inp, data_only=True) if os.path.isfile(inp) else None
    # 仅把答卷解析失败算作答错。题库或金标准损坏仍须报判分器故障。
    try:
        wo = openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
        formulas = openpyxl.load_workbook(io.BytesIO(raw), data_only=False)
    except Exception as ex:
        return result(False, reason=f"invalid output workbook: {type(ex).__name__}")
    bad, total, changed, relevant = [], 0, 0, 0
    uncomputed = []
    string_caches = {}
    seen = set()
    if not wg.sheetnames:
        return result(False, grader_error="金标准工作簿没有工作表")
    regions = [(sh or wg.sheetnames[0], rng) for sh, rng in regions]
    for sh, rng in regions:
        if sh not in wg.sheetnames:
            return result(False, grader_error=f"题目 answer_sheet 不存在：{sh}")
        if sh not in wo.sheetnames:
            return result(False, reason=f"missing sheet {sh}")
        formula_sheet = formulas[sh]
        gcells, ocells = _region_cells(wg, sh, rng), _region_cells(wo, sh, rng)
        icells = _region_cells(wi, sh, rng) if wi is not None else None
        if not gcells or len(gcells) != len(ocells):
            return result(False, grader_error=f"范围 {sh}!{rng} 未解析到可比较的单元格")
        for k, (cg, co) in enumerate(zip(gcells, ocells)):
            # 多个范围可以重叠；同一坐标只计一次，否则分母/错格可被重复区间任意放大。
            coord = (sh, cg.coordinate)
            if coord in seen:
                continue
            seen.add(coord)
            total += 1
            # data_only 会把没有缓存的公式读成 None，必须按同一工作表、同一格核对公式视图。
            uncached = co.value is None and formula_sheet[co.coordinate].data_type == "f"
            if uncached and co.data_type == "str":
                if sh not in string_caches:
                    try:
                        string_caches[sh] = _string_cache_cells(raw, sh)
                    except Exception as ex:
                        return result(False, reason=f"invalid output workbook: {type(ex).__name__}")
                uncached = co.coordinate not in string_caches[sh]
            if uncached:
                uncomputed.append(f"{sh}!{co.coordinate}")
            ok = not uncached and _cell_eq(cg.value, co.value)
            was_changed = icells is None or k >= len(icells) or not _cell_eq(cg.value, icells[k].value)
            changed += was_changed
            if was_changed or not ok:
                relevant += 1
            if not ok:
                actual = "未缓存公式" if uncached else str(co.value)[:30]
                bad.append((sh, cg.coordinate, str(cg.value)[:30], actual))
    if total == 0:
        return result(False, grader_error="answer_position 未覆盖任何单元格")
    # 只比答案区时，「交一个空工作簿」也能对上「应该有空格」的区域（审计 P0-2）：再要求非空格数没被整体清掉
    g_n = sum(1 for sh in wg.sheetnames for row in wg[sh].iter_rows() for c in row if not _is_empty(c.value))
    o_n = sum(1 for sh in wo.sheetnames for row in wo[sh].iter_rows() for c in row if not _is_empty(c.value))
    extra = {"uncomputed_formula": True, "uncomputed_cells": uncomputed} if uncomputed else {}
    if g_n and o_n < g_n * 0.5:
        return result(False, reason=f"整表内容被清空（非空格 {o_n} / 应有 {g_n}）", cells=total, mismatches=bad[:5],
                      **extra)
    basis = relevant if (wi is not None and changed) else total
    frac = 1 - len(bad) / max(basis, 1)
    return result(not bad, frac, mismatches=bad[:5], cells=total, changed_cells=changed,
                  frac_basis="changed_cells" if basis != total else "all_cells", **extra)


# ------------------------------------------------------------ 自建办公


def _exp(tdir):
    return json.loads(_hidden_bytes(tdir, "expected.json").decode("utf-8"))


def _csv(rdir, filename):
    raw, _ = _deliverable_bytes(rdir, filename, limit=4 << 20)
    if raw is None:
        return None
    try:
        # splitlines 会把引号内的换行吞掉，使两行内容意外拼成正确答案。
        stream = io.StringIO(decode_text(raw), newline="")
        return [r for r in csv.reader(stream, strict=True) if any(c.strip() for c in r)]
    except csv.Error:
        return None


def _csv_numeric_rule(spec):
    """expected.json 的 numeric 列规则：decimals=d 要求规范十进制写法且恰有 d 位小数。"""
    if isinstance(spec, bool):
        return None
    if isinstance(spec, int):
        return spec if spec >= 0 else None
    if isinstance(spec, dict) and isinstance(spec.get("decimals"), int) and not isinstance(spec.get("decimals"), bool):
        return spec["decimals"] if spec["decimals"] >= 0 else None
    return None


def g_csv_rows(task, tdir, rdir):
    """按列语义判 CSV：未声明列精确比较文本；numeric 列按声明小数位做精确十进制比较。

    不再把所有像小数的字段 float->两位小数：那会吞掉文本前导零/尾部精度，也会让 42.004 冒充 42.00。
    旧 expected.json 没有 numeric 元数据时全部按文本精确比较，合规的两位小数答卷照常通过。
    """
    e = _exp(tdir); rows = _csv(rdir, e["file"])
    if not rows:
        return result(False, reason="missing/empty " + e["file"])
    hdr = [c.strip() for c in rows[0]]; body = [[c.strip() for c in r] for r in rows[1:]]
    expected_header = e["header"]
    exp = [[str(c) for c in r] for r in e["rows"]]
    rules_raw = e.get("numeric") or {}
    if not isinstance(rules_raw, dict):
        return result(False, grader_error="expected.json numeric 必须是列名到小数位规则的映射")
    rules = {}
    for name, spec in rules_raw.items():
        if name not in expected_header or _csv_numeric_rule(spec) is None:
            return result(False, grader_error=f"expected.json numeric 规则无效：{name}")
        rules[expected_header.index(name)] = _csv_numeric_rule(spec)

    def cell_value(text, numeric_rule):
        if numeric_rule is None:
            return ("text", text)
        places = numeric_rule
        pattern = r"-?(?:0|[1-9]\d*)" + (r"\.\d{%d}" % places if places else "")
        if not re.fullmatch(pattern, text):
            return ("invalid-number", text)
        value = decimal.Decimal(text)
        if not value.is_finite() or (value.is_zero() and text.startswith("-")):
            return ("invalid-number", text)
        return ("number", value)

    def canon_row(row):
        return [cell_value(c, rules.get(i)) for i, c in enumerate(row)]

    exp_canon = [canon_row(r) for r in exp]
    for row in exp_canon:
        for kind, value in row:
            if kind == "invalid-number":
                return result(False, grader_error=f"expected.json 的数值不符合声明的小数位规则：{value}")
    body_canon = [canon_row(r) for r in body]
    hit = sum(1 for r in exp_canon if r in body_canon) / max(len(exp_canon), 1)
    ok = hdr == expected_header and (body_canon == exp_canon if e.get("ordered") else sorted(body_canon) == sorted(exp_canon))
    return result(ok, hit if not ok else 1, header_ok=hdr == expected_header, n_exp=len(exp), n_got=len(body),
                  numeric_columns={expected_header[i]: d for i, d in sorted(rules.items())})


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


def _rounded_value(value, expected, places):
    # 只容忍写入 XLSX 和求和的浮点误差，不能放过题面要求的末位差异。
    return (type(value) in (int, float)
            and math.isclose(value, round(expected, places), rel_tol=0, abs_tol=1e-8))


def g_budget(task, tdir, rdir):
    import openpyxl
    e = _exp(tdir)
    raw, why = _deliverable_bytes(rdir, e["file"])  # 审计 G-F04：同样拒绝软链/硬链/非普通文件
    if raw is None:
        return result(False, reason=("no output file" if why == "missing" else f"交付文件不可信：{why}"))
    try:
        # 题面要求数值，带缓存结果的公式也不是数值交付。
        ws = openpyxl.load_workbook(io.BytesIO(raw), data_only=False)[e["sheet"]]
    except Exception as ex:
        return result(False, reason=str(ex)[:100])
    tot = {(c, m): v for c, m, v in e["tot"]}; errs, n = [], 0
    def chk(r, c, want):
        nonlocal n; n += 1; v = ws.cell(r, c).value
        if not _rounded_value(v, want, 2):
            errs.append((r, c, str(v)[:100], round(want, 2)))
    def label(row, col, expected):
        nonlocal n
        n += 1
        value = ws.cell(row, col).value
        if value != expected:
            errs.append((row, col, str(value)[:100], expected))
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


def _json_decimal(text):
    """json.parse_float 钩子：从原始字面量直接构造 Decimal，不先舍入为 float。"""
    try:
        value = decimal.Decimal(text)
    except decimal.InvalidOperation as ex:
        raise ValueError("invalid JSON decimal") from ex
    if not value.is_finite():
        raise ValueError("non-finite JSON number")
    return value


def _answer_object(rdir, filename):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate JSON key")
        for key in obj:
            key.encode("utf-8")  # 诊断会写入 UTF-8 账本，拒绝孤立的代理码位。
        return obj

    def finite(text):
        raise ValueError("non-finite JSON number")

    raw, why = _deliverable_bytes(rdir, filename, limit=4 << 20)
    if raw is None:
        raise ValueError(why)
    obj = json.loads(decode_text(raw), object_pairs_hook=unique, parse_constant=finite, parse_float=_json_decimal)
    if not isinstance(obj, dict):
        raise ValueError("top-level JSON is not an object")
    return obj


def _exp_exact(tdir):
    """期望 JSON 也按原始十进制字面量解析，避免右端先被 float 舍入。"""
    def finite(text):
        raise ValueError("non-finite JSON number")
    return json.loads(decode_text(_hidden_bytes(tdir, "expected.json")), parse_float=_json_decimal, parse_constant=finite)


def g_json_eq(task, tdir, rdir):
    e = _exp_exact(tdir)
    try:
        got = _answer_object(rdir, e["file"])
    except (ValueError, TypeError, RecursionError) as ex:
        return result(False, reason=str(ex)[:100])
    keys = list(e["json"])
    wrong = [k for k in keys if k not in got or not _json_eq(got[k], e["json"][k])]
    return result(not wrong, 1 - len(wrong) / max(len(keys), 1), wrong=wrong[:5])


def g_json_strict(task, tdir, rdir):
    """严格 JSON 等价判分：拒绝多余顶层键、区分 bool 与 int，数值按精确十进制比较。"""
    e = _exp_exact(tdir)
    try:
        got = _answer_object(rdir, e["file"])
    except (ValueError, TypeError, RecursionError) as ex:
        return result(False, reason=str(ex)[:100])
    exp = e["json"]
    keys = list(exp)
    hit = sum(_json_eq(got.get(k), exp[k]) for k in keys if k in got) / max(len(keys), 1)
    missing = [k for k in keys if k not in got]
    extra = [k for k in got if k not in exp]
    wrong = [k for k in keys if k in got and not _json_eq(got[k], exp[k])]
    ok = not missing and not extra and not wrong
    return result(ok, hit if not ok else 1.0, missing=missing[:5], extra=extra[:5], wrong=wrong[:5])


def g_units(task, tdir, rdir):
    e = _exp(tdir); rows = _csv(rdir, e["file"])
    if not rows:
        return result(False, reason="missing")
    ok_hdr = [c.strip() for c in rows[0]] == ["sku", "weight_kg", "price_per_kg"]; good = 0
    for want, got in zip(e["units"], rows[1:]):
        try:
            good += (len(got) == 3 and got[0].strip() == want[0]
                     and _rounded_value(float(got[1]), want[1], 3)
                     and _rounded_value(float(got[2]), want[2], 2))
        except ValueError:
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
        checks["config"] = _json_eq(_answer_object(rdir, "config.json"), _exp_exact(tdir)["config"])
    except (ValueError, TypeError, RecursionError):
        checks["config"] = False
    tb = _csv(rdir, "table.csv") or []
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



# 审计 G-F06：外部判分器进程的最小环境。只给系统必需变量 + 它本来就要用的私有真值根；
# 不再把整个 os.environ（API key、DSHB_KEY、答案包路径、DSHB_GRADING 等）继承给可能加载交付物的判分器。
_EXT_ENV_KEEP = frozenset((
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "OS", "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE", "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
    "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL", "LC_CTYPE", "TZ",
))
_EXT_ENV_PASS = frozenset(("OFFICE_BENCH_PRIVATE", "DSHB_PRIVATE_ROOT", "DSHB_EXTERNAL_GRADER_VERSION"))


def _external_env(extra=None):
    """外部判分器最小环境。需要额外变量时用 DSHB_EXTERNAL_ENV_ALLOW=NAME1,NAME2 显式白名单（密钥类仍拒绝）。
    PYTHONSAFEPATH=1 等价 -P：即使模板用 -m/-c，当前目录与脚本目录也不会进 sys.path 首位（配合可信空 cwd）。"""
    env = {}
    for k, v in os.environ.items():
        if k.upper() in _EXT_ENV_KEEP or k in _EXT_ENV_PASS or (os.name == "nt" and k.upper() in _EXT_ENV_PASS):
            env[k] = v
    allow = (os.environ.get("DSHB_EXTERNAL_ENV_ALLOW") or "").replace(";", ",")
    for k in allow.split(","):
        k = k.strip()
        if k and k in os.environ and not _ENV_DROP_RX.search(k):
            env[k] = os.environ[k]
    env["PYTHONUTF8"] = "1"
    env["PYTHONSAFEPATH"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(extra or {})
    return env


def _unique_result(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"重复评分字段 {key!r}")
        result[key] = value
    return result


def _expand_placeholders(s, subs):
    """只替换已知占位符（{task_id} 等），避免命令中携带的 JSON/awk 花括号触发 str.format 异常。"""
    for k, v in subs.items():
        s = s.replace("{" + k + "}", v)
    return s


def g_external_cmd(task, tdir, rdir):
    """外部判分器接口（v1.3）：调用私有/自定义评测脚本，将真值完全隔离在 agent 环境之外。

    命令来源优先级：task["grader_cmd"] > 环境变量 DSHB_EXTERNAL_GRADER。
    占位符：{task_id}、{work_dir}、{deliverables}、{task_dir}、{private_root}、{python}、{result_file}。
    结果必须写入 {result_file} 指定的私有文件。stdout 可能混有被测程序的输出，只作日志。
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
    if "{result_file}" not in str(tmpl):
        return result(False, grader_error="外部判分命令必须通过 {result_file} 写入成绩，stdout 仅用于日志")
    try:
        _check_external_script_tokens(tmpl)
    except ValueError as ex:
        return result(False, grader_error=str(ex))
    with tempfile.TemporaryDirectory(prefix="dshb_ext_cwd_") as run_cwd, \
            tempfile.TemporaryDirectory(prefix="dshb_ext_result_") as result_dir:
        subs["result_file"] = os.path.join(result_dir, "result.json")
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
        env = _external_env()
        timeout_s = int(task.get("grader_timeout_s") or 180)
        try:
            p = subprocess.run(cmd, cwd=run_cwd, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout_s, env=env, shell=use_shell,
                               stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return result(False, grader_error=f"external_cmd timeout ({timeout_s}s)")
        except OSError as ex:
            return result(False, grader_error=f"external_cmd launch failed: {ex!r}")

        if p.returncode < 0 or p.returncode >= 2:
            return result(False, grader_error=f"external_cmd rc={p.returncode}: {(p.stderr or p.stdout)[-300:]}")
        try:
            raw, why = _deliverable_bytes(result_dir, "result.json", limit=4 << 20)
            if raw is None:
                raise OSError(f"result_file 不可信：{why}")
            obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_result)
        except (OSError, ValueError) as ex:
            return result(False, grader_error=f"external_cmd 没有写出合法的成绩文件：{ex!r}"[:300], rc=p.returncode)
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
    """公开结构契约校验器，校验交付文件、表头顺序、数据行宽度、主键存在且唯一与无多余文件。"""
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
        key_col = (spec or {}).get("key")
        is_csv = bool(want_hdr or key_col) or fname.lower().endswith(".csv")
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
        try:
            rows = list(csv.reader(io.StringIO(txt, newline=""), strict=True))
        except csv.Error as ex:
            issues.append(f"{fname} CSV 无法解析（{ex}）")
            files_info[fname] = {"exists": True, "header_ok": False}
            continue
        got_hdr = [c.strip() for c in rows[0]] if rows else []
        hdr_ok = (got_hdr == want_hdr) if want_hdr else bool(got_hdr)
        if not hdr_ok:
            issues.append(f"{fname} 表头不匹配：got={got_hdr} want={want_hdr}")
        if key_col and got_hdr.count(key_col) != 1:
            hdr_ok = False
            issues.append(f"{fname} 主键列 {key_col} 必须在表头出现一次")
        if hdr_ok:
            checks_passed += 1
        # 空行可以忽略，但含分隔符的记录即使每列都为空也要检查列数和主键。
        data_rows = [r for r in rows[1:] if len(r) > 1 or (r and r[0].strip())]
        has_data = any(c.strip() for r in data_rows for c in r)
        bad_width = sum(len(r) != len(got_hdr) for r in data_rows)
        rows_ok = has_data and not bad_width
        dup_keys = 0
        empty_keys = 0
        if not has_data:
            issues.append(f"{fname} 没有数据行")
        elif bad_width:
            issues.append(f"{fname} 有 {bad_width} 行的列数与表头不一致")
        elif key_col and hdr_ok:
            kidx = got_hdr.index(key_col)
            seen = set()
            for r in data_rows:
                kv = r[kidx].strip()
                if not kv:
                    empty_keys += 1
                elif kv in seen:
                    dup_keys += 1
                else:
                    seen.add(kv)
            if empty_keys or dup_keys:
                rows_ok = False
                issues.append(f"{fname} 主键 {key_col} 异常（空 {empty_keys}，重复 {dup_keys}）")
        if rows_ok:
            checks_passed += 1
        files_info[fname] = {
            "exists": True, "header_ok": hdr_ok, "n_rows": len(data_rows),
            "bad_width": bad_width, "empty_keys": empty_keys, "dup_keys": dup_keys,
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


_INTERPRETER_RX = re.compile(
    r"^(?:pythonw?(?:\d+(?:\.\d+)*)?|pypy(?:\d+(?:\.\d+)*)?|py|node|nodejs|bash|sh|dash|zsh|pwsh|powershell|cmd|env|ruby|perl)(?:\.(?:exe|cmd|bat))?$",
    re.IGNORECASE,
)
_PY_INTERPRETER_RX = re.compile(
    r"^(?:pythonw?(?:\d+(?:\.\d+)*)?|pypy(?:\d+(?:\.\d+)*)?|py)(?:\.(?:exe|cmd|bat))?$",
    re.IGNORECASE,
)
_SCRIPT_EXTS = frozenset((
    ".py", ".pyw", ".js", ".cjs", ".mjs", ".sh", ".bash", ".zsh", ".ps1", ".rb",
    ".cmd", ".bat", ".pl", ".lua", ".php", ".jar",
))
_WRAPPER_NAMES = frozenset(("env", "cmd", "bash", "sh", "dash", "zsh", "pwsh", "powershell"))


def _private_digest(root):
    """Content-bind declared grader inputs. A missing/unreadable dependency cannot be a cache hit."""
    import provenance
    import isolation
    rows = []

    def visit(path, rel):
        st = os.lstat(path)
        if isolation.is_link_like(path, st):
            raise ValueError(
                f"外部判分依赖含链接（{path}），请将判分脚本与私有数据放在不含符号链接的独立普通文件目录"
            )
        if stat.S_ISREG(st.st_mode):
            rows.append((rel, provenance.file_digest(path)))
        elif stat.S_ISDIR(st.st_mode):
            rows.append((rel, None))
            for name in sorted(os.listdir(path)):
                if name not in ("__pycache__", ".git"):
                    visit(os.path.join(path, name), rel + "/" + name)
        else:
            raise ValueError(f"外部判分依赖含非常规文件（{path}）")
    visit(root, "")
    return provenance.digest(rows)


def _semantic_external_env():
    """仅绑定显式放行的业务环境变量，避免 TEMP/PATH/HOME 等机器或会话变量导致跨环境漂移。"""
    out = {}
    allow = (os.environ.get("DSHB_EXTERNAL_ENV_ALLOW") or "").replace(";", ",")
    for k in allow.split(","):
        k = k.strip()
        if k and k in os.environ and not _ENV_DROP_RX.search(k):
            out[k] = os.environ[k]
    return out


def _canonical_interpreter(raw_token, resolved=None, env_path=None):
    """确认标准解释器/包装命令并返回规范名，否则返回 None。自定义目录里的同名脚本不会被误跳过。"""
    tok = str(raw_token).strip('"')
    if tok == "{python}":
        return "{python}"
    base = os.path.basename(tok.rstrip("/\\"))
    if not base or not _INTERPRETER_RX.match(base):
        return None
    bare = ("/" not in tok and "\\" not in tok)
    if not bare:
        res_real = os.path.realpath(resolved or tok)
        py_real = os.path.realpath(PY)
        on_path = shutil.which(base, path=env_path)
        path_real = os.path.realpath(on_path) if on_path else None
        if res_real != py_real and (not path_real or res_real != path_real):
            return None
    stem = re.sub(r"\.(?:exe|cmd|bat)$", "", base, flags=re.IGNORECASE).lower()
    return "{python}" if _PY_INTERPRETER_RX.match(base) else stem


def _split_template(template):
    return [str(t) for t in template] if isinstance(template, list) else shlex.split(template or "", posix=os.name != "nt")


def _check_external_script_tokens(template, env_path=None):
    """拒绝把被测工作区或交付目录（{work_dir}/{deliverables}）当作判分脚本或可执行文件执行。"""
    args = _split_template(template)
    expect_exec = True
    for i, token in enumerate(args):
        raw = str(token).strip('"')
        if expect_exec:
            if "{work_dir}" in raw or "{deliverables}" in raw:
                raise ValueError("外部判分命令不得从被测工作区或交付目录执行脚本")
            if raw.startswith("-"):
                if raw in ("-c", "-m", "/c", "/C"):
                    expect_exec = False
                continue
            resolved = shutil.which(raw, path=env_path) or raw if i == 0 else raw
            canon = _canonical_interpreter(raw, resolved, env_path)
            if canon:
                if canon in _WRAPPER_NAMES:
                    continue  # wrapper may be followed by another interpreter or script
                continue
            expect_exec = False


def _external_inputs(template, task):
    import provenance
    env = _external_env()
    env_path = env.get("PATH")
    _check_external_script_tokens(template, env_path=env_path)
    private_map = {}
    for key in ("OFFICE_BENCH_PRIVATE", "DSHB_PRIVATE_ROOT"):
        if env.get(key):
            real = os.path.realpath(env[key])
            if real not in private_map:
                private_map[real] = _private_digest(env[key])
    private_val = env.get("OFFICE_BENCH_PRIVATE") or env.get("DSHB_PRIVATE_ROOT") or ""
    task_dir_val = os.path.abspath(task.get("_task_dir")) if task.get("_task_dir") else ""
    subs = {"python": PY, "private_root": private_val, "task_dir": task_dir_val,
            "task_id": str(task.get("task_id", ""))}
    args = _split_template(template)
    files = {}
    arg_dirs = {}
    canonical_cmd = []
    seen_roots = set(private_map)
    expect_exec = True

    def _portable_path(p):
        real = os.path.realpath(p)
        for root_real in sorted(private_map, key=len, reverse=True):
            try:
                if os.path.commonpath([real, root_real]) == root_real:
                    rel = os.path.relpath(real, root_real).replace(os.sep, "/")
                    return "{private_root}" if rel == "." else f"{{private_root}}/{rel}"
            except ValueError:
                pass
        return None

    for i, token in enumerate(args):
        raw_token = str(token).strip('"')
        if raw_token == "{python}":
            canonical_cmd.append("{python}")
            continue
        arg = _expand_placeholders(raw_token, subs)
        if i == 0:
            resolved = shutil.which(arg, path=env_path) or arg
            canon = _canonical_interpreter(raw_token, resolved, env_path)
            if canon:
                canonical_cmd.append(canon)
                continue
            arg = resolved
        elif expect_exec and not raw_token.startswith("-"):
            resolved = shutil.which(arg, path=env_path) or arg
            canon = _canonical_interpreter(raw_token, resolved, env_path)
            if canon:
                canonical_cmd.append(canon)
                continue
        is_flag = raw_token.startswith("-")
        if expect_exec and is_flag and raw_token in ("-c", "-m", "/c", "/C"):
            expect_exec = False
        flag_prefix = ""
        check_arg = arg
        if is_flag and "=" in arg:
            flag_prefix, val = arg.split("=", 1)
            check_arg = val.strip('"')
        portable = _portable_path(check_arg) if os.path.isabs(check_arg) else None
        if portable is not None:
            canonical_cmd.append(f"{flag_prefix}={portable}" if flag_prefix else portable)
        else:
            canonical_cmd.append(raw_token)
        if not os.path.isabs(check_arg):
            if expect_exec and not is_flag:
                expect_exec = False
            continue
        key_token = portable or raw_token
        if os.path.isfile(check_arg):
            files[f"{i}:{key_token}"] = provenance.file_digest(check_arg)
            ext = os.path.splitext(check_arg)[1].lower()
            if (expect_exec and not is_flag) or ext in _SCRIPT_EXTS:
                parent = os.path.dirname(os.path.realpath(check_arg))
                if parent not in seen_roots:
                    seen_roots.add(parent)
                    arg_dirs[f"script_dir:{i}:{key_token}"] = _private_digest(parent)
            if expect_exec and not is_flag:
                expect_exec = False
        elif os.path.isdir(check_arg):
            real = os.path.realpath(check_arg)
            if real not in seen_roots:
                seen_roots.add(real)
                arg_dirs[f"dir:{i}:{key_token}"] = _private_digest(check_arg)
            if expect_exec and not is_flag:
                expect_exec = False
    return {"command": canonical_cmd, "scripts": files, "private_roots": sorted(private_map.values()),
            "dependencies": arg_dirs, "environment": provenance.digest(_semantic_external_env())}


def _criteria(task, grader_version=None):
    import provenance
    criteria = {k: v for k, v in task.items()
                if not k.startswith("_") and k not in ("role", "layer", "source", "grader_cmd", "role_note")}
    if task["grader"] == "external_cmd":
        template = task.get("grader_cmd") or os.environ.get("DSHB_EXTERNAL_GRADER")
        criteria["version"] = (grader_version or task.get("grader_version") or
                               os.environ.get("DSHB_EXTERNAL_GRADER_VERSION"))
        criteria.update(_external_inputs(template, task))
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
    implementation = [provenance.file_digest(__file__),
                      provenance.file_digest(os.path.join(os.path.dirname(__file__), "winjob.py"))]
    if task.get("grader") == "repo_python" and "submission_files" in task:
        import handoff
        handoff.project_files(task)  # A broken rubric is a grading error, not a missing answer.
        implementation.append(provenance.file_digest(handoff.__file__))
    return provenance.digest([implementation, _criteria(task, grader_version), rubric])


def _score_task(task, tdir, rdir, grader_version=None, hidden=None, grading_id=None, runner=None):
    """判一题。hidden 不为空时（编程题）：隐藏文件从内存读，tdir 是原始题目目录，磁盘上不再有明文答案视图。"""
    if hidden is None:
        snap = _snapshot_hidden(tdir)
        try:
            grading_id = grading_id or _grading_id(task, snap, grader_version)
        except (OSError, ValueError) as ex:
            return {**result(False, grader_error=f"无法确认判分依赖：{ex}"[:300]), "grading_id": None}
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
    if len(sys.argv) > 3 and sys.argv[1] == "--stdin-grade":
        # 审计 G-F04：非代码题 Docker 判分入口。隐藏真值经 stdin 以 base64 进本进程内存，
        # 容器里挂的 /task 只有公开题面/输入（没有 hidden/、没有 golden），交付物无从软链到真值。
        payload = json.loads(sys.stdin.read() or "{}")
        task_dir, run_dir = sys.argv[2], sys.argv[3]
        hidden = {k: base64.b64decode(v) for k, v in (payload.get("hidden") or {}).items()}
        import external_suite
        task = external_suite.load_task_dir(task_dir)
        out = _score_task(task, task_dir, run_dir, payload.get("grader_version"), hidden=hidden,
                          grading_id=payload.get("grading_id"))
        print(json.dumps(out, ensure_ascii=False))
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
