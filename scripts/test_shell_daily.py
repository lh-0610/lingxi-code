"""外壳的日常几样，真起 Electron（窗口在屏幕外、不抢焦点；托盘、气泡、闪任务栏、系统的框都只记下「本来要做什么」）：
收进托盘、退出前确认、通知、只开一个、重启、后台没了、关机注销。

没有 electron.exe 就跳过。规则在 test_shell_rules.py，窗口那半在 test_shell_tray.py。真藏着等五分多钟的那条平时不跑，
设 LINGXI_SLOW_SHELL=1 才跑（约 11 分钟）。起一次要十来秒，所以一条用例里连着做几件。
"""
import ctypes
import json
import os
import subprocess
import sys
import textwrap
import time

import pytest

import run_shell
import shell_fake_model
from test_shell_electron import EXE, Shell, named, pytestmark, tap  # noqa: F401 - pytestmark：没有 electron.exe 就跳过
from test_shell_pipe import alive, gone

CARD = "!!document.querySelector('.gate')"
IDLE = "!document.querySelector('#send').classList.contains('stop')"
STILL = "document.querySelector('#col').innerText"


class Daily(Shell):
    """options 见 electron/main.js 的 opts。"""

    def __init__(self, data, env=None, closes="tray", **options):
        self.data, self.env = data, {**run_shell.prepare(data), **(env or {})}
        with open(os.path.join(data, "chat_memory", "ui_prefs.json"), "w", encoding="utf-8") as f:
            json.dump({"shell_on_close": closes}, f)             # 点 × 怎么办：多数用例当作早就选过「收进托盘」
        launch = run_shell.launch
        run_shell.launch = lambda exe, at, env, **given: launch(exe, at, self.env, **{**given, **options})
        try:
            super().__init__(data)
        finally:
            run_shell.launch = launch

    @property
    def state(self):
        return self.ask("state")

    def did(self, what):
        return [d[1:] for d in self.state["did"] if d[0] == what]

    def wait(self, look, what, secs=10):
        end = time.monotonic() + secs
        while time.monotonic() < end:
            if got := look():
                return got
            time.sleep(0.03)
        raise AssertionError(f"等不到：{what}")

    def away(self):
        """点 ×，收进托盘（早就选过了，不问）。要后台回一句才收。"""
        self.ask("x")
        self.wait(lambda: not self.state["visible"], "收进托盘")

    def send(self, text):
        self.js(f"(i => {{ i.focus(); document.execCommand('insertText', false, {json.dumps(text)}); return 1; }})(document.querySelector('#input'))")
        self.until("!/stop|disabled/.test(document.querySelector('#send').className)")
        self.js("(document.querySelector('#send').click(), 1)")

    def file(self, name="hello.txt"):
        return os.path.exists(os.path.join(self.work, name))

    def log(self):
        with open(os.path.join(self.data, "logs", "shell-backend.log"), encoding="utf-8", errors="replace") as f:
            return f.read()

    def last(self, do, **what):
        """最后一件事：做完它就退了，回话可能来不及送出来，不等。"""
        self.p.stdin.write(json.dumps({"id": 0, "do": do, **what}).encode() + b"\n")
        self.p.stdin.close()

    def leaves(self, pids=(), secs=15):
        """自己退干净：外壳、后台、后台起的都没了。"""
        assert self.p.wait(secs) == 0
        assert all(gone(p, 5) for p in pids), [p for p in pids if alive(p)]


@pytest.fixture
def make(tmp_path):
    made = []

    def go(ready=True, **options):
        made.append(Daily(str(tmp_path / "data"), **options))
        if ready:
            made[-1].ready()
        return made[-1]
    yield go
    for s in made:
        if s.p.poll() is None:
            s.p.kill()
        s.p.wait(10)
    while FROZEN:                                    # 停着的听不到「断开」，自己退不了
        _pid, h = FROZEN.popitem()
        KERNEL.TerminateProcess(h, 1)
        KERNEL.CloseHandle(h)


