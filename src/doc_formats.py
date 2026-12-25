"""非纯文本的文档（Notebook / PDF / Excel / Word / PPT）转成可读文本行，给 read_file 用（再走同一套按行分页）。

read_file 只调 `read_document(path, ext)`：返回 (行列表, 提示)。提示非空就直接交给模型（出错、
空文档、老格式该怎么转）；行列表不是 None 就分页显示；两个都是空（None, ""）说明这个扩展名不归这里管。

- Notebook（.ipynb）：每个 cell 的源码和输出，「### Cell N [类型]」和 notebook_edit 的编号一致。
- PDF：pypdf（可选依赖，没装就明确提示）逐页提取文字；扫描件提取不到文字时说明。

- Excel（.xlsx / .xlsm）：openpyxl（可选依赖，没装就明确提示）。每个工作表一张带行号和列字母的表，
  模型能说「B12 那格」；公式格给「计算结果（=公式）」，日期给日期不给序号；合并单元格单独列出。
- Word（.docx）、PPT（.pptx）：本质是装着 XML 的 zip，用标准库 zipfile + ElementTree 解析，不加依赖。
  Word 按原文顺序给段落和表格（标题标 #、列表标 -、图片留 [图片]，修订里删掉的字不算正文），最后列出批注和没处理的修订；
  PPT 按幻灯片顺序，每页标题、文本框、表格、演讲者备注。
- 老格式（.xls / .doc / .ppt）是另一种二进制格式，不自己解析：先转成新格式（doc_upgrade），再按新格式读。
- 防护：解压后的单个 XML 超过上限不读（压缩炸弹）；加密 / 损坏的文件给明确错误。

每个读取函数返回 (行列表, 错误)：成功时错误为空串。
"""
import datetime as _dt
import os
import posixpath
import warnings
import zipfile
from xml.etree import ElementTree as ET

# 单个 XML 部件解压后最多这么大（字节）。正常文档远小于它；超了多半是压缩炸弹
MAX_PART_BYTES = 64 * 1024 * 1024
# Excel 每个工作表最多列这么多行，所有工作表合计最多这么多行（再多用 query_table 查）
MAX_SHEET_ROWS = 5000
MAX_TOTAL_ROWS = 20000
# 文件超过这么大用 openpyxl 的只读模式（快、省内存，但拿不到合并单元格，也不再单独读公式）
XLSX_READ_ONLY_BYTES = 8 * 1024 * 1024

OLD_FORMATS = {".xls": ".xlsx", ".doc": ".docx", ".ppt": ".pptx"}


def read_old_format(path: str, ext: str):
    """老格式：转成新格式再读（doc_upgrade）。内容其实是网页、文本的，交回去当文本读。"""
    import tempfile

    from . import doc_upgrade, state
    from .doc_convert import ConvertError
    try:
        data, new_ext, note = doc_upgrade.upgrade(path, should_stop=lambda: bool(state.stop_flag))
    except doc_upgrade.NotOldFormat:
        return None, ""
    except ConvertError as e:
        return None, (f"这是老格式的 Office 文件（{ext}），没读成：{e}。"
                      f"可以请用户在 Office / WPS 里另存为 {OLD_FORMATS[ext]} 再读。")
    fd, tmp = tempfile.mkstemp(suffix=new_ext)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        lines, err = OFFICE_READERS[new_ext](tmp)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return (None, f"读取失败: {err}") if err else ([f"（{note}）", *lines], "")


# ══════════════════════════════════════
# 公共
# ══════════════════════════════════════

def _cell_text(value) -> str:
    """单元格内容写成一格表格里的文字：竖线转义、换行换成 ↵。"""
    return str(value).replace("|", "\\|").replace("\r\n", "\n").replace("\n", " ↵ ").strip()


def _table_line(cells) -> str:
    return "| " + " | ".join(cells) + " |"


def _open_zip(path: str):
    try:
        return zipfile.ZipFile(path), ""
    except zipfile.BadZipFile:
        return None, "不是有效的 Office 文档（可能已加密、损坏，或其实是老格式改了扩展名）"
    except OSError as e:
        return None, f"打不开文件：{e}"


