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


def close_question(busy: str) -> dict:
    """点了 × 问的那一句（用户 2026-12-24 要的，替掉收起以后才冒的提示）。回车、默认都是收进托盘，Esc 和框上的 × 是不关了。"""
    where = "点右下角「^」里的灵犀图标就能再打开。"
    text = f"{busy}。收进托盘会接着跑，退出会中断它们。" if busy else f"收进托盘后灵犀还在后台，{where}"
    return {"title": "关闭窗口", "text": text, "informative": f"收进托盘后，{where}" if busy else "", "tone": "info", "glyph": "question", "escape": "cancel",
            "default": "tray", "check": "记住我的选择，下次不再问",
            "actions": [Act("quit", "退出灵犀", "danger" if busy else "secondary"), Act("tray", "收进托盘", "primary")]}


class Leaving:
    """外壳用的那一份。
    busy() → 还在跑什么；show() 把窗口拿出来；ask(参数) → True / False，没人能点返回 None；
    tell(怎么着, how, 几句话) 回给外壳：go 走吧 / asking 正在问 / outside 我问不了，你用系统的框问 / tuck 收进托盘。
    点 × 的：ask_close(参数) → (选了哪个, 要不要记住)，没人能点是 (None, False)；on_close() → 记住的是哪种；remember(哪种)。"""

    def __init__(self, busy, show, ask, tell, *, ask_close=None, on_close=lambda: "ask", remember=lambda how: None):
        self._busy, self._show, self._ask, self._tell = busy, show, ask, tell
        self._ask_close, self._on_close, self._remember = ask_close, on_close, remember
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

    def close(self) -> None:
        """点了 ×、Alt+F4。没人能点（页面崩了）、问不出来，都收进托盘：什么都不丢，要退出托盘上有。"""
        if self.over:
            return
        how = self._on_close()
        if how == "tray":
            self._tell("tuck", "close", {})
            return
        if how == "quit":
            self.want("quit")                   # 有在跑的照样先问
            return
        self._tell("asking", "close", {})
        if self.asking:                         # 已经在问了（或者正问退出）：再点一下 × 不算选了哪个
            self._show()
            return
        busy, self.asking = self._busy(), True
        try:
            choice, keep = self._ask_close(close_question(busy))
        finally:
            self.asking = False
        if self.over or choice == "cancel":
            return
        if choice in ("tray", "quit") and keep:
            self._remember(choice)
        if choice != "quit":
            self._tell("tuck", "close", {})
        elif busy or not self._busy():
            self._tell("go", "quit", {})        # 框上写着在跑什么，点了退出就是答应中断
        else:
            self.want("quit")                   # 问的时候没有、点的时候有了：还得说一声
