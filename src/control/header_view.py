"""顶栏每个按钮此刻的样子（露不露、能不能点、按没按下、写什么字、悬停说明），全算成数据。

Qt 顶栏（ui/header.py）和网页顶栏（ui/web_header.py）画的是同一份。
"""
from collections import namedtuple

from .. import agent, state
from .. import file_history as _fh
from .. import session as _session
from ..paths import logger

# 一个按钮。text 为空只画图标；on：按下 / 开着；shown：露不露出来
Button = namedtuple("Button", "icon text tip on enabled shown", defaults=(False, True, True))

# 顶栏宽度（像素）到这以下就收一档：先把撤销 / 隔离的文字收起只留图标，再收角色名。
# 收完最窄一档约 350px——顶栏不再是最宽的那一项，任务面板停靠的下限仍是
# chat_window._TASK_PANEL_MIN_CHAT（592，留给对话正文与输入框）。
FULL_WIDTH = 560
COMPACT_WIDTH = 430


def level_for(width: int) -> int:
    """0 图标 + 文字；1 撤销 / 隔离只留图标；2 角色名也收起。"""
    return 0 if width >= FULL_WIDTH else 1 if width >= COMPACT_WIDTH else 2


def _coding() -> bool:
    """知识库工作区是纯只读检索问答：撤销、隔离、角色卡都不露。"""
    return getattr(_session.get_active(), "session_kind", "code") != "rag"


def undo() -> Button:
    """当前会话 + 当前实际工作区有可撤销记录时能点。

    只做便宜检查（记录存在、材料文件在）；完整的现场核对在点击后的 precheck / execute_undo 里做。"""
    sid = getattr(_session.get_active(), "current_session_id", None) or ""
    cand = None
    try:
        cand = _fh.latest_undoable(sid, _fh.session_workspace()) if sid else None
    except Exception as e:
        logger.warning(f"查询可撤销记录失败: {e}")
    tip = "还没有可撤销的 AI 改动"
    if cand is not None:
        name = (cand.get("path") or "").split("/")[-1].split("\\")[-1]
        tip = (f"撤销 AI 最近一次有完整记录的文件修改（恢复写前内容）\n上次：{cand.get('tool', '')} → {name}\n"
               "执行前会再次核对现场；文件在写入后又被改过时会拒绝")
    return Button("undo-2.svg", "撤销", tip, enabled=cand is not None, shown=_coding())


def isolation(level=0) -> Button:
    """按下 = 正在隔离区里干活。隔离 = git worktree，必须有项目。"""
    on = bool(getattr(_session.get_active(), "worktree", None))
    if on:
        tip = ("隔离模式已开启：AI 在独立 worktree 目录操作\n"
               "点击「恢复」：把隔离区改动应用回主项目 + 清理 worktree")
    else:
        tip = "隔离模式：AI 在独立 worktree 目录操作，不影响主项目\n需项目已启用版本控制"
    return Button("unlock.svg" if on else "lock.svg", "" if level else "恢复" if on else "隔离", tip, on=on,
                  shown=_coding() and bool(state.current_project))


def role(level=0) -> Button:
    """加载了角色卡就是按下的样子，字是角色名（太长截断）。"""
    loaded = agent.get_current_role_name()
    name = loaded or "默认助手"
    limit = 8 if level == 0 else 4
    short = name if len(name) <= limit else name[:limit] + "…"
    return Button("user.svg", "" if level == 2 else short, f"角色卡：{name}（点击加载或清除）", on=bool(loaded),
                  shown=_coding())


def theme(name) -> Button:
    """图标是"切过去会变成什么"——浅色下显示月亮。"""
    return Button("moon.svg", "", "切到深色") if name == "light" else Button("sun.svg", "", "切到浅色")


def browser(shown) -> Button:
    """按下 = 右侧面板显示着、当前是网页标签；再点收起。"""
    return Button("globe.svg", "", "收起浏览器（标签和网页都保留）" if shown else "浏览器：模型和你共用的侧栏页面", on=shown)


def task_panel(shown) -> Button:
    return Button("panel-right.svg", "", ("收起任务面板" if shown else "展开任务面板") + "：要求、计划、验证状态与证据", on=shown)


SIDEBAR = Button("panel-left.svg", "", "收起 / 展开侧栏")
SEARCH = Button("search.svg", "", "在对话中搜索（Ctrl+F）")


def describe(width, theme_name, browser_shown, task_panel_shown, undo_button=None) -> dict:
    """整条顶栏：按钮名 → Button，按从左到右的顺序。width 是顶栏自己的宽度（连同窗口按钮）。
    undo_button：先前算好的 undo()，它要翻磁盘，不必每次都算。"""
    level = level_for(width)
    u = undo_button or undo()
    return {"sidebar": SIDEBAR, "undo": u._replace(text="" if level else u.text, shown=_coding()), "isolation": isolation(level), "role": role(level),
            "search": SEARCH, "theme": theme(theme_name), "browser": browser(browser_shown),
            "task_panel": task_panel(task_panel_shown)}
