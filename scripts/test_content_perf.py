"""内容区卡顿（2026-11-23 实测）和重画历史（2026-11-24 排查）：守住几处省下来的开销，同时不能把结果弄错。

不比毫秒（机器不同、会抖），比的是「该省的那份工作真的没做」和「省了之后显示照样对」。看的是发给网页的那份；
网页那边没变的不重画、流式写完和整段渲染一样，在 web/src/messages/app.test.tsx、state.test.ts 和 test_web_message_view.py。
"""
import threading

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from src import session
from test_message_view import _round_with_reply, _tool, mv, rows, sent  # noqa: F401 - 夹具
from test_shell_view import ui, window  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


def streamed(mv):
    """流式那一段网页上现在是什么：写定的一截截往后接，尾巴整段换；定稿（final）替换全部。"""
    bodies = {}
    for op in sent(mv, "stream", "final"):
        fixed, _tail = bodies.get(op[1], ("", ""))
        bodies[op[1]] = (fixed + op[2], op[3]) if op[0] == "stream" else (op[2], "")
    return ["".join(b) for b in bodies.values()]


# ── 流式 ──

def test_streaming_only_renders_the_tail_again(mv, monkeypatch):
    """以前每来几个字全文重新排版，写到九千字时一次 144ms。写完的段落只渲染一次。"""
    _round_with_reply(mv)
    given, real = [], mv.render_markdown
    monkeypatch.setattr(mv, "render_markdown", lambda text, **k: (given.append(text), real(text, **k))[1])
    mv.handle("第一段。\n\n第二段", "ai_msg")
    mv._paint_stream()
    for piece in ("还在写第二段", "，写了很多", "。\n\n第三段"):
        mv.handle(piece, "ai_msg")
        mv._paint_stream()
    assert sum("第一段" in text for text in given) == 1, "第一段写完了还在被重新渲染"
    assert streamed(mv) == ["<p>第一段。</p><p>第二段还在写第二段，写了很多。</p><p>第三段</p>"]


def test_a_chunk_with_several_paragraphs_fills_every_one(mv):
    """C1：Claude Code 模式整块送来、普通流式一个片段跨两段时，以前只改最后两段，第一段一直空着。"""
    _round_with_reply(mv)
    mv.handle("第一段介绍。\n\n第二段细节。\n\n第三段结论。", "ai_msg")
    mv._paint_stream()
    mv.handle("补一句。\n\n第四段。", "ai_msg")
    mv._paint_stream()
    (html,) = streamed(mv)
    assert html.replace("\n", "") == "<p>第一段介绍。</p><p>第二段细节。</p><p>第三段结论。补一句。</p><p>第四段。</p>"


def test_stopping_keeps_the_whole_unfinished_reply_visible(mv):
    """C2：停止 / 报错不走 finalize：收尾时整段再渲染一次、定下来，还是同一块，不会只剩最后一段。"""
    _round_with_reply(mv)
    _tool(mv, "📖 读取文件", "a.py", "内容\n")
    for chunk in ("结论第一段：", "有问题。\n\n", "第二段：原因。\n\n", "第三段：建议"):
        mv.handle(chunk, "ai_msg")
        mv._paint_stream()
    mv.end_run()
    assert len({op[1] for op in sent(mv, "stream", "final")}) == 1
    assert sent(mv, "final")[-1][2] == mv.render_markdown("结论第一段：有问题。\n\n第二段：原因。\n\n第三段：建议")


# ── 重画历史（切会话、切主题）──

@pytest.fixture()
def redraw(ui, mv):
    """redraw(历史, 正在生成时本轮的记录) 重画前台会话；`.sess` 是它。"""
    sess = session.get_active()

    def go(*history, log=()):
        sess.chat_history = [SystemMessage(content="s"), *history]
        sess.is_generating = bool(log)
        sess.render_log[:] = list(log)
        ui._redraw_chat_live()
    go.sess = sess
    yield go
    sess.is_generating = False
    sess.render_log.clear()


def _call(path):
    return {"name": "read_file", "args": {"path": path}, "id": path, "type": "tool_call"}


def test_redraw_skips_copy_buttons_that_would_be_removed_at_once(mv, redraw):
    """过渡回复（后面紧跟工具）挂的复制按钮马上会被拿掉：重画时不建，结果和建了再拿掉一样。"""
    redraw(HumanMessage(content="第一问"), AIMessage(content="第一问的回答"),
           HumanMessage(content="第二问"),
           AIMessage(content="我先看一下文件", tool_calls=[_call("a.py")]),
           ToolMessage(content="内容", tool_call_id="a.py"))
    got = [op[0] for op in sent(mv, "actions", "retireActions")]
    assert got.count("actions") == 1, "过渡回复的复制按钮建了又拿掉"
    assert got[-1] == "retireActions", "第二轮停在工具上：第一问的按钮不再常显，改成悬停才出现"


