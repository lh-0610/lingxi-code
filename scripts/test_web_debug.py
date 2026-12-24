"""网页画的「调试」标签（src/control/debug_view.py、src/ui/web_debug.py）：真窗口、假的外壳那头，不起 Electron。

网页那半在 web/src/panels/debug.test.tsx。
"""
import json
import threading

import pytest
from PySide6.QtWidgets import QApplication

from src import debug_log
from src.control import debug_view
from src.ui.file_panel import DEBUG_KEY
from src.ui.web_debug import WebDebug
from test_shell_view import post, spin, ui, window  # noqa: F401

NASTY = "<img src=x onerror=alert(1)>"


def record(i=0, *, error=None, usage=None, messages=None, text="答", thinking="", calls=(), system="你是助手"):
    rec = debug_log.make_record(f"模型{i}", "openai", "https://api.example.com/v1", [], ["read_file", "write_file"], system)
    rec["request"]["messages"] = messages or [{"role": "user", "content": "问"}]
    rec.update(id=f"r{i}", elapsed_ms=1234, error=error, ts=1_800_000_000)
    rec["response"] = {"text": text, "thinking": thinking, "tool_calls": list(calls), "usage": usage if usage is not None else {"input": 10, "output": 5, "total": 15}}
    return rec


@pytest.fixture(autouse=True)
def empty():
    debug_log.recorder.clear()
    yield
    debug_log.recorder.clear()


@pytest.fixture
def panel(ui):  # noqa: F811
    """开着的「调试」标签，一条都没有、跟着最新。控件是常驻的，几条用例共用一个。"""
    ui.resize(1500, 760)                         # 窄了放不下文件面板
    ui._toggle_debug_inspector()
    spin(lambda: ui.file_panel.is_tab_current(DEBUG_KEY), what="打开")
    post(ui, t="dbgFollow", on=True)
    post(ui, t="dbgClear")
    yield ui
    if ui.file_panel.is_tab_current(DEBUG_KEY):
        ui._toggle_debug_inspector()
    ui.web_panels.scrolled.clear()
    ui.resize(1100, 760)


def last(w, name):
    spin(lambda: w.chat_area._queue == [], what="送出去")
    return w.wire.ops(name)[-1][1:]


def test_what_is_written_about_one_call():
    d = debug_view.detail(record(
        3, usage={"input": 7}, error="超时", thinking="想" * 3000, text="答" * 2500, system="系" * 2000, calls=[{"name": "read_file", "args": {"path": "a.py"}}],
        messages=[{"role": "user", "content": [{"type": "text", "text": "看"}, {"type": "image_url", "image_url": {"url": "data:..."}}]},
                  {"role": "assistant", "content": "", "tool_calls": [{"name": "跑", "args": {"x": "长" * 500}}]}, {"role": "怪", "content": 5}]))
    facts = dict(d["facts"])
    assert facts["Usage"] == "input 7 · output 未知 · 总 未知", "没上报的不能写成 0"
    assert facts["模型"] == "模型3 (openai)" and facts["耗时"] == "1234 ms" and (d["bad"], d["error"]) == (True, "超时")
    assert d["asked"] == "请求（3 条 messages · 2 个工具）" and d["tools"] == "read_file, write_file"
    assert (len(d["system"]), len(d["text"]), len(d["thinking"])) == (1503, 2003, 2003) and d["text_note"] == "text（2500 字）"
    assert [m["head"] for m in d["messages"]] == ["[0] user", "[1] assistant", "[2] 怪"]
    assert d["messages"][0]["text"] == "text: 看\n[image_url]" and d["messages"][2]["text"] == "5"
    assert d["messages"][1]["calls"].startswith('跑({"x": "长') and len(d["messages"][1]["calls"]) == len("跑()") + 120
    assert d["calls"] == ['read_file({"path": "a.py"})'] and debug_view.detail(record())["thinking_note"] == ""
    json.dumps(d)


def test_a_record_without_an_answer_can_be_shown():
    rec = debug_log.make_api_record("视频", "x", "", {"prompt": "猫"})
    d = debug_view.detail(rec)
    assert dict(d["facts"])["端点"] == "（未识别）" and d["text_note"] == "text（0 字）" and d["calls"] == []


def test_f12_opens_and_closes_it(panel):
    assert panel.file_panel.is_tab_current(DEBUG_KEY) and last(panel, "fileShell")[0]["body"] == "debug"
    assert last(panel, "dbgDetail") == [None] and last(panel, "dbgPage")[0]["rows"] == []
    first = panel._debug_inspector
    post(panel, t="debug")
    assert not panel.file_panel.is_tab_current(DEBUG_KEY)
    post(panel, t="debug")
    assert panel._debug_inspector is first and panel.file_panel.is_tab_current(DEBUG_KEY)


