"""Own one local Windows test process tree. Resource cleanup, not a security sandbox."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt


class _BasicLimits(ct.Structure):
    _fields_ = [("ProcessTime", ct.c_longlong), ("JobTime", ct.c_longlong), ("Flags", wt.DWORD),
                ("MinWorkingSet", ct.c_size_t), ("MaxWorkingSet", ct.c_size_t), ("ActiveLimit", wt.DWORD),
                ("Affinity", ct.c_size_t), ("PriorityClass", wt.DWORD), ("SchedulingClass", wt.DWORD)]


class _ExtendedLimits(ct.Structure):
    _fields_ = [("Basic", _BasicLimits), ("IoCounters", ct.c_ulonglong * 6),
                ("ProcessMemory", ct.c_size_t), ("JobMemory", ct.c_size_t),
                ("PeakProcessMemory", ct.c_size_t), ("PeakJobMemory", ct.c_size_t)]


def _api(name, result, *args):
    f = getattr(ct.WinDLL("kernel32", use_last_error=True), name)
    f.restype, f.argtypes = result, args
    return f


_create = _api("CreateJobObjectW", wt.HANDLE, wt.LPVOID, wt.LPCWSTR)
_configure = _api("SetInformationJobObject", wt.BOOL, wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD)
_assign = _api("AssignProcessToJobObject", wt.BOOL, wt.HANDLE, wt.HANDLE)
_close = _api("CloseHandle", wt.BOOL, wt.HANDLE)


class TestProcessTree:
    """Assign before sending the startup handshake. The child does not inherit the job handle."""
    def __init__(self, proc):
        self.handle = _create(None, None)
        try:
            limits = _ExtendedLimits()
            limits.Basic.Flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if (not self.handle or not _configure(self.handle, 9, ct.byref(limits), ct.sizeof(limits))
                    or not _assign(self.handle, int(proc._handle))):  # CPython Windows Popen process handle
                raise ct.WinError(ct.get_last_error())
        except BaseException:
            self.close()
            proc.kill()
            proc.wait(timeout=5)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
            raise

    def close(self):
        if self.handle:
            handle, self.handle = self.handle, None
            if not _close(handle):
                raise ct.WinError(ct.get_last_error())

    def __del__(self):
        if getattr(self, 'handle', None):
            self.close()
