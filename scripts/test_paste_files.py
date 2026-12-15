"""粘贴 / 拖进来的文件：和拖放走同一个入口（ImageInputMixin._accept_local_files）。

以前从资源管理器复制文件再 Ctrl+V，输入框里只有剪贴板附带的 "file:///C:/..." 网址；拖进 PDF / Word /
Excel 则什么都不发生。现在：图片进待发送图片，代码 / 文本文件把内容贴进来，其它文件和文件夹插入
Windows 路径（模型用 read_file 读）。Ctrl+V、右键「粘贴」、拖放三条路一致。

剪贴板用假的：测试不能动用户真实的系统剪贴板。
"""
import os

import pytest
from PySide6.QtCore import QEvent, QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent, QKeyEvent
from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="module")
def qt_app():
    yield QApplication.instance() or QApplication([])


@pytest.fixture()
def ui(qt_app, monkeypatch, isolated_memory):
    import socket
    from src import agent, mcp_client, models, state, tools
    from src.ui import ChatUI

    def _no_net(*a, **k):
        raise AssertionError("no network")

    monkeypatch.setattr(socket.socket, "connect", _no_net)
    monkeypatch.setattr(models, "_create_llm", _no_net)
    monkeypatch.setattr(mcp_client, "init_mcp", lambda: None)
    monkeypatch.setattr(tools, "get_mcp_tools", lambda: [])
    monkeypatch.setattr(agent, "_BOUND_LLM_CACHE", {})
    monkeypatch.setattr(ChatUI, "_show_current_model_config_warning", lambda self: None)
    w = ChatUI()
    w.resize(1100, 760)
    w.show()
    qt_app.processEvents()
    yield w
    import shiboken6
    if shiboken6.isValid(w):
        if state.ui_ref is w:
            state.ui_ref = None
        w.close()
        qt_app.processEvents()
        w.deleteLater()


@pytest.fixture()
def files(tmp_path):
    from PIL import Image
    d = tmp_path / "新建文件夹"
    d.mkdir()
    (d / "张三-简历.pdf").write_bytes(b"%PDF-1.4 fake")
    (d / "报表.xlsx").write_bytes(b"PK fake")
    (d / "notes.py").write_text("print('hi')\n", encoding="utf-8")
    Image.new("RGB", (8, 8), "red").save(d / "截图.png")
    return d


def _mime(*paths, text=None):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    # 资源管理器复制文件时剪贴板里还附带一份 "file:///..." 文字：以前插进去的就是它
    mime.setText(text if text is not None else "\n".join(QUrl.fromLocalFile(str(p)).toString() for p in paths))
    return mime


class _FakeClipboard:
    def __init__(self, mime):
        self._mime = mime

    def mimeData(self):
        return self._mime

    def image(self):
        from PySide6.QtGui import QImage
        return QImage()


def _ctrl_v(ui, monkeypatch, mime):
    monkeypatch.setattr(QApplication, "clipboard", staticmethod(lambda: _FakeClipboard(mime)))
    ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    if not ui.eventFilter(ui.entry, ev):
        ui.entry.insertFromMimeData(mime)          # 没被拦下就是默认粘贴，等同 Qt 自己调它


def _drop(ui, mime):
    ev = QDropEvent(QPointF(300, 300), Qt.DropAction.CopyAction, mime,
                    Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    ui.dropEvent(ev)


def _text(ui):
    return ui.entry.toPlainText()


class TestPasteFiles:
    def test_ctrl_v_a_pdf_inserts_its_windows_path_not_a_file_url(self, ui, files, monkeypatch):
        pdf = files / "张三-简历.pdf"
        _ctrl_v(ui, monkeypatch, _mime(pdf))
        assert "file:///" not in _text(ui)
        assert _text(ui).strip() == os.path.normpath(str(pdf)), _text(ui)

    def test_context_menu_paste_takes_the_same_route(self, ui, files):
        ui.entry.insertFromMimeData(_mime(files / "报表.xlsx"))
        assert _text(ui).strip() == os.path.normpath(str(files / "报表.xlsx"))

    def test_folder_and_several_files_each_on_their_own_line(self, ui, files, monkeypatch):
        _ctrl_v(ui, monkeypatch, _mime(files, files / "报表.xlsx"))
        assert _text(ui).splitlines() == [os.path.normpath(str(files)), os.path.normpath(str(files / "报表.xlsx"))]

    def test_pasted_path_starts_on_a_new_line_after_typed_text(self, ui, files, monkeypatch):
        ui.entry.setPlainText("帮我改一下")
        cur = ui.entry.textCursor()
        cur.movePosition(cur.MoveOperation.End)
        ui.entry.setTextCursor(cur)
        _ctrl_v(ui, monkeypatch, _mime(files / "张三-简历.pdf"))
        assert _text(ui).splitlines() == ["帮我改一下", os.path.normpath(str(files / "张三-简历.pdf"))]

    def test_image_becomes_a_pending_image(self, ui, files, monkeypatch):
        _ctrl_v(ui, monkeypatch, _mime(files / "截图.png"))
        assert [os.path.normpath(p) for p, _ in ui._pending_images] == [os.path.normpath(str(files / "截图.png"))]
        assert _text(ui) == ""

    def test_code_file_content_is_inlined(self, ui, files, monkeypatch):
        _ctrl_v(ui, monkeypatch, _mime(files / "notes.py"))
        assert _text(ui).startswith("[File: notes.py]\nprint('hi')")

    def test_plain_text_and_web_links_still_paste_as_text(self, ui, monkeypatch):
        mime = QMimeData()
        mime.setText("普通文字")
        _ctrl_v(ui, monkeypatch, mime)
        web = QMimeData()
        web.setUrls([QUrl("https://example.com/a")])
        web.setText("https://example.com/a")
        _ctrl_v(ui, monkeypatch, web)
        assert _text(ui) == "普通文字https://example.com/a"

    def test_missing_file_falls_back_to_plain_text(self, ui, tmp_path, monkeypatch):
        gone = tmp_path / "不存在.pdf"
        _ctrl_v(ui, monkeypatch, _mime(gone, text="原文字"))
        assert _text(ui) == "原文字"


class TestDropFiles:
    def test_dropping_a_pdf_inserts_its_path(self, ui, files):
        """以前拖进 PDF / Office 文件什么都不发生。"""
        _drop(ui, _mime(files / "张三-简历.pdf"))
        assert _text(ui).strip() == os.path.normpath(str(files / "张三-简历.pdf"))

    def test_dropping_image_and_code_still_work(self, ui, files):
        _drop(ui, _mime(files / "截图.png", files / "notes.py"))
        assert len(ui._pending_images) == 1 and "[File: notes.py]" in _text(ui)
