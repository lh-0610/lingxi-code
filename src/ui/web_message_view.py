"""网页版消息区：QWebEngineView + web/messages.{css,js}，对外接口和 MessageView 一样。

主窗口里网页铺满整个内容区、垫在最底层，还是 Qt 的面板浮在上面；这个控件在布局里只占着对话区那块地方。

页面是 React + TypeScript，源码在仓库根的 web/src/messages，由 scripts/web_build.py 构建成这两个文件；
两边来回的消息定义在 web_protocol.py。

`python main.py --web-chat`（或环境变量 LINGXI_WEB_CHAT=1）才用它，默认仍是 message_view.MessageView。

分工：**Python 定，网页画**。工具成败、参数摘要、恢复说明拆分、Markdown 预处理这些规则都用现成的
函数（mv_tool_cards / mv_turns / web_markdown），不在网页里重写一份；网页只管画、展开收起、
走秒、贴底跟随、搜索高亮。

通信：Python 把操作攒成一批 JSON 经 QWebChannel 发过去（_Channel.ops），网页的点击经
_Channel.post 发回来。页面没加载好之前的操作先排队，加载好了一次送出。

安全：回复正文是模型写的，等于不可信输入，进了网页就多了脚本注入这条路。四层挡着——
Markdown 阶段原始 HTML 当文字；网页端按标签 / 属性白名单重建；CSP 只放行带 nonce 的那一段脚本、
不许任何网络请求；页面本身禁止导航和开新窗口，请求拦截器只放 data:。
"""
import base64
import functools
import json
import re
import secrets
import time
import traceback
from contextlib import contextmanager
from pathlib import Path

from PySide6.QtCore import QEvent, QFile, QIODevice, QPoint, QSize, Qt
from PySide6.QtGui import QColor, QKeyEvent, QPainter
from PySide6.QtWidgets import QApplication, QScrollBar, QVBoxLayout, QWidget

from .. import pictures
from ..loop import QUEUED, Object, Signal, Timer
from ..paths import logger
from . import mv_base as _mb
from . import mv_tool_cards as _tc
from ._base import BASE_DIR
from .fonts import MONO_CSS, UI_CSS
from .helpers import open_with_default_app, reveal_in_folder, strip_leading_emoji
from .mv_turns import QUEUE_HINT, QUEUE_HINT_AFTER_S, _notice_tone, _split_recovery_text, waiting_phase
from .theme import THEMES, active_theme
from .theme import color as theme_color
from . import web_thumbs
from .web_protocol import CardOps, CardView, ComposerOps, HeaderOps, OuterOps, PanelOps, ShellOps, SideOps

_ASSETS = Path(__file__).with_name("web")
_ICONS = {
    "copy": _mb.SVG_COPY, "refresh": _mb.SVG_REFRESH, "undo": _mb.SVG_UNDO, "fork": _mb.SVG_FORK,
    "pen": _mb.SVG_PEN, "bookmark": _mb.SVG_BOOKMARK, "right": _mb.SVG_CHEVRON_RIGHT,
    "down": _mb.SVG_CHEVRON_DOWN, "anchor": _mb.SVG_ANCHOR, "star": _mb.SVG_STAR,
    "terminal": _mb.SVG_TERMINAL, "search": _mb.SVG_SEARCH, "file": _mb.SVG_FILE, "tool": _mb.SVG_TOOL,
    "globe": _mb.SVG_GLOBE, "clipboard": _mb.SVG_CLIPBOARD, "question": _mb.SVG_QUESTION,
}
_ICON_NAME = {svg: name for name, svg in _ICONS.items()}
# 清空消息区时不能跟着丢的：窗口的摆法、侧栏、顶栏、右侧面板、输入区、等用户点的卡和弹窗
_NOT_MESSAGES = {n for part in (ShellOps, SideOps, HeaderOps, PanelOps, ComposerOps, CardOps, OuterOps) for n in vars(part) if not n.startswith("_")}


@functools.cache
def _file_icons() -> dict:
    """空白页、菜单、文件列表、确认卡、侧栏和顶栏用的图标：程序自带的 icons/*.svg，名字就是文件名。"""
    names = ("code_lucide", "file_text_lucide", "sparkles_lucide", "wand-sparkles", "folder_open_lucide", "scan-search",
             "flask-conical", "file-pen", "image_lucide", "folder_lucide", "plus_lucide", "copy_lucide", "trash_lucide",
             "circle-help", "clipboard-list", "anchor", "check", "triangle-alert",
             "book-open", "book", "square-pen", "search", "chevron-right-sm", "chevron-down-sm", "ellipsis", "settings_lucide",
             "terminal", "panel-left", "undo-2", "lock", "unlock", "user", "moon", "sun", "globe", "panel-right",
             "refresh_cw_lucide", "square-stop", "circle_lucide", "id_card_lucide", "rotate_ccw_lucide",
             "bot", "smartphone", "logs_lucide", "info_lucide")
    return {f"{n}.svg": Path(BASE_DIR, "icons", f"{n}.svg").read_text(encoding="utf-8") for n in names}


@functools.cache
def _dialog_icons() -> dict:
    """弹窗标题旁边那个图标：和 Qt 弹窗同一组路径。"""
    from .dialogs import _GLYPHS
    return {f"dlg-{name}": f'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="{2.2 if name == "check" else 2}" '
                           f'stroke-linecap="round" stroke-linejoin="round">{body}</svg>' for name, body in _GLYPHS.items()}


_STREAM_MS = 40              # 流式正文最多这么久刷一次
_WARM_MS = 1500                  # 页面好了以后过多久备好排版用的库
_LIVE_HIGHLIGHT_MAX = 8000   # 还在写的那一截超过这么长就先不着色，写完再上
_MAX_CRASHES = 3


