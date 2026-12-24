"""真正退出、重启之前的那一问：还有对话或后台命令在跑就先问，默认取消。不碰 Qt。

Qt 版在 ChatUI.request_quit 里直接弹框；外壳里确认框画在网页上，多出一种「没人能点」：页面崩了、画不出来、反复崩。平常没人能点
就算取消，用在退出上会变成永远退不掉，所以这时改请外壳弹系统自己的框来问（`outside`），还是要点了才算。
后台自己没反应的那种由外壳等不到回话来认（electron/main.js 的 wantOut）。
"""
from collections import namedtuple

Act = namedtuple("Act", "key label role")

_WORDS = {
    "quit": ("还有任务在运行，确定退出？", "，退出会中断它们。", "只想关掉窗口的话点右上角 ×，任务会在后台继续。", "仍然退出"),
    "restart": ("还有任务在运行，确定重启？", "，重启会中断它们。", "可以先等它们做完再重启。", "仍然重启"),
}


def running_work(chats: int, commands: int) -> str:
    """拼成一句话（如「2 个对话、1 个后台命令还在运行」）；都没有返回空串。"""
    parts = [f"{n} 个{what}" for n, what in ((chats, "对话"), (commands, "后台命令")) if n]
    return f"{'、'.join(parts)}还在运行" if parts else ""


def question(busy: str, how="quit") -> dict:
    """确认框写什么（参数同 ui/dialogs.ThemedDialog）。危险样式：默认停在「取消」，回车、Esc 都是取消。"""
    title, after, info, yes = _WORDS[how]
    return {"title": title, "text": busy + after, "informative": info, "tone": "warning", "glyph": "warning", "danger": True, "escape": "cancel",
            "actions": [Act("cancel", "取消", "secondary"), Act(how, yes, "danger")]}


class Leaving:
    """外壳用的那一份。
    busy() → 还在跑什么；show() 把窗口拿出来；ask(参数) → True / False，没人能点返回 None；
    tell(怎么着, how, 几句话) 回给外壳：go 走吧 / asking 正在问 / outside 我问不了，你用系统的框问。"""

    def __init__(self, busy, show, ask, tell):
        self._busy, self._show, self._ask, self._tell = busy, show, ask, tell
        self.asking = False
        self.over = False                   # 已经在退了

    def want(self, how: str) -> None:
        """用户要退出（quit）或者重启（restart）。"""
        busy = "" if self.over or how not in _WORDS else self._busy()
        if self.over or how not in _WORDS:
            return
        if not busy:
            self._tell("go", how, {})
            return
        self._tell("asking", how, {})
        self._show()
        if self.asking:                     # 已经在问了：连点「退出」只是把框再拿到眼前，绝不能算「确定」
            return
        self.asking = True
        ask = question(busy, how)
        try:
            yes = self._ask(ask)
        finally:
            self.asking = False
        if self.over:
            return
        if yes is None:
            self._tell("outside", how, {"title": ask["title"], "text": ask["text"], "yes": ask["actions"][1].label})
        elif yes:
            self._tell("go", how, {})
