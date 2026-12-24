"""网页界面的消息协议和构建产物：Python、TS、产物三者对得上。不用装 Node，也不起网页。"""
import inspect
import json
import os
import sys
import time
import types
import typing

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gen_web_protocol  # noqa: E402
import web_build  # noqa: E402

from src.ui import web_protocol  # noqa: E402

OPS = dict(gen_web_protocol.members(web_protocol.PageOps))


def _matches(value, tp) -> bool:
    if typing.is_typeddict(tp):
        hints = typing.get_type_hints(tp)
        return isinstance(value, dict) and set(value) <= set(hints) and tp.__required_keys__ <= set(value) and all(
            _matches(v, hints[k]) for k, v in value.items())
    origin, args = typing.get_origin(tp), typing.get_args(tp)
    if origin is typing.Literal:
        return value in args
    if origin in (typing.Union, types.UnionType):
        return any(_matches(value, a) for a in args)
    if origin is list:
        return isinstance(value, list) and all(_matches(v, args[0]) for v in value)
    if origin is tuple:
        return isinstance(value, (list, tuple)) and len(value) == len(args) and all(map(_matches, value, args))
    if origin is dict:
        return isinstance(value, dict) and all(_matches(k, args[0]) and _matches(v, args[1]) for k, v in value.items())
    return type(value) is tp


def test_generated_types_are_up_to_date():
    with open(gen_web_protocol.OUT, encoding="utf-8") as f:
        assert f.read() == gen_web_protocol.generate(), "协议改过：跑一遍 python scripts/gen_web_protocol.py"


def test_built_page_matches_its_sources():
    assert web_build.problem() == "", "跑一遍 python scripts/web_build.py，把产物一起提交"


@pytest.mark.parametrize("change", ["source", "output"])
def test_stale_or_edited_build_is_reported(tmp_path, monkeypatch, change):
    import shutil
    monkeypatch.setattr(web_build, "OUT", str(tmp_path / "out"))
    shutil.copytree(os.path.join(web_build.ROOT, "src", "ui", "web"), tmp_path / "out")
    assert web_build.problem() == ""
    if change == "source":
        monkeypatch.setattr(web_build, "fingerprint", lambda: "改过了")
        assert "没有重新构建" in web_build.problem()
    else:
        with open(tmp_path / "out" / "messages.js", "a", encoding="utf-8") as f:
            f.write("// 手改")
        assert "被改过" in web_build.problem()


