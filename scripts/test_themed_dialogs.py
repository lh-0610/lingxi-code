"""弹窗（src/ui/dialogs.py）：每个入口返回什么、焦点停在哪、回车算哪个、红的是哪个，以及用到它们的那几处。

真窗口、假外壳，网页那头由 `drive` 照着点；键盘怎么走、点得太早不算、Tab 只在里面转在 web/src/popup/popup.test.tsx，
没人能答时算取消、每一种都答一遍在 test_shell_popups.py，哪次点击算数在 test_popups.py。
"""
import pytest

from src.loop import Timer
from src.ui import dialogs, shell_clipboard
from src.ui.theme import THEMES
from test_shell_view import post, spin, ui, window  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


class Shown:
    """网页上开着的一个弹窗。"""

    def __init__(self, w, popup):
        self._w, self.popup, self.view = w, popup, popup.view

    def button(self, text):
        return next(b for b in self.view["buttons"] if b["text"] == text)

    def names(self):
        return [b["text"] for b in self.view["buttons"]]

    @property
    def focus(self):
        return next((b["text"] for b in self.view["buttons"] if b["key"] == self.view["focus"]), "")

    def click(self, text, wrote=None):
        self.popup.since -= 1              # 当作已经露了一阵：刚弹出来那半秒里点了不算
        post(self._w, t="popupPress", id=self.popup.id, key=self.button(text)["key"], text=self.popup.text if wrote is None else wrote)

    def enter(self, on=None, wrote=None):
        """按回车，焦点在写着 on 的按钮上（不给就是一打开停着的那个）。"""
        self.popup.since -= 1
        key = self.view["focus"] if on is None else self.button(on)["key"]
        post(self._w, t="popupEnter", id=self.popup.id, on=key, text=self.popup.text if wrote is None else wrote)

    def escape(self):
        post(self._w, t="popupClose", id=self.popup.id)


@pytest.fixture()
def drive(ui):
    """drive(做什么)：下一个弹窗出来以后对它做这个。返回一个列表，弹过的都在里面。做错了、没做完也会收起来，错误在用完时报。"""
    wrong = []

    def go(act):
        seen = []

        def run():
            try:
                spin(lambda: ui.web_popups.desk.top is not None, what="弹窗")
                seen.append(Shown(ui, ui.web_popups.desk.top))
                act(seen[0])
                assert seen[0].popup.done, "没关掉"
            except BaseException as e:      # noqa: BLE001
                wrong.append(e)
                ui.web_popups.desk.release_all()
        Timer.singleShot(0, run)
        return seen
    yield go
    if wrong:
        raise wrong[0]


ESC, ENTER = (lambda d: d.escape()), (lambda d: d.enter())


def click(text):
    return lambda d: d.click(text)


# ── 返回值与默认按钮 ───────────────────────────────────────────────

class TestQuestion:
    @pytest.mark.parametrize("act, got", [
        (click("确定"), dialogs.Yes), (click("取消"), dialogs.No), (ESC, dialogs.No), (ENTER, dialogs.Yes), (lambda d: d.enter(on="取消"), dialogs.No)])
    def test_what_each_way_out_means(self, ui, drive, act, got):
        """回车默认是主按钮，焦点停在别的按钮上时按那个。"""
        drive(act)
        assert dialogs.question(ui, "确认？", "正文") == got

    def test_enter_respects_explicit_default(self, ui, drive):
        """调用方说默认是取消，回车就是取消。"""
        drive(ENTER)
        assert dialogs.question(ui, "回退？", "x", dialogs.Ok | dialogs.Cancel, dialogs.Cancel) == dialogs.Cancel

    def test_labels_and_order(self, ui, drive):
        seen = drive(ESC)
        dialogs.question(ui, "确认？", "x", labels={dialogs.Yes: "回退"})
        d = seen[0]
        assert [(b["text"], b["look"]) for b in d.view["buttons"]] == [("取消", dialogs.SECONDARY), ("回退", dialogs.PRIMARY)], "次按钮在左、主按钮在右"
        assert (d.view["title"], d.view["text"], d.focus) == ("确认？", "x", "回退")


