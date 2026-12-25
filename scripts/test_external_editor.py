"""用外部编辑器打开到某一行（src/external_editor.py）和两处右键菜单。

这里绝不起真的编辑器：Popen 换掉，找程序只在临时目录里找。"""
import os
from types import SimpleNamespace

import pytest

from src import config, external_editor as X
from src.control import diff_view
from src.ui import context_menus as cm
from test_context_menus import labels, right_click  # noqa: F401 - 夹具
from test_shell_view import ui, window  # noqa: F401 - 夹具

# ruff: noqa: F811


@pytest.fixture(autouse=True)
def pc(tmp_path, monkeypatch):
    """一台什么编辑器都没装的电脑。返回 put(相对路径)：装一个。"""
    for name in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setattr(config, "EXTERNAL_EDITOR", "")
    monkeypatch.setattr(X, "find", X.real_find)
    monkeypatch.setattr(X, "_last", None)
    started = []
    monkeypatch.setattr(X, "subprocess", SimpleNamespace(DEVNULL=-3, Popen=lambda args, **how: started.append((args, how))))

    def put(*parts):
        file = tmp_path.joinpath(*parts)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"")
        return str(file)
    put.started = started
    return put


@pytest.fixture
def code(tmp_path):
    f = tmp_path / "项目 a&b" / "-a%PATH%.py"
    f.parent.mkdir()
    f.write_text("1\n2\n3\n", encoding="utf-8")
    return str(f)


def test_nothing_installed(pc, code):
    assert X.find() is None
    with pytest.raises(OSError, match="没找到编辑器"):
        X.open_at(code, 1)
    assert pc.started == []


def test_the_first_one_installed_in_order(pc):
    npp = pc("ProgramFiles(x86)", "Notepad++", "notepad++.exe")
    assert X.find()[:2] == ("Notepad++", npp)
    os.remove(npp)
    pc("ProgramFiles", "JetBrains", "PyCharm 2025.1", "bin", "pycharm64.exe")
    new = pc("ProgramFiles", "JetBrains", "PyCharm 2026.2", "bin", "pycharm64.exe")
    assert X.find()[:2] == ("PyCharm", new), "没了的不再用；装了两个版本用新的"
    X._last = None
    pc("ProgramFiles", "Notepad++", "notepad++.exe")
    assert X.find().name == "PyCharm"


@pytest.mark.parametrize("command, exe, name", [(("D", "bin", "code.CMD"), ("D", "Code.exe"), "VS Code"),
                                                 (("D", "resources", "app", "bin", "cursor.CMD"), ("D", "Cursor.exe"), "Cursor")])
def test_found_from_its_command(pc, monkeypatch, command, exe, name):
    """装在别的盘的：PATH 里只有批处理，往上找真正的程序。"""
    at, real = pc(*command), pc(*exe)
    monkeypatch.setenv("PATH", os.path.dirname(at))
    assert X.find()[:2] == (name, real)
    os.remove(real)
    X._last = None
    assert X.find() is None, "只有批处理不算：文件名会被它当命令解释"


@pytest.mark.parametrize("exe, args", [
    ("Code.exe", ["-g", "{p}:7"]), ("cursor.exe", ["-g", "{p}:7"]), ("sublime_text.exe", ["{p}:7"]), ("Zed.exe", ["{p}:7"]),
    ("notepad++.exe", ["-n7", "{p}"]), ("PyCharm64.exe", ["--line", "7", "{p}"]), ("别的.exe", ["{p}"])])
def test_the_chosen_one_and_how_it_takes_a_line(pc, monkeypatch, code, exe, args):
    pc("LOCALAPPDATA", "Programs", "Microsoft VS Code", "Code.exe")
    chosen = pc("我的", exe)
    monkeypatch.setattr(config, "EXTERNAL_EDITOR", chosen)
    editor = X.find()
    assert editor.exe == chosen and X.arguments(editor, code, 7) == [chosen, *(a.format(p=code) for a in args)]
    assert X.arguments(editor, code) == [chosen, code]


def test_a_wrong_choice_is_not_replaced_by_another(pc, monkeypatch):
    pc("LOCALAPPDATA", "Programs", "Microsoft VS Code", "Code.exe")
    assert X.find().name == "VS Code"
    for wrong in ("C:/没有/a.exe", pc("bin", "code.cmd"), "code"):
        monkeypatch.setattr(config, "EXTERNAL_EDITOR", wrong)
        assert X.find() is None


def test_how_it_is_started(pc, monkeypatch, code):
    exe = pc("LOCALAPPDATA", "Programs", "Microsoft VS Code", "Code.exe")
    monkeypatch.setenv("ELECTRON_RUN_AS_NODE", "1")
    monkeypatch.setenv("LINGXI_DATA_DIR", "x")
    X.open_at(code, 3)
    [(args, how)] = pc.started
    assert args == [exe, "-g", f"{code}:3"] and "shell" not in how and how["creationflags"] == X._BREAKAWAY
    assert how["stdin"] == -3 and "PATH" in how["env"] and not {"ELECTRON_RUN_AS_NODE", "LINGXI_DATA_DIR"} & set(how["env"])
    os.remove(code)
    with pytest.raises(OSError, match="文件已经不在了"):
        X.open_at(code, 3)
    assert len(pc.started) == 1


