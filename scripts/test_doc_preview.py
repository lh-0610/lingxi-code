"""右侧面板的文档预览：转换、翻页缩放、文件变了自动刷新、各种看不了的情况、三处入口开的是同一个标签。

真窗口、假外壳，不起 Electron，看的是发给网页的那份；转换一律换成假的（复制一份现成 PDF），不启动 Office。
规则本身（什么时候转、停在哪一页）在 test_pane_rules.py，网页真画出来的样子在 test_web_files.py，真 Office 的版面在 test_office_real.py。
"""
import json
import os
import shutil
import subprocess
import threading

import pytest

from src import doc_convert as C
from src import doc_writers as W
from src import state, tools_git
from src.loop import loop as thread
from src.ui import doc_jobs, web_docs
from test_doc_convert import make_pdf
from test_shell_view import post, spin, ui, window  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


def _docx(path, text="正文"):
    path.write_bytes(W.build_docx(f"# 标题\n\n{text}", lambda p: None)[0])
    return path


class _Converter:
    """假的转换：记下转了哪些版本；pages 是这次的页数；error 由用例给。

    要在「正在转」的时候做点什么，用 hold()：转到一半停住，等用例 release()。别用 sleep 去赶时间，机器一慢就赶不上。"""

    def __init__(self, tmp_path):
        self.samples = {n: make_pdf(tmp_path / f"sample{n}.pdf", pages=n) for n in (1, 5)}
        self.seen, self.pages, self.error, self.extra = [], 5, None, {}
        self._go = threading.Event()
        self.release = self._go.set
        self.release()

    def hold(self):
        self._go.clear()

    def __call__(self, path, should_stop=None):
        with open(path, "rb") as f:
            self.seen.append(f.read())
        pages = self.pages
        assert self._go.wait(60)
        if self.error:
            raise self.error
        return C.Converted(pdf=self.samples[pages], **{"engine": "Word", **self.extra})


@pytest.fixture()
def converter(tmp_path, monkeypatch):
    made = _Converter(tmp_path)
    monkeypatch.setattr(C, "convert", made)
    monkeypatch.setattr(web_docs, "POLL_MS", 60)
    yield made
    made.release()


@pytest.fixture()
def panel(ui, converter):
    """窗口够宽，文件面板放得下。"""
    ui.resize(1440, 900)
    yield ui.file_panel
    ui.file_panel.close_all()
    ui.resize(1100, 760)


class _Doc:
    """开着的一份预览，和网页上它画着什么、点了什么。"""

    def __init__(self, ui, rel):
        self.ui, self.body = ui, ui.file_panel._docs[rel]
        self.key, self.desk = self.body.key, self.body._desk

    def said(self, name):
        """最后一次发给网页的（某个操作），没发过是 None。"""
        self.ui.chat_area._flush()
        got = [op[2:] for op in self.ui.wire.ops(name) if op[1] == self.key]
        return got[-1] if got else None

    @property
    def bar(self):
        return self.said("docBar")[0]

    @property
    def sheets(self):
        """有几页；没有页面可看是 0。"""
        got = self.said("docSheets")
        return len(got[0]["sizes"]) if got and got[0] else 0

    @property
    def changes(self):
        got = self.said("diff")
        return "".join(run["text"] for run in got[0]["runs"]) if got else ""

    def ready(self):
        spin(lambda: self.sheets and not self.desk.pages_ticket, 20000, "转好")
        return self

    def press(self, event, **more):
        if event in ("docStep", "docScale", "docAt"):
            more["n"] = self.body.n
        view = self.ui.chat_area
        view.from_page(view._page_id, json.dumps({"t": event, "key": self.key, **more}))        # post() 自己有个参数也叫 page


@pytest.fixture()
def preview(ui, panel):
    def make(path, changes=lambda: [(1, "add", "新的一行")]):
        panel.open_document(path.name, str(path), changes)
        ui._settle_file_panel()
        spin(lambda: panel._docs[path.name]._poll.isActive() and not ui.web_panels._aims, what="露出来、摆好")
        return _Doc(ui, path.name)
    return make


# ── 页面 ──

