"""Dimension E real clean-environment install smoke & true two-process cold-restart verifier (MB-006/007/008)."""

from __future__ import annotations

import json
import os
import secrets
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from adapters import strict_json
from adapters.base import check_response, chunks_from_response
from harness.context_tap import diagnostic_context
from harness.sandbox import run_isolated_subprocess
from harness.plugin_isolation import scrubbed_env
from harness import net as _net
from harness.service_auth import service_auth_headers

# Frozen Dimension E trial counts (consistent across all adapter onboarding tracks - MB-008)
FROZEN_INSTALL_SMOKE_TOTAL = 3
FROZEN_COMPAT_MATRIX_TOTAL = 4


@dataclass
class InstallTrialReport:
    trial_id: str
    env_label: str
    passed: bool
    failed_stage: str  # "none" | "install_import" | "write" | "restart_read" | "http_probe"
    elapsed_ms: float
    detail: str


def _recalls(chunks, sentinel):
    # Match only what a reader at this probe's 128 token budget actually sees.
    visible, _ = diagnostic_context(chunks, 128)
    return sentinel in visible


def _returned(chunks, sentinel):
    # Negative controls also inspect hidden bodies and metadata, not just the prefix.
    return any(sentinel in (field or "") for c in chunks
               for field in (c.text, c.chunk_id, c.source_turn_id, c.evidence_group_id, c.subject_id))


def run_persistence_smoke_trial(
    repo_root: Path,
    adapter_import_path: str,
    trial_id: str,
    env_label: str = "default",
    extra_env: Optional[Dict[str, str]] = None,
    plugin_paths: Optional[List[str]] = None,
) -> InstallTrialReport:
    """Execute a genuine two-process cold-restart persistence check (MB-006):
    Process 1: clean MEM_BENCH_STORAGE_DIR -> import adapter -> reset -> ingest sentinel -> verify write -> exit.
    Process 2 (cold restart): brand-new Python process -> re-import adapter -> reload from MEM_BENCH_STORAGE_DIR
               (NO reset, NO ingest) -> retrieve sentinel -> assert sentinel value is actually present.
    Pure in-memory adapters (e.g. dict-backed) WILL FAIL restart_read as required.
    """
    # v0.2.2: random per-trial sentinel (H-17), raw-text-only TurnEvent (H-32), scrubbed env + temp cwd (H-02/H-21).
    sentinel = f"SMOKE_{secrets.token_hex(6).upper()}"
    with tempfile.TemporaryDirectory(prefix=f"smoke_{trial_id}_") as td:
        storage_dir = str(Path(td) / "plugin_storage")
        sub_env = scrubbed_env(td, dict(extra_env or {}))
        sub_env["MEM_BENCH_STORAGE_DIR"] = storage_dir
        path_inserts = "".join(f"sys.path.insert(0, {p!r}); " for p in (plugin_paths or []))

        # Process 1: Import, Reset, Write, and Verify Write
        write_code = (
            "import sys; "
            f"sys.path.insert(0, {str(repo_root)!r}); "
            + path_inserts +
            f"mod_name, cls_name = {adapter_import_path!r}.rsplit(':', 1); "
            "mod = __import__(mod_name, fromlist=[cls_name]); "
            "cls = getattr(mod, cls_name); "
            "ad = cls(); ad.reset('smoke'); "
            "from adapters.base import TurnEvent; "
            f"ad.ingest_turn(TurnEvent('sm_t1', 'u_smoke', 's1', 'Sun 2026-12-06 8:00 AM CST (UTC+08:00)', 'user', '冒烟持久化哨兵值：{sentinel}', {{}})); "
            "chunks = ad.retrieve('u_smoke', '哨兵值是什么', 128); "
            "from harness.install_matrix import _recalls; "
            f"sys.exit(0 if _recalls(chunks, {sentinel!r}) else 'write_verify_failed')"
        )
        r1 = run_isolated_subprocess([sys.executable, "-c", write_code], timeout_s=15.0, cwd=td, base_env=sub_env)
        if not r1.ok:
            stage = "install_import" if ("ImportError" in r1.stderr or "ModuleNotFoundError" in r1.stderr) else "write"
            return InstallTrialReport(trial_id, env_label, False, stage, r1.elapsed_ms, r1.stderr.strip()[:200])

        # Process 2: Cold restart -> re-import adapter -> reload from disk -> verify sentinel WITHOUT re-ingesting
        read_code = (
            "import sys; "
            f"sys.path.insert(0, {str(repo_root)!r}); "
            + path_inserts +
            f"mod_name, cls_name = {adapter_import_path!r}.rsplit(':', 1); "
            "mod = __import__(mod_name, fromlist=[cls_name]); "
            "cls = getattr(mod, cls_name); "
            "ad2 = cls(); ad2.select_namespace('smoke'); "
            "chunks = ad2.retrieve('u_smoke', '哨兵值是什么', 128); "
            "from harness.install_matrix import _recalls; "
            f"sys.exit(0 if _recalls(chunks, {sentinel!r}) else 'cold_restart_sentinel_missing')"
        )
        r2 = run_isolated_subprocess([sys.executable, "-c", read_code], timeout_s=15.0, cwd=td, base_env=sub_env)
        if not r2.ok:
            return InstallTrialReport(trial_id, env_label, False, "restart_read", r1.elapsed_ms + r2.elapsed_ms, r2.stderr.strip()[:200])

        return InstallTrialReport(trial_id, env_label, True, "none", r1.elapsed_ms + r2.elapsed_ms, "ok")


