"""网页版消息区里和 Qt 有关的那些：页面开在 QtWebEngine 里（web_page_qt.py）、铺满主窗口、跟着窗口大小走。

`WebMessageView`（web_message_view.py）管「发什么、收什么」，这里是它的 Qt 那一半（`--web-chat`）；界面画在外壳里时没有 Qt，
同样几个方法在 shell_view.ShellMessageView。Qt 版界面删掉以后这个文件一起删。
"""
import re
import secrets
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QFile, QIODevice, QSize, Qt
from PySide6.QtGui import QColor, QKeyEvent, QPainter
from PySide6.QtWidgets import QApplication, QScrollBar, QVBoxLayout, QWidget

from ..loop import QUEUED, Timer
from ..paths import logger
from .desktop import clipboard
from .theme import color as theme_color

_ASSETS = Path(__file__).with_name("web")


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


class QtPage:
    """混进 WebMessageView 用。"""

    def _place_page(self):
        """页面摆好：给了 host 就铺满它、放在最底层，不给就装在自己里面。"""
        host = self._host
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
        self._page.setBackgroundColor(QColor(color))

    def edit_field(self, what):
        """刚才点了右键的那个文字框撤销、剪切、粘贴……：交给浏览器自己的命令。what 是 QWebEnginePage.WebAction 里的名字。"""
        from PySide6.QtWebEngineCore import QWebEnginePage
        self._page.triggerAction(QWebEnginePage.WebAction[what])

    def can_paste(self) -> bool:
        return clipboard.filled()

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

    def _page_came(self):
        """页面就绪了。"""
        for inner in self.view.findChildren(QWidget):
            inner.setAcceptDrops(False)          # 真正收事件的是它里面那层，加载后才有

    # ── 铺满窗口时：网页跟着窗口大小，对话区摆在哪由这个控件在 Qt 布局里的位置说了算 ──
    def eventFilter(self, obj, event):
        if obj is self._host and event.type() == QEvent.Resize and not self._closed:
            self.view.setGeometry(self._host.rect())
            self._edge.host_resized(event.size())
            self.place_soon()
        return False

    def _settle_host(self):
        """先让布局摆完。"""
        if self._host.layout() is not None:
            self._host.layout().activate()

    def _page_painted(self, width, height):
        self._edge.painted(width, height)

    def typing_elsewhere(self) -> bool:
        """键盘在别的地方：Qt 的输入框里，或者侧栏浏览器的网页里。"""
        web_engine = sys.modules.get("PySide6.QtWebEngineWidgets")      # 没加载过就一个这样的控件也没有
        inside = at = self.window().focusWidget()
        while inside is not None and not (web_engine and isinstance(inside, web_engine.QWebEngineView)):
            inside = inside.parentWidget()
        return at is not None and inside is not self.view and (inside is not None or at.testAttribute(Qt.WA_InputMethodEnabled))

    def _press_escape(self):
        """在网页里按的 Esc 交给窗口：先收什么、停不停由它定。"""
        QApplication.sendEvent(self.window(), QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))

    # ── 宿主当 QScrollArea 用的那几样 ──

    def viewport(self):
        return self

    def verticalScrollBar(self):
        return self._bar

    def setVerticalScrollBarPolicy(self, _policy):
        pass

    def _scrolled(self, at, end):
        """网页滚到哪了。"""
        self._bar.setRange(0, end)
        self._bar.setValue(at)

    def _scrolled_to_end(self):
        self._bar.setValue(self._bar.maximum())
