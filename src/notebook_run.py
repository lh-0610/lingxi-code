"""notebook_run：把 Jupyter 笔记本从头跑到某一格，输出写回文件。

不需要装 Jupyter：执行器（RUNNER）只用标准库，交给项目自己的 Python（和 run_tests 挑的是同一个）去跑，
每跑完一格把结果写成一行 JSON，这边边等边收——中途停止、超时，跑完的那几格照样留得下来。

- **每次都从第一格、干净的状态跑**：只跑中间一格的话，前面的变量都没有；留着上一次的又分不清是哪来的。
- 出错就停，后面几格的输出还是旧的，要说清楚。
- `!命令`、`%matplotlib`、`%time` 认得；别的 % 命令认不全，碰到就停下说明，不装作跑过了。
- 确认卡和跑脚本一样（`python -` 加全部代码）：危险命令、会写文件的脚本照样认得出来。
"""
import base64
import contextlib
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid

from langchain_core.tools import tool

from . import session as _session
from . import state
from .paths import logger
from .tools_common import _no_ui_refusal, _outside_project, _project_cwd, _find_path, _subagent_command_rejection, _subagent_path_rejection, work_root
from .tools_notebook import _dump, _source_text

MAX_SECONDS = 3600
CELL_CHARS, ALL_CHARS = 3000, 14_000

