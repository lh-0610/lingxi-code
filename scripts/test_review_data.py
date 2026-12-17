"""2026-12-15 审查 D 组的回归：LSP 同步、Excel 修改、读文件编码、长期记忆写盘、给模型的假信号。"""
import html
import io
import json
import re
import sys
import zipfile

import openpyxl
import pytest
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont

from src import doc_formats
from src import doc_writers as W


# ── D1：文件改过之后，语言服务器要跟着更新 ──────────────────────────────

class _FakeServer:
    """只留 _LspServer 的文档同步，发出去的通知记下来。"""

    def __new__(cls):
        from src.lsp_client import _LspServer
        import threading
        srv = object.__new__(_LspServer)
        srv._opened, srv._docs_lock, srv.sent = {}, threading.Lock(), []
        srv._notify = lambda method, params: srv.sent.append((method, params))
        return srv


class TestLspDocumentSync:
    def test_changed_file_is_resent(self, tmp_path):
        p = tmp_path / "a.py"
        p.write_text("x = 1\n", encoding="utf-8")
        srv = _FakeServer()
        srv.ensure_open(str(p))
        srv.ensure_open(str(p))
        assert [m for m, _ in srv.sent] == ["textDocument/didOpen"], "没改过就不重发"
        p.write_text("import os\nx = 1\n", encoding="utf-8")
        srv.ensure_open(str(p))
        method, params = srv.sent[-1]
        assert method == "textDocument/didChange"
        assert params["contentChanges"] == [{"text": "import os\nx = 1\n"}] and params["textDocument"]["version"] == 2

    def test_same_size_and_time_is_still_noticed_for_the_queried_file(self, tmp_path):
        import os
        p = tmp_path / "a.py"
        p.write_text("x = 1\n", encoding="utf-8")
        st = os.stat(p)
        srv = _FakeServer()
        srv.ensure_open(str(p))
        p.write_text("y = 1\n", encoding="utf-8")
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
        srv.ensure_open(str(p))
        assert srv.sent[-1][0] == "textDocument/didChange"

    def test_other_open_files_are_synced_or_closed_too(self, tmp_path):
        """定义可能在另一个打开过的文件里：它改了要补发，删了要关掉。"""
        a, b, c = (tmp_path / n for n in ("a.py", "b.py", "c.py"))
        for p in (a, b, c):
            p.write_text("x = 1\n", encoding="utf-8")
        srv = _FakeServer()
        for p in (a, b, c):
            srv.ensure_open(str(p))
        srv.sent.clear()
        b.write_text("import os\nx = 1\n", encoding="utf-8")
        c.unlink()
        srv.ensure_open(str(a))
        assert sorted(m for m, _ in srv.sent) == ["textDocument/didChange", "textDocument/didClose"]
        assert str(c) not in srv._opened

    def test_definition_follows_the_edit_with_a_real_server(self, project_dir, monkeypatch):
        pytest.importorskip("pylsp")
        from src import config, lsp_client
        from src.tools_nav import find_definition
        monkeypatch.setattr(config, "LSP_SERVERS", [f"{sys.executable} -m pylsp"], raising=False)
        body = "def alpha():\n    return 1\n\ndef beta():\n    return 2\n\nx = alpha()\ny = beta()\n"
        p = project_dir / "a.py"
        p.write_text(body, encoding="utf-8")
        try:
            assert "a.py:1" in find_definition.func("alpha", "a.py", 7)
            p.write_text("import os\n" + body, encoding="utf-8")
            out = find_definition.func("alpha", "a.py", 8)
            assert "LSP" in out and "a.py:2" in out, out
        finally:
            lsp_client.shutdown()


# ── D2 / D3 / D4：edit_excel ─────────────────────────────────────────

def _bytes(wb):
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _parts(data, pattern):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return html.unescape("".join(z.read(n).decode("utf-8") for n in z.namelist() if re.search(pattern, n)))


