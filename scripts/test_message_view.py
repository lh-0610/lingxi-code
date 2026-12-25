"""消息区收到一轮里的各种事，发给网页的是什么：工具的输出和走秒、脚本、计划步骤、回复上方那行小字、思考。

真窗口、假外壳（不起 Electron），看的是网页照着画的那份数据；画出来是什么样、点开收起、贴底跟随在 test_message_flow_tidy.py，
分组和收起过程的规则在 web/src/messages/state.test.ts。
"""
import pytest
from langchain_core.messages import AIMessage

from src import memory
from src.control import tool_view
from test_shell_view import post, ui, window  # noqa: F401 - 夹具


@pytest.fixture()
def mv(ui):  # noqa: F811
    view = ui.chat_area
    view.clear()
    view.replaying = False
    view.stop_tool_clock()
    ui.wire.said.clear()
    yield view
    view.clear()
    view.replaying = False


def _round_with_reply(mv, model="deepseek-v4-flash"):
    mv.handle("你\n", "user_label")
    mv.handle("修一下登录\n\n", "user_msg")
    mv.handle(f"{model}\n", "ai_label")


def _start(mv, tag, detail):
    mv.handle(f"\n{tag}", "tool_tag")
    mv.handle(f"  {detail}\n", "tool_detail")


def _tool(mv, tag, detail, *outputs):
    _start(mv, tag, detail)
    for out in outputs:
        mv.handle(out, "tool_result")
    mv.handle("", "reset_ai_reply")


def sent(mv, *names):
    """发给网页的这几种操作，按先后。"""
    mv._flush()
    return [op for m in mv._host.wire.said for op in m.get("ops", ()) if op[0] in names]


def rows(mv):
    """网页上的工具行，照它的规矩拼：toolSet 改这一行的几项，toolOut 往后接。"""
    out = {}
    for op in sent(mv, "tool", "toolSet", "toolOut"):
        if op[0] == "tool":
            out[op[1]] = {"tone": "", "status": "", "script": "", "files": [], "stats": [], "doc": "", "out": "", **op[2]}
        elif op[0] == "toolSet":
            out[op[1]].update(op[2])
        else:
            out[op[1]]["out"] += ("\n" if out[op[1]]["out"] else "") + op[2]
    return list(out.values())


class TestToolCards:
    def test_output_goes_into_its_card_and_later_notes_do_not(self, mv):
        _round_with_reply(mv)
        _tool(mv, "📖 读取文件", "src/login.py", "def login():\n    return True\n")
        mv.handle("\n⚠️ 超出上下文窗口，正在压缩历史后重试…\n", "tool_result")
        (row,) = rows(mv)
        assert row["out"] == "def login():\n    return True", "工具结束后的程序提示不能算进工具输出"
        assert [op[1:] for op in sent(mv, "notice")] == [["超出上下文窗口，正在压缩历史后重试…", "orange"]], "提示单独成条，去掉 emoji"

    def test_streamed_lines_accumulate(self, mv):
        _round_with_reply(mv)
        _tool(mv, "⚡ 执行命令", "python -m pytest -q", "collected 3 items\n", "...\n", "3 passed in 0.12s\n", "\n✓ 退出码 0\n")
        (row,) = rows(mv)
        assert row["out"].splitlines() == ["collected 3 items", "...", "3 passed in 0.12s", "✓ 退出码 0"]
        assert (row["tone"], row["status"]) == ("", ""), "退出码 0：做完了不加标记"

    def test_small_pieces_that_come_together_go_out_as_one(self, mv):
        """思考和输出一小段一小段地来：没送出去的并成一条，不让网页一段重画一次（2026-12-08 实测 Qt 版排版吃掉主线程七成）。"""
        _round_with_reply(mv)
        mv.handle("", "think_header")
        text = "先看登录函数的限流逻辑，\n确认计数键带不带来源地址。\n" * 20
        for i in range(0, len(text), 17):
            mv.handle(text[i:i + 17], "think_msg")
        mv.handle("", "think_collapse")
        _start(mv, "⚡ 执行命令", "ls")
        mv.handle("a\n", "tool_result")
        assert [op[1] for op in sent(mv, "thinkText")] == [text], "拼起来就是全文，换行一个不多一个不少"
        mv.handle("b\n", "tool_result")
        assert rows(mv)[0]["out"] == "a\nb", "已经送出去的照常往后接"

    def test_one_line_summary_of_json_args(self):
        one_line = tool_view.one_line
        assert one_line('{\n  "path": "src/ui/fonts.py",\n  "fix": false\n}') == "src/ui/fonts.py"
        assert one_line('{\n  "step": 1,\n  "status": "完成"\n}') == "1  完成"
        # 多行字符串值（_pretty_args 还原了真换行）只取第一行
        assert one_line('{\n  "plan": "[x] 读懂\n[~] 修复",\n  "explanation": "开始"\n}') == "[x] 读懂  开始"
        assert one_line("python -m pytest -q") == "python -m pytest -q"
        assert one_line("") == ""

    def test_tool_tag_carries_claude_code_args_on_the_same_line(self):
        assert tool_view.parse_tag("\n🔧 Bash  ls -la\n") == ("Bash", "ls -la")
        assert tool_view.parse_tag("\n📖 读取文件") == ("读取文件", "")


