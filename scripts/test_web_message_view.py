"""网页版消息区（src/ui/web_message_view.py）：真 WebEngine 页面，断言页面里看得到的东西。

最要紧的三件：宿主用到的接口一个不少（少了要点到那一步才炸）；模型写的内容跑不了脚本、连不了网；
流式边写边排版，写完和整段渲染的结果一样。
"""
import json
import os
import re
from pathlib import Path

import pytest
from PySide6.QtCore import QEventLoop, QTimer

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def page(app):
    from src.ui.web_message_view import WebMessageView
    v = WebMessageView()
    v.resize(900, 700)
    v.show()
    if not v._ready:
        loop = QEventLoop()
        v.ready.connect(loop.quit)
        QTimer.singleShot(30000, loop.quit)
        loop.exec()
    assert v._ready, "页面 30 秒没加载好"
    yield v
    v.close()
    v.deleteLater()
    app.processEvents()


@pytest.fixture()
def mv(page):
    page.clear()
    page.replaying = False
    return page


def js(v, code):
    """先等排队的操作都画完（借搜索的回执，会清掉当前的搜索位置），再在页面里算一个值。"""
    out, loop = [], QEventLoop()
    if v._stream_timer.isActive():
        v._stream_timer.stop()
        v._paint_stream()
    v.find_text_async("\u0001", False, lambda *_: v._page.runJavaScript(
        f"JSON.stringify({code})", lambda r: (out.append(r), loop.quit())))
    QTimer.singleShot(10000, loop.quit)
    loop.exec()
    assert out, f"页面没有回应: {code}"
    return json.loads(out[0]) if out[0] else None


def texts(v, selector):
    return js(v, f"[...document.querySelectorAll({selector!r})].filter(e=>e.offsetParent).map(e=>e.textContent.trim())")


def start(v, model="deepseek"):
    v.handle("你\n", "user_label")
    v.handle("修一下登录\n\n", "user_msg")
    v.handle(f"{model}\n", "ai_label")


def tool(v, name, detail, *outputs):
    v.handle(f"\n{name}", "tool_tag")
    v.handle(f"  {detail}\n", "tool_detail")
    for out in outputs:
        v.handle(out, "tool_result")
    v.handle("", "reset_ai_reply")


# ── 接口 ──

def test_has_everything_the_host_uses():
    """src/ui 里对 chat_area 的每个用法，网页版都得有；Qt 版换了接口也会在这里露馅。"""
    from src.ui.web_message_view import WebMessageView
    used = set()
    for f in (ROOT / "src/ui").glob("*.py"):
        used |= set(re.findall(r"\bchat_area\.([A-Za-z_]+)", f.read_text(encoding="utf-8")))
    set_on_instance = {"meta_provider", "replaying"}
    # find_text 是同步接口，搜索框对网页版改走 find_text_async
    missing = {n for n in used if not hasattr(WebMessageView, n)} - set_on_instance - {"find_text"}
    assert len(used) > 25 and not missing


def test_qt_view_is_still_the_default(app, monkeypatch):
    from types import SimpleNamespace

    from src.ui.chat_window import ChatUI
    from src.ui.message_view import MessageView
    monkeypatch.delenv("LINGXI_WEB_CHAT", raising=False)
    assert type(ChatUI._make_message_view(SimpleNamespace())) is MessageView


def test_falls_back_to_qt_when_web_view_cannot_start(app, monkeypatch):
    from types import SimpleNamespace

    from src.ui import web_message_view
    from src.ui.chat_window import ChatUI
    from src.ui.message_view import MessageView

    def boom(*_a):
        raise RuntimeError("没有 WebEngine")
    monkeypatch.setenv("LINGXI_WEB_CHAT", "1")
    monkeypatch.setattr(web_message_view, "WebMessageView", boom)
    assert type(ChatUI._make_message_view(SimpleNamespace())) is MessageView


# ── 安全 ──

