"""消息流里点得开、收得起、跟着走的那些（设计稿「消息区：消息流整理」「工具调用改成一行一条」「引用」）：真页面开在 Electron 里。

发给网页的数据对不对在 test_message_view.py / test_tool_rows.py / test_quotes.py；分组、收起过程、按钮归谁这些规则在 web/src/messages/state.test.ts。
"""
import pytest

import live_page
from live_page import middle, mouse, nap, open_window, press, select_words, spin
from src import state, streaming
from src.control.message_text import Quote, with_quotes
from src.tools_ask import normalize, result_text


@pytest.fixture(scope="module")
def window():
    for w in open_window(900, 700):
        w._toggle_sidebar()
        yield w


@pytest.fixture()
def mv(window):
    view = window.chat_area
    js(view, "1")                    # 上一条用例的点击可能还在路上
    view.clear()
    view.replaying = False
    mouse(window, 5, 5, ())          # 鼠标挪开，别停在哪一行上
    yield view
    window.resize(900, 700)


def js(mv, code):
    return live_page.js(mv._host, code)


def texts(mv, selector):
    """看得见的那几块写着什么。"""
    return js(mv, f"[...document.querySelectorAll({selector!r})].filter(e => e.offsetParent).map(e => e.textContent.trim())")


def tap(mv, selector, n=0):
    """在页面里点一下第 n 个。"""
    js(mv, f"([...document.querySelectorAll({selector!r})].filter(e => e.offsetParent)[{n}].click(), 1)")


def start(mv, asked="修一下登录"):
    mv.handle("你\n", "user_label")
    mv.handle(f"{asked}\n\n", "user_msg")
    mv.handle("deepseek\n", "ai_label")


def tool(mv, name, detail, *outputs):
    mv.handle(f"\n{name}", "tool_tag")
    mv.handle(f"  {detail}\n", "tool_detail")
    for out in outputs:
        mv.handle(out, "tool_result")
    mv.handle("", "reset_ai_reply")


def answer(mv, text="好的。"):
    mv.finalize_markdown(f"<p>{text}</p>", text)
    mv.add_message_actions(on_copy=lambda: None, on_regen=lambda: None)
    mv.end_run()


def scrolled(mv):
    """(滚到哪, 最多能滚到哪)。"""
    return js(mv, "(b => [Math.round(b.scrollTop), b.scrollHeight - b.clientHeight])(document.getElementById('scroll'))")


def at_the_end(mv):
    top, most = scrolled(mv)
    return most > 0 and most - top <= 1


# ── 气泡和它旁边的按钮 ──

class TestUserMessage:
    OPACITY = "[...document.querySelectorAll('.uact, .actions')].map(e => +getComputedStyle(e).opacity)"

    def test_the_buttons_come_out_under_the_mouse_and_move_nothing(self, mv):
        """用户气泡旁边四个按钮、早先那条回答底下的复制 / 重新生成：平时看不见，鼠标移上去才出现，高度不变；最新一条回答的常显。"""
        for i, asked in enumerate(("第一问", "很长的一句话" * 30)):
            start(mv, asked)
            mv.add_user_actions(i * 2)
            answer(mv, f"第 {i} 答")
        nap(200)
        assert js(mv, self.OPACITY) == [0, 0, 0, 1]
        was = js(mv, "[...document.querySelectorAll('.user, .turn')].map(e => e.offsetHeight + ',' + e.offsetWidth)")
        for selector, want in ((".user .bubble", [1, 0, 0, 1]), (".turn .md", [0, 1, 0, 1])):
            mouse(mv._host, *live_page.middle(mv._host, selector), ())
            nap(200)
            assert js(mv, self.OPACITY) == want, selector
            assert js(mv, "[...document.querySelectorAll('.user, .turn')].map(e => e.offsetHeight + ',' + e.offsetWidth)") == was, "显隐不改高度、气泡不重排"

    def test_each_button_says_which_message(self, mv):
        got, wired = [], [(mv.user_edit_requested, "改"), (mv.user_rewind_requested, "回退"), (mv.user_fork_requested, "分叉"), (mv.user_save_command_requested, "存")]
        for signal, _name in wired:
            signal.disconnect()
        start(mv)
        mv.add_user_actions(4)
        for signal, name in wired:
            signal.connect(lambda i, name=name: got.append((name, i)))
        try:
            for i in range(4):
                tap(mv, ".uact button", i)
            js(mv, "1")
            assert got == [("改", 4), ("回退", 4), ("分叉", 4), ("存", 4)]
        finally:
            for signal, _name in wired:
                signal.disconnect()
            w = mv._host
            for (signal, _name), to in zip(wired, (w._on_user_edit, w._on_user_rewind, w._on_user_fork, w._on_user_save_command)):
                signal.connect(to)

    def test_the_bubble_is_as_wide_as_the_words(self, mv):
        def bubble():
            return js(mv, "(b => [b.offsetWidth / b.parentElement.offsetWidth, b.querySelector('.utext').offsetHeight])(document.querySelector('.bubble'))")
        mv.handle("你\n", "user_label")
        mv.handle("查一下lol s16的赛程\n\n", "user_msg")
        share, one_line = bubble()
        assert share < 0.5 and one_line < 40, "短话的气泡只有文字那么宽，也不被提前折行"
        mv.clear()
        mv.handle("你\n", "user_label")
        mv.handle("再帮我按队伍整理一下，每支队伍的比赛时间单独列出来，" * 4, "user_msg")
        share, tall = bubble()
        assert 0.8 < share <= 1 and tall > one_line, "长句撑满可用宽度再折行，不是折成窄条"


