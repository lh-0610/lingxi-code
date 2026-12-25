"""回复正文里的项目文件路径：行内代码里的路径渲染成可点链接，点了在右侧文件面板里打开
（带行号的滚到那一行）；没有差异的文件给出当前全文。

路径识别在 markdown 渲染那一步，只认项目里真实存在的文件；代码块里的路径不处理。
"""
import subprocess

import pytest

from src.ui.markdown_render import parse_file_link
from src.ui.web_markdown import to_html as _render
from test_shell_view import post, ui, window  # noqa: F401 - 夹具


@pytest.fixture()
def proj(tmp_path):
    """当前会话的项目指到临时目录：正文里的路径按它认（和文件面板取差异是同一个根）。"""
    from src import session
    root = tmp_path / "proj"
    (root / "src" / "ui").mkdir(parents=True)
    (root / "src" / "ui" / "task_panel.py").write_text("a = 1\nb = 2\n", encoding="utf-8")
    session.get_active().project = str(root)
    return root


# ── markdown 渲染：行内代码 → 链接 ────────────────────────────

def test_inline_code_path_becomes_a_link(proj):
    html = _render("改这里的 `src/ui/task_panel.py`。")
    assert '<a class="file" href="lingxi-file:src/ui/task_panel.py"' in html
    assert parse_file_link("lingxi-file:src/ui/task_panel.py") == ("src/ui/task_panel.py", 0)


def test_link_text_still_looks_like_inline_code(proj):
    """链接文字还是那段行内代码，看上去和普通代码没两样。"""
    html = _render("改这里的 `src/ui/task_panel.py`。")
    assert "><code>src/ui/task_panel.py</code></a>" in html


def test_path_with_line_number_keeps_the_line(proj):
    html = _render("见 `src/ui/task_panel.py:835`")
    assert 'href="lingxi-file:src/ui/task_panel.py:835"' in html
    assert parse_file_link("lingxi-file:src/ui/task_panel.py:835") == ("src/ui/task_panel.py", 835)


def test_line_range_takes_the_first_line(proj):
    assert 'href="lingxi-file:src/ui/task_panel.py:1"' in _render("见 `src/ui/task_panel.py:1-2`")


def test_a_path_that_is_already_link_text_is_left_alone(proj):
    """模型自己写成链接的：不再包一层，不然方括号和地址会原样露出来。"""
    html = _render("见 [`src/ui/task_panel.py`](https://example.com/a) 和 [看 `src/ui/task_panel.py` 这里](https://example.com/b)")
    assert "lingxi-file:" not in html and "](" not in html and html.count("<a ") == 2


def test_unknown_path_stays_plain(proj):
    """写错的路径、目录、命令片段都保持原样，不当链接。"""
    html = _render("没有 `src/nope.py`，目录 `src/ui`，命令 `pytest -q`。")
    assert "lingxi-file:" not in html
    assert "src/nope.py" in html and "pytest -q" in html


def test_fenced_code_is_not_linked(proj):
    html = _render("```\nsrc/ui/task_panel.py:1\n```\n")
    assert "lingxi-file:" not in html
    assert "src/ui/task_panel.py:1" in html, "代码块里的路径原样显示"


def test_escape_absolute_and_drive_paths_are_not_linked(proj, tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    html = _render(f"`../outside.py` `{outside}` `C:/Windows/win.ini` `/etc/passwd`")
    assert "lingxi-file:" not in html


def test_parse_file_link_ignores_other_hrefs():
    assert parse_file_link("action:copy_code:0") is None
    assert parse_file_link("https://example.com") is None
    assert parse_file_link("") is None


# ── 点了：和任务面板「改动的文件」同一个入口，在文件面板里打开 ─────────────

@pytest.fixture()
def git_project(tmp_path):
    import shutil
    if not shutil.which("git"):
        pytest.skip("git 未安装")
    repo = tmp_path / "proj"
    repo.mkdir()
    for args in (["init"], ["config", "user.email", "t@example.com"], ["config", "user.name", "T"]):
        subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True,
                       stdin=subprocess.DEVNULL)
    (repo / "app.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True,
                   stdin=subprocess.DEVNULL)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=str(repo), check=True,
                   capture_output=True, stdin=subprocess.DEVNULL)
    return repo


def test_clicking_a_link_opens_the_panel_at_that_line(ui, git_project):  # noqa: F811
    """没有改动的文件：面板给出当前全文（带行号），并滚到链接带的那一行。"""
    from src import session
    session.get_active().project = str(git_project)
    ui.resize(1440, 900)
    try:
        post(ui, t="link", href="lingxi-file:app.py:3")
        panel = ui.file_panel
        assert panel.isVisible() and panel.paths() == ["app.py"], "和任务面板的改动文件同一个入口"
        ui.chat_area._flush()
        (_op, key, told), = ui.wire.ops("diff")
        assert key == panel._panes["app.py"].key
        text = "".join(run["text"] for run in told["runs"])
        assert "没有差异" in text and text.endswith("a = 1\nb = 2\nc = 3\n"), "没有差异也要看到当前内容"
        assert "".join(run["numbers"] for run in told["runs"]).split("│ \n")[-4:-1] == ["  1 ", "  2 ", "  3 "]
        assert told["row"] == 3, "滚到第 3 行（前面有一行说明）"
        post(ui, t="link", href="lingxi-file:app.py")
        ui.chat_area._flush()
        assert ui.wire.ops("diff")[-1][2]["row"] == -1, "不带行号再打开：回到开头"
    finally:
        ui.file_panel.close_all()
        ui.resize(1100, 760)


def test_unknown_href_opens_nothing(ui):  # noqa: F811
    post(ui, t="link", href="action:copy_code:0")
    assert not ui.file_panel.isVisible() and ui.file_panel.paths() == []
