"""Jupyter 笔记本（.ipynb）按单元格编辑：notebook_edit。

对标 Claude Code 的 NotebookEdit、Qwen Code / Kilo 的 notebook_edit。以前只能 read_file 读
（渲染成「### Cell N [类型]」），改的话模型得拿 edit_file 去改 JSON 原文——要对齐引号、转义、
source 是按行切的数组，极易改坏。

- 单元格编号和 read_file 一致：从 1 数起。
- 写盘走和 write_file 一样的路：子 Agent 沙箱 → 写前快照 → 确认卡（给人看的是单元格文字的
  diff，不是 JSON）→ `_locked_write`（锁内核对没被外部改过、留撤销记录）→ 作废旧验证结论。
- 尽量保持文件原样：缩进、键的顺序、source 是数组还是字符串、末尾换行都照原来的写回，
  diff 里只有真改了的那几行。
"""
import copy
import json
import os
import re
import uuid

from langchain_core.tools import tool

from .tools_common import _mark_current_dirty, _resolve_path, _subagent_path_rejection

_MODES = ("replace", "insert", "delete")
_TYPES = ("code", "markdown", "raw")


def _source_text(cell) -> str:
    src = cell.get("source", "")
    return "".join(src) if isinstance(src, list) else str(src or "")


def _set_source(cell, text: str, like) -> None:
    """按原来的形式写回 source：原来是按行切的数组（Jupyter 的默认），就还切成数组。"""
    if isinstance(like, str):
        cell["source"] = text
    else:
        cell["source"] = text.splitlines(keepends=True)


def _render(cells) -> str:
    """给确认卡看的文字：和 read_file 的渲染同一种样子（不带输出）。"""
    out = []
    for i, cell in enumerate(cells, 1):
        if not isinstance(cell, dict):
            continue
        out.append(f"### Cell {i} [{cell.get('cell_type', 'code')}]")
        out.append(_source_text(cell) or "（空）")
        out.append("")
    return "\n".join(out)


def _dump(nb, original: str) -> str:
    """照原文件的样子序列化：缩进（Jupyter 默认 1 格）、非 ASCII 原样、末尾换行。键顺序沿用读进来的。"""
    m = re.search(r"\n( +)\"", original)
    indent = len(m.group(1)) if m else 1
    text = json.dumps(nb, indent=indent, ensure_ascii=False)
    return text + ("\n" if original.endswith("\n") else "")


def _wants_ids(nb) -> bool:
    """nbformat 4.5 起每个单元格要有 id：版本够新或已有单元格带 id 时给新单元格也配一个。"""
    if any(isinstance(c, dict) and c.get("id") for c in nb.get("cells", [])):
        return True
    try:
        return int(nb.get("nbformat", 4)) > 4 or int(nb.get("nbformat_minor", 0)) >= 5
    except (TypeError, ValueError):
        return False


def _new_cell(cell_type: str, text: str, nb) -> dict:
    cell = {"cell_type": cell_type, "metadata": {}}
    if _wants_ids(nb):
        used = {c.get("id") for c in nb.get("cells", []) if isinstance(c, dict)}
        cid = uuid.uuid4().hex[:8]
        while cid in used:
            cid = uuid.uuid4().hex[:8]
        cell["id"] = cid
    _set_source(cell, text, [])
    if cell_type == "code":
        cell["execution_count"] = None
        cell["outputs"] = []
    return cell


def _retype(cell, cell_type: str) -> None:
    """换单元格类型：代码格才有输出和执行序号，换成别的就去掉，换成代码格就补上空的。"""
    cell["cell_type"] = cell_type
    if cell_type == "code":
        cell.setdefault("execution_count", None)
        cell.setdefault("outputs", [])
    else:
        cell.pop("execution_count", None)
        cell.pop("outputs", None)


