"""Harness-owned output names and reproducible identities for reusable answer checkpoints."""
import hashlib
import json
import inspect
import marshal
import os
import platform
import sys
import sysconfig
from pathlib import Path

from harness.plugin_isolation import SubprocessPluginAdapter


def system_name():
    # CPython's platform.uname() can block on WMI even for the OS name.
    return "Windows" if sys.platform == "win32" else platform.system()


def machine_name():
    if sys.platform != "win32":
        return platform.machine()
    # Same native-architecture preference as the stdlib Windows fallback.
    return (os.environ.get("PROCESSOR_ARCHITEW6432") or os.environ.get("PROCESSOR_ARCHITECTURE")
            or sysconfig.get_platform())


def digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


BUILTIN_DIRS = {"baseline-no-memory", "baseline-standard-rag", "ref-full-state-memory",
                "sim-fault-blackbox", "sim-fault-leaky"}


def run_directory(root, plugin_id, builtin, selector):
    root = Path(root).resolve()
    name = plugin_id if builtin and plugin_id in BUILTIN_DIRS else "candidate-" + digest([selector, plugin_id])[:32]
    path = root / name
    if path.is_symlink() or path.resolve().parent != root:
        raise ValueError("Result directory must be a direct child of the results root")
    if path.exists() and any(p.is_symlink() for p in path.rglob("*")):
        raise ValueError("Result directory contains a symbolic link")
    return path


def method_digest(method):
    try:
        return digest(inspect.getsource(method))
    except (TypeError, OSError):
        code = getattr(method, '__code__', None)
        if code is None:
            raise ValueError('The reader implementation cannot be fingerprinted')
        return hashlib.sha256(marshal.dumps(code)).hexdigest()


def _hash_tree(hasher, folder, label, excluded):
    root = Path(folder).resolve()
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if excluded is not None and path.is_relative_to(excluded):
            continue
        if path.is_symlink() and path.resolve().is_dir():
            raise ValueError("Use a plugin build with materialized directory symlinks")
        if {".git", "__pycache__"}.intersection(relative.parts) or path.suffix == ".pyc" or not path.is_file():
            continue
        hasher.update(digest([label, relative.as_posix()]).encode())
        with path.open("rb") as stream:
            hasher.update(hashlib.file_digest(stream, "sha256").digest())


def subprocess_build_digest(import_spec, plugin_paths=(), extra_env=None, runs_root=None):
    """Identify the staged runtime and selected entry point without starting a plugin."""
    harness_dir = Path(__file__).resolve().parent
    wrapper = {}
    for name in ("plugin_isolation.py", "jail.py", "isolation_canary.py"):
        wrapper[name] = hashlib.sha256((harness_dir / name).read_bytes()).hexdigest()
    hasher = hashlib.sha256()
    hasher.update(digest({"entry_point": import_spec, "environment": extra_env or {}, "launcher": wrapper}).encode())
    _hash_tree(hasher, harness_dir.parent / "adapters", "staged_adapters", None)
    excluded = Path(runs_root).resolve() if runs_root is not None else None
    for index, folder in enumerate(plugin_paths):
        _hash_tree(hasher, folder, index, excluded)
    return hasher.hexdigest()


def build_digest(adapter, plugin_paths, runs_root=None):
    if isinstance(adapter, SubprocessPluginAdapter):
        return subprocess_build_digest(adapter.import_spec, plugin_paths or (), adapter._extra_env, runs_root)
    source = inspect.getsourcefile(type(adapter))
    hasher = hashlib.sha256()
    if source and Path(source).is_file():
        hasher.update(Path(source).read_bytes())
    excluded = Path(runs_root).resolve() if runs_root is not None else None
    for index, folder in enumerate(plugin_paths or ()):
        _hash_tree(hasher, folder, index, excluded)
    return hasher.hexdigest()
