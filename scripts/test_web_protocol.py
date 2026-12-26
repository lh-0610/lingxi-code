"""网页界面的消息协议和构建产物：Python、TS、产物三者对得上。不用装 Node，也不起网页。

「Python 发出去的每一种都合协议」用真窗口（fake_shell.py）喂一遍；「网页能发的每一种都有人接」在这里比名字和参数，真做一遍的在
test_shell_every_click.py。
"""
import inspect
import json
import os
import types
import typing

import pytest
from PIL import Image

import gen_web_protocol
import web_build
from fake_shell import open_window, spin
from src import session, state
from src.control.message_text import Quote
from src.box import Point
from src.ui import web_protocol

P = web_protocol
OPS = {n: fn for part in (P.PageOps, P.ShellOps, P.SideOps, P.HeaderOps, P.PanelOps, P.ComposerOps, P.CardOps, P.OuterOps)
       for n, fn in gen_web_protocol.members(part)}


def ops_of(*parts) -> set:
    return {n for part in parts for n, _fn in gen_web_protocol.members(part)}


@pytest.fixture(scope="module")
def window():
    yield from open_window()


@pytest.fixture()
def w(window, monkeypatch, isolated_memory):
    """真窗口。`w.ops`：这条用例里发给网页的每一条，用完逐条核对协议——不管是不是这条用例要测的那一块。"""
    state.ui_ref = window
    window.ops, real = [], window.chat_area._send
    with monkeypatch.context() as m:
        m.setattr(window.chat_area, "_send", lambda *op: (window.ops.append(json.loads(json.dumps(op))), real(*op)))
        yield window
        for op in window.ops:
            _fits(op)
    window._cards.release_all()
    window.web_popups.desk.release_all()
    window.file_panel.close_all()
    window.chat_area.clear()
    window._refresh_image_preview()
    window._clear_quotes()
    window.entry.clear()
    window._refresh_queue_panel()


def sent(w) -> set:
    return {op[0] for op in w.ops}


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


def test_the_shells_types_are_for_the_electron_we_ship():
    """类型说明的版本和真用的 Electron 对得上：对不上的话，编译时说有的接口运行时可能没有。"""
    import json

    from src.electron_app import VERSION
    with open(os.path.join(web_build.WEB, "package.json"), encoding="utf-8") as f:
        assert json.load(f)["devDependencies"]["electron"] == VERSION


@pytest.mark.parametrize("change", ["shell source", "shell output", "left over"])
def test_the_shells_build_is_watched_too(tmp_path, monkeypatch, change):
    import shutil
    monkeypatch.setattr(web_build, "SHELL", str(tmp_path / "electron"))
    monkeypatch.setattr(web_build, "DIST", str(tmp_path / "electron" / "dist"))
    shutil.copytree(os.path.join(web_build.ROOT, "electron"), tmp_path / "electron")
    if change == "left over":
        (tmp_path / "electron" / "dist" / "旧的.js").write_text("x", encoding="utf-8")
        assert "多出来的" in web_build.problem()
        return
    assert web_build.problem() == ""
    if change == "shell output":
        with open(tmp_path / "electron" / "dist" / "main.js", "a", encoding="utf-8") as f:
            f.write("// 手改")
        assert "被改过" in web_build.problem()
    else:
        (tmp_path / "electron" / "main.ts").unlink()
        assert "没有重新构建" in web_build.problem() or "不完整" in web_build.problem()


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