RUNNER = r'''
import ast, asyncio, base64, builtins, io, json, linecache, os, re, subprocess, sys, time, traceback, types
from contextlib import redirect_stdout, redirect_stderr
cells = json.load(open(sys.argv[1], encoding="utf-8"))
report = open(sys.argv[2], "a", encoding="utf-8")
sys.argv = [""]
sys.path.insert(0, os.getcwd())
LIMIT = 1000000
outputs, count = [], 0


class Out(io.TextIOBase):
    """print 的字：连着的同一路并成一条。"""
    encoding = "utf-8"
    def __init__(self, name): self.name_ = name
    def writable(self): return True
    def isatty(self): return False
    def write(self, text):
        text = str(text)
        if outputs and outputs[-1].get("name") == self.name_:
            old = outputs[-1]["text"]
            outputs[-1]["text"] = old if len(old) > LIMIT else old + text
        elif text:
            outputs.append({"output_type": "stream", "name": self.name_, "text": text})
        return len(text)


KINDS = [("_repr_html_", "text/html"), ("_repr_markdown_", "text/markdown"), ("_repr_svg_", "image/svg+xml"), ("_repr_png_", "image/png"), ("_repr_jpeg_", "image/jpeg"), ("_repr_latex_", "text/latex"), ("_repr_json_", "application/json")]


def bundle(value):
    data = {"text/plain": repr(value)}
    many = getattr(value, "_repr_mimebundle_", None)
    if callable(many) and not isinstance(value, type):
        try:
            got = many(include=None, exclude=None)
            data.update(got[0] if isinstance(got, tuple) else got or {})
        except Exception:
            pass
    for method, mime in KINDS:
        f = getattr(value, method, None)
        if mime in data or not callable(f) or isinstance(value, type):
            continue
        try:
            got = f()
        except Exception:
            continue
        got = got[0] if isinstance(got, tuple) else got
        if got is not None:
            data[mime] = got
    return {k: base64.b64encode(v).decode() if isinstance(v, bytes) else v for k, v in data.items()}


def display(*values, **_more):
    for v in values:
        outputs.append({"output_type": "display_data", "data": bundle(v), "metadata": {}})


def shim():
    """没装 IPython 时，笔记本里常见的 from IPython.display import … 也得能用。"""
    class Rich:
        def __init__(self, data=None, url=None, filename=None, **_more):
            if filename: data = open(filename, "rb").read()
            self.data = data if data is not None else url
        def __repr__(self): return "<%s>" % type(self).__name__
    def make(name, method): return type(name, (Rich,), {method: lambda self: self.data})
    m = types.ModuleType("IPython.display")
    m.display, m.clear_output = display, lambda *a, **k: outputs.clear()
    for name, method in (("HTML", "_repr_html_"), ("Markdown", "_repr_markdown_"), ("SVG", "_repr_svg_"), ("Latex", "_repr_latex_"), ("JSON", "_repr_json_"), ("Image", "_repr_png_")):
        setattr(m, name, make(name, method))
    top = types.ModuleType("IPython")
    top.display, top.get_ipython = m, lambda: None
    sys.modules["IPython"], sys.modules["IPython.display"] = top, m


try:
    import IPython.display
    IPython.display.display = display
except ImportError:
    shim()


def figures():
    """画了没显示的图：每格跑完收走，和 %matplotlib inline 一样。"""
    plt = sys.modules.get("matplotlib.pyplot")
    if plt is None:
        return
    for n in plt.get_fignums():
        buf, fig = io.BytesIO(), plt.figure(n)
        fig.savefig(buf, format="png", bbox_inches="tight")
        outputs.append({"output_type": "display_data", "data": {"image/png": base64.b64encode(buf.getvalue()).decode(), "text/plain": repr(fig)}, "metadata": {}})
    plt.close("all")


def shell(line):
    done = subprocess.run(line, shell=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for enc in ("utf-8", "gbk"):
        try:
            text = done.stdout.decode(enc); break
        except UnicodeDecodeError:
            text = done.stdout.decode("utf-8", "replace")
    print(text.replace("\r\n", "\n"), end="")
    return done.returncode


class Unknown(Exception):
    pass


def plain(source):
    """! 和 % 开头的行换成 Python。认不得的 % 命令不能装作没看见。"""
    lines, timed = source.split("\n"), False
    first = next((i for i, l in enumerate(lines) if l.strip()), None)
    if first is not None and lines[first].startswith("%%"):
        if lines[first].split()[0] not in ("%%time", "%%capture"):
            raise Unknown(lines[first].split()[0])
        timed = lines[first].startswith("%%time")
        lines[first] = ""
    try:                                     # 本来就是合法的 Python（字符串里有 ! 和 % 开头的行）就一个字不动
        ast.parse("\n".join(lines), type_comments=False)
        return "\n".join(lines), timed
    except SyntaxError:
        pass
    for i, line in enumerate(lines):
        m = re.match(r"(\s*)(!|%)(.*)$", line)
        if not m:
            continue
        pad, mark, rest = m.groups()
        name, _, arg = rest.partition(" ")
        if mark == "!":
            lines[i] = "%s__shell__(%r)" % (pad, rest.lstrip("!"))
        elif name == "pip":
            lines[i] = "%s__shell__(%r)" % (pad, '"%s" -m pip %s' % (sys.executable, arg))
        elif name == "time":
            lines[i] = pad + arg.strip()
        elif name in ("matplotlib", "load_ext", "autoreload", "config"):
            lines[i] = pad + "pass"
        elif name == "cd":
            lines[i] = "%s__import__('os').chdir(%r)" % (pad, arg.strip().strip("'\""))
        else:
            raise Unknown("%" + name)
    return "\n".join(lines), timed


def no_input(prompt=""):
    raise EOFError("笔记本在这里跑时不能等人输入")


space = types.ModuleType("__main__")
sys.modules["__main__"] = space
space.__dict__.update(display=display, get_ipython=lambda: None, __shell__=shell)
builtins.input = no_input
loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)


def run(code):
    got = eval(code, space.__dict__)
    return loop.run_until_complete(got) if code.co_flags & 0x80 else got       # 最外层直接写 await 的


for cell in cells:
    outputs.clear()
    count += 1
    name, ok, began = "<第 %d 格>" % cell["cell"], True, time.time()
    with redirect_stdout(Out("stdout")), redirect_stderr(Out("stderr")):
        try:
            source, timed = plain(cell["source"])
            linecache.cache[name] = (len(source), None, source.splitlines(True), name)
            tree = ast.parse(source, name)
            last = tree.body.pop() if tree.body and isinstance(tree.body[-1], ast.Expr) and not source.rstrip().endswith(";") else None
            run(compile(tree, name, "exec", ast.PyCF_ALLOW_TOP_LEVEL_AWAIT, dont_inherit=True))
            value = run(compile(ast.Expression(last.value), name, "eval", ast.PyCF_ALLOW_TOP_LEVEL_AWAIT, dont_inherit=True)) if last else None
            figures()
            if value is not None and not (last and isinstance(last.value, ast.Call) and getattr(last.value.func, "id", "") == "__shell__"):
                space.__dict__["_"] = value
                outputs.append({"output_type": "execute_result", "execution_count": count, "data": bundle(value), "metadata": {}})
            if timed:
                print("Wall time: %.3g s" % (time.time() - began))
        except Unknown as e:
            ok = False
            outputs.append({"output_type": "error", "ename": "不支持", "evalue": "%s 在这里跑不了，要用 Jupyter 跑" % e, "traceback": []})
        except BaseException as e:
            ok = isinstance(e, SystemExit) and not e.code
            if not ok:
                figures()
                trace = traceback.TracebackException.from_exception(e)
                trace.stack = traceback.StackSummary.from_list([f for f in trace.stack if f.filename != __file__])
                outputs.append({"output_type": "error", "ename": type(e).__name__, "evalue": str(e), "traceback": "".join(trace.format()).splitlines()})
    report.write(json.dumps({"cell": cell["cell"], "count": count, "ok": ok, "seconds": time.time() - began, "outputs": outputs}, ensure_ascii=False, default=str) + "\n")
    report.flush()
    if not ok:
        break
os._exit(0)
'''


