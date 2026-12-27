"""Windows process containment shared by the standalone runner and grader."""
import time


class WinJob:
    """Windows Job Object：聚合整棵进程树（含所有后代）的 CPU 时间，并可一次终止整棵树（审计 G-F03）。
    创建/查询失败时 handle=None，调用方保守处理（超时重跑不再放行）。"""

    def __init__(self):
        self.handle = None
        self.k32 = None
        try:
            import ctypes
            from ctypes import wintypes

            class _IO(ctypes.Structure):
                _fields_ = [("ReadOperationCount", ctypes.c_ulonglong), ("WriteOperationCount", ctypes.c_ulonglong),
                            ("OtherOperationCount", ctypes.c_ulonglong), ("ReadTransferCount", ctypes.c_ulonglong),
                            ("WriteTransferCount", ctypes.c_ulonglong), ("OtherTransferCount", ctypes.c_ulonglong)]

            class _BasicLimit(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                            ("PerJobUserTimeLimit", ctypes.c_longlong),
                            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                            ("SchedulingClass", wintypes.DWORD)]

            class _ExtLimit(ctypes.Structure):
                _fields_ = [("BasicLimitInformation", _BasicLimit), ("IoInfo", _IO),
                            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

            class _Accounting(ctypes.Structure):
                _fields_ = [("TotalUserTime", ctypes.c_longlong), ("TotalKernelTime", ctypes.c_longlong),
                            ("ThisPeriodTotalUserTime", ctypes.c_longlong),
                            ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                            ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                            ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
            k32.SetInformationJobObject.restype = wintypes.BOOL
            k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
            k32.AssignProcessToJobObject.restype = wintypes.BOOL
            k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            k32.QueryInformationJobObject.restype = wintypes.BOOL
            k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                                      wintypes.DWORD, wintypes.LPVOID]
            k32.TerminateJobObject.restype = wintypes.BOOL
            k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
            k32.CloseHandle.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            h = k32.CreateJobObjectW(None, None)
            if not h:
                return
            info = _ExtLimit()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info)):
                k32.CloseHandle(h)
                return
            self.k32, self.handle, self._Acc = k32, h, _Accounting
        except Exception:
            self.handle = None

    def assign(self, proc_handle):
        if not self.handle:
            return False
        try:
            return bool(self.k32.AssignProcessToJobObject(self.handle, int(proc_handle)))
        except Exception:
            return False

    def cpu(self):
        if not self.handle:
            return None
        try:
            import ctypes
            acc = self._Acc()
            if not self.k32.QueryInformationJobObject(self.handle, 1, ctypes.byref(acc), ctypes.sizeof(acc), None):
                return None
            return (acc.TotalUserTime + acc.TotalKernelTime) / 1e7
        except Exception:
            return None

    def terminate(self):
        if self.handle:
            try:
                self.k32.TerminateJobObject(self.handle, 1)
            except Exception:
                pass

    def close(self):
        if self.handle:
            try:
                self.k32.CloseHandle(self.handle)
            except Exception:
                pass
            self.handle = None

    def start(self, proc):
        """Attach before the initial thread can spawn children. Popen has closed the thread handle."""
        import ctypes
        from ctypes import wintypes
        if not self.assign(proc._handle):
            raise OSError("无法把 DSH 加入 Windows Job，已取消启动")
        resume = ctypes.WinDLL("ntdll").NtResumeProcess
        resume.argtypes = [wintypes.HANDLE]
        resume.restype = wintypes.LONG
        if resume(int(proc._handle)) != 0:
            raise OSError("无法恢复已加入 Job 的 DSH 进程")

    def finish(self):
        import ctypes
        try:
            self.terminate()
            until = time.monotonic() + 5
            acc = self._Acc()
            while self.k32.QueryInformationJobObject(self.handle, 1, ctypes.byref(acc), ctypes.sizeof(acc), None):
                if not acc.ActiveProcesses:
                    return
                if time.monotonic() >= until:
                    break
                time.sleep(.01)
            raise OSError("Windows Job 的后代进程未确认退出")
        finally:
            self.close()