def test_redraw_folds_a_finished_round_and_asks_for_each_path_once(ui, mv, redraw, monkeypatch):
    from src.control import ChatControl
    from src.ui import markdown_render
    cache_on, real = [], ChatControl.replay_history

    def spy(self, history):
        out = real(self, history)
        cache_on.append(markdown_render._path_cache is not None)
        return out
    monkeypatch.setattr(ChatControl, "replay_history", spy)
    redraw(HumanMessage(content="问"), AIMessage(content="过渡", tool_calls=[_call("a.py")]),
           ToolMessage(content="内容", tool_call_id="a.py"), AIMessage(content="最终回答"))
    assert cache_on == [True], "重画期间文件链接的路径要走缓存（cached_paths）"
    assert sent(mv, "collapse"), "已经以回答收尾：过程照常收起"
    assert [r["live"] for r in rows(mv)] == [False]


def test_file_links_resolve_each_path_once_while_redrawing(tmp_path, monkeypatch):
    from src.ui import markdown_render as mr
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x")
    calls = []
    real = mr.os.path.realpath
    monkeypatch.setattr(mr.os.path, "realpath", lambda p, *a, **k: (calls.append(p), real(p, *a, **k))[1])
    md = "看 `src/a.py` 和 `src/a.py:3`，还有 `src/b.py`"
    root = str(tmp_path)
    with mr.cached_paths():
        first = mr._linkify_file_paths(md, root)
        n = len(calls)
        again = mr._linkify_file_paths(md, root)
        assert len(calls) == n, "重画期间同一个路径又问了一遍文件系统"
    assert first == again and first.count("](") == 2, "a.py 两处都成链接，不存在的 b.py 不链"
    (tmp_path / "src" / "b.py").write_text("y")
    assert mr._linkify_file_paths(md, root).count("](") == 3, "重画之外每次都查：新写出来的文件要认得出"
    assert mr._path_cache is None


# ── 2026-11-24 排查（docs/bug_review_2026-11-24.md C3 C4 R1 R5）──

def test_switching_back_mid_tool_draws_each_call_once(mv, redraw):
    """C3：工具运行中切回：以前历史里那条 AIMessage 的每个调用都画出来，再按 render_log 重放
    正在跑的那个——同一次调用两行，还没开始的也提前画出来。"""
    redraw(HumanMessage(content="看看"), AIMessage(content="", tool_calls=[_call(p) for p in ("a.py", "b.py", "c.py")]),
           ToolMessage(content="内容 a", tool_call_id="a.py"),
           log=[("msg", "\n📖 读取文件", "tool_tag"), ("msg", "  b.py\n", "tool_detail")])
    assert [r["line"] for r in rows(mv)] == ["a.py", "b.py"]


def test_theme_toggle_while_generating_keeps_the_live_part(ui, mv, redraw, monkeypatch):
    """C4：生成中切主题，以前只重画历史：正在写的回复和运行中的工具整片消失。"""
    monkeypatch.setattr("src.ui.window_theme.save_theme_choice", lambda *_: None)
    redraw(HumanMessage(content="写"), log=[("msg", "deepseek\n", "ai_label"), ("msg", "我先写第一部分。", "ai_msg")])
    try:
        mv._flush()
        ui.wire.said.clear()
        ui._toggle_theme()
        mv._paint_stream()
        assert sent(mv, "clear") and streamed(mv) == ["<p>我先写第一部分。</p>"]
    finally:
        ui._toggle_theme()


def test_events_during_a_redraw_are_drawn_once(ui, mv, redraw, monkeypatch):
    """R1：重画（长会话 0.7s）期间 worker 到的片段以前既进 render_log 被重放、又经信号再画一遍。
    现在重画期间只记 log，重画完在同一把锁里取走 log、关掉标志。"""
    from src.loop import loop
    sess, real = redraw.sess, ui._redraw_chat

    def slow_redraw():
        real()

        def late():
            session.bind_thread(sess)
            ui.show_message("重画期间到的XYZ", "ai_msg")
        t = threading.Thread(target=late)
        t.start()
        t.join()
    monkeypatch.setattr(ui, "_redraw_chat", slow_redraw, raising=False)
    redraw(HumanMessage(content="写"), log=[("msg", "deepseek\n", "ai_label"), ("msg", "开头。", "ai_msg")])
    loop.spin_once()
    mv._paint_stream()
    assert "".join(streamed(mv)).count("XYZ") == 1
    assert not sess.replay_pending, "重画完要关掉，之后的事件照常实时显示"
    assert session.renders_live(sess)


def test_redraw_shows_only_what_the_user_typed(mv, redraw):
    """R5：发给模型的消息里追加了提示（@ 引用要先读文件、上传图片的本地路径），以前重画后
    整段画进了用户气泡。"""
    redraw(HumanMessage(
        content="看看 @app.py 这个文件\n\n[用户用 @ 引用了以下文件/目录，请【务必先调用对应工具读取其内容】]：\n  - app.py"))
    assert sent(mv, "userText")[-1][1:] == [[], [[0, "看看 "], [1, "@app.py"], [0, " 这个文件"]]]