def test_model_output_cannot_run_script_or_reach_the_network(mv):
    start(mv)
    mv.finalize_markdown(
        '<p onclick="window.pwn=1" style="position:fixed" class="card tok-string">正文</p>'
        '<img src=x onerror="window.pwn=2"><script>window.pwn=3</script><svg onload="window.pwn=4"></svg>'
        '<a href="javascript:window.pwn=5">坏链接</a><iframe src="https://example.com"></iframe>'
        '<a href="https://example.com/ok">好链接</a>')
    assert js(mv, "typeof window.pwn") == "undefined"
    assert js(mv, "document.querySelectorAll('.md :is(img,script,svg,iframe,[onclick],[style]):not(.node)').length") == 0
    assert js(mv, "[...document.querySelectorAll('.md a')].map(a=>a.getAttribute('href'))") == [None, "https://example.com/ok"]
    assert js(mv, "document.querySelector('.md p').className") == "tok-string", "只放行认识的类名"
    # 就算有标签漏进来，CSP 也不让跑、不让连
    js(mv, "document.body.insertAdjacentHTML('beforeend','<img id=t src=x onerror=\"window.pwn=6\">')||1")
    assert js(mv, "typeof window.pwn") == "undefined"
    assert "default-src 'none'" in js(mv, "document.querySelector('meta[http-equiv]').content")
    js(mv, "(document.getElementById('t').remove(), 1)")


def test_page_cannot_be_navigated_away(mv):
    def go(url, ms):
        loop = QEventLoop()
        mv._page.runJavaScript(f"location.href={url!r}")
        QTimer.singleShot(ms, loop.quit)
        loop.exec()
    lost = []
    mv.content_lost.connect(lambda: (lost.append(1), mv.clear(), start(mv)))     # 宿主的做法：重画
    start(mv)
    js(mv, "1")
    go("https://example.com", 600)
    assert not lost and texts(mv, ".bubble") == ["修一下登录"], "外网跳转拦下，页面原样还在"
    # about:blank 不经过 acceptNavigationRequest，拦不住：跳了就自己重新加载、让宿主重画
    go("about:blank", 1500)
    mv.content_lost.disconnect()
    assert lost == [1] and texts(mv, ".bubble") == ["修一下登录"]


def test_raw_html_and_scripts_in_markdown_are_shown_as_text():
    from src.ui.web_markdown import to_html
    html = to_html('<script>alert(1)</script> <img src=x onerror=alert(1)>\n\n```html\n<script>x</script>\n```')
    assert "<script" not in html and "<img" not in html and "&lt;script&gt;" in html


# ── 正文 ──

LONG = ("先说**结论**：\n\n1. 第一步\n\n2. 第二步\n\n   第二步的补充\n\n然后看代码：\n\n```python\nx = 1\n\n\ny = 2\n```\n\n"
        "| 列 | 值 |\n| --- | --- |\n| a | 1 |\n\n最后一段。")


def test_streaming_renders_as_it_goes_and_ends_identical(mv):
    start(mv)
    for i in range(0, len(LONG), 5):
        mv.handle(LONG[i:i + 5], "ai_msg")
        mv._paint_stream()
    shown = js(mv, "document.querySelector('.md').innerText")
    assert "**" not in shown and "```" not in shown, "写到一半就该是排好版的"
    mv.handle("", "reset_ai_reply")
    streamed = js(mv, "document.querySelector('.md').innerHTML")
    mv.clear()
    start(mv)
    mv.finalize_markdown(mv.render_markdown(LONG))
    assert js(mv, "document.querySelector('.md').innerHTML.replace(/data-id=\"\\w+\"/,'')") == streamed


@pytest.mark.parametrize("text, stable", [
    ("第一段\n\n第二段", "第一段\n\n"),
    ("第一段\n\n", ""),                              # 后面还没起新的一块：不知道会不会接着
    ("1. 甲\n\n2. 乙", ""),                          # 松散列表不能从中间切开，不然序号重来
    ("说明\n\n    缩进接着上面", ""),
    ("```\na\n\nb\n\nc", ""),                        # 没闭合的代码块里的空行不算
    ("```\na\n```\n\n后面", "```\na\n```\n\n"),
])
def test_stable_cut_only_seals_finished_blocks(text, stable):
    from src.ui.web_markdown import stable_cut
    assert text[:stable_cut(text)] == stable