def test_every_op_python_sends_fits_the_protocol(w, tmp_path, monkeypatch):
    """把各种内容都喂一遍，核对真发出去的每一条：名字认识、参数个数和类型都对，协议里的操作也都用上了。"""
    from src.streaming import SCRIPT_MARK
    v = w.chat_area
    v.apply_theme()
    v.clear()
    v.show_welcome("标题", ["一句"], [("code_lucide.svg", "解释这段代码", "解释代码")], False)
    monkeypatch.setattr(v, "meta_provider", lambda: {"mode": "手动"})
    v.handle("你\n", "user_label")
    v.append_user_text("> 引用\n\n看看 @a.py")
    v.append_user_command("/review a.py", "全文")
    v.add_user_actions(1)
    v.add_image(Image.new("RGB", (8, 8)))
    v.handle("m\n", "ai_label")
    v.handle("等待响应... (3s)", "thinking_indicator")
    v.update_waiting("模型思考中... (5s)")
    v.handle("", "think_header")
    v.handle("想", "think_msg")
    v.on_plan([{"text": "查", "status": "in_progress"}, {"text": "改", "status": "pending"}])
    v.handle("\n⚡ 执行命令", "tool_tag")
    v.handle(f"python -{SCRIPT_MARK}print(1)", "tool_detail")
    v.handle("1\n✓ 退出码 0\n", "tool_result")
    v.handle("a.py\nb.py", "tool_files")
    path = str(tmp_path / "pic.png")
    Image.new("RGB", (8, 8)).save(path)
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
    v._send("selectBody", "b1")             # 右键菜单里点的
    assert ops_of(P.PageOps) <= sent(w), "协议里有这里没覆盖到的操作"


def _answers(events, *classes) -> dict:
    """这几个类里接网页消息的，名字正好是 events 那几种、参数一样。返回 {名字: 接的那个}。"""
    handlers = {n.removeprefix("_got_"): fn for cls in classes for n, fn in vars(cls).items() if n.startswith("_got_")}
    assert set(handlers) == set(events)
    for name, fn in events.items():
        got = [p for p in inspect.signature(handlers[name]).parameters if p != "self"]
        assert got == list(inspect.signature(fn).parameters), name
    return handlers


def _events(*parts) -> dict:
    return {n: fn for part in parts for n, fn in gen_web_protocol.members(part)}


def test_every_event_has_a_handler_with_the_same_arguments():
    from src.ui.shell_view import ShellMessageView
    from src.ui.web_message_view import WebMessageView
    # 「粘贴」是输入区的：外壳里先把系统剪贴板抄过来，再转给它
    events = _events(P.HostEvents) | {"paste": P.ComposerEvents.paste}
    for name, fn in _answers(events, WebMessageView, ShellMessageView).items():
        want = {p: q.default for p, q in inspect.signature(events[name]).parameters.items()}
        assert {p: q.default for p, q in inspect.signature(fn).parameters.items() if p != "self"} == want, name


# ── 输入区 ──

def _fits(op, ops=OPS):
    name, *args = op
    assert name in ops, f"协议里没有这个操作: {name}"
    params, hints = list(inspect.signature(ops[name]).parameters), typing.get_type_hints(ops[name])
    assert len(args) == len(params), f"{name} 的参数个数不对: {args}"
    for p, value in zip(params, args):
        assert _matches(value, hints[p]), f"{name} 的 {p} 不符合协议: {value!r}"


def test_every_composer_op_python_sends_fits_the_protocol(w, monkeypatch, tmp_path):
    from src import input_queue
    from src.ui.model_menu import MenuContent, MenuRow
    c = w.web_composer
    project = tmp_path / "项目"
    (project / "src").mkdir(parents=True)
    for name in ("a.py", "src/b.py"):
        (project / name).write_text("x", encoding="utf-8")
    session.get_active().project = str(project)
    monkeypatch.setattr(w, "_menu_content", lambda which: MenuContent("模型", "说明", [MenuRow("A", "a", print, checked=True, number=1), None,
                                                                                    MenuRow("B", "b", sub="effort", icon="plus_lucide.svg")]))
    c.entry.setPlainText("字")
    c.entry.insertPlainText("x")
    c.entry.insert_block("文件内容", True)
    c.focus()
    path = str(tmp_path / "p.png")
    Image.new("RGB", (8, 8)).save(path)
    c.set_images([(path, "b64"), (str(tmp_path / "没有.png"), "b64")])
    c.set_quotes([Quote("引用", "回复")], full=True)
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
    assert ops_of(P.ComposerOps) <= sent(w), "协议里有这里没覆盖到的操作"
    files = [op for op in w.ops if op[0] == "files"]
    assert files[0][3] and files[-1][2] is True, "真列出了东西，也真进了文件夹"


