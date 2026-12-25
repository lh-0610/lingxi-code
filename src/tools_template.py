"""fill_template：照模板填 Word / PPT，一份或者表格里一行一份。

怎么填在 doc_template.py，数怎么写成字在 number_text.py；这里管从哪拿数、每份叫什么名、问一次、写盘。
批量只弹一张确认卡（列出全部文件名和第一份的内容），写盘仍是一份一份走 `_locked_write`，每份都能单独撤销。
"""
import os
import re

from langchain_core.tools import tool

from . import doc_template as _t
from . import session as _session
from . import state
from .doc_writers import DocError, render_text
from .paths import logger
from .tools_common import _mark_current_dirty, _find_path, _resolve_path, _subagent_path_rejection

MAX_DOCS = 500
_MADE = {".docx": ".docx", ".dotx": ".docx", ".pptx": ".pptx", ".potx": ".pptx"}
_NUMBER = "序号"                 # 不用给、自己有的字段：第几份 / 第几条明细


@tool(parse_docstring=True)
def fill_template(template: str, output: str = "", values: dict | None = None, data: str = "", where: str = "", group_by: str = "", items: list[dict] | None = None,
                  sheet: str = "", header_row: int = 0, mark: str = "{{}}") -> str:
    """照 Word / PPT 模板填内容，格式不动：一份，或者 Excel / CSV 里一行一份（通知书、合同、工资条、奖状）。模板里写 {{姓名}} 的地方会换成值。先只给 template 调一次，看有哪些字段。模板里还没有 {{…}} 的，先用 edit_document 在副本里把要填的地方换成 {{字段}}。

    Args:
        template: 模板文件（.docx / .dotx / .pptx / .potx），不会被改动。
        output: 生成的文件。批量时在名字里带字段，如 "通知书/{{姓名}}.docx"，每份一个。留空就只列出模板里的字段。
        values: 固定的值 {"字段": 值}，每份都一样。
        data: 一行一份时，数据所在的 Excel / CSV。列名和字段名一样的自动对上，按表格里显示的样子填（日期、千分号、小数位）。
        where: 只要哪些行，SQL 条件，如 "状态 = '在职'"。
        group_by: 好几行合成一份时按哪一列合，如 "订单号"；这几行填进模板里 {{*品名}} 所在的表格行，有几条重复几行。output 里不带字段时，全部行填进一份。
        items: 只做一份、又没有数据文件时，直接给明细 [{"品名": ..., "数量": ...}]。
        sheet: 数据在哪个工作表，只有一个时不用给。
        header_row: 表头在第几行，0 是自动找。
        mark: 模板用别的符号标字段时写在这里，如 "【】"。字段后面可以带格式：{{金额|#,##0.00}}、{{日期|yyyy年m月d日}}、{{金额|大写}}。{{序号}} 不用给，自动编号。
    """
    try:
        return _fill(template, output, values or {}, data, where, group_by, items or [], sheet, header_row, mark)
    except ImportError as e:
        return f"没有生成：缺少需要的库（{e}）"
    except DocError as e:
        return f"没有生成：{e}"
    except Exception as e:
        logger.warning("填模板出错", exc_info=True)
        return f"没有生成：{type(e).__name__}: {e}"


