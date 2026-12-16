"""2026-12-15 审查 V 组（消息渲染与控件）和 P1 的回归：断言的是修好后的行为。"""
import os
import re
import time

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QTextDocumentFragment
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QMainWindow, QPushButton, QVBoxLayout, QWidget

from src.ui import dialogs
from src.ui import titlebar as tb
from src.ui.markdown_render import MarkdownRenderMixin

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class _Host:
    def __init__(self):
        self._code_blocks = {}

    def _t(self, key):
        return "#222838"

    def _inline_svg_img(self, *a, **kw):
        return ""


def render(md, host=None):
    return MarkdownRenderMixin._md_to_html(host or _Host(), md)


def plain(html):
    return QTextDocumentFragment.fromHtml(html).toPlainText().replace("\xa0", " ")


# ── V1 列表项里缩进的代码块 ──

def test_fence_inside_a_list_item_is_a_code_block(qapp):
    host = _Host()
    html = render("1. 安装：\n\n   ```bash\n   pip install x\n   ```\n\n2. 改：\n   ```python\n"
                  "   def total(*items):\n       return 1\n   ```\n\n3. 跑测试\n", host)
    assert list(host._code_blocks.values()) == ["pip install x\n", "def total(*items):\n    return 1\n"]
    assert html.count("action:copy_code") == 2
    assert [m for m in re.findall(r">(\d)\.</td>", html)] == ["1", "2", "3"], "代码块不能把列表截断、重新从 1 数"


def test_fence_in_a_nested_item_and_outside_lists(qapp):
    host = _Host()
    render("- 外\n    - 内：\n      ~~~js\n      a < b && c\n      ~~~\n\n正文\n\n  ```\n  缩进两格\n  ```\n", host)
    assert list(host._code_blocks.values()) == ["a < b && c\n", "缩进两格\n"]


def test_unclosed_fence_keeps_its_text(qapp):
    """回复被截断、围栏没闭合：里面的字照样看得到，不当 HTML 解释。"""
    shown = plain(render("页面：\n\n```html\n<title>登录页</title>\n<script>checkLogin()</script>\n"))
    assert "<title>登录页</title>" in shown and "checkLogin()" in shown
    # 只是一行以 ``` 开头的话，不把后面整篇当代码
    assert "粗" in plain(render("``` 这是一句话\n\n正文 **粗**")) and "<pre" not in render("``` 这是一句话\n\n正文")


# ── V2 原始 HTML 不直通 ──

@pytest.mark.parametrize("md", [
    '看 <IMG SRC="file:///c:/a.png"> 完',
    '<table background="file:///c:/a.png"><tr><td>x</td></tr></table>',
    '<div style="background-image:url(file:///c:/a.png)">x</div>',
    '- 项\n\n    <img src="//host/share/a.png">',
])
def test_raw_html_is_shown_as_text(qapp, md):
    html = render(md)
    assert not re.search(r"<(?:img|table background|div style=\"background-image)", html, re.I), html
    assert "a.png" in plain(html), "原文要看得到"


def test_markdown_image_keeps_its_words(qapp):
    html = render("效果：![架构图](file:///c:/x.png) 和 ![图](https://x.com/a.png)")
    assert "<img" not in html.lower()
    assert "图片：架构图（file:///c:/x.png）" in plain(html)
    assert 'href="https://x.com/a.png"' in html and "图片：图" in plain(html)


def test_harmless_tags_still_work(qapp):
    html = render("| a | b |\n|---|---|\n| 1<br>2 | H<sub>2</sub>O |\n\n<b>粗</b> x < y && y > z")
    assert "<br>" in html and "<sub>2</sub>" in html and "<b>粗</b>" in html
    assert "x < y && y > z" in plain(html)


# ── V4 渲染耗时封顶 ──

@pytest.mark.parametrize("unit, n", [("[", 16000), ("[a](", 16000), ("`a ", 16000), ("<pre>x\n", 4000),
                                     ("_a ", 16000), ("  ```\nx\n", 3000), ("- [\n", 5000)])
def test_repeated_characters_do_not_freeze_rendering(qapp, unit, n):
    t0 = time.perf_counter()
    html = render("开头 **粗**\n\n" + unit * n + "\n\n结尾 **粗**")
    assert time.perf_counter() - t0 < 3, unit
    assert html.count("<strong>粗</strong>") >= 1, "正常的段落照常解析"


def test_big_normal_table_is_still_parsed(qapp):
    html = render("| 文件 | 说明 |\n|---|---|\n" + "| `a/b.py` | `x` 和 [链接](http://y.com) |\n" * 300)
    assert html.count('href="http://y.com"') == 300


# ── V3 / V8 外部文字按纯文本显示 ──

def test_external_text_labels_are_plain(qapp):
    from src.ui.file_panel import _BrowserTabLabel
    from src.ui.mv_base import _ElidedLabel
    from src.ui.mv_turns import StepHeader
    from src.ui.queue_panel import _Elided
    step, tab = StepHeader(1, "把 <title> 改成中文"), _BrowserTabLabel()
    for lab in (_ElidedLabel('grep "<div>" src'), step._title, _Elided("<img src=x>"), tab.title):
        assert lab.textFormat() == Qt.PlainText, lab


def test_retry_card_shows_the_error_as_is(qapp):
    from src.ui.message_view import MessageView
    mv = MessageView()
    msg = "Max retries exceeded: /v1?stream=1&model=x (timeout => 30s)"
    mv.show_retry(msg)
    lab = next(w for w in mv.findChildren(QLabel) if w.property("mv") == "retryMsg")
    assert lab.text() == msg and lab.textFormat() == Qt.PlainText
    mv.deleteLater()


# ── V5 命令成败只认退出码 ──

