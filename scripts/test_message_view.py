"""消息流时间线（A5）：工具卡收输出、上一轮收起过程、计划步骤分段、回复的用时、重绘推演。

真 Qt 控件（offscreen）：断言的是用户看得到的东西——卡片里有没有那几行输出、
按钮会不会被切掉、收起后还能不能展开——而不是内部字段。
"""
import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from src import memory, result_view, run_records, session
from src.agent_result import AgentResult


@pytest.fixture()
def qt_app(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _pump(app, n=3):
    for _ in range(n):
        app.processEvents()


def _view(width=760):
    from src.ui.message_view import MessageView
    mv = MessageView()
    mv.resize(width, 900)
    return mv


def _round_with_reply(mv, model="deepseek-v4-flash"):
    mv.handle("你\n", "user_label")
    mv.handle("修一下登录\n\n", "user_msg")
    mv.handle(f"{model}\n", "ai_label")


def _tool(mv, tag, detail, *outputs):
    mv.handle(f"\n{tag}", "tool_tag")
    mv.handle(f"  {detail}\n", "tool_detail")
    for out in outputs:
        mv.handle(out, "tool_result")
    mv.handle("", "reset_ai_reply")


class TestToolCards:
    def test_output_goes_into_its_card_and_later_notes_do_not(self, qt_app):
        from src.ui.message_view import Notice, ToolCallCard
        mv = _view()
        _round_with_reply(mv)
        _tool(mv, "📖 读取文件", "src/login.py", "def login():\n    return True\n")
        mv.handle("\n⚠️ 超出上下文窗口，正在压缩历史后重试…\n", "tool_result")
        mv.show()
        _pump(qt_app)

        card = mv.findChildren(ToolCallCard)[0]
        assert "def login():" in card.output_text()
        assert card._tail is None, "跑完了不再露输出行（一行一条），要看全文就展开；重画历史时根本不建"
        assert "超出上下文窗口" not in card.output_text(), "工具结束后的程序提示不能算进工具输出"
        notices = [n.text() for n in mv.findChildren(Notice)]
        assert any(t.startswith("超出上下文窗口") for t in notices), "提示单独成条，去掉 emoji"
        mv.close()

    def test_streamed_lines_accumulate_and_the_last_line_shows_collapsed(self, qt_app):
        from src.ui.message_view import ToolCallCard
        mv = _view()
        _round_with_reply(mv)
        _tool(mv, "⚡ 执行命令", "python -m pytest -q",
              "collected 3 items\n", "...\n", "3 passed in 0.12s\n", "\n✓ 退出码 0\n")
        mv.show()
        _pump(qt_app)

        card = mv.findChildren(ToolCallCard)[0]
        assert card.output_text().splitlines() == [
            "collected 3 items", "...", "3 passed in 0.12s", "✓ 退出码 0"]
        assert card._out is None, "输出只存成文字，点开才建输出框"
        assert card.tone == "" and not card._status.isVisibleTo(card), "退出码 0：做完了不加标记"
        card.toggle()
        _pump(qt_app)
        assert card._out.isVisibleTo(card) and card._tail is None
        assert card._out.toPlainText().splitlines()[-1] == "✓ 退出码 0", "点开后看到全部输出"
        mv.close()

    def _expanded_card(self, qt_app, width, *outputs):
        from src.ui.message_view import ToolCallCard
        mv = _view(width)
        _round_with_reply(mv)
        _tool(mv, "✏️ 写入文件", "/tmp/qs/q.py", *outputs)
        mv.show()
        _pump(qt_app)
        card = mv.findChildren(ToolCallCard)[0]
        card.toggle()
        _pump(qt_app, 6)
        return mv, card

    def test_one_line_output_has_no_scrollbar(self, qt_app):
        """一行输出：框正好放下，不能冒出一根只剩两个箭头的滚动条（用户截图里的样子）。"""
        mv, card = self._expanded_card(
            qt_app, 760, "未写入：目标路径经符号链接/junction 解析后超出当前工作区，拒绝写入\n")
        bar = card._out.verticalScrollBar()
        assert not bar.isVisible()
        assert bar.maximum() == 0, "内容没有被截"
        mv.close()

    def test_wrapped_long_line_is_not_cut(self, qt_app):
        mv, card = self._expanded_card(qt_app, 420, "很长的一行输出，" * 40 + "\n")
        bar = card._out.verticalScrollBar()
        assert card._out.document().size().height() > 1, "窄窗口下这一行会折成多行"
        assert not bar.isVisible() and bar.maximum() == 0, "折行后的每一行都要露出来"
        mv.close()

    def test_long_output_scrolls_inside_a_capped_box(self, qt_app):
        from src.ui.message_view import ToolCallCard
        mv, card = self._expanded_card(qt_app, 760, *[f"line {i}\n" for i in range(40)])
        line_h = card._out.fontMetrics().lineSpacing()
        assert card._out.height() < (ToolCallCard._OUT_MAX_LINES + 2) * line_h, "最多露出约 16 行"
        assert card._out.verticalScrollBar().maximum() > 0, "其余的在框里滚动"
        mv.close()

    def test_one_line_summary_of_json_args(self):
        from src.ui.message_view import _one_line
        assert _one_line('{\n  "path": "src/ui/fonts.py",\n  "fix": false\n}') == "src/ui/fonts.py"
        assert _one_line('{\n  "step": 1,\n  "status": "完成"\n}') == "1  完成"
        # 多行字符串值（_pretty_args 还原了真换行）只取第一行
        assert _one_line('{\n  "plan": "[x] 读懂\n[~] 修复",\n  "explanation": "开始"\n}') == "[x] 读懂  开始"
        assert _one_line("python -m pytest -q") == "python -m pytest -q"
        assert _one_line("") == ""

    def test_tool_tag_carries_claude_code_args_on_the_same_line(self):
        from src.ui.message_view import _parse_tool_tag
        assert _parse_tool_tag("\n🔧 Bash  ls -la\n") == ("Bash", "ls -la")
        assert _parse_tool_tag("\n📖 读取文件") == ("读取文件", "")


class TestRounds:
    def test_new_round_folds_the_previous_process_but_keeps_the_reply(self, qt_app):
        from src.ui.message_view import BodyText, ThinkingChip, ToolCallCard, _ProcessSummary
        from PySide6.QtWidgets import QLabel
        mv = _view()
        _round_with_reply(mv)
        mv.handle("", "think_header")
        mv.handle("先看登录函数", "think_msg")
        mv.handle("", "think_collapse")
        _tool(mv, "📖 读取文件", "src/login.py", "def login(): ...\n")
        mv.handle("改好了。", "ai_msg")
        mv.handle("你\n", "user_label")
        mv.handle("再跑一下测试\n", "user_msg")
        mv.show()
        _pump(qt_app)

        card = mv.findChildren(ToolCallCard)[0]
        chip = mv.findChildren(ThinkingChip)[0]
        body = mv.findChildren(BodyText)[0]
        assert not card.isVisibleTo(mv) and not chip.isVisibleTo(mv)
        assert body.isVisibleTo(mv), "上一轮的回复正文照常显示"
        summary = mv.findChildren(_ProcessSummary)[0]
        assert summary.findChildren(QLabel)[0].text() == "调用了 1 次工具，思考 1 次"
        summary.btn.click()
        _pump(qt_app)
        assert card.isVisibleTo(mv) and summary.is_open() and summary.toolTip() == "收起过程"
        mv.close()

    def test_result_card_inside_a_round_keeps_its_buttons(self, qt_app, isolated_memory):
        """结果卡放进轮次容器后，高度仍要算对：底部的「继续任务」不能被边框切掉。"""
        from PySide6.QtWidgets import QPushButton
        from src.ui.result_card import ResultCard
        sess = session.Session()
        sess.chat_history = [SystemMessage(content="sys"), HumanMessage(content="修一下登录"),
                             AIMessage(content="好")]
        session.register(sess)
        memory.save_session(session=sess)
        sess.project = "D:/proj"
        run_records.begin_run(sess)
        report = run_records.finalize_run(sess, sess.last_run,
                                          AgentResult("limit_reached", "已达单次交互轮次上限"))
        view = result_view.describe(report.snapshot)

        for width in (420, 760):
            mv = _view(width)
            _round_with_reply(mv)
            mv.handle("先看看登录函数。", "ai_msg")
            card = mv.add_result_card(ResultCard(view))
            mv.show()
            _pump(qt_app)
            btn = next(b for b in card.findChildren(QPushButton) if b.text() == "继续任务")
            bottom = btn.mapTo(card, btn.rect().bottomLeft()).y()
            assert btn.isVisible() and bottom <= card.height(), "按钮不能被卡片边框切掉"
            mv.close()


class TestFollowBottom:
    """停在底部时内容变高要跟到底（标签、结果卡要再排几轮版才定高，一次性定时滚动会停在半路）；
    用户往上翻了就不动；点展开 / 收起不能把视图拽走。"""

    def _long_rounds(self, mv, n):
        for i in range(n):
            mv.handle("你\n", "user_label")
            mv.handle(f"第 {i} 个问题\n", "user_msg")
            mv.handle("deepseek-v4-flash\n", "ai_label")
            mv.handle("一段很长的回复，会换好几行。" * 30, "ai_msg")

    def _shown(self, qt_app):
        mv = _view(600)
        mv.resize(600, 320)
        mv.show()
        _pump(qt_app)
        return mv

    def test_follows_to_the_very_bottom_as_content_grows(self, qt_app):
        mv = self._shown(qt_app)
        self._long_rounds(mv, 3)
        _pump(qt_app, 8)
        sb = mv.verticalScrollBar()
        assert sb.maximum() > 0 and sb.value() == sb.maximum()
        mv.handle("再补一段。" * 60, "ai_msg")
        mv.add_message_actions(on_copy=lambda: None)
        _pump(qt_app, 8)
        assert sb.value() == sb.maximum(), "一轮里后来的块（换行正文、按钮）也要跟到底"
        mv.close()

    def test_scrolling_up_stops_following_and_back_down_resumes(self, qt_app):
        mv = self._shown(qt_app)
        self._long_rounds(mv, 3)
        _pump(qt_app, 8)
        sb = mv.verticalScrollBar()
        sb.setValue(0)                         # 用户往上翻
        mv.handle("流式追加的内容。" * 60, "ai_msg")
        _pump(qt_app, 8)
        assert sb.value() == 0, "往上翻着看历史时，不能被流式追加拽回底部"

        sb.setValue(sb.maximum())              # 用户自己滚回底部
        mv.handle("又来一段。" * 60, "ai_msg")
        _pump(qt_app, 8)
        assert sb.value() == sb.maximum()

        sb.setValue(0)
        mv.scroll_to_end()                     # 发消息 / 点"回到底部"
        mv.handle("后续内容。" * 60, "ai_msg")
        _pump(qt_app, 8)
        assert sb.value() == sb.maximum()
        mv.close()

    def test_expanding_a_card_keeps_the_view_still(self, qt_app):
        from src.ui.message_view import ToolCallCard
        mv = self._shown(qt_app)
        self._long_rounds(mv, 2)
        _tool(mv, "⚡ 执行命令", "pytest -q", *[f"line {i}\n" for i in range(12)])
        _pump(qt_app, 8)
        sb = mv.verticalScrollBar()
        before, old_max = sb.value(), sb.maximum()
        assert before == old_max
        mv.findChildren(ToolCallCard)[0].toggle()
        _pump(qt_app, 8)
        assert sb.maximum() > old_max and sb.value() == before, "展开卡片时视图停在原处"
        mv.close()


class TestFind:
    def test_counts_wraps_and_selects(self, qt_app):
        from PySide6.QtWidgets import QLabel
        mv = _view()
        _round_with_reply(mv)
        mv.handle("登录失败是因为 token 过期。再看一下 Token 刷新。", "ai_msg")
        mv.show()
        _pump(qt_app)
        assert mv.find_text("token") == (1, 2), "不分大小写"
        assert mv.find_text("token") == (2, 2)
        assert mv.find_text("token") == (1, 2), "到头绕回第一处"
        assert mv.find_text("token", backward=True) == (2, 2)
        selected = [lbl.selectedText() for lbl in mv.findChildren(QLabel) if lbl.hasSelectedText()]
        assert selected == ["Token"]
        assert mv.find_text("不存在的词") == (0, 0)
        assert not any(lbl.hasSelectedText() for lbl in mv.findChildren(QLabel)), "没找到时清掉旧选中"
        mv.close()

    def test_opens_a_folded_round_to_reach_the_hit(self, qt_app):
        from src.ui.message_view import ToolCallCard
        mv = _view()
        _round_with_reply(mv)
        _tool(mv, "🔍 跨文件搜索", '{\n  "pattern": "refresh_token",\n  "path": "src"\n}', "src/auth.py:12\n")
        mv.handle("找到了。", "ai_msg")
        mv.handle("你\n", "user_label")                  # 新一轮：上一轮的工具卡收起来
        mv.handle("下一个问题\n", "user_msg")
        mv.show()
        _pump(qt_app)
        card = mv.findChildren(ToolCallCard)[0]
        assert not card.isVisibleTo(mv)
        assert mv.find_text("refresh_token") == (1, 1)
        _pump(qt_app)
        assert card.isVisibleTo(mv) and card.is_open(), "命中在收起的过程和卡片里：都要打开"
        mv.close()


class TestFoldAfterAnswer:
    """一轮以回答收尾：中间的过渡回复连同工具卡收进「展开过程」，只露最终回答（像 Claude / Codex）。"""

    def _round(self, mv):
        from PySide6.QtWidgets import QWidget
        _round_with_reply(mv)
        mv.handle("我去替你看看最新的消息。", "ai_msg")
        mv.add_message_actions(on_copy=lambda: None)
        _tool(mv, "📖 读取文件", "src/login.py", "def login(): ...\n")
        # 过渡回复后面接了工具调用：它底下那排按钮拿掉了（平时藏着也占位，会成一块空白）
        assert not [w for w in mv.findChildren(QWidget) if w.objectName() == "msgActions"
                    and w.parent() is not None], "过渡回复不挂复制 / 重新生成"
        return None

    def test_finished_round_shows_only_the_final_answer(self, qt_app):
        from src.ui.message_view import BodyText, ToolCallCard, _ProcessSummary
        mv = _view()
        actions = self._round(mv)
        mv.handle("查到了：决赛在 11 月。", "ai_msg")
        mv.end_run()
        mv.show()
        _pump(qt_app)
        bodies = mv.findChildren(BodyText)
        interim = next(b for b in bodies if "替你看看" in b.text())
        final = next(b for b in bodies if "决赛" in b.text())
        card = mv.findChildren(ToolCallCard)[0]
        assert final.isVisibleTo(mv)
        assert not interim.isVisibleTo(mv) and not card.isVisibleTo(mv)
        summary = mv.findChildren(_ProcessSummary)[0]
        summary.btn.click()
        _pump(qt_app)
        assert interim.isVisibleTo(mv) and card.isVisibleTo(mv), "展开过程能看到中间回复"
        mv.close()

    def test_run_stopped_on_a_tool_stays_open(self, qt_app):
        from src.ui.message_view import BodyText, ToolCallCard, _ProcessSummary
        mv = _view()
        self._round(mv)
        mv.end_run()
        mv.show()
        _pump(qt_app)
        assert not mv.findChildren(_ProcessSummary), "停在工具上：先不收，看得到停在了哪"
        assert mv.findChildren(ToolCallCard)[0].isVisibleTo(mv)
        assert mv.findChildren(BodyText)[0].isVisibleTo(mv)
        mv.close()

    def test_next_round_folds_the_interim_reply_too(self, qt_app):
        from src.ui.message_view import BodyText
        mv = _view()
        self._round(mv)
        mv.handle("改好了。", "ai_msg")
        mv.handle("你\n", "user_label")
        mv.handle("再跑一下测试\n", "user_msg")
        mv.show()
        _pump(qt_app)
        bodies = mv.findChildren(BodyText)
        assert not next(b for b in bodies if "替你看看" in b.text()).isVisibleTo(mv)
        assert next(b for b in bodies if "改好了" in b.text()).isVisibleTo(mv)
        mv.close()


class TestUserBubble:
    """用户说的话放在浅靛蓝气泡里，和 AI 的正文分得开；气泡宽度贴合文字。"""

    def _bubble(self, qt_app, text, width=760):
        from src.ui.message_view import UserTurn
        mv = _view(width)
        mv.handle("你\n", "user_label")
        mv.handle(text + "\n\n", "user_msg")
        mv.show()
        _pump(qt_app, 6)
        turn = mv.findChildren(UserTurn)[-1]
        return mv, turn

    def test_short_message_stays_on_one_line(self, qt_app):
        mv, turn = self._bubble(qt_app, "查一下lol s16的赛程")
        line = turn.body.fontMetrics().lineSpacing()
        assert turn.bubble.width() < turn.width() / 2, "短话的气泡只有文字那么宽"
        assert turn.body.height() < line * 2, "短话不被提前折行"

    def test_long_message_uses_the_available_width(self, qt_app):
        mv, turn = self._bubble(qt_app, "再帮我按队伍整理一下，每支队伍的比赛时间单独列出来，" * 4)
        assert turn.bubble.width() > turn.width() * 0.9, "长句撑满可用宽度再折行，不是折成窄条"
        assert turn.bubble.geometry().right() <= turn.width()

    def test_bubble_has_its_own_background(self, qt_app):
        from src.ui.message_view import _P
        mv, turn = self._bubble(qt_app, "修一下登录")
        img = turn.bubble.grab().toImage()
        assert img.pixelColor(4, turn.bubble.height() // 2).name() == _P["indigo_soft"]

    @pytest.mark.parametrize("text", ["10/29 04:00是北京时间嘛", "第一行\n第二行比较长一点"])
    def test_text_sits_in_the_middle(self, qt_app, text):
        """行高放大多出来的那截 Qt 加在最后一行下面：不挪的话底下比顶上多白一截，文字偏上。
        替代字体的行距和真实字体不同，量不出用户看到的样子，所以加载 Windows 系统字体来量。"""
        from pathlib import Path
        from PySide6.QtGui import QColor, QFontDatabase
        from src.ui.message_view import _P
        fonts = [Path("C:/Windows/Fonts") / n for n in ("SegUIVar.ttf", "segoeui.ttf", "msyh.ttc")]
        if not all(f.exists() for f in fonts):
            pytest.skip("需要 Windows 系统字体才能量真实的留白")
        for f in fonts:
            QFontDatabase.addApplicationFont(str(f))
        mv, turn = self._bubble(qt_app, text)
        img = turn.bubble.grab().toImage()
        bg = QColor(_P["indigo_soft"]).getRgb()[:3]
        ink = [y for y in range(img.height()) for x in range(img.width())
               if sum(abs(a - b) for a, b in zip(img.pixelColor(x, y).getRgb()[:3], bg)) > 120]
        top, bottom = min(ink), img.height() - 1 - max(ink)
        assert abs(top - bottom) <= 2, f"文字上方留白 {top}px、下方 {bottom}px"


class TestJumpToStep:
    def test_jumps_into_a_folded_round_and_highlights(self, qt_app):
        from src.ui.message_view import StepHeader
        mv = _view(600)
        mv.resize(600, 320)
        _round_with_reply(mv)
        mv.on_plan([{"text": "读懂登录", "status": "in_progress"}, {"text": "修复", "status": "pending"}])
        _tool(mv, "📖 读取文件", "src/login.py", "def login(): ...\n")
        mv.handle("一段很长的回复，会换好几行。" * 40, "ai_msg")
        mv.handle("你\n", "user_label")                  # 新一轮：上一轮的步骤分段收起来
        mv.handle("继续\n", "user_msg")
        mv.handle("m\n", "ai_label")
        mv.handle("后面的回复。" * 80, "ai_msg")
        mv.show()
        _pump(qt_app, 8)
        header = mv.findChildren(StepHeader)[0]
        assert not header.isVisibleTo(mv)

        assert mv.scroll_to_step(1, "读懂登录") is True
        _pump(qt_app, 8)
        assert header.isVisibleTo(mv), "收起的那一轮要先展开"
        sb = mv.verticalScrollBar()
        top = header.mapTo(mv.widget(), header.rect().topLeft()).y()
        assert sb.value() <= top < sb.value() + mv.viewport().height(), "滚到这一步看得见的位置"
        assert "stepHeader" in header.styleSheet(), "落点短暂高亮"
        mv.close()

    def test_unknown_step_is_reported(self, qt_app):
        mv = _view()
        _round_with_reply(mv)
        assert mv.scroll_to_step(3) is False, "消息流里没有这一步：交给调用方提示，不乱滚"
        mv.close()


class TestPlanSteps:
    def test_a_segment_per_step_change_and_status_follows_the_plan(self, qt_app):
        from src.ui.message_view import StepHeader
        mv = _view()
        _round_with_reply(mv)
        plan = [{"text": "读懂登录", "status": "in_progress"}, {"text": "修复", "status": "pending"}]
        mv.on_plan(plan)
        mv.on_plan([dict(it) for it in plan])          # 同一步重复上报：不再插
        assert [(h.n, h.status) for h in mv.findChildren(StepHeader)] == [(1, "in_progress")]

        mv.on_plan([{"text": "读懂登录", "status": "done"}, {"text": "修复", "status": "in_progress"}])
        assert [(h.n, h.status) for h in mv.findChildren(StepHeader)] == [(1, "done"), (2, "in_progress")]

        mv.on_plan([{"text": "读懂登录", "status": "done"}, {"text": "修复", "status": "done"}])
        assert [h.status for h in mv.findChildren(StepHeader)] == ["done", "done"]
        mv.close()

    def test_replay_follows_only_accepted_plan_changes(self):
        from src.ui.message_view import replay_plan_change as replay
        plan = replay([], "update_plan", {"plan": "[x] 读懂登录\n[~] 修复\n[ ] 测试"},
                      "计划已更新（1/3 完成）：…")
        assert [it["status"] for it in plan] == ["done", "in_progress", "pending"]
        assert replay(plan, "update_plan", {"plan": "[ ] 别的"}, "计划未更新：已有步骤的文字…") is None
        plan2 = replay(plan, "set_step_status", {"step": 2, "status": "完成"}, "已把第 2 步标为「done」")
        assert [it["status"] for it in plan2] == ["done", "done", "in_progress"], "完成一步后自动推进下一步"
        assert replay(plan2, "set_step_status", {"step": 9, "status": "完成"}, "已把第 9 步") is None
        assert replay(plan2, "read_file", {"path": "a"}, "…") is None


class TestReplyMeta:
    def test_live_reply_has_mode_and_clock_and_freezes_at_run_end(self, qt_app):
        from PySide6.QtWidgets import QLabel
        from src.ui.message_view import MetaLine
        mv = _view()
        mv.meta_provider = lambda: {"mode": "执行模式"}
        _round_with_reply(mv)
        meta = mv.findChildren(MetaLine)[0]
        texts = [lbl.text() for lbl in meta.findChildren(QLabel)]
        assert texts[:2] == ["deepseek-v4-flash", "执行模式"] and texts[2].startswith("进行中")
        assert meta.live
        mv.end_run()
        assert not meta.live and meta._clock.text().startswith("用时")
        mv.close()

    def test_replayed_reply_has_no_clock(self, qt_app):
        from PySide6.QtWidgets import QLabel
        from src.ui.message_view import MetaLine
        mv = _view()
        mv.meta_provider = lambda: {"mode": "执行模式"}
        mv.replaying = True
        _round_with_reply(mv)
        meta = mv.findChildren(MetaLine)[0]
        assert not meta.live
        assert [lbl.text() for lbl in meta.findChildren(QLabel)] == ["deepseek-v4-flash"], \
            "历史回复不知道当时的模式，不标"
        mv.close()

    def test_model_label_survives_save_and_load(self):
        msg = AIMessage(content="hi", additional_kwargs={"lingxi_model": "deepseek-v4-flash"})
        data = memory._msg_to_dict(msg)
        assert data["lingxi_model"] == "deepseek-v4-flash"
        back = memory._dict_to_msg(data)
        assert back.additional_kwargs.get("lingxi_model") == "deepseek-v4-flash"
        assert "lingxi_model" not in memory._msg_to_dict(AIMessage(content="old"))


class TestWaitingIndicator:
    """一直没收到 chunk 时提示服务商可能在排队；思考中 / 生成工具调用阶段 chunk 在来，不提示。"""

    @staticmethod
    def _waiting(mv):
        from src.ui.message_view import WaitingIndicator
        found = mv.findChildren(WaitingIndicator)
        assert len(found) == 1
        return found[0]

    @staticmethod
    def _wait_seconds(ind, seconds):
        for _ in range(seconds):
            ind._bump()

    def test_queue_hint_shows_only_after_a_long_silence(self, qt_app):
        from src.ui.message_view import QUEUE_HINT_AFTER_S
        mv = _view()
        _round_with_reply(mv)
        mv.handle("等待响应...\n", "thinking_indicator")
        ind = self._waiting(mv)
        assert ind._lbl.text() == "等待响应 0 秒" and not ind.hint_visible()
        self._wait_seconds(ind, QUEUE_HINT_AFTER_S - 1)
        assert not ind.hint_visible()
        self._wait_seconds(ind, 1)
        assert ind.hint_visible(), "这么久一个 chunk 都没有，多半是服务商在排队"
        mv.close()

    def test_hint_goes_away_once_chunks_start_coming(self, qt_app):
        from src.ui.message_view import QUEUE_HINT_AFTER_S
        mv = _view()
        _round_with_reply(mv)
        mv.handle("等待响应...\n", "thinking_indicator")
        ind = self._waiting(mv)
        self._wait_seconds(ind, QUEUE_HINT_AFTER_S + 5)
        mv.update_waiting(f"模型思考中... ({QUEUE_HINT_AFTER_S + 5}s)\n")
        assert ind._lbl.text() == f"模型思考中 {QUEUE_HINT_AFTER_S + 5} 秒"
        assert not ind.hint_visible()
        mv.close()

    def test_long_tool_call_generation_is_not_called_a_queue(self, qt_app):
        """生成大文件的 write_file 参数要几十秒，这时模型一直在出东西，不是排队。"""
        from src.ui.message_view import QUEUE_HINT_AFTER_S
        mv = _view()
        _round_with_reply(mv)
        mv.handle("🔧 正在生成工具调用 write_file... (0s)\n", "thinking_indicator")
        ind = self._waiting(mv)
        assert ind._lbl.text() == "正在生成工具调用 write_file 0 秒"
        self._wait_seconds(ind, QUEUE_HINT_AFTER_S * 2)
        assert not ind.hint_visible()
        mv.close()

    def test_update_without_an_indicator_does_nothing(self, qt_app):
        from src.ui.message_view import WaitingIndicator
        mv = _view()
        _round_with_reply(mv)
        mv.update_waiting("等待响应... (3s)\n")      # 心跳晚到一拍：指示器已经清掉了
        assert mv.findChildren(WaitingIndicator) == []
        mv.close()


class TestToolCardClock:
    """工具还在跑：卡片头部走秒。没有流式输出的工具（全量测试 9 分钟）原本一动不动，像卡死了。"""

    @staticmethod
    def _running_card(mv, tag="🧪 跑测试", detail="全部"):
        from src.ui.message_view import ToolCallCard
        mv.handle(f"\n{tag}", "tool_tag")
        mv.handle(f"  {detail}\n", "tool_detail")
        return mv.findChildren(ToolCallCard)[-1]

    @staticmethod
    def _age(card, secs):
        card._t0 -= secs
        card._tick_clock()

    def test_long_tool_shows_elapsed_then_keeps_the_total(self, qt_app):
        mv = _view()
        _round_with_reply(mv)
        card = self._running_card(mv)
        assert card.is_running()
        card._tick_clock()
        assert card.clock_text() == "", "刚开始不显示，快的工具不闪一下"
        self._age(card, 125)
        assert card.clock_text() == "运行中 2 分 05 秒"
        assert card._spinner is not None
        mv.handle("", "reset_ai_reply")             # 工具返回
        assert not card.is_running() and card._spinner is None
        assert card.clock_text() == "", "跑完了行上不留用时（一组的总用时在组头）"
        assert card.duration >= 125
        mv.close()

    def test_quick_tool_shows_no_clock(self, qt_app):
        from src.ui.message_view import ToolCallCard
        mv = _view()
        _round_with_reply(mv)
        _tool(mv, "📖 读取文件", "src/login.py", "def login(): ...\n")
        card = mv.findChildren(ToolCallCard)[0]
        assert not card.is_running() and card.clock_text() == ""
        mv.close()

    def test_redrawn_history_does_not_tick(self, qt_app):
        mv = _view()
        mv.replaying = True
        _round_with_reply(mv)
        card = self._running_card(mv)
        assert not card.is_running(), "重绘历史时工具早就跑完了"
        mv.close()

    def test_stop_freezes_the_clock_without_waiting_for_the_tool(self, qt_app):
        mv = _view()
        _round_with_reply(mv)
        card = self._running_card(mv)
        self._age(card, 30)
        mv.stop_tool_clock()
        assert not card.is_running() and card.clock_text() == "" and card.duration >= 30
        mv.close()

    def test_next_tool_ends_the_previous_clock(self, qt_app):
        """Claude Code 模式工具结果之后不发 reset_ai_reply：下一张卡出来，上一张就别再走了。"""
        mv = _view()
        _round_with_reply(mv)
        first = self._running_card(mv, "🔧 Bash  ls")
        second = self._running_card(mv, "🔧 Read  a.py")
        assert not first.is_running() and second.is_running()
        mv.close()


class TestToolCardTooltip:
    def test_long_command_tooltip_uses_theme_colors_and_wraps(self, qt_app):
        """工具卡上长命令的悬停提示：跟主题配色（不是 Windows 默认黑底）、不用等宽字体、会换行。

        回归：命令那一栏的样式不带选择器，background:transparent 顺着级联到提示框，
        提示框在 Windows 上画成黑底，还是一整行盖住下面的输出。
        """
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QToolTip
        from src.ui.message_view import _MONO, _P, _ElidedLabel
        from src.ui.theme import THEMES, build_tooltip_qss
        qt_app.setStyleSheet(build_tooltip_qss("light"))
        label = _ElidedLabel()
        label.setStyleSheet(f"color:{_P['text_sec']}; font-family:{_MONO}; font-size:12px; background:transparent;")
        cmd = "python -m pytest " + " ".join(f"scripts/test_module_{i}.py" for i in range(12)) + " -q 2>&1"
        label.set_full(cmd)
        label.resize(300, 20)
        label.show()
        _pump(qt_app)
        try:
            QToolTip.showText(QPoint(100, 100), label.toolTip(), label)
            _pump(qt_app)
            tip = next(w for w in qt_app.topLevelWidgets()
                       if w.metaObject().className() == "QTipLabel" and w.isVisible())
            img = tip.grab().toImage()
            assert img.pixelColor(3, img.height() // 2).name() == THEMES["light"]["tooltip_bg"]
            assert "Mono" not in tip.font().family()
            assert tip.wordWrap(), "长命令自动换行，不拉成一整行"
        finally:
            QToolTip.hideText()
            label.close()
            qt_app.setStyleSheet("")


class TestCommandChangedFiles:
    def test_card_lists_changed_files_and_clicking_one_opens_it(self, qt_app):
        """命令改了哪些文件列在命令卡上（收起时也看得到），点文件名交给宿主在文件面板里打开。"""
        mv = _view()
        _round_with_reply(mv)
        mv.handle("\n🖥️ 执行命令", "tool_tag")
        mv.handle("  python fix.py\n", "tool_detail")
        mv.handle("✓ 退出码 0\n", "tool_result")
        mv.handle("src/a.py\nsrc/b.py", "tool_files")
        _pump(qt_app)
        card = mv._cur_assistant._cur_tool
        assert "改动了 2 个文件" in card.changed_files_text()
        assert "a.py" in card.changed_files_text() and "b.py" in card.changed_files_text()

        opened = []
        mv.file_clicked.connect(opened.append)
        card._files.linkActivated.emit("src/b.py")
        assert opened == ["src/b.py"]

    def test_files_after_the_card_ended_are_ignored(self, qt_app):
        mv = _view()
        _round_with_reply(mv)
        _tool(mv, "\U0001F5A5️ 执行命令", "python fix.py", "✓ 退出码 0\n")
        mv.handle("src/a.py", "tool_files")       # 卡已结束：不挂到别的卡上，也不报错
        assert mv._cur_assistant._cur_tool is None


class TestScriptCard:
    """设计稿「消息区 · 运行脚本的卡片」。用户截图：python - 写了两遍、脚本按 JSON 规则上色
    （只有数字和括号有颜色）、行距 1.7 像隔行。"""

    SCRIPT = ("def tiles(scene):\n"
              "    res = set()\n"
              "    for r in range(4):\n"
              "        res.add(r * 4)  # 第几格\n"
              "    return res\n"
              "print(sorted(tiles(None)))")

    def _card(self, qt_app, args, output="[0, 4, 8, 12]\n✓ 退出码 0\n"):
        from src.streaming import describe_tool_call
        from src.ui.message_view import ToolCallCard
        mv = _view()
        _round_with_reply(mv)
        disp, detail = describe_tool_call("run_command", args)
        _tool(mv, disp, detail, *([output] if output else []))
        mv.show()
        _pump(qt_app)
        return mv, mv.findChildren(ToolCallCard)[0]

    def test_head_shows_command_and_script_size(self, qt_app):
        mv, card = self._card(qt_app, {"command": "python -", "stdin": self.SCRIPT})
        assert card._summary.full() == "python -"
        assert card._summary.width() > 20 and card._summary.text() == "python -", "命令看得到，不是空白"
        assert card._script_info.isVisibleTo(card) and card._script_info.text() == "脚本 6 行"
        assert card._script_info.x() < card.width() // 2, "「脚本 N 行」紧跟命令，不是挤到最右"
        mv.close()

    def test_body_has_script_box_and_no_repeated_command(self, qt_app):
        from PySide6.QtWidgets import QLabel
        mv, card = self._card(qt_app, {"command": "python -", "stdin": self.SCRIPT})
        card.toggle()
        _pump(qt_app)
        assert card._script_box.isVisibleTo(card) and card._script_box.toPlainText() == self.SCRIPT
        assert not card._args.isVisibleTo(card), "命令已经在头上了，展开区不再重复"
        shown = [l.text() for l in card.findChildren(QLabel) if l.isVisibleTo(card)]
        assert "脚本 · Python" in shown and "输出" in shown
        assert not any("python -" in t for t in shown if t != "python -"), shown
        # 和输出框同一个样式、同一个字体（行距跟着字体走，不再是 1.7 倍）
        assert card._script_box.font() == card._out.font()
        mv.close()

    def test_script_is_colored_by_language(self, qt_app):
        from PySide6.QtGui import QColor
        from src.ui.theme import color
        mv, card = self._card(qt_app, {"command": "python -", "stdin": self.SCRIPT})
        card.toggle()
        _pump(qt_app)
        doc = card._script_box.document()

        def color_at(block_no, col):
            for r in doc.findBlockByNumber(block_no).layout().formats():
                if r.start <= col < r.start + r.length:
                    return r.format.foreground().color()
            return None

        assert color_at(0, 0) == QColor(color("syn_keyword")), "def 是关键字色"
        assert color_at(2, 4) == QColor(color("syn_keyword")), "for 也是（JSON 着色认不出关键字）"
        lines = self.SCRIPT.splitlines()
        assert color_at(3, lines[3].index("#")) == QColor(color("syn_comment")), "注释"
        assert color_at(2, lines[2].index("4")) == QColor(color("syn_number"))
        mv.close()

    def test_unknown_language_is_plain_but_still_boxed(self, qt_app):
        mv, card = self._card(qt_app, {"command": "powershell -Command -",
                                       "stdin": "Get-ChildItem -Recurse *.log |\n    Remove-Item -WhatIf"})
        card.toggle()
        _pump(qt_app)
        assert card._script_label.text() == "脚本"
        assert card._script_box.toPlainText().startswith("Get-ChildItem")
        assert not doc_has_formats(card._script_box.document())
        mv.close()

    def test_language_from_command(self):
        from src.ui.message_view import _script_language
        assert _script_language("python -") == "python"
        assert _script_language("python3 - --flag") == "python"
        assert _script_language("python3.14 -") == "python", "带小版本号的解释器名"
        assert _script_language(r'"C:\Python314\python.exe" -') == "python"
        assert _script_language("py -3 -") == "python"
        assert _script_language("node -") == "javascript"
        assert _script_language("bash -s") == ""

    def test_long_script_scrolls_inside_its_box(self, qt_app):
        from PySide6.QtGui import QFontMetricsF
        from src.ui.message_view import ToolCallCard
        script = "\n".join(f"print({i})" for i in range(40))
        mv, card = self._card(qt_app, {"command": "python -", "stdin": script})
        card.toggle()
        _pump(qt_app, 8)
        box = card._script_box
        line_h = QFontMetricsF(box.font()).lineSpacing()
        assert box.height() < (ToolCallCard._OUT_MAX_LINES + 2) * line_h, "最多露出约 16 行"
        assert box.verticalScrollBar().maximum() > 0, "多的在框里滚"
        mv.close()

    def test_output_label_only_when_both_boxes(self, qt_app):
        mv, card = self._card(qt_app, {"command": "python -", "stdin": self.SCRIPT}, output="")
        card.toggle()
        _pump(qt_app)
        assert card._script_box.isVisibleTo(card) and not card._out_label.isVisibleTo(card)
        mv.close()
        mv, card = self._card(qt_app, {"command": "pytest -q"}, output="3 passed\n✓ 退出码 0\n")
        card.toggle()
        _pump(qt_app)
        assert card._script_info is None, "没交脚本：「脚本 N 行」不建"
        assert card._script_box is None and card._out_label is None, \
            "没交脚本的命令：脚本框和「输出」标签都不建（和原来一样，点开只建输出框）"
        mv.close()

    def test_find_reaches_the_script(self, qt_app):
        mv, card = self._card(qt_app, {"command": "python -", "stdin": self.SCRIPT})
        assert card._body is None, "还没展开过"
        assert mv.find_text("第几格") == (1, 1), "脚本里的字也搜得到"
        _pump(qt_app)
        assert card.is_open() and card._script_box.textCursor().selectedText() == "第几格"
        mv.clear_find()
        assert not card._script_box.textCursor().hasSelection()
        mv.close()


def doc_has_formats(doc):
    block = doc.begin()
    while block.isValid():
        if block.layout().formats():
            return True
        block = block.next()
    return False


class TestThinkingChip:
    """思考块流式时不能每段都重排全文（2026-12-08 实测：展开着时排版吃掉主线程七成）。"""

    LINE = "先看登录函数的限流逻辑，确认计数键带不带来源地址。"

    def _stream(self, mv, text, step=17):
        for i in range(0, len(text), step):
            mv.handle(text[i:i + step], "think_msg")

    def _chip(self, mv):
        from src.ui.message_view import ThinkingChip
        return mv.findChildren(ThinkingChip)[-1]

    @staticmethod
    def _plain(lbl):
        from src.ui.message_view import _label_plain_text
        return _label_plain_text(lbl)

    def _blocks_text(self, chip):
        return "\n".join(self._plain(b) for b in chip._blocks)

    def test_collapsed_chip_does_not_lay_out_the_text(self, qt_app):
        mv = _view()
        _round_with_reply(mv)
        mv.handle("", "think_header")
        text = "\n".join([self.LINE] * 60)
        self._stream(mv, text)
        chip = self._chip(mv)
        assert chip.text() == text and chip.btn.text() == "思考中…"
        assert all(self._plain(b) == "" for b in chip._blocks), "收着时不往标签里填字"
        chip._toggle()
        assert self._blocks_text(chip) == text, "点开时一次填齐"

    def test_open_live_chip_only_rewrites_the_last_block(self, qt_app):
        import time
        mv = _view()
        _round_with_reply(mv)
        mv.handle("", "think_header")
        chip = self._chip(mv)
        chip._toggle()
        text = "\n".join([self.LINE] * 60)
        self._stream(mv, text[:len(text) // 2])
        time.sleep(chip._FLUSH_MS / 1000 + 0.05)
        _pump(qt_app)
        assert len(chip._blocks) > 2, "长思考要切成几块"
        sealed = [(b, b.text()) for b in chip._blocks[:-1]]
        self._stream(mv, text[len(text) // 2:])
        time.sleep(chip._FLUSH_MS / 1000 + 0.05)
        _pump(qt_app)
        assert all(b.text() == t for b, t in sealed), "封住的块不再动"
        assert self._blocks_text(chip) == text, "拼起来就是全文，换行一个不多一个不少"
        assert all(len(self._plain(b)) <= chip._BLOCK_CHARS + len(self.LINE) + 1 for b in chip._blocks)

    def test_updates_are_coalesced_while_open(self, qt_app):
        import time
        mv = _view()
        _round_with_reply(mv)
        mv.handle("", "think_header")
        chip = self._chip(mv)
        chip._toggle()
        mv.handle("第一段", "think_msg")
        mv.handle("第二段", "think_msg")
        assert self._blocks_text(chip) == "", "攒着，等定时刷"
        time.sleep(chip._FLUSH_MS / 1000 + 0.05)
        _pump(qt_app)
        assert self._blocks_text(chip) == "第一段第二段"

    def test_finished_chip_is_one_block_again(self, qt_app):
        import time
        mv = _view()
        _round_with_reply(mv)
        mv.handle("", "think_header")
        chip = self._chip(mv)
        chip._toggle()
        text = "\n".join([self.LINE] * 60)
        self._stream(mv, text)
        time.sleep(chip._FLUSH_MS / 1000 + 0.05)
        _pump(qt_app)
        mv.handle("", "think_collapse")
        assert len(chip._blocks) == 1 and self._plain(chip._blocks[0]) == text, "写完合回一整块：跨段选中、复制"
        assert chip.btn.text().startswith("思考了")

    def test_finished_while_collapsed_fills_on_open(self, qt_app):
        mv = _view()
        _round_with_reply(mv)
        mv.handle("", "think_header")
        text = "\n".join([self.LINE] * 20)
        self._stream(mv, text)
        mv.handle("", "think_collapse")
        chip = self._chip(mv)
        assert self._blocks_text(chip) == ""
        chip._toggle()
        assert len(chip._blocks) == 1 and self._plain(chip._blocks[0]) == text

    def test_find_reaches_text_in_a_collapsed_chip(self, qt_app):
        mv = _view()
        _round_with_reply(mv)
        mv.handle("", "think_header")
        self._stream(mv, "先看登录函数\n再查计数键的来源维度")
        mv.handle("", "think_collapse")
        mv.handle("改好了。", "ai_msg")
        mv.show()
        _pump(qt_app)
        chip = self._chip(mv)
        assert mv.find_text("来源维度") == (1, 1)
        assert chip._open, "命中在收着的思考里：展开给你看"
        mv.close()
