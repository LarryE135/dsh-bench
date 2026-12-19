"""Unprivileged namespace jail for plugin processes (R-01, v0.2.3).

Run as a standalone launcher (stdlib only):  ``python -I harness/jail.py``  with the JSON config in the
environment variable ``MB_JAIL_CONFIG``.  The launcher

1. ``unshare(CLONE_NEWUSER|CLONE_NEWNS|CLONE_NEWPID|CLONE_NEWIPC|CLONE_NEWUTS)`` and maps exactly one uid/gid
   (a NON-zero uid inside the namespace, so every capability is dropped at ``execve``);
2. forks; the child becomes PID 1 of a fresh PID namespace (the harness and every other host process are
   invisible: ``/proc/<harness pid>`` does not exist inside);
3. builds a new root on tmpfs with read-only binds of the system dirs (``/usr``, ``/lib*``, ``/bin``, ``/etc``,
   ``/dev``), the sandbox dir (rw, at ``/sandbox``) and the plugin code dirs (ro, at ``/plugins/<i>``), mounts a new
   ``/proc``, ``pivot_root``s into it and detaches the old root — the repo, ``runs/``, suite and sealed paths and the
   harness key file are simply not in the plugin's filesystem;
4. sets ``PR_SET_NO_NEW_PRIVS`` and ``execve``s the payload (shim / canary) with the given clean env and argv.

The launcher itself stays outside the new PID namespace and relays the exit status; its own argv contains no paths.
Formal prelaunch checks request a private network namespace with loopback only. The trusted metering service
is reachable via a Unix socket in the sandbox. Development launches may share the host network.

If user namespaces are unavailable the launcher exits with status 97 and prints ``JAIL_UNAVAILABLE`` on stderr; the
caller then runs the plugin unjailed and the run carries ``isolation_unverified``.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import signal
import fcntl
import socket
import struct
import sys

JAIL_UNAVAILABLE_RC = 97

CLONE_NEWNS = 0x00020000
CLONE_NEWUTS = 0x04000000
CLONE_NEWIPC = 0x08000000
CLONE_NEWUSER = 0x10000000
CLONE_NEWPID = 0x20000000
CLONE_NEWNET = 0x40000000

MS_RDONLY = 1
MS_NOSUID = 2
MS_NODEV = 4
MS_NOEXEC = 8
MS_REMOUNT = 32
MS_BIND = 4096
MS_REC = 16384
MS_PRIVATE = 1 << 18
MNT_DETACH = 2
PR_SET_PDEATHSIG = 1
PR_SET_NO_NEW_PRIVS = 38

SYSTEM_DIRS = ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/lib32", "/etc")


def _libc():
    return ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)


def _check(rc: int, what: str) -> None:
    if rc != 0:
        e = ctypes.get_errno()
        raise OSError(e, f"{what}: {os.strerror(e)}")


def _mount(libc, src, dst, fstype, flags, data=None) -> None:
    _check(libc.mount(src.encode() if src else None, dst.encode(), fstype.encode() if fstype else None,
                      ctypes.c_ulong(flags), data.encode() if data else None), f"mount {src}->{dst}")


def _statvfs_lock_flags(path: str) -> int:
    try:
        f = os.statvfs(path).f_flag
    except OSError:
        return 0
    out = 0
    for st, ms in ((getattr(os, "ST_NOSUID", 2), MS_NOSUID), (getattr(os, "ST_NODEV", 4), MS_NODEV),
                   (getattr(os, "ST_NOEXEC", 8), MS_NOEXEC)):
        if f & st:
            out |= ms
    return out


def _bind(libc, src: str, dst: str, readonly: bool) -> None:
    if os.path.isdir(src):
        os.makedirs(dst, exist_ok=True)
    else:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if not os.path.exists(dst):
            open(dst, "a").close()
    _mount(libc, src, dst, None, MS_BIND | MS_REC)
    if readonly:
        try:
            _mount(libc, None, dst, None, MS_BIND | MS_REMOUNT | MS_RDONLY | _statvfs_lock_flags(src))
        except OSError:
            pass  # best effort: host permissions still apply (system dirs are root-owned)


def _write(path: str, data: str) -> None:
    with open(path, "w") as fh:
        fh.write(data)


def _child(cfg: dict) -> None:
    libc = _libc()
    libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
    _mount(libc, None, "/", None, MS_REC | MS_PRIVATE)
    newroot = cfg["root_mountpoint"]
    os.makedirs(newroot, exist_ok=True)
    _mount(libc, "tmpfs", newroot, "tmpfs", MS_NOSUID | MS_NODEV, "mode=0755,size=64m")
    # Create scratch space before the individual read-only Python mounts.
    # Otherwise /tmp hides a venv installed under it when the shim starts.
    os.makedirs(newroot + "/tmp", mode=0o1777, exist_ok=True)
    _mount(libc, "tmpfs", newroot + "/tmp", "tmpfs", MS_NOSUID | MS_NODEV, "mode=1777,size=256m")
    sys_dirs = list(SYSTEM_DIRS) + [d for d in cfg.get("extra_ro", []) if d]
    for d in sys_dirs:
        if not os.path.lexists(d):
            continue
        target = newroot + d
        if os.path.islink(d):
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if not os.path.lexists(target):
                os.symlink(os.readlink(d), target)
            continue
        if os.path.lexists(target):
            continue
        _bind(libc, d, target, readonly=True)
    os.makedirs(newroot + "/dev", exist_ok=True)
    if cfg.get("private_network"):
        # The namespace starts without external interfaces. Local HTTP plugins need loopback.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            request = struct.pack("16sH22x", b"lo", 0)
            current = fcntl.ioctl(sock, 0x8913, request)  # SIOCGIFFLAGS
            flags = struct.unpack_from("H", current, 16)[0] | 1
            fcntl.ioctl(sock, 0x8914, struct.pack("16sH22x", b"lo", flags))  # SIOCSIFFLAGS
        for device in ("null", "zero", "random", "urandom"):
            _bind(libc, "/dev/" + device, newroot + "/dev/" + device, readonly=False)
    else:
        _mount(libc, "/dev", newroot + "/dev", None, MS_BIND | MS_REC)
    os.makedirs(newroot + "/proc", exist_ok=True)
    _mount(libc, "proc", newroot + "/proc", "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC)
    for src, dst, ro in cfg.get("binds", []):
        _bind(libc, src, newroot + dst, readonly=bool(ro))
    os.chdir(newroot)
    _check(libc.syscall(ctypes.c_long(_SYS_PIVOT_ROOT), b".", b"."), "pivot_root")
    _check(libc.umount2(b".", MNT_DETACH), "umount old root")
    os.chdir("/")
    libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)
    os.chdir(cfg.get("cwd", "/"))
    os.execve(cfg["argv"][0], cfg["argv"], cfg.get("env", {}))


_SYS_PIVOT_ROOT = {"x86_64": 155, "aarch64": 41, "arm64": 41, "riscv64": 41}.get(os.uname().machine, 155)


def main() -> int:
    cfg = json.loads(os.environ.get("MB_JAIL_CONFIG", "{}"))
    uid, gid = os.getuid(), os.getgid()
    inner_uid = uid if uid != 0 else 65534
    inner_gid = gid if gid != 0 else 65534
    try:
        flags = CLONE_NEWUSER | CLONE_NEWNS | CLONE_NEWPID | CLONE_NEWIPC | CLONE_NEWUTS
        os.unshare(flags | (CLONE_NEWNET if cfg.get('private_network') else 0))
        _write("/proc/self/setgroups", "deny")
        _write("/proc/self/uid_map", f"{inner_uid} {uid} 1")
        _write("/proc/self/gid_map", f"{inner_gid} {gid} 1")
    except Exception as exc:  # no user namespaces here
        sys.stderr.write(f"JAIL_UNAVAILABLE: {exc}\n")
        sys.stderr.flush()
        return JAIL_UNAVAILABLE_RC
    # The config (with paths) must not stay readable by the payload: it is passed to execve's env only as chosen.
    os.environ.pop("MB_JAIL_CONFIG", None)
    pid = os.fork()
    if pid == 0:
        try:
            _child(cfg)
        except Exception as exc:
            sys.stderr.write(f"JAIL_SETUP_FAILED: {exc}\n")
            sys.stderr.flush()
            os._exit(JAIL_UNAVAILABLE_RC)
        os._exit(127)
    # parent: keep only stderr; relay termination
    for fd in (0, 1):
        try:
            os.close(fd)
        except OSError:
            pass

    def _fwd(signum, _frame):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass

    signal.signal(signal.SIGTERM, _fwd)
    signal.signal(signal.SIGINT, _fwd)
    while True:
        try:
            _, status = os.waitpid(pid, 0)
            break
        except ChildProcessError:
            return 0
        except InterruptedError:
            continue
    if os.WIFEXITED(status):
        return os.WEXITSTATUS(status)
    return 128 + (os.WTERMSIG(status) if os.WIFSIGNALED(status) else 0)


if __name__ == "__main__":
    raise SystemExit(main())