class _Refused(Exception):
    pass


@tool(parse_docstring=True)
def notebook_run(path: str, cell: int = 0, timeout: int = 600, save: bool = True) -> str:
    """运行 Jupyter 笔记本（Python）：从第一格起、干净的状态跑到第几格，返回每格的输出，并写回文件。改了代码格以后用它看结果。

    Args:
        path: .ipynb 文件。
        cell: 跑到第几格（和 read_file 显示的「### Cell N」一致），0 是全部。
        timeout: 一共最多跑几秒。
        save: 把输出写回文件；只想看结果写 false。
    """
    try:
        return _run(path, int(cell), max(1, min(int(timeout), MAX_SECONDS)), save)
    except _Refused as e:
        return str(e)
    except Exception as e:
        logger.warning("跑笔记本出错", exc_info=True)
        return f"没有跑：{type(e).__name__}: {e}"


def _run(path, upto, seconds, save) -> str:
    from .tools_check import _resolve_python
    full = _find_path(path)
    if reject := _subagent_path_rejection(full, "文件"):
        raise _Refused(reject)
    if not full.lower().endswith(".ipynb") or not os.path.isfile(full):
        raise _Refused(f"没有跑：{full} 不是 .ipynb 文件，或者不存在")
    with open(full, "rb") as f:
        raw = f.read()
    original = raw.decode("utf-8").replace("\r\n", "\n")
    try:
        nb = json.loads(original)
        cells = nb["cells"]
    except (ValueError, KeyError, TypeError):
        raise _Refused("没有跑：不是有效的 .ipynb") from None
    meta = nb.get("metadata") or {}
    language = (meta.get("kernelspec") or {}).get("language") or (meta.get("language_info") or {}).get("name") or "python"
    if language.lower() not in ("python", "python3", "ipython"):
        raise _Refused(f"没有跑：这个笔记本是 {language} 的，只会跑 Python 的")
    if not 0 <= upto <= len(cells):
        raise _Refused(f"没有跑：cell 超出范围，一共 {len(cells)} 格")
    todo = [{"cell": n, "source": _source_text(c)} for n, c in enumerate(cells[:upto or len(cells)], 1) if isinstance(c, dict) and c.get("cell_type") == "code" and _source_text(c).strip()]
    if not todo:
        raise _Refused("没有跑：没有代码格")
    python = _resolve_python(work_root(full) or _project_cwd())
    save = save and (not _outside_project(full) or _ask_outside(full))
    _ask(full, todo, upto or len(cells), save)
    from .workspace_changes import track_workspace_changes
    with track_workspace_changes(_project_cwd()):
        done, why = _execute(python, todo, os.path.dirname(full), seconds)
        note = _save(full, raw, original, nb, done) if save and done else ""
    return _tell(full, todo, done, why, note, save, len(cells))


