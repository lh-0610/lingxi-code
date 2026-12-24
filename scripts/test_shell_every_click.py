"""网页能发的每一种事件，在没有 Qt 的后台里都真做一遍：一条错都不许记。在没有 Qt 的进程里跑（conftest.NO_QT_FILES）。

窗口上的方法和 Qt 版是同一份，画 Qt 控件的那些外壳走不到——这里就是核对「真的走不到」：漏了哪条路，跑到就是 NameError / ImportError，
日志里有一条出错。规则对不对各有各的测试，这里不重复；加了新事件这里要补一条（`test_nothing_is_left_out`）。
"""
import json
import logging
import subprocess

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from PIL import Image

import gen_web_protocol
from card_helpers import KINDS, show
from src import debug_log, projects, session
from src.control import popups
from src.loop import Timer
from src.loop_plain import loop as thread
from src.ui import shell_clipboard, web_protocol
from test_shell_view import card_id, post, spin, ui, window  # noqa: F401 - 夹具

DONE = set()             # 发过哪些


@pytest.fixture
def page(ui, tmp_path, monkeypatch, caplog):  # noqa: F811
    """一个有 git 仓库、有历史的会话开在前台；弹出来的一律关掉；不起模型。用完核对没有记下一条错。"""
    monkeypatch.setattr(popups, "SETTLE_S", 0)
    repo = tmp_path / "项目"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "子目录").mkdir()
    for args in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
        subprocess.run(["git", *args], cwd=repo, check=True, stdin=subprocess.DEVNULL, capture_output=True)
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8")
    Image.new("RGB", (40, 30), "#336699").save(tmp_path / "图.png")
    projects.add_project(str(repo))
    sent = []
    for name in ("_do_send", "_run_agent"):
        monkeypatch.setattr(ui, name, lambda *a, _n=name, **k: sent.append((_n, a)) or True)
    sess = session.get_active()
    sess.project = str(repo)
    sess.chat_history[:] = [SystemMessage("你是助手"), HumanMessage("第一句"), AIMessage("看 `a.py:1`，见 https://example.com/\n\n```python\nx = 1\n```"),
                            HumanMessage("第二句"), AIMessage("好")]
    ui._redraw_chat()
    ui._sync_header_from_session()
    ui._refresh_project_indicator()
    ui.sent, ui.repo, ui.picture_file = sent, repo, str(tmp_path / "图.png")

    def close_whatever_opens():
        if ui.web_popups.desk.top is not None:
            ui.web_popups.desk.release_all()
    closer = Timer(interval=5)
    closer.timeout.connect(close_whatever_opens)
    closer.start()
    ui.resize(1500, 800)
    yield ui
    closer.stop()
    ui._clear_quotes()
    ui._pending_images.clear()
    ui._refresh_image_preview()
    ui.entry.clear()
    ui.file_panel.close_all()
    if ui.sidebar.isHidden():
        ui._toggle_sidebar()
    for one in session.live_sessions():
        one.stop_flag = False
    thread.spin_once()
    wrong = [r.getMessage() + (f"\n{r.exc_text}" if r.exc_text else "") for when in ("setup", "call") for r in caplog.get_records(when) if r.levelno >= logging.ERROR]
    assert not wrong, "\n\n".join(wrong)


def say(w, t, **event):
    DONE.add(t)
    post(w, t=t, **event)
    for _ in range(3):
        thread.spin_once()


def last(w, name):
    w.chat_area._flush()
    got = w.wire.ops(name)
    assert got, f"网页没收到过 {name}"
    return got[-1][1:]


def test_the_conversation(page):
    w = page
    say(w, "ready")
    say(w, "painted", seq=w.chat_area.seq, width=w.width(), height=w.height())
    say(w, "scroll", v=10, max=100)
    say(w, "clickable", n=1, width=1500, rects=[[0, 0, 40, 40]])
    for href in ("https://example.com/", "http://127.0.0.1:1/", "lingxi-file:a.py:1", "action:copy_code:0", "别的"):
        say(w, "link", href=href)
    say(w, "file", path="a.py")
    say(w, "copy", text="字")
    say(w, "quote", text="引用这句")
    say(w, "find", n=1, total=2)
    w._render_markdown("刚写完的一段")
    body = next(iter(w.chat_area._md))
    say(w, "menu", x=5, y=6, text="选中", href="https://example.com/", label="例子", body=body)
    indexes = [op[1] for op in w.wire.ops("userActions")]
    assert len(indexes) == 2
    for action in ("save", "edit", "fork"):
        say(w, "user", action=action, index=indexes[-1])
    say(w, "button", key=last(w, "actions")[0], action="copy")
    w._show_retry("断了")
    say(w, "button", key=last(w, "retry")[0], action="retry")
    control = w._chat_control.ui
    control.show_result_card({"run_id": "r1", "status": "completed", "work_dir": str(w.repo), "changed_files": ["a.py"], "verify_output": "通过", "resumable": False})
    key = last(w, "card")[0]
    for action in ("diff", "output", "continue"):
        say(w, "card", key=key, action=action)
    say(w, "card", key=key, action="file", path="a.py")
    area = w.chat_area
    area.handle("ai", "ai_label")
    area.handle("🔧 生成文档", "tool_tag")
    area.handle(f"已生成 PDF：{w.repo}\\没有.pdf", "tool_result")
    area.handle(w.picture_file, "tool_image")
    say(w, "doc", key=last(w, "tool")[0], action="view")
    spin(lambda: w.wire.ops("toolImage"), what="缩略图")
    say(w, "image", key=last(w, "toolImage")[1])
    say(w, "user", action="rewind", index=indexes[0])