class TestPlanSteps:
    def test_a_segment_per_step_change_and_status_follows_the_plan(self, mv):
        _round_with_reply(mv)
        plan = [{"text": "读懂登录", "status": "in_progress"}, {"text": "修复", "status": "pending"}]
        mv.on_plan(plan)
        mv.on_plan([dict(it) for it in plan])          # 同一步重复上报：不再插
        assert sent(mv, "step") == [["step", 1, "读懂登录", "in_progress"]]
        mv.on_plan([{"text": "读懂登录", "status": "done"}, {"text": "修复", "status": "in_progress"}])
        assert [op[1:3] for op in sent(mv, "step")] == [[1, "读懂登录"], [2, "修复"]]
        mv.on_plan([{"text": "读懂登录", "status": "done"}, {"text": "修复", "status": "done"}])
        assert len(sent(mv, "step")) == 2 and sent(mv, "stepStatus")[-1] == ["stepStatus", {"1": "done", "2": "done"}]

    def test_replay_follows_only_accepted_plan_changes(self):
        from src.control.replay import replay_plan_change as replay
        plan = replay([], "update_plan", {"plan": "[x] 读懂登录\n[~] 修复\n[ ] 测试"},
                      "计划已更新（1/3 完成）：…")
        assert [it["status"] for it in plan] == ["done", "in_progress", "pending"]
        assert replay(plan, "update_plan", {"plan": "[ ] 别的"}, "计划未更新：已有步骤的文字…") is None
        plan2 = replay(plan, "set_step_status", {"step": 2, "status": "完成"}, "已把第 2 步标为「done」")
        assert [it["status"] for it in plan2] == ["done", "done", "in_progress"], "完成一步后自动推进下一步"
        assert replay(plan2, "set_step_status", {"step": 9, "status": "完成"}, "已把第 9 步") is None
        assert replay(plan2, "read_file", {"path": "a"}, "…") is None


class TestReplyMeta:
    @pytest.fixture(autouse=True)
    def _mode(self, mv, monkeypatch):
        monkeypatch.setattr(mv, "meta_provider", lambda: {"mode": "执行模式"})

    def test_a_live_reply_has_the_mode_and_runs_a_clock(self, mv):
        _round_with_reply(mv)
        assert sent(mv, "turn") == [["turn", "deepseek-v4-flash", "执行模式", True]]
        mv.end_run()
        assert sent(mv, "endRun"), "走秒到这里停（网页记下用时）"

    def test_a_replayed_reply_has_no_clock(self, mv):
        mv.replaying = True
        _round_with_reply(mv)
        assert sent(mv, "turn") == [["turn", "deepseek-v4-flash", "", False]], "历史回复不知道当时的模式，不标"

    def test_model_label_survives_save_and_load(self):
        msg = AIMessage(content="hi", additional_kwargs={"lingxi_model": "deepseek-v4-flash"})
        data = memory._msg_to_dict(msg)
        assert data["lingxi_model"] == "deepseek-v4-flash"
        back = memory._dict_to_msg(data)
        assert back.additional_kwargs.get("lingxi_model") == "deepseek-v4-flash"
        assert "lingxi_model" not in memory._msg_to_dict(AIMessage(content="old"))


