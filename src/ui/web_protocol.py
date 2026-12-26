"""网页界面和 Python 之间的消息长什么样：**只在这里定义**。

`web/src/protocol.gen.ts` 由 `python scripts/gen_web_protocol.py` 从这里生成，改了这里要重新生成
（test_web_protocol.py 守着两边一致，也核对 web_message_view 真的发出去的每一条）。

- `PageOps`：Python → 网页的操作。方法名是操作名，参数就是发过去的参数；一批操作是
  `[["user"], ["userText", [], [[0, "你好"]]], …]`，网页按顺序做。
- `HostEvents`：网页 → Python 的事件，发成 `{"t": 方法名, 参数名: 值, …}`，有默认值的参数可以不带。
- `ShellOps`：整个窗口的摆法（哪块区域在哪），由 control/layout.py 算（web_message_view.py）；
- `SideOps` / `SideEvents`：侧栏（web_sidebar.py）；`HeaderOps` / `HeaderEvents`：顶栏（web_header.py）；
  `PanelOps` / `PanelEvents`：右侧面板（web_panels.py）；
- `ComposerOps` / `ComposerEvents`：同样两种，管的是同一页下面的输入区（web_composer.py）；
  `CardOps` / `CardEvents`：输入框上方等用户点的卡（web_cards.py）；
- `OuterOps` / `OuterEvents`：界面画在外壳里时才用的弹窗、菜单和底下那一行（web_popups.py）。都走同一条通道，名字不能重。

这几个类只当类型说明用，不实例化。
"""
from typing import Literal, NotRequired, TypedDict

Tone = Literal["", "bad", "warn"]
StepStatus = Literal["pending", "in_progress", "done"]
TextPart = tuple[Literal[0, 1], str]         # 用户消息的一截：1 = @文件（靛蓝加粗），0 = 普通文字


class SaidQuote(TypedDict):
    """气泡里的一段引用。"""
    text: str
    reply: list[TextPart]                    # 只针对这一段说的话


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
    kind: Literal["edit", "ask", "read", "list", "search", "cmd", "web", "browser", "other"]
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


class Suggestion(TypedDict):
    icon: str
    text: str
    short: str                               # 窄窗口里用的短说法


class Welcome(TypedDict):
    """空白页。一个可用的模型都没有时 suggestions 为空，换成「去设置」的引导。"""
    title: str
    lines: list[str]
    suggestions: list[Suggestion]
    setup: bool


class PageOps:
    # 整页
    def setup(o: Setup): ...
    def clear(): ...
    def toEnd(): "滚到底并恢复贴底跟随"
    def toStep(n: int, title: str): ...
    def selectBody(id: str): ...
    def welcome(view: Welcome): "没有消息时画空白页；clear 或来了消息就没了"
    # 用户消息
    def user(): "新的一轮"
    def userText(quotes: list[SaidQuote], parts: list[TextPart]): ...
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
    def toolImage(id: str, key: str, src: str, tip: str): "src 是空的：还没画好，先占着位置"
    def toolThumb(id: str, key: str, src: str): "缩略图画好了；空的是画不出来，拿掉"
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
    def painted(seq: int, width: int, height: int): "窗口这么大、按第 seq 次说的摆法，画面画出来了"
    def link(href: str): ...
    def file(path: str): ...
    def image(key: str): ...
    def user(action: Literal["edit", "rewind", "fork", "save"], index: int): ...
    def button(key: str, action: Literal["copy", "regen", "retry"]): ...
    def card(key: str, action: Literal["diff", "output", "continue", "file"], path: str = ""): ...
    def doc(key: str, action: Literal["view", "open", "reveal"]): ...
    def copy(text: str, what: str = ""): ...
    def quote(text: str, reply: str = ""): "把选中的加成引用；reply：在小框里写的、只针对这一段的话"
    def menu(x: int, y: int, text: str = "", href: str = "", label: str = "", body: str = ""): ...
    def suggest(index: int): "点了空白页的第几条建议"
    def openSettings(): ...
    def escape(): "按了 Esc，网页里没人接：交给窗口"


# ── 窗口的摆法 ──

class Edges(TypedDict):
    """一块区域离窗口四边各多远（像素）。说边距不说大小：拖窗口边时边距不变，不用一帧一帧追着改。"""
    left: int
    top: int
    right: int
    bottom: int


class FilePlace(TypedDict):
    """文件面板摆在哪：从顶栏下面到窗口底，贴着右边量。"""
    right: int                               # 离窗口右边多远
    width: int                               # 0：放大着，左边一直铺到侧栏
    top: int                                 # 外壳顶上那几行一共多高，再往下是内容


class TaskPlace(TypedDict):
    """任务面板：同上，贴着窗口右边。"""
    width: int
    over: bool                               # 窗口放不下：浮在对话区和文件面板上面，不占它们的地方


class ShellOps:
    def layout(chat: Edges, shown: bool, side: int, buttons: int, seq: int, file: FilePlace | None, task: TaskPlace | None):
        """chat：对话区（消息和输入区）摆在哪，其余地方是侧栏、顶栏、右侧面板。shown：露着；放大浏览器时
        整块盖在底下，里面的东西不许收键盘。side：侧栏多宽，0 收着。buttons：右上角的窗口按钮占多宽。
        seq：第几次说摆法，painted 报回来的带着它。"""


