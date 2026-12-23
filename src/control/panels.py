"""对话区右边两块面板怎么摆：停靠还是浮层、谁先让位、各多宽、拖到哪算到头。控件多宽、露没露着由窗口量了给。

从左到右是文件面板（文件、浏览器、后台任务、调试都是它的标签页）和任务面板。规矩：对话区至少留 MIN_CHAT 宽。
挤不下时先让任务面板变成盖在对话区上的浮层，再挤不下才把文件面板藏起来——标签都留着，窗口宽回来就回来。
"""
from dataclasses import dataclass

from ..prefs import _load_ui_prefs, _save_ui_prefs

MIN_CHAT = 592                                      # 顶栏最窄一档约 590，再窄按钮会叠在一起
TASK_MIN, TASK_DEFAULT, TASK_MAX = 300, 360, 560
FILE_MIN, FILE_DEFAULT, FILE_MAX = 320, 460, 680
UNCOVERED = 120                                     # 浮层再宽，左边也露出这么多


@dataclass
class Space:
    """窗口此刻的样子（逻辑像素）。"""
    window: int
    side: int                    # 侧栏占多宽，收着是 0
    task: int                    # 任务面板多宽
    task_shown: bool             # 它露着
    file_kept: bool              # 文件面板有标签，用户也没把它收起来


def _saved(prefs, key, default, low, high):
    try:
        return max(low, min(high, int(prefs.get(key, default))))
    except (TypeError, ValueError):
        return default


def _remember(key, value):
    prefs = _load_ui_prefs()
    prefs[key] = value
    _save_ui_prefs(prefs)


def dragged(start_width, start_x, x, low, high) -> int:
    """按住左边缘从 start_x 拖到 x 该多宽：往左拖变宽。"""
    return max(low, min(max(low, high), int(start_width + (start_x - x))))


class RightPanels:
    def __init__(self):
        self.task_open = True          # 用户的开关，记在偏好里
        self.overlay_open = False      # 窗口放不下时点按钮打开的浮层：只这一次，不改偏好
        # 来了一份新计划（步骤标题变了）临时打开，也不改偏好。同一份计划往下推进不再弹；用户亲手关掉就作废，
        # 直到下一份新计划
        self.plan_open = False
        self.plan_titles = ()          # 上一份画过的计划的步骤标题
        self.docked = True             # 任务面板停靠着（否则是浮层）
        self.file_wanted = FILE_DEFAULT    # 用户拖过的宽度；窗口窄时实际会更窄
        self.expanded = False          # 放大浏览器：对话区让出来。不记住，换对话就还原

    def load(self) -> int:
        """按上次记住的来，返回任务面板多宽。"""
        prefs = _load_ui_prefs()
        self.task_open = not prefs.get("task_panel_collapsed", False)
        self.file_wanted = _saved(prefs, "file_panel_width", FILE_DEFAULT, FILE_MIN, FILE_MAX)
        return _saved(prefs, "task_panel_width", TASK_DEFAULT, TASK_MIN, TASK_MAX)

    # ── 任务面板 ──

    def narrow(self, s: Space) -> bool:
        """停靠进来的话对话区就不够宽了：只能当浮层。文件面板开着标签时先给它留出最窄一档——用户正看着文件。"""
        return s.window - s.side - s.task - (FILE_MIN if s.file_kept else 0) < MIN_CHAT

    def wanted(self) -> bool:
        return self.task_open or self.plan_open

    def task_shown(self, s: Space) -> bool:
        return self.overlay_open if self.narrow(s) else self.wanted()

    def dock(self, s: Space) -> bool:
        """该停靠还是当浮层。回到停靠时，临时打开的浮层作废，按用户的开关来。返回变了没有。"""
        docked = not self.narrow(s)
        if docked == self.docked:
            return False
        self.docked = docked
        if docked:
            self.overlay_open = False
        return True

    def toggle_task(self, s: Space):
        """顶栏的开关：放得下时记住选择，放不下时只开关这一次的浮层。"""
        if self.narrow(s):
            self.overlay_open = not self.overlay_open
        elif self.wanted():
            self.plan_open = False
            if self.task_open:
                self.task_open = False
                _remember("task_panel_collapsed", True)
        else:
            self.task_open = True
            _remember("task_panel_collapsed", False)

    def close_overlay(self) -> bool:
        """收起浮层（Esc、跳去看某一步、开了个文件）。本来就没有浮层返回 False。"""
        if self.docked or not self.overlay_open:
            return False
        self.overlay_open = False
        return True

    def saw_plan(self, plan) -> bool:
        """画了这份计划。步骤标题和上次画的不一样就返回 True；是不是「收到新计划」由来路定，见 new_plan。"""
        titles = tuple((it or {}).get("text", "") for it in plan)
        changed, self.plan_titles = titles != self.plan_titles, titles
        return changed

    def new_plan(self, titles, s: Space) -> bool:
        """收到一份步骤标题变了的计划：该不该临时打开收着的面板。只能当浮层时不弹，那会盖住对话。"""
        self.plan_open = False         # 之前「手动关掉」的作废
        if not titles or self.narrow(s) or self.task_open:
            return False
        self.plan_open = True
        return True

    def task_max(self, s: Space) -> int:
        """最多拖到多宽：停靠时不能把对话区挤到放不下顶栏，浮层只要不超出窗口。"""
        if self.docked:
            return s.window - s.side - (FILE_MIN if s.file_kept else 0) - MIN_CHAT
        return s.window - UNCOVERED

    @staticmethod
    def overlay_width(width, host) -> int:
        """浮层多宽。host：它盖着的那一行（对话区和文件面板）多宽。"""
        return min(width, max(TASK_MIN, host - UNCOVERED))

    @staticmethod
    def task_dragged(width):
        _remember("task_panel_width", int(width))

    # ── 文件面板 ──

    def file_room(self, s: Space) -> int:
        """最多能占多宽：去掉侧栏、停靠着的任务面板，再给对话区留够。浮层盖在上面，不占地方。"""
        return s.window - s.side - (s.task if s.task_shown and self.docked else 0) - MIN_CHAT

    def file_max(self, s: Space) -> int:
        return max(FILE_MIN, self.file_room(s))

    def file_width(self, s: Space):
        """该多宽；None：放不下，先藏起来。"""
        room = self.file_room(s)
        return None if room < FILE_MIN else max(FILE_MIN, min(self.file_wanted, room))

    def file_dragged(self, width):
        self.file_wanted = max(FILE_MIN, min(FILE_MAX, int(width)))
        _remember("file_panel_width", self.file_wanted)
