"""只开一个灵犀：再点桌面图标 / 开始菜单时，把已经开着的窗口拿出来，不再开第二个。

两个进程同时开着同一套数据，会话和配置会互相覆盖。做法分两件：
- 谁是那一个：临时目录里的锁文件，开着它的句柄就是拿着锁。两次点击几乎同时也只有一个拿得到；进程没了系统关掉句柄，
  锁就没了。只靠命名管道不行——Windows 上同一个名字能挂两次。
- 叫它出来：拿到锁的进程挂一个命名管道，后来的进程连上去发一句 show，它拿出窗口再回一句 ok。

名字按数据目录区分：源码跑的（数据在项目里）和安装版（数据在 %APPDATA%\\灵犀）各管各的，
可以同时开。设置里的「立即重启」要先 release() 让出来，不然新进程会以为已经开着一个，自己退掉。

不用 Qt 的 QLockFile / QLocalServer，**但和它们认得彼此**：已经装着的旧版还用它们。锁文件的名字、内容，管道的名字、说的话都一样。
"""
import ctypes
import getpass
import hashlib
import os
import socket
import sys
import threading
import time

from .paths import logger

_MESSAGE = b"show"
_DONE = b"ok"           # 窗口拿出来了
_TIMEOUT_MS = 500
_DONE_MS = 3000
_HEAR_S = 2             # 连上来不说话的，等这么久就挂断

_lock = None            # 当前进程拿着的锁和挂着的管道（没拿到就是 None）
_server = None
_name = ""
_on_show = None

WINDOWS = sys.platform == "win32"
_BAD = ctypes.c_void_p(-1).value
if WINDOWS:
    from ctypes import wintypes as w
    _k = ctypes.WinDLL("kernel32", use_last_error=True)
    _k.CreateFileW.restype = _k.CreateNamedPipeW.restype = w.HANDLE
    _k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
    _k.CreateNamedPipeW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, ctypes.c_void_p]
    _k.ConnectNamedPipe.argtypes = [w.HANDLE, ctypes.c_void_p]
    _k.DisconnectNamedPipe.argtypes = _k.CloseHandle.argtypes = [w.HANDLE]
    _k.PeekNamedPipe.argtypes = [w.HANDLE, ctypes.c_void_p, w.DWORD, ctypes.c_void_p, ctypes.POINTER(w.DWORD), ctypes.c_void_p]
    _k.ReadFile.argtypes = _k.WriteFile.argtypes = [w.HANDLE, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.c_void_p]
    _k.DeleteFileW.argtypes = [w.LPCWSTR]
    _k.WaitNamedPipeW.argtypes = [w.LPCWSTR, w.DWORD]
_READ_WRITE = 0xC0000000


def server_name(data_dir: str) -> str:
    """同一用户、同一数据目录得到同一个名字。"""
    key = f"{getpass.getuser()}|{os.path.normcase(os.path.abspath(data_dir))}"
    return "lingxi-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


# ── 锁 ──

def _take_lock(name):
    """拿到了返回句柄。文件还在、但没人开着它，是上次没退干净留下的：删得掉就是没人要了。"""
    buf = ctypes.create_unicode_buffer(261)
    _k.GetTempPathW(261, buf)                    # 和 Qt 问的是同一个地方（tempfile 还会看 TMPDIR）
    path = os.path.join(buf.value, name + ".lock")
    for _ in range(3):
        # 只许别人读、不许删；句柄一关文件跟着没
        h = _k.CreateFileW(path, _READ_WRITE | 0x10000, 1, None, 1, 0x80 | 0x04000000, None)
        if h not in (None, _BAD):
            exe = os.path.splitext(os.path.basename(sys.executable))[0]
            text = f"{os.getpid()}\n{exe}\n{socket.gethostname()}\n\n\n".encode("utf-8")         # 同 QLockFile 写的那几行
            _k.WriteFile(h, text, len(text), ctypes.byref(w.DWORD()), None)
            return h
        if ctypes.get_last_error() not in (80, 183) or not _k.DeleteFileW(path):          # 80 / 183：已经有这个文件
            return None
    return None


# ── 管道 ──

def _hear(h, secs) -> bytes:
    """对方说的一句；这么久没说、挂断了是空的。"""
    n, end = w.DWORD(), time.monotonic() + secs
    while time.monotonic() < end:
        if not _k.PeekNamedPipe(h, None, 0, None, ctypes.byref(n), None):
            return b""
        if n.value:
            buf = ctypes.create_string_buffer(64)
            return buf.raw[:n.value] if _k.ReadFile(h, buf, 64, ctypes.byref(n), None) else b""
        time.sleep(0.01)
    return b""


def _tell(h, words):
    _k.WriteFile(h, words, len(words), ctypes.byref(w.DWORD()), None)


