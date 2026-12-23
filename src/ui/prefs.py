"""界面偏好：实现在 src/prefs.py（不碰 Qt，控制逻辑也要用），这里留着界面各处的旧入口。"""
from ..prefs import _load_ui_prefs, _save_ui_prefs, inherited_permission_mode

__all__ = ["_load_ui_prefs", "_save_ui_prefs", "inherited_permission_mode"]
