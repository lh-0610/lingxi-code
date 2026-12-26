"""外壳的窗口里哪块在哪：窗口多大、各块开着没有 → 网页要的那几个数（web_protocol.ShellOps.layout）。纯算术。

从左到右：侧栏｜对话区｜文件面板｜停靠着的任务面板；顶上一条顶栏横跨侧栏右边的全部，底下一行（项目、用量）只在对话区下面。
谁让位、各多宽的规矩在 panels.py，这里只摆。
"""
from dataclasses import dataclass

from .panels import RightPanels, Space

SIDE, TOP, FOOT = 260, 47, 31            # 侧栏多宽，顶栏（窗口按钮 46 + 一条线，见 header.css）、底下那行多高


@dataclass
class Window:
    """窗口多大、各块的开关。"""
    width: int
    height: int
    side: bool = True            # 侧栏展开着
    task: int = 0                # 任务面板多宽（它自己的宽度，浮层时可能要收一点）
    file_kept: bool = False      # 文件面板有标签，用户也没收起来


def place(panels: RightPanels, w: Window) -> dict:
    """返回 {"chat": 四条边离窗口多远, "shown": 对话区露没露着, "side": 侧栏多宽, "file": 文件面板或 None, "task": 任务面板或 None}，
    后两样就是网页要的（FilePlace 里 top 由文件面板自己填，TaskPlace）。

    放大浏览器时文件面板占满对话区那块（width 报 0，网页自己撑开），对话区藏着，位置照样算出来。顺手更新 panels.docked。"""
    side = SIDE if w.side else 0
    space = Space(w.width, side, w.task, False, w.file_kept)
    panels.dock(space)
    space.task_shown = panels.task_shown(space)
    docked = w.task if space.task_shown and panels.docked else 0
    wide = panels.file_width(space) if w.file_kept else None
    big = panels.expanded and w.file_kept
    file = {"right": docked, "width": 0 if big else wide} if big or wide is not None else None
    task = None
    if space.task_shown:
        over = not panels.docked
        task = {"width": panels.overlay_width(w.task, w.width - side) if over else w.task, "over": over}
    right = docked + (wide or 0)
    return {"chat": {"left": side, "top": TOP, "right": right, "bottom": FOOT}, "shown": not big, "side": side, "file": file, "task": task}
