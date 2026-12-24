"""外壳（Electron）起的后台：python -m src.shell_main --page 编号 --scale 1.5 --size 1200 820。

整个应用照跑，窗口不出来（offscreen），界面在外壳里（见 ui/shell_view.py）。只由 electron/main.js 起；自己试用
scripts/run_shell.py。

**外壳没了就跟着退**：管道一断，等着点的卡全按没同意处理，正在跑的停下，起过的子进程收掉。十秒还没退完就直接结束；
万一这个进程自己先没了，win_job 让系统把它起的一起收掉。
"""
import argparse
import gc
import importlib.abc
import json
import os
import sys
import threading

GIVE_UP_S = 10               # 断线以后最多收拾多久


class _NoWebEngine(importlib.abc.MetaPathFinder):
    """外壳里不许把 QtWebEngine 也带起来（多占上百 MB，画了也没人看得见）。谁要用就当没装，走各处现成的「没装」那条路。"""

    def find_spec(self, name, path=None, target=None):
        if name.startswith("PySide6.QtWebEngine"):
            raise ImportError(f"外壳里不用 {name}")


def _parse(argv):
    p = argparse.ArgumentParser()
    p.add_argument("--page", default="")
    p.add_argument("--scale", type=float, default=1.0)
    p.add_argument("--size", type=int, nargs=2, default=(1200, 820))
    p.add_argument("--quiet", action="store_true", help="自动检查用：不碰系统剪贴板")
    return p.parse_args(argv)


def main(argv=None) -> int:
    from . import shell_pipe, win_job
    fds = shell_pipe.take_stdio()                # 最先做：后面谁打印都不能混进去
    args = _parse(argv)
    win_job.bind()
    win_job.go_last()
    sys.meta_path.insert(0, _NoWebEngine())

    from . import crash_log, win_subprocess
    from .paths import APP_DIR, LOG_DIR, logger
    crash_log.enable(LOG_DIR)
    crash_log.install_exception_logging()
    win_subprocess.install()

    from PySide6.QtCore import QObject, Qt, QTimer, Signal
    from PySide6.QtWidgets import QApplication
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    os.environ["QT_SCALE_FACTOR"] = str(args.scale)
    app = QApplication(["lingxi", "-platform", "offscreen"])       # 用参数、不用环境变量：灵犀替用户跑的 Qt 程序不能也看不见
    del os.environ["QT_SCALE_FACTOR"]
    app.setQuitOnLastWindowClosed(False)
    gc.disable()                                # 等下面 main_thread_gc 接手：回收只在界面线程做

    class Wire(QObject):
        """界面线程这头。收到的话在界面线程里按先后处理，「断了」排在它前面那些后面。"""
        heard, lost = Signal(str), Signal(str)
        first_page = args.page
        site = None                              # 侧栏浏览器（browser/shell_engine.py），窗口建的时候装上

        def tell(self, **words):
            self.send(json.dumps(words, ensure_ascii=False))

        def send(self, line):
            pipe.send(line)

    wire = Wire()

    def on_lost(why):
        if wire.site is not None:
            wire.site.shutdown()                 # 等着网页回话的都不等了

        def too_late():
            logger.error(f"外壳断开 {GIVE_UP_S} 秒还没退完，直接结束")
            win_job.die(1)
        t = threading.Timer(GIVE_UP_S, too_late)
        t.daemon = True
        t.start()
        wire.lost.emit(why)

    def on_line(line):
        # 侧栏浏览器的不绕界面线程：等它的是工作线程，界面忙着也不耽误
        if line.startswith('{"site":'):
            if wire.site is not None:
                wire.site.hear(json.loads(line)["site"])
        else:
            wire.heard.emit(line)

    pipe = shell_pipe.Pipe(fds, on_line, on_lost)

    from . import single_instance
    if not single_instance.acquire(single_instance.server_name(APP_DIR), lambda: wire.tell(front=True)):
        # 多半是 Qt 版开着：把它的窗口叫出来，这边自己退（同 main.py）。叫不应就说清楚，绝不两个同时用一份数据
        pipe.start()
        came = single_instance.notify_running(single_instance.server_name(APP_DIR), wait_s=5, sure=True)
        wire.tell(refused="已经有一个灵犀在用这份数据了（刚打开的还没准备好，或者卡住了）。先把它退出再开。", came=came)
        QTimer.singleShot(300, app.quit)
        app.exec()
        return 3

    # 从这里起才加载界面和各家模型的 SDK（十来秒）：上面「已经开着一个」要马上说得出来
    from .ui import main_thread_gc
    main_thread_gc.install(app)
    from .ui.fonts import ui_font
    from .ui import shell_clipboard
    from .ui.shell_view import ShellUI
    shell_clipboard.quiet = args.quiet
    app.setFont(ui_font(13))
    window = ShellUI(wire)
    window.resize(*args.size)
    window.show()
    wire.heard.connect(window.heard, Qt.ConnectionType.QueuedConnection)
    wire.lost.connect(window.close_down, Qt.ConnectionType.QueuedConnection)
    app.aboutToQuit.connect(lambda: _clean_up(single_instance))
    pipe.start()

    from .office_host import cleanup_leftovers
    threading.Thread(target=cleanup_leftovers, name="office-leftovers", daemon=True).start()
    return app.exec()


def _clean_up(single_instance):
    """收掉起过的子进程。顺序和 main.py 的 _cleanup_on_exit 一样。"""
    import time

    from . import session, win_job
    from .paths import logger
    single_instance.release()

    def quietly(step):
        try:
            step()
        except Exception:
            logger.exception("退出收尾有一步没做成")

    def background():
        from .tools import stop_all_background
        stop_all_background(shutdown=True)

    def office():
        if "src.office_host" in sys.modules:
            sys.modules["src.office_host"].shutdown()

    def hooks():
        from .hooks import session_end_all
        session_end_all("exit")

    def lsp():
        from .lsp_client import shutdown
        shutdown()

    def mcp():
        from .mcp_client import shutdown
        shutdown()

    for step in (background, office, hooks, lsp, mcp):
        quietly(step)
    # 前台那条命令由 worker 看到停止标志自己收；等它一下。收不完就不放手，让系统跟着一起结束
    workers = [w for s in session.live_sessions() if (w := getattr(s, "last_worker", None)) is not None]
    until = time.monotonic() + 3
    for w in workers:
        w.join(max(0, until - time.monotonic()))
    if not any(w.is_alive() for w in workers):
        win_job.let_go()


if __name__ == "__main__":
    # 收尾照 main.py 走 sys.exit；真卡住了有 on_lost 的定时和外壳那边兜着
    sys.exit(main())