# ── 侧栏 ──
#
# 每个会话、每个分组有一个编号，由 Python 发、只认它自己；网页只报点了哪个编号，路径和会话是谁由 Python 查。

RowMark = Literal["", "generating", "pending", "done"]


class SessionRow(TypedDict):
    key: str
    title: str
    current: bool
    mark: RowMark
    elapsed: float                           # 生成了多少秒（mark 是 generating 时）
    time: str
    tip: str                                 # 时间的悬停说明


class SessionGroup(TypedDict):
    key: str
    name: str
    tip: str
    active: bool
    current: bool                            # 挂「当前」
    listed: bool                             # 登记过的项目：有「⋯」菜单
    section: bool                            # 不折叠的小标题
    collapsed: bool
    count: int
    rows: list[SessionRow]
    hidden: int                              # 还有几条没露出来


class FoundRow(TypedDict):
    key: str
    title: str
    current: bool
    sub: str
    tip: str


class SideList(TypedDict):
    groups: list[SessionGroup]
    found: list[FoundRow] | None             # 在搜索：换成这份结果
    note: str                                # 「搜索中…」「无匹配会话」
    empty: str                               # 知识库还没有对话时的说明


class KbCard(TypedDict):
    state: Literal["none", "reading", "ok", "stale", "indexing", "error"]
    name: str
    name_tip: str
    icon: str
    word: str
    text: str
    tip: str
    busy: bool
    reindex: str                             # 按钮上的字；空：不露
    reindex_main: bool
    pick_main: bool
    locked: bool                             # 正在重建：两个按钮都不能点


class SideOps:
    def brand(src: str): "左上角的图标（data:）"
    def workspace(kb: bool, newChat: str): "选中编码还是知识库；「新对话」按钮上写什么"
    def kbCard(card: KbCard): "只在知识库工作区露出来"
    def sessions(view: SideList): ...
    def searchBox(n: int, text: str): "搜索框改成 text。n 是第几版，之后报上来的都带着它"
    def running(n: int, tip: str): "底栏「后台任务」上的数字，0 不露"
    def sideMenuClosed(): "侧栏上弹的菜单收起了"


class SideEvents:
    def pickWorkspace(kb: bool): ...
    def kbPick(): ...
    def kbReindex(): ...
    def newChat(): ...
    def searchSessions(n: int, text: str, now: bool): "搜索框里的字变了（选字期间不报）；now：按了回车，不等停手"
    def openSession(key: str): ...
    def sessionMenu(key: str, x: int, y: int): "点了会话的「⋯」或右键：菜单的右上角贴着 (x, y)"
    def foldGroup(key: str): ...
    def groupMenu(key: str, x: int, y: int): ...
    def moreSessions(key: str): ...
    def openBackground(): ...


# ── 顶栏 ──

HeaderKey = Literal["sidebar", "undo", "isolation", "role", "search", "theme", "browser", "task_panel"]


class HeaderButton(TypedDict):
    key: HeaderKey
    icon: str
    text: str
    tip: str
    on: bool
    enabled: bool


class HeaderOps:
    def header(scene: int, buttons: list[HeaderButton]):
        """scene：第几次换会话，点击带着它回来——别让迟到的「撤销」落到刚换过来的会话上。"""


class HeaderEvents:
    def headerClick(scene: int, key: HeaderKey, x: int, y: int): "(x, y) 是按钮的左下角，菜单贴着它弹"


# ── 右侧面板 ──
#
# 文件面板的外壳（标签条、提示条、路径、左边缘的拖动条）、文件差异、文档预览和「后台任务」页归网页画；调试也是；浏览器的网页由外壳画，
# 浮在外壳留出来的那块上面。任务面板整个归网页画。
#
# 每个标签、步骤、文件、命令、「撤销任务切换」各有一个编号，由 Python 发、只认它自己；路径、网址、停的是哪条命令由
# Python 查。color 是主题里的键（CSS 变量名把下划线换成短横）。

PanelName = Literal["file", "task"]
ScrollName = Literal["task", "bgList", "bgOutput", "dbgList", "dbgDetail"]


class PanelTab(TypedDict):
    key: str
    text: str
    tip: str
    close: str                               # × 上的悬停说明
    icon: str                                # 网页的图标：data:，没有的画 web（地球）/ err（打不开）；别的标签是空的
    busy: bool                               # 灵犀正在操作这个网页
    wants: bool                              # 这个网页有话等着用户答
    current: bool


class FileShell(TypedDict):
    tabs: list[PanelTab]
    web: bool                                # 开着网页：有「新建网页」和放大键
    expanded: bool
    banner: Literal["", "confirm", "done"]   # 放大时顶上的提示条：在等确认 / 回复完了
    said: str
    path: str                                # 空：看的不是文件，没有路径和说明这两行
    hint: str
    body: Literal["", "background", "debug", "diff", "doc", "site"]     # 内容也归网页画的是哪种；空：没有
    at: str                                  # 看的是哪一份差异 / 文档


