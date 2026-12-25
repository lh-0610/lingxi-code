"""对话时间轴 UI 测试：TimelineMixin 编排逻辑 + 用户气泡上的操作从网页点到底。

TimelineMixin 用轻量宿主桩接住协作方法（重绘/发送/激活等），后端 truncate/rewind/fork 走真实实现；
气泡上那一行按钮由网页画（web/src/messages/Round.tsx），这里看它们挂在哪条消息上、点了做什么。
"""
import json
import os
import sys

import pytest
from langchain_core.messages import SystemMessage, HumanMessage, AIMessage

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from card_helpers import answering
from fake_shell import one_window, post, ready
from src.ui.timeline import TimelineMixin


def _history():
    return [
        SystemMessage(content="sys"),
        HumanMessage(content="q1"),
        AIMessage(content="a1"),
        HumanMessage(content="q2"),
        AIMessage(content="a2"),
    ]


# ── TimelineMixin：编排逻辑（宿主桩 + 真后端）──────────────
class _Host(TimelineMixin):
    def __init__(self):
        self.toasts = []
        self.redraws = 0
        self.resets = 0
        self.empty = 0
        self.refreshed = 0
        self.synced = 0
        self.activated = []
        self.sent = []
        self.busy = False
        self.edit_result = "edited text"
        self.edit_seen = None
        self.confirm = True
        self.rewind_choice = "chat"
        self.rewind_plan = None

    def _worker_alive(self, sess):
        return self.busy

    def _show_toast(self, text, duration=1500):
        self.toasts.append(text)

    def _redraw_chat(self):
        self.redraws += 1

    def _reset_render_state(self):
        self.resets += 1

    def _show_empty_state(self):
        self.empty += 1

    def _refresh_session_list(self):
        self.refreshed += 1

    def _sync_header_from_session(self):
        self.synced += 1

    def _scroll_to_bottom(self):
        pass

    def _activate_session(self, sess):
        self.activated.append(sess)

    def _do_send(self, text, images=None, message_id=None):
        self.sent.append(text)
        return True

    def _show_timeline_edit_dialog(self, old_text, note=None):
        #  mirrors 真对话框：返回 strip 过的正文，取消返回 None；记下收到的原文/提示供断言
        self.edit_seen = (old_text, note)
        return self.edit_result.strip() if isinstance(self.edit_result, str) else self.edit_result

    def _confirm_rewind(self, plan=None):
        self.rewind_plan = plan
        if self.confirm is True:
            return self.rewind_choice
        return self.confirm or None


def _active_with_history():
    from src import session as sm
    s = sm.get_active()
    s.chat_history = _history()
    return s


class TestEdit:
    def test_edit_truncates_and_resends(self, isolated_memory):
        s = _active_with_history()
        host = _Host()
        host._on_user_edit(1)
        assert host.sent == ["edited text"]
        assert len(s.chat_history) == 1            # 截断到 index 1（_do_send 桩不再追加）
        assert host.resets >= 1 and host.redraws >= 1

    def test_edit_busy_rejected(self, isolated_memory):
        s = _active_with_history()
        host = _Host()
        host.busy = True
        host._on_user_edit(1)
        assert host.sent == []
        assert len(s.chat_history) == 5            # 没动
        assert host.toasts

    def test_edit_cancel_keeps_history(self, isolated_memory):
        s = _active_with_history()
        host = _Host()
        host.edit_result = None
        host._on_user_edit(1)
        assert host.sent == []
        assert len(s.chat_history) == 5

    def test_edit_empty_text_keeps_history(self, isolated_memory):
        s = _active_with_history()
        host = _Host()
        host.edit_result = "   "
        host._on_user_edit(1)
        assert host.sent == []
        assert len(s.chat_history) == 5

    def test_edit_invalid_index(self, isolated_memory):
        s = _active_with_history()
        host = _Host()
        host._on_user_edit(99)
        assert host.sent == []
        assert len(s.chat_history) == 5
        assert host.redraws >= 1


