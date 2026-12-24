"""主题弹窗：跟随主题明暗的窗内卡片，取代原生 QMessageBox / QInputDialog。

设计稿是画布「灵犀弹窗设计」：无边框窗，背后一层变暗的遮罩，中间一张宽 440、圆角 14 的卡片。
颜色全部来自 theme 的 ``dlg_*`` token（打开弹窗那一刻按当前主题取），图标底色表示类型：
普通靛蓝、完成绿、警告琥珀、错误 / 危险红。路径和报错放在灰色等宽框里，带「复制」。

六种用法，对外 API 尽量对齐 QMessageBox / QInputDialog，调用处可以机械替换：

- ``question``：确认（返回 ``Yes`` / ``No`` 等标准按钮值；``danger=True`` 变危险样式）
- ``success``：完成提示，可附动作按钮
- ``critical``：报错，``detail`` 放进可复制的等宽框
- ``information`` / ``warning``：普通提示
- ``choose``：多个出口（返回所选动作的 key，Esc / 关闭返回 None）
- ``get_text``：输入（返回 ``(文本, 是否确定)``，同 QInputDialog.getText）
- ``confirm_danger``：危险操作（返回 bool）

键盘：Esc 等于取消（关闭按钮同）；Enter 触发默认按钮——普通对话框默认是主按钮（调用方
给了 ``default`` 就按它），焦点停在别的按钮上时 Enter 按那个按钮；**危险对话框默认聚焦
「取消」，Enter 永远等于取消**，危险按钮只能用鼠标点或 Tab 过去按空格。

弹窗的控件（ThemedDialog、CardDialog……）在 dialog_cards.py，照旧从这里取，用到才加载；这个文件自己不碰 Qt。

所有弹窗都是模态的 ``exec()``，必须在主线程调用（跨线程照旧走 Signal，见 CLAUDE.md）。
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import IntFlag


class StandardButton(IntFlag):
    """与 QMessageBox.StandardButton 数值一致，方便对照迁移。"""
    NoButton = 0x0
    Ok = 0x400
    Yes = 0x4000
    No = 0x10000
    Close = 0x200000
    Cancel = 0x400000


NoButton = StandardButton.NoButton
Ok = StandardButton.Ok
Yes = StandardButton.Yes
No = StandardButton.No
Close = StandardButton.Close
Cancel = StandardButton.Cancel

# 按钮角色：primary 实心靛蓝 / danger 实心红 / secondary 描边 / text 只有字（多出口里的「关闭」）
PRIMARY, SECONDARY, DANGER, TEXT = "primary", "secondary", "danger", "text"
# 图标底色（类型）
TONES = ("info", "success", "warning", "error")

_STD_LABELS = {Ok: "确定", Yes: "确定", No: "取消", Cancel: "取消", Close: "关闭"}
_STD_ORDER = (No, Cancel, Close, Ok, Yes)          # 次按钮在左、主按钮在右
_ACCEPT_STD = (Yes, Ok)
_ESCAPE_STD = (No, Cancel, Close, Ok, Yes)         # Esc 落在哪个按钮上：取消类优先

# 界面画在外壳里时，由 shell_view 放上 web_popups.WebPopups：下面的便捷函数、看全文改由网页画，入口和返回值不变；
# 右键菜单（context_menus.web_menu）也看它。None：用这里的 Qt 弹窗
page = None


@dataclass
class Action:
    key: object
    label: str
    role: str = SECONDARY


def __getattr__(name):
    """控件和取色这些在 Qt 那边：`dialogs.CardDialog`、`from .dialogs import _svg_pixmap` 照旧能用。"""
    if name.startswith("__"):
        raise AttributeError(name)
    from . import dialog_cards
    return getattr(dialog_cards, name)


def _ask(parent, **spec) -> tuple:
    """弹一个、等到有结果。返回 (按了哪个的 key, 输入框里的字)。"""
    if page is not None:
        return page.ask(**spec)
    from .dialog_cards import run
    return run(parent, **spec)


# ── 对齐 QMessageBox 的便捷入口 ─────────────────────────────────────

def _std_actions(buttons, labels, danger, *, single_ok_label="确定"):
    acts = []
    std = [b for b in _STD_ORDER if buttons & b]
    for b in std:
        label = (labels or {}).get(b) or (single_ok_label if len(std) == 1 and b == Ok
                                          else _STD_LABELS[b])
        if b in _ACCEPT_STD:
            role = DANGER if danger else PRIMARY
        else:
            role = SECONDARY
        acts.append(Action(b, label, role))
    if len(std) == 1:
        acts[0].role = PRIMARY if not danger else acts[0].role
    return acts, std


def _escape_of(std):
    for b in _ESCAPE_STD:
        if b in std:
            return b
    return NoButton


def message(parent, title, text, *, tone="info", buttons=Ok, default=NoButton, labels=None,
            danger=False, single_ok_label="确定", **extra) -> StandardButton:
    """通用标准按钮弹窗；information / warning / critical / success / question 都落到这里。"""
    acts, std = _std_actions(buttons, labels, danger, single_ok_label=single_ok_label)
    esc = _escape_of(std)
    if len(std) == 1:
        esc = std[0]           # 只有一个按钮：Esc 也是它（「知道了」）
    key, _text = _ask(parent, title=title, text=text, actions=acts, tone=tone,
                      default=default or None, escape=esc, danger=danger, **extra)
    return StandardButton(key) if key is not None else esc


def information(parent, title, text, buttons=Ok, default=NoButton, **extra):
    return message(parent, title, text, tone="info", buttons=buttons, default=default, **extra)


def success(parent, title, text, buttons=Ok, default=NoButton, **extra):
    return message(parent, title, text, tone="success", buttons=buttons, default=default, **extra)


def warning(parent, title, text, buttons=Ok, default=NoButton, **extra):
    return message(parent, title, text, tone="warning", buttons=buttons, default=default, **extra)


def critical(parent, title, text, buttons=Ok, default=NoButton, *, detail="",
             detail_label="错误详情", **extra):
    """报错：``detail`` 放进可复制的等宽框（原始异常串、路径都放这里）。"""
    extra.setdefault("single_ok_label", "知道了")
    return message(parent, title, text, tone="error", buttons=buttons, default=default,
                   detail=detail, detail_label=detail_label if detail else "", **extra)


def question(parent, title, text, buttons=Yes | No, default=NoButton, *, labels=None,
             danger=False, tone=None, **extra):
    """确认。返回所点的标准按钮；Esc / 关闭返回 No（或 Cancel）。
    ``danger=True``：确认按钮变红、默认聚焦取消、Enter 等于取消。"""
    tone = tone or ("error" if danger else "info")
    extra.setdefault("glyph", "trash" if danger and tone == "error" else
                     ("question" if tone == "info" else None))
    return message(parent, title, text, tone=tone, buttons=buttons, default=default,
                   labels=labels, danger=danger, **extra)


def confirm_danger(parent, title, text, confirm_text, *, cancel_text="取消", tone="error",
                   glyph=None, **extra) -> bool:
    """危险操作确认（删除 / 跳过权限确认之类）：只有鼠标点了确认按钮才返回 True。"""
    r = question(parent, title, text, Yes | No, No, labels={Yes: confirm_text, No: cancel_text},
                 danger=True, tone=tone, glyph=glyph, **extra)
    return r == Yes


def choose(parent, title, text="", actions=(), *, tone="warning", glyph=None, stacked=True,
           **extra):
    """多个出口。actions 是 ``(key, 文案, 角色)`` 列表，角色取 PRIMARY / SECONDARY / DANGER / TEXT；
    返回所点按钮的 key，Esc / 关闭返回 None。"""
    acts = [a if isinstance(a, Action) else Action(*a) for a in actions]
    esc_keys = [a.key for a in acts if a.role == TEXT]
    escape = esc_keys[-1] if esc_keys else None
    key, _text = _ask(parent, title=title, text=text, actions=acts, tone=tone, glyph=glyph,
                      escape=escape, stacked=stacked, **extra)
    return None if key == escape else key


def get_text(parent, title, label, text="", *, placeholder="", ok_text="确定",
             cancel_text="取消", multiline=False, banner="", rows=4) -> tuple[str, bool]:
    """输入框，用法同 ``QInputDialog.getText``：返回 ``(文本, 是否确定)``。
    单行时 Enter 确定；多行时 Ctrl+Enter 确定。Esc 取消。"""
    acts = [Action(Cancel, cancel_text, SECONDARY), Action(Ok, ok_text, PRIMARY)]
    key, value = _ask(parent, title=title, actions=acts, tone="info", show_icon=False,
                      escape=Cancel, default=Ok, input_label=label, input_text=text,
                      input_placeholder=placeholder, multiline=multiline, banner=banner,
                      input_rows=rows)
    return value, key == Ok


def show_text(parent, title, text):
    """看一段长文字（验证输出、完整日志）。"""
    if page is not None:
        page.show_text(title, text)
    else:
        from .dialog_cards import run_text
        run_text(parent, title, text)