# ── 侧栏浏览器的界面（外壳才有，shell_site.py）。网址、标题、文件名、框里写的都来自网站：一律当纯文本画 ──

class SiteChip(TypedDict):
    text: str
    tone: Literal["ok", "plain", "warn"]
    tip: str


class SiteRow(TypedDict):
    """空白页上的一行：本机服务（地址、命令），或者最近打开的（标题、网址）。"""
    key: str
    title: str
    note: str
    tip: str


class SiteAct(TypedDict):
    what: Literal["reload", "background", "proceed", "leave"]
    text: str


class SiteFail(TypedDict):
    cert: bool                               # 证书不受信任
    title: str
    body: str
    code: str
    acts: list[SiteAct]                      # 第一个是主按钮


class SiteAsk(TypedDict):
    """网站要用户答的。画在网页那一块里，盖不到确认卡；写明是哪个网站说的。"""
    id: str
    kind: Literal["alert", "confirm", "prompt", "download", "auth"]
    title: str
    local: bool
    host: str
    text: str                                # 网站写的话；下载是文件名
    value: str                               # prompt 框里原来的字
    note: str                                # 我们写的说明；下载是大小


class SiteStatus(TypedDict):
    title: str
    sub: str


class SiteSaved(TypedDict):
    text: str
    ok: bool


class SiteFrame(TypedDict):
    left: int
    top: int
    width: int
    height: int


class SiteView(TypedDict):
    """正看着的那个网页标签：网页本身由外壳画在留出来的那一块上，其余都在这里。每一行多高和 shell_site.py 开头那几个数一致。"""
    key: str
    url: str
    loading: bool
    back: bool
    forward: bool
    reload: bool
    chip: SiteChip | None
    says: str                                # 一行临时提示
    body: Literal["page", "empty", "fail", "ask"]
    services: list[SiteRow]
    recents: list[SiteRow]
    fail: SiteFail | None
    ask: SiteAsk | None
    status: SiteStatus | None                # 灵犀正在操作
    saved: SiteSaved | None
    tools: bool                              # 开发者工具停靠着
    toolsHeight: int                         # 0：没拖过，占四成
    phone: bool                              # 手机版
    frame: SiteFrame | None                  # 手机版的网页摆在留出来的那块里的哪儿


class DiffRun(TypedDict):
    """连着的几行，种类一样。文字是文件里的，一律按纯文本画。"""
    numbers: str                             # 行号那一栏，每行后面一个换行
    text: str                                # 正文，每行后面一个换行
    rows: int
    color: str                               # 主题里的键
    ground: str                              # 整行铺的底色，空：不铺
    percent: int                             # 底色百分之几兑进面板底色
    marks: list[tuple[int, int, str]]        # 语法高亮：隔几个字、标几个字（按 UTF-16 数）、哪一类


class DiffView(TypedDict):
    runs: list[DiffRun]
    gutter: int                              # 行号那一栏占几个字宽
    row: int                                 # 打开后停在第几行（从 0 数，摆在正中间）；-1：开头


class DocBar(TypedDict):
    """文档预览顶上那一行、说明，和没有页面可看时的那句话。"""
    changes: bool                            # 看的是「改动」
    tools: bool                              # 翻页、缩放那几样露不露
    page: str
    arrows: bool
    prev: bool
    next: bool
    percent: bool
    zoom: str
    note: str
    message: str                             # 空：有页面可看
    busy: bool
    can_open: bool


class DocSheets(TypedDict):
    """一共几页、各多大。页面图由网页说要哪几块再给。"""
    n: int                                   # 第几份：重新转过就换一个，按旧的那份要的、点的都不算
    sizes: list[tuple[float, float]]         # 每页的宽高（1/72 英寸）


class DocTile(TypedDict):
    """一页切成的一块：整页画成 wide × high 个屏幕像素时，第 col 列、第 row 行。"""
    page: int                                # 从 1 数
    wide: int
    high: int
    col: int
    row: int


class TaskRequest(TypedDict):
    label: str
    id: str
    note: str                                # 来源说不清时的提醒
    text: str
    full: str                                # 太长被截短了：悬停看的全文；空：没截


class TaskStep(TypedDict):
    key: str
    text: str
    status: StepStatus


class TaskChange(TypedDict):
    summary: str
    reason: str


class TaskStatus(TypedDict):
    text: str
    color: str
    bold: bool
    rest: str
    items: list[str]
    more: str


class TaskView(TypedDict):
    progress: str
    percent: int | None                      # null：还没有步骤，不画进度条
    switched: str                            # 已开始新任务的提示；空：没有
    undo: str                                # 「撤销任务切换」的编号
    requests: list[TaskRequest]
    limits: list[str]
    steps: list[TaskStep]
    change: TaskChange
    status: TaskStatus


class TaskEvidence(TypedDict):
    name: str
    label: str
    color: str


class TaskFile(TypedDict):
    key: str
    path: str
    added: int | None
    removed: int | None
    fresh: bool                              # 新文件


class BgRow(TypedDict):
    key: str
    command: str
    status: str
    color: str
    badge: str
    elapsed: str
    tip: str


