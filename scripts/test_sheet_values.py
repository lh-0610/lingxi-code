"""写表格时把公式结果填进文件（sheet_values）：填得对不对、算不了时怎么说、停止和拒绝时写没写。

算的那一步换成假的；真 Excel 在 test_office_real.py，真 LibreOffice 在本文件里、没装就跳过。
"""
import io
import zipfile

import openpyxl
import pytest

from src import doc_convert, office_host, sheet_values as V
from src import doc_writers as W
from src import file_history as fh
from src import state
from test_b11a_file_history import (  # noqa: F401  夹具按名字导入才会生效
    _drive, _memory_write_guard, _no_real_models, bound_session, workspace,
)
from test_office_tools import _confirming, _RecordingUI

ROWS = [["产品", "单价", "数量", "金额"], ["甲", 10.5, 2, "=B2*C2"], ["乙", 1, 0, "=B3/C3"], ["合计", "", "", "=SUM(D2:D3)"]]
BOOK = [{"name": "销售 & 回款", "rows": ROWS, "formats": {"D": "#,##0.00"}}]
KEY = "销售 & 回款"
GOOD = {(KEY, 2, 4): ("n", "21"), (KEY, 3, 4): ("e", "#DIV/0!"), (KEY, 4, 4): ("e", "#DIV/0!")}


@pytest.fixture()
def computed(monkeypatch):
    """假的计算：computed(谁算的, 结果)。"""
    def use(who="Excel", results=GOOD):
        def fake(data, formulas, dynamic, should_stop):
            if isinstance(results, Exception):
                raise results
            return who, results, {}
        monkeypatch.setattr(V, "_compute", fake)
    use()
    return use


def data_of(sheets=BOOK):
    return W.build_xlsx(sheets)[0]


def cached(data, formulas=False):
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=not formulas)
    return {c.coordinate: c.value for row in wb.worksheets[0].iter_rows() for c in row}


# ── 填 ──

def test_results_sit_next_to_the_formulas_and_nothing_else_changes(computed):
    before = data_of()
    after, notes = V.with_results(before)
    assert cached(after)["D2"] == 21 and cached(after)["D3"] == "#DIV/0!"
    assert cached(after, formulas=True)["D2"] == "=B2*C2"
    assert openpyxl.load_workbook(io.BytesIO(after)).worksheets[0]["D2"].number_format == "#,##0.00", "样式不动"
    a, b = (zipfile.ZipFile(io.BytesIO(d)) for d in (before, after))
    assert a.namelist() == b.namelist()
    assert [n for n in a.namelist() if a.read(n) != b.read(n)] == ["xl/worksheets/sheet1.xml"]
    assert b'fullCalcOnLoad="1"' in b.read("xl/workbook.xml"), "用 Excel 打开时还是以它重算的为准"
    assert W.edit_xlsx(after, [{"op": "set", "cell": "B2", "value": 1}]), "填过的照样能再改"
    assert "Excel 算的，3 个公式格" in notes[0] and "「销售 & 回款」D3 #DIV/0!（=B3/C3）" in notes[1]


@pytest.mark.parametrize("value, stored", [
    (14814810.0, ("n", "14814810")), (1 / 3, ("n", "0.3333333333333333")), (1e20, ("n", "1e+20")), (-0.5, ("n", "-0.5")),
    (True, ("b", "1")), (False, ("b", "0")), ("", ("str", "")), ("文字", ("str", "文字")),
    (-2146826281, ("e", "#DIV/0!")), (-2146826246, ("e", "#N/A")), (-1, ("e", "#VALUE!"))])
def test_excel_values_are_told_apart_by_type(value, stored):
    assert V._typed(value) == stored


def test_every_kind_of_result_is_read_back_as_it_was(computed):
    sheets = [{"name": "a", "rows": [["=A9"], ["=A9"], ["=A9"], ["=A9"], ["=A9"]], "header": False}]
    values = [("n", "0.1"), ("str", " <b>&\x07尾 "), ("b", "0"), ("e", "#N/A"), ("str", "")]
    computed(results={("a", i, 1): v for i, v in enumerate(values, 1)})
    got = cached(V.with_results(data_of(sheets))[0])
    assert [got[f"A{i}"] for i in (1, 3, 4)] == [0.1, False, "#N/A"] and got["A2"] == " <b>&尾 "


def test_cells_without_a_result_are_counted_not_invented(computed):
    computed(results={(KEY, 2, 4): ("n", "21")})
    after, notes = V.with_results(data_of())
    assert "1 个公式格" in notes[0] and "还有 2 个公式格没拿到结果" in notes[1]
    assert cached(after)["D3"] is None


# ── 算不了 ──

def test_nothing_installed_keeps_the_file_and_says_so(computed):
    computed(who="", results={})
    data = data_of()
    same, notes = V.with_results(data)
    assert same == data and "没装 Excel，也没装 LibreOffice" in notes[0] and "还没有结果" in notes[0]


def test_network_formulas_are_not_computed(monkeypatch):
    monkeypatch.setattr(V, "_compute", lambda *a: pytest.fail("不该打开"))
    data = data_of([{"name": "a", "rows": [[1, '=_xlfn.WEBSERVICE("http://127.0.0.1:9/?"&A1)']], "header": False}])
    same, notes = V.with_results(data)
    assert same == data and "「a」B1 用了 WEBSERVICE" in notes[0]