def from_qt(img):
    """Qt 的图 → 字节。空的是 None。"""
    from PySide6.QtCore import QBuffer, QIODevice
    if img.isNull():
        return None
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG", 80)
    return bytes(buf.data())


def _data_url(img) -> str:
    """Qt 的图标、小图 → data: 地址。"""
    raw = from_qt(img)
    return "data:image/png;base64," + base64.b64encode(raw).decode("ascii") if raw else ""


def to_qt(picture):
    """路径、字节、PIL 图 → QPixmap。"""
    from PySide6.QtGui import QPixmap
    if isinstance(picture, str):
        return QPixmap(picture)
    pm = QPixmap()
    if not isinstance(picture, bytes):
        import io
        out = io.BytesIO()
        picture.save(out, "PNG")
        picture = out.getvalue()
    pm.loadFromData(picture)
    return pm


# ── 页面与通道 ────────────────────────────────────────────────

class _FreshEdge(QWidget):
    """窗口拖大时盖在新露出来的边上，画成页面的底色。

    网页的画面要过一两帧才跟上窗口，这段时间里新露出来的地方是黑的（QtWebEngine 自己填的，设页面底色、里面
    那层的清屏色都管不到，实测）：顶栏右边、侧栏底下会闪黑条。等网页说新大小画出来了（painted）再收起。"""

    LATE_MS = 40                 # 网页说画好了到真上屏还差一两帧
    GIVE_UP_MS = 1000            # 窗口被挡住时网页不画、也就不报：不一直盖着

    def __init__(self, view, host):
        super().__init__(host)
        self._view = view
        self._drawn = host.size()            # 网页画到多大了
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.hide()
        self._over = Timer(self, singleShot=True, interval=self.GIVE_UP_MS)
        self._over.timeout.connect(lambda: self._settle(self.parentWidget().size()))

    def host_resized(self, size):
        self.setGeometry(0, 0, size.width(), size.height())
        if size.width() <= self._drawn.width() and size.height() <= self._drawn.height():
            self._drawn = size               # 只变小：露不出新的地方。之后再拖大，这么大以内的都还得重画
            self.hide()
            return
        self._drawn = self._drawn.boundedTo(size)
        self.show()
        self._over.start()

    def painted(self, width, height):
        Timer.singleShot(self.LATE_MS, self, lambda: self._settle(QSize(width, height)))

    def _settle(self, size):
        self._drawn = size.boundedTo(self.size())
        self.update()
        if self._drawn == self.size():
            self._over.stop()
            self.hide()

    def paintEvent(self, _event):
        w, h, dw, dh = self.width(), self.height(), self._drawn.width(), self._drawn.height()
        side = self._view.side_width()
        p = QPainter(self)
        page, panel = QColor(theme_color("mv_view_bg")), QColor(theme_color("sidebar_bg"))
        right = self._view.right_width()
        if dw < w:
            p.fillRect(dw, 0, w - dw, h, page)
            p.fillRect(max(dw, w - right), 56, w, h, panel)
            p.fillRect(dw, 55, w - dw, 1, QColor(theme_color("header_border")))
        if dh < h:
            p.fillRect(0, dh, w, h - dh, page)
            p.fillRect(w - right, dh, right, h - dh, panel)
            p.fillRect(0, dh, side, h - dh, QColor(theme_color("sidebar_bg")))
            p.fillRect(side - 1, dh, 1 if side else 0, h - dh, QColor(theme_color("sidebar_border")))
        p.end()


class PagePart(Object):
    """网页里的一块（侧栏、顶栏、右侧面板）在 Python 这边的一半：每样东西发过什么记着，没变就不再发，页面重来照着再发一遍。"""

    def __init__(self, view, window):
        super().__init__(view)
        self._view, self._w = view, window
        self._shown = {}                 # 操作名 → 上次发的

    def show(self, *op):
        if self._shown.get(op[0]) != op:
            self._shown[op[0]] = op
            self._view._send(*op)

    def restore(self):
        for op in self._shown.values():
            self._view._send(*op)


def _page_html() -> str:
    """整页内容拼成一段：样式内联，脚本带一次性 nonce（CSP 只认它，正文里混进来的脚本跑不了）。

    页面的样子在 web/page.html，外壳（electron/main.js 的 pageHtml）照同一份拼，两边的 CSP 要一样。"""
    qwc = QFile(":/qtwebchannel/qwebchannel.js")
    qwc.open(QIODevice.ReadOnly)
    script = bytes(qwc.readAll()).decode("utf-8") + "\n" + (_ASSETS / "messages.js").read_text(encoding="utf-8")
    nonce = secrets.token_urlsafe(16)
    parts = {
        "csp": f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; img-src data:",
        "css": (_ASSETS / "messages.css").read_text(encoding="utf-8"), "nonce": nonce,
        "script": script.replace("</script", "<\\/script"),       # 内联进 <script>：脚本里的字符串不能提前把标签关掉
    }
    page = (_ASSETS / "page.html").read_text(encoding="utf-8").strip()
    return re.sub(r"\{\{(\w+)\}\}", lambda m: parts[m.group(1)], page)


# ── 一次工具调用、一张结果卡在 Python 这边的状态 ──────────────────

class _Tool:
    """成败判断和 Qt 版共用同一份规则：逐行推来的命令输出以退出码为准（_command_outcome 原样借用）。"""

    _command_outcome = _tc.ToolCallCard._command_outcome

    def __init__(self, tid, name, live):
        self.id, self.name = tid, name
        self._running = live
        self._chunks = 0
        self._held = None
        self.tone = self.status_text = self.doc = ""

    def is_running(self):
        return self._running


