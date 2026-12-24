"""斜杠命令在窗口上的那一半：什么时候弹列表、按键归谁、执行内置命令、展开自定义命令发出去。
Qt 版的列表浮窗和「新建命令」对话框在 slash_menu.py；命令本身（读文件、展开 $ARGUMENTS、存 / 删）在 src/slash_commands.py。

ChatUI、ShellApp 的 mixin；方法里的 self 就是主窗口。
"""
import threading

from .. import slash_commands as sc
from ..loop import PLAIN
from . import dialogs

if not PLAIN:                # 摆浮窗、认按键的那几个要的；外壳里的窗口（shell/app.py）用同一个类，列表画在网页里
    from PySide6.QtCore import QPoint, Qt

MENU_WIDTH = 460
MAX_ROWS = 9               # 列表最多列这么多条，再多让你接着打字筛
NEW = "new"                # 「新建命令…」那一行


class SlashCommandsMixin:
    """ChatUI 混入：输入框开头打 / 弹列表、执行内置命令、展开自定义命令。"""

    # ── 浮窗 ──

    def _build_slash_menu(self):
        from .slash_menu import SlashMenu
        self._slash_menu = SlashMenu(self)
        self._slash_menu.activated.connect(self._slash_activate)
        self._slash_menu.hide()
        self._init_slash_commands()
        self._style_slash_menu()

    def _init_slash_commands(self):
        self._compacting = set()            # 正在 /compact 的会话
        self.bridge.slash_compact_done.connect(self._on_compact_done)

    def _style_slash_menu(self):
        if not hasattr(self, "_slash_menu"):
            return
        t = self._t
        self._slash_menu.apply_palette({
            "bg": t("mv_card_bg"), "border": t("mv_chip_border"), "hover": t("mv_header_bg"),
            "sel": t("mv_indigo_soft"), "text": t("mv_text"), "dim": t("mv_text_sec"),
            "muted": t("text_muted") if self.theme == "dark" else t("mv_text_sec"),
            "accent": t("mv_indigo"), "line": t("mv_card_border"),
            "proj_text": t("badge_done_text"), "proj_bg": t("badge_done_bg"),
            "proj_border": t("badge_done_border"),
        })

    def _slash_prefix(self):
        """光标还在开头那个 /名字 里时返回已经打的名字（可能是空串），否则 None。"""
        text = self.entry.toPlainText()
        pos = self.entry.textCursor().position()
        if not text.startswith("/") or pos < 1:
            return None
        typed = text[1:pos]
        if any(ch.isspace() for ch in typed) or "/" in typed:
            return None
        return typed

    def _check_slash_command(self):
        if not hasattr(self, "_slash_menu"):
            return
        prefix = self._slash_prefix()
        if prefix is None:
            self._slash_menu.hide()
            return
        self._slash_menu.set_items(prefix, sc.matching(prefix))
        self._slash_menu.show()
        self._position_slash_menu()
        # 输入框高度跟着字数变、窗口刚出来时布局还没定：下一轮事件里再对齐一次
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0, self, self._reposition_slash_menu)

    def _reposition_slash_menu(self):
        if getattr(self, "_slash_menu", None) is not None and self._slash_menu.isVisible():
            self._position_slash_menu()

    def _position_slash_menu(self):
        menu = self._slash_menu
        frame = getattr(self, "input_container", self.entry)
        width = min(MENU_WIDTH, frame.width())
        menu.setFixedWidth(width)
        # 刚换完行、还没排过版：先让布局算一遍，它会把浮窗定成内容要的高度（变多变少都跟着），
        # 下面才能按真实高度贴着输入框上沿放
        menu.layout().activate()
        top_left = frame.mapTo(self, QPoint(0, 0))
        y = top_left.y() - menu.height() - 6
        menu.move(top_left.x(), max(0, y))
        menu.raise_()

    def _handle_slash_keys(self, event) -> bool:
        """输入框按键：列表开着时 ↑ ↓ / Tab / Enter / Esc 归列表。处理掉返回 True。"""
        menu = getattr(self, "_slash_menu", None)
        if menu is None or not menu.isVisible():
            return False
        key = event.key()
        if key == Qt.Key_Up:
            menu.move_sel(-1)
            return True
        if key == Qt.Key_Down:
            menu.move_sel(1)
            return True
        if key == Qt.Key_Escape:
            menu.hide()
            return True
        if key == Qt.Key_Tab:
            cur = menu.current()
            if isinstance(cur, sc.Command):
                self._set_entry_text(f"/{cur.name} ")
            return True
        if key in (Qt.Key_Return, Qt.Key_Enter) and not event.modifiers() & Qt.ShiftModifier:
            self._slash_activate(menu.current())
            return True
        return False

    def _set_entry_text(self, text):
        self.entry.setPlainText(text)
        if self.web_composer is not None:
            return                          # 网页里光标本来就跟到最后
        from PySide6.QtGui import QTextCursor
        cur = self.entry.textCursor()
        cur.movePosition(QTextCursor.End)
        self.entry.setTextCursor(cur)

    def _slash_activate(self, payload):
        """列表里选了一项：内置命令直接执行；要参数的自定义命令补成「/名字 」等你接着打；
        其余发出去。没匹配上（None）照原样发。"""
        if self.web_composer is None:
            self._slash_menu.hide()
        if payload == NEW:
            self._new_slash_command(self._slash_menu.prefix)
            return
        if isinstance(payload, sc.Command):
            if payload.source != sc.SOURCE_BUILTIN and sc.ARGS_TOKEN in payload.body:
                self._set_entry_text(f"/{payload.name} ")
                return
            self._set_entry_text(f"/{payload.name}")
        self._send_message()

    def _new_slash_command(self, prefix):
        """列表最后一行「新建命令…」：已经打的那几个字能当名字就先填上。"""
        self._open_command_dialog(name=prefix if not sc.validate_name(prefix) else "")

    def _resolve_slash_input(self, text: str):
        return sc.resolve(text)

    # ── 内置命令 ──

    def _run_builtin(self, name: str, args: str = "") -> bool:
        """执行内置命令。执行了返回 True（输入框清掉）；没执行（比如正在干活不能压）返回 False。"""
        from .. import session as _session
        from .. import permission_modes as _pm
        sess = _session.get_active()
        if name == "compact":
            return self._compact_now(sess)
        if name == "clear":
            self._new_chat()
            return True
        if name == "plan":
            self._choose_mode(_pm.PLAN)
            return True
        if name == "act":
            self._choose_mode(_pm.normalize(getattr(sess, "permission_mode", _pm.DEFAULT)))
            return True
        if name == "help":
            self._clear_empty_state()
            self.chat_area.notice(sc.help_text())
            self._scroll_to_bottom()
            return True
        return False

    def _compact_now(self, sess) -> bool:
        from ..streaming import HISTORY_KEEP_RECENT
        if getattr(sess, "is_generating", False):
            self._show_toast("灵犀正在干活，这一轮做完再 /compact", 2500)
            return False
        if sess in self._compacting:
            self._show_toast("正在压缩上下文，稍等一下", 2000)
            return False
        history = list(sess.chat_history)
        if len(history) - HISTORY_KEEP_RECENT <= 1:
            self._show_toast("对话还很短，没什么可压的", 2500)
            return True
        self._compacting.add(sess)
        self._show_toast("正在压缩上下文…", 2500)
        from .. import paths as _paths
        from .. import session as _session
        root = _paths.get_data_dir()

        def work():
            _paths.set_data_dir(root)
            _session.bind_thread(sess)
            try:
                from ..streaming import compact_now
                result = compact_now(history)
            except Exception as e:          # noqa: BLE001  结果交回主线程如实说
                result = e
            finally:
                _session.unbind_thread()
                _paths.set_data_dir(None)
            self.bridge.slash_compact_done.emit(sess, result)

        threading.Thread(target=work, daemon=True).start()
        return True

    def _on_compact_done(self, sess, result):
        self._compacting.discard(sess)
        from .. import session as _session
        stopped = getattr(sess, "hook_stop", None)
        if stopped and not getattr(sess, "is_generating", False):
            # 压缩上下文前的钩子 {"continue": false}：这次 /compact 取消了
            sess.hook_stop = None
            from .. import hooks as _hooks
            self._show_toast(f"压缩取消了：{_hooks.stop_text(stopped)}", 4000)
            return
        if isinstance(result, Exception) or not result or not result[0]:
            self._show_toast("压缩没成功（模型没返回摘要），对话没动", 3500)
            return
        dropped, before, after = result
        if sess is _session.get_active():
            self.chat_area.notice(
                f"已压缩：前 {dropped} 条 → 摘要（约 {before / 1000:.1f}k → {after / 1000:.1f}k token）。"
                "之后发给模型的是摘要加后面的对话，界面上的记录不变。")
            self._scroll_to_bottom()
        else:
            self._show_toast("后台那个对话的上下文压缩好了", 2500)

    # ── 新建 / 存成命令 ──

    def _open_command_dialog(self, **kwargs) -> str:
        from .. import session as _session
        kwargs["project"] = _session.current_project() or None
        if dialogs.page is not None:
            name = dialogs.page.settings.edit_command(**kwargs)
        else:
            from . import slash_menu
            name = slash_menu.open_command_dialog(self, **kwargs)
        if name:
            self._show_toast(f"已存成 /{name}，打 / 就能用", 2500)
        return name

    def _on_user_save_command(self, index):
        """消息气泡上「存成命令」：内容填好（这条消息原文），起个名字就行。"""
        msg = self._human_at(index)
        if msg is None:
            return
        self._open_command_dialog(body=self._user_message_text(msg))
