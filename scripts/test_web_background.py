"""网页版「后台任务」页（src/ui/web_background.py + web/src/panels/Background、output）：真主窗口、真网页。

停命令的先后规则在 test_panel_rules.py 的 TestStopping；这里看**点击落在哪条命令上**、输出一个字不丢、刷新时翻着的和选中的不动。
"""
import subprocess
import sys
import threading
import time

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from src import background as bg
from src import session
from test_background_panel import Proc, manager_env, register  # noqa: F401 - 夹具
from test_web_composer import js, press, spin, texts, ui, window  # noqa: F401 - 夹具
from test_web_panels import click, open_files, settled, wide  # noqa: F401 - 夹具
from test_web_shell import mouse, region

BACK = "lingxi:background"


@pytest.fixture()
def page(wide, monkeypatch):  # noqa: F811
    """开着「后台任务」标签，自动刷新停着（用例自己叫它刷新）。"""
    wide._open_background_panel()
    p = wide._background_panel
    p._timer.setInterval(3600_000)
    p._desk.mine, p._desk.selected, p._follow, p._expanded, p._sent, p._split = False, None, True, False, None, 220
    p._desk.feedback.clear()
    p.refresh()
    settled(wide)
    yield p
    spin(lambda: not p._desk.busy, 8000, "停完")
    p._timer.setInterval(500)


def put(bg_id, text):
    with bg._LOCK:
        bg._append_output_locked(bg._tasks[bg_id], text)


def show(w, p, bg_id):
    p.refresh()
    js(w, "1")
    click(w, f"document.querySelectorAll('#file .brow')[{list(p._desk.snapshots).index(bg_id)}]")
    spin(lambda: p._desk.selected == bg_id, 5000, "点中那一条")          # 机器忙时网页报上来要多等一会儿
    settled(w)


def button(text):
    return f"[...document.querySelectorAll('#file .bbtn')].find(b => b.textContent.trim() === {text!r})"


def out(w):
    return js(w, "document.querySelector('#file .bout').textContent")


def running(*ids):
    return [bg.get_snapshot(i)["running"] for i in ids]