def _stored_with_hints(original="看看 @src/app.py 这个文件"):
    """复刻 send._do_send + input_text.expand_file_mentions 真正拼进历史的 send_text：
    原始输入 + @ 引用提示 + 图片路径提示（顺序与生产一致：@ 在前、图片在后）。"""
    at_hint = ("\n\n[用户用 @ 引用了以下文件/目录，请【务必先调用对应工具读取其内容】"
               "再据此回答，不要凭空作答]：\n  - src/app.py（文件）→ 用 read_file 读取")
    img_hint = ("[本次随消息上传了 1 张图片，本地路径"
                "（需要把图片当文件处理时可直接把路径传给工具）：C:/tmp/a.png]")
    return original + at_hint + "\n\n" + img_hint


class TestEditPreservesOriginalInput:
    def test_user_message_text_strips_program_hints_str(self):
        original = "看看 @src/app.py 这个文件"
        msg = HumanMessage(content=_stored_with_hints(original))
        assert TimelineMixin._user_message_text(msg) == original

    def test_user_message_text_strips_program_hints_blocks(self):
        original = "看看 @src/app.py 这个文件"
        msg = HumanMessage(content=[
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "x"}},
            {"type": "text", "text": _stored_with_hints(original)},
        ])
        assert TimelineMixin._user_message_text(msg) == original

    def test_edit_dialog_gets_original_and_image_warning(self, isolated_memory):
        s = _active_with_history()
        original = "看看 @src/app.py 这个文件"
        s.chat_history[1] = HumanMessage(content=[
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,x"}},
            {"type": "text", "text": _stored_with_hints(original)},
        ])
        host = _Host()
        host._on_user_edit(1)
        old_text, note = host.edit_seen
        assert old_text == original                 # 编辑框只给原始输入，提示被剥掉
        assert note and "图片" in note              # 明确告知图片不会保留
        assert host.sent == ["edited text"]

    def test_edit_plain_text_has_no_image_warning(self, isolated_memory):
        _active_with_history()                      # "q1" 纯文字、无图片
        host = _Host()
        host._on_user_edit(1)
        old_text, note = host.edit_seen
        assert old_text == "q1"
        assert note is None


class TestRewind:
    def test_rewind_persists(self, isolated_memory, project_dir):
        from src import memory
        s = _active_with_history()
        memory.save_session(session=s)
        sid = s.current_session_id
        host = _Host()
        host._on_user_rewind(3)
        assert len(s.chat_history) == 3
        assert host.refreshed >= 1 and host.synced >= 1
        data = json.loads((isolated_memory / f"{sid}.json").read_text(encoding="utf-8"))
        assert len(data["messages"]) == 3

    def test_rewind_cancel(self, isolated_memory, project_dir):
        s = _active_with_history()
        host = _Host()
        host.confirm = False
        host._on_user_rewind(3)
        assert len(s.chat_history) == 5

    def test_rewind_busy_rejected(self, isolated_memory):
        s = _active_with_history()
        host = _Host()
        host.busy = True
        host._on_user_rewind(3)
        assert len(s.chat_history) == 5
        assert host.toasts

    def test_rewind_to_empty_shows_empty_state(self, isolated_memory, project_dir):
        from src import memory
        s = _active_with_history()
        memory.save_session(session=s)
        sid = s.current_session_id
        host = _Host()
        host._on_user_rewind(1)
        assert len(s.chat_history) == 1
        assert host.empty >= 1
        assert s.current_session_id == sid          # 回退到空保留 id（#2：文件撤销记录靠它续命）


class TestFork:
    def test_fork_activates_new_session(self, isolated_memory):
        s = _active_with_history()
        host = _Host()
        host._on_user_fork(3)
        assert len(host.activated) == 1
        new = host.activated[0]
        assert new is not s
        assert len(new.chat_history) == 3
        assert len(s.chat_history) == 5            # 源不动

    def test_fork_busy_rejected(self, isolated_memory):
        s = _active_with_history()
        host = _Host()
        host.busy = True
        host._on_user_fork(3)
        assert host.activated == []
        assert host.toasts

    def test_fork_invalid_index(self, isolated_memory):
        s = _active_with_history()
        host = _Host()
        host._on_user_fork(0)
        assert host.activated == []


