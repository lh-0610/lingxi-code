"""给后台命令输入（send_input）。起真的子进程，一问一答。"""
import sys
import time

import pytest

import src.tools as tools
from src import background, permission_modes as pm, run_records, session, state, streaming
from src.tools_exec import _run_command, read_background_output, send_input
from test_tools_fs import _no_real_models, workspace  # noqa: F401

ASK = """import sys
print("开始")
name = input("你叫什么? ")
print("你好", name)
while True:
    line = sys.stdin.readline()
    if not line:
        print("没有了")
        break
    if line.strip() == "quit":
        print("再见")
        break
    print("收到", repr(line))
"""


class UI:
    def __init__(self, allow=True):
        self.allow, self.seen = allow, []

    def show_message(self, *a, **k):
        pass

    def confirm_command(self, text, kind="command", **_k):
        self.seen.append((kind, text))
        return (self.allow, "" if self.allow else "别动") if kind == pm.KIND_INPUT else (True, "")


@pytest.fixture
def ui(workspace):  # noqa: F811
    state.ui_ref = UI()
    yield state.ui_ref
    background.stop_all(5)
    state.ui_ref = None


def start(workspace, code=ASK, interactive=True):  # noqa: F811
    (workspace / "t.py").write_text(code, encoding="utf-8")
    out = _run_command(f'"{sys.executable}" t.py', None, True, "", interactive)
    assert out.startswith("已后台启动"), out
    return out.split("[")[1].split("]")[0], out


def until(bg_id, words):
    end = time.monotonic() + 15
    while time.monotonic() < end:
        text = read_background_output.invoke({"bg_id": bg_id})
        if words in text:
            return text
        time.sleep(.05)
    raise AssertionError(text)


def say(bg_id, text="", **more):
    return send_input.invoke({"bg_id": bg_id, "text": text, **more})


def test_question_and_answer(ui, workspace):  # noqa: F811
    bg_id, out = start(workspace)
    assert f"send_input('{bg_id}'" in out
    text = until(bg_id, "你叫什么? ")
    assert "可能在等输入（用 send_input 回答）" in text, "提示没有换行，以前读不到"
    begin = time.monotonic()
    out = say(bg_id, "张三")
    assert time.monotonic() - begin < 5, "说完了就回来，不用等到时间"
    assert "你好 张三" in out and "开始" not in out and "运行中" in out, "只给新的输出"
    assert "收到 'a b\\n'" in say(bg_id, "a b") and "收到 '\\n'" in say(bg_id)
    out = say(bg_id, "quit")
    assert "再见" in out and "已经退出了" in say(bg_id, "x")


def test_a_last_line_without_a_break_is_shown_once(ui, workspace):  # noqa: F811
    bg_id, _out = start(workspace, "print('最后一句', end='', flush=True)\n")
    owner = session.current_session().background_owner_id
    end = time.monotonic() + 15
    while not background.get_snapshot(bg_id, owner_id=owner)["output_complete"]:
        assert time.monotonic() < end
        time.sleep(.05)
    assert read_background_output.invoke({"bg_id": bg_id}).count("最后一句") == 1


def test_the_card_shows_the_command_the_question_and_the_answer(ui, workspace):  # noqa: F811
    bg_id, _out = start(workspace)
    until(bg_id, "你叫什么? ")
    ui.allow = False
    out = say(bg_id, "张三")
    kind, text = ui.seen[-1]
    assert "已拒绝" in out and "别动" in out and kind == pm.KIND_INPUT and "t.py" in text and "它最后说：" in text and "你叫什么?" in text and text.endswith("输入：\n张三")
    assert "你好" not in read_background_output.invoke({"bg_id": bg_id})


@pytest.mark.parametrize("mode, allowed", [("manual", False), ("accept_edits", False), ("auto", False), ("bypass", True)])
def test_always_asked_never_remembered(workspace, mode, allowed):  # noqa: F811
    """对着 REPL 打一行就等于跑一段代码。"""
    sess = session.current_session()
    pm.apply(sess, mode)
    got = pm.check_command(sess, "y", kind=pm.KIND_INPUT)
    assert got.allowed == allowed and got.remember_key == ""


def test_nobody_to_ask_means_no(ui, workspace, monkeypatch):  # noqa: F811
    monkeypatch.setattr(state, "headless_auto_approve", False)
    bg_id, _out = start(workspace)
    until(bg_id, "你叫什么? ")
    state.ui_ref = None
    assert "你好" not in say(bg_id, "张三") and "你好" not in read_background_output.invoke({"bg_id": bg_id})


