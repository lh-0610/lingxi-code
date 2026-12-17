"""右侧面板的文档预览：页面 / 改动、翻页缩放、文件变了自动刷新、各种看不了的情况、三处入口开的是同一个标签。

转换一律换成假的（复制一份现成 PDF），不启动 Office；真 Office 的版面在 test_office_real.py。
"""
import os
import shutil
import subprocess
import threading
import time

import pytest
import shiboken6
from PySide6.QtCore import QEvent

from src import doc_convert as C
from src import doc_writers as W
from src import state, tools_git
from src.ui import doc_preview as P
from test_doc_convert import make_pdf
from test_file_panel import _pump, qapp, ui  # noqa: F401  夹具按名字导入才会生效


def _until(app, check, secs=20):
    end = time.monotonic() + secs
    while not check():
        app.processEvents()
        assert time.monotonic() < end, "等不到"
        time.sleep(0.01)
    _pump(app)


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
def converter(tmp_path, monkeypatch, qapp):  # noqa: F811
    made = _Converter(tmp_path)
    monkeypatch.setattr(C, "convert", made)
    monkeypatch.setattr(P, "_POLL_MS", 60)
    yield made
    made.release()


@pytest.fixture()
def preview(qapp, converter, tmp_path):  # noqa: F811
    """单独的一个预览控件（不带主窗口）。"""
    made = []

    def make(path, changes=lambda: [(1, "add", "新的一行")]):
        view = P.DocPreview(str(path), changes, lambda v, rows: v.setPlainText("\n".join(t for _, _, t in rows)),
                            lambda key: "#64748b")
        view.resize(460, 600)
        view.show()
        made.append(view)
        return view
    yield make
    for view in filter(shiboken6.isValid, made):
        view.close()
        view.deleteLater()
    _pump(qapp)


# ── 页面 ──

def test_converting_then_pages_with_who_laid_them_out(qapp, converter, preview, tmp_path):  # noqa: F811
    converter.hold()
    view = preview(_docx(tmp_path / "a.docx"))
    _until(qapp, lambda: converter.seen)
    assert view.body.currentWidget() is view.message and "正在转换" in view.message_text.text()
    assert view.spinner is not None and not view.message_btn.isVisibleTo(view)
    converter.release()
    _until(qapp, view.has_pages)
    assert view.body.currentWidget() is view.pages and view.spinner is None
    assert view.note_text() == "由 Word 排版" and view.page_label.text() == "1 / 5 页"


def test_paging_and_zoom(qapp, converter, preview, tmp_path):  # noqa: F811
    view = preview(_docx(tmp_path / "a.docx"))
    _until(qapp, view.has_pages)
    assert not view.prev_btn.isEnabled()
    view.next_btn.click()
    view.next_btn.click()
    _pump(qapp)
    assert view.current_page() == 3 and view.page_label.text() == "3 / 5 页"
    fitted = view._scale()
    view.zoom_in_btn.click()
    _pump(qapp)
    assert view.zoom_label.text() == f"{round(fitted * 125)}%", "从现在的大小接着放大，不是从 100% 跳"
    assert view.current_page() == 3, "缩放不换页"
    view.zoom_label.click()
    _pump(qapp)
    assert view.zoom_label.text() == "适合宽度"
    view.resize(330, 600)
    _pump(qapp)
    assert not view.next_btn.isVisibleTo(view) and view.zoom_in_btn.isVisibleTo(view), "拖窄了先让出翻页箭头"


@pytest.mark.parametrize("extra, words", [
    ({"engine": "LibreOffice"}, "由 LibreOffice 排版，和用 Office 打开可能有出入"),
    ({"engine": "LibreOffice", "notes": ["数值、出错的格、显示成 #### 的格都没核对"]}, "由 LibreOffice 排版，和用 Office 打开可能有出入"),
    ({"removed": 2}, "由 Word 排版 · 去掉了 2 处外部引用（远程模板、链接的图片或数据），和原样可能有出入"),
    ({"engine": "Excel", "page_sheets": ["销售"] * 5}, "工作表「销售」 · 由 Excel 排版"), ({"engine": ""}, "")])
def test_note_says_what_you_are_looking_at(qapp, converter, preview, tmp_path, extra, words):  # noqa: F811
    converter.extra = extra
    view = preview(_docx(tmp_path / "a.docx"))
    _until(qapp, view.has_pages)
    assert view.note_text() == words


# ── 自动刷新 ──