def test_converting_then_pages_with_who_laid_them_out(converter, preview, tmp_path):
    converter.hold()
    doc = preview(_docx(tmp_path / "a.docx"))
    spin(lambda: converter.seen, what="开始转")
    assert doc.sheets == 0 and "正在转换" in doc.bar["message"] and doc.bar["busy"] and not doc.bar["can_open"]
    converter.release()
    doc.ready()
    assert doc.sheets == 5 and (doc.bar["message"], doc.bar["busy"]) == ("", False)
    assert doc.bar["note"] == "由 Word 排版" and doc.bar["page"] == "1 / 5 页"


def test_paging_and_zoom(converter, preview, tmp_path):
    doc = preview(_docx(tmp_path / "a.docx")).ready()
    assert not doc.bar["prev"] and doc.bar["next"]
    doc.press("docStep", by=1)
    doc.press("docStep", by=1)
    assert doc.bar["page"] == "3 / 5 页" and doc.said("docGo")[0] == 3
    doc.press("docScale", by=1, scale=0.8)
    assert doc.bar["zoom"] == "100%" and doc.said("docZoom") == [1.0], "从现在的大小接着放大，不是从 100% 跳"
    assert doc.bar["page"] == "3 / 5 页", "缩放不换页"
    doc.press("docScale", by=0, scale=1)
    assert doc.bar["zoom"] == "适合宽度" and doc.said("docZoom") == [None]


def test_there_is_no_page_zero(converter, preview, tmp_path):
    doc = preview(_docx(tmp_path / "a.docx")).ready()
    doc.press("docStep", by=-1)
    doc.press("docStep", by=9)
    doc.press("docAt", page=6, place=5.0)
    assert doc.desk.page == 1
    doc.press("docAt", page=5, place=4.0)
    assert doc.bar["page"] == "5 / 5 页" and doc.bar["prev"] and not doc.bar["next"]


def test_the_bar_follows_the_width_of_the_panel(panel, converter, preview, tmp_path):
    doc = preview(_docx(tmp_path / "a.docx")).ready()
    assert doc.bar["arrows"] and doc.bar["percent"]
    doc.body.resize(330, 600)
    assert not doc.bar["arrows"] and not doc.bar["percent"], "拖窄了先让出翻页箭头"


def test_a_single_page_has_no_arrows(converter, preview, tmp_path):
    converter.pages = 1
    doc = preview(_docx(tmp_path / "a.docx")).ready()
    assert not doc.bar["arrows"] and doc.bar["page"] == "1 / 1 页"


@pytest.mark.parametrize("extra, words", [
    ({"engine": "LibreOffice"}, "由 LibreOffice 排版，和用 Office 打开可能有出入"),
    ({"engine": "LibreOffice", "notes": ["数值、出错的格、显示成 #### 的格都没核对"]}, "由 LibreOffice 排版，和用 Office 打开可能有出入"),
    ({"removed": 2}, "由 Word 排版 · 去掉了 2 处外部引用（远程模板、链接的图片或数据），和原样可能有出入"),
    ({"engine": "Excel", "page_sheets": ["销售"] * 5}, "工作表「销售」 · 由 Excel 排版"), ({"engine": ""}, "")])
def test_note_says_what_you_are_looking_at(converter, preview, tmp_path, extra, words):
    converter.extra = extra
    assert preview(_docx(tmp_path / "a.docx")).ready().bar["note"] == words


# ── 自动刷新 ──

def test_a_burst_of_edits_is_converted_once_and_the_place_is_kept(converter, preview, tmp_path):
    path = _docx(tmp_path / "a.docx")
    doc = preview(path).ready()
    doc.press("docAt", page=4, place=3.4)
    doc.body._poll.stop()                       # 每秒看一眼的那一下由用例来按：改一次、看一眼
    for i in range(6):
        _docx(path, f"第 {i} 版")
        os.utime(path, (i, i))                  # 连着写得太快，文件时间可能还没走
        doc.body._poll.timeout.emit()
    assert len(converter.seen) == 1, "还在接着改，先不转"
    doc.ui.wire.said.clear()
    doc.body._poll.timeout.emit()               # 这一眼和上一眼一样：改完了
    assert doc.bar["note"] == "由 Word 排版 · 文件变了，正在更新…" and doc.said("docSheets") is None, "更新的时候旧的页面还在"
    spin(lambda: len(converter.seen) == 2 and not doc.desk.pages_ticket, 20000, "转好")
    assert converter.seen[-1] == path.read_bytes()
    doc.body._poll.timeout.emit()
    assert len(converter.seen) == 2, "没再变就不再转"
    assert doc.bar["page"] == "4 / 5 页" and doc.said("docGo") is None, "页数没变：停在正看的那一处，一点不动"
    converter.pages = 1
    doc.body._poll.start()
    _docx(path, "变短了")
    spin(lambda: doc.sheets == 1, 20000, "变短了")
    assert doc.bar["page"] == "1 / 1 页"