class BgPage(TypedDict):
    mine: bool                               # 只看当前会话的
    counts: str
    stale: bool                              # 刷新失败，列着的是旧数据
    note: str                                # 没有任务，或者刷新失败的说明
    tip: str
    rows: list[BgRow]
    current: str                             # 选着哪一条
    split: int                               # 列表多高（中间那条可以拖）


class BgDetail(TypedDict):
    key: str                                 # 空：没选，或者选的那条已经不在了
    title: str
    command: str
    cwd: str
    info: str
    expanded: bool                           # 「任务信息」展开着
    feedback: str
    receipt: str                             # 回执太长被截短时，悬停看的全文
    stop: str
    can_stop: bool
    can_open: bool
    open_tip: str
    note: str
    warn: bool
    follow: bool                             # 跟着新输出滚


class DbgRow(TypedDict):
    key: str
    text: str
    bad: bool                                # 失败的


class DbgPage(TypedDict):
    """「调试」标签的列表：最近几次模型调用，新的在前。"""
    rows: list[DbgRow]
    current: str
    follow: bool                             # 来了新的就选它
    split: int                               # 列表多高


class DbgMessage(TypedDict):
    head: str
    color: str
    text: str
    calls: str


class DbgDetail(TypedDict):
    """选中的那一次。都是模型、工具、网页来的字，只当文字画。"""
    key: str
    bad: bool
    error: str
    facts: list[tuple[str, str]]
    asked: str
    system_note: str
    system: str
    messages: list[DbgMessage]
    tools_note: str
    tools: str
    text_note: str
    text: str
    thinking_note: str                       # 空：没有思考
    thinking: str
    calls: list[str]


class PanelOps:
    def fileShell(view: FileShell): ...
    def taskPanel(scene: int, view: TaskView | None): "没有任务时是 null，画空状态。scene：第几次换会话"
    def taskEvidence(rows: list[TaskEvidence], more: str): "more：底下「展开全部 / 收起」上写什么，空就没有"
    def taskFiles(rows: list[TaskFile], total: int, more: str): ...
    def taskRunning(on: bool): "这一轮在跑：进行中的圆环转起来"
    def bgPage(view: BgPage): ...
    def bgDetail(view: BgDetail): ...
    def bgOutput(cut: int, text: str): "输出：开头去掉 cut 个字（按 UTF-16 数），后面接上 text；cut 是 -1 就整个换掉"
    def dbgPage(view: DbgPage): ...
    def dbgDetail(view: DbgDetail | None): "null：一条都没有"
    def dbgWhole(key: str, text: str): "这一次的完整记录（JSON），点开才发；空就是收着"
    def panelScroll(name: ScrollName, top: int): "页面重新加载后滚回原来的地方"
    def textSelectAll(): "全选刚才点了右键的那一框字"
    # 文件差异和文档预览。key：哪一份，每开一次换一个
    def diff(key: str, view: DiffView): "差异正文（文档的「改动」也是它），整份换掉"
    def bodyScroll(key: str, top: int, left: int): "页面重新加载后，差异正文滚回原来的地方"
    def docBar(key: str, view: DocBar): ...
    def docSheets(key: str, sheets: DocSheets | None): "页数没变就停在原处；null：没有页面可看"
    def docZoom(key: str, zoom: float | None): "null：适合宽度"
    def docGo(key: str, page: int, place: float): "翻到这儿：正看着第 page 页，顶上露着的是 place（2.25 是第三页的四分之一处）"
    def docTile(key: str, n: int, tile: DocTile, src: str): "要的那一块画好了"
    def dropBody(key: str): "这一份关掉了"
    # 侧栏浏览器
    def site(view: SiteView | None): "正看着的网页标签；看的不是网页是 null"
    def siteAddress(key: str): "光标放进地址栏"
    def siteStill(page: str, tools: str, width: int): "网页被弹窗盖着、收起来了，垫一张它刚才的样子（data:）；空的是回来了。外壳自己发的，不经过 Python"


