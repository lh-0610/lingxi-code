import os
import sys
import time
import re
import contextlib
import difflib
import shutil
import subprocess
from langchain_core.tools import tool

from . import state
from . import session as _session
from . import file_history as _file_history
from .verification import mark_tests as _v_mark_tests
from .paths import logger
from . import background as _bg
from .background import _decode_chunk, _kill_proc_tree
from .tools_common import (  # 共享底座（拆包：路径/项目根/子 Agent 沙箱/验证标记/shell cwd/搜索常量）
    _project_cwd, _resolve_path, _subagent_path_rejection, _subagent_command_rejection,
    _mark_current_dirty, _mark_current_check, _shell_cwd, _parse_cd, _norm_vpath,
)
from .limits import (
    BG_TOOL_OUTPUT_CHARS,
    READ_FILE_DEFAULT_LIMIT,
    READ_FILE_MAX_CHARS,
    RUN_COMMAND_MAX_OUTPUT_CHARS,
    RUN_COMMAND_TIMEOUT_S,
    SEARCH_FILES_CONTEXT_MAX_HITS as _SEARCH_CONTEXT_MAX_HITS,
    SEARCH_FILES_MAX_CHARS,
    SEARCH_FILES_MAX_RESULTS,
    SEARCH_LINE_MAX_CHARS,
    SEARCH_IN_FILE_DEFAULT_LIMIT,
    SEARCH_IN_FILE_MAX_LIMIT,
)


_READ_MANY_MAX_FILES = 8
_READ_MANY_MAX_CHARS = 60_000   # 一次批量读的总字数上限（约 1.8 万 token 的代码）


@tool(parse_docstring=True)
def read_file(path: str, offset: int = 1, limit: int = READ_FILE_DEFAULT_LIMIT) -> str:
    """读一个文件，按行返回（带行号，方便 edit_file 定位）。PDF 自动逐页提取文字，.ipynb 渲染 cell 源码和输出，Excel 每个工作表列成带行号和列字母的表（公式格给结果和公式），Word / PPT 读出正文、表格和备注；图片用 read_image。
    大文件先用 search_files / code_map 找到行号再读那一段；看好几个文件用 read_files 一次读完。

    Args:
        path: 文件路径（绝对或相对项目根）。
        offset: 起始行号，从 1 开始。
        limit: 最多读多少行，默认 2000；一次最多返回约 3 万字，没读完会提示用 offset 接着读。
    """
    return _read_one(path, offset, limit)


@tool(parse_docstring=True)
def read_files(paths: list[str], offset: int = 1, limit: int = READ_FILE_DEFAULT_LIMIT) -> str:
    """一次读多个文件（最多 8 个），格式同 read_file，每个文件一段、以 `### 路径` 开头。已经知道要看哪几个文件时用它，别一轮读一个。总字数超过 6 万时，剩下的只列出不读。

    Args:
        paths: 文件路径列表。
        offset: 每个文件的起始行号，从 1 开始。
        limit: 每个文件最多读多少行，默认 2000。
    """
    return _read_many(paths, offset, limit)


def _read_many(paths, offset, limit):
    """批量读：每个文件一段，带 `### 路径` 标题。总字数到上限后，剩下的只报没读，不悄悄丢。"""
    wanted = list(dict.fromkeys(str(p) for p in paths if str(p).strip()))
    extra = wanted[_READ_MANY_MAX_FILES:]
    parts, used = [], 0
    for p in wanted[:_READ_MANY_MAX_FILES]:
        if used >= _READ_MANY_MAX_CHARS:
            parts.append(f"### {p}\n（这次批量读取已满 {_READ_MANY_MAX_CHARS} 字，这个文件没读：单独读，或缩小 limit）")
            continue
        # 每个文件都按剩下的预算截：以前只在读之前查总量，第一个文件再大也整个读进来
        body = _read_one(p, offset, limit, max_chars=min(READ_FILE_MAX_CHARS, _READ_MANY_MAX_CHARS - used))
        parts.append(f"### {p}\n{body}")
        used += len(body)
    if extra:
        parts.append(f"（一次最多读 {_READ_MANY_MAX_FILES} 个文件，没读：{'、'.join(extra)}）")
    return "\n\n".join(parts)


def _read_one(path, offset, limit, max_chars=READ_FILE_MAX_CHARS):
    try:
        full = _resolve_path(path)
        reject = _subagent_path_rejection(full, "文件")
        if reject:
            return reject
        ext = os.path.splitext(full)[1].lower()
        # 结构化非文本：notebook / PDF 先转成可读文本，再走同一套按行分页
        if ext == ".ipynb":
            return _read_ipynb(full, offset, limit, max_chars)
        if ext == ".pdf":
            return _read_pdf(full, offset, limit, max_chars)
        from . import doc_formats as _docs
        if ext in _docs.READERS:
            lines, err = _docs.READERS[ext](full)
            if err:
                return f"读取失败: {err}"
            return _paginate_lines(lines, offset, limit, max_chars)
        if ext in _docs.OLD_FORMATS:
            return _docs.old_format_note(ext)
        if ext in _IMAGE_EXTS:
            return (f"这是图片文件（{ext}），read_file 只读文本。"
                    f'用 read_image(path="{path}") 让视觉模型识别成文字。')
        # 二进制嗅探：前 8KB 里有 NUL 就当二进制，给清晰说明，而不是 utf-8 硬解出乱码 / 抛 codec 错
        with open(full, "rb") as f:
            head = f.read(8192)
        if b"\x00" in head:
            return _binary_note(ext)
        with open(full, "r", encoding="utf-8") as f:
            window = _read_window(f, offset, limit, max_chars)
    except Exception as e:
        return f"读取失败: {e}"
    return _paginate_lines(window, offset, limit, max_chars)


_COUNT_CHUNK_CHARS = 1 << 18


class _LineWindow:
    """文件里要显示的那一段行 + 总行数，冒充一个完整的行列表交给 _paginate_lines（它只按下标取
    [start, end) 那几行、再问一次 len）。"""

    def __init__(self, lines, start, total):
        self._lines, self._start, self._total = lines, start, total

    def __len__(self):
        return self._total

    def __getitem__(self, i):
        return self._lines[i - self._start]


def _read_window(f, offset, limit, max_chars):
    """按需读：只把 offset 起最多 limit 行、约 max_chars 字留在内存里，后面的只数行数不存。

    以前 readlines() 整个文件读进来再切——只要前 50 行也得把几百 MB 的日志全装进内存
    （backlog：read_file 大文件全量 readlines）。行数照旧要报（「共 N 行，还有 M 行未读」），
    剩下的按 25.6 万字一块数换行（文本模式已把 \r\n / \r 统一成 \n，和 readlines 分行一致）。
    收的行宁多勿少：按去掉行尾空白后的长度累计（_paginate_lines 每行还要加行号前缀，只会更早停）。"""
    start = max(1, offset) - 1
    want = max(1, limit)
    lines, size, n = [], 0, 0
    for line in f:
        over = False
        if n >= start:
            # 超过字数后再多收一行：_paginate_lines 先取下一行、算长度，才决定在哪截
            over = size > max_chars
            lines.append(line)
            size += len(line.rstrip())
        n += 1
        if n > start and (len(lines) >= want or over):
            break
    rest_lines, last = 0, ""
    while True:
        chunk = f.read(_COUNT_CHUNK_CHARS)
        if not chunk:
            break
        rest_lines += chunk.count("\n")
        last = chunk[-1]
    if last and last != "\n":
        rest_lines += 1                 # 最后一行没有换行符也算一行（readlines 也是）
    return _LineWindow(lines, start, n + rest_lines)


def _paginate_lines(all_lines, offset, limit, max_chars):
    """把若干行文本按 offset/limit/字数上限渲染成 `cat -n` 样式（read_file 与 pdf/ipynb 共用）。"""
    total = len(all_lines)
    if total == 0:
        return "（空文件）"

    # 1-indexed offset，做边界保护
    if offset < 1:
        offset = 1
    if offset > total:
        return f"[文件共 {total} 行，offset={offset} 超出范围]"
    if limit < 1:
        limit = 1

    start = offset - 1
    end = min(start + limit, total)

    # 行号宽度按总行数算（5 位足够 99999 行）
    width = max(4, len(str(end)))
    out, size, cut_by_size = [], 0, False
    for i in range(start, end):
        row = f"{(i + 1):>{width}}: {all_lines[i].rstrip()}"
        if out and size + len(row) + 1 > max_chars:
            end, cut_by_size = i, True       # 字数到顶：按行截，至少给一行
            break
        out.append(row)
        size += len(row) + 1
    rendered = "\n".join(out)

    if end >= total and offset == 1:
        footer = f"\n[完整文件，共 {total} 行]"
    elif end >= total:
        footer = f"\n[显示第 {offset}-{end} 行 / 共 {total} 行（已读到末尾）]"
    else:
        remaining = total - end
        why = f"（一次最多读约 {max_chars} 字）" if cut_by_size else ""
        footer = (
            f"\n[显示第 {offset}-{end} 行 / 共 {total} 行{why}，"
            f"还有 {remaining} 行未读——继续读用 offset={end + 1}]"
        )
    return rendered + footer


_BINARY_KINDS = {
    ".xlsx": "Excel 工作簿", ".xls": "Excel 工作簿", ".xlsm": "Excel 工作簿",
    ".docx": "Word 文档", ".doc": "Word 文档", ".pptx": "PPT 演示文稿", ".ppt": "PPT 演示文稿",
    ".zip": "压缩包", ".gz": "压缩包", ".tar": "压缩包", ".7z": "压缩包", ".rar": "压缩包",
    ".exe": "可执行文件", ".dll": "动态库", ".so": "动态库", ".dylib": "动态库",
    ".pyc": "Python 字节码", ".class": "Java 字节码", ".o": "目标文件",
    ".db": "数据库", ".sqlite": "数据库", ".sqlite3": "数据库",
    ".mp3": "音频", ".wav": "音频", ".mp4": "视频", ".mov": "视频", ".avi": "视频",
}


def _binary_note(ext):
    kind = _BINARY_KINDS.get(ext, "二进制文件")
    return (f"这是{kind}（{ext or '无扩展名'}），read_file 只读文本，不硬解二进制（避免乱码）。"
            "图片用 read_image；PDF / notebook / Excel（.xlsx）/ Word（.docx）/ PPT（.pptx）用 read_file 会自动提取内容；"
            "其它二进制（压缩包 / 可执行文件 / 音视频等）请用对应工具或 run_command 处理。")


def _read_ipynb(full, offset, limit, max_chars):
    """Jupyter notebook：JSON 解析后把每个 cell 的源码与输出渲染成可读文本，再按行分页。"""
    import json
    try:
        with open(full, "r", encoding="utf-8") as f:
            nb = json.load(f)
    except Exception as e:
        return f"读 notebook 失败: {e}"
    cells = nb.get("cells") if isinstance(nb, dict) else None
    if not isinstance(cells, list):
        return "读 notebook 失败: 不是有效的 .ipynb（缺少 cells 数组）"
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
        return "（notebook 没有 cell）"
    return _paginate_lines(lines, offset, limit, max_chars)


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


def _read_pdf(full, offset, limit, max_chars):
    """PDF：用 pypdf 逐页提取文字（可选依赖，没装就明确提示），再按行分页。"""
    try:
        from pypdf import PdfReader
    except ImportError:
        return ("读 PDF 需要 pypdf 库（pip install pypdf），当前环境没装。装好后 read_file "
                "会自动逐页提取文字；扫描件 / 图片型 PDF 提取不到文字，需逐页截图用 read_image。")
    try:
        reader = PdfReader(full)
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                return f"读 PDF 失败: 文件已加密，无法提取文字 {full}"
        pages = reader.pages
        if not pages:
            return "（PDF 没有页面）"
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
        return f"读 PDF 失败: {e}"
    return _paginate_lines(lines, offset, limit, max_chars)


def _no_ui_refusal(what: str) -> str:
    """没有确认界面、又不是子 Agent 时：默认拒绝，返回给模型的说明；显式打开了
    state.headless_auto_approve（测试这类明确的无界面环境）才放行，返回空串。

    以前 ui_ref 为 None 就直接放行——哪条路径意外没挂上界面，就等于什么都不问。"""
    if getattr(state, "headless_auto_approve", False):
        return ""
    return (f"已拒绝：现在没有确认界面，不能{what}。"
            "无界面运行需要显式打开 state.headless_auto_approve。")


def _confirm_file_write(full: str, old_content: str, new_content: str,
                        op: str = "edit", preview: str = ""):
    """写盘前的 diff 确认（写盘类与路径类工具共用）。

    worker 线程算 unified diff → 通过 SignalBridge 投到 UI 主线程弹 diff 卡 →
    阻塞等用户点完。op 说明是哪类操作（edit/copy/delete/move），卡片标题与能否
    "记住"按它来；preview 非空时直接用它当预览（移动文件没有内容 diff，
    要展示的是"从哪挪到哪"）。

    返回 (allowed, reject_message)：allowed=True 时 reject_message 为 None；
    allowed=False 时 reject_message 是给 AI 的拒绝文案。
    """
    if full != "(patch)":
        reject = _subagent_path_rejection(full, "文件")
        if reject:
            return False, reject
    try:
        from . import session as _session
        if getattr(_session.current_session(), "is_subagent", False):
            return True, None
    except Exception:
        pass
    ui = getattr(state, "ui_ref", None)
    if ui is None:
        what = {"delete": "删除文件", "move": "移动文件", "copy": "复制文件"}.get(op, "改文件")
        refusal = _no_ui_refusal(what)
        return (False, refusal) if refusal else (True, None)
    import difflib as _difflib
    base = os.path.basename(full)
    diff_text = preview
    if not diff_text:
        diff_text = "".join(_difflib.unified_diff(
            (old_content or "").splitlines(keepends=True),
            (new_content or "").splitlines(keepends=True),
            fromfile=f"a/{base}",
            tofile=f"b/{base}",
            n=3,
        ))
    if not diff_text:
        diff_text = f"--- a/{base}\n+++ b/{base}\n(无 diff，可能是看不见的空白差异)\n"
    try:
        allowed, user_feedback = ui.confirm_edit(full, diff_text, op)
    except Exception as e:
        logger.warning(f"文件写入确认对话框异常，默认拒绝: {e}")
        return False, f"用户确认对话框出错，已拒绝写入: {e}"
    if not allowed:
        _msg = "已拒绝：用户不允许此次操作。"
        if user_feedback:
            _msg += f"\n用户补充说明：{user_feedback}"
        logger.info(f"用户拒绝{op}操作 {full}")
        return False, _msg
    return True, None


def _read_pre_raw(full):
    """写前核对用的原始字节快照（B11a）。

    返回 bytes = 当时的内容；`_file_history.NO_FILE` = 当时不存在；
    None = 存在但读不了（核对跳过，备份环节再读并如实记录读失败——
    不存在和读不了是两种状态，不把读失败当成空文件）。
    """
    if not os.path.lexists(full):
        return _file_history.NO_FILE
    try:
        with open(full, "rb") as f:
            return f.read()
    except OSError:
        return None


def _undo_note(prep, expected_bytes) -> str:
    """写入成功后的可撤销性说明：写后版本核对成功 = 无需说明；失败则如实附原因。"""
    if prep.record is None:
        return f"\n⚠️ 本次改动不可撤销（{prep.reason}）"
    undoable, why = _file_history.complete_write(prep.record, expected_bytes=expected_bytes)
    if undoable:
        return ""
    return f"\n⚠️ 本次改动不可撤销（{why}）"


def _write_failure_result(prep, error, expected_bytes, action: str) -> str:
    """写盘失败时的结果：用**本次操作的预期完整写后内容**核对磁盘现状——一致说明
    写入实际完成（可撤销恢复写前内容）；不一致说明写后状态未知（不认领磁盘内容），
    明确不可撤销。"""
    if prep.record is not None:
        undoable, why = _file_history.complete_write(prep.record, expected_bytes=expected_bytes)
        if undoable:
            return (f"{action}失败: {error}\n"
                    "⚠️ 磁盘现状与本次写入内容核对一致（写入可能实际完成）；"
                    "可撤销本次改动恢复写前内容。")
        note = f"（{why}）" if why else ""
        return f"{action}失败: {error}\n⚠️ 写后状态未知，本次改动不可撤销{note}"
    return f"{action}失败: {error}\n⚠️ 本次改动不可撤销（{prep.reason}）"


def _locked_write(tool_name: str, full: str, pre_raw, new_text: str, action: str,
                  *, append_mode: bool = False):
    """用户允许写入之后的实际写入段（B11a）：与撤销共用同一把锁。

    重新核对、备份、**实际写盘**、写后定格全部在 `file_history._LOCK` 的同一
    临界区内完成——两会话写同一文件时，后到者在锁内重新核对会看到先到者的
    写入并拒绝，不会出现"A 备份旧内容 → B 写入 → A 继续写 → 撤销 A 丢掉 B
    改动"的交错。确认卡等待发生在锁之外。

    追加是**真追加**（`"ab"`，绝不读-改-写整文件）——备份之后、写入之前其它
    进程追加的内容不会被覆盖。写后指纹取自本次操作**预期的完整写后内容**：
    覆盖/编辑 = 新文本编码；追加到已有文件 = 写前备份原文 + 追加字节；
    追加到不存在的文件 = 追加字节本身（基础内容明确是 b""）；无备份原文时
    预期内容未知 → 读回核对必然不定，按不可撤销处理（禁用撤销，不覆盖外部内容）。
    读回与预期不一致（并发写入）→ post_failed，同样只禁用撤销、不覆盖外部内容。

    返回 (True, undo_note) 或 (False, 中止/失败文案)。
    """
    with _file_history.write_lock():
        prep = _file_history.prepare_write(tool_name, full, expected_raw=pre_raw)
        if prep.abort:
            return False, prep.reason
        tail = _file_history.encode_text_bytes(new_text)
        if not append_mode:
            expected = tail
        else:
            base = b""
            if prep.record is not None and (prep.record.get("pre") or {}).get("existed"):
                base, _blob_error = _file_history._read_blob(prep.record)
            expected = (base + tail) if base is not None else None
        try:
            if append_mode:
                with open(full, "ab") as f:
                    f.write(tail)
            else:
                with open(full, "wb") as f:
                    f.write(expected)
        except Exception as e:
            return False, _write_failure_result(prep, e, expected, action)
        return True, _undo_note(prep, expected)


@tool(parse_docstring=True)
def write_file(path: str, content: str) -> str:
    """新建文件，或整体重写一个文件（覆盖原内容）。改已有文件的一部分用 edit_file / apply_patch。

    Args:
        path: 文件路径。
        content: 完整的文件内容。
    """
    try:
        full = _resolve_path(path)
        reject = _subagent_path_rejection(full, "文件")
        if reject:
            return reject
        # 写前原始字节快照：供"允许写入之后、实际写入之前"核对目标是否被外部改动
        pre_raw = _read_pre_raw(full)
        # 读旧内容算 diff（文件不存在视为空）
        old_content = ""
        if os.path.exists(full):
            try:
                with open(full, "r", encoding="utf-8") as f:
                    old_content = f.read()
            except Exception:
                old_content = ""
        # 写盘前确认（全量覆盖比 edit_file 更危险，必须让用户审 diff）
        allowed, reject = _confirm_file_write(full, old_content, content)
        if not allowed:
            return reject
        os.makedirs(os.path.dirname(os.path.abspath(full)), exist_ok=True)
        ok, note = _locked_write("write_file", full, pre_raw, content, "写入")
        if not ok:
            return note
        _mark_current_dirty(full)
        return f"成功写入文件: {full}{note}" + _auto_check_suffix(full, old_content or None)
    except Exception as e:
        return f"写入失败: {e}"