def test_change_during_a_conversion_is_picked_up_afterwards(panel, converter, preview, tmp_path):
    converter.hold()
    path = _docx(tmp_path / "a.docx")
    doc = preview(path)
    spin(lambda: converter.seen, what="开始转")
    _docx(path, "转的时候又改了")
    last = path.read_bytes()
    for _ in range(3):
        doc.body._poll.timeout.emit()
    panel.open_file("b.py", [])
    panel.tabs.setCurrentIndex(0)               # 切走再切回来也不多转一个
    thread.spin_once()
    assert len(converter.seen) == 1, "一次只转一个"
    converter.release()
    spin(lambda: converter.seen[-1] == last and not doc.desk.pages_ticket, 20000, "再转最新的")
    assert len(converter.seen) == 2


def test_nothing_is_watched_while_hidden(panel, converter, preview, tmp_path):
    path = _docx(tmp_path / "a.docx")
    doc = preview(path).ready()
    panel.open_file("b.py", [])
    _docx(path, "藏着的时候改的")
    from src.loop import Timer
    later = []
    Timer.singleShot(400, lambda: later.append(1))
    spin(lambda: later, what="过一会儿")
    assert len(converter.seen) == 1
    panel.tabs.setCurrentIndex(0)
    spin(lambda: len(converter.seen) == 2 and not doc.desk.pages_ticket, 20000, "露出来就补")


# ── 看不了 ──

def test_failure_says_why_and_recovers_when_the_file_changes(converter, preview, tmp_path):
    converter.error = C.ConvertError("这台电脑没装 Word，也没装 LibreOffice")
    path = _docx(tmp_path / "a.docx")
    doc = preview(path)
    spin(lambda: doc.bar["message"] == "这台电脑没装 Word，也没装 LibreOffice", what="说原因")       # 我们自己写的原因照抄
    assert doc.bar["can_open"] and not doc.bar["busy"] and not doc.bar["tools"]
    converter.error = None
    _docx(path, "修好了")
    doc.ready()


def test_deleted_file_is_said_and_comes_back(converter, preview, tmp_path):
    path = _docx(tmp_path / "a.docx")
    doc = preview(path).ready()
    path.unlink()
    spin(lambda: "不在了" in doc.bar["message"], what="说一声")
    assert doc.sheets == 0 and not doc.bar["can_open"] and not doc.bar["tools"]
    _docx(path)
    doc.ready()


def test_unexpected_error_is_shown_not_swallowed(converter, preview, tmp_path):
    converter.error = RuntimeError("没想到的错")
    doc = preview(_docx(tmp_path / "a.docx"))
    spin(lambda: doc.bar["message"] == "预览失败：没想到的错", what="说一声")


@pytest.mark.parametrize("made,words", [("坏的", "PDF 打不开，可能已损坏"), ("没有页面", "一句说明\n又一句"), ("没说原因", "没有页面可看")])
def test_what_it_says_when_there_are_no_pages(converter, preview, tmp_path, made, words):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4\nnothing here")
    converter.samples[5] = str(bad) if made == "坏的" else ""
    converter.extra = {"notes": ["一句说明", "又一句"]} if made == "没有页面" else {}
    doc = preview(_docx(tmp_path / "a.docx"))
    spin(lambda: doc.bar["message"] == words, what="说一声")
    assert doc.bar["can_open"] and doc.sheets == 0 and doc.bar["note"] == ""