# ── 工具：组、展开 ──

class TestToolGroups:
    def test_a_group_is_open_while_it_runs_then_folds(self, mv):
        start(mv)
        for i in range(2):
            tool(mv, "📖 读取文件", f"f{i}.py", "x\n")
        assert texts(mv, ".gh") == [] and len(texts(mv, ".tool")) == 2, "一两条直接平铺"
        tool(mv, "📖 读取文件", "f2.py", "x\n")
        assert texts(mv, ".gh") == ["读取了 3 个文件"] and len(texts(mv, ".tool")) == 3, "实时跑着时展开，看得到一条条在跑"
        mv.handle("看完了。", "ai_msg")
        assert texts(mv, ".tool") == [], "这一组结束、没有失败：收起"
        tap(mv, ".gh")
        assert len(texts(mv, ".tool")) == 3, "点组头展开"
        tap(mv, ".gh")
        assert texts(mv, ".tool") == []

    def test_a_failure_shows_in_the_header_and_keeps_the_group_open(self, mv):
        start(mv)
        tool(mv, "⚡ 执行命令", "node --check app.js", "退出码: 0\n")
        tool(mv, "⚡ 执行命令", "pytest -q", "退出码: 1\n1 failed\n")
        tool(mv, "⚡ 执行命令", "python fix.py", "退出码: 0\n")
        mv.handle("划掉没生效，我改一下。", "ai_msg")      # 这一组结束
        assert texts(mv, ".gh .bad") == ["· 1 条失败"]
        assert len(texts(mv, ".tool")) == 3, "有失败的组不自动收起"
        assert js(mv, "document.querySelector('.group > .node').classList.contains('t-bad')"), "线上那一组的节点变红"

    def test_redrawn_history_starts_folded(self, mv):
        mv.replaying = True
        start(mv)
        for i in range(4):
            tool(mv, "📖 读取文件", f"f{i}.py", "x\n")
        assert texts(mv, ".gh") == ["读取了 4 个文件"] and texts(mv, ".tool") == []

    def test_folded_rows_build_no_output_box(self, mv):
        """重画长会话的大头：每次调用都建一个藏着的输出框。点开那一行才建。"""
        mv.replaying = True
        start(mv)
        for i in range(2):
            tool(mv, "⚡ 执行命令", f"echo {i}", f"退出码: 0\n{i}\n")
        assert js(mv, "document.querySelectorAll('pre.box').length") == 0
        tap(mv, ".th", 1)
        assert texts(mv, "pre.box") == ["退出码: 0\n1"]

    def test_only_the_file_name_of_an_edit_opens_the_file(self, mv):
        clicked = []
        mv.file_clicked.disconnect()
        mv.file_clicked.connect(clicked.append)
        try:
            start(mv)
            tool(mv, "🪄 精确编辑", "src/app.js", "成功编辑 src/app.js\n")
            tap(mv, ".tool .target")
            js(mv, "1")
            assert clicked == ["src/app.js"] and texts(mv, "pre.box") == []
            tap(mv, ".tool .chev")
            js(mv, "1")
            assert clicked == ["src/app.js"] and len(texts(mv, "pre.box")) == 1, "点行的别处是展开，不是看差异"
        finally:
            mv.file_clicked.disconnect()
            mv.file_clicked.connect(mv._host._on_task_panel_file_clicked)

    def test_the_document_buttons_do_not_unfold_the_row(self, mv):
        start(mv)
        tool(mv, "📄 生成文档", "报告.docx", "已生成 Word：D:\\没有\\报告.docx\n- 共 3 个表格\n")
        assert texts(mv, ".tool button.link") == ["在右侧查看", "打开", "在文件夹中显示"]
        tap(mv, ".tool button.link", 1)
        assert texts(mv, ".tool .status") == ["文件已经不在了"] and texts(mv, "pre.box") == []

    @pytest.mark.parametrize("width, lines, scrolls", [
        (900, ["未写入：目标路径经符号链接/junction 解析后超出当前工作区，拒绝写入"], False),       # 一行：不能冒出一根只剩两个箭头的滚动条
        (600, ["很长的一行输出，" * 40], False),                                                     # 窄窗口折成多行：每一行都露出来
        (900, [f"line {i}" for i in range(40)], True)])                                              # 太长：最多露出约 16 行，其余在框里滚
    def test_how_tall_the_output_box_gets(self, mv, width, lines, scrolls):
        mv._host.resize(width, 700)
        start(mv)
        tool(mv, "✏️ 写入文件", "q.py", "\n".join(lines) + "\n")
        tap(mv, ".th")
        inside, shown, line = js(mv, "(b => [b.scrollHeight, b.clientHeight, parseFloat(getComputedStyle(b).lineHeight)])(document.querySelector('pre.box'))")
        assert (inside > shown) == scrolls and shown < 18 * line

    def test_script_head_and_box(self, mv):
        from src.streaming import describe_tool_call
        start(mv)
        tool(mv, *describe_tool_call("run_command", {"command": "python -", "stdin": "def f():\n    return 1  # 第几格\nprint(f())"}), "1\n✓ 退出码 0\n")
        assert texts(mv, ".th .target") == ["python -"] and texts(mv, ".sinfo") == ["脚本 3 行"]
        tap(mv, ".th")
        assert texts(mv, ".lab") == ["脚本 · Python", "输出"] and len(texts(mv, "pre.box")) == 2