def test_the_blank_page_and_escape(page):
    w = page
    w._show_empty_state()
    say(w, "suggest", index=0)
    say(w, "openSettings")
    say(w, "escape")


def test_the_side_and_the_header(page):
    w = page
    from src import agent
    first = session.get_active()
    agent.save_session() if hasattr(agent, "save_session") else None
    w._refresh_session_list()
    say(w, "newChat")
    view = last(w, "sessions")[0]
    groups = {g["name"]: g for g in view["groups"]}
    assert w.repo.name in groups
    say(w, "searchSessions", n=w.chat_area.sidebar._search_n, text="第一", now=True)
    spin(lambda: (last(w, "sessions")[0]["found"] is not None), what="搜索结果")
    say(w, "searchSessions", n=w.chat_area.sidebar._search_n, text="", now=True)
    for g in last(w, "sessions")[0]["groups"]:
        say(w, "moreSessions", key=g["key"])
        say(w, "groupMenu", key=g["key"], x=200, y=100)
        say(w, "foldGroup", key=g["key"])
        say(w, "foldGroup", key=g["key"])
    rows = [r for g in last(w, "sessions")[0]["groups"] for r in g["rows"]]
    for r in rows[:2]:
        say(w, "sessionMenu", key=r["key"], x=200, y=100)
        say(w, "openSession", key=r["key"])
    say(w, "pickWorkspace", kb=True)
    say(w, "kbPick")
    say(w, "kbReindex")
    say(w, "pickWorkspace", kb=False)
    session.set_active(first)
    w._sync_header_from_session()
    head = w.chat_area.header
    for key in ("sidebar", "sidebar", "undo", "isolation", "isolation", "role", "search", "theme", "theme", "browser", "task_panel", "task_panel"):
        button = head._buttons.get(key)
        assert button is not None or key in ("undo", "isolation"), key
        say(w, "headerClick", scene=head._scene, key=key, x=600, y=50)
    say(w, "projectMenu")


def test_the_box(page):
    w = page
    for name in ("plus", "model", "effort", "more", "mode"):
        say(w, "askMenu", name=name)
        items = [i for i in last(w, "openMenu")[3] if i["key"]]
        if items:
            say(w, "pickMenu", key=items[0]["key"])
    say(w, "askCommands", prefix="")
    names = {c["name"] for c in last(w, "commands")[1]}
    for name in ("help", "compact", "plan", "act", "clear"):
        assert name in names
        say(w, "runCommand", name=name)
    say(w, "newCommand", prefix="审查")
    say(w, "askFiles", query="", fresh=True)
    assert {r["name"] for r in last(w, "files")[2]} >= {"a.py", "子目录"} or session.get_active().project != str(w.repo)
    say(w, "pickFile", name="子目录")
    say(w, "pickFile", name="..")
    say(w, "typing")
    say(w, "typed", n=w.entry._version, text="你好 @a.py")
    say(w, "composerHeight", h=130)
    w._add_pending_image(w.picture_file)
    say(w, "removeImage", key=last(w, "images")[0][0]["key"])
    say(w, "quote", text="引用这句")
    say(w, "removeQuote", key=last(w, "quotes")[0][0]["key"])
    say(w, "inputMenu", x=1, y=2, selected=True, empty=False, undo=True, redo=True)
    say(w, "fieldCopied", text="框里的")
    shell_clipboard.board.put("贴的")
    say(w, "paste")
    say(w, "enter")
    say(w, "typed", n=w.entry._version, text="再来")
    say(w, "sendClick")
    assert w.sent


def test_the_queue(page):
    w = page
    sess = session.get_active()
    sess.is_generating = True
    try:
        for text in ("第一条", "第二条", "第三条"):
            assert w._enqueue_input(sess, text, [])
        rows = last(w, "queue")[0]["rows"]
        say(w, "queueAction", id=rows[0]["id"], action="edit")
        say(w, "queueSave", text="改过的")
        say(w, "queueAction", id=rows[1]["id"], action="edit")
        say(w, "queueCancel")
        say(w, "queueAction", id=rows[1]["id"], action="delete")
        say(w, "queueAction", id=rows[2]["id"], action="process_now")
        say(w, "queueResume")
    finally:
        sess.is_generating = False