def test_every_op_python_sends_fits_the_protocol(monkeypatch):
    """把各种内容都喂一遍，核对真发出去的每一条：名字认识、参数个数和类型都对，协议里的操作也都用上了。"""
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from src.ui import web_message_view as wmv
    monkeypatch.setattr(wmv.WebMessageView, "_load", lambda self: None)       # 不加载页面：只看排队的操作
    v = wmv.WebMessageView()
    sent = []
    real = v._send
    monkeypatch.setattr(v, "_send", lambda *op: (sent.append(json.loads(json.dumps(op))), real(*op)))
    try:
        v.apply_theme()
        v.clear()
        v.show_welcome("标题", ["一句"], [("code_lucide.svg", "解释这段代码", "解释代码")], False)
        v.meta_provider = lambda: {"mode": "手动"}
        v.handle("你\n", "user_label")
        v.append_user_text("> 引用\n\n看看 @a.py")
        v.append_user_command("/review a.py", "全文")
        v.add_user_actions(1)
        v.add_image(QImage(8, 8, QImage.Format.Format_RGB32))
        v.handle("m\n", "ai_label")
        v.handle("等待响应... (3s)", "thinking_indicator")
        v.update_waiting("模型思考中... (5s)")
        v.handle("", "think_header")
        v.handle("想", "think_msg")
        v.on_plan([{"text": "查", "status": "in_progress"}, {"text": "改", "status": "pending"}])
        from src.streaming import SCRIPT_MARK
        v.handle("\n⚡ 执行命令", "tool_tag")
        v.handle(f"python -{SCRIPT_MARK}print(1)", "tool_detail")
        v.handle("1\n✓ 退出码 0\n", "tool_result")
        v.handle("a.py\nb.py", "tool_files")
        pic = QImage(8, 8, QImage.Format.Format_RGB32)
        path = os.path.join(os.environ["LINGXI_DATA_DIR"], "pic.png")
        pic.save(path)
        v.handle(path, "tool_image")
        v._on_thumb(next(iter(v._thumbs)), "data:image/png;base64,AA==")          # 后台画好了（web_thumbs）
        row = {"event": "PreToolUse", "name": "n", "cmd": "c", "status": "拦下", "failed": True, "outcome": "block", "out": "x"}
        v.handle(json.dumps(row), "hook_row")
        v.handle("", "reset_ai_reply")
        v.handle(json.dumps(row | {"event": "Stop"}), "hook_row")
        v.handle("\n✏️ 精确编辑", "tool_tag")
        v.handle("+3 −1", "tool_stat")
        v.handle("\n📄 生成文档", "tool_tag")
        v.handle("已生成 Word：C:/x/a.docx", "tool_result")
        v.handle("继续任务\n细节", "recovery_note")
        v.handle("继续任务\n更多", "recovery_note")
        v.notice("⚠️ 提示")
        v.handle("**正文**", "ai_msg")
        v._paint_stream()
        v.finalize_markdown("<p>x</p>", "x")
        v.retire_message_actions()
        v.add_message_actions(on_copy=lambda: None, on_regen=lambda: None)
        v.show_retry("超时", lambda: None)
        check = {"checker": "ruff", "path": "a.py", "status": "passed", "label": "通过", "detail": "", "summary": "ok"}
        card = v.result_card_class({"tone": "warn", "title": "t", "meta": ["1 个文件"], "resumable": True, "files": ["a.py"],
                                    "validations": [check], "primary_rows": [check | {"stale": True}], "folded_rows": None,
                                    "run_id": "r", "session": object()})
        v.add_result_card(card)
        card.mark_continued()
        v.end_run()
        v.collapse_answered()
        v.scroll_to_end()
        v.scroll_to_step(1)
        v.find_text_async("x", False, print)
        v._send("selectBody", "b1")
    finally:
        monkeypatch.undo()
        v.deleteLater()
        app.processEvents()
    for name, *args in sent:
        assert name in OPS, f"协议里没有这个操作: {name}"
        params, hints = list(inspect.signature(OPS[name]).parameters), typing.get_type_hints(OPS[name])
        assert len(args) == len(params), f"{name} 的参数个数不对: {args}"
        for p, value in zip(params, args):
            assert _matches(value, hints[p]), f"{name} 的 {p} 不符合协议: {value!r}"
    assert set(OPS) == {op[0] for op in sent}, "协议里有这里没覆盖到的操作"


def test_every_event_has_a_handler_with_the_same_arguments():
    from src.ui.web_message_view import WebMessageView
    events = dict(gen_web_protocol.members(web_protocol.HostEvents))
    handlers = {n.removeprefix("_got_") for n in vars(WebMessageView) if n.startswith("_got_")}
    assert handlers == set(events)
    for name, fn in events.items():
        want = {p: q.default for p, q in inspect.signature(fn).parameters.items()}
        got = {p: q.default for p, q in inspect.signature(getattr(WebMessageView, "_got_" + name)).parameters.items() if p != "self"}
        assert got == want, name


# ── 输入区 ──

COMPOSER_OPS = dict(gen_web_protocol.members(web_protocol.ComposerOps))


def _fits(op, ops=COMPOSER_OPS):
    name, *args = op
    assert name in ops, f"协议里没有这个操作: {name}"
    params, hints = list(inspect.signature(ops[name]).parameters), typing.get_type_hints(ops[name])
    assert len(args) == len(params), f"{name} 的参数个数不对: {args}"
    for p, value in zip(params, args):
        assert _matches(value, hints[p]), f"{name} 的 {p} 不符合协议: {value!r}"


