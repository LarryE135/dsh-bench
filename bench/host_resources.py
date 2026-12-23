"""Host memory admission readings for paid benchmark dispatches.

The readings are deliberately small and dependency-free.  They are advisory:
another process can consume memory between a sample and the child allocation.
The gate uses them to stop starting *new* attempts, never to kill an attempt
that may already have contacted the provider.
"""
import os
import sys


class MemoryStatusError(OSError):
    """The host did not expose the memory readings needed by the guard."""


def _windows_status():
    import ctypes
    from ctypes import wintypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(stat)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
        raise MemoryStatusError("GlobalMemoryStatusEx failed")
    return {"physical_available_bytes": int(stat.ullAvailPhys),
            "commit_available_bytes": int(stat.ullAvailPageFile)}


def _linux_status(path="/proc/meminfo"):
    fields = {}
    try:
        with open(path, encoding="ascii", errors="replace") as f:
            for line in f:
                key, _, rest = line.partition(":")
                parts = rest.split()
                if parts and parts[0].isdigit():
                    fields[key] = int(parts[0]) * 1024
    except OSError as ex:
        raise MemoryStatusError("cannot read /proc/meminfo: %s" % ex) from ex
    physical = fields.get("MemAvailable", fields.get("MemFree"))
    commit = None
    if "CommitLimit" in fields and "Committed_AS" in fields:
        commit = fields["CommitLimit"] - fields["Committed_AS"]
    if physical is None:
        raise MemoryStatusError("/proc/meminfo has neither MemAvailable nor MemFree")
    return {"physical_available_bytes": physical, "commit_available_bytes": commit}


def memory_status():
    """Return available physical and commit bytes (commit may be None if unavailable)."""
    if os.name == "nt":
        return _windows_status()
    if sys.platform.startswith("linux"):
        return _linux_status()
    raise MemoryStatusError("host memory guard supports Windows and Linux only")


def guard_reasons(cfg, status):
    """Return human-readable threshold violations for one reading."""
    commit_min = int(cfg.get("host_commit_free_min_mb", 4096))
    physical_min = int(cfg.get("host_physical_free_min_mb", 1024))
    reasons = []
    commit = status.get("commit_available_bytes")
    physical = status.get("physical_available_bytes")
    if commit_min and commit is None:
        reasons.append("commit availability unavailable (need >= %d MiB)" % commit_min)
    elif commit_min and commit < commit_min * 1024 * 1024:
        reasons.append("commit available %.0f MiB < %d MiB" % (commit / 1048576.0, commit_min))
    if physical_min and physical is None:
        reasons.append("physical availability unavailable (need >= %d MiB)" % physical_min)
    elif physical_min and physical < physical_min * 1024 * 1024:
        reasons.append("physical available %.0f MiB < %d MiB" % (physical / 1048576.0, physical_min))
    return reasons