def test_closing_the_input(ui, workspace):  # noqa: F811
    bg_id, _out = start(workspace)
    until(bg_id, "你叫什么? ")
    say(bg_id, "张三")
    out = say(bg_id, close=True)
    assert "没有了" in out and "收到" not in out and "直接关上" in ui.seen[-1][1]
    bg_id, _out = start(workspace)
    until(bg_id, "你叫什么? ")
    out = say(bg_id, "李四", close=True)
    assert "你好 李四" in out and "没有了" in out


@pytest.mark.parametrize("prompt, blocked", [("Password: ", True), ("Enter passphrase for key '/x/id_rsa': ", True), ("请输入密码：", True), ("password saved. next? ", False), ("Pinging: ", False), ("typing: ", False)])
def test_passwords_are_for_the_user(ui, workspace, prompt, blocked):  # noqa: F811
    bg_id, _out = start(workspace, f"print('x')\ninput({prompt!r})\nprint('过了')\n")
    until(bg_id, prompt.strip())
    out = say(bg_id, "123")
    assert ("要密码" in out and "过了" not in out) == blocked and ("过了" in out) != blocked


def test_commands_started_the_old_way_have_no_input(ui, workspace):  # noqa: F811
    bg_id, out = start(workspace, "import time\nprint('等着? ', end='', flush=True)\ntime.sleep(30)\n", interactive=False)
    assert "send_input" not in out and "回答不了" in until(bg_id, "等着? ") and "没有留输入口" in say(bg_id, "x")
    assert "interactive=True" in _run_command("echo 1", None, True, "x") and "background=True" in _run_command("echo 1", None, False, "", True)


def test_a_program_that_does_not_read(ui, workspace, monkeypatch):  # noqa: F811
    bg_id, _out = start(workspace, "import time\nprint('忙', flush=True)\ntime.sleep(30)\n")
    until(bg_id, "忙")
    monkeypatch.setattr("src.tools_exec.INPUT_WAIT_S", .5)
    assert "（还没有）" in say(bg_id, "x")
    owner = session.current_session().background_owner_id
    assert "不要重发" in background.write_input(bg_id, "字" * 200_000, owner_id=owner, timeout=1), "写满缓冲区也不能卡住；以前说「没有收下」，照着重发它会收到两遍"
    assert "上一次的输入它还没读完" in background.write_input(bg_id, "又一次", owner_id=owner, timeout=1)
    begin = time.monotonic()
    background.stop(bg_id)
    assert time.monotonic() - begin < 8


def test_other_sessions_and_unknown_ids(ui, workspace):  # noqa: F811
    bg_id, _out = start(workspace)
    until(bg_id, "你叫什么? ")
    assert "未找到" in say("bg999", "x") and "未找到" in background.write_input(bg_id, "x\n", owner_id="别的会话") and "太长" in say(bg_id, "x" * 20_001)


def test_long_answers_are_cut_and_stop_works(ui, workspace):  # noqa: F811
    bg_id, _out = start(workspace, "input('? ')\nprint('a' * 20000)\ninput('再? ')\nimport time\nwhile True:\n    print('.', flush=True)\n    time.sleep(.1)\n")
    until(bg_id, "? ")
    out = say(bg_id, "x")
    assert "前面的省略了" in out and len(out) < 9000 and out.rstrip().endswith("再?")
    begin = time.monotonic()
    out = say(bg_id, "x")
    assert out.count(".") > 20 and time.monotonic() - begin < 12, "一直在说的，等到时间就回来"


def test_files_it_changes_are_reported(ui, workspace):  # noqa: F811
    bg_id, _out = start(workspace, "input('? ')\nopen('新的.txt', 'w').write('x')\nprint('写了')\n")
    until(bg_id, "? ")
    assert "新的.txt" in say(bg_id, "y")


def test_how_it_is_listed():
    assert "send_input" not in streaming.PLAN_MODE_READONLY_TOOLS and "send_input" not in streaming.PARALLEL_SAFE_TOOLS and run_records.needs_record("send_input") and "send_input" in tools.TOOL_DISPLAY_NAMES
    assert "bg1 ← 'y'" in str(streaming.describe_tool_call("send_input", {"bg_id": "bg1", "text": "y"}))
