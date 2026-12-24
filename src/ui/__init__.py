"""src.ui package — UI 模块拆分后的入口。

`from src.ui import ChatUI` 与重构前保持一致；其余子模块（theme/widgets/
helpers/prefs/settings_dialog/chat_window）按职责拆开，单文件不再爆炸。

用到才加载：外壳的后台里没有 Qt，只用这个包里不碰 Qt 的那些模块。
"""
__all__ = ["ChatUI", "SettingsDialog"]


def __getattr__(name):
    if name == "ChatUI":
        from .chat_window import ChatUI
        return ChatUI
    if name == "SettingsDialog":
        from .settings_dialog import SettingsDialog
        return SettingsDialog
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
