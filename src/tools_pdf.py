"""edit_pdf：合并、抽页、删页、调顺序、旋转、拆分 PDF，Word / PPT / Excel / 图片也能拼进来。怎么拼在 pdf_edit.py。"""
import os

from langchain_core.tools import tool

from . import pdf_edit as _p
from . import state
from .doc_formats import OLD_FORMATS
from .paths import logger
from .tools_common import _mark_current_dirty, _find_path, _resolve_path, _subagent_path_rejection

MAX_FILES = 200


@tool(parse_docstring=True)
def edit_pdf(output: str, parts: list[dict], split: str | int = "") -> str:
    """拼 PDF：合并、抽页、删页、调顺序、旋转、拆分；Word / PPT / Excel / 图片也能直接拼进来，只给一个就是转成 PDF。只动页，页里的文字改不了。

    Args:
        output: 写成哪个 .pdf，可以就是原来那个。拆成好几个时名字里写 {n}，如 "拆分/第{n}份.pdf"。
        parts: 按顺序要哪些页，每项 {"file": "a.pdf", "pages": "1-3,8,10-", "rotate": 90}。pages 留空是全部，10- 是到最后，5-1 是倒过来；rotate 是顺时针转 90 / 180 / 270，不转就不写。合并就写好几项；删页就写留下的；只转其中几页就分成几项写。
        split: 拆成好几个：每份几页（如 1、10），或者 "part"（parts 里每项一份）。不拆不用给。
    """
    try:
        return _edit(output, parts, split)
    except ImportError as e:
        return f"没有生成：没装 {getattr(e, 'name', '') or 'pypdf'}，拼不了 PDF：pip install pypdf"
    except _p.PdfEditError as e:
        return f"没有生成：{e}"
    except Exception as e:
        logger.warning("拼 PDF 出错", exc_info=True)
        return f"没有生成：{type(e).__name__}: {e}"


def _edit(output, parts, split) -> str:
    if not isinstance(parts, list) or not parts or not all(isinstance(p, dict) and str(p.get("file") or "").strip() for p in parts):
        raise _p.PdfEditError('parts 要写成 [{"file": "a.pdf", "pages": "1-3"}, …]')
    if os.path.splitext(output)[1].lower() != ".pdf":
        raise _p.PdfEditError(f"output 要写成 .pdf 文件，收到 {output or '空的'}")
    asked = str(split if split is not None else "").strip() not in ("", "0")
    if asked != ("{n}" in output):
        raise _p.PdfEditError("拆成好几个时，output 的名字里要有 {n}，如 \"第{n}份.pdf\"" if asked else "output 里有 {n}，可是没说怎么拆（split）")
    notes, loaded, ready = [], {}, []
    for one in parts:
        full = _find_path(str(one["file"]).strip())
        if full not in loaded:
            loaded[full] = _load(full, notes)
        name, data, total = loaded[full]
        ready.append(_p.Part(name, data, _p.page_list(one.get("pages"), total), _angle(one.get("rotate"))))
    groups = _p.split(ready, split) if asked else [ready]
    if len(groups) > MAX_FILES:
        raise _p.PdfEditError(f"要拆成 {len(groups)} 个，一次最多 {MAX_FILES} 个")
    for full, (name, _data, total) in loaded.items():        # 只拿了一部分的说出来：「2 页，甲的第 1 页、乙的第 1 页」看着像是合并全了
        used = {n for part, one in zip(ready, parts) if _find_path(str(one["file"]).strip()) == full for n in part.pages}
        if rest := [n for n in range(1, total + 1) if n not in used]:
            notes.append(f"{name} 一共 {total} 页，第 {_p.short(rest)} 页没有用上")
    wide = len(str(len(groups)))
    made = []
    for n, group in enumerate(groups, 1):
        if state.stop_flag:
            raise _p.PdfEditError("已停止：用户停止了，没有写")
        made.append((_resolve_path(output.replace("{n}", str(n).zfill(wide))), _p.build(group), group))
    return _write(made, notes)


def _angle(value) -> int:
    if value in (None, "", 0):
        return 0
    try:
        angle = int(value)
    except (TypeError, ValueError):
        angle = 1
    if angle % 90:
        raise _p.PdfEditError(f"rotate 只能是 90、180、270（顺时针），收到 {value!r}")
    return angle % 360