def test_when_it_may_not_leave_the_job(pc, monkeypatch, code):
    pc("LOCALAPPDATA", "Programs", "Microsoft VS Code", "Code.exe")
    tries = []

    def start(args, **how):
        tries.append(how.get("creationflags"))
        if how.get("creationflags"):
            raise PermissionError(5, "拒绝访问")
    monkeypatch.setattr(X.subprocess, "Popen", start)
    X.open_at(code)
    assert tries == [X._BREAKAWAY, None]


ROWS = [(None, "hunk", "@@"), (None, "del", "旧"), (4, "add", "新\x0b一\r二"), (5, "ctx", "三"), (None, "del", "尾")]


@pytest.mark.parametrize("i, line", [(0, 4), (1, 4), (2, 4), (3, 5), (4, 5), (99, 5), (-1, 4)])
def test_the_line_of_a_row(i, line):
    assert diff_view.line_near(ROWS, i) == line
    assert diff_view.line_near([(None, "note", "二进制")], 0) == 0


def opened(ui, code, rows):
    ui.file_panel.open_file("a.py", rows, full_path=code)


def test_from_a_line_of_a_file(ui, right_click, pc, code):
    exe = pc("LOCALAPPDATA", "Programs", "Microsoft VS Code", "Code.exe")
    try:
        opened(ui, code, [(None, "del", "旧"), (1, "ctx", "第一行\n还是第一行"), (2, "ctx", "第二行")])
        assert labels(right_click("textMenu", "在 VS Code 中打开（第 1 行）", text="", row=2)) == ["复制", "在 VS Code 中打开（第 1 行）", "-", "全选"], "一行占了页面上两行"
        assert pc.started[0][0] == [exe, "-g", f"{code}:1"]
        assert "在 VS Code 中打开（第 2 行）" in labels(right_click("textMenu", text="", row=3))
        plain = ["复制", "-", "全选"]
        assert labels(right_click("textMenu", text="")) == plain, "在命令输出、任务面板里点的"
        os.remove(code)
        assert labels(right_click("textMenu", text="", row=2)) == plain, "文件删掉了"
    finally:
        ui.file_panel.close_all()
    assert ui.file_panel.place_at(0) == ("", 0)


def test_no_editor_no_item(ui, right_click, code):
    try:
        opened(ui, code, [(1, "ctx", "a")])
        assert labels(right_click("textMenu", text="", row=0)) == ["复制", "-", "全选"]
    finally:
        ui.file_panel.close_all()


def test_an_editor_we_do_not_know_is_not_promised_a_line(ui, right_click, pc, code, monkeypatch):
    monkeypatch.setattr(config, "EXTERNAL_EDITOR", pc("我的", "别的.exe"))
    try:
        opened(ui, code, [(1, "ctx", "a")])
        assert "在 别的 中打开" in labels(right_click("textMenu", text="", row=0))
    finally:
        ui.file_panel.close_all()


def test_a_link_to_somewhere_else_does_not_open(ui, monkeypatch, tmp_path):
    from src import session
    did = []
    monkeypatch.setattr(ui, "_open_file_in_panel", lambda path, **k: did.append(path))
    monkeypatch.setattr(session, "extra_roots", lambda *a: [str(tmp_path / "附加")])
    for path in ("附加/a.py", "别处/b.py"):
        ui._on_file_link_clicked("lingxi-file:" + str(tmp_path / path).replace("\\", "/"))
    ui._on_file_link_clicked("lingxi-file:src/a.py")
    assert [os.path.basename(p) for p in did] == ["a.py", "a.py"] and "附加" in did[0]


def test_from_a_link_in_a_reply(ui, right_click, pc, code, monkeypatch, tmp_path):
    exe = pc("LOCALAPPDATA", "Programs", "Microsoft VS Code", "Code.exe")
    root, name = os.path.split(code)
    monkeypatch.setattr(ui, "_undo_workspace_for", lambda sess: root)
    assert "在 VS Code 中打开（第 3 行）" in labels(right_click("menu", "在 VS Code 中打开（第 3 行）", href=f"lingxi-file:{name}:3", label=name))
    assert pc.started[0][0] == [exe, "-g", f"{code}:3"]
    assert "在 VS Code 中打开" in labels(right_click("menu", href=f"lingxi-file:{name}", label=name))
    (tmp_path / "外面.py").write_text("x", encoding="utf-8")
    for outside in ("../外面.py", str(tmp_path / "外面.py").replace("\\", "/"), "没有.py"):
        assert not any("VS Code" in i for i in labels(right_click("menu", href=f"lingxi-file:{outside}", label="x"))), outside
    assert not any("VS Code" in i for i in labels(right_click("menu", href="https://a.com", label="x")))


def test_it_says_when_it_could_not(ui, pc, code):
    ui.wire.said.clear()
    ui.open_in_editor(code, 1)
    assert "没打开：没找到编辑器" in str(ui.wire.told("toast"))
    assert cm._host() is ui
