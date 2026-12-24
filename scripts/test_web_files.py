"""网页版的文件差异和文档预览（src/ui/web_bodies.py、web_docs.py、pdf_tiles.py + web/src/panels）：真主窗口、真网页，
鼠标键盘事件发给整个窗口。转换一律是假的（复制一份现成 PDF），不启动 Office。

什么时候转、停在哪一页、每行什么颜色在 test_pane_rules.py；这里看网页画得对不对、点击落在谁身上、键盘归谁。
"""
import base64
import os
import threading
import time

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QSize, Qt
from PySide6.QtGui import QImage, QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from src import doc_convert as C
from src import session
from src.ui import doc_jobs, pdf_tiles, web_docs
from test_doc_convert import make_pdf
from test_web_cards import idle
from test_web_composer import ime, js, press, spin, texts, typing, ui, value, window  # noqa: F401 - 夹具
from test_web_panels import click, open_files, settled, tab, tabs, tool, wide  # noqa: F401 - 夹具
from test_web_shell import middle, mouse, region

K = Qt.Key
NOW = "#file .fbody:not([hidden]) "
CTRL = Qt.KeyboardModifier.ControlModifier


def code(w):
    """正看着的正文，照网页上的字拼起来（不算行号）。"""
    return "".join(texts(w, NOW + ".dblock > div:not(.dno)"))


def scroll(w, selector=".diff"):
    return js(w, f"(b => [b.scrollTop, b.scrollLeft, b.clientHeight, b.scrollHeight])(document.querySelector({NOW + selector!r}))")


def scroll_to(w, top, selector=".diff"):
    js(w, f"(document.querySelector({NOW + selector!r}).scrollTop = {top}, 1)")
    QTest.qWait(60)
    js(w, "1")


def show(w, rows, name="a.txt", line=0):
    w.file_panel.open_file(name, rows, line=line)
    w._settle_file_panel()
    settled(w)
    return w.file_panel._panes[name]


def many(n, start=1):
    return [(i, "ctx", f"第 {i} 行") for i in range(start, start + n)]


def restart(w):
    w.chat_area._crashes.clear()
    w.chat_area._recover()
    spin(lambda: w.chat_area._ready, 30000, "页面重新加载")
    settled(w)


def drag(w, start, end, *, drop=True):
    """按住左键从 start 拖到 end。"""
    def send(kind, p, button, held):
        at = QPointF(*p)
        QApplication.sendEvent(w.windowHandle(), QMouseEvent(kind, at, QPointF(w.mapToGlobal(at.toPoint())), button, held, Qt.KeyboardModifier.NoModifier))
    left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
    send(QEvent.Type.MouseMove, start, none, none)
    send(QEvent.Type.MouseButtonPress, start, left, left)
    for i in range(1, 9):
        send(QEvent.Type.MouseMove, [a + (b - a) * i / 8 for a, b in zip(start, end)], none, left)
        QTest.qWait(10)
    if drop:
        send(QEvent.Type.MouseButtonRelease, end, left, none)
    taken(w)


def taken(w):
    """松手以后，网页等浏览器定完选择才接手（panels/held.ts）。"""
    js(w, "1")
    QTest.qWait(40)
    js(w, "1")


def copied(w):
    """按 Ctrl+C 会放进剪贴板的字（不真动剪贴板）。"""
    return js(w, "(() => { const e = new ClipboardEvent('copy', {bubbles: true, cancelable: true, clipboardData: new DataTransfer()});"
                 "getSelection().anchorNode.parentElement.dispatchEvent(e); return e.defaultPrevented ? e.clipboardData.getData('text/plain') : null })()")