@tool(parse_docstring=True)
def append_file(path: str, content: str) -> str:
    """在文件末尾追加内容。

    Args:
        path: 文件路径。
        content: 要追加的内容。
    """
    try:
        full = _resolve_path(path)
        reject = _subagent_path_rejection(full, "文件")
        if reject:
            return reject
        # 写前原始字节快照（B11a 写前核对用）
        pre_raw = _read_pre_raw(full)
        # 读旧内容算 diff（追加 = 旧内容 + 新内容）
        old_content = ""
        if os.path.exists(full):
            try:
                with open(full, "r", encoding="utf-8") as f:
                    old_content = f.read()
            except Exception:
                old_content = ""
        allowed, reject = _confirm_file_write(full, old_content, old_content + content)
        if not allowed:
            return reject
        ok, note = _locked_write("append_file", full, pre_raw, content, "追加",
                                 append_mode=True)
        if not ok:
            return note
        _mark_current_dirty(full)
        return f"成功追加到文件: {full}{note}" + _auto_check_suffix(full, old_content or None)
    except Exception as e:
        return f"追加失败: {e}"


def _get_indent(line):
    return line[:len(line) - len(line.lstrip())]


def _detect_indent_unit(lines):
    """从一组行里推断"一级缩进"。

    取最短的非空前导空白当一级单元。整段顶格则返回 ""（无依据）。
    例:
      ['class Foo:', '    def bar():', '        return 1']  → '    '
      ['class Foo:', '\tdef bar():',   '\t\treturn 1']      → '\t'
      ['x = 1', 'y = 2']                                     → ''  （整段顶格）
    """
    units = []
    for ln in lines:
        if not ln.strip():
            continue  # 跳过空行
        leading = ln[:len(ln) - len(ln.lstrip())]
        if leading:
            units.append(leading)
    if not units:
        return ""
    return min(units, key=len)


def _realign_indent(new_string, file_indent_unit, model_indent_unit):
    """按缩进单元换算：模型 N 级 model_unit → file 的 N 级 file_unit。

    比"首行 prefix 替换"更鲁棒:
    - 文件 / 模型首行顶格时仍能从子行推断 unit
    - tab ↔ 空格混用时按层级正确换算
    """
    if not model_indent_unit or not file_indent_unit:
        return new_string  # 任一侧整段顶格，无依据重算

    mu_len = len(model_indent_unit)
    result = []
    for line in new_string.splitlines(keepends=True):
        if not line.strip():
            result.append(line)  # 空行原样
            continue
        leading = line[:len(line) - len(line.lstrip())]
        level = len(leading) // mu_len
        result.append(file_indent_unit * level + line.lstrip())
    return "".join(result)


def _matched_span_end(file_lines, start_line, line_count, old):
    """匹配区间的结束字符位置。L2/L3/L4 按行匹配后算区间——若 old 末行不带换行
    （read_file 用 rstrip 展示，model 给的 old/new 通常都没有尾换行），就不要把文件
    末匹配行的换行算进区间，否则替换成无尾换行的 new_string 后会把下一行黏上来。"""
    end = sum(len(file_lines[j]) for j in range(start_line + line_count))
    if not old.endswith("\n"):
        last = file_lines[start_line + line_count - 1]
        end -= len(last) - len(last.rstrip("\r\n"))   # 减掉文件末匹配行的换行（\n 或 \r\n）
    return end


def _locate_edit(content: str, old: str, new_string: str, replace_all: bool):
    """分层匹配级联：L1 精确 → L2 去行尾空白 → L3 去全部首尾空白+缩进重对齐 → L4 模糊。

    返回 (status, spans, new_texts, info)：
      status: "exact" | "normalized" | "fuzzy" | "multi" | "none"
      spans: [(start_char, end_char)] 要替换的【文件真实】字符区间
      new_texts: 与 spans 对应的替换文本（L3/L4 已做缩进重对齐；L1/L2 直接用 new_string）
      info: 成功时为 (match_level_desc, line_numbers)；失败时为 (closest_snippet_desc, None)
    """
    old_lines = old.splitlines(keepends=True)
    file_lines = content.splitlines(keepends=True)
    old_line_count = len(old_lines)
    file_line_count = len(file_lines)

    if old_line_count == 0:
        return "none", [], [], ("old_string 为空行", None)

    # ── L1 精确匹配 ──
    count = content.count(old)
    if count > 0:
        if count > 1 and not replace_all:
            # 多处命中，收集行号
            line_nos = []
            idx = 0
            while True:
                idx = content.find(old, idx)
                if idx == -1:
                    break
                line_nos.append(content[:idx].count("\n") + 1)
                idx += 1
            return "multi", [], [], (f"L1 精确匹配到 {count} 处", line_nos)
        # replace_all 或唯一命中
        spans = []
        idx = 0
        while True:
            idx = content.find(old, idx)
            if idx == -1:
                break
            spans.append((idx, idx + len(old)))
            idx += len(old)
        line_no = content[:spans[0][0]].count("\n") + 1
        return "exact", spans, [new_string] * len(spans), ("L1 精确匹配", [line_no])

    # ── L2 逐行 rstrip 比对（按行滑窗）──
    def _rstrip_lines(lines):
        return [ln.rstrip() for ln in lines]

    old_rstripped = _rstrip_lines(old_lines)
    file_rstripped = _rstrip_lines(file_lines)
    l2_hits = []
    for i in range(file_line_count - old_line_count + 1):
        if file_rstripped[i:i + old_line_count] == old_rstripped:
            l2_hits.append(i)
    if l2_hits:
        if len(l2_hits) > 1 and not replace_all:
            line_nos = [i + 1 for i in l2_hits]
            return "multi", [], [], (f"L2 去行尾空白匹配到 {len(l2_hits)} 处", line_nos)
        # 唯一或 replace_all
        spans = []
        for start_line in l2_hits:
            char_start = sum(len(file_lines[j]) for j in range(start_line))
            char_end = _matched_span_end(file_lines, start_line, old_line_count, old)
            spans.append((char_start, char_end))
        line_no = l2_hits[0] + 1
        return "normalized", spans, [new_string] * len(spans), ("L2 去行尾空白匹配", [line_no])

    # ── L3 逐行 strip 比对 + 缩进重对齐 ──
    old_stripped = [ln.strip() for ln in old_lines]
    file_stripped = [ln.strip() for ln in file_lines]
    l3_hits = []
    for i in range(file_line_count - old_line_count + 1):
        if file_stripped[i:i + old_line_count] == old_stripped:
            l3_hits.append(i)
    if l3_hits:
        if len(l3_hits) > 1 and not replace_all:
            line_nos = [i + 1 for i in l3_hits]
            return "multi", [], [], (f"L3 strip 匹配到 {len(l3_hits)} 处", line_nos)
        # 唯一或 replace_all → 做缩进重对齐
        spans = []
        new_texts = []
        for start_line in l3_hits:
            file_indent_unit = _detect_indent_unit(file_lines[start_line:start_line + old_line_count])
            model_indent_unit = _detect_indent_unit(old_lines)
            realigned = _realign_indent(new_string, file_indent_unit, model_indent_unit)
            char_start = sum(len(file_lines[j]) for j in range(start_line))
            char_end = _matched_span_end(file_lines, start_line, old_line_count, old)
            spans.append((char_start, char_end))
            new_texts.append(realigned)
        line_no = l3_hits[0] + 1
        return "normalized", spans, new_texts, ("L3 strip+缩进重对齐匹配", [line_no])

    # ── L4 difflib 模糊滑窗（多档容差）──
    # 尝试 [len-2, len], [len-1, len+1], [len, len+2] 窗口大小
    best_hits = []  # (start_line, ratio, window_size)
    for delta in range(-2, 3):
        ws = old_line_count + delta
        if ws < 1 or ws > file_line_count:
            continue
        sm = difflib.SequenceMatcher()
        sm.set_seq2(old_stripped)
        for i in range(file_line_count - ws + 1):
            sm.set_seq1(file_stripped[i:i + ws])
            ratio = sm.ratio()
            if ratio >= 0.85:
                best_hits.append((i, ratio, ws))

    if best_hits:
        # 找最优
        max_ratio = max(r for _, r, _ in best_hits)
        # 次优低于最优 0.1 以上才算唯一
        sorted_ratios = sorted(set(r for _, r, _ in best_hits), reverse=True)
        second_best = sorted_ratios[1] if len(sorted_ratios) > 1 else 0
        unique = (max_ratio - second_best) >= 0.1

        if not unique and not replace_all:
            # 多个等价候选
            candidates = [(s, r, w) for s, r, w in best_hits if r >= max_ratio - 0.05]
            line_nos = [s + 1 for s, _, _ in candidates]
            return "multi", [], [], (f"L4 模糊匹配到 {len(candidates)} 个相似位置", line_nos)

        # 取最优的那些（ratio 最高的）
        top_hits = [(s, r, w) for s, r, w in best_hits if abs(r - max_ratio) < 0.001]
        if not replace_all and len(top_hits) > 1:
            line_nos = [s + 1 for s, _, _ in top_hits]
            return "multi", [], [], (f"L4 模糊匹配到 {len(top_hits)} 个相似位置", line_nos)

        # 缩进重对齐（使用模块级 _realign_indent）
        spans = []
        new_texts = []
        for start_line, ratio, window_size in top_hits:
            file_indent_unit = _detect_indent_unit(file_lines[start_line:start_line + window_size])
            model_indent_unit = _detect_indent_unit(old_lines)
            realigned = _realign_indent(new_string, file_indent_unit, model_indent_unit)
            char_start = sum(len(file_lines[j]) for j in range(start_line))
            char_end = _matched_span_end(file_lines, start_line, window_size, old)
            spans.append((char_start, char_end))
            new_texts.append(realigned)
        line_no = top_hits[0][0] + 1
        return "fuzzy", spans, new_texts, (f"L4 模糊匹配 (ratio={max_ratio:.2f})", [line_no])

    # ── 全部失败 → 自纠反馈 ──
    # 用 difflib 找文件里与 old 最相似的片段
    best_i = 0
    best_ratio = 0.0
    if file_line_count >= old_line_count:
        sm = difflib.SequenceMatcher()
        sm.set_seq2(old_stripped)
        for i in range(file_line_count - old_line_count + 1):
            sm.set_seq1(file_stripped[i:i + old_line_count])
            r = sm.ratio()
            if r > best_ratio:
                best_ratio = r
                best_i = i
    else:
        # 文件比 old 还短，整体比较
        sm = difflib.SequenceMatcher(None, old_stripped, file_stripped)
        best_ratio = sm.ratio()

    # 取最接近片段上下文 ±2 行
    snippet_start = max(0, best_i - 2)
    snippet_end = min(file_line_count, best_i + old_line_count + 2)
    snippet_lines = []
    for idx in range(snippet_start, snippet_end):
        snippet_lines.append(f"  第 {idx + 1} 行: {file_lines[idx].rstrip()}")
    snippet_text = "\n".join(snippet_lines)
    desc = (
        f"失败：没找到匹配的 old_string。文件里最接近的是第 {best_i + 1}–{best_i + old_line_count} 行"
        f"（相似度 {best_ratio:.0%}）：\n{snippet_text}\n"
        "请直接复制上面的真实内容作为 old_string 重试（注意缩进与空行）。"
    )
    return "none", [], [], (desc, None)


@tool(parse_docstring=True)
def edit_file(path: str, old_string: str, new_string: str, replace_all: bool = False) -> str:
    """在文件里把一段原文精确替换成新文本。改已有代码的首选（比 write_file 整体重写安全，不会丢没看到的内容）；一个文件多处或跨多个文件的协调改动用 apply_patch。
    改完会自动跑静态检查，返回里有「⚠️ 自动校验发现问题」就接着修。

    Args:
        path: 文件路径（绝对或相对项目根）。
        old_string: 要替换的原文，必须和文件里一字不差（含缩进、换行），且只出现一次；不唯一就多带两三行上下文。
        new_string: 替换成的新文本。
        replace_all: True 时替换所有出现。
    """
    if not old_string:
        return "失败：old_string 不能为空"
    if old_string == new_string:
        return "失败：old_string 和 new_string 相同，不需要替换"

    full = _resolve_path(path)
    reject = _subagent_path_rejection(full, "文件")
    if reject:
        return reject
    if not os.path.exists(full):
        return f"失败：文件不存在 {full}"

    try:
        with open(full, "r", encoding="utf-8") as f:
            content = f.read()
    except Exception as e:
        return f"读取失败: {e}"

    # 写前原始字节快照（B11a 写前核对用）：与读取正文同时取，供写入前比对
    pre_raw = _read_pre_raw(full)

    # ── 分层匹配级联 ──
    status, spans, new_texts, info = _locate_edit(content, old_string, new_string, replace_all)
    match_desc, line_nos = info

    # multi：多处候选，返回行号提示
    if status == "multi":
        lines_str = ", ".join(str(n) for n in line_nos)
        return (
            f"失败：{match_desc}（行 {lines_str}）。"
            "请提供更多上下文让它唯一，或显式传 replace_all=True 替换全部。"
        )

    # none：全部失败，返回自纠反馈
    if status == "none":
        return match_desc  # 已包含完整自纠文案

    # ── 成功命中：构建新内容 ──
    # spans 按位置排序（从后往前替换避免偏移）
    if spans:
        sorted_pairs = sorted(zip(spans, new_texts), key=lambda x: x[0][0], reverse=True)
        new_content = content
        for (start, end), replacement in sorted_pairs:
            new_content = new_content[:start] + replacement + new_content[end:]
    else:
        # fallback（不应发生）
        new_content = content.replace(old_string, new_string)

    # ── Diff 预览 + 用户确认（写盘前的最后一道关）──
    allowed, reject = _confirm_file_write(full, content, new_content)
    if not allowed:
        return reject

    # B11a：核对目标 + 备份 + 实际写盘 + 写后定格在同一临界区（与撤销共用锁）。
    # 确认期间目标被外部改动 → 锁内核对拒绝写入；备份失败仍写入但如实报告不可撤销。
    ok, note = _locked_write("edit_file", full, pre_raw, new_content, "写入")
    if not ok:
        return note

    _mark_current_dirty(full)

    # 成功信息
    count = len(spans)
    primary_line = line_nos[0] if line_nos else "?"
    level_hint = f"（{match_desc}）" if "L1" not in match_desc else ""
    suffix = _auto_check_suffix(full, content)
    echo = _edit_echo(new_content, spans, new_texts)
    if count == 1:
        return f"成功编辑 {full}（第 {primary_line} 行附近替换 1 处）{level_hint}{note}" + echo + suffix
    else:
        return (f"成功编辑 {full}（替换全部 {count} 处出现，第一处在第 {primary_line} 行）{level_hint}{note}"
                + echo + suffix)


_EDIT_ECHO_CONTEXT = 2       # 回显改动时前后多带几行
_EDIT_ECHO_MAX_LINES = 16    # 改动本身超过这么多行时只露头尾


def _edit_echo(new_content: str, spans, new_texts) -> str:
    """改完的那一段（带行号，前后各多 2 行）：改到了哪、缩进对不对，模型当场看得到，不用再读一遍。

    以前只回"第 42 行附近替换 1 处"，灵犀改完常常再 read_file 确认——密钥打码那次自己的新文件
    就读了 4 遍。replace_all 改了多处时只列第一处。"""
    if not spans:
        return ""
    (start, _end), text = min(zip(spans, new_texts), key=lambda x: x[0][0])
    # 第一处之前没有别的替换，它在新内容里的起点和原文一样
    lines = new_content.split("\n")
    first = new_content.count("\n", 0, start)
    last = new_content.count("\n", 0, start + len(text) - 1) if text else first
    lo, hi = max(0, first - _EDIT_ECHO_CONTEXT), min(len(lines) - 1, last + _EDIT_ECHO_CONTEXT)
    rows = list(range(lo, hi + 1))
    skipped = 0
    if last - first + 1 > _EDIT_ECHO_MAX_LINES:
        keep = set(range(lo, first + 8)) | set(range(last - 4, hi + 1))
        skipped = len(rows) - len(keep)
        rows = sorted(keep)
    width = max(4, len(str(hi + 1)))
    out = []
    for i, n in enumerate(rows):
        if skipped and i and n != rows[i - 1] + 1:
            out.append(f"{'':>{width}}  …（中间 {skipped} 行是你刚写的，不再列出）")
        out.append(f"{n + 1:>{width}}: {lines[n].rstrip()}")
    more = "（只列第一处）" if len(spans) > 1 else ""
    return f"\n改完这一段现在是{more}：\n" + "\n".join(out)


@tool(parse_docstring=True)
def list_directory(path: str = ".") -> str:
    """列出目录下的文件和文件夹。

    Args:
        path: 目录路径，默认项目根。
    """
    try:
        full = _resolve_path(path)
        reject = _subagent_path_rejection(full, "目录")
        if reject:
            return reject
        items = os.listdir(full)
        dirs, files = [], []
        for item in sorted(items):
            full_item = os.path.join(full, item)
            if os.path.isdir(full_item):
                dirs.append(f"📁 {item}/")
            else:
                size = os.path.getsize(full_item)
                if size < 1024:
                    s = f"{size}B"
                elif size < 1024 * 1024:
                    s = f"{size/1024:.1f}KB"
                else:
                    s = f"{size/1024/1024:.1f}MB"
                files.append(f"📄 {item}  ({s})")
        result = dirs + files
        header = f"[目录: {full}]\n"
        return header + ("\n".join(result) if result else "空目录")
    except Exception as e:
        return f"列目录失败: {e}"


BLOCKED_COMMANDS = [
    "more", "pause", "edit", "choice", "set /p",
    "cmd /k", "powershell -noexit", "python -i",
    "nslookup", "ftp", "telnet", "ssh", "diskpart",
]


# 判定"这个环境变量名看起来装着密钥"的模式。子串匹配（不是前缀），因为真实世界的名字
# 五花八门：ANTHROPIC_API_KEY / AWS_SECRET_ACCESS_KEY / GH_TOKEN / MYSQL_ROOT_PASSWORD。
_SECRET_ENV_PARTS = ("KEY", "SECRET", "TOKEN", "PASSWORD", "PASSWD", "CREDENTIAL")


def _scrubbed_env():
    """给 run_command 子进程用的环境变量副本：剔掉名字像密钥的那些。

    返回 None 表示"不脱敏、直接继承"（config 关掉了），此时调用方不传 env 参数，
    保持与脱敏前完全一致的行为。

    为什么要做：命令串是模型拼的，`env` / `echo $XXX_TOKEN` 的输出会进工具结果 →
    进上下文 → 落进 chat_memory 的会话 JSON。灵犀自己的密钥读的是 config.json 不走
    环境变量，但用户机器上通常有 ANTHROPIC_API_KEY / GITHUB_TOKEN 之类。
    """
    from . import config as _cfg
    if not getattr(_cfg, "RUN_COMMAND_SCRUB_ENV", True):
        return None
    keep = {k.upper() for k in getattr(_cfg, "RUN_COMMAND_ENV_KEEP", [])}
    env = {}
    dropped = []
    for k, v in os.environ.items():
        ku = k.upper()
        if ku not in keep and any(p in ku for p in _SECRET_ENV_PARTS):
            dropped.append(k)
            continue
        env[k] = v
    if dropped:
        logger.debug(f"run_command 环境脱敏，未传递 {len(dropped)} 个变量: {', '.join(sorted(dropped)[:8])}")
    return env


def _command_env():
    """run_command 子进程的环境：脱敏后的（关了脱敏就是原样继承的）环境变量，
    再让子进程里的 Python 用 UTF-8 读写标准流。

    子进程的 stdout 是管道，Python 默认按系统代码页编码：英文 Windows 是 cp1252，
    `print("你好")` 直接抛 UnicodeEncodeError、脚本中途崩掉（CI 运行机上实测）；
    中文 Windows 是 GBK，打印 emoji 之类同样会崩。而这边解码本来就先试 UTF-8
    （background._decode_chunk），统一成 UTF-8 两头才对得上。用户自己设过就不覆盖。
    """
    env = _scrubbed_env()
    env = dict(os.environ) if env is None else env
    env.setdefault("PYTHONIOENCODING", "utf-8")
    # 子进程 stdout 是管道时 Python 默认块缓冲，dev server 的 "Serving HTTP" 行迟迟不出现，
    # 后台面板识别不到地址（复审 13）。强制行缓冲/无缓冲；用户自己设过就不覆盖。
    env.setdefault("PYTHONUNBUFFERED", "1")
    return env