def test_closing_while_converting_is_harmless(panel, converter, preview, tmp_path):
    done = []

    def heard(ticket, *_):
        done.append(ticket)
    doc_jobs.relay().done.connect(heard)
    try:
        converter.hold()
        doc = preview(_docx(tmp_path / "a.docx"))
        spin(lambda: converter.seen, what="开始转")
        ticket = doc.desk.pages_ticket
        panel.close_all()
        doc.ui.wire.said.clear()
        converter.release()                     # 关掉之后才转完
        spin(lambda: ticket in done, what="转完了")
        assert doc.said("docSheets") is None and doc.said("docBar") is None and doc.body._pdf is None
    finally:
        doc_jobs.relay().done.disconnect(heard)


# ── 改动 ──

def test_changes_are_computed_only_when_asked_and_follow_the_file(converter, preview, tmp_path):
    calls, path = [], _docx(tmp_path / "a.docx")
    doc = preview(path, changes=lambda: calls.append(1) or [(1, "add", f"第 {len(calls)} 次对比")]).ready()
    assert calls == [], "没切过去不算"
    doc.press("docTab", changes=True)
    assert doc.bar["changes"] and not doc.bar["tools"] and doc.bar["note"] == ""
    spin(lambda: "第 1 次对比" in doc.changes, what="对比")
    doc.press("docTab", changes=False)
    doc.press("docTab", changes=True)
    assert len(calls) == 1, "文件没变：切来切去不重算"
    _docx(path, "又改了")
    spin(lambda: "第 2 次对比" in doc.changes, what="再对比")
    doc.press("docTab", changes=False)
    assert not doc.bar["changes"] and doc.bar["tools"]


def test_changes_say_when_they_cannot_be_compared(converter, preview, tmp_path):
    doc = preview(_docx(tmp_path / "a.docx"), changes=lambda: 1 / 0)
    doc.press("docTab", changes=True)
    assert doc.changes == "正在对比…\n"
    spin(lambda: doc.changes == "对比失败：division by zero\n", what="说一声")


def test_changes_can_be_read_while_still_converting(converter, preview, tmp_path):
    converter.hold()
    doc = preview(_docx(tmp_path / "a.docx"))
    doc.press("docTab", changes=True)
    spin(lambda: "新的一行" in doc.changes, what="对比")
    assert doc.sheets == 0
    converter.release()
    doc.ready()
    assert doc.bar["changes"], "转好了也不抢走正在看的改动"


def _git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True,
                   stdin=subprocess.DEVNULL)


def test_text_changes_against_the_last_commit(tmp_path):
    sub = tmp_path / "子目录"
    sub.mkdir()
    _docx(sub / "a.docx", "旧的话")
    _git(tmp_path, "init")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "x")
    rel = os.path.join("子目录", "a.docx")
    assert "文字没变" in tools_git.doc_diff_lines(str(tmp_path), rel)[0][2]
    _docx(sub / "a.docx", "新的话")
    rows = tools_git.doc_diff_lines(str(tmp_path), rel)
    assert "和上次提交相比" in rows[0][2]
    assert (None, "del", "-旧的话") in rows and any(kind == "add" and text == "+新的话" for _, kind, text in rows)
    (sub / "a.docx").unlink()
    assert any(kind == "del" for _, kind, _ in tools_git.doc_diff_lines(str(tmp_path), rel))


def test_text_changes_without_git_use_the_version_before_lingxi(tmp_path, monkeypatch):
    from src import file_history
    path = _docx(tmp_path / "a.docx", "新的话")
    old = W.build_docx("# 标题\n\n旧的话", lambda p: None)[0]
    before = [(old, True)]
    monkeypatch.setattr(file_history, "session_baseline", lambda sid, work, full: before[0])
    rows = tools_git.doc_diff_lines(str(tmp_path), "a.docx", "s1")
    assert "灵犀这次改它之前" in rows[0][2] and (None, "del", "-旧的话") in rows
    before[0] = (None, True)
    rows = tools_git.doc_diff_lines(str(tmp_path), "a.docx", "s1")
    assert "新文件" in rows[0][2] and rows[1][1] == "add"
    before[0] = (None, False)
    rows = tools_git.doc_diff_lines(str(tmp_path), "a.docx", "s1")
    assert "没有改之前的版本" in rows[0][2] and rows[1][1] == "ctx", "不知道就别标成新增"
    path.unlink()
    assert "不在了" in tools_git.doc_diff_lines(str(tmp_path), "a.docx", "s1")[0][2]


