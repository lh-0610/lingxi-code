"""用装在本机的编辑器打开一个文件，停在某一行。只由用户在右键菜单里点出来，模型没有这个工具。

- 用哪个：设置里填了就是它（`external_editor`，要 .exe 的完整路径），没填就按下面的顺序找第一个装了的。
- **直接起 .exe，不经过 `code.cmd`**：批处理会把文件名里的 `&`、`%` 当命令解释。
- **不跟着灵犀一起结束**：后台起的子进程都在「一起结束」的作业里（win_job.py），用户的编辑器要脱离出去，不然灵犀一崩、
  没保存的东西跟着没了。
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
from typing import NamedTuple

_GOTO = lambda path, line: ["-g", f"{path}:{line}"]                  # noqa: E731
_COLON = lambda path, line: [f"{path}:{line}"]                       # noqa: E731
_NPP = lambda path, line: [f"-n{line}", path]                        # noqa: E731
_JETBRAINS = lambda path, line: ["--line", str(line), path]          # noqa: E731
# (名字, 程序文件名, 命令行里叫什么, 常见的安装位置, 怎么说行号)；按这个顺序找
_KNOWN = (
    ("VS Code", "Code.exe", "code", (r"%LOCALAPPDATA%\Programs\Microsoft VS Code", r"%ProgramFiles%\Microsoft VS Code"), _GOTO),
    ("Cursor", "Cursor.exe", "cursor", (r"%LOCALAPPDATA%\Programs\cursor",), _GOTO),
    ("Windsurf", "Windsurf.exe", "windsurf", (r"%LOCALAPPDATA%\Programs\Windsurf",), _GOTO),
    ("Zed", "Zed.exe", "zed", (r"%LOCALAPPDATA%\Programs\Zed",), _COLON),
    ("PyCharm", "pycharm64.exe", "", (r"%ProgramFiles%\JetBrains\*\bin", r"%LOCALAPPDATA%\Programs\PyCharm*\bin"), _JETBRAINS),
    ("IntelliJ IDEA", "idea64.exe", "", (r"%ProgramFiles%\JetBrains\*\bin", r"%LOCALAPPDATA%\Programs\IntelliJ*\bin"), _JETBRAINS),
    ("WebStorm", "webstorm64.exe", "", (r"%ProgramFiles%\JetBrains\*\bin", r"%LOCALAPPDATA%\Programs\WebStorm*\bin"), _JETBRAINS),
    ("Sublime Text", "sublime_text.exe", "subl", (r"%ProgramFiles%\Sublime Text",), _COLON),
    ("Notepad++", "notepad++.exe", "", (r"%ProgramFiles%\Notepad++", r"%ProgramFiles(x86)%\Notepad++"), _NPP),
)
_BREAKAWAY = 0x01000000                      # CREATE_BREAKAWAY_FROM_JOB
_last = None                                 # 上次自动找到的：翻一遍 PATH 要几十毫秒，菜单等不起


class Editor(NamedTuple):
    name: str
    exe: str
    at_line: object                          # (路径, 行号) → 参数；None：不知道它怎么认行号，只打开文件


def _installed(exe, command, places) -> str:
    for place in places:
        full = os.path.expandvars(place)
        if "%" in full:                      # 没有这个环境变量
            continue
        for found in sorted(glob.glob(os.path.join(glob.escape(full).replace("[*]", "*"), exe)), reverse=True):       # 装了几个版本用新的
            if os.path.isfile(found):
                return found
    at = shutil.which(command) if command else None
    for _ in range(4 if at else 0):          # …\bin\code.cmd 往上找 Code.exe；Cursor 的在 resources\app\bin 里
        at = os.path.dirname(at)
        if os.path.isfile(os.path.join(at, exe)):
            return os.path.join(at, exe)
    return ""


def find() -> Editor | None:
    """用哪个编辑器。设置里填的不能用（不是 .exe、文件没了）是 None，不悄悄换成别的。"""
    global _last
    from . import config
    chosen = config.EXTERNAL_EDITOR
    if chosen:
        if not chosen.lower().endswith(".exe") or not os.path.isfile(chosen):
            return None
        base = os.path.basename(chosen).lower()
        known = next((k for k in _KNOWN if k[1].lower() == base), None)
        return Editor(known[0], chosen, known[4]) if known else Editor(os.path.splitext(os.path.basename(chosen))[0], chosen, None)
    if _last is not None and os.path.isfile(_last.exe):
        return _last
    _last = next((Editor(name, found, at_line) for name, exe, command, places, at_line in _KNOWN
                  if (found := _installed(exe, command, places))), None)
    return _last


def arguments(editor: Editor, path: str, line: int = 0) -> list:
    path = os.path.abspath(path)             # 完整路径：以 - 开头的文件名不会被当成参数
    return [editor.exe, *(editor.at_line(path, line) if line > 0 and editor.at_line else [path])]


def _env() -> dict:
    """外壳留下的 ELECTRON_RUN_AS_NODE 会让 VS Code 当成命令行程序跑，打不开窗口。"""
    return {k: v for k, v in os.environ.items() if not k.upper().startswith(("ELECTRON_", "LINGXI_"))}


def open_at(path: str, line: int = 0, editor: Editor | None = None):
    """打开。做不成抛 OSError，话能直接给用户看。"""
    editor = editor or find()
    if editor is None:
        raise OSError("没找到编辑器。在 设置 → 高级 里填上它的 .exe")
    if not os.path.isfile(path):
        raise OSError("文件已经不在了")
    how = {"env": _env(), "cwd": os.path.dirname(editor.exe), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    args = arguments(editor, path, line)
    try:
        subprocess.Popen(args, creationflags=_BREAKAWAY, **how)
    except PermissionError:                  # 灵犀自己又被别的程序放在一个不让脱离的作业里
        subprocess.Popen(args, **how)
