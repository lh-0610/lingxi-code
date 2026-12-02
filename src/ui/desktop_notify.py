"""桌面通知（设计稿「桌面通知 · 灵犀在后台时提醒你」）：灵犀窗口不在最前时，回复完了、等你确认、
等你选，右下角弹 Windows 通知、任务栏图标闪。

- 用托盘图标自带的通知（QSystemTrayIcon.showMessage，Windows 10 / 11 上就是右下角的系统通知，
  也进通知中心）；任务栏闪用 QApplication.alert，闪到你切回灵犀为止。
- 窗口在最前（你正看着）不弹也不闪；看的是别的对话也不弹，侧栏照旧标「待确认 / 完成」。
- 同一个对话同一件事，你切回灵犀之前只弹一次。
- 默认不带内容（通知中心、锁屏上别人也看得到），设置 → 高级 →「窗口」可以打开。
- 点通知：窗口到最前、切到发通知的那个对话。
"""
from PySide6.QtCore import Qt

from .. import config

_TITLES = {"confirm": "灵犀在等你确认", "ask": "灵犀想问你", "done": "回复完了"}
_GENERIC = {"confirm": "点这里回到灵犀处理", "ask": "点这里回到灵犀选一下", "done": "点这里回到灵犀看看"}
_DETAIL_CHARS = 120


def _one_line(text, limit=_DETAIL_CHARS) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[:limit - 1] + "…"


def last_reply_text(sess) -> str:
    """这一轮最后一条回复的正文（回复完了的通知用）。"""
    from langchain_core.messages import AIMessage
    for msg in reversed(getattr(sess, "chat_history", None) or []):
        if isinstance(msg, AIMessage):
            content = msg.content
            if isinstance(content, list):
                content = "".join(p.get("text", "") for p in content
                                  if isinstance(p, dict) and p.get("type") == "text")
            if str(content or "").strip():
                return str(content)
    return ""


class DesktopNotifyMixin:
    """ChatUI 混入。`_init_desktop_notify` 在构造时调一次。"""

    def _init_desktop_notify(self):
        from PySide6.QtWidgets import QApplication
        self._notified = set()          # (会话, 哪件事)：切回灵犀之前同一件事只弹一次
        self._notify_target = None      # 最近一条通知是哪个对话的（点通知切过去）
        app = QApplication.instance()
        if app is not None:
            app.applicationStateChanged.connect(self._on_app_state_for_notify)

    def _on_app_state_for_notify(self, app_state):
        if app_state == Qt.ApplicationActive:
            self._notified.clear()      # 你回来了：之后的事再弹

    def _app_in_front(self) -> bool:
        from PySide6.QtWidgets import QApplication
        return (self.isVisible() and not self.isMinimized()
                and QApplication.applicationState() == Qt.ApplicationActive)

    def _desktop_notify(self, sess, kind: str, detail: str = "") -> bool:
        """kind：confirm（命令 / 改文件 / 浏览器等确认卡）/ ask（选择卡）/ done（一轮结束）。
        弹了返回 True。"""
        enabled = config.DESKTOP_NOTIFY_DONE if kind == "done" else config.DESKTOP_NOTIFY_CONFIRM
        if not enabled or self._app_in_front():
            return False
        notified = getattr(self, "_notified", None)
        if notified is None:
            return False
        key = (id(sess), kind)
        if key in notified:
            return False
        notified.add(key)
        self._notify_target = sess
        title = f"{_TITLES[kind]} · {_one_line(getattr(sess, 'current_session_title', None) or '新对话', 40)}"
        body = _one_line(detail) if config.DESKTOP_NOTIFY_CONTENT and str(detail or "").strip() else _GENERIC[kind]
        from PySide6.QtWidgets import QApplication, QSystemTrayIcon
        tray = getattr(self, "_tray", None)
        if tray is not None and tray.isVisible() and QSystemTrayIcon.supportsMessages():
            tray.showMessage(title, body, tray.icon(), 10000)
        QApplication.alert(self, 0)
        return True

    def _on_notify_clicked(self):
        """点了通知：窗口到最前，切到发通知的那个对话（它还在、不是当前对话时）。"""
        from ..floating import show_window
        from .. import session as _session
        show_window(self)
        target = getattr(self, "_notify_target", None)
        self._notify_target = None
        sid = getattr(target, "current_session_id", None)
        if target is None or target is _session.get_active() or not sid:
            return
        if _session.get(sid) is target or _session.get(getattr(target, "key", None)) is target:
            self._load_session(sid)
