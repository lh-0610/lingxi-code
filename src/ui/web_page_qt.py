"""网页版界面画在 QtWebEngine 里时，和这个引擎有关的部分：页面、profile、请求拦截、和网页的通道。

只有 WebMessageView 默认的那几个 `_open_page` / `_load` / `_put` 用它，用到才导入：界面画在外壳（Electron）里时
（shell_view.ShellMessageView）不加载 QtWebEngine。
"""
import weakref

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings, QWebEngineUrlRequestInterceptor
from PySide6.QtWebEngineWidgets import QWebEngineView

from ..paths import logger


class _OnlyData(QWebEngineUrlRequestInterceptor):
    """消息区不联网：除了页面自己（data:）一律拦下。CSP 之外的第二道。"""

    def interceptRequest(self, info):
        if info.requestUrl().scheme() not in ("data", "about"):
            info.block(True)


_profile = None
_interceptor = None


def _get_profile() -> QWebEngineProfile:
    """消息区自己的 profile（不落盘），和侧栏浏览器的分开。模块持有：页面要先于它销毁。"""
    global _profile, _interceptor
    if _profile is None:
        _profile = QWebEngineProfile()
        _profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.NoCache)
        _interceptor = _OnlyData()
        _profile.setUrlRequestInterceptor(_interceptor)
    return _profile


def drop_page(page, view):
    """退出前按「页面 → 视图 → profile」的顺序当场拆掉：Qt 要求 profile 活得比页面久，留给解释器收尾就不保证
    顺序了（没走到这里就结束的脚本，实测有两次退出时崩在 Qt6WebEngineCore 里）。"""
    import shiboken6
    for obj in (page, view):
        if shiboken6.isValid(obj):
            shiboken6.delete(obj)
    _live_pages.discard(page)
    _drop_profile()


def _drop_profile():
    """退出时用：没有别的消息区还在用它了才删（测试里可能同时有几个）。"""
    global _profile, _interceptor
    import shiboken6
    if _profile is not None and shiboken6.isValid(_profile) and not _live_pages:
        _profile.setUrlRequestInterceptor(None)
        shiboken6.delete(_profile)
        _profile = _interceptor = None


_live_pages = weakref.WeakSet()


class _Page(QWebEnginePage):
    """只允许我们自己 setHtml 的那一次加载；之后任何导航、新窗口都不许。"""

    def __init__(self, profile, parent=None):
        super().__init__(profile, parent)
        self.loading = False
        _live_pages.add(self)

    def acceptNavigationRequest(self, url, nav_type, is_main_frame):
        return self.loading and is_main_frame

    def javaScriptConsoleMessage(self, level, message, line, source):
        log = logger.warning if level != QWebEnginePage.JavaScriptConsoleMessageLevel.InfoMessageLevel else logger.debug
        log(f"消息区网页: {message}（第 {line} 行）")


class _PageView(QWebEngineView):
    blank_at = None              # 顶栏（web_header）给的：窗口最上面那一条里，这个位置能不能拖着窗口走。titlebar.hit_test 问它


class _Channel(QObject):
    ops = Signal(str)            # Python → 网页：一批操作（JSON）
    posted = Signal(str)

    @Slot(str)
    def post(self, raw):         # 网页 → Python
        self.posted.emit(raw)


def open_page(parent, channel_parent):
    """建好一张空页面，返回 (视图, 页面, 通道)。"""
    view = _PageView(parent)
    view.setAcceptDrops(False)                           # 拖文件进来归主窗口管
    view.setContextMenuPolicy(Qt.NoContextMenu)          # 右键菜单自己画（_got_menu）
    page = _Page(_get_profile(), view)
    s, attr = page.settings(), QWebEngineSettings.WebAttribute
    for a in (attr.JavascriptCanOpenWindows, attr.LocalContentCanAccessFileUrls,
              attr.LocalContentCanAccessRemoteUrls, attr.PluginsEnabled, attr.ErrorPageEnabled,
              attr.LocalStorageEnabled, attr.WebGLEnabled, attr.FocusOnNavigationEnabled):
        s.setAttribute(a, False)
    s.setAttribute(attr.ScrollAnimatorEnabled, True)
    view.setPage(page)
    channel = _Channel(channel_parent)
    wc = QWebChannel(page)
    wc.registerObject("lx", channel)
    page.setWebChannel(wc)
    return view, page, channel