class TestEditExcel:
    def test_says_formula_results_are_gone(self):
        """openpyxl 一存，没碰过的公式格的结果也没了：没法补算时要说清楚（能算时由 sheet_values 填回去）。"""
        from src import sheet_values
        data, _ = W.build_xlsx([{"name": "数据", "rows": [["a"], [5], ["=A2*2"]]}])
        new, _summary = W.edit_xlsx(data, [{"op": "set", "cell": "B1", "value": "备注"}])
        same, notes = sheet_values.with_results(new)
        assert same == new and any("还没有结果" in s and "没装 Excel" in s for s in notes), notes
        data, _ = W.build_xlsx([{"name": "数据", "rows": [["a"], [5]]}])
        new, _summary = W.edit_xlsx(data, [{"op": "set", "cell": "B1", "value": "备注"}])
        assert sheet_values.with_results(new) == (new, []), "没有公式就不提"

    def test_partly_bold_text_survives_editing_another_cell(self):
        wb = openpyxl.Workbook()
        wb.active["A1"] = CellRichText("注意：", TextBlock(InlineFont(b=True, color="FFFF0000"), "逾期"), " 的订单")
        new, _ = W.edit_xlsx(_bytes(wb), [{"op": "set", "cell": "B1", "value": 2}])
        cell = openpyxl.load_workbook(io.BytesIO(new), rich_text=True).active["A1"].value
        assert isinstance(cell, CellRichText) and str(cell) == "注意：逾期 的订单"
        assert [b.text for b in cell if isinstance(b, TextBlock) and b.font.b] == ["逾期"]

    def test_rename_updates_charts_validation_formats_links_and_names(self):
        from openpyxl.formatting.rule import FormulaRule
        from openpyxl.workbook.defined_name import DefinedName
        from openpyxl.worksheet.datavalidation import DataValidation
        from openpyxl.worksheet.hyperlink import Hyperlink
        data, _ = W.build_xlsx([
            {"name": "数据", "rows": [["月份", "销量"], ["一月", 10], ["二月", 20]],
             "charts": [{"type": "column", "data": "B1:B3", "categories": "A2:A3", "title": "销量"}]},
            {"name": "填写", "rows": [["月份"], ["一月"]]}])
        wb = openpyxl.load_workbook(io.BytesIO(data))
        ws = wb["填写"]
        dv = DataValidation(type="list", formula1="数据!$A$2:$A$3")
        dv.add("A2")
        ws.add_data_validation(dv)
        ws.conditional_formatting.add("A2", FormulaRule(formula=["数据!$B$2>5"]))
        ws["A2"].hyperlink = Hyperlink(ref="A2", location="'数据'!A1")
        ws.defined_names["本表用"] = DefinedName("本表用", attr_text="数据!$B$2")
        new, summary = W.edit_xlsx(_bytes(wb), [{"op": "rename_sheet", "sheet": "数据", "new_name": "销售 2026"}])
        chart = _parts(new, r"xl/charts/chart\d+\.xml")
        assert re.findall(r"<f>([^<]*)</f>", chart), "图表里要有引用，不然下面的断言是空的"
        before = _parts(_bytes(wb), r"xl/(charts|worksheets)/|xl/workbook\.xml")
        assert len(re.findall(r"数据'?!", before)) >= 7, "改之前各处都要真的有引用"
        everything = _parts(new, r"xl/(charts|worksheets)/|xl/workbook\.xml")
        assert "数据!" not in everything and "'数据'!" not in everything
        ws = openpyxl.load_workbook(io.BytesIO(new))["填写"]
        assert ws.data_validations.dataValidation[0].formula1 == "'销售 2026'!$A$2:$A$3"
        assert ws["A2"].hyperlink.location == "'销售 2026'!A1"
        assert "还有引用" not in "".join(summary)

    @pytest.mark.parametrize("name, quoted", [("销售", False), ("Q1", True), ("2026", True), ("It's", True)])
    def test_new_name_is_quoted_when_excel_needs_it(self, name, quoted):
        data, _ = W.build_xlsx([{"name": "数据", "rows": [["a"], [5]]}, {"name": "汇总", "rows": [["x"], ["=数据!A2"]]}])
        new, _ = W.edit_xlsx(data, [{"op": "rename_sheet", "sheet": "数据", "new_name": name}])
        want = "='" + name.replace("'", "''") + "'!A2" if quoted else f"={name}!A2"
        assert openpyxl.load_workbook(io.BytesIO(new))["汇总"]["A2"].value == want

    def test_rename_lists_references_it_could_not_change(self, monkeypatch):
        data, _ = W.build_xlsx([{"name": "数据", "rows": [["a"], [5]]}, {"name": "汇总", "rows": [["x"], ["=数据!A2"]]}])
        monkeypatch.setattr(W, "_rename_refs", lambda *a: 0)
        _new, summary = W.edit_xlsx(data, [{"op": "rename_sheet", "sheet": "数据", "new_name": "销售"}])
        assert any("还有引用指着改名前的表名" in s and "sheet2.xml（1 处）" in s for s in summary), summary

    def test_append_keeps_a_header_row_whose_first_cell_is_empty(self):
        wb = openpyxl.Workbook()
        wb.active["B1"], wb.active["C1"] = "姓名", "分数"
        new, _ = W.edit_xlsx(_bytes(wb), [{"op": "append_rows", "rows": [["", "张三", 90]]}])
        ws = openpyxl.load_workbook(io.BytesIO(new)).active
        assert (ws["B1"].value, ws["B2"].value, ws["C2"].value) == ("姓名", "张三", 90)

    def test_append_to_an_empty_sheet_starts_at_row_one(self):
        new, _ = W.edit_xlsx(_bytes(openpyxl.Workbook()), [{"op": "append_rows", "rows": [["a"], ["b"]]}])
        ws = openpyxl.load_workbook(io.BytesIO(new)).active
        assert (ws["A1"].value, ws["A2"].value, ws.max_row) == ("a", "b", 2)


