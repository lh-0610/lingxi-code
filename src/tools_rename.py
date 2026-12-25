"""rename_symbol：给函数、类、变量改名，所有用到它的地方一起改（按真实绑定，不碰同名的别的东西）。

谁要改由语言服务器（LSP rename）算，Python 没有服务器时用 jedi。这里管核对、问一次、写盘：
- 只改项目和附加目录里的；定义在标准库、装的包里的不做。
- 一张卡列出全部文件的改动；一份一份走 `_locked_write`，中途写不成就把写好的还原——改了一半的名字比没改还糟。
- 注释、字符串、文档里的旧名字不改（分不清说的是不是它），列出来让模型自己看。
"""
import difflib
import keyword
import os
import re

from langchain_core.tools import tool

from .tools_common import _mark_current_dirty, _find_path, _subagent_path_rejection, root_of, seen_from, work_root
from .tools_nav import JEDI_FILES, _pick_symbol_pos, files_with, jedi_sees_all

MAX_FILES = 300
_WORD = r"[^\W\d][\w$]*|\$[\w$]*"


class _Refused(Exception):
    pass


@tool(parse_docstring=True)
def rename_symbol(name: str, new_name: str, path: str, line: int = 0) -> str:
    """给函数 / 类 / 方法 / 变量改名，全项目用到它的地方一起改，同名的别的东西不动。别用 edit_file 或脚本按文字替换来改名。

    Args:
        name: 现在的名字。
        new_name: 新名字。
        path: 定义它（或用到它）的文件。
        line: 它所在的行号（1 起），文件里有好几个同名的时候要给。
    """
    try:
        return _rename(name.strip(), new_name.strip(), path, line)
    except _Refused as e:
        return f"没有改名：{e}"
    except (OSError, UnicodeDecodeError, ValueError) as e:
        return f"没有改名：{type(e).__name__}: {e}"


def _rename(name, new_name, path, line) -> str:
    full = _find_path(path)
    if reject := _subagent_path_rejection(full, "文件"):
        raise _Refused(reject)
    if not os.path.isfile(full):
        raise _Refused(f"文件不存在：{full}")
    python = full.lower().endswith((".py", ".pyw", ".pyi"))
    if not re.fullmatch(_WORD, new_name) or python and (not new_name.isidentifier() or keyword.iskeyword(new_name)):
        raise _Refused(f"{new_name!r} 不能当名字")
    if name == new_name:
        raise _Refused("新旧名字一样")
    with open(full, encoding="utf-8") as f:
        text = f.read()
    at, col = _pick_symbol_pos(text, name, line)
    if not at:
        raise _Refused(f"{path} 里没有 {name}")
    if line and at != line:
        raise _Refused(f"{path} 第 {line} 行没有 {name}，离得最近的在第 {at} 行。行号变过的话先重新读一遍")
    changes, by = _who_changes(full, python, at, col, name, new_name)
    outside = [p for p in changes if not root_of(p)]
    if outside:
        raise _Refused(f"{name} 是装的包或标准库里的（{outside[0]}），不能改")
    if len(changes) > MAX_FILES:
        raise _Refused(f"要改 {len(changes)} 个文件，太多了")
    return _write(name, new_name, dict(sorted(changes.items())), by, work_root(full))


def _who_changes(full, python, line, col, name, new_name) -> tuple:
    """({完整路径: 改后全文}, 谁算的)。"""
    from . import lsp_client
    changes, why = lsp_client.rename(full, line, col, new_name, name)
    if changes:
        return changes, "语言服务器"
    if not python:
        raise _Refused(why or "这种语言没有装语言服务器，算不准哪些地方是它。装 typescript-language-server / gopls / rust-analyzer / clangd / jdtls 里对应的那个；"
                              "或者用 search_files 找全了，再用 apply_patch 逐处改")
    try:
        import jedi
    except ImportError:
        raise _Refused("没装 jedi（pip install jedi）") from None
    root = work_root(full)
    script = jedi.Script(path=full, project=jedi.Project(root))
    try:
        found = script.goto(line, col, follow_imports=True, follow_builtin_imports=True)
        if not (found and all(_local(d, name) for d in found)):          # 函数里自己用的变量，别的文件里的同名的和它没关系
            n = files_with(root, name)
            if n > JEDI_FILES or len(name) <= 2 and n > 1:               # jedi 看不全：漏改几处比不改还糟
                raise _Refused(f"{n} 个文件里写着 {name}，" + ("名字太短" if len(name) <= 2 else "太多") + "，算不全哪些是它。装 pyright（pip install pyright）再改名，或者用 search_files 找全了逐处改")
        for d in found:
            if d.module_path is None or not root_of(str(d.module_path)):         # C 写的内置函数没有源文件，光看要改哪些文件挡不住
                raise _Refused(f"{name} 是装的包或标准库里的（{d.module_path or d.module_name or '内置'}），不能改")
        with jedi_sees_all():
            done = script.rename(line, col, new_name=new_name)
        files = {str(p): f.get_new_code() for p, f in done.get_changed_files().items()}
    except _Refused:
        raise
    except Exception as e:                               # jedi 解析不了时什么都可能抛
        raise _Refused(f"算不出哪些地方要改（{e}）" + (f"；语言服务器说：{why}" if why else "")) from None
    if list(done.get_renames()):
        raise _Refused(f"{name} 是一个模块（文件）的名字：文件用 move_path 改名，再改 import")
    out = {}
    for p, code in files.items():
        code = code.replace("\r\n", "\n")
        with open(p, encoding="utf-8") as f:
            if f.read() != code:
                out[p] = code
    if not out:
        raise _Refused(f"第 {line} 行的 {name} 解析不出是什么（可能只是注释或字符串里的字）")
    return out, "jedi"