KERNEL = ctypes.WinDLL("kernel32")
KERNEL.OpenProcess.restype = ctypes.c_void_p
KERNEL.TerminateProcess.argtypes, KERNEL.CloseHandle.argtypes = [ctypes.c_void_p, ctypes.c_uint], [ctypes.c_void_p]
FROZEN = {}                                          # 停住过的：编号 → 句柄。句柄一直攥着，编号就不会被别的进程用掉


def hold(pid):
    """攥着它的句柄：它退了以后编号不会马上被别的进程拿去用，再看「还在不在」才不会认错。"""
    if pid not in FROZEN:
        FROZEN[pid] = KERNEL.OpenProcess(0x0801, False, pid)       # 停、继续、结束
    return pid


def freeze(pid, on=True):
    """让自己起的那个后台停在那儿不动（还活着，就是没反应）。"""
    hold(pid)
    nt = ctypes.WinDLL("ntdll")
    assert (nt.NtSuspendProcess if on else nt.NtResumeProcess)(ctypes.c_void_p(FROZEN[pid])) == 0


def test_tucked_away_with_a_card_waiting(make):
    """点 × 只收进托盘：命令接着跑、卡等着；藏着等过八秒也不算拒绝；藏着和刚露出来时点的不算；退出要先问。"""
    s = make()
    pids = s.leave_a_question()                      # 一条在跑的后台命令，一张没回答的确认卡
    s.away()
    st = s.state
    assert not st["visible"] and st["alive"] and st["tray"] and s.js("document.visibilityState") == "hidden"
    s.click("允许")
    s.js("([...document.querySelectorAll('.gate button')].find(b => b.innerText.includes('允许')).click(), 1)")
    s.ask("key", code="1")
    time.sleep(9)                                    # 超过「八秒没画好」
    assert s.js(CARD) and not s.file("never.txt") and all(alive(p) for p in pids), "原样等着"
    s.away()
    assert not [t for t, _b in s.did("balloon") if "后台运行" in t], "收起来不再冒提示（用户不要）"

    s.ask("tray")
    assert s.state["visible"]
    s.click("允许")
    time.sleep(0.8)
    s.ask("key", code="1")
    time.sleep(0.3)
    assert s.js(CARD) and not s.file("never.txt"), "刚露出来的点击不算；快捷键要点一下卡才归它"

    s.away()
    for _ in range(3):
        s.ask("tray", pick="退出")
    s.until("!!document.querySelector('#popups .pcard')")
    time.sleep(0.7)
    assert s.js("document.querySelectorAll('#popups .pcard').length") == 1 and s.state["visible"], "连点只问一次，窗口拿出来"
    assert "1 个对话、1 个后台命令还在运行" in s.js("document.querySelector('#popups .pcard').innerText")
    s.ask("key", code="Return")                      # 回车是取消，或者（窗口刚出来时弹的）要先点一下才接：反正不是答应
    time.sleep(0.2)
    s.ask("key", code="Escape")
    s.until("!document.querySelector('#popups > *')")
    time.sleep(0.3)
    assert s.p.poll() is None and s.js(CARD) and all(alive(p) for p in pids), "没答应，什么都没停"
    s.ask("tray", pick="退出")
    s.until("!!document.querySelector('#popups .pcard')")
    time.sleep(0.7)
    s.last("mouse", events=_on(s, named("#popups .pbtn", "仍然退出")))
    s.leaves(pids)
    assert not s.file("never.txt") and "Traceback" not in s.log()


def _on(s, find):
    x, y = s.js(f"(r => [r.left + r.width / 2, r.top + r.height / 2].map(Math.round))(({find}).getBoundingClientRect())")
    return [{"type": t, "x": x, "y": y, "button": "left", "clickCount": 1} for t in ("mouseMove", "mouseDown", "mouseUp")]


