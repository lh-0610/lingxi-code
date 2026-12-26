"""Electron 在哪，和命令行无界面运行（main.py -p）用的那个不露面的 Electron：侧栏浏览器的工具、出 PDF 都交给它。

- **用到才起**（`engine` / `printer`）：不开网页、不出 PDF 的任务一点不多花。
- **和窗口版各过各的**：每次运行一个临时文件夹当它的数据目录，网站的数据只在内存里，看不见灵犀窗口里登录着的，也不碰用户的剪贴板
  （electron/headless.ts）。
- **收尾**（`stop`）：先说一声再合上管道，等它退，删掉临时文件夹。父进程被直接杀掉时来不及说，它自己发现管道断了：收掉网页、退出，
  临时文件夹由它留的一个帮手删。连帮手也被一起杀掉的，下次起的时候扫掉（`_sweep`）。
- **标准输出是干净的**：它说的话、内核自己打的字都走单独的管道，后一种只进灵犀的日志。

没有 Electron、版本不是核对过的那个：说明用不了，别的照常。不下载任何东西。
"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque

from .paths import logger

VERSION = "45.8.0"               # 核对过的版本（installer/build_shell.py 另核对 exe 的校验值）
ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
START_S, QUIT_S = 30, 8
_PREFIX = "lingxi_browser_"

_app = None                      # 开着的那一个
_over = False                    # 进程要退了，不再起新的
started = 0                      # 起过几个
_lock = threading.RLock()


def find() -> str:
    """electron.exe 在哪；没有返回空串。先找用户目录的 .lingxi/electron/<版本>/，再找仓库上层的 .claude/tools/electron/<版本>/；
    别处的用环境变量 LINGXI_ELECTRON 指（指了没有的就是不用）。"""
    given = os.environ.get("LINGXI_ELECTRON")
    if given:
        return given if os.path.isfile(given) else ""

    def inside(tools):
        for version in sorted(os.listdir(tools), reverse=True) if os.path.isdir(tools) else ():
            exe = os.path.join(tools, version, "electron.exe")
            if os.path.isfile(exe):
                return exe
        return ""
    if home := inside(os.path.join(os.path.expanduser("~"), ".lingxi", "electron")):
        return home
    at = ROOT
    while True:
        if exe := inside(os.path.join(at, ".claude", "tools", "electron")):
            return exe
        if os.path.dirname(at) == at:
            return ""
        at = os.path.dirname(at)


def usable() -> str:
    """找得到、而且是核对过的版本。"""
    exe = find()
    if not exe or sys.platform != "win32" or not os.path.isfile(os.path.join(ROOT, "electron", "dist", "headless.js")):
        return ""
    try:
        with open(os.path.join(os.path.dirname(exe), "version"), encoding="utf-8") as f:
            version = f.read().strip().lstrip("v")
    except OSError:
        version = ""
    if version != VERSION:
        logger.info(f"Electron 是 {version or '不知道哪个版本'}，不是核对过的 {VERSION}，不用它")
        return ""
    return exe


class _App:
    def __init__(self, exe):
        _sweep()
        self.folder = tempfile.mkdtemp(prefix=f"{_PREFIX}{os.getpid()}_")
        self.engine = self.printer = None
        self._lock, self._up, self._leaving, self._gone = threading.Lock(), threading.Event(), False, False
        atexit.register(self.close)              # 收到一半又被 Ctrl+C 打断的，退出前补上
        env = {k: v for k, v in os.environ.items() if k != "ELECTRON_RUN_AS_NODE"}
        env["LX_HEADLESS"] = json.dumps({"data": self.folder, "parent": os.getpid()})
        self._words = deque(maxlen=5)            # 内核自己打的字，最后几句。不写成文件：它留的帮手会继承那个句柄，文件夹就删不掉
        # 自己一组、没有控制台：Ctrl+C 只到我们这儿，由我们来收
        self.p = subprocess.Popen([exe, os.path.join(ROOT, "electron", "dist", "headless.js")], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  cwd=ROOT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        for job in (self._read, self._overhear):
            threading.Thread(target=job, name="headless-electron", daemon=True).start()

    def wait_up(self):
        from . import state
        end = time.monotonic() + START_S
        while not self._up.wait(0.1):
            if state.stop_flag:
                raise RuntimeError("已停止：用户停止了生成。")
            if self.p.poll() is not None or time.monotonic() > end:
                raise RuntimeError(f"浏览器用的 Electron 没起来{self._last_words()}")

    def _last_words(self) -> str:
        return f"：{self._words[-1][:200]}" if self._words else ""

    def _overhear(self):
        for line in self.p.stderr:
            if said := line.decode("utf-8", "replace").strip():
                self._words.append(said)
                logger.debug(f"Electron：{said[:500]}")

    def tell(self, **words):
        with self._lock:
            try:
                self.p.stdin.write(json.dumps(words, ensure_ascii=False).encode() + b"\n")
                self.p.stdin.flush()
            except (OSError, ValueError):
                pass                             # 已经没了：_read 那边会说

    def _read(self):
        for line in self.p.stdout:
            if not line.startswith(b"{"):
                continue
            try:
                words = json.loads(line)
                if "site" in words:
                    if self.engine is not None:
                        self.engine.hear(words["site"])
                elif "printed" in words:
                    if self.printer is not None:
                        self.printer.done(words["printed"], words)
                elif "up" in words:
                    self._up.set()
            except Exception:
                logger.exception("Electron 说的话没处理成")
        _lost(self)

    def close(self):
        """说一声、合上管道、等它退；没反应就结束它。最后删掉临时文件夹。"""
        self._leaving = True
        if self._gone:
            return
        if self.engine is not None:
            self.engine.shutdown()
        if self.printer is not None:
            self.printer.shut()
        self.tell(bye=True)
        try:
            self.p.stdin.close()
        except OSError:
            pass
        try:
            self.p.wait(QUIT_S)
        except subprocess.TimeoutExpired:
            _kill(self.p)
        for _ in range(20):                      # 子进程比主进程晚一点点放手
            shutil.rmtree(self.folder, ignore_errors=True)
            if not os.path.exists(self.folder):
                break
            time.sleep(0.1)
        else:
            logger.warning(f"浏览器的临时文件夹没删干净：{self.folder}")
        self._gone = True
        atexit.unregister(self.close)


def _kill(p):
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, stdin=subprocess.DEVNULL, check=False)
    try:
        p.wait(5)
    except subprocess.TimeoutExpired:
        logger.warning("浏览器用的 Electron 没能结束")


def _running() -> _App:
    """开着的那一个；没开就开。起不来抛 RuntimeError。"""
    global _app, started
    with _lock:
        if _app is None:
            exe = "" if _over else usable()
            if not exe:
                raise RuntimeError("正在退出" if _over else f"这台机器上没有能用的 Electron（要 {VERSION}），开不了网页、出不了 PDF")
            made = _App(exe)
            started += 1
            try:
                made.wait_up()
            except BaseException:
                made.close()
                raise
            _app = made
        return _app


def engine():
    """给 bridge.get_bridge()：侧栏浏览器的那一套（shell_engine.ShellBridge）。"""
    from .browser import page, shell_engine
    app = _running()
    with _lock:
        if app.engine is None:
            app.engine = shell_engine.ShellBridge(lambda words: app.tell(site=words))
        page.use_engine(app.engine)          # 每次都登记：登记被放掉过（shell_engine.uninstall）的话，关浏览器会什么也不做
        return app.engine


def printer(html, setup, timeout, stopped):
    """pdf_web.outside。"""
    from .shell_print import ShellPrinter
    try:
        app = _running()
    except RuntimeError as e:
        return None if stopped() else {"error": str(e), "blocked": []}
    with _lock:
        if app.printer is None:
            app.printer = ShellPrinter(app.tell, app.folder)
    return app.printer(html, setup, timeout, stopped)


def frames(video, start, end, count, wide, timeout, stopped):
    """视频抽帧（video_frames.py），命令行 -p 用。"""
    from .shell_print import ShellPrinter
    try:
        app = _running()
    except RuntimeError as e:
        return None if stopped() else {"error": str(e)}
    with _lock:
        if app.printer is None:
            app.printer = ShellPrinter(app.tell, app.folder)
    return app.printer.frames(video, start, end, count, wide, timeout, stopped)


def _lost(app):
    """它没了：等着的都放掉。不是我们关的，下次用到再起一个。"""
    global _app
    if app._leaving:
        return
    logger.warning(f"浏览器用的 Electron 没了{app._last_words()}")
    with _lock:
        if _app is app:
            _app = None
    from .browser import bridge, page
    if app.engine is not None:
        bridge.use(None)
        page.use_engine(None)
        page._browser = None
    app.close()


def stop():
    """进程要退了：关掉，之后也不再起（没停下来的工作线程可能还在要）。没起过就什么都不做。"""
    global _app, _over
    _over = True
    with _lock:
        app, _app = _app, None
    if app is not None:
        app.close()


def _sweep():
    """上回连帮手一起被杀掉、没来得及删的临时文件夹：起它的那个进程已经不在了的才删。"""
    root = tempfile.gettempdir()
    for name in os.listdir(root):
        if name.startswith(_PREFIX):
            pid = name.removeprefix(_PREFIX).partition("_")[0]
            if pid.isdigit() and not _alive(int(pid)):
                shutil.rmtree(os.path.join(root, name), ignore_errors=True)


def _alive(pid) -> bool:
    import ctypes
    k = ctypes.windll.kernel32
    k.OpenProcess.restype, k.CloseHandle.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
    h = k.OpenProcess(0x1000, False, pid)
    if not h:
        return False
    code = ctypes.c_ulong()
    k.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
    k.CloseHandle(h)
    return code.value == 259
