"""notebook_edit：按单元格改 .ipynb（替换 / 插入 / 删除 / 换类型）。

全部走真实入口 `streaming._execute_tool`（确认卡、撤销记录、验证标记、Plan 拦截都在那条路上）。
要钉住的：
- 只动该动的那一格，其它格、元数据、文件的缩进 / source 的形式都照原样；
- 改了代码格的源码，旧输出清掉（那是旧代码的结果）；
- 确认卡给人看的是单元格文字的 diff，不是 JSON；拒绝了就不写；
- 能撤销、会作废旧验证结论；Plan 模式拦下；不是 .ipynb、越界、坏 JSON 都不写。
"""
import json

import pytest

from src import file_history as fh
from test_b11a_file_history import (  # noqa: F401  夹具按名字导入才会生效
    _FakeUI, _drive, _memory_write_guard, _no_real_models, bound_session, workspace,
)


def _nb(cells, minor=5):
    return {"cells": cells, "metadata": {"kernelspec": {"name": "python3"}},
            "nbformat": 4, "nbformat_minor": minor}


def _code(src, cid="c1", outputs=None, count=3):
    return {"cell_type": "code", "execution_count": count, "id": cid, "metadata": {},
            "outputs": outputs if outputs is not None else
            [{"output_type": "stream", "name": "stdout", "text": ["旧输出\n"]}],
            "source": src}


def _md(src, cid="m1"):
    return {"cell_type": "markdown", "id": cid, "metadata": {}, "source": src}


