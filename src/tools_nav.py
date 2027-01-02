"""代码导航：find_definition / find_references（LSP → jedi → 退回 search_files）。

从 tools.py 按领域拆出（2026-12-14）；tools.py 现在只做注册表，并转出这里的名字。
"""
import os
import re
import threading
from contextlib import contextmanager

from langchain_core.tools import tool

from .tools_common import (  # 共享底座（拆包：路径/项目根/子 Agent 沙箱/验证标记/shell cwd/搜索常量）
    _path_inside, _project_cwd, _find_path, _subagent_path_rejection, seen_from, work_root,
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


_LONG = "\\\\?\\"                                      # \\?\：Windows 超长路径的前缀


def _plain(path) -> str:
    """同一个地方写成同一个样子：完整路径、大小写抹平、去掉超长路径的前缀（_LONG 后面直接跟盘符的，和跟着 UNC、再是主机和共享名的）。"""
    full = os.path.normcase(os.path.abspath(str(path)))
    if full.startswith(_LONG + "unc\\"):
        return "\\\\" + full[len(_LONG) + 4:]
    return full[len(_LONG):] if full.startswith(_LONG) else full


def _reach():
    """给一个判断：jedi / 语言服务器报回来的这个文件，能不能给这个会话看。读哪儿都行的会话一律能。
    子 Agent：写在它 worktree 里、实际却落在外面的（顺着目录联接、符号链接走出去的）不给。本来就在 worktree 外面的
    （标准库、装的包）照给，但只是一个位置：它的读文件工具读不到，找引用时这边也不替它打开（_Enclosing.of）。
    「写在 worktree 里」两种写法都认：worktree 照配置里的写法、照系统解析出来的写法（语言服务器报的是后一种）。"""
    from .tools_common import _current_subagent_worktree, stays_in_reach
    stays = stays_in_reach()
    if stays is None:
        return lambda file: True
    worktree = _current_subagent_worktree() or os.sep
    roots = {_plain(worktree), _plain(os.path.realpath(worktree))}

    def under(full, root) -> bool:
        try:
            return os.path.commonpath([full, root]) == root
        except ValueError:                               # 不在一个盘上
            return False

    def ok(file) -> bool:
        full = _plain(file)                              # 超长路径的前缀不算路径的一部分
        return not any(under(full, root) for root in roots) or stays(full)
    return ok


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
    proj_dir = work_root(_find_path(path)) if path else _project_cwd()

    # ── 优先尝试 LSP ──
    _resolved = None
    if path:
        _resolved = _find_path(path)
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
                if resp:                                 # 同找引用：写在 worktree 里、实际落在外面的不给
                    ok = _reach()
                    kept = [loc for loc in resp if ok(loc["file"] if os.path.isabs(loc["file"]) else os.path.join(proj_dir, loc["file"]))]
                    if not kept:                         # 语言服务器答了，只是都不给看：不是「没装语言服务器」，别往下走到那句提示
                        return f"没找到 `{name}` 的定义。"
                    return f"🔎 {name} 的定义（LSP）：\n" + "\n".join(
                        f"  • {loc['file']}:{loc['line']}" for loc in kept)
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
        full = _resolved if _resolved else _find_path(path)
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
    ok = _reach()
    names = [n for n in names if not n.module_path or ok(n.module_path)]
    if not names:
        return f"没找到 `{name}` 的定义。"
    return f"`{name}` 的定义（jedi）：\n" + "\n".join(_fmt_jedi_name(n, root) for n in names[:10])


@tool(parse_docstring=True)
def find_references(name: str, path: str = "", line: int = 0, depth: int = 1) -> str:
    """找符号的所有引用 / 调用处（谁用了它），标出在哪个函数里。按真实绑定找，不误匹配同名。

    Args:
        name: 符号名。
        path: 符号所在文件；留空先定位定义再找引用。
        line: 符号所在行号（1 起，配合 path 更准）。
        depth: 往上追几层调用者：2 是连「用了它的函数」又被谁用了也列出来，最多 4。改一个函数之前看影响多大时用。
    """
    found = _references(name, path, line)
    if isinstance(found, str):
        return found
    refs, by, root = found
    if not refs:
        return f"没找到 `{name}` 的引用。"
    where = _Enclosing(root)
    if depth <= 1:
        lines = [f"  • {_shown(file, root)}:{at}{where.said(file, at)}" for file, at in refs[:100]]
        return f"🔗 {name} 的引用（{by}，{len(refs)} 处）：\n" + "\n".join(lines) + ("\n  …只列了前 100 处" if len(refs) > 100 else "")
    return f"🔗 {name} 的调用者（{by}，往上 {min(depth, 4)} 层）：\n" + "\n".join(_callers(refs, where, root, min(depth, 4)))


def _shown(file, root) -> str:
    """项目里的写相对路径；附加目录里的、项目外的写完整路径，不然会被当成项目里同名的。"""
    if seen_from(root) or not _path_inside(file, root):
        return file.replace("\\", "/")
    return os.path.relpath(file, root).replace("\\", "/")


class _Enclosing:
    """某个文件的某一行在哪个函数 / 类里。"""

    def __init__(self, root):
        self.root, self.known, self.closed = root, {}, set()

    def of(self, file, line):
        """最里面的那个：{name, line, …}；在最外层是 None。没打开看的文件（closed 里记着）也是 None：不知道，不是「在最外层」。"""
        if file not in self.known:
            from .codeintel import file_symbols
            if _subagent_path_rejection(file, "文件"):    # 这个会话够不着的文件（子 Agent 的 worktree 外面）：只是一个位置，不打开它
                self.known[file] = []
                self.closed.add(file)
            else:
                try:
                    with open(file, encoding="utf-8", errors="replace") as f:
                        self.known[file] = file_symbols(f.read(), file)
                except OSError:
                    self.known[file] = []
        inside = [s for s in self.known[file] if s["line"] <= line <= s.get("end_line", s["line"])]
        return max(inside, key=lambda s: (s["line"], s.get("depth", 0)), default=None)

    def said(self, file, line) -> str:
        found = self.of(file, line)
        if found is None:
            return ""
        return "（定义）" if found["line"] == line else f"（在 {found['name']} 里）"


def _callers(refs, where, root, depth) -> list:
    """一层层往上：用了它的函数，又被谁用了。每个函数只展开一次。"""
    import time
    out, seen, end = [], set(), time.monotonic() + 40

    def walk(refs, level):
        for file, at in refs:
            if len(out) >= 200:
                return
            holder = where.of(file, at)
            if file in where.closed:                                         # 没打开看：在哪个函数里不知道，不说成「最外层」，也不往上追
                out.append(f"{'  ' * level}• {_shown(file, root)}:{at}（这个文件在外面，没有打开看它在哪个函数里）")
                continue
            if holder is not None and holder["line"] == at:                  # 定义自己那一行
                continue
            again = holder is not None and (file, holder["line"]) in seen
            out.append(f"{'  ' * level}• {_shown(file, root)}:{at}" + (f"（在 {holder['name']} 里{'，上面列过' if again and level < depth else ''}）" if holder else "（最外层）"))
            if holder is None or again or level >= depth or holder["kind"] == "class":
                continue
            seen.add((file, holder["line"]))
            if time.monotonic() > end:
                out.append(f"{'  ' * (level + 1)}…（查得太久，不再往上追）")
                return
            up = _references(holder["name"], file, holder["line"])
            if not isinstance(up, str):
                walk(up[0], level + 1)
    walk(refs, 1)
    return out if len(out) < 200 else [*out, "  …太多了，只列到这里"]


JEDI_FILES = 300
_jedi_lock = threading.RLock()


@contextmanager
def jedi_sees_all():
    """jedi 找引用时，写着这个名字的文件只解析前 30 个，后面的不看、也不说：45 个文件用到的函数只报 31 处（实测）。
    这里放到 JEDI_FILES 个；它没有给别人调的口子，只能改它模块里的数。"""
    from jedi.inference import references as inner
    names = [n for n in ("_PARSED_FILE_LIMIT", "_OPENED_FILE_LIMIT") if hasattr(inner, n)]
    with _jedi_lock:
        old = [getattr(inner, n) for n in names]
        for n, much in zip(names, (JEDI_FILES + 1, 100_000)):
            setattr(inner, n, much)
        try:
            yield
        finally:
            for n, was in zip(names, old):
                setattr(inner, n, was)


def files_with(root, name) -> int:
    """项目里有几个 Python 文件写着这个名字。"""
    from .code_graph import project_files
    word, found = re.compile(rb"(?<![\w])" + re.escape(name.encode()) + rb"(?![\w])"), 0
    for full, *_more in project_files(root, (".py", ".pyi")):
        try:
            with open(full, "rb") as f:
                found += bool(word.search(f.read()))
        except OSError:
            continue
    return found


def _jedi_note(root, name) -> str:
    """jedi 看不全的时候说一声，别让人当成全部。"""
    n = files_with(root, name)
    if len(name) <= 2 and n > 1:
        return f"jedi，名字太短只看了这个文件；一共 {n} 个文件里写着它，用 search_files 找"
    return f"jedi，只看了前 {JEDI_FILES} 个写着它的文件，一共 {n} 个，后面的用 search_files 找" if n > JEDI_FILES else "jedi"


def _references(name, path, line):
    """([(完整路径, 第几行)], 谁查的, 根目录)；查不了是一句说明。"""
    proj_dir = work_root(_find_path(path)) if path else _project_cwd()
    resolved = src = None
    if path:
        resolved = _find_path(path)
        if reject := _subagent_path_rejection(resolved, "文件"):
            return reject
        try:
            with open(resolved, encoding="utf-8") as f:
                src = f.read()
        except Exception as e:
            src = None
            failed = f"读取 {path} 失败: {e}"
        at, col = _pick_symbol_pos(src or "", name, line)
        if src is not None and not at:
            return f"在 {path} 里未找到符号 `{name}`；留空 path 可先在项目里定位定义再找引用。"
        if at:
            try:
                from . import lsp_client
                if resp := lsp_client.references(name, resolved, at, col):
                    ok = _reach()
                    found = [(loc["file"] if os.path.isabs(loc["file"]) else os.path.join(proj_dir, loc["file"]), loc["line"]) for loc in resp]
                    return [(file, at_line) for file, at_line in found if ok(file)], "LSP", proj_dir
            except Exception:
                pass                                     # LSP 不可用，继续降级
        # 非 Python 文件：LSP 没命中就别用 jedi 硬解析（它只懂 Python）
        if os.path.splitext(path)[1].lower() not in (".py", ".pyw", ".pyi"):
            return _non_python_nav_hint(path, "引用")
        if src is None:
            return failed
    try:
        import jedi
    except ImportError:
        return ("未安装 jedi（pip install jedi，或装 pyright/pylsp 启用精准代码导航）；"
                "可改用 search_files 正则搜引用。")
    proj, refs = jedi.Project(proj_dir), []
    if path:
        script = jedi.Script(code=src, path=resolved, project=proj)
        spots = _locate_all_symbols(src, name)
        with jedi_sees_all():
            for ln, col in sorted(spots, key=lambda s: s[0] != line):        # 说了第几行的先试那一行
                if refs := script.get_references(ln, col, include_builtins=False):
                    break
        if not refs:
            return (f"在 {path} 里没找到 `{name}` 的可解析引用（可能只是注释/字符串里提到它）；"
                    f"留空 path 可先在全项目定位定义再找引用。")
    else:
        ok = _reach()
        defs = [d for d in proj.search(name) if not d.module_path or ok(d.module_path)]
        if not defs:
            return f"项目里没找到符号 `{name}`，无引用可查。"
        with jedi_sees_all():
            refs = jedi.Script(path=str(defs[0].module_path), project=proj).get_references(defs[0].line, defs[0].column, include_builtins=False)
    ok = _reach()
    return [(str(r.module_path), r.line) for r in refs if r.module_path and ok(r.module_path)], _jedi_note(proj_dir, name), proj_dir