def test_every_composer_event_has_a_handler_with_the_same_arguments():
    from src.ui.web_composer import WebComposer
    _answers(_events(P.ComposerEvents), WebComposer)


def test_names_are_not_shared_between_the_parts_of_the_page():
    """同一条通道、按名字分给谁：重名的会悄悄送错地方。"""
    for parts in ((P.PageOps, P.ShellOps, P.SideOps, P.HeaderOps, P.PanelOps, P.ComposerOps, P.CardOps, P.OuterOps),
                  (P.HostEvents, P.SideEvents, P.HeaderEvents, P.PanelEvents, P.ComposerEvents, P.CardEvents, P.OuterEvents)):
        names = [n for cls in parts for n, _fn in gen_web_protocol.members(cls)]
        assert len(names) == len(set(names))


# ── 窗口的摆法、侧栏、顶栏 ──

def test_every_shell_side_and_header_op_python_sends_fits_the_protocol(w, monkeypatch):
    from src import file_history
    from src.control import kb_view
    index = [{"id": s, "title": t, "project": p, "session_kind": k, "updated": "2026-01-01T00:00:00"}
             for s, t, p, k in (("1", "甲", "C:/p", "code"), ("2", "乙", None, "code"), ("3", "丙", None, "rag"))]
    monkeypatch.setattr("src.agent.list_sessions", lambda *a, kind=None: [e for e in index if e["session_kind"] == kind])
    monkeypatch.setattr(state, "current_project", "C:/p")
    monkeypatch.setattr(file_history, "latest_undoable", lambda *a: None)
    side, top = w.web_sidebar, w.web_header
    try:
        w.resize(1000, 700)
        w._toggle_sidebar()
        w._toggle_sidebar()
        w.chat_area.tell_layout()
        side.set_workspace(True)
        for state_ in ("none", "reading", "ok", "stale", "indexing", "error"):
            side.set_kb(kb_view.describe(state_, "说明"), state_ == "indexing")
        s = session.Session()
        s.key, s.is_generating = "2", True
        monkeypatch.setitem(session.sessions, "2", s)
        side.refresh_sessions()
        box = w._chat_control.sidebar
        box.query, box.results = "词", [{"id": "1", "title": "甲", "project": "C:/p", "snippet": "…"}]
        side.refresh_sessions()
        box.query, box.results = "", None
        session.get_active().session_kind = "rag"
        side.refresh_sessions()
        side.clear_search()
        side.set_running(2, "两个")
        side._pop(None, 0, 0)
        top.refresh()
        side.restore()
        top.restore()
    finally:
        w.resize(1100, 760)
        session.set_active(session.Session())
        w._sync_header_from_session()
    assert ops_of(P.ShellOps, P.SideOps, P.HeaderOps) <= sent(w), "协议里有这里没覆盖到的操作"
    drawn = [op[1] for op in w.ops if op[0] == "sessions"]
    assert any(r["mark"] for v in drawn for g in v["groups"] for r in g["rows"]) and any(v["found"] for v in drawn) and any(v["empty"] for v in drawn)


def test_every_side_and_header_event_has_a_handler_with_the_same_arguments():
    from src.ui.web_header import WebHeader
    from src.ui.web_sidebar import WebSidebar
    _answers(_events(P.SideEvents), WebSidebar)
    _answers(_events(P.HeaderEvents), WebHeader)


# ── 右侧面板 ──