def test_a_card_that_comes_while_tucked_away(make):
    """收着的时候才来的确认：页面照样画好、一直等；说一声；露出来点了才写。长回复收着也不缺字。"""
    s = make()
    s.send("长回复")
    s.until("document.querySelector('#send').classList.contains('stop')")
    s.send("写文件")                                  # 排着队，等长回复完了才轮到
    s.away()
    s.until(CARD, 30)
    assert not s.state["visible"] and "emerge" not in s.state["marks"], "不自己跳出来"
    assert "在等你确认" in s.did("tip")[-1][0]
    assert all(f"第 {i} 节" in s.js(STILL) for i in range(1, 9)), "收着的时候流的字一个不少"
    time.sleep(9)
    assert s.js(CARD) and not s.file() and "没人能点" not in s.log()
    says = s.did("balloon")
    assert [t.split(" · ")[0] for t, _b in says] == ["回复完了", "灵犀在等你确认"] and s.did("flash") == [[True]]
    assert "写文件" not in str(says) and "hello" not in str(says) and says[1][1] == "点这里回到灵犀处理", "默认不带内容"
    s.ask("balloon")
    assert s.state["visible"], "点了通知，窗口出来"
    assert "在等你确认" not in s.did("tip")[-1][0]
    time.sleep(0.7)
    s.click("接受并写入")
    s.until(f"{STILL}.includes('做完了')")
    assert s.file()
    s.ask("front", on=True)
    assert s.did("flash") == [[True], [False]], "切回来就不闪了"
    said = len(s.did("balloon"))
    s.until(IDLE)
    s.say("写文件")
    time.sleep(0.3)
    assert len(s.did("balloon")) == said, "窗口在最前：不说"


def test_the_page_or_the_backend_is_beyond_asking(make):
    """页面反复崩、后台卡住：退出改用系统的框问，点了就得退得掉；没点就不退。"""
    s = make(answerMs=1500)
    s.say("后台命令")
    time.sleep(0.7)
    s.click("允许")
    s.until(f"{STILL}.includes('做完了')")
    s.until(IDLE)
    from test_shell_run import family
    pids = [s.state["pid"], *family(s.state["pid"])]
    assert len(pids) > 1
    for _ in range(4):
        s.ask("kill", what="renderer")
        time.sleep(1)
    s.until("document.body.innerText.includes('对话页面画不出来了')")
    s.ask("tray", pick="退出")
    s.wait(lambda: s.did("box"), "系统的框")
    s.ask("tray", pick="退出")
    time.sleep(0.4)
    (box,), = s.did("box")
    assert "1 个后台命令还在运行" in box["detail"] and box["buttons"][box["defaultId"]] == box["buttons"][box["cancelId"]] == "取消"
    s.ask("answer", yes=False)
    time.sleep(0.3)
    assert s.p.poll() is None and all(alive(p) for p in pids)

    freeze(pids[0])
    s.js("(document.querySelector('a[href$=quit]').click(), 1)")      # 说明页上的「退出」走同一条路
    s.wait(lambda: len(s.did("box")) == 2, "等不到后台回话，还是有框")
    assert "没有反应" in s.did("box")[1][0]["message"]
    freeze(pids[0], on=False)
    s.wait(lambda: len(s.did("box")) == 3, "它只是慢：换成说得清楚的那句")
    assert "1 个后台命令" in s.did("box")[2][0]["detail"] and s.p.poll() is None
    s.ask("answer", yes=False)
    freeze(pids[0])
    s.ask("tray", pick="退出")
    s.wait(lambda: len(s.did("box")) == 4, "又卡住了")
    s.last("answer", yes=True)
    s.leaves(pids, 20)


