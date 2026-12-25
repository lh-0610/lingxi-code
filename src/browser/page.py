"""侧栏浏览器此刻怎样：开着哪些标签、哪个是当前的、谁在动它、网页要用户答的归谁。网页由外壳（Electron）开，状态由
shell_engine.ShellBridge 照外壳报来的改，这里只存、只问，哪里都能导入。
"""
import threading
import urllib.parse
from collections import deque
from contextlib import contextmanager

from ..loop import Object, Signal

MAX_TABS = 10
_browser = None          # shell_engine.ShellBrowser；没开着是 None
_engine = None           # shell_engine.ShellBridge


class _BrowserNotifier(Object):
    """模型首次拉起浏览器时通知 UI 开面板标签（复审 7：让用户看得见、view 不 hidden）。
    多标签：每开 / 关一个标签、当前标签换了都通知面板（面板每个网页一个标签，双向同步）。"""
    browser_created = Signal()
    tab_added = Signal(int)            # 标签 id
    tab_closed = Signal(int)
    current_changed = Signal(int)
    popup_blocked = Signal(str)        # 页面自己弹的新窗口被拦下（地址），面板闪一行提示
    download_done = Signal(str, bool)  # 用户点的下载结束了（存到哪、成没成功），面板浮一条提示
    # 模型要打开网页（browser_open）：用户把面板收起了的话弹回来——收起期间浏览器还活着，
    # 不会再走 browser_created；不弹回的话模型在看不见的页面上操作（真实点击退回脚本点击、
    # 隐藏页面定时器被节流），用户也看不见它在干什么（审「收起只隐藏」时实测）
    model_opening = Signal()


_notifier = _BrowserNotifier()

# 谁触发的决定网页的弹框、下载、登录问不问：浏览器工具正在跑（tools_browser 的锁被占着）算模型触发——确认框按取消、
# 下载拦下、记进 model_events，由工具结果如实告诉模型；其余时候算用户在面板里点的，照常问用户。没有界面可问（命令行、测试）一律按取消。
_ui_hooks: dict = {}
model_events: deque = deque(maxlen=50)     # (种类, 网址, 页面给的文字)；工具每次动作后取走
_cert_allowed: set = set()                 # 用户点过「仍然访问」的本机 host:port，关浏览器就忘


def set_ui_hooks(**hooks):
    """界面层注册：js_dialog(kind, url, msg, default) -> (ok, text, block_further)；
    download(name, size, url) -> None | (目录, 文件名)；auth(url, realm) -> None | (用户名, 密码)。"""
    _ui_hooks.update({k: v for k, v in hooks.items() if v is not None})


_waiting = {"depth": 0}
_waiting_lock = threading.Lock()


@contextmanager
def model_waiting():
    """模型的工具占着浏览器锁、但这段时间在等别人（等用户点确认卡、等识别模型看截图）：
    期间页面上弹的框、要下载的文件是用户自己点出来的，照常问用户，不算模型的。
    以前整段都按「模型在操作」：用户的确认框被静默取消，还写进模型的工具结果。"""
    with _waiting_lock:
        _waiting["depth"] += 1
    try:
        yield
    finally:
        with _waiting_lock:
            _waiting["depth"] -= 1


def model_acting() -> bool:
    """模型的浏览器动作正在跑：工具层对所有浏览器动作串行加锁（复审 #22），锁被占着、
    而且不是在等人 / 等识别模型（model_waiting）就是它。"""
    import sys
    tb = sys.modules.get("src.tools_browser")
    lock = getattr(tb, "_tool_lock", None)
    return bool(lock is not None and lock.locked() and _waiting["depth"] == 0)


def drain_model_events() -> list:
    out = []
    while model_events:
        out.append(model_events.popleft())
    return out


def _host_key(url: str) -> str:
    at = urllib.parse.urlsplit(url)
    return f"{(at.hostname or '').lower()}:{at.port or (443 if at.scheme == 'https' else 80)}"


def allow_certificate(url: str):
    """用户在证书错误页点了「仍然访问（只这次）」：这个本机 host:port 到关浏览器前都放行。
    只给本机地址——公网网站证书不受信任可能就是有人冒充，不给这个口子。"""
    from . import security
    if security.is_localhost(url):
        _cert_allowed.add(_host_key(url))
        if _engine is not None:
            _engine.trust(_host_key(url))


def use_engine(engine):
    """shell_engine.install 装上；None 放掉。"""
    global _engine
    _engine = engine


def get_browser():
    """开着的浏览器，没开着是 None。"""
    return _browser


PHONE = 390, 844             # 手机版的一块屏：宽、高（页面像素）


def is_browser_open() -> bool:
    return _browser is not None


def current_tab_id():
    b = _browser
    return b.current_id if b is not None else None


# 面板跟着用户正看着的那个对话（2026-12-01：两个对话同时用浏览器，面板跟着两边来回跳）。
# 后台对话的浏览器动作期间（tools_browser._exclusive 设）切标签、开新标签都不通知面板，
# 它在不显示的标签上照常干活（同面板收起时那一套）
_follow_display = True
# 有浏览器动作在跑（tools_browser._exclusive 设）：这时用户在面板上点标签只换显示，
# 不改「当前标签」——不然动作做到一半，后面的步骤就落到用户点的那一页上了
_automation_busy = False


def set_follow_display(on: bool):
    global _follow_display
    _follow_display = bool(on)


def set_automation_busy(on: bool):
    global _automation_busy
    _automation_busy = bool(on)


def opened_quietly(tab_id) -> bool:
    """这个标签是后台对话开的（面板不用切过去）。"""
    b = _browser
    return b is not None and tab_id in b.quiet_tabs


def set_current_tab(tab_id):
    """用户在面板上点了网页标签：之后没有自己标签的对话也从这一页开始（双向同步）。"""
    if _browser is not None and not _automation_busy:
        _browser.set_current(tab_id)


def close_tab(tab_id):
    if _engine is not None:
        _engine.close_tab(tab_id)


def closed_note() -> str:
    """关掉浏览器以后登录怎样了：写进工具结果。"""
    return "登录状态还留着，下次打开接着用"


def close_browser():
    """关掉所有网页。登录数据不清（shell_engine.clear_data 才清）。"""
    if _engine is not None:
        _engine.close_browser()