def test_every_composer_op_python_sends_fits_the_protocol(monkeypatch, tmp_path, isolated_memory):
    from types import SimpleNamespace

    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication

    from src import input_queue
    app = QApplication.instance() or QApplication([])
    from src.ui import web_message_view as wmv
    from src.ui.model_menu import MenuContent, MenuRow
    from src.ui.web_composer import WebComposer
    monkeypatch.setattr(wmv.WebMessageView, "_load", lambda self: None)
    v = wmv.WebMessageView()
    sent = []
    monkeypatch.setattr(v, "_send", lambda *op: sent.append(json.loads(json.dumps(op))))
    window = SimpleNamespace(
        _list_project_dir=lambda rel: [("a.py", False), ("src", True)] if not rel else [("b.py", False)],
        _menu_content=lambda which: MenuContent("模型", "说明", [MenuRow("A", "a", print, checked=True, number=1), None,
                                                              MenuRow("B", "b", sub="effort", icon="plus_lucide.svg")]))
    c = WebComposer(v, window)
    try:
        c.entry.setPlainText("字")
        c.entry.insertPlainText("x")
        c.entry.insert_block("文件内容", True)
        c.focus()
        path = str(tmp_path / "p.png")
        QImage(8, 8, QImage.Format.Format_RGB32).save(path)
        c.set_images([(path, "b64"), (str(tmp_path / "没有.png"), "b64")])
        c.set_quotes(["引用"])
        c.set_send_button("stop", "停止")
        c.set_plus(True, "上传")
        c.set_model("模型", "模型：")
        c.set_mode("手动", "模式：", warn=False)
        c._got_askMenu("model")
        c._got_askCommands("")
        c._got_askFiles("a", True)
        c._got_pickFile("src")
        c._got_pickFile("b.py")
        c.queue_panel.render_queue(None)
        q = input_queue.new_queue()
        for text in ("> 引用\n\n正文", "二", "三"):
            q["items"].append(input_queue.new_queue_item(text, []))
        q["items"][1]["state"], q["items"][1]["hold_reason"] = input_queue.HELD, "正在编辑"
        q["items"][2]["state"], q["items"][2]["outcome_status"] = input_queue.DONE, "completed"
        monkeypatch.setattr(c, "queue_edit", lambda: q["items"][1]["queue_item_id"])
        c.queue_panel.render_queue(q)
        c.restore()
        c.page_ready()
    finally:
        monkeypatch.undo()
        v.deleteLater()
        app.processEvents()
    for op in sent:
        _fits(op)
    assert set(COMPOSER_OPS) == {op[0] for op in sent}, "协议里有这里没覆盖到的操作"


def test_every_composer_event_has_a_handler_with_the_same_arguments():
    from src.ui.web_composer import WebComposer
    events = dict(gen_web_protocol.members(web_protocol.ComposerEvents))
    assert {n.removeprefix("_got_") for n in vars(WebComposer) if n.startswith("_got_")} == set(events)
    for name, fn in events.items():
        got = [p for p in inspect.signature(getattr(WebComposer, "_got_" + name)).parameters if p != "self"]
        assert got == list(inspect.signature(fn).parameters), name


def test_names_are_not_shared_between_the_parts_of_the_page():
    """同一条通道、按名字分给谁：重名的会悄悄送错地方。"""
    P = web_protocol
    for parts in ((P.PageOps, P.ShellOps, P.SideOps, P.HeaderOps, P.PanelOps, P.ComposerOps, P.CardOps, P.OuterOps),
                  (P.HostEvents, P.ShellEvents, P.SideEvents, P.HeaderEvents, P.PanelEvents, P.ComposerEvents, P.CardEvents, P.OuterEvents)):
        names = [n for cls in parts for n, _fn in gen_web_protocol.members(cls)]
        assert len(names) == len(set(names))


# ── 窗口的摆法、侧栏、顶栏 ──