class TestPage:
    def test_the_page_takes_the_place_of_the_qt_content(self, wide, page, monkeypatch):
        x, y, w, h = region(wide, "#file .bg")
        assert (x, y, w) == wide.file_panel.content.geometry().getRect()[:3] and page.isVisible()
        assert wide.childAt(QPoint(x + w // 2, y + 40)) is wide.chat_area.view.focusProxy(), "点击穿过占位的，落在网页上"
        assert y + h == wide.file_panel.content.geometry().bottom() + 1
        monkeypatch.setattr(wide.file_panel, "has_browser", lambda: True)
        wide._set_browser_expanded(True)
        wide.file_panel.show_banner("confirm", "等你")
        settled(wide)
        assert region(wide, "#file .bg")[3] == wide.file_panel.content.height(), "多了提示条：让出一截，不伸到窗口外面"
        wide._set_browser_expanded(False)
        open_files(wide, "a.py")
        assert js(wide, "document.querySelector('#file .bg').hidden") is True and not page.isVisible()
        assert texts(wide, "#file .fbody:not([hidden]) .dblock > div:last-child") == ["a.py 的正文\n"], "那块地方换成了文件的正文"

    def test_what_it_lists(self, wide, page):
        first, second = register(command="npm run <dev>"), register(Proc(3), command="node build.js")
        with bg._LOCK:
            bg._tasks[first].started_at -= 60
        page.refresh()
        assert texts(wide, "#file .bsum span:first-child") == ["2 个任务    1 运行中    1 已退出"]
        assert texts(wide, "#file .brow") == ["node build.js主进程异常退出0 s", "npm run <dev>运行中0 s"], "新的在上，命令按纯文本"
        assert texts(wide, "#file .ftab.cur") == ["后台 1"], "标签上带着在跑几个"
        show(wide, page, second)
        assert texts(wide, "#file .bhead b") == ["主进程异常退出"] and js(wide, f"{button('停止此任务')}.disabled") is True
        click(wide, button("任务信息"))
        assert f"后台 id：{second}" in texts(wide, "#file .binfo")[0]

    def test_the_arrow_keys_walk_the_list(self, wide, page):
        a, b = register(command="a"), register(command="b")
        show(wide, page, b)
        press(wide, Qt.Key.Key_Down)
        js(wide, "1")
        assert page._desk.selected == a and texts(wide, "#file .brow.on code") == ["a"]

    def test_only_this_chat(self, wide, page):
        mine = register(command="mine")
        other = session.Session()
        register(sess=other, command="other")
        page.refresh()
        click(wide, "document.querySelectorAll('#file .bscope button')[1]")
        assert set(page._desk.snapshots) == {mine} and len(texts(wide, "#file .brow")) == 1
        click(wide, "document.querySelectorAll('#file .bscope button')[0]")
        assert len(texts(wide, "#file .brow")) == 2

    def test_nothing_to_list(self, wide, page):
        assert texts(wide, "#file .bempty") == ["还没有后台任务。让灵犀在后台运行命令后，即可在这里查看。"]

    def test_a_failed_refresh_shows_old_data_and_stops_nothing(self, wide, page, monkeypatch):
        a = register()
        show(wide, page, a)
        with monkeypatch.context() as m:
            m.setattr(bg, "list_snapshots", lambda **_k: 1 / 0)
            page.refresh()
            assert "旧数据" in texts(wide, "#file .bempty")[0] and len(texts(wide, "#file .brow")) == 1
            assert js(wide, f"{button('停止此任务')}.disabled") is True
            page._got_bgStop(page._keys[a])
            assert not page._desk.busy
        page.refresh()
        assert js(wide, f"{button('停止此任务')}.disabled") is False

    def test_hidden_it_stops_looking_but_the_command_runs_on(self, wide, page):
        a = register()
        page._timer.setInterval(500)
        assert page._timer.isActive()
        click(wide, "[...document.querySelectorAll('#file button')].find(b => b.title.startsWith('收起面板'))")
        assert not page._timer.isActive() and running(a) == [True]
        wide._open_background_panel()
        assert page._timer.isActive() and wide._background_panel is page
        wide.hide()
        assert not page._timer.isActive()
        wide.show()
        assert page._timer.isActive()

    def test_opening_its_local_service(self, wide, page):
        """网址是 Python 从自己那份输出里认的，只交回编号；来源记到这条命令所属的会话名下。"""
        opened, sess = [], session.Session()
        session.register(sess)
        a = register(sess=sess)
        put(a, "ready at http://localhost:5173/\n")
        real, page.open_browser_fn = page.open_browser_fn, lambda url, s: opened.append((url, s))
        try:
            show(wide, page, a)
            assert "http://localhost:5173" in js(wide, f"{button('在浏览器里打开')}.title")
            click(wide, button("在浏览器里打开"))
            page._got_bgOpen("bg999")
        finally:
            page.open_browser_fn = real
            session.drop(sess.key)
        assert opened == [("http://localhost:5173", sess)]


class TestStopping:
    def test_a_real_click_stops_the_one_on_screen(self, wide, page):
        a, b = register(command="a"), register(command="b")
        show(wide, page, a)
        click(wide, button("停止此任务"))
        spin(lambda: not page._desk.busy, 5000)
        assert running(a, b) == [False, True]
        assert texts(wide, "#file .bnote") == ["已确认主进程退出。"]

    def test_the_list_moved_the_choice_moved_the_chat_moved(self, wide, page):
        """点下去之后才到：这之间列表重排、选了别的、换了会话、换了筛选，停的还是按钮上那一条。"""
        a, b = register(command="a"), register(command="b")
        show(wide, page, a)
        key = page._keys[a]
        register(command="c")
        page._desk.selected = b
        session.set_active(session.Session())
        page.refresh()
        page._got_bgStop(key)
        spin(lambda: not page._desk.busy, 5000)
        assert running(a, b) == [False, True]
        assert texts(wide, "#file .bnote") == [], "正看着的是 b，不挂 a 的回执"

    def test_keys_that_are_gone_or_made_up(self, wide, page, monkeypatch):
        """记录被清掉的、筛选里看不到的、瞎编的编号：整个不算，不会顶到别的命令上。"""
        a = register(Proc(0), command="a")
        show(wide, page, a)
        key = page._keys[a]
        with bg._LOCK:
            bg._tasks.pop(a)
        b = register(command="b")
        page.refresh()
        monkeypatch.setattr(bg, "stop", lambda *a, **k: pytest.fail("不该停"))
        for k in (key, "bg999", "", a, b):
            page._got_bgStop(k)
        assert not page._desk.busy and running(b) == [True] and page._keys[b] != key

    def test_a_double_click_asks_once(self, wide, page, monkeypatch):
        gate, calls = threading.Event(), []
        a = register()
        real = bg.stop
        monkeypatch.setattr(bg, "stop", lambda bg_id, **k: calls.append(bg_id) or gate.wait(5) and real(bg_id, **k))
        show(wide, page, a)
        x, y, w, h = region(wide, "#file .bstop")
        mouse(wide, x + w // 2, y + h // 2)
        mouse(wide, x + w // 2, y + h // 2)
        assert [t.strip() for t in texts(wide, "#file .bstop")] == ["停止中…"] and js(wide, "document.querySelector('#file .bstop').disabled") is True
        gate.set()
        spin(lambda: not page._desk.busy, 5000)
        assert calls == [a]

    def test_it_really_ends_a_real_process(self, wide, page):
        script = "import time\nfor i in range(600): print('tick', i, flush=True); time.sleep(.05)"
        procs = [subprocess.Popen([sys.executable, "-u", "-c", script], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0, stdin=subprocess.DEVNULL) for _ in range(2)]
        a, b = (bg.start(f"tick {i}", p, cwd="c", project="p", **bg.capture_session_identity(session.get_active())) for i, p in enumerate(procs))
        try:
            show(wide, page, a)
            page._timer.setInterval(100)
            spin(lambda: "tick 5\n" in out(wide), 8000, "输出跟着来")
            click(wide, button("停止此任务"))
            spin(lambda: procs[0].poll() is not None and not page._desk.busy, 8000)
            assert procs[1].poll() is None
        finally:
            for i in (a, b):
                bg.stop(i, wait_timeout=3)

    def test_keyboard_alone_does_not_press_it_again(self, wide, page):
        """点完不留焦点：接着按空格、回车不会再停一次别的。"""
        a, b = register(command="a"), register(command="b")
        show(wide, page, a)
        click(wide, button("停止此任务"))
        spin(lambda: not page._desk.busy, 5000)
        show(wide, page, b)
        for key, ch in ((Qt.Key.Key_Space, " "), (Qt.Key.Key_Return, "\r")):
            press(wide, key, ch)
        js(wide, "1")
        assert running(b) == [True] and not page._desk.busy


class TestOutput:
    def test_only_what_is_new_is_sent(self, wide, page, monkeypatch):
        a = register()
        put(a, "第一行\n")
        show(wide, page, a)
        sent, real = [], wide.chat_area._send
        monkeypatch.setattr(wide.chat_area, "_send", lambda *op: (sent.append(op), real(*op)))
        page.refresh()
        assert sent == [], "没变就不发"
        put(a, "第二行 😀\n")
        page.refresh()
        assert [op for op in sent if op[0] == "bgOutput"] == [("bgOutput", 0, "第二行 😀\n")]
        assert out(wide) == "第一行\n第二行 😀\n"

    def test_not_a_character_is_lost_while_the_front_is_dropped(self, wide, page, monkeypatch):
        """边跑边丢开头：每一步网页上的都和注册表里保留的逐字相同。表情在网页那边算两个字，去开头时数错就会多切少切。"""
        monkeypatch.setattr(bg.limits, "BG_MAX_OUTPUT_CHARS", 3000)
        monkeypatch.setattr(bg.limits, "BG_MAX_OUTPUT_LINES", 120)
        a = register()
        show(wide, page, a)
        full = []
        real = wide.chat_area._send
        monkeypatch.setattr(wide.chat_area, "_send", lambda *op: (full.append(op) if op[0] == "bgOutput" and op[1] < 0 else None, real(*op)))
        for i in range(60):
            for k in range(i % 7):
                put(a, f"第 {i}.{k} 行 {'😀字x' * ((i * k) % 23)}" + ("\r\n", "\n", "\r50%\r100%\n")[k % 3])
            if i == 40:
                put(a, "没有换行的一大截" * 300)
            page.refresh()
            if i % 3 == 0 or i > 38:
                assert out(wide) == "".join(bg.get_snapshot(a)["output_tail"]).replace("\r\n", "\n").replace("\r", "\n"), i
        assert bg.get_snapshot(a)["output_dropped_chars"] > 0 and not full, "一直是一截截添的，没有整份重发"

    def test_a_progress_bar_reads_like_in_the_qt_version(self, wide, page):
        """单独的 \\r 当换行；\\r\\n 被切在两截里也不多出一行。"""
        a = register()
        put(a, "10%\r20%\r")
        show(wide, page, a)
        put(a, "\n完成\r")
        page.refresh()
        put(a, "\n")
        page.refresh()
        assert out(wide) == "10%\n20%\n完成\n"

    def test_when_the_pieces_do_not_fit_it_starts_over(self, wide, page):
        """两次刷新之间丢掉的比手里有的还多，或者内容对不上：整份换掉，不硬拼。"""
        a = register()
        put(a, "旧的\n")
        show(wide, page, a)
        with bg._LOCK:
            task = bg._tasks[a]
            task.output.clear()
            task.output_chars = 0
            task.output_dropped_chars = 5000
            bg._append_output_locked(task, "全新的\n")
        page.refresh()
        assert out(wide) == "全新的\n"
        with bg._LOCK:
            task.output[0] = "被改过\n"
        page.refresh()
        assert out(wide) == "被改过\n"

    def test_switching_shows_the_other_ones_output(self, wide, page):
        a, b = register(command="a"), register(command="b")
        put(a, "甲\n" * 5)
        put(b, "乙\n")
        show(wide, page, a)
        assert out(wide) == "甲\n" * 5
        show(wide, page, b)
        assert out(wide) == "乙\n"
        show(wide, page, a)
        assert out(wide) == "甲\n" * 5

    def test_reading_back_stays_put_and_the_selection_survives(self, wide, page):
        a = register()
        put(a, "".join(f"line {i}\n" for i in range(400)))
        show(wide, page, a)
        box = "document.querySelector('#file .bout')"
        assert js(wide, f"{box}.scrollHeight - {box}.clientHeight - {box}.scrollTop < 2"), "一开始跟在最后"
        js(wide, f"({box}.scrollTop = 500, 1)")
        spin(lambda: page._follow is False, 2000, "往上翻：不再跟")
        js(wide, f"(n => getSelection().setBaseAndExtent(n, 100, n, 140))({box}.firstChild.firstChild)")
        was = js(wide, "getSelection().toString()")
        for i in range(5):
            put(a, f"more {i}\n")
            page.refresh()
        assert js(wide, f"{box}.scrollTop") == 500 and js(wide, "getSelection().toString()") == was and len(was) == 40
        click(wide, "document.querySelector('#file .bfollow')")
        assert page._follow is True and js(wide, f"{box}.scrollHeight - {box}.clientHeight - {box}.scrollTop < 2")

    def test_reading_back_while_the_front_is_dropped(self, wide, page, monkeypatch):
        """往回翻着，前面的几百行（网页那边整整几段）被丢掉：眼前那一行还在原处，不跳。"""
        monkeypatch.setattr(bg.limits, "BG_MAX_OUTPUT_LINES", 600)
        a = register()
        for i in range(600):
            put(a, f"line {i} {'x' * 70}\n")
        show(wide, page, a)
        js(wide, "(document.querySelector('#file .bout').scrollTop = 7000, 1)")
        spin(lambda: page._follow is False, 2000)
        top = "(b => { const r = document.caretRangeFromPoint(b.left + 20, b.top + 8), t = r.startContainer.data; return t.slice(t.lastIndexOf('\\n', r.startOffset - 1) + 1).split('\\n')[0]; })(document.querySelector('#file .bout').getBoundingClientRect())"
        was = js(wide, top)
        for i in range(10):
            for k in range(35):
                put(a, f"more {i}.{k} {'y' * 70}\n")
            page.refresh()
            js(wide, "1")
            QTest.qWait(40)                              # 画出来：浏览器自己补滚动是在排版以后
        assert was.startswith("line 4") and js(wide, top) == was
        assert out(wide).startswith("line 350 ")

    def test_copying_gives_the_exact_text(self, wide, page, monkeypatch):
        """输出在网页里切成了几段：复制出来不能多出换行。"""
        a = register()
        text = "".join(f"line {i} {'x' * 60}\n" for i in range(500))
        put(a, text)
        show(wide, page, a)
        assert js(wide, "document.querySelectorAll('#file .bout > div').length") > 2
        copied = js(wide, "(() => { const b = document.querySelector('#file .bout'), got = []; getSelection().selectAllChildren(b); const e = new ClipboardEvent('copy', "
                          "{bubbles: true, cancelable: true, clipboardData: new DataTransfer()}); b.dispatchEvent(e); return [e.clipboardData.getData('text/plain'), getSelection().toString()] })()")
        assert copied == [text, text] or copied[0] == text

    def test_the_right_button_offers_to_copy(self, wide, page, monkeypatch):
        from test_web_sidebar import QMenu
        import src.ui.context_menus as cm
        a = register()
        put(a, "hello\n")
        show(wide, page, a)
        seen, copied = [], []

        class Menu(QMenu):
            def exec(self, *_a):
                seen.extend(x.text() for x in self.actions() if x.text())
        monkeypatch.setattr(cm, "QMenu", Menu)
        monkeypatch.setattr(QApplication, "clipboard", staticmethod(lambda: type("C", (), {"setText": copied.append})))
        js(wide, "(getSelection().selectAllChildren(document.querySelector('#file .bout')), 1)")
        click(wide, "document.querySelector('#file .bout')", button=Qt.MouseButton.RightButton)
        assert [t.split("\t")[0] for t in seen] == ["复制", "引用到输入框", "全选"]

    @pytest.mark.parametrize("chars", [200_000])
    def test_a_lot_of_output_stays_quick(self, wide, page, chars):
        """二十万字，每半秒添一点：只排新添的那一段。"""
        a = register()
        with bg._LOCK:
            for i in range(1900):
                bg._append_output_locked(bg._tasks[a], f"line {i} " + "x" * 95 + "\n")
        show(wide, page, a)
        took = []
        for i in range(10):
            put(a, f"新的 {i}\n" * 20)
            t0 = time.perf_counter()
            page.refresh()
            took.append(time.perf_counter() - t0)
            js(wide, "1")
        assert out(wide) == "".join(bg.get_snapshot(a)["output_tail"])
        assert sorted(took)[5] < 0.05, f"界面线程每次刷新：{took}"


def test_a_receipt_after_the_window_is_gone(monkeypatch):
    """页面随窗口销毁了、停止还没做完：回执没处可去，不报错，命令照样停。"""
    import types

    import shiboken6

    from src.ui.web_background import WebBackground
    app = QApplication.instance() or QApplication([])
    a, gate, crashed, real = register(), threading.Event(), [], bg.stop
    monkeypatch.setattr(threading, "excepthook", lambda args: crashed.append(args.exc_value))
    monkeypatch.setattr(bg, "stop", lambda bg_id, **k: gate.wait(5) and real(bg_id, **k))
    page = WebBackground(types.SimpleNamespace(view=types.SimpleNamespace(_send=lambda *_a: None), show=lambda *_a: None, scrolled={}))  # noqa: F811
    page.refresh()
    page._got_bgStop(page._keys[a])
    shiboken6.delete(page)
    gate.set()
    for t in threading.enumerate():
        if t.name == f"bg-stop-{a}":
            t.join(5)
    app.processEvents()
    assert running(a) == [False] and crashed == []


def test_the_page_starting_over_puts_everything_back(wide, page):
    a, b = register(command="a"), register(command="b")
    put(b, "".join(f"line {i}\n" for i in range(300)))
    show(wide, page, b)
    click(wide, button("任务信息"))
    js(wide, "(document.querySelector('#file .bout').scrollTop = 700, 1)")
    spin(lambda: wide.web_panels.scrolled.get("bgOutput") == 700 and not page._follow, 3000)
    page._got_bgSplit(150)
    wide.chat_area._crashes.clear()
    wide.chat_area._recover()
    spin(lambda: wide.chat_area._ready, 30000)
    settled(wide)
    put(b, "再来\n")
    page.refresh()
    assert out(wide) == "".join(bg.get_snapshot(b)["output_tail"])
    assert texts(wide, "#file .brow.on code") == ["b"] and js(wide, "document.querySelector('#file .binfo') !== null")
    assert js(wide, "document.querySelector('#file .bout').scrollTop") == 700 and region(wide, "#file .blist")[3] == 150
    assert js(wide, "document.querySelector('#file .bfollow').ariaChecked") == "false"
    page._got_bgStop(page._keys[a])
    spin(lambda: not page._desk.busy, 5000)
    assert running(a, b) == [False, True], "重来前后编号不变"