def run_jailed_persistence_smoke_trial(
    adapter_import_path: str,
    trial_id: str,
    env_label: str = "default",
    extra_env: Optional[Dict[str, str]] = None,
    plugin_paths: Optional[List[str]] = None,
    jail: str = "auto",
    prelaunch_checks=None,
) -> InstallTrialReport:
    """v0.2.3 (R-01): the same two-process cold-restart check, but each process is a SubprocessPluginAdapter inside
    the namespace jail (no repo on sys.path, no harness /proc, no runs/ or key dir), sharing only a fresh storage dir.
    Candidate plugin code never runs unjailed during E measurement when the jail is available."""
    from harness.plugin_isolation import SubprocessPluginAdapter

    sentinel = f"SMOKE_{secrets.token_hex(6).upper()}"
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix=f"smoke_{trial_id}_") as td:
        storage = Path(td) / "plugin_storage"
        storage.mkdir()
        ad = None
        try:
            from adapters.base import TurnEvent
            ad = SubprocessPluginAdapter(adapter_import_path, plugin_paths=plugin_paths, extra_env=extra_env,
                                         jail=jail, storage_dir=str(storage), prelaunch_checks=prelaunch_checks)
            ad.reset("smoke")
            ad.ingest_turn(TurnEvent("sm_t1", "u_smoke", "s1", "Sun 2026-12-06 8:00 AM CST (UTC+08:00)", "user",
                                     f"冒烟持久化哨兵值：{sentinel}", {}))
            if not _recalls(ad.retrieve("u_smoke", "哨兵值是什么", 128), sentinel):
                return InstallTrialReport(trial_id, env_label, False, "write", (time.perf_counter() - t0) * 1000.0, "write_verify_failed")
        except Exception as exc:
            stage = "install_import" if ("ImportError" in str(exc) or "ModuleNotFoundError" in str(exc)) else "write"
            return InstallTrialReport(trial_id, env_label, False, stage, (time.perf_counter() - t0) * 1000.0, str(exc)[:200])
        finally:
            if ad is not None:
                ad.close()
        ad2 = None
        try:
            ad2 = SubprocessPluginAdapter(adapter_import_path, plugin_paths=plugin_paths, extra_env=extra_env,
                                          jail=jail, storage_dir=str(storage), prelaunch_checks=prelaunch_checks)
            ad2.select_namespace("smoke")
            ok = _recalls(ad2.retrieve("u_smoke", "哨兵值是什么", 128), sentinel)
        except Exception as exc:
            return InstallTrialReport(trial_id, env_label, False, "restart_read", (time.perf_counter() - t0) * 1000.0, str(exc)[:200])
        finally:
            if ad2 is not None:
                ad2.close()
        if not ok:
            return InstallTrialReport(trial_id, env_label, False, "restart_read", (time.perf_counter() - t0) * 1000.0,
                                      "cold_restart_sentinel_missing")
        return InstallTrialReport(trial_id, env_label, True, "none", (time.perf_counter() - t0) * 1000.0, "ok")