def test_calls_made_before_it_was_opened_are_there(ui):  # noqa: F811
    for i in range(3):
        debug_log.recorder.add(record(i))
    was = ui.web_panels.debug
    fresh = WebDebug(ui.web_panels)
    try:
        fresh._draw()
        page = last(ui, "dbgPage")[0]
        assert [r["key"] for r in page["rows"]] == ["r2", "r1", "r0"] and page["current"] == "r2"
    finally:
        ui.web_panels.debug = was
        debug_log.recorder.record_added.disconnect(fresh._added)
        fresh.deleteLater()


def test_following_the_newest_or_staying(panel):
    threading.Thread(target=lambda: debug_log.recorder.add(record(0))).start()       # 真的是工作线程发来的
    spin(lambda: panel._debug_inspector._current == "r0", what="第一条")
    assert last(panel, "dbgDetail")[0]["key"] == "r0"
    post(panel, t="dbgFollow", on=False)
    debug_log.recorder.add(record(1, error="断了"))
    page = last(panel, "dbgPage")[0]
    assert (page["current"], [(r["key"], r["bad"]) for r in page["rows"]]) == ("r0", [("r1", True), ("r0", False)])
    post(panel, t="dbgPick", key="r1")
    assert last(panel, "dbgDetail")[0]["error"] == "断了"
    post(panel, t="dbgFollow", on=True)
    debug_log.recorder.add(record(2))
    assert last(panel, "dbgPage")[0]["current"] == "r2"


def test_only_the_last_fifty_and_one_that_was_pushed_out(panel):
    debug_log.recorder.add(record(0))
    post(panel, t="dbgFollow", on=False)
    for i in range(1, 60):
        debug_log.recorder.add(record(i))
    page = last(panel, "dbgPage")[0]
    assert len(page["rows"]) == 50 and page["rows"][0]["key"] == "r59"
    assert page["current"] in {r["key"] for r in page["rows"]}, "选着的那条被挤掉了：改看还在的"
    now = page["current"]
    for key in ("r0", "nope", None):
        post(panel, t="dbgPick", key=key)
    assert panel._debug_inspector._current == now


def test_nothing_is_sent_while_it_cannot_be_seen(panel):
    panel._toggle_debug_inspector()
    last(panel, "dbgPage")
    panel.wire.said.clear()
    debug_log.recorder.add(record(5))
    spin(lambda: panel._debug_inspector._records and panel.chat_area._queue == [], what="记下了，要发的也发完了")
    assert not panel.wire.ops("dbgPage") and not panel.wire.ops("dbgDetail")
    panel._toggle_debug_inspector()
    assert last(panel, "dbgDetail")[0]["key"] == "r5"


def test_the_whole_record_is_only_sent_when_opened(panel):
    debug_log.recorder.add(record(0, text=NASTY))
    assert last(panel, "dbgWhole") == ["r0", ""] and NASTY not in json.dumps(panel.wire.ops("dbgPage"))
    post(panel, t="dbgWhole", key="r9", on=True)
    assert last(panel, "dbgWhole") == ["r0", ""], "说的是别的那次"
    post(panel, t="dbgWhole", key="r0", on=True)
    key, text = last(panel, "dbgWhole")
    assert key == "r0" and json.loads(text)["response"]["text"] == NASTY
    debug_log.recorder.add(record(1))
    assert last(panel, "dbgWhole") == ["r1", ""], "换了一次就收起"


def test_copy_and_clear(panel):
    debug_log.recorder.add(record(0))
    clip = QApplication.clipboard()
    clip.setText("旧的")
    post(panel, t="dbgCopy", key="r7")
    assert clip.text() == "旧的"
    post(panel, t="dbgCopy", key="r0")
    assert json.loads(clip.text())["id"] == "r0"
    post(panel, t="dbgClear")
    assert debug_log.recorder.all() == [] and last(panel, "dbgPage")[0]["rows"] == [] and last(panel, "dbgDetail") == [None]
    post(panel, t="dbgCopy", key="r0")


def test_a_reloaded_page_gets_it_again(panel):
    debug_log.recorder.add(record(0))
    post(panel, t="dbgWhole", key="r0", on=True)
    post(panel, t="panelScrolled", name="dbgDetail", top=120)
    last(panel, "dbgWhole")
    panel.wire.said.clear()
    panel.heard(json.dumps({"gone": "crashed", "n": panel.chat_area._page_id}))
    spin(lambda: panel.wire.told("load"), what="重新加载")
    post(panel, t="ready")
    assert last(panel, "dbgPage")[0]["current"] == "r0" and last(panel, "dbgDetail")[0]["key"] == "r0" and last(panel, "dbgWhole")[1]
    assert ["panelScroll", "dbgDetail", 120] in panel.wire.ops("panelScroll")
