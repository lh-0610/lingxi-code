"""控制逻辑（src/control/）：不依赖 Qt，不起窗口就能测发送、排队、准入。

前半是守门：不许 import Qt 或 src.ui，用到的界面能力都在 ui_port 里写了、Qt 那边都接了。
后半用一个假界面走主要路径，规则和真窗口是同一份代码；真窗口上的行为见
test_b09_exit_barrier.py、test_b09b_input_queue.py、test_control_window_rules.py。
"""
import ast
import inspect
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.control import ChatControl
from src.control.ui_port import EVENTS, ControlUI, MessagesUI

ROOT = Path(__file__).resolve().parent.parent
FILES = sorted((ROOT / "src" / "control").glob("*.py"))


def _tree(path):
    return ast.parse(path.read_text(encoding="utf-8"))


# ══════════════════════════════════════════════════════════════
# 守门
# ══════════════════════════════════════════════════════════════

@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_no_qt_and_no_ui_imports(path):
    """函数里面的 import 也算：那种只在走到时才报错。"""
    bad = []
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Import):
            bad += [a.name for a in node.names if a.name.split(".")[0] in ("PySide6", "shiboken6")
                    or a.name.startswith("src.ui")]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names = [f"{module}.{a.name}".strip(".") for a in node.names]
            bad += [n for n in names if n.split(".")[0] in ("PySide6", "shiboken6")
                    or n.startswith("src.ui") or (node.level == 2 and n.split(".")[0] == "ui")]
    assert bad == [], f"{path.name} 里 import 了界面的东西：{bad}"


def test_importing_it_does_not_bring_in_the_ui():
    """间接的也不行。（PySide6.QtCore 会被 src/debug_log.py 带进来，那是后端原有的，不算。）"""
    code = ("import sys, src.control; print([m for m in sys.modules if m.startswith('src.ui') "
            "or m in ('PySide6.QtWidgets', 'PySide6.QtGui')])")
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONUTF8="1")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", env=env, cwd=ROOT, timeout=60)
    assert out.returncode == 0, out.stderr[-800:]
    assert out.stdout.strip().splitlines()[-1] == "[]"


def _chains(path):
    """self.ui.xxx / self.ui.messages.xxx 用到的名字，和 self.ui.post 的事件名。"""
    ui, messages, events = set(), set(), set()
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Attribute):
            text = ast.unparse(node)
            if text.startswith("self.ui.messages."):
                messages.add(text.split(".")[3])
            elif text.startswith("self.ui."):
                ui.add(text.split(".")[2])
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "self.ui.post":
            events.add(ast.literal_eval(node.args[0]))
    return ui, messages, events


def test_everything_asked_of_the_ui_is_in_the_port():
    declared = set(dir(ControlUI)) | set(ControlUI.__annotations__)
    for path in FILES:
        ui, messages, events = _chains(path)
        assert ui <= declared, f"{path.name} 用了接口里没有的 {ui - declared}"
        assert messages <= set(dir(MessagesUI)), f"{path.name}：{messages - set(dir(MessagesUI))}"
        assert events <= set(EVENTS), f"{path.name}：{events - set(EVENTS)}"


def test_the_window_offers_every_event_and_every_entry():
    """每件事都有信号；控制逻辑对外的方法在窗口上都有同名入口，参数也一样——
    控制逻辑内部互相调用时走的就是窗口上的那个。"""
    from src.ui.chat_window import ChatUI
    from src.ui.control_host import SIGNALS, window_name
    from src.ui.widgets import SignalBridge
    assert set(SIGNALS) == set(EVENTS)
    assert all(hasattr(SignalBridge, s) for s in SIGNALS.values())

    def shape(func):
        return [(p.name, p.default) for p in inspect.signature(func).parameters.values()]

    for name, func in inspect.getmembers(ChatControl, inspect.isfunction):
        if name.startswith("_"):
            continue
        entry = getattr(ChatUI, window_name(name), None)
        assert entry is not None, f"窗口上少了 {window_name(name)}"
        assert shape(entry) == shape(func), f"{window_name(name)} 和 {name} 的参数不一样"