def _edit(nb, cell: int, source: str, mode: str, cell_type: str) -> tuple[str, str]:
    """在 nb（已深拷贝）上改。返回 (给模型的说明, 错误)，错误非空时 nb 不可用。"""
    cells = nb.get("cells")
    if not isinstance(cells, list):
        return "", "不是有效的 .ipynb（缺少 cells 数组）"
    n = len(cells)
    if mode == "insert":
        if not 1 <= cell <= n + 1:
            return "", f"cell 超出范围：插入位置要在 1 到 {n + 1} 之间（{n + 1} 表示加在最后）"
        cells.insert(cell - 1, _new_cell(cell_type or "code", source, nb))
        return f"在第 {cell} 格插入了一个 {cell_type or 'code'} 单元格（原来第 {cell} 格起往后顺延）", ""
    if not 1 <= cell <= n:
        return "", f"cell 超出范围：这个笔记本有 {n} 个单元格（从 1 数起）"
    target = cells[cell - 1]
    if not isinstance(target, dict):
        return "", f"第 {cell} 格不是有效的单元格"
    if mode == "delete":
        del cells[cell - 1]
        return f"删除了第 {cell} 格（{target.get('cell_type', 'code')}），后面的单元格编号前移一位", ""
    notes = []
    if cell_type and cell_type != target.get("cell_type"):
        notes.append(f"类型从 {target.get('cell_type')} 改成 {cell_type}")
        _retype(target, cell_type)
    _set_source(target, source, target.get("source", []))
    if target.get("cell_type") == "code" and (target.get("outputs") or target.get("execution_count")):
        # 源码改了，原来的输出就是旧代码的结果——留着会让人（和模型）以为是新代码跑出来的
        target["outputs"] = []
        target["execution_count"] = None
        notes.append("原来的输出已清空（是旧代码的结果）")
    return f"改了第 {cell} 格" + (f"：{'；'.join(notes)}" if notes else ""), ""


@tool(parse_docstring=True)
def notebook_edit(path: str, cell: int, source: str = "", mode: str = "replace",
                  cell_type: str = "") -> str:
    """按单元格改 Jupyter 笔记本（.ipynb）：替换、插入或删除一个单元格。改 .ipynb 用它，别用 edit_file 改 JSON 原文。单元格编号和 read_file 显示的「### Cell N」一致；插入或删除后编号会变，再改之前重新读。

    Args:
        path: .ipynb 文件路径。
        cell: 单元格编号，从 1 数起。mode=insert 时是新单元格的位置（总数 + 1 表示加在最后）。
        source: 单元格的完整新内容（replace / insert 用）。
        mode: replace（默认，替换这一格的内容）/ insert（插入新的一格）/ delete（删掉这一格）。
        cell_type: code / markdown / raw。insert 时默认 code；replace 时给了就顺便改类型。
    """
    from .tools_check import _auto_check_suffix
    from .tools_edit import _confirm_file_write, _locked_write, _read_pre_raw
    mode = (mode or "replace").strip().lower()
    cell_type = (cell_type or "").strip().lower()
    if mode not in _MODES:
        return f"mode 只能是 {' / '.join(_MODES)}"
    if cell_type and cell_type not in _TYPES:
        return f"cell_type 只能是 {' / '.join(_TYPES)}"
    if mode in ("replace", "insert") and source is None:
        return "replace / insert 需要 source（单元格的完整新内容）"
    try:
        cell = int(cell)
    except (TypeError, ValueError):
        return "cell 要是整数（从 1 数起）"
    try:
        full = _resolve_path(path)
        if not full.lower().endswith(".ipynb"):
            return "notebook_edit 只改 .ipynb 文件；其它文件用 edit_file / write_file"
        reject = _subagent_path_rejection(full, "文件")
        if reject:
            return reject
        if not os.path.isfile(full):
            return f"文件不存在：{full}（新建笔记本用 write_file 写一个最小的 .ipynb JSON）"
        pre_raw = _read_pre_raw(full)
        with open(full, "r", encoding="utf-8") as f:
            original = f.read()
        try:
            nb = json.loads(original)
        except ValueError as e:
            return f"读 notebook 失败：不是合法的 JSON（{e}）"
        if not isinstance(nb, dict):
            return "读 notebook 失败：不是有效的 .ipynb"
        new_nb = copy.deepcopy(nb)
        summary, err = _edit(new_nb, cell, source or "", mode, cell_type)
        if err:
            return f"没改：{err}"
        new_text = _dump(new_nb, original)
        allowed, refusal = _confirm_file_write(full, _render(nb.get("cells") or []),
                                               _render(new_nb.get("cells") or []))
        if not allowed:
            return refusal
        ok, note = _locked_write("notebook_edit", full, pre_raw, new_text, "写入")
        if not ok:
            return note
        _mark_current_dirty(full)
        return f"{summary}：{full}{note}" + _auto_check_suffix(full, original)
    except Exception as e:
        return f"改 notebook 失败: {e}"
