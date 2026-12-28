"""不起 Electron 的窗口：真的 ShellApp，外壳那头是假的，只记下后台说了什么。测规则、测「发给网页什么」用它，快；
要看网页真画成什么样、真点真打字的用 live_page.py。"""
import contextlib
import json

import pytest

from src import agent, loop, pdf_web, state, tools_connect
from src.loop import loop as thread


class Wire:
    """外壳那头：记下后台说了什么。"""

    def __init__(self):
        self.first_page, self.said = "page-one", []

    def send(self, line):
        assert "\n" not in line, "一条就是一行"
        self.said.append(json.loads(line))

    def tell(self, **words):
        self.send(json.dumps(words, ensure_ascii=False))

    def ops(self, name):
        return [op for m in self.said for op in m.get("ops", ()) if op[0] == name]

    def told(self, key):
        return [m[key] for m in self.said if key in m]


def spin(until, ms=5000, what=""):
    wait, over = loop.EventLoop(), loop.Timer(singleShot=True, interval=ms)
    over.start()
    while not until():
        assert over.isActive(), f"等不到：{what}"
        loop.Timer.singleShot(5, wait.quit)
        wait.exec()


def open_window():
    """给夹具用：`yield from open_window()`。`w.wire` 是假外壳：ops(操作名) 发给网页的，told(键) 说给外壳的。"""
    mp = pytest.MonkeyPatch()
    from src import mcp_client, models, tools
    from src.browser import shell_engine
    from src.shell.app import ShellApp
    from src.ui import dialogs, shell_clipboard, shell_files
    mp.setattr(shell_clipboard, "quiet", True)           # 不碰用户的剪贴板

    def _forbidden(*a, **k):
        raise AssertionError("测试不许调用真实模型")
    mp.setattr(models, "_create_llm", _forbidden)
    mp.setattr(mcp_client, "init_mcp", lambda: None)
    mp.setattr(tools, "get_mcp_tools", lambda: [])
    mp.setattr(agent, "_BOUND_LLM_CACHE", {})
    mp.setattr(ShellApp, "_show_current_model_config_warning", lambda self: None)
    wire = Wire()
    w = ShellApp(wire)
    w.wire = wire
    w.resize(1100, 760)
    w.show()
    yield w
    shell_files.uninstall()
    tools_connect.install()
    shell_engine.uninstall()
    dialogs.page = pdf_web.outside = None
    if state.ui_ref is w:
        state.ui_ref = None
    w.chat_area.shutdown()
    w.hide()
    w.deleteLater()
    thread.spin_once()
    mp.undo()


one_window = contextlib.contextmanager(open_window)      # 自己定什么时候开、什么时候收：`with one_window() as w:`


def post(w, page=None, **event):
    """网页发回来的一条。"""
    w.heard(json.dumps({"n": w.chat_area._page_id if page is None else page, "post": json.dumps(event, ensure_ascii=False)}))


def ready(w):
    """页面加载好了。"""
    w.chat_area._load()
    post(w, t="ready")
