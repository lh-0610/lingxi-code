"""对话的控制逻辑：能不能发、要不要排队、什么时候派发、结果归哪个会话。

界面实现 `ui_port.ControlUI`，建一个 `ChatControl(ui)`，再把用户的操作和 worker 推来的事件转给它。
规则只在这里写一份。说明见 docs/architecture/core.md
「控制逻辑」一节；这里的文件不许 import src.ui（scripts/test_chat_control.py 守着）。
"""
from collections import deque

from .admission import AdmissionControl
from .cards import CardDesk
from .panels import RightPanels
from .push import PushControl
from .queue_dispatch import QueueControl
from .replay import ReplayControl
from .results import ResultControl
from .schedule_runs import ScheduleControl
from .send import SendControl
from .sessions import SessionControl
from .sidebar_view import SidebarState
from .task_switch import TaskSwitchControl
from .ui_port import ControlUI
from .undo import UndoControl

__all__ = ["ChatControl", "ControlUI"]


class ChatControl(SendControl, AdmissionControl, QueueControl, ResultControl, TaskSwitchControl,
                  ReplayControl, PushControl, SessionControl, UndoControl, ScheduleControl):
    """一个窗口一个。各部分按文件分开写，互相用 self.xxx() 调用；状态都在这里初始化。"""

    def __init__(self, ui: ControlUI):
        self.ui = ui
        self.pending_runs = {}      # Session → PendingRunRequest（admission.py）
        self.resume_cards = {}      # Session → 点了「继续任务」的那张卡（results.py）
        self.queue_edit = None      # 正在编辑的排队消息：(会话, 条目 id, 编辑前是不是已经暂停)（queue_dispatch.py）
        self.sidebar = SidebarState()                       # 哪些组收着、露出几条、在搜什么（sidebar_view.py）
        self.last_ws_key = {"code": None, "rag": None}      # 两个工作区各自最近的会话，切回去时先找它（sessions.py）
        self.panels = RightPanels()                         # 右侧两块怎么摆：停靠、浮层、各多宽、放大浏览器（panels.py）
        self.schedule_queue, self.schedule_run = [], None   # 排着要跑的定时任务（编号）、正在跑的那个（schedule_runs.py）
        self.schedule_news, self.schedule_settle, self._watcher = deque(), set(), None       # 有新提交、新文件，该跑的那几个；看的那条线程
        self.schedules_tidy = self._asking_missed = False           # 上次没了结的理过了没有；正在问错过的要不要补跑
        self._told_set_aside = False
        self.schedule_unsaved = {}                                  # 没能写进文件的结果，下次看的时候再写
        self.cards = CardDesk(ui)   # 等用户点的卡：谁能放行、能不能记住、归哪个会话（cards.py）