def test_the_backend_dies_while_tucked_away(make):
    """收着的时候后台崩了：说一声，点开看得到说明，能重新启动；旧的还没退完就点也不会被当成「已经有一个」。"""
    s = make()
    s.away()
    old = s.state["pid"]
    subprocess.run(["taskkill", "/PID", str(old), "/F"], capture_output=True, stdin=subprocess.DEVNULL)
    s.wait(lambda: [t for t, _b in s.did("balloon") if t == "灵犀的后台停了"], "说一声")
    assert not s.state["visible"] and s.did("tip")[-1] != s.did("tip")[0]
    s.ask("balloon")
    s.until("document.body.innerText.includes('后台进程没了')")
    assert s.state["visible"]
    s.js("(document.querySelector('a[href$=restart]').click(), 1)")
    s.ready()
    second = s.state["pid"]
    assert second != old and s.did("tip")[-1] == s.did("tip")[0]

    # 旧的收拾得慢：等它退干净（数据让出来）才起新的
    freeze(second)
    s.away()
    s.ask("press", name="restart")
    s.until("document.body.innerText.includes('正在重新启动')")
    time.sleep(1.5)
    assert s.state["pid"] == second and alive(second)
    freeze(second, on=False)
    s.wait(lambda: s.state["pid"] != second, "起新的")
    assert not alive(second)
    s.ready()
    third = hold(s.state["pid"])
    s.js("(lxShell.post(JSON.stringify({ t: 'newChat' })), 1)")
    s.wait(lambda: "窗口藏着，没算数：newChat" in s.log(), "新起的后台也知道窗口是藏着的")
    s.ask("tray")

    # 设置里的「立即重启」：有任务在跑先问，答应了才换一个
    s.say("跑命令 echo x> never.txt")
    s.ask("out", how="restart")
    s.until("!!document.querySelector('#popups .pcard')")
    assert "仍然重启" in s.js("document.querySelector('#popups .pcard').innerText")
    time.sleep(0.7)
    tap(s, named("#popups .pbtn", "仍然重启"))
    s.wait(lambda: s.state["pid"] != third, "换一个新的", 20)
    s.ready()
    assert not alive(third) and s.state["tray"] and not s.file("never.txt"), "没回答的卡算没同意"
    s.until("!!document.querySelector('#side .srow')")                 # 会话还在
    s.away()
    s.ask("kill", what="backend")
    s.until("document.body.innerText.includes('后台进程没了')")
    s.ask("press", name="restart")
    s.ready()
    last = s.state["pid"]
    freeze(last)
    for how in ("restart", "quit"):                  # 正等它回话的时候它死了：不用再问，照要的办
        s.ask("out", how=how)
        if how == "quit":
            s.last("kill", what="backend")
            break
        s.ask("kill", what="backend")
        s.wait(lambda: s.state["pid"] != last, "起新的")
        s.ready()
        freeze(s.state["pid"])
    s.leaves()


def second_click(s):
    """又点了一次图标：同一份数据再起一个外壳。"""
    return run_shell.launch(EXE, s.data, s.env, quiet=True)


def test_only_one_and_it_comes_back_where_it_was(make):
    s = make()
    s.ask("size", width=1000, height=700)
    s.away()
    was = s.state["bounds"]
    assert second_click(s).wait(15) == 0
    s.wait(lambda: s.state["visible"], "开着的那个出来")
    s.ask("tray", pick="退出")
    s.p.stdin.close()
    s.leaves()
    with open(os.path.join(s.data, "shell", "window.json"), encoding="utf-8") as f:
        saved = json.load(f)
    assert (saved["width"], saved["height"]) == (was["width"], was["height"]) and -100 < saved["x"] < 10000 and not saved["maximized"]

    spot = {"x": 100, "y": 60, "width": 1000, "height": 700}
    for put, want in (({**spot, "maximized": True}, {**spot, "maximized": True}), ({**spot, "x": 90000}, {"width": 1000, "height": 700, "maximized": False})):
        with open(os.path.join(s.data, "shell", "window.json"), "w", encoding="utf-8") as f:
            json.dump(put, f)
        again = make(ready=False)
        st = again.state
        assert st["marks"]["place"] == want and st["bounds"]["x"] + st["bounds"]["width"] < 0
        assert abs(st["bounds"]["width"] - 1000) <= 3 and abs(st["bounds"]["height"] - 700) <= 3
        again.ask("tray", pick="退出")                 # 后台还在加载：没有任务，不用等它回话，马上就收
        st = again.state
        assert not st["visible"] and not st["tray"] and not again.did("box")
        again.p.stdin.close()
        again.leaves(secs=30)
        with open(os.path.join(s.data, "shell", "window.json"), encoding="utf-8") as f:
            left = json.load(f)
        assert "x" not in want or {k: left[k] for k in spot} == spot, "没人动过：不能每开一次就大一圈"


