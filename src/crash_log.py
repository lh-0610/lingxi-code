"""进程崩溃（访问违例这类 Python 接不住的错）时把所有线程的 Python 堆栈写进 logs/crash_*.log。

起因：一次在 PySide6 里的访问违例（锁屏几分钟后），Windows 的转储只看得到 C++ 栈、看不到
是哪行 Python 代码。faulthandler 在崩溃那一刻把每个线程的 Python 调用栈写出来。

每次启动开一个 crash_<时间>_<pid>.log 交给 faulthandler（它要求事先打开好的文件）；正常退出时
文件是空的就删掉，所以 logs 里只留有内容的。被强杀（任务管理器结束）留下的空文件，下次启动时清掉。
Windows 上被程序自己接住的访问违例也会记下（faulthandler 先于异常处理触发），这种正常退出时在
文件末尾注明「不是崩溃」。
30 天前的 .log 由 paths._cleanup_old_logs 统一清理。
"""
from __future__ import annotations

import atexit
import faulthandler
import glob
import os
from datetime import datetime

_file = None


def _remove_if_empty(path: str) -> None:
    try:
        if os.path.getsize(path) == 0:
            os.remove(path)
    except OSError:
        pass


def enable(log_dir: str) -> str | None:
    """打开崩溃堆栈记录，返回这次的文件路径；打不开就返回 None（不影响启动）。"""
    global _file
    if _file is not None:
        return _file.name
    try:
        os.makedirs(log_dir, exist_ok=True)
        for old in glob.glob(os.path.join(log_dir, "crash_*.log")):
            _remove_if_empty(old)
        path = os.path.join(log_dir, f"crash_{datetime.now():%Y%m%d_%H%M%S}_{os.getpid()}.log")
        _file = open(path, "w", encoding="utf-8")
        faulthandler.enable(file=_file, all_threads=True)
    except Exception:
        _file = None
        return None

    def _close():
        global _file
        f, _file = _file, None
        if f is None:
            return
        try:
            faulthandler.disable()
            if f.tell() > 0:
                # Windows 上 faulthandler 在异常被接住之前就写了（比如 ctypes 读坏地址抛 OSError），
                # 进程其实没崩：注明，免得以后翻日志当成崩溃
                f.write(f"\n（{datetime.now():%H:%M:%S} 进程正常退出：上面记的是被程序接住的异常，不是崩溃）\n")
            f.close()
        except Exception:
            pass
        _remove_if_empty(path)

    atexit.register(_close)
    return path


# ══════════════════════════════════════
# 没接住的 Python 异常写进日志
# ══════════════════════════════════════
# 起因（2026-12-02）：/help 一回车就抛 AttributeError，界面上「按了没反应」，日志里一个字没有——
# 槽函数 / 事件过滤器里没接住的异常，Python 打到标准错误，pythonw 启动没有标准错误，就悄悄没了。
# 这里接管 sys.excepthook（主线程：Qt 的槽、事件处理）和 threading.excepthook（后台线程），
# 把完整报错写进日志，再交给原来的钩子（有控制台时照旧打印）。
# 同一处（异常类型 + 出错的文件和行）反复抛的——比如每次重绘都错——只记前 FULL_REPEATS 次完整堆栈，
# 之后每 EVERY_N 次记一行计数，日志不会被刷爆。

FULL_REPEATS = 3
EVERY_N = 100
_seen: dict = {}
_installed = False


def _where(tb) -> str:
    """出错的最深那一帧：文件名 + 行号（同一处反复出错按它认）。"""
    last = None
    while tb is not None:
        last = tb
        tb = tb.tb_next
    if last is None:
        return "?"
    code = last.tb_frame.f_code
    return f"{os.path.basename(code.co_filename)}:{last.tb_lineno}"


def log_uncaught(exc_type, exc, tb, where_from: str = "主线程") -> bool:
    """记一个没接住的异常；被去重压掉（只计数）返回 False。"""
    from .paths import logger
    key = (getattr(exc_type, "__name__", str(exc_type)), _where(tb))
    n = _seen.get(key, 0) + 1
    _seen[key] = n
    if n <= FULL_REPEATS:
        logger.error(f"没接住的异常（{where_from}）：{key[0]}: {exc}", exc_info=(exc_type, exc, tb))
        return True
    if n % EVERY_N == 0:
        logger.error(f"没接住的异常（{where_from}）又出现了：{key[0]} @ {key[1]}，累计 {n} 次")
    return False


def install_exception_logging() -> None:
    """装上两个钩子（重复调用不会套两层）。Ctrl+C（KeyboardInterrupt）不记，照旧交给原来的钩子。"""
    import sys
    import threading
    global _installed
    if _installed:
        return
    _installed = True
    prev_sys, prev_thread = sys.excepthook, threading.excepthook

    def _sys_hook(exc_type, exc, tb):
        if not issubclass(exc_type, KeyboardInterrupt):
            try:
                log_uncaught(exc_type, exc, tb)
            except Exception:
                pass
        prev_sys(exc_type, exc, tb)

    def _thread_hook(args):
        if args.exc_type is not None and not issubclass(args.exc_type, SystemExit):
            name = getattr(args.thread, "name", "") or "?"
            try:
                log_uncaught(args.exc_type, args.exc_value, args.exc_traceback, f"线程 {name}")
            except Exception:
                pass
        prev_thread(args)

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook
