"""外壳里的窗口（src/shell/app.py）把各块摆在哪、摆完就停、没有 Qt 也建得起来。在没有 Qt 的进程里跑（conftest.NO_QT_FILES）。

「该摆在哪」是 control/layout.py 算的，和 Qt 布局一个像素不差（test_layout.py）；这里看的是窗口照着它摆了、也照着它告诉网页了。
"""
import itertools
import sys

import pytest

from src.control import layout
from src.control import panels as rules
from src.control.panels import RightPanels
from src.loop_plain import loop as thread
from src.ui.control_host import control_of
from test_shell_view import post, spin, ui, window  # noqa: F401 - 夹具


@pytest.fixture
def kept(ui, monkeypatch):  # noqa: F811
    """偏好存在这里，不碰文件；用完放回原样。"""
    prefs = {}
    monkeypatch.setattr(rules, "_load_ui_prefs", lambda: dict(prefs))
    monkeypatch.setattr(rules, "_save_ui_prefs", lambda p: (prefs.clear(), prefs.update(p)))
    panels = control_of(ui).panels
    was = dict(panels.__dict__)
    yield panels
    ui.file_panel.close_all()
    panels.__dict__.update(was)
    ui.plan_panel.setFixedWidth(rules.TASK_DEFAULT)
    if ui.sidebar.isHidden():
        ui._toggle_sidebar()
    ui.resize(1100, 760)
    thread.spin_once()


def told(w):
    """最后一次告诉网页的摆法：(对话区四条边, 露没露着, 侧栏多宽, 文件面板, 任务面板)。"""
    _op, _strip, edges, shown, side, _buttons, _seq, file, task = w.wire.ops("layout")[-1]
    return edges, shown, side, file and {k: v for k, v in file.items() if k != "top"}, task


@pytest.mark.parametrize("side, tab", itertools.product([True, False], repeat=2))
def test_it_puts_things_where_the_sums_say(ui, kept, side, tab):  # noqa: F811
    if not side:
        ui._toggle_sidebar()
    if tab:
        ui._toggle_debug_inspector()
    for open_, overlay, width in itertools.product([True, False], [True, False], (640, 900, 1171, 1212, 1412, 1700, 2560)):
        kept.__dict__.update(task_open=open_, plan_open=False, file_wanted=460)
        ui.resize(width, 700)
        kept.overlay_open = overlay
        ui.plan_panel.setFixedWidth(360)
        mine = RightPanels()
        mine.__dict__.update(kept.__dict__)
        want = layout.place(mine, layout.Window(width, 700, side=side, task=360, file_kept=tab))
        ui.arrange()
        ui.chat_area.tell_layout()
        ui.chat_area._flush()
        assert told(ui) == (want["chat"], want["shown"], want["side"], want["file"], want["task"]), (width, open_, overlay)
        for panel, place in ((ui.file_panel, want["file"]), (ui.plan_panel, want["task"])):
            assert panel.isVisible() is (place is not None)
            if place is not None:
                assert (panel.width(), panel.x() + panel.width(), panel.y()) == (place["width"], width - place.get("right", 0), layout.TOP)


def test_it_comes_to_rest(ui, kept):  # noqa: F811
    """摆一次会让各块说「我动了」，它们又会让窗口再摆一次：没变就得停下来，不能一直转（那样界面线程就占满了）。"""
    for do in (lambda: ui.resize(1500, 800), ui._toggle_task_panel, ui._toggle_debug_inspector, lambda: ui.resize(700, 800), ui._toggle_task_panel, ui._toggle_sidebar):
        do()
        for _ in range(20):
            if not thread._turn():
                break
        else:
            thread.spin_once()
        assert not thread._jobs and not [t for t in thread._timers if (live := thread._live(t)) is not None and live.interval() == 0], "还有零秒的事没完没了"


def test_enlarging_the_browser_area_and_back(ui, kept, monkeypatch):  # noqa: F811
    """放大：对话区藏着、面板铺满对话区和它原来的位置；收起面板就还原，下次打开是停靠的。"""
    monkeypatch.setattr(ui.file_panel, "has_browser", lambda: True)
    kept.task_open = False
    ui.resize(1400, 800)
    ui._toggle_debug_inspector()
    wide = ui.file_panel.width()
    ui._set_browser_expanded(True)
    assert ui.file_panel.width() == 1400 - layout.SIDE and ui.file_panel.x() == layout.SIDE and not ui.chat_area.isVisible()
    ui.resize(800, 800)
    assert ui.file_panel.isVisible() and ui.file_panel.width() == 800 - layout.SIDE, "窗口窄了也还铺满"
    ui.resize(1400, 800)
    ui._set_browser_expanded(False)
    assert ui.file_panel.width() == wide and ui.chat_area.isVisible()
    ui._set_browser_expanded(True)
    ui.file_panel.collapse()
    assert not ui.file_panel.isVisible() and ui.chat_area.isVisible() and not ui._browser_expanded


def test_dragging_the_edges(ui, kept):  # noqa: F811
    ui.resize(1900, 800)
    ui._toggle_debug_inspector()
    file, task = ui.file_panel, ui.plan_panel
    before = file.width()
    post(ui, t="grabEdge", panel="file", x=900)
    post(ui, t="dragEdge", panel="file", x=870)
    assert file.width() == before + 30 and told(ui)[3]["width"] == before + 30, "当场说：跟手"
    post(ui, t="dragEdge", panel="file", x=1500)
    assert file.width() == rules.FILE_MIN
    post(ui, t="dropEdge", panel="file")
    assert kept.file_wanted == rules.FILE_MIN and rules._load_ui_prefs()["file_panel_width"] == rules.FILE_MIN, "松手记住"
    if not task.isVisible():
        ui._toggle_task_panel()
    post(ui, t="grabEdge", panel="task", x=1540)
    post(ui, t="dragEdge", panel="task", x=1500)
    post(ui, t="dropEdge", panel="task")
    assert task.width() == 400 and rules._load_ui_prefs()["task_panel_width"] == 400


def test_escape_puts_the_overlay_away_first_then_stops_the_run(ui, kept, monkeypatch):  # noqa: F811
    from src import session
    stopped = []
    monkeypatch.setattr(ui, "_force_stop_generation", lambda *a, **k: stopped.append(1))
    ui.resize(700, 800)
    ui._toggle_task_panel()
    assert ui.plan_panel.isVisible() and not kept.docked
    session.get_active().is_generating = True
    try:
        post(ui, t="escape")
        assert not ui.plan_panel.isVisible() and stopped == [], "先收浮层"
        post(ui, t="escape")
        assert stopped == [1], "没有要收的了：停下"
        session.get_active().is_generating = False
        post(ui, t="escape")
        assert stopped == [1]
    finally:
        session.get_active().is_generating = False


def test_a_hand_edited_config_takes_effect(ui, monkeypatch, tmp_path):  # noqa: F811
    """没有 QFileSystemWatcher：隔一阵看一眼修改时间，变了才重读，连着改几次只读最后一次。"""
    import os

    from src.ui import config_watch
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(config_watch, "CONFIG_PATH", str(cfg))
    read = []
    monkeypatch.setattr(config_watch.config_apply, "reload_and_apply", lambda: read.append(cfg.read_text(encoding="utf-8")))
    ui._config_mtime = ui._config_file_mtime()
    ui._look_at_config()
    assert not ui._config_debounce.isActive(), "没变就不读"
    for i, text in enumerate(('{"a":1}', '{"a":2}'), 1):
        cfg.write_text(text, encoding="utf-8")
        os.utime(cfg, ns=(10**18 + i, 10**18 + i))
        ui._look_at_config()
    assert ui._config_debounce.isActive() and read == []
    spin(lambda: read, what="停手以后重读")
    assert read == ['{"a":2}']


def test_pasting_a_file_a_picture_and_words(ui, tmp_path):  # noqa: F811
    """剪贴板里是图：进待发送；是文件：和拖进来一样；是字：贴进输入框。"""
    import io
    import os

    from PIL import Image

    from src.ui import shell_clipboard
    png = io.BytesIO()
    Image.new("RGB", (5, 4), "#336699").save(png, "PNG")
    note = tmp_path / "记录.txt"
    note.write_text("里面的字", encoding="utf-8")
    try:
        shell_clipboard.board.put("旁边的字", png.getvalue())
        post(ui, t="paste")
        (path, _b64), = ui._pending_images
        assert open(path, "rb").read() == png.getvalue()
        os.unlink(path)
        ui._remove_pending_image(0)
        shell_clipboard.board.put("file:///记录.txt", files=[str(note)])
        post(ui, t="paste")
        shell_clipboard.board.put("普通的字")
        post(ui, t="paste")
        spin(lambda: len(ui.wire.ops("insert")) == 2, what="贴进去")
        assert [op[1] for op in ui.wire.ops("insert")] == ["[File: 记录.txt]\n里面的字\n", "普通的字"]
        assert ui.wire.told("clip") == [], "读来的不再写回系统剪贴板"
    finally:
        shell_clipboard.board.put()


