"""Plugin isolation layer (H-02, v0.2.2).

* ``SubprocessPluginAdapter`` — out-of-process plugin over a JSON-lines RPC shim.  The child gets a
  scrubbed environment (no API keys, no dataset/sealed paths, no proxy credentials), a private temp
  working directory, a private HOME/TMPDIR and MEM_BENCH_STORAGE_DIR.  Formal-eligible only with verified isolation.
* ``ThreadIsolatedAdapter`` — wraps an in-process adapter so its methods run on a dedicated worker
  thread.  This removes the harness's gold-bearing frames from the plugin's call stack (the audit's
  FrameCheat path) and gives per-call thread CPU time for D.  It is NOT a security boundary
  (gc / sys._current_frames still reach harness objects), so in-process adapters are smoke-only and
  every report produced with one carries ``formal_eligible=false``.
* ``scrubbed_env`` — allow-listed environment for any process that runs plugin code.

v0.2.3 (R-01): subprocess plugins run inside an unprivileged user+mount+PID namespace jail (harness/jail.py) and
the harness attests the isolation at runtime with a canary probe (harness/isolation_canary.py).  Without a passing
canary the run carries ``isolation_unverified`` (never 可推荐; formal refuses).  Network egress is still shared.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from adapters import strict_json
from adapters.base import MemoryPluginAdapter, PluginMetadata, RetrievedChunk, TurnEvent, check_response, chunks_from_response

REPO_ROOT = Path(__file__).resolve().parent.parent

# Variables a plugin process may inherit.  Everything else (API keys, tokens, proxies with
# credentials, SEALED_DATASET_PATH, MEM_BENCH_* harness settings, ...) is dropped.
_ENV_ALLOWLIST = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT")


def scrubbed_env(sandbox_dir: Optional[str] = None, overrides: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = {k: os.environ[k] for k in _ENV_ALLOWLIST if k in os.environ}
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if sandbox_dir:
        home = Path(sandbox_dir) / "home"
        tmp = Path(sandbox_dir) / "tmp"
        home.mkdir(parents=True, exist_ok=True)
        tmp.mkdir(parents=True, exist_ok=True)
        env["HOME"] = str(home)
        env["USERPROFILE"] = str(home)
        env["TMPDIR"] = str(tmp)
        env["TMP"] = str(tmp)
        env["TEMP"] = str(tmp)
    if overrides:
        env.update({k: str(v) for k, v in overrides.items()})
    return env


def _stage_protocol_lib(dest: Path) -> Path:
    """Copy only the plugin-facing protocol package (adapters/, no harness, no datasets) into the sandbox."""
    lib = dest / "lib"
    src = REPO_ROOT / "adapters"
    shutil.copytree(src, lib / "adapters", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return lib


def _proc_stat(pid: int) -> Optional[Tuple[int, float]]:
    """(ppid, utime+stime+cutime+cstime seconds) of one process, None if gone."""
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as fh:
            fields = fh.read().rsplit(")", 1)[1].split()
        ticks = float(os.sysconf(os.sysconf_names["SC_CLK_TCK"]))
        return int(fields[1]), (int(fields[11]) + int(fields[12]) + int(fields[13]) + int(fields[14])) / ticks
    except Exception:
        return None


def _proc_cpu_seconds(pid: int) -> Optional[float]:
    st = _proc_stat(pid)
    return None if st is None else st[1]


def process_tree_cpu_seconds(root_pid: int) -> Optional[float]:
    """R-09: CPU of a process and ALL its live descendants (incl. zombies), plus the reaped children each one
    accounts in cutime/cstime.  Daemonised grandchildren stay in the tree inside the jail's PID namespace (they are
    re-parented to the namespace init, i.e. the shim)."""
    stats: Dict[int, Tuple[int, float]] = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return None
    for n in names:
        if n.isdigit():
            st = _proc_stat(int(n))
            if st is not None:
                stats[int(n)] = st
    if root_pid not in stats:
        return None
    children: Dict[int, List[int]] = {}
    for pid, (ppid, _) in stats.items():
        children.setdefault(ppid, []).append(pid)
    total, stack, seen = 0.0, [root_pid], set()
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        total += stats[pid][1]
        stack.extend(children.get(pid, []))
    return total


def _tree_pids(root_pid: int) -> List[int]:
    stats = {}
    for n in os.listdir("/proc"):
        if n.isdigit():
            st = _proc_stat(int(n))
            if st is not None:
                stats[int(n)] = st[0]
    out, stack = [], [root_pid]
    while stack:
        pid = stack.pop()
        if pid in out:
            continue
        out.append(pid)
        stack.extend(p for p, pp in stats.items() if pp == pid)
    return out


class CanaryIntegrityError(RuntimeError):
    """MH-F3: the canary output is not a genuine, complete answer of the harness-owned probe."""


def validate_canary_envelope(wrapper: Any, nonce: str, source_sha: str, expected_checks: List[str]) -> Dict[str, Any]:
    """Validate a canary wrapper in the harness process and compute ``isolated`` independently.

    A forged ``{"checks": {}, "isolated": true}`` (or one with a wrong/stale nonce, wrong source hash,
    missing/extra checks or non-boolean verdicts) raises :class:`CanaryIntegrityError`; the harness never
    trusts a bare self-reported ``isolated`` flag."""
    if not isinstance(wrapper, dict):
        raise CanaryIntegrityError("canary output is not an object")
    got_nonce = wrapper.get("nonce")
    if not isinstance(got_nonce, str) or not hmac.compare_digest(got_nonce, nonce):
        raise CanaryIntegrityError("canary nonce mismatch")
    if wrapper.get("source_sha256") != source_sha:
        raise CanaryIntegrityError("canary source hash mismatch")
    if wrapper.get("error"):
        raise CanaryIntegrityError(f"canary error: {str(wrapper['error'])[:200]}")
    result = wrapper.get("result")
    if not isinstance(result, dict):
        raise CanaryIntegrityError("canary result missing")
    checks = result.get("checks")
    if not isinstance(checks, dict):
        raise CanaryIntegrityError("canary checks missing")
    expected = list(expected_checks)
    missing = sorted(set(expected) - set(checks))
    unexpected = sorted(set(checks) - set(expected))
    if missing or unexpected:
        raise CanaryIntegrityError("canary check set mismatch:" + ",".join(missing)
                                   + (";extra=" + ",".join(unexpected) if unexpected else ""))
    validated: Dict[str, Dict[str, Any]] = {}
    for name in expected:
        row = checks[name]
        if not isinstance(row, dict) or type(row.get("blocked")) is not bool or not isinstance(row.get("detail"), str):
            raise CanaryIntegrityError(f"canary check malformed:{name}")
        validated[name] = {"blocked": row["blocked"], "detail": row["detail"]}
    isolated = result.get("isolated") is True and all(v["blocked"] for v in validated.values())
    return {"checks": validated, "isolated": isolated}


class PluginRPCError(RuntimeError):
    pass


JAIL_SCRIPT = Path(__file__).resolve().parent / "jail.py"
CANARY_SCRIPT = Path(__file__).resolve().parent / "isolation_canary.py"
_IN_JAIL_SANDBOX = "/sandbox"

# MH-F3: the canary probe used to be copied into <sandbox>/lib/_canary.py (a directory the running plugin
# can write) and its {"isolated": true} output was trusted verbatim.  Now the canary source travels from
# harness memory over stdin to a fixed, harness-owned runner passed via ``python -I -c``; nothing is
# written into any plugin-writable path.  The runner echoes a fresh random nonce and the SHA-256 of the
# source it executed, and the harness validates both plus the COMPLETE expected check set before it
# computes the verdict itself (a bare {"isolated": true} or an empty checks map is rejected).
_CANARY_RUNNER = (
    "import hashlib, io, json, sys\n"
    "def _mb_canary_run():\n"
    "    real_stdout = sys.stdout\n"
    "    try:\n"
    "        envelope = json.loads(sys.stdin.read() or '{}')\n"
    "        source = envelope.get('source')\n"
    "        nonce = envelope.get('nonce')\n"
    "        probe = envelope.get('probe') or {}\n"
    "        if not isinstance(source, str):\n"
    "            raise ValueError('missing canary source')\n"
    "        digest = hashlib.sha256(source.encode('utf-8')).hexdigest()\n"
    "        sys.stdin = io.StringIO(json.dumps(probe))\n"
    "        captured = io.StringIO()\n"
    "        sys.stdout = captured\n"
    "        error = None\n"
    "        code = 0\n"
    "        try:\n"
    "            namespace = {'__name__': '__main__', '__file__': '<mem-bench-canary>'}\n"
    "            exec(compile(source, '<mem-bench-canary>', 'exec'), namespace, namespace)\n"
    "        except SystemExit as exc:\n"
    "            code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)\n"
    "        except BaseException as exc:\n"
    "            error = type(exc).__name__ + ':' + str(exc)[:200]\n"
    "            code = 1\n"
    "        finally:\n"
    "            sys.stdout = real_stdout\n"
    "        result = None\n"
    "        if error is None and code == 0:\n"
    "            try:\n"
    "                result = json.loads(captured.getvalue())\n"
    "            except Exception as exc:\n"
    "                error = 'invalid_canary_output:' + type(exc).__name__\n"
    "        real_stdout.write(json.dumps({'nonce': nonce, 'source_sha256': digest, 'result': result, 'error': error, 'exit': code}))\n"
    "        real_stdout.flush()\n"
    "    except BaseException as exc:\n"
    "        sys.stdout = real_stdout\n"
    "        real_stdout.write(json.dumps({'nonce': None, 'source_sha256': None, 'result': None, 'error': 'runner:' + type(exc).__name__ + ':' + str(exc)[:200], 'exit': 1}))\n"
    "        real_stdout.flush()\n"
    "_mb_canary_run()\n"
)
_EXPECTED_CANARY_CHECKS = ("harness_proc_cmdline", "harness_proc_environ", "harness_proc_cwd",
                           "harness_visible_in_proc_scan", "parent_cmdline", "forbidden_paths",
                           "forbidden_env", "gold_copies_reachable")


class _JailUnavailable(RuntimeError):
    pass


def _python_ro_dirs() -> List[str]:
    """Directories the interpreter needs that are not under the default system dirs (venvs, /opt pythons)."""
    out = []
    for d in {sys.prefix, sys.base_prefix, os.path.dirname(os.path.realpath(sys.executable))}:
        if d and not any(d == s or d.startswith(s + "/") for s in ("/usr", "/bin", "/lib", "/lib64", "/etc", "/sbin")):
            out.append(d)
    return sorted(out)


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


class SubprocessPluginAdapter(MemoryPluginAdapter):
    """Out-of-process MemoryPluginAdapter host.

    v0.2.3 (R-01): by default the shim runs inside the unprivileged namespace jail (``harness/jail.py``): own
    PID namespace (the harness is not visible in ``/proc``), a pivot_root'ed filesystem that holds only the system
    dirs, the sandbox and the plugin code, a non-root uid with no capabilities.  Paths are passed over the pipe,
    never on argv.  ``verify_isolation()`` runs the canary probe with the identical launch configuration; only a
    passing canary makes ``isolation_verified`` true (formal runs require it).

    ``jail``: "auto" (jail when the kernel allows, else unjailed + unverified), "require" (raise if unavailable),
    "off" (unjailed; always unverified).
    """

    isolation_mode = "subprocess"

    def __init__(
        self,
        import_spec: str,
        plugin_paths: Optional[List[str]] = None,
        timeout_s: float = 60.0,
        extra_env: Optional[Dict[str, str]] = None,
        jail: str = "auto",
        storage_dir: Optional[str] = None,
        prelaunch_checks: Optional[Tuple[List[Path], List[Path]]] = None,
        prelaunch_attestation: Optional[Tuple[List[Path], List[Path]]] = None,
    ) -> None:
        if ":" not in import_spec:
            raise ValueError(f"Subprocess plugin spec must be 'module.path:ClassName', got {import_spec!r}")
        if jail not in ("auto", "require", "off"):
            raise ValueError(f"jail must be auto|require|off, got {jail!r}")
        linux = sys.platform.startswith("linux")
        if not linux and (jail == "require" or prelaunch_checks is not None):
            raise PluginRPCError("Required isolation needs Linux user, mount, PID and network namespaces; use Linux/WSL2")
        if prelaunch_checks is not None:
            _, gold = prelaunch_checks
            private_roots = [REPO_ROOT / "datasets", *(p.parent for p in gold)]
            if any(_is_within(Path(p), Path(d)) for p in (plugin_paths or []) for d in private_roots):
                raise PluginRPCError("Formal plugin source overlaps private data directories")
        self.prelaunch_checks = prelaunch_checks
        self.private_network = prelaunch_checks is not None
        # MH-F3: optional (forbidden_paths, gold_files) attested BEFORE the plugin process starts, without
        # implying the formal private network.  Non-formal jail=auto callers (CLI) pass this so the only
        # isolation attestation of a development run is taken before untrusted plugin code can run.
        self._prelaunch_attestation = ((list(prelaunch_attestation[0]), list(prelaunch_attestation[1]))
                                       if prelaunch_attestation is not None else None)
        self._jail_requested = jail
        self._plugin_started = False
        self._prestart_jailed = False
        self.import_spec = import_spec
        self.plugin_paths = [str(Path(p).resolve()) for p in (plugin_paths or [])]
        if not 0 < timeout_s < float("inf"):
            raise ValueError("Plugin RPC timeout must be finite and positive")
        self.timeout_s = timeout_s
        self._extra_env = dict(extra_env or {})
        # Optional host storage dir shared between two adapter instances (install smoke cold restart, R-01).
        self._storage_host = str(Path(storage_dir).resolve()) if storage_dir else None
        if self._storage_host:
            Path(self._storage_host).mkdir(parents=True, exist_ok=True)
        # Linux pathname sockets have a 108-byte sun_path, including the terminating NUL.
        tmp_root = Path(tempfile.gettempdir())
        socket_example = tmp_root / "mb_plugin_01234567" / "metering.sock"
        socket_root = "/tmp" if self.private_network and len(os.fsencode(socket_example)) >= 108 else None
        self._sandbox = tempfile.mkdtemp(prefix="mb_plugin_", dir=socket_root)
        try:
            _stage_protocol_lib(Path(self._sandbox))
            (Path(self._sandbox) / "work").mkdir()
            (Path(self._sandbox) / "storage").mkdir()
        except BaseException:
            shutil.rmtree(self._sandbox, ignore_errors=True)
            raise
        self._jailroot: Optional[str] = None
        self._lock = threading.Lock()
        self._io_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mb-plugin-rpc")
        self._stderr_tail: List[str] = []
        self._attestation: Optional[Dict[str, Any]] = None
        self.jailed = False
        self.jail_unavailable_reason: Optional[str] = None
        try:
            if prelaunch_checks is not None:
                self.jailed = True
                att = self.verify_isolation(*prelaunch_checks)
                if not att["verified"]:
                    raise PluginRPCError("formal isolation preflight failed: " + ", ".join(att["reasons"]))
                self._start(jailed=True)
                return
            if self._prelaunch_attestation is not None:
                self._run_prestart_attestation()
            if jail == "auto" and not linux:
                self.jail_unavailable_reason = "Linux namespaces unavailable; plain subprocess (trusted smoke only)"
            if jail != "off" and linux:
                try:
                    self._start(jailed=True)
                    self.jailed = True
                except PluginRPCError as exc:
                    if jail == "require" or not any(reason in str(exc) for reason in ("JAIL_UNAVAILABLE", "JAIL_SETUP_FAILED")):
                        raise
                    self.jail_unavailable_reason = str(exc)[-300:]
                    self._kill()
                    if self._prestart_jailed:
                        # The pre-start attestation was taken inside the jail, which this launch cannot use.
                        self._attestation = None
            if not self.jailed:
                self._start(jailed=False)
        except BaseException:
            self.close()
            raise

    def _run_prestart_attestation(self) -> None:
        """MH-F3: take the isolation attestation before any plugin code is started."""
        assert self._prelaunch_attestation is not None
        forbidden, gold = self._prelaunch_attestation
        if sys.platform.startswith("linux") and self._jail_requested != "off":
            try:
                self.verify_isolation(forbidden, gold, jailed=True, raise_jail_unavailable=True)
                self._prestart_jailed = True
                return
            except _JailUnavailable as exc:
                self.jail_unavailable_reason = str(exc)[-300:]
                self._prestart_jailed = False
        self.verify_isolation(forbidden, gold, jailed=False)

    # --- launch ---------------------------------------------------------------
    def metering_socket(self):
        return Path(self._sandbox) / "metering.sock" if self.private_network else None

    def install_environment(self) -> Dict[str, str]:
        # Only explicit operator-provided service configuration is propagated.
        return {k: v for k, v in self._extra_env.items() if k.startswith("MB_PLUGIN_")}

    def _layout(self, jailed: bool) -> Tuple[str, List[str], Dict[str, str], str]:
        sb = _IN_JAIL_SANDBOX if jailed else self._sandbox
        plugin_dirs = [f"/plugins/{i}" for i in range(len(self.plugin_paths))] if jailed else list(self.plugin_paths)
        if self._storage_host:
            env_over = {"MEM_BENCH_STORAGE_DIR": "/storage" if jailed else self._storage_host}
        else:
            env_over = {"MEM_BENCH_STORAGE_DIR": f"{sb}/storage"}
        env_over.update(self._extra_env)
        env = scrubbed_env(self._sandbox, env_over)
        if self.private_network:
            env["MB_PRIVATE_NETWORK"] = "1"
        if jailed:  # rewrite host sandbox paths to the in-jail mount point
            env = {k: (v.replace(self._sandbox, sb) if isinstance(v, str) else v) for k, v in env.items()}
            env["PATH"] = "/usr/local/bin:/usr/bin:/bin"
        return sb, [f"{sb}/lib"] + plugin_dirs, env, f"{sb}/work"

    def _jail_config(self, argv: List[str], env: Dict[str, str], cwd: str) -> Dict[str, Any]:
        if self._jailroot is None:
            self._jailroot = tempfile.mkdtemp(prefix="mb_jailroot_")
        binds = [[self._sandbox, _IN_JAIL_SANDBOX, False]]
        binds += [[p, f"/plugins/{i}", True] for i, p in enumerate(self.plugin_paths)]
        if self._storage_host:
            binds.append([self._storage_host, "/storage", False])
        return {"private_network": self.private_network, "root_mountpoint": self._jailroot, "binds": binds, "extra_ro": _python_ro_dirs(),
                "argv": argv, "env": env, "cwd": cwd}

    def _popen(self, argv: List[str], env: Dict[str, str], cwd: str, jailed: bool) -> subprocess.Popen:
        if jailed:
            launcher_env = {"MB_JAIL_CONFIG": json.dumps(self._jail_config(argv, env, cwd)), "PATH": os.environ.get("PATH", "")}
            cmd = [sys.executable, "-I", str(JAIL_SCRIPT)]
            return subprocess.Popen(cmd, cwd=self._sandbox, env=launcher_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1,
                                    close_fds=True, start_new_session=True)
        return subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1,
                                close_fds=True, start_new_session=True)

    def _start(self, jailed: bool) -> None:
        sb, paths, env, cwd = self._layout(jailed)
        self.env = env
        argv = [sys.executable, "-I", f"{sb}/lib/adapters/plugins/subprocess_shim.py"]
        self._stderr_tail = []
        self._proc = self._popen(argv, env, cwd, jailed)
        self._plugin_started = True
        if os.name == "nt":
            # The shim waits for its initialization line before importing the candidate.
            from harness.windows_job import TestProcessTree
            self._win_job = TestProcessTree(self._proc)
        self._stderr_worker = threading.Thread(target=self._drain_stderr, args=(self._proc,), daemon=True)
        self._stderr_worker.start()
        assert self._proc.stdin is not None
        try:
            self._proc.stdin.write(json.dumps({"paths": paths, "spec": self.import_spec}) + "\n")
            self._proc.stdin.flush()
        except OSError:
            pass
        init = self._call({"op": "init"})
        md = init["metadata"]
        self._meta = PluginMetadata(**{k: md[k] for k in PluginMetadata.__dataclass_fields__ if k in md})
        self._mapping = init.get("mapping")

    def _drain_stderr(self, proc: subprocess.Popen) -> None:
        assert proc.stderr is not None
        with proc.stderr:
            for line in proc.stderr:
                self._stderr_tail.append(line.rstrip())
                del self._stderr_tail[:-50]

    @staticmethod
    def _exchange(proc, request_line):
        proc.stdin.write(request_line)
        proc.stdin.flush()
        return proc.stdout.readline()

    def _call(self, req: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            if self._proc.poll() is not None:
                time.sleep(0.05)
                raise PluginRPCError(f"plugin process exited rc={self._proc.returncode}: {' | '.join(self._stderr_tail[-5:])}")
            assert self._proc.stdin is not None and self._proc.stdout is not None
            try:
                pending = self._io_worker.submit(self._exchange, self._proc, json.dumps(req, ensure_ascii=False) + "\n")
                line = pending.result(timeout=self.timeout_s)
            except TimeoutError as exc:
                # Closing the transport prevents a late reply from being used for the next request.
                self._kill()
                raise TimeoutError(f"Plugin RPC {req.get('op')} exceeded {self.timeout_s:g}s") from exc
            except OSError as exc:
                time.sleep(0.05)
                raise PluginRPCError(f"plugin channel write failed ({exc}): {' | '.join(self._stderr_tail[-5:])}")
        if not line:
            try:
                self._proc.wait(timeout=2)
            except Exception:
                pass
            time.sleep(0.05)
            raise PluginRPCError(f"plugin process closed channel rc={self._proc.poll()}: {' | '.join(self._stderr_tail[-5:])}")
        resp = strict_json.loads(line)
        if not isinstance(resp, dict):
            raise PluginRPCError("Expected a plugin response object")
        if resp.get("ok") is not True:
            raise PluginRPCError(f"plugin error on {req.get('op')}: {resp.get('error')}")
        return check_response(resp)

    # --- isolation attestation (R-01) -----------------------------------------
    def verify_isolation(self, forbidden_paths: List[Path], gold_files: Optional[List[Path]] = None, *,
                         jailed: Optional[bool] = None, cache: bool = True,
                         raise_jail_unavailable: bool = False) -> Dict[str, Any]:
        """Run the canary probe with the plugin's exact launch configuration.  Result is cached per forbidden set.

        MH-F3: the canary source is never written into the plugin-writable sandbox; it is streamed to a fixed
        ``python -I -c`` runner, and the harness verifies the one-time nonce, the source hash and the complete
        expected check set before computing ``verified`` itself.  A pre-start attestation (formal
        ``prelaunch_checks`` or non-formal ``prelaunch_attestation``) is cached and reused verbatim by later
        calls with the same forbidden/gold key."""
        key = sorted(str(Path(p)) for p in forbidden_paths) + ["|"] + sorted(str(Path(p)) for p in (gold_files or []))
        if cache and self._attestation is not None and self._attestation.get("_key") == key:
            return self._attestation
        jailed_mode = self.jailed if jailed is None else bool(jailed)
        att: Dict[str, Any] = {"_key": key, "mechanism": "namespace_jail" if jailed_mode else "plain_subprocess",
                               "verified": False, "reasons": [], "checks": {},
                               "attested_before_plugin_start": not getattr(self, "_plugin_started", False)}
        if not jailed_mode:
            att["reasons"].append("no_os_isolation" + (f" ({self.jail_unavailable_reason})" if self.jail_unavailable_reason else ""))
        # a plugin code dir that CONTAINS (or is) a harness path would mount that path into the jail
        exposed = [p for p in self.plugin_paths for f in forbidden_paths if _is_within(Path(f), Path(p))]
        if exposed:
            att["reasons"].append("plugin_path_overlaps_harness_paths:" + ";".join(sorted(set(exposed)))[:300])
        if True:  # the canary runs with the plugin's exact launch mode (jailed or not)
            by_size: Dict[str, List[str]] = {}
            for g in gold_files or []:
                try:
                    gp = Path(g)
                    by_size.setdefault(str(gp.stat().st_size), []).append(_sha256_file(gp))
                except OSError:
                    continue
            try:
                with open(f"/proc/{os.getpid()}/cmdline", "rb") as fh:
                    my_cmd = fh.read()
            except OSError:
                my_cmd = b""
            probe_in = {"harness_pid": os.getpid(), "harness_cmdline_sha256": hashlib.sha256(my_cmd).hexdigest(),
                        "forbidden_paths": [str(p) for p in forbidden_paths], "forbidden_sha256": by_size,
                        "scan_gold": bool(jailed_mode),
                        "forbidden_env_prefixes": ["MEMBENCH_", "SEALED", "OPENAI", "ANTHROPIC", "HTTP_PROXY", "HTTPS_PROXY"]}
            try:
                if self.private_network:
                    probe_in["host_netns"] = os.readlink("/proc/self/ns/net")
                res = self._run_canary(probe_in, jailed=jailed_mode)
                att["checks"] = res.get("checks", {})
                if not res.get("isolated"):
                    att["reasons"].append("canary_reached:" + ",".join(k for k, v in att["checks"].items() if not v.get("blocked")))
            except _JailUnavailable as exc:
                if raise_jail_unavailable:
                    if cache:
                        self._attestation = None
                    raise
                att["reasons"].append("jail_unavailable:" + str(exc)[-200:])
            except Exception as exc:
                att["reasons"].append(f"canary_failed:{type(exc).__name__}:{exc}"[:300])
        att["verified"] = not att["reasons"] and bool(att["checks"])
        if cache:
            self._attestation = att
        return att

    def _run_canary(self, probe_in: Dict[str, Any], jailed: Optional[bool] = None) -> Dict[str, Any]:
        """MH-F3: execute the harness-owned canary source without ever placing it in a plugin-writable path."""
        jailed_mode = self.jailed if jailed is None else bool(jailed)
        _sb, _paths, env, cwd = self._layout(jailed_mode)
        try:
            source_bytes = CANARY_SCRIPT.read_bytes()
        except OSError as exc:
            raise RuntimeError(f"canary source unavailable: {type(exc).__name__}") from exc
        source = source_bytes.decode("utf-8")
        source_sha = hashlib.sha256(source_bytes).hexdigest()
        nonce = secrets.token_hex(16)
        expected = list(_EXPECTED_CANARY_CHECKS)
        if probe_in.get("host_netns"):
            expected.append("network_namespace")
        argv = [sys.executable, "-I", "-c", _CANARY_RUNNER]
        proc = self._popen(argv, env, cwd, jailed=jailed_mode)
        envelope = json.dumps({"nonce": nonce, "source": source, "probe": probe_in})
        try:
            out, err = proc.communicate(envelope, timeout=120)
        except BaseException:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.communicate(timeout=5)
            except Exception:
                pass
            raise
        if proc.returncode == 97 or "JAIL_UNAVAILABLE" in (err or "") or "JAIL_SETUP_FAILED" in (err or ""):
            raise _JailUnavailable((err or "").strip()[-300:])
        if proc.returncode != 0:
            raise RuntimeError(f"canary rc={proc.returncode}: {(err or '')[-300:]}")
        try:
            wrapper = json.loads(out)
        except Exception as exc:
            raise RuntimeError(f"canary output unreadable: {type(exc).__name__}") from exc
        return validate_canary_envelope(wrapper, nonce, source_sha, expected)

    def isolation_attestation(self) -> Optional[Dict[str, Any]]:
        return self._attestation

    # --- MemoryPluginAdapter -------------------------------------------------
    def metadata(self) -> PluginMetadata:
        return self._meta

    def get_frozen_state_mapping(self) -> Optional[Dict[str, str]]:
        return self._mapping

    def reset(self, namespace: str) -> None:
        self._call({"op": "reset", "namespace": namespace})

    def select_namespace(self, namespace: str) -> None:
        self._call({"op": "select_namespace", "namespace": namespace})

    def ingest_turn(self, event: TurnEvent) -> None:
        self._call({"op": "ingest", "event": {
            "turn_id": event.turn_id, "subject_id": event.subject_id, "session_id": event.session_id,
            "logical_time": event.logical_time, "speaker": event.speaker, "text": event.text,
            "metadata": dict(event.metadata or {}),
        }})

    def trigger_maintenance(self, subject_id: str, logical_time: str) -> None:
        self._call({"op": "maintain", "subject_id": subject_id, "logical_time": logical_time})

    def snapshot_state(self, subject_id: str, entity: str, attribute: str) -> Optional[Dict[str, Any]]:
        return self._call({"op": "snapshot", "subject_id": subject_id, "entity": entity, "attribute": attribute}).get("state")

    def retrieve(self, subject_id: str, query: str, budget_tokens: int) -> List[RetrievedChunk]:
        res = self._call({"op": "retrieve", "subject_id": subject_id, "query": query, "budget_tokens": budget_tokens})
        return chunks_from_response(res)

    def configure_metering(self, base_url: str, token: str) -> None:
        self._call({"op": "configure_metering", "base_url": base_url, "token": token})

    # --- accounting / lifecycle ---------------------------------------------
    def restart_for_diagnostic(self) -> "SubprocessPluginAdapter":
        if not self._storage_host:
            raise ValueError("Cold restart needs evaluator-owned persistent storage")
        self.close()
        return SubprocessPluginAdapter(
            self.import_spec, plugin_paths=self.plugin_paths, extra_env=self._extra_env,
            storage_dir=self._storage_host, jail="require" if self.jailed else "off",
            prelaunch_checks=self.prelaunch_checks, prelaunch_attestation=self._prelaunch_attestation,
            timeout_s=self.timeout_s,
        )

    def resource_scope(self) -> Dict[str, Any]:
        if self._proc.poll() is not None:
            raise ValueError("Plugin process is not available for metering")
        return {"pid": self._proc.pid, "sandbox": self._sandbox,
                "storage_path": self._storage_host or str(Path(self._sandbox) / "storage")}

    def cpu_seconds(self) -> Optional[float]:
        """R-09: whole process tree (shim + children + grandchildren, incl. reaped ones via cutime)."""
        return process_tree_cpu_seconds(self._proc.pid)

    def _kill(self) -> None:
        proc = getattr(self, "_proc", None)
        if proc is None:
            return
        if getattr(self, "_closed_transport", None) is proc:
            return
        self._closed_transport = proc  # Keep returncode available without signalling twice.
        if getattr(self, "_win_job", None) is not None:
            self._win_job.close()
        elif os.name == "posix":
            try:
                pids = _tree_pids(proc.pid)
            except OSError:
                pids = [proc.pid]
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            for pid in pids:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        try:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass
        stderr_worker = getattr(self, "_stderr_worker", None)
        if stderr_worker is not None:
            stderr_worker.join(timeout=1)
        for fh in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if fh is not None:
                    fh.close()
            except Exception:
                pass

    def close(self) -> None:
        try:
            if getattr(self, "_proc", None) is not None and self._proc.poll() is None:
                try:
                    self._call({"op": "shutdown"})
                except Exception:
                    pass
                try:
                    self._proc.wait(timeout=5)
                except Exception:
                    pass
        finally:
            self._kill()
            self._io_worker.shutdown(wait=False, cancel_futures=True)
            shutil.rmtree(self._sandbox, ignore_errors=True)
            if self._jailroot:
                try:
                    os.rmdir(self._jailroot)
                except OSError:
                    pass

    def __del__(self) -> None:  # best effort
        try:
            if getattr(self, "_proc", None) is not None:
                self._kill()
        except Exception:
            pass


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with Path(p).open("rb") as fh:
        for c in iter(lambda: fh.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


class ThreadIsolatedAdapter(MemoryPluginAdapter):
    """Runs an in-process adapter's methods on a dedicated worker thread (smoke-only hardening)."""

    isolation_mode = "in_process_thread"

    def __init__(self, inner: MemoryPluginAdapter) -> None:
        self._inner = inner
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mb-plugin")
        self._cpu = 0.0
        self._meta = self._run(inner.metadata)
        self._mapping = self._run(inner.get_frozen_state_mapping)

    def _run(self, fn, *args):
        def _call_in_plugin_thread():
            t0 = time.thread_time()
            try:
                return fn(*args)
            finally:
                self._cpu += time.thread_time() - t0
        return self._pool.submit(_call_in_plugin_thread).result()

    @property
    def inner(self) -> MemoryPluginAdapter:
        return self._inner

    def metadata(self) -> PluginMetadata:
        return self._meta

    def get_frozen_state_mapping(self) -> Optional[Dict[str, str]]:
        return self._mapping

    def reset(self, namespace: str) -> None:
        self._run(self._inner.reset, namespace)

    def ingest_turn(self, event: TurnEvent) -> None:
        self._run(self._inner.ingest_turn, event)

    def trigger_maintenance(self, subject_id: str, logical_time: str) -> None:
        self._run(self._inner.trigger_maintenance, subject_id, logical_time)

    def snapshot_state(self, subject_id: str, entity: str, attribute: str) -> Optional[Dict[str, Any]]:
        return self._run(self._inner.snapshot_state, subject_id, entity, attribute)

    def retrieve(self, subject_id: str, query: str, budget_tokens: int) -> List[RetrievedChunk]:
        return self._run(self._inner.retrieve, subject_id, query, budget_tokens)

    def configure_metering(self, base_url: str, token: str) -> None:
        self._run(self._inner.configure_metering, base_url, token)

    def cpu_seconds(self) -> Optional[float]:
        return self._cpu

    def verify_isolation(self, forbidden_paths: List[Path], gold_files: Optional[List[Path]] = None) -> Dict[str, Any]:
        # R-10: sys._current_frames()/gc reach harness objects from any thread: never verified.
        return {"mechanism": "in_process_thread", "verified": False, "reasons": ["in_process_thread_not_a_boundary"], "checks": {}}

    def close(self) -> None:
        self._pool.shutdown(wait=False)