@tool(parse_docstring=True)
def run_command(command: str, timeout: int | None = None, background: bool = False,
                stdin: str = "") -> str:
    """执行一条命令，流式显示输出；返回第一行是「退出码: N」，非 0 先查原因再往下走。执行前会弹确认卡。
    看文件、搜内容、找文件用 read_file / search_files，别用命令；删 / 挪 / 复制 / 建目录用对应的文件工具（确认卡上看得到动的是哪个文件，也能撤销）。
    运行环境是 Windows cmd.exe（不是 bash）：设环境变量写 `set "X=1" && 命令`（不加引号，&& 前的空格会算进值里）。默认在项目根执行。
    stdin 是一次性喂入的固定文本，不支持交互式应答：等待输入的命令（REPL、密码提示）会拿到 EOF 或卡住，改用非交互参数。

    Args:
        command: 要执行的命令。跑多行脚本写 "python -"（或 "node -"），代码放进 stdin——别拼 python -c，也别在项目里写临时脚本。
        timeout: 超时秒数，默认 300，最多 600。
        background: True 时转后台运行（dev server、watch 等长服务），立即返回 bg_id，用 read_background_output / stop_background_command 管理。不能和 stdin 一起用。
        stdin: 交给命令标准输入的文本。
    """
    from .workspace_changes import track_workspace_changes
    from . import hooks as _hooks
    # 执行命令前的钩子：在确认卡之前判断，拦下就不执行（「跳过权限确认」也拦）；放行不等于免确认
    blocked, hook_note = _hooks.before_command(command, stdin=stdin)
    if blocked:
        return blocked
    root = _project_cwd()
    with track_workspace_changes(root) as changed:
        result = _run_command(command, timeout, background, stdin)
    return result + _report_command_changes(root, changed) + (f"\n\n{hook_note}" if hook_note else "")


# 工具结果里最多列这么多个被命令改动的文件（界面上的卡片另有自己的上限）
_COMMAND_CHANGES_LIST_MAX = 20


def _report_command_changes(root: str, changed: list) -> str:
    """命令运行期间项目里变了的文件：在命令卡上列出来（点开在文件面板里看），并告诉模型。

    用户在确认卡上同意的只是一条命令；命令要是跑了个脚本批量改文件，改了哪些
    确认卡上看不出来——这里补上。返回追加到工具结果末尾的说明（没改动返回空串）。
    """
    if not changed:
        return ""
    rels = []
    for path in changed:
        try:
            rel = os.path.relpath(path, root)
        except ValueError:          # 跨盘符
            rel = path
        rel = (path if rel.startswith("..") else rel).replace("\\", "/")
        if rel not in rels:
            rels.append(rel)
    try:
        ui = None if getattr(_session.current_session(), "is_subagent", False) else getattr(state, "ui_ref", None)
    except Exception:
        ui = None
    if ui is not None:
        try:
            ui.show_message("\n".join(rels), "tool_files")
        except Exception:
            pass
    shown = "、".join(rels[:_COMMAND_CHANGES_LIST_MAX])
    more = f" 等 {len(rels)} 个" if len(rels) > _COMMAND_CHANGES_LIST_MAX else ""
    return (f"\n\n（这条命令运行期间，项目里有 {len(rels)} 个文件变了：{shown}{more}。"
            "如果是脚本改的，用 git_diff 核对一遍实际改动。）")


def _run_command(command: str, timeout: int | None, background: bool, stdin: str = "") -> str:
    import threading as _thr_local

    caller_session = _session.current_session()
    effective_timeout = timeout if timeout is not None else RUN_COMMAND_TIMEOUT_S
    if stdin and background:
        return "stdin 不能和 background 一起用：后台命令起来以后没法再交输入。"

    cmd_lower = command.lower().strip()
    for blocked in BLOCKED_COMMANDS:
        parts = [p.strip() for p in cmd_lower.replace("&&", "|").split("|")]
        for part in parts:
            if part == blocked or part.startswith(blocked + " "):
                    return f"拒绝执行: '{blocked}' 是交互式命令，会导致程序挂起"

    # ── 纯 cd 拦截：只切目录、不弹确认、不起进程 ──
    cd_target = _parse_cd(command)
    if cd_target is not None:
        if os.path.isdir(cd_target):
            reject = _subagent_path_rejection(cd_target, "目录")
            if reject:
                return reject
            state.shell_cwd = cd_target
            return f"已切换工作目录到: {cd_target}"
        return f"目录不存在: {cd_target}"

    # ── 用户确认（同原逻辑）──
    # 子 Agent 不逐条问（派出之前已经问过用户，见 spawn_agents）；其余没有界面的一律拒绝，
    # 除非显式打开了无界面放行（state.headless_auto_approve）
    try:
        is_sub = bool(getattr(_session.current_session(), "is_subagent", False))
    except Exception:
        is_sub = False
    ui = None if is_sub else getattr(state, "ui_ref", None)
    if ui is None and not is_sub:
        refusal = _no_ui_refusal("执行命令")
        if refusal:
            return refusal
    if ui is not None:
        try:
            # 带 stdin 时确认卡上把要交进去的内容一起列出来：用户同意的是"python -"加这段代码
            allowed, user_feedback = (ui.confirm_command(command, stdin=stdin) if stdin
                                      else ui.confirm_command(command))
        except Exception as e:
            logger.warning(f"确认对话框异常，默认拒绝执行: {e}")
            return f"用户确认对话框出错，已拒绝执行: {e}"
        if not allowed:
            _msg = "已拒绝：用户不允许执行此命令。"
            if user_feedback:
                _msg += f"\n用户补充说明：{user_feedback}"
            logger.info(f"用户拒绝执行命令: {command}")
            return _msg

    run_cwd = _shell_cwd()
    # 交进去的脚本里引用的路径和命令行里的一样算数（open("C:/...")、subprocess 调别处的程序）
    reject = _subagent_command_rejection(command + ("\n" + stdin if stdin else ""), run_cwd)
    if reject:
        return reject

    if background:
        try:
            _bg.ensure_accepting()
        except RuntimeError as exc:
            return f"启动失败: {exc}"
        identity = _bg.capture_session_identity(caller_session)
        project = caller_session.project
        if project is _session._UNSET:
            project = state.current_project

    # stderr 合并进 stdout 走同一管道，按时间顺序输出（不再分开拼接）
    try:
        proc = subprocess.Popen(
            command, shell=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
            cwd=run_cwd,
            bufsize=0,
            env=_command_env(),
        )
    except Exception as e:
        return f"启动失败: {e}"

    # ── 后台模式：归属冻结（创建线程绑定的 Session），注册进统一管理层 ──
    if background:
        try:
            bg_id = _bg.start(command, proc, cwd=run_cwd, project=project, **identity)
        except _bg.BackgroundStartError as exc:
            snap = _bg.get_snapshot(exc.bg_id)
            status = "已确认主进程退出" if snap and snap["running"] is False else "尚未确认退出，可重试停止"
            return f"后台管理启动失败 [{exc.bg_id}]: {exc}；{status}。"
        return (
            f"已后台启动 [{bg_id}]: {command}\n"
            f"（会话 {identity['session_id']}，目录 {run_cwd}）\n"
            f"用 read_background_output('{bg_id}') 看输出，"
            f"stop_background_command('{bg_id}') 停止。"
        )

    output_chunks: list[str] = []
    chunks_lock = _thr_local.Lock()
    reader_done = _thr_local.Event()

    def _reader():
        """子线程：从 proc.stdout 读字节，按 utf-8/gbk 解码，行边界 push 到 UI。

        推到界面之前先过 `secret_mask.mask`：命令输出里 echo 出配置里的 key 时，
        界面这一份不该出现原文。`output_chunks` 仍存**原文**，最终结果在拼接后
        整段打码一次——流式按行/按块切分，密钥恰好横跨两块时逐块打码会漏。"""
        try:
            from .secret_mask import mask as _mask_secrets
        except Exception:               # 打码不可用时退回原文，别让命令输不出来
            _mask_secrets = None

        def _emit(chunk_text):
            shown = _mask_secrets(chunk_text) if _mask_secrets is not None else chunk_text
            with chunks_lock:
                output_chunks.append(chunk_text)
            if ui is not None:
                try:
                    ui.show_message(shown, "tool_result")
                except Exception:
                    pass

        try:
            buf = b""
            while True:
                raw = proc.stdout.read(4096)
                if not raw:
                    if buf:
                        _emit(_decode_chunk(buf))
                    break
                buf += raw
                # 按 \n 切分，把已经完整的行 flush 出去，剩余半行留在 buf 等下次
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    _emit(_decode_chunk(line + b"\n"))
        finally:
            reader_done.set()

    rt = _thr_local.Thread(target=_reader, daemon=True)
    rt.start()

    if stdin:
        def _feed():
            # 另起线程写：输出管道已经有人在读，命令边读输入边大量输出也不会互相卡死。
            # 写完就关，命令读到结尾才知道输入结束了（python - 读完整段才开始执行）
            try:
                proc.stdin.write(stdin.encode("utf-8"))
            except OSError:
                pass        # 命令没读完就退了
            finally:
                with contextlib.suppress(OSError):
                    proc.stdin.close()

        _thr_local.Thread(target=_feed, daemon=True).start()

    # 主循环：等进程结束 / 监控 stop_flag / 监控超时
    start = time.time()
    timed_out = False
    interrupted = False
    while True:
        if proc.poll() is not None:
            break
        elapsed = time.time() - start
        if elapsed > effective_timeout:
            timed_out = True
            _kill_proc_tree(proc)
            break
        if getattr(state, "stop_flag", False):
            interrupted = True
            _kill_proc_tree(proc)
            break
        time.sleep(0.05)

    # 让 reader 把剩余 buf flush 完
    reader_done.wait(timeout=2)
    try:
        proc.stdout.close()
    except Exception:
        pass

    # 「超时 / 被中断 / 退出码 / 已产生的输出」是四个**互相独立**的事实，必须各报各的：
    # 早先版本把输出的读取放在超时分支之后，于是超时/中断时模型一个字都拿不到——而跑
    # 测试套件超时时，超时前已经打出来的失败用例恰恰是最有诊断价值的部分（用户在 UI 上
    # 看得见，只有模型瞎，所以很难发现）。
    with chunks_lock:
        output = "".join(output_chunks)
    # 整段结果再过一遍打码：流式推送是逐行/逐块的，key 恰好横跨两块时逐块打码会漏；
    # 而且不经 _execute_tool 直接调 run_command（测试 / 子 Agent 内部）也要挡。
    # 放在截断之前：截断把 key 砍成半截的话，剩下的那半截一样能定位实际密钥。
    try:
        from .secret_mask import mask as _mask_secrets
        output = _mask_secrets(output)
    except Exception as _mask_err:
        logger.warning(f"命令输出打码失败（按原文继续）: {_mask_err}")
    if not output:
        output = "(无输出)"
    if len(output) > RUN_COMMAND_MAX_OUTPUT_CHARS:
        output = (
            output[:RUN_COMMAND_MAX_OUTPUT_CHARS]
            + f"\n... [输出过长，已截断；UI 上能看到全量约 {len(output)} 字符]"
        )

    if timed_out:
        if ui is not None:
            try:
                ui.show_message(f"\n⏱️ 超时强杀（{effective_timeout}s）\n", "tool_result")
            except Exception:
                pass
        return (f"命令执行超时（{effective_timeout} 秒），已强杀进程。"
                f"以下是超时前已产生的输出：\n{output}")
    if interrupted:
        if ui is not None:
            try:
                ui.show_message("\n⏹ 用户中断\n", "tool_result")
            except Exception:
                pass
        return f"用户中断执行。以下是中断前已产生的输出：\n{output}"

    # 完成标记一行（让 UI 上能看到"结束了"，不会和上一段输出粘在一起）
    if ui is not None:
        try:
            ui.show_message(f"\n✓ 退出码 {proc.returncode}\n", "tool_result")
        except Exception:
            pass

    # 跑的是测试命令（npm test / mvn test / go test ……）的话，退出码记成测试结果
    with contextlib.suppress(Exception):
        _record_command_test_result(command, run_cwd, proc.returncode, output, start)

    return f"退出码: {proc.returncode}\n{output}"


# 模型调用 run_command 时看的是工具说明，不是系统提示词：shell 是哪种、在哪个目录跑，要写在这里
# （DeepSeek Harness 的 bash / pwsh 工具也是这样写在说明里）。不写的话它默认按 bash 来，在 cmd 里
# 不是报错就是没输出；还会每条都先 `cd /d 项目根`。
run_command.description += (
    "\n\n运行环境：" + (
        "Windows 的 **cmd.exe**（不是 bash，也不保证有 grep / tail / sed / cat）。"
        "设环境变量要写 `set \"X=1\" && 命令`——不加引号，&& 前面的空格会算进值里"
        "（`set QT_QPA_PLATFORM=offscreen && …` 得到的是 \"offscreen \"，Qt 起不来还会弹错误框）。"
        if os.name == "nt" else "/bin/sh。")
    + "默认就在项目根目录执行，不用每条都先 cd。"
    "看文件用 read_file、搜内容用 search_files、找文件用 search_files 的 file_pattern，"
    "比用命令查快，结果也不用再过滤。输出第一行是「退出码: N」，不是 0 先查清原因再往下走。"
)