@pytest.fixture()
def notebook(workspace):
    path = workspace / "analysis.ipynb"
    nb = _nb([_md(["# 标题\n", "说明文字"], "m1"),
              _code(["import pandas as pd\n", "df = pd.read_csv('a.csv')"], "c1"),
              _code("print(df.head())", "c2")])           # 单字符串形式的 source
    path.write_text(json.dumps(nb, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


class _RecordingUI(_FakeUI):
    def confirm_edit(self, full, diff_text, op="edit"):
        self.diffs = getattr(self, "diffs", []) + [diff_text]
        return super().confirm_edit(full, diff_text, op)


class TestEdits:
    def test_replace_changes_only_that_cell_and_keeps_the_file_shape(self, bound_session, notebook):
        before = _load(notebook)
        out, _ = _drive("notebook_edit", {"path": "analysis.ipynb", "cell": 1,
                                          "source": "# 新标题\n更新后的说明"})
        assert "改了第 1 格" in out, out
        after = _load(notebook)
        assert after["cells"][0]["source"] == ["# 新标题\n", "更新后的说明"]   # 仍是按行切的数组
        assert after["cells"][1:] == before["cells"][1:] and after["metadata"] == before["metadata"]
        text = notebook.read_text(encoding="utf-8")
        assert text.splitlines()[1].startswith(' "cells"'), "缩进照原来的 1 格"
        assert list(after) == list(before), "键的顺序不变"

    def test_replacing_code_clears_stale_output(self, bound_session, notebook):
        out, _ = _drive("notebook_edit", {"path": "analysis.ipynb", "cell": 2,
                                          "source": "import polars as pl"})
        cell = _load(notebook)["cells"][1]
        assert cell["outputs"] == [] and cell["execution_count"] is None
        assert "输出已清空" in out

    def test_a_string_source_stays_a_string(self, bound_session, notebook):
        _drive("notebook_edit", {"path": "analysis.ipynb", "cell": 3, "source": "df.describe()"})
        assert _load(notebook)["cells"][2]["source"] == "df.describe()"

    def test_insert_in_the_middle_and_at_the_end(self, bound_session, notebook):
        out, _ = _drive("notebook_edit", {"path": "analysis.ipynb", "cell": 2, "mode": "insert",
                                          "source": "## 读数据", "cell_type": "markdown"})
        assert "第 2 格插入" in out, out
        _drive("notebook_edit", {"path": "analysis.ipynb", "cell": 5, "mode": "insert",
                                 "source": "df.plot()"})
        cells = _load(notebook)["cells"]
        assert [c["cell_type"] for c in cells] == ["markdown", "markdown", "code", "code", "code"]
        new_md, new_code = cells[1], cells[4]
        assert new_md["source"] == ["## 读数据"] and "outputs" not in new_md
        assert new_code["outputs"] == [] and new_code["execution_count"] is None
        ids = [c["id"] for c in cells]
        assert len(set(ids)) == len(ids) and all(ids), "nbformat 4.5：新单元格配不重复的 id"

    def test_no_ids_for_old_notebooks(self, bound_session, workspace):
        path = workspace / "old.ipynb"
        cells = [{k: v for k, v in _md("x").items() if k != "id"}]
        path.write_text(json.dumps(_nb(cells, minor=2), indent=1), encoding="utf-8")
        _drive("notebook_edit", {"path": "old.ipynb", "cell": 2, "mode": "insert", "source": "y"})
        assert "id" not in _load(path)["cells"][1]

    def test_delete(self, bound_session, notebook):
        out, _ = _drive("notebook_edit", {"path": "analysis.ipynb", "cell": 2, "mode": "delete"})
        assert "删除了第 2 格" in out
        assert [c["id"] for c in _load(notebook)["cells"]] == ["m1", "c2"]

    def test_changing_the_cell_type(self, bound_session, notebook):
        out, _ = _drive("notebook_edit", {"path": "analysis.ipynb", "cell": 2, "cell_type": "markdown",
                                          "source": "这里原来是代码"})
        cell = _load(notebook)["cells"][1]
        assert cell["cell_type"] == "markdown" and "outputs" not in cell and "execution_count" not in cell
        assert "类型从 code 改成 markdown" in out


class TestRefusals:
    @pytest.mark.parametrize("args, says", [
        ({"cell": 9, "source": "x"}, "超出范围"),
        ({"cell": 5, "mode": "insert", "source": "x"}, "超出范围"),
        ({"cell": 1, "mode": "rename"}, "mode 只能是"),
        ({"cell": 1, "source": "x", "cell_type": "sql"}, "cell_type 只能是"),
    ])
    def test_bad_arguments_change_nothing(self, bound_session, notebook, args, says):
        before = notebook.read_bytes()
        out, _ = _drive("notebook_edit", {"path": "analysis.ipynb", **args})
        assert says in out, out
        assert notebook.read_bytes() == before

    def test_only_ipynb_and_only_valid_json(self, bound_session, workspace):
        (workspace / "a.py").write_text("x = 1\n", encoding="utf-8")
        assert "只改 .ipynb" in _drive("notebook_edit", {"path": "a.py", "cell": 1, "source": "y"})[0]
        (workspace / "bad.ipynb").write_text("{坏了", encoding="utf-8")
        assert "不是合法的 JSON" in _drive("notebook_edit", {"path": "bad.ipynb", "cell": 1, "source": "y"})[0]
        assert "不存在" in _drive("notebook_edit", {"path": "none.ipynb", "cell": 1, "source": "y"})[0]


class TestTheWritePath:
    def test_the_card_shows_cell_text_not_json_and_refusing_writes_nothing(self, bound_session, notebook):
        from src import state
        before = notebook.read_bytes()
        ui = _RecordingUI(approve=False)
        state.ui_ref = ui                    # 写盘确认卡走 state.ui_ref（同 test_b11a 的拒绝用例）
        try:
            out, _ = _drive("notebook_edit", {"path": "analysis.ipynb", "cell": 1, "source": "# 新标题"})
        finally:
            state.ui_ref = None
        assert "已拒绝" in out and notebook.read_bytes() == before, "拒绝了就不写"
        diff = ui.diffs[0]
        assert "### Cell 1 [markdown]" in diff and "+# 新标题" in diff, diff
        assert '"cell_type"' not in diff and '"source"' not in diff, "给人看的不是 JSON 原文"

    def test_undo_restores_the_original_bytes(self, bound_session, notebook):
        before = notebook.read_bytes()
        _drive("notebook_edit", {"path": "analysis.ipynb", "cell": 2, "mode": "delete"})
        rec = fh.latest_undoable(bound_session.current_session_id, fh.session_workspace())
        assert rec and rec["tool"] == "notebook_edit"
        done = fh.execute_undo(rec["checkpoint_id"], session_id=bound_session.current_session_id,
                               workspace=fh.session_workspace())
        assert done["status"] == "ok" and notebook.read_bytes() == before

    def test_marks_the_notebook_as_changed_for_verification(self, bound_session, notebook):
        _drive("notebook_edit", {"path": "analysis.ipynb", "cell": 1, "source": "x"})
        assert any("analysis.ipynb" in f for f in bound_session.verification["dirty_files"])

    def test_plan_mode_blocks_it(self, bound_session, notebook):
        before = notebook.read_bytes()
        bound_session.agent_mode = "plan"
        try:
            out, _ = _drive("notebook_edit", {"path": "analysis.ipynb", "cell": 1, "source": "x"})
        finally:
            bound_session.agent_mode = "act"
        assert notebook.read_bytes() == before and "Plan" in out, out

    def test_read_file_numbering_matches(self, bound_session, notebook):
        _drive("notebook_edit", {"path": "analysis.ipynb", "cell": 3, "source": "df.tail()"})
        shown, _ = _drive("read_file", {"path": "analysis.ipynb"})
        assert "### Cell 3 [code]" in shown and shown.index("df.tail()") > shown.index("### Cell 3")
