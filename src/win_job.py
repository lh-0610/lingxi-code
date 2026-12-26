"""后台进程一没，它起的东西跟着一起没：Windows 作业对象（Job Object）。

外壳（Electron）和后台是两个进程，后台可能被杀、自己崩掉，这时谁也来不及去停它起的命令、MCP、语言服务器。把后台自己放进
一个「句柄关了就全部结束」的作业里：句柄只有它拿着，它没了，系统就把里面的全结束，不靠任何人善后。之后起的子进程、子进程的
子进程都自动在里面。

正常退出走原来的收尾（逐个停），停干净以后 `let_go` 去掉这条规矩：用户让它 `start` 起来的程序照旧留着。
通过 COM 起的 Office 不是我们的子进程，不在里面，照旧由 office_host.cleanup_leftovers 下次启动时认领。
"""
import ctypes
import sys
from ctypes import wintypes

_KILL_ON_CLOSE = 0x2000
_BREAKAWAY_OK = 0x0800        # 起的时候说了要脱离的才脱离：用户点开的编辑器（external_editor.py）
_LIMITS = 9                  # JobObjectExtendedLimitInformation
_job = None


class _Basic(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]


class _Extended(ctypes.Structure):
    _fields_ = [("Basic", _Basic), ("IoInfo", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def _kernel():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.GetCurrentProcess.restype = wintypes.HANDLE
    k.TerminateProcess.argtypes = k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


class Group:
    """一个刚起的子进程和它以后起的全部，要结束就一起结束。照父子关系找（taskkill /T）会漏：Git 的 bash 中间多一层进程，那层先退了，
    后面的就断了线。自己跑完的不管它留下什么。"""

    def __init__(self, proc):
        self._job = None
        if sys.platform == "win32":
            k = _kernel()
            self._job = k.CreateJobObjectW(None, None)
            if self._job and not k.AssignProcessToJobObject(self._job, int(proc._handle)):
                self.close()

    @classmethod
    def start(cls, popen, *args, **kw):
        """起一个进程，从它的第一条指令起就在作业里：挂起着起、放进作业、再放行。返回 (进程, 这个组)。

        先起再放的话中间有空档：别的线程占着解释器时这个空档有一百多毫秒，进程起了别的程序自己就退的，那些程序就不在作业里，
        「连它起的一起结束」就落空了（2026-12-27 第三轮评审量的：空闲时 0.1 毫秒、6/6 放得进，有一条线程在忙时 0/6）。"""
        if sys.platform != "win32":
            proc = popen(*args, **kw)
            return proc, cls(proc)
        proc = popen(*args, **{**kw, "creationflags": kw.get("creationflags", 0) | 0x4})       # CREATE_SUSPENDED
        group = None
        try:
            group = cls(proc)
            nt = ctypes.WinDLL("ntdll")
            nt.NtResumeProcess.argtypes, nt.NtResumeProcess.restype = [wintypes.HANDLE], ctypes.c_long
            if nt.NtResumeProcess(int(proc._handle)) != 0:
                raise OSError("挂起着起的进程没能放行")
        except BaseException:
            proc.kill()                  # 放不了行就别留着一个永远挂起的进程
            if group is not None:        # 调用的人拿不到这个组和这几条管道了：在这里收掉，不然每失败一次漏一个句柄
                group.close()
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if pipe is not None:
                        pipe.close()
                except OSError:
                    pass
            raise
        return proc, group

    def end(self):
        if self._job:
            _kernel().TerminateJobObject(self._job, 1)

    def close(self):
        if self._job:
            _kernel().CloseHandle(self._job)
            self._job = None


def alive(pid) -> bool:
    """这个编号的进程还在不在。"""
    if sys.platform != "win32":
        import os
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype, k.OpenProcess.argtypes = wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.GetExitCodeProcess.argtypes, k.CloseHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)], [wintypes.HANDLE]
    h = k.OpenProcess(0x1000, False, pid)
    if not h:
        return False
    code = wintypes.DWORD()
    k.GetExitCodeProcess(h, ctypes.byref(code))
    k.CloseHandle(h)
    return code.value == 259


def _limit(k, flags) -> bool:
    info = _Extended()
    info.Basic.LimitFlags = flags
    return bool(k.SetInformationJobObject(_job, _LIMITS, ctypes.byref(info), ctypes.sizeof(info)))


def bind() -> bool:
    """把当前进程放进作业。之后它起的子进程都跟着它一起结束。"""
    global _job
    if sys.platform != "win32" or _job is not None:
        return _job is not None
    k = _kernel()
    _job = k.CreateJobObjectW(None, None)        # 默认不能继承：只有这个进程拿着
    if _job and _limit(k, _KILL_ON_CLOSE | _BREAKAWAY_OK) and k.AssignProcessToJobObject(_job, k.GetCurrentProcess()):
        return True
    _job = None
    return False


def go_last():
    """关机、注销时排在外壳后面结束（默认都是 0x280，大的先）：外壳先听到，来告诉一声，才来得及收拾。"""
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetProcessShutdownParameters(0x200, 0)


def let_go():
    """正常退出、该停的都停了：还开着的不跟着结束。"""
    if _job is not None:
        _limit(_kernel(), 0)


def die(code: int):
    """马上结束自己，不走各个库的收尾（那里可能互相等）；作业里的一起结束。"""
    if sys.platform == "win32":
        k = _kernel()
        k.TerminateProcess(k.GetCurrentProcess(), code)
    import os
    os._exit(code)
