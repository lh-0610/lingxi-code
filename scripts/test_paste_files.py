"""粘贴 / 拖进来的文件：和拖放走同一个入口（ImageInputMixin._accept_local_files）。

以前从资源管理器复制文件再 Ctrl+V，输入框里只有剪贴板附带的 "file:///C:/..." 网址；拖进 PDF / Word /
Excel 则什么都不发生。现在：图片进待发送图片，代码 / 文本文件把内容贴进来，其它文件和文件夹插入
Windows 路径（模型用 read_file 读）。Ctrl+V、右键「粘贴」、拖放一致。

剪贴板用假的（shell_clipboard.quiet）：测试不能动用户真实的系统剪贴板。贴进去落在光标处、前面不在行首就另起一行是网页做的，
见 web/src/composer/draft.test.ts；真按 Ctrl+V 在 test_web_composer.py。
"""
import json
import os

import pytest

from src.ui import shell_clipboard
from test_shell_view import post, ui, window  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


@pytest.fixture()
def w(ui):
    def empty():
        ui._pending_images.clear()
        ui._refresh_image_preview()
        ui.entry.clear()
        shell_clipboard.board.put()
        ui.chat_area._flush()
        ui.wire.said.clear()
    empty()
    yield ui
    empty()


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


def _paste(w, *paths, text=None):
    """资源管理器复制文件时剪贴板里还附带一份 "file:///..." 文字：以前插进去的就是它。"""
    shell_clipboard.board.put("\n".join(p.as_uri() for p in paths) if text is None else text, files=[os.path.normpath(p) for p in paths])
    post(w, t="paste")


def _drop(w, *paths):
    w.heard(json.dumps({"drop": [str(p) for p in paths]}))


def _put(w):
    """放进输入框的：[(字, 是不是自己起一行的一整块, 是不是接在最后)]。"""
    w.chat_area._flush()
    return [tuple(op[1:]) for op in w.wire.ops("insert")]


class TestPasteFiles:
    @pytest.mark.parametrize("name", ["张三-简历.pdf", "报表.xlsx"])
    def test_a_document_inserts_its_windows_path_not_a_file_url(self, w, files, name):
        _paste(w, files / name)
        assert _put(w) == [(os.path.normpath(str(files / name)) + "\n", True, False)], "插在光标处，自己起一行"

    def test_folder_and_several_files_each_on_their_own_line(self, w, files):
        _paste(w, files, files / "报表.xlsx")
        (text, _block, _end), = _put(w)
        assert text.splitlines() == [os.path.normpath(str(files)), os.path.normpath(str(files / "报表.xlsx"))]

    def test_image_becomes_a_pending_image(self, w, files):
        _paste(w, files / "截图.png")
        assert [os.path.normpath(p) for p, _ in w._pending_images] == [os.path.normpath(str(files / "截图.png"))]
        assert _put(w) == []

    def test_code_file_content_is_inlined(self, w, files):
        _paste(w, files / "notes.py")
        assert _put(w)[0][0].startswith("[File: notes.py]\nprint('hi')")

    def test_a_huge_text_file_is_cut_and_says_so(self, w, files, monkeypatch):
        from src.ui import image_input
        monkeypatch.setattr(image_input, "_INLINE_TEXT_LIMIT", 1000)
        (files / "big.log").write_text("字" * 1001, encoding="utf-8")
        _paste(w, files / "big.log")
        text = _put(w)[0][0]
        assert "文件过长" in text and text.count("字") == 1000 + 1, "说明里也有一个「字」"

    def test_plain_text_and_web_links_still_paste_as_text(self, w):
        _paste(w, text="普通文字")
        _paste(w, text="https://example.com/a")
        assert _put(w) == [("普通文字", False, False), ("https://example.com/a", False, False)]

    def test_missing_file_falls_back_to_plain_text(self, w, tmp_path):
        _paste(w, tmp_path / "不存在.pdf", text="原文字")
        assert _put(w) == [("原文字", False, False)]


class TestDropFiles:
    def test_dropping_a_pdf_inserts_its_path(self, w, files):
        """以前拖进 PDF / Office 文件什么都不发生。"""
        _drop(w, files / "张三-简历.pdf")
        assert _put(w) == [(str(files / "张三-简历.pdf") + "\n", True, True)], "拖进来的接在最后，不插在光标那儿"

    def test_dropping_image_and_code_still_work(self, w, files):
        _drop(w, files / "截图.png", files / "notes.py")
        assert len(w._pending_images) == 1 and "[File: notes.py]" in _put(w)[0][0]