def test_every_shell_side_and_header_op_python_sends_fits_the_protocol(monkeypatch, isolated_memory):
    from PySide6.QtWidgets import QApplication, QWidget

    from src import file_history, session, state
    from src.control import kb_view
    app = QApplication.instance() or QApplication([])
    from src.ui import web_message_view as wmv
    from src.ui.web_header import WebHeader
    from src.ui.web_sidebar import WebSidebar
    monkeypatch.setattr(wmv.WebMessageView, "_load", lambda self: None)
    index = [{"id": s, "title": t, "project": p, "session_kind": k, "updated": "2026-01-01T00:00:00"}
             for s, t, p, k in (("1", "甲", "C:/p", "code"), ("2", "乙", None, "code"), ("3", "丙", None, "rag"))]
    monkeypatch.setattr("src.agent.list_sessions", lambda *a, kind=None: [e for e in index if e["session_kind"] == kind])
    monkeypatch.setattr(state, "current_project", "C:/p")
    monkeypatch.setattr(file_history, "latest_undoable", lambda *a: None)
    host = QWidget()
    v = wmv.WebMessageView(host=host)
    sent = []
    monkeypatch.setattr(v, "_send", lambda *op: sent.append(json.loads(json.dumps(op))))
    bar = QWidget()
    w = types.SimpleNamespace(theme="light", _header_bar=bar, plan_panel=None, _browser_shown=lambda: False)
    try:
        v.side_place = QWidget()
        v.resize(300, 200)
        v.show()
        v.tell_layout()
        v.hide()
        side, top = WebSidebar(v, w), WebHeader(v, w)
        side.set_workspace(True)
        for state_ in ("none", "reading", "ok", "stale", "indexing", "error"):
            side.set_kb(kb_view.describe(state_, "说明"), state_ == "indexing")
        s = session.Session()
        s.key, s.is_generating = "2", True
        monkeypatch.setitem(session.sessions, "2", s)
        side.refresh_sessions()
        box = side._w._chat_control.sidebar
        box.query, box.results = "词", [{"id": "1", "title": "甲", "project": "C:/p", "snippet": "…"}]
        side.refresh_sessions()
        box.query = ""
        session.get_active().session_kind = "rag"
        side.refresh_sessions()
        side.clear_search()
        side.set_running(2, "两个")
        side._pop(None, 0, 0)
        top.refresh()
        side.restore()
        top.restore()
    finally:
        monkeypatch.undo()
        for x in (v, host, bar):
            x.deleteLater()
        app.processEvents()
    ops = {n: fn for part in (web_protocol.ShellOps, web_protocol.SideOps, web_protocol.HeaderOps) for n, fn in gen_web_protocol.members(part)}
    for op in sent:
        _fits(op, ops)
    assert set(ops) == {op[0] for op in sent}, "协议里有这里没覆盖到的操作"


def test_every_side_and_header_event_has_a_handler_with_the_same_arguments():
    from src.ui.web_header import WebHeader
    from src.ui.web_sidebar import WebSidebar
    P = web_protocol
    for cls, parts in ((WebSidebar, (P.SideEvents,)), (WebHeader, (P.HeaderEvents, P.ShellEvents))):
        events = {n: fn for part in parts for n, fn in gen_web_protocol.members(part)}
        assert {n.removeprefix("_got_") for n in vars(cls) if n.startswith("_got_")} == set(events)
        for name, fn in events.items():
            got = [p for p in inspect.signature(getattr(cls, "_got_" + name)).parameters if p != "self"]
            assert got == list(inspect.signature(fn).parameters), name


# ── 右侧面板 ──

def _until(app, check, secs=20):
    end = time.monotonic() + secs
    while not check():
        app.processEvents()
        assert time.monotonic() < end, "等不到"
        time.sleep(0.01)


