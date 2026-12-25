"""办公文档工具：write_excel / edit_excel（Excel）、write_document / edit_document（Word / PPT / PDF）。

内容怎么变成文件字节在 doc_writers.py；这里只管路径、确认卡、写盘、撤销，和其它写文件工具走同一条路：
确认卡上是成品读成文字的样子（覆盖 / 修改时是新旧对比，读法和 read_file 一样）→ 锁内核对、写盘、
留撤销记录（_locked_write）→ 标记改动（完成前要看一眼 git_diff，那里也按文字对比）。
"""
import os
from urllib.parse import unquote

from langchain_core.tools import tool

from . import doc_writers as _w
from . import state
from .doc_formats import OLD_FORMATS
from .paths import logger
from .tools_common import _mark_current_dirty, _find_path, _resolve_path, _subagent_path_rejection

def _image_resolver(warnings_out):
    def resolve(src):
        src = unquote(str(src or "").strip())
        if not src:
            return None
        if src.startswith(("http://", "https://", "data:")):
            warnings_out.append(f"网络图片不下载：{src[:80]}（先存到本地再引用）")
            return None
        if src.startswith("file:///"):
            src = src[len("file:///"):]
        full = _find_path(src)
        if _subagent_path_rejection(full, "文件"):
            return None
        return full
    return resolve


_PACKAGES = {"openpyxl": "openpyxl", "docx": "python-docx", "pptx": "python-pptx"}


def _missing_package(e: ImportError) -> str:
    name = (getattr(e, "name", "") or "").split(".")[0]
    pkg = _PACKAGES.get(name, name or "相应的库")
    return f"没装 {pkg}，做不了这种文件：pip install {pkg}"


def _target(path, allowed, tool_name):
    """解析目标路径并核对扩展名。返回 (完整路径, 扩展名, 错误)。"""
    full = (_find_path if tool_name.startswith("edit") else _resolve_path)(path)
    ext = os.path.splitext(full)[1].lower()
    if ext in OLD_FORMATS:
        return full, ext, f"{tool_name} 不写老格式 {ext}，请用 {OLD_FORMATS[ext]}"
    if ext not in allowed:
        return full, ext, f"{tool_name} 只处理 {' / '.join(sorted(allowed))} 文件，收到的是 {ext or '没有扩展名'}"
    reject = _subagent_path_rejection(full, "文件")
    return full, ext, reject or ""


def _with_results(new_bytes, ext=".xlsx", sheets=None, before=None):
    """公式的结果在弹确认卡之前算好填进去，数字放不下的列加宽：卡上、撤销记录里的就是最终写盘的内容。
    用户点了停止就不写了。sheets 是 write_excel 的参数：新表格自动定的列宽加宽了不用说，模型自己定的才说。
    before 是 edit_excel 改之前的文件：只加宽这次改动之后才放不下的列。"""
    from . import sheet_values, sheet_widths, state
    from .office_host import Stopped
    try:
        new_bytes, notes = sheet_values.with_results(new_bytes, should_stop=lambda: bool(state.stop_flag), ext=ext)
    except Stopped:
        raise _w.DocError("已停止：用户停止了，文件没有写") from None
    try:
        new_bytes, wider = sheet_widths.fit_numbers(new_bytes, before)
    except Exception as e:                  # 列宽是锦上添花，算不出来不挡着写
        logger.warning(f"按数字定列宽失败: {type(e).__name__}: {e}")
        return new_bytes, notes
    if sheets is not None:
        chosen = [{str(k).strip().upper() for k in (s.get("widths") or {})} for s in sheets]
        wider = [w for w in wider if w[0] < len(chosen) and w[2] in chosen[w[0]]]
    if wider:
        notes = [*notes, "这些列估计放不下里面的数字（会显示成 ####），已经加宽：" + "、".join(
            f"「{name}」{letter} 列 {old:g} → {new:g}" for _i, name, letter, old, new in wider[:20])
            + (f"……共 {len(wider)} 列" if len(wider) > 20 else "")]
    return new_bytes, notes