def test_a_burst_of_edits_is_converted_once_and_the_place_is_kept(qapp, converter, preview, tmp_path):  # noqa: F811
    path = _docx(tmp_path / "a.docx")
    view = preview(path)
    _until(qapp, view.has_pages)
    view.go_to(4)
    _pump(qapp)
    view._poll.stop()                           # 每秒看一眼的那一下由用例来按：改一次、看一眼
    for i in range(6):
        _docx(path, f"第 {i} 版")
        os.utime(path, (i, i))                  # 连着写得太快，文件时间可能还没走
        view.check_file()
    _pump(qapp)
    assert len(converter.seen) == 1, "还在接着改，先不转"
    view.check_file()                           # 这一眼和上一眼一样：改完了
    _until(qapp, lambda: len(converter.seen) == 2 and not view._pages_ticket)
    assert converter.seen[-1] == path.read_bytes()
    view.check_file()
    _pump(qapp)
    assert len(converter.seen) == 2, "没再变就不再转"
    assert view.current_page() == 4, "停在正看的那一页"
    view._poll.start()
    converter.pages = 1
    _docx(path, "变短了")
    _until(qapp, lambda: view._doc.pageCount() == 1)
    assert view.current_page() == 1


def test_change_during_a_conversion_is_picked_up_afterwards(qapp, converter, preview, tmp_path):  # noqa: F811
    converter.hold()
    path = _docx(tmp_path / "a.docx")
    view = preview(path)
    _until(qapp, lambda: converter.seen)
    _docx(path, "转的时候又改了")
    last = path.read_bytes()
    for _ in range(3):
        view.check_file()
    view.hide()
    view.show()                                 # 切走再切回来也不多转一个
    _pump(qapp)
    assert len(converter.seen) == 1, "一次只转一个"
    converter.release()
    _until(qapp, lambda: converter.seen[-1] == last and not view._pages_ticket)
    assert len(converter.seen) == 2


def test_nothing_is_watched_while_hidden(qapp, converter, preview, tmp_path):  # noqa: F811
    path = _docx(tmp_path / "a.docx")
    view = preview(path)
    _until(qapp, view.has_pages)
    view.hide()
    _docx(path, "藏着的时候改的")
    end = time.monotonic() + 0.4
    while time.monotonic() < end:
        qapp.processEvents()
    assert len(converter.seen) == 1
    view.show()
    _until(qapp, lambda: len(converter.seen) == 2 and not view._pages_ticket)


# ── 看不了 ──

def test_failure_says_why_and_recovers_when_the_file_changes(qapp, converter, preview, tmp_path):  # noqa: F811
    converter.error = C.ConvertError("这台电脑没装 Word，也没装 LibreOffice")
    path = _docx(tmp_path / "a.docx")
    view = preview(path)
    _until(qapp, lambda: "没装 Word" in view.message_text.text())       # 别等「没有正在转的」：刚露出来时还没开始转
    assert view.message_btn.isVisibleTo(view)
    assert not view.page_label.isVisibleTo(view)
    converter.error = None
    _docx(path, "修好了")
    _until(qapp, view.has_pages)


def test_deleted_file_is_said_and_comes_back(qapp, converter, preview, tmp_path):  # noqa: F811
    path = _docx(tmp_path / "a.docx")
    view = preview(path)
    _until(qapp, view.has_pages)
    path.unlink()
    _until(qapp, lambda: "不在了" in view.message_text.text())
    assert not view.message_btn.isVisibleTo(view) and not view.page_label.isVisibleTo(view)
    _docx(path)
    _until(qapp, view.has_pages)


def test_unexpected_error_is_shown_not_swallowed(qapp, converter, preview, tmp_path):  # noqa: F811
    converter.error = RuntimeError("没想到的错")
    view = preview(_docx(tmp_path / "a.docx"))
    _until(qapp, lambda: "没想到的错" in view.message_text.text())


def test_closing_while_converting_is_harmless(qapp, converter, preview, tmp_path):  # noqa: F811
    done = []
    watch = P._relay().done.connect(lambda ticket, *_: done.append(ticket))
    converter.hold()
    view = preview(_docx(tmp_path / "a.docx"))
    _until(qapp, lambda: converter.seen)
    ticket = view._pages_ticket
    view.close()
    view.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not shiboken6.isValid(view)
    converter.release()                         # 关掉之后才转完
    _until(qapp, lambda: ticket in done)
    P._relay().done.disconnect(watch)


# ── 改动 ──

def test_changes_are_computed_only_when_asked_and_follow_the_file(qapp, converter, preview, tmp_path):  # noqa: F811
    calls, path = [], _docx(tmp_path / "a.docx")
    view = preview(path, changes=lambda: calls.append(1) or [(1, "add", f"第 {len(calls)} 次对比")])
    _until(qapp, view.has_pages)
    assert calls == [], "没切过去不算"
    view.change_tab.click()
    _until(qapp, lambda: "第 1 次对比" in view.changes_view.toPlainText())
    assert view.body.currentWidget() is view.changes_view and not view.page_label.isVisibleTo(view)
    _docx(path, "又改了")
    _until(qapp, lambda: "第 2 次对比" in view.changes_view.toPlainText())
    view.page_tab.click()
    _pump(qapp)
    assert view.body.currentWidget() is view.pages


