#!/usr/bin/env python3
"""runs/ 的修复与覆盖统计（调试工具，不是判分的一部分）。

用途：
  1. 每次运行是一行 JSON（jsonl）。进程被杀时最后一行可能写坏 —— 本工具把坏行摘出来
     备份成 *.bad，让文件回到「每行都是合法 JSON」的状态（否则后续统计会整段跳过）。
  2. 打印各臂各遍已完成题数、以及 status 分布，用来判断「是不是跑满了」。

用法：
  python bench/integrity.py --runs runs            # 只看统计
  python bench/integrity.py --runs runs --fix       # 真改文件（先备份 *.bad）
  python bench/integrity.py --runs runs_pre --want 110
"""
import argparse
import contextlib
import time
import collections
import glob
import json
import os
import sys
import threading

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass


_APPEND_LOCK = threading.Lock()


class RunLock:
    """同一个 runs/ 目录同一时刻只允许一个 bench 进程作答：两个窗口同时 stage1 会各跑一遍同一组 (臂,题,遍)，
    重复花钱、记录交错写入（代理端口靠 port_free 自动 +1，不会报错）。锁在 <runs>/_run.lock 上，进程退出自动释放。"""
    def __init__(self, out_dir, name="_run.lock"):
        self.path = os.path.join(out_dir, name); self.fd = None

    def acquire(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        try:
            os.ftruncate(fd, 0); os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, f"{os.getpid()} {time.strftime('%Y-%m-%dT%H:%M:%S')}\n".encode())
        except OSError:
            pass
        self.fd = fd
        return True

    def holder(self):
        try:
            return open(self.path, encoding="utf-8", errors="replace").read().strip()
        except OSError:
            return "?"

    def release(self):
        if self.fd is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(self.fd, 0, os.SEEK_SET)
                msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(self.fd); self.fd = None


@contextlib.contextmanager
def ledger_lock(runs, name="_run.lock"):
    lock = RunLock(runs, name)
    if not lock.acquire():
        raise SystemExit(f"目录 {runs} 正在作答、评分或维护（{name}）。请等进程退出后重试。")
    try:
        yield
    finally:
        lock.release()


@contextlib.contextmanager
def maintenance_lock(runs):
    """修改/冻结多份账本时，先锁作答再锁评分；不等锁，不破坏旧进程的锁文件。"""
    with ledger_lock(runs), ledger_lock(runs, "_grade.lock"):
        yield


def damaged_ledgers(runs):
    """保守检查：损坏行的实验、臂和 tag 均不可知，不能将其当成没答过或没花钱。"""
    for pattern in ("attempts_*.jsonl", "results_*.jsonl", "usage_*.jsonl", "_forgotten.jsonl", "_map.jsonl",
                    "_regrade_failures.jsonl"):
        for fp in sorted(glob.glob(os.path.join(runs, pattern))):
            with open(fp, "rb") as f:
                for n, raw in enumerate(f, 1):
                    if raw.strip() and not isinstance(parse_line(raw), dict):
                        yield f"{os.path.basename(fp)}:{n}"
                        break


def unresolved_runs(runs):
    """有运行登记却没有终态：可能已请求上游，不能按空格处理。旧版无实验号的映射仅供查阅。"""
    pending = {(m["experiment_id"], m.get("arm"), m.get("task_id"), m.get("rep"), m["rid"])
               for m in iter_jsonl(os.path.join(runs, "_map.jsonl")) if m.get("experiment_id") and m.get("rid")}
    if not pending:
        return []
    for pattern in ("attempts_*.jsonl", "results_*.jsonl", "_forgotten.jsonl"):
        for fp in sorted(glob.glob(os.path.join(runs, pattern))):
            for row in iter_jsonl(fp):
                pending.discard(((row.get("experiment") or {}).get("id"), row.get("arm"),
                                 row.get("task_id"), row.get("rep"), row.get("rid")))
            if not pending:
                return []
    return sorted(str(key[-1]) for key in pending)


def require_intact(runs, *, regrade=False):
    bad = list(damaged_ledgers(runs))
    if regrade:
        # 显式离线重评可抢救仍可读的结果，原始坏行保留；不能凭此恢复正式续跑或报告。
        results = [line for line in bad if line.startswith("results_")]
        if results:
            print("注意：仅重评可读取的记录，以下结果文件有损坏行，原样保留；报告或续跑前必须修复："
                  + "、".join(results[:6]), file=sys.stderr)
            bad = [line for line in bad if not line.startswith("results_")]
    if bad:
        raise SystemExit("账本存在损坏行，先备份并核查，避免重抽或漏账：" + "、".join(bad[:6])
                         + f'。运行 python bench/integrity.py --runs "{runs}"')
    lost = unresolved_runs(runs)
    if lost:
        raise SystemExit(f"有 {len(lost)} 份运行登记缺失终态（rid：{'、'.join(lost[:6])}），可能已产生费用。"
                         "请核查 _map.jsonl、_logs 和用量，从备份恢复账本；无法核实时使用独立副本。")


def parse_line(raw):
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        return None


