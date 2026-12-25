"""桌面通知说什么、什么时候说（设计稿「桌面通知 · 灵犀在后台时提醒你」）。
不管怎么弹：由 Electron 弹（electron/outside.js）。

- 窗口在最前（你正看着）不说；同一个对话同一件事，你切回灵犀之前只说一次。
- 默认不带内容（通知中心、锁屏上别人也看得到），设置里可以打开。
- 对话标题、回复内容是模型和用户写的：压成一行、截短，弹的那头一律当纯文字。
"""
from .. import config
from .. import session as _session

TITLES = {"confirm": "灵犀在等你确认", "ask": "灵犀想问你", "done": "回复完了", "schedule": "定时任务做完了", "schedule_bad": "定时任务要看一眼",
          "schedule_missed": "有定时任务错过了"}
GENERIC = {"confirm": "点这里回到灵犀处理", "ask": "点这里回到灵犀选一下", "done": "点这里回到灵犀看看", "schedule": "点这里看结果",
           "schedule_bad": "点这里看怎么回事", "schedule_missed": "点这里决定要不要补跑"}
DETAIL_CHARS = 120

# 第一次点 × 收进托盘时说一次：任务没停、怎么找回窗口、怎么真正退出
STILL_RUNNING = ("灵犀还在后台运行", "关掉窗口不会停止对话和命令。点托盘图标打开窗口，右键 → 退出才会真正关闭。")


def one_line(text, limit=DETAIL_CHARS) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[:limit - 1] + "…"


class Notices:
    """一个窗口一个。"""

    def __init__(self):
        self.told = set()           # (会话, 哪件事)：切回灵犀之前同一件事只说一次
        self.target = None          # 最近一条是哪个对话的（点通知切过去）

    def make(self, sess, kind: str, detail: str, in_front: bool) -> tuple[str, str] | None:
        """该说就返回 (标题, 正文)，不该说返回 None。
        kind：confirm（命令 / 改文件 / 浏览器等确认卡）/ ask（选择卡）/ done（一轮结束）/ schedule、schedule_bad、schedule_missed（定时任务，sess 可以是 None）。"""
        enabled = config.DESKTOP_NOTIFY_CONFIRM if kind in ("confirm", "ask") else config.DESKTOP_NOTIFY_DONE
        key = (id(sess) if sess is not None else detail, kind)
        if not enabled or in_front or key in self.told:
            return None
        self.told.add(key)
        self.target = sess
        title = TITLES[kind] if sess is None else f"{TITLES[kind]} · {one_line(getattr(sess, 'current_session_title', None) or '新对话', 40)}"
        return title, one_line(detail) if config.DESKTOP_NOTIFY_CONTENT and str(detail or "").strip() else GENERIC[kind]

    def came_back(self):
        """你回到灵犀了：之后的事再说。"""
        self.told.clear()

    def take_target(self) -> str:
        """点了通知该切到哪个会话：它还在、不是当前对话才返回编号，否则空串。只用一次。"""
        target, self.target = self.target, None
        sid = getattr(target, "current_session_id", None)
        if target is None or target is _session.get_active() or not sid:
            return ""
        return sid if _session.get(sid) is target or _session.get(getattr(target, "key", None)) is target else ""