def test_the_panels(page):
    w = page
    from src import background, task_state
    sess = session.get_active()
    task_state.create_or_attach_task(sess)
    sess.current_plan = [{"text": "甲", "status": "in_progress"}, {"text": "乙", "status": "pending"}]
    w._render_plan_panel(sess.current_plan)
    if not w.plan_panel.isVisible():
        w._toggle_task_panel()
    view = last(w, "taskPanel")
    say(w, "taskStep", key=view[1]["steps"][0]["key"])
    say(w, "taskUndo", key="别的")
    say(w, "taskLimits", scene=view[0])
    say(w, "taskMore", what="files")
    w.plan_panel._files = {"f1": "a.py"}
    say(w, "taskFile", key="f1")
    assert "a.py" in w.file_panel.paths()
    w.file_panel.open_document("说明.pdf", str(w.repo / "说明.pdf"), list)
    doc = next(iter(w.file_panel._docs.values()))
    n = doc.n
    say(w, "docTab", key=doc.key, changes=True)
    say(w, "docStep", key=doc.key, n=n, by=1)
    say(w, "docScale", key=doc.key, n=n, by=1, scale=1.0)
    say(w, "docAt", key=doc.key, n=n, page=1, place=0.5)
    say(w, "docWant", key=doc.key, n=n, tiles=[])
    say(w, "docFile", key=doc.key, what="open")
    say(w, "bodyScrolled", key=doc.key, top=5, left=0)
    say(w, "panelScrolled", name="task", top=3)
    say(w, "textMenu", x=5, y=5, text="一段")
    say(w, "openBackground")
    say(w, "bgScope", mine=False)
    say(w, "bgRefresh")
    say(w, "bgInfo", on=True)
    say(w, "bgFollow", on=False)
    say(w, "bgSplit", height=200)
    for t in ("bgPick", "bgStop", "bgOpen"):
        say(w, t, key="没有这条")
    assert background.list_snapshots() is not None
    debug_log.recorder.add(debug_log.make_record("m", "openai", "https://x/v1", [], ["read_file"], "你是助手"))
    say(w, "debug")
    key = last(w, "dbgPage")[0]["rows"][0]["key"]
    say(w, "dbgPick", key=key)
    say(w, "dbgFollow", on=False)
    say(w, "dbgCopy", key=key)
    say(w, "dbgWhole", key=key, on=True)
    say(w, "dbgSplit", height=200)
    say(w, "dbgClear")
    tabs = [t["key"] for t in last(w, "fileShell")[0]["tabs"]]
    say(w, "pickTab", key=tabs[0])
    say(w, "newWebTab")
    say(w, "expandBrowser", on=True)
    for t, more in (("grabEdge", {"x": 900}), ("dragEdge", {"x": 880}), ("dropEdge", {})):
        for panel in ("file", "task"):
            say(w, t, panel=panel, **more)
    say(w, "closeTab", key=tabs[-1])
    say(w, "collapsePanel")


@pytest.mark.parametrize("kind", KINDS)
def test_the_cards(page, kind):
    w = page
    _holder, done = show(w, kind, session.get_active())
    id = card_id(w, kind)
    say(w, "cardDrawn", id=id)
    say(w, "cardText", id=id, text="意见")
    say(w, "planMode", id=id, mode="manual")
    say(w, "askOther", id=id, rev=0, text="别的")
    say(w, "askPick", id=id, q=0, k=1)
    say(w, "askGo", id=id, q=0, to=0)
    say(w, "askNext", id=id, q=0)
    if not done.is_set():
        say(w, "cardPress", id=id, action={"command": "allow", "edit": "allow", "ask": "skip", "plan": "reject", "hooks_trust": "never"}[kind])
    DONE.add("cardPress")
    w._cards.release_all()


def test_popups(page):
    """弹窗自己的那几种在 test_shell_popups.py、test_shell_settings.py 里逐个真用过，这里只发对不上号的。"""
    w = page
    for t, more in (("popupDrawn", {}), ("popupPress", {"key": "b0", "text": ""}), ("popupEnter", {"on": "", "text": ""}), ("popupClose", {}), ("popupText", {"text": "x"}),
                    ("popupCheck", {"on": True}), ("popupCopy", {}), ("formSave", {"values": {}}), ("formReveal", {"key": "x"}), ("settingsDo", {"what": "about"})):
        say(w, t, id="没有这个", **more)