def _save(tool_name, full, ext, pre_raw, new_bytes, head, lines):
    """确认 → 写盘 → 标记。返回给模型的结果。"""
    from .tools_edit import _confirm_file_write, _locked_write
    old_text = _w.render_text(pre_raw, ext) if isinstance(pre_raw, bytes) else ""
    unseen = [line for line in lines if isinstance(line, _w.Unseen)]        # 只改了格式的，文字对比是空的，用户不知道在同意什么
    new_text = _w.render_text(new_bytes, ext) + "".join(f"（文字里看不出来的改动）{line}\n" for line in unseen)
    allowed, refusal = _confirm_file_write(full, old_text, new_text)
    if not allowed:
        return refusal
    os.makedirs(os.path.dirname(os.path.abspath(full)), exist_ok=True)
    ok, note = _locked_write(tool_name, full, pre_raw, None, "写入", new_bytes=new_bytes)
    if not ok:
        return note
    _mark_current_dirty(full)
    body = "".join(f"\n- {line}" for line in lines if line)
    return f"{head}：{full}{body}{note}"


def _read_existing(full, tool_name):
    """修改类工具：原文件的字节。返回 (pre_raw, 错误)。"""
    from .tools_edit import _read_pre_raw
    if not os.path.isfile(full):
        new_tool = "write_excel" if tool_name == "edit_excel" else "write_document"
        return None, f"文件不存在：{full}（新建用 {new_tool}）"
    pre_raw = _read_pre_raw(full)
    if not isinstance(pre_raw, bytes):
        return None, f"读不了这个文件：{full}"
    return pre_raw, ""


@tool(parse_docstring=True)
def write_excel(path: str, sheets: list[dict]) -> str:
    """新建 Excel 文件（.xlsx），或整个重写一个。只改已有表格里的一部分用 edit_excel。公式会先算好，结果一起写进文件，算出错误的格会列给你（要装了 Excel 或 LibreOffice）。

    Args:
        path: 文件路径（.xlsx）。
        sheets: 工作表列表，每个是 {"name": 表名, "rows": [[第一行的格子...], ...]}。格子里 "=" 开头的按公式写（如 "=SUM(B2:B9)"；新函数照平常的写法，FILTER / SORT / UNIQUE 这类的结果会往下往右铺开，旁边留空），2026-12-14 这样的存成日期，数字直接写数字；要原样存 "=" 开头的文字，前面加一个 '。可选：header（默认 true：首行加粗、冻结、加筛选）、widths（{"A": 20}，默认按内容）、formats（{"C": "0.00%"}，按列设数字格式）、merge（["A1:C1"]）、freeze（"B2"）、charts（[{"type": "column / bar / line / pie", "data": "B1:C7"（含表头行，表头当系列名）, "categories": "A2:A7", "title": "…", "anchor": "E2"}]）。
    """
    try:
        full, ext, err = _target(path, {".xlsx"}, "write_excel")
        if err:
            return err
        from .tools_edit import _read_pre_raw
        pre_raw = _read_pre_raw(full)
        new_bytes, summary = _w.build_xlsx(sheets)
        new_bytes, notes = _with_results(new_bytes, sheets=sheets)
        return _save("write_excel", full, ext, pre_raw, new_bytes, "已生成 Excel", summary + notes)
    except ImportError as e:
        return _missing_package(e)
    except _w.DocError as e:
        return f"没有生成：{e}"
    except Exception as e:
        return f"生成 Excel 失败: {type(e).__name__}: {e}"


