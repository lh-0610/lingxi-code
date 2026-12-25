"""window_screenshot：看一个桌面窗口现在的样子（做桌面程序时核对界面）。

- **自己起的程序**（这个会话用 run_command(background=True) 起的，连同子进程）直接看：命令是用户同意过的。
- **别的窗口每次都问**（KIND_SCREEN，不能记住）：聊天、邮件、网银都在桌面上。卡上写哪个窗口、哪个程序、画面会交给模型。
  标题对不上、对上好几个时只说几个，不把标题列给模型——标题里就有聊天对象、文件名。
- 拍照不动窗口：不弄到前面、不还原最小化的（怎么拍在 win_windows.py）。
"""
import io
import sys

from langchain_core.tools import tool

from . import background as _bg
from . import session as _session
from . import state
from .paths import logger
from .tools_common import _no_ui_refusal
from .win_windows import WindowError

LONG_EDGE = 1800


@tool(parse_docstring=True)
def window_screenshot(title: str = "", question: str = "") -> str:
    """看一个桌面窗口现在的样子：核对自己写的桌面程序的界面。程序先用 run_command(background=True) 起来，窗口出来以后再看。网页用浏览器工具看。

    Args:
        title: 窗口标题里的字。留空就看这个会话起的程序的窗口；看别的程序的窗口每次都要用户同意。
        question: 交给图片识别模型时想让它侧重什么。
    """
    if sys.platform != "win32":
        return "看不了：只支持 Windows"
    try:
        window, asked = _pick(title.strip())
        from .win_windows import grab
        return _show(window, grab(window), question, asked)
    except WindowError as e:
        return f"看不了：{e}"
    except Exception as e:
        logger.warning("看窗口出错", exc_info=True)
        return f"看不了：{type(e).__name__}: {e}"


def _pick(title) -> tuple:
    """(哪个窗口, 问没问过用户)。"""
    from .win_windows import family, list_windows
    owner = _session.current_session().background_owner_id
    started = family([pid for snap in _bg.list_snapshots(owner_id=owner) if snap["running"] and (pid := snap.get("pid"))])
    found = [x for x in list_windows() if title.casefold() in x.title.casefold()]
    mine = [x for x in found if x.pid in started]
    if len(mine) > 1:
        same = [x for x in mine if x.title.casefold() == title.casefold()]
        if len(same) != 1:
            raise WindowError(f"这个会话起的程序有 {len(mine)} 个窗口，用 title 说是哪一个：" + "、".join(f"「{x.title}」" for x in mine[:10]))
        mine = same
    if mine:
        return mine[0], False
    if not title:
        raise WindowError("这个会话起的程序现在没有窗口（可能还没出来，过几秒再看；或者程序已经退出，用 read_background_output 看看）。要看别的窗口，给 title")
    if len(title) < 2:
        raise WindowError("title 写长一点")
    if getattr(_session.current_session(), "is_subagent", False):
        raise WindowError("子 Agent 只能看自己起的程序的窗口")
    if not found:
        raise WindowError(f"没有标题里带「{title}」的窗口（收在托盘里的看不到）")
    if len(found) > 1:
        same = [x for x in found if x.title.casefold() == title.casefold()]
        if len(same) != 1:
            raise WindowError(f"标题里带「{title}」的窗口有 {len(found)} 个，写长一点")
        found = same
    _ask(found[0])
    return found[0], True


def _ask(window) -> None:
    from .permission_modes import KIND_SCREEN
    from .win_windows import program_of
    ui = getattr(state, "ui_ref", None)
    if ui is None:
        if refusal := _no_ui_refusal("看桌面上的窗口"):
            raise WindowError(refusal)
        return
    try:
        allowed, said = ui.confirm_command(f"看一个桌面窗口的画面\n\n窗口：{window.title}\n程序：{program_of(window.pid) or '查不到'}\n\n窗口里现在显示的内容会整个交给模型。是否允许？", kind=KIND_SCREEN)
    except Exception as e:
        raise WindowError(f"用户确认对话框出错: {e}") from None
    if not allowed:
        raise WindowError("用户不允许看这个窗口。" + (f"用户补充说明：{said}" if said else ""))


def _show(window, image, question, asked):
    from .tools_image import show_picture
    note = "" if any(low != high for low, high in image.getextrema()) else "\n（画面是一整片同样的颜色：可能还没画出来，或者这个窗口不让截）"
    size = image.size
    image.thumbnail((LONG_EDGE, LONG_EDGE))
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return show_picture(buf.getvalue(), ".png", f"窗口「{window.title}」" + ("" if asked else "（这个会话起的）") + f" {size[0]}×{size[1]}", question, note)
