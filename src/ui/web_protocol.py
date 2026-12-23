"""网页界面和 Python 之间的消息长什么样：**只在这里定义**。

`web/src/protocol.gen.ts` 由 `python scripts/gen_web_protocol.py` 从这里生成，改了这里要重新生成
（test_web_protocol.py 守着两边一致，也核对 web_message_view 真的发出去的每一条）。

- `PageOps`：Python → 网页的操作。方法名是操作名，参数就是发过去的参数；一批操作是
  `[["user"], ["userText", [], [[0, "你好"]]], …]`，网页按顺序做。
- `HostEvents`：网页 → Python 的事件，发成 `{"t": 方法名, 参数名: 值, …}`，有默认值的参数可以不带。

两个类只当类型说明用，不实例化。本模块不 import Qt。
"""
from typing import Literal, NotRequired, TypedDict

Tone = Literal["", "bad", "warn"]
StepStatus = Literal["pending", "in_progress", "done"]
TextPart = tuple[Literal[0, 1], str]         # 用户消息的一截：1 = @文件（靛蓝加粗），0 = 普通文字


class Setup(TypedDict):
    """主题和常量：开页面、切主题时发。"""
    css: dict[str, str]                      # CSS 变量名（不带 --）→ 值
    icons: dict[str, str]                    # 图标名 → SVG（程序自带的常量）
    hint: str                                # 排队提示的文字
    hintAfter: int                           # 等了多少秒才提示
    clockAfter: int                          # 工具跑了多少秒才显示「运行中」


class ToolInfo(TypedDict):
    name: str
    verb: str
    kind: Literal["edit", "read", "list", "search", "cmd", "web", "browser", "other"]
    icon: str
    live: bool
    alone: bool                              # 单独一行，不进分组
    multi: bool                              # 一次读多个文件：按文件数计数


class ToolPatch(TypedDict, total=False):
    """工具行的改动：带了哪项改哪项。"""
    detail: str
    line: str                                # 行里那一句摘要
    args: bool                               # 参数有多行，展开后要看全文
    script: str
    scriptHtml: str
    scriptLang: str
    tone: Tone
    status: str
    doc: str
    stats: list[str]
    files: list[str]
    live: bool


class HookView(TypedDict):
    head: str
    name: str
    cmd: str
    status: str
    failed: bool
    out: str
    tone: Literal["ok", "bad", "warn"]


class CheckRow(TypedDict):
    checker: str
    status: str
    label: str
    path: NotRequired[str]
    detail: NotRequired[str]
    summary: NotRequired[str]
    stale: NotRequired[bool]
    superseded: NotRequired[bool]


class CardView(TypedDict, total=False):
    """结果卡：result_view.describe() 里画卡要用的那几项（值可能是 null，网页端按没有处理）。"""
    tone: str
    short_title: str
    title: str
    meta: list[str]
    display_source: str
    can_view_diff: bool
    can_view_output: bool
    reason: str
    resumable: bool
    resume_lines: list[str]
    files: list[str]
    files_caption: str
    files_folded: bool
    validations: list[CheckRow]
    primary_rows: list[CheckRow]
    folded_rows: list[CheckRow]
    folded_note: str
    has_pending: bool
    pending_reason: str
    save_note: str
    usage_lines: list[str]
    default_open: bool


class PageOps:
    # 整页
    def setup(o: Setup): ...
    def clear(): ...
    def toEnd(): "滚到底并恢复贴底跟随"
    def toStep(n: int, title: str): ...
    def find(text: str, back: bool): "对话内搜索；空串是清掉。每次都回一个 find 事件（空串除外）"
    def selectBody(id: str): ...
    # 用户消息
    def user(): "新的一轮"
    def userText(quotes: list[str], parts: list[TextPart]): ...
    def userCommand(name: str, args: str, full: str): ...
    def userActions(index: int): ...
    def image(key: str, src: str, width: int): ...
    # 回复
    def turn(model: str, mode: str, live: bool): ...
    def stream(id: str, fixed: str, tail: str): "流式正文：fixed 接在写定的后面，tail 换掉没写定的"
    def final(id: str, html: str): "这段正文定稿"
    def actions(id: str, regen: bool): ...
    def retireActions(): ...
    def endRun(): ...
    def collapse(): ...
    # 过程
    def think(): ...
    def thinkText(text: str): ...
    def thinkEnd(): ...
    def tool(id: str, info: ToolInfo): ...
    def toolSet(id: str, patch: ToolPatch): ...
    def toolOut(id: str, text: str): ...
    def toolImage(id: str, key: str, src: str, tip: str): ...
    def hook(toolId: str, view: HookView): "toolId 为空：单独一行"
    def step(n: int, title: str, status: StepStatus): ...
    def stepStatus(statuses: dict[str, str]): ...
    # 提示
    def notice(text: str, tone: str): ...
    def recovery(title: str, details: list[str]): ...
    def recoveryMore(details: list[str]): ...
    def waiting(label: str, queue: bool): ...
    def waitingPhase(label: str, queue: bool): ...
    def waitingOff(): ...
    def retry(id: str, message: str): ...
    # 结果卡
    def card(id: str, view: CardView): ...
    def cardButton(id: str, text: str, enabled: bool): ...


class HostEvents:
    def ready(): ...
    def scroll(v: int, max: int): ...
    def link(href: str): ...
    def file(path: str): ...
    def image(key: str): ...
    def user(action: Literal["edit", "rewind", "fork", "save"], index: int): ...
    def button(key: str, action: Literal["copy", "regen", "retry"]): ...
    def card(key: str, action: Literal["diff", "output", "continue", "file"], path: str = ""): ...
    def doc(key: str, action: Literal["view", "open", "reveal"]): ...
    def copy(text: str, what: str = ""): ...
    def quote(text: str): ...
    def find(n: int, total: int): ...
    def menu(x: int, y: int, text: str = "", href: str = "", label: str = "", body: str = ""): ...