def test_clicking_the_icon_while_it_is_still_leaving(make):
    """正在收拾的时候又点了图标：等它收拾完接着开，不会两头落空，也不会两个同时用一份数据。"""
    s = make()
    old = s.state["pid"]
    freeze(old)                                      # 收拾得慢
    s.ask("close")
    assert not s.state["visible"] and not s.state["tray"]
    other = second_click(s)
    assert other.wait(15) == 0
    s.until("document.body.innerText.includes('正在重新启动')")
    assert s.state["visible"] and s.state["pid"] == old
    freeze(old, on=False)
    s.wait(lambda: s.state["pid"] != old, "接着开", 20)
    s.ready()
    assert s.state["tray"] and not alive(old)


HOLDER = """
    import sys, time
    sys.path.insert(0, {root!r})
    from PySide6.QtCore import QCoreApplication
    app = QCoreApplication([])
    from src import single_instance as si
    assert si.acquire(si.server_name({data!r}), lambda: print('show', flush=True))
    print('held', flush=True)
    if {deaf}: time.sleep(60)
    app.exec()
"""


@pytest.mark.parametrize("deaf", [False, True])
def test_the_qt_version_already_has_this_data(make, tmp_path, deaf):
    """Qt 版占着同一份数据：把它的窗口叫出来，自己退；叫不应就说清楚。绝不两个一起用。"""
    data = str(tmp_path / "data")
    code = textwrap.dedent(HOLDER.format(root=run_shell.ROOT, data=data, deaf=deaf))
    holder = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        assert holder.stdout.readline().strip() == b"held"
        s = make(ready=False)
        if deaf:
            s.until("document.body.innerText.includes('已经有一个灵犀在用这份数据了')", 20)
            time.sleep(1.5)
            assert "没能打开" in s.js("document.body.innerText"), "后台随后退了，这一页还在"
            s.last("x")                              # 关窗口就是退出
        else:
            assert holder.stdout.readline().strip() == b"show"
            s.p.stdin.close()
        s.leaves()
        assert holder.poll() is None
    finally:
        holder.kill()
        holder.wait(10)


def test_closing_asks_what_to_do_and_can_remember(make):
    """第一次点 ×：问收进托盘还是退出。回车是收进托盘；勾了记住下次不问，托盘菜单上能改回来。"""
    s = make(closes="ask")
    card = "document.querySelector('#popups .pcard')"
    s.ask("x")
    s.ask("x")
    s.until(f"!!{card}")
    assert s.state["visible"] and s.js("document.querySelectorAll('#popups .pcard').length") == 1, "先问，不收"
    assert "收进托盘" in s.js(f"{card}.innerText") and s.js("document.activeElement.innerText") == "收进托盘"
    time.sleep(0.7)
    s.ask("key", code="Escape")
    s.until(f"!{card}")
    time.sleep(4.3)
    assert s.state["visible"], "Esc：不关了。过了等回话的时候也不会自己收起来"
    s.ask("x")
    s.until(f"!!{card}")
    time.sleep(0.7)
    s.ask("mouse", events=_on(s, "document.querySelector('#popups .ptick input')"))
    s.until("document.querySelector('#popups .ptick input').checked")
    s.ask("key", code="Enter")
    s.wait(lambda: not s.state["visible"], "收进托盘")
    s.ask("tray")
    s.ask("x")
    s.wait(lambda: not s.state["visible"], "记住了，直接收")
    s.ask("tray", pick="点 × 时重新问我")
    s.ask("tray")
    time.sleep(0.3)
    s.ask("x")
    s.until(f"!!{card}")
    time.sleep(0.7)
    pid = s.state["pid"]
    s.last("mouse", events=_on(s, named("#popups .pbtn", "退出灵犀")))
    s.leaves([pid])