def test_every_panel_op_python_sends_fits_the_protocol(monkeypatch, isolated_memory, tmp_path):
    from PySide6.QtWidgets import QApplication, QHBoxLayout, QWidget

    from src import doc_convert
    from test_doc_convert import make_pdf

    from src import background as bg
    from langchain_core.messages import AIMessage, HumanMessage

    from src import debug_log, session, tools
    app = QApplication.instance() or QApplication([])
    from src.ui import web_message_view as wmv
    from src.ui.theme import THEMES
    from src.ui.web_background import WebBackground
    from src.ui.web_debug import WebDebug
    from src.ui.web_panels import WebFilePanel, WebPanels
    from src.ui.web_task import WebTaskPanel
    from test_background_panel import register
    monkeypatch.setattr(wmv.WebMessageView, "_load", lambda self: None)
    host = QWidget()
    v = wmv.WebMessageView(host=host)
    sent = []
    monkeypatch.setattr(v, "_send", lambda *op: sent.append(json.loads(json.dumps(op))))
    footer = QWidget()
    w = types.SimpleNamespace(footer_layout=QHBoxLayout(footer), _task_panel_docked=False)
    try:
        part = WebPanels(v, w)
        task, fp, back = WebTaskPanel(part), WebFilePanel(part, THEMES["light"].__getitem__), WebBackground(part)
        host.show()
        v.setParent(host)
        v.show()
        fp.setParent(host)
        fp.open_file("src/a.py", [(None, "hunk", "@@ -1 +1 @@"), (1, "add", "+x = '一'")], line=1)
        doc, pdf = tmp_path / "a.docx", make_pdf(tmp_path / "a.pdf", pages=3)
        doc.write_bytes(b"x")
        monkeypatch.setattr(doc_convert, "convert", lambda path: doc_convert.Converted(pdf=pdf, engine="Word"))
        fp.open_document("a.docx", str(doc), lambda: [(1, "add", "x")])
        body = fp._docs["a.docx"]
        _until(app, lambda: body.n)
        part.bodies._got_docWant(body.key, body.n, [{"page": 2, "wide": 200, "high": 283, "col": 0, "row": 0}])
        part.bodies._got_docScale(body.key, body.n, 1, 0.7)
        part.bodies._got_docStep(body.key, body.n, 1)
        _until(app, lambda: any(op[0] == "docTile" for op in sent))
        v.tell_layout()
        task.setParent(host)
        task.show()
        tools.update_plan.func("[x] 甲\n[~] 乙")
        task.files_provider = lambda _s: [("a.py", 1, None, False), ("b.py", None, 0, True)]
        task.render_session(session.get_active())
        fp.open_widget_tab("lingxi:background", "后台", back, header="h", hint="h", tooltip="t")
        bg_id = register(command="npm run dev")
        back.refresh()
        back._got_bgPick(back._keys[bg_id])
        debug = WebDebug(part)
        debug._draw()
        call = debug_log.make_record("m", "p", "", [HumanMessage("问"), AIMessage("", tool_calls=[{"name": "t", "args": {}, "id": "1"}])], ["t"], "s")
        call["response"], call["error"] = {"text": "答", "thinking": "想", "tool_calls": [{"name": "t", "args": {}}], "usage": {}}, "错"
        debug._added(call)
        debug._draw()
        debug._got_dbgWhole(call["id"], True)
        debug_log.recorder.record_added.disconnect(debug._added)
        v._send("textSelectAll")            # 右键菜单里点的，菜单在 test_web_background.py
        part.scrolled["task"] = 40
        fp.set_tab_badge("lingxi:background", 2)
        fp.set_expanded(True)
        fp.show_banner("confirm", "等你")
        v.tell_layout()
        part.bodies._got_bodyScrolled(fp._panes["src/a.py"].key, 40, 0)
        v.panels.restore()
        doc.unlink()
        body._look()
        body._look()                         # 连着两眼一样才算
        fp.close_file("a.docx")
    finally:
        monkeypatch.undo()
        with bg._LOCK:
            bg._tasks.clear()
        for x in (v, host, footer, debug):
            x.deleteLater()
        app.processEvents()
    ops = {n: fn for part in (web_protocol.PanelOps, web_protocol.ShellOps) for n, fn in gen_web_protocol.members(part)}
    for op in sent:
        if op[0] != "setup":
            _fits(op, ops)
    in_the_shell = {"site", "siteAddress", "siteStill"}        # 外壳里的侧栏浏览器：test_shell_site.py 每条用例都核对
    assert set(ops) - in_the_shell <= {op[0] for op in sent}, "协议里有这里没覆盖到的操作"
    assert any(op[0] == "layout" and op[-1] and op[-2] for op in sent)
    assert any(op[0] == "taskPanel" and op[2] is None for op in sent), "空状态"
    assert [op for op in sent if op[0] == "docSheets"][-1][2] is None, "文件没了"


