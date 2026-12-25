"""改文件：write_file / append_file / edit_file / apply_patch，以及写盘共用的那条路——
确认卡（_confirm_file_write）→ 写前快照（_read_pre_raw）→ 锁内核对、写盘、留撤销记录（_locked_write）。
tools_fs / tools_notebook 写盘也走这里。

从 tools.py 按领域拆出（2026-12-14）；tools.py 现在只做注册表，并转出这里的名字。
"""
import os
import math
import difflib
from langchain_core.tools import tool

from .permission_modes import trustable_path
from .tools_common import _no_ui_refusal
from . import tools_check as _check   # 检查函数按模块取：测试替换 tools_check 里的就对这里生效
from . import state
from . import file_history as _file_history
from .paths import logger
from .tools_common import (  # 共享底座（拆包：路径/项目根/子 Agent 沙箱/验证标记/shell cwd/搜索常量）
    _find_path, _resolve_path, root_of, _subagent_path_rejection, _mark_current_dirty, _mark_current_check,
    _outside_project_refusal, _outside_project, approve_outside_write,
)


def _confirm_file_write(full: str, old_content: str, new_content: str,
                        op: str = "edit", preview: str = "", warning: str = ""):
    """写盘前的 diff 确认（写盘类与路径类工具共用）。

    worker 线程算 unified diff → 通过 SignalBridge 投到 UI 主线程弹 diff 卡 →
    阻塞等用户点完。op 说明是哪类操作（edit/copy/delete/move），卡片标题与能否
    "记住"按它来；preview 非空时直接用它当预览（移动文件没有内容 diff，
    要展示的是"从哪挪到哪"）；warning 是写在 diff 最上面的一句提醒。

    返回 (allowed, reject_message)：allowed=True 时 reject_message 为 None；
    allowed=False 时 reject_message 是给 AI 的拒绝文案。
    """
    if trustable_path(full):                             # "(patch)"、"(12 份 Word)" 这样的占位名，路径由调用的地方逐个核对过
        reject = _subagent_path_rejection(full, "文件")
        if reject:
            return False, reject
        what = {"delete": "删除", "move": "移动", "copy": "复制"}.get(op, "写入")
        reject = _outside_project_refusal(full, what)
        if reject:
            return False, reject
        if _outside_project(full) == "outside":
            # 项目外的新建 / 改写：用专门的确认卡，每次都问、不给记住、接受编辑 / 自动模式也不放行
            op = "outside"
    try:
        from . import session as _session
        if getattr(_session.current_session(), "is_subagent", False):
            return True, None
    except Exception:
        pass
    ui = getattr(state, "ui_ref", None)
    if ui is None:
        what = {"delete": "删除文件", "move": "移动文件", "copy": "复制文件",
                "outside": "改项目外的文件"}.get(op, "改文件")
        refusal = _no_ui_refusal(what)
        if refusal:
            return False, refusal
        if op == "outside":
            approve_outside_write(full)
        return True, None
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
    if warning:
        diff_text = f"⚠️ {warning}\n{diff_text}"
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
    if op == "outside":
        approve_outside_write(full)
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


def _decode_existing(pre_raw):
    """写前快照按文本看：(内容, 编码说明)。能按 UTF-8 读的编码说明是 ""。

    不是 UTF-8 的不能当成空文件：以前覆盖 GBK 文件时确认卡上没有一行减号，像在新建文件，
    用户看不出原内容会被整份换掉。"""
    if pre_raw is _file_history.NO_FILE:
        return "", ""
    if pre_raw is None:
        return "", "读不了"
    text, why = "", ""
    try:
        text = pre_raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            if b"\0" in pre_raw:
                raise ValueError("二进制")
            text, why = pre_raw.decode("gb18030"), "不是 UTF-8（按 GBK 读得通）"
        except ValueError:
            why = "不是文本"
    return text.replace("\r\n", "\n").replace("\r", "\n"), why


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


def _confirm_many_writes(paths, preview: str, label: str):
    """一次写好几个文件（批量生成）：一张卡问一次，每个路径照单个文件的规矩核对。label 是占位名，如 "(12 份 Word)"，不能记住。"""
    outside = []
    for full in paths:
        reject = _subagent_path_rejection(full, "文件") or _outside_project_refusal(full, "写入")
        if reject:
            return False, reject
        if _outside_project(full) == "outside":
            outside.append(full)
    allowed, refusal = _confirm_file_write(label, "", preview, "outside" if outside else "edit", preview)
    if allowed:
        for full in outside:
            approve_outside_write(full)
    return allowed, refusal