def test_sent_pictures_are_drawn_in_the_conversation(ui, tmp_path):  # noqa: F811
    import base64

    from PIL import Image
    Image.new("RGB", (900, 300), "#336699").save(tmp_path / "a.png")
    raw = (tmp_path / "a.png").read_bytes()
    messages = control_of(ui).ui.messages
    messages.append_user_images([(str(tmp_path / "a.png"), base64.b64encode(raw).decode()), ("没有.png", base64.b64encode(b"x").decode())])
    messages.append_history_image(raw)
    spin(lambda: len(ui.wire.ops("image")) == 2, what="画出来")
    assert all(op[2].startswith("data:image/") and op[3] == 480 for op in ui.wire.ops("image")), "读不了的那张跳过"


def test_a_document_a_diff_and_the_commands_open_in_the_panel(ui, kept, tmp_path):  # noqa: F811
    """标签里归网页画的几样：文档按需画页面图，切走的不再看文件变没变，切回来接着；关掉以后的点击不算。"""
    import pypdf
    paper = pypdf.PdfWriter()
    for _ in range(2):
        paper.add_blank_page(300, 400)
    with open(tmp_path / "说明.pdf", "wb") as f:
        paper.write(f)
    ui.resize(1500, 800)
    ui._open_file_in_panel(str(tmp_path / "说明.pdf"))
    ui._settle_file_panel()
    doc = next(iter(ui.file_panel._docs.values()))
    assert doc.isVisible()
    spin(lambda: doc.width() == ui.file_panel.content_rect().width(), what="网页一直不说画好了：过一会儿自己落位")
    spin(lambda: [op for op in ui.wire.ops("docSheets") if op[2]], 20000, "转好")
    sheets = ui.wire.ops("docSheets")[-1][2]
    assert len(sheets["sizes"]) == 2
    post(ui, t="docWant", key=doc.key, n=sheets["n"], tiles=[{"page": 1, "wide": 300, "high": 400, "col": 0, "row": 0}])
    spin(lambda: ui.wire.ops("docTile"), what="画出一块")
    assert ui.wire.ops("docTile")[-1][-1].startswith("data:image/png;base64,")

    ui.file_panel.open_file("a.py", [(1, "add", "x = 1")])
    assert not doc.isVisible() and not doc._poll.isActive()
    spin(lambda: ui.wire.ops("diff"), what="差异")
    ui._open_background_panel()
    commands = ui._background_panel
    assert commands.isVisible() and commands._timer.isActive()
    spin(lambda: ui.wire.ops("bgPage"), what="后台任务页")
    ui.file_panel.collapse()
    assert not commands._timer.isActive(), "看不见就停刷新"
    ui.file_panel.open_document(ui.file_panel.paths()[0], str(tmp_path / "说明.pdf"), list)
    spin(lambda: doc._poll.isActive(), what="接着看")
    ui.file_panel.close_all()
    key = doc.key
    assert key == "" and not doc._poll.isActive() and not ui.file_panel.isVisible() and ui.chat_area.isVisible()


def test_no_name_is_taken_twice(ui):  # noqa: F811
    """子类是照 QWidget / QObject 写的，不知道自己的这套里面有哪些名字：盖掉一个（WebDoc 有过一个 `_look`），露没露着就乱了。"""
    import inspect
    import re

    from src.box_plain import Box, Stack
    from src.loop_plain import Object, Timer
    from src.ui import web_background, web_debug, web_docs  # noqa: F401 - 用到才加载的也要看

    def names(cls):
        return {n for c in cls.__mro__ if c.__module__ in ("src.box_plain", "src.loop_plain") for n in
                {*vars(c), *re.findall(r"self\.(_\w+)[^=\n]*(?<![=!<>])=(?!=)", inspect.getsource(c))} if n.startswith("_") and not n.startswith("__")}

    def below(cls):
        return {s for c in cls.__subclasses__() for s in {c, *below(c)}}
    taken = []
    for cls in below(Object):
        if cls.__module__.startswith("src.") and cls.__module__ not in ("src.box_plain", "src.loop_plain"):
            mine = {n for c in cls.__mro__ if c.__module__.startswith("src.") and c not in (Object, Box, Stack, Timer)
                    for n in {*vars(c), *re.findall(r"self\.(_\w+)[^=\n]*(?<![=!<>])=(?!=)", inspect.getsource(c))}}
            taken += [(cls.__name__, n) for n in mine & names(cls)]
    assert len(below(Object)) > 20 and taken == []


def test_nothing_of_qt_was_brought_in(ui):  # noqa: F811
    assert not [m for m in sys.modules if m.partition(".")[0] in ("PySide6", "shiboken6")]