class PanelEvents:
    def pickTab(key: str): ...
    def closeTab(key: str): ...
    def newWebTab(): ...
    def expandBrowser(on: bool): "放大 / 还原，说的是要变成哪样：连点两下不会又变回去"
    def collapsePanel(): "收起 ×：标签都留着"
    def grabEdge(panel: PanelName, x: float): "按住了面板的左边缘"
    def dragEdge(panel: PanelName, x: float): ...
    def dropEdge(panel: PanelName): "松手了，或者没法再拖下去（窗口失去焦点）"
    def panelScrolled(name: ScrollName, top: int): ...
    def textMenu(x: int, y: int, text: str, row: int = -1): "在能选的字上点了右键，text 是选中的；row：在文件正文里是第几行（从 0 数）"
    # 任务面板
    def taskUndo(key: str): "撤销任务切换"
    def taskStep(key: str): "在对话里找到这一步"
    def taskFile(key: str): "看这个文件的改动"
    def taskLimits(scene: int): "编辑固定限制"
    def taskMore(what: Literal["files", "evidence"]): "展开全部 / 收起"
    # 后台任务
    def bgScope(mine: bool): ...
    def bgRefresh(): ...
    def bgPick(key: str): ...
    def bgInfo(on: bool): ...
    def bgFollow(on: bool): ...
    def bgSplit(height: int): ...
    def bgStop(key: str): "停这一条：编号是按钮画出来时看着的那条"
    def bgOpen(key: str): "在侧栏浏览器里打开它起的本机服务"
    # 调试
    def dbgPick(key: str): ...
    def dbgFollow(on: bool): ...
    def dbgClear(): ...
    def dbgCopy(key: str): "复制这一次的完整记录，复制的是 Python 自己那份"
    def dbgWhole(key: str, on: bool): "点开、收起完整记录"
    def dbgSplit(height: int): ...
    # 文件差异和文档预览
    def bodyScrolled(key: str, top: int, left: int): ...
    def docTab(key: str, changes: bool): "看页面 / 看改动"
    def docStep(key: str, n: int, by: int): "往后翻 by 页"
    def docScale(key: str, n: int, by: Literal[-1, 0, 1], scale: float): "放大 1、缩小 -1、回到适合宽度 0；scale：点的时候实际多大"
    def docAt(key: str, n: int, page: int, place: float): "滚到哪了，同 docGo"
    def docWant(key: str, n: int, tiles: list[DocTile]): "现在要这几块，急的在前；之前要的、还没画的不要了"
    def docFile(key: str, what: Literal["open", "reveal"]): "用默认程序打开 / 在文件夹中显示"
    # 侧栏浏览器。key：哪个网页标签，不是正看着的那个就不算
    def siteGo(key: str, text: str): "地址栏里按了回车"
    def siteDo(key: str, what: Literal["back", "forward", "reload", "stop", "phone", "tools", "popTools", "background", "proceed", "leave"]): ...
    def siteMore(key: str, x: int, y: int): "「更多」菜单，右上角贴着 (x, y)"
    def siteOpen(key: str, row: str): "空白页上点了一行"
    def siteHalt(key: str): "状态卡上的「停止」"
    def siteAnswer(key: str, id: str, how: Literal["yes", "no", "save", "saveAs"], text: str, mute: bool): "答网站的框；mute：这个网页别再弹框了"
    def siteLogin(key: str, id: str, user: str, password: str): "填好的账号密码，只交给网站"
    def siteSaved(key: str, what: Literal["open", "reveal"]): "下载条上的「打开」「在文件夹中显示」"
    def siteTools(key: str, height: int): "拖开发者工具的分隔条"


# ── 输入区 ──

SendState = Literal["disabled", "enabled", "stop", "queue"]
MenuName = Literal["plus", "model", "effort", "more", "mode"]
QueueAction = Literal["process_now", "edit", "delete", "retry", "discard"]


class Attachment(TypedDict):
    """一张待发送的图片。"""
    key: str
    name: str
    path: str                                # 只用来显示
    src: str                                 # 缩小过的预览（data:）


class QuoteItem(TypedDict):
    key: str
    text: str
    reply: str


class MenuItem(TypedDict):
    key: str                                 # 空：一条分隔线
    title: str
    desc: str
    icon: str
    checked: bool
    number: int                              # 数字键直接选它；0 = 没有
    more: bool                               # 点了打开下一层菜单


class CommandRow(TypedDict):
    name: str
    desc: str
    source: Literal["builtin", "project", "mine", "plugin"]


class FileRow(TypedDict):
    name: str
    folder: bool
    hits: list[int]                          # 命中的字的下标


class QueueButton(TypedDict):
    action: QueueAction
    text: str
    tip: str
    primary: bool


class QueueRow(TypedDict):
    id: str
    quotes: list[str]                        # 引用（只给第一段）
    quoteCount: int
    body: str
    tip: str
    label: str
    tone: str                                # 状态字的颜色：CSS 变量名
    result: str
    note: str
    buttons: list[QueueButton]
    editing: bool
    text: str                                # 正在编辑时给全文，其余为空


class QueueView(TypedDict):
    paused: bool
    title: str
    state: str
    rows: list[QueueRow]
    done: list[QueueRow]


class ComposerOps:
    def composer(placeholder: str): "显示输入区"
    # 输入框
    def draft(n: int, text: str, was: str):
        """输入框改成 text。n 是第几版草稿，之后报上来的 typed 都带着它；was 是 Python 以为的原文——
        网页上比它多打的字留在后面，改完一定回一个 typed。"""
    def insert(text: str, block: bool, atEnd: bool): "插在光标处（可撤销）；block：前面不在行首就先换行"
    def focusInput(): ...
    def quotes(items: list[QuoteItem], full: bool): "引用卡，整份换掉；full：不能再加了"
    def images(items: list[Attachment]): "待发送的图片，整份换掉"
    # 底下一行
    def sendButton(state: SendState, tip: str): ...
    def plusButton(enabled: bool, tip: str): ...
    def modelButton(text: str, tip: str): ...
    def modeButton(text: str, tip: str, warn: bool): "text 为空：不显示"
    def openMenu(name: MenuName, title: str, note: str, items: list[MenuItem]): ...
    # 列表：都是对网页提问的回答，带着问的是什么，对不上（用户又接着打字了）就不用
    def commands(prefix: str, rows: list[CommandRow], more: int): "more：还有几条没列出来"
    def files(query: str, up: bool, rows: list[FileRow], more: int): "up：不在最上层，能返回上一级"
    def pickedFile(path: str): "选定了：@ 后面换成这个路径"
    # 排队面板
    def queue(view: QueueView | None): ...


