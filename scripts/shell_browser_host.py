"""测试用：起一个只有侧栏浏览器的小外壳（shell_browser_host/main.js），把灵犀的浏览器换成 Electron 这一套。

窗口在所有屏幕外面、不要焦点、静音。工具、桥、页面状态都是真的，只是没有灵犀的界面。
"""
import json
import os
import subprocess
import sys
import threading

from PySide6.QtCore import QSize

import run_shell
from src.browser import page, shell_engine

HERE = os.path.dirname(os.path.abspath(__file__))
EXE = run_shell.electron()


class Host:
    def __init__(self, data, scale=1):
        self.data = str(data)
        env = {**os.environ, "LX_HOST": json.dumps({"data": self.data, "scale": scale})}
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002)          # 崩了也别弹「应用程序错误」
        self.p = subprocess.Popen([EXE, os.path.join(HERE, "shell_browser_host")], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=open(os.path.join(self.data, "host.log"), "ab"))
        self._n, self._got, self._new = 0, {}, threading.Condition()
        self._lock = threading.Lock()
        self.said = []                       # 说给浏览器听的，按先后
        self.up = threading.Event()
        self.engine = shell_engine.install(self.tell)
        threading.Thread(target=self._read, daemon=True).start()
        assert self.up.wait(20), "小外壳没起来"

    def _write(self, words):
        with self._lock:
            if not self.p.stdin.closed:          # 收掉以后才说的没人听，和真的管道一样
                self.p.stdin.write(json.dumps(words, ensure_ascii=False).encode() + b"\n")
                self.p.stdin.flush()

    def tell(self, words):
        self.said.append(words)
        self._write({"site": words})

    def _read(self):
        for line in self.p.stdout:
            if not line.startswith(b"{"):
                continue
            words = json.loads(line)
            if "site" in words:
                self.engine.hear(words["site"])
            elif "up" in words:
                self.up.set()
            else:
                with self._new:
                    self._got[words["id"]] = words
                    self._new.notify_all()
        self.engine.shutdown()

    def run(self, code, secs=15):
        """在主进程里跑一段：browser（浏览器）、win、session、app、focus（键盘进出网页的记录）都够得着。要 return 才有结果。"""
        with self._new:
            self._n += 1
            n = self._n
            self._write({"id": n, "code": code})
            assert self._new.wait_for(lambda: n in self._got, secs), f"小外壳没回答：{code}"
            msg = self._got.pop(n)
        assert "error" not in msg, msg["error"]
        return msg["got"]

    def page_js(self, code):
        """在当前网页自己的环境里跑（和网站的脚本一样）。"""
        return self.run(f"return browser.tab.web.executeJavaScript({json.dumps(code)}, false)")

    def end(self):
        try:
            self.p.stdin.close()
            self.p.wait(10)
        except Exception:
            self.p.kill()
            self.p.wait(5)
        shell_engine.uninstall()


class _Window:
    """view.window()、view.parentWidget()：旧用例拿它最小化窗口、核对网页没被挪走。"""

    def __init__(self, host):
        self._host = host

    def showMinimized(self):
        self._host.run("win.minimize(); browser.push(); return 1")

    def showNormal(self):
        self._host.run("win.restore(); browser.push(); return 1")


class PanelView(shell_engine._View):
    """旧用例拿 view 当 Qt 控件用：显示、藏起来、改大小。这里换成说给外壳听「网页露在哪」。"""

    host = None

    def __init__(self):
        self._size, self._placed, self._window = (640, 480), False, _Window(self.host)

    def _place(self):
        b = page._browser
        self._placed = True
        self.host.engine.place({"tab": b.current_id, "box": [0, 0, *self._size], "page": [0, 0, *self._size]})
        self.host.run("browser.push(); return 1")

    def resize(self, w, h):
        self._size = (w, h)
        if self._placed:
            self._place()

    def show(self):
        self._place()
        self.host.run("const t = browser.tab; await t.painted(); await t.cdp('Emulation.setFocusEmulationEnabled', { enabled: true })")

    def hide(self):
        self._placed = False
        self.host.engine.place(None)
        self.host.run("browser.push(); return 1")

    def isHidden(self):
        return not self._placed

    def activateWindow(self):
        pass

    setFocus = activateWindow

    def window(self):
        return self._window

    parentWidget = window

    def size(self):
        return QSize(*self._size)

    def width(self):
        return self._size[0]

    def height(self):
        return self._size[1]


class PanelPage:
    """旧用例拿 page 当用户在面板里的操作用：点停止、点链接、要离开。"""

    host = None

    class WebAction:
        Stop = "stop"

    def triggerAction(self, _stop):
        self.host.run("browser.tab.web.stop(); return 1")

    def load(self, qurl):
        self.host.run(f"browser.tab.web.loadURL({json.dumps(qurl.toString())}).catch(() => {{}}); return 1")

    def allow_leave(self):
        self.host.run("browser.tab.leaving(); return 1")

    @property
    def lx_loading(self):
        return page._browser.current.loading


def pretend_qt(monkeypatch, host):
    """旧用例直接碰的那几个 Qt 名字，换成这边的意思。"""
    monkeypatch.setattr(PanelView, "host", host)
    monkeypatch.setattr(PanelPage, "host", host)
    monkeypatch.setattr(shell_engine, "_View", PanelView)
    monkeypatch.setattr(shell_engine.ShellBrowser, "page", property(lambda _self: PanelPage()), raising=False)
    monkeypatch.setattr(shell_engine.ShellBrowser, "console_sink", property(lambda _self: host.run("return browser.tab.sink")), raising=False)
    monkeypatch.setattr(shell_engine.ShellBridge, "_open_started",
                        property(lambda _self: page._browser is not None and page._browser.current.loading, lambda *_a: None), raising=False)
    monkeypatch.setattr(shell_engine.ShellBridge, "_pending", property(lambda self: list(self._waiting), lambda *_a: None), raising=False)
    for name in ("_open_started", "_pending"):
        host.engine.__dict__.pop(name, None)     # 建的时候写在对象自己身上的，会挡住上面这两个
