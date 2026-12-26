"""窗口和控制逻辑（src/control/）之间的转接。

- 控制逻辑 → 窗口：`WindowUI` / `WindowMessages` 照 `ui_port` 的约定接到窗口和定时器上，只画不判。
- 窗口 → 控制逻辑：各 mixin 里 `_do_send` 这类方法只剩一行 `ChatControl.do_send(control_of(self), …)`。

控制逻辑内部互相调用时绕回窗口上的同名方法（`do_send` → `window._do_send`，见 `WindowControl`）：
窗口方法仍是唯一入口，顶栏 / 侧栏调的、测试换掉的，和控制逻辑自己调的是同一个。
"""
import functools
import inspect
from contextlib import contextmanager

from ..control import ChatControl, ControlUI
from ..control.leaving import Act
from ..control.ui_port import MessagesUI
from ..loop import Timer
from . import desktop

# ui_port.EVENTS → SignalBridge 上的信号（窗口构造时已把信号接到对应的槽）
SIGNALS = {
    "message": "append_signal",
    "thinking": "update_thinking",
    "thinking_removed": "remove_thinking",
    "retry": "show_retry",
    "token_usage": "token_usage",
    "sessions_changed": "sessions_refresh",
    "sessions_found": "session_search_done",
    "note": "note",
    "plan": "show_plan",
    "run_result": "run_result",
    "finished": "finished",
    "remote_input": "remote_submit",
    "card_command": "confirm_request",
    "card_edit": "edit_confirm_request",
    "card_ask": "ask_user_request",
    "card_plan": "plan_request",
    "card_hooks_trust": "hooks_trust_request",
    "card_decided": "dismiss_confirm",
}

# 窗口上不带下划线的那几个：agent 线程和遥控用的公开入口
_PUBLIC = {"show_message", "show_plan", "show_retry", "show_token_usage", "remove_thinking_indicator",
           "update_thinking_indicator", "deliver_run_result", "submit_from_remote", "create_session_for_kind",
           "switch_workspace"}


def window_name(name: str) -> str:
    """控制逻辑的方法名 → 窗口上的方法名。"""
    return name if name in _PUBLIC else "_" + name


class WindowMessages(MessagesUI):
    def __init__(self, window):
        self._w = window

    def append(self, text, tag):
        self._w._append_html(text, tag)

    def append_user_text(self, text):
        self._w._append_user_text(text)

    def append_user_command(self, label, text):
        self._w.chat_area.append_user_command(label, text)

    def append_user_images(self, images):
        self._w._insert_images_in_chat(images)

    def append_history_image(self, data):
        self._w.chat_area.add_image(data, max_w=480)      # 和实时发送时一样宽

    def add_user_actions(self, index):
        self._w.chat_area.add_user_actions(index)

    def render_markdown(self, text):
        self._w._render_markdown(text)

    def append_history_reply(self, text, copyable):
        w = self._w
        w._msg_buffers[str(len(w._msg_buffers))] = text
        w.chat_area.finalize_markdown(w._md_to_html(text))
        if copyable:
            w.chat_area.add_message_actions(on_copy=lambda: _copy_and_say(w, text))
        else:
            # 复制按钮挂上去马上就会被后面的工具卡拿掉（_drop_dangling_actions），不建
            w.chat_area.retire_message_actions()

    def plan_step(self, items):
        self._w.chat_area.on_plan(items)

    def clear(self):
        self._w.chat_area.clear()

    @contextmanager
    def replaying(self):
        from .markdown_render import cached_paths
        area = self._w.chat_area
        area.replaying = True
        try:
            with area.batch(), cached_paths():
                yield
        finally:
            area.replaying = False

    def collapse_answered(self):
        self._w.chat_area.collapse_answered()

    def show_empty_state(self):
        self._w._show_empty_state()

    def hide_empty_state(self):
        self._w._clear_empty_state()

    def scroll_to_bottom(self):
        self._w._scroll_to_bottom()

    def run_stopped(self):
        w = self._w
        w._ai_reply_start = None
        # 「等待响应 N 秒」和工具卡的「运行中 N 秒」自己走秒，原本要等 worker 收到下一个
        # chunk / 工具返回才清；停了就不再等了
        if hasattr(w, "chat_area"):
            w.chat_area.remove_waiting()
            w.chat_area.stop_tool_clock()

    def run_ended(self):
        w = self._w
        w._ai_reply_start = None
        if getattr(w, "_browser_expanded", False):
            # 浏览器放大着，对话区看不见：面板顶上说一声（等确认的那条优先，8 秒后自己收起）
            w.file_panel.show_banner("done", "灵犀回复完了")
        if hasattr(w, "chat_area"):
            w.chat_area.end_run()   # 回复上方的用时定格，开着的思考 / 工具卡收尾