def test_changes_can_be_read_while_still_converting(qapp, converter, preview, tmp_path):  # noqa: F811
    converter.hold()
    view = preview(_docx(tmp_path / "a.docx"))
    view.change_tab.click()
    _until(qapp, lambda: "新的一行" in view.changes_view.toPlainText())
    assert not view.has_pages()
    converter.release()
    _until(qapp, view.has_pages)
    assert view.body.currentWidget() is view.changes_view, "转好了也不抢走正在看的改动"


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


def test_every_entry_opens_the_same_tab(ui, qapp, converter, project):  # noqa: F811
    (project / "资料").mkdir()
    path = _docx(project / "资料" / "报告.docx")
    ui._on_task_panel_file_clicked("资料/报告.docx")                  # 任务面板、结果卡
    view = ui.file_panel._docs["资料/报告.docx"]
    ui._on_file_link_clicked("lingxi-file:资料/报告.docx")            # 回复里的路径
    ui.chat_area.file_clicked.emit(str(path))                         # 工具行「在右侧查看」，给的是完整路径
    _until(qapp, view.has_pages)
    assert ui.file_panel.paths() == ["资料/报告.docx"] and ui.file_panel.isVisible()
    assert not ui.file_panel.hint_label.isVisibleTo(ui.file_panel), "那句说的是代码差异"
    assert len(converter.seen) == 1


def test_file_outside_the_project_opens_by_full_path(ui, qapp, converter, project, tmp_path):  # noqa: F811
    path = _docx(tmp_path / "桌面上的.docx")
    ui._on_task_panel_file_clicked(str(path))
    assert ui.file_panel.paths() == [str(path)]
    _until(qapp, ui.file_panel._docs[str(path).replace("\\", "/")].has_pages)


def test_only_the_tab_in_front_is_converted(ui, qapp, converter, project):  # noqa: F811
    for i in range(4):
        _docx(project / f"{i}.docx", f"第 {i} 份")
        ui._open_file_in_panel(f"{i}.docx")
    ui._settle_file_panel()
    view = ui.file_panel._docs["3.docx"]
    _until(qapp, view.has_pages)
    assert len(converter.seen) <= 2, "一次开好几份，后面的等点到了再转"
    ui.file_panel.tabs.setCurrentIndex(0)
    _until(qapp, ui.file_panel._docs["0.docx"].has_pages)


def test_code_files_still_open_as_a_diff_and_tabs_close(ui, qapp, converter, project):  # noqa: F811
    _docx(project / "a.docx")
    (project / "a.py").write_text("x = 1\n", encoding="utf-8")
    ui._on_task_panel_file_clicked("a.docx")
    ui._on_task_panel_file_clicked("a.py")
    panel = ui.file_panel
    assert list(panel._docs) == ["a.docx"] and list(panel._panes) == ["a.py"]
    assert panel.hint_label.isVisibleTo(panel)
    ui._toggle_theme()
    _pump(qapp)
    panel.close_file("a.docx")
    assert panel.paths() == ["a.py"] and not panel._docs
    ui._on_task_panel_file_clicked("a.docx")
    panel.close_all()
    _pump(qapp)
    assert not panel._docs and panel.tabs.count() == 0 and not panel.isVisible()


def test_old_formats_open_in_the_preview_too(ui, qapp, converter, project):  # noqa: F811
    converter.extra = {"notes": ["原文件是老格式（.doc），先转成 .docx 再看的"]}
    (project / "a.doc").write_bytes(b"\xd0\xcf\x11\xe0")
    ui._on_task_panel_file_clicked("a.doc")
    view = ui.file_panel._docs["a.doc"]
    _until(qapp, view.has_pages)
    assert view.note_text() == "由 Word 排版 · 原文件是老格式（.doc），先转成 .docx 再看的"


def test_open_buttons(qapp, converter, preview, tmp_path, monkeypatch):  # noqa: F811
    used = []
    monkeypatch.setattr(P, "open_with_default_app", lambda p: used.append(("打开", p)))
    monkeypatch.setattr(P, "reveal_in_folder", lambda p: used.append(("显示", p)))
    path = _docx(tmp_path / "a.docx")
    view = preview(path)
    _until(qapp, view.has_pages)
    view.open_btn.click()
    view.folder_btn.click()
    assert used == [("打开", str(path)), ("显示", str(path))]
    shutil.move(path, tmp_path / "b.docx")
    view.open_btn.click()
    assert len(used) == 2 and "不在了" in view.message_text.text()