def _fill(template, output, values, data, where, group_by, items, sheet, header_row, mark):
    source, book = _open_template(template, mark)
    fields = book.names()
    if not output.strip():
        return _describe(source, book, fields)
    if not fields:
        raise DocError(_no_fields(book))
    if data and items:
        raise DocError("data 和 items 只能给一个")
    names = _t._finder(mark)
    ext = os.path.splitext(output)[1].lower()
    if ext != _MADE[book.ext]:
        raise DocError(f"模板是 {book.ext}，output 要写成 {_MADE[book.ext]}，收到 {ext or '没有扩展名'}")
    named = [m["name"].strip() for m in names.finditer(output)]

    notes, heads = [], []
    if data:
        heads, rows, notes = _rows(data, sheet, where, header_row)
        if not rows:
            raise DocError(f"{data} 里没有符合条件的行")
        starred = any(star for _name, star in fields)
        if starred and named and not group_by:
            raise DocError("模板里有明细（带 * 的字段），要说好几行按哪一列合成一份：加上 group_by；全部填进一份就把 output 写成固定的名字")
        docs = _group(rows, group_by, heads, bool(named) or not starred, {n for n, star in fields if not star} | set(named), notes)
    elif where or group_by:
        raise DocError("where、group_by 要和 data 一起用")
    else:
        docs = [({}, items)]
    if len(docs) > MAX_DOCS:
        raise DocError(f"一共 {len(docs)} 份，一次最多 {MAX_DOCS} 份，用 where 分几次做")
    a, b = mark[:len(mark) // 2], mark[len(mark) // 2:]
    if not named and (a in output or b in output):
        raise DocError(f"output 里的字段没写对：{output}。字段两边都要写全，如 {a}{(heads or ['姓名'])[0]}{b}{ext}")
    if len(docs) > 1 and not named:
        raise DocError(f"一共 {len(docs)} 份，output 的名字里要带上字段才能分开，如 \"{os.path.splitext(output)[0]}_{mark[:len(mark) // 2]}{(heads or ['姓名'])[0]}{mark[len(mark) // 2:]}{ext}\"")
    docs = [_with_numbers(first, rest, n, len(docs), values) for n, (first, rest) in enumerate(docs, 1)]
    _check_fields(fields, named, docs, heads, values)
    paths = _paths(output, names, docs, source)
    filled, blanks = [], {}
    for (first, rest), full in zip(docs, paths):
        if state.stop_flag:
            raise DocError("已停止：用户停止了，一份都没写")
        for name, star in fields:
            for row in rest if star else [first]:
                if _t.text_of(row.get(name)).strip() == "":
                    blanks.setdefault(name, []).append(os.path.basename(full))
        filled.append((full, book.fill(first, rest)))
    if blanks:
        notes.append("有空着的：" + "；".join(f"{name} {len(where_)} 处（{'、'.join(list(dict.fromkeys(where_))[:3])}{'…' if len(set(where_)) > 3 else ''}）" for name, where_ in blanks.items()))
    if unused := [k for k in values if k not in {n for n, _s in fields} | set(named)]:
        notes.append(f"values 里的 {'、'.join(map(str, unused))} 模板里没有，没用上")
    return _write(filled, _MADE[book.ext], notes)


# ── 模板 ──────────────────────────────────────────────

def _open_template(path, mark):
    full = _find_path(path)
    if reject := _subagent_path_rejection(full, "文件"):
        raise DocError(reject)
    ext = os.path.splitext(full)[1].lower()
    if ext in (".doc", ".dot", ".ppt", ".pot"):
        raise DocError(f"模板是老格式 {ext}，请用户在 Office 里另存为 .docx / .pptx 再用")
    if ext not in _MADE:
        raise DocError(f"模板只能是 {' / '.join(_MADE)}，收到 {ext or '没有扩展名'}")
    if not os.path.isfile(full):
        raise DocError(f"模板不存在：{full}")
    with open(full, "rb") as f:
        return full, _t.Template(f.read(), ext, mark)


def _describe(source, book, fields) -> str:
    if not fields:
        return f"{source}：{_no_fields(book)}"
    plain, stars = ([(name, n) for (name, star), n in fields.items() if star == want] for want in (False, True))
    lines = [f"{source} 里要填的："]
    if plain:
        lines.append("- 字段：" + "、".join(f"{name}" + (f"（{n} 处）" if n > 1 else "") for name, n in plain))
    if stars:
        lines.append("- 明细（所在的行有几条重复几行）：" + "、".join(name for name, _n in stars))
    return "\n".join(lines)


def _no_fields(book) -> str:
    """没找到 {{…}}：看看是不是用别的符号标的。"""
    text = "\n".join("".join(t.text or "" for t in _t._texts(p)) for tree in book.every for p in _t._paragraphs(tree))
    other = {mark: list(dict.fromkeys(found)) for mark, pattern in (("{{}}", r"\{\{([^{}\n]{1,20})\}\}"), ("【】", r"【([^【】\n]{1,20})】"), ("《》", r"《([^《》\n]{1,20})》"), ("[]", r"\[([^\[\]\n]{1,20})\]"), ("<>", r"<([^<>\n]{1,20})>"))
             if (found := re.findall(pattern, text))}
    if other:
        return ("没找到按这个符号标的字段。文里有：" + "；".join(f"{mark[:len(mark) // 2]}{'、'.join(found[:6])}{mark[len(mark) // 2:]}" for mark, found in other.items())
                + f"。如果这些就是要填的地方，加上 mark=\"{next(iter(other))}\"")
    blank = len(re.findall(r"_{3,}|＿{2,}|…{3,}", text))
    return "模板里没有 {{字段}}" + (f"，有 {blank} 处下划线空格" if blank else "") + "。先复制一份，用 edit_document 把要填的地方换成 {{字段名}}（表格里的空格子用 fill_cell），再填"


# ── 数据 ──────────────────────────────────────────────

def _rows(path, sheet, where, header_row):
    from . import table_load, table_query
    from .tools_table import table_file
    try:
        return table_query.pick([table_file(path)], sheet, where, max(0, int(header_row)), lambda: bool(state.stop_flag))
    except table_load.TableError as e:
        raise DocError(str(e)) from None


def _group(rows, group_by, heads, separate, used, notes) -> list:
    """[(这一份的字段, 明细)]。used：整份的字段（不是明细）用到哪些列。"""
    if not separate and not group_by:
        return [(rows[0] if len(rows) == 1 else {}, rows)]
    if not group_by:
        return [(row, []) for row in rows]
    if group_by not in heads:
        raise DocError(f"没有「{group_by}」这一列。有：{'、'.join(heads)}")
    groups, differ = {}, set()
    for row in rows:
        groups.setdefault(_t.text_of(row[group_by]), []).append(row)
    for group in groups.values():
        differ.update(h for h in heads if len({_t.text_of(r[h]) for r in group}) > 1)
    notes.append(f"按「{group_by}」合成 {len(groups)} 份")
    if clash := [h for h in heads if h in differ & used]:
        notes.append(f"同一份里的几行「{'」「'.join(clash)}」写得不一样，用的是第一行的")
    return [(group[0], group) for group in groups.values()]


def _with_numbers(first, rest, n, total, values):
    number = str(n).zfill(len(str(total)))
    whole = {_NUMBER: number, **first, **values}
    return whole, [{_NUMBER: str(i), **values, **row} for i, row in enumerate(rest, 1)]


def _check_fields(fields, named, docs, heads, values):
    first, rest = docs[0]
    known = {False: set(first), True: set().union(*(row.keys() for _f, items in docs for row in items))}
    lost = list(dict.fromkeys(name for name, star in [*fields, *((n, False) for n in named)] if name not in known[star]))
    if any(star for _n, star in fields) and not any(items for _f, items in docs):
        raise DocError("模板里有明细（带 * 的字段）：" + "、".join(n for n, star in fields if star) + "。用 items 直接给，或者用 data 给一张表")
    if lost:
        have = [*heads, *(k for k in values if k not in heads)]
        raise DocError(f"这些字段没有值：{'、'.join(lost)}。" + (f"现有的：{'、'.join(map(str, have))}。" if have else "") + "名字对不上的，在 values 里给，或者改模板 / 表头")


# ── 写 ────────────────────────────────────────────────

def _paths(output, names, docs, source) -> list:
    out, seen = [], {}
    for first, _rest in docs:
        def put(m, first=first):
            text = _t.file_name(_t.text_of(first.get(m["name"].strip()), (m["fmt"] or "").strip()))
            if not text:
                raise DocError(f"文件名里的「{m['name'].strip()}」有空着的，换一个字段，或者加上 {_NUMBER}")
            return text
        full = _resolve_path(names.sub(put, output))
        key = os.path.normcase(os.path.realpath(full))
        if key == os.path.normcase(os.path.realpath(source)):
            raise DocError("output 就是模板自己，会把模板盖掉，换个名字")
        seen.setdefault(key, []).append(os.path.basename(full))
        out.append(full)
    if same := [v[0] for v in seen.values() if len(v) > 1]:
        raise DocError(f"有重名的：{'、'.join(same[:8])}。在 output 里再加一个字段，或者加上 {_NUMBER}")
    return out


def _write(filled, ext, notes) -> str:
    from .tools_edit import _confirm_file_write, _confirm_many_writes, _locked_write, _read_pre_raw
    before = {full: _read_pre_raw(full) for full, _new in filled}
    kind = {".docx": "Word", ".pptx": "PPT"}[ext]
    over = [os.path.basename(full) for full in before if before[full] is not None]
    if len(filled) == 1:
        full, new = filled[0]
        old = before[full]
        allowed, refusal = _confirm_file_write(full, render_text(old, ext) if isinstance(old, bytes) else "", render_text(new, ext))
    else:
        preview = "\n".join([f"照模板生成 {len(filled)} 份 {kind}" + (f"，其中 {len(over)} 份会盖掉已有的：{'、'.join(over[:20])}" if over else ""), *notes, "",
                             *(f"+ {full}" for full, _new in filled), "", f"第一份（{os.path.basename(filled[0][0])}）的内容：", *(f"+ {line}" for line in render_text(filled[0][1], ext).splitlines())])
        allowed, refusal = _confirm_many_writes([full for full, _new in filled], preview, f"({len(filled)} 份 {kind})")
    if not allowed:
        return refusal
    done, tail = [], ""
    for full, new in filled:
        if state.stop_flag:
            tail = f"\n⚠️ 用户停止了，只写了前 {len(done)} 份"
            break
        os.makedirs(os.path.dirname(os.path.abspath(full)), exist_ok=True)
        ok, note = _locked_write("fill_template", full, before[full], None, "写入", new_bytes=new)
        if not ok:
            tail = f"\n⚠️ 写到第 {len(done) + 1} 份停下了，前面的已经写好：{note}"
            break
        _mark_current_dirty(full)
        done.append((full, note))
    if len(done) > 1:                                    # 一个模板出来的：看过其中一份就算看过（verification.note_full_read）
        _session.get_verification().setdefault("batches", []).append([os.path.realpath(full) for full, _note in done])
    said = "".join(f"\n- {line}" for line in notes)
    if len(filled) == 1:
        return f"已生成 {kind}：{done[0][0]}{said}{done[0][1]}" if done else f"没有生成{tail}"
    shown = [os.path.basename(full) for full, _note in done]
    where = os.path.commonpath([os.path.dirname(full) for full, _n in done]) if done else ""
    return f"已生成 {len(done)} 份 {kind}，在 {where}：{'、'.join(shown[:20])}{'……' if len(shown) > 20 else ''}{said}{tail}"