@pytest.mark.parametrize("error", [RuntimeError("没想到的错"), office_host.TimedOut("Excel 超过 40 秒没转完，放弃了")])
def test_failure_never_blocks_writing(computed, error):
    computed(results=error)
    data = data_of()
    same, notes = V.with_results(data)
    assert same == data and str(error) in notes[0] and "还没有结果" in notes[0]


def test_libreoffice_results_are_labelled(computed):
    computed(who="LibreOffice")
    assert "LibreOffice 算的" in V.with_results(data_of())[1][0] and "可能不一样" in V.with_results(data_of())[1][0]


@pytest.fixture()
def programs(monkeypatch):
    """选谁来算：excel 是 office_host.run 的替身（None = 没装），lo 同理。"""
    monkeypatch.setattr(V, "_compute", V.real_compute)

    def use(excel, lo):
        monkeypatch.setattr(office_host, "installed", lambda name: excel is not None)
        monkeypatch.setattr(office_host, "run", lambda *a: (excel(), {}))
        monkeypatch.setattr(doc_convert, "soffice_path", lambda: "soffice" if lo else "")
        monkeypatch.setattr(doc_convert, "libreoffice_convert", lambda *a: lo())
    return use


def _raise(e):
    raise e


def test_excel_that_will_not_start_falls_back(programs, tmp_path, computed, monkeypatch):
    made = tmp_path / "lo.xlsx"
    made.write_bytes(V.with_results(data_of())[0])
    monkeypatch.setattr(V, "_compute", V.real_compute)
    programs(lambda: _raise(office_host.OfficeError("服务器运行失败")), lambda: str(made))
    after, notes = V.with_results(data_of())
    assert "LibreOffice 算的，3 个公式格" in notes[0] and cached(after)["D2"] == 21


def test_file_excel_refuses_is_not_handed_to_libreoffice(programs):
    programs(lambda: _raise(office_host.OfficeError(V._OPEN_FAILED + "Open 方法无效")), lambda: pytest.fail("不该换"))
    same, notes = V.with_results(data_of())
    assert "Excel 打不开这份表格（Open 方法无效）" in notes[0]


# ── 工具：走真实入口 ──

def test_confirm_card_and_undo_see_the_final_content(bound_session, workspace, computed):  # noqa: F811
    with _confirming(_RecordingUI()) as ui:
        out, _ = _drive("write_excel", {"path": "a.xlsx", "sheets": BOOK})
    assert "Excel 算的，3 个公式格" in out and "21（=B2*C2）" in ui.diffs[0], "卡上就是带结果的成品"
    assert "不可撤销" not in out
    before = (workspace / "a.xlsx").read_bytes()
    computed(results={(KEY, r, 4): ("n", "5") for r in (2, 3, 4)})
    out, _ = _drive("edit_excel", {"path": "a.xlsx", "changes": [{"op": "set", "cell": "B2", "value": 2.5}]})
    assert "3 个公式格" in out and cached((workspace / "a.xlsx").read_bytes())["D2"] == 5
    rec = fh.latest_undoable(bound_session.current_session_id, fh.session_workspace())
    done = fh.execute_undo(rec["checkpoint_id"], session_id=bound_session.current_session_id, workspace=fh.session_workspace())
    assert done["status"] == "ok" and (workspace / "a.xlsx").read_bytes() == before


def test_stopping_while_computing_writes_nothing(bound_session, workspace, computed, monkeypatch):  # noqa: F811
    computed(results=office_host.Stopped("已停止"))
    with _confirming(_RecordingUI()) as ui:
        out, _ = _drive("write_excel", {"path": "a.xlsx", "sheets": BOOK})
    assert "已停止" in out and not (workspace / "a.xlsx").exists() and not getattr(ui, "diffs", [])


def test_stop_flag_reaches_the_computation(workspace, monkeypatch):  # noqa: F811
    from src import tools_office
    seen = []
    monkeypatch.setattr(V, "_compute", lambda data, formulas, dynamic, should_stop: (seen.append(should_stop()), ("", {}, {}))[1])
    tools_office._with_results(data_of())
    monkeypatch.setattr(state, "stop_flag", True)
    tools_office._with_results(data_of())
    assert seen == [False, True]


# ── LibreOffice（真的跑）──

@pytest.mark.skipif(not doc_convert.soffice_path(), reason="没装 LibreOffice")
def test_libreoffice_really_computes(monkeypatch, isolated_memory):
    monkeypatch.setattr(V, "_compute", V.real_compute)
    monkeypatch.setattr(office_host, "installed", lambda name: False)
    rows = [["数", 10.5, 2], ["积", "=B1*C1", '=IF(B2>1,"大 & 小","小")'], ["错", "=1/0", "=B2>1"],
            ["日期", "=DATE(2026,12,17)", "=1/3"]]
    after, notes = V.with_results(data_of([{"name": "a b", "rows": rows, "header": False, "formats": {"B": "yyyy-mm-dd"}}]))
    assert "LibreOffice 算的，6 个公式格" in notes[0] and "「a b」B3 #DIV/0!" in notes[1], notes
    xml = zipfile.ZipFile(io.BytesIO(after)).read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert "<v>46373</v>" in xml, "日期存成序号，不是文字"
    got = cached(after)
    assert got["C2"] == "大 & 小" and got["C3"] is True and abs(got["C4"] - 1 / 3) < 1e-12