class ComposerEvents:
    def typed(n: int, text: str): "输入框里的字变了（输入法选字期间不报，选定了才报）"
    def enter(): ...
    def sendClick(): ...
    def paste(): "要粘贴：剪贴板由 Python 读"
    def removeImage(key: str): ...
    def removeQuote(key: str): ...
    def composerHeight(h: int): "输入区占了页面底下多高"
    def inputMenu(x: int, y: int, selected: bool, empty: bool, undo: bool = False, redo: bool = False): "在文字框上点了右键。undo / redo：有没有可撤销、重做的"
    def askMenu(name: MenuName): ...
    def pickMenu(key: str): ...
    def askCommands(prefix: str): ...
    def runCommand(name: str): ...
    def newCommand(prefix: str): ...
    def askFiles(query: str, fresh: bool): "fresh：刚打出 @，从项目根开始"
    def pickFile(name: str): "列表里的一项（只有名字）；.. 是返回上一级"
    def queueAction(id: str, action: QueueAction): ...
    def queueSave(text: str): "正在编辑的那条改成 text"
    def queueCancel(): ...
    def queueResume(): ...


# ── 等用户点的卡（确认命令 / 改文件、提问、方案、钩子信任）──
#
# 每张卡一个只用一次的编号（id）：弹一次换一个。下面每个事件都带着它，Python 对不上当前显示着的卡就丢掉。

CardKind = Literal["command", "edit", "ask", "plan", "hooks_trust"]
CardAction = Literal["allow", "deny", "remember", "cancel", "revise", "approve", "enter", "view", "skip", "trust"]


class CardButton(TypedDict):
    key: str
    text: str
    number: int                              # 数字键直接按它；0 = 没有
    look: Literal["main", "danger", "plain"]
    tip: str
    enabled: bool


class HookRow(TypedDict):
    label: str
    name: str
    run: str


class PlanMode(TypedDict):
    key: str
    text: str
    tip: str
    on: bool


class AskTab(TypedDict):
    text: str
    state: Literal["", "cur", "done"]


class AskOption(TypedDict):
    label: str
    desc: str
    recommended: bool
    on: bool


class AskView(TypedDict):
    idx: int                                 # 第几题；事件里带回来，对不上（题已经换了）就不算
    question: str
    multi: bool
    tabs: list[AskTab]
    options: list[AskOption]
    other: str
    rev: int                                 # 「其他」框里的字是第几版：Python 换过就加一，旧版本打的字不收


class WaitCard(TypedDict):
    """画什么由 control/card_view.describe 算好。里面的字除了 plan 都按纯文本画。"""
    id: str
    kind: CardKind
    icon: str
    title: str
    badge: str
    danger: bool
    desc: str
    hint: str
    warn: bool                               # hint 是提醒
    placeholder: str                         # 意见框里的提示；空 = 没有意见框
    text: str                                # 意见框里已经写的
    buttons: list[CardButton]
    # 命令 / 改文件
    body: NotRequired[list[tuple[str, str]]] # 原文切成 [样式, 文字]，拼起来就是原文
    alert: NotRequired[bool]                 # 开头挂个警告
    stdin: NotRequired[str]
    rewrite: NotRequired[str]                # 参数被钩子改写过：第一行说明，后面是前后对照
    path: NotRequired[str]
    cwd: NotRequired[str]
    # 其余三种
    plan: NotRequired[str]                   # 方案正文，Markdown 转成的 HTML
    modes: NotRequired[list[PlanMode]]
    modeDesc: NotRequired[str]
    rows: NotRequired[list[HookRow]]
    more: NotRequired[str]
    ask: NotRequired[AskView]


class CardOps:
    def waitCards(cards: list[WaitCard], keyboard: bool):
        """等用户点的卡，整份换掉（空：都收起）。keyboard：新来的卡可以要键盘（用户没在别处打字）。"""


class CardEvents:
    def cardDrawn(id: str): "这张卡画出来了。等不到它就当没人能点，按没同意放掉"
    def cardPress(id: str, action: CardAction): "点了按钮或按了对应的键；enter：方案卡上的 Enter，是哪一项由 Python 定"
    def cardText(id: str, text: str): "意见框里的字变了（选字期间不报）"
    def planMode(id: str, mode: str): ...
    def askPick(id: str, q: int, k: int): "在第 q 题上选第 k 项"
    def askOther(id: str, rev: int, text: str): "「其他」框里的字变了"
    def askGo(id: str, q: int, to: int): "在第 q 题上切到第 to 题"
    def askNext(id: str, q: int): "在第 q 题上点了「下一题 / 提交」"