class TestDanger:
    @pytest.mark.parametrize("act, got", [
        (ESC, False), (ENTER, False), (lambda d: d.enter(on="删除"), False), (click("取消"), False), (click("删除"), True)])
    def test_only_pressing_the_red_one_confirms(self, ui, drive, act, got):
        """回车钉在取消上，焦点挪到红按钮上也一样。"""
        seen = drive(act)
        assert dialogs.confirm_danger(ui, "删除？", "无法恢复。", "删除") is got
        assert seen[0].focus == "取消" and seen[0].view["danger"] and seen[0].button("删除")["look"] == dialogs.DANGER


class TestNotices:
    @pytest.mark.parametrize("say, tone, button", [
        (dialogs.information, "info", "确定"), (dialogs.warning, "warning", "确定"), (dialogs.critical, "error", "知道了"), (dialogs.success, "success", "确定")])
    def test_one_button_and_every_way_out_is_ok(self, ui, drive, say, tone, button):
        for act in (ESC, ENTER):
            seen = drive(act)
            assert say(ui, "知识库", "请先选择目录。") == dialogs.Ok
            assert seen[0].view["tone"] == tone and seen[0].names() == [button]

    def test_the_raw_error_goes_into_the_copyable_box(self, ui, drive):
        seen = drive(ENTER)
        dialogs.critical(ui, "保存失败", "写不进去。", detail="PermissionError")
        assert (seen[0].view["detail"], seen[0].view["copyable"], seen[0].view["detailLabel"]) == ("PermissionError", True, "错误详情")

    @pytest.mark.parametrize("act, got", [(ENTER, dialogs.Yes), (ESC, dialogs.No)])
    def test_success_with_action(self, ui, drive, act, got):
        drive(act)
        assert dialogs.success(ui, "已保存", "要重启。", dialogs.Yes | dialogs.No, dialogs.Yes, labels={dialogs.Yes: "立即重启", dialogs.No: "稍后"}) == got


class TestChooseAndInput:
    ACTIONS = [("use", "改用当前模型继续", dialogs.PRIMARY),
               ("relocate", "重新选择项目目录…", dialogs.SECONDARY),
               ("copy", "复制原路径", dialogs.SECONDARY),
               ("close", "关闭", dialogs.TEXT)]

    @pytest.mark.parametrize("act, got", [(click("重新选择项目目录…"), "relocate"), (ESC, None), (click("关闭"), None), (ENTER, "use")])
    def test_choose(self, ui, drive, act, got):
        seen = drive(act)
        assert dialogs.choose(ui, "暂时无法继续", "先处理：", self.ACTIONS, bullets=["原项目目录已不存在：D:\\old"]) == got
        assert seen[0].view["stacked"] and seen[0].view["bullets"] == [("原项目目录已不存在：", "D:\\old")]

    @pytest.mark.parametrize("act, got", [(lambda d: d.enter(wrote="新标题"), ("新标题", True)), (click("确定"), ("旧", True)), (ESC, ("旧", False))])
    def test_get_text(self, ui, drive, act, got):
        seen = drive(act)
        assert dialogs.get_text(ui, "重命名会话", "会话标题", "旧") == got
        assert seen[0].view["field"]["text"] == "旧" and not seen[0].view["field"]["multiline"]

    def test_multiline(self, ui, drive):
        seen = drive(lambda d: d.click("确定", wrote="a\nb"))
        assert dialogs.get_text(ui, "编辑消息", "消息内容", "a", multiline=True) == ("a\nb", True)
        assert seen[0].view["field"]["multiline"]


# ── 明暗主题取色 ───────────────────────────────────────────────────

class TestThemeColors:
    def test_both_themes_define_every_dialog_token(self):
        light, dark = ({k for k in THEMES[name] if k.startswith("dlg_")} for name in ("light", "dark"))
        assert light and light == dark

    @pytest.mark.parametrize("name", ["light", "dark"])
    @pytest.mark.parametrize("which", ["primary", "danger"])
    def test_solid_buttons_pass_contrast(self, name, which):
        def lum(h):
            c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
            return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
        a, b = sorted((lum(THEMES[name][f"dlg_{which}_{part}"]) for part in ("bg", "text")), reverse=True)
        assert (a + 0.05) / (b + 0.05) >= 4.5


# ── 用到它们的那几处 ─────────────────────────────────────────────