# ── D5 / D9：读文件、搜文件 ──────────────────────────────────────────

class TestReadEncodings:
    def test_one_bad_line_does_not_hide_the_whole_log(self, project_dir):
        from src.tools_read import read_file, search_in_file
        good = "".join(f"2026-12-15 INFO line {i} 启动完成\n" for i in range(1, 2001)).encode("utf-8")
        (project_dir / "app.log").write_bytes(good + b"ERROR \xb5\xc7 here\n" + "尾巴\n".encode("utf-8"))
        out = read_file.func("app.log", 1, 3)
        assert "line 3 启动完成" in out and "共 2002 行" in out and "其中 1 行" in out, out
        assert "找到 1 处匹配" in search_in_file.func("app.log", "line 2 ")

    def test_gbk_text_is_decoded_and_says_so(self, project_dir):
        from src.tools_read import read_file, search_files, search_in_file
        (project_dir / "名单.csv").write_bytes("姓名,部门\n张三,研发\n".encode("gbk"))
        out = read_file.func("名单.csv")
        assert "张三,研发" in out and "GB18030" in out and "[完整文件，共 2 行]" in out
        assert "张三" in search_in_file.func("名单.csv", "张三")
        assert "找到 1 处匹配" in search_files.func("张三", "名单.csv")

    def test_utf16_text_is_not_called_binary(self, project_dir):
        from src.tools_read import read_file, search_files
        (project_dir / "out.txt").write_bytes("\ufeffpytest 结果: 3 passed\r\n第二行\r\n".encode("utf-16-le"))
        out = read_file.func("out.txt")
        assert "pytest 结果: 3 passed" in out and "共 2 行" in out and "UTF-16" in out, out
        assert "找到 1 处匹配" in search_files.func("3 passed", "out.txt")

    def test_plain_utf8_has_no_extra_note_and_binary_is_still_refused(self, project_dir):
        from src.tools_read import read_file
        (project_dir / "a.txt").write_text("你好\n", encoding="utf-8")
        assert read_file.func("a.txt").endswith("[完整文件，共 1 行]")
        (project_dir / "b.dat").write_bytes(b"\x00\x01\x02abc")
        assert "二进制文件" in read_file.func("b.dat")

    @pytest.mark.parametrize("n", [0, -1])
    def test_search_with_zero_max_results_uses_the_default(self, project_dir, n):
        from src.tools_read import search_files
        (project_dir / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
        assert "找到 1 处匹配" in search_files.func(r"def\s+alpha", max_results=n)

    def test_sheet_past_the_row_budget_is_not_called_empty(self, tmp_path, monkeypatch):
        monkeypatch.setattr(doc_formats, "MAX_TOTAL_ROWS", 3)
        wb = openpyxl.Workbook()
        wb.active.title = "前"
        for i in range(3):
            wb.active.append([i, "x"])
        ws = wb.create_sheet("后")
        for i in range(4):
            ws.append([i, "y", "z"])
        wb.create_sheet("真空的")
        p = tmp_path / "big.xlsx"
        wb.save(p)
        lines, _ = doc_formats.read_xlsx(str(p))
        text = "\n".join(lines)
        assert "「后」（4 行有内容 × 3 列）" in text and "4 行内容一行都没列" in text, text
        assert text.count("（空工作表）") == 1 and text.index("（空工作表）") > text.index("真空的")


# ── D8：长期记忆没写进磁盘就不能说成功 ───────────────────────────────

class TestMemoryStoreFailures:
    @pytest.fixture
    def store(self, isolated_memory, monkeypatch):
        from src import memory
        monkeypatch.setattr(memory, "_REPLACE_RETRY_DELAY", 0)
        from src.tools_plan import remember
        assert remember.func("用户用 pytest 做测试").startswith("已记住")
        from src.paths import long_term_memory_file
        return long_term_memory_file()

    def test_remember_and_forget_say_so_when_the_file_is_locked(self, store, monkeypatch):
        from src import memory
        from src.tools_plan import forget, remember

        def locked(*_a):
            raise PermissionError(13, "拒绝访问")

        monkeypatch.setattr(memory.os, "replace", locked)
        assert remember.func("用户的线上库是 PostgreSQL").startswith("没记住")
        assert forget.func("pytest").startswith("没有删除")
        monkeypatch.undo()
        with open(store, encoding="utf-8") as f:
            assert [m["text"] for m in json.load(f)["memories"]] == ["用户用 pytest 做测试"]

    def test_short_lock_is_retried(self, store, monkeypatch):
        from src import memory
        from src.tools_plan import remember
        real, calls = memory.os.replace, []

        def busy_once(src, dst):
            calls.append(1)
            if len(calls) == 1:
                raise PermissionError(13, "拒绝访问")
            return real(src, dst)

        monkeypatch.setattr(memory.os, "replace", busy_once)
        assert remember.func("用户的线上库是 PostgreSQL").startswith("已记住")

    def test_unreadable_file_is_not_reported_as_duplicate_or_no_match(self, store, monkeypatch):
        from src import memory_store
        from src.tools_plan import forget, remember

        def broken():
            raise memory_store._MemoryLoadError("被占用")

        monkeypatch.setattr(memory_store, "_load", broken)
        assert remember.func("别的").startswith("没记住")
        assert forget.func("pytest").startswith("没有删除")
        assert memory_store.render_memories_for_prompt() == "", "拼系统提示词时读不了照旧当没有，不能崩"

    def test_empty_fact_is_not_called_duplicate(self, isolated_memory):
        from src.tools_plan import remember
        assert "已存在" not in remember.func("   ")
