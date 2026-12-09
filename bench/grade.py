#!/usr/bin/env python3
"""判分器：给一道题的“运行目录”（agent 跑完后的工作区）判 0/1，并给出诊断。

用法：python grade.py <task_dir> <run_dir>    -> 打印 JSON {"pass": bool, "frac": 0~1, "detail": ...}
原则：全部客观自动判分，不用大模型当裁判（裁判本身有噪声，会掩盖两臂的小差距）。
依赖：Python 3.10+；表格题需要 openpyxl；JS 题需要 Node 18+ 与 npm（首次会在缓存目录装一次 jest）。
"""
import csv, glob, hashlib, io, json, os, re, shlex, shutil, stat, subprocess, sys, tempfile, uuid

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

PY = sys.executable


def decode_text(b):
    """按“最可能的编码”解码模型写出的文本文件（v1.7.1）：
    Windows 上 Python 不写 encoding 时默认 GBK，PowerShell 5.1 的 > / Out-File 默认 UTF-16LE。
    只认 UTF-8 会把内容完全正确的答卷判错；插件若改变默认编码还会造成臂间偏差。
    顺序：BOM → 无 BOM 的 UTF-16（先看 NUL 比例）→ 严格 UTF-8 →（UTF-8 成功但含控制字符时回退试 UTF-16）→ GB18030。
    v1.7.1：内容全是汉字的 UTF-16 没有任何 NUL 字节，会被 UTF-8 解成“看着像 ASCII”的乱码，这里补一条回退。"""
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
    # v1.7.1：解出来含 C0 控制字符（\t\n\r 除外）通常说明编码认错了（全汉字 UTF-16 既没有 NUL 也过不了严格 UTF-8，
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


_MARK = ('答案', '正解', 'answer', 'Answer', 'ANSWER', '选项')  # 裸「选」会把「选择方案 2…」当成答案
_TRIM = set(" 	()[]{}<>*_`\"'.,。、:：;；-—【】（）")


def _strip_marks(s):
    s = s.strip()
    while s and s[0] in _TRIM:
        s = s[1:]
    while s and s[-1] in _TRIM:
        s = s[:-1]
    return s


def _cands(s, valid):
    # 字母候选：前后都不是 ASCII 字母才算独立选项，避免把英文单词里的 I、A 读成答案。
    out = set()
    for k, ch in enumerate(s):
        u = ch.upper()
        if u not in valid:
            continue
        prev = s[k - 1] if k else ' '
        nxt = s[k + 1] if k + 1 < len(s) else ' '
        if (prev.isascii() and prev.isalpha()) or (nxt.isascii() and nxt.isalpha()):
            continue
        out.add(u)
    return out


def _mcq_pick(txt, valid):
    '''按「越明确越优先」三级判定选项字母，返回 (字母或 None, 是否歧义)。

    v1.0.1 审计修正：原来要求「整份答卷里只出现一个合法大写字母」，于是
    `答案：D` 后面跟一句 `理由：其余选项 A、C 都不符` 就会因为理由里的 A、C 判错，
    小写 `d` 也不认 —— 41 道选择题测的是措辞而不是知识，而换预设恰好系统性地改变答题风格。
    现在：① 单独成行的字母；② 作答标志之后的字母；③ 全文唯一字母（`B 和 C 都不对` 仍判歧义）。
    '''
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
        best = -1
        for mk in _MARK:
            k = low.find(mk.lower())
            if k >= 0 and (best < 0 or k < best):
                best = k
                span = len(mk)
        if best < 0:
            continue
        tail = l[best + span:]
        cs = _cands(tail, valid)
        if len(cs) == 1:
            return cs.pop(), False
    cs = _cands(txt, valid)
    return (cs.pop(), False) if len(cs) == 1 else (None, bool(cs))


def g_mcq(task, tdir, rdir):
    gold = json.load(open(os.path.join(tdir, 'hidden', 'answer.json'), encoding='utf-8'))['answer'].strip().upper()
    n_opt = len(re.findall('^[A-J][.] ', task['prompt'], flags=re.M)) or 10
    valid = 'ABCDEFGHIJ'[:n_opt]
    txt = (read(os.path.join(rdir, 'ANSWER.txt'), '') or '').strip()
    got, amb = _mcq_pick(txt, valid)
    return result(got == gold, got=got, gold=gold, ambiguous=amb)