class TestDiff:
    def test_it_fills_the_hole_and_says_what_python_says(self, wide):
        rows = [(None, "hunk", "@@ -1,2 +1,3 @@"), (1, "ctx", " a = '甲'"), (None, "del", "-b"), (2, "add", "+b = '😀' + c")]
        show(wide, rows, "a.py")
        assert region(wide, NOW.strip()) == list(wide.file_panel.content.geometry().getRect()), "正好占满外壳留出来的那块"
        assert code(wide) == "".join(f"{t}\n" for _n, _k, t in rows)
        assert texts(wide, NOW + ".dno") == ["    │ \n  1 │ \n    │ \n  2 │ \n"]
        want = {"@@": ("--mv-indigo", True), " a": ("--mv-text", False), "-b": ("--mv-bad", True), "+b": ("--mv-ok", True)}
        got = js(wide, f"""[...document.querySelectorAll({NOW + '.dblock > div:not(.dno)'!r})].map(e => {{
            const s = getComputedStyle(e), p = document.createElement('i'); return [e.textContent.slice(0, 2), s.color, s.backgroundColor !== 'rgba(0, 0, 0, 0)']; }})""")
        colors = js(wide, "Object.fromEntries(['--mv-indigo', '--mv-text', '--mv-bad', '--mv-ok'].map(k => { const p = document.createElement('i'); p.style.color = `var(${k})`; "
                          "document.body.append(p); const c = getComputedStyle(p).color; p.remove(); return [k, c]; }))")
        assert {t: (c, g) for t, c, g in got} == {t: (colors[k], g) for t, (k, g) in want.items()}

    def test_code_is_coloured_where_python_says(self, wide):
        rows = [(1, "ctx", "x = '😀中文'  # 注释 🧪"), (2, "ctx", "def f(): return 12")]
        show(wide, rows, "a.py")
        spans = wide.file_panel._spans["a.py"][1]
        if not spans:
            pytest.skip("没装语法库")
        want = [[rows[i][2][a:b], f"tok-{c}"] for i in sorted(spans) for a, b, c in spans[i]]
        assert js(wide, f"[...document.querySelectorAll({NOW + '.dblock span'!r})].map(e => [e.textContent, e.className])") == want

    def test_a_minified_script_is_not_coloured_when_it_is_huge(self, wide):
        """几十万字一行、十几万段颜色：页面要排三秒、涨到七百 MB。照样能看，只是不上色。"""
        for size, coloured in ((19_000, True), (21_000, False)):
            show(wide, [(1, "ctx", ("var a=function(b){return b*2};" * 1000)[:size])], f"{size}.js")
            spans = js(wide, f"document.querySelectorAll({NOW + '.dblock span'!r}).length")
            assert (spans > 0) == coloured or not wide.file_panel._spans.get("19000.js", (0, {}))[1]
            assert len(code(wide)) == size + 1

    def test_hostile_text_is_plain(self, wide):
        bad = "<img src=x onerror=\"window.hit=1\"><script>window.hit=1</script>&amp;"
        show(wide, [(1, "add", bad), (None, "note", bad)], "x<b>&.txt")
        assert code(wide) == f"{bad}\n" * 2 and texts(wide, "#file .fpath") == ["x<b>&.txt"]
        assert js(wide, "[document.querySelectorAll('#file img, #file script').length, window.hit ?? 0]") == [0, 0]

    def test_a_line_number_lands_in_the_middle_every_time(self, wide):
        show(wide, many(500), line=300)
        top, _left, height, _all = scroll(wide)
        assert abs(top + height / 2 - 299.5 * 16) <= 10
        scroll_to(wide, 0)
        show(wide, many(500), line=300)
        assert scroll(wide)[0] == top, "滚走以后再点同一个链接：又回到那一行"
        show(wide, many(500), line=2)
        assert scroll(wide)[0] == 0
        show(wide, many(500))
        assert scroll(wide)[0] == 0

    def test_opened_behind_another_it_still_lands_there(self, wide):
        """一次开好几个：被盖住的那份滚不动，露出来再滚过去。"""
        for name, line in (("a.txt", 400), ("b.txt", 0)):
            wide.file_panel.open_file(name, many(500), line=line)
        wide._settle_file_panel()
        settled(wide)
        restart(wide)                                    # 还没看过它，页面就重来了
        click(wide, tab("a.txt"))
        assert scroll(wide)[0] > 5000

    def test_it_stays_put_through_other_tabs_and_a_new_page(self, wide):
        show(wide, [(i, "ctx", "长" * 200) for i in range(1, 400)])
        scroll_to(wide, 1234)
        js(wide, f"(document.querySelector({NOW + '.diff'!r}).scrollLeft = 321, 1)")
        spin(lambda: wide.file_panel._panes["a.txt"]._scroll == (1234, 321), 3000)
        show(wide, many(3), "b.txt")
        click(wide, tab("a.txt"))
        assert scroll(wide)[:2] == [1234, 321]
        click(wide, tab("b.txt"))
        restart(wide)
        assert code(wide) == "第 1 行\n第 2 行\n第 3 行\n"
        click(wide, tab("a.txt"))
        assert scroll(wide)[:2] == [1234, 321], "页面重来以后，盖着的那份也记得"

    def test_a_long_file_is_all_there(self, wide):
        rows = many(40000)
        begin = time.perf_counter()
        show(wide, rows)
        assert time.perf_counter() - begin < 5
        assert code(wide) == "".join(f"{t}\n" for _n, _k, t in rows)
        assert js(wide, f"document.querySelectorAll({NOW + '*'!r}).length") < 4000, "一块一个元素，不是一行一个"
        scroll_to(wide, 10 ** 7)
        top, _left, height, whole = scroll(wide)
        assert top + height == whole == 40000 * 16 + 8

    def test_a_very_wide_row(self, wide):
        """横着能滚到底，底色一路铺满，不随滚到哪儿变长。"""
        show(wide, [(1, "add", "宽" * 3000), (2, "ctx", "x"), (3, "add", "窄")] + many(400, 4))
        wide_of = f"[...document.querySelectorAll({NOW + '.dblock > div:not(.dno)'!r})].slice(0, 3).map(e => Math.round(e.getBoundingClientRect().width))"
        was = js(wide, wide_of)
        assert was[0] == was[2] >= 3000 * 11
        assert js(wide, f"(b => b.scrollWidth - {was[0]})(document.querySelector({NOW + '.diff'!r}))") <= 1
        scroll_to(wide, 3000)
        assert js(wide, wide_of) == was

    def test_the_tint_reaches_the_edge_of_a_short_one(self, wide):
        show(wide, [(1, "add", "短"), (2, "ctx", "x")])
        assert js(wide, f"(b => b.querySelector('.dblock > div:nth-child(2)').getBoundingClientRect().width - b.clientWidth)(document.querySelector({NOW + '.diff'!r}))") == pytest.approx(0, abs=1)

    def test_ctrl_and_the_wheel_do_not_blow_up_the_window(self, wide):
        """整页都是：侧栏、顶栏、对话区、输入框、右侧面板。放大了就和 Python 的摆法对不上。"""
        show(wide, many(300))
        left, top, *_ = region(wide, NOW + ".diff")
        was = js(wide, "[innerWidth, devicePixelRatio]")
        for x, y in ((left + 50, top + 50), (left + 50, top - 30), *(middle(wide, s) for s in ("#side", "#top", "#col", "#input"))):
            wheel(wide, x, y, 120, CTRL)
            assert js(wide, "[innerWidth, devicePixelRatio]") == was, (x, y)

    def test_a_new_theme_is_not_sent_again(self, wide, monkeypatch):
        show(wide, many(5))
        told, real = [], wide.chat_area._send
        monkeypatch.setattr(wide.chat_area, "_send", lambda *op: (told.append(op[0]), real(*op)))
        wide._toggle_theme()
        wide._toggle_theme()
        assert "diff" not in told and "setup" in told

    def test_closing_lets_go_of_it(self, wide):
        pane = show(wide, many(5))
        key = pane.key
        wide.file_panel.close_file("a.txt")
        js(wide, "1")
        assert js(wide, "document.querySelectorAll('#file .fbody').length") == 0
        fresh = show(wide, many(5))
        assert fresh.key != key
        wide.web_panels.bodies._got_bodyScrolled(key, 50, 0)
        assert fresh._scroll is None, "关掉的那份迟到的话，不算到新开的这份头上"


