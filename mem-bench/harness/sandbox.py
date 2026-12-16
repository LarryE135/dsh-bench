"""Isolated subprocess sandbox with hard process-tree timeout, bounded streaming output and optional memory limits (MB-022)."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple


@dataclass(frozen=True)
class SandboxResult:
    ok: bool
    returncode: int
    stdout: str
    stderr: str
    elapsed_ms: float
    timed_out: bool
    # MH-F5: output is kept to the first max_output_bytes per stream; the rest is drained and disclosed.
    stdout_truncated: bool = False
    stderr_truncated: bool = False


def _make_preexec(max_mem_mb: Optional[int]):
    def _setup() -> None:
        if max_mem_mb is not None and max_mem_mb > 0:
            try:
                import resource
                limit_bytes = int(max_mem_mb) * 1024 * 1024
                resource.setrlimit(resource.RLIMIT_AS, (limit_bytes, limit_bytes))
            except Exception:
                pass
    return _setup


class _BoundedReader(threading.Thread):
    """Drain one pipe continuously, keeping only the first ``limit`` bytes (MH-F5).

    The child never blocks on a full pipe and the parent never buffers more than ``limit`` bytes
    per stream, no matter how much output the candidate produces.
    """

    def __init__(self, stream, limit: int) -> None:
        super().__init__(daemon=True)
        self._stream = stream
        self._limit = max(0, int(limit))
        self.kept = bytearray()
        self.total = 0
        self.truncated = False
        self.error: Optional[str] = None

    def run(self) -> None:
        stream = self._stream
        if stream is None:
            return
        read = getattr(stream, "read1", None) or stream.read
        try:
            while True:
                chunk = read(65536)
                if not chunk:
                    break
                self.total += len(chunk)
                room = self._limit - len(self.kept)
                if room > 0:
                    self.kept.extend(chunk[:room])
                    if len(chunk) > room:
                        self.truncated = True
                else:
                    self.truncated = True
        except (OSError, ValueError) as exc:  # pipe closed under us during cleanup
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            try:
                stream.close()
            except Exception:
                pass


# ---- POSIX descendant tracking (MH-F4) -------------------------------------------------------
# A descendant that calls setsid()/start_new_session=True leaves the child's process group, so killpg()
# alone cannot reach it, and a daemonising child leaves its descendants behind when it exits normally.
# On Linux we mark the *harness* process as a child subreaper for the duration of the call: every
# orphaned descendant (including setsid() escapees) is re-parented to us instead of PID 1, so a /proc
# scan of our new direct children + the child's own tree finds every survivor to terminate and reap.
_PR_SET_CHILD_SUBREAPER = 36
_subreaper_lock = threading.Lock()
_subreaper_state = {"depth": 0, "enabled": False}


def _prctl_subreaper(enabled: bool) -> bool:
    if not sys.platform.startswith("linux"):
        return False
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        return libc.prctl(_PR_SET_CHILD_SUBREAPER, 1 if enabled else 0, 0, 0, 0) == 0
    except Exception:
        return False


def _enter_subreaper() -> bool:
    if not sys.platform.startswith("linux"):
        return False
    with _subreaper_lock:
        if _subreaper_state["depth"] == 0:
            _subreaper_state["enabled"] = _prctl_subreaper(True)
        _subreaper_state["depth"] += 1
        return bool(_subreaper_state["enabled"])


def _leave_subreaper() -> None:
    if not sys.platform.startswith("linux"):
        return
    with _subreaper_lock:
        if _subreaper_state["depth"] <= 0:
            return
        _subreaper_state["depth"] -= 1
        if _subreaper_state["depth"] == 0 and _subreaper_state["enabled"]:
            _prctl_subreaper(False)
            _subreaper_state["enabled"] = False


def _proc_table() -> Dict[int, Tuple[int, str]]:
    """pid -> (ppid, state) from /proc (Linux). Empty mapping when /proc is unavailable."""
    table: Dict[int, Tuple[int, str]] = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return table
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as fh:
                data = fh.read()
            rest = data.rsplit(b")", 1)[1].split()
            table[int(name)] = (int(rest[1]), rest[0].decode("ascii", "replace"))
        except Exception:
            continue
    return table


def _direct_children(ppid: int) -> Set[int]:
    return {pid for pid, (parent, _state) in _proc_table().items() if parent == ppid}


def _owned_pids(root_pid: int, harness_pid: int, baseline: Set[int]) -> Tuple[Set[int], Dict[int, Tuple[int, str]]]:
    table = _proc_table()
    children: Dict[int, List[int]] = {}
    for pid, (ppid, _state) in table.items():
        children.setdefault(ppid, []).append(pid)
    owned: Set[int] = set()
    stack: List[int] = [root_pid]
    # New direct children of the harness are orphans re-parented to us as subreaper (or the root's
    # siblings from a previous invocation): every one that was not alive before Popen belongs to us.
    for pid, (ppid, _state) in table.items():
        if ppid == harness_pid and pid != root_pid and pid not in baseline and pid != harness_pid:
            stack.append(pid)
    while stack:
        pid = stack.pop()
        if pid in owned or pid <= 0:
            continue
        owned.add(pid)
        stack.extend(children.get(pid, []))
    return owned, table


def _cleanup_posix_tree(root_pid: int, harness_pid: int, baseline: Set[int], pgid: Optional[int],
                        deadline_s: float = 2.0) -> None:
    """SIGKILL every descendant of this invocation (incl. setsid escapees) and reap the ones re-parented to us."""
    deadline = time.monotonic() + deadline_s
    protected = {harness_pid, os.getpid(), os.getppid(), _proc_table().get(os.getpid(), (0, ""))[0]}
    while True:
        owned, table = _owned_pids(root_pid, harness_pid, baseline)
        owned.discard(harness_pid)
        if pgid is not None:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except OSError:
                pass
        alive: List[int] = []
        for pid in owned:
            if pid in protected:
                continue
            info = table.get(pid)
            if info is None or info[1] == "Z":
                continue
            alive.append(pid)
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        # Reap descendants re-parented to the harness (subreaper); the root pid stays owned by Popen.wait().
        for pid, (ppid, _state) in table.items():
            if ppid == harness_pid and pid != harness_pid and pid != root_pid and pid not in baseline:
                try:
                    os.waitpid(pid, os.WNOHANG)
                except (ChildProcessError, OSError):
                    pass
        if not alive or time.monotonic() >= deadline:
            return
        time.sleep(0.02)


def run_isolated_subprocess(
    cmd: List[str],
    timeout_s: float = 30.0,
    cwd: Optional[str] = None,
    env_overrides: Optional[Dict[str, str]] = None,
    max_output_bytes: int = 65536,
    max_mem_mb: Optional[int] = None,
    base_env: Optional[Dict[str, str]] = None,
) -> SandboxResult:
    """Run command with a hard timeout that terminates its whole process tree.

    * Windows: the command runs inside a Job Object (KILL_ON_JOB_CLOSE); closing it on timeout *and* on
      normal completion kills every remaining descendant.
    * POSIX/Linux: the child gets its own session/process group, the harness becomes a child subreaper for
      the duration of the call, and every descendant (including setsid() escapees and daemons left behind
      by a normally-exiting parent) is SIGKILLed and reaped before returning.
    * Output is streamed by bounded reader threads: only the first ``max_output_bytes`` of each stream are
      retained (the rest is drained and discarded), so a child writing gigabytes cannot make the parent
      buffer them. ``stdout_truncated``/``stderr_truncated`` disclose truncation.
    """
    env = dict(base_env) if base_env is not None else os.environ.copy()
    if env_overrides:
        env.update(env_overrides)
    limit = max(0, int(max_output_bytes))
    t0 = time.perf_counter()
    timed_out = False
    windows = os.name == "nt"
    harness_pid = os.getpid()
    job = None
    proc: Optional[subprocess.Popen] = None
    readers: List[_BoundedReader] = []
    subreaper = False
    baseline: Set[int] = set()
    if not windows:
        baseline = _direct_children(harness_pid)
        subreaper = _enter_subreaper()
    if windows:
        # Block on a single byte until the parent has assigned the job. This avoids
        # a race with a fast program spawning descendants before assignment.
        from harness.windows_job import TestProcessTree
        launcher = ("import subprocess,sys; "
                    "sys.exit(subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL) "
                    "if sys.stdin.buffer.read(1)==b'1' else 125)")
        cmd = [sys.executable, "-I", "-S", "-c", launcher, *cmd]

    def _stop() -> None:
        nonlocal job
        if job is not None:
            try:
                job.close()
            except Exception:
                pass
            job = None
        if not windows and proc is not None:
            _cleanup_posix_tree(proc.pid, harness_pid, baseline, pgid=proc.pid)

    try:
        proc = subprocess.Popen(
            cmd, cwd=cwd, env=env, stdin=subprocess.PIPE if windows else None,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=not windows,
            preexec_fn=_make_preexec(max_mem_mb) if not windows and max_mem_mb else None,
        )
        if windows:
            job = TestProcessTree(proc)
            try:
                assert proc.stdin is not None
                proc.stdin.write(b"1")
                proc.stdin.flush()
            except (OSError, ValueError):
                pass
            finally:
                try:
                    if proc.stdin is not None:
                        proc.stdin.close()
                except Exception:
                    pass
        out_r = _BoundedReader(proc.stdout, limit)
        err_r = _BoundedReader(proc.stderr, limit)
        out_r.start()
        err_r.start()
        readers.extend([out_r, err_r])
        try:
            rc = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _stop()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except Exception:
                    pass
            rc = -9
    except BaseException:
        _stop()
        if proc is not None:
            try:
                proc.wait(timeout=5.0)
            except Exception:
                pass
        raise
    finally:
        # MH-F4: cleanup also runs after a normal exit so daemonised descendants cannot outlive the call.
        if proc is not None:
            _stop()
        for reader in readers:
            reader.join(timeout=5.0)
        if any(reader.is_alive() for reader in readers) and proc is not None:
            for stream in (proc.stdout, proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except Exception:
                    pass
            for reader in readers:
                reader.join(timeout=1.0)
        if proc is not None:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except Exception:
                    pass
        if not windows:
            _leave_subreaper()

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    stdout = bytes(out_r.kept).decode("utf-8", errors="replace")
    stderr = bytes(err_r.kept).decode("utf-8", errors="replace")
    return SandboxResult(
        ok=(rc == 0 and not timed_out),
        returncode=rc,
        stdout=stdout,
        stderr=stderr,
        elapsed_ms=elapsed_ms,
        timed_out=timed_out,
        stdout_truncated=bool(out_r.truncated),
        stderr_truncated=bool(err_r.truncated),
    )