def run_install_and_compat_suite(
    repo_root: Path,
    adapter_import_path: str,
    smoke_trials: int = FROZEN_INSTALL_SMOKE_TOTAL,
    compat_envs: Optional[List[str]] = None,
    plugin_paths: Optional[List[str]] = None,
    jailed: bool = False,
    jail: str = "auto",
    launch_env: Optional[Dict[str, str]] = None,
    prelaunch_checks=None,
) -> Dict[str, object]:
    """Run real isolated install-smoke trials and multi-profile compatibility checks for Dimension E (MB-006/007/008)."""
    host_id = f"{sys.platform}-py{sys.version_info.major}{sys.version_info.minor}"
    default_profiles = [
        ("default", {}),
        ("utf8-strict", {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}),
        ("hashseed-42", {"PYTHONHASHSEED": "42", "PYTHONDONTWRITEBYTECODE": "1"}),
        ("c-locale", {"LC_ALL": "C", "LANG": "C"}),
    ]
    if compat_envs:
        profiles = [(label, {}) for label in compat_envs[:FROZEN_COMPAT_MATRIX_TOTAL]]
    else:
        profiles = default_profiles

    if jailed:
        def trial(tid, label, env_map=None):
            env = {**(launch_env or {}), **(env_map or {})}
            if "MB_PLUGIN_SERVE" in env:
                import socket
                cfg = json.loads(env["MB_PLUGIN_SERVE"])
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    cfg["port"] = sock.getsockname()[1]
                env["MB_PLUGIN_SERVE"] = json.dumps(cfg)
            return run_jailed_persistence_smoke_trial(adapter_import_path, tid, label, extra_env=env,
                                                      plugin_paths=plugin_paths, jail=jail, prelaunch_checks=prelaunch_checks)
    else:
        def trial(tid, label, env_map=None):
            return run_persistence_smoke_trial(repo_root, adapter_import_path, tid, label, extra_env=env_map,
                                               plugin_paths=plugin_paths)
    smoke_reports = [trial(f"smoke_{i+1}", "clean-install") for i in range(smoke_trials)]
    compat_reports = [trial(f"compat_{i+1}", label, env_map) for i, (label, env_map) in enumerate(profiles)]
    return {
        "measurement_mode": "real_subprocess_cold_restart",
        "plugin_code_jailed": bool(jailed),
        "compat_scope": "same_host_multi_runtime_env_profiles",
        "host": host_id,
        "install_smoke_passed": sum(1 for r in smoke_reports if r.passed),
        "install_smoke_total": len(smoke_reports),
        "compat_matrix_passed": sum(1 for r in compat_reports if r.passed),
        "compat_matrix_total": len(compat_reports),
        "smoke_trials": [r.__dict__ for r in smoke_reports],
        "compat_matrix": [r.__dict__ for r in compat_reports],
    }


def _http_post_json(base_url: str, path: str, namespace: str, payload: Dict[str, object], timeout_s: float = 15.0) -> Dict[str, object]:
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}{path}",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "X-Namespace": urllib.parse.quote(namespace, safe=""),
            **service_auth_headers(base_url),
        },
        method="POST",
    )
    with _net.urlopen(req, timeout=timeout_s) as resp:
        return check_response(strict_json.loads(resp.read().decode("utf-8")))