# ── 走秒、等待 ──

class TestClocks:
    @pytest.fixture(autouse=True)
    def _soon(self, mv, monkeypatch):
        """两秒才出的走秒、三十秒才出的提示：都改成一秒。"""
        from src.control import tool_view
        from src.ui import web_message_view as wmv
        monkeypatch.setattr(tool_view, "CLOCK_AFTER_S", 1)
        monkeypatch.setattr(wmv, "QUEUE_HINT_AFTER_S", 1)
        mv._send_theme()
        yield
        monkeypatch.undo()
        mv._send_theme()

    def test_a_long_tool_shows_how_long_then_nothing(self, mv):
        start(mv)
        mv.handle("\n🧪 跑测试", "tool_tag")
        mv.handle("  全部\n", "tool_detail")
        assert texts(mv, ".clock") == [], "刚开始不显示，快的工具不闪一下"
        spin(lambda: texts(mv, ".clock"), 4000, "走秒")
        assert texts(mv, ".clock")[0].startswith("运行中 ") and js(mv, "!!document.querySelector('.tool .spin')")
        mv.handle("", "reset_ai_reply")
        assert texts(mv, ".clock") == [] and not js(mv, "!!document.querySelector('.tool .spin')"), "跑完了行上不留用时"

    def test_the_last_line_shows_while_it_is_folded_and_running(self, mv):
        start(mv)
        mv.handle("\n⚡ 执行命令", "tool_tag")
        mv.handle("  npm run build\n", "tool_detail")
        mv.handle("第一行\n第二行\n", "tool_result")
        spin(lambda: texts(mv, ".tool .tail"), 4000, "最后一行")
        assert texts(mv, ".tool .tail") == ["第二行"]
        mv.handle("✓ 退出码 0\n", "tool_result")
        mv.handle("", "reset_ai_reply")
        assert texts(mv, ".tool .tail") == [], "跑完了不再露，要看全文就展开"

    def test_the_reply_clock_stops_at_the_end(self, mv, monkeypatch):
        monkeypatch.setattr(mv, "meta_provider", lambda: {"mode": "执行模式"})
        start(mv)
        spin(lambda: any(t.startswith("进行中 1") for t in texts(mv, ".meta span")), 4000, "走秒")
        assert texts(mv, ".meta span")[:2] == ["deepseek", "执行模式"]
        mv.end_run()
        done = texts(mv, ".meta span")[2]
        assert done.startswith("用时 ")
        nap(1100)
        assert texts(mv, ".meta span")[2] == done

    def test_queue_hint_only_after_a_long_silence(self, mv):
        """一直没收到 chunk 时提示服务商可能在排队；chunk 开始来了就收掉。"""
        start(mv)
        mv.handle("等待响应...\n", "thinking_indicator")
        assert texts(mv, ".wait") == ["等待响应 0 秒"] and texts(mv, ".wait-hint") == []
        spin(lambda: texts(mv, ".wait-hint"), 4000, "排队提示")
        assert "可能在排队" in texts(mv, ".wait-hint")[0]
        mv.update_waiting("模型思考中... (5s)\n")
        assert texts(mv, ".wait-hint") == [] and texts(mv, ".wait")[0].startswith("模型思考中 ")

    def test_long_tool_call_generation_is_not_called_a_queue(self, mv):
        """生成大文件的 write_file 参数要几十秒，这时模型一直在出东西，不是排队。"""
        start(mv)
        mv.handle("🔧 正在生成工具调用 write_file... (0s)\n", "thinking_indicator")
        spin(lambda: texts(mv, ".wait") == ["正在生成工具调用 write_file 2 秒"], 5000, "过了两秒")
        assert texts(mv, ".wait-hint") == []

    def test_a_late_heartbeat_does_nothing(self, mv):
        start(mv)
        mv.update_waiting("等待响应... (3s)\n")      # 晚到一拍：等待提示已经收掉了
        assert texts(mv, ".wait") == []