def test_every_panel_event_has_a_handler_with_the_same_arguments():
    from src.ui.shell_browser import ShellFilePanel
    from src.ui.web_background import WebBackground
    from src.ui.web_bodies import WebBodies
    from src.ui.web_debug import WebDebug
    from src.ui.web_panels import WebPanels
    from src.ui.web_task import WebTaskPanel
    events = dict(gen_web_protocol.members(web_protocol.PanelEvents))
    where = {n: cls for cls in (WebPanels, WebTaskPanel, WebBackground, WebDebug, WebBodies, ShellFilePanel) for n in vars(cls) if n.startswith("_got_")}
    assert {n.removeprefix("_got_") for n in where} == set(events)
    for name, fn in events.items():
        got = [p for p in inspect.signature(getattr(where["_got_" + name], "_got_" + name)).parameters if p != "self"]
        assert got == list(inspect.signature(fn).parameters), name


# ── 等用户点的卡 ──

def test_every_card_python_sends_fits_the_protocol(monkeypatch):
    """五种卡、各种情形画出来的数据都和协议一致；网页上每个按钮报回来的名字也在协议里。"""
    from src.control.cards import Card
    from src.ui.web_cards import WebCards
    from src.ui.web_markdown import to_html
    sent = []
    page = type("Page", (WebCards,), {"__init__": lambda self: None, "_push": lambda self, keyboard=False: sent.append(
        json.loads(json.dumps([self._view(c) for c in self._cards])))})()
    page._w = types.SimpleNamespace(_md_to_html=to_html)
    q = {"question": "？", "header": "h", "options": [{"label": "a", "recommended": True, "description": "d"}, {"label": "b"}]}
    page._cards = [
        Card("command", ("git status && rm x",), {"rewrite": "改\n前", "stdin": "x", "cwd": "D:/p", "remember_key": "git"}),
        Card("command", ("{}",), {"kind": "mcp", "remember_key": "mcp:x"}), Card("command", ("点",), {"kind": "browser", "destructive": True}),
        Card("edit", ("a.py", "--- a\n+++ b\n@@ -1 @@\n-x\n+y\n z"), {"_op": "edit"}), Card("ask", ([q, {**q, "multi_select": True}],), {}),
        Card("plan", ({"title": "t", "plan": "1. a", "mode": "auto"},), {}), Card("hooks_trust", ({"hooks": [{"label": "l", "name": "n", "run": "r"}] * 9},), {})]
    page._push()
    (args,) = [typing.get_type_hints(web_protocol.CardOps.waitCards)["cards"]]
    assert _matches(sent[0], args)
    assert "".join(t for _s, t in sent[0][3]["body"]) == "--- a\n+++ b\n@@ -1 @@\n-x\n+y\n z\n"
    actions = set(typing.get_args(web_protocol.CardAction))
    pressed = {b["key"] for card in sent[0] for b in card["buttons"]} - {"prev", "next"}      # 这两个另有带题号的事件
    assert pressed <= actions and actions - pressed == {"enter"}


def test_every_card_event_has_a_handler_with_the_same_arguments():
    from src.ui.web_cards import WebCards
    events = dict(gen_web_protocol.members(web_protocol.CardEvents))
    assert {n.removeprefix("_got_") for n in vars(WebCards) if n.startswith("_got_")} == set(events)
    for name, fn in events.items():
        got = [p for p in inspect.signature(getattr(WebCards, "_got_" + name)).parameters if p != "self"]
        assert got == list(inspect.signature(fn).parameters), name


# ── 外壳才用的：弹窗、菜单、底下那一行 ──

