"""结束一个进程和它起的所有进程（Windows），不另起程序。

平时用 `taskkill /T`（background._kill_proc_tree）。机器很忙的时候它自己几秒都跑不完，以前那样就只结束了主进程，命令起的子进程一直留在
后台（2026-12-25 查到：退出灵犀以后 dev server 还占着端口）。这里直接问系统要进程表，几毫秒，来得及。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes

_ROUNDS = 5                  # 收的时候又冒出来新的：再看一遍，最多这么多遍


class _Entry(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("pid", wintypes.DWORD), ("heap", ctypes.c_size_t), ("module", wintypes.DWORD),
                ("threads", wintypes.DWORD), ("parent", wintypes.DWORD), ("priority", ctypes.c_long), ("flags", wintypes.DWORD), ("exe", ctypes.c_wchar * 260)]


def _kernel():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = k.OpenProcess.restype = ctypes.c_void_p
    for f in (k.Process32FirstW, k.Process32NextW):
        f.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Entry)]
    k.GetProcessId.argtypes = k.CloseHandle.argtypes = [ctypes.c_void_p]
    k.TerminateProcess.argtypes = [ctypes.c_void_p, wintypes.UINT]
    k.WaitForSingleObject.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    k.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_uint64)] * 4
    return k


def _table(k) -> list:
    """[(pid, 谁起的)]。"""
    shot, entry, rows = k.CreateToolhelp32Snapshot(2, 0), _Entry(dwSize=ctypes.sizeof(_Entry)), []
    try:
        more = k.Process32FirstW(shot, ctypes.byref(entry))
        while more:
            rows.append((entry.pid, entry.parent))
            more = k.Process32NextW(shot, ctypes.byref(entry))
    finally:
        k.CloseHandle(shot)
    return rows


def _born(k, handle) -> int:
    t = [ctypes.c_uint64() for _ in range(4)]
    return t[0].value if k.GetProcessTimes(handle, *(ctypes.byref(x) for x in t)) else 0


def kill(proc) -> bool:
    """proc：subprocess.Popen 那样的，手里得有它的句柄。全收干净了返回 True。

    编号会被系统重用，光看「谁起的」会错认：句柄对得上编号的才动手，比「父亲」还早出生的不是它的孩子。"""
    k, handle = _kernel(), getattr(proc, "_handle", None)
    try:
        root = int(handle)
    except (TypeError, ValueError):
        return False
    if k.GetProcessId(root) != proc.pid:
        return False
    family, held, new, whole = {proc.pid: _born(k, root)}, [], [root], True         # 编号 → 什么时候出生的。句柄先攥着：没放手之前编号不会给别人
    try:
        for _ in range(_ROUNDS):
            rows, more = _table(k), True
            while more:
                more = False
                for pid, parent in rows:
                    if pid in family or parent not in family:
                        continue
                    h = k.OpenProcess(0x101001, False, pid)           # 等它结束、结束它、看它什么时候出生的
                    if not h:
                        whole &= ctypes.get_last_error() != 5         # 没权限的收不了；别的是正好自己退了
                        continue
                    held.append(h)
                    born = _born(k, h)
                    if born >= family[parent]:
                        family[pid], more = born, True
                        new.append(h)
            if not new:
                break
            for h in new:
                k.TerminateProcess(h, 1)
            whole &= all(k.WaitForSingleObject(h, 500) == 0 for h in new)
            new = []
        return whole and not new
    finally:
        for h in held:
            k.CloseHandle(h)
