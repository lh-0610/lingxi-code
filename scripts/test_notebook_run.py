"""跑笔记本（src/notebook_run.py）。真的起 Python 跑；这台机器没装 Jupyter 也没装 matplotlib，画图用一个假的 pyplot。"""
import base64
import json
import os
import sys
import time

import pytest

import src.tools as tools
from src import notebook_run as N
from src import permission_modes as pm
from src import state, streaming
from src.tools_read import read_file
from test_tools_fs import _drive, _no_real_models, bound, workspace  # noqa: F401

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


class UI:
    def __init__(self, allow=True):
        self.allow, self.seen, self.edits = allow, [], []

    def show_message(self, *a, **k):
        pass

    def confirm_command(self, text, kind="command", stdin="", **_k):
        self.seen.append((text, kind, stdin))
        return self.allow, "" if self.allow else "别跑"

    def confirm_edit(self, path, diff, op="edit"):
        self.edits.append((path, op))
        return self.allow, ""


@pytest.fixture(autouse=True)
def ui(workspace):  # noqa: F811
    state.ui_ref = UI()
    yield state.ui_ref
    state.ui_ref = None
    state.stop_flag = False


def book(folder, *cells, name="a.ipynb", language="python", **extra):
    out = []
    for c in cells:
        kind, text = c if isinstance(c, tuple) else ("code", c)
        cell = {"cell_type": kind, "metadata": {"tags": ["留着"]}, "source": text.splitlines(keepends=True)}
        if kind == "code":
            cell.update(execution_count=99, outputs=[{"output_type": "stream", "name": "stdout", "text": ["旧的\n"]}])
        out.append(cell)
    path = folder / name
    path.write_text(json.dumps({"cells": out, "metadata": {"kernelspec": {"language": language, "name": "x"}}, "nbformat": 4, "nbformat_minor": 4, **extra}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def run(path, **args):
    return N.notebook_run.invoke({"path": str(path), **args})


def cells(path):
    return json.loads(path.read_text(encoding="utf-8"))["cells"]


def test_running_everything_and_writing_it_back(workspace):  # noqa: F811
    path = book(workspace, ("markdown", "# 题"), "x = 1\nprint('你好')\nprint(x)", "y = x + 1\ny", ("code", "  "), "import sys\nsys.stderr.write('坏\\n')\nNone")
    out = run(path)
    _md, a, b, empty, c = cells(path)
    assert out.startswith("成功：跑了 3 个代码格") and "你好\n1" in out and "[stderr] 坏" in out
    assert a["outputs"] == [{"output_type": "stream", "name": "stdout", "text": ["你好\n", "1\n"]}] and a["execution_count"] == 1 and a["metadata"] == {"tags": ["留着"]}
    assert b["outputs"] == [{"output_type": "execute_result", "execution_count": 2, "data": {"text/plain": ["2"]}, "metadata": {}}] and c["outputs"][0]["name"] == "stderr" and len(c["outputs"]) == 1
    assert empty["outputs"][0]["text"] == ["旧的\n"] and path.read_text(encoding="utf-8").endswith("}\n"), "没跑的不动"
    assert "2" in read_file.invoke({"path": str(path)})


def test_up_to_a_cell_always_from_the_start(workspace):  # noqa: F811
    path = book(workspace, "n = 1", "n += 1\nn", "n += 1\nn")
    for _ in range(2):
        out = run(path, cell=2)
        assert "### Cell 2" in out and "\n2" in out and "Cell 3" not in out, "跑两次也是 2，不接着上一次的状态"
    assert cells(path)[2]["outputs"][0]["text"] == ["旧的\n"] and cells(path)[2]["execution_count"] == 99


def test_an_error_stops_it_and_says_what_is_stale(workspace):  # noqa: F811
    path = book(workspace, "def f(a):\n    return 1 / a", "print('先')\nf(0)", "print('后')")
    out = run(path)
    assert "第 2 格出错，停在这里。第 3 格起没有跑，文件里还是旧的输出" in out and "ZeroDivisionError" in out and "return 1 / a" in out and '第 1 格' in out and "runner.py" not in out
    _a, b, c = cells(path)
    assert [o["output_type"] for o in b["outputs"]] == ["stream", "error"] and b["outputs"][1]["ename"] == "ZeroDivisionError" and c["outputs"][0]["text"] == ["旧的\n"]


def test_looks_and_pictures(workspace):  # noqa: F811
    (workspace / "matplotlib").mkdir()
    (workspace / "matplotlib/__init__.py").write_text("")
    (workspace / "matplotlib/pyplot.py").write_text(f"figs=[]\nclass F:\n    def savefig(self, f, **k): f.write({PNG!r})\ndef plot(*a): figs.append(F()); return ['线']\ndef get_fignums(): return list(range(len(figs)))\ndef figure(n): return figs[n]\ndef close(x): figs.clear()\n", encoding="utf-8")
    path = book(workspace, "%matplotlib inline\nimport matplotlib.pyplot as plt\nplt.plot([1]);", "from IPython.display import display, HTML\ndisplay(HTML('<b>粗</b>'))\nclass T:\n    def _repr_html_(self): return '<i>t</i>'\nT()", "import os\nos.environ['MPLBACKEND']")
    out = run(path)
    a, b, c = cells(path)
    assert [o["output_type"] for o in a["outputs"]] == ["display_data"] and base64.b64decode(a["outputs"][0]["data"]["image/png"]) == PNG, "分号结尾不显示值，图收得到"
    file = out.split("[图：")[1].split("]")[0]
    assert open(file, "rb").read() == PNG
    assert b["outputs"][0]["data"]["text/html"] == ["<b>粗</b>"] and b["outputs"][1]["output_type"] == "execute_result" and b["outputs"][1]["data"]["text/html"] == ["<i>t</i>"] and "Agg" in str(c["outputs"])


def test_a_pandas_table(workspace):  # noqa: F811
    pytest.importorskip("pandas")
    path = book(workspace, "import pandas as pd\npd.DataFrame({'城市': ['北京'], '量': [3]})")
    assert "城市" in run(path) and "<table" in "".join(cells(path)[0]["outputs"][0]["data"]["text/html"])


def test_things_only_notebooks_have(workspace):  # noqa: F811
    path = book(workspace, "!echo hi\nx = 1", "%%time\nx + 1", "import asyncio\nasync def f():\n    await asyncio.sleep(0)\n    return '等到了'\nawait f()", "%cd ..\nimport os\nos.path.basename(os.getcwd())",
                "s = '''\n!不是命令\n%也不是\n'''\nprint(s)", "%load_ext autoreload\n%autoreload 2\n10 % 3")
    out = run(path)
    assert "成功" in out and "hi" in out and "Wall time" in out and "等到了" in out and "!不是命令\n%也不是" in out and out.rstrip().split("### Cell 6")[1].split("\n")[1] == "1"
    assert "Cell 4" in out and workspace.parent.name in out


@pytest.mark.parametrize("source, words", [("%%bash\nls", "%%bash 在这里跑不了"), ("x = 1\n%lsmagic", "%lsmagic 在这里跑不了"), ("input('? ')", "不能等人输入"), ("import sys\nsys.exit(3)", "SystemExit"), ("x = (", "SyntaxError")])
def test_what_it_cannot_run_is_an_error(workspace, source, words):  # noqa: F811
    path = book(workspace, source, "1")
    out = run(path)
    assert words in out and "第 1 格出错" in out and cells(path)[0]["outputs"][-1]["output_type"] == "error"


def test_python_dying_is_said(workspace):  # noqa: F811
    path = book(workspace, "print('在')", "import os, sys\nos.write(2, '崩了'.encode())\nos._exit(7)", "1")
    out = run(path)
    assert "跑了 1 个代码格就停了：Python 自己退出了（退出码 7）" in out and "崩了" in out and "第 2 格起没有跑" in out and cells(path)[0]["execution_count"] == 1


def test_time_limit_and_stop_keep_what_is_done(workspace):  # noqa: F811
    import threading
    path = book(workspace, "print('好了')", "import time\ntime.sleep(60)")
    begin = time.monotonic()
    out = run(path, timeout=3)
    assert "超过 3 秒" in out and "好了" in out and time.monotonic() - begin < 15 and cells(path)[0]["execution_count"] == 1
    threading.Timer(2, lambda: setattr(state, "stop_flag", True)).start()
    begin = time.monotonic()
    assert "用户停止了" in run(path) and time.monotonic() - begin < 15


def test_a_line_cut_in_the_middle_is_dropped(tmp_path):
    (tmp_path / "r").write_text('{"cell": 1}\n{"cell": 2, "outputs": [{"te', encoding="utf-8")
    assert N._finished(str(tmp_path / "r")) == [{"cell": 1}] and N._finished(str(tmp_path / "没有")) == []


def test_the_card_shows_all_the_code(workspace, ui):  # noqa: F811
    path = book(workspace, "a = 1", ("markdown", "说明"), "open('x.txt', 'w').write('1')")
    ui.allow = False
    out = run(path)
    ((text, kind, stdin),) = ui.seen
    assert "已拒绝" in out and "别跑" in out and text == "python -" and "a = 1" in stdin and "第 3 格" in stdin and "输出写回文件" in stdin and "说明" not in stdin and not (workspace / "x.txt").exists() and cells(path)[0]["execution_count"] == 99
    from src import session
    sess = session.current_session()
    pm.apply(sess, "auto")
    assert pm.check_command(sess, "python -", stdin=stdin).script_write and not pm.check_command(sess, "python -", stdin=stdin).allowed, "会写文件的代码，自动模式也要问"


def test_shell_lines_are_judged_as_commands(workspace, ui, monkeypatch):  # noqa: F811
    """直接 run_command 要问的命令，写进笔记本加个 ! 就不问了：自动模式下目录真的删掉过。"""
    from src import session
    from src.permission_modes import check_command
    sess = session.current_session()
    (workspace / "build").mkdir()
    (workspace / "build" / "x.txt").write_text("1", encoding="utf-8")
    path = book(workspace, "a = 1\n!rmdir build /s /q", "!!echo hi\n%pip --version\n!echo hi")
    asked = []

    def like_the_app(text, kind="command", stdin="", **_k):
        if check_command(sess, text, kind=kind, stdin=stdin).allowed:
            return True, ""
        asked.append(text)
        return False, "不许删"
    ui.confirm_command = like_the_app
    pm.apply(sess, "auto")
    out = run(path)
    assert asked == ["rmdir build /s /q"] and "已拒绝" in out and "不许删" in out and (workspace / "build" / "x.txt").exists()
    pm.apply(sess, "manual")
    sess.command_prefix_allowlist.add("python")
    asked.clear()
    run(path)
    assert asked == ["rmdir build /s /q"], "记住过 python 不等于记住了别的命令"
    assert N._shell_lines([{"cell": 1, "source": "!!echo hi\n%pip --version\n  !echo hi\nx = 1 != 2\n!"}]) == ["echo hi", "pip --version"]


def test_hooks_see_the_shell_lines_too(workspace, monkeypatch):  # noqa: F811
    from src import hooks
    monkeypatch.setattr(hooks, "before_command", lambda command, stdin="": ("不许 push" if command.startswith("git push") else "", ""))
    assert run(book(workspace, "!git push")) == "不许 push"


def test_nobody_to_ask_and_hooks(workspace, monkeypatch):  # noqa: F811
    from src import hooks
    path = book(workspace, "open('x.txt', 'w')")
    state.ui_ref = None
    monkeypatch.setattr(state, "headless_auto_approve", False)
    assert "已拒绝" in run(path) and not (workspace / "x.txt").exists()
    state.ui_ref = UI()
    monkeypatch.setattr(hooks, "before_command", lambda command, stdin="": ("钩子不让", ""))
    assert run(path) == "钩子不让" and not (workspace / "x.txt").exists()


def test_looking_without_saving(workspace):  # noqa: F811
    path = book(workspace, "1 + 1")
    before = path.read_bytes()
    assert "没有写回文件" in run(path, save=False) and path.read_bytes() == before


def test_a_file_changed_meanwhile_is_not_overwritten(workspace, bound):  # noqa: F811
    path = book(workspace, "import json\nd = json.load(open('a.ipynb', encoding='utf-8'))\nd['cells'][0]['metadata'] = {'新': 1}\njson.dump(d, open('a.ipynb', 'w', encoding='utf-8'))")
    out, _ui = _drive("notebook_run", {"path": str(path)}, UI())
    assert "输出没写回去" in out and "被外部修改" in out and cells(path)[0]["metadata"] == {"新": 1}


def test_outside_the_project_writing_is_asked_separately(workspace, ui, tmp_path_factory):  # noqa: F811
    path = book(tmp_path_factory.mktemp("外面"), "import os\nos.getcwd()")
    out = run(path)
    assert ui.edits and ui.edits[0][1] == "outside" and os.path.basename(str(path.parent)) in out, "在笔记本自己的目录里跑"


@pytest.mark.parametrize("make, words", [(lambda w: book(w, "1", language="R"), "是 R 的"), (lambda w: book(w, ("markdown", "x")), "没有代码格"), (lambda w: w / "无.ipynb", "不存在"), (lambda w: (w / "b.ipynb").write_text("{") and w / "b.ipynb", "不是有效的")])
def test_what_is_not_run(workspace, ui, make, words):  # noqa: F811
    assert words in run(make(workspace)) and not ui.seen
    assert "超出范围" in run(book(workspace, "1", name="c.ipynb"), cell=5)


def test_long_output_is_cut_for_the_model_not_in_the_file(workspace):  # noqa: F811
    path = book(workspace, "print('a' * 50000)", *["print('b' * 2900)"] * 6, "print('完')")
    out = run(path)
    assert "中间省略" in out and len(out) < 20_000 and "格的输出太长没列出来" in out and "完" in out and len("".join(cells(path)[0]["outputs"][0]["text"])) == 50001


def test_how_it_is_listed():
    assert "notebook_run" not in streaming.PLAN_MODE_READONLY_TOOLS and "notebook_run" in tools.TOOL_DISPLAY_NAMES and "a.ipynb · 到第 3 格" in str(streaming.describe_tool_call("notebook_run", {"path": "a.ipynb", "cell": 3})) and sys.version_info >= (3, 9)