class TestHumanAt:
    def test_skips_internal_and_non_human(self, isolated_memory):
        from src import task_state as ts
        s = _active_with_history()
        internal = HumanMessage(content="bridge")
        ts.tag_internal_message(internal, "resume")
        s.chat_history.insert(2, internal)
        host = _Host()
        assert host._human_at(1) is not None       # 真实用户消息
        assert host._human_at(2) is None           # 内部桥接
        assert host._human_at(3) is None           # AIMessage
        assert host._human_at(0) is None           # SystemMessage
        assert host._human_at(99) is None


# ── 真窗口：重绘挂按钮 + 点击端到端 ───────────
@pytest.fixture()
def chat_ui(isolated_memory):
    with one_window() as ui:
        ready(ui)
        yield ui


def _user_actions(ui):
    """网页上哪几条用户消息带着操作按钮（在历史里的下标）。"""
    ui.chat_area._flush()
    return [index for _op, index in ui.wire.ops("userActions")]


class TestWiring:
    def _populate(self, ui):
        from src import session as sm
        s = sm.get_active()
        s.chat_history = _history()
        ui._reset_render_state()
        ui.wire.said.clear()
        ui._redraw_chat()
        return s

    def test_replay_attaches_actions_to_each_user_turn(self, chat_ui):
        self._populate(chat_ui)
        assert _user_actions(chat_ui) == [1, 3]     # 两条用户消息各一行

    def test_no_user_turn_is_noop(self, chat_ui):
        chat_ui.chat_area.clear()
        chat_ui.wire.said.clear()
        chat_ui.chat_area.add_user_actions(1)       # 没有用户气泡 → 不挂按钮
        assert _user_actions(chat_ui) == []

    def test_edit_button_truncates_and_resends(self, chat_ui, monkeypatch):
        s = self._populate(chat_ui)
        monkeypatch.setattr(chat_ui, "_show_timeline_edit_dialog", lambda old, note=None: "new q1")
        sent = []
        monkeypatch.setattr(chat_ui, "_do_send",
                            lambda text, images=None, message_id=None: sent.append(text) or True)
        post(chat_ui, t="user", action="edit", index=1)
        assert sent == ["new q1"]
        assert len(s.chat_history) == 1

    def test_rewind_button_truncates(self, chat_ui, monkeypatch, project_dir):
        s = self._populate(chat_ui)
        monkeypatch.setattr(chat_ui, "_confirm_rewind", lambda plan=None: chat_ui.REWIND_CHAT)
        post(chat_ui, t="user", action="rewind", index=3)
        assert len(s.chat_history) == 3

    def test_fork_button_activates_new_session(self, chat_ui):
        from src import session as sm
        s = self._populate(chat_ui)
        post(chat_ui, t="user", action="fork", index=3)
        active = sm.get_active()
        assert active is not s
        assert len(active.chat_history) == 3
        assert len(s.chat_history) == 5            # 源会话不动

    def test_save_button_offers_the_original_words(self, chat_ui, monkeypatch):
        s = self._populate(chat_ui)
        s.chat_history[1] = HumanMessage(content=_stored_with_hints("看看 @src/app.py"))
        asked = []
        monkeypatch.setattr(chat_ui, "_open_command_dialog", lambda *a, **k: asked.append(k.get("body", a and a[0])))
        post(chat_ui, t="user", action="save", index=1)
        assert asked == ["看看 @src/app.py"]


class TestEditDialog:
    """编辑框里真的写着原来的字和那句提醒（答了什么、取消算什么在 test_shell_popups.py）。"""

    def _open(self, ui, old_text, note):
        from test_shell_popups import close
        with answering(ui, close(ui)) as views:
            assert ui._show_timeline_edit_dialog(old_text, note=note) is None
        return views[0]

    def test_note_is_shown_above_the_box(self, chat_ui):
        note = "这条消息原本带有图片。编辑重发只发送文字，图片不会保留；如需图片请重新上传。"
        view = self._open(chat_ui, "原始输入", note)
        assert view["banner"] == note and view["field"]["text"] == "原始输入"

    def test_no_note_means_no_banner(self, chat_ui):
        assert not self._open(chat_ui, "纯文字", None).get("banner")