def test_without_a_tray_closing_the_window_means_leaving(make):
    s = make(noTray=True)
    s.say("跑命令 echo x> never.txt")
    s.ask("x")
    s.until("!!document.querySelector('#popups .pcard')")
    assert s.state["visible"], "没有托盘可收：先问"
    time.sleep(0.7)
    s.ask("key", code="Escape")
    s.until("!document.querySelector('#popups > *')")
    assert s.js(CARD)
    time.sleep(0.6)
    s.click("拒绝")
    s.until(IDLE)
    pid = s.state["pid"]
    s.wait(lambda: "用户停止生成" in s.log(), "停下来")
    time.sleep(0.5)
    s.last("x")
    s.leaves([pid])
    assert not s.file("never.txt")


def test_the_system_is_shutting_down(make):
    """关机、注销：不拦、不问，当场按没同意处理、收干净。给自己的窗口发系统发的那两条消息。"""
    s = make()
    pids = s.leave_a_question()
    hwnd, user = s.state["handle"], ctypes.WinDLL("user32")
    user.SendMessageTimeoutW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p]
    answer, logoff = ctypes.c_size_t(), -0x80000000
    s.away()
    assert user.SendMessageTimeoutW(hwnd, 0x0011, 0, logoff, 2, 3000, ctypes.byref(answer)) and answer.value == 1, "不拦着系统"
    assert s.p.poll() is None and s.js(CARD), "只是问了一声，还没真关"
    back = ctypes.c_void_p(KERNEL.OpenProcess(0x100000, False, pids[0]))
    t = time.monotonic()
    user.SendMessageTimeoutW(hwnd, 0x0016, 1, logoff, 2, 8000, ctypes.byref(answer))
    took = time.monotonic() - t
    # 半秒是进程退出的扫尾；没等的话后台还要一秒多
    assert KERNEL.WaitForSingleObject(back, 500) == 0, "外壳一结束系统就接着关了：后台要在那之前收拾完"
    KERNEL.CloseHandle(back)
    s.p.wait(5)
    assert took < 5, f"系统最多等五秒：{took:.1f}"
    assert all(gone(p, 3) for p in pids) and not s.file("never.txt")
    assert "要退出了，退出" in s.log(), "后台是自己收拾完的"
    kept = [f for f in os.listdir(os.path.join(s.data, "chat_memory")) if f.startswith("2") and f.endswith(".json")]
    assert kept, "会话存下来了"


@pytest.mark.skipif(not os.environ.get("LINGXI_SLOW_SHELL"), reason="要真等 11 分钟：设 LINGXI_SLOW_SHELL=1 才跑")
def test_tucked_away_for_more_than_five_minutes(make, monkeypatch):
    """藏过五分钟以后内核把页面的定时器压到一分钟一次：这时才来的确认照样画好、等着；再等五分多钟还在。"""
    s = make(stay=True)
    s.js("(window.ticks = [], setInterval(() => ticks.push(performance.now()), 1000), 1)")
    monkeypatch.setattr(shell_fake_model._Handler, "pause", 1.55)
    s.send("长回复")
    time.sleep(1)
    s.send("写文件")
    s.away()
    hid = time.monotonic()
    s.until(CARD, 420)
    monkeypatch.setattr(shell_fake_model._Handler, "pause", 0.01)
    assert time.monotonic() - hid > 310 and all(f"第 {i} 节" in s.js(STILL) for i in range(1, 9))
    came = time.monotonic()
    while time.monotonic() - came < 315:
        time.sleep(5)
        assert s.js(CARD) and not s.file()
    assert s.js("ticks.at(-1) - ticks.at(-2)") > 20000, "内核确实加重限速了，不然这条什么也没说明"
    s.ask("tray")
    s.click("接受并写入")
    time.sleep(0.8)
    assert not s.file()
    s.click("接受并写入")
    s.until(f"{STILL}.includes('做完了')")
    assert s.file() and "没人能点" not in s.log()