# ── 恢复说明、步骤、最终回答 ──

class TestRecoveryNote:
    def test_live_resume_lines_merge_into_one_quiet_note(self, mv):
        start(mv)
        mv.handle("\n继续任务 · 使用模型「deepseek-v4-flash」· 执行模式\n", "recovery_note")
        mv.handle("\n🔄 继续任务\n现场变化：2 个文件内容已变\n部分现场无法完整核对\n", "recovery_note")
        assert texts(mv, ".notice") == [], "不画成通栏灰底的程序提示"
        assert texts(mv, ".rec-head") == ["继续任务 · 使用模型「deepseek-v4-flash」· 执行模式详情"], "实时继续的两段并成一条，细节收着"
        assert texts(mv, ".rec-body") == []
        tap(mv, ".rec-head button")
        assert texts(mv, ".rec-body") == ["现场变化：2 个文件内容已变\n部分现场无法完整核对"], "第二段的「继续任务」不重复，其余接在细节里"
        assert texts(mv, ".rec-head button") == ["收起"]

    def test_no_details_no_link(self, mv):
        mv.handle("🔄 继续任务\n\n", "recovery_note")
        assert texts(mv, ".rec-head") == ["继续任务"]

    def test_a_different_title_is_kept_as_a_detail(self, mv):
        mv.handle("继续任务 · 使用模型「m」· 执行模式\n", "recovery_note")
        mv.handle("🔄 上次运行没有正常结束，已补充恢复提示\n", "recovery_note")
        tap(mv, ".rec-head button")
        assert "上次运行没有正常结束" in texts(mv, ".rec-body")[0], "标题对不上的那句不丢"

    def test_replay_routes_recovery_messages_to_the_quiet_note(self, mv):
        from langchain_core.messages import HumanMessage

        from src.recovery import RESUME_KIND
        mv._host._replay_history([HumanMessage(content="给模型的全文", additional_kwargs={
            "lingxi_internal": True, "lingxi_kind": RESUME_KIND,
            "lingxi_recovery": {"note": "🔄 继续任务\n现场变化：1 个文件已删除"}})])
        assert texts(mv, ".rec-head") == ["继续任务详情"] and texts(mv, ".bubble") == []


ASKED = {"questions": [{"question": "先做哪一块？", "header": "做哪块", "options": [{"label": "沙箱"}, {"label": "暂时不动手"}]}]}


def _what_shows(mv):
    return texts(mv, ".turn > .blk:not([data-kind=actions])")


def test_what_the_user_was_asked_about_stays_after_the_run(mv):
    """先写一长段、再弹选项：选完以后那一长段和选了什么都还在，不能跟着过程收掉（2026-12-26 用户实测：整份清单不见了，只剩一句「好」）。"""
    start(mv)
    mv.handle("我先看看。", "ai_msg")
    tool(mv, "📖 读取文件", "a.py", "x")
    mv.handle("缺这几样：沙箱、远程。", "ai_msg")
    name, detail = streaming.describe_tool_call("ask_user", ASKED)
    tool(mv, name, detail, "用户的回答：\n- 先做哪一块？ → 暂时不动手\n")
    mv.handle("好，那先不动。", "ai_msg")
    answer(mv, "好，那先不动。")
    fold, told, row, end = _what_shows(mv)
    assert (fold, told, end) == ("调用了 1 次工具", "缺这几样：沙箱、远程。", "好，那先不动。") and "问你" in row and "做哪块" in row
    tap(mv, ".sum")
    assert "我先看看。" in _what_shows(mv), "点开还是全都看得到"