def _put_bytes(full: str, data: bytes, before) -> None:
    """整个换成 data，写不成就把原来的放回去。

    不用 "wb"：那是先清空再写，文件被别的程序按字节锁着（杀毒、同步盘、另一个编辑器）时，清空成了、写不成，用户的文件就只剩
    0 字节。也不用临时文件换名：会丢掉文件自己的权限设置、断开硬链接。"""
    try:
        f = open(full, "r+b", buffering=0)               # 不缓冲：哪一步没成当场就知道
    except FileNotFoundError:
        f = open(full, "xb", buffering=0)

    def put(raw):
        f.seek(0)
        rest = memoryview(raw)
        while rest:
            rest = rest[f.write(rest):]
        f.truncate(len(raw))
    with f:
        try:
            put(data)
        except OSError:
            if isinstance(before, bytes):
                try:
                    put(before)
                except OSError:
                    logger.error(f"{full} 没写成，也没能还原", exc_info=True)
            raise


def _locked_write(tool_name: str, full: str, pre_raw, new_text, action: str,
                  *, append_mode: bool = False, new_bytes: bytes | None = None):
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

    new_bytes：直接写这些字节（Excel / Word 这类二进制文件），这时 new_text 不用。

    返回 (True, undo_note) 或 (False, 中止/失败文案)。
    """
    with _file_history.write_lock():
        prep = _file_history.prepare_write(tool_name, full, expected_raw=pre_raw)
        if prep.abort:
            return False, prep.reason
        tail = new_bytes if new_bytes is not None else _file_history.encode_text_bytes(
            new_text, like=pre_raw if isinstance(pre_raw, bytes) else None, append=append_mode)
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
                _put_bytes(full, expected, pre_raw)
        except Exception as e:
            said = _write_failure_result(prep, e, expected, action)
            if isinstance(pre_raw, bytes) and _read_pre_raw(full) == pre_raw:
                said = f"{action}失败: {e}\n文件没有动，还是原来的内容（可能正被别的程序占着）。"
            return False, said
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
        # 旧内容算 diff（文件不存在视为空）
        old_content, odd = _decode_existing(pre_raw)
        # 写盘前确认（全量覆盖比 edit_file 更危险，必须让用户审 diff）
        allowed, reject = _confirm_file_write(
            full, old_content, content,
            warning=f"原文件{odd}，将被整份替换成 UTF-8 文本" if odd else "")
        if not allowed:
            return reject
        os.makedirs(os.path.dirname(os.path.abspath(full)), exist_ok=True)
        ok, note = _locked_write("write_file", full, pre_raw, content, "写入")
        if not ok:
            return note
        _mark_current_dirty(full)
        if odd:
            note = f"\n⚠️ 原文件{odd}，现在整份换成了 UTF-8 文本" + note
        return f"成功写入文件: {full}{note}" + _check._auto_check_suffix(full, old_content or None)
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
        # 旧内容算 diff（追加 = 旧内容 + 新内容）
        old_content, odd = _decode_existing(pre_raw)
        if odd:
            return (f"没追加：{full} {odd}，接上 UTF-8 文本会变成两种编码混在一起、哪种都读不对。"
                    "要改就读出全文、用 write_file 整份重写成 UTF-8。")
        allowed, reject = _confirm_file_write(full, old_content, old_content + content)
        if not allowed:
            return reject
        ok, note = _locked_write("append_file", full, pre_raw, content, "追加",
                                 append_mode=True)
        if not ok:
            return note
        _mark_current_dirty(full)
        return f"成功追加到文件: {full}{note}" + _check._auto_check_suffix(full, old_content or None)
    except Exception as e:
        return f"追加失败: {e}"


def _get_indent(line):
    return line[:len(line) - len(line.lstrip())]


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


def _shift_indent(new_string, pairs):
    """按 old_string 和文件里那几行的缩进差，把 new_string 换成文件的缩进；算不准返回 None。

    pairs：逐行对上的 (old_string 那行的缩进, 文件里那行的缩进)，不含空行。以前拿两边各自最短的
    缩进当一级去换算层数，片段整体少带外层缩进时（照着函数体写）首行被写到顶格、后面的行也错位，
    还报成功——YAML 的 resources 变成了顶层键。认三种差法，别的不猜：
    1. 只有首行少带了缩进；2. 整体多 / 少同一段前缀；3. 缩进单位不同（tab ↔ 空格、2 ↔ 4 空格），
    可以同时整体多缩进几级。"""
    if not pairs or all(o == f for o, f in pairs):
        return new_string
    lines = new_string.splitlines(keepends=True)
    leads = [_get_indent(ln) for ln in lines if ln.strip()]

    def rebuild(new_leads):
        it = iter(new_leads)
        return "".join(next(it) + ln.lstrip() if ln.strip() else ln for ln in lines)

    (o0, f0), rest = pairs[0], pairs[1:]
    if rest and all(o == f for o, f in rest):
        return rebuild([f0, *leads[1:]]) if leads[:1] == [o0] else (new_string if not leads else None)
    extra = f0[:len(f0) - len(o0)]
    if f0.endswith(o0) and all(f == extra + o for o, f in pairs):
        # old_string 全部顶格、new_string 却用另一种字符缩进：接上去会 tab 空格混用
        if any(o for o, _f in pairs) or all(set(ld) <= set(extra) for ld in leads):
            return rebuild([extra + ld for ld in leads])
        return None
    extra = o0[:len(o0) - len(f0)]
    if o0.endswith(f0) and all(o == extra + f for o, f in pairs):
        return rebuild([ld[len(extra):] for ld in leads]) if all(ld.startswith(extra) for ld in leads) else None
    model, file = {c for o, _f in pairs for c in o}, {c for _o, f in pairs for c in f}
    if len(model) != 1 or len(file) != 1 or any(set(ld) - model for ld in leads):
        return None
    sizes = sorted({(len(o), len(f)) for o, f in pairs})
    (a1, b1), (a2, b2) = sizes[0], sizes[-1]
    if a2 and b2 and all(a * b2 == b * a2 for a, b in sizes):
        num, den = b2, a2                            # 成比例：只是单位不同
    else:
        num, den = b2 - b1, a2 - a1
    if num <= 0 or den <= 0:
        return None
    g = math.gcd(num, den)
    num, den = num // g, den // g
    base, odd = divmod(b1 * den - a1 * num, den)     # 文件里整体多缩进了多少
    if 1 not in (num, den) or max(num, den) > 8 or odd or base < 0 \
            or any((b - base) * den != a * num for a, b in sizes) or any(len(ld) % den for ld in leads):
        return None
    file_char, model_char = file.pop(), model.pop()
    moved = _realign_indent(new_string, file_char * num, model_char * den)
    return "".join(file_char * base + ln if ln.strip() else ln for ln in moved.splitlines(keepends=True))


def _indent_unclear(file_lines, start_line, count) -> str:
    """内容对得上、缩进换算不了时的自纠提示：给出文件里真实的那几行。"""
    shown = "\n".join(f"  第 {i + 1} 行: {file_lines[i].rstrip()}" for i in range(start_line, start_line + count))
    return (f"失败：第 {start_line + 1}–{start_line + count} 行内容对得上，但缩进和 old_string 差得没有规律，"
            f"不能替你换算：\n{shown}\n请直接复制上面的真实内容作为 old_string 重试，"
            "new_string 也按这里的缩进写。")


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
            realigned = _shift_indent(new_string, [
                (_get_indent(o), _get_indent(f))
                for o, f in zip(old_lines, file_lines[start_line:start_line + old_line_count]) if o.strip()])
            if realigned is None:
                return "none", [], [], (_indent_unclear(file_lines, start_line, old_line_count), None)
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

        # 缩进重对齐：只拿内容一样的行比缩进
        spans = []
        new_texts = []
        for start_line, ratio, window_size in top_hits:
            blocks = difflib.SequenceMatcher(
                None, old_stripped, file_stripped[start_line:start_line + window_size]).get_matching_blocks()
            realigned = _shift_indent(new_string, [
                (_get_indent(old_lines[a + k]), _get_indent(file_lines[start_line + b + k]))
                for a, b, size in blocks for k in range(size) if old_stripped[a + k]])
            if realigned is None:
                return "none", [], [], (_indent_unclear(file_lines, start_line, window_size), None)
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

    full = _find_path(path)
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
    suffix = _check._auto_check_suffix(full, content)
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
    resolved_ops: list = []  # (action, path, resolved, old/None, new/None) 异质 tuple,给 list 注解防 mypy 窄推断
    originals = {}
    errors = []

    for op in operations:
        action = op["action"]
        path = op["path"]
        if not path:
            errors.append(f"路径为空（{action} 操作）")
            continue

        resolved = _resolve_path(path) if action == "add" else _find_path(path)
        if not root_of(resolved):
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
            with open(resolved, "r", encoding="utf-8", errors="replace") as f:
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
    # 补丁里有删除就按删除问：和 delete_path 一样每次必问，接受编辑 / 自动模式也不放行
    deletes = any(action == "delete" for action, *_ in resolved_ops)
    allowed, reject = _confirm_file_write(
        "(patch)", "", combined_diff, "delete" if deletes else "edit", combined_diff)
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
                issues, checker, _ = _check._run_code_check(resolved)
            except Exception as error:
                issues, checker = f"检查器执行失败: {error}", None
            _mark_current_check(resolved, not bool(issues) if checker else None, checker or "")
            if issues:
                check_warnings.append(f"{path}:\n{issues}")
            elif not checker:
                raw = originals.get(resolved)
                hint = _check._syntax_hint_suffix(resolved, raw.decode("utf-8", "replace") if raw else None)
                if hint:
                    check_warnings.append(f"{path}:{hint.strip()}")

    # ── 组装结果 ──
    parts = [f"Patch 已应用: {added_files} 个新增, {modified_files} 个修改, {deleted_files} 个删除"
             "\n⚠️ 本次改动不可撤销（补丁不留撤销记录）"]
    if check_warnings:
        parts.append("\n⚠️ 自动校验发现问题:\n" + "\n".join(check_warnings))
    return "\n".join(parts)