def test_code_is_highlighted_and_labelled(mv):
    start(mv)
    mv.finalize_markdown(mv.render_markdown("```python\ndef f():\n    return 1\n```"))
    assert texts(mv, ".code-head > span") == ["Python"]
    assert "def" in texts(mv, ".tok-keyword")
    assert js(mv, "document.querySelector('.md pre').textContent") == "def f():\n    return 1"


# ── 工具、过程、结果 ──

def test_tool_rows_share_the_outcome_rules_with_the_qt_view(mv):
    start(mv)
    tool(mv, "⚡ 执行命令", "pytest -q", "❌ 这是命令自己打印的\n", "1 failed\n", "✓ 退出码 1\n")
    tool(mv, "⚡ 执行命令", "echo hi", "登录失败: 只是日志\n", "✓ 退出码 0\n")
    tool(mv, "📖 读取文件", "没有.py", "读取失败: 找不到\n")
    assert texts(mv, ".tool .status") == ["退出码 1", "读取失败"]
    assert texts(mv, ".gh")[0].startswith("读取了 1 个文件，运行了 2 条命令· 2 条失败")


def test_waiting_indicator_goes_away_at_once(mv):
    start(mv)
    mv.handle("等待响应... (0s)\n", "thinking_indicator")
    assert texts(mv, ".wait") == ["等待响应 0 秒"]
    mv.update_waiting("模型思考中... (3s)")
    assert texts(mv, ".wait")[0].startswith("模型思考中 ")
    mv.remove_waiting()
    assert texts(mv, ".wait") == []


def test_command_bubble_shows_the_tag_and_folds_the_full_text(mv):
    mv.handle("你\n", "user_label")
    mv.append_user_command("/review src/a.py", "请检查 <b>src/a.py</b>\n第二行")
    assert texts(mv, ".cmd b") == ["/review"] and texts(mv, ".cmd span") == ["src/a.py"]
    assert texts(mv, ".cmd-full") == []
    js(mv, "(document.querySelector('.bubble button').click(), 1)")
    assert texts(mv, ".cmd-full") == ["请检查 <b>src/a.py</b>\n第二行"]


def test_notices_are_drawn_even_before_any_message(mv):
    mv.notice("⚠️ 已压缩：前 33 条 <x>")
    assert texts(mv, ".notice") == ["已压缩：前 33 条 <x>"]
    assert js(mv, "document.querySelector('.node').className").split()[-1] == "t-orange"


def test_an_open_tool_keeps_showing_new_output(mv):
    start(mv)
    mv.handle("\n⚡ 执行命令", "tool_tag")
    mv.handle("  npm run build\n", "tool_detail")
    mv.handle("第一行\n", "tool_result")
    js(mv, "(document.querySelector('.th').click(), 1)")
    assert texts(mv, ".tool pre.box") == ["第一行"]
    mv.handle("\n".join(f"第 {i} 行" for i in range(2, 60)), "tool_result")
    mv.handle("✓ 退出码 2\n", "tool_result")
    mv.handle("", "reset_ai_reply")
    assert texts(mv, ".tool pre.box")[0].endswith("第 58 行\n第 59 行\n✓ 退出码 2")
    assert texts(mv, ".status") == ["退出码 2"]
    assert js(mv, "(b=>b.scrollHeight>b.clientHeight)(document.querySelector('pre.box'))"), "太长时在框里滚，不把整页撑长"


def test_selecting_text_survives_the_reply_still_being_written(mv):
    """正在写的那一段每 40ms 重画一次：没变的文字不能换掉节点，不然用户刚选中就没了。"""
    start(mv)
    mv.handle("第一段说明。\n\n第二段还在", "ai_msg")
    js(mv, "getSelection().selectAllChildren(document.querySelector('.md p')) || 1")
    for part in ("写，", "越写越长。", "\n\n第三段", "开始了"):
        mv.handle(part, "ai_msg")
        mv._paint_stream()
    assert js(mv, "getSelection().toString().trim()") == "第一段说明。"
    assert texts(mv, ".md p") == ["第一段说明。", "第二段还在写，越写越长。", "第三段开始了"]


