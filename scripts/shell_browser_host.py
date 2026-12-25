"""测试用：起一个只有侧栏浏览器的小外壳（shell_browser_host/main.js）。

窗口在所有屏幕外面、不要焦点、静音。工具、桥、页面状态都是真的，只是没有灵犀的界面：面板开没开、多大由 Host.show / hide 说。
各文件的 host 夹具写 `yield from shell_browser_host.start(目录)`，没有 Electron 就跳过。
"""
import json
import os
import subprocess
import sys
import threading

import pytest

import run_shell
from src.browser import page, shell_engine

HERE = os.path.dirname(os.path.abspath(__file__))
EXE = run_shell.electron() if sys.platform == "win32" else ""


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

    # ── 当作面板 ──

    def show(self, w=640, h=480):
        """面板开着、网页那块这么大；画出来了才回来。"""
        self.engine.place({"tab": page.current_tab_id(), "box": [0, 0, w, h], "page": [0, 0, w, h]})
        self.run("browser.push(); await browser.tab.painted(); browser.push()")

    def hide(self):
        """面板收着。"""
        self.engine.place(None)
        self.run("browser.push()")

    def where(self):
        """网页这会儿摆在哪：[在灵犀的窗口里没有, 宽, 高, 露没露着]。"""
        return self.run("const { width, height } = browser.tab.view.getBounds(); return [browser.tab.in === win, width, height, browser.tab.box.getVisible()]")

    def end(self):
        try:
            self.p.stdin.close()
            self.p.wait(10)
        except Exception:
            self.p.kill()
            self.p.wait(5)
        shell_engine.uninstall()


def start(folder, **kw):
    """给夹具用：`yield from start(目录)`。"""
    if not EXE:
        pytest.skip("没有 electron.exe")
    h = Host(folder, **kw)
    yield h
    h.end()