def test_every_outer_op_python_sends_fits_the_protocol(monkeypatch):
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication([])
    from src.control import popups
    from src.ui import context_menus as cm
    from src.ui import dialogs as d
    from src.ui import shell_view, web_popups, web_settings
    from PIL import Image
    monkeypatch.setattr(shell_view.ShellMessageView, "_load", lambda self: None)
    monkeypatch.setattr(shell_view.shell_clipboard, "pull", lambda: None)
    monkeypatch.setattr(popups, "SETTLE_S", 0)
    host, sent = QWidget(), []
    v = shell_view.ShellMessageView(host=host, wire=types.SimpleNamespace(tell=lambda **k: None, first_page=""))
    monkeypatch.setattr(v, "_send", lambda *op: sent.append(json.loads(json.dumps(op))))
    page = web_popups.WebPopups(v, host)
    monkeypatch.setattr(d, "page", page)
    monkeypatch.setattr(web_settings.QFileDialog, "getExistingDirectory", lambda *a: "D:/x")

    def wait(self, p):
        self.desk.add(p)
        self.desk.write(p.id, "x")
        if p.kind == "settings":                 # 看一个密钥、选个文件夹、重列一张列表、填错一个数字
            page.settings._got_formReveal(p.id, "qwen_api_key")
            page.settings.window.do("browse", "default_workspace")
            page.settings.window._relist("rules")
            assert page.settings.window.submit({"agent_max_rounds": "x"})
        self.desk.release_all()
        return p
    monkeypatch.setattr(web_popups.WebPopups, "wait", wait)
    try:
        d.confirm_danger(host, "t", "x", "删除", detail="D:/x", detail_label="目录", footnote="注", informative="补充", copyable=False)
        d.critical(host, "t", "x", detail="错")
        d.choose(host, "t", "x", [(1, "甲", d.PRIMARY), (2, "乙", d.DANGER), ("no", "关闭", d.TEXT)], bullets=["目录：D:/x", "话"])
        d.get_text(host, "t", "名字", "旧", placeholder="提示", multiline=True, banner="提醒")
        d.show_text(host, "t", "长")
        page.edit_limits(types.SimpleNamespace(text="", warning="", count=lambda t: ("0 字", False), save=lambda t: ""))
        menu = cm.make_menu(host)
        cm.add_item(menu, "甲", shortcut="Ctrl+C", icon="search.svg", danger=True)
        menu.addSeparator()
        menu.exec(host.mapToGlobal(host.rect().center()), right=True)
        for what in ("Undo", "Redo", "Cut", "Copy", "Paste", "SelectAll"):
            v.edit_field(what)
        page.show("footer", "项目", "提示", "用量", "")
        page.search()
        page.picture(Image.new("RGB", (30, 20)))
        assert page.pictured(next(iter(page._pictures)), "data:image/png;base64,AA==")
        page.settings.open()
        page.settings.edit_hook()
        page.settings.edit_command()
        page.settings.edit_model({"name": "a"})
    finally:
        monkeypatch.undo()
        for x in (v, host):
            x.deleteLater()
        app.processEvents()
    ops = {n: fn for n, fn in gen_web_protocol.members(web_protocol.OuterOps)}
    for op in sent:
        _fits(op, ops)
    assert set(ops) == {op[0] for op in sent}, "协议里有这里没覆盖到的操作"


def test_every_outer_event_has_a_handler_with_the_same_arguments():
    from src.ui.web_popups import WebPopups
    from src.ui.web_settings import WebSettings
    handlers = {n.removeprefix("_got_"): fn for part in (WebPopups, WebSettings) for n, fn in vars(part).items() if n.startswith("_got_")}
    events = dict(gen_web_protocol.members(web_protocol.OuterEvents))
    assert set(handlers) == set(events)
    for name, fn in events.items():
        got = [p for p in inspect.signature(handlers[name]).parameters if p != "self"]
        assert got == list(inspect.signature(fn).parameters), name


def test_the_shell_and_qt_serve_the_same_page():
    """两边照同一份模板拼：CSP 一样，外壳那份只少 qwebchannel.js。"""
    from src.ui.web_message_view import _page_html
    with open(os.path.join(web_build.ROOT, "electron", "page.js"), encoding="utf-8") as f:
        shell = f.read()
    qt = _page_html()
    csp = qt.split('content="', 1)[1].split('"', 1)[0]
    nonce = csp.split("nonce-", 1)[1].split("'", 1)[0]
    assert csp.replace(nonce, "${nonce}") in shell
    assert "{{" not in qt.split("</head>")[0]
