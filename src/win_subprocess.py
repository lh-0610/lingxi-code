"""Windows 上没有控制台时，子进程默认不弹黑框。

pythonw 启动和打包后的 exe 都是窗口程序，自己没有控制台。这时起的控制台程序（git、cmd、
pytest、语言服务器……）Windows 会给它新开一个控制台窗口，每调一次 git 就闪一下黑框。
各处 subprocess 调用逐个加 CREATE_NO_WINDOW 总会漏，所以在启动时给 Popen 统一补上：
调用方自己要新控制台（CREATE_NEW_CONSOLE）或脱离控制台（DETACHED_PROCESS）的不动。

有控制台时（终端里 python main.py、命令行 -p 模式）不装：子进程本来就共用这个控制台，
不会弹窗；加了反而让没重定向输出的子进程写进一个看不见的新控制台。
"""
from __future__ import annotations

import subprocess
import sys

_original_init = None


def _has_console() -> bool:
    import ctypes
    return bool(ctypes.windll.kernel32.GetConsoleWindow())


def hidden_flags(flags: int) -> int:
    """给子进程的 creationflags 补上「不建窗口」；调用方明确要新控制台或脱离控制台的原样返回。"""
    if flags & (subprocess.CREATE_NEW_CONSOLE | subprocess.DETACHED_PROCESS):
        return flags
    return flags | subprocess.CREATE_NO_WINDOW


def install() -> bool:
    """没有控制台时给 subprocess.Popen 装上默认隐藏窗口；装了返回 True。可重复调用。"""
    global _original_init
    if sys.platform != "win32" or _original_init is not None or _has_console():
        return False
    original = subprocess.Popen.__init__

    def __init__(self, *args, **kwargs):
        # creationflags 是第 14 个位置参数，没人这样传；真按位置传了就不碰
        if len(args) < 14:
            kwargs["creationflags"] = hidden_flags(kwargs.get("creationflags", 0) or 0)
        original(self, *args, **kwargs)

    subprocess.Popen.__init__ = __init__
    _original_init = original
    return True


def uninstall() -> None:
    """撤掉 install 装的补丁（测试用）。"""
    global _original_init
    if _original_init is not None:
        subprocess.Popen.__init__ = _original_init
        _original_init = None
