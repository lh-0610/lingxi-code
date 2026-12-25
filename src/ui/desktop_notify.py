"""桌面通知（设计稿「桌面通知 · 灵犀在后台时提醒你」）：灵犀窗口不在最前时，回复完了、等你确认、
等你选，右下角弹 Windows 通知、任务栏图标闪。说什么、什么时候说在 control/notices.py，弹和闪由外壳做（shell/app.py 的 `_say_outside`）。

- 窗口在最前（你正看着）不弹也不闪；看的是别的对话也不弹，侧栏照旧标「待确认 / 完成」。
- 点通知：窗口到最前、切到发通知的那个对话。
"""
from ..control.notices import DETAIL_CHARS as _DETAIL_CHARS  # noqa: F401  测试照旧从这里取
from ..control.notices import Notices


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
    """窗口（shell/app.py 的 ShellApp）的 mixin。`_init_desktop_notify` 在构造时调一次。"""

    def _init_desktop_notify(self):
        self._notices = Notices()
        self._notified = self._notices.told


    def _desktop_notify(self, sess, kind: str, detail: str = "") -> bool:
        """kind：confirm（命令 / 改文件 / 浏览器等确认卡）/ ask（选择卡）/ done（一轮结束）。
        弹了返回 True。"""
        notices = getattr(self, "_notices", None)
        said = notices.make(sess, kind, detail, self._app_in_front()) if notices is not None else None
        if said is None:
            return False
        self._say_outside(*said)
        return True

    def _on_notify_clicked(self):
        """点了通知：窗口到最前，切到发通知的那个对话（它还在、不是当前对话时）。"""
        self._come_forward()
        sid = self._notices.take_target()
        if sid:
            self._load_session(sid)