# ── 主窗口里的三处入口 ──

@pytest.fixture()
def project(tmp_path, monkeypatch):
    root = tmp_path / "项目"
    root.mkdir()
    monkeypatch.setattr(state, "current_project", str(root))
    return root


def test_every_entry_opens_the_same_tab(ui, panel, converter, project):
    (project / "资料").mkdir()
    path = _docx(project / "资料" / "报告.docx")
    ui._on_task_panel_file_clicked("资料/报告.docx")                  # 任务面板、结果卡
    doc = _Doc(ui, "资料/报告.docx")
    post(ui, t="link", href="lingxi-file:资料/报告.docx")             # 回复里的路径
    post(ui, t="file", path=str(path))                                # 工具行「在右侧查看」，给的是完整路径
    doc.ready()
    assert panel.paths() == ["资料/报告.docx"] and panel.isVisible()
    ui.chat_area._flush()
    assert ui.wire.ops("fileShell")[-1][1]["hint"] == "", "那句说的是代码差异"
    assert len(converter.seen) == 1


def test_file_outside_the_project_opens_by_full_path(ui, panel, converter, project, tmp_path):
    path = _docx(tmp_path / "桌面上的.docx")
    ui._on_task_panel_file_clicked(str(path))
    assert panel.paths() == [str(path)]
    _Doc(ui, str(path).replace("\\", "/")).ready()


def test_only_the_tab_in_front_is_converted(ui, panel, converter, project):
    for i in range(4):
        _docx(project / f"{i}.docx", f"第 {i} 份")
        ui._open_file_in_panel(f"{i}.docx")
    ui._settle_file_panel()
    _Doc(ui, "3.docx").ready()
    assert len(converter.seen) <= 2, "一次开好几份，后面的等点到了再转"
    panel.tabs.setCurrentIndex(0)
    _Doc(ui, "0.docx").ready()


def test_code_files_still_open_as_a_diff_and_tabs_close(ui, panel, converter, project):
    _docx(project / "a.docx")
    (project / "a.py").write_text("x = 1\n", encoding="utf-8")
    ui._on_task_panel_file_clicked("a.docx")
    ui._on_task_panel_file_clicked("a.py")
    assert list(panel._docs) == ["a.docx"] and list(panel._panes) == ["a.py"]
    ui.chat_area._flush()
    assert "差异" in ui.wire.ops("fileShell")[-1][1]["hint"]
    for _ in range(2):
        ui._toggle_theme()
    panel.close_file("a.docx")
    assert panel.paths() == ["a.py"] and not panel._docs
    ui._on_task_panel_file_clicked("a.docx")
    panel.close_all()
    assert not panel._docs and panel.tabs.count() == 0 and not panel.isVisible()


def test_old_formats_open_in_the_preview_too(ui, panel, converter, project):
    converter.extra = {"notes": ["原文件是老格式（.doc），先转成 .docx 再看的"]}
    (project / "a.doc").write_bytes(b"\xd0\xcf\x11\xe0")
    ui._on_task_panel_file_clicked("a.doc")
    assert _Doc(ui, "a.doc").ready().bar["note"] == "由 Word 排版 · 原文件是老格式（.doc），先转成 .docx 再看的"


def test_open_buttons(converter, preview, tmp_path, monkeypatch):
    used = []
    monkeypatch.setattr(web_docs, "open_with_default_app", lambda p: used.append(("打开", p)))
    monkeypatch.setattr(web_docs, "reveal_in_folder", lambda p: used.append(("显示", p)))
    path = _docx(tmp_path / "a.docx")
    doc = preview(path).ready()
    for what in ("open", "reveal"):
        doc.press("docFile", what=what)
    assert used == [("打开", str(path)), ("显示", str(path))]
    doc.body._poll.stop()
    shutil.move(path, tmp_path / "b.docx")
    for what in ("open", "reveal"):
        doc.press("docFile", what=what)
    assert len(used) == 2 and "不在了" in doc.bar["message"] and not doc.bar["can_open"]