def _load(full, notes) -> tuple:
    """(名字, PDF 内容, 几页)。不是 PDF 的先转。"""
    from .doc_convert import PROGRAM_OF, ConvertError, convert
    name, ext = os.path.basename(full), os.path.splitext(full)[1].lower()
    if reject := _subagent_path_rejection(full, "文件"):
        raise _p.PdfEditError(reject)
    if not os.path.isfile(full):
        raise _p.PdfEditError(f"文件不存在：{full}")
    if os.path.getsize(full) > _p.MAX_BYTES:
        raise _p.PdfEditError(f"{name} 太大了，最多 {_p.MAX_BYTES // 1024 ** 2} MB")
    if ext in PROGRAM_OF or ext in OLD_FORMATS:
        try:
            got = convert(full, lambda: bool(state.stop_flag))
        except ConvertError as e:
            raise _p.PdfEditError(f"{name} 转不成 PDF：{e}") from None
        if not got.pdf:
            raise _p.PdfEditError(f"{name} 转不成 PDF：{'；'.join(got.notes) or '没有内容'}")
        notes.append(f"{name} {got.layout_note()}" + (f"，去掉了 {got.removed} 处指向外面的引用（链接的图片之类）" if got.removed else ""))
        with open(got.pdf, "rb") as f:
            data = f.read()
    else:
        with open(full, "rb") as f:
            data = f.read()
        if ext in _p.IMAGES:
            data = _p.from_image(name, data)
        elif ext != ".pdf":
            raise _p.PdfEditError(f"{name} 拼不进来，只认 PDF、Word、PPT、Excel 和图片")
        elif _p.signed(name, data):
            notes.append(f"{name} 有电子签名，拼过以后签名就失效了")
    return name, data, _p.count(name, data)


def _plan(group) -> list:
    """每一段从哪来，给人看。旋转在文字对比里看不出来，全靠这几行。"""
    out, at = [], 1
    for p in group:
        end = at + len(p.pages) - 1
        out.append(f"第 {at}{f'–{end}' if end > at else ''} 页：{p.name} 的第 {_p.short(p.pages)} 页" + (f"，顺时针转 {p.rotate}°" if p.rotate else ""))
        at = end + 1
    return out


def _write(made, notes) -> str:
    from .doc_writers import render_text
    from .tools_edit import _confirm_file_write, _confirm_many_writes, _locked_write, _read_pre_raw
    before = {full: _read_pre_raw(full) for full, _new, _group in made}
    if len(made) == 1:
        full, new, group = made[0]
        plan = _plan(group)
        old = before[full]
        said = "".join(f"（{line}）\n" for line in [*plan, *notes])
        allowed, refusal = _confirm_file_write(full, render_text(old, ".pdf") if isinstance(old, bytes) else "", said + render_text(new, ".pdf"))
    else:
        over = [os.path.basename(full) for full in before if before[full] is not None]
        plan = [f"{os.path.basename(full)}：" + "；".join(_plan(group)) for full, _new, group in made]
        preview = "\n".join([f"拆成 {len(made)} 个 PDF" + (f"，其中 {len(over)} 个会盖掉已有的：{'、'.join(over[:20])}" if over else ""), *notes, "", *(f"+ {line}" for line in plan)])
        allowed, refusal = _confirm_many_writes([full for full, _n, _g in made], preview, f"({len(made)} 个 PDF)")
    if not allowed:
        return refusal
    done, tail = [], ""
    for full, new, _group in made:
        if state.stop_flag:
            tail = f"\n⚠️ 用户停止了，只写了前 {len(done)} 个"
            break
        os.makedirs(os.path.dirname(os.path.abspath(full)), exist_ok=True)
        ok, note = _locked_write("edit_pdf", full, before[full], None, "写入", new_bytes=new)
        if not ok:
            tail = f"\n⚠️ 写到第 {len(done) + 1} 个停下了，前面的已经写好：{note}"
            break
        _mark_current_dirty(full)
        done.append(note)
    if not done:
        return f"没有生成{tail}"
    lines = "".join(f"\n- {line}" for line in [*plan[:30], *([f"……一共 {len(plan)} 个"] if len(plan) > 30 else []), *notes])
    if len(made) == 1:
        return f"已生成 PDF：{made[0][0]}（{sum(len(p.pages) for p in made[0][2])} 页）{lines}{done[0]}"
    return f"已生成 {len(done)} 个 PDF，在 {os.path.dirname(made[0][0])}{lines}{tail}"