# ── 外壳才用的：画在网页里的弹窗和菜单，对话区底下那一行 ──
#
# 每弹一个一个只用一次的编号（id），下面每个 popup 开头的事件都带着它；对不上、不是最上面那层的 Python 都丢掉。
# 按钮、菜单项只有编号，代表什么由 Python 查自己存的那份（control/popups.py）。所有的字都按纯文本画。

class PopupButton(TypedDict):
    key: str
    text: str
    look: Literal["primary", "secondary", "danger", "text"]


class PopupField(TypedDict):
    """要填的框。"""
    label: str
    text: str
    placeholder: str
    multiline: bool                          # 多行：回车换行，Ctrl+回车才算交
    rows: int


class PopupItem(TypedDict):
    key: str                                 # 空：一条分隔线
    text: str
    shortcut: str                            # 只写给人看
    icon: str
    danger: bool                             # 图标用警示色
    checked: bool
    enabled: bool
    tip: str


# ── 表单：设置窗口，和自定义模型、命令、钩子三个编辑框（control/form_view.py 做，web_settings.py 收）──
#
# 也是弹窗的两种（kind 是 settings / form），编号、叠放、键盘都一样。填了什么留在网页里，点「保存」才一次交上来，只交动过的几项。

class FormOption(TypedDict):
    text: str
    value: str
    enabled: bool


class FormField(TypedDict):
    key: str
    kind: Literal["text", "secret", "lines", "folder", "bool", "pick", "parts"]      # lines 多行；folder 带「浏览」；pick 下拉框；parts 并排几块选一块
    label: str
    value: NotRequired[str]                  # secret 永远是空的：已经存着的密钥不发过来
    on: NotRequired[bool]                    # bool
    hint: NotRequired[str]                   # 框里的提示字
    note: NotRequired[str]                   # 框下面的说明
    unit: NotRequired[str]                   # 有它就排成一行：标签 框 单位
    options: NotRequired[list[FormOption]]
    height: NotRequired[int]
    mono: NotRequired[bool]
    off: NotRequired[bool]                   # 灰着，不能填
    gone: NotRequired[bool]                  # 现在用不上，不画
    filled: NotRequired[bool]                # secret：已经填过
    tail: NotRequired[str]                   # secret：末四位；太短的不给看


class FieldPatch(TypedDict, total=False):
    """选了某个值以后，别的框换成什么样。"""
    label: str
    hint: str
    note: str
    off: bool
    gone: bool


SetAction = Literal[
    "addModel", "editModel", "deleteModel", "revoke", "newCommand", "editCommand", "deleteCommand", "openMyCommands", "openProjectCommands",
    "newHook", "editHook", "deleteHook", "openMyHooks", "openProjectHooks", "rowOn", "rowOff",
    "newMemory", "editMemory", "deleteMemory", "keepMemory", "dropMemory", "newSchedule", "editSchedule", "deleteSchedule", "runSchedule",
    "installPlugin", "installPluginZip", "showPlugin", "updatePlugin", "deletePlugin", "browse", "roles", "logs", "config", "about", "addFolder", "dropFolder", "usage"]


class SetButton(TypedDict):
    what: SetAction
    text: str
    tip: str
    enabled: bool


class SetRow(TypedDict):
    """列表里的一行。key 由 Python 发，点了哪行只报它。"""
    key: str
    badge: str                               # 开头的小字：命令 / 文件
    name: str
    text: str
    tip: str
    where: str                               # 我的 / 本项目 / 全局 / 项目名
    whereTip: str
    state: str                               # 钩子上次运行的结果
    bad: bool                                # state 是没通过
    on: bool | None                          # 有开关的：开着没有
    buttons: list[SetButton]


class SetGroup(TypedDict):
    title: str
    rows: list[SetRow]


class SetList(TypedDict):
    name: Literal["models", "rules", "commands", "hooks", "folders", "schedules", "memories", "plugins"]
    errors: list[str]
    empty: str                               # 一行都没有时的话
    groups: list[SetGroup]


class SetBlock(TypedDict):
    kind: Literal["title", "note", "card", "field", "buttons", "list", "usage"]     # usage：翻到那一页才要（settingsDo usage），Python 回 settingsUsage
    text: NotRequired[str]                   # title、note、card 的标题
    hint: NotRequired[str]                   # card 标题下面那行
    note: NotRequired[str]                   # card 最底下那行
    fields: NotRequired[list[FormField]]     # card、field
    buttons: NotRequired[list[SetButton]]
    table: NotRequired[SetList]              # list


class UsageRange(TypedDict):
    key: str
    text: str


class UsageTile(TypedDict):
    name: str
    text: str
    tip: str


class UsageBar(TypedDict):
    at: str                                  # 哪天 / 哪几天
    text: str
    tall: float                              # 最高的那根是 1


class UsageRow(TypedDict):
    name: str
    tip: str
    cells: list[str]


class UsageTable(TypedDict):
    title: str
    heads: list[str]                         # 名字那一列之后的
    rows: list[UsageRow]
    more: str


class UsageView(TypedDict):
    range: str
    ranges: list[UsageRange]
    empty: str                               # 一次都没有时的话；空的是有
    tiles: list[UsageTile]
    chart: str
    bars: list[UsageBar]
    tables: list[UsageTable]
    notes: list[str]