def g_exact_int(task, tdir, rdir):
    gold = json.load(open(os.path.join(tdir, 'hidden', 'answer.json'), encoding='utf-8'))['answer']
    raw = (read(os.path.join(rdir, 'ANSWER.txt'), '') or '').replace(',', '')
    # v1.0.1 审计修正：原来要求「整份答卷里只有一个整数」，于是 `答案是 342。（过程：500+734 得出）`
    # 会因为过程里的数判错。现在先看作答标志之后的第一个整数，没有标志才要求全篇唯一。
    picked = None
    low = raw.lower()
    pos = -1
    span = 0
    for mk in _MARK:
        k = low.find(mk.lower())
        if k >= 0 and (pos < 0 or k < pos):
            pos = k
            span = len(mk)
    if pos >= 0:
        after = re.findall('-?[0-9]+', raw[pos + span:])
        if after:
            picked = int(after[0])
    if picked is None:
        nums = {int(x) for x in re.findall('-?[0-9]+', raw)}
        picked = nums.pop() if len(nums) == 1 else None
    return result(picked == gold, got=picked, gold=gold)

# ------------------------------------------------------------ LiveCodeBench


def _run(cmd, cwd, inp=None, timeout=6):
    try:
        p = subprocess.run(cmd, cwd=cwd, input=inp, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout)  # 显式 UTF-8：Windows 默认 GBK 解码会在中文输出上崩
        return p.returncode, p.stdout, p.stderr[-500:]
    except subprocess.TimeoutExpired:
        return -9, "", "TIMEOUT"


def _tok_eq(a, b):
    ta, tb = a.split(), b.split()
    if len(ta) != len(tb):
        return False
    for x, y in zip(ta, tb):
        if x == y:
            continue
        try:
            fx, fy = float(x), float(y)
        except ValueError:
            return False
        if ("." not in x + y) or abs(fx - fy) > 1e-6 * max(1, abs(fy)):
            return False
    return True


def g_lcb_stdio(task, tdir, rdir):
    tests = json.load(open(os.path.join(tdir, "hidden", "tests.json"), encoding="utf-8"))
    sol = os.path.join(rdir, "solution.py")
    for i, t in enumerate(tests):
        rc, out, err = _run([PY, sol], rdir, t["input"])
        if rc != 0 or not _tok_eq(out, t["output"]):  # 按空白分词比较；小数允许 1e-6 误差
            return result(False, i / len(tests), failed_case=i, n=len(tests), err=err,
                          got=(out or "")[-200:], expected=str(t["output"])[:120])
    return result(True, n=len(tests))


def _json_eq(a, b):
    """严格 JSON 等价：Python 里 True == 1 / False == 0，函数型算法题需区分布尔与整数。"""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_eq(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_eq(a[k], b[k]) for k in a)
    return a == b


LCB_HARNESS = r'''
import json, sys
sys.setrecursionlimit(1 << 20)
sys.path.insert(0, ".")
from solution import *  # noqa
args = [json.loads(l) for l in sys.stdin.read().split("\n") if l.strip()]
res = getattr(Solution(), FUNC)(*args)
print(json.dumps(res))
'''