def test_the_side_browser(page, monkeypatch, tmp_path):
    """工具条、空白页、打不开的页、网站弹的框、下载、登录、状态卡、开发者工具；两个菜单里的每一项都真点。"""
    from src.browser import page as pages
    from src.ui import desktop, helpers, shell_site
    from src.ui.web_popups import WebMenu
    from test_shell_site_spot import report
    w, picked = page, []
    monkeypatch.setattr(shell_site, "_SETTLE_S", 0)
    monkeypatch.setattr(pages, "model_acting", lambda: False)
    monkeypatch.setattr(desktop.FileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(tmp_path / "b.zip"), "")))
    monkeypatch.setattr(helpers, "reveal_in_folder", picked.append)          # 不真开资源管理器
    site = w.wire.site

    def ask(n, kind, **more):
        site.hear({"ask": n, "tab": 1, "kind": kind, "url": "http://127.0.0.1/a", "text": "字", **more})
        thread.spin_once()
    say(w, "headerClick", scene=w.chat_area.header._scene, key="browser", x=600, y=50)
    report(w, 1, current=1)
    spin(lambda: w.file_panel._site() is not None, what="网页标签")
    report(w, 1, current=1, url="about:blank", title="")
    row = last(w, "site")[0]["recents"][0]["key"]
    say(w, "siteOpen", key="w1", row=row)
    report(w, 1, current=1, back=True, forward=True)
    say(w, "siteGo", key="w1", text="127.0.0.1:1/x")
    say(w, "siteGo", key="w1", text="file:///x")
    bad = {"url": "https://127.0.0.1:8443/", "desc": "ERR_CERT_AUTHORITY_INVALID"}
    for what in ("back", "forward", "reload", "stop", "tools", "popTools", "tools", "tools"):
        say(w, "siteDo", key="w1", what=what)
    say(w, "siteTools", key="w1", height=200)
    report(w, 1, current=1, failed="ERR_CONNECTION_REFUSED", going="http://127.0.0.1:1/")
    say(w, "siteDo", key="w1", what="background")
    w.file_panel.show_browser_tab(1)
    w.file_panel.open_last_browser()
    for nav, what, back in ((2, "proceed", False), (3, "leave", True), (4, "leave", False)):
        report(w, 1, current=1, failed=bad["desc"], cert=bad, nav=nav, back=back)
        say(w, "siteDo", key="w1", what=what)
    report(w, 1, current=1, nav=5)
    for n, kind, how in ((1, "alert", "yes"), (2, "confirm", "no"), (3, "prompt", "yes"), (4, "download", "save"), (5, "download", "saveAs"), (6, "download", "no")):
        ask(n, kind, size=5, folder=str(tmp_path))
        say(w, "siteAnswer", key="w1", id=f"q{n}", how=how, text="填的", mute=False)
    ask(7, "auth")
    say(w, "siteLogin", key="w1", id="q7", user="u", password="p")
    site.hear({"saved": [str(tmp_path / "b.zip"), True]})
    thread.spin_once()
    for what in ("open", "reveal"):
        say(w, "siteSaved", key="w1", what=what)
    site.activity.emit("点击")
    site.cursor_event.emit(1, 5.0, 5.0, "click", "点「好」")
    say(w, "siteHalt", key="w1")
    site.activity.emit("")

    def every(menu, _at=None, right=False):
        picked.extend(i.text for i in menu.items if i is not None)
        for item in menu.items:
            if item is not None and item.enabled and item.text != "关闭浏览器":
                item.run()
    monkeypatch.setattr(WebMenu, "exec", every)
    say(w, "siteMore", key="w1", x=900, y=90)
    report(w, 1, current=1, nav=6)
    w.file_panel.open_last_browser()
    spin(lambda: w.file_panel.site_spot() is not None, what="又开了、网页露着")
    for at in ({}, {"link": "http://a.b/", "text": "选中"}, {"text": "选中"}, {"edit": True, "can": {n: True for n in ("canUndo", "canRedo", "canCut", "canCopy", "canPaste", "canSelectAll")}}):
        site.hear({"menu": {"tab": 1, "x": 5, "y": 5, "link": "", "text": "", "edit": False, "can": {}, **at}})
        thread.spin_once()
    assert {"清掉浏览器数据…", "检查元素", "粘贴", "打开链接"} <= set(picked)
    pages.close_browser()


def test_nothing_is_left_out(page, request):
    """协议里的每一种事件都发过。只跑一部分用例时不算。"""
    P = web_protocol
    events = {n for cls in (P.HostEvents, P.ShellEvents, P.SideEvents, P.HeaderEvents, P.PanelEvents, P.ComposerEvents, P.CardEvents, P.OuterEvents)
              for n, _fn in gen_web_protocol.members(cls)}
    here = [i for i in request.session.items if i.path == request.node.path]
    if len(here) < 14:
        pytest.skip("只跑了一部分")
    assert events - DONE == set() and DONE <= events, json.dumps(sorted(events - DONE))