class _Server:
    """一个线程接人，每个来的另起一个线程答：连上来不说话的占不住别人。show(说完了叫谁)：到界面线程里把窗口拿出来。"""

    def __init__(self, name, show):
        self._path, self._show, self._over = "\\\\.\\pipe\\" + name, show, False
        self._h = self._make()
        if self._h is not None:
            self._thread = threading.Thread(target=self._run, name="single-instance", daemon=True)
            self._thread.start()

    def _make(self):
        # 两头都能说、按字节、不接别的电脑
        h = _k.CreateNamedPipeW(self._path, 3, 8, 255, 64, 64, 0, None)
        return None if h in (None, _BAD) else h

    @property
    def up(self) -> bool:
        return self._h is not None

    def _run(self):
        while not self._over:
            h = self._h
            if _k.ConnectNamedPipe(h, None) or ctypes.get_last_error() == 535:        # 535：在等之前就连上了
                self._h = None if self._over else self._make()          # 先把下一个挂好：后面的人别扑空
                if not self._over:
                    threading.Thread(target=self._answer, args=(h,), name="single-instance-answer", daemon=True).start()
                    h = None
            if h is not None:
                _k.CloseHandle(h)
            if self._h is None:
                return

    def _answer(self, h):
        try:
            if _hear(h, _HEAR_S).startswith(_MESSAGE):
                done = threading.Event()
                self._show(done.set)
                if done.wait(_DONE_MS / 1000):   # 界面卡住了就不回：对方会说「叫不应」
                    _tell(h, _DONE)
                    _hear(h, 1)                  # 等对方读完挂断：先关的话它可能还没读到
        except Exception:
            logger.exception("叫出窗口没做成")
        finally:
            _k.DisconnectNamedPipe(h)
            _k.CloseHandle(h)

    def close(self):
        self._over = True
        h = _k.CreateFileW(self._path, _READ_WRITE, 0, None, 3, 0, None)         # 自己连一下，把等着的那句叫醒
        if h not in (None, _BAD):
            _k.CloseHandle(h)
        self._thread.join(1)


# ── 对外 ──

def acquire(name: str, on_show) -> bool:
    """成为这个名字的那一个：拿锁、挂管道；别的进程发来 show 时调 on_show（在界面线程，就是现在这个线程）。

    已经有别的进程拿着返回 False；挂不上管道也返回 False（锁随即放掉，后来的照常启动）。"""
    global _lock, _server, _name, _on_show
    if not WINDOWS:
        return True
    lock = _take_lock(name)
    if lock is None:
        return False
    server = _Server(name, _caller(on_show))
    if not server.up:
        _k.CloseHandle(lock)
        return False
    _lock, _server, _name, _on_show = lock, server, name, on_show
    return True


def _caller(on_show):
    """管道线程 → 界面线程：窗口拿出来了再说做完了。"""
    from .loop import QUEUED, Object, Signal

    class Relay(Object):
        asked = Signal(object)

        def show(self, done):
            on_show()
            done()
    relay = Relay()
    relay.asked.connect(relay.show, QUEUED)
    return lambda done: relay.asked.emit(done)          # 连着 relay 一起拿住：只拿信号的话它马上没了


def notify_running(name: str, wait_s: float = 0.0, sure: bool = False) -> bool:
    """叫开着的那个把窗口拿出来，返回 True（调用方该退出了）；连不上返回 False。

    wait_s：那个进程可能刚拿到锁、管道还没挂上，在这段时间里反复连。
    sure：要它回一句「拿出来了」才算。它卡死了照样连得上，只是没人理。"""
    if not WINDOWS:
        return False
    path, deadline = "\\\\.\\pipe\\" + name, time.monotonic() + wait_s
    busy = time.monotonic() + max(wait_s, 5)
    while True:
        h = _k.CreateFileW(path, _READ_WRITE, 0, None, 3, 0, None)
        if h not in (None, _BAD):
            break
        if ctypes.get_last_error() == 231 and _k.WaitNamedPipeW(path, _TIMEOUT_MS) and time.monotonic() < busy:      # 正忙着接别人
            continue
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    try:
        # 用户刚点了图标，前台权在这个进程手里；不交出去的话，那边拿出窗口只会让任务栏按钮闪一下
        ctypes.windll.user32.AllowSetForegroundWindow(-1)   # ASFW_ANY
    except Exception:
        pass
    try:
        _tell(h, _MESSAGE)
        got = _hear(h, _DONE_MS / 1000 if sure else 1)       # 不要准信的也等一下：没读走就挂断，那边会收不到
        return got.startswith(_DONE) or not sure
    finally:
        _k.CloseHandle(h)


def release():
    """让出名字（重启前、退出时）。之后再启动的进程会成为新的那一个。"""
    global _lock, _server
    if _server is not None:
        _server.close()
        _server = None
    if _lock is not None:
        _k.CloseHandle(_lock)
        _lock = None


def reacquire() -> bool:
    """release 之后又不退出了（重启没拉起新进程）：把名字拿回来。"""
    return bool(_name) and _lock is None and acquire(_name, _on_show)