class TestSelecting:
    def line(self, w, n, x=60):
        left, top, *_ = region(w, NOW + ".diff")
        return left + x, top + 4 + 16 * n - 8

    def test_dragging_picks_the_words_without_the_numbers(self, wide):
        show(wide, [(1, "ctx", "一"), (None, "del", "-二"), (3, "add", "+三"), (4, "ctx", ""), (5, "ctx", "五")])
        drag(wide, self.line(wide, 1, 50), self.line(wide, 5, 200))
        assert copied(wide) == "一\n-二\n+三\n\n五"

    def test_the_mouse_running_off_the_panel(self, wide):
        """往左滑进对话那边：选到离鼠标最近的那一行，不把对话选进来，也不一下选到文件末尾。"""
        wide.chat_area.handle("你\n", "user_label")
        wide.chat_area.handle("对话里的字", "user_msg")
        show(wide, many(2000))
        end = self.line(wide, 8)
        drag(wide, self.line(wide, 3, 200), (region(wide)[0] + 100, end[1]))
        assert copied(wide) == "\n第 4 行\n第 5 行\n第 6 行\n第 7 行\n", "松在第 8 行左边很远处：选到第 8 行的开头"

    @pytest.mark.parametrize("where,ahead", [("下面", True), ("上面", False)])
    def test_holding_it_past_the_edge_scrolls_on(self, wide, where, ahead):
        show(wide, many(2000), line=1000)
        left, top, width, height = region(wide, NOW + ".diff")
        was = scroll(wide)[0]
        edge = top + height + 6 if ahead else top - 30
        x = left + (90 if ahead else 120)                # 合成的事件时间戳都是 0，两条测试按在同一处会被算成双击
        drag(wide, (x, top + height // 2), (x, edge), drop=False)
        spin(lambda: abs(scroll(wide)[0] - was) > 300, 5000, "停在外面不动也接着滚")
        held = scroll(wide)[0]
        at = QPointF(x, edge)
        QApplication.sendEvent(wide.windowHandle(), QMouseEvent(QEvent.Type.MouseButtonRelease, at, QPointF(wide.mapToGlobal(at.toPoint())), Qt.MouseButton.LeftButton,
                                                                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
        js(wide, "1")
        assert (held > was) == ahead
        stopped = scroll(wide)[0]
        QTest.qWait(200)
        assert scroll(wide)[0] == stopped, "松手就停"
        lines = copied(wide).split("\n")
        assert len(lines) > 30 and all(f"第 {1000 + (i if ahead else -i)} 行" in lines for i in (2, 15))

    def test_a_double_click_takes_a_word(self, wide):
        show(wide, [(1, "ctx", "alpha beta gamma")])
        x, y = self.line(wide, 1, 60)
        for _ in range(2):
            mouse(wide, x + 40, y)
            taken(wide)
        assert copied(wide).strip() == "beta"

    def test_shift_click_goes_on_from_the_last_click(self, wide):
        show(wide, many(50))
        at = [self.line(wide, n, 200) for n in (4, 6)]
        mouse(wide, *at[0])
        taken(wide)
        for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
            p, down = QPointF(*at[1]), kind == QEvent.Type.MouseButtonPress
            QApplication.sendEvent(wide.windowHandle(), QMouseEvent(kind, p, QPointF(wide.mapToGlobal(p.toPoint())), Qt.MouseButton.LeftButton,
                                                                    Qt.MouseButton.LeftButton if down else Qt.MouseButton.NoButton, Qt.KeyboardModifier.ShiftModifier))
        taken(wide)
        assert copied(wide) == "\n第 5 行\n第 6 行"

    def test_a_click_on_picked_words_lets_them_go(self, wide):
        """浏览器要等松手以后才取消选择，这时再把键盘还回去。"""
        show(wide, many(50))
        drag(wide, self.line(wide, 8, 50), self.line(wide, 10, 200))
        mouse(wide, *self.line(wide, 9, 70))
        taken(wide)
        assert copied(wide) is None and js(wide, "document.activeElement.id") == "input"

    def test_picked_words_look_picked(self, wide):
        """键盘走了，选中的样子是自己画的：底色一样，行号不上色；对话里搜索也不会把它清掉。"""
        show(wide, many(120))
        drag(wide, self.line(wide, 12, 50), self.line(wide, 13, 200))
        look = "(s => { const e = document.querySelector(s), p = document.createElement('i'); p.style.background = 'var(--input-sel-bg)'; document.body.append(p);" \
               "const want = getComputedStyle(p).backgroundColor; p.remove(); return getComputedStyle(e, '::highlight(picked)').backgroundColor === want; })"
        assert js(wide, f"{look}({NOW + '.dblock > div:not(.dno)'!r})") is True and js(wide, f"{look}({NOW + '.dno'!r})") is False
        assert js(wide, "CSS.highlights.has('picked')") is True         # js 自己就先搜了一次

    def test_a_selection_survives_other_tabs(self, wide):
        show(wide, many(30))
        drag(wide, self.line(wide, 2, 50), self.line(wide, 3, 200))
        was = copied(wide)
        show(wide, many(3), "b.txt")
        click(wide, tab("a.txt"))
        assert was == "第 2 行\n第 3 行" and copied(wide) == was

    def test_the_right_button(self, wide, monkeypatch):
        import src.ui.context_menus as cm
        items, clip, quoted = {}, [], []
        real = cm.add_item
        monkeypatch.setattr(cm, "add_item", lambda menu, text, slot=None, **k: items.update({text: (slot, k.get("enabled", True))}) or real(menu, text, slot, **k))

        class Menu(cm.QMenu):
            def exec(self, *_a):
                pass
        monkeypatch.setattr(cm, "QMenu", Menu)
        monkeypatch.setattr(QApplication, "clipboard", staticmethod(lambda: type("C", (), {"setText": clip.append, "text": lambda s: ""})()))
        monkeypatch.setattr(wide, "context_menu_quote", quoted.append)
        show(wide, many(300))
        at = self.line(wide, 3)
        mouse(wide, *at, button=Qt.MouseButton.RightButton)
        js(wide, "1")
        assert items["复制"][1] is False and "引用到输入框" not in items
        items["全选"][0]()
        js(wide, "1")
        items.clear()
        mouse(wide, *at, button=Qt.MouseButton.RightButton)
        js(wide, "1")
        items["复制"][0]()
        items["引用到输入框"][0]()
        assert clip == quoted == ["".join(f"第 {i} 行\n" for i in range(1, 301))]


class TestKeyboard:
    line = TestSelecting.line

    def test_a_click_leaves_it_in_the_box(self, wide):
        typing(wide, "a")
        show(wide, many(50))
        mouse(wide, *self.line(wide, 3))
        assert js(wide, "document.activeElement.id") == "input"
        typing(wide, "b")
        assert value(wide) == "ab"

    def test_it_goes_back_to_where_you_were_typing(self, wide):
        show(wide, many(50))
        js(wide, "(document.querySelector('#side .ssearch input').focus(), 1)")
        mouse(wide, *self.line(wide, 9))                 # 别点上一条点过的地方：会算成双击，选中一个词
        assert js(wide, "document.activeElement.closest('.ssearch') !== null")

    def test_picked_words_leave_it_in_the_box_too(self, wide):
        show(wide, many(50))
        drag(wide, self.line(wide, 2, 50), self.line(wide, 3, 200))
        assert js(wide, "document.activeElement.id") == "input" and copied(wide) == "第 2 行\n第 3 行"
        press(wide, K.Key_A, "a", CTRL)
        js(wide, "1")
        assert copied(wide) == "".join(f"第 {i} 行\n" for i in range(1, 51)), "全选只选正文"
        typing(wide, "x")
        assert value(wide) == "x" and copied(wide) is None

    def test_the_input_method_is_ready_before_the_first_letter(self, wide):
        """选了字，键盘也在输入框里：输入法只在能打字的地方才开。等按下第一个字母再切过去就晚了，那个字母直接成了英文。"""
        def ready():
            return wide.chat_area.view.focusProxy().inputMethodQuery(Qt.InputMethodQuery.ImEnabled)
        show(wide, many(50))
        js(wide, "(document.activeElement.blur(), 1)")
        spin(lambda: ready() is False, 3000, "不在能打字的地方时是关的，不然这条测不出什么")
        drag(wide, self.line(wide, 14, 50), self.line(wide, 15, 200))
        spin(ready, 3000, "输入法开着")
        assert copied(wide) == "第 14 行\n第 15 行"
        ime(wide, "ni")
        ime(wide, commit="你")
        js(wide, "1")
        assert value(wide) == "你" and copied(wide) is None, "又打字了，就不选了"

    def test_the_real_ctrl_c(self, wide):
        """键盘在输入框里、输入框什么都没选，浏览器也照样把 Ctrl+C 交给网页。"""
        if QApplication.platformName() != "offscreen":
            pytest.skip("别动真的剪贴板")
        clip = QApplication.clipboard()
        clip.setText("原来的")
        show(wide, many(50))
        drag(wide, self.line(wide, 5, 50), self.line(wide, 6, 200))
        press(wide, K.Key_C, "\x03", CTRL)
        spin(lambda: clip.text() == "第 5 行\n第 6 行", 3000, "复制到选中的字")
        typing(wide, "x")
        clip.setText("原来的")
        press(wide, K.Key_C, "\x03", CTRL)
        js(wide, "1")
        assert clip.text() == "原来的"

    def test_pages_never_take_it(self, wide, papers):
        typing(wide, "a")
        papers.open("a.docx")
        left, top, width, height = region(wide, NOW + ".dsheets")
        mouse(wide, left + width // 2, top + height // 2)
        typing(wide, "b")
        assert value(wide) == "ab"

    @pytest.mark.parametrize("how", ["点了一下", "滚了一下", "选了几个字"])
    def test_a_card_that_comes_while_you_read_waits_for_a_click(self, wide, how):
        """正看着文件：接下来的回车、1 不是给刚弹出来的卡的。"""
        show(wide, many(300))
        at = self.line(wide, 5)
        if how == "点了一下":
            mouse(wide, *at)
        elif how == "滚了一下":
            wheel(wide, *at, -120)
        else:
            drag(wide, at, self.line(wide, 7, 200))
        done, holder = threading.Event(), {"_session": session.get_active(), "kind": "command"}
        wide._on_confirm_request("git status", holder, done)
        try:
            spin(lambda: js(wide, "document.querySelectorAll('.gate').length") == 1, 3000)
            QTest.qWait(700)
            assert js(wide, "document.hasFocus()") is True, "键盘得真的到得了网页，这条才算数"
            for key, ch in ((K.Key_Return, "\r"), (K.Key_1, "1"), (K.Key_Return, "\r")):
                press(wide, key, ch)
                js(wide, "1")
            assert not done.is_set() and "allow" not in holder
            click(wide, "document.querySelector('.gate .cbtn')")
            assert done.is_set() and holder["allow"] is True, "好好点一下才算"
        finally:
            wide.entry.clear()

    def test_typing_again_is_not_reading(self, wide):
        """在输入框里打过字、停了手：和没看过文件一样，新来的卡可以拿键盘。"""
        show(wide, many(300))
        mouse(wide, *self.line(wide, 5))
        typing(wide, "a")
        wide.entry.clear()
        js(wide, "1")
        idle(wide)
        done, holder = threading.Event(), {"_session": session.get_active(), "kind": "command"}
        wide._on_confirm_request("git status", holder, done)
        spin(lambda: js(wide, "document.activeElement?.classList.contains('gate') ?? false"), 3000, "卡拿到键盘")
        idle(wide)
        click(wide, "document.querySelector('.gate .cbtn')")
        assert done.is_set()


# ── 文档预览 ──

def wheel(w, x, y, dy, mods=Qt.KeyboardModifier.NoModifier):
    at = QPointF(x, y)
    QApplication.sendEvent(w.windowHandle(), QWheelEvent(at, QPointF(w.mapToGlobal(at.toPoint())), QPoint(), QPoint(0, dy), Qt.MouseButton.NoButton, mods,
                                                         Qt.ScrollPhase.NoScrollPhase, False))
    QTest.qWait(120)
    js(w, "1")


class Papers:
    """假的转换，和打开、等页面出来这几步。pages：这次转出来几页；hold / release：停在正在转。"""

    def __init__(self, w, folder):
        self.w, self.folder, self.pages, self.error, self.extra, self.seen = w, folder, 5, None, {}, []
        self._go, self._samples = threading.Event(), {}
        self.release, self.hold = self._go.set, self._go.clear
        self.release()

    def sample(self, n):
        return self._samples.setdefault(n, make_pdf(self.folder / f"sample{n}.pdf", pages=n))

    def convert(self, path, should_stop=None):
        self.seen.append(path)
        pages = self.pages
        assert self._go.wait(30)
        if self.error:
            raise self.error
        return C.Converted(pdf=self._samples[pages] if pages else "", **{"engine": "Word", **self.extra})

    def write(self, name, text="1"):
        self.sample(self.pages) if self.pages else None
        path = self.folder / name
        path.write_text(text, encoding="utf-8")
        return path

    def open(self, name, changes=lambda: [(1, "add", "+新的一行")], wait=True):
        path = self.write(name)
        self.w.file_panel.open_document(name, str(path), changes)
        self.w._settle_file_panel()
        settled(self.w)
        doc = self.w.file_panel._docs[name]
        if wait:
            spin(lambda: doc._pdf is not None, 10000, "转好")
            self.ready()
        return doc

    def ready(self):
        """看得见的那几块都来了。"""
        spin(lambda: js(self.w, f"(b => [...b.querySelectorAll('.dpage')].filter(p => (r => r.bottom > b.getBoundingClientRect().top && r.top < b.getBoundingClientRect().bottom)"
                                f"(p.getBoundingClientRect())).every(p => p.querySelector('img')) && b.querySelector('img') !== null)(document.querySelector({NOW + '.dsheets'!r}))"),
             10000, "页面图")

    def bar(self):
        return js(self.w, f"Object.fromEntries(['.dcount', '.dzoom', '.dnote', '.dsay p'].map(s => [s, document.querySelector({NOW!r} + s)?.textContent ?? '']))")


@pytest.fixture()
def papers(wide, tmp_path, monkeypatch):
    made = Papers(wide, tmp_path)
    monkeypatch.setattr(C, "convert", made.convert)
    monkeypatch.setattr(web_docs, "POLL_MS", 60)
    yield made
    made.release()


def press_tool(w, tip):
    click(w, f"[...document.querySelectorAll({NOW + 'button'!r})].find(b => b.title.startsWith({tip!r}))")


def page_place(w):
    """顶上那一页是第几页、露到哪儿了。"""
    return js(w, f"(b => {{ const t = b.getBoundingClientRect().top; const p = [...b.querySelectorAll('.dpage')].map(e => e.getBoundingClientRect()).filter(r => r.bottom > t + 4)"
                 f".sort((a, c) => a.top - c.top)[0]; return [b.scrollTop, Math.round((t - p.top) / p.height * 1000) / 1000, Math.round(p.width)]; }})(document.querySelector({NOW + '.dsheets'!r}))")


class TestPages:
    def test_converting_then_pages(self, wide, papers):
        papers.hold()
        doc = papers.open("a.docx", wait=False)
        spin(lambda: papers.seen, 5000)
        js(wide, "1")
        assert papers.bar()[".dsay p"] == "正在转换…\n这时可以先看「改动」" and js(wide, f"document.querySelectorAll({NOW + '.dspin'!r}).length") == 1
        assert texts(wide, NOW + ".dsay button") == [] and papers.bar()[".dcount"] == ""
        papers.release()
        spin(lambda: doc._pdf is not None, 10000)
        papers.ready()
        assert papers.bar() == {".dcount": "1 / 5 页", ".dzoom": "适合宽度", ".dnote": "由 Word 排版", ".dsay p": ""}
        assert region(wide, NOW.strip()) == list(wide.file_panel.content.geometry().getRect())

    def test_every_pixel_is_what_the_pdf_has(self, wide, papers):
        """图和屏幕像素一比一，拼起来和整页画出来的一样，白底。"""
        doc = papers.open("a.docx")
        for _ in range(4):
            press_tool(wide, "放大")
        spin(lambda: js(wide, f"document.querySelectorAll({NOW + '.dtile'!r}).length") >= 1 and not doc._pdf._wanted and not doc._pdf._pressing, 8000)
        QTest.qWait(200)
        tiles = js(wide, f"[...document.querySelectorAll({NOW + '.dtile'!r})].map(e => [e.src, e.naturalWidth, e.getBoundingClientRect().width * devicePixelRatio, e.style.left, e.style.top,"
                         "e.parentElement.getBoundingClientRect().width * devicePixelRatio, e.parentElement.getBoundingClientRect().height * devicePixelRatio])")
        ratio = js(wide, "devicePixelRatio")
        for src, natural, shown, left, top, w, h in tiles:
            assert abs(natural - shown) < 0.02
            image = QImage.fromData(base64.b64decode(src.split(",", 1)[1])).convertToFormat(QImage.Format.Format_RGB32)
            whole = QImage(round(w), round(h), QImage.Format.Format_RGB32)
            whole.fill(0xFFFFFFFF)
            from PySide6.QtGui import QPainter
            p = QPainter(whole)
            p.drawImage(0, 0, doc._pdf._doc.render(0, QSize(round(w), round(h))))
            p.end()
            x, y = round(float(left[:-2]) * ratio), round(float(top[:-2]) * ratio)
            assert whole.copy(x, y, image.width(), image.height()) == image
        assert len(tiles) >= 1

    def test_turning_pages(self, wide, papers):
        doc = papers.open("a.docx")
        press_tool(wide, "下一页")
        press_tool(wide, "下一页")
        assert papers.bar()[".dcount"] == "3 / 5 页" and abs(page_place(wide)[1]) < 0.02, "翻到就是那一页的开头"
        QTest.qWait(300)
        js(wide, "1")
        assert papers.bar()[".dcount"] == "3 / 5 页", "滚过去以后不变成别的页"
        for _ in range(5):
            press_tool(wide, "下一页") if doc._desk.page < 5 else None
        assert papers.bar()[".dcount"] == "5 / 5 页", "最后一页短，滚不到顶上也算翻到了"
        assert js(wide, f"[...document.querySelectorAll({NOW + '.dtool'!r})].find(b => b.title === '下一页').disabled") is True
        press_tool(wide, "上一页")
        assert papers.bar()[".dcount"] == "4 / 5 页"

    def test_scrolling_tells_the_page(self, wide, papers):
        papers.open("a.docx")
        x, y, w, h = region(wide, NOW + ".dsheets")
        for _ in range(8):
            wheel(wide, x + 50, y + 50, -120)
        spin(lambda: papers.bar()[".dcount"] == "2 / 5 页", 3000)
        scroll_to(wide, 10 ** 6, ".dsheets")
        spin(lambda: papers.bar()[".dcount"] == "5 / 5 页", 3000)
        scroll_to(wide, 0, ".dsheets")
        spin(lambda: papers.bar()[".dcount"] == "1 / 5 页", 3000)

    def test_zooming(self, wide, papers):
        doc = papers.open("a.docx")
        fit = page_place(wide)[2]
        press_tool(wide, "放大")
        papers.ready()
        scale = fit / (595 * 96 / 72)
        assert page_place(wide)[2] == pytest.approx(fit * 1.25, abs=1.5) and papers.bar()[".dzoom"] == f"{round(scale * 125)}%"
        assert papers.bar()[".dcount"] == "1 / 5 页"
        press_tool(wide, "点一下回到适合宽度")
        assert page_place(wide)[2] == fit and papers.bar()[".dzoom"] == "适合宽度"
        x, y, w, h = region(wide, NOW + ".dsheets")
        wheel(wide, x + 100, y + 200, 120, CTRL)
        assert papers.bar()[".dzoom"] == f"{round(scale * 125)}%" and js(wide, "[visualViewport.scale, innerWidth]") == [1, wide.centralWidget().width()], "只放大文档，不放大整个界面"
        for _ in range(12):
            doc.scale(1, 1.0)
        js(wide, "1")
        assert papers.bar()[".dzoom"] == "500%"

    def test_the_point_under_the_mouse_stays(self, wide, papers):
        papers.open("a.docx")
        press_tool(wide, "下一页")
        x, y, w, h = region(wide, NOW + ".dsheets")
        at = (x + 120, y + 300)
        where = f"((x, y) => {{ for (const p of document.querySelectorAll({NOW + '.dpage'!r})) {{ const r = p.getBoundingClientRect(); if (r.top <= y && r.bottom > y) return [(x - r.left) / r.width, (y - r.top) / r.height]; }} }})({at[0]}, {at[1]})"
        was = js(wide, where)
        wheel(wide, *at, 120, CTRL)
        wheel(wide, *at, 120, CTRL)
        assert js(wide, where) == pytest.approx(was, abs=0.01)

    def test_dragging_the_panel_keeps_the_place(self, wide, papers):
        papers.open("a.docx")
        scroll_to(wide, 900, ".dsheets")
        QTest.qWait(300)
        was = page_place(wide)
        wide._file_panel_wanted_width = 620
        wide._apply_file_panel_collapse()
        settled(wide)
        QTest.qWait(150)
        now = page_place(wide)
        assert now[2] > was[2] + 100 and now[1] == pytest.approx(was[1], abs=0.01)
        assert js(wide, f"(b => b.scrollWidth <= b.clientWidth + 1)(document.querySelector({NOW + '.dsheets'!r}))"), "适合宽度时没有横着的滚动条"

    def test_only_what_you_see_is_in_the_page(self, wide, papers):
        """两百页的文档翻到底：页面上只有眼前几页，图也只留眼前的。"""
        papers.pages = 200
        doc = papers.open("a.docx")
        asked = []
        real = doc._pdf.want
        doc._pdf.want = lambda tiles: (asked.append(len(tiles)), real(tiles))
        for top in range(0, 120000, 1500):
            js(wide, f"(document.querySelector({NOW + '.dsheets'!r}).scrollTop = {top}, 1)")
        scroll_to(wide, 10 ** 7, ".dsheets")
        spin(lambda: papers.bar()[".dcount"] == "200 / 200 页", 3000)
        papers.ready()
        assert js(wide, f"[document.querySelectorAll({NOW + '.dpage'!r}).length <= 6, document.querySelectorAll({NOW + '.dtile'!r}).length <= 8]") == [True, True]
        assert max(asked) <= 8

    def test_pages_you_flew_past_are_not_drawn(self, wide, papers):
        """又说了一遍要什么：没开始画的旧单子整个作废。"""
        papers.pages = 200
        doc = papers.open("a.docx")
        pdf = doc._pdf
        spin(lambda: not (pdf._wanted or pdf._drawing or pdf._pressing), 5000)

        def tile(page):
            return {"page": page, "wide": 600, "high": 849, "col": 0, "row": 0}
        for page in range(1, 100):
            pdf.want([tile(page), tile(page + 1)])
        assert len(pdf._wanted) <= 2 and len(pdf._drawing) + len(pdf._pressing) <= pdf_tiles._AT_ONCE
        assert [t["page"] for t in pdf._wanted][-1] == 100

    @pytest.mark.parametrize("bad", [{"page": 0}, {"page": 6}, {"wide": 0}, {"wide": 10 ** 7}, {"high": -1}, {"col": 5}, {"row": -1}, {"row": 9}])
    def test_absurd_requests_are_dropped(self, wide, papers, bad):
        doc = papers.open("a.docx")
        spin(lambda: not (doc._pdf._wanted or doc._pdf._drawing or doc._pdf._pressing), 5000)
        doc.want([{"page": 1, "wide": 600, "high": 849, "col": 0, "row": 0} | bad])
        assert not doc._pdf._wanted and not doc._pdf._drawing


class TestUpdating:
    def test_it_converts_again_and_stays_where_you_are(self, wide, papers):
        doc = papers.open("a.docx")
        press_tool(wide, "放大")
        scroll_to(wide, 1500, ".dsheets")
        QTest.qWait(300)
        was, n = page_place(wide), doc.n
        assert was[1] > 0
        papers.hold()
        papers.write("a.docx", "改了")
        spin(lambda: len(papers.seen) == 2, 5000)
        js(wide, "1")
        assert papers.bar()[".dnote"] == "由 Word 排版 · 文件变了，正在更新…" and js(wide, f"document.querySelectorAll({NOW + '.dtile'!r}).length") > 0, "旧页面还看得见"
        papers.release()
        spin(lambda: doc.n == n + 1, 5000)
        papers.ready()
        assert page_place(wide) == was and papers.bar()[".dnote"] == "由 Word 排版" and papers.bar()[".dzoom"] != "适合宽度"

    def test_the_old_pages_stay_until_the_new_ones_are_in(self, wide, papers):
        """换版的一刹那不闪白：新图来之前旧图不撤。"""
        doc = papers.open("a.docx")
        js(wide, f"""(window.blank = 0, window.watch = new MutationObserver(() => {{ const p = document.querySelector({NOW + '.dpage'!r}); if (p && !p.querySelector('img')) blank++; }}),
            watch.observe(document.querySelector({NOW + '.dsheets'!r}), {{childList: true, subtree: true}}), 1)""")
        doc._desk.refresh()
        spin(lambda: doc.n == 2, 5000)
        spin(lambda: js(wide, f"document.querySelectorAll({NOW + '.dpage:first-child .dtile'!r}).length") == 1 and not doc._pdf._pressing, 5000)
        QTest.qWait(200)
        assert js(wide, "(watch.disconnect(), blank)") == 0

    def test_fewer_pages_goes_to_the_last(self, wide, papers):
        doc = papers.open("a.docx")
        for _ in range(3):
            press_tool(wide, "下一页")
        papers.pages = 2
        papers.write("a.docx", "变短了")
        spin(lambda: doc.n == 2, 8000)
        papers.ready()
        spin(lambda: papers.bar()[".dcount"] == "2 / 2 页", 3000)

    def test_only_the_one_in_front_is_converted(self, wide, papers):
        """一次开好几份：后面的等点到了再转。"""
        for i in range(4):
            wide.file_panel.open_document(f"{i}.docx", str(papers.write(f"{i}.docx")), lambda: [])
        wide._settle_file_panel()
        spin(lambda: wide.file_panel._docs["3.docx"]._pdf is not None, 10000)
        assert [os.path.basename(p) for p in papers.seen] == ["3.docx"]
        click(wide, tab("0.docx"))
        spin(lambda: wide.file_panel._docs["0.docx"]._pdf is not None, 10000)

    def test_clicks_meant_for_the_old_one_do_not_count(self, wide, papers, monkeypatch):
        used = []
        monkeypatch.setattr(web_docs, "open_with_default_app", used.append)
        doc, got = papers.open("a.docx"), wide.web_panels.bodies
        n, key = doc.n, doc.key
        doc._desk.refresh()
        spin(lambda: doc.n == n + 1, 5000)
        got._got_docStep(key, n, 1)
        got._got_docScale(key, n, 1, 1.0)
        got._got_docAt(key, n, 4, 3.0)
        got._got_docWant(key, n, [{"page": 1, "wide": 1, "high": 1, "col": 0, "row": 0}])
        assert (doc._desk.page, doc._desk.zoom) == (1, None)
        wide.file_panel.close_file("a.docx")
        fresh = papers.open("a.docx")
        assert fresh.key != key
        for late in (lambda: got._got_docFile(key, "open"), lambda: got._got_docTab(key, True), lambda: got._got_docStep(key, 1, 1), lambda: got._got_docFile("doc999", "open"),
                     lambda: got._got_docFile("", "open")):
            late()
        assert used == [] and fresh._desk.page == 1 and not fresh._desk.changes_open
        got._got_docFile(fresh.key, "open")
        assert used == [fresh.path]

    def test_made_up_places_are_not_believed(self, wide, papers):
        doc = papers.open("a.docx")
        for page, place in ((0, 0.0), (6, 1.0), (2, -1.0), (2, 99.0)):
            wide.web_panels.bodies._got_docAt(doc.key, doc.n, page, place)
            assert (doc._desk.page, doc._place) == (1, 0.0), (page, place)

    def test_nothing_is_watched_out_of_sight(self, wide, papers):
        doc = papers.open("a.docx")
        show(wide, many(3), "b.txt")
        assert not doc._poll.isActive()
        papers.write("a.docx", "盖着的时候改的")
        QTest.qWait(300)
        assert len(papers.seen) == 1
        click(wide, tab("a.docx"))
        spin(lambda: doc.n == 2, 5000)
        wide.hide()
        assert not doc._poll.isActive()
        wide.show()
        QTest.qWait(50)
        assert doc._poll.isActive()

    def test_closing_while_converting(self, wide, papers):
        papers.hold()
        doc = papers.open("a.docx", wait=False)
        spin(lambda: papers.seen, 5000)
        done = []
        watch = doc_jobs.relay().done.connect(lambda *a: done.append(a))
        wide.file_panel.close_file("a.docx")
        papers.release()
        spin(lambda: done, 5000)
        doc_jobs.relay().done.disconnect(watch)
        js(wide, "1")
        assert doc._pdf is None and js(wide, "document.querySelectorAll('#file .fbody').length") == 0

    def test_closing_when_the_answer_is_already_on_its_way(self, wide, papers, monkeypatch):
        """转好的消息排在队里，这时关掉：不能又冒出来一份没有编号的。"""
        papers.hold()
        papers.open("a.docx", wait=False)
        spin(lambda: papers.seen, 5000)
        told, real = [], wide.chat_area._send
        monkeypatch.setattr(wide.chat_area, "_send", lambda *op: (told.append(op[:2]), real(*op)))
        papers.release()
        for t in [t for t in threading.enumerate() if t.name == "doc-preview-pages"]:
            t.join(10)                                   # 不转事件循环，结果就停在队里
        wide.file_panel.close_file("a.docx")
        js(wide, "1")
        assert not [op for op in told if op[1:] == ("",)] and js(wide, "document.querySelectorAll('#file .fbody').length") == 0

    def test_after_the_page_starts_over(self, wide, papers):
        doc = papers.open("a.docx")
        press_tool(wide, "放大")
        scroll_to(wide, 1500, ".dsheets")
        QTest.qWait(300)
        js(wide, "1")
        was, bar = page_place(wide), papers.bar()
        restart(wide)
        papers.ready()
        assert page_place(wide)[1:] == pytest.approx(was[1:], abs=0.002) and papers.bar() == bar and doc.n == 1, "不用重新转"
        show(wide, many(3), "b.txt")
        restart(wide)                                    # 这回它被别的标签盖着
        click(wide, tab("a.docx"))
        papers.ready()
        assert page_place(wide)[1:] == pytest.approx(was[1:], abs=0.002) and papers.bar() == bar


class TestSaying:
    def test_changes_while_it_converts(self, wide, papers):
        papers.hold()
        doc = papers.open("a.docx", wait=False)
        click(wide, f"document.querySelectorAll({NOW + '.dseg'!r})[1]")
        spin(lambda: code(wide) == "+新的一行\n", 5000)
        assert papers.bar()[".dcount"] == papers.bar()[".dsay p"] == ""
        papers.release()
        spin(lambda: doc._pdf is not None, 5000)
        js(wide, "1")
        assert code(wide) == "+新的一行\n" and region(wide, NOW + ".diff")[3] > 300, "转好了也不抢走正在看的改动"
        click(wide, f"document.querySelectorAll({NOW + '.dseg'!r})[0]")
        papers.ready()
        assert papers.bar()[".dcount"] == "1 / 5 页"

    @pytest.mark.parametrize("error,words", [(C.ConvertError("没装 Word <b>"), "没装 Word <b>"), (RuntimeError("炸了"), "预览失败：炸了")])
    def test_failures(self, wide, papers, monkeypatch, error, words):
        used = []
        monkeypatch.setattr(web_docs, "open_with_default_app", used.append)
        papers.error = error
        doc = papers.open("a.docx", wait=False)
        spin(lambda: papers.bar()[".dsay p"] == words, 5000)
        assert js(wide, f"document.querySelectorAll({NOW + '.dspin'!r}).length") == 0
        click(wide, f"document.querySelector({NOW + '.dsay button'!r})")
        assert used == [doc.path]
        papers.error = None
        papers.write("a.docx", "修好了")
        spin(lambda: doc._pdf is not None, 5000)

    def test_a_pdf_that_does_not_open(self, wide, papers):
        bad = papers.folder / "bad.pdf"
        bad.write_bytes(b"%PDF-1.4\nnothing")
        papers._samples[5] = str(bad)
        papers.open("a.docx", wait=False)
        spin(lambda: papers.bar()[".dsay p"] == "PDF 打不开，可能已损坏", 5000)

    def test_a_deleted_file(self, wide, papers, monkeypatch):
        used = []
        monkeypatch.setattr(web_docs, "reveal_in_folder", used.append)
        doc = papers.open("a.docx")
        press_tool(wide, "在文件夹中显示")
        assert used == [doc.path]
        os.unlink(doc.path)
        press_tool(wide, "在文件夹中显示")
        js(wide, "1")
        assert len(used) == 1 and "不在了" in papers.bar()[".dsay p"] and texts(wide, NOW + ".dsay button") == [] and doc._pdf is None
        papers.write("a.docx", "又有了")
        spin(lambda: doc._pdf is not None, 5000)
        papers.ready()

    def test_narrow_puts_the_arrows_away(self, wide, papers):
        papers.open("a.docx")
        wide._file_panel_wanted_width = 330
        wide._apply_file_panel_collapse()
        settled(wide)
        tips = js(wide, f"[...document.querySelectorAll({NOW + '.dbar button'!r})].map(b => b.title)")
        assert "下一页" not in tips and "放大" in tips and "在文件夹中显示" in tips
        bar, box = region(wide, NOW + ".dbar"), js(wide, f"Math.max(...[...document.querySelectorAll({NOW + '.dbar > *'!r})].map(e => e.getBoundingClientRect().right))")
        assert box <= bar[0] + bar[2] + 1, "一样都没被挤出去"

    def test_the_result_card_and_links_open_the_same_one(self, wide, papers, monkeypatch):
        monkeypatch.setattr(wide, "_undo_workspace_for", lambda _s: str(papers.folder))
        papers.sample(5)
        (papers.folder / "报告 1&2.docx").write_text("1")
        wide._on_task_panel_file_clicked("报告 1&2.docx")
        wide.chat_area.file_clicked.emit(str(papers.folder / "报告 1&2.docx"))
        settled(wide)
        assert tabs(wide) == ["报告 1&2.docx"] and texts(wide, "#file .fhint") == []


class TestOneReader:
    """认得 PDF 库的只有 pdf_tiles.py：以后换掉 QtPdf（Electron 外壳里不带 PySide6）时只换这一个文件。"""

    def test_nothing_else_on_this_path_knows_qtpdf(self):
        """QtPdf 出现在哪几个文件写死：doc_preview 是 Qt 版，doc_convert 给模型看图，pdf_web 给浏览器放 PDF，都是原有的。"""
        import ast
        from pathlib import Path
        root, found = Path(web_docs.__file__).parents[1], set()
        for path in root.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = [node.module or ""] if isinstance(node, ast.ImportFrom) else [a.name for a in node.names] if isinstance(node, ast.Import) else []
                if any(n.startswith("PySide6.QtPdf") for n in names):
                    found.add(path.relative_to(root).as_posix())
        assert found == {"ui/pdf_tiles.py", "ui/doc_preview.py", "doc_convert.py", "pdf_web.py"}

    def test_the_web_version_does_not_load_the_qt_viewer(self):
        """看代码、看文档都不把 QPdfView 那一套拉进来；没看文档时连 QtPdf 都不加载。"""
        import subprocess
        import sys
        code = ("import sys\nfrom src.ui import side_panels, web_bodies, web_panels\nfrom src.control import doc_view\ndoc_view.is_previewable('a.docx')\n"
                "first = [m for m in sys.modules if m.startswith('PySide6.QtPdf')]\nfrom src.ui import web_docs\n"
                "print(first, sorted(m for m in sys.modules if m.startswith('PySide6.QtPdf')), 'src.ui.doc_preview' in sys.modules)")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        done = subprocess.run([sys.executable, "-c", code], cwd=root, env=os.environ | {"QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": root}, timeout=60, stdin=subprocess.DEVNULL, capture_output=True)
        assert done.stdout.decode().splitlines()[-1] == "[] ['PySide6.QtPdf'] False", done.stderr[-500:]

    def test_only_plain_data_comes_out(self, wide, tmp_path):
        with open(make_pdf(tmp_path / "a.pdf", pages=2), "rb") as f:
            tiles, got = pdf_tiles.PdfTiles(f.read()), []
        ask = {"page": 2, "wide": 300, "high": 424, "col": 0, "row": 0}
        tiles.made.connect(lambda *a: got.append(a))
        tiles.want([ask])
        spin(lambda: got, 5000)
        try:
            assert type(tiles.total) is int and tiles.total == 2 and tiles.locked is False
            assert [type(n) for size in tiles.sizes() for n in size] == [float] * 4
            assert got == [(ask, got[0][1])] and type(got[0][0]) is dict and type(got[0][1]) is str and got[0][1].startswith("data:image/png;base64,")
        finally:
            tiles.close()


class TestLeaving:
    def test_everything_is_stopped_before_it_quits(self, wide, papers):
        """退出时正画着：先停渲染线程和压图线程，再放掉 PDF。停过以后（测试里）再开还能用。"""
        doc = papers.open("a.docx")
        pdf = doc._pdf
        pdf.want([{"page": 1, "wide": 6000, "high": 8490, "col": c, "row": r} for c in range(5) for r in range(5)])
        thread = pdf_tiles._thread
        pdf_tiles._stop()
        assert not thread.is_alive() and pdf._renderer is None and pdf._doc.pageCount() == 0 and not pdf_tiles._open
        pdf.want([{"page": 1, "wide": 600, "high": 849, "col": 0, "row": 0}])
        assert not pdf._drawing
        wide.file_panel.close_file("a.docx")
        papers.open("b.docx")

    def test_quitting_while_drawing_ends_cleanly(self, tmp_path):
        """真起一个进程，正画着的时候退出：以前段错误，还拖八秒。"""
        import subprocess
        import sys
        sample = make_pdf(tmp_path / "a.pdf", pages=8)
        code = ("import sys\nfrom PySide6.QtWidgets import QApplication\nfrom PySide6.QtCore import QTimer\napp = QApplication([])\n"
                "from src.ui.pdf_tiles import PdfTiles\npdf = PdfTiles(open(sys.argv[1], 'rb').read())\n"
                "pdf.want([{'page': p, 'wide': 6000, 'high': 8490, 'col': c, 'row': r} for p in range(1, 9) for c in range(5) for r in range(5)])\n"
                "QTimer.singleShot(60, app.quit)\nsys.exit(app.exec())")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        done = subprocess.run([sys.executable, "-c", code, sample], cwd=root, env=os.environ | {"QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": root}, timeout=60,
                              stdin=subprocess.DEVNULL, capture_output=True)
        assert done.returncode == 0, done.stderr[-800:]