def test_reopening_shows_what_was_asked_and_chosen(window, mv, monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
    qs, _ = normalize(ASKED["questions"])
    said = result_text(qs, [{"picked": ["暂时不动手"], "other": ""}])
    plan = {"title": "加沙箱", "plan": "第一步"}
    monkeypatch.setattr(state, "chat_history", [
        SystemMessage(content="t"), HumanMessage(content="还缺什么"),
        AIMessage(content="我先看看。", tool_calls=[{"name": "read_file", "args": {"path": "a.py"}, "id": "c1"}]), ToolMessage(content="x", tool_call_id="c1"),
        AIMessage(content="缺这几样：沙箱、远程。", tool_calls=[{"name": "ask_user", "args": ASKED, "id": "c2"}]), ToolMessage(content=said, tool_call_id="c2"),
        AIMessage(content="那就先出个方案。", tool_calls=[{"name": "propose_plan", "args": plan, "id": "c3"}]), ToolMessage(content="好", tool_call_id="c3"),
        AIMessage(content="好，那先不动。")])
    window._redraw_chat()
    fold, told, row, more, second, end = _what_shows(mv)
    assert (fold, told, more, end) == ("调用了 1 次工具", "缺这几样：沙箱、远程。", "那就先出个方案。", "好，那先不动。")
    assert "做哪块 → 暂时不动手" in row and "方案" in second


def test_jumping_to_a_step_opens_its_round_and_marks_it(mv):
    start(mv)
    mv.on_plan([{"text": "读懂登录", "status": "in_progress"}, {"text": "修复", "status": "pending"}])
    tool(mv, "📖 读取文件", "src/login.py", "def login(): ...\n")
    mv.handle("一段很长的回复，会换好几行。" * 40, "ai_msg")
    start(mv, "继续")                              # 新一轮：上一轮的步骤分段收起来
    mv.handle("后面的回复。" * 300, "ai_msg")
    assert texts(mv, ".step") == []
    assert mv.scroll_to_step(1, "读懂登录") is True
    assert texts(mv, ".step b") == ["读懂登录"], "收起的那一轮要先展开"
    spin(lambda: js(mv, "(r => r.top >= 0 && r.bottom <= innerHeight)(document.querySelector('.step').getBoundingClientRect())"), 3000, "滚到这一步看得见的位置")


def test_the_final_answer_gets_its_own_node(mv):
    def marked():
        return js(mv, "[...document.querySelectorAll('.n-answer')].map(n => n.parentElement.textContent.trim())")
    start(mv)
    mv.handle("我去看看。", "ai_msg")
    tool(mv, "⚡ 执行命令", "ls", "✓ 退出码 0\n")
    assert marked() == [], "停在工具上：前面那段只是过渡回复，不标成回答"
    mv.handle("看完了，一切正常。", "ai_msg")
    mv.add_message_actions(on_copy=lambda: None)
    mv.end_run()
    assert marked() == ["看完了，一切正常。"], "以回答收尾：最后那段正文（跳过下面那排按钮）"
    mv.handle("⚠️ 后面又来了一条提示\n", "tool_result")
    assert marked() == [], "回答后面还有别的块：这一轮不算以回答收尾"


def test_the_code_button_copies_the_code_as_written(mv):
    """R4：代码块右上角的复制按钮以前点了没反应。着色拆出来的那些标签不能混进去。"""
    from src.ui.shell_clipboard import board
    board.put("原来的")
    code = "if a < b and c:\n    print('hi &amp; <b>')\n"
    start(mv)
    text = f"看这段：\n\n```python\n{code}```\n"
    mv.finalize_markdown(mv.render_markdown(text), text)
    tap(mv, ".code-head button")
    spin(lambda: board.text() != "原来的", 3000, "点了复制")
    assert board.text().rstrip("\n") == code.rstrip("\n")


# ── 结果卡 ──

class TestResultCard:
    def _card(self, mv, **over):
        rows = [{"checker": name, "status": "passed", "label": "通过", "stale": stale, "superseded": False} for name, stale in (("ruff", False), ("pytest", True))]
        card = mv.result_card_class({"run_id": "r1", "tone": "ok", "title": "本轮执行结束，已执行检查通过", "short_title": "已执行检查通过", "default_open": False,
                                     "files": ["src/app.js"], "files_caption": "本轮涉及 1 个文件", "primary_rows": rows[:1], "folded_rows": rows[1:],
                                     "folded_note": "还有 1 条更早的检查记录（1 条之后又改过文件）", **over})
        start(mv)
        mv.add_result_card(card)
        return card

    def test_a_clean_pass_is_one_line_until_it_is_opened(self, mv):
        card, opened = self._card(mv), []
        card.open_file_requested.connect(lambda _v, path: opened.append(path))
        assert texts(mv, ".card-h b") == ["已执行检查通过"] and texts(mv, ".card-b") == [], "干净的通过收成一行"
        tap(mv, ".card-h")
        assert [t.split("通过")[0] for t in texts(mv, ".chk")] == ["ruff"], "过期的旧记录先收着"
        tap(mv, ".card-b .soft.start")
        assert [t.split("通过")[0] for t in texts(mv, ".chk")] == ["ruff", "pytest"]
        tap(mv, ".flist button")
        js(mv, "1")
        assert opened == ["src/app.js"]

    def test_continue_comes_before_the_long_lists(self, mv):
        """没做完的卡先给「继续任务」，长长的清单放后面——跑满轮数时不用往下翻找按钮。"""
        self._card(mv, tone="warn", default_open=True, resumable=True, folded_rows=[])
        order = js(mv, "[...document.querySelectorAll('.card-b .btn.main, .card-b .cap')].map(e => e.textContent)")
        assert order == ["继续任务", "本轮涉及 1 个文件", "实际执行的检查"]

    @pytest.mark.parametrize("width", [600, 1000])
    def test_long_words_do_not_push_it_out(self, mv, width):
        long = "src/" + "/".join(f"very_long_segment_{i}" for i in range(12)) + ".py"
        mv._host.resize(width, 700)
        self._card(mv, default_open=True, title="Z" * 800, short_title="Z" * 800, reason="Y" * 600, files=[long, "src/" + "x" * 400 + ".py"], save_note="W" * 400,
                   primary_rows=[{"checker": "check_command", "status": "error", "label": "出错", "stale": False, "superseded": False, "path": long, "detail": "X" * 600}])
        assert js(mv, "(s => s.scrollWidth - s.clientWidth)(document.getElementById('scroll'))") == 0
        assert js(mv, "(c => [...c.querySelectorAll('*')].filter(e => e.getBoundingClientRect().right > c.getBoundingClientRect().right + 1 && getComputedStyle(e.parentElement).overflow === 'visible').length)"
                      "(document.querySelector('.card'))") == 0


# ── 贴底跟随 ──

class TestFollowBottom:
    """停在底部时内容变高要跟到底；用户往上翻了就不动；点展开 / 收起不能把视图拽走。"""

    def _long(self, mv, n):
        for i in range(n):
            start(mv, f"第 {i} 个问题")
            mv.handle("一段很长的回复，会换好几行。" * 60, "ai_msg")

    def test_follows_to_the_very_bottom_as_content_grows(self, mv):
        self._long(mv, 3)
        spin(lambda: at_the_end(mv), 2000, "到底")
        mv.handle("再补一段。" * 60, "ai_msg")
        mv.add_message_actions(on_copy=lambda: None)
        spin(lambda: at_the_end(mv), 2000, "一轮里后来的块（换行正文、按钮）也要跟到底")

    def test_scrolling_up_stops_following_and_back_down_resumes(self, mv):
        def go(top):
            js(mv, f"(document.getElementById('scroll').scrollTop = {top}, 1)")
            nap(80)
        self._long(mv, 3)
        spin(lambda: at_the_end(mv), 2000, "到底")
        go(0)                                      # 用户往上翻
        mv.handle("流式追加的内容。" * 60, "ai_msg")
        js(mv, "1")
        nap(80)
        assert scrolled(mv)[0] == 0, "往上翻着看历史时，不能被流式追加拽回底部"
        go(10 ** 6)                                # 用户自己滚回底部
        mv.handle("又来一段。" * 60, "ai_msg")
        spin(lambda: at_the_end(mv), 2000, "又跟着走")
        go(0)
        mv.scroll_to_end()                         # 发消息 / 点「回到底部」
        mv.handle("后续内容。" * 60, "ai_msg")
        spin(lambda: at_the_end(mv), 2000, "又跟着走")

    def test_unfolding_a_row_keeps_the_view_still(self, mv):
        self._long(mv, 2)
        tool(mv, "⚡ 执行命令", "pytest -q", *[f"line {i}\n" for i in range(12)])
        spin(lambda: at_the_end(mv), 2000, "到底")
        was, most = scrolled(mv)
        tap(mv, ".tool .th")
        nap(80)
        assert scrolled(mv)[0] == was and scrolled(mv)[1] > most, "展开时视图停在原处"


# ── 引用：气泡里的、选中后浮出来的那一条 ──

class TestQuotes:
    LONG = "代码导航按扩展名选语言服务器，" * 24 + "Java 用 jdtls。"

    def _find(self, mv, word):
        w = mv._host
        w._toggle_search()
        js(mv, "1")
        live_page.typing(w, word)
        press(w, "Enter")
        return texts(mv, "#finder span")

    def test_a_long_quote_is_three_lines_until_it_is_needed(self, mv):
        """命中在三行之后：整段展开给你看。"""
        mv.append_user_text(with_quotes([Quote(self.LONG)], "Java 那个要怎么装？"))
        folded, line = js(mv, "(q => [q.clientHeight, parseFloat(getComputedStyle(q).lineHeight)])(document.querySelector('.quote'))")
        assert 2.5 * line < folded < 3.6 * line
        try:
            assert self._find(mv, "jdtls") == ["1 / 1"]
            assert js(mv, "document.querySelector('.quote').classList.contains('open')")
            assert js(mv, "document.querySelector('.quote').clientHeight") > folded
        finally:
            mv._host._toggle_search()

    def test_quote_with_a_reply_by_mouse_and_keyboard(self, mv):
        """选中、直接打字（中文从第一个字母起就在输入法里）、回车；接着引下一段。发出去的话每段后面跟自己的那句。"""
        w = mv._host
        w._clear_quotes()
        start(mv, "问")
        answer(mv, "要引用的话")
        first = next(reversed(mv._md))
        answer(mv, "另一段话")
        second = next(reversed(mv._md))
        try:
            select_words(w, f'[data-id="{first}"] p')
            spin(lambda: js(mv, "document.activeElement?.closest('#bar') !== null"), 2000, "键盘进小框")
            assert js(mv, "[...CSS.highlights.get('quoted')].join('')") == "要引用的话", "选中的样子还在"
            live_page.ime(w, preedit="gai")
            press(w, "Enter")
            assert texts(mv, "#bar .btext") == ["要引用的话"], "选字的回车不算"
            live_page.ime(w, commit="改掉")
            assert js(mv, "document.querySelector('#bar input').value") == "改掉"
            press(w, "Enter")
            spin(lambda: len(w._pending_quotes) == 1, 2000, "引用卡")
            assert tuple(w._pending_quotes[0]) == ("要引用的话", "改掉")
            spin(lambda: js(mv, "document.activeElement?.id") == "input", 2000, "键盘还给输入框")
            select_words(w, f'[data-id="{second}"] p')
            spin(lambda: texts(mv, "#bar .btext") == ["另一段话"], 2000, "小框")
            press(w, "Enter")
            spin(lambda: len(w._pending_quotes) == 2, 2000, "第二张")
            assert texts(mv, ".qcard") == ["要引用的话附带回复", "另一段话"]
            live_page.typing(w, "ok")
            assert w._compose_input() == "> 要引用的话\n\n针对这段： 改掉\n\n> 另一段话\n\nok"
        finally:
            w._clear_quotes()
            w.entry.clear()

    def test_escape_closes_the_box_and_nothing_else(self, mv, monkeypatch):
        """正在跑的时候选了字又按 Esc：只收小框，不停下这一轮。"""
        w = mv._host
        stops = []
        monkeypatch.setattr(type(w), "_on_escape", lambda self: stops.append(1), raising=False)
        monkeypatch.setattr(mv, "_got_escape", lambda: stops.append(1), raising=False)
        start(mv, "问")
        answer(mv, "要引用的话")
        select_words(w, f'[data-id="{next(reversed(mv._md))}"] p')
        spin(lambda: texts(mv, "#bar .btext"), 2000, "小框")
        press(w, "Escape")
        spin(lambda: texts(mv, "#bar .btext") == [], 2000, "收起")
        assert js(mv, "document.activeElement?.id") == "input" and stops == []

    def test_the_box_stays_while_the_answer_keeps_coming(self, mv):
        """停在底部、边输出边选字：程序自己往下滚的不算用户滚。以前小框当场没了，接着打的字哪儿都没有。"""
        w = mv._host
        start(mv, "问")
        for i in range(8):
            answer(mv, f"第 {i} 段回复。" * 60)
        answer(mv, "要引用的话")
        js(mv, "(document.getElementById('scroll').scrollTop = 1e6, 1)")
        nap(80)
        select_words(w, f'[data-id="{next(reversed(mv._md))}"] p')
        spin(lambda: texts(mv, "#bar .btext"), 2000, "小框")
        before = js(mv, "document.getElementById('scroll').scrollTop")
        answer(mv, "又来一大段。" * 200)
        spin(lambda: js(mv, "document.getElementById('scroll').scrollTop") > before, 3000, "跟着往下滚")
        nap(100)
        live_page.typing(w, "ab")
        try:
            assert js(mv, "document.querySelector('#bar input')?.value") == "ab"
        finally:
            press(w, "Escape")
        live_page.typing(w, "cd")
        assert w.entry.toPlainText() == "cd", "收起以后键盘回到输入框"
        w.entry.clear()

    def test_the_menu_still_knows_what_was_picked(self, mv):
        w = mv._host
        start(mv, "问")
        answer(mv, "要引用的话")
        at = f'[data-id="{next(reversed(mv._md))}"] p'
        select_words(w, at)
        spin(lambda: texts(mv, "#bar .btext"), 2000, "小框")
        got = []
        mv._got_menu, real = (lambda x, y, text="", **k: got.append(text)), mv._got_menu
        try:
            x, y = middle(w, at)
            mouse(w, x, y, button="right")
            spin(lambda: got, 2000, "右键")
        finally:
            mv._got_menu = real
        assert got == ["要引用的话"]

    def test_the_bar_goes_away_on_a_click_escape_or_scrolling(self, mv):
        w = mv._host
        for i in range(6):
            start(mv, f"{i}")
            answer(mv, f"第 {i} 段回复。" * 60)
        answer(mv, "要引用的话")
        away = (lambda: mouse(w, 450, 60), lambda: press(w, "Escape"),
                lambda: js(mv, "(document.getElementById('scroll').scrollTop -= 200, 1)"))
        for go in away:
            js(mv, "(document.getElementById('scroll').scrollTop = 1e6, 1)")
            nap(80)
            select_words(w, f'[data-id="{next(reversed(mv._md))}"] p')
            spin(lambda: texts(mv, "#bar button"), 2000, "浮条")
            go()
            spin(lambda: texts(mv, "#bar button") == [], 2000, "收起")
            js(mv, "(getSelection().removeAllRanges(), 1)")

    def test_scrolling_up_holds_when_more_arrives_before_the_next_frame(self, mv):
        """滚动事件要等下一帧才到，这之前先来了别的（新的输出；这里是 js() 自己发的那条操作）：刚往上滚的那一下不能被
        「贴底跟随」拽回去——拽回去以后这一下还会被当成程序自己滚的，小框也就不收。出帧慢的机器上总是操作先到，
        上面那条用例在 CI 上两次都挂在这里（2026-12-29、2027-01-02）；本机出帧快，九次里只输一次（量过：滚完 4.6 毫秒
        操作就到了，滚动事件还没来）。这里不碰运气：页面处理一条操作的半路上滚，这条操作收尾时滚动事件一定还没到。"""
        w = mv._host
        for i in range(6):
            start(mv, f"{i}")
            answer(mv, f"第 {i} 段回复。" * 60)
        answer(mv, "要引用的话")
        js(mv, "(document.getElementById('scroll').scrollTop = 1e6, 1)")
        nap(80)
        assert at_the_end(mv)
        select_words(w, f'[data-id="{next(reversed(mv._md))}"] p')
        spin(lambda: texts(mv, "#bar button"), 2000, "浮条")
        # selectBody 找那一段时要过一下 CSS.escape：借它在半路上滚（只这一次，滚完就换回原来的）
        js(mv, "(real => { CSS.escape = id => { if (id === '半路上滚') { CSS.escape = real; document.getElementById('scroll').scrollTop -= 200; } return real.call(CSS, id); }; return 1; })(CSS.escape)")
        mv._send("selectBody", "半路上滚")
        mv._flush()
        try:
            spin(lambda: texts(mv, "#bar button") == [], 3000, "收起")
            top, most = scrolled(mv)
            assert 190 <= most - top <= 210, "没被拽回底部"
            answer(mv, "又来一段")
            assert scrolled(mv)[0] == top, "往上翻了就不跟"
        finally:
            press(w, "Escape")
            js(mv, "(getSelection().removeAllRanges(), 1)")