class TestCallSites:
    def test_bypass_mode_says_where_it_applies(self, ui, drive):
        seen = drive(ENTER)
        assert ui._confirm_bypass_mode() is False
        d = seen[0]
        assert d.view["danger"] and d.view["tone"] == "warning" and d.names() == ["取消", "仍要切换"]
        assert d.view["detail"].startswith("当前会话 · ") and d.view["detailLabel"] == "作用范围" and not d.view["copyable"]
        drive(click("仍要切换"))
        assert ui._confirm_bypass_mode() is True

    def test_rewind_default_cancel(self, ui, drive):
        """回退会丢对话：Enter 等于取消；没有文件改动时只有「回退」一个出口。"""
        drive(ENTER)
        assert ui._confirm_rewind() is None
        seen = drive(click("回退"))
        assert ui._confirm_rewind() == ui.REWIND_CHAT and seen[0].names() == ["回退", "取消"]

    def test_rewind_with_files_offers_both_and_lists_them(self, ui, drive, monkeypatch):
        plan = {"records": [{"path": "D:/p/app.py"}, {"path": "D:/p/app.py"}, {"path": "D:/p/b.js"}],
                "conflicts": [], "skipped": []}
        monkeypatch.setattr(ui, "_rewind_root", "D:/p", raising=False)
        seen = drive(ENTER)
        assert ui._confirm_rewind(plan) is None
        d = seen[0]
        assert d.names() == ["回退对话和文件", "只回退对话", "取消"] and d.focus == "取消"
        assert "2 个文件" in d.view["text"], "同一文件改两次只算一个"
        shown = str(d.view["bullets"]) + d.view["detail"]
        assert "app.py" in shown and "b.js" in shown and "D:/p" not in shown, "相对项目显示"
        drive(click("回退对话和文件"))
        assert ui._confirm_rewind(plan) == ui.REWIND_BOTH

    def test_rewind_with_conflicts_never_offers_files(self, ui, drive):
        plan = {"records": [{"path": "D:/p/app.py"}],
                "conflicts": [{"path": "D:/p/app.py", "reason": "文件之后被外部改过"}], "skipped": []}
        seen = drive(click("只回退对话"))
        assert ui._confirm_rewind(plan) == ui.REWIND_CHAT
        assert seen[0].names() == ["只回退对话", "取消"] and "文件之后被外部改过" in str(seen[0].view["bullets"])

    def test_rename_through_the_real_dialog(self, ui, drive, project_dir):
        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

        from src import memory, state
        from src import session as sm
        monkey_ui, state.ui_ref = state.ui_ref, ui
        try:
            s = sm.Session()
            s.current_session_title = "旧标题"
            s.chat_history = [SystemMessage(content="sys"), HumanMessage(content="hi"), AIMessage(content="yo")]
            memory.save_session(session=s)
            seen = drive(lambda d: d.enter(wrote="改过的名字"))
            ui._rename_session_dialog(s.current_session_id, "旧标题")
            assert seen[0].view["field"]["text"] == "旧标题"
            assert {e["id"]: e["title"] for e in memory.list_sessions()}[s.current_session_id] == "改过的名字"
        finally:
            state.ui_ref = monkey_ui

    def test_resume_blocked_copy_path(self, ui, drive):
        from types import SimpleNamespace
        pre = SimpleNamespace(blocking=["原项目目录已不存在：D:\\old\\shop-api"],
                              model_missing=False, project_missing="D:\\old\\shop-api")
        seen = drive(click("复制原路径"))
        ui._show_resume_blocked(None, {}, None, pre)
        assert shell_clipboard.board.text() == "D:\\old\\shop-api"
        assert ui.wire.told("toast") == ["已复制原项目路径"]
        assert seen[0].names() == ["重新选择项目目录…", "复制原路径", "关闭"]

    def test_resume_blocked_escape_does_nothing(self, ui, drive, monkeypatch):
        from types import SimpleNamespace
        called = []
        monkeypatch.setattr(ui, "_on_result_continue", lambda *a, **k: called.append(1), raising=False)
        pre = SimpleNamespace(blocking=["上次用的模型已不在模型列表里"], model_missing=True,
                              project_missing="")
        drive(ESC)
        ui._show_resume_blocked(None, {}, None, pre)
        assert called == []