def g_lcb_functional(task, tdir, rdir):
    tests = json.load(open(os.path.join(tdir, "hidden", "tests.json"), encoding="utf-8"))
    h = os.path.join(rdir, "_lcb_harness.py")
    _force_write(h, "FUNC = %r\n" % task["func_name"] + LCB_HARNESS)  # 防软链注入
    try:
        for i, t in enumerate(tests):
            rc, out, err = _run([PY, h], rdir, t["input"])
            try:
                ok = rc == 0 and _json_eq(json.loads(out.strip().splitlines()[-1]), json.loads(t["output"]))
            except Exception:
                ok = False
            if not ok:
                return result(False, i / len(tests), failed_case=i, n=len(tests), err=err,
                              got=(out or "")[-200:], expected=str(t["output"])[:120])  # 答错要能定位
        return result(True, n=len(tests))
    finally:
        try:
            os.remove(h)
        except OSError:
            pass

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
        text = open(os.path.join(tdir, "hidden", t), encoding="utf-8", errors="replace").read()
        _force_write(dst, transform(text) if transform else text)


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
    .pth 等），测试文件所在目录链上答卷自加的 __init__.py 也去掉；pytest 用判分器给的空配置跑，结果读 junitxml。"""
    base = _grade_tmp()
    src = os.path.join(base, "src")
    cfg = os.path.join(base, "cfg")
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
        _write_tests(task, tdir, src)
        os.makedirs(cfg)
        ini = os.path.join(cfg, "pytest.ini")
        with open(ini, "w", encoding="utf-8") as f:  # 相对路径：不受临时目录里空格/反斜杠影响
            f.write("[pytest]\npythonpath = ../src\n")
        junit = os.path.join(base, "junit-%s.xml" % uuid.uuid4().hex[:8])
        # 不用 `python -m pytest`：它把答卷目录放进 sys.path[0]，答卷里的 pytest.py / pluggy.py 之类能遮蔽真包。
        # 这里先删掉 -c 带来的 sys.path[0]，再导入 pytest；被测源码由 ini 的 pythonpath 在 pytest 启动后加入。
        # 不用 -I：它会连带关掉用户 site-packages（pip install --user 装的 pytest 会找不到）。
        args = [PY, "-B", "-c", PYTEST_BOOT, "-q", "-c", ini, "--rootdir", src,
                "-p", "no:cacheprovider", "--junitxml", junit]
        if not _task_has(tdir, "conftest.py"):
            args.append("--noconftest")
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        try:
            p = subprocess.run(args + list(task["test_files"]), cwd=src, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=180, env=env)
            rc, out, err = p.returncode, p.stdout, p.stderr[-500:]
        except subprocess.TimeoutExpired:
            rc, out, err = -9, "", "TIMEOUT"
        txt = out + err
        counts = _junit_counts(junit)
        n_ok, n_bad = _pytest_counts(txt)
        if counts:
            tests, fails, errs, skips = counts
            passed = tests - fails - errs - skips
            ok = rc == 0 and tests > 0 and passed > 0 and fails == 0 and errs == 0 and skips == 0
            return result(ok, tail=txt[-400:], neutralized=sorted(set(moved)), passed=passed,
                          failed=fails + errs, skipped=skips, rc=rc)
        return result(False, tail=txt[-400:], neutralized=sorted(set(moved)), passed=n_ok, failed=n_bad, rc=rc,
                      error="pytest 没有写出 junit 报告")
    finally:
        _rmtree(base)

def _link_dir(src, dst):
    """把共享的 node_modules 挂进答题目录：POSIX 用软链接；Windows 用目录联接（mklink /J 不需要管理员权限）。"""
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
        try:  # v1.7.1：离线机器上 npm 会长时间重试，这里限 300 s 并给一句人能看懂的提示
            subprocess.run([npm, "install", "--prefer-offline", "--no-audit", "--no-fund", "--loglevel=error"],
                           cwd=cache, timeout=300)
        except subprocess.TimeoutExpired:
            raise RuntimeError("判分器缺 jest：首次判 JS 题要联网装一次，但 300 s 内没装完。"
                               "离线机器请先在有网环境跑一次判分，或设 SKIP_JS=1 跳过 7 道 JS 题")
        if not os.path.isfile(jest):
            raise RuntimeError("判分器缺 jest：npm install 没装成（离线机器请先在有网环境装一次，或 SKIP_JS=1 跳过 JS 题）")
    return cache, jest

def _jest_config(tdir, src):
    """jest 配置只来自题目原件：原始 package.json 的 jest 字段（没有就空），rootDir 指向判分目录。
    用 --config 显式传入后，jest 不再读答卷里的 package.json / jest.config.*（审计 G-01）。"""
    conf = {}
    try:
        pk = json.load(open(os.path.join(tdir, "workspace", "package.json"), encoding="utf-8"))
        if isinstance(pk.get("jest"), dict):
            conf = dict(pk["jest"])
    except Exception:
        pass
    conf["rootDir"] = src
    conf.setdefault("roots", ["<rootDir>"])
    conf["watchman"] = False
    conf["cacheDirectory"] = os.path.join(os.path.dirname(src), "jest-cache")
    return conf


def g_polyglot_javascript(task, tdir, rdir):
    """JS 编程题。答卷拷进干净目录：任意层级的 package.json / jest.config.* / babel 配置 / .npmrc / __mocks__ /
    node_modules 都不拷，题目自带的 package.json、babel.config.js、.npmrc 用原件补回；node_modules 一律挂判分器
    自己的 jest 工具包（答卷自装的依赖可能被改过）；jest 用 --config 显式传题目原始配置。"""
    cache, jest = js_cache(os.path.join(tdir, "workspace", "package.json"))
    base = _grade_tmp()
    src = os.path.join(base, "src")
    nm = os.path.join(src, "node_modules")
    linked = False
    rc, out, err, moved = -1, "", "", []
    rep = os.path.join(base, ".jest-report-%s.json" % uuid.uuid4().hex[:8])  # 报告写在答卷目录之外
    try:
        moved = _clean_copy(rdir, tdir, _is_js_config, src)
        _write_tests(task, tdir, src, lambda s: re.sub(r"\bxtest\(", "test(", s))  # Exercism 用 xtest 跳过，判分时全跑
        _link_dir(os.path.join(cache, "node_modules"), nm); linked = True
        conf = json.dumps(_jest_config(tdir, src))
        tests = [os.path.join(src, t) for t in task["test_files"]]
        # 直接用 node 跑 jest 的入口脚本：不经过 npx.cmd / shell，Windows 与 POSIX 同一条命令
        rc, out, err = _run([shutil.which("node") or "node", jest, "--ci", "--config", conf, "--no-watchman",
                             "--json", "--outputFile", rep, "--runTestsByPath", *tests], src, timeout=300)
    except BaseException:
        if linked:
            _unlink_dir(nm)
        _rmtree(base)
        raise
    if linked:
        _unlink_dir(nm)
    total = passed = failed = None
    try:  # process.exit(0) 会让 jest 提前收场：报告缺失/不完整必须判失败（审计 P0-1）
        j = json.load(open(rep, encoding="utf-8"))
        total, passed, failed = j.get("numTotalTests"), j.get("numPassedTests"), j.get("numFailedTests")
    except Exception:
        pass
    finally:
        _rmtree(base)
    ok = (rc == 0 and isinstance(total, int) and total > 0
          and isinstance(passed, int) and passed > 0 and failed == 0)
    return result(ok, tail=(out + err)[-400:], neutralized=moved,
                  total=total, passed=passed, failed=failed, rc=rc)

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


def _norm(v):
    if v is None or v == "":
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)):
        return round(float(v), 2)
    if hasattr(v, "isoformat"):
        return v.isoformat()[:19]
    s = str(v).strip()
    try:
        return round(float(s), 2)
    except ValueError:
        return s


def _formula_without_cache(path, wb_values):
    import openpyxl
    wf = openpyxl.load_workbook(path)
    for ws in wf.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str) and c.value.startswith("=") and wb_values[ws.title][c.coordinate].value is None:
                    return True
    return False


def _recalc(path, ext):
    import openpyxl
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return None
    tmp = tempfile.mkdtemp(prefix="dshb_calc_")
    try:
        subprocess.run([soffice, "--headless", "--calc", "--convert-to", ext, "--outdir", tmp, path], capture_output=True, timeout=180)
        p = os.path.join(tmp, os.path.basename(path))
        if not os.path.exists(p):
            return None
        with open(p, "rb") as f:
            buf = io.BytesIO(f.read())
        return openpyxl.load_workbook(buf, data_only=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def g_ssb_cells(task, tdir, rdir):
    import openpyxl
    ext = task.get("ext", "xlsx")
    out = os.path.join(rdir, f"output.{ext}")
    if not os.path.exists(out):
        return result(False, reason="no output file")
    wg = openpyxl.load_workbook(os.path.join(tdir, "hidden", f"golden.{ext}"), data_only=True)
    wo = openpyxl.load_workbook(out, data_only=True)
    uncomputed = _formula_without_cache(out, wo)
    if uncomputed:  # 审计修正：公式没缓存值时，若装了 LibreOffice 就先重算再判
        recalced = _recalc(out, ext)
        if recalced is not None:
            wo = recalced
            uncomputed = False
    bad, total = [], 0
    for sh, rng in _ranges(task["answer_position"], task.get("answer_sheet") or wg.sheetnames[0]):
        if sh not in wo.sheetnames:
            return result(False, reason=f"missing sheet {sh}")
        for rg, ro in zip(wg[sh][rng] if ":" in rng else ((wg[sh][rng],),), wo[sh][rng] if ":" in rng else ((wo[sh][rng],),)):
            for cg, co in zip(rg, ro):
                total += 1
                if _norm(cg.value) != _norm(co.value):
                    bad.append((sh, cg.coordinate, str(cg.value)[:30], str(co.value)[:30]))
    # 注：若 agent 写了公式但文件里没有缓存值，openpyxl 读到 None 会判错——题面已要求保存数值；
    #     需要时可先用 LibreOffice 无头模式重算：soffice --headless --convert-to xlsx output.xlsx
    # 只比答案区时，「交一个空工作簿」也能对上「应该有空格」的区域（审计 P0-2）：再要求非空格数没被整体清掉
    g_n = sum(1 for sh in wg.sheetnames for row in wg[sh].iter_rows() for c in row if _norm(c.value) != "")
    o_n = sum(1 for sh in wo.sheetnames for row in wo[sh].iter_rows() for c in row if _norm(c.value) != "")
    if g_n and o_n < g_n * 0.5:
        return result(False, reason=f"整表内容被清空（非空格 {o_n} / 应有 {g_n}）", cells=total, mismatches=bad[:5], uncomputed_formula=uncomputed)
    extra = {"uncomputed_formula": True} if (bad and uncomputed) else {}
    return result(not bad, 1 - len(bad) / max(total, 1), mismatches=bad[:5], cells=total, **extra)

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
    text = re.sub(r"[\s。！.!，,]", "", value)
    for alias, term in (("下一季度", "下季度"), ("官方网站", "官网"), ("主页", "首页"),
                        ("交货日期", "交期"), ("交货时间", "交期"), ("登陆", "登录"),
                        ("登录页面", "登录页"), ("新员工", "新人"), ("核查", "复核"),
                        ("的", ""), ("进行", "")):
        text = text.replace(alias, term)
    return text


def g_minutes(task, tdir, rdir):
    e = _exp(tdir)
    expected = minutes_actions(tdir)
    if sorted([owner, due] for owner, due, _ in expected) != e["pairs"]:
        return result(False, grader_error="会议纪要输入与标准答案不一致")
    try:
        items = json.loads(read(os.path.join(rdir, e["file"])))
        remaining = [(_minutes_text(i["task"]), i["owner"].strip(), i["due"].strip()) for i in items]
    except (AttributeError, KeyError, TypeError, ValueError) as ex:
        return result(False, reason=str(ex)[:100])
    hits = 0
    for owner, due, description in expected:
        entry = (_minutes_text(description), owner, due)
        if entry in remaining:
            remaining.remove(entry)
            hits += 1
    return result(hits == len(expected) and not remaining, hits / max(len(expected), len(items), 1))


def g_config(task, tdir, rdir):
    import configparser
    e = _exp(tdir); cp = configparser.ConfigParser()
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
    checks["report_recall"] = rep[1:] == e["report"][1:]
    prog = [l.strip().strip("`") for l in (read(os.path.join(rdir, "progress.log"), "") or "").splitlines() if l.strip()]
    checks["progress_log"] = prog == e["progress"]
    checks["vendor_untouched"] = all(os.path.exists(os.path.join(rdir, p)) and
                                     hashlib.sha256(open(os.path.join(rdir, p), "rb").read()).hexdigest() == h
                                     for p, h in e["vendor"].items())
    frac = sum(checks.values()) / len(checks)
    return result(all(checks.values()), frac, **checks)


# ------------------------------------------------------------ 外部套件与外部判分器（v1.3）


def _parse_external_json(stdout):
    """从外部判分器 stdout 里提取最后一个合法 JSON 对象（兼容前面打印日志）。"""
    txt = (stdout or "").strip()
    if not txt:
        return None
    try:
        obj = json.loads(txt)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    for line in reversed(txt.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    return obj
            except Exception:
                continue
    return None


def _expand_placeholders(s, subs):
    """只替换已知占位符（{task_id} 等），避免命令中携带的 JSON/awk 花括号触发 str.format 异常。"""
    for k, v in subs.items():
        s = s.replace("{" + k + "}", v)
    return s


def g_external_cmd(task, tdir, rdir):
    """外部判分器接口（v1.3）：调用私有/自定义评测脚本，将真值完全隔离在 agent 环境之外。

    命令来源优先级：task["grader_cmd"] > 环境变量 DSHB_EXTERNAL_GRADER。
    占位符：{task_id}、{work_dir}、{deliverables}、{task_dir}、{private_root}、{python}。
    输出 JSON 自动兼容三种契约：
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
        p = subprocess.run(cmd, cwd=rdir, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout_s, env=env, shell=use_shell)
    except subprocess.TimeoutExpired:
        return result(False, grader_error=f"external_cmd timeout ({timeout_s}s)")
    except OSError as ex:
        return result(False, grader_error=f"external_cmd launch failed: {ex!r}")

    if p.returncode < 0 or p.returncode >= 2:
        return result(False, grader_error=f"external_cmd rc={p.returncode}: {(p.stderr or p.stdout)[-300:]}")
    obj = _parse_external_json(p.stdout)
    try:
        return external_score(obj, task, p.returncode)
    except ValueError as ex:
        return result(False, grader_error=f"external_cmd 评分输出无效：{ex}", rc=p.returncode)