def _local(d, name) -> bool:
    """是不是只在一个函数里用的变量。`self.x = …` 也写在函数里，可外面用得到；声明了 global 的也是；参数能被按名字传，也不算。"""
    try:
        if d.type != "statement" or d.module_path is None or (home := d.parent()) is None or home.type != "function":
            return False
        with open(d.module_path, encoding="utf-8") as f:
            text = f.read().split("\n")
        return text[d.line - 1][:d.column].rstrip()[-1:] != "." and not re.search(rf"^\s*(global|nonlocal)\b.*\b{re.escape(name)}\b", "\n".join(text), re.M)
    except Exception:                                    # 说不准就当成外面也用得到
        return False


def _write(name, new_name, changes, by, root) -> str:
    from .tools_check import _auto_check_suffix
    from .tools_edit import _confirm_many_writes, _locked_write, _read_pre_raw
    before, shown, count, taken = {}, [], 0, []
    word = re.compile(rf"(?<![\w$]){re.escape(name)}(?![\w$])")
    new_word = re.compile(rf"(?<![\w$]){re.escape(new_name)}(?![\w$])")
    for p, after in changes.items():
        before[p] = _read_pre_raw(p)
        with open(p, encoding="utf-8") as f:
            old = f.read()
        rel = _rel(p, root)
        if new_word.search(old):
            taken.append(rel)
        count += max(len(word.findall(old)) - len(word.findall(after)), 0)
        shown.append("".join(difflib.unified_diff(old.splitlines(keepends=True), after.splitlines(keepends=True), f"a/{rel}", f"b/{rel}", n=1)))
    warn = f"⚠️ 这些文件里原来就有 {new_name}，改完可能混在一起：{'、'.join(taken[:10])}" if taken else ""
    head = f"{name} → {new_name}：{len(changes)} 个文件，{count} 处（{by}算的）"
    allowed, refusal = _confirm_many_writes(list(changes), "\n".join([head, *([warn] if warn else []), "", *shown]), f"(改名 {name} → {new_name})")
    if not allowed:
        return refusal
    done = []
    for p, after in changes.items():
        ok, note = _locked_write("rename_symbol", p, before[p], after, "写入")
        if not ok:
            left = [q for q in done if not _put_back(q, before[q], changes[q])]
            return f"没有改名：写 {_rel(p, root)} 时没成（{note}），已经写的 {len(done)} 个文件还原了" + (f"，除了 {'、'.join(_rel(q, root) for q in left)}——要自己核对" if left else "")
        done.append(p)
    for p in done:
        _mark_current_dirty(p)
    lines = [f"成功改名 {head}", *(f"  • {_rel(p, root)}" for p in done[:40])]
    if len(done) > 40:
        lines.append(f"  …一共 {len(done)} 个")
    if warn:
        lines.append(warn)
    lines += _left_over(name, word, root)
    checks = [_auto_check_suffix(p, None) for p in done[:6] if p.lower().endswith((".py", ".pyi"))]
    return "\n".join(lines) + "".join(dict.fromkeys(filter(None, checks)))


def _rel(p, root) -> str:
    return p.replace("\\", "/") if seen_from(root) else os.path.relpath(p, root).replace("\\", "/")


def _put_back(p, raw, after) -> bool:
    """还原刚写的一个。别人又改过了就不碰。"""
    from .file_history import encode_text_bytes
    try:
        with open(p, "rb") as f:
            if f.read() != encode_text_bytes(after, like=raw):
                return False
        with open(p, "wb") as f:
            f.write(raw)
        return True
    except OSError:
        return False


def _left_over(name, word, root) -> list:
    """还写着旧名字的地方：注释、字符串、文档，或者真的是别的同名的东西。"""
    from .code_graph import project_files
    found, total = [], 0
    try:
        files = list(project_files(root))
    except Exception:
        return []
    for p, *_more in files:
        try:
            if os.path.getsize(p) > 1_000_000:
                continue
            with open(p, "rb") as f:
                raw = f.read()
        except OSError:
            continue
        if name.encode() not in raw or b"\0" in raw[:4096]:
            continue
        for n, one in enumerate(raw.decode("utf-8", "replace").splitlines(), 1):
            if word.search(one):
                total += 1
                if len(found) < 15:
                    found.append(f"  • {_rel(p, root)}:{n}  {one.strip()[:100]}")
    if not total:
        return []
    return [f"还有 {total} 行写着 {name}，没有动（注释、字符串、文档，或者是别的同名的东西），看看要不要改：", *found, *([f"  …一共 {total} 行"] if total > len(found) else [])]