def _ask_outside(full) -> bool:
    """项目外的文件：写回去要另外问（和别的写盘工具一样）。不同意就只跑不写。"""
    from .tools_edit import _confirm_file_write
    return _confirm_file_write(full, "", "把跑出来的输出写回这个笔记本，代码不动\n")[0]


def _shell_lines(todo) -> list:
    """代码格里会当命令跑的行（`!` 和 `%pip`），去掉重复的。宁可多认：字符串里碰巧以 ! 开头的行也算进来，多问一句。"""
    found = (m[1].strip() for c in todo for m in re.finditer(r"^[ \t]*(?:!+|%(?=pip\b))(.*)$", c["source"], re.M))
    return list(dict.fromkeys(filter(None, found)))


def _ask(full, todo, upto, save) -> None:
    from . import hooks
    code = "\n\n".join(f"# ── 第 {c['cell']} 格 ──\n{c['source']}" for c in todo)
    shell = _shell_lines(todo)
    for one, script in (("python -", code), *((s, "") for s in shell)):
        blocked, _note = hooks.before_command(one, stdin=script)            # 用户设的「执行命令前」规则也管它
        if blocked:
            raise _Refused(blocked)
    if getattr(_session.current_session(), "is_subagent", False):
        for one in ("python -\n" + code, *shell):
            if reject := _subagent_command_rejection(one, os.path.dirname(full)):
                raise _Refused(reject)
        return
    ui = getattr(state, "ui_ref", None)
    if ui is None:
        if refusal := _no_ui_refusal("运行笔记本"):
            raise _Refused(refusal)
        return
    head = f"# 笔记本 {full}，从头跑到第 {upto} 格" + ("，输出写回文件\n\n" if save else "，不写回文件\n\n")
    try:
        allowed, said = ui.confirm_command("python -", stdin=head + code)
        for one in shell:                    # `!` 行就是命令：照 run_command 的规矩各过一遍，不能因为写在笔记本里就不问了
            if not allowed:
                break
            allowed, said = ui.confirm_command(one)
    except Exception as e:
        raise _Refused(f"用户确认对话框出错，没有跑: {e}") from None
    if not allowed:
        raise _Refused("已拒绝：用户不允许运行。" + (f"\n用户补充说明：{said}" if said else ""))


@contextlib.contextmanager
def _workdir():
    """临时文件夹。不用 tempfile.TemporaryDirectory：它只给建它的人和管理员，灵犀带着管理员权限时归管理员组，去掉权限的 Python 就进不去了。"""
    work = os.path.join(tempfile.gettempdir(), f"lingxi_nb_{uuid.uuid4().hex}")
    os.mkdir(work)
    try:
        yield work
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _execute(python, todo, cwd, seconds) -> tuple:
    """([每一格的结果], 没跑完的原因)。"""
    from . import win_rights
    from .background import _kill_proc_tree
    from .tools_exec import _command_env
    with _workdir() as work:
        runner, given, report, errors = (os.path.join(work, n) for n in ("runner.py", "cells.json", "report.jsonl", "err.txt"))
        with open(runner, "w", encoding="utf-8") as f:
            f.write(RUNNER)
        with open(given, "w", encoding="utf-8") as f:
            json.dump(todo, f, ensure_ascii=False)
        env = {**_command_env(), "MPLBACKEND": "Agg", "PYTHONUTF8": "1"}
        end, why = time.monotonic() + seconds, ""
        with open(errors, "wb") as err:
            proc = win_rights.popen([python, "-X", "utf8", runner, given, report], cwd=cwd, env=win_rights.git_env(env, cwd), stdin=subprocess.DEVNULL, stdout=err, stderr=err)
            while True:
                try:
                    proc.wait(.3)
                    break
                except subprocess.TimeoutExpired:
                    if state.stop_flag or time.monotonic() > end:
                        why = "用户停止了" if state.stop_flag else f"超过 {seconds} 秒，停下了"
                        _kill_proc_tree(proc)
                        break
        done = _finished(report)
        if not why and (not done or done[-1]["ok"] and len(done) < len(todo)):
            with open(errors, "rb") as f:
                tail = f.read()[-1500:].decode("utf-8", "replace").strip()
            why = f"Python 自己退出了（退出码 {proc.returncode}）" + (f"：{tail}" if tail else "")
        return done, why