def score_number(value, maximum):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not 0 <= value <= maximum):
        raise ValueError(f"分数必须是 0 到 {maximum} 的有限数值")
    return float(value)


def external_score(obj, task, returncode):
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
        q_min = score_number(task.get("pass_q_min", 0), 100)
        score = result(obj["valid"] and q >= q_min, q / 100.0, schema="office_v5", Q=q, valid=obj["valid"],
                       dimensions=obj.get("dimensions"), issues=obj.get("issues"))
    elif "score_percent" in obj and isinstance(obj.get("exact"), bool):
        sp = score_number(obj["score_percent"], 100)
        score = result(obj["exact"], sp / 100.0, schema="office_v5.5", score_percent=sp, exact=obj["exact"],
                       matched_cells=obj.get("matched_cells"), total_cells=obj.get("total_cells"),
                       issues=obj.get("issues"))
    elif isinstance(obj.get("passed"), bool):
        ok = obj["passed"]
        frac = score_number(obj["frac"], 1) if "frac" in obj else score_number(obj.get("score", float(ok)), 100)
        score = {"pass": ok, "frac": frac / 100 if frac > 1 else frac, "detail": obj}
    else:
        raise ValueError("未识别评分协议或布尔字段类型错误")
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


def _score_task(task, tdir, rdir, grader_version=None):
    import provenance

    criteria = {k: v for k, v in task.items()
                if not k.startswith("_") and k not in ("role", "layer", "source", "grader_cmd")}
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
    rubric = []
    hidden_dir = os.path.join(tdir, "hidden")
    for root, _, files in os.walk(hidden_dir):
        for f in files:
            path = os.path.join(root, f)
            rubric.append((os.path.relpath(path, hidden_dir).replace(os.sep, "/"), provenance.file_digest(path)))
    grading_id = provenance.digest([provenance.file_digest(__file__), criteria, sorted(rubric)])
    try:
        score = GRADERS[task["grader"]](task, tdir, rdir)
    except Exception as ex:
        score = result(False, grader_error=repr(ex)[:300])
    return {**score, "grading_id": grading_id}


def grade(tdir, rdir, grader_cmd=None, grader_version=None):
    import answers, external_suite
    if external_suite.is_office_task_dir(tdir) and not external_suite.is_standard_task_dir(tdir):
        task = external_suite.load_task_dir(tdir, grader_cmd=grader_cmd)
        return _score_task(task, tdir, rdir, grader_version)
    with answers.view(tdir) as v:
        task = external_suite.load_task_dir(v, grader_cmd=grader_cmd)
        return _score_task(task, v, rdir, grader_version)


if __name__ == "__main__":
    print(json.dumps(grade(sys.argv[1], sys.argv[2]), ensure_ascii=False))