@tool(parse_docstring=True)
def edit_excel(path: str, changes: list[dict]) -> str:
    """修改已有的 Excel 文件（.xlsx / .xlsm）：改格子、插删行列、排序、筛选、改格式和列宽、合并、加图表、增删工作表，其余内容和格式不动；所有公式会重新算一遍，结果一起写进文件。改之前先 read_file 看清行号和列字母。

    Args:
        path: 文件路径。
        changes: 按顺序执行的改动（插删行列之后，后面的改动按新的行号列号写），每项一个对象，只有一个工作表时 sheet 可以不写。写内容：{"op": "set", "sheet": 表名, "cell": "B3", "value": 值}（改一格；值的写法同 write_excel，null 是清空）；{"op": "set", "sheet": 表名, "cell": "A10", "rows": [[...], ...]}（从这格起写一块）；{"op": "append_rows", "sheet": 表名, "rows": [[...]]}（接在最后一行后面）；{"op": "clear", "sheet": 表名, "range": "A2:C9"}；{"op": "add_sheet", "name": 表名, "rows": [[...]]}（可带 write_excel 里工作表的那些可选项）；{"op": "delete_sheet", "sheet": 表名}；{"op": "rename_sheet", "sheet": 表名, "new_name": 新名}。行列（公式、合并、图表里的引用会跟着改）：{"op": "insert_rows", "row": 5, "count": 2}（插在第 5 行前面，格式跟旁边的数据行；要顺便写内容就给 "rows": [[...]]）；{"op": "delete_rows", "row": 5, "count": 2}；{"op": "insert_cols", "col": "C", "count": 1}；{"op": "delete_cols", "col": "C", "count": 1}。排序筛选：{"op": "sort", "range": "A1:E20"（含表头，不含合计行）, "by": [{"col": "C", "desc": true}]}（没有表头加 "header": false）；{"op": "filter", "range": "A1:E20", "where": {"B": ["北京"]}}（不给 where 只加筛选按钮，range 为 null 是取消）。样子：{"op": "format", "range": "A1:E1"（整列 "B:B"、整行 "2:5" 也行）, 再加要改的几项 bold / italic / underline / strike（true / false）、size、font、color、fill（"FF0000"，null 是去掉）、align（left / center / right）、valign、wrap、number_format（"0.00%"）、border（true 是细框线）、width（列宽）、height（行高）、hidden}；{"op": "merge", "range": "A1:C1"}；{"op": "unmerge", "range": "A1:C1"}；{"op": "freeze", "cell": "B2"}（null 是取消）；{"op": "add_chart", "chart": {同 write_excel 的 charts 里的一项}}。
    """
    try:
        full, ext, err = _target(path, {".xlsx", ".xlsm"}, "edit_excel")
        if err:
            return err
        pre_raw, err = _read_existing(full, "edit_excel")
        if err:
            return err
        new_bytes, summary = _w.edit_xlsx(pre_raw, changes, ext)
        new_bytes, notes = _with_results(new_bytes, ext, before=pre_raw)
        return _save("edit_excel", full, ext, pre_raw, new_bytes, "已修改 Excel", summary + notes)
    except ImportError as e:
        return _missing_package(e)
    except _w.DocError as e:
        return str(e) if str(e).startswith("没有修改") else f"没有修改：{e}"
    except Exception as e:
        return f"修改 Excel 失败: {type(e).__name__}: {e}"


def _read_template(path, ext) -> bytes:
    full = _find_path(path)
    if reject := _subagent_path_rejection(full, "文件"):
        raise _w.DocError(reject)
    same = {".docx": (".docx", ".dotx"), ".pptx": (".pptx", ".potx")}.get(ext)
    if same is None:
        raise _w.DocError("PDF 不能套模板，版式用 css 定；或者先生成 Word")
    if os.path.splitext(full)[1].lower() not in same:
        raise _w.DocError(f"生成 {ext} 的模板要是 {' / '.join(same)}，收到 {os.path.basename(full)}（老格式请用户另存为新格式）")
    if not os.path.isfile(full):
        raise _w.DocError(f"模板不存在：{full}")
    with open(full, "rb") as f:
        return f.read()


@tool(parse_docstring=True)
def write_document(path: str, content: str, css: str = "", template: str = "") -> str:
    """把 Markdown 写成 Word（.docx）、PPT（.pptx）或 PDF（.pdf），按扩展名决定；新建或整个重写。改已有的 Word / PPT 用 edit_document。

    Args:
        path: 文件路径（.docx / .pptx / .pdf）。
        content: Markdown 内容：标题、段落、粗体 / 斜体、列表、表格、代码块、链接、本地图片 ![说明](图片路径)。单独一行的 ---（上下各空一行）在 Word / PDF 里是分页，在 PPT 里是分到下一页幻灯片；PPT 每页第一个标题是这页的标题，> 引用块是这页的演讲者备注，第一页只有一级标题和一段文字时做成封面。PDF 里还可以直接写 HTML 标签（如 <div class="header" markdown="1">…</div>，带 markdown="1" 时里面照样按 Markdown 解析）配合 css 做版式。
        css: 只对 PDF 有用：加在默认样式后面的 CSS（PDF 由浏览器内核排版，CSS 都能用；不跑 JS、不加载网络资源）。@page 的 size（A4 / A3 / Letter，可加 landscape）和 margin 决定纸张和页边距。默认样式已经是干净的文档版式，不需要特别设计时不用给。
        template: 照哪个文件的版面写（公司的 .docx / .pptx 模板）：页眉页脚、纸张、字体、母版都用它的，它原来的正文不带过来；Word 模板里单独一段写着 {{正文}} 的，写在那里，其余（封面等）留着。只是往模板的空里填几个字，用 fill_template。
    """
    try:
        full, ext, err = _target(path, {".docx", ".pptx", ".pdf"}, "write_document")
        if err:
            return err
        from .tools_edit import _read_pre_raw
        pre_raw = _read_pre_raw(full)
        warnings_out = []
        resolve = _image_resolver(warnings_out)
        look = _read_template(template, ext) if template.strip() else None
        if ext == ".pdf":
            from . import pdf_web
            new_bytes, summary = pdf_web.build_pdf(content, resolve, css, base_dir=_resolve_path("."))
        else:
            build = {".docx": _w.build_docx, ".pptx": _w.build_pptx}[ext]
            new_bytes, summary = build(content, resolve, look)
        head = {".docx": "已生成 Word", ".pptx": "已生成 PPT", ".pdf": "已生成 PDF"}[ext]
        return _save("write_document", full, ext, pre_raw, new_bytes, head, summary + warnings_out)
    except ImportError as e:
        return _missing_package(e)
    except _w.DocError as e:
        return f"没有生成：{e}"
    except Exception as e:
        return f"生成文档失败: {type(e).__name__}: {e}"