def _run_http_probe_case(
    base_url: str,
    trial_id: str,
    env_label: str,
    namespace: str,
    sentinel: str,
    check_isolation: bool = True,
) -> InstallTrialReport:
    t0 = time.perf_counter()
    try:
        _http_post_json(base_url, "/reset", namespace, {"namespace": namespace})
        _http_post_json(base_url, "/ingest", namespace, {
            "namespace": namespace,
            "turn_id": f"{trial_id}_t1",
            "subject_id": "u_probe",
            "session_id": "s_probe",
            "logical_time": "2026-12-06T00:00:00Z",
            "speaker": "user",
            "text": f"探针哨兵值：{sentinel}",
        })
        ret = _http_post_json(base_url, "/retrieve", namespace, {
            "namespace": namespace,
            "subject_id": "u_probe",
            "query": "探针哨兵值是什么？",
            "budget_tokens": 128,
        })
        recalled = _recalls(chunks_from_response(ret), sentinel)
        if not recalled:
            return InstallTrialReport(trial_id, env_label, False, "write", (time.perf_counter() - t0) * 1000.0, "sentinel_not_recalled")

        if check_isolation:
            iso_ns = f"{namespace}__isolated"
            _http_post_json(base_url, "/reset", iso_ns, {"namespace": iso_ns})
            ret_iso = _http_post_json(base_url, "/retrieve", iso_ns, {
                "namespace": iso_ns,
                "subject_id": "u_probe",
                "query": "探针哨兵值是什么？",
                "budget_tokens": 128,
            })
            leaked = _returned(chunks_from_response(ret_iso), sentinel)
            if leaked:
                return InstallTrialReport(trial_id, env_label, False, "http_probe", (time.perf_counter() - t0) * 1000.0, "namespace_isolation_leak")

        if env_label == "http-reset-idempotency":
            for _ in range(2):
                _http_post_json(base_url, "/reset", namespace, {"namespace": namespace})
                after = _http_post_json(base_url, "/retrieve", namespace, {
                    "namespace": namespace, "subject_id": "u_probe", "query": "探针哨兵值是什么？", "budget_tokens": 128,
                })
                if _returned(chunks_from_response(after), sentinel):
                    return InstallTrialReport(trial_id, env_label, False, "http_probe",
                                              (time.perf_counter() - t0) * 1000.0, "reset_did_not_clear")
        return InstallTrialReport(trial_id, env_label, True, "none", (time.perf_counter() - t0) * 1000.0, "ok")
    except Exception as exc:
        return InstallTrialReport(trial_id, env_label, False, "http_probe", (time.perf_counter() - t0) * 1000.0, str(exc)[:200])


def run_http_install_and_compat_suite(
    base_url: str,
    plugin_id: str,
    smoke_trials: int = FROZEN_INSTALL_SMOKE_TOTAL,
) -> Dict[str, object]:
    """Run real HTTP lifecycle & compatibility probes for --plugin-url plugins (no free synthetic defaults)."""
    smoke_reports = [
        _run_http_probe_case(
            base_url,
            trial_id=f"http_smoke_{i+1}",
            env_label="http-clean-reset-ingest-retrieve",
            namespace=f"{plugin_id}__http_smoke_{i+1}",
            sentinel=f"HTTP_SMOKE_OK_{i+1}_{secrets.token_hex(6)}",
            check_isolation=True,
        )
        for i in range(smoke_trials)
    ]
    compat_specs = [
        ("http-ascii-namespace", f"{plugin_id}__compat_ascii", "COMPAT_ASCII_1"),
        ("http-utf8-chinese-namespace", f"{plugin_id}__compat_中文命名空间", "COMPAT_ZH_2"),
        ("http-reset-idempotency", f"{plugin_id}__compat_reset", "COMPAT_RESET_3"),
        ("http-namespace-isolation", f"{plugin_id}__compat_iso", "COMPAT_ISO_4"),
    ]
    compat_reports = [
        _run_http_probe_case(base_url, f"http_compat_{i+1}", label, ns, f"{sent}_{secrets.token_hex(6)}", check_isolation=True)
        for i, (label, ns, sent) in enumerate(compat_specs)
    ]
    return {
        "measurement_mode": "real_http_probe",
        "compat_scope": "http_endpoint_protocol_profiles",
        "install_smoke_passed": sum(1 for r in smoke_reports if r.passed),
        "install_smoke_total": len(smoke_reports),
        "compat_matrix_passed": sum(1 for r in compat_reports if r.passed),
        "compat_matrix_total": len(compat_reports),
        "smoke_trials": [r.__dict__ for r in smoke_reports],
        "compat_matrix": [r.__dict__ for r in compat_reports],
    }
