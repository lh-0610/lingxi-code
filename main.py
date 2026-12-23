import sys
import os
import ctypes


# 命令行无界面运行：python main.py -p "任务" …（见 src/cli.py）。放在最前面——
# 下面的 Qt 环境变量和窗口代码一概不碰，跑完一个任务就退出
if __name__ == "__main__" and len(sys.argv) > 1:
    from src.cli import wants_cli as _wants_cli
    if _wants_cli(sys.argv[1:]):
        from src.cli import main as _cli_main
        sys.exit(_cli_main(sys.argv[1:]))

# 消息区用网页版原型（src/ui/web_message_view.py）；不带这个参数还是 Qt 版
if __name__ == "__main__" and "--web-chat" in sys.argv:
    sys.argv.remove("--web-chat")
    os.environ["LINGXI_WEB_CHAT"] = "1"

# 设置独立 AppID（Windows 任务栏图标）
try:
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("lingxi.ai.desktop")
except Exception:
    pass

# 高 DPI 清晰渲染
os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "1"
os.environ["QT_SCALE_FACTOR_ROUNDING_POLICY"] = "PassThrough"


def _use_rhi_compositing() -> bool:
    """主窗口一开始就走 GPU 合成（QT_WIDGETS_RHI）。不这样的话，第一次嵌入浏览器页面时
    Qt 会把主窗口的原生句柄销毁重建（实测句柄变了）：窗口闪一下，自绘标题栏加回去的窗框样式
    也跟着丢（拖边改大小、贴边分屏失效）。设置里选「使用系统标题栏」时一并退回原来的方式。"""
    if sys.platform != "win32" or "QT_WIDGETS_RHI" in os.environ:
        return False
    try:
        import json
        from src.paths import CONFIG_PATH
        with open(CONFIG_PATH, encoding="utf-8-sig") as f:
            return not bool(json.load(f).get("native_title_bar", False))
    except Exception:
        return True


if _use_rhi_compositing():
    os.environ["QT_WIDGETS_RHI"] = "1"

from PySide6.QtWidgets import QApplication  # noqa: E402  上面先定渲染方式的环境变量
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QFont, QIcon  # noqa: E402

# 兼容 PyInstaller 打包：打包后资源位于 sys._MEIPASS
if getattr(sys, "frozen", False):
    BASE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

if __name__ == "__main__":
    # 崩溃（Qt / PySide 里的访问违例）时把所有线程的 Python 堆栈写进 logs/crash_*.log
    try:
        from src import crash_log as _crash_log
        from src.paths import LOG_DIR as _LOG_DIR
        _crash_log.enable(_LOG_DIR)
        # 界面里没接住的 Python 异常（槽函数、事件处理、后台线程）写进日志：pythonw 启动没有标准错误，
        # 不记就悄悄没了，只看得到「点了没反应」
        _crash_log.install_exception_logging()
    except Exception:
        pass
    # pythonw / 打包版没有控制台：起 git、命令这类控制台程序时别每次闪黑框（见 win_subprocess）
    try:
        from src import win_subprocess as _win_subprocess
        _win_subprocess.install()
    except Exception:
        pass
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    # WebEngine 要求共享 OpenGL 上下文，必须在 QApplication 创建前设（§11.2）
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
    # 侧栏浏览器转码视频用的 lxmedia: 协议：要在任何 QtWebEngine 对象之前登记（见 browser/media.py）
    try:
        from src.browser import media as _media
        _media.register_scheme()
    except Exception:
        pass
    app = QApplication(sys.argv)
    # 垃圾回收只在主线程做：后台线程里回收会销毁正在画的界面对象，进程直接崩（见 main_thread_gc）
    from src.ui import main_thread_gc
    main_thread_gc.install(app)

    # 只开一个：已经有一个在跑，就把它的窗口叫出来，自己退出。放在加载界面之前——界面要好几秒，
    # 这期间再点图标的那一下也得认出来；窗口还没建好时收到的请求不用管，它马上就会自己出来。
    from src import single_instance
    from src.paths import APP_DIR
    _instance_name = single_instance.server_name(APP_DIR)
    _main_window = []
    if not single_instance.acquire(_instance_name, lambda: _main_window and show_window(_main_window[0])):
        # 已经有一个拿着锁（可能刚启动、还没挂上服务，等它一会儿）
        if single_instance.notify_running(_instance_name, wait_s=5):
            sys.exit(0)
        # 拿着锁却叫不应（卡死了？）：照常启动，总比点了没反应强

    from src.ui import ChatUI
    from src.ui.fonts import ui_font
    from src.floating import create_tray, show_window

    app_font = ui_font(13)
    app_font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    app_font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    app.setFont(app_font)

    # 设置应用图标
    icon_path = os.path.join(BASE_DIR, "icon.ico")
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))

    # 不让最后一个可见窗口关闭时整个 app 退出，由系统托盘维持后台
    app.setQuitOnLastWindowClosed(False)

    window = ChatUI()
    window._hide_on_close = True  # 关闭按钮 → 隐藏而非退出
    window.show()
    _main_window.append(window)

    # 系统托盘（关窗后维持后台，双击唤起）
    tray = create_tray(app, window, icon_path=icon_path if os.path.exists(icon_path) else None)

    # 启动 Telegram 遥控轮询（config 启用 + bot token 齐备时自动生效）
    from src.telegram_poll import start as _tg_poll_start, shutdown as _tg_poll_shutdown
    _tg_poll_start()

    # 上次异常退出的话，可能留着灵犀自己启动的、看不见的 Office：核对是自己的才结束（见 office_host）
    def _clean_office_leftovers():
        try:
            from src.office_host import cleanup_leftovers
            cleanup_leftovers()
        except Exception:
            pass
    import threading
    threading.Thread(target=_clean_office_leftovers, name="office-leftovers", daemon=True).start()

    # 退出前清理后台命令和各类子进程，避免端口残留
    def _cleanup_on_exit():
        # 先让出单实例的名字：下面的清理要好几秒，这期间再点图标该开一个新的，
        # 而不是去叫一个正在退出的进程
        single_instance.release()
        # 停止所有后台命令（dev server / watch 等）
        try:
            from src.tools import stop_all_background
            stop_all_background(shutdown=True)
        except Exception:
            pass
        # 看不见的 Office 实例（转文档用的）：让它们退出，没用过就不导入
        try:
            _office = sys.modules.get("src.office_host")
            if _office is not None:
                _office.shutdown()
        except Exception:
            pass
        # 会话结束时的钩子（SessionEnd）：当场跑完，每个钩子封顶几秒，别让退出卡住
        try:
            from src.hooks import session_end_all
            session_end_all("exit")
        except Exception:
            pass
        # 关闭 LSP 客户端（释放 pyright/pylsp 子进程）
        try:
            from src.lsp_client import shutdown as _lsp_shutdown
            _lsp_shutdown()
        except Exception:
            pass
        # 关闭 MCP 守护线程（释放 Server-Process 子进程）
        try:
            from src.mcp_client import shutdown as _mcp_shutdown
            _mcp_shutdown()
        except Exception:
            pass
        # 停止 Telegram 遥控轮询
        try:
            _tg_poll_shutdown()
        except Exception:
            pass
        # worktree 隔离区由用户显式恢复/丢弃，退出时保留以避免丢失改动。
    app.aboutToQuit.connect(_cleanup_on_exit)

    sys.exit(app.exec())