class SetPage(TypedDict):
    title: str
    icon: str
    blocks: list[SetBlock]


class SetLink(TypedDict):
    what: SetAction
    text: str
    icon: str
    tip: str


class PopupView(TypedDict):
    id: str
    kind: Literal["dialog", "sheet", "menu", "picture", "settings", "form"]     # sheet：带标题栏和底栏的大框（看全文、编辑固定限制）；picture：看大图
    title: NotRequired[str]
    buttons: NotRequired[list[PopupButton]]
    focus: NotRequired[str]                  # 默认按钮：一打开焦点在它上面（有框的在框里）
    danger: NotRequired[bool]                # 危险操作：回车一律等于取消
    # 弹窗
    tone: NotRequired[Literal["info", "success", "warning", "error"]]
    glyph: NotRequired[str]                  # 图标；空 = 不要图标那一列
    text: NotRequired[str]                   # 正文；sheet 里是那一整段长文字
    info: NotRequired[str]
    infoTip: NotRequired[str]
    bullets: NotRequired[list[tuple[str, str]]]      # [说明, 路径]，路径画成等宽字、垫底色
    banner: NotRequired[str]                 # 输入框上方的琥珀色提醒
    detail: NotRequired[str]                 # 灰底等宽框里的路径、报错
    detailLabel: NotRequired[str]
    copyable: NotRequired[bool]              # 给「复制」：dialog 复制 detail，sheet 复制 text
    footnote: NotRequired[str]
    stacked: NotRequired[bool]               # 按钮竖着排
    field: NotRequired[PopupField]
    note: NotRequired[str]                   # 框底下的一行：字数、没存成的原因
    check: NotRequired[str]                  # 按钮上方一个勾选框，写着什么
    # 菜单
    items: NotRequired[list[PopupItem]]
    x: NotRequired[int]
    y: NotRequired[int]
    right: NotRequired[bool]                 # 右上角贴着 (x, y)，不是左上角
    # 表单
    foot: NotRequired[str]                   # 底栏左边那行说明；note 有字时换成 note
    fields: NotRequired[list[FormField]]     # form
    blocks: NotRequired[list[SetBlock]]      # form：不是一栏栏的框，是说明、列表和按钮（附加目录）
    swaps: NotRequired[dict[str, dict[str, dict[str, FieldPatch]]]]      # 哪一项 → 选了什么 → 别的哪几项换成什么样
    pages: NotRequired[list[SetPage]]        # settings
    page: NotRequired[int]                   # 打开时在第几页
    links: NotRequired[list[SetLink]]


class OuterOps:
    def popup(view: PopupView): "弹在最上面"
    def popupGone(id: str): "收起"
    def popupNote(id: str, note: str, bad: bool, ok: bool): "框底下那行改成 note；bad：是提醒；ok：能不能交"
    def fieldDo(what: Literal["undo", "redo", "cut", "copy", "paste", "selectAll"], text: str): "刚才点了右键的那个文字框做这件事；text：要粘贴的字"
    def popupPicture(id: str, src: str, width: int, height: int): "大图画好了，照多大摆；src 是空的：打不开"
    def footer(project: str, tip: str, usage: str, usageTip: str): "对话区底下那一行：当前项目（点了弹菜单）、用量"
    def searchBar(): "打开、收起对话内搜索那一条（搜和数都在网页里）"
    # 表单
    def formSecret(id: str, key: str, text: str): "点了眼睛要的那一个密钥"
    def formSet(id: str, key: str, text: str): "这一项换成 text（选好的文件夹）"
    def formBad(id: str, keys: list[str]): "这几项填得不对：标出来，翻到第一个那儿"
    def settingsList(id: str, table: SetList): "设置里的一张列表整份换掉"
    def settingsUsage(id: str, view: UsageView): "用量统计数好了"


class OuterEvents:
    def popupDrawn(id: str): "画出来了。等不到它，Python 就当没人能点，按取消算"
    def popupPress(id: str, key: str, text: str): "按了按钮、选了菜单里的一项；text：框里现在的字"
    def popupEnter(id: str, on: str, text: str): "按了回车，on 是焦点所在的按钮（空：不在按钮上）。算哪个由 Python 定"
    def popupClose(id: str): "按了 Esc、点了 ×、点在菜单外面"
    def popupText(id: str, text: str): "框里的字变了（选字期间不报）"
    def popupCheck(id: str, on: bool): "底下的勾选框勾上、取消"
    def popupCopy(id: str): "复制路径 / 报错 / 全文：复制的是 Python 自己那份"
    def fieldCopied(text: str): "fieldDo 的剪切、复制拿到的字"
    def projectMenu(): ...
    def debug(): "按了 F12"
    # 表单
    def formSave(id: str, values: dict[str, str | bool]): "点了「保存」：动过的几项。没动过的密钥不在里面，空的是要清掉"
    def formReveal(id: str, key: str): "点了眼睛：要看这一个密钥"
    def settingsDo(id: str, what: SetAction, key: str = ""): "点了设置里的一个按钮；key：哪一行、哪一项"
