"""测界面用的底座：**真页面开在 Electron 里**（屏幕外、不出声、不抢焦点、不碰剪贴板），窗口（shell/app.py 的 ShellApp）在测试进程里，
用例能直接看、直接换它里面的东西。真的后台进程那一整套在 test_shell_electron.py。

外壳以为自己起了后台，其实起的是 page_relay.py，把话原样转到这里。`js`、鼠标、按键也走这一根管道：发过去的操作先画完、
页面报的事先处理完，才轮到它们。

一个文件用一个窗口（`window`，module 级），用例之间收拾干净由各文件的 `ui` 做。没有 Electron 就跳过。
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time

import pytest

from src import agent, electron_app, loop, open_shell, pdf_web, state
from src.browser import shell_keys
from src.loop import loop as thread

EXE = electron_app.usable()
HERE = os.path.dirname(os.path.abspath(__file__))
_MODS = {"Alt": 1, "Control": 2, "Meta": 4, "Shift": 8}
_EDITS = {"a": "selectAll", "z": "undo", "y": "redo", "c": "copy", "x": "cut"}          # 快捷键在调试协议里要另外说是哪个编辑动作


def spin(until, ms=8000, what=""):
    """转界面线程，直到 until() 为真。"""
    end = time.monotonic() + ms / 1000
    while not until():
        assert time.monotonic() < end, f"等不到：{what or until}"
        nap(5)


def nap(ms):
    wait = loop.EventLoop()
    loop.Timer.singleShot(ms, wait.quit)
    wait.exec()


class Live(loop.Object):
    """外壳那头，兼着 shell_main 里 Wire 的活。"""

    heard = loop.Signal(str)

    def __init__(self, width=1100, height=760):
        super().__init__()
        self.first_page, self.site, self.w = "", None, None
        self._n, self._answers, self._lock, self._extra = 0, {}, threading.Lock(), (0, 0)
        self.marked, self.marks = "", 0          # 哪一页在记记号、发过几个（js 用）
        self.said = []                           # 后台说的，除了画页面的操作：[{…}]
        self._tmp = tempfile.TemporaryDirectory(prefix="lx-live-", ignore_cleanup_errors=True)
        door = socket.create_server(("127.0.0.1", 0))
        door.settimeout(60)
        self.p = open_shell.launch(EXE, self._tmp.name, self._tmp.name, {"LX_RELAY": str(door.getsockname()[1])}, ["--force-device-scale-factor=1"], quiet=True, drive=True,
                                   window={"width": width, "height": height}, backend=[sys.executable, os.path.join(HERE, "page_relay.py")])
        threading.Thread(target=self.p.stdout.read, daemon=True).start()
        self._s, _addr = door.accept()
        door.close()
        self._lines = self._s.makefile("rb")
        words = self._lines.readline().decode().split()
        self.first_page, self.scale = words[words.index("--page") + 1], float(words[words.index("--scale") + 1])
        self.size = [int(n) for n in words[words.index("--size") + 1:][:2]]
        self.heard.connect(self._hear, loop.QUEUED)

    def listen(self, w):
        self.w = w
        threading.Thread(target=self._read, daemon=True).start()

    # ── 说 ──

    def tell(self, **words):
        self.said.append(words)
        self.send(json.dumps(words, ensure_ascii=False))

    def send(self, line):
        with self._lock:
            try:
                self._s.sendall(line.encode() + b"\n")
            except OSError:
                pass                             # 收尾时外壳先没了

    # ── 听 ──

    def _read(self):
        try:
            for line in self._lines:
                if line.startswith(b'{"site":'):
                    self.site.hear(json.loads(line)["site"])
                else:
                    self.heard.emit(line.decode())
        except (OSError, ValueError):
            pass

    def _hear(self, line):
        if line.startswith('{"driven":'):
            got = json.loads(line)["driven"]
            self._answers[got["id"]] = got
        elif line.startswith('{"size":'):         # 用例里的 w.resize 是去改真窗口的，这里是它报回来的
            type(self.w).resize(self.w, *json.loads(line)["size"])
        else:
            self.w.heard(line)

    # ── 遥控 ──

    def ask(self, do, ms=15000, **what):
        self._n += 1
        n = self._n
        self.send(json.dumps({"drive": {"id": n, "do": do, **what}}, ensure_ascii=False))
        spin(lambda: n in self._answers, ms, f"外壳回答：{do} {str(what)[:200]}")
        got = self._answers.pop(n)
        assert "error" not in got, got["error"]
        return got["got"]

    def act(self, *steps, wait=True):
        what = {"path": os.path.join(HERE, "live_page.js"), "args": list(steps)}
        if wait:
            self.ask("module", **what)
        else:                                    # 已经在网页那边了，这边还不知道
            self.send(json.dumps({"drive": {"id": 0, "do": "module", **what}}, ensure_ascii=False))

    def resize(self, width, height):
        self.ask("size", width=width - self._extra[0], height=height - self._extra[1])
        got = self.ask("state")["content"]
        if (got["width"], got["height"]) != (width, height):       # 藏掉标题栏的窗口，要多大会多给出一圈边框
            self._extra = got["width"] - width + self._extra[0], got["height"] - height + self._extra[1]
            self.ask("size", width=width - self._extra[0], height=height - self._extra[1])
        spin(lambda: (self.w.width(), self.w.height()) == (width, height), what=f"窗口变成 {width}×{height}")

    def close(self):
        self.p.kill()
        self.p.wait(20)
        self._s.close()
        self._tmp.cleanup()


def open_window(width=1100, height=760):
    """给各文件的 module 级夹具用：`yield from open_window()`。"""
    if not EXE:
        pytest.skip("没有 Electron")
    mp = pytest.MonkeyPatch()
    from src import mcp_client, models, tools
    from src.browser import shell_engine
    from src.shell.app import ShellApp
    from src.ui import dialogs, shell_clipboard, shell_files

    def _forbidden(*a, **k):
        raise AssertionError("测试不许调用真实模型")
    mp.setattr(shell_clipboard, "quiet", True)           # 不碰用户的剪贴板
    mp.setattr(models, "_create_llm", _forbidden)
    mp.setattr(mcp_client, "init_mcp", lambda: None)
    mp.setattr(tools, "get_mcp_tools", lambda: [])
    mp.setattr(agent, "_BOUND_LLM_CACHE", {})
    mp.setattr(ShellApp, "_show_current_model_config_warning", lambda self: None)
    live = Live(width, height)
    w = None
    try:
        w = ShellApp(live, live.scale)
        w.live, w.wire = live, live
        ShellApp.resize(w, *live.size)
        w.show()
        live.listen(w)
        spin(lambda: w.chat_area._ready, 60000, "页面加载")
        spin(lambda: live.ask("state")["shows"] and js(w, "!document.hidden"), 30000, "窗口露出来")      # 比页面加载好还晚一点：藏着时来的卡不要键盘
        live.act()                                       # 从这会儿起页面当自己有焦点
        w.presence.since = 0.0                           # 刚露出来的半秒里点了不算：等过了
        live.ask("site", code="win.setMinimumSize(1, 1)")  # 窗口最小 600×400：多给出的那圈边框要从要的大小里扣，得能要得比它小
        w.resize = live.resize                           # 用例里 w.resize：真去改窗口，等外壳报回来
        w.resize(width, height)
        w.toasts = []
        w._show_toast = lambda text, duration=1500: w.toasts.append(str(text))
        yield w
    finally:
        shell_files.uninstall()
        shell_engine.uninstall()
        dialogs.page = pdf_web.outside = None
        if w is not None:
            if state.ui_ref is w:
                state.ui_ref = None
            w.chat_area.shutdown()
            w.hide()
            w.deleteLater()
        thread.spin_once()
        live.close()
        mp.undo()


# ── 看、点、打字 ──

def js(w, code):
    """等发过去的操作画完、网页报的事件都处理完，再在页面里算一个值。"""
    view = w.chat_area
    if view._stream_timer.isActive():
        view._stream_timer.stop()
        view._paint_stream()
    live = w.live
    there = view._ready and not view.lost
    if there and live.marked != view._page_id:    # 操作和取值走的是两条路，先到的不一定先做（页面刚重来时实测会反）：让页面记着收到第几个记号了
        live.ask("js", code="(s => { lxShell.listen(raw => { s.n = +(/#(\\d+)\"\\]\\]$/.exec(raw.slice(-40))?.[1] ?? s.n); s.go.splice(0).forEach(f => f()); }); window.lxMarks = s; return 1; })({ n: 0, go: [] })")
        live.marked = view._page_id
    live.marks += 1
    view._send("selectBody", f"没有这一段#{live.marks}")          # 页面攒着下一帧才画：这一条会让它马上画完，别的什么都不做
    view._flush()
    wait = f"while (lxMarks.n < {live.marks}) await new Promise(f => lxMarks.go.push(f)); " if there else ""
    got = live.ask("js", code=f"(async () => {{ {wait}return JSON.stringify({code}); }})()")
    return json.loads(got) if got else None


def texts(w, selector):
    return js(w, f"[...document.querySelectorAll({selector!r})].map(e => e.textContent)")


def press(w, spec, wait=True):
    """按一下。写法同 KeyboardEvent.key：「Enter」「a」「Control+z」「Shift+Tab」。"""
    key = shell_keys.parse(spec)
    assert key is not None, spec
    assert spec not in ("Control+c", "Control+x"), "真按下去浏览器会写进用户的剪贴板"
    edit = _EDITS.get(key["key"].lower()) if key["mods"] == ["Control"] else None
    w.live.act({"key": {**key, "mods": sum(_MODS[m] for m in key["mods"]), **({"commands": [edit]} if edit else {})}}, wait=wait)
    if wait:
        js(w, "1")


def typing(w, chars, wait=True):
    """打字；换行是 Shift+Enter。打完等两个来回：第一个等字报上来（可能还问了列表），第二个等回答画好。"""
    steps = []
    for ch in chars:
        key = shell_keys.parse({"\n": "Shift+Enter", " ": "Space", "+": "+"}.get(ch, ch)) if ch.isascii() else None
        steps.append({"word": ch} if key is None else {"key": {**key, "mods": sum(_MODS[m] for m in key["mods"])}})
    w.live.act(*steps, wait=wait)
    if wait:
        js(w, "1")
        js(w, "1")


def ime(w, preedit="", commit=""):
    w.live.act({"word": commit} if commit else {"picking": preedit})


def region(w, selector="#chat"):
    """网页里这一块在窗口里的 (左, 上, 宽, 高)。"""
    return js(w, f"(r => [r.left, r.top, r.width, r.height].map(Math.round))(document.querySelector({selector!r}).getBoundingClientRect())")


def middle(w, selector):
    x, y, width, height = region(w, selector)
    return x + width // 2, y + height // 2


def select_words(w, selector):
    """真拖着鼠标把这一段（一行以内）选中。"""
    x, y, wide, high = js(w, f"(e => {{ const r = document.createRange(); r.selectNodeContents(e); const b = r.getBoundingClientRect(); return [b.left, b.top, b.width, b.height]; }})(document.querySelector({selector!r}))")
    y += high / 2
    mouse(w, x + 1, y, ("down",))
    held(w, x + wide / 2, y)
    held(w, x + wide - 1, y)
    w.live.act({"mouse": {"do": "up", "x": x + wide - 1, "y": y, "button": "left", "buttons": 0, "count": 1}})


_BUTTONS = {"left": 1, "right": 2, "middle": 4}


def mouse(w, x, y, kinds=("down", "up"), button="left", mods="", count=1):
    """挪过去，再按下、松开。"""
    held = sum(_MODS[m] for m in mods.split("+") if m)
    steps = [{"mouse": {"do": "move", "x": x, "y": y, "button": "none", "buttons": 0, "mods": held}}]
    for kind in kinds:
        steps.append({"mouse": {"do": kind, "x": x, "y": y, "button": button, "buttons": _BUTTONS[button] if kind == "down" else 0, "count": count, "mods": held}})
    w.live.act(*steps)
    js(w, "1")


def held(w, x, y):
    """按着左键挪。"""
    w.live.act({"mouse": {"do": "move", "x": x, "y": y, "button": "left", "buttons": 1}})
    js(w, "1")


def wheel(w, x, y, dy, dx=0, mods=""):
    w.live.act({"wheel": {"x": x, "y": y, "dy": dy, "dx": dx, "mods": sum(_MODS[m] for m in mods.split("+") if m)}})
    js(w, "1")


def click(w, selector):
    """真点一下（先滚到看得见的地方）。"""
    x, y, width, height = js(w, f"(e => (e.scrollIntoView({{block: 'nearest'}}), r => [r.left, r.top, r.width, r.height])(e.getBoundingClientRect()))(document.querySelector({selector!r}))")
    assert width and height, f"{selector} 没露出来"
    mouse(w, x + width / 2, y + height / 2)