def iter_jsonl_raw(path):
    """逐行读 jsonl（审计 R-06）：二进制读、每行严格按 utf-8 解码，解析失败给 None，不抛异常。

    产出 (原始行字节（不含换行）, 解析出的对象或 None)。最后一行被截断在多字节字符中间时，
    文本模式 open() 迭代会直接抛 UnicodeDecodeError，把续跑与对账整个带崩；这里只把那一行当坏行。"""
    try:
        f = open(path, "rb")
    except FileNotFoundError:
        return
    with f:
        for raw in f:
            line = raw.rstrip(b"\r\n")
            if not line.strip():
                continue
            yield line, parse_line(line)


def iter_jsonl(path):
    """只产出能解析成 dict 的行；坏行、截断行、非对象行一律跳过。"""
    for _, obj in iter_jsonl_raw(path):
        if isinstance(obj, dict):
            yield obj


def _ends_with_newline(fd):
    size = os.lseek(fd, 0, os.SEEK_END)
    if size == 0:
        return True
    os.lseek(fd, size - 1, os.SEEK_SET)
    return os.read(fd, 1) == b"\n"


def append_jsonl(path, rec, ensure_ascii=False, fsync=True):
    """追加一行 JSON（审计 R-06）：文件末尾不是换行（上次写到一半被杀）就先补一个换行，
    再用一次 os.write 写完整行，最后 fsync。避免新记录粘在坏行后面一起丢掉。"""
    data = (json.dumps(rec, ensure_ascii=ensure_ascii) + "\n").encode("utf-8")
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
    with _APPEND_LOCK:
        fd = os.open(path, flags, 0o644)
        try:
            if not _ends_with_newline(fd):
                data = b"\n" + data
            if os.write(fd, data) != len(data):
                raise OSError(f"写入不完整：{path}")
            if fsync:
                try:
                    os.fsync(fd)
                except OSError:
                    pass
        finally:
            os.close(fd)


def rewrite_jsonl(path, raw_lines):
    """原子重写（先写 tmp 再 os.replace）；raw_lines 是不带换行的字节行。"""
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        for line in raw_lines:
            f.write(line + b"\n")
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    os.replace(tmp, path)


def broken_lines(path):
    """返回 (保留的行, 坏行字节)。坏行 = 不是合法 UTF-8 JSON 对象的行。"""
    raw = open(path, "rb").read()
    if not raw:
        return [], b""
    keep, bad = [], b""
    for line in raw.split(b"\n"):
        if not line.strip():
            continue
        if isinstance(parse_line(line), dict):
            keep.append(line)
        else:
            bad += line + b"\n"
    return keep, bad


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", default="runs", help="runs 目录（默认 runs）")
    ap.add_argument("--fix", action="store_true", help="真改文件：丢掉坏行，坏行备份到 <file>.bad")
    ap.add_argument("--want", type=int, default=0, help="每个已观察到的臂×遍期望的作答行数（仅粗查，不替代阶段对账）")
    a = ap.parse_args()

    runs = os.path.abspath(a.runs)
    if not os.path.isdir(runs):
        print("找不到 runs 目录：" + runs)
        return 2

    if a.fix:
        with maintenance_lock(runs):
            return inspect_ledgers(runs, a)
    return inspect_ledgers(runs, a)


def inspect_ledgers(runs, a):
    fixed = []
    for fp in sorted(glob.glob(os.path.join(runs, "*.jsonl"))):
        keep, bad = broken_lines(fp)
        if not bad:
            continue
        fixed.append((os.path.basename(fp), len(bad.splitlines()), len(keep)))
        if a.fix:
            # 必须先持久化证据，备份失败时原件保持不动。
            with open(fp + ".bad", "ab") as f:
                f.write(bad)
                f.flush()
                os.fsync(f.fileno())
            rewrite_jsonl(fp, keep)

    print("坏行检查（%s）：%s" % (runs, "已修" if a.fix else "只报告，加 --fix 才改"))
    if fixed:
        for name, nb, nk in fixed:
            print("  %-28s 丢弃 %d 行，保留 %d 行" % (name, nb, nk))
    else:
        print("  无（所有 jsonl 每行都是合法 JSON）")

    cnt = collections.defaultdict(collections.Counter)
    st = collections.Counter()
    total = 0
    for fp in sorted(glob.glob(os.path.join(runs, "attempts_*.jsonl"))):
        for r in iter_jsonl(fp):
            total += 1
            cnt[r.get("arm", "?")][r.get("rep", 0)] += 1
            st[str(r.get("status"))] += 1
    print("")
    print("attempts 行数：%d" % total)
    if cnt:
        print("各臂各遍已完成题数%s：" % ("（期望 %d）" % a.want if a.want else ""))
        for arm in sorted(cnt):
            cells = " ".join("r%s=%d" % (rep, cnt[arm][rep]) for rep in sorted(cnt[arm]))
            print("  %-4s %s" % (arm, cells))
    print("status：" + json.dumps(dict(st), ensure_ascii=False, sort_keys=True))

    if a.want and cnt:
        short = [(arm, rep, n) for arm, reps in cnt.items() for rep, n in reps.items() if n < a.want]
        if short:
            print("")
            print("没跑满：")
            for arm, rep, n in sorted(short):
                print("  %-4s r%s 只有 %d/%d" % (arm, rep, n, a.want))
            return 1
    lost = unresolved_runs(runs)
    if lost:
        print(f"缺失终态 {len(lost)} 份，请核查原件、用量与备份，不能靠 --fix 恢复：{lost[:10]}")
    return int(bool(lost) or (bool(fixed) and not a.fix))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except OSError as ex:
        sys.exit(f"账本操作失败，停止处理：{ex}")
