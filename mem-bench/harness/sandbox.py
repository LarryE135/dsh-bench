"""Isolated subprocess sandbox with hard process-group timeout and optional memory limits (MB-022)."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Dict, List, Optional


@dataclass(frozen=True)
class SandboxResult:
    ok: bool
    returncode: int
    stdout: str
    stderr: str
    elapsed_ms: float
    timed_out: bool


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


def run_isolated_subprocess(
    cmd: List[str],
    timeout_s: float = 30.0,
    cwd: Optional[str] = None,
    env_overrides: Optional[Dict[str, str]] = None,
    max_output_bytes: int = 65536,
    max_mem_mb: Optional[int] = None,
    base_env: Optional[Dict[str, str]] = None,
) -> SandboxResult:
    """Run command in an isolated process group with hard timeout (kills grandchildren too) and optional RLIMIT_AS."""
    # v0.2.2 (H-21): callers running plugin code pass an allow-listed `base_env` (no API keys / dataset paths).
    env = dict(base_env) if base_env is not None else os.environ.copy()
    if env_overrides:
        env.update(env_overrides)

    t0 = time.perf_counter()
    timed_out = False
    windows = os.name == "nt"
    job = None
    if windows:
        # Block on a single byte until the parent has assigned the job. This avoids
        # a race with a fast program spawning descendants before assignment.
        from harness.windows_job import TestProcessTree
        launcher = ("import subprocess,sys; "
                    "sys.exit(subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL) "
                    "if sys.stdin.buffer.read(1)==b'1' else 125)")
        cmd = [sys.executable, "-I", "-S", "-c", launcher, *cmd]
    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env, stdin=subprocess.PIPE if windows else None,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=not windows,
        preexec_fn=_make_preexec(max_mem_mb) if not windows and max_mem_mb else None,
    )
    if windows:
        job = TestProcessTree(proc)

    def stop():
        if job is not None:
            job.close()
        else:
            # A child can keep the pipe open after its immediate parent exited.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    try:
        out_b, err_b = proc.communicate(input=b"1" if windows else None, timeout=timeout_s)
        rc = proc.returncode
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        stop()
        try:
            out_b, err_b = proc.communicate(timeout=2.0)
        except subprocess.TimeoutExpired:
            out_b, err_b = exc.output, exc.stderr
        rc = -9
    except BaseException:
        stop()
        proc.wait(timeout=5)
        raise
    finally:
        if job is not None:
            job.close()

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    stdout = (out_b or b"")[:max_output_bytes].decode("utf-8", errors="replace")
    stderr = (err_b or b"")[:max_output_bytes].decode("utf-8", errors="replace")
    return SandboxResult(
        ok=(rc == 0 and not timed_out),
        returncode=rc,
        stdout=stdout,
        stderr=stderr,
        elapsed_ms=elapsed_ms,
        timed_out=timed_out,
    )