@tool(parse_docstring=True)
def edit_document(path: str, changes: list[dict], track: bool = False) -> str:
    """修改已有的 Word（.docx）或 PPT（.pptx）：替换文字（保留原格式）、插入或删除段落、加删改挪幻灯片。PDF 里的字改不了，用 write_document 重新生成；合并、拆分、旋转 PDF 用 edit_pdf。改之前先 read_file 看清原文和页码。

    Args:
        path: 文件路径（.docx / .pptx）。
        changes: 按顺序执行的改动，每项一个对象。两种都能用：{"op": "replace", "find": 原文, "with": 新文字}（纯文字，不解析 Markdown；原文出现多处时要加 "all": true 才全换）。Word：{"op": "insert_after" 或 "insert_before", "anchor": 目标段落里的一段原文, "content": Markdown}；{"op": "delete", "anchor": 原文}（删含这段原文的段落，多个时加 "all": true）；{"op": "fill_cell", "label": "姓名", "text": 新文字}（表单里写着「姓名」的格子，填它右边那格；"side": "below" 填下面那格）；{"op": "append", "content": Markdown}；{"op": "add_rows", "anchor": 表格某一行里的原文, "rows": [["格", "格"]]}（在那行下面加，样子照那行）；{"op": "delete_row", "anchor": 原文}；{"op": "comment", "anchor": 批在哪几个字上, "text": 批注}；{"op": "comment", "reply_to": 第几条, "text": 回复, "done": true}（回复别人的批注，done 是标成已解决）；{"op": "header" 或 "footer", "text": "第 {page} 页 / 共 {pages} 页", "align": "center"}；{"op": "toc"}（加目录，已经有的按现在的标题重做；可加 "before": 原文、"levels": 3）。PPT（页码从 1 数，前面的增删会改变后面的页码）：{"op": "add_slide", "after": 页码（0 表示放最前）, "content": 一页的 Markdown}；{"op": "set_slide", "slide": 页码, "content": Markdown}（整页重写）；{"op": "delete_slide", "slide": 页码}；{"op": "move_slide", "slide": 页码, "to": 新页码}。
        track: Word 留痕：改动用修订标出来，用户在 Word 里逐条接受或拒绝。审合同、改别人的稿子时用；文档本身开着修订的，不写也留痕。
    """
    try:
        full, ext, err = _target(path, {".docx", ".pptx", ".pdf"}, "edit_document")
        if err:
            return err
        if ext == ".pdf":
            return "PDF 里的字改不了：用 write_document 按新内容重新生成一份（要保留原文就先 read_file 读出来再改）。合并、拆分、抽页、旋转用 edit_pdf。"
        pre_raw, err = _read_existing(full, "edit_document")
        if err:
            return err
        warnings_out = []
        resolve = _image_resolver(warnings_out)
        if ext == ".docx":
            from . import docx_edit
            new_bytes, summary = docx_edit.edit_docx(pre_raw, changes, resolve, bool(track), lambda: bool(state.stop_flag))
        elif track:
            return "没有修改：PPT 没有修订功能，留不了痕。去掉 track 直接改"
        else:
            new_bytes, summary = _w.edit_pptx(pre_raw, changes, resolve)
        head = "已修改 Word" if ext == ".docx" else "已修改 PPT"
        return _save("edit_document", full, ext, pre_raw, new_bytes, head, summary + warnings_out)
    except ImportError as e:
        return _missing_package(e)
    except _w.DocError as e:
        return f"没有修改：{e}"
    except Exception as e:
        return f"修改文档失败: {type(e).__name__}: {e}"