def test_every_panel_op_python_sends_fits_the_protocol(w, monkeypatch, tmp_path):
    from langchain_core.messages import AIMessage, HumanMessage

    from src import background as bg
    from src import debug_log, doc_convert, tools
    from test_background_panel import register
    from test_doc_convert import make_pdf
    part, fp, task = w.web_panels, w.file_panel, w.plan_panel
    real = task.files_provider
    try:
        w.resize(1700, 800)
        w._render_plan_panel()
        fp.open_file("src/a.py", [(None, "hunk", "@@ -1 +1 @@"), (1, "add", "+x = '一'")], line=1)
        doc, pdf = tmp_path / "a.docx", make_pdf(tmp_path / "a.pdf", pages=3)
        doc.write_bytes(b"x")
        monkeypatch.setattr(doc_convert, "convert", lambda path: doc_convert.Converted(pdf=pdf, engine="Word"))
        fp.open_document("a.docx", str(doc), lambda: [(1, "add", "x")])
        w._settle_file_panel()
        body = fp._docs["a.docx"]
        spin(lambda: body.n, 20000, "转好")
        part.bodies._got_docWant(body.key, body.n, [{"page": 2, "wide": 200, "high": 283, "col": 0, "row": 0}])
        part.bodies._got_docScale(body.key, body.n, 1, 0.7)
        part.bodies._got_docStep(body.key, body.n, 1)
        spin(lambda: "docTile" in sent(w), 20000, "画好一块")
        assert task.isVisible()
        tools.update_plan.func("[x] 甲\n[~] 乙")
        task.files_provider = lambda _s: [("a.py", 1, None, False), ("b.py", None, 0, True)]
        task.render_session(session.get_active())
        bg_id = register(command="npm run dev")
        w._open_background_panel()
        back = w._background_panel
        back.refresh()
        back._got_bgPick(back._keys[bg_id])
        call = debug_log.make_record("m", "p", "", [HumanMessage("问"), AIMessage("", tool_calls=[{"name": "t", "args": {}, "id": "1"}])], ["t"], "s")
        call["response"], call["error"] = {"text": "答", "thinking": "想", "tool_calls": [{"name": "t", "args": {}}], "usage": {}}, "错"
        w._toggle_debug_inspector()
        debug_log.recorder.add(call)
        spin(lambda: any(op[0] == "dbgPage" and op[1]["rows"] for op in w.ops), what="记下这一次")
        row = [op[1]["rows"] for op in w.ops if op[0] == "dbgPage"][-1][-1]["key"]
        part.debug._got_dbgPick(row)
        part.debug._got_dbgWhole(row, True)
        v = w.chat_area
        v._send("textSelectAll")            # 右键菜单里点的，菜单在 test_web_background.py
        part.scrolled["task"] = 40
        fp.set_tab_badge("lingxi:background", 2)
        fp.set_expanded(True)
        fp.show_banner("confirm", "等你")
        v.tell_layout()
        part.bodies._got_bodyScrolled(fp._panes["src/a.py"].key, 40, 0)
        part.restore()
        fp.set_expanded(False)
        doc.unlink()
        body._look()
        body._look()                         # 连着两眼一样才算
        fp.close_file("a.docx")
    finally:
        task.files_provider = real
        with bg._LOCK:
            bg._tasks.clear()
        session.set_active(session.Session())
        w._render_plan_panel()
        fp.close_all()
        w.resize(1100, 760)
    elsewhere = {"siteAddress", "siteStill"}       # 侧栏浏览器：前一个在 test_shell_site.py 核对，后一个是外壳直接给页面的（electron/main.ts）
    assert ops_of(P.PanelOps) - elsewhere <= sent(w), "协议里有这里没覆盖到的操作"
    assert any(op[0] == "layout" and op[-1] and op[-2] for op in w.ops)
    assert any(op[0] == "taskPanel" and op[2] is None for op in w.ops), "空状态"
    assert [op for op in w.ops if op[0] == "docSheets"][-1][2] is None, "文件没了"