def _copy_and_say(window, text):
    desktop.clipboard.setText(text)
    window._show_toast("已复制")


class WindowUI(ControlUI):
    def __init__(self, window):
        self._w = window
        self.messages = WindowMessages(window)

    # ── 时间和线程 ──

    def later(self, ms, fn):
        Timer.singleShot(ms, self._w, fn)        # 带上窗口：窗口没了就不叫了

    def post(self, event, *args):
        getattr(self._w.bridge, SIGNALS[event]).emit(*args)

    @property
    def agent_ui(self):
        return self._w

    # ── 提示、按钮、列表 ──

    def toast(self, text, *ms):
        self._w._show_toast(text, *ms)

    def set_send_button(self, state):
        self._w._update_btn_state(state)

    def refresh_sessions(self):
        self._w._refresh_session_list()

    def refresh_undo_button(self):
        self._w._style_undo_btn()

    def refresh_role(self):
        self._w._restore_role_card_ui()

    def sync_header(self):
        self._w._sync_header_from_session()

    def refresh_project(self):
        self._w._refresh_project_indicator()

    def refresh_usage(self):
        self._w._refresh_token_label_from_session()

    def reset_view(self):
        self._w._reset_render_state()

    # ── 侧栏 ──

    def sync_workspace(self):
        self._w._sync_rag_sidebar_from_session()

    def refresh_kb(self):
        self._w._refresh_kb_status()

    def clear_search_box(self):
        self._w._clear_search_box()

    def ask_export_file(self, name):
        from . import desktop
        return desktop.FileDialog.getSaveFileName(self._w, "导出会话", f"{name}.html", "网页 (*.html);;Markdown (*.md)")[0]

    def ask_session_title(self, old):
        from . import dialogs
        text, ok = dialogs.get_text(self._w, "重命名会话", "会话标题", old)
        return text if ok else None

    def confirm_delete_session(self, name):
        from . import dialogs
        return dialogs.confirm_danger(
            self._w, "删除会话？", f"确认删除「{name}」？", "删除", glyph="trash",
            informative="聊天记录和它截过的图会一起删除，删了找不回来；它改过的文件留着，但不能再一键撤销。")

    def confirm_remove_project(self, name, path):
        return self._w._confirm_remove_project(name, path)

    def notify_finished(self, sess):
        # 你不在灵犀前面：右下角说一声（窗口在最前时不弹，见 desktop_notify）
        from .desktop_notify import last_reply_text
        self._w._desktop_notify(sess, "done", last_reply_text(sess))

    def notify_schedule(self, sess, ok, text):
        if self._w._app_in_front():
            self._w._show_toast(text, 5000)
        else:
            self._w._desktop_notify(sess, "schedule" if ok else "schedule_bad", text)

    def notify_missed(self, names):
        self._w._desktop_notify(None, "schedule_missed", "、".join(names))

    def can_ask(self):
        w, desk = self._w, self._w.web_popups.desk
        return w.presence.shown and desk.top is None and not desk.away and not desk.closed and not control_of(w).cards.open

    def ask_missed(self, rows):
        # 弹得突然，用户可能正在打字：回车不算补跑（补跑要花钱）
        return self._w.web_popups.ask_leaving({
            "title": "有定时任务错过了", "text": "那时候灵犀没开着，或者电脑睡着了。现在补跑吗？", "bullets": rows, "tone": "info", "glyph": "question",
            "default": "no", "escape": "no", "actions": [Act("no", "不用了", "secondary"), Act("yes", "现在补跑", "primary")]})

    def schedules_changed(self):
        self._w.web_popups.settings.relist("schedules")

    def sync_mode(self):
        self._w._refresh_mode_btn()

    # ── 等用户点的卡 ──

    def show_card(self, card):
        self._w._show_card(card)

    def hide_card(self, card):
        self._w._hide_card(card)

    def notify_waiting(self, sess, kind, detail):
        self._w._desktop_notify(sess, kind, detail)

    def bring_to_front(self):
        self._w.activateWindow()

    def release_cards(self, sess):
        cards = control_of(self._w).cards
        cards.release_all()
        cards.release_docked(sess)      # 刚切过来、停靠的卡还没来得及弹时也要放掉

    # ── 输入框 ──

    @property
    def has_input(self):
        return self._w._has_input

    def compose_text(self):
        return self._w._compose_input()

    def pending_images(self):
        return self._w._pending_images[:]

    def clear_command(self):
        w = self._w
        w.entry.clear()
        w._has_input = False
        w._sync_send_btn()

    def clear_input(self):
        w = self._w
        w.entry.clear()
        w._clear_quotes()
        w._pending_images.clear()
        w._refresh_image_preview()
        w._has_input = False
        w._sync_send_btn()        # 清图片不会触发输入框的变化信号，按钮要自己重画

    def discard_sent(self, clear_text, images):
        w = self._w
        if clear_text:
            w.entry.clear()
            w._clear_quotes()
        for img in images:
            try:
                w._pending_images.remove(img)
            except ValueError:
                pass
        w._refresh_image_preview()
        w._check_input_state()

    def is_compacting(self, sess):
        return sess in getattr(self._w, "_compacting", ())

    def run_builtin(self, name, args):
        return self._w._run_builtin(name, args)

    # ── 任务面板、排队面板 ──

    def render_plan(self, items):
        return bool(self._w._render_plan_panel(items))

    def open_task_panel(self, titles):
        self._w._open_task_panel_for_new_plan(titles)

    def refresh_task_panel(self):
        if hasattr(self._w, "plan_panel"):
            self._w._render_plan_panel()

    def show_queue(self, queue):
        if hasattr(self._w, "queue_panel"):
            self._w.queue_panel.render_queue(queue)


    # ── 结果卡和它引出的对话框 ──

    @property
    def shown_result_run_id(self):
        return self._w._rendered_result_run_id

    @shown_result_run_id.setter
    def shown_result_run_id(self, run_id):
        self._w._rendered_result_run_id = run_id

    def show_result_card(self, view):
        w = self._w
        card = w.chat_area.result_card_class(view)
        card.view_diff_requested.connect(w._on_result_view_diff)
        card.view_output_requested.connect(w._on_result_view_output)
        card.continue_requested.connect(
            lambda v, c=card: w._on_result_continue(v, card=c))
        card.open_file_requested.connect(
            lambda v, path: w._open_file_in_panel(path, work_dir=v.get("work_dir")))
        w.chat_area.add_result_card(card)

    def open_file(self, path, work_dir):
        self._w._open_file_in_panel(path, work_dir=work_dir)

    def files_opened(self):
        self._w._settle_file_panel()

    def show_text(self, title, text):
        self._w._show_text_dialog(title, text)

    def warn(self, title, text, detail="", detail_label=""):
        from . import dialogs
        dialogs.warning(self._w, title, text, **({"detail": detail, "detail_label": detail_label} if detail else {}))

    def fail(self, title, text, detail=""):
        from . import dialogs
        dialogs.critical(self._w, title, text, detail=detail)

    def choose(self, title, text, actions, bullets):
        from . import dialogs
        return dialogs.choose(self._w, title, text, actions, bullets=bullets)

    def pick_directory(self, title):
        return desktop.FileDialog.getExistingDirectory(self._w, title, "")

    def confirm_relocate(self, why, path):
        from . import dialogs
        return dialogs.question(
            self._w, "无法确认是同一个项目", f"{why}。仍要把这个会话改到下面的目录吗？",
            dialogs.Yes | dialogs.No, dialogs.No,
            labels={dialogs.Yes: "仍要改到这里", dialogs.No: "取消"},
            tone="warning", glyph="warning", detail=path, detail_label="新位置",
            footnote="继续后会重新核对现场，并要求补跑测试、查看改动。",
        ) == dialogs.Yes

    def copy_text(self, text):
        desktop.clipboard.setText(text)


