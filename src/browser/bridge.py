"""侧栏浏览器：工具从哪里叫它。一个进程只有一个，见 shell_engine.ShellBridge。

- 窗口里：外壳启动时装上（shell_engine.install）。
- 命令行无界面运行（-p）、评测：用到才起一个不露面的 Electron（electron_app.py）；没有 Electron 时这一步报错，说明用不了。
"""
import threading

_bridge = None
_bridge_lock = threading.Lock()


def use(b):
    """换上这一个；None 放掉。"""
    global _bridge
    with _bridge_lock:
        _bridge = b


def get_bridge():
    """哪个线程都能叫。"""
    global _bridge
    with _bridge_lock:
        if _bridge is None:
            from src import electron_app
            _bridge = electron_app.engine()
        return _bridge


def shutdown():
    """进程要退出了。"""
    if _bridge is not None:
        _bridge.shutdown()