class TestToolCardClock:
    """工具还在跑：那一行走秒。没有流式输出的工具（全量测试 9 分钟）原本一动不动，像卡死了。"""

    def test_it_runs_until_the_tool_returns(self, mv):
        _round_with_reply(mv)
        _start(mv, "🧪 跑测试", "全部")
        assert rows(mv)[0]["live"] is True
        mv.handle("", "reset_ai_reply")             # 工具返回
        assert rows(mv)[0]["live"] is False

    def test_redrawn_history_does_not_tick(self, mv):
        mv.replaying = True
        _round_with_reply(mv)
        _start(mv, "🧪 跑测试", "全部")
        assert rows(mv)[0]["live"] is False, "重绘历史时工具早就跑完了"

    def test_stop_freezes_the_clock_without_waiting_for_the_tool(self, mv):
        _round_with_reply(mv)
        _start(mv, "🧪 跑测试", "全部")
        mv.stop_tool_clock()
        assert rows(mv)[0]["live"] is False

    def test_next_tool_ends_the_previous_clock(self, mv):
        """Claude Code 模式工具结果之后不发 reset_ai_reply：下一行出来，上一行就别再走了。"""
        _round_with_reply(mv)
        mv.handle("\n🔧 Bash  ls\n", "tool_tag")
        mv.handle("\n🔧 Read  a.py\n", "tool_tag")
        assert [(r["name"], r["line"], r["live"]) for r in rows(mv)] == [("Bash", "ls", False), ("Read", "a.py", True)]


class TestCommandChangedFiles:
    def test_card_lists_changed_files_and_clicking_one_opens_it(self, ui, mv):  # noqa: F811
        """命令改了哪些文件列在命令那一行下面（收起时也看得到），点文件名在文件面板里打开。"""
        _round_with_reply(mv)
        _start(mv, "🖥️ 执行命令", "python fix.py")
        mv.handle("✓ 退出码 0\n", "tool_result")
        mv.handle("src/a.py\nsrc/b.py", "tool_files")
        assert rows(mv)[0]["files"] == ["src/a.py", "src/b.py"]
        opened = []
        mv.file_clicked.connect(opened.append)
        try:
            post(ui, t="file", path="src/b.py")
        finally:
            mv.file_clicked.disconnect(opened.append)
            ui.file_panel.close_all()
        assert opened == ["src/b.py"]

    def test_files_after_the_card_ended_are_ignored(self, mv):
        _round_with_reply(mv)
        _tool(mv, "🖥️ 执行命令", "python fix.py", "✓ 退出码 0\n")
        mv.handle("src/a.py", "tool_files")       # 已结束：不挂到别的行上，也不报错
        assert rows(mv)[0]["files"] == []


class TestScriptCard:
    """设计稿「消息区 · 运行脚本的卡片」。用户截图：python - 写了两遍、脚本按 JSON 规则上色（只有数字和括号有颜色）。"""

    SCRIPT = ("def tiles(scene):\n"
              "    res = set()\n"
              "    for r in range(4):\n"
              "        res.add(r * 4)  # 第几格\n"
              "    return res\n"
              "print(sorted(tiles(None)))")

    def _row(self, mv, args, *outputs):
        from src.streaming import describe_tool_call
        _round_with_reply(mv)
        _tool(mv, *describe_tool_call("run_command", args), *outputs)
        return rows(mv)[0]

    def test_command_and_script_are_told_apart(self, mv):
        row = self._row(mv, {"command": "python -", "stdin": self.SCRIPT}, "[0, 4, 8, 12]\n✓ 退出码 0\n")
        assert (row["detail"], row["line"], row["args"]) == ("python -", "python -", False), "命令已经在头上了，展开区不再重复"
        assert row["script"] == self.SCRIPT and row["scriptLang"] == "Python"

    def test_script_is_colored_by_language(self, mv):
        html = self._row(mv, {"command": "python -", "stdin": self.SCRIPT})["scriptHtml"]
        for word, category in (("def", "keyword"), ("for", "keyword"), ("4", "number"), ("# 第几格", "comment")):
            assert f'<span class="tok-{category}">{word}</span>' in html, "JSON 着色认不出关键字"

    def test_unknown_language_is_plain(self, mv):
        script = "Get-ChildItem -Recurse *.log |\n    Remove-Item -WhatIf"
        row = self._row(mv, {"command": "powershell -Command -", "stdin": script})
        assert (row["script"], row["scriptHtml"], row["scriptLang"]) == (script, script, "")

    def test_a_plain_command_has_no_script(self, mv):
        row = self._row(mv, {"command": "pytest -q"}, "3 passed\n✓ 退出码 0\n")
        assert row["script"] == "" and "scriptHtml" not in row

    def test_language_from_command(self):
        language = tool_view.script_language
        assert language("python -") == "python"
        assert language("python3 - --flag") == "python"
        assert language("python3.14 -") == "python", "带小版本号的解释器名"
        assert language(r'"C:\Python314\python.exe" -') == "python"
        assert language("py -3 -") == "python"
        assert language("node -") == "javascript"
        assert language("bash -s") == ""