def test_steps_inside_an_unfolded_process_keep_their_layout(mv):
    start(mv)
    mv.on_plan([{"text": "查", "status": "in_progress"}])
    tool(mv, "📖 读取文件", "a.py", "x\n")
    mv.finalize_markdown("<p>好了</p>")
    mv.end_run()
    assert js(mv, "getComputedStyle(document.querySelector('.step')).display") == "none"
    js(mv, "(document.querySelector('.sum').click(), 1)")
    assert js(mv, "getComputedStyle(document.querySelector('.step')).display") == "flex"


def test_process_folds_away_once_answered(mv):
    mv.replaying = True
    start(mv)
    mv.handle("", "think_header")
    mv.handle("想一想", "think_msg")
    tool(mv, "📖 读取文件", "a.py", "x\n")
    mv.finalize_markdown("<p>中间说一句</p>")
    mv.retire_message_actions()
    tool(mv, "✏️ 精确编辑", "a.py", "已修改\n")
    mv.finalize_markdown("<p>改好了</p>")
    mv.add_message_actions(on_copy=lambda: None)
    mv.collapse_answered()
    assert texts(mv, ".sum") == ["调用了 2 次工具，思考 1 次"]
    assert texts(mv, ".md") == ["改好了"] and texts(mv, ".tool") == []
    assert texts(mv, ".actions") == [""], "没有「重新生成」时不能冒出 false 之类的字"
    js(mv, "(document.querySelector('.sum').click(), 1)")
    assert texts(mv, ".md") == ["中间说一句", "改好了"] and len(texts(mv, ".tool")) == 2


def test_result_card_and_retry_talk_back(mv):
    start(mv)
    got = []
    card = mv.result_card_class({"tone": "warn", "short_title": "没做完", "resumable": True, "files": ["a.py"],
                                 "files_caption": "文件", "run_id": "r1", "default_open": True})
    card.continue_requested.connect(lambda view: got.append(("继续", view["run_id"])))
    card.open_file_requested.connect(lambda _v, path: got.append(("文件", path)))
    mv.add_result_card(card)
    mv.show_retry("连接超时 <b>", lambda: got.append("重试"))
    js(mv, "(document.querySelector('.btn.main').click(), document.querySelector('.flist button').click(), "
           "document.querySelector('.retry .btn').click(), 1)")
    js(mv, "1")
    assert got == [("继续", "r1"), ("文件", "a.py"), "重试"]
    assert texts(mv, ".retry p") == ["连接超时 <b>"]
    card.set_continue_busy(True)
    assert js(mv, "[...document.querySelectorAll('.btn.main')].map(b=>[b.textContent,b.disabled])") == [["正在继续…", True]]


def test_search_opens_what_hides_the_hit(mv):
    mv.replaying = True
    start(mv)
    mv.handle("", "think_header")
    mv.handle("藏在思考里的关键词", "think_msg")
    mv.finalize_markdown("<p>答<b>案</b>里也有关键词</p>")
    mv.collapse_answered()
    seen = []

    def search(text):
        loop = QEventLoop()
        mv.find_text_async(text, False, lambda *r: (seen.append(r), loop.quit()))
        QTimer.singleShot(5000, loop.quit)
        loop.exec()
    search("关键词")
    search("关键词")
    search("答案里")                                  # 跨标签的字也要搜得到
    assert seen == [(1, 2), (2, 2), (1, 1)]
    assert js(mv, "!!document.querySelector('.think.open')?.offsetParent"), "收着的思考要展开出来"


def test_steps_can_be_located_only_when_drawn(mv):
    start(mv)
    mv.on_plan([{"text": "查 <title>", "status": "in_progress"}, {"text": "改", "status": "pending"}])
    assert mv.scroll_to_step(1, "查 <title>") and not mv.scroll_to_step(2, "改")
    assert texts(mv, ".step b") == ["查 <title>"]


def test_clear_drops_unsent_ops_and_old_callbacks(mv):
    start(mv)
    mv.show_retry("x", lambda: None)
    mv.clear()
    assert [op[0] for op in mv._queue if op[0] != "setup"] == ["clear"] and not mv._callbacks
    assert js(mv, "document.getElementById('col').childElementCount") == 0