def _card(name="执行命令"):
    from src.ui.message_view import ToolCallCard
    return ToolCallCard(name, "python check.py")


def test_failing_looking_output_line_is_not_a_failure(qapp):
    c = _card()
    for line in ("检查依赖…\n", "❌ 可选依赖没装\n", "登录失败: 测试用的错误密码\n", "\n✓ 退出码 0\n"):
        c.append_output(line)
    assert (c.tone, c.status_text) == ("", "")
    c = _card()
    for line in ("❌ 第一行就是叉\n", "继续\n", "\n✓ 退出码 2\n"):
        c.append_output(line)
    assert (c.tone, c.status_text) == ("bad", "退出码 2")


def test_refused_command_is_still_marked(qapp):
    c = _card()
    c.append_output("❌ 用户拒绝执行\n")
    assert c.tone == "bad"
    live = _card()
    live.start_clock()
    live.append_output("❌ 用户拒绝执行\n")
    assert live.tone == "", "还在跑：先不下结论"
    live.stop_clock()
    assert live.tone == "bad"
    stopped = _card()
    for line in ("a\n", "b\n", "\n⏹ 用户中断\n"):
        stopped.append_output(line)
    assert stopped.tone == "warn"


def test_other_tools_keep_the_old_rule(qapp):
    c = _card("读取文件")
    c.append_output("读取失败: 没有这个文件\n")
    assert (c.tone, c.status_text) == ("bad", "读取失败")


# ── V7 / V9 弹窗开着时的标题栏和 Tab ──

@pytest.fixture()
def window(qapp):
    win = QMainWindow()
    box = QWidget()
    win.setCentralWidget(box)
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    buttons = tb.WindowButtons(win)
    lay.addWidget(buttons, 0, Qt.AlignRight | Qt.AlignTop)
    win.box = box
    win.resize(900, 600)
    win.show()
    qapp.processEvents()
    yield win, buttons
    win.close()
    win.deleteLater()
    qapp.processEvents()


def _danger(win, qapp):
    acts, _ = dialogs._std_actions(dialogs.Yes | dialogs.No, {dialogs.Yes: "删除", dialogs.No: "取消"}, True)
    dlg = dialogs.ThemedDialog(win, title="删除？", text="确认？", actions=acts, tone="error",
                               escape=dialogs.No, danger=True)
    win.activateWindow()
    QTest.qWaitForWindowActive(win, 2000)
    dlg.show()
    for _ in range(5):
        qapp.processEvents()
    return dlg


def test_window_buttons_work_while_a_dialog_is_open(window, qapp):
    win, buttons = window
    dlg = _danger(win, qapp)
    try:
        for resize in (False, True):
            if resize:
                win.resize(1100, 640)
                for _ in range(5):
                    qapp.processEvents()
            for b in (buttons.min_btn, buttons.close_btn):
                assert win.childAt(b.mapTo(win, b.rect().center())) is b, "按钮不能被遮罩盖住"
        assert win.childAt(QPoint(300, 24)) is dlg, "顶栏其余地方仍被遮罩挡着"
        assert tb.hit_test(win, QPoint(300, 24), maximized=False, buttons=buttons) == tb.HTCAPTION
        mid = dlg.card.mapTo(win, dlg.card.rect().center())
        assert tb.hit_test(win, mid, maximized=False, buttons=buttons) == tb.HTCLIENT
    finally:
        dlg.reject()
        dlg.deleteLater()


def test_tab_returns_to_cancel_in_a_window_with_many_controls(window, qapp):
    win, _ = window
    for i in range(1500):
        QPushButton(str(i), win.box)
    dlg = _danger(win, qapp)
    try:
        dlg.buttons[dialogs.No].setFocus()
        seen = []
        for _ in range(4):
            fw = QApplication.focusWidget()
            seen.append(fw.text())
            QTest.keyClick(fw, Qt.Key_Tab)
        assert seen == ["取消", "删除", "取消", "删除"], seen
    finally:
        dlg.reject()
        dlg.deleteLater()


# ── V10 ──

def test_every_single_shot_on_a_method_has_a_receiver():
    """QTimer.singleShot(毫秒, self.方法) 在控件销毁后照样触发：一律带上 receiver。"""
    bad = []
    for base, _, names in os.walk(os.path.join(ROOT, "src")):
        for n in names:
            if n.endswith(".py"):
                with open(os.path.join(base, n), encoding="utf-8") as f:
                    for i, line in enumerate(f, 1):
                        if re.search(r"singleShot\(\s*[^,()]+,\s*self\.[\w.]+\s*\)", line):
                            bad.append(f"{n}:{i}")
    assert not bad, bad


# ── P1 打包要带上 src 下的非 py 资源 ──

def test_spec_ships_every_resource_under_src():
    with open(os.path.join(ROOT, "lingxi.spec"), encoding="utf-8") as f:
        spec = f.read()
    missing = []
    for base, dirs, names in os.walk(os.path.join(ROOT, "src")):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for n in names:
            rel = os.path.relpath(os.path.join(base, n), ROOT).replace("\\", "/")
            folder = os.path.dirname(rel)
            if not n.endswith((".py", ".pyc")) and f"('{rel}', '{folder}')" not in spec:
                missing.append(rel)
    assert not missing, f"lingxi.spec 的 datas 里漏了：{missing}（安装版会缺这些文件）"


def test_tooltip_text_from_outside_is_escaped(qapp):
    from src.ui._base import plain_tip
    assert plain_tip("普通命令 a < b\n第二行") == "普通命令 a < b\n第二行", "不像 HTML 的原样"
    tip = plain_tip('<img src="file:///c:/a.png">\n第二行')
    assert "<img" not in tip and "&lt;img" in tip and "<br>" in tip