def _read_part(zf, name: str):
    """读 zip 里的一个 XML 部件并解析；没有这个部件返回 None。超过大小上限抛 ValueError。"""
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_PART_BYTES:
        raise ValueError(f"{name} 解压后有 {info.file_size // (1024 * 1024)} MB，超过上限，不读（可能是压缩炸弹）")
    with zf.open(info) as f:
        data = f.read(MAX_PART_BYTES + 1)
    if len(data) > MAX_PART_BYTES:
        raise ValueError(f"{name} 解压后超过上限，不读")
    return ET.fromstring(data)


def _rels(zf, part: str) -> dict:
    """一个部件的关系表：rId → 目标部件在 zip 里的完整路径。"""
    folder, base = posixpath.split(part)
    root = _read_part(zf, posixpath.join(folder, "_rels", base + ".rels"))
    out = {}
    if root is None:
        return out
    for rel in root:
        target = rel.get("Target", "")
        if rel.get("TargetMode") == "External" or not target:
            continue
        full = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
        out[rel.get("Id")] = (full, rel.get("Type", ""))
    return out


# ══════════════════════════════════════
# Notebook / PDF
# ══════════════════════════════════════

def read_ipynb(full):
    """Jupyter notebook：JSON 解析后把每个 cell 的源码与输出渲染成可读文本行。"""
    import json
    try:
        with open(full, "r", encoding="utf-8") as f:
            nb = json.load(f)
    except Exception as e:
        return None, f"读 notebook 失败: {e}"
    cells = nb.get("cells") if isinstance(nb, dict) else None
    if not isinstance(cells, list):
        return None, "读 notebook 失败: 不是有效的 .ipynb（缺少 cells 数组）"
    lines = []
    for i, cell in enumerate(cells, 1):
        if not isinstance(cell, dict):
            continue
        ctype = cell.get("cell_type", "code")
        lines.append(f"### Cell {i} [{ctype}]")
        src = cell.get("source", "")
        src_text = "".join(src) if isinstance(src, list) else str(src)
        lines.extend(src_text.splitlines() or ["（空）"])
        for out in cell.get("outputs", []) or []:
            if not isinstance(out, dict):
                continue
            text = _ipynb_output_text(out)
            if text:
                lines.append(f"#### 输出 [{out.get('output_type', '')}]")
                lines.extend(text.splitlines())
        lines.append("")
    if not lines:
        return None, "（notebook 没有 cell）"
    return lines, ""


def _ipynb_output_text(out):
    """提取一个 cell 输出的文本：stream / execute_result / display_data / error 都覆盖。"""
    ot = out.get("output_type", "")
    if ot == "stream":
        text = out.get("text", "")
        return "".join(text) if isinstance(text, list) else str(text)
    if ot == "error":
        ename = out.get("ename", "")
        evalue = out.get("evalue", "")
        tb = out.get("traceback", []) or []
        return f"{ename}: {evalue}\n" + "\n".join(str(t) for t in tb)
    data = out.get("data", {}) or {}
    text = data.get("text/plain", "")
    if isinstance(text, list):
        text = "".join(text)
    return str(text) if text else ""


def read_pdf(full):
    """PDF：用 pypdf 逐页提取文字行（可选依赖，没装就明确提示）。"""
    try:
        from pypdf import PdfReader
    except ImportError:
        return None, ("读 PDF 需要 pypdf 库（pip install pypdf），当前环境没装。装好后 read_file "
                      "会自动逐页提取文字；扫描件 / 图片型 PDF 提取不到文字，用 read_image 看页面。")
    try:
        reader = PdfReader(full)
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                return None, f"读 PDF 失败: 文件已加密，无法提取文字 {full}"
        pages = reader.pages
        if not pages:
            return None, "（PDF 没有页面）"
        lines = []
        for i, page in enumerate(pages, 1):
            lines.append(f"### 第 {i} 页")
            try:
                text = (page.extract_text() or "").strip()
            except Exception as e:
                text = ""
                lines.append(f"（本页提取失败: {e}）")
            lines.extend(text.splitlines() if text else ["（本页未提取到文字，可能是扫描件 / 图片型）"])
            lines.append("")
    except Exception as e:
        return None, f"读 PDF 失败: {e}"
    return lines, ""