def _clip_search_line(line: str, at: int = 0) -> str:
    """搜索结果里的一行：太长就只留匹配位置（at）附近的一段，并说明这一行原本多长。

    一行几万字的多是数据（JSON / 压缩过的 JS / 日志），搜索要的是"在哪"，不是把它整行读进来。"""
    if len(line) <= SEARCH_LINE_MAX_CHARS:
        return line
    start = max(0, min(at - SEARCH_LINE_MAX_CHARS // 4, len(line) - SEARCH_LINE_MAX_CHARS))
    piece = line[start:start + SEARCH_LINE_MAX_CHARS]
    return f"{'…' if start else ''}{piece}…[这一行共 {len(line)} 字，只显示匹配附近]"


@tool(parse_docstring=True)
def search_in_file(path: str, keyword: str, offset: int = 0, limit: int = SEARCH_IN_FILE_DEFAULT_LIMIT) -> str:
    """在单个文件里按关键词（子串）搜，返回匹配的行。跨文件搜用 search_files。

    Args:
        path: 文件路径。
        keyword: 关键词。
        offset: 从第几处匹配开始显示（0 起）。
        limit: 本次最多显示多少处。
    """
    try:
        offset = max(0, int(offset or 0))
        limit = max(1, min(SEARCH_IN_FILE_MAX_LIMIT, int(limit or SEARCH_IN_FILE_DEFAULT_LIMIT)))
        full = _resolve_path(path)
        reject = _subagent_path_rejection(full, "文件")
        if reject:
            return reject
        # search_in_file 是单文件搜索；传目录会让 open() 在 Windows 上报 Errno 13
        # Permission denied，给个清晰提示引导用 search_files，而不是抛系统错。
        if os.path.isdir(full):
            return f"`{path}` 是目录、不是单个文件。跨目录搜索请用 search_files（正则、自动遍历目录、忽略噪声目录）。"
        if not os.path.isfile(full):
            return f"文件不存在: {path}"
        # 一行一行扫，只留这一页要显示的匹配、其余只计数：以前 readlines() 整个文件读进内存
        needle = keyword.lower()
        shown, found = [], 0
        with open(full, "r", encoding="utf-8") as f:
            for i, line in enumerate(f, 1):
                at = line.lower().find(needle)
                if at >= 0:
                    if offset <= found < offset + limit:
                        shown.append(f"  L{i}: {_clip_search_line(line.rstrip(), at)}")
                    found += 1
        if found:
            if not shown:
                return (
                    f"找到 {found} 处匹配，但 offset={offset} 已超出范围。"
                    f" 请使用 0 到 {max(0, found - 1)} 之间的 offset。"
                )
            next_offset = offset + len(shown)
            remaining = max(0, found - next_offset)
            tail = (
                f"\n... [本次显示 {offset + 1}-{next_offset} / {found} 处，"
                f"还有 {remaining} 处未列出；继续查看用 offset={next_offset}]"
                if remaining > 0 else
                f"\n[已显示 {offset + 1}-{next_offset} / {found} 处匹配]"
            )
            return f"找到 {found} 处匹配:\n" + "\n".join(shown) + tail
        return f"未找到 '{keyword}'"
    except Exception as e:
        return f"搜索失败: {e}"


@tool(parse_docstring=True)
def search_files(regex: str, path: str = ".", file_pattern: str = "*", max_results: int = SEARCH_FILES_MAX_RESULTS,
                 context: int = 2, include_ignored: bool = False) -> str:
    """跨文件 / 跨目录正则搜索，按文件分组返回匹配行和前后几行（多数时候不用再 read_file）。
    找字符串 / TODO / 文本内容用它；找函数、类的定义或调用优先用 find_definition / find_references。
    默认遵守 .gitignore（包含未跟踪的新文件）；一次最多返回约 8000 字，超出会说还有多少处。

    Args:
        regex: Python 正则，如 `def\\s+\\w+\\(`、`TODO|FIXME`。
        path: 搜索的目录或单个文件，默认项目根。点名单个文件时不受忽略规则限制。
        file_pattern: 文件名 glob，如 `*.py`、`*.{ts,tsx}`、`test_*.py`。
        max_results: 最多列多少处，默认 50。
        context: 每处匹配前后带几行，默认 2；匹配超过 20 处时只给匹配行。
        include_ignored: True 时连被 .gitignore 忽略的文件（日志、会话、生成文件）一起搜，仍跳过 node_modules 等。
    """
    import re as _re

    from . import code_graph

    if not regex:
        return "失败：regex 不能为空"
    try:
        pat = _re.compile(regex)
    except _re.error as e:
        return f"失败：正则不合法 — {e}"

    full = _resolve_path(path) if path else _project_cwd()
    reject = _subagent_path_rejection(full, "路径")
    if reject:
        return reject
    # 给的是文件就只搜这一个：grep / rg 都能这么用，模型也常这么传。以前一律报"目录不存在"
    # （文件明明在），11/02–11/04 日志里 24 次，每次至少白费一轮
    single = os.path.isfile(full)
    if not single and not os.path.isdir(full):
        return f"失败：路径不存在 {full}"
    base = os.path.dirname(full) if single else full
    # 点名的是子目录（不是项目根）才放宽忽略规则：默认的全项目搜索必须照旧排除被忽略的文件
    named = not single and os.path.normcase(os.path.abspath(full)) != os.path.normcase(
        os.path.abspath(_project_cwd()))

    # 支持 `*.{ts,tsx}` 这种 brace expansion
    def _expand_braces(pattern):
        m = _re.match(r"^(.*)\{([^{}]+)\}(.*)$", pattern)
        if not m:
            return [pattern]
        prefix, choices, suffix = m.group(1), m.group(2).split(","), m.group(3)
        return [f"{prefix}{c.strip()}{suffix}" for c in choices]

    patterns = _expand_braces(file_pattern)

    # 每个文件：(相对路径, 全部行, 要显示的匹配行号)。上下文要到最后才知道给不给，所以先收齐
    hit_files = []
    shown = 0
    total = 0
    truncated = False

    def _candidates():
        # 点名的那个文件不按 file_pattern 筛、也不因为大就跳过：搜不到时只会说"未找到"，更让人摸不着头脑
        if single:
            yield full
            return
        for abs_path, _rel in code_graph.project_files(full, patterns=patterns,
                                                      include_ignored=include_ignored, named=named):
            yield abs_path

    for fpath in _candidates():
        try:
            with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        hit_lines = []
        for ln, line in enumerate(lines, 1):
            if pat.search(line):
                total += 1
                if shown < max_results:
                    hit_lines.append(ln)
                    shown += 1
                else:
                    truncated = True
        if hit_lines:
            hit_files.append((os.path.relpath(fpath, base).replace(os.sep, "/"), lines, hit_lines))

    scope = "" if single else f"（file_pattern={file_pattern}）"
    if not hit_files:
        return f"未在 {full} 找到匹配 /{regex}/ 的内容{scope}"

    # 匹配多时只给匹配行：每处带前后几行会把结果撑得很长，这时模型要的是"在哪"
    try:
        ctx = max(0, min(10, int(context)))
    except (TypeError, ValueError):
        ctx = 2
    if shown > _SEARCH_CONTEXT_MAX_HITS:
        ctx = 0
    out_lines = []      # (这一行的文字, 是不是匹配行)
    for rel, lines, hit_lines in hit_files:
        out_lines.append((f"{rel}（{len(hit_lines)} 处）", False))
        hits, last = set(hit_lines), 0
        for ln in hit_lines:
            start, end = max(1, ln - ctx), min(len(lines), ln + ctx)
            if last and start > last + 1:
                out_lines.append(("    …", False))
            for i in range(max(start, last + 1), end + 1):
                text = lines[i - 1].rstrip()
                if i in hits:
                    found = pat.search(text)
                    text = _clip_search_line(text, found.start() if found else 0)
                else:
                    text = _clip_search_line(text)
                out_lines.append((f"  {i:>5}{':' if i in hits else '-'} {text}", i in hits))
            last = max(last, end)

    # 总量上限：按行截，不把一行切成两半；截了就说清楚列了几处、还剩几处
    kept, size, listed, clipped = [], 0, 0, False
    for text, is_hit in out_lines:
        if kept and size + len(text) + 1 > SEARCH_FILES_MAX_CHARS:
            clipped = True
            break
        kept.append(text)
        size += len(text) + 1
        listed += is_hit

    note = "" if ctx or not context else f"；匹配超过 {_SEARCH_CONTEXT_MAX_HITS} 处，只列匹配行"
    header = (f"在 {full} 里找到 {total} 处匹配 /{regex}/{note}:\n" if single else
              f"在 {full} 下找到 {total} 处匹配 /{regex}/{scope}，分布在 {len(hit_files)} 个文件{note}:\n")
    body = "\n".join(kept)
    if clipped:
        body += (f"\n... [结果超过 {SEARCH_FILES_MAX_CHARS} 字，只列了前 {listed} 处，还有 {total - listed} 处未列出；"
                 "请缩小 path 或 file_pattern" + ("，或传 context=0 只看匹配行]" if ctx else "]"))
    elif truncated:
        body += f"\n... [仅显示前 {max_results} 处，还有 {total - max_results} 处未列出，请缩小 path 或 file_pattern]"
    return header + body


# ══════════════════════════════════════
# 长期记忆工具
# ══════════════════════════════════════


@tool(parse_docstring=True)
def remember(fact: str) -> str:
    """存一条关于用户的长期记忆（身份背景、偏好习惯、项目约定、对你做法的纠正）。

    Args:
        fact: 一句话写清一个事实，如「用户用 pytest 做测试」。
    """
    from .memory_store import add_memory
    result = add_memory(fact)
    if result:
        return f"已记住: {result['text']}"
    return "该记忆已存在，无需重复保存"


@tool(parse_docstring=True)
def forget(query: str) -> str:
    """按关键词删除长期记忆，返回删了哪些。

    Args:
        query: 关键词，删除包含它的记忆。
    """
    from .memory_store import search_memories, delete_memory
    matches = search_memories(query)
    if not matches:
        return f"未找到包含 '{query}' 的记忆"
    
    deleted = []
    for mem in matches:
        if delete_memory(mem["id"]):
            deleted.append(mem["text"])
    
    if deleted:
        return f"已删除 {len(deleted)} 条记忆:\n" + "\n".join(f"- {t}" for t in deleted)
    return "删除失败，请稍后重试"


@tool(parse_docstring=True)
def get_project_instructions(path: str = ".", source: str = "",
                             offset: int = 0, limit: int = 0,
                             toc: bool = False) -> str:
    """读取路径适用的项目规则文件（CLAUDE.md / AGENTS.md / .lingxirules）。改子目录里的文件前读一次。
    不带 source 返回概览：规则不长就是全文；太长会标明「尚未完整读取」并列出省略的范围——看到省略标记就按给出的 source / offset / limit 补读那一段，别拿节选当全部。

    Args:
        path: 项目里的文件或目录，决定适用哪几层规则；不传读项目根。
        source: 概览里列出的来源路径，如 "CLAUDE.md"，按原文分页读它。
        offset: 原文起始字符（0 起）；toc=True 时是标题条数。
        limit: 本页字数，默认 6000、上限 12000；toc=True 时是标题条数。
        toc: 只取该来源的标题目录（概览里目录被截断时用）。
    """
    from . import roles as _roles
    root = _project_cwd()
    target = _resolve_path(path or ".")
    reject = _subagent_path_rejection(target, "目录")
    if reject:
        return reject

    if not source:
        if toc:
            return ("查看完整目录需要指定 source（来源相对路径）。请先不带参数调用本工具看概览里的"
                    "来源清单，再用 source + toc=True 翻该来源的目录。")
        if offset or limit:
            # 不指定来源就分页，只能对"拼接后的概览"分页——那是被预算裁过的文本，
            # 翻页拼出来是残缺内容而调用方无从察觉。明确拒绝，不猜。
            return ("分页需要指定 source（来源相对路径）。请先不带参数调用本工具看概览里的"
                    "来源清单，再按 source + offset + limit 补读原文。")
        result = _roles.render_project_rules_overview(root, target, path_hint=path or ".")
        if not result:
            return (f"路径 `{path or '.'}` 没有适用的项目规则，"
                    "或该路径不在当前项目根目录内。")
        return result

    if toc:
        # 留出本函数包装（标题行 + 续读提示）的余量，保证整页仍远低于工具结果硬上限。
        # 只限条数不限字符时，150 个长标题一页就是 39,713 字符，发送层砍掉中段后只剩
        # 54 条可见，而续页偏移仍按 120 前进——中间 66 条标题静默消失。
        page = _roles.read_rule_toc_page(root, target, source, offset=offset, limit=limit,
                                        char_budget=_roles._TOC_PAGE_CHARS - 400)
    else:
        page = _roles.read_rule_source_page(root, target, source, offset=offset, limit=limit)
    err = page.get("error")
    if err == "no_rules":
        return (f"路径 `{path or '.'}` 没有适用的项目规则，"
                "或该路径不在当前项目根目录内。")
    if err == "unknown_source":
        return (f"来源 `{source}` 不在该路径适用的规则链里。可用来源："
                + "、".join(page["available"]))
    if err == "unreadable":
        return f"来源 `{page['rel']}` 读取失败：{page['detail']}"
    if err == "bad_offset":
        unit = "个标题" if toc else "字符"
        return f"offset 越界：`{page['rel']}` 共 {page['total']} {unit}。"

    if toc:
        # 与预算共用 _toc_page_line：两边各写一份格式化，早晚会算得不一样
        lines = [_roles._toc_page_line(h) for h in page["headings"]]
        out = (f"# {page['rel']} 目录 [第 {page['offset']}–{page['end']} 项 / 共 {page['total']} 项 · "
               f"内容指纹 {page['sha']}]\n" + "\n".join(lines))
        if page["next_offset"] is not None:
            out += (f"\n\n... [还有 {page['total'] - page['end']} 项。续读："
                    f"get_project_instructions(path={path or '.'!r}, source={page['rel']!r}, "
                    f"toc=True, offset={page['next_offset']})]")
        return out

    head = (f"# {page['rel']} 原文 [{page['offset']}–{page['end']} / 共 {page['total']} 字符 · "
            f"内容指纹 {page['sha']}]\n")
    tail = ""
    if page["next_offset"] is not None:
        tail = (f"\n\n... [还有 {page['total'] - page['end']} 字符。续读："
                f"get_project_instructions(path={path or '.'!r}, source={page['rel']!r}, "
                f"offset={page['next_offset']}, limit={limit or 6000})"
                "；若指纹与上页不同说明文件已改，请从头重读]")
    return head + page["text"] + tail


@tool(parse_docstring=True)
def notify_user(title: str, message: str, level: str = "info") -> str:
    """给用户手机推一条 Telegram 通知（长任务的关键节点、需要用户处理的事）。没配 Telegram 或被节流时会如实返回没发出——别当成已送达。

    Args:
        title: 标题。
        message: 内容。
        level: info / done / action_needed / error。
    """
    from .notify import notify
    ok = notify(level, title, message, f"ai_notify_{level}")
    if ok:
        return f"已推送 Telegram 通知: {title}"
    return "通知未发送（Telegram 未配置或被节流）"


@tool(parse_docstring=True)
def spawn_agents(tasks: list[str], wait: bool = True) -> str:
    """把几个相互独立、改不同文件的子任务派给并行子 Agent，各自在隔离的 worktree 里改，完成的自动合并回项目。有依赖或会改同一文件的任务别用，按计划顺序做。

    Args:
        tasks: 子任务列表，每条写清楚要做什么、改哪些文件、怎么算做完。
        wait: True（默认）等全部跑完再返回汇总；False 派出就返回编号（a1、a2…），你接着做别的，之后用 agent_status 收回结果、message_agent 补充要求、stop_agent 停掉。这一轮结束前要收回。
    """
    from . import session as _session
    cur = _session.current_session()
    if getattr(cur, "is_subagent", False):
        return "子 Agent 不能再派生子 Agent。"
    if getattr(cur, "worktree", None):
        return ("隔离模式下暂不支持并行子 Agent：子 Agent 基于主项目 HEAD 改动并合并回主项目，"
                "会绕过当前隔离。请先退出隔离模式，或顺序执行这些子任务。")
    if not isinstance(tasks, list) or not [t for t in tasks if str(t).strip()]:
        return "请提供非空 tasks 列表，每项是一个独立子任务。"

    project_root = _session.current_project() or getattr(state, "current_project", None)
    if not project_root or not os.path.isdir(project_root):
        return "无法确定主项目根目录，不能派生并行子 Agent。"

    # 先问用户：子 Agent 改文件、跑命令都不再逐条确认，做完改动直接合并回项目。以前派之前
    # 也不问，"手动"模式下模型派个子 Agent 就绕开了全部确认。只有"跳过权限确认"模式放行
    # （判定在 confirm_bars.confirm_command，按危险操作对待、不给"记住"）。
    ui = getattr(state, "ui_ref", None)
    if ui is None:
        refusal = _no_ui_refusal("派出子 Agent")
        if refusal:
            return refusal
    else:
        from .permission_modes import KIND_SPAWN, SPAWN_AGENTS_PREFIX
        listed = "\n".join(f"{i}. {str(t).strip()}" for i, t in enumerate(tasks, 1) if str(t).strip())
        allowed, feedback = ui.confirm_command(
            f"{SPAWN_AGENTS_PREFIX}（{len([t for t in tasks if str(t).strip()])} 个）：\n{listed}\n\n"
            "它们会在各自的隔离区里改文件、执行命令，不再逐条问你；做完后改动会自动合并回项目。",
            kind=KIND_SPAWN)
        if not allowed:
            msg = "已拒绝：用户不允许派出并行子 Agent。"
            if feedback:
                msg += f"\n用户补充说明：{feedback}"
            return msg

    from . import subagent
    results = subagent.spawn(tasks, project_root, ui, wait=bool(wait))
    if not wait:
        lines = ["已在后台派出子 Agent："]
        for r in results:
            lines.append(f"- {r.get('agent_id', '?')}：{r.get('status')}　{r.get('task', '')}"
                         + (f"（{r['reason']}）" if r.get("reason") else ""))
        lines.append("用 agent_status(wait_seconds=...) 等它们跑完并收回结果；这一轮结束前要收回。")
        return "\n".join(lines)
    return "并行子 Agent 汇总：" + "".join(_format_agent_result(r) for r in results)


def _format_agent_result(r: dict) -> str:
    """一个收回的子 Agent：编号、合并情况、改了哪些文件、它的总结；没合并的说能不能续跑。"""
    files = ", ".join(r.get("files_changed") or []) or "无"
    text = (f"\n\n[{r.get('agent_id', '?')}] 状态={r.get('status', '?')} merge={r.get('merge', '?')}\n"
            f"任务：{r.get('task', '')}\n"
            f"文件：{files}\n"
            f"摘要：{r.get('summary', '') or '（无）'}\n"
            f"详情：{r.get('detail', '') or '（无）'}")
    if r.get("resumable"):
        text += f"\n没有合并，隔离区还在：可以用 message_agent 让 {r.get('agent_id')} 带着原来的上下文接着做。"
    return text


def _agent_parent():
    """子 Agent 管理工具的调用方：子 Agent 自己不能管别的子 Agent。"""
    from . import session as _session
    cur = _session.current_session()
    if getattr(cur, "is_subagent", False):
        return None, "子 Agent 不能管理子 Agent。"
    return cur, ""


@tool(parse_docstring=True)
def agent_status(agent_ids: list[str] | None = None, wait_seconds: int = 0) -> str:
    """查看后台子 Agent 的进度；跑完的在这里收回结果，完成的合并回项目。

    Args:
        agent_ids: 要看的编号（如 ["a1"]），不给就是全部。
        wait_seconds: 最多等多少秒让它们跑完（0 = 只看一眼，最多 300）。
    """
    parent, refusal = _agent_parent()
    if refusal:
        return refusal
    from . import subagent
    try:
        wait = max(0, min(int(wait_seconds or 0), 300))
    except (TypeError, ValueError):
        wait = 0
    items = subagent.status(parent, agent_ids or None, wait)
    if not items:
        return "这个会话没有派出过子 Agent。"
    parts = []
    for item in items:
        st = item.get("status")
        if st in ("running", "queued"):
            left = item.get("seconds_left")
            parts.append(
                f"\n\n[{item['agent_id']}] {'运行中' if st == 'running' else '排队等名额'}："
                f"{item.get('task', '')}\n已跑 {item.get('rounds', 0)} 轮"
                + (f"，最近调用 {item['last_tool']}" if item.get("last_tool") else "")
                + (f"，离时限还有 {left} 秒" if isinstance(left, int) else "")
                + (f"，还有 {item['inbox']} 条消息没收到" if item.get("inbox") else ""))
        elif st == "collected":
            how = ("已合并回项目" if item.get("merged") else
                   "没合并，可以用 message_agent 续跑" if item.get("resumable") else "没合并")
            parts.append(f"\n\n[{item['agent_id']}] 之前已收回，{how}。")
        elif st == "unknown":
            parts.append(f"\n\n[{item['agent_id']}] 没有这个编号。")
        else:
            parts.append(_format_agent_result(item))
    return "子 Agent 状态：" + "".join(parts)


@tool(parse_docstring=True)
def message_agent(agent_id: str, message: str) -> str:
    """给子 Agent 发消息：在跑的下一步就收到；已结束、没合并的带着原来的上下文在原隔离区里接着做（后台运行）。

    Args:
        agent_id: 子 Agent 编号，如 "a1"。
        message: 要它做什么、改什么，写清楚。
    """
    parent, refusal = _agent_parent()
    if refusal:
        return refusal
    from . import subagent
    return subagent.send(parent, str(agent_id or "").strip(), message)


@tool(parse_docstring=True)
def stop_agent(agent_id: str) -> str:
    """停掉一个在跑的子 Agent，改动不合并、隔离区保留，之后还能用 message_agent 让它接着做。

    Args:
        agent_id: 子 Agent 编号，如 "a1"。
    """
    parent, refusal = _agent_parent()
    if refusal:
        return refusal
    from . import subagent
    return subagent.stop(parent, str(agent_id or "").strip())


def _auto_advance_plan(plan: list) -> None:
    """兜底高亮"当前这一步"：若没有任何步骤在 in_progress 且还有待办，把第一个待办自动
    提升为 in_progress（原地改）。模型常只标 done、跳过 in_progress，导致计划面板永远看不到
    "进行中"高亮、看着像静态清单。这里在单步更新后兜底，保证执行期间总有一步高亮，对齐设计图。
    全部完成（无待办）时不提升——面板如实显示 N/N 完成。模型显式设了某步 in_progress 时也不动。"""
    if any(it.get("status") == "in_progress" for it in plan):
        return
    for it in plan:
        if it.get("status") == "pending":
            it["status"] = "in_progress"
            break


@tool(parse_docstring=True)
def update_plan(plan: str, explanation: str = "", new_task: bool = False) -> str:
    """创建任务计划（3 步以上或要改多个文件的任务，动手前先列）。之后推进进度用 set_step_status 改单步，不要重发整份计划。
    已有计划只能按原文、原顺序推进；改名、增删、重排、清空、开始新任务或回退进度要填 explanation，没有原因的结构变更会被拒绝。

    Args:
        plan: 多行文本，每行一个步骤，行首标记 [ ] 未开始、[~] 进行中、[x] 已完成。
        explanation: 调整原因（需求变化、发现新依赖、用户取消某项……），不是向用户申请确认。
        new_task: 用户提出了完全不相干的新目标时设为 True。
    """
    from . import state
    from . import task_state as _ts
    from . import session as _session_mod

    sess = _session_mod.current_session()
    # 历史压缩摘要曾被模型续接进 plan 参数；摘要不是计划的一部分，硬截断防污染。
    clean_plan = re.split(
        r"\s*\[(?:历史摘要|之前已有摘要|新增对话)\]\s*:?",
        plan or "",
        maxsplit=1,
    )[0]
    items = state.parse_plan(clean_plan)
    if plan and not items:
        return "计划未更新：没有检测到合法 checklist 行，请用 [ ] / [~] / [x] 标记。"
    # 和 set_step_status 同一个规矩：没有进行中的步骤就把第一个待办标成进行中。模型常常列完
    # 计划（全是 [ ]）就直接开干第 1 步、从不标进行中——面板上那一步一直显示待办，消息流里也
    # 插不进它的步骤分段，点面板上的第 1 步滚不过去。Plan 模式只是列计划、还没开干，不标。
    if items and getattr(state, "agent_mode", "act") != "plan":
        _auto_advance_plan(items)

    explanation = explanation.strip()

    # 明确开始新任务（B05）。还没有任务时这只是首次建立，走下面的普通路径，不留撤销记录。
    has_task = isinstance(sess.current_task, dict) and bool(sess.current_task.get("id"))
    if new_task:
        if not explanation:
            return "开始新任务必须填写 explanation 说明切换原因与背景。"
        if not items:
            return "计划未更新：开始新任务至少需要一个计划步骤。"
    if new_task and has_task:
        new_task_obj, _ = _ts.switch_to_new_task(sess, items, explanation)
        _ui = getattr(state, "ui_ref", None)
        if _ui is not None and hasattr(_ui, "show_plan"):
            try:
                _ui.show_plan([dict(it) for it in items])
            except Exception:
                pass
        done = sum(1 for it in items if it["status"] == "done")
        return (
            f"已开启新任务（ID: {new_task_obj['id']}，切换原因: {explanation}）：\n"
            f"进度 {done}/{len(items)} 完成。\n"
            + state.render_plan(items)
        )

    # 同一任务的计划推进或调整（B05）
    current = state.current_plan
    if current and not explanation:
        if [it["text"] for it in items] != [it["text"] for it in current]:
            return (
                "计划未更新：已有步骤的文字、顺序和数量已固定。推进进度请用 "
                "set_step_status；确需增删、改名、重排、清空或开始新任务时，"
                "用 update_plan(plan=完整计划, explanation=具体调整原因)。\n"
                "当前计划保持不变：\n" + state.render_plan(current)
            )
        if any(_plan_status_regresses(old["status"], new["status"])
               for old, new in zip(current, items)):
            return (
                "计划未更新：不能无理由回退已有进度。确需返工时填写 explanation。\n"
                "当前计划保持不变：\n" + state.render_plan(current)
            )
    if items == current:
        return "计划未变化，无需重复更新。\n" + state.render_plan(current)

    # 首次有效计划建立任务身份；已有任务则更新其版本与变动摘要。
    # 任务与计划在同一个快照锁临界区里一起改：save_session 在这把锁内一次取走整份进度，
    # 分两段改的话存盘可能拍到"新任务 + 旧计划"或"任务已建立、计划仍为空"。
    # 结构调整 = 步骤文字/顺序/数量变了，或有进度回退。单纯推进进度不算：它不改原因、
    # 不涨版本——否则推进一步就把上次调整的原因抹成空串，面板和模型都看不到那次为什么改。
    structural = (
        [it["text"] for it in items] != [it["text"] for it in (current or [])]
        or any(_plan_status_regresses(old["status"], new["status"])
               for old, new in zip(current or [], items))
    )
    with sess.snapshot_lock:
        task = getattr(sess, "current_task", None)
        if not isinstance(task, dict) or not task.get("id"):
            if items:
                _ts.create_or_attach_task(sess, plan=items, explanation=explanation)
            else:
                # 清空计划不是"首次有效计划"：没有步骤就不建立任务身份。
                sess.current_plan = items
        else:
            if structural:
                task["last_plan_change_reason"] = explanation
                task["last_plan_change_summary"] = _ts.summarize_plan_change(current, items)
                task["plan_version"] = task.get("plan_version", 1) + 1
            _ts.sync_user_requests(sess)
            sess.current_plan = items

    _ui = getattr(state, "ui_ref", None)
    if _ui is not None and hasattr(_ui, "show_plan"):
        try:
            _ui.show_plan([dict(it) for it in items])
        except Exception:
            pass
    reason = f"调整原因：{explanation}\n" if explanation else ""
    if not items:
        return reason + "计划已清空。"
    done = sum(1 for it in items if it["status"] == "done")
    return reason + f"计划已更新（{done}/{len(items)} 完成）：\n" + state.render_plan(items)


# 模型传的状态词 → 内部状态。容忍中英 / checkbox 字符各种写法。
_STEP_STATUS_ALIASES = {
    "done": "done", "完成": "done", "已完成": "done", "完": "done", "x": "done", "✓": "done", "√": "done",
    # completed 是最常见的写法（OpenAI / Claude 的计划工具都用它），不认的话白多一轮（复测实测）
    "completed": "done", "complete": "done", "finished": "done",
    "in_progress": "in_progress", "进行中": "in_progress", "正在做": "in_progress", "doing": "in_progress",
    "in-progress": "in_progress", "~": "in_progress", "-": "in_progress",
    "pending": "pending", "待办": "pending", "未开始": "pending", "todo": "pending", "": "pending", " ": "pending",
}


def _normalize_step_status(status: str):
    """状态词 → 'done'/'in_progress'/'pending'；不认识返回 None。"""
    return _STEP_STATUS_ALIASES.get(str(status).strip().lower())


def _plan_status_regresses(old: str, new: str) -> bool:
    rank = {"pending": 0, "in_progress": 1, "done": 2}
    return rank[new] < rank[old]


@tool(parse_docstring=True)
def set_step_status(step: int, status: str, explanation: str = "") -> str:
    """改计划里某一步的状态。和这一步的第一个动作放在同一轮发。

    Args:
        step: 步号（1 起，计划面板上的第几行）。
        status: 完成 / 进行中 / 待办（也认 done / in_progress / pending）。
        explanation: 只在回退进度时填（比如测试发现问题要返工）。
    """
    from . import state
    plan = [dict(it) for it in (getattr(state, "current_plan", None) or [])]
    if not plan:
        return "还没有计划。请先用 update_plan 列出完整步骤。"
    try:
        idx = int(step)
    except (TypeError, ValueError):
        return f"步号无效：{step}。请传 1 到 {len(plan)} 之间的整数。"
    if idx < 1 or idx > len(plan):
        return f"步号 {idx} 超出范围（当前计划共 {len(plan)} 步）。"
    s = _normalize_step_status(status)
    if s is None:
        return f"状态无效：{status}。请用 完成 / 进行中 / 待办（或 done / in_progress / pending）。"
    explanation = explanation.strip()
    if _plan_status_regresses(plan[idx - 1]["status"], s) and not explanation:
        return "进度未更新：回退进度需要 explanation 说明返工或调整原因。"
    if plan[idx - 1]["status"] == s:
        return f"第 {idx} 步已经是「{s}」，无需重复更新。"
    plan[idx - 1] = {"text": plan[idx - 1].get("text", ""), "status": s}
    _auto_advance_plan(plan)   # 标完 done 后，自动把下一个待办提为进行中（保证面板始终高亮当前步）
    from . import session as _session_mod
    with _session_mod.current_session().snapshot_lock:
        state.current_plan = plan
    _ui = getattr(state, "ui_ref", None)
    if _ui is not None and hasattr(_ui, "show_plan"):
        try:
            _ui.show_plan([dict(it) for it in plan])
        except Exception:
            pass
    done = sum(1 for it in plan if it["status"] == "done")
    reason = f"调整原因：{explanation}\n" if explanation else ""
    return reason + f"已把第 {idx} 步标为「{s}」（{done}/{len(plan)} 完成）：\n" + state.render_plan(plan)


# ══════════════════════════════════════
# 后台命令管理工具（B10a：数据与操作来自 src/background.py 的统一管理层，
# 归属在创建时冻结；这里只做文案格式化，不解析、不维护并行状态）
# ══════════════════════════════════════


@tool(parse_docstring=True)
def read_background_output(bg_id: str, tail: int = 50) -> str:
    """读一个后台命令最近的输出。

    Args:
        bg_id: run_command(background=True) 返回的 bg_id。
        tail: 读最后多少行，≤0 读全部缓冲（仍有字数上限）。
    """
    snap = _bg.get_snapshot(bg_id, owner_id=_session.current_session().background_owner_id)
    if snap is None:
        return f"未找到后台命令 '{bg_id}'。可用 list_background_commands() 查看所有。"

    head = (f"[{bg_id}] {_background_status(snap)} | {snap['elapsed_s']}s | {snap['command'][:1000]}"
            f" | 会话 {snap['session_id']}\n目录：{(snap['cwd'] or '')[:1000]}\n"
            f"缓冲保留 {len(snap['output_tail'])} 段 / {snap['output_chars']} 字符；"
            f"累计已读 {snap['output_total_lines']} 段 / {snap['output_total_chars']} 字符")

    lines = list(snap["output_tail"])
    if tail > 0 and len(lines) > tail:
        lines = lines[-tail:]
        truncated_hint = f"\n... (仅显示最后 {tail} 行/段，缓冲保留 {len(snap['output_tail'])} 段)"
    else:
        truncated_hint = ""
    notes = []
    if snap["output_truncated"]:
        notes.append(f"缓冲已截断，累计丢弃 {snap['output_dropped_chars']} 字符 / "
                     f"{snap['output_dropped_lines']} 个完整段；以下是保留的尾部")
    if snap["read_error"]:
        notes.append(f"输出读取失败：{snap['read_error']}")
    if snap["process_error"]:
        notes.append(f"进程状态核对失败：{snap['process_error']}")
    if snap["stop_error"]:
        notes.append(f"上次停止操作提示：{snap['stop_error']}")
    if snap["tree_error"]:
        notes.append(f"进程树停止提示：{snap['tree_error']}")
    if not snap["output_complete"]:
        notes.append("输出仍在读取，当前内容可能尚未齐全")
    note_text = ("\n⚠ " + "；".join(notes)) if notes else ""

    body = "".join(lines)
    # 本次返回的节选与注册表丢弃是两件事；入口自己控制预算，避免发送层砍中段。
    allowance = max(0, BG_TOOL_OUTPUT_CHARS - len(head + truncated_hint + note_text) - 100)
    if len(body) > allowance:
        omitted = len(body) - allowance
        body = body[-allowance:] if allowance else ""
        truncated_hint += f"\n[本次只展示尾部，省略 {omitted} 字符；缓冲保留量见上方说明]"
    return head + note_text + "\n" + body + truncated_hint


def _background_status(snap):
    if snap["running"] is None:
        return "状态未知"
    if snap["running"]:
        return "停止中" if snap["stop_in_progress"] else "运行中"
    return f"已退出(码 {snap['exit_code']})"


@tool(parse_docstring=True)
def list_background_commands() -> str:
    """列出本会话的后台命令：bg_id、状态、耗时。"""
    snaps = _bg.list_snapshots(owner_id=_session.current_session().background_owner_id)
    if not snaps:
        return "没有后台命令在运行。"
    rows = []
    for snap in snaps:
        sub = " [子Agent]" if snap["is_subagent"] else ""
        row = (f"  [{snap['bg_id']}] {_background_status(snap)} | {snap['elapsed_s']}s | "
               f"{snap['command'][:300]} | 会话 {snap['session_id']}{sub}")
        if sum(len(item) + 1 for item in rows) + len(row) > BG_TOOL_OUTPUT_CHARS - 100:
            rows.append(f"[本次列表已节选，尚有 {len(snaps) - len(rows)} 项未显示；注册表保留全部运行项]")
            break
        rows.append(row)
    return "后台命令列表:\n" + "\n".join(rows)


@tool(parse_docstring=True)
def stop_background_command(bg_id: str) -> str:
    """停止一个后台命令（连同它起的子进程）。确认退出才算停止；超时或失败会如实说，可以重试。

    Args:
        bg_id: 要停的后台命令。
    """
    result = _bg.stop(bg_id, owner_id=_session.current_session().background_owner_id)
    if not result.get("found"):
        return f"未找到后台命令 '{bg_id}'。"
    if result.get("authorized") is False:
        return f"拒绝停止 [{bg_id}]：它属于其他会话；请切回创建它的会话管理。"
    if result.get("already_exited"):
        how = "此前停止请求后已退出" if result["end_kind"] == _bg.END_STOPPED else "已自行退出"
        return (f"[{bg_id}] 进程{how}（码 {result['exit_code']}，"
                f"运行 {result['elapsed_s']}s），无需停止；记录保留供查看。")
    if result.get("confirmed"):
        notes = [result.get(key) for key in ("stop_error", "tree_error", "read_error") if result.get(key)]
        note = "\n注意：" + "；".join(notes) if notes else ""
        how = "已停止" if result["end_kind"] == _bg.END_STOPPED else "进程已退出"
        return (f"{how} [{bg_id}]: {result['command'][:1000]}（运行 {result['elapsed_s']}s，"
                f"退出码 {result['exit_code']}）；已确认主进程退出，进程树其余成员"
                f"的实际状态未逐一核实。{note}")
    if result.get("in_progress"):
        return f"[{bg_id}] 已有停止操作正在进行，本次等待超时；尚未确认退出，记录保留。"
    err = result.get("stop_error") or result.get("process_error") or ""
    extra = f"停止请求出错：{err[:80]}；" if err else ""
    state_note = "进程状态未知" if result["alive"] is None else "进程仍在运行"
    sent = "终止请求已发出" if result["stop_dispatched"] else "尚未成功发送终止请求"
    return (f"[{bg_id}] {sent}，{result['wait_timeout']}s 内尚未确认退出（{state_note}）；"
            f"{extra}记录已保留，可重试停止或用 read_background_output 查看输出。")


def stop_all_background(wait_timeout: float = 5.0, *, shutdown: bool = False):
    """停止所有后台命令（应用退出时调用）：先全部发停止请求，再统一有界等待。
    等不到的如实记录、记录保留——不把仍存活的进程标成已停止。"""
    snaps = _bg.shutdown(wait_timeout) if shutdown else _bg.stop_all(wait_timeout)
    for snap in snaps:
        if snap["running"] is not False:
            logger.warning(f"退出清理：[{snap['bg_id']}] {snap['command']} "
                           f"未确认退出")
    return snaps


def _locate_symbol(src: str, name: str):
    """在源码里找符号 name 第一次以独立标识符出现的 (line 1-based, col 0-based)；没有→(None, None)。"""
    import re
    m = re.search(rf"\b{re.escape(name)}\b", src)
    if not m:
        return None, None
    line = src.count("\n", 0, m.start()) + 1
    col = m.start() - (src.rfind("\n", 0, m.start()) + 1)
    return line, col


def _locate_all_symbols(src: str, name: str):
    """源码里 name 作为独立标识符出现的所有 (line 1-based, col 0-based)，按出现顺序。
    用于在指定文件内逐个位置尝试解析——首处可能落在注释/字符串里 jedi 解析不到。"""
    import re
    out = []
    for m in re.finditer(rf"\b{re.escape(name)}\b", src):
        line = src.count("\n", 0, m.start()) + 1
        col = m.start() - (src.rfind("\n", 0, m.start()) + 1)
        out.append((line, col))
    return out


def _fmt_jedi_name(n, root):
    """把 jedi Name 格式化成一行：相对路径:行  [类型]  描述。"""
    mp = str(n.module_path) if n.module_path else "?"
    try:
        mp = os.path.relpath(mp, root)
    except Exception:
        pass
    return f"  {mp}:{n.line}  [{n.type}]  {(n.description or '').strip()[:80]}"


def _pick_symbol_pos(src: str, name: str, line: int):
    """在源码里定位符号 name 作为独立标识符的 (行 1-based, 列 0-based)。

    line>0 时优先取该行上的出现；该行没有则退用文件里第一处出现。都没有 → (0, 0)。
    给 LSP 传准确的列，避免旧版 col=0 去查错位置（如行首是别的符号）返回误命中。
    """
    positions = _locate_all_symbols(src, name) if src else []
    if line:
        for ln, lc in positions:
            if ln == line:
                return ln, lc
    if positions:
        return positions[0]
    return 0, 0


def _non_python_nav_hint(path: str, what: str) -> str:
    """LSP 没命中后、jedi 只懂 Python：非 .py 文件给诚实提示，别拿 jedi 去解析出误导性空结果。"""
    return (f"{path} 不是 Python 文件，jedi 降级只支持 Python，无法在此解析{what}。"
            f"装对应语言的 LSP 服务器（typescript-language-server / gopls / rust-analyzer / "
            f"clangd / jdtls）可获得精准导航；否则用 search_files 正则搜{what}。")


@tool(parse_docstring=True)
def find_definition(name: str, path: str = "", line: int = 0) -> str:
    """找符号（函数 / 类 / 变量）的定义位置。比 search_files 准：按语言服务器（LSP / jedi）认作用域、import、继承；都不可用时会提示改用 search_files。

    Args:
        name: 符号名，如 "agent_loop"、"Session"。
        path: 从这个文件里的引用点去跟踪定义；留空在整个项目找。
        line: 符号所在行号（1 起，配合 path 更准）。
    """
    proj_dir = _project_cwd()

    # ── 优先尝试 LSP ──
    _resolved = None
    if path:
        _resolved = _resolve_path(path)
        reject = _subagent_path_rejection(_resolved, "文件")
        if reject:
            return reject
        try:
            with open(_resolved, encoding="utf-8") as _f:
                src = _f.read()
            file_ok = True
        except Exception:
            src = ""
            file_ok = False
        target_line, col = _pick_symbol_pos(src, name, line)
        # 文件能读但符号根本不在里面 → 明确提示（别拿 col=0 去 LSP 瞎查）；
        # 文件读不到（不存在）则不在此拦，落到 jedi 给"读取失败"/降级提示。
        if file_ok and not target_line:
            return (f"在 {path} 里未找到符号 `{name}`；"
                    f"留空 path 可在整个项目搜该符号的定义。")
        if target_line:
            try:
                from . import lsp_client
                resp = lsp_client.definition(name, _resolved, target_line, col)
                if resp:
                    return f"🔎 {name} 的定义（LSP）：\n" + "\n".join(
                        f"  • {loc['file']}:{loc['line']}" for loc in resp)
            except Exception:
                pass  # LSP 不可用，继续降级

    # 非 Python 文件：LSP 没命中就别用 jedi 硬解析（它只懂 Python）
    if path and os.path.splitext(path)[1].lower() not in (".py", ".pyw"):
        return _non_python_nav_hint(path, "定义")

    # ── 降级到 jedi ──
    try:
        import jedi
    except ImportError:
        return ("未安装 jedi（pip install jedi，或装 pyright/pylsp 启用精准代码导航）；"
                "可改用 search_files 正则搜定义。")
    root = proj_dir
    proj = jedi.Project(root)
    names = []
    if path:
        full = _resolved if _resolved else _resolve_path(path)
        reject = _subagent_path_rejection(full, "文件")
        if reject:
            return reject
        try:
            with open(full, encoding="utf-8") as f:
                src = f.read()
        except Exception as e:
            return f"读取 {path} 失败: {e}"
        script = jedi.Script(code=src, path=full, project=proj)
        for ln, col in _locate_all_symbols(src, name):
            names = script.goto(ln, col, follow_imports=True)
            if names:
                break
        if not names:
            return (f"在 {path} 里没找到 `{name}` 的可解析定义"
                    f"（可能只是注释/字符串里提到它，没有真实绑定）；"
                    f"留空 path 可在整个项目搜该符号定义。")
    else:
        names = list(proj.search(name))
        if not names:
            return f"没找到 `{name}` 的定义。"
    return f"`{name}` 的定义（jedi）：\n" + "\n".join(_fmt_jedi_name(n, root) for n in names[:10])


@tool(parse_docstring=True)
def find_references(name: str, path: str = "", line: int = 0) -> str:
    """找符号的所有引用 / 调用处（谁用了它）。按真实绑定找，不误匹配同名。

    Args:
        name: 符号名。
        path: 符号所在文件；留空先定位定义再找引用。
        line: 符号所在行号（1 起，配合 path 更准）。
    """
    proj_dir = _project_cwd()

    # ── 优先尝试 LSP ──
    _resolved = None
    if path:
        _resolved = _resolve_path(path)
        reject = _subagent_path_rejection(_resolved, "文件")
        if reject:
            return reject
        try:
            with open(_resolved, encoding="utf-8") as _f:
                src = _f.read()
            file_ok = True
        except Exception:
            src = ""
            file_ok = False
        target_line, col = _pick_symbol_pos(src, name, line)
        if file_ok and not target_line:
            return (f"在 {path} 里未找到符号 `{name}`；"
                    f"留空 path 可先在项目里定位定义再找引用。")
        if target_line:
            try:
                from . import lsp_client
                resp = lsp_client.references(name, _resolved, target_line, col)
                if resp:
                    return f"🔗 {name} 的引用（LSP，{len(resp)} 处）：\n" + "\n".join(
                        f"  • {loc['file']}:{loc['line']}" for loc in resp)
            except Exception:
                pass  # LSP 不可用，继续降级

    # 非 Python 文件：LSP 没命中就别用 jedi 硬解析（它只懂 Python）
    if path and os.path.splitext(path)[1].lower() not in (".py", ".pyw"):
        return _non_python_nav_hint(path, "引用")

    # ── 降级到 jedi ──
    try:
        import jedi
    except ImportError:
        return ("未安装 jedi（pip install jedi，或装 pyright/pylsp 启用精准代码导航）；"
                "可改用 search_files 正则搜引用。")
    root = proj_dir
    proj = jedi.Project(root)
    refs = []
    if path:
        full = _resolved if _resolved else _resolve_path(path)
        reject = _subagent_path_rejection(full, "文件")
        if reject:
            return reject
        try:
            with open(full, encoding="utf-8") as f:
                src = f.read()
        except Exception as e:
            return f"读取 {path} 失败: {e}"
        script = jedi.Script(code=src, path=full, project=proj)
        for ln, col in _locate_all_symbols(src, name):
            refs = script.get_references(ln, col, include_builtins=False)
            if refs:
                break
        if not refs:
            return (f"在 {path} 里没找到 `{name}` 的可解析引用"
                    f"（可能只是注释/字符串里提到它）；"
                    f"留空 path 可先在全项目定位定义再找引用。")
    else:
        defs = list(proj.search(name))
        if not defs:
            return f"项目里没找到符号 `{name}`，无引用可查。"
        d = defs[0]
        refs = jedi.Script(path=str(d.module_path), project=proj).get_references(
            d.line, d.column, include_builtins=False)
    if not refs:
        return f"没找到 `{name}` 的引用。"
    return f"`{name}` 的引用（jedi，{len(refs)} 处）：\n" + "\n".join(_fmt_jedi_name(n, root) for n in refs[:50])


# ══════════════════════════════════════
# 测试运行工具
# ══════════════════════════════════════


def _parse_pytest_output(stdout: str, elapsed: float = 0.0) -> str:
    """解析 pytest stdout，提取计数 + 失败用例摘要 + 错误详情；
    解析不到则退回末尾 ~2000 字。
    失败时在末尾追加 [REPAIR_INFO] 结构化块，供自动修复循环使用。"""
    lines = stdout.strip().splitlines()

    # ── 计数：从末尾 summary 行抓 passed / failed / error ──
    passed = failed = errors = 0
    m_passed = re.search(r'(\d+)\s+passed', stdout)
    m_failed = re.search(r'(\d+)\s+failed', stdout)
    m_error  = re.search(r'(\d+)\s+error', stdout)
    if m_passed:
        passed = int(m_passed.group(1))
    if m_failed:
        failed = int(m_failed.group(1))
    if m_error:
        errors = int(m_error.group(1))

    has_counts = bool(m_passed or m_failed or m_error)

    # ── 失败用例行：pytest -q 末尾 "FAILED path::test — ErrorType: msg" ──
    failed_lines = []
    for line in reversed(lines):
        stripped = line.strip()
        if stripped.startswith("FAILED "):
            failed_lines.insert(0, stripped)
        elif failed_lines:
            # 遇到非 FAILED 行就停（FAILED 块通常是连续的）
            break

    # ── 提取每个失败用例的短 traceback（--tb=short 输出段） ──
    # pytest --tb=short 格式：
    #   FAILED tests/test_foo.py::test_bar - AssertionError: ...
    #   ====== short test summary =======
    #   或在 stdout 中间有 "____ test_bar ____" 分隔段 + traceback
    error_details: dict[str, str] = {}  # test_id -> 最后几行错误信息
    _tb_section_re = re.compile(r'^_{2,}\s+(.+?)\s+_{2,}$')  # ______ test_bar ______
    _file_line_re = re.compile(r'^\s+(.+\.py):(\d+):\s+in\s+')  # 文件:行号: in func
    _assertion_re = re.compile(r'^[Ee]\s+(.+)$')  # E   AssertionError: ...

    i = 0
    while i < len(lines):
        # 匹配 traceback 段的标题行 "____ test_name ____"
        m = _tb_section_re.match(lines[i])
        if m:
            test_name = m.group(1)
            # 往后扫描几行，找文件:行号 和 E 行
            tb_lines: list[str] = []
            j = i + 1
            while j < len(lines) and j < i + 30:  # 限制扫描范围
                line = lines[j]
                # 遇到下一个段标题或短 summary 行停止
                if _tb_section_re.match(line) and j > i + 1:
                    break
                if line.strip().startswith("FAILED ") or line.strip().startswith("===="):
                    break
                fm = _file_line_re.match(line)
                if fm:
                    tb_lines.append(f"  File {fm.group(1)}:{fm.group(2)}")
                am = _assertion_re.match(line)
                if am:
                    tb_lines.append(f"  {am.group(1)}")
                j += 1
            if tb_lines:
                error_details[test_name] = "\n".join(tb_lines[-4:])  # 最多 4 行
            i = j
            continue
        i += 1

    # ── 无法解析：退回 stdout 末尾 ~2000 字 ──
    if not has_counts and not failed_lines:
        tail = stdout[-2000:] if len(stdout) > 2000 else stdout
        return f"（pytest 输出解析未命中计数/失败行，以下为原始输出尾部）\n{tail}"

    # ── 拼精炼摘要 ──
    time_str = f"（{elapsed:.2f}s）" if elapsed > 0 else ""
    parts = []
    if failed or errors:
        parts.append(f"❌ {failed + errors} failed / {passed} passed{time_str}")
    else:
        parts.append(f"✅ {passed} passed{time_str}，全部通过")

    if failed_lines:
        parts.append("失败用例：")
        for fl in failed_lines[:20]:  # 最多列 20 条
            # "FAILED path::test — ErrorType: msg" 原样展示
            test_info = fl[len("FAILED "):]
            parts.append(f"  - {test_info}")
            # 尝试匹配 traceback 详情
            # test_info 格式："path::test_name — ErrorType: msg"
            test_id = test_info.split(" — ")[0].strip() if " — " in test_info else test_info.strip()
            # 按 test_id 或 test_id 的最后部分（::test_name）匹配
            for key, detail in error_details.items():
                if key == test_id or test_id.endswith(f"::{key}") or key in test_id:
                    parts.append(detail)
                    break
        if len(failed_lines) > 20:
            parts.append(f"  ...（共 {len(failed_lines)} 个失败用例，仅列前 20）")

    # ── [REPAIR_INFO] 结构化块（供自动修复循环解析） ──
    if failed or errors:
        repair_info: list[str] = []
        repair_info.append(f"status=failed|tests={failed + errors}|passed={passed}|errors={errors}")
        for fl in failed_lines[:5]:  # 最多报 5 个
            test_info = fl[len("FAILED "):]
            repair_info.append(f"test: {test_info}")
        parts.append("\n[REPAIR_INFO]")
        parts.append("\n".join(repair_info))
        parts.append("[/REPAIR_INFO]")
        parts.append("\n（用 read_file 打开对应文件定位修复）")

    return "\n".join(parts)


def _resolve_python():
    """挑一个真 Python 解释器跑 pytest（不是裸 sys.executable）：
    ① 项目内 venv（.venv/venv/env）——最贴合被测项目的依赖
    ② 开发期（非 frozen）用 sys.executable（应用自己的 Python，跟项目同环境时正好）
    ③ 系统 PATH 上的 python/python3
    打包(frozen)后 sys.executable=灵犀.exe、`-m pytest` 跑不了，故 frozen 下跳过 ②。"""
    root = _project_cwd()
    bindir = "Scripts" if os.name == "nt" else "bin"
    pyname = "python.exe" if os.name == "nt" else "python"
    for venv in (".venv", "venv", "env"):
        cand = os.path.join(root, venv, bindir, pyname)
        if os.path.isfile(cand):
            return cand
    if not getattr(sys, "frozen", False):
        return sys.executable
    return shutil.which("python") or shutil.which("python3") or sys.executable


def _evidence_now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _first_lines(text: str, limit: int = 3) -> str:
    """摘要只留前几行：完整输出已经在 chat_history 里，结果卡不该再存一份。"""
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    return "\n".join(lines[:limit])


def _record_run_evidence(**fields):
    """把一条真实执行记录写进当前会话的验证状态（拿不到会话时静默跳过）。

    `t0` 传 perf 起点，这里换算成毫秒——调用方不必各自算一遍。
    `run_id` 从当前会话的运行记录取，不让调用方去猜自己属于哪一轮。
    """
    from .verification import record_evidence as _rec
    t0 = fields.pop("t0", None)
    if t0 is not None and "duration_ms" not in fields:
        fields["duration_ms"] = int((time.time() - t0) * 1000)
    try:
        sess = _session.current_session()
        run = getattr(sess, "last_run", None)
        if isinstance(run, dict) and not fields.get("run_id"):
            fields["run_id"] = run.get("id") or ""
        task = getattr(sess, "current_task", None)
        if isinstance(task, dict) and not fields.get("task_id"):
            fields["task_id"] = task.get("id") or ""
        return _rec(sess.verification, **fields)
    except Exception as e:
        logger.debug(f"记录验证证据失败（已忽略）: {e}")
        return None


class _TestsStopped(Exception):
    """跑测试期间用户点了停止（停止键，或后台任务面板里停这一条），测试进程树已经杀掉。"""


_TEST_STOP_POLL_S = 0.2   # 跑测试时多久看一次停止标志


def _run_test_process(argv, *, cwd, env, timeout):
    """跑测试进程，等同 subprocess.run(capture_output=True)，另外两件事：

    - 跑的时候每 _TEST_STOP_POLL_S 秒看一次停止标志。subprocess.run 会一直阻塞到进程退出：
      全量测试一跑就是几分钟，期间点停止什么都不会发生，worker 还占着这条会话；
    - 登记进后台任务面板：看得到命令、走秒和实时输出，能单独停这一条（对话照常往下走）。
      原来跑着的测试只在对话里有一张一动不动的卡片，面板里找不到。

    超时抛 subprocess.TimeoutExpired（和 run 一样），用户停止抛 _TestsStopped。"""
    import threading
    proc = subprocess.Popen(
        argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace", env=env,
    )
    bg_id = _register_test_process(argv, proc, cwd)
    out: list[str] = []
    err: list[str] = []
    readers = [threading.Thread(target=_pump_test_output, args=(pipe, sink, bg_id), daemon=True)
               for pipe, sink in ((proc.stdout, out), (proc.stderr, err))]
    for reader in readers:
        reader.start()
    deadline = time.time() + timeout
    stopped = timed_out = False
    while proc.poll() is None:
        if getattr(state, "stop_flag", False):
            stopped = True
        elif time.time() >= deadline:
            timed_out = True
        else:
            time.sleep(_TEST_STOP_POLL_S)
            continue
        if bg_id is not None:
            _bg.stop(bg_id, wait_timeout=5.0)
        else:
            _kill_proc_tree(proc)
        break
    for reader in readers:
        reader.join(5)        # 杀不干净的孙进程可能还拿着管道：最多等几秒，不为收尾卡住
    if bg_id is not None:
        snap = _bg.get_snapshot(bg_id)
        stopped = stopped or bool(not timed_out and snap and snap.get("stop_requested"))
        _bg.finish_output(bg_id)
    if stopped:
        raise _TestsStopped()
    if timed_out:
        raise subprocess.TimeoutExpired(argv, timeout)
    return subprocess.CompletedProcess(argv, proc.returncode, "".join(out), "".join(err))


def _register_test_process(argv, proc, cwd):
    """登记进后台任务注册表，返回 bg_id；登记不上（应用正在退出等）返回 None，测试照跑。"""
    try:
        sess = _session.current_session()
        project = sess.project
        if project is _session._UNSET:
            project = state.current_project
        # 面板的命令列很窄：解释器的完整路径占满一列，看不出跑的是 pytest
        label = subprocess.list2cmdline([os.path.basename(argv[0]), *argv[1:]])
        return _bg.start(label, proc, cwd=cwd, project=project,
                         spawn_reader=False, external_output=True,
                         **_bg.capture_session_identity(sess))
    except _bg.BackgroundStartError as exc:
        return exc.bg_id      # 登记上了但随即被停（应用正在退出）：照样按它的停止状态收尾
    except Exception as exc:
        logger.debug(f"跑测试没登记进后台任务面板（照常跑）: {exc}")
        return None


def _pump_test_output(pipe, sink, bg_id):
    """读一个管道：完整输出留给摘要，同时一行行喂给后台任务面板。"""
    try:
        for line in pipe:
            sink.append(line)
            if bg_id is not None:
                _bg.append_output(bg_id, line)
    except (OSError, ValueError):
        pass                  # 进程被杀、管道被关
    finally:
        with contextlib.suppress(Exception):
            pipe.close()


def _tests_stopped(checker, argv, cwd, started, t0) -> str:
    """用户停止了测试：如实记下"没跑完"，这次不算通过也不算失败。"""
    why = "用户停止了测试，没有跑完"
    _record_run_evidence(kind="tests", checker=checker, argv=argv, cwd=cwd,
                         started_at=started, t0=t0, exit_code=None, status="cancelled",
                         summary=why, reason="用户停止")
    with contextlib.suppress(Exception):
        _v_mark_tests(_session.get_verification(), None, why)
    # 在面板里停这一条时对话还会往下走：模型看到"没结果"的第一反应是再跑一遍
    return (f"{why}（跑了 {time.time() - t0:.0f} 秒），没有结果。是用户主动停的："
            "别马上重跑同一批测试，先说明情况、问用户下一步。")


@tool(parse_docstring=True)
def run_tests(path: str = "", k: str = "", timeout: int = 300) -> str:
    """跑项目测试，返回通过 / 失败数和失败的位置、摘要。自动认测试工具（pytest、npm / pnpm / yarn test、Maven / Gradle、go test、cargo test、dotnet test）；认不出的项目用 run_command 跑它自己的测试命令。

    Args:
        path: 测试文件或目录（相对项目根），多个用空格隔开；留空跑全部。
        k: 按名字筛用例（pytest -k / jest -t / go test -run 等）。
        timeout: 超时秒数。
    """
    from . import test_runners as _tr
    run_cwd = _shell_cwd()
    reject = _subagent_command_rejection("pytest", run_cwd)
    if reject:
        return reject

    # ── path 安全校验：_resolve_path + commonpath 防逃逸（同 code_map） ──
    # 可以给多个路径（空格隔开）：模型常写 "a.py b.py"，整串当成一个路径交给 pytest 会找不到、
    # 退出码 4，结果卡还会把它记成一次失败。整串本身就是存在的路径（目录名带空格）时不拆。
    paths = []
    if path:
        root = os.path.realpath(_project_cwd())
        parts = [path] if os.path.exists(_resolve_path(path)) else path.split()
        for part in parts:
            resolved = _resolve_path(part)
            try:
                inside = os.path.commonpath([os.path.realpath(resolved), root]) == root
            except ValueError:
                inside = False
            if not inside:
                return "失败：路径超出项目范围，不允许（不能用 .. 逃出项目根）"
            paths.append(resolved)

    # ── 认测试工具（frozen 下 sys.executable=exe 不能用，pytest 的解释器见 _resolve_python）──
    runner, why = _tr.detect(run_cwd, _project_cwd(), paths, k, python=_resolve_python())
    if runner is None:
        _record_run_evidence(kind="tests", checker="tests", argv=None, cwd=run_cwd,
                             started_at=_evidence_now(), t0=time.time(), exit_code=None,
                             status="not_run", summary=why, reason=why)
        with contextlib.suppress(Exception):
            _v_mark_tests(_session.get_verification(), None, why)
        return f"没有跑测试：{why}。"
    if runner.name != "pytest":
        return _run_other_tests(runner, timeout)
    cmd = runner.argv

    # ── 执行 ──
    # 每条退出路径都要留一条**真实**证据：跑没跑起来、退了什么码、花了多久。
    # 早先这里只有布尔 + 原因，结果卡据此说不出"pytest 根本没装"和"测试跑完挂了"的区别。
    started = _evidence_now()
    t0 = time.time()
    # 测试不该在用户桌面上弹窗口：Qt 起不来时还会弹一个模态错误框，点掉之前测试进程一直卡着
    test_env = {**os.environ}
    test_env.setdefault("QT_QPA_PLATFORM", "offscreen")
    # 后台任务面板里的实时输出：管道下 pytest 默认整块缓冲，跑完前面板里什么都看不到
    test_env.setdefault("PYTHONUNBUFFERED", "1")
    try:
        result = _run_test_process(cmd, cwd=run_cwd, env=test_env, timeout=timeout)
        elapsed = time.time() - t0
    except _TestsStopped:
        return _tests_stopped("pytest", cmd, run_cwd, started, t0)
    except FileNotFoundError:
        _record_run_evidence(kind="tests", checker="pytest", argv=cmd, cwd=run_cwd,
                             started_at=started, t0=t0, exit_code=None, status="not_run",
                             summary="pytest 未安装或找不到", reason="未找到可执行文件")
        with contextlib.suppress(Exception):
            _v_mark_tests(_session.get_verification(), None, "pytest 未安装或找不到")
        return "pytest 未安装或找不到，请先运行 `pip install pytest` 安装。"
    except subprocess.TimeoutExpired:
        _record_run_evidence(kind="tests", checker="pytest", argv=cmd, cwd=run_cwd,
                             started_at=started, t0=t0, exit_code=None, status="timeout",
                             summary=f"测试超时（>{timeout}s）", reason="超时被终止")
        with contextlib.suppress(Exception):
            _v_mark_tests(_session.get_verification(), None, f"测试超时（>{timeout}s）")
        return f"测试超时（>{timeout}s），可能有用例卡住，请检查或增大 timeout。"
    except Exception as e:
        _record_run_evidence(kind="tests", checker="pytest", argv=cmd, cwd=run_cwd,
                             started_at=started, t0=t0, exit_code=None, status="error",
                             summary=f"运行 pytest 失败: {e}", reason=str(e))
        with contextlib.suppress(Exception):
            _v_mark_tests(_session.get_verification(), None, f"运行 pytest 失败: {e}")
        return f"运行 pytest 失败: {e}"

    # ── 解析输出 ──
    stdout = result.stdout or ""
    stderr = result.stderr or ""

    # pytest 没装时 stderr 里会有 "No module named pytest"
    if stderr and "No module named pytest" in stderr:
        # 解释器起来了但模块不在 → 仍然是"没跑起来"，不是"测试失败"。
        # 注意这里有真实退出码，照实记，不抹成 None。
        _record_run_evidence(kind="tests", checker="pytest", argv=cmd, cwd=run_cwd,
                             started_at=started, t0=t0, exit_code=result.returncode,
                             status="not_run", summary="pytest 未安装", reason="No module named pytest")
        with contextlib.suppress(Exception):
            _v_mark_tests(_session.get_verification(), None, "pytest 未安装")
        return "pytest 未安装，请先运行 `pip install pytest` 安装。"

    summary = _parse_pytest_output(stdout, elapsed)

    # pytest 的 warning/提示信息单独附加（有的话挺有用）
    warning_lines = []
    for line in (stderr or "").strip().splitlines():
        if "warning" in line.lower() or "Warning" in line:
            warning_lines.append(line)
    if warning_lines and len("\n".join(warning_lines)) < 500:
        summary += "\n\n⚠️ pytest warnings:\n" + "\n".join(warning_lines[:10])

    # ── 输出截断防爆 ──
    if len(summary) > 6000:
        summary = summary[:6000] + "\n... [输出已截断，超过 6000 字]"

    # ── 标记验证状态：测试已执行 ──
    # pytest 退出码 5 = "没收集到任何用例"。它既不是通过也不是失败：一个测试都没跑，
    # 说 "已执行检查通过" 会让用户以为代码被测过了。
    # 退出码 4 = pytest 用法错误（参数 / 路径不对）：同样一个测试都没跑，不能记成"测试失败"。
    if result.returncode == 0:
        _status, _reason = "passed", ""
    elif result.returncode == 5:
        _status, _reason = "not_run", "没有收集到任何测试用例"
    elif result.returncode == 4:
        _status, _reason = "not_run", "pytest 用法错误（参数或路径不对），测试没有跑"
        summary = f"{_reason}（退出码 4）。\n\n" + summary
    else:
        _status, _reason = "failed", ""
    # 不带筛选跑、一个用例都没收集到 = 项目里没有测试。前端脚本的改动这时可以改用
    # 浏览器检查验证（verification._browser_instead_of_tests）；带了 path / k 的不算，
    # 那只说明筛选条件没选中东西。
    _no_tests = result.returncode == 5 and not paths and not k
    _record_run_evidence(kind="tests", checker="pytest", argv=cmd, cwd=run_cwd,
                         started_at=started, t0=t0, exit_code=result.returncode,
                         status=_status, summary=_first_lines(summary), reason=_reason,
                         no_tests=_no_tests)
    with contextlib.suppress(Exception):
        if _status == "not_run":
            _v_mark_tests(_session.get_verification(), None, _reason, no_tests=_no_tests)
        else:
            # root：这次测试**实际**在哪个目录跑（run_cwd 跟随 cd）。按目录记着的义务
            # 只能被覆盖到那个目录的测试了结——别处的一次绿灯不能替它背书。
            _v_mark_tests(_session.get_verification(), result.returncode == 0, root=run_cwd)

    return summary


def _run_other_tests(runner, timeout: int) -> str:
    """跑 pytest 以外的测试工具（npm / maven / gradle / go / cargo / dotnet）。

    结论只看退出码：0 = 通过，其余 = 没通过。各家的输出格式五花八门，这里不逐家解析计数，
    只把"一共几个、挂了几个"那几行摘到前面，再附上输出末尾——失败在哪模型自己看得懂。
    """
    from . import test_runners as _tr
    started = _evidence_now()
    t0 = time.time()
    # CI=true：jest / vitest 等在交互终端里会进 watch 模式一直不退出
    env = {**os.environ, "CI": "true"}
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        result = _run_test_process(runner.argv, cwd=runner.cwd, env=env, timeout=timeout)
    except _TestsStopped:
        return _tests_stopped(runner.name, runner.argv, runner.cwd, started, t0)
    except FileNotFoundError:
        why = f"{runner.name} 找不到可执行文件"
        _record_run_evidence(kind="tests", checker=runner.name, argv=runner.argv, cwd=runner.cwd,
                             started_at=started, t0=t0, exit_code=None, status="not_run",
                             summary=why, reason=why)
        with contextlib.suppress(Exception):
            _v_mark_tests(_session.get_verification(), None, why)
        return f"没有跑测试：{why}。"
    except subprocess.TimeoutExpired:
        why = f"测试超时（>{timeout}s）"
        _record_run_evidence(kind="tests", checker=runner.name, argv=runner.argv, cwd=runner.cwd,
                             started_at=started, t0=t0, exit_code=None, status="timeout",
                             summary=why, reason="超时被终止")
        with contextlib.suppress(Exception):
            _v_mark_tests(_session.get_verification(), None, why)
        return f"{why}，可能有用例卡住，请检查或增大 timeout。"
    except Exception as e:
        _record_run_evidence(kind="tests", checker=runner.name, argv=runner.argv, cwd=runner.cwd,
                             started_at=started, t0=t0, exit_code=None, status="error",
                             summary=f"运行 {runner.name} 失败: {e}", reason=str(e))
        with contextlib.suppress(Exception):
            _v_mark_tests(_session.get_verification(), None, f"运行 {runner.name} 失败: {e}")
        return f"运行 {runner.name} 失败: {e}"

    output = (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")
    summary = _tr.summarize(runner.name, output, result.returncode, time.time() - t0)
    if len(summary) > 6000:
        summary = summary[:6000] + "\n... [输出已截断，超过 6000 字]"
    passed = result.returncode == 0
    _record_run_evidence(kind="tests", checker=runner.name, argv=runner.argv, cwd=runner.cwd,
                         started_at=started, t0=t0, exit_code=result.returncode,
                         status="passed" if passed else "failed", summary=_first_lines(summary))
    with contextlib.suppress(Exception):
        _v_mark_tests(_session.get_verification(), passed, root=runner.cwd)
    return summary


def _record_command_test_result(command: str, cwd: str, returncode: int, output: str, t0: float) -> None:
    """run_command 跑的若是一次测试（pytest / npm test / mvn test / go test ……），它的退出码
    同样算测试结果：以前只认 run_tests，模型自己跑 `mvn test` 通过了也不算，
    非 Python 项目的任务因此永远停在"尚未运行测试"。"""
    from . import test_runners as _tr
    hit = _tr.recognize(command, cwd)
    if hit is None:
        return
    name, where = hit
    if name == "pytest" and returncode in (4, 5):
        status, passed = "not_run", None
        reason = "没有收集到任何测试用例" if returncode == 5 else "pytest 用法错误（参数或路径不对），测试没有跑"
    else:
        status, passed, reason = ("passed" if returncode == 0 else "failed"), returncode == 0, ""
    _record_run_evidence(kind="tests", checker=name, argv=None, command=command, cwd=where,
                         started_at=_evidence_now(), t0=t0, exit_code=returncode, status=status,
                         summary=_first_lines(_tr.summarize(name, output, returncode, time.time() - t0)),
                         reason=reason)
    with contextlib.suppress(Exception):
        if passed is None:
            _v_mark_tests(_session.get_verification(), None, reason)
        else:
            _v_mark_tests(_session.get_verification(), passed, root=where)


# ══════════════════════════════════════
# 自我校验闭环：静态检查（lint/语法），编辑后自动回灌错误给模型自修
# ══════════════════════════════════════


def _bundled_ruff():
    """打包随 app 发的 ruff 可执行文件（onefile 在 _MEIPASS、onedir 在 exe 旁）。
    见 lingxi.spec 的 _ruff_datas。没有返回 None。"""
    name = "ruff.exe" if os.name == "nt" else "ruff"
    bases = [getattr(sys, "_MEIPASS", None)]
    if getattr(sys, "frozen", False):
        bases.append(os.path.dirname(sys.executable))
    for base in bases:
        if base:
            p = os.path.join(base, name)
            if os.path.isfile(p):
                return p
    return None


# 类型检查只保留这些高信号错误码：都是"用错了 API / 参数 / 名字"，几乎不误报。
# 刻意排除 attr-defined / union-attr / var-annotated / index 等——它们在动态代码
# （state 代理、langchain 动态属性等）上会狂误报，否则模型会去追一堆不存在的问题。
_TYPE_ERROR_CODES = ("call-arg", "call-overload", "name-defined",
                     "arg-type", "return-value", "valid-type")


def _run_code_check(full_path: str, *, record: bool = True):
    """对单个文件跑静态检查。返回 (issues, checker, metas)：
    - checker=None → 没有可用检查器（不支持的语言且没配 check_command）
    - issues=""    → 检查通过、无问题
    - issues=非空  → 问题文本（file:line: 说明）
    - metas        → **每个实际跑过的检查器各一条**执行事实（argv/cwd/退出码/耗时/状态）

    Python：ruff（F/E9 正确性+语法）+ mypy 类型检查（高信号错误码，抓臆造 API/参数错），
    两者结果合并。没装 ruff 退化到 py_compile；没装 mypy 则跳过类型检查。
    其它语言走 config 的 check_command。

    metas 是**列表**而不是一条合并记录：Python 文件可能同时跑了 ruff 和 mypy，
    合成一条就说不出"ruff 过了、mypy 超时"这种常见组合，而那恰恰是用户最需要看清的。
    `record=True` 时顺手把它们写进当前会话的验证证据。"""
    from .config import CHECK_COMMAND
    ext = os.path.splitext(full_path)[1].lower()
    cwd = _shell_cwd()

    def _finish(issues, checker, metas):
        if record:
            for meta in metas:
                _record_run_evidence(kind="check", path=_norm_vpath(full_path), **meta)
        return issues, checker, metas

    # 其它语言：用户自定义命令（shell 执行，{file} 占位；路径加引号，见 _fill_file_placeholder）
    if CHECK_COMMAND:
        command = _fill_file_placeholder(CHECK_COMMAND, full_path)
        if command is None:
            # 当成"没有可用检查器"，不记成检查没通过（那会把完成闸门卡在一个和代码无关的原因上）
            logger.warning(f"文件路径里有 shell 不能安全引用的字符，跳过 check_command: {full_path}")
            return _finish(None, None, [])
        issues, checker, meta = _run_check_subprocess(command, cwd, True, "check_command")
        return _finish(issues, checker, [meta] if meta else [])

    if ext not in (".py", ".pyi"):
        return _finish(None, None, [])

    ruff_issues, ruff_checker, ruff_meta = _run_ruff_check(full_path, cwd)
    type_issues, type_checker, type_meta = _run_type_check(full_path, cwd)

    parts = [p for p in (ruff_issues, type_issues) if p]
    checkers = [c for c in (ruff_checker, type_checker) if c]
    metas = [m for m in (ruff_meta, type_meta) if m]
    return _finish("\n".join(parts), ("+".join(checkers) if checkers else None), metas)


def _run_ruff_check(full_path: str, cwd):
    """ruff（F/E9）单文件检查，返回 (issues, checker)。
    打包后 sys.executable=exe，-m ruff 跑不了，所以 frozen 下只认独立二进制（ruff 自包含 exe）；
    开发期才用 sys.executable -m ruff（不看 PATH 最稳）。都没有 → 内置 compile() 查语法。"""
    import importlib.util
    frozen = getattr(sys, "frozen", False)
    bundled = _bundled_ruff()
    ruff_cmd = None
    if bundled:
        ruff_cmd = [bundled, "check", "--select", "F,E9", full_path]
    elif not frozen and importlib.util.find_spec("ruff") is not None:
        ruff_cmd = [sys.executable, "-m", "ruff", "check", "--select", "F,E9", full_path]
    elif shutil.which("ruff"):
        ruff_cmd = [shutil.which("ruff"), "check", "--select", "F,E9", full_path]
    if ruff_cmd:
        return _run_check_subprocess(ruff_cmd, cwd, False, "ruff")
    # 进程内兜底：没有 argv、没有退出码，状态照实反映检查结论。
    started = _evidence_now()
    t0 = time.time()
    issues = _py_syntax_check(full_path)
    meta = {"checker": "py_compile", "argv": None, "command": "", "cwd": cwd,
            "started_at": started, "duration_ms": int((time.time() - t0) * 1000),
            "exit_code": None, "status": "failed" if issues else "passed",
            "reason": "进程内 compile() 检查，无退出码",
            "summary": _first_lines(issues)}
    return issues, "py_compile", meta


def _run_type_check(full_path: str, cwd):
    """mypy 单文件类型检查，只保留 _TYPE_ERROR_CODES 里的高信号错误码。
    返回 (issues, "mypy")；无命中 → ("", "mypy")；没装 mypy / 开关关 → (None, None) 静默跳过。"""
    from .config import TYPE_CHECK_AFTER_EDIT
    if not TYPE_CHECK_AFTER_EDIT:
        return None, None, None   # 开关关掉 = 用户没打算跑，不留证据
    import importlib.util
    frozen = getattr(sys, "frozen", False)
    base = None
    if not frozen and importlib.util.find_spec("mypy") is not None:
        base = [sys.executable, "-m", "mypy"]
    elif shutil.which("mypy"):
        base = [shutil.which("mypy")]
    if not base:
        # 没装 mypy：跳过类型检查，不影响 ruff 结果。**不留证据**——
        # 留一条 not_run 会让结果卡列出一个用户根本没打算用的检查器。
        return None, None, None
    cmd = base + [
        "--check-untyped-defs", "--ignore-missing-imports", "--follow-imports=silent",
        "--no-error-summary", "--no-color-output", "--show-error-codes",
        "--hide-error-context", "--no-pretty", full_path,
    ]
    started = _evidence_now()
    t0 = time.time()

    def _meta(status, exit_code, reason="", summary=""):
        return {"checker": "mypy", "argv": list(cmd), "command": "", "cwd": cwd,
                "started_at": started, "duration_ms": int((time.time() - t0) * 1000),
                "exit_code": exit_code, "status": status, "reason": reason,
                "summary": summary}

    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=90,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None, None, _meta("timeout", None, "类型检查超时（>90s）")
    except Exception as e:
        return None, None, _meta("not_run", None, str(e))
    out = (r.stdout or "") + (r.stderr or "")
    base_name = os.path.basename(full_path)
    kept = []
    for line in out.splitlines():
        if " error:" not in line:
            continue
        if not any(f"[{c}]" in line for c in _TYPE_ERROR_CODES):
            continue
        kept.append(line.replace(full_path, base_name).strip())
    if not kept:
        # **"筛完没剩下东西" 不等于 "检查跑成功了"。**
        # mypy 的退出码：0=干净，1=有错（可能全被我们的高信号筛选滤掉了），
        # ≥2=致命错误（语法错、用法错、崩溃）——那时它根本没完成分析，
        # 报成 passed 会让卡片说"检查通过"，而文件其实连语法都不对。
        if r.returncode >= 2:
            detail = _first_lines(out.strip()) or f"mypy 以退出码 {r.returncode} 中止"
            return None, None, _meta("error", r.returncode,
                                     reason="mypy 未能完成分析", summary=detail)
        # 退出码 0 / 1 且筛选后无高信号问题：按我们的判据算通过。
        # 退出码照实记，不一致时用户能自己看出是被筛掉的低信号错误。
        return "", "mypy", _meta("passed", r.returncode)
    issues = "\n".join(kept[:15])
    return issues, "mypy", _meta("failed", r.returncode, summary=_first_lines(issues))


# cmd.exe 里双引号挡不住的：% 照样展开环境变量，" 会提前结束引号（Windows 文件名本来就不许有 "）
_CMD_UNQUOTABLE = re.compile(r'["%\r\n]')


def _fill_file_placeholder(template: str, path: str):
    """把检查命令里的 {file} 换成**加了引号**的路径；路径里有引号挡不住的字符时返回 None。

    以前直接把路径原样替换进去再交给 shell：文件名带空格就跑错文件，带 & 之类的字符还能
    拼出另一条命令。用户自己在配置里写了 "{file}" / '{file}' 的，先去掉那层引号再统一加。
    """
    if os.name == "nt":
        if _CMD_UNQUOTABLE.search(path or ""):
            return None
        quoted = f'"{path}"'
    else:
        import shlex
        quoted = shlex.quote(path)
    template = re.sub(r"([\"'])\{file\}\1", "{file}", template or "")
    return template.replace("{file}", quoted)


def _run_check_subprocess(cmd, cwd, use_shell, checker):
    """跑一个检查命令，返回 (issues, checker, meta)。退出码 0 = 通过("")；非 0 = 问题文本。

    `meta` 是这次执行的**事实**：argv / cwd / 退出码 / 耗时 / 状态，供结果卡使用。
    起不来（找不到命令、超时）时 `issues` 和 `checker` 都是 None——调用方据此降级，
    而 meta 里 `status` 明确是 not_run / timeout，**退出码留 None，绝不填 0**。
    """
    started = _evidence_now()
    t0 = time.time()

    def _meta(status, exit_code, reason="", summary=""):
        return {"checker": checker, "argv": None if use_shell else list(cmd),
                "command": cmd if use_shell else "", "cwd": cwd, "started_at": started,
                "duration_ms": int((time.time() - t0) * 1000),
                "exit_code": exit_code, "status": status, "reason": reason,
                "summary": summary}

    try:
        r = subprocess.run(
            cmd, cwd=cwd, shell=use_shell, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=60,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return None, None, _meta("timeout", None, "检查超时（>60s）")
    except Exception as e:
        return None, None, _meta("not_run", None, str(e))
    if r.returncode == 0:
        return "", checker, _meta("passed", r.returncode)
    out = ((r.stdout or "") + ("\n" + r.stderr if r.stderr else "")).strip()
    if len(out) > 2000:
        out = out[:2000] + "\n... [检查输出已截断]"
    issues = out or f"{checker} 返回非零退出码（无输出）"
    return issues, checker, _meta("failed", r.returncode, summary=_first_lines(issues))


def _py_syntax_check(full_path):
    """用内置 compile() 在进程内查 Python 语法错（不起子进程，打包后也能用）。
    通过返回 ""；语法错返回 "文件:行: SyntaxError: ..."；读不了文件返回 ""（不打扰）。"""
    try:
        with open(full_path, "r", encoding="utf-8") as f:
            src = f.read()
    except Exception:
        return ""
    try:
        compile(src, full_path, "exec")
        return ""
    except SyntaxError as e:
        return f"{os.path.basename(full_path)}:{e.lineno or '?'}: SyntaxError: {e.msg}"
    except Exception as e:
        return f"{os.path.basename(full_path)}: 语法检查失败: {e}"


def _auto_check_suffix(full_path: str, before: str | None = None) -> str:
    """编辑/写入成功后自动校验，返回追加到工具结果的提示串。
    无问题 / 不支持的语言 / 开关关闭 → 返回 ""（不打扰）。

    before：改之前的文件内容（新建文件为 None）。非 Python 语言没有配 check_command 时，用它比出
    这次编辑**新出现**的语法错误（static_checks.syntax_hints，tree-sitter）——只提示、不记成检查没通过：
    解析器偶尔不认合法的新写法，记成失败会把完成闸门卡死。编译 / 类型检查慢（tsc、cargo、mvn
    动辄十几秒），不在每次编辑后跑，由 check_code 做。"""
    from .config import AUTO_CHECK_AFTER_EDIT
    if not AUTO_CHECK_AFTER_EDIT:
        return ""
    try:
        issues, checker, _ = _run_code_check(full_path)
    except Exception:
        return ""
    if checker:
        _mark_current_check(full_path, not bool(issues), checker)
    elif os.path.splitext(full_path)[1].lower() in {
        ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".java", ".go", ".rs",
        ".c", ".h", ".cpp", ".hpp", ".cs", ".rb", ".php", ".swift",
        ".kt", ".kts", ".vue", ".svelte",
    }:
        _mark_current_check(full_path, None, "")
    if not checker:
        return _syntax_hint_suffix(full_path, before)
    if not issues:
        return ""
    return f"\n\n⚠️ 自动校验（{checker}）发现问题，请修复后再继续：\n{issues}"


def _syntax_hint_suffix(full_path: str, before: str | None) -> str:
    from . import static_checks
    try:
        with open(full_path, "r", encoding="utf-8", errors="replace") as f:
            after = f.read()
    except OSError:
        return ""
    return static_checks.syntax_hints(full_path, before, after)


def _parse_patch(content: str):
    """解析 patch 字符串，返回 (operations, errors)。

    每个 operation 是 dict:
      {"action": "add"|"update"|"delete", "path": str, "content": str,
       "hunks": [{"hint": str, "lines": [str]}] (update only),
       "new_lines": [str] (add only)}
    errors 是 list[str]。
    """
    raw_lines = content.split("\n")
    if raw_lines and raw_lines[-1] == "":
        raw_lines = raw_lines[:-1]

    if not any(ln.startswith("*** Begin Patch") for ln in raw_lines):
        return [], ["缺少 *** Begin Patch 标记"]

    operations = []
    errors = []
    current_op = None

    for line in raw_lines:
        sline = line.strip()

        # 整体开始/结束标记（忽略）
        if sline == "*** Begin Patch":
            continue
        if sline == "*** End Patch":
            break

        if sline.startswith("*** Update File:"):
            path = sline[len("*** Update File:"):].strip()
            current_op = {"action": "update", "path": path, "hunks": []}
            operations.append(current_op)
        elif sline.startswith("*** Add File:"):
            path = sline[len("*** Add File:"):].strip()
            current_op = {"action": "add", "path": path, "new_lines": []}
            operations.append(current_op)
        elif sline.startswith("*** Delete File:"):
            path = sline[len("*** Delete File:"):].strip()
            current_op = {"action": "delete", "path": path}
            operations.append(current_op)
        elif sline.startswith("***"):
            errors.append(f"无法识别的文件操作: {sline}")
        elif current_op is not None and current_op["action"] == "update":
            if line.startswith("@@"):
                hint = line[2:].strip()
                current_op["hunks"].append({"hint": hint, "lines": []})
            elif current_op["hunks"]:
                current_op["hunks"][-1]["lines"].append(line)
            else:
                if line and not line.startswith(" "):
                    errors.append(f"在 hunk 头 (@@) 之前遇到非上下文行: {line}")
                current_op.setdefault("_preamble", []).append(line)
        elif current_op is not None and current_op["action"] == "add":
            if line.startswith("+"):
                current_op["new_lines"].append(line[1:])
            elif not line.strip():
                pass
            else:
                current_op["new_lines"].append(line)

    return operations, errors


@tool(parse_docstring=True)
def apply_patch(patch: str) -> str:
    """一次改多个文件、或一个文件多处（可同时新建 / 修改 / 删除）。先整体校验再写入；任何一处定位失败或路径非法就整个中止、不改任何文件；写入失败会回滚并报告。改完自动跑静态检查。

    格式（靠上下文定位，不用行号）：
    *** Begin Patch
    *** Update File: src/utils.py
    @@
     def greet(name):
    -    print("hi")
    +    print(f"hi {name}")
    *** Add File: src/bar.py
    +def baz():
    +    return 1
    *** Delete File: src/old.py
    *** End Patch

    规则：
    - 行首第一个字符是标记（空格 = 上下文、- = 删除、+ = 新增），标记后紧跟内容，不要多加空格：写 `+    return 1`，别写 `+ def x():`（那个空格会进文件）。
    - 上下文行要写文件里真实存在且连续的行，不能跳过中间的行（包括空行）。
    - Add File 的每行都是 +内容，目标已存在会失败；Delete File 没有 hunk，目标不存在会失败。路径不能用 ../ 出项目。

    Args:
        patch: 补丁全文，从 *** Begin Patch 到 *** End Patch。
    """
    # ── Phase 1: 解析 ──
    operations, parse_errors = _parse_patch(patch)
    if parse_errors:
        return "Patch 格式错误:\n" + "\n".join(f"  - {e}" for e in parse_errors)

    if not operations:
        return "Patch 为空（没有文件操作）。"

    # ── Phase 2: 校验 + 内存计算（不写盘）──
    root = _project_cwd()
    resolved_ops: list = []  # (action, path, resolved, old/None, new/None) 异质 tuple,给 list 注解防 mypy 窄推断
    originals = {}
    errors = []

    for op in operations:
        action = op["action"]
        path = op["path"]
        if not path:
            errors.append(f"路径为空（{action} 操作）")
            continue

        resolved = _resolve_path(path)
        try:
            if os.path.commonpath([os.path.realpath(resolved), os.path.realpath(root)]) != os.path.realpath(root):
                errors.append(f"路径超出项目范围，不允许: {path}")
                continue
        except ValueError:
            errors.append(f"路径超出项目范围，不允许: {path}")
            continue

        if os.path.islink(resolved):
            errors.append(f"补丁不直接操作符号链接，请指定真实文件: {path}")
            continue
        resolved = os.path.realpath(resolved)
        if resolved in originals:
            errors.append(f"同一文件在补丁中出现多次，请合并为一个文件块: {path}")
            continue
        try:
            if os.path.exists(resolved):
                with open(resolved, "rb") as f:
                    originals[resolved] = f.read()
            else:
                originals[resolved] = None
        except OSError as error:
            errors.append(f"无法读取 {path}: {error}")
            continue

        if action == "update":
            if not os.path.isfile(resolved):
                errors.append(f"文件不存在，无法更新: {path}")
                continue
            with open(resolved, "r", encoding="utf-8") as f:
                content = f.read()

            hunk_failures = []
            for i, hunk in enumerate(op["hunks"]):
                # hunk → old_block(上下文+删除行) / new_block(上下文+新增行)，复用 edit_file 的
                # _locate_edit 做【连续块】匹配 + 缩进对齐（不自己造"允许间隙"的匹配器——那会把
                # 上下文行锚到文件里不相干的散落位置、产出垃圾编辑）。
                old_lines, new_lines = [], []
                for line in hunk["lines"]:
                    if line.startswith("-"):
                        old_lines.append(line[1:])
                    elif line.startswith("+"):
                        new_lines.append(line[1:])
                    else:
                        c = line[1:] if line.startswith(" ") else line
                        old_lines.append(c)
                        new_lines.append(c)

                if not old_lines:
                    hunk_failures.append(f"Hunk {i+1}: 无上下文/删除行，无法定位（纯新增请带上下文）")
                    continue

                old_block = "\n".join(old_lines)
                new_block = "\n".join(new_lines)
                status, spans, new_texts, info = _locate_edit(content, old_block, new_block, False)
                # 多文件原子补丁不做模糊猜测：只接受精确 / 规范化(去行尾空白 + 缩进重对齐)匹配，
                # 且必须唯一命中。none/fuzzy/multi 一律判失败——让模型补全连续上下文重试，
                # 绝不在原子补丁里靠相似度猜位置（会 silent 改错地方）。
                if status not in ("exact", "normalized") or len(spans) != 1:
                    reason = {
                        "none": "未找到对应连续块",
                        "fuzzy": "只能模糊匹配，上下文不够精确",
                        "multi": "匹配到多处无法确定",
                    }.get(status, status)
                    hunk_failures.append(f"Hunk {i+1} 定位失败（{reason}）——请给更精确的连续上下文")
                    continue
                start, end = spans[0]
                content = content[:start] + new_texts[0] + content[end:]

            if hunk_failures:
                errors.append(f"文件 {path}:\n" + "\n".join(f"  - {e}" for e in hunk_failures))
                continue

            resolved_ops.append((action, path, resolved, None, content))

        elif action == "add":
            if os.path.exists(resolved):
                errors.append(f"文件已存在，无法新增: {path}")
                continue
            new_content = "\n".join(op.get("new_lines", []))
            if new_content and not new_content.endswith("\n"):
                new_content += "\n"
            resolved_ops.append((action, path, resolved, None, new_content))

        elif action == "delete":
            if not os.path.exists(resolved):
                errors.append(f"文件不存在，无法删除: {path}")
                continue
            resolved_ops.append((action, path, resolved, None, None))

    if errors:
        return "Patch 校验失败:\n" + "\n".join(f"  - {e}" for e in errors)

    # ── Phase 3: 汇总 diff ──
    all_diffs = []
    for action, path, resolved, _, new_content in resolved_ops:
        if action == "update":
            with open(resolved, "r", encoding="utf-8") as f:
                old_content = f.read()
            diff_text = "".join(difflib.unified_diff(
                old_content.splitlines(keepends=True),
                new_content.splitlines(keepends=True),
                fromfile=f"a/{path}", tofile=f"b/{path}", n=3,
            ))
            if diff_text:
                all_diffs.append(diff_text)
        elif action == "add":
            diff_text = "".join(difflib.unified_diff(
                [],
                new_content.splitlines(keepends=True),
                fromfile="/dev/null", tofile=f"b/{path}", n=3,
            ))
            all_diffs.append(diff_text)
        elif action == "delete":
            with open(resolved, "r", encoding="utf-8") as f:
                old_content = f.read()
            diff_text = "".join(difflib.unified_diff(
                old_content.splitlines(keepends=True),
                [],
                fromfile=f"a/{path}", tofile="/dev/null", n=3,
            ))
            all_diffs.append(diff_text)

    if not all_diffs:
        return "Patch 为空（没有实际变化）。"

    combined_diff = "\n".join(all_diffs)

    # ── Phase 4: 用户确认 ──
    allowed, reject = _confirm_file_write("(patch)", "", combined_diff)
    if not allowed:
        return reject

    # B11a 审计：旧实现在这里对每个目标文件做 git stash 快照（push -u + 立即 pop）。
    # 这会改写用户的 stash 列表，且 stash 记录没有会话/run 归属与写后指纹，无法通过
    # B11a 的归属与现场校验（撤销按钮也已切换到新接口，不再消费它）——留着只会在用户
    # 仓库里堆积假恢复材料。本轮明确**不支持补丁整体撤销**；写入失败时的逐文件回滚
    # 与备份保留由 file_transaction 负责（含"审批期间目标变化拒绝覆盖"的写前核对）。
    # 未来若承诺补丁撤销，应为每个目标建立 file_history 逐文件记录并实现版本链核对。

    from .file_transaction import PatchApplyError, apply_file_changes
    try:
        apply_file_changes([
            (resolved, originals[resolved], new_content)
            for action, path, resolved, _, new_content in resolved_ops
        ])
    except PatchApplyError as error:
        if error.rollback_failed:
            for _, _, resolved, _, _ in resolved_ops:
                _mark_current_dirty(resolved)
        return str(error)

    added_files = sum(action == "add" for action, *_ in resolved_ops)
    modified_files = sum(action == "update" for action, *_ in resolved_ops)
    deleted_files = sum(action == "delete" for action, *_ in resolved_ops)
    check_warnings = []
    for action, path, resolved, _, _ in resolved_ops:
        _mark_current_dirty(resolved)
        if action in ("add", "update"):
            try:
                issues, checker, _ = _run_code_check(resolved)
            except Exception as error:
                issues, checker = f"检查器执行失败: {error}", None
            _mark_current_check(resolved, not bool(issues) if checker else None, checker or "")
            if issues:
                check_warnings.append(f"{path}:\n{issues}")
            elif not checker:
                raw = originals.get(resolved)
                hint = _syntax_hint_suffix(resolved, raw.decode("utf-8", "replace") if raw else None)
                if hint:
                    check_warnings.append(f"{path}:{hint.strip()}")

    # ── 组装结果 ──
    parts = [f"Patch 已应用: {added_files} 个新增, {modified_files} 个修改, {deleted_files} 个删除"]
    if check_warnings:
        parts.append("\n⚠️ 自动校验发现问题:\n" + "\n".join(check_warnings))
    return "\n".join(parts)


@tool(parse_docstring=True)
def check_code(path: str) -> str:
    """对一个文件做静态检查（语法 / lint / 类型 / 编译），返回问题列表。改完 TS / Go / Rust / Java / C# 后调一次：编辑后的自动校验只查语法，类型错误、调用签名不对要靠这一步。

    Args:
        path: 要检查的文件（相对项目根）。
    """
    if not path:
        return "请指定要检查的文件 path。"
    resolved = _resolve_path(path)
    root = _project_cwd()
    try:
        if os.path.commonpath([os.path.realpath(resolved), os.path.realpath(root)]) != os.path.realpath(root):
            return "失败：路径超出项目范围，不允许（不能用 .. 逃出项目根）"
    except ValueError:
        return "失败：路径超出项目范围，不允许（不能用 .. 逃出项目根）"
    if not os.path.exists(resolved):
        return f"文件不存在: {resolved}"
    from .config import CHECK_COMMAND
    if not CHECK_COMMAND and os.path.splitext(resolved)[1].lower() not in (".py", ".pyi"):
        return _check_with_project_tools(resolved)
    issues, checker, _ = _run_code_check(resolved)
    if checker is None:
        ext = os.path.splitext(resolved)[1] or "（无扩展名）"
        _mark_current_check(resolved, None, "")
        return f"没有可用的检查器处理 {ext} 文件。可在 config.json 配 check_command（用 {{file}} 占位）。"
    passed = not issues
    _mark_current_check(resolved, passed, checker)
    if passed:
        return f"✓ {checker} 检查通过，无问题。"
    # 提取问题的文件:行号供自动修复循环使用
    issue_lines = issues.strip().splitlines()
    repair_entries: list[str] = [f"status=failed|checker={checker}"]
    for il in issue_lines[:10]:
        repair_entries.append(f"issue: {il.strip()}")
    parts = [f"{checker} 检查发现问题：\n{issues}"]
    parts.append("\n[REPAIR_INFO]")
    parts.append("\n".join(repair_entries))
    parts.append("[/REPAIR_INFO]")
    return "\n".join(parts)


def _check_with_project_tools(resolved: str) -> str:
    """check_code 的非 Python 分支：项目自己的编译 / 类型检查（static_checks），记进验证证据。
    只有这次改过的文件里的错误算没通过；别的文件里原来就有的错误照实说，但不拦着交差。"""
    from . import static_checks
    root = _project_cwd()
    try:
        with open(resolved, "r", encoding="utf-8", errors="replace") as f:
            syntax = static_checks.syntax_errors(f.read(), resolved)
    except OSError:
        syntax = []
    syntax_note = ""
    if syntax:
        syntax_note = ("\n语法提示（tree-sitter，可能是解析器不认的写法，仅供参考）：\n"
                       + "\n".join(f"  第 {ln} 行：{msg}" for ln, msg in syntax[:8]))
    checker, reason = static_checks.detect(resolved, root)
    if checker is None:
        _mark_current_check(resolved, None, "")
        return (f"没有可用的检查器（编译 / 类型检查）：{reason}。" + (syntax_note or "")
                + "\n类型错误只能靠测试发现；也可以在 config.json 配 check_command（用 {file} 占位）。")

    changed = []
    try:
        for rel in _session.get_verification().get("code_dirty_files") or []:
            changed.append(rel if os.path.isabs(rel) else os.path.join(root, rel))
    except Exception:
        pass
    started = _evidence_now()
    result = static_checks.run(checker, resolved, changed, root)
    _record_run_evidence(
        kind="check", path=_norm_vpath(resolved), checker=checker.name, argv=list(checker.argv),
        command="", cwd=checker.cwd, started_at=started, duration_ms=result.duration_ms,
        exit_code=result.exit_code, status=result.status,
        reason=result.note if result.status not in ("passed", "failed") else "",
        summary=_first_lines(result.issues or result.note))
    note = f"\n{result.note}" if result.note else ""
    if result.status == "passed":
        _mark_current_check(resolved, True, checker.name)
        return f"✓ {checker.name} 检查通过，这次改过的文件没有错误。{note}{syntax_note}"
    if result.status != "failed":
        _mark_current_check(resolved, None, "")
        return f"{checker.name} 没能完成检查（{result.status}）。{note}{syntax_note}"
    for path in result.error_files:
        _mark_current_check(path, False, checker.name)
    if static_checks.same_file_key(resolved) not in {static_checks.same_file_key(p) for p in result.error_files}:
        _mark_current_check(resolved, True, checker.name)
    repair = [f"status=failed|checker={checker.name}"] + [
        f"issue: {line.strip()}" for line in result.issues.splitlines()[:10]]
    return "\n".join([f"{checker.name} 检查发现问题：\n{result.issues}{note}",
                      "\n[REPAIR_INFO]", "\n".join(repair), "[/REPAIR_INFO]"])


# ══════════════════════════════════════
# 网络工具（只读调研用）
# ══════════════════════════════════════


# 从兄弟模块导入的工具（拆包：自包含域已外移，这里 import 回来装入 ALL_TOOLS + 供外部 re-export）。
# 刻意放在工具定义之后、ALL_TOOLS 之前（逻辑分组），故 E402 在这几行用 noqa 注明是有意为之。
from .tools_web import fetch_url, web_search  # noqa: E402
from .tools_git import (  # noqa: E402
    git_diff, git_log, git_status, git_stage, git_unstage, git_commit,
    build_git_write_confirmation,  # noqa: F401  re-export 给 streaming（tools.py 不直接用）
)
from .tools_codemap import code_map, find_tests, related_files  # noqa: E402
# codemap 私有 helper：test_related_files 直接 import，tools.py 不直接用 → noqa 防 ruff 删
from .tools_codemap import _extract_imports_py, _find_test_files, _module_name_for_py, _module_to_path, _score_test_candidate  # noqa: F401,E402
from .tools_rag import search_knowledge  # noqa: E402
from .tools_notebook import notebook_edit  # noqa: E402
from .tools_explore import explore  # noqa: E402
from .tools_code import run_code  # noqa: E402
from .tools_fs import delete_path, move_path, copy_path, make_directory  # noqa: E402
from .tools_image import read_image, _IMAGE_EXTS  # noqa: E402  _IMAGE_EXTS 供 read_file 指向 read_image
from .tools_ask import ask_user, propose_plan  # noqa: E402
from .tools_browser import (  # noqa: E402
    browser_open, browser_snapshot, browser_find, browser_read_text,
    browser_click, browser_type, browser_console, browser_close, browser_screenshot,
    browser_tabs, browser_press_key, browser_drag,
    browser_click_at, browser_scroll, browser_hover, browser_wait, browser_fill_form,
    browser_navigate, browser_upload, browser_steps,
)

# 导出
ALL_TOOLS = [
    read_file, read_files, write_file, append_file, edit_file, notebook_edit,
    delete_path, move_path, copy_path, make_directory,
    list_directory, run_command,
    search_in_file, search_files,
    find_definition, find_references,
    find_tests, related_files,
    explore, run_code,
    read_image,
    remember, forget,
    spawn_agents, agent_status, message_agent, stop_agent,
    update_plan,
    set_step_status,
    get_project_instructions,
    notify_user,
    ask_user,
    propose_plan,
    read_background_output, list_background_commands, stop_background_command,
    code_map,
    git_diff, git_log,
    git_status, git_stage, git_unstage, git_commit,
    run_tests, check_code,
    apply_patch,
    fetch_url, web_search,
    search_knowledge,
    browser_open, browser_snapshot, browser_find, browser_read_text,
    browser_click, browser_type, browser_console, browser_close, browser_screenshot,
    browser_tabs, browser_press_key, browser_drag,
    browser_click_at, browser_scroll, browser_hover, browser_wait, browser_fill_form,
    browser_navigate, browser_upload, browser_steps,
]


def build_rag_tools() -> list:
    """知识库（RAG）模式的工具集：只有 search_knowledge。

    纯检索问答——不给文件/命令/git 等编码工具（模型看不见就不会调），
    双保险是 streaming._execute_tool 的 rag_mode 硬拦截。"""
    return [search_knowledge]


@tool(parse_docstring=True)
def describe_mcp_tools(server: str) -> str:
    """列出一个外部工具服务（MCP）有哪些工具，以及每个工具的说明和参数。调用 call_mcp_tool 之前先看这个。

    Args:
        server: 服务名，系统提示「外部工具服务」那一节列出的名字。
    """
    from . import mcp_client
    return mcp_client.describe(server)


@tool(parse_docstring=True)
def call_mcp_tool(server: str, tool: str, arguments: dict) -> str:
    """调用外部工具服务（MCP）的一个工具。工具名和参数先用 describe_mcp_tools 查。

    Args:
        server: 服务名。
        tool: 工具名，describe_mcp_tools 列出的名字。
        arguments: 传给这个工具的参数，按它的参数说明填。
    """
    from . import mcp_client
    return mcp_client.call(server, tool, arguments)


# 按需加载的 MCP 服务靠这两个工具查说明、转发调用（见 mcp_client「按需加载」）
MCP_PROXY_TOOLS = [describe_mcp_tools, call_mcp_tool]


def get_mcp_tools() -> list:
    """延迟导入 MCP 工具列表（mcp_client.init_mcp 后才填充）。"""
    try:
        from .mcp_client import MCP_TOOLS
        return list(MCP_TOOLS)
    except Exception:
        return []


def build_all_tools() -> list:
    """发给模型的工具表：内置工具 + 常驻的 MCP 工具，有按需加载的 MCP 服务时再加两个转发工具。"""
    try:
        from . import mcp_client
        always, on_demand = mcp_client.always_loaded_tools(), mcp_client.on_demand_servers()
    except Exception:
        always, on_demand = [], []
    return ALL_TOOLS + always + (MCP_PROXY_TOOLS if on_demand else [])


def get_tool_map() -> dict:
    """能执行的工具 name→tool 映射（动态，每次调用重新计算）：比发给模型的工具表多——
    按需加载的 MCP 工具不在工具表里，但经 call_mcp_tool 转发、或历史里直接调过，都要认得。"""
    tool_map = {t.name: t for t in ALL_TOOLS + MCP_PROXY_TOOLS}
    for t in get_mcp_tools():
        tool_map[t.name] = t
    # 合并 MCP display names 到 TOOL_DISPLAY_NAMES（运行时注入）
    try:
        from .mcp_client import MCP_DISPLAY_NAMES
        TOOL_DISPLAY_NAMES.update(MCP_DISPLAY_NAMES)
    except Exception:
        pass
    return tool_map


TOOL_DISPLAY_NAMES = {
    "read_file": "📖 读取文件",
    "read_files": "📖 读取多个文件",
    "explore": "🔎 探索代码",
    "run_code": "🧩 批量查看（程序）",
    "read_image": "🖼 读取图片",
    "write_file": "✏️ 写入文件",
    "append_file": "📝 追加文件",
    "edit_file": "🪄 精确编辑",
    "notebook_edit": "📓 编辑笔记本",
    "delete_path": "🗑 删除文件",
    "move_path": "📦 移动/重命名",
    "copy_path": "📄 复制文件",
    "make_directory": "📁 新建目录",
    "list_directory": "📂 列出目录",
    "run_command": "⚡ 执行命令",
    "search_in_file": "🔍 单文件搜索",
    "search_files": "🌐 跨文件搜索",
    "find_definition": "🔎 跳转定义",
    "find_references": "🔗 查找引用",
    "find_tests": "🧪 查找测试",
    "related_files": "📁 关联文件",
    "remember": "🧠 记住事实",
    "forget": "🗑️ 遗忘记忆",
    "spawn_agents": "🤖 并行子 Agent",
    "update_plan": "📋 更新计划",
    "set_step_status": "📍 更新步骤",
    "read_background_output": "📋 读取后台输出",
    "list_background_commands": "📋 列出后台命令",
    "stop_background_command": "⏹ 停止后台命令",
    "code_map": "🗺 代码地图",
    "git_diff": "🔀 查看改动",
    "git_log": "📜 提交历史",
    "git_status": "📌 Git 状态",
    "git_stage": "➕ 暂存文件",
    "git_unstage": "➖ 取消暂存",
    "git_commit": "✅ 创建提交",
    "run_tests": "🧪 跑测试",
    "check_code": "🔎 代码检查",
    "apply_patch": "📦 批量补丁",
    "fetch_url": "🌐 抓取网页",
    "web_search": "🔍 网络搜索",
    "search_knowledge": "📚 知识库检索",
    "get_project_instructions": "📜 项目规则",
    "browser_open": "🌐 浏览器打开",
    "browser_navigate": "🌐 浏览器后退 / 前进 / 刷新",
    "browser_upload": "🌐 浏览器上传文件",
    "browser_snapshot": "🌐 浏览器快照",
    "browser_find": "🌐 浏览器找元素",
    "browser_read_text": "🌐 浏览器读正文",
    "browser_click": "🌐 浏览器点击",
    "browser_click_at": "🌐 浏览器坐标点击",
    "browser_type": "🌐 浏览器输入",
    "browser_fill_form": "🌐 浏览器填表",
    "browser_press_key": "🌐 浏览器按键",
    "browser_drag": "🌐 浏览器拖拽",
    "browser_steps": "🌐 浏览器连做几步",
    "browser_scroll": "🌐 浏览器滚动",
    "browser_hover": "🌐 浏览器悬停",
    "browser_wait": "🌐 浏览器等待",
    "browser_console": "🌐 浏览器控制台",
    "browser_screenshot": "🌐 浏览器截图",
    "browser_tabs": "🌐 浏览器标签",
    "browser_close": "🌐 关闭浏览器",
    "describe_mcp_tools": "🔌 查看 MCP 服务",
    "ask_user": "🙋 问你",
    "propose_plan": "📋 方案",
}


TOOL_MAP = get_tool_map()