def test_every_panel_event_has_a_handler_with_the_same_arguments():
    from src.ui.shell_browser import ShellFilePanel
    from src.ui.web_background import WebBackground
    from src.ui.web_bodies import WebBodies
    from src.ui.web_debug import WebDebug
    from src.ui.web_panels import WebPanels
    from src.ui.web_task import WebTaskPanel
    _answers(_events(P.PanelEvents), WebPanels, WebTaskPanel, WebBackground, WebDebug, WebBodies, ShellFilePanel)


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
    _answers(_events(P.CardEvents), WebCards)


def test_the_cards_the_window_puts_up_fit_too(w):
    """上面那条直接问「画什么」；这条从窗口的入口弹出来，逐条核对在 w 收尾时。"""
    from card_helpers import KINDS, show
    for kind in KINDS:
        show(w, kind, session.get_active())
        w._cards.release_all()
    drawn = [op for op in w.ops if op[0] == "waitCards"]
    assert ops_of(P.CardOps) <= sent(w) and {c["kind"] for op in drawn for c in op[1]} == set(KINDS)


# ── 弹窗、菜单、底下那一行 ──

def test_every_outer_op_python_sends_fits_the_protocol(w, monkeypatch):
    from src.control import popups
    from src.ui import context_menus as cm
    from src.ui import dialogs as d
    from src.ui import web_popups, web_settings
    monkeypatch.setattr(popups, "SETTLE_S", 0)
    v, page = w.chat_area, w.web_popups
    assert d.page is page
    monkeypatch.setattr(web_settings.QFileDialog, "getExistingDirectory", lambda *a: "D:/x")

    from test_usage_stats import TODAY, line, row
    from src import usage_stats
    runs = [usage_stats.Run(TODAY, "s", tuple(line(1, row(cost=("CNY", 1.0)))["ledger"]["models"]))]

    def wait(self, p):
        self.desk.add(p)
        self.desk.write(p.id, "x")
        if p.kind == "settings":                 # 看一个密钥、选个文件夹、重列一张列表、填错一个数字
            page.settings._got_formReveal(p.id, "qwen_api_key")
            page.settings.window.do("browse", "default_workspace")
            page.settings.window._relist("rules")
            page.settings.window._range = "30"
            page.settings.window.show_usage((runs, {}))
            assert page.settings.window.submit({"agent_max_rounds": "x"})
        self.desk.release_all()
        return p
    monkeypatch.setattr(web_popups.WebPopups, "wait", wait)
    d.confirm_danger(w, "t", "x", "删除", detail="D:/x", detail_label="目录", footnote="注", informative="补充", copyable=False)
    d.critical(w, "t", "x", detail="错")
    d.choose(w, "t", "x", [(1, "甲", d.PRIMARY), (2, "乙", d.DANGER), ("no", "关闭", d.TEXT)], bullets=["目录：D:/x", "话"])
    d.get_text(w, "t", "名字", "旧", placeholder="提示", multiline=True, banner="提醒")
    d.show_text(w, "t", "长")
    page.edit_limits(types.SimpleNamespace(text="", warning="", count=lambda t: ("0 字", False), save=lambda t: ""))
    menu = cm.make_menu()
    cm.add_item(menu, "甲", shortcut="Ctrl+C", icon="search.svg", danger=True)
    menu.addSeparator()
    menu.exec(Point(300, 200), right=True)
    for what in ("Undo", "Redo", "Cut", "Copy", "Paste", "SelectAll"):
        v.edit_field(what)
    page.show("footer", "项目", "提示", "用量", "")
    w._tell_footer()
    page.search()
    page.picture(Image.new("RGB", (30, 20)))
    assert page.pictured(next(iter(page._pictures)), "data:image/png;base64,AA==")
    page.settings.open()
    page.settings.edit_hook()
    page.settings.edit_command()
    page.settings.edit_model({"name": "a"})
    assert ops_of(P.OuterOps) <= sent(w), "协议里有这里没覆盖到的操作"


def test_every_outer_event_has_a_handler_with_the_same_arguments():
    from src.ui.web_popups import WebPopups
    from src.ui.web_settings import WebSettings
    _answers(_events(P.OuterEvents), WebPopups, WebSettings)