class WebResultCard(Object):
    """结果卡：接口同 result_card.ResultCard（四个信号、view、set_continue_busy、mark_continued）。"""

    view_diff_requested = Signal(object)
    view_output_requested = Signal(object)
    continue_requested = Signal(object)
    open_file_requested = Signal(object, str)

    def __init__(self, view: dict, parent=None):
        super().__init__(parent)
        self.view = dict(view or {})
        self.id = ""
        self._owner = None

    def _button(self, text, enabled):
        if self._owner is not None:
            self._owner._send("cardButton", self.id, text, enabled)

    def set_continue_busy(self, busy):
        self._button("正在继续…" if busy else "继续任务", not busy)

    def mark_continued(self):
        self._button("已继续", False)


_CARD_KEYS = tuple(k for k in CardView.__annotations__ if k != "resume_lines")     # 发给网页的就是协议里写的那几项


# ── 消息区 ────────────────────────────────────────────────────

class WebMessageView(QWidget):
    semantic_html = True              # 宿主的 _md_to_html 据此改出语义化 HTML
    result_card_class = WebResultCard
    side_place = None                 # 侧栏的占位控件；窗口按钮占多宽由顶栏给
    buttons_width = 0

    image_clicked = Signal(object)               # QPixmap：Qt 版的窗口拿去放大
    file_clicked = Signal(str)
    file_link_clicked = Signal(str)
    user_edit_requested = Signal(int)
    user_rewind_requested = Signal(int)
    user_fork_requested = Signal(int)
    user_save_command_requested = Signal(int)
    quote_requested = Signal(str)
    toast_requested = Signal(str)
    suggestion_picked = Signal(str)   # 空白页上点了一条建议
    settings_requested = Signal()
    content_lost = Signal()           # 渲染进程没了、页面重新加载：宿主要重画一遍
    page_lost = Signal(str)           # 页面没了、不会自己再重来（反复崩、加载不出来）：参数是原因
    ready = Signal()

    def __init__(self, parent=None, host=None):
        """host：网页铺满它、放在最底层，这个控件自己只在布局里占着对话区那块地方（鼠标穿过去），搜索框、
        提示、遮罩照旧按它定位；不给就是网页装在这个控件里（测试、单独用）。"""
        super().__init__(parent)
        from .web_markdown import to_html
        self.render_markdown = to_html
        self.replaying = False
        self.composer = None              # 同一页里的输入区（web_composer.WebComposer），宿主要才有
        self.sidebar = self.header = self.panels = None    # 同一页里的侧栏、顶栏、右侧面板（web_sidebar / web_header / web_panels），同上
        self.popups = None                # 弹窗和菜单（web_popups），只有外壳里才画在网页上
        self.bottom_inset = 0             # 输入区占了底下多高
        self.meta_provider = None
        self._queue = []
        self._ready = False
        self._crashes = []
        self._warm = False
        self._seq = 0
        self._suggestions = []
        self._reset_state()

        self._host = host
        self._edges = None                # 对话区离窗口四边多远
        self._placed = None               # 上次告诉网页的摆法
        self._placing = False             # 这一轮过完要说一次
        self.seq = 0                      # 说过几次摆法
        self.strip = 0                    # 窗口最上面那一条动过几次（侧栏、窗口按钮、顶栏按钮）
        self.lost = False                 # 页面没了、不会自己再重来
        self.view = self._open_page(host or self)
        if host is None:
            lay = QVBoxLayout(self)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.addWidget(self.view)
        else:
            self.setAttribute(Qt.WA_TransparentForMouseEvents)
            self.view.setGeometry(host.rect())
            self._edge = _FreshEdge(self, host)
            self._edge.lower()
            self.view.lower()                # 网页在最底下，盖边的在它上面，Qt 的面板又在上面
            host.installEventFilter(self)

        # 宿主照旧看滚动条决定要不要露「回到底部」：放一根看不见的，数值跟着网页走
        self._bar = QScrollBar(Qt.Vertical, self)
        self._bar.hide()
        self._flush_timer = Timer(self, singleShot=True, interval=0)
        self._flush_timer.timeout.connect(self._flush)
        self._stream_timer = Timer(self, singleShot=True)
        self._stream_timer.timeout.connect(self._paint_stream)
        self._stream_cost = 0.0
        self._closed = False
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)
            web_thumbs.relay().made.connect(self._on_thumb)
        self.apply_theme()
        self._load()

    # ── 页面画在哪、怎么连：这几个是 QtWebEngine 的（web_page_qt），外壳那版（shell_view）整个换掉 ──
    def _open_page(self, parent) -> QWidget:
        """建好页面，返回铺在窗口上的那个控件。"""
        from . import web_page_qt
        view, self._page, self._channel = web_page_qt.open_page(parent, self)
        # 排队处理，不在通道的调用里直接做：有的操作会弹对话框（嵌套事件循环），堵在里面的话
        # 对话框开着时网页发来的消息一条也到不了（实测）
        self._channel.posted.connect(self._on_post, QUEUED)
        self._page.loadFinished.connect(self._on_loaded)
        self._page.renderProcessTerminated.connect(self._on_crash)
        return view

    def _load(self):
        self._ready = False
        self._page.loading = True
        self._page.setHtml(_page_html())

    def _put(self, raw):
        """一批操作（JSON）送给网页。"""
        self._channel.ops.emit(raw)

    def _drop_page(self):
        from . import web_page_qt
        self._page.loadFinished.disconnect(self._on_loaded)
        self._page.renderProcessTerminated.disconnect(self._on_crash)
        web_page_qt.drop_page(self._page, self.view)

    def _paint_behind(self, color):
        """页面还没画出来时露的底色。"""
        self._page.setBackgroundColor(color)

    def edit_field(self, what):
        """刚才点了右键的那个文字框撤销、剪切、粘贴……：交给浏览器自己的命令。what 是 QWebEnginePage.WebAction 里的名字。"""
        from PySide6.QtWebEngineCore import QWebEnginePage
        self._page.triggerAction(QWebEnginePage.WebAction[what])

    def can_paste(self) -> bool:
        mime = QApplication.clipboard().mimeData()
        return mime is not None and (mime.hasText() or mime.hasImage() or mime.hasUrls())

    # ── 加载、排队、恢复 ──
    def _on_loaded(self, ok):
        loading, self._page.loading = self._page.loading, False
        if loading:
            if not ok:
                logger.error("网页版消息区加载失败")
                self.lost = True
                self.page_lost.emit("页面加载失败")
        elif ok:
            # 不是我们发起的却加载成了：页面被换掉了（跳 about:blank 时 Qt 不问 acceptNavigationRequest，
            # 实测）。没加载成的是被拦下的跳转，页面还在，不用管
            logger.error("网页版消息区的页面被换掉了，重新加载")
            self._queue.clear()
            self._recover()

    def _on_crash(self, status, code):
        now = time.monotonic()
        self._crashes = [t for t in self._crashes if now - t < 60] + [now]
        logger.error(f"消息区渲染进程退出（{status}，代码 {code}），第 {len(self._crashes)} 次")
        self._ready = False
        if len(self._crashes) > _MAX_CRASHES:
            self.lost = True
            self.page_lost.emit("页面反复崩溃")
            return                       # 一分钟里反复崩：不再重来，免得刷屏
        self._queue.clear()
        Timer.singleShot(0, self, self._recover)

    def reload(self):
        """用户要求重来：崩过几次从头数。"""
        self._crashes.clear()
        self._queue.clear()
        self._recover()

    def _recover(self):
        self.lost = False
        self._load()
        self._send_theme()
        if self._placed is not None:
            self._send_layout()
        for part in (self.sidebar, self.header, self.panels, self.composer, self.popups):
            if part is not None:
                part.restore()
        self.content_lost.emit()

    # ── 铺满窗口时：网页跟着窗口大小，对话区摆在哪由这个控件在 Qt 布局里的位置说了算 ──
    def eventFilter(self, obj, event):
        if obj is self._host and event.type() == QEvent.Resize and not self._closed:
            self.view.setGeometry(self._host.rect())
            self._edge.host_resized(event.size())
            self.place_soon()
        return False

    def side_width(self) -> int:
        side = self.side_place
        return 0 if side is None or side.isHidden() else side.width()

    def right_width(self) -> int:
        return 0 if self.panels is None else self.panels.taken()

    def moveEvent(self, event):
        super().moveEvent(event)
        self.place_soon()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.place_soon()

    def showEvent(self, event):
        super().showEvent(event)
        self.place_soon()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.place_soon()

    def place_soon(self):
        """有占位控件动了：这一轮过完说一次。布局是一个个摆的，摆到一半就说会先说错一次、闪一下；画面是
        这之后才画，不会晚一帧。"""
        if not self._placing and self._host is not None:
            self._placing = True
            Timer.singleShot(0, self, self.tell_layout)

    def tell_layout(self):
        """哪块区域换了地方就告诉网页，当场送出去。先让布局摆完：等它自己来就多错开一帧。"""
        self._placing = False
        if self._host is None or self._closed:
            return
        if self._host.layout() is not None:
            self._host.layout().activate()
        shown = not self.isHidden()
        if shown:                            # 放大浏览器时藏着、不参加布局：留着原来的位置
            at, size = self.mapTo(self._host, QPoint(0, 0)), self._host.size()
            self._edges = {"left": at.x(), "top": at.y(), "right": size.width() - at.x() - self.width(),
                           "bottom": size.height() - at.y() - self.height()}
        if self._edges is None:
            return
        placed = (self._edges, shown, self.side_width(), self.buttons_width, *(self.panels.places() if self.panels else (None, None)))
        if placed != self._placed:
            if self._placed is None or placed[2:4] != self._placed[2:4]:
                self.strip += 1
            self._placed = placed
            self.seq += 1
            self._send_layout()
            self._flush()
        if self.panels is not None:
            self.panels.aim()

    def _send_layout(self):
        self._send("layout", self.strip, *self._placed[:4], self.seq, *self._placed[4:])

    def shutdown(self):
        """退出前当场拆掉，别留给解释器收尾。"""
        if self._closed:
            return
        self._closed, self._ready = True, False
        self._queue.clear()
        self._flush_timer.stop()
        self._stream_timer.stop()
        self._drop_page()

    def _send(self, *op):
        if self._closed or self.lost:
            return                           # 页面没了：重新加载时从头发一遍，攒着只会越积越多
        q = self._queue
        if q and op[0] in ("thinkText", "toolOut") and q[-1][0] == op[0] and q[-1][1:-1] == list(op[1:-1]):
            q[-1][-1] += ("\n" if op[0] == "toolOut" else "") + op[-1]     # 连着来的同类小段并成一条
            return
        q.append(list(op))
        if self._ready and not self._flush_timer.isActive():
            self._flush_timer.start()

    def _flush(self):
        if self._ready and self._queue:
            batch, self._queue = self._queue, []
            self._put(json.dumps(batch, ensure_ascii=False, default=str))

    def _next_id(self, prefix):
        self._seq += 1
        return f"{prefix}{self._seq}"

    def _reset_state(self):
        self._has_round = self._has_user = False
        self._user_text = ""
        self._turn_live = False
        self._stream = None              # 正在流式的正文：[id, 全文, 已写定到哪]
        self._think_open = self._waiting = False
        self._tool = None
        self._recovery_title = None      # 上一块就是恢复说明时，它的标题（再来一条并进去）
        self._step_key = None
        self._steps = []                 # 画过的步骤分段 (步号, 步骤名)
        self._tools, self._images, self._callbacks, self._cards, self._md = {}, {}, {}, {}, {}
        web_thumbs.forget(getattr(self, "_thumbs", ()))
        self._thumbs = {}                # 还没画好的缩略图：第几件 → (哪次工具调用, 图的编号)
        self._find_cb = None

    # ── 宿主当 QScrollArea 用的那几样 ──
    def viewport(self):
        return self

    def verticalScrollBar(self):
        return self._bar

    def setVerticalScrollBarPolicy(self, _policy):
        pass

    def scroll_to_end(self):
        self._send("toEnd")
        self._bar.setValue(self._bar.maximum())

    def scroll_to_step(self, n, title="") -> bool:
        if not any(k == n for k, _t in self._steps):
            return False
        self._send("toStep", n, title or "")
        return True

    @contextmanager
    def batch(self):
        yield                            # 一批操作本来就是一次送过去、只排一次版

    # ── 主题 ──
    def apply_theme(self, _extra_qss=""):
        if self._closed:
            return
        self._paint_behind(QColor(theme_color("mv_view_bg")))
        self._send_theme()

    def _send_theme(self):
        from .syntax_highlight import TOKEN_BY_CATEGORY
        pal = THEMES[active_theme()]
        css = {k.replace("_", "-"): v for k, v in pal.items()
               if k.startswith(("mv_", "md_", "chat_scroll_", "scroll_btn_", "input_", "send_", "badge_done_", "badge_warn_", "ask_",
                                "sb_", "kb_", "sidebar_", "header_b", "dlg_", "menu_"))
               and isinstance(v, str)}
        css.update({k.replace("_", "-"): pal[k] for k in ("warn", "ai_label", "del_btn_hover_bg", "text", "text_dim", "history_label",
                                                         "scrollbar_handle", "scrollbar_handle_hover", "win_bg", "text_subtle",
                                                         "new_chat_bg", "history_active_bg", "history_active_border", "history_active_text",
                                                         "history_hover_bg", "badge_run_text", "think_on_bg", "footer")})
        css.update({f"tok-{cat}": pal[token] for cat, token in TOKEN_BY_CATEGORY.items()})
        css.update({"scheme": active_theme(), "sans": UI_CSS, "mono": MONO_CSS, "column": f"{_mb.COLUMN_MAX}px",
                    "side": f"{_mb.COLUMN_SIDE}px", "gutter": f"{_mb.GUTTER}px"})
        self._send("setup", {"css": css, "icons": _ICONS | _file_icons() | _dialog_icons(), "hint": QUEUE_HINT, "hintAfter": QUEUE_HINT_AFTER_S,
                             "clockAfter": _tc.ToolCallCard.CLOCK_AFTER_S})

    # ── 空白页 ──
    def show_welcome(self, title, lines, suggestions, setup):
        """没有消息时画的欢迎页；suggestions 是 [(图标文件, 完整文字, 窄窗口的短文字)]。clear 之后就没了。"""
        self._suggestions = [text for _icon, text, _short in suggestions]
        self._send("welcome", {"title": title, "lines": list(lines), "setup": setup, "suggestions": [
            {"icon": icon, "text": text, "short": short} for icon, text, short in suggestions]})

    def _got_suggest(self, index):
        if 0 <= index < len(self._suggestions):
            self.suggestion_picked.emit(self._suggestions[index])

    def _got_openSettings(self):
        self.settings_requested.emit()

    def _got_escape(self):
        QApplication.sendEvent(self.window(), QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))

    # ── 清空 / 轮次 ──
    def clear(self):
        setup = [op for op in self._queue if op[0] == "setup"][-1:]
        # 还没送出去的内容反正要清掉；别处的不归这儿清
        self._queue = setup + [op for op in self._queue if op[0] in _NOT_MESSAGES]
        self._reset_state()
        self._stream_timer.stop()
        self._send("clear")

    def add_user_turn(self, text=""):
        self._end_blocks()
        self._send("user")
        self._has_round = self._has_user = True
        self._user_text = ""
        self._turn_live = False
        self._step_key = None
        self._recovery_title = None
        if text:
            self.append_user_text(text)

    def _need_user(self):
        if not self._has_user:
            self.add_user_turn()

    def append_user_text(self, text):
        from .quotes import split_leading_quotes
        self._need_user()
        self._user_text = text or ""
        quotes, rest = split_leading_quotes(self._user_text)
        parts, pos = [], 0               # @文件 单独标出来，其余是纯文本
        rest = rest.strip("\r\n")
        for m in re.finditer(r"(?<!\S)@[^\s@]+", rest):
            parts += [[0, rest[pos:m.start()]], [1, m.group(0)]]
            pos = m.end()
        parts.append([0, rest[pos:]])
        self._send("userText", quotes, [p for p in parts if p[1]])

    def append_user_command(self, label, full_text):
        self._need_user()
        name, _sep, args = (label or "").partition(" ")
        self._send("userCommand", name, args, full_text or "")

    def add_user_actions(self, index):
        if self._has_user:
            self._send("userActions", index)

    def start_assistant(self, model_name=""):
        self._end_blocks()
        live = not self.replaying
        mode = ""
        if live and self.meta_provider is not None:
            try:
                mode = (self.meta_provider() or {}).get("mode", "")
            except Exception:
                mode = ""
        self._has_round = True
        self._turn_live = live
        self._recovery_title = None
        self._send("turn", model_name, mode, live)

    def _end_blocks(self):
        self.remove_waiting()
        self._end_body()
        self._close_think()
        self._end_tool()

    def end_run(self):
        self._end_blocks()
        self._send("endRun")

    def collapse_answered(self):
        self._send("collapse")

    # ── 正文 ──
    def _append_body(self, text):
        self._before_block(end_body=False)
        if self._stream is None:
            self._stream = [self._next_id("b"), "", 0]
        self._stream[1] += text
        if not self._stream_timer.isActive():
            # 渲染一次要多久就按比例放慢，长回复也不会占满主线程
            self._stream_timer.start(max(_STREAM_MS, int(self._stream_cost * 4000)))

    def _paint_stream(self):
        if self._stream is None:
            return
        from .web_markdown import stable_cut
        t0 = time.perf_counter()
        bid, text, done = self._stream
        cut = stable_cut(text, done)
        fixed = self.render_markdown(text[done:cut]) if cut > done else ""
        tail = text[cut:]
        self._stream[2] = cut
        self._send("stream", bid, fixed,
                   self.render_markdown(tail, highlight=len(tail) < _LIVE_HIGHLIGHT_MAX) if tail.strip() else "")
        self._stream_cost = time.perf_counter() - t0

    def _end_body(self):
        """正文这一段结束了（来了别的块、停止、报错）：没走 finalize 的也按整段重渲染一次再定下来。"""
        if self._stream is None:
            return
        self._stream_timer.stop()
        bid, text, _done = self._stream
        self._stream = None
        if text.strip():
            self._send("final", bid, self.render_markdown(text))
            self._md[bid] = text

    def finalize_markdown(self, html, md=None):
        self._close_think()
        self._stream_timer.stop()
        bid = self._stream[0] if self._stream else self._next_id("b")
        self._stream = None
        self._recovery_title = None
        self._send("final", bid, html)
        if md:
            self._md[bid] = md

    def _before_block(self, *, end_body=True, end_think=True, end_tool=True):
        """来了新的一块：收掉等待指示，再按这一块的种类收正文 / 思考 / 工具（收哪些同 AssistantTurn）。"""
        self.remove_waiting()
        if end_body:
            self._end_body()
        if end_think:
            self._close_think()
        if end_tool:
            self._end_tool()
        self._recovery_title = None

    # ── 思考 ──
    def _think_start(self):
        self._before_block()
        self._think_open = True
        self._send("think")

    def _close_think(self):
        if self._think_open:
            self._think_open = False
            self._send("thinkEnd")

    # ── 工具 ──
    def _tool_start(self, name, detail):
        self._before_block()
        t = self._tool = _Tool(self._next_id("t"), name, self._turn_live)
        self._tools[t.id] = t
        icon = "star" if any(k in name for k in ("步骤", "step")) else _ICON_NAME.get(_mb._tool_icon(name), "tool")
        kind = _tc._tool_kind(name)
        self._send("tool", t.id, {
            "name": name, "verb": _tc._tool_verb(name), "kind": kind, "icon": icon, "live": self._turn_live,
            "alone": kind == "edit" or name in _tc._DOC_TOOLS, "multi": name == "读取多个文件"})
        if detail:
            self._tool_detail(detail)

    def _tool_detail(self, text):
        from ..streaming import SCRIPT_MARK
        if self._tool is None:
            self.notice(text)
            return
        cmd, mark, script = (text or "").strip().partition(SCRIPT_MARK)
        cmd, script = cmd.strip(), script.strip("\n") if mark else ""
        patch = {"detail": cmd, "line": _mb._one_line(cmd), "args": "\n" in cmd}
        if script:
            from .web_markdown import code_html
            lang = _tc._script_language(cmd)
            ext = {"python": "py", "javascript": "js"}.get(lang, "")
            patch.update(script=script, scriptHtml=code_html(script, ext),
                         scriptLang={"python": "Python", "javascript": "JavaScript"}.get(lang, ""))
        self._send("toolSet", self._tool.id, patch)

    def _tool_output(self, text):
        t, raw = self._tool, text or ""
        if not raw.strip():
            return
        if t is None:
            self.notice(raw.strip())
            return
        if t.name in _tc._COMMAND_TOOLS:
            t._command_outcome(raw)
        else:
            tone, label = _tc._tool_outcome(raw)
            if tone and (t.tone != "bad" or tone == "bad"):
                t.tone, t.status_text = ("" if tone == "ok" else tone), label
        chunk = strip_leading_emoji(raw).strip("\n")
        t._chunks += 1
        patch = {"tone": t.tone, "status": t.status_text}
        if t.name in _tc._DOC_TOOLS and not t.doc:
            done = _tc._DOC_DONE_RE.match(chunk.split("\n")[0].strip())
            if done:
                t.doc = patch["doc"] = done.group(1)
        self._send("toolOut", t.id, chunk)
        self._send("toolSet", t.id, patch)

    def _tool_image(self, path):
        if self._tool is None or not path:
            return
        size = pictures.size(path)
        if size is None:
            return
        number, src = web_thumbs.want(path, self.devicePixelRatioF())
        if not number and not src:
            return                                            # 试过，画不出来
        key = self._next_id("i")
        self._images[key] = path
        self._send("toolImage", self._tool.id, key, src, f"看原图（{size[0]}×{size[1]}）")
        if number:
            self._thumbs[number] = (self._tool.id, key)       # 先占着位置，画好了再补（_on_thumb）

    def _on_thumb(self, number, src):
        """后台画好了一张。换过会话、早不要了的没有登记，不管。"""
        where = self._thumbs.pop(number, None)
        if where is not None:
            self._send("toolThumb", *where, src)

    def _hook_row(self, view):
        on_tool = view.get("event") in _tc._HOOK_ON_TOOL and self._tool is not None
        if not on_tool:
            self._before_block(end_think=False, end_tool=False)
        event, failed = view.get("event", ""), bool(view.get("failed"))
        blocks = failed and event in _tc._HOOK_BLOCKS_TOOL
        if on_tool and blocks:
            self._tool.tone, self._tool.status_text = "bad", "被钩子拦下"
            self._send("toolSet", self._tool.id, {"tone": "bad", "status": "被钩子拦下"})
        status = view.get("status", "") + (f" → {view['note']}" if view.get("note") else "")
        self._send("hook", self._tool.id if on_tool else "", {
            "head": "钩子拦下" if blocks else _tc._HOOK_HEADS.get(event, "钩子"),
            "name": "" if event == "before_finish" else view.get("name", ""), "cmd": view.get("cmd", ""),
            "status": status, "failed": failed, "out": view.get("out") or "",
            "tone": "bad" if failed else "ok" if view.get("outcome") == "ok" else "warn"})

    def _tool_files(self, text):
        paths = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
        if self._tool is not None and paths:
            self._send("toolSet", self._tool.id, {"files": paths})

    def stop_tool_clock(self):
        t = self._tool
        if t is None or not t._running:
            return
        t._running = False
        if t._held is not None:
            (t.tone, t.status_text), t._held = t._held, None
        self._send("toolSet", t.id, {"live": False, "tone": t.tone, "status": t.status_text})

    def _end_tool(self):
        self.stop_tool_clock()
        self._tool = None

    # ── 提示、步骤、等待、重试 ──
    def notice(self, text):
        self._before_block(end_think=False, end_tool=False)
        self._send("notice", strip_leading_emoji((text or "").strip()), _notice_tone(text))

    def _recovery_note(self, text):
        prev = self._recovery_title
        self._before_block(end_think=False, end_tool=False)
        title, details = _split_recovery_text(text)
        if not title:
            return
        if prev is not None:
            self._send("recoveryMore", details if prev.startswith(title) else [title] + details)
            self._recovery_title = prev
            return
        self._send("recovery", title, details)
        self._recovery_title = title

    def on_plan(self, items):
        if not self._has_round or not items:
            return
        self._send("stepStatus", {str(i + 1): it.get("status") for i, it in enumerate(items)})
        cur = next((i + 1 for i, it in enumerate(items) if it.get("status") == "in_progress"), None)
        if cur is None:
            return
        key = (cur, items[cur - 1].get("text") or "")
        if key != self._step_key:
            self._step_key = key
            self._end_body()
            self._close_think()
            self._recovery_title = None
            self._steps.append(key)
            self._send("step", cur, key[1], "in_progress")

    def remove_waiting(self):
        if self._waiting:
            self._waiting = False
            self._send("waitingOff")

    def update_waiting(self, text):
        label, may_queue = waiting_phase(text)
        self._send("waitingPhase", label, may_queue)

    def show_retry(self, error_msg, on_retry=None):
        self._before_block(end_think=False, end_tool=False)
        key = self._next_id("r")
        self._callbacks[key] = {"retry": on_retry}
        self._send("retry", key, str(error_msg or "").strip())

    def retire_message_actions(self):
        self._end_body()
        self._send("retireActions")

    def add_message_actions(self, on_copy=None, on_regen=None):
        self._end_body()
        key = self._next_id("a")
        self._callbacks[key] = {"copy": on_copy, "regen": on_regen}
        self._send("actions", key, on_regen is not None)

    # ── 图片、结果卡 ──
    def add_image(self, picture, max_w=320):
        """picture：路径、字节、PIL 图；Qt 版的窗口给的是 QImage / QPixmap。"""
        if hasattr(picture, "isNull"):
            picture = from_qt(picture)
        size = pictures.size(picture) if picture else None
        if size is None:
            return
        w = min(size[0], max_w)
        src = pictures.url(pictures.shrink(picture, min(size[0], round(w * self.devicePixelRatioF()))), small=True)
        if not src:
            return
        key = self._next_id("i")
        self._images[key] = picture
        self._has_round = True
        self._send("image", key, src, w)

    def add_result_card(self, card):
        if card is None:
            return None
        from ..result_view import resume_lines
        self._end_blocks()
        card.id, card._owner = self._next_id("c"), self
        card.setParent(self)
        self._cards[card.id] = card
        view = {k: card.view[k] for k in _CARD_KEYS if card.view.get(k) is not None}
        view["resume_lines"] = resume_lines(card.view) if card.view.get("resumable") else []
        self._send("card", card.id, view)
        self._turn_live = False
        self._recovery_title = None
        return card

    # ── tag 分发：同 MessageView.handle ──
    def handle(self, text, tag):
        if tag == "user_label":
            self.add_user_turn()
        elif tag == "user_msg":
            self._need_user()
            self.append_user_text(self._user_text + text)
        elif tag in ("ai_label", "reply_header"):
            self.start_assistant(text.strip())
        elif tag == "ai_msg":
            self._append_body(text)
        elif tag == "think_header":
            self._think_start()
        elif tag == "think_msg":
            if not self._think_open:
                self._think_start()
            self._send("thinkText", text)
        elif tag == "think_collapse":
            self._close_think()
        elif tag == "thinking_indicator":
            self._waiting = True
            self._send("waiting", *waiting_phase(text))
        elif tag == "tool_tag":
            if any(w in text for w in ("⚠️", "⛔", "🔒", "未知工具")):
                self.notice(text.strip())
            else:
                from .message_view import _parse_tool_tag
                self._tool_start(*_parse_tool_tag(text))
        elif tag == "recovery_note":
            self._recovery_note(text)
        elif tag == "tool_detail":
            self._tool_detail(text.strip())
        elif tag == "tool_result":
            self._tool_output(text)
        elif tag == "tool_files":
            self._tool_files(text)
        elif tag == "tool_image":
            self._tool_image(text.strip())
        elif tag == "tool_stat":
            if self._tool is not None:
                self._send("toolSet", self._tool.id, {"stats": text.split()})
        elif tag == "hook_row":
            view = _tc.hook_row_view(text)
            if view is not None:
                self._hook_row(view)
        elif tag == "ai_image":
            self.add_image(text.strip())
        elif tag == "reset_ai_reply":
            self._end_body()
            self._end_tool()
        if tag in ("user_label", "user_msg") and not self.replaying:
            self.scroll_to_end()

    # ── 搜索：网页里找是异步的，结果经回调给搜索框 ──
    def find_text_async(self, text, backward, on_result):
        self._find_cb = on_result
        self._send("find", (text or "").strip(), bool(backward))

    def clear_find(self):
        self._find_cb = None
        self._send("find", "", False)

    # ── 网页发回来的 ──
    def _on_post(self, raw):
        try:
            msg = json.loads(raw)
            event = msg.pop("t")
            if self.popups is not None and not self.popups.lets_in(event):
                logger.info(f"弹窗开着，底下的点击没算数：{event}")
                return
            name = "_got_" + event
            parts = (self, self.composer, getattr(self.composer, "cards", None), self.sidebar, self.header, self.panels, self.popups,
                     getattr(self.popups, "settings", None), getattr(self.panels, "task", None), getattr(self.panels, "background", None), getattr(self.panels, "debug", None),
                     getattr(self.panels, "bodies", None))
            getattr(next((x for x in parts if hasattr(x, name)), None), name)(**msg)
        except Exception as e:
            if "formSave" in raw:                # 里面可能有刚填的密钥，报错的话里也可能带着：只说哪种错、错在哪
                at = traceback.extract_tb(e.__traceback__)[-1]
                logger.error(f"设置交上来的没处理成：{type(e).__name__}，{at.filename}:{at.lineno}")
            else:
                logger.exception(f"消息区网页发回的事件处理失败: {raw[:200]}")

    def _got_ready(self):
        self._ready, self.lost = True, False
        for inner in self.view.findChildren(QWidget):
            inner.setAcceptDrops(False)          # 真正收事件的是它里面那层，加载后才有
        if self.composer is not None:
            self.composer.page_ready()
        self._flush()
        if self._host is not None:
            self._edge.painted(self._host.width(), self._host.height())
        self.ready.emit()
        if not self._warm:
            self._warm = True
            Timer.singleShot(_WARM_MS, self, self._warm_up)

    def _warm_up(self):
        """排版和高亮用的库第一次用要准备 0.1 秒：趁刚启动、用户还没点开对话先备好，不留给第一次打开。"""
        self.render_markdown("```python\nx = 1\n```\n\n| a |\n|---|\n| `b` |\n")

    def _got_painted(self, seq, width, height):
        if self._host is not None:
            self._edge.painted(width, height)
        if self.panels is not None:
            self.panels.land(seq, width, height)

    def _got_scroll(self, v, max):
        self._bar.setRange(0, int(max))
        self._bar.setValue(int(v))

    def _got_link(self, href):
        self.file_link_clicked.emit(href)

    def _got_file(self, path):
        self.file_clicked.emit(path)

    def _got_image(self, key):
        src = self._images.get(key)
        pm = to_qt(src) if src is not None else None
        if pm is not None and not pm.isNull():
            self.image_clicked.emit(pm)

    def _got_user(self, action, index):
        {"edit": self.user_edit_requested, "rewind": self.user_rewind_requested, "fork": self.user_fork_requested,
         "save": self.user_save_command_requested}[action].emit(index)

    def _got_button(self, key, action):
        cb = (self._callbacks.get(key) or {}).get(action)
        if cb is not None:
            cb()

    def _got_card(self, key, action, path=""):
        card = self._cards.get(key)
        if card is None:
            return
        if action == "file":
            card.open_file_requested.emit(card.view, path)
        else:
            {"diff": card.view_diff_requested, "output": card.view_output_requested,
             "continue": card.continue_requested}[action].emit(card.view)

    def _got_doc(self, key, action):
        t = self._tools.get(key)
        if t is None or not t.doc:
            return
        if not Path(t.doc).is_file():
            self._send("toolSet", key, {"tone": "warn", "status": "文件已经不在了"})
            return
        {"view": self.file_clicked.emit, "open": open_with_default_app, "reveal": reveal_in_folder}[action](t.doc)

    def _got_copy(self, text, what=""):
        QApplication.clipboard().setText(text)
        self.toast_requested.emit(f"已复制{what}")

    def _got_quote(self, text):
        self.quote_requested.emit(text)

    def _got_find(self, n, total):
        if self._find_cb is not None:
            self._find_cb(n, total)

    def _got_menu(self, x, y, text="", href="", label="", body=""):
        from . import context_menus as cm
        menu = cm.make_menu(self)
        copy = QApplication.clipboard().setText
        cm.add_item(menu, "复制", lambda: copy(text), shortcut="Ctrl+C", enabled=bool(text))
        if body in self._md:
            cm.add_item(menu, "复制为 Markdown", lambda: copy(self._md[body]))
        if text:
            cm._quote_item(menu, text)
        if href:
            menu.addSeparator()
            cm._link_items(menu, href, label)
        if body:
            menu.addSeparator()
            cm.add_item(menu, "全选这段回复", lambda: self._send("selectBody", body))
        menu.exec(self.view.mapToGlobal(QPoint(int(x), int(y))))
        menu.deleteLater()