class WindowControl(ChatControl):
    """给窗口用的控制对象：对外的方法都绕回窗口上的同名方法（窗口方法再进到 ChatControl 的实现）。"""

    def __init__(self, window):
        super().__init__(WindowUI(window))
        self._window = window

    @property
    def wait_ms(self):
        return self._window._RESUME_WAIT_MS

    @property
    def wait_limit(self):
        return self._window._RESUME_WAIT_LIMIT


def _through_window(name, impl):
    @functools.wraps(impl)
    def call(self, *args, **kwargs):
        return getattr(self._window, window_name(name))(*args, **kwargs)
    return call


for _name, _impl in inspect.getmembers(ChatControl, inspect.isfunction):
    if not _name.startswith("_"):
        setattr(WindowControl, _name, _through_window(_name, _impl))


def control_of(window) -> ChatControl:
    """这个窗口的控制对象，第一次用到时建。窗口方法里要写 `ChatControl.xxx(control_of(self), …)`：
    直接 `control_of(self).xxx()` 会绕回窗口自己、没完没了。"""
    control = vars(window).get("_chat_control")
    if control is None:
        # setdefault：worker 线程和界面线程碰巧同时第一次用到，也只留一个
        control = vars(window).setdefault("_chat_control", WindowControl(window))
    return control