def _finished(report) -> list:
    """执行器写好的结果，一行一格。最后一行可能正写到一半就被停掉了，不要。"""
    done = []
    try:
        with open(report, encoding="utf-8", errors="replace") as f:
            for line in f:
                done.append(json.loads(line))
    except (OSError, ValueError):
        pass
    return done


def _lines(text):
    return text.splitlines(keepends=True) if isinstance(text, str) else text


def _save(full, raw, original, nb, done) -> str:
    """只换跑过的那几格的输出和序号，别的一个字不动。"""
    from .tools_edit import _locked_write
    new = copy.deepcopy(nb)
    for one in done:
        cell = new["cells"][one["cell"] - 1]
        cell["execution_count"] = one["count"]
        cell["outputs"] = [{k: _lines(v) if k == "text" else {m: _lines(d) if m.startswith("text/") or m.endswith("svg+xml") else d for m, d in v.items()} if k == "data" else v for k, v in out.items()} for out in one["outputs"]]
    ok, note = _locked_write("notebook_run", full, raw, _dump(new, original), "写入")
    return note if ok else f"\n⚠️ 输出没写回去：{note}"


def _tell(full, todo, done, why, note, save, total) -> str:
    lines, left, shown = [], ALL_CHARS, 0
    folder = os.path.join(tempfile.gettempdir(), "lingxi_notebook_" + hashlib.sha256(full.encode()).hexdigest()[:10])
    for one in done:
        text = _outputs(one, folder)
        text = text if len(text) <= CELL_CHARS else text[:CELL_CHARS // 2] + f"\n……（中间省略 {len(text) - CELL_CHARS} 字）\n" + text[-CELL_CHARS // 2:]
        if len(text) > left and one["ok"]:
            shown += 1
            continue
        left -= len(text)
        lines.append(f"### Cell {one['cell']}（{one['seconds']:.1f} 秒）{'' if one['ok'] else ' 出错'}\n{text or '（没有输出）'}")
    failed = next((o for o in done if not o["ok"]), None)
    ran = f"跑了 {len(done)} 个代码格"
    if failed:
        head = f"{ran}，第 {failed['cell']} 格出错，停在这里"
    elif why:
        head = f"{ran}就停了：{why}"
    else:
        head = f"成功：{ran}，没有出错"
    missed = [c["cell"] for c in todo[len(done):]]
    if missed:
        head += f"。第 {missed[0]} 格起没有跑" + ("，文件里还是旧的输出" if save else "")
    if shown:
        lines.append(f"（还有 {shown} 格的输出太长没列出来，用 read_file 看文件）")
    return f"{head}：{full}\n" + "\n\n".join(lines) + (note if save else "\n（没有写回文件）")


def _outputs(one, folder) -> str:
    """一格的输出写成字。图存到临时目录，模型能看图的话用 read_image 看。"""
    out = []
    for n, o in enumerate(one["outputs"], 1):
        kind = o["output_type"]
        if kind == "stream":
            out.append(("[stderr] " if o["name"] == "stderr" else "") + o["text"].rstrip("\n"))
        elif kind == "error":
            out.append("\n".join(o["traceback"][-25:]) or f"{o['ename']}: {o['evalue']}")
        else:
            data = o["data"]
            image = next((m for m in ("image/png", "image/jpeg") if isinstance(data.get(m), str)), None)
            if image:
                os.makedirs(folder, exist_ok=True)
                file = os.path.join(folder, f"cell{one['cell']}_{n}.{image[6:]}")
                try:
                    with open(file, "wb") as f:
                        f.write(base64.b64decode(data[image]))
                    out.append(f"[图：{file}]")
                    continue
                except (OSError, ValueError):
                    pass
            out.append(str(data.get("text/plain") or f"[{'、'.join(data)}]"))
    return "\n".join(out)