# ══════════════════════════════════════
# Excel
# ══════════════════════════════════════

def _xlsx_value(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, _dt.datetime):
        if value.time() == _dt.time(0, 0):
            return value.date().isoformat()
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, (_dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        return f"{value:.15g}"              # 0.1 + 0.2 不写成 0.30000000000000004
    return str(value)


def read_xlsx(path: str):
    try:
        import openpyxl
        from openpyxl.utils import get_column_letter

        from .sheet_formulas import to_shown
    except ImportError:
        return None, ("读 Excel 需要 openpyxl 库（pip install openpyxl），当前环境没装。"
                      "装好后 read_file 会把每个工作表列成带行号和列字母的表。")
    read_only = os.path.getsize(path) > XLSX_READ_ONLY_BYTES
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")          # openpyxl 对数据验证、条件格式等的告警，读内容用不着
            values = openpyxl.load_workbook(path, data_only=True, read_only=read_only)
            formulas = None if read_only else openpyxl.load_workbook(path, data_only=False)
    except Exception as e:
        return None, f"读 Excel 失败：{e}（文件可能已加密或损坏）"
    lines, total = [], 0
    try:
        for n, ws in enumerate(values.worksheets, 1):
            fws = formulas[ws.title] if formulas is not None else None
            hidden = "，隐藏" if getattr(ws, "sheet_state", "visible") != "visible" else ""
            rows, width, more, widest = [], 0, 0, 0
            budget = min(MAX_SHEET_ROWS, MAX_TOTAL_ROWS - total)
            for r_idx, row in enumerate(ws.iter_rows(), 1):
                cells = []
                for c_idx, cell in enumerate(row, 1):
                    text = _xlsx_value(getattr(cell, "value", None))
                    if fws is not None:
                        source = fws.cell(row=r_idx, column=c_idx)
                        if source.data_type == "f":             # 「=…」开头的文字不是公式
                            f = to_shown(str(getattr(source.value, "text", source.value)))
                            text = f"{text}（{f}）" if text else f
                    cells.append(_cell_text(text))
                while cells and not cells[-1]:
                    cells.pop()
                if not cells:
                    continue                                 # 整行空着不列，行号照实保留
                widest = max(widest, len(cells))             # 没列出来的行也算，列数才是真的
                if len(rows) >= budget:
                    more += 1
                    continue
                rows.append((r_idx, cells))
                width = max(width, len(cells))
            total += len(rows)
            lines.append(f"### 工作表 {n}「{ws.title}」（{len(rows) + more} 行有内容 × {widest} 列{hidden}）")
            merged = [] if read_only else [str(r) for r in ws.merged_cells.ranges]
            if merged:
                lines.append("合并单元格：" + "、".join(merged[:30]) + (f" 等 {len(merged)} 处" if len(merged) > 30 else ""))
            if not rows and not more:
                lines.append("（空工作表）")
            elif rows:
                lines.append(_table_line(["行"] + [get_column_letter(i) for i in range(1, width + 1)]))
                for r_idx, cells in rows:
                    lines.append(_table_line([str(r_idx)] + cells + [""] * (width - len(cells))))
            if more:
                what = (f"这个工作表还有 {more} 行有内容没列出来" if rows else
                        f"一次最多列 {MAX_TOTAL_ROWS} 行，已被前面的工作表用完：这个工作表的 {more} 行内容一行都没列")
                lines.append(f"（{what}；要筛选、汇总用 query_table）")
            lines.append("")
    finally:
        values.close()
        if formulas is not None:
            formulas.close()
    if read_only:
        lines.insert(0, "（文件较大，按只读方式读取：只给计算结果，不单独列公式和合并单元格）")
    return lines, ""


# ══════════════════════════════════════
# Word
# ══════════════════════════════════════

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _w_heading_level(p, styles) -> int:
    ppr = p.find(f"{_W}pPr")
    if ppr is None:
        return 0
    outline = ppr.find(f"{_W}outlineLvl")
    style = ppr.find(f"{_W}pStyle")
    name = (styles.get(style.get(f"{_W}val"), "") if style is not None else "").lower()
    if name == "title":
        return 1
    for prefix in ("heading ", "标题 "):
        if name.startswith(prefix) and name[len(prefix):].isdigit():
            return min(int(name[len(prefix):]), 6)
    if outline is not None and (outline.get(f"{_W}val") or "").isdigit():
        level = int(outline.get(f"{_W}val")) + 1
        return level if level <= 6 else 0
    return 0


def _w_text(node) -> str:
    """一个段落（或单元格）里的文字：按出现顺序拼 run，跳过修订里删掉的字。"""
    out = []
    for el in node.iter():
        tag = el.tag
        if tag == f"{_W}t":
            out.append(el.text or "")
        elif tag == f"{_W}tab":
            out.append("\t")
        elif tag in (f"{_W}br", f"{_W}cr"):
            out.append("\n")
        elif tag in (f"{_W}drawing", f"{_W}pict"):
            out.append("[图片]")
    return "".join(out)


def _w_block(el, styles, lines) -> None:
    tag = el.tag
    if tag == f"{_W}p":
        text = _w_text(el).strip()
        if not text:
            return
        level = _w_heading_level(el, styles)
        ppr = el.find(f"{_W}pPr")
        if level:
            lines.append("#" * level + " " + text.replace("\n", " "))
        elif ppr is not None and ppr.find(f"{_W}numPr") is not None:
            lines.extend(("- " + text).splitlines())
        else:
            lines.extend(text.splitlines())
    elif tag == f"{_W}tbl":
        rows = []
        for tr in el.findall(f"{_W}tr"):
            cells = [_cell_text(" ".join(_w_text(p).strip() for p in tc.iter(f"{_W}p") if _w_text(p).strip()))
                     for tc in tr.findall(f"{_W}tc")]
            if any(cells):
                rows.append(cells)
        if rows:
            width = max(len(r) for r in rows)
            lines.append("")
            for r in rows:
                lines.append(_table_line(r + [""] * (width - len(r))))
            lines.append("")
    elif tag == f"{_W}sdt":                     # 内容控件：里面照常是段落 / 表格
        content = el.find(f"{_W}sdtContent")
        if content is not None:
            for child in content:
                _w_block(child, styles, lines)


_W14, _W15 = "{http://schemas.microsoft.com/office/word/2010/wordml}", "{http://schemas.microsoft.com/office/word/2012/wordml}"
_MARKS_SHOWN = 200


def _clip(text, size=80) -> str:
    text = " ".join(text.split())
    return text if len(text) <= size else text[:size] + "…"


def _w_comments(zf, doc) -> list:
    """批注：谁、批在哪几个字上、说了什么、有没有回复。编号就是 edit_document 里 reply_to 的那个。"""
    part = _read_part(zf, "word/comments.xml")
    comments = part.findall(f"{_W}comment") if part is not None else []
    if not comments:
        return []
    extra = _read_part(zf, "word/commentsExtended.xml")
    more = {e.get(f"{_W15}paraId"): e for e in extra} if extra is not None else {}
    quoted, open_ids = {}, set()
    for el in doc.iter():
        if el.tag == f"{_W}commentRangeStart":
            open_ids.add(el.get(f"{_W}id"))
        elif el.tag == f"{_W}commentRangeEnd":
            open_ids.discard(el.get(f"{_W}id"))
        elif el.tag == f"{_W}t":
            for i in open_ids:
                quoted[i] = quoted.get(i, "") + (el.text or "")

    def about(comment):
        ids = [p.get(f"{_W14}paraId") for p in comment.iter(f"{_W}p")]
        return ids, next((more[i] for i in ids if i in more), None)

    def said(comment):
        when = (comment.get(f"{_W}date") or "")[:10]
        return (comment.get(f"{_W}author") or "没写名字") + (f"（{when}）" if when else ""), _clip("\n".join(_w_text(p) for p in comment.iter(f"{_W}p")), 1000)
    tops, replies = [], {}
    for c in comments:
        _ids, entry = about(c)
        parent = entry.get(f"{_W15}paraIdParent") if entry is not None else None
        replies.setdefault(parent, []).append(c) if parent else tops.append(c)
    lines = ["", f"### 批注（{len(tops)} 条）"]
    for n, c in enumerate(tops, 1):
        ids, entry = about(c)
        who, text = said(c)
        where = quoted.get(c.get(f"{_W}id"), "")
        lines.append(f"{n}. {who}" + (f"批在「{_clip(where)}」上" if where else "") + f"：{text}" + ("（已解决）" if entry is not None and entry.get(f"{_W15}done") == "1" else ""))
        lines += [f"   - {who} 回复：{text}" for i in ids for who, text in map(said, replies.get(i, []))]
    return lines


def _w_changes(doc) -> list:
    """还没接受或拒绝的修订。正文里读到的是接受以后的样子，删掉的字只在这里看得到。"""
    found, looks = [], 0                                 # [[谁, 哪天, 删了什么, 加了什么, 在哪一段]]
    for p in doc.iter(f"{_W}p"):
        looks += sum(1 for _ in p.iter(f"{_W}rPrChange")) + sum(1 for _ in p.iter(f"{_W}pPrChange"))
        for el in p.iter():
            if el.tag not in (f"{_W}ins", f"{_W}del", f"{_W}moveFrom", f"{_W}moveTo", f"{_W}r"):
                continue
            if el.tag == f"{_W}r":
                if found and found[-1][4] is p and el not in found[-1][5]:            # 中间隔着没动过的字：不是同一处
                    found[-1][4] = None
                continue
            gone = el.tag in (f"{_W}del", f"{_W}moveFrom")
            text = "".join(t.text or "" for t in el.iter(f"{_W}delText" if gone else f"{_W}t"))
            runs = list(el.iter(f"{_W}r"))
            if not runs:                                 # 标在回车或表格行上的
                continue
            who, when = el.get(f"{_W}author") or "没写名字", (el.get(f"{_W}date") or "")[:10]
            last = found[-1] if found else None
            if last and last[4] is p and last[0] == who:
                last[2 if gone else 3] += text
                last[5] += runs
            else:
                found.append([who, when, text if gone else "", "" if gone else text, p, runs])
    found = [f for f in found if f[2] or f[3]]
    if not found and not looks:
        return []
    lines = ["", f"### 修订（{len(found)} 处，还没接受或拒绝；上面的正文是全部接受以后的样子）"]
    for who, when, old, new, _p, _runs in found[:_MARKS_SHOWN]:
        what = f"把「{_clip(old)}」改成「{_clip(new)}」" if old and new else f"删了「{_clip(old)}」" if old else f"加了「{_clip(new)}」"
        lines.append(f"- {who}{f'（{when}）' if when else ''}{what}")
    if len(found) > _MARKS_SHOWN:
        lines.append(f"……一共 {len(found)} 处，只列了前 {_MARKS_SHOWN} 处")
    if looks:
        lines.append(f"- 另有 {looks} 处只改了格式")
    return lines


def read_docx(path: str):
    zf, err = _open_zip(path)
    if zf is None:
        return None, err
    try:
        with zf:
            doc = _read_part(zf, "word/document.xml")
            if doc is None:
                return None, "不是有效的 Word 文档（缺少 word/document.xml）"
            styles = {}
            st = _read_part(zf, "word/styles.xml")
            if st is not None:
                for s in st.iter(f"{_W}style"):
                    name = s.find(f"{_W}name")
                    if name is not None:
                        styles[s.get(f"{_W}styleId")] = name.get(f"{_W}val", "")
            body = doc.find(f"{_W}body")
            lines = []
            for el in (body if body is not None else []):
                _w_block(el, styles, lines)
            lines += _w_comments(zf, doc) + _w_changes(doc)
    except (ValueError, ET.ParseError) as e:
        return None, f"读 Word 失败：{e}"
    return lines or ["（文档里没有文字）"], ""


# ══════════════════════════════════════
# PPT
# ══════════════════════════════════════

_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _a_paragraphs(tx_body) -> list[str]:
    out = []
    for p in tx_body.iter(f"{_A}p"):
        parts = []
        for el in p:
            if el.tag == f"{_A}r" or el.tag == f"{_A}fld":
                t = el.find(f"{_A}t")
                parts.append(t.text or "" if t is not None else "")
            elif el.tag == f"{_A}br":
                parts.append("\n")
        text = "".join(parts).strip()
        if text:
            out.extend(text.splitlines())
    return out


def _p_shapes(tree, lines, notes=False) -> None:
    """按幻灯片里的顺序读形状：文本框、表格、组合（递归）、图片。"""
    for sh in tree:
        tag = sh.tag
        if tag == f"{_P}sp":
            ph = sh.find(f"{_P}nvSpPr/{_P}nvPr/{_P}ph")
            kind = ph.get("type", "") if ph is not None else ""
            if notes and kind not in ("body", ""):
                continue                        # 备注页里的幻灯片缩略图、页码不要
            body = sh.find(f"{_P}txBody")
            if body is None:
                continue
            paras = _a_paragraphs(body)
            if not paras:
                continue
            if kind in ("title", "ctrTitle") and not notes:
                lines.append("## " + " ".join(paras))
            else:
                lines.extend(paras)
        elif tag == f"{_P}graphicFrame":
            tbl = sh.find(f".//{_A}tbl")
            if tbl is None:
                continue
            rows = []
            for tr in tbl.findall(f"{_A}tr"):
                cells = [_cell_text(" ".join(_a_paragraphs(tc))) for tc in tr.findall(f"{_A}tc")]
                if any(cells):
                    rows.append(cells)
            if rows:
                width = max(len(r) for r in rows)
                lines.extend(_table_line(r + [""] * (width - len(r))) for r in rows)
        elif tag == f"{_P}grpSp":
            _p_shapes(sh, lines, notes)
        elif tag == f"{_P}pic" and not notes:
            lines.append("[图片]")


def read_pptx(path: str):
    zf, err = _open_zip(path)
    if zf is None:
        return None, err
    try:
        with zf:
            pres = _read_part(zf, "ppt/presentation.xml")
            if pres is None:
                return None, "不是有效的 PPT 文档（缺少 ppt/presentation.xml）"
            rels = _rels(zf, "ppt/presentation.xml")
            lst = pres.find(f"{_P}sldIdLst")
            slides = [rels.get(s.get(f"{_R}id"), ("", ""))[0] for s in (lst if lst is not None else [])]
            lines = []
            for n, part in enumerate(slides, 1):
                lines.append(f"### 第 {n} 页")
                slide = _read_part(zf, part) if part else None
                tree = slide.find(f"{_P}cSld/{_P}spTree") if slide is not None else None
                before = len(lines)
                if tree is not None:
                    _p_shapes(tree, lines)
                if len(lines) == before:
                    lines.append("（这一页没有文字）")
                for target, kind in _rels(zf, part).values() if part else []:
                    if kind.endswith("/notesSlide"):
                        note = _read_part(zf, target)
                        ntree = note.find(f"{_P}cSld/{_P}spTree") if note is not None else None
                        texts = []
                        if ntree is not None:
                            _p_shapes(ntree, texts, notes=True)
                        if texts:
                            lines.append("备注：" + " ".join(texts))
                lines.append("")
    except (ValueError, ET.ParseError) as e:
        return None, f"读 PPT 失败：{e}"
    return lines or ["（演示文稿里没有幻灯片）"], ""


# Office 文档：读函数返回 (行, 原因)，read_document 给原因加上「读取失败」
OFFICE_READERS = {".xlsx": read_xlsx, ".xlsm": read_xlsx, ".docx": read_docx, ".pptx": read_pptx}
# Notebook / PDF：读函数返回 (行, 完整提示)，提示原样交出去
_OTHER_READERS = {".ipynb": read_ipynb, ".pdf": read_pdf}


def read_document(path: str, ext: str):
    """read_file 的唯一入口：(行列表, 提示)。不归这里管的扩展名返回 (None, "")。"""
    ext = (ext or "").lower()
    if ext in _OTHER_READERS:
        return _OTHER_READERS[ext](path)
    if ext in OFFICE_READERS:
        lines, err = OFFICE_READERS[ext](path)
        return (None, f"读取失败: {err}") if err else (lines, "")
    if ext in OLD_FORMATS:
        return read_old_format(path, ext)
    return None, ""
