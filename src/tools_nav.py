"""代码导航：find_definition / find_references（LSP → jedi → 退回 search_files）。

从 tools.py 按领域拆出（2026-12-14）；tools.py 现在只做注册表，并转出这里的名字。
"""
import os
from langchain_core.tools import tool

from .tools_common import (  # 共享底座（拆包：路径/项目根/子 Agent 沙箱/验证标记/shell cwd/搜索常量）
    _project_cwd, _resolve_path, _subagent_path_rejection, work_root,
)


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
    proj_dir = work_root(_resolve_path(path)) if path else _project_cwd()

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
    proj_dir = work_root(_resolve_path(path)) if path else _project_cwd()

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
