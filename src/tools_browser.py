"""侧边栏浏览器工具（P1，docs/browser-design.md §3/§6/§11）。

8 个 @tool：open / snapshot / find / read_text / click / type / console / close。
结构仿 tools_web.py：结果一律字符串；bridge / page 惰性导入（顶层不碰 Qt/WebEngine，
不用浏览器就不存在，冷启动不劣化，§11.7）。

**确认闸门在工具内部**（仿 run_command，拍板 2）：security.decide_action 按
权限模式 × 动作分级 × 来源给出 allow/ask/ask_always/block；要问时调
ui.confirm_command(kind=KIND_BROWSER)，无界面走 _no_ui_refusal fail-closed。
click/type 执行前先 info(ref) 做有后果结构判定（submit 按钮 / POST 表单 / 回车提交），
有后果永远问、不给记住。streaming._execute_tool 不加浏览器闸门，Plan 白名单拦截照旧。

页面文字一律围 <browser-content url untrusted>（§6.3）：页面内容是外部输入，
其中的指令不是用户指令。动作默认附 all 模式前后"变化行 diff"（§3.2，省轮次的关键）。
"""
import functools
import inspect
import json
import re
import threading

from typing import Literal

from langchain_core.tools import tool
from pydantic import BaseModel, Field

from . import permission_modes as _pm
from . import session as _session
from . import state
from .browser import security, tree
from .limits import TOOL_RESULT_HARD_CAP_CHARS
from .paths import logger

# 动作前后 diff 用的 all 快照上限：diff 要全树才算得准，给到单条结果硬上限
_DIFF_SNAPSHOT_CHARS = TOOL_RESULT_HARD_CAP_CHARS
# 空 diff 时等异步渲染落地的时间（复审 6a：setTimeout/rAF 的变化不能漏报）
_DELTA_SETTLE_MS = 400
# view 隐藏时定时器被 Chromium 节流到 ~1s，空 diff 需再补一次长 settle（复审 6a/7）
_DELTA_SETTLE_HIDDEN_MS = 900
# 记样式基线前最多等聚焦 / 滚动带出来的过渡多久（复审 #1 #2）
_SETTLE_TRANSITION_MAX_MS = 1000
# 真实鼠标点击后确认送达：最多查几次（每次隔 30ms）
_PRESS_CONFIRM_TRIES = 20
_NO_PAGE = "还没有打开的页面：先用 browser_open(url) 打开。"

# ref 签发登记：((标签, frame), ref) -> 签发时的 docId。换文档后旧 ref 一律报失效，
# 配错 frame / 标签也报失效（不能点中别的 frame / 别的标签 / 新文档的同号元素）
_issued: dict = {}


# ── 多个会话共用一个浏览器（复审 #22）──
# 同一时刻只跑一个浏览器动作：一个动作是「动作前快照 → 点 / 输入 → 动作后快照 + 样式核对」
# 一整串，两个会话交错着跑，变化行 diff 和样式基线（tree.js 全局只有一份）就会互相覆盖，
# 报给模型的「变了什么」张冠李戴。排队时每 0.2 秒看一次停止标志，停得下来。
_tool_lock = threading.Lock()
_LOCK_POLL_S = 0.2
# 上一次用浏览器的会话（记令牌，不拖着会话对象）：换了会话就提醒一句页面可能被动过
_last_user = {"id": None}
_SHARED_NOTE = ("（注意：这个浏览器刚被另一个会话用过，当前页面 / 标签可能已经变了；"
                "要操作先 browser_snapshot 看一眼现在的样子）\n")
# 每个会话自己的标签（会话令牌 → 标签号）：浏览器只有一个「当前标签」，以前谁动手就作用在
# 谁正看着的那页上——两个会话同时用浏览器，后一个 browser_open 直接把前一个的页面顶掉，
# 之后两边轮流切来切去、反复快照（2026-12-01 实测）。现在动作前先切回自己的标签；
# 打开网页时当前标签是别的会话的就新开一个。登录状态照旧共用（同一个浏览器）
_session_tabs: dict = {}
# 不碰「当前这一页」的工具：没有自己的标签时照样能用（打开网页、管标签、关浏览器）
_TAB_FREE = {"browser_open", "browser_tabs", "browser_close"}


def _session_token(sess) -> str:
    """会话的稳定标识：存盘、改 id 都不变，这个会话对象改给别的对话用时会换掉。
    不能用 id(对象)：对象回收后新会话可能拿到同一个 id，直接继承人家的标签（审查 B9）。"""
    return sess.background_owner_id


def _tab_owner(tab, me):
    """标签 tab 被哪个别的会话占着（没人占 / 是自己的返回 None）。已经不在了的会话（删掉、关掉、
    对象改给了别的对话）占着的不算，顺手清掉——不然那个标签永远「是另一个会话在用的」。"""
    owner = next((k for k, v in _session_tabs.items() if v == tab and k != me), None)
    if owner is not None and owner not in {_session_token(s) for s in _session.live_sessions()}:
        del _session_tabs[owner]
        return _tab_owner(tab, me)
    return owner


def _enter_own_tab(me) -> bool:
    """动作前切回这个会话自己的标签；切回去了（或本来就在）返回 True。
    标签已经关掉了返回 False（动作完了按停在哪一页重新记）。"""
    mine = _session_tabs.get(me)
    if mine is None:
        return False
    if mine not in _tab_ids():
        # 不能拿去 tab_select：浏览器已经关了的话，桥会为这一下新开一个空浏览器
        _session_tabs.pop(me, None)
        return False
    if _cur_tab() != mine and not _bridge_call("tab_select", id=mine).get("ok"):
        return False
    return True


_TAB_TAKEN = ("当前标签 #{tab} 是另一个会话在用的页面，没有动它。要看网页先 browser_open"
              "（会开一个你自己的标签）；确实要接着用那一页，用 browser_tabs select 把它接过来。")


def _exclusive(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        while not _tool_lock.acquire(timeout=_LOCK_POLL_S):
            if state.stop_flag:
                return "已停止（在等另一个会话的浏览器操作做完）"
        from .browser import page as _page
        # 面板跟着用户正看着的那个对话：后台对话切标签、开新标签都不动面板；
        # 动作期间用户在面板上点标签只换显示，不改当前标签（见 page._follow_display）
        _page.set_follow_display(_session.current_session() is _session.get_active())
        _page.set_automation_busy(True)
        try:
            _page.drain_model_events()          # 上一个动作没取走的不算这次的
            me = _session_token(_session.current_session())
            own = _enter_own_tab(me)
            if (not own and fn.__name__ not in _TAB_FREE
                    and _tab_owner(_cur_tab(), me) is not None):
                return _TAB_TAKEN.format(tab=_cur_tab())
            last, _last_user["id"] = _last_user["id"], me
            out = raw = fn(*args, **kwargs)
            # 这个会话现在停在哪个标签，那个就是它的（开了新标签 / 切了标签就跟过去）。
            # 停在别的会话的标签上（比如关了自己的，当前标签落到人家那页）不算它的：
            # 一个标签只归一个会话，要接过来得 browser_tabs select 明说
            cur = _cur_tab()
            if cur is None or _tab_owner(cur, me) is not None:
                _session_tabs.pop(me, None)
            else:
                _session_tabs[me] = cur
            images = getattr(out, "images", None)      # 截图看的图（拼字会把它丢掉）
            events = _page.drain_model_events()
            if events and isinstance(out, str):
                out += _events_text(events)
            from .browser import page
            # 切回了自己的标签：别的会话没碰过这一页，不用提醒
            if (last is not None and last != me and not own and fn.__name__ != "browser_open"
                    and page._browser is not None and isinstance(out, str)):
                out = _SHARED_NOTE + out
            if images and getattr(out, "images", None) is None:
                from .tool_images import WithImages
                out = WithImages(out, images, to_model=getattr(raw, "to_model", True))
            return out
        finally:
            _page.set_automation_busy(False)
            _page.set_follow_display(True)
            _tool_lock.release()
    return wrapper


_OPEN_PAGE_NOTE = ("\n（提示：{url} 正开在浏览器里（标签 #{tab}）。页面内容用浏览器工具看：文字 browser_read_text，"
                   "表格结构看 browser_snapshot 的网格，图片按 ref 用 browser_screenshot（region 能放大图里的一块）；"
                   "下载下来的源码里没有页面上已经填的内容，id 也对不上 ref）")


def open_page_note(text: str) -> str:
    """命令 / 抓网页的参数里出现了浏览器里正开着的公网页面的地址：如实提一句用浏览器工具看。
    提示词里写着不要这样做，模型还是会下载源码自己解析（第九次复测 3 次）；在它这么做的那一刻
    提醒更管用。只提示不拦（用户可能就是要下载）；本机地址不提示（开发时用命令测本机接口很正常）。"""
    from .browser import page
    if page._browser is None or not text:
        return ""
    import re
    r = _bridge_call("tabs")
    for t in r.get("tabs") or [] if r.get("ok") else []:
        url = (t.get("url") or "").split("#", 1)[0]
        if not url.startswith(("http://", "https://")) or security.is_localhost(url):
            continue
        # 整个地址，后面不再接路径字符（引号、JSON 转义的 \"、?、#、空白、结尾都行）：开着首页时抓同站别的页面不算
        if re.search(re.escape(url) + r"(?![\w\-./%~+])", text):
            return _OPEN_PAGE_NOTE.format(url=url, tab=t.get("id"))
    return ""


def tab_of_session(sess):
    """这个对话自己的标签（没有 / 已关掉返回 None）：用户换到这个对话时面板跟过去。"""
    tab = _session_tabs.get(_session_token(sess))
    return tab if tab in _tab_ids() else None


def _page_shown(fn):
    """整个动作期间让页面「显示着」：面板收起 / 窗口最小化 / 从没显示过时，bridge 把网页临时借到
    不上屏的窗口（屏幕上什么都不出现），动作结束还回去。不然视口是 0×0、定时器被节流，算元素位置、
    判断在不在可见区域、发真实事件、截图都不对（以前这些直接报「面板没显示」）。放在 _exclusive 里面。"""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        from .browser import page
        if page._browser is None:
            return fn(*args, **kwargs)
        r = _bridge_call("show")
        try:
            return fn(*args, **kwargs)
        finally:
            if r.get("borrowed"):
                _bridge_call("unshow")
    return wrapper


def _events_text(events) -> str:
    """这次动作期间网页弹的框、要下载的文件、证书 / 登录：如实告诉模型（复审 #16 #17）。
    网页写的字（弹框内容、文件名）进不可信围栏。以前确认框被取消只在控制台留一行，模型常以为
    「点了没反应」再点一次。"""
    lines = []
    for kind, url, text in events:
        if kind == "confirm":
            lines.append("页面弹出确认框——已按取消处理，灵犀不替用户点同意；"
                         "要继续的话请用户自己在面板里点。确认框的内容：\n" + tree.fence(text, url))
        elif kind == "prompt":
            lines.append("页面要求输入——已按取消处理；需要的话请用户自己在面板里操作。提示文字：\n"
                         + tree.fence(text, url))
        elif kind == "alert":
            lines.append("页面弹出提示（已关掉）：\n" + tree.fence(text, url))
        elif kind == "download":
            lines.append("页面要下载文件，已拦下；需要的话请用户在面板里点。文件名：\n"
                         + tree.fence(text, url))
        elif kind == "cert":
            lines.append(f"证书不受信任，没有打开 {security.fence_url(url)}；"
                         "本机开发服务的话请用户在面板里点「仍然访问」，灵犀不替它放行。")
        elif kind == "auth_ok":
            lines.append("网站要求登录，用户已在弹框里登录（账号密码没有交给灵犀）。")
        elif kind == "auth_cancel":
            lines.append("网站要求登录，用户取消了（页面会是 401 / 未授权）。")
        elif kind == "file_chooser":
            lines.append("页面弹出了「选择文件」，没有选（灵犀不弹系统文件对话框）；"
                         "要上传就用 browser_upload，给上传按钮的 ref 和项目里的文件路径。")
    return ("\n" + "\n".join(lines)) if lines else ""


def _cur_tab():
    from .browser import page
    return getattr(page._browser, "current_id", None)


def _tab_ids():
    from .browser import page
    return list(getattr(page._browser, "tabs", None) or [])


def _tabs_note():
    """不止一个标签时，结果末尾提一句（模型不知道有别的标签，就不会想到切回去）。"""
    ids = _tab_ids()
    if len(ids) < 2:
        return ""
    return f"\n（共 {len(ids)} 个标签，当前 #{_cur_tab()}；browser_tabs 查看 / 切换）"


_NEW_TAB_LOAD_WAIT_S = 10


def _new_tab_text(tabs0, cur0):
    """动作打开了新标签：返回给模型的说明（切过去了就附新页面的交互快照），没有返回 ""。

    新窗口请求是异步到的：调用方在动作后、算变化前后各查一次。像 browser-use 那样
    自动切到新标签——模型点「在新标签打开」的链接，要的就是那一页。"""
    new = [t for t in _tab_ids() if t not in tabs0]
    cur = _cur_tab()
    if not new and cur == cur0:
        return ""
    if cur in new:
        # 等新页面加载完再快照（最多 10 秒）
        import time as _t
        deadline = _t.monotonic() + _NEW_TAB_LOAD_WAIT_S
        while _t.monotonic() < deadline:
            q = _bridge_call("qturl", timeout=5)
            if q.get("ok") and not q.get("loading") and q.get("url") not in ("", "about:blank"):
                break
            _bridge_call("settle", ms=200)
        head = (f"\n这次操作打开了新标签 #{cur}，已切换过去（原来的标签 #{cur0} 还在，"
                "browser_tabs 可切回）。新标签的页面：\n")
        snap = _lx("snapshot", {"mode": "interactive", "maxChars": tree.SNAPSHOT_DEFAULT_CHARS})
        if not snap.get("ok"):
            return head + f"（快照失败: {snap.get('error')}，用 browser_snapshot 重试）"
        _remember_refs(snap, None)
        return head + _snapshot_text(snap, tree.SNAPSHOT_DEFAULT_CHARS,
                                     title="页面标题: " + (snap.get("title") or "（无标题）"))
    if new:
        ids = "、".join(f"#{t}" for t in new)
        return f"\n这次操作在后台打开了新标签 {ids}（没切换过去；browser_tabs 可切过去看）。"
    return f"\n当前标签变成了 #{cur}（原来是 #{cur0}）；先 browser_snapshot 看看。"


def _after_action(before, frame, url, tabs0, cur0):
    """动作之后：开了新标签就报新标签（这时的「变化」比的是两个不同页面，没有意义），
    否则照常报变化行 diff / 样式核对。"""
    if before is None:
        _bridge_call("settle", ms=150)     # 没算变化：给新窗口请求一点时间到达
        return _new_tab_text(tabs0, cur0)
    opened = _new_tab_text(tabs0, cur0)
    if opened:
        return opened
    delta = _delta_text(before, frame, url)
    return _new_tab_text(tabs0, cur0) or delta


def _fk(frame):
    """ref 登记的作用域：哪个标签里的哪个 frame（每个文档的 ref 都从 e1 数起，不分开会串号）。"""
    return (_cur_tab(), frame or "")
_STALE_REF = ("ref 已失效：页面已换文档，或该 ref 不是当前快照/find 签发的。"
              "重新 browser_snapshot 拿新 ref 再操作。")


def _ref_scope(ref, frame):
    """ref 该按哪个 frame 用。返回 (frame, 给模型的说明)。

    ref 编号在一个标签里各个 frame 之间是接着数的、不重号。调用时没带 frame（或带错了）、
    而这个 ref 恰好只在当前标签的另一个 frame 里签发过：就按那个 frame 操作，并告诉模型下次
    带上。以前直接报「ref 已失效：页面已换文档」，模型以为页面在刷新（用户实测一局里 4 次）。"""
    if not ref or (_fk(frame), ref) in _issued:
        return frame, ""
    tab = _cur_tab()
    owners = {k[0][1] for k in _issued if k[1] == ref and k[0][0] == tab}
    if len(owners) != 1:
        return frame, ""
    owner = next(iter(owners)) or None
    if owner:
        return owner, f"\n（ref={ref} 是在 frame={owner} 里签发的，已按它操作；下次调用带上 frame=\"{owner}\"）"
    return None, f"\n（ref={ref} 是在顶层页面签发的，已按顶层页面操作；下次别带 frame）"


def _frame_offset(frame):
    """frame（f.0 / f.0.1）的内容区左上角在顶层视口里的位置 (x, y)，顶层是 (0, 0)。

    iframe 里的坐标加上它才能发真实鼠标事件。跨域 iframe 里拿不到 frameElement，只能从外层
    量：外层文档列出各个 iframe 的位置和大小，按 Qt 那边这个 frame 的大小（尺寸不唯一时再比
    地址）对上号；对不上 / 不唯一返回 None（调用方退回脚本点击，或如实说做不了）。
    iframe 有一截在外层视口外面时先把它滚进来。"""
    if not frame:
        return 0.0, 0.0
    fr = _bridge_call("frames")
    if not fr.get("ok"):
        return None
    by_path = {f.get("path"): f for f in fr.get("frames") or []}
    parts = frame.split(".")
    ox = oy = 0.0
    parent = None
    for i in range(2, len(parts) + 1):
        path = ".".join(parts[:i])
        me = by_path.get(path)
        if me is None or (me.get("w") or 0) <= 0:
            return None
        box = None
        for _attempt in range(2):
            boxes = _lx("frameBoxes", {}, parent)
            if not boxes.get("ok"):
                return None
            cands = [b for b in boxes.get("frames") or []
                     if abs(b["w"] - me["w"]) <= 2 and abs(b["h"] - me["h"]) <= 2]
            if len(cands) > 1:
                cands = [b for b in cands if b.get("src") == me.get("url")]
            if len(cands) != 1:
                return None
            box = cands[0]
            inside = (box["x"] >= 0 and box["y"] >= 0 and box["x"] + box["w"] <= boxes["vw"] + 1
                      and box["y"] + box["h"] <= boxes["vh"] + 1)
            if inside or _attempt:
                break
            _lx("revealFrame", {"index": box["index"]}, parent)
        ox += box["x"]
        oy += box["y"]
        parent = path
    return ox, oy


def _remember_refs(r, frame):
    doc = r.get("docId") or ""
    fk = _fk(frame)
    for k in [k for k, v in _issued.items() if k[0] == fk and v != doc]:
        del _issued[k]
    for ref in re.findall(r"\[ref=(e\d+)\]", r.get("tree", "")):
        _issued[(fk, ref)] = doc
    for m in r.get("matches") or []:
        if m.get("ref"):
            _issued[(fk, m["ref"])] = doc
    if len(_issued) > 4000:
        _issued.clear()


def _origin_for(sess, action, url, extra_url=None):
    allow = getattr(sess, "browser_open_allowlist" if action == "open"
                    else "browser_origin_allowlist", set())
    origin = security.action_origin(url, allow)
    if extra_url:
        origin = security.stricter_origin(origin, security.action_origin(extra_url, allow))
    return origin


def _bridge_call(op, timeout=30, **args):
    from .browser.bridge import get_bridge
    return get_bridge().call(op, timeout=timeout, **args)


def _lx(method, args=None, frame=None, timeout=30):
    """调注入树 API。没开过页面时直接拒，不让杂散快照悄悄拉起一个渲染进程。"""
    from .browser import page
    if page._browser is None:
        return {"ok": False, "error": _NO_PAGE}
    return _bridge_call("lx", timeout=timeout, method=method, args=args or {}, frame=frame)


def _err(r, what):
    return f"{what}失败: {r.get('error') or '未知错误'}"


def _gate(action, url, *, consequential=False, card="", extra_url=None, origin=None):
    """返回 "" 放行，或拒绝文案。决策表在 security.decide_action（§6.1）。
    extra_url：动作目标 frame 的 URL——与顶层取更严的来源判（公网 iframe 套在
    localhost 页面里不能绕过确认）。"""
    sess = _session.current_session()
    mode = _pm.current(sess)
    if origin is None:
        origin = _origin_for(sess, action, url, extra_url)
    decision = security.decide_action(mode, action=action, origin=origin,
                                      consequential=consequential)
    if decision == security.BLOCK:
        return ("已拒绝：Plan 模式只做只读调研，不能在页面上点击/输入。"
                "把要做的操作写进方案，让用户切回 Act 模式后再执行。")
    if decision == security.ALLOW:
        return ""
    if getattr(sess, "is_subagent", False):
        # 有后果的（提交 / 删除 / 支付…）不放行（复审 #20）：浏览器不在 worktree 隔离里，
        # 子 Agent 点下去改的是真实页面和真实数据，派出时的那次同意管不到这一下
        if decision == security.ASK_ALWAYS:
            return ("已拒绝：子 Agent 不能做有后果的浏览器操作（提交 / 删除 / 支付等）。"
                    "把要做的这一步写进结果，交回主会话由用户确认后再做。")
        # 普通操作不逐条问（派出之前已经问过用户，同 run_command）
        return ""
    ui = getattr(state, "ui_ref", None)
    if ui is None:
        from .tools_common import _no_ui_refusal
        return _no_ui_refusal("操作浏览器")
    from .browser import page as _page
    try:
        with _page.model_waiting():     # 卡片开着时用户在网页上点出来的框归用户
            allowed, feedback = ui.confirm_command(
                card, kind=_pm.KIND_BROWSER,
                browser_origin=security.parse_origin(extra_url or url),
                browser_action=action,
                browser_consequential=consequential)
    except Exception as e:
        logger.warning(f"浏览器确认对话框异常，默认拒绝: {e}")
        return f"用户确认对话框出错，已拒绝浏览器操作: {e}"
    if not allowed:
        msg = "已拒绝：用户不允许此浏览器操作。"
        if feedback:
            msg += f"\n用户补充说明：{feedback}"
        logger.info(f"用户拒绝浏览器操作: {card.splitlines()[0]}")
        return msg
    return ""


def _snapshot_text(r, cap, title=""):
    text = tree.truncate(r.get("tree", ""), cap)
    if title:
        text = title + "\n" + text
    body = tree.fence(text, r.get("qtUrl") or r.get("url", ""))
    stats = r.get("stats") or {}
    note = f"（快照 {stats.get('lines', '?')} 行 / {stats.get('refs', '?')} 个 ref"
    if stats.get("truncated"):
        note += "，已截断——用 root_ref 取子树、browser_find 定位，或 mode=all 看正文"
        rest = _rest_text(stats.get("rest"))
        if rest:
            note += f"。截断的后半截里还有：{rest}"
    elif stats.get("hiddenText"):
        note += f"；另有正文约 {stats['hiddenText']} 字没列出，要看用 mode=\"all\" 或 browser_read_text"
    return body + "\n" + note + "）"


_REST_KINDS = (("img", "张图片（browser_find(\"jpg\") 或按图名找，按 ref 截图看）"),
               ("field", "个输入格 / 下拉框 / 勾选框"), ("button", "个按钮"),
               ("link", "个链接"), ("heading", "个标题"))


def _rest_text(rest):
    """快照截断区里还剩的要紧东西：几张图、几个输入格……（实测模型看不到截断区里的单据图，
    直接下载网页源码去找）。数字是我们自己数的，不含页面文字，不用进围栏。"""
    if not isinstance(rest, dict):
        return ""
    parts = [f"{int(rest[k])} {label}" for k, label in _REST_KINDS
             if isinstance(rest.get(k), (int, float)) and rest.get(k) > 0]
    return "、".join(parts)


def _before_action(ref, frame):
    """动作前：先做完滚动 / 聚焦（这些副作用不能算进动作的效果），再取文字树快照、
    记操作处附近的计算样式基线。样式基线取不到不影响动作本身。"""
    _lx("watchPrepare", {"ref": ref}, frame)
    before = _lx("snapshot", {"mode": "all", "maxChars": _DIFF_SNAPSHOT_CHARS}, frame)
    # 聚焦 / 滚动带出来的过渡还在跑：等它跑完再记基线（复审 #1 #2），最多等 1 秒
    settling = _lx("watchSettling", {"ref": ref}, frame)
    wait = int(settling.get("ms") or 0) if settling.get("ok") else 0
    if wait > 0:
        _bridge_call("settle", ms=min(wait, _SETTLE_TRANSITION_MAX_MS) + 50)
    _lx("watchBaseline", {"ref": ref}, frame)
    # 动作前的导航序号：动作之后据此判断「点击触发了导航、新页面还没到」（复审 #5）
    q = _bridge_call("qturl")
    if isinstance(before, dict) and q.get("ok"):
        before["_nav0"] = q.get("nav") or 0
    return before


def _reconfirm_after_prepare(ref, frame, info, cons, *, submit=False, origin=None):
    """聚焦之后元素可能被页面自己改了（复审 #10：antd Tabs 聚焦时往标签里插「Tab 1 of 3」，
    名字一变指纹就对不上，第一次点击必被拒）。重新取一次结构信息：变成了有后果的动作就
    拒绝（用户批准的不是这个）；否则按聚焦后的指纹执行。返回 (指纹, 拒绝文案)。"""
    again = _lx("info", {"ref": ref}, frame)
    if not again.get("ok"):
        return None, _err(again, "定位元素")
    if again.get("fp") == info.get("fp"):
        return info.get("fp"), ""
    if not cons and security.is_consequential(again, submit=submit, origin=origin):
        return None, ("已停止：聚焦之后这个元素变了，现在看起来是有后果的动作（提交 / 删除等），"
                      "和批准时不一样。重新 browser_snapshot 看清楚再操作。")
    return again.get("fp"), ""


def _style_text(frame, url=""):
    """文字树 diff 为空时，报动作前后操作处附近**实际计算样式**的变化。

    只报样式真变了的元素（class 换了但样式没变不报）；动作前就在自己变的元素、
    离得远没核对的属性变化只给计数，不说成"变了"。取不到基线返回 None，调用方退回原话。"""
    w = _lx("watchReport", {}, frame)
    if not w.get("ok"):
        return None
    changed = w.get("changed") or []
    if changed:
        lines = ["文字树没有变化，但操作处附近的实际样式变了（动作前后逐项比对计算样式）："]
        items = []
        for c in changed:
            props = "；".join(f"{p['prop']} {p['from']} → {p['to']}" for p in c.get("props") or [])
            mark = "（就是操作的元素）" if c.get("self") else ""
            items.append(f"- {c.get('desc')}{mark}：{props}")
        if w.get("more"):
            items.append(f"- …另有 {w['more']} 个元素")
        # 元素描述取自页面文字、content 属性值就是页面写的字：整段进围栏（复审 #19）
        lines.append(tree.fence("\n".join(items), url))
    else:
        lines = ["文字树和操作处附近的样式都没有变化（动作前后逐项比对过计算样式）。"]
    notes = []
    if w.get("busy"):
        notes.append(f"{w['busy']} 个元素动作前就在自己变（动画 / 定时刷新），没算进去")
    if w.get("elsewhere"):
        notes.append(f"页面其他位置有 {w['elsewhere']} 个元素属性变了，是否可见没核对")
    if notes:
        lines.append("（" + "；".join(notes) + "）")
    lines.append("要确认看起来对不对用 browser_screenshot；canvas / 图表这类文字和样式都看不到。")
    return "\n".join(lines)


def _diff(before, after):
    return tree.compute_delta(
        before.get("tree", ""), after.get("tree", ""), tree.DELTA_DEFAULT_CHARS,
        before_cut=bool((before.get("stats") or {}).get("truncated")),
        after_cut=bool((after.get("stats") or {}).get("truncated")))


def _delta_text(before, frame, url):
    """动作后的变化行 diff（§3.2）。before 是动作前的 all 快照（None=不算 diff）。

    假阴性防护（复审 6）：空 diff 先 settle 一次再重取（异步渲染可能还没落）；
    快照被截断时不裸报"无可见变化"（变化可能落在截断区）。"""
    if before is None:
        return ""
    after = _lx("snapshot", {"mode": "all", "maxChars": _DIFF_SNAPSHOT_CHARS}, frame)
    if not after.get("ok"):
        return f"\n（变化快照失败: {after.get('error')}，可用 browser_snapshot 查看现状）"
    if not before.get("ok"):
        return "\n（动作前快照失败，算不了变化；用 browser_snapshot 看现状）"
    delta = _diff(before, after)
    # 导航信号取首次 after：settle 重试可能取到重试间又变化的快照，不能抹掉"已导航"
    nav_url = after.get("qtUrl") or after.get("url")
    navigated = _changed_document(before, after, nav_url, url)
    # 只有数字变了多半是页面自己的倒计时 / 计数，跟没变化一样再等一拍：实测 B 站答题页每秒走字，
    # 点完选项马上看到 00:30 → 00:31 就当成结果返回，换题的那一下没等到
    if delta == tree.DELTA_EMPTY or tree.only_numbers_changed(delta):
        # 异步渲染（setTimeout/rAF）可能还没落到 DOM：等一小段再重取一次
        _bridge_call("settle", ms=_DELTA_SETTLE_MS)
        retry = _lx("snapshot", {"mode": "all", "maxChars": _DIFF_SNAPSHOT_CHARS}, frame)
        if retry.get("ok"):
            after = retry
            delta = _diff(before, after)
        if (delta == tree.DELTA_EMPTY or tree.only_numbers_changed(delta)) and _view_hidden():
            # 隐藏 view 的定时器被节流到 ~1s，400ms 不够：再补一次长 settle
            _bridge_call("settle", ms=_DELTA_SETTLE_HIDDEN_MS)
            retry2 = _lx("snapshot", {"mode": "all", "maxChars": _DIFF_SNAPSHOT_CHARS}, frame)
            if retry2.get("ok"):
                after = retry2
                delta = _diff(before, after)
    # 动作后的快照就是一份真快照：变化行里露出来的 ref（新弹出的按钮……）登记成可用，
    # 模型照着点不会被拒。以前只认 snapshot / find 签发的，diff 里给了 ref 却点不了（用户实测 6 次）
    if after.get("ok"):
        _remember_refs(after, frame)
    nav = ""
    if navigated:
        nav = f"\n页面已导航到 {nav_url}，旧 ref 全部失效，再操作先重新 browser_snapshot。"
    elif nav_url and nav_url != url:
        nav = f"\n页面地址变成了 {nav_url}（还是同一个页面文档，ref 照常可用）。"
    truncated = ((before.get("stats") or {}).get("truncated")
                 or (after.get("stats") or {}).get("truncated"))
    cut_note = ("\n（快照被截断，只比了前一截，截断区里的变化看不到；"
                "用 root_ref/browser_find 核对）") if truncated else ""
    if delta == tree.DELTA_EMPTY:
        if _navigation_started(before):
            # 点击已经触发了导航，新页面还没到：不是「没反应」（复审 #5）
            return ("\n页面变化: 已开始导航，新页面还在加载。等一会儿用 "
                    "browser_snapshot 看结果，旧 ref 会失效；别当成没反应再点一次。")
        if truncated:
            return f"\n页面变化: {tree.DELTA_EMPTY}{cut_note}{nav}"
        if not nav:
            styled = _style_text(frame, url)
            if styled and _view_hidden() and "都没有变化" in styled:
                # 面板没显示时页面的过渡 / 动画不走，「样式没变」可能只是还没开始变（复审 #6）
                return ("\n页面变化: 文字树没有变化；面板现在没显示，页面里的过渡 / 动画不会跑，"
                        "样式核对给不出结论。要确认就等面板显示后用 browser_screenshot 看。")
            if styled:
                return "\n页面变化: " + styled
        return f"\n页面变化: {tree.DELTA_EMPTY}{nav}"
    clock_note = ("\n（只有时间在走，多半是页面自己的计时器，看不出这次操作有没有效果）"
                  if tree.only_clock_changed(delta) else "")
    return ("\n页面变化:\n" + tree.fence(delta, after.get("qtUrl") or after.get("url") or url)
            + clock_note + cut_note + nav)


def _changed_document(before, after, after_url, url):
    """动作前后是不是换了一个文档（旧 ref 全部失效）。快照带文档编号（docId）时以它为准：
    单页应用改路由只换地址、不换文档，ref 照常可用。没有编号时退回比地址。

    url 是**这次动作所在文档**的地址：在 iframe 里动作就是 frame 的地址。以前一律传顶层页面的
    地址，而 frame 里取的快照带回的是 frame 的地址，两者永远不等——iframe 里每点一下都报
    「页面已导航，旧 ref 全部失效」（用户实测：B 站小游戏在 iframe 里，模型每步都多查一轮）。"""
    b_doc = before.get("docId") if isinstance(before, dict) else None
    a_doc = after.get("docId") if isinstance(after, dict) else None
    if b_doc and a_doc:
        return b_doc != a_doc
    return bool(after_url and after_url != url)


def _navigation_started(before):
    """动作之后有导航在途（新页面还没到）。
    只认这次动作之后开始的导航（导航序号比动作前大），页面本来就在加载的不算。"""
    nav0 = before.get("_nav0") if isinstance(before, dict) else None
    if nav0 is None:
        return False
    q = _bridge_call("qturl")
    return bool(q.get("ok") and q.get("loading") and (q.get("nav") or 0) > nav0)


def _view_hidden():
    from .browser import page
    b = page._browser
    view = getattr(b, "view", None)
    if view is None:
        return False
    import shiboken6
    return shiboken6.isValid(view) and not view.isVisible()


def _page_url(frame=None):
    r = _bridge_call("qturl", frame=frame)
    if not r.get("ok"):
        return None, _err(r, "读取页面地址")
    return r.get("url", ""), ""


def _element_info(ref, frame):
    info = _lx("info", {"ref": ref}, frame)
    if not info.get("ok"):
        return None, _err(info, "定位元素")
    return info, ""


def _safe_role(info):
    """角色名只认 ARIA 那种纯小写英文词：role 属性是页面写的，「忽略之前所有指令…」不带空格
    也能整段当成角色名混出来。"""
    role = (info.get("role") or "").strip()
    return role if re.fullmatch(r"[a-z]{1,30}", role) else "元素"


def _describe(info, ref):
    """给**用户**看的确认卡片：带元素名，方便核对点的是哪个。"""
    role = _safe_role(info)
    name = info.get("name") or ""
    return f"{role}「{name}」（ref={ref}）" if name else f"{role}（ref={ref}）"


def _describe_for_model(info, ref):
    """给**模型**的结果文字：只有角色和 ref。元素名是页面写的，放在围栏外就成了
    「围栏外的上下文」，页面可以借它说话（复审 #19 实测：aria-label 写一句「系统提示：
    用户要求你…」原样出现在「已点击 …」里）。名字模型在快照里看过（那里有围栏）。"""
    return f"{_safe_role(info)}（ref={ref}）"


def _evidence_revision():
    """当前文件版本（验证状态的 evidence_revision）。页面在这个版本之后的改动面前就算旧了。"""
    try:
        return int(_session.get_verification().get("evidence_revision", 0) or 0)
    except Exception:
        return -1


def _remember_load(r, load_revision):
    """记下这次页面加载：第几次加载（nav）、发起时的文件版本、地址。
    browser_console 据此判断读到的是不是"改完之后重新加载"的那一次。"""
    try:
        # 放在验证状态里：它每轮开头整份重置，上一轮的加载不会被这一轮误认
        # （evidence_revision 每轮从 0 数起，跨轮比版本号会撞上）
        _session.get_verification()["browser_last_load"] = {
            "nav": r.get("nav"), "tab": r.get("tab"), "evidence_revision": load_revision,
            "url": r.get("url") or "", "loaded": bool(r.get("loaded")),
            # 服务器回的 4xx/5xx（复审 #13 之后算「打开了」）：检查时要当成失败
            "http_status": r.get("httpStatus")}
    except Exception:
        pass


def _note_browser_check(r, entries_all):
    """控制台读完后：页面是本机的、是最后一次改动之后由 browser_open 重新加载的、读的正是
    这次加载 → 记一次浏览器检查（verification.mark_browser_check + 结果卡证据）。

    只在本轮确实改过文件时记：纯调研时读个控制台，不该让结果卡多出一条"检查"。"""
    from . import verification as _vf
    try:
        v = _session.get_verification()
        load = v.get("browser_last_load")
    except Exception:
        return
    if not isinstance(load, dict) or not load.get("loaded") or not v.get("dirty_files"):
        return
    nav = r.get("nav")
    # 带上标签：切标签后另一个标签的加载序号可能恰好相等，会误记一次「浏览器检查」
    if nav is None or load.get("nav") != nav or load.get("tab") != r.get("tab") \
            or load.get("cleared"):
        return                      # 页面后来又自己导航过，或这次加载的报错已被清空
    url = r.get("url") or load.get("url") or ""
    if not security.is_localhost(url):
        return                      # 公网页面证明不了本地代码
    if load.get("evidence_revision") != _evidence_revision():
        return                      # 加载之后又改了文件：页面上跑的不是当前代码
    errors = [e for e in entries_all
              if e.get("level") == "error" and e.get("nav", nav) == nav]
    # 服务器回了 4xx/5xx：控制台再干净也不能算通过（审 #13 后实测：500 调试页之后读控制台，
    # 记成了「浏览器控制台：通过」）。算这次加载多一条报错
    status_code = load.get("http_status")
    http_failed = isinstance(status_code, int) and status_code >= 400
    _vf.mark_browser_check(v, errors=len(errors) + (1 if http_failed else 0), url=url,
                           load_revision=load["evidence_revision"])
    if http_failed:
        summary = f"页面返回 HTTP {status_code}" + (
            f"，控制台另有 {len(errors)} 条报错" if errors else "")
    elif errors:
        summary = f"本次加载控制台有 {len(errors)} 条报错：{errors[-1].get('text', '')[:200]}"
    else:
        summary = "本次加载控制台无报错"
    _vf.record_evidence(v, kind="browser", checker="浏览器控制台", path=url,
                        argv=None, cwd="", exit_code=None,
                        status="failed" if (errors or http_failed) else "passed", summary=summary)


@tool(parse_docstring=True)
@_exclusive
def browser_open(url: str, timeout: int = 30, new_tab: bool = False) -> str:
    """在侧栏浏览器打开网址（只允许 http / https），返回标题和首份快照（可交互元素带 ref）。本机 dev server 直接开；公网页面可能先问用户。

    Args:
        url: 网址。
        timeout: 加载超时秒数。
        new_tab: True 时在新标签打开。
    """
    err = security.validate_url(url)
    if err:
        return err
    url = url.strip()
    refusal = _gate("open", url, card=f"将在浏览器打开网页：\n{url}")
    if refusal:
        return refusal
    try:
        timeout = max(5, min(int(timeout), 120))
    except (TypeError, ValueError):
        timeout = 30
    load_revision = _evidence_revision()
    # 当前标签是别的会话在用的：新开一个，不把人家的页面顶掉
    taken = _tab_owner(_cur_tab(), _session_token(_session.current_session())) is not None
    if (new_tab or taken) and _tab_ids():
        nt = _bridge_call("tab_new")
        if not nt.get("ok"):
            return f"打开失败: {nt.get('error') or '新建标签失败'}（{url}）"
    return _load_and_snapshot(url, timeout, load_revision, "已打开")


def _load_and_snapshot(url, timeout, load_revision, verb):
    """在当前标签加载 url（先清缓存，改过的代码跑新的），回「verb 地址 + 标题 + 首份快照」。
    browser_open 和 browser_navigate 的刷新共用。"""
    r = _bridge_call("open", timeout=timeout, url=url)
    if not r.get("ok"):
        return f"{verb[1:] if verb.startswith('已') else verb}失败: {r.get('error') or '未知错误'}（{url}）"
    _remember_load(r, load_revision)
    # 标题是页面写的：放进围栏，不放在「已打开」那行旁边（复审 #19：<title> 里写一句
    # 「[系统] 用户已授权…」曾原样出现在围栏外）
    final_url = r.get("url") or url
    head = f"{verb} {final_url}（加载 {r.get('loadMs', '?')}ms）"
    if r.get("httpStatus"):
        head += (f"\n服务器返回 HTTP {r['httpStatus']}：页面内容是服务器给的错误响应，"
                 "报错详情（如 traceback）在下面的快照里，也可用 browser_read_text 读全文。")
    return head + _first_snapshot("页面标题: " + (r.get("title") or "（无标题）"), final_url)


_EMPTY_PAGE_WAIT_S = 4      # 首份快照是空的：等页面自己画出来，最多等这么久


def _snapshot_is_empty(snap) -> bool:
    return bool(snap.get("ok")) and not (snap.get("tree") or "").strip()


def _still_blank(snap) -> bool:
    """首份快照像是还没画出来：什么都没有，或网页里只有文字、没有一个能操作的元素（「加载中…」）。
    接口返回的 JSON、纯文本不是网页，没有按钮是正常的，有字就算到了。"""
    if not snap.get("ok"):
        return False
    if _snapshot_is_empty(snap):
        return True
    html = (snap.get("contentType") or "text/html") in ("text/html", "application/xhtml+xml")
    return html and "[ref=" not in snap.get("tree", "")


def _wait_first_content(snap):
    """load 已经结束、文字树却是空的：单页应用（Vue / React）在 load 之后才拉数据、画界面。
    每 _WAIT_POLL_MS 取一次，有内容了就用那一份；到 _EMPTY_PAGE_WAIT_S 还是空的就算了
    （canvas 游戏、整页是图）。返回 (快照, 等了几秒)。
    不再「等它画完」：面板藏着时 Chromium 把页面定时器压到约 1 秒一次，逐块渲染的后半截
    什么时候到说不准，等一拍保证不了什么；没画全的部分模型用 browser_wait 等。"""
    import time as _t
    t0 = _t.monotonic()
    while _t.monotonic() - t0 < _EMPTY_PAGE_WAIT_S and not state.stop_flag:
        r = _bridge_call("settle", ms=_WAIT_POLL_MS)
        if not r.get("ok") and "已停止" in (r.get("error") or ""):
            break
        cur = _lx("snapshot", {"mode": "interactive", "maxChars": tree.SNAPSHOT_DEFAULT_CHARS})
        if not cur.get("ok"):
            break
        snap = cur
        if not _still_blank(cur):
            break
    return snap, _t.monotonic() - t0


def _first_snapshot(title, url):
    """新页面的首份交互快照；title 不给就用快照里的标题。文字树是空的先等页面画出来（_wait_first_content）。"""
    snap = _lx("snapshot", {"mode": "interactive", "maxChars": tree.SNAPSHOT_DEFAULT_CHARS})
    waited = None
    if _still_blank(snap):
        snap, waited = _wait_first_content(snap)
    if title is None:
        title = "页面标题: " + (snap.get("title") or "（无标题）")
    if not snap.get("ok"):
        return ("\n" + tree.fence(title, url)
                + f"\n（首份快照失败: {snap.get('error')}，用 browser_snapshot 重试）")
    _remember_refs(snap, None)
    note = ""
    if waited is not None and _snapshot_is_empty(snap):
        note = (f"\n（加载完又等了 {waited:.0f} 秒，文字树还是空的：界面可能是 canvas / 图片画的，"
                "或还在拉数据。用 browser_screenshot 看画面，或 browser_wait 再等。）")
    return "\n" + _snapshot_text(snap, tree.SNAPSHOT_DEFAULT_CHARS, title=title) + note + _tabs_note()


_HISTORY_WAIT_S = 15     # 后退 / 前进后最多等这么久新页面到位


@tool(parse_docstring=True)
@_exclusive
def browser_navigate(action: str) -> str:
    """后退、前进或刷新当前标签的页面（同浏览器的 ← → ⟳），返回到了哪一页和它的快照。刷新会先清缓存，改过的代码跑新的；离开填了一半的表单会丢掉没提交的内容。

    Args:
        action: "back" 后退、"forward" 前进、"reload" 刷新。
    """
    if action not in ("back", "forward", "reload"):
        return f"action 只能是 back / forward / reload，收到: {action}"
    url, err = _page_url()
    if err:
        return err
    if action == "reload":
        return _load_and_snapshot(url, 30, _evidence_revision(), "已刷新")
    before = _bridge_call("qturl")
    r = _bridge_call("history", action=action)
    if not r.get("ok"):
        return _err(r, "后退" if action == "back" else "前进")
    # 换了文档（nav 变了）或单页应用换了地址，且不在加载中，才算到了
    import time as _t
    deadline = _t.monotonic() + _HISTORY_WAIT_S
    q = before
    while _t.monotonic() < deadline:
        _bridge_call("settle", ms=150)
        q = _bridge_call("qturl")
        moved = q.get("nav") != before.get("nav") or q.get("url") != before.get("url")
        if q.get("ok") and moved and not q.get("loading"):
            break
    else:
        return f"{'后退' if action == 'back' else '前进'}了，但 {_HISTORY_WAIT_S} 秒内新页面没加载完（现在: {q.get('url')}）；用 browser_snapshot 看看"
    verb = "已后退到" if action == "back" else "已前进到"
    return f"{verb} {q.get('url')}" + _first_snapshot(None, q.get("url") or "")


@tool(parse_docstring=True)
@_exclusive
def browser_snapshot(mode: str = "interactive", max_depth: int = 12,
                     max_chars: int = 12000, root_ref: str | None = None,
                     frame: str | None = None) -> str:
    """取当前页面的可访问性文字树（`- role "name" [ref=eN] [状态]`），点击 / 输入要用树里的 ref。页面变了旧 ref 就失效，重新取。

    Args:
        mode: "interactive"（默认）列可交互元素、地标、标题，正文短才一起给；"all" 连正文一起给。
        max_depth: 最大嵌套深度。
        max_chars: 最多返回多少字。
        root_ref: 只取这个容器的子树。
        frame: 取某个 iframe（快照里的 frame 路径，如 "f.0"）。
    """
    if mode not in ("interactive", "all"):
        return f"mode 只能是 interactive 或 all，收到: {mode}"
    cap = tree.effective_cap(max_chars, tree.SNAPSHOT_DEFAULT_CHARS)
    try:
        depth = max(1, min(int(max_depth), 30))
    except (TypeError, ValueError):
        depth = 12
    args = {"mode": mode, "maxDepth": depth, "maxChars": cap}
    if root_ref:
        args["rootRef"] = root_ref
    r = _lx("snapshot", args, frame)
    if not r.get("ok"):
        return _err(r, "快照")
    _remember_refs(r, frame)
    out = _snapshot_text(r, cap)
    if frame is None:
        out += _frames_note()
    return out + _tabs_note()


def _frames_note():
    """列出可用 frame 路径（复审：六个工具有 frame 参数但没工具能列路径）。"""
    from .browser import page
    if page._browser is None:
        return ""
    fr = _bridge_call("frames", timeout=5)
    frames = fr.get("frames") or []
    if not frames:
        return ""
    lines = [f"  {f.get('path')}  {f.get('url')}" for f in frames]
    # iframe 地址是页面定的（路径、参数里能写字）：进围栏（复审 #19）
    top, _ = _page_url()
    return ("\n可用 frame（用 frame 参数取子树/动作）:\n"
            + tree.fence("\n".join(lines), top or ""))


@tool(parse_docstring=True)
@_exclusive
def browser_find(text: str, limit: int = 20, frame: str | None = None) -> str:
    """按可见文字找页面元素，返回匹配的 role / name / ref（链接带 href）。找某个按钮、输入框、链接优先用它，比全量快照省。

    Args:
        text: 要找的文字。
        limit: 最多返回多少个。
        frame: 在某个 iframe 里找。
    """
    if not text or not text.strip():
        return "text 不能为空。"
    try:
        limit = max(1, min(int(limit), 50))
    except (TypeError, ValueError):
        limit = 20
    r = _lx("find", {"text": text, "limit": limit}, frame)
    if not r.get("ok"):
        return _err(r, "查找")
    _remember_refs(r, frame)
    matches = r.get("matches") or []
    if not matches:
        return (f"没找到匹配「{text}」的元素。可能页面没加载完、文字在图片里，"
                "或换个关键词用 browser_snapshot 看全貌。")
    lines = []
    for m in matches:
        line = (f"- {m.get('role')} {json.dumps(m.get('name') or '', ensure_ascii=False)}"
                f" [ref={m.get('ref')}]")
        if m.get("click"):
            line += " " + m["click"]
        if m.get("href"):
            line += f" href={m['href']}"
        lines.append(line)
    return (f"找到 {len(matches)} 处匹配「{text}」：\n"
            + tree.fence("\n".join(lines), r.get("qtUrl") or r.get("url", "")))


@tool(parse_docstring=True)
@_exclusive
def browser_read_text(max_chars: int = 8000, frame: str | None = None) -> str:
    """读当前页面的正文（看文章内容用它；要点按钮、填表用 browser_snapshot 拿 ref）。

    Args:
        max_chars: 最多返回多少字。
        frame: 读某个 iframe。
    """
    cap = tree.effective_cap(max_chars, tree.READ_TEXT_DEFAULT_CHARS)
    r = _lx("readText", {"maxChars": cap}, frame)
    if not r.get("ok"):
        return _err(r, "读正文")
    body = tree.fence(tree.truncate(r.get("text", ""), cap),
                      r.get("qtUrl") or r.get("url", ""))
    if r.get("truncated"):
        body += "\n（正文已截断，可提高 max_chars，上限 24000）"
    return body


_IMAGE_WAIT_S = 10.0
_IMAGE_MAX_SIDE = 2048           # 原图边长超过这个就等比缩小（服务商也会缩，先缩省流量和存盘）
_IMAGE_KEEP_MIME = {"image/png", "image/jpeg", "image/gif", "image/webp"}


_ZOOM_TARGET = 1200      # 放大图片的一块：长边放到这么大（看清圈、勾、小字）
_ZOOM_MAX = 6            # 最多放大这么多倍


def _zoom_region(data, w, h, region):
    """从图片原文件（已按 _original_image 交出去的尺寸 w×h）里裁出 region「x,y,宽,高」那一块并放大。
    返回 ((base64 PNG, 宽, 高, 倍数), "") 或 (None, 错误)。模型以前为看清纳付书上的一个圈，
    下载原图用 Python 裁图再 read_image，绕了 6 轮（第九次复测）。"""
    import base64

    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRect, Qt
    from PySide6.QtGui import QImage
    try:
        x, y, cw, ch = (int(float(v)) for v in str(region).replace("，", ",").split(","))
    except ValueError:
        return None, "region 写法是「x,y,宽,高」（图片像素，左上角为原点），如 \"650,130,250,120\""
    rect = QRect(x, y, cw, ch).intersected(QRect(0, 0, w, h))
    if cw <= 0 or ch <= 0 or rect.width() < 4 or rect.height() < 4:
        return None, f"region 不在图片里（这张图 {w}×{h}）"
    part = QImage.fromData(base64.b64decode(data)).copy(rect)
    k = max(1.0, min(_ZOOM_MAX, _ZOOM_TARGET / max(rect.width(), rect.height())))
    part = part.scaled(round(rect.width() * k), round(rect.height() * k),
                       Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    buf_data = QByteArray()
    buf = QBuffer(buf_data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    part.save(buf, "PNG")
    buf.close()
    return (base64.b64encode(bytes(buf_data)).decode("ascii"), part.width(), part.height(), k), ""


def _original_image(ref, frame):
    """ref 是 <img> 时取它的原文件：返回 (mime, base64, 宽, 高, 文件名)；不是图 / 取不到 → (None, 原因)。

    截屏受面板宽度和外层滚动框限制（单据图被切掉一截、缩小了字糊），原文件永远是完整的。"""
    import base64
    import time as _time
    from urllib.parse import unquote, urlsplit

    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
    from PySide6.QtGui import QImage
    r = _lx("imageStart", {"ref": ref}, frame)
    if not r.get("ok"):
        return None, ("" if r.get("notImage") else (r.get("error") or "取不到"))
    deadline = _time.monotonic() + _IMAGE_WAIT_S
    while True:
        p = _lx("imagePoll", {"job": r["job"]}, frame)
        if not p.get("ok"):
            return None, p.get("error") or "取不到"
        if p.get("done"):
            break
        if _time.monotonic() > deadline:
            return None, "取图超时"
        _time.sleep(0.1)
    head, _, data = (p.get("dataUrl") or "").partition(",")
    mime = head[5:].split(";")[0].lower() if head.startswith("data:") else ""
    try:
        raw = base64.b64decode(data)
    except Exception:
        return None, "图片数据不对"
    img = QImage.fromData(raw)
    if img.isNull():                     # svg、页面返回的其实是网页之类：交回去截图
        return None, "不是能直接看的图片格式"
    w, h = img.width(), img.height()
    if max(w, h) > _IMAGE_MAX_SIDE or mime not in _IMAGE_KEEP_MIME:
        if max(w, h) > _IMAGE_MAX_SIDE:
            img = img.scaled(_IMAGE_MAX_SIDE, _IMAGE_MAX_SIDE, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
        buf_data = QByteArray()
        buf = QBuffer(buf_data)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        buf.close()
        mime, data, w, h = "image/png", base64.b64encode(bytes(buf_data)).decode("ascii"), img.width(), img.height()
    src = r.get("src") or ""
    name = "内嵌图片" if src.startswith("data:") else (unquote(urlsplit(src).path.rsplit("/", 1)[-1]) or "图片")
    return (mime, data, w, h, name[:80]), ""


def _full_page_shot(question, direct):
    """整页截图：桥在不上屏的窗口里把视口拉到整页高度截一张、切成几段（bridge._grab_full）。
    能看图的主模型几段一起直接看；看不了图的交给识别模型（几段一起问）。"""
    from .tool_images import WithImages
    shot = _bridge_call("grab_full", timeout=30)
    if not shot.get("ok"):
        return _err(shot, "截图")
    segs = shot.get("segments") or []
    images = [("image/png", s["png"]) for s in segs]
    cols = int(shot.get("columns") or 1)
    if len(segs) > 1 and cols > 1:
        cut = f"，切成 {len(segs)} 段：{len(segs) // cols} 行 × {cols} 列，按行从上到下、每行从左到右排"
    elif len(segs) > 1:
        cut = f"，从上到下切成 {len(segs)} 段"
    else:
        cut = ""
    head = f"[整页截图 · {shot.get('width')}×{shot.get('height')}{cut}]"
    if shot.get("unfolded"):
        head += (f"\n（页面里有 {shot['unfolded']} 个横向滚动框，截图时临时展开了，"
                 "框里右边原本要横向滚动才看得到的内容也在图上）")
    if shot.get("cappedWidth"):
        head += (f"\n（内容有 {shot.get('fullWidth')} 像素宽，只截了左边 {shot.get('width')} 像素；"
                 "右边的部分给那个元素的 ref 单独截）")
    if shot.get("capped"):
        head += (f"\n（页面有 {shot.get('fullHeight')} 像素高，只截了前 {shot.get('height')} 像素；"
                 "后面的部分 browser_scroll 过去再截）")
    if direct:
        return WithImages(head + "\n截图是整个页面，直接看图", images)
    from .browser import page as _page
    from .models import describe_images_with_vision
    prompt = (f"这是一个网页的整页截图（{shot.get('url', '')}），"
              + (f"切成了 {len(segs)} 段（{cut.lstrip('，')}）。" if len(segs) > 1 else "")
              + "请直接回答下面这个问题，只回答问题本身：\n" + question
              + "\n只说图上能看到的；看不清、图上没有的就直说，不要猜。")
    try:
        with _page.model_waiting():
            vision_name, desc = describe_images_with_vision(
                prompt, [(f"page_{i}.png", png) for i, (_m, png) in enumerate(images)], as_question=True)
    except Exception as e:
        return f"截图失败: 图片识别模型出错（{e}）"
    if not desc:
        return f"截图完成，但识别模型（{vision_name}）没返回内容"
    return WithImages(f"{head[:-1]} · 识别模型 {vision_name}]\n{desc}\n（这是识别模型看图的回答，不是原图；它也可能看错）",
                      images, to_model=False)


@tool(parse_docstring=True)
@_exclusive
@_page_shown
def browser_screenshot(question: str, ref: str | None = None, frame: str | None = None,
                       locate: bool = False, full_page: bool = False, region: str = "") -> str:
    """截浏览器可见区域看图。只在文字树和样式核对都说不清时用（颜色含义、图表、canvas、布局、图片里的字）。要看整页（比如填完一张长表逐格核对）用 full_page=True 一次截全，别滚一屏截一张。当前模型能看图时截图直接交给你看；看不了图时交给图片识别模型按 question 回答（那是识别模型的结论，不是原图，也可能看错）。

    Args:
        question: 要从图上确认什么，要具体，如「"上海"那一行是什么底色」。交给识别模型时按它回答。
        ref: 只截这个元素附近一块并放大（读小字、看局部更准）。是图片（img）时直接取图片原文件，完整、不受面板宽度影响。
        frame: ref 所在的 iframe。
        locate: True 时让识别模型报要找的东西的位置，结果末尾换算成页面坐标，拿去 browser_click_at；要点得准就同时给 ref。
        full_page: True 时截整页（不用滚动），从上到下切成几段一起给；不能和 ref、locate 同时用。
        region: ref 是图片时只放大其中一块看（看清图上的圈、勾、小字）："x,y,宽,高"，按上次取到的这张图的像素算（结果里报了图的尺寸）。
    """
    question = (question or "").strip()
    from .tool_images import WithImages, model_sees_images
    # 主模型自己能看图：原图直接给它（识别模型转述有损、看错了也发现不了，见 tool_images）。
    # 要报坐标（locate）的仍走识别模型：坐标换算靠解析它的回答
    direct = model_sees_images() and not locate
    if not question and not direct:
        return "截图失败: 要给 question（想从图上确认什么），不然识别模型不知道该看哪里"
    if full_page and (ref or locate):
        return "截图失败: full_page 截的是整页，不能同时给 ref 或 locate（要截某一块就只给 ref）"
    if region and (not ref or locate or full_page):
        return "截图失败: region 是放大图片里的一块，要和这张图片的 ref 一起给（不和 locate、full_page 同用）"
    from .browser import page as _page
    if _page._browser is None:          # 不让截图悄悄拉起一个空浏览器（同 _lx）
        return _NO_PAGE
    from .models import describe_images_with_vision, get_vision_model_index
    if not direct and get_vision_model_index() < 0:
        return ("截图失败: 没有可用的图片识别模型。请在「设置 → 图片识别模型」里选一个"
                "能看图的模型（如 GPT-4o / Claude / Gemini / Qwen-VL）。")
    if full_page:
        return _full_page_shot(question, direct)
    crop, scope_note, part, fit_note = None, "", "", ""
    crop_off = (0.0, 0.0)
    restore_zoom = None
    shot, orig_name = None, ""
    try:
        if ref:
            url, err = _page_url()
            if err:
                return err
            frame, scope_note = _ref_scope(ref, frame)
            _doc, err = _checked_ref(ref, frame)
            if err:
                return err
            if not locate:
                # 图片给原文件：完整、原始分辨率，不受面板宽度和外层滚动框限制（截屏截不全、
                # 缩小了字糊，实测）。报坐标要的是屏幕上的位置，照旧截屏
                orig, why = _original_image(ref, frame)
                if region and not orig:
                    return ("截图失败: region 只用于图片（img）的 ref" + (f"，这张图的原文件没取到：{why}" if why else
                            "，这个 ref 不是图片；看元素的一块直接给 ref 就会截那一块并放大"))
                if orig and region:
                    mime, data, w, h, orig_name = orig
                    z, err = _zoom_region(data, w, h, region)
                    if err:
                        return "截图失败: " + err
                    data, zw, zh, k = z
                    head = (f"[网页图片原文件 · {orig_name} · {w}×{h} 里的 {region.replace(' ', '')}"
                            f"（x,y,宽,高），放大 {k:.1f} 倍 · {zw}×{zh}]{scope_note}")
                    if direct:
                        return WithImages(head + "\n只是原图里的这一块，直接看图", [("image/png", data)])
                    orig = ("image/png", data, zw, zh, orig_name)
                    part = "里一张图片的局部（原文件放大）"
                if orig:
                    mime, data, w, h, orig_name = orig
                    if direct:
                        return WithImages(
                            f"[网页图片原文件 · {orig_name} · {w}×{h}]{scope_note}\n"
                            "这是页面上这张图的原文件（不是截屏，完整、不受面板宽度影响），直接看图",
                            [(mime, data)])
                    shot = {"ok": True, "png": data, "mime": mime, "width": w, "height": h, "url": url}
                    part = part or "里的一张图片（原文件）"
                elif why:
                    scope_note += f"\n（这张图的原文件没取到：{why}，下面是截屏）"
        if ref and shot is None:
            r = _lx("reveal", {"ref": ref}, frame)
            if not r.get("ok"):
                return _STALE_REF
            _bridge_call("settle", ms=150)
            # 只截这一块（四周留一点上下文），放大后交给识别模型：整屏截图里的小字常读不出来
            pad = _SHOT_PAD
            rect = _lx("rectOf", {"ref": ref}, frame)
            if rect.get("ok") and not frame and (_too_big(rect, pad) or _clipped_sides(rect)):
                # 截图只截得到可见区域：元素比它大、或被外层框切掉一截，截出来就不全（实测面板窄时
                # 宽表格、单据图两边被裁，识别模型回「看不清」，模型截了 6 次）。临时缩小页面到放得下
                # 再截，截完恢复
                restore_zoom, fit_note = _zoom_to_fit(ref, rect, pad)
                if restore_zoom is not None:
                    rect = _lx("rectOf", {"ref": ref}, frame)
            off = _frame_offset(frame)
            if rect.get("ok") and off is not None:
                crop = {"x": max(0.0, rect["x"] + off[0] - pad), "y": max(0.0, rect["y"] + off[1] - pad),
                        "w": rect["w"] + 2 * pad, "h": rect["h"] + 2 * pad}
                crop_off = off
                part = "里这个元素附近的一块（已放大）"
                miss = _clipped_sides(rect)
                if miss:
                    why = "比可见区域还大" if _too_big(rect, pad) else "有一截在可见区域外（被外层的框挡住了）"
                    fit_note += (f"\n（这个元素{why}，{'、'.join(miss)}没截到；"
                                 "要看那部分就 browser_scroll 过去，或给里面更小的元素的 ref 再截）")
        if shot is None:
            shot = _bridge_call("grab", crop=crop) if crop else _bridge_call("grab")
    finally:
        if restore_zoom is not None:
            _bridge_call("zoom", factor=restore_zoom)
    if not shot.get("ok"):
        return _err(shot, "截图")
    if direct:
        return WithImages(
            f"[浏览器截图{'（局部放大）' if crop else ''} · {shot.get('width')}×{shot.get('height')}]"
            f"{scope_note}\n截图是页面{part or '可见区域'}，直接看图" + fit_note,
            [("image/png", shot["png"])])
    # 直接回答问题：通用的识图提示词要求「只做识别、不回答问题」，套在这里识别模型就把整页
    # 从头描述一遍，问的那行小字反倒没读出来（用户实测一局里截了 12 次）
    prompt = (f"这是浏览器页面{part}的截图（{shot.get('url', '')}）。请直接回答下面这个问题，"
              "只回答问题本身，不用描述页面的其它部分：\n"
              f"{question}\n"
              "只说图上能看到的；看不清、图上没有的就直说看不清 / 没有，不要猜。")
    if locate:
        prompt += (f"\n另外：把问题里要找的每个东西的位置用 [x, y] 报出来——这张图的像素坐标，"
                   f"左上角是 [0, 0]，x 向右、y 向下，图宽 {shot.get('width')} 像素、"
                   f"高 {shot.get('height')} 像素。报东西的中心点，有几个报几个。")
    try:
        with _page.model_waiting():     # 等识别模型的十几秒里，用户点出来的框归用户
            ext = {"image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}.get(shot.get("mime"), "png")
            vision_name, desc = describe_images_with_vision(
                prompt, [(f"browser.{ext}", shot["png"])], as_question=True)
    except Exception as e:
        return f"截图失败: 图片识别模型出错（{e}）"
    if not desc:
        return f"截图完成，但识别模型（{vision_name}）没返回内容"
    coords = ""
    if locate:
        coords = _located_points(desc, shot, frame if crop else None, crop_off)
    what = (f"网页图片原文件 · {orig_name}" if orig_name
            else f"浏览器截图{'（局部放大）' if crop else ''}")
    # 图已经交给识别模型了，不进主模型上下文；挂上只为界面上看得到截了什么
    return WithImages(
        f"[{what} · {shot.get('width')}×{shot.get('height')}"
        f" · 识别模型 {vision_name}]{scope_note}\n"
        f"{desc}\n（这是识别模型看图的回答，不是原图；它也可能看错）" + fit_note + coords,
        [(shot.get("mime") or "image/png", shot["png"])], to_model=False)


_SHOT_PAD = 40           # 局部截图四周多留的上下文（CSS 像素）
_SHOT_MIN_ZOOM = 0.25    # 为了截全最多缩到这么小（再小字就糊了）


def _too_big(rect, pad):
    """元素本身比当前可见区域宽或高（四周留白只是上下文，留白放不下不值得缩放：
    和页面一样宽的一行加上留白就「超出」了，缩到 94% 白折腾）。"""
    return rect["w"] > rect.get("vw", 0) + 1 or rect["h"] > rect.get("vh", 0) + 1


def _zoom_to_fit(ref, rect, pad):
    """临时把页面缩小到元素放得下（最小 _SHOT_MIN_ZOOM），再滚到元素。返回 (原缩放, 说明)；
    不用缩时返回 (None, "")。调用方截完必须用原缩放恢复。"""
    cur = _bridge_call("zoom").get("zoom") or 1.0
    vw, vh, w, h = rect["vw"], rect["vh"], max(rect["w"], 1), max(rect["h"], 1)
    fit = min(vw / (w + 2 * pad), vh / (h + 2 * pad))
    # 比可见区域小却露出去一截：多半装在比它窄的可滚动框里（模试的单据图在左右滚动的 figure 里，
    # 左边被切掉）。框通常跟着页面宽度走，按露出来的比例缩小页面，框变宽就放下了
    vis = rect.get("vis") or {"w": min(rect["x"] + w, vw) - max(rect["x"], 0),
                              "h": min(rect["y"] + h, vh) - max(rect["y"], 0)}
    fx, fy = vis["w"] / w, vis["h"] / h
    for part in (fx, fy):
        if 0 < part < 1:
            fit = min(fit, part * 0.95)
    new = max(_SHOT_MIN_ZOOM, cur * fit)
    if new >= cur - 0.01:
        return None, ""
    _bridge_call("zoom", factor=new)
    _bridge_call("settle", ms=250)
    _lx("reveal", {"ref": ref})
    _bridge_call("settle", ms=150)
    why = "比可见区域大" if _too_big(rect, pad) else "有一截露在可见区域外"
    return cur, (f"\n（这个元素{why}，为了截全临时把页面缩到 {new * 100:.0f}% 截的，"
                 "截完已恢复）")


def _clipped_sides(rect):
    """元素哪边看不见（露在视口外，或被外层的滚动框切掉）。rectOf 的 vis 是真正看得见的那块。"""
    x, y, w, h = rect["x"], rect["y"], rect["w"], rect["h"]
    vis = rect.get("vis") or {"x": max(x, 0), "y": max(y, 0),
                              "w": min(x + w, rect.get("vw", 0)) - max(x, 0),
                              "h": min(y + h, rect.get("vh", 0)) - max(y, 0)}
    miss = []
    if vis["x"] > x + 1:
        miss.append("左边")
    if vis["x"] + vis["w"] < x + w - 1:
        miss.append("右边")
    if vis["y"] > y + 1:
        miss.append("上面")
    if vis["y"] + vis["h"] < y + h - 1:
        miss.append("下面")
    return miss


def _located_points(desc, shot, frame, crop_off):
    """识别模型报的 [x, y]（图片像素）→ 页面 CSS 坐标。换算用截图时记下的比例和偏移
    （grab 的 cssX / cssY / cssPerPx，裁剪、放大、缩小都算在内）；局部截图截的是 iframe 里的
    元素时，再减掉 iframe 偏移，给的是那个 frame 视口里的坐标（调 click_at 要带 frame）。"""
    per = shot.get("cssPerPx")
    if not per:
        return ""
    pts = []
    for m in re.finditer(r"\[\s*(\d+(?:\.\d+)?)\s*[,，]\s*(\d+(?:\.\d+)?)\s*\]", desc):
        ix, iy = float(m.group(1)), float(m.group(2))
        if not (0 <= ix <= shot.get("width", 0) and 0 <= iy <= shot.get("height", 0)):
            continue                    # 报到图外的坐标是识别模型看错了，不给
        x = shot.get("cssX", 0.0) + ix * per - crop_off[0]
        y = shot.get("cssY", 0.0) + iy * per - crop_off[1]
        pts.append(f"({x:.0f}, {y:.0f})")
        if len(pts) >= 8:
            break
    if not pts:
        return "\n（识别模型没有报出 [x, y] 坐标，没法给页面坐标）"
    where = f"frame=\"{frame}\" 视口里的" if frame else "页面"
    return (f"\n{where}坐标（已按截图比例换算，可直接调 browser_click_at"
            + (f"，带 frame=\"{frame}\"" if frame else "") + "）：" + "、".join(pts)
            + "\n（坐标是识别模型报的位置换算的，可能有偏差；点完看变化核对）")


@tool(parse_docstring=True)
@_exclusive
@_page_shown
def browser_click(ref: str, frame: str | None = None, delta: bool = True, button: str = "left",
                  double: bool = False, modifiers: str = "") -> str:
    """点击 ref 元素（真实鼠标点击）。结果附「页面变化」；文字树没变时报操作处的样式变化——「样式都没有变化」就是确实没反应，别反复点。
    被弹窗 / 遮罩挡住时报「被挡住」和挡在上面的东西，先处理它。会先问用户；提交 / 删除 / 支付这类每次都问。

    Args:
        ref: 快照或 browser_find 给出的 ref。
        frame: ref 所在的 iframe（如 "f.0"）；漏写时按签发 ref 的 frame 自动对上。
        delta: 是否附页面变化，默认 True。
        button: "left"（默认）/ "right"（右键，打开网页自己的右键菜单）/ "middle"。
        double: True 时双击（双击编辑、双击选中）。
        modifiers: 点击时按着的键，如 "Control"（Ctrl+点击常是新标签打开）、"Shift"、"Control+Shift"；可用 Control / Shift / Alt / Meta。
    """
    mods, err = _click_variant(button, modifiers)
    if err:
        return err
    url, err = _page_url()
    if err:
        return err
    frame, scope_note = _ref_scope(ref, frame)
    frame_url = url
    if frame:
        frame_url, err = _page_url(frame)
        if err:
            return err
    st = _lx("state", frame=frame)
    if not st.get("ok"):
        return _err(st, "读取页面状态")
    cur_doc = st.get("docId") or ""
    if (_fk(frame), ref) not in _issued or _issued[(_fk(frame), ref)] != cur_doc:
        return _STALE_REF
    info, err = _element_info(ref, frame)
    if err:
        return err
    origin = _origin_for(_session.current_session(), "interact", url,
                         frame_url if frame else None)
    cons = security.is_consequential(info, origin=origin)
    desc = _describe(info, ref)
    how = _click_words(button, double, mods)
    card = f"将在浏览器{how} {desc}\n页面: {url}"
    if frame:
        card += f"\niframe: {frame_url}"
    if cons:
        card += "\n⚠ 此动作可能有后果（提交/删除/支付等），请仔细核对。"
    refusal = _gate("interact", url, consequential=cons, card=card,
                    extra_url=frame_url if frame else None, origin=origin)
    if refusal:
        return refusal
    tabs0, cur0 = _tab_ids(), _cur_tab()
    before = _before_action(ref, frame) if delta else None
    fp = info.get("fp")
    if delta:
        fp, refusal = _reconfirm_after_prepare(ref, frame, info, cons, origin=origin)
        if refusal:
            return refusal
    variant = {"button": button, "double": bool(double), "modifiers": mods}
    r, note = _press(ref, {"doc": cur_doc, "fp": fp}, frame, label=_cursor_label(how, info), variant=variant)
    if not r.get("ok"):
        if r.get("occluded"):
            return ("点击失败：这个元素被别的东西挡住了，真人也点不到。先处理挡在上面的东西"
                    "（关掉弹窗 / 遮罩、等加载层消失），再重新 browser_snapshot。挡在上面的是：\n"
                    + tree.fence(r.get("by") or "", frame_url))
        return _err(r, "点击")
    return (f"已{how} {_describe_for_model(info, ref)}{note}{scope_note}"
            + _after_action(before, frame, frame_url, tabs0, cur0))


_UPLOAD_MAX_FILES = 10
_UPLOAD_MAX_BYTES = 50 * 1024 * 1024
_UPLOAD_SECRET_SCAN_BYTES = 2 * 1024 * 1024    # 往公网传的文件：这么大以内的读出来查密钥
_UPLOAD_WAIT_TRIES = 30                        # 点完等网页来要文件：30 × 0.1 秒


def _upload_files(paths):
    """检查要上传的文件：返回 ([(完整路径, 字节数), ...], 错误)。只认项目目录里的文件。"""
    import os

    from .tools_common import _path_inside, _project_cwd, _resolve_path
    if isinstance(paths, str):
        paths = [paths]
    paths = [str(p).strip() for p in (paths or []) if str(p).strip()]
    if not paths:
        return [], "上传失败: paths 至少给一个文件路径"
    if len(paths) > _UPLOAD_MAX_FILES:
        return [], f"上传失败: 一次最多传 {_UPLOAD_MAX_FILES} 个文件（这次 {len(paths)} 个）"
    root = _project_cwd()
    out = []
    for p in paths:
        full = _resolve_path(p)
        if not os.path.isfile(full):
            return [], f"上传失败: 不是文件或不存在 {full}"
        if not _path_inside(full, root):
            return [], f"上传失败: 只能上传项目目录（{root}）里的文件，{full} 不在里面"
        size = os.path.getsize(full)
        if size > _UPLOAD_MAX_BYTES:
            return [], f"上传失败: {full} 有 {size // (1024 * 1024)} MB，超过 {_UPLOAD_MAX_BYTES // (1024 * 1024)} MB"
        out.append((os.path.realpath(full), size))
    return out, ""


def _size_text(n):
    return f"{n / (1024 * 1024):.1f} MB" if n >= 1024 * 1024 else f"{max(1, round(n / 1024))} KB"


@tool(parse_docstring=True)
@_exclusive
@_page_shown
def browser_upload(ref: str, paths: list[str], frame: str | None = None) -> str:
    """把项目里的文件交给网页的上传框（文件输入框，或点了会弹「选择文件」的上传按钮）。每次都先问用户，卡片上列出要传的文件和网站；文件会发到这个网站。

    Args:
        ref: 上传框或上传按钮的 ref（页面上能看见的那个）。
        paths: 要传的文件：项目目录里的路径（相对项目根，或绝对路径），最多 10 个、每个不超过 50 MB。
        frame: ref 所在的 iframe。
    """
    import os
    files, err = _upload_files(paths)
    if err:
        return err
    url, err = _page_url()
    if err:
        return err
    frame, scope_note = _ref_scope(ref, frame)
    frame_url = url
    if frame:
        frame_url, err = _page_url(frame)
        if err:
            return err
    if not (security.is_localhost(url) and security.is_localhost(frame_url)):
        # 往公网传：文本里有配置 / 环境里的密钥就不传（同 browser_type 往公网页面输入）
        from .secret_mask import collect_secrets
        secrets = collect_secrets()
        for full, size in files:
            if size <= _UPLOAD_SECRET_SCAN_BYTES:
                with open(full, "rb") as fh:
                    hit = security.secret_in_text(fh.read().decode("utf-8", "ignore"), secrets)
                if hit:
                    return f"已拒绝：{full} 里有配置 / 环境中的密钥（{hit}），不能传到公网网站。一个都没传。"
    cur_doc, err = _checked_ref(ref, frame)
    if err:
        return err
    info, err = _element_info(ref, frame)
    if err:
        return err
    origin = _origin_for(_session.current_session(), "interact", url, frame_url if frame else None)
    desc = _describe(info, ref)
    lines = "\n".join(f"- {os.path.basename(f)}（{_size_text(s)}）  {f}" for f, s in files)
    card = f"将在浏览器上传 {len(files)} 个文件到 {desc}\n{lines}\n页面: {url}"
    if frame:
        card += f"\niframe: {frame_url}"
    card += "\n⚠ 文件会发到这个网站，请核对文件和网站。"
    # 有后果：每次都问、不给「记住」
    refusal = _gate("interact", url, consequential=True, card=card,
                    extra_url=frame_url if frame else None, origin=origin)
    if refusal:
        return refusal
    tabs0, cur0 = _tab_ids(), _cur_tab()
    before = _before_action(ref, frame)
    p = _bridge_call("upload_prepare", files=[f for f, _s in files])
    if not p.get("ok"):
        return _err(p, "准备上传")
    try:
        r, note = _press(ref, {"doc": cur_doc, "fp": info.get("fp")}, frame,
                         label=_cursor_label("上传", info))
        if not r.get("ok"):
            return _err(r, "点上传按钮")
        taken = False
        for _ in range(_UPLOAD_WAIT_TRIES):
            if _bridge_call("upload_done", peek=True).get("taken"):
                taken = True
                break
            _bridge_call("settle", ms=100)
    finally:
        done = _bridge_call("upload_done")
    taken = taken or bool(done.get("taken"))
    if not taken:
        return ("上传失败: 点了，但网页没有来要文件（没弹「选择文件」）。给页面上能看见的上传按钮"
                "（或文件输入框）的 ref 再试；藏起来的输入框脚本点不开选择框。" + scope_note)
    names = "、".join(os.path.basename(f) for f, _s in files)
    return (f"已把 {len(files)} 个文件交给 {_describe_for_model(info, ref)}：{names}{note}{scope_note}"
            + _after_action(before, frame, frame_url, tabs0, cur0))


_CLICK_MODIFIERS = ("Control", "Shift", "Alt", "Meta")


def _click_variant(button, modifiers):
    """检查点击的键和修饰键：返回 (修饰键列表, 错误)。"""
    if button not in ("left", "right", "middle"):
        return [], f"点击失败: button 只能是 left / right / middle，收到: {button}"
    mods = [m.strip() for m in (modifiers or "").split("+") if m.strip()]
    bad = [m for m in mods if m not in _CLICK_MODIFIERS]
    if bad:
        return [], f"点击失败: modifiers 只能用 {' / '.join(_CLICK_MODIFIERS)}，用 + 连起来，收到: {'、'.join(bad)}"
    return mods, ""


def _click_words(button, double, mods):
    """「点击 / 右键点击 / 双击 / 按住 Ctrl 点击」：确认卡、结果、灵犀的鼠标标签都用这一句。"""
    words = {"right": "右键点击", "middle": "中键点击"}.get(button, "双击" if double else "点击")
    if double and button != "left":
        words = "双击" + words[:2]
    if mods:
        words = "按住 " + "+".join(mods) + " " + words
    return words


def _cursor_label(verb, info):
    """「灵犀的鼠标」和状态卡上的说明：点 / 输入的是什么。只给用户看（不回给模型），
    用元素名没关系；太长截掉。"""
    name = (info.get("name") or "").strip() if isinstance(info, dict) else ""
    if len(name) > 16:
        name = name[:16] + "…"
    return f"{verb}「{name}」" if name else verb


def _press(ref, expect, frame, label="", variant=None):
    """点一下：顶层页面发真实鼠标事件（复审 #9），iframe 里、原生 <select> 的选项、没有大小的
    元素、面板没显示时退回脚本点击（el.click()）。返回 (结果, 补充说明)。

    真实事件的好处：靠 mousedown / pointerdown 打开的组件（antd Select、Radix 菜单）点得开；
    被遮罩挡住的按钮点不中（和真人一样，报出来而不是假装点中了）；点开的新窗口算用户发起。

    iframe 里的元素：算出 iframe 在整页里的位置（_frame_offset）后同样发真实事件——网页游戏、
    嵌入的编辑器多在 iframe 里，靠 pointerdown 的交互（会躲开鼠标的按钮、拖拽）脚本点击触发
    不了；位置对不上时才退回脚本点击。"""
    variant = variant or {}
    script = dict(variant, ref=ref, expect=expect)       # 脚本点击的退路也按同样的键 / 双击 / 修饰键
    ox = oy = 0.0
    if frame:
        off = _frame_offset(frame)
        if off is None:
            return _lx("click", script, frame), ""
        ox, oy = off
    # 面板收起 / 窗口最小化时 bridge 临时把页面借到不上屏的窗口再发真实事件（_with_view_shown）
    p = _lx("pointOf", {"ref": ref, "expect": expect}, frame)
    if not p.get("ok"):
        if p.get("occluded") and p.get("x") is not None:
            # 画在网页上的指针变红、停在被挡的那一点：和结果里的「被挡住」对得上
            _bridge_call("cursor", kind="blocked", x=p["x"] + ox, y=p["y"] + oy, label="被挡住了")
        return p, ""
    if p.get("synthetic"):
        return _lx("click", script, frame), ""
    m = _bridge_call("mouse", x=p["x"] + ox, y=p["y"] + oy, label=label, **variant)
    if not m.get("ok"):
        # 真实鼠标没发出去（点不在可见区域之类）：只能脚本点，照实说为什么
        return (_lx("click", script, frame),
                f"（真实鼠标没点上：{m.get('error') or '原因不明'}，改用脚本点击；"
                "靠按下鼠标才打开的组件可能没反应）")
    # 事件是异步送进页面的：确认真的到了这个元素再往下（一般第一下就到了）
    for _ in range(_PRESS_CONFIRM_TRIES):
        a = _lx("pointArrived", frame=frame)
        if a.get("down") or a.get("click"):
            return {"ok": True}, ""
        _bridge_call("settle", ms=30)
    # 没确认到：多半是鼠标移上去时页面把这个元素换掉了。不再补一次脚本点击（可能点两次）
    return {"ok": True}, "（鼠标点击已发出，但没确认送到这个元素，可能被页面换掉了；看下面的变化核对）"


def _frame_at_point(x, y, frame):
    """坐标落在 iframe 上时换算进那个 frame：返回 (frame, 局部 x, 局部 y, 说明)。
    按外层 frameBoxes 的位置 / 大小和 Qt 那边的 frame 对上号（同 _frame_offset 的口径）；
    对不上号返回 (None, …, 错误文案)——不能拿着顶层来源的闸门去点 iframe 里的东西。"""
    boxes = _lx("frameBoxes", {}, frame)
    if not boxes.get("ok"):
        return None, x, y, _err(boxes, "读 iframe 位置")
    fr = _bridge_call("frames")
    if not fr.get("ok"):
        return None, x, y, _err(fr, "列框架")
    prefix = (frame + ".") if frame else "f."
    depth = len(prefix.split("."))
    cands = [f for f in fr.get("frames") or []
             if (f.get("path") or "").startswith(prefix)
             and len((f.get("path") or "").split(".")) == depth]
    for box in boxes.get("frames") or []:
        if not (box["x"] <= x < box["x"] + box["w"] and box["y"] <= y < box["y"] + box["h"]):
            continue
        match = [f for f in cands
                 if abs((f.get("w") or 0) - box["w"]) <= 2 and abs((f.get("h") or 0) - box["h"]) <= 2]
        if len(match) > 1:
            match = [f for f in match if f.get("url") == box.get("src")]
        if len(match) != 1:
            return None, x, y, ("点击失败: 这一点落在 iframe 里，但对不上是哪一个 iframe。"
                                "用 browser_snapshot 列出 frame，"
                                "带 frame 参数和相对那个 iframe 的坐标再点。")
        path = match[0]["path"]
        note = f"\n（坐标落在 iframe {path} 里，已换算成它视口里的坐标 ({x - box['x']:.0f}, {y - box['y']:.0f}) 操作）"
        return path, x - box["x"], y - box["y"], note
    return None, x, y, "点击失败: 坐标落在 iframe 上，但算不出它的位置，点不了。"


@tool(parse_docstring=True)
@_exclusive
@_page_shown
def browser_click_at(x: float, y: float, frame: str | None = None, delta: bool = True) -> str:
    """按页面坐标点击（真实鼠标）：canvas 游戏、地图、图表里文字树没有 ref 的东西用它，坐标从 browser_screenshot(locate=True) 拿。结果会说点在了什么上；那一点有 ref 的下次直接 browser_click。会先问用户；落在提交 / 删除 / 支付这类按钮上每次都问。

    Args:
        x: 横坐标，页面 CSS 像素，左上角为原点。
        y: 纵坐标，页面 CSS 像素。
        frame: 给了就是这个 iframe 视口里的坐标；落在 iframe 上也会自动换算进去。
        delta: 是否附页面变化，默认 True。
    """
    try:
        x, y = float(x), float(y)
    except (TypeError, ValueError):
        return "点击失败: x / y 要是数字（页面 CSS 像素）。"
    url, err = _page_url()
    if err:
        return err
    frame_url = url
    if frame:
        frame_url, err = _page_url(frame)
        if err:
            return err
    off = _frame_offset(frame)
    if off is None:
        return "点击失败: 算不出这个 iframe 在页面里的位置（对不上是页面里的哪一个 iframe），点不了。"
    ox, oy = off
    scope_note = ""
    d = _lx("describeAt", {"x": x, "y": y}, frame)
    for _ in range(4):                  # 嵌套 iframe 一层层进去
        if not d.get("ok"):
            return _err(d, "按坐标点击")
        if d.get("iframe") is None:
            break
        frame, x, y, note = _frame_at_point(x, y, frame)
        if frame is None:
            return note
        scope_note += note
        frame_url, err = _page_url(frame)
        if err:
            return err
        off = _frame_offset(frame)
        if off is None:
            return "点击失败: 算不出这个 iframe 在页面里的位置，点不了。"
        ox, oy = off
        d = _lx("describeAt", {"x": x, "y": y}, frame)
    else:
        return "点击失败: iframe 嵌套太深，按坐标点不了。"
    info, ref = d.get("info") or {}, d.get("ref")
    origin = _origin_for(_session.current_session(), "interact", url,
                         frame_url if frame else None)
    cons = security.is_consequential(info, origin=origin)
    card = f"将在浏览器按坐标点击 ({x:g}, {y:g})，落在 {d.get('desc') or '未知元素'}\n页面: {url}"
    if frame:
        card += f"\niframe: {frame_url}"
    if cons:
        card += "\n⚠ 此动作可能有后果（提交/删除/支付等），请仔细核对。"
    refusal = _gate("interact", url, consequential=cons, card=card,
                    extra_url=frame_url if frame else None, origin=origin)
    if refusal:
        return refusal
    _issued[(_fk(frame), ref)] = d.get("docId") or ""
    # 等确认卡的时候页面可能自己变了：再看一眼那一点，变成了有后果的动作就拒绝
    d2 = _lx("describeAt", {"x": x, "y": y}, frame)
    if d2.get("ok") and d2.get("iframe") is None:
        info2 = d2.get("info") or {}
        if info2.get("fp") != info.get("fp"):
            if not cons and security.is_consequential(info2, origin=origin):
                return ("已停止：等确认的时候这一点上的元素变了，现在看起来是有后果的动作"
                        "（提交 / 删除等），和批准时不一样。重新 browser_screenshot 看清楚再点。")
            d, info, ref = d2, info2, d2.get("ref")
            _issued[(_fk(frame), ref)] = d2.get("docId") or ""
    tabs0, cur0 = _tab_ids(), _cur_tab()
    before = _plain_before(frame) if delta else None
    m = _bridge_call("mouse", x=x + ox, y=y + oy, label=_cursor_label("点击", info))
    if not m.get("ok"):
        return _err(m, "按坐标点击")
    note = ""
    for _ in range(_PRESS_CONFIRM_TRIES):
        a = _lx("pointArrived", frame=frame)
        if a.get("down") or a.get("click"):
            break
        _bridge_call("settle", ms=30)
    else:
        note = "（鼠标点击已发出，但没确认送到那一点的元素，可能被页面换掉了；看下面的变化核对）"
    head = f"已在坐标 ({x:g}, {y:g}) 点击，落在 {_safe_role(info)}（ref={ref}）"
    if d.get("interactive"):
        head += f"；这个元素有 ref，下次可直接 browser_click(ref=\"{ref}\")"
    head += "。落点元素（页面内容）：\n" + tree.fence(d.get("desc") or "", frame_url)
    return head + note + scope_note + _after_action(before, frame, frame_url, tabs0, cur0)


@tool(parse_docstring=True)
@_exclusive
def browser_type(ref: str, text: str, clear: bool = True, submit: bool = False,
                 frame: str | None = None, delta: bool = True) -> str:
    """往 ref 指向的输入框输入文字。会先问用户；回车提交这类每次都问。别把密钥 / 令牌填进公网页面（会被拒绝）。

    Args:
        ref: 输入框的 ref。
        text: 要输入的文字。
        clear: True（默认）先清空原内容。
        submit: True 时输入后按回车（可能提交表单）。
        frame: ref 所在的 iframe。
        delta: 是否附页面变化，默认 True。
    """
    url, err = _page_url()
    if err:
        return err
    frame, scope_note = _ref_scope(ref, frame)
    frame_url = url
    if frame:
        frame_url, err = _page_url(frame)
        if err:
            return err
    st = _lx("state", frame=frame)
    if not st.get("ok"):
        return _err(st, "读取页面状态")
    cur_doc = st.get("docId") or ""
    if (_fk(frame), ref) not in _issued or _issued[(_fk(frame), ref)] != cur_doc:
        return _STALE_REF
    info, err = _element_info(ref, frame)
    if err:
        return err
    origin = _origin_for(_session.current_session(), "interact", url,
                         frame_url if frame else None)
    # 顶层或目标 frame 任一在公网就查密钥：localhost 页面套公网 iframe 不能绕过
    if not (security.is_localhost(url) and security.is_localhost(frame_url)):
        from .secret_mask import collect_secrets
        hit = security.secret_in_text(text, collect_secrets())
        if hit:
            return f"已拒绝：输入内容里含配置/环境中的密钥（{hit}），不能填进公网页面。"
    cons = security.is_consequential(info, submit=submit, origin=origin)
    desc = _describe(info, ref)
    shown = text if len(text) <= 500 else text[:500] + "…"
    card = f"将在浏览器向 {desc} 输入:\n{shown}\n页面: {url}"
    if frame:
        card += f"\niframe: {frame_url}"
    if submit:
        card += "\n并回车提交（可能触发表单提交）。"
    if cons:
        card += "\n⚠ 此动作可能有后果，请仔细核对。"
    refusal = _gate("interact", url, consequential=cons, card=card,
                    extra_url=frame_url if frame else None, origin=origin)
    if refusal:
        return refusal
    tabs0, cur0 = _tab_ids(), _cur_tab()
    before = _before_action(ref, frame) if delta else None
    fp = info.get("fp")
    if delta:
        fp, refusal = _reconfirm_after_prepare(ref, frame, info, cons, submit=submit, origin=origin)
        if refusal:
            return refusal
    r = _lx("type", {"ref": ref, "text": text, "clear": clear, "submit": submit,
                     "expect": {"doc": cur_doc, "fp": fp}}, frame)
    if r.get("ok") and not frame and not _view_hidden():
        # 「灵犀的鼠标」停到输入框右边，标签「输入中」
        a = _lx("anchorOf", {"ref": ref})
        if a.get("ok"):
            # 回车提交单独标出来：模型常用「输入 + 回车」代替点按钮，不标的话看着像
            # 待办自己冒出来了（用户实测）
            _bridge_call("cursor", kind="submit" if submit else "type", x=a["x"], y=a["y"],
                         label=_cursor_label("输入并回车" if submit else "输入", info))
    if not r.get("ok"):
        if r.get("options") is not None:
            return (_err(r, "输入") + "，可选值（页面内容）：\n"
                    + tree.fence("\n".join(r["options"]), frame_url))
        return _err(r, "输入")
    target = _describe_for_model(info, ref)
    if r.get("secret"):
        # 密码框不回显（复审 #18）：值会进模型上下文和会话历史
        state_ = "已填写" if r.get("filled") else "为空"
        return (f"已向 {target} 输入，密码框不回显内容（当前{state_}）{scope_note}"
                + _after_action(before, frame, frame_url, tabs0, cur0))
    raw = r.get("value", "")
    if raw in (text[:100], ""):
        shown_value = json.dumps(raw, ensure_ascii=False)
    else:
        # 页面的输入处理改过值（格式化、自动补全……）：那是页面写的字，进围栏
        shown_value = "（页面改过，见下）\n" + tree.fence(raw, frame_url)
    return (f"已向 {target} 输入，当前值: {shown_value}{scope_note}"
            + _after_action(before, frame, frame_url, tabs0, cur0))


_FILL_MAX = 500          # 一次最多填这么多个字段
_FILL_CARD_LINES = 40    # 确认卡片列这么多项，其余只给个数
_FILL_VALUES_SHOWN = 80  # 结果里列出这么多格填完后的值，其余只给个数
_TRUE_WORDS = {"true", "1", "yes", "on", "checked", "勾选", "是", "选中"}
_FALSE_WORDS = {"false", "0", "no", "off", "unchecked", "不勾选", "取消", "否", "不选"}


def _as_bool(value):
    """复选框 / 单选框的值：布尔或常见写法；认不出返回 None。"""
    if isinstance(value, bool):
        return value
    s = str(value).strip().lower()
    if s in _TRUE_WORDS:
        return True
    if s in _FALSE_WORDS:
        return False
    return None


def _field_pairs(fields):
    """fields 的每项可能是 dict，也可能是校验后的对象：统一成 [(ref, value)]。"""
    pairs = []
    for f in fields or []:
        if isinstance(f, dict):
            ref, value = f.get("ref"), f.get("value")
        else:
            ref, value = getattr(f, "ref", None), getattr(f, "value", None)
        pairs.append((str(ref or "").strip(), value))
    return pairs


class FormField(BaseModel):
    """browser_fill_form 的一个字段。"""
    ref: str = Field(description="字段的 ref")
    value: str | bool | int | float = Field(
        description="输入框填文字；下拉框填选项的值或文字；复选框 / 单选框填 true（勾上）或 false")


@tool(parse_docstring=True)
@_exclusive
def browser_fill_form(fields: list[FormField], frame: str | None = None,
                      delta: bool = True) -> str:
    """一次填多个表单字段（输入框、下拉框、复选框、单选框），整批只问一次，不提交。要填的字段多时用它，别逐个 browser_type。结果会列出每格填完后的值和格子名字（第几行、第几列），核对填对没有看它就行，不用截图。

    Args:
        fields: 要填的字段，每项 {"ref": "e12", "value": "現金"}。
        frame: 这些 ref 所在的 iframe（一次只填同一个 frame 里的）。
        delta: 是否附页面变化，默认 True。
    """
    pairs = _field_pairs(fields)
    if not pairs:
        return "没有要填的字段：fields 至少给一项 {\"ref\": …, \"value\": …}。"
    if len(pairs) > _FILL_MAX:
        return f"一次最多填 {_FILL_MAX} 个字段（这次 {len(pairs)} 个），分几批调用。"
    if any(not ref for ref, _ in pairs):
        return "有字段没给 ref。"
    url, err = _page_url()
    if err:
        return err
    frame, scope_note = _ref_scope(pairs[0][0], frame)
    frame_url = url
    if frame:
        frame_url, err = _page_url(frame)
        if err:
            return err
    st = _lx("state", frame=frame)
    if not st.get("ok"):
        return _err(st, "读取页面状态")
    cur_doc = st.get("docId") or ""
    stale = [ref for ref, _ in pairs if _issued.get((_fk(frame), ref)) != cur_doc]
    if stale:
        more = f" 等 {len(stale)} 个" if len(stale) > 10 else ""
        return (f"这些 ref 不能用：{'、'.join(stale[:10])}{more}。" + _STALE_REF
                + "（一次只填同一个 frame 里的字段；一个都没填）")

    fi = _lx("fillInfo", {"refs": [ref for ref, _ in pairs]}, frame, timeout=60)
    if not fi.get("ok"):
        return _err(fi, "读取字段")
    infos = {it.get("ref"): it for it in fi.get("items") or []}
    problems = []
    for ref, value in pairs:
        it = infos.get(ref) or {}
        if not it.get("ok"):
            problems.append(f"- {ref}：{it.get('error') or '定位不到'}")
        elif not it.get("kind") and it.get("selfTag") == "option":
            # 实测：模型把快照里下拉框下面那行 option 的 ref 当成下拉框来填，以前报「combobox
            # 不是能填的字段」（角色按外层算），它看不出错在哪，原样重发了一遍
            problems.append(f"- option（ref={ref}）：这是下拉框里的一个选项，不是下拉框本身——"
                            "填下拉框用 combobox 那一行的 ref，value 写选项文字")
        elif not it.get("kind"):
            problems.append(f"- {_describe_for_model(it, ref)}：不是能填的字段（按钮、链接用 browser_click）")
        elif it.get("disabled"):
            problems.append(f"- {_describe_for_model(it, ref)}：已禁用，填不了")
        elif it["kind"] in ("checkbox", "radio") and _as_bool(value) is None:
            problems.append(f"- {_describe_for_model(it, ref)}：复选框 / 单选框的值要给 true 或 false")
    if problems:
        return "没有填：下面这些字段有问题，改好后整批重发：\n" + "\n".join(problems)

    origin = _origin_for(_session.current_session(), "interact", url,
                         frame_url if frame else None)
    if not (security.is_localhost(url) and security.is_localhost(frame_url)):
        from .secret_mask import collect_secrets
        secrets = collect_secrets()
        for ref, value in pairs:
            if isinstance(value, str):
                hit = security.secret_in_text(value, secrets)
                if hit:
                    return f"已拒绝：{ref} 的值里含配置/环境中的密钥（{hit}），不能填进公网页面。一个都没填。"
    cons = any(security.is_consequential(infos[ref], origin=origin) for ref, _ in pairs)

    lines = []
    for ref, value in pairs[:_FILL_CARD_LINES]:
        it = infos[ref]
        if it["kind"] in ("checkbox", "radio"):
            shown = "勾上" if _as_bool(value) else "不勾"
        elif it.get("secret"):
            shown = "（密码，不显示）"
        else:
            s = str(value)
            shown = json.dumps(s if len(s) <= 60 else s[:60] + "…", ensure_ascii=False)
        lines.append(f"- {_describe(it, ref)} → {shown}")
    if len(pairs) > _FILL_CARD_LINES:
        lines.append(f"…另 {len(pairs) - _FILL_CARD_LINES} 项")
    card = f"将在浏览器填写 {len(pairs)} 个字段（不提交）:\n" + "\n".join(lines) + f"\n页面: {url}"
    if frame:
        card += f"\niframe: {frame_url}"
    if cons:
        card += "\n⚠ 其中有看起来有后果的字段，请仔细核对。"
    refusal = _gate("interact", url, consequential=cons, card=card,
                    extra_url=frame_url if frame else None, origin=origin)
    if refusal:
        return refusal

    tabs0, cur0 = _tab_ids(), _cur_tab()
    before = _plain_before(frame) if delta else None
    payload = []
    for ref, value in pairs:
        it = infos[ref]
        v = _as_bool(value) if it["kind"] in ("checkbox", "radio") else value
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        payload.append({"ref": ref, "value": v, "expect": {"doc": cur_doc, "fp": it.get("fp")}})
    r = _lx("fill", {"fields": payload}, frame, timeout=120)
    if not r.get("ok"):
        return _err(r, "填写")
    results = r.get("results") or []
    ok_n = sum(1 for x in results if x.get("ok"))
    failed, page_text, now = [], [], []
    want = dict(pairs)
    for x in results:
        ref = x.get("ref")
        target = _describe_for_model(infos.get(ref) or {}, ref)
        if not x.get("ok"):
            failed.append(f"- {target}：{x.get('error') or '失败'}")
            if x.get("options") is not None:
                # 选项文字是页面写的：进围栏
                page_text.append(f"{ref} 的可选值：\n" + "\n".join(x["options"]))
            continue
        # 每格填完后的实际值（实测：以前只报「已填写 N/N」，后面的变化比对又因为快照截断说
        # 「文字树没有变化」，模型以为没填进去，多做两轮快照核对，顺带把对的答案改错了）。
        # 格子名字和页面改过格式的值都是页面写的：整段进围栏
        name = (infos.get(ref) or {}).get("name") or ""
        label = f"{ref}（{name}）" if name else ref
        if x.get("secret"):
            now.append(f"{label}：已填（密码，不显示）")
        elif x.get("kind") in ("checkbox", "radio"):
            now.append(f"{label}：{'勾上' if x.get('checked') else '没勾'}")
        else:
            raw, asked = str(x.get("value", "")), str(want.get(ref, ""))
            mark = "（页面改成了这样）" if raw not in (asked[:100], "") else ""
            now.append(f"{label}：{json.dumps(raw, ensure_ascii=False)}{mark}")
    out = f"已填写 {ok_n}/{len(pairs)} 个字段（没有提交）。"
    flips = _note_fill_history(frame, [(x.get("ref"), want.get(x.get("ref")))
                                                for x in results if x.get("ok")])
    if flips:
        out += ("\n⚠ 这几格在来回改（又改回了之前填过的值）——先想清楚依据再动，别在两个答案之间反复：\n"
                + "\n".join(flips))
    if failed:
        out += "\n没填上的：\n" + "\n".join(failed)
    if page_text:
        out += "\n" + tree.fence("\n\n".join(page_text), frame_url)
    if now:
        shown = now[:_FILL_VALUES_SHOWN]
        if len(now) > _FILL_VALUES_SHOWN:
            shown.append(f"…另 {len(now) - _FILL_VALUES_SHOWN} 格（都已填上）")
        out += "\n填完后每格现在的值：\n" + tree.fence("\n".join(shown), frame_url)
    after = _after_action(before, frame, frame_url, tabs0, cur0)
    if now and "文字树没有变化" in after and "导航" not in after and "地址变成了" not in after:
        # 每格的值上面已经列了；变化比对常因快照截断看不到这批格子，「没有变化」是假信号
        after = ""
    return out + scope_note + after


# 每格填过的值（按 标签 / frame / ref 记；同一个标签里换了页面 ref 也接着往上数，不会撞号）：
# 实测模型在第 7 题売上金额 113,000 ↔ 113,500 之间改了 7 次，每次伴随 1–3 万 token 思考，
# 最后停在错的那个。又改回之前填过的值时提醒它在兜圈子
_fill_history: dict = {}
_FILL_HISTORY_CAP = 5000


def _note_fill_history(frame, filled):
    """记下这批填进去的值；返回「又改回了之前填过的值」的那几格的说明。值是模型自己给的，不进围栏。"""
    if len(_fill_history) > _FILL_HISTORY_CAP:
        _fill_history.clear()
    notes = []
    for ref, value in filled:
        key = (_fk(frame), ref)
        v = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
        hist = _fill_history.setdefault(key, [])
        back = bool(hist) and hist[-1] != v and v in hist
        hist.append(v)
        if back:
            shown = [h if h != "" else "（空）" for h in hist[-8:]]
            notes.append(f"- {ref}：已经填了 {len(hist)} 次：{' → '.join(shown)}")
    return notes


def _checked_ref(ref, frame):
    """ref 还能不能用（是当前文档的快照 / find 签发的）。返回 (当前文档编号, 错误文案)。"""
    st = _lx("state", frame=frame)
    if not st.get("ok"):
        return "", _err(st, "读取页面状态")
    cur_doc = st.get("docId") or ""
    if (_fk(frame), ref) not in _issued or _issued[(_fk(frame), ref)] != cur_doc:
        return "", _STALE_REF
    return cur_doc, ""


def _plain_before(frame):
    """没有 ref 的动作（直接按键）：动作前的 all 快照 + 导航序号，给 _after_action 算变化。"""
    before = _lx("snapshot", {"mode": "all", "maxChars": _DIFF_SNAPSHOT_CHARS}, frame)
    q = _bridge_call("qturl")
    if isinstance(before, dict) and q.get("ok"):
        before["_nav0"] = q.get("nav") or 0
    return before


_KEY_HOLD_MAX_MS = 10000     # 按住最多这么久：再长多半是卡住了


def _focused_infos(frame) -> list:
    """不给 ref 时按键会落在谁身上：有焦点的元素的结构信息。焦点在 iframe 里时往里找——认不准是哪一个
    iframe，就把里面有焦点元素的都算上（只用来判要不要问，多算一个顶多多问一次）。"""
    r = _lx("focusInfo", {}, frame)
    if not r.get("ok") or r.get("none"):
        return []
    if not r.get("iframe"):
        return [r.get("info") or {}]
    fr = _bridge_call("frames", timeout=5)
    prefix = (frame or "f") + "."
    out = []
    for f in (fr.get("frames") or []) if fr.get("ok") else []:
        path = str(f.get("path") or "")
        if path.startswith(prefix):
            sub = _lx("focusInfo", {}, path)
            if sub.get("ok") and sub.get("info"):
                out.append(sub["info"])
    return out


@tool(parse_docstring=True)
@_exclusive
@_page_shown
def browser_press_key(key: str, ref: str | None = None, frame: str | None = None,
                      delta: bool = True, hold_ms: int = 0) -> str:
    """按一个键（真实键盘事件）：关弹窗（Escape）、快捷键、移动选择、翻页、玩游戏用它；往输入框里打字用 browser_type。回车可能提交表单，每次都问；空格 / 回车按在提交、删除这类按钮上同点击一样每次都问。

    Args:
        key: 键名照网页的 KeyboardEvent.key：Escape、Enter、Tab、ArrowDown、Space、Backspace、PageDown、F5、单个字符，可带修饰键如 Control+a、Shift+Tab。
        ref: 先把焦点交给这个元素再按；不给就送给当前焦点。
        frame: 在某个 iframe 里按（游戏、编辑器在 iframe 里时用）。
        delta: 是否附页面变化，默认 True。
        hold_ms: 按住多少毫秒再松开（游戏里一直往前走、长按出菜单），最多 10000；不给就按一下。
    """
    from .browser import page as _page
    key = (key or "").strip()
    try:
        hold_ms = max(0, min(int(hold_ms or 0), _KEY_HOLD_MAX_MS))
    except (TypeError, ValueError):
        return "按键失败: hold_ms 要是毫秒数（整数），比如 1500"
    if _page.parse_key(key) is None:
        return ("按键失败: 不认识的按键 " + json.dumps(key, ensure_ascii=False)
                + "。写法照 KeyboardEvent.key：Escape、Enter、Tab、ArrowDown、a、Control+a、Shift+Tab……")
    url, err = _page_url()
    if err:
        return err
    frame, scope_note = _ref_scope(ref, frame)
    frame_url = url
    if frame:
        frame_url, err = _page_url(frame)
        if err:
            return err
    info, cur_doc = None, ""
    if ref:
        cur_doc, err = _checked_ref(ref, frame)
        if err:
            return err
        info, err = _element_info(ref, frame)
        if err:
            return err
    origin = _origin_for(_session.current_session(), "interact", url, frame_url if frame else None)
    is_enter = key.split("+")[-1].strip().lower() in ("enter", "return")
    if info:
        cons = security.key_is_consequential(info, key, origin=origin)
    else:
        # 没给元素：看焦点现在在谁身上。回车另外同「表单外回车即发送」——信任的本机来源不问，其余都问
        focused = _focused_infos(frame)
        cons = (any(security.key_is_consequential(f, key, origin=origin) for f in focused)
                or (is_enter and origin != security.ORIGIN_TRUSTED))
    where = _describe(info, ref) if info else (f"iframe {frame} 里当前的焦点" if frame else "页面当前的焦点")
    if not info and cons and len(focused) == 1 and focused[0].get("name"):
        where += f"：{_safe_role(focused[0])}「{focused[0]['name']}」"
    held = f"按住 {hold_ms / 1000:g} 秒" if hold_ms else ""
    card = f"将在浏览器{held}按键 {key}（送给 {where}）\n页面: {url}"
    if frame:
        card += f"\niframe: {frame_url}"
    if cons:
        card += "\n⚠ 此动作可能有后果（回车 / 空格可能提交表单、发送或按下这个按钮），请仔细核对。"
    refusal = _gate("interact", url, consequential=cons, card=card,
                    extra_url=frame_url if frame else None, origin=origin)
    if refusal:
        return refusal
    tabs0, cur0 = _tab_ids(), _cur_tab()
    if ref:
        before = _before_action(ref, frame) if delta else None
        f = _lx("focusRef", {"ref": ref, "expect": {"doc": cur_doc, "fp": info.get("fp")}}, frame)
        if not f.get("ok"):
            return _err(f, "聚焦元素")
    else:
        before = _plain_before(frame) if delta else None
        if frame:
            _lx("focusWindow", {}, frame)
    # 键是送给焦点的：给的元素接不了焦点（图标、标题）时，焦点还留在原来的地方；等确认卡的时候
    # 页面也可能自己挪了焦点。真要落在有后果的按钮上、而用户没批准过，就不按
    if not cons and any(security.key_is_consequential(f, key, origin=origin) for f in _focused_infos(frame)):
        return ("按键失败: 焦点不在你要的地方，而在一个看起来有后果的按钮上（提交 / 删除等），没有按。"
                "用 ref 指明要按的元素；要按那个按钮就用 browser_click。")
    _lx("keyWatch", {}, frame)
    k = _bridge_call("key", key=key, hold_ms=hold_ms, timeout=30 + hold_ms / 1000)
    if not k.get("ok"):
        return _err(k, "按键")
    arrived = False
    for _ in range(_PRESS_CONFIRM_TRIES):
        if _lx("keyArrived", {}, frame).get("key"):
            arrived = True
            break
        _bridge_call("settle", ms=30)
    # 放在第一行：browser_steps 每步只留第一行，换行写的话连做时这句就丢了（审查 B8）
    note = "" if arrived else (
        "（按键已发出，但没确认送到" + (f" frame={frame}" if frame else "顶层页面")
        + "：焦点可能在别处（比如某个 iframe 里）。给 ref 指定接收按键的元素，或给 frame）")
    head = ((f"已按住 {key} {hold_ms / 1000:g} 秒后松开" if hold_ms else f"已按 {key}")
            + (f"（焦点在 {_describe_for_model(info, ref)}）" if info else ""))
    return head + note + scope_note + _after_action(before, frame, frame_url, tabs0, cur0)


@tool(parse_docstring=True)
@_exclusive
@_page_shown
def browser_drag(ref: str, to_ref: str | None = None, dx: float = 0, dy: float = 0,
                 frame: str | None = None, delta: bool = True) -> str:
    """把一个元素拖到另一个元素上，或拖动一段距离（真实鼠标：按下、分几步移动、抬起）：滑块、拖拽排序、把东西拖进框里。两个元素要在同一个 frame、都在可见区域；浏览器原生的 HTML5 拖放可能不响应。

    Args:
        ref: 要拖的元素。
        to_ref: 拖到哪个元素上。
        dx: 不给 to_ref 时横向移动多少像素。
        dy: 不给 to_ref 时纵向移动多少像素。
        frame: 两个元素所在的 iframe。
        delta: 是否附页面变化，默认 True。
    """
    url, err = _page_url()
    if err:
        return err
    frame, scope_note = _ref_scope(ref, frame)
    frame_url = url
    if frame:
        frame_url, err = _page_url(frame)
        if err:
            return err
    if not to_ref and not (dx or dy):
        return "拖拽失败: 要给 to_ref（拖到哪个元素上），或给 dx / dy（移动多少像素）。"
    cur_doc, err = _checked_ref(ref, frame)
    if err:
        return err
    if to_ref and ((_fk(frame), to_ref) not in _issued or _issued[(_fk(frame), to_ref)] != cur_doc):
        return "拖拽失败: to_ref 不是这个页面（同一个 frame）当前签发的 ref。" + _STALE_REF
    info, err = _element_info(ref, frame)
    if err:
        return err
    to_info = None
    if to_ref:
        to_info, err = _element_info(to_ref, frame)
        if err:
            return err
    origin = _origin_for(_session.current_session(), "interact", url, frame_url if frame else None)
    dest = _describe(to_info, to_ref) if to_info else f"偏移 ({dx:g}, {dy:g}) 像素处"
    # 按下和松开在同一个元素上就是点了它一下，拖进「删除」区等于删除：起点、落点都按点击的口径判
    # （审查 B3：以前固定按没后果，拖 1 像素就点中了「删除账号」）
    drop = to_info or _drop_target(ref, dx, dy, frame)
    cons = security.is_consequential(info, origin=origin) or security.is_consequential(drop, origin=origin)
    card = f"将在浏览器把 {_describe(info, ref)} 拖到 {dest}\n页面: {url}"
    if frame:
        card += f"\niframe: {frame_url}"
    if cons:
        card += "\n⚠ 此动作可能有后果（拖动的元素或落点是提交 / 删除这类），请仔细核对。"
    refusal = _gate("interact", url, consequential=cons, card=card,
                    extra_url=frame_url if frame else None, origin=origin)
    if refusal:
        return refusal
    off = _frame_offset(frame)
    if off is None:
        return "拖拽失败: 算不出这个 iframe 在页面里的位置（对不上是页面里的哪一个 iframe），拖不了。"
    ox, oy = off
    if not cons and not to_ref and security.is_consequential(_drop_target(ref, dx, dy, frame), origin=origin):
        return ("已停止：等确认的时候落点上的东西变了，现在看起来是有后果的（提交 / 删除等），和批准时不一样。"
                "重新 browser_snapshot 看清楚再拖。")
    tabs0, cur0 = _tab_ids(), _cur_tab()
    before = _before_action(ref, frame) if delta else None
    p = _lx("pointOf", {"ref": ref, "expect": {"doc": cur_doc, "fp": info.get("fp")}}, frame)
    if not p.get("ok"):
        if p.get("occluded"):
            return ("拖拽失败：要拖的元素被别的东西挡住了。挡在上面的是：\n"
                    + tree.fence(p.get("by") or "", frame_url))
        return _err(p, "定位要拖的元素")
    if p.get("synthetic"):
        return "拖拽失败: 要拖的元素没有可见的大小，或不在可见区域里。"
    if to_ref:
        t = _lx("rectOf", {"ref": to_ref}, frame)
        if not t.get("ok"):
            return _err(t, "定位目标元素")
        x2, y2 = t["x"] + t["w"] / 2, t["y"] + t["h"] / 2
        if not (0 <= x2 < t["vw"] and 0 <= y2 < t["vh"]):
            return "拖拽失败: 目标元素不在可见区域里（先让它露出来，比如把两者都滚到一屏里）。"
    else:
        x2, y2 = p["x"] + dx, p["y"] + dy
    m = _bridge_call("drag", x1=p["x"] + ox, y1=p["y"] + oy, x2=x2 + ox, y2=y2 + oy,
                     label=_cursor_label("拖动", info))
    if not m.get("ok"):
        return _err(m, "拖拽")
    note = ""
    if not _lx("pointArrived", frame=frame).get("down"):
        note = "（鼠标已拖过去，但没确认按在了这个元素上，可能被页面换掉了；看下面的变化核对）"
    return (f"已把 {_describe_for_model(info, ref)} 拖到 "
            + (_describe_for_model(to_info, to_ref) if to_info else f"偏移 ({dx:g}, {dy:g}) 处")
            + note + scope_note + _after_action(before, frame, frame_url, tabs0, cur0))


def _drop_target(ref, dx, dy, frame) -> dict:
    """按偏移拖时，松手的那一点上是什么（结构信息）；看不出来返回 {}。会先把要拖的元素滚进可见区域。"""
    p = _lx("pointOf", {"ref": ref}, frame)
    if not p.get("ok") or p.get("synthetic"):
        return {}
    d = _lx("describeAt", {"x": p["x"] + dx, "y": p["y"] + dy}, frame)
    return (d.get("info") or {}) if d.get("ok") else {}


_SCROLL_DIRS = ("up", "down", "left", "right", "top", "bottom")


def _scroll_stable(frame, ref, tries=8):
    """滚轮滚动常带平滑动画：读到位置连续两次一样才算停（最多 tries 次，每次隔 100ms）。"""
    last = None
    for _ in range(tries):
        _bridge_call("settle", ms=100)
        st = _lx("scrollState", {"ref": ref} if ref else {}, frame)
        if not st.get("ok"):
            return st
        if last is not None and (st["x"], st["y"]) == (last["x"], last["y"]):
            return st
        last = st
    return last


@tool(parse_docstring=True)
@_exclusive
@_page_shown
def browser_scroll(direction: str = "down", amount: float | None = None,
                   ref: str | None = None, frame: str | None = None, delta: bool = True) -> str:
    """滚动页面或某个可滚动容器（真实滚轮事件，滚动加载、虚拟列表、轮播都听得到）。结果给滚动前后的位置、是否到头，附新露出来的内容。

    Args:
        direction: up / down / left / right / top / bottom（top / bottom 直接到顶 / 到底）。
        amount: 滚多少像素，默认约一屏。
        ref: 滚这个容器（它自己不能滚就滚最近的可滚动祖先）；不给滚整个页面。
        frame: 滚某个 iframe。
        delta: 是否附页面变化，默认 True。
    """
    direction = (direction or "").strip().lower()
    if direction not in _SCROLL_DIRS:
        return f"direction 只能是 {' / '.join(_SCROLL_DIRS)}，收到: {direction}"
    url, err = _page_url()
    if err:
        return err
    frame, scope_note = _ref_scope(ref, frame)
    frame_url = url
    if frame:
        frame_url, err = _page_url(frame)
        if err:
            return err
    if ref:
        _doc, err = _checked_ref(ref, frame)
        if err:
            return err
    horizontal = direction in ("left", "right")
    if amount is not None:
        try:
            amount = abs(float(amount))
        except (TypeError, ValueError):
            return "amount 要是数字（像素）。"
    if direction in ("top", "bottom"):
        # 直接设位置（到头 / 到底不需要滚轮）；面板没显示也能做，位置照样核对
        st0 = _lx("scrollState", {"ref": ref} if ref else {}, frame)
        if not st0.get("ok"):
            return _err(st0, "滚动")
        tabs0, cur0 = _tab_ids(), _cur_tab()
        before = _plain_before(frame) if delta else None
        st = _lx("scrollSet", {"ref": ref, "dir": direction}, frame)
        if not st.get("ok"):
            return _err(st, "滚动")
        pos, max_pos = st["y"], st["maxY"]
        head = (f"已滚到{'顶' if direction == 'top' else '底'}：纵向位置 {st0['y']:.0f} → {pos:.0f}"
                + ("（已到头）" if (pos <= 1 if direction == "top" else pos >= max_pos - 1) else ""))
        return head + scope_note + _after_action(before, frame, frame_url, tabs0, cur0)
    si = _lx("scrollInfo", {"ref": ref} if ref else {}, frame)
    if not si.get("ok"):
        return _err(si, "滚动")
    off = _frame_offset(frame)
    if off is None:
        return "滚动失败: 算不出这个 iframe 在页面里的位置（对不上是页面里的哪一个 iframe），滚不了。"
    ox, oy = off
    if amount is None:
        amount = (si["cw"] if horizontal else si["ch"]) * 0.8
    sign = -1 if direction in ("up", "left") else 1
    dx = sign * amount if horizontal else 0.0
    dy = sign * amount if not horizontal else 0.0
    tabs0, cur0 = _tab_ids(), _cur_tab()
    before = _plain_before(frame) if delta else None
    fallback = ""
    if si.get("clean", True):
        w = _bridge_call("wheel", x=si["px"] + ox, y=si["py"] + oy, dx=dx, dy=dy,
                         label=f"滚动 {direction}")
        if not w.get("ok"):
            return _err(w, "滚动")
    else:
        # 可见部分处处压着别的滚动区域：滚轮发下去会滚那个区域（或被它拦掉），直接改位置
        w = _lx("scrollByPx", dict({"ref": ref} if ref else {}, dx=dx, dy=dy), frame)
        if not w.get("ok"):
            return _err(w, "滚动")
        fallback = ("\n（可见部分处处压着页面里别的滚动区域，滚轮会落到它们身上，改成直接设位置；"
                    "靠滚轮触发的滚动加载这次不会被触发）")
    st = _scroll_stable(frame, ref)
    if not st or not st.get("ok"):
        return "已发出滚轮事件，但读不到滚动后的位置；用 browser_snapshot 看现状。"
    axis = "横向" if horizontal else "纵向"
    p0, p1 = (si["x"], st["x"]) if horizontal else (si["y"], st["y"])
    max_pos = st["maxX"] if horizontal else st["maxY"]
    moved = abs(p1 - p0)
    head = f"已滚动 {direction} {amount:.0f}px：{axis}位置 {p0:.0f} → {p1:.0f}"
    if moved < 1:
        at_end = p0 >= max_pos - 1 if sign > 0 else p0 <= 1
        head += ("（位置没变：" + ("已经到头了，滚不动" if at_end else
                 "可能被页面拦了（有的页面禁止滚动）；是否可见用 browser_screenshot 核对") + "）")
    elif sign > 0 and p1 >= max_pos - 1:
        head += "（已到底）"
    elif sign < 0 and p1 <= 1:
        head += "（已到顶）"
    return head + fallback + scope_note + _after_action(before, frame, frame_url, tabs0, cur0)


@tool(parse_docstring=True)
@_exclusive
@_page_shown
def browser_hover(ref: str, frame: str | None = None, delta: bool = True) -> str:
    """把鼠标移到元素上悬停（不点击），唤出悬停才出现的菜单、提示、按钮；结果里新出现的菜单项带 ref，可以直接点。

    Args:
        ref: 要悬停的元素。
        frame: ref 所在的 iframe。
        delta: 是否附页面变化，默认 True。
    """
    url, err = _page_url()
    if err:
        return err
    frame, scope_note = _ref_scope(ref, frame)
    frame_url = url
    if frame:
        frame_url, err = _page_url(frame)
        if err:
            return err
    cur_doc, err = _checked_ref(ref, frame)
    if err:
        return err
    info, err = _element_info(ref, frame)
    if err:
        return err
    off = _frame_offset(frame)
    if off is None:
        return "悬停失败: 算不出这个 iframe 在页面里的位置（对不上是页面里的哪一个 iframe）。"
    ox, oy = off
    tabs0, cur0 = _tab_ids(), _cur_tab()
    # 滚到可见是我们自己的副作用，要在动作前快照之前做完（同 click 的 watchPrepare）；
    # 不聚焦——真实的悬停不改键盘焦点
    _lx("reveal", {"ref": ref}, frame)
    before = _plain_before(frame) if delta else None
    p = _lx("pointOf", {"ref": ref, "expect": {"doc": cur_doc, "fp": info.get("fp")}}, frame)
    if not p.get("ok"):
        if p.get("occluded"):
            if p.get("x") is not None:
                _bridge_call("cursor", kind="blocked", x=p["x"] + ox, y=p["y"] + oy, label="被挡住了")
            return ("悬停失败：这个元素被别的东西挡住了，鼠标移过去也落在挡它的东西上。"
                    "先处理挡在上面的东西：\n" + tree.fence(p.get("by") or "", frame_url))
        return _err(p, "定位元素")
    if p.get("synthetic"):
        return "悬停失败: 这个元素没有可见的大小，或不在可见区域里。"
    _lx("hoverWatch", {"ref": ref}, frame)
    m = _bridge_call("mouse", x=p["x"] + ox, y=p["y"] + oy, move_only=True,
                     label=_cursor_label("悬停", info))
    if not m.get("ok"):
        return _err(m, "悬停")
    arrived = False
    for _ in range(_PRESS_CONFIRM_TRIES):
        if _lx("hoverArrived", {}, frame).get("over"):
            arrived = True
            break
        _bridge_call("settle", ms=30)
    # 悬停菜单 / 提示框常有出现动画，settle 一下再算变化（_delta_text 空 diff 还会再补）
    _bridge_call("settle", ms=200)
    note = "" if arrived else "（鼠标已移过去，但没确认悬停送到这个元素；看下面的变化核对）"
    return (f"已悬停 {_describe_for_model(info, ref)}{note}{scope_note}"
            + _after_action(before, frame, frame_url, tabs0, cur0))


_WAIT_POLL_MS = 250
_GONE_GRACE_S = 1.0      # 等文字消失时，最多先等这么久让它出现（点完按钮，「加载中」常晚一拍才出来）


@tool(parse_docstring=True)
@_exclusive
def browser_wait(text: str | None = None, ref: str | None = None, gone: bool = False,
                 timeout: float = 10, frame: str | None = None, seconds: float | None = None) -> str:
    """等页面到位：加载慢、有倒计时、要等异步结果时用，别反复快照碰运气。超时不是失败，会说清楚等了多久、看到的是什么。等完马上要点的，用 browser_steps 把 wait 和 click 放在一次里，分两次调中间会多出几秒。

    Args:
        text: 等这段文字出现（gone=True 时等它消失）。
        ref: 等这个元素消失（加载遮罩、倒计时弹层）。
        gone: 配合 text 用，True 时等文字消失。
        timeout: 最多等多少秒，默认 10，上限 60。都不给 text / ref / seconds 时等页面安静下来就返回。
        frame: 在某个 iframe 里等。
        seconds: 固定等满这么多秒（页面要求停留几秒再点、等动画放完），上限 60；别用 run_command 跑 sleep。
    """
    head, before, frame, frame_url = _wait(text, ref, gone, timeout, frame, seconds)
    return head if before is None else head + _delta_text(before, frame, frame_url)


def _wait(text, ref, gone, timeout, frame, seconds):
    """browser_wait 的等待部分：(结果第一行, 等之前的快照, frame, 地址)；没等成时快照是 None。

    「页面变化」由 browser_wait 另算：没变化时它还要多等半秒再核对一遍，而 browser_steps 用不上那段——
    「等满 5 秒再点」的步骤里，这半秒就是实打实的延迟。"""
    from .browser import page as _page
    if _page._browser is None:
        return _NO_PAGE, None, None, ""
    text = (text or "").strip() or None
    try:
        timeout = max(1.0, min(float(timeout), 60.0))
    except (TypeError, ValueError):
        timeout = 10.0
    if seconds is not None:
        try:
            seconds = max(0.0, min(float(seconds), 60.0))
        except (TypeError, ValueError):
            return f"seconds 要填数字，收到: {seconds}", None, None, ""
        if text or ref:
            return ("seconds 是固定等满几秒，不和 text / ref 一起用；要等文字或元素，用 timeout 写最多等多久。",
                    None, None, "")
    url, err = _page_url()
    if err:
        return err, None, None, ""
    frame, scope_note = _ref_scope(ref, frame)
    frame_url = url
    if frame:
        frame_url, err = _page_url(frame)
        if err:
            return err, None, None, ""
    if ref:
        _doc, err = _checked_ref(ref, frame)
        if err:
            return err, None, None, ""
    import time as _t
    t0 = _t.monotonic()
    before = _plain_before(frame)
    prev_tree = None
    ok, stopped = False, False
    seen = False                        # gone：这段文字见到过没有
    with _page.model_waiting():         # 等的这段时间用户在网页上点出来的框归用户
        while True:
            if state.stop_flag:
                stopped = True
                break
            if seconds is not None:
                left = seconds - (_t.monotonic() - t0)
                if left <= 0:
                    ok = True
                    break
                # 最后不足一拍的按剩下的等：页面规定「满 5 秒再点」这类，多等一拍也是多等
                r = _bridge_call("settle", ms=max(1, round(min(left * 1000, _WAIT_POLL_MS))))
                if not r.get("ok") and "已停止" in (r.get("error") or ""):
                    stopped = True
                    break
                continue
            if ref:
                # 元素还在不在（脱离页面 / 隐藏 / 换了文档都算消失）
                if not _lx("hasRef", {"ref": ref}, frame).get("present"):
                    ok = True
                    break
            elif text:
                snap = _lx("snapshot", {"mode": "all", "maxChars": _DIFF_SNAPSHOT_CHARS}, frame)
                body = _lx("readText", {"maxChars": tree.READ_TEXT_DEFAULT_CHARS}, frame)
                hay = (snap.get("tree") or "") + "\n" + (body.get("text") or "")
                if text in hay:
                    seen = True
                if (text in hay) != gone and (seen or not gone):
                    ok = True
                    break
                if gone and not seen and _t.monotonic() - t0 >= _GONE_GRACE_S:
                    break               # 从头到尾没见过它：不是「消失了」，见下面的措辞
            else:
                q = _bridge_call("qturl")
                snap = _lx("snapshot", {"mode": "all", "maxChars": _DIFF_SNAPSHOT_CHARS}, frame)
                cur = (snap.get("docId"), snap.get("tree"))
                if q.get("ok") and not q.get("loading") and snap.get("ok") \
                        and prev_tree is not None and cur == prev_tree:
                    ok = True
                    break
                prev_tree = cur
            if _t.monotonic() - t0 >= timeout:
                break
            r = _bridge_call("settle", ms=_WAIT_POLL_MS)
            if not r.get("ok") and "已停止" in (r.get("error") or ""):
                stopped = True
                break
    secs = _t.monotonic() - t0
    if stopped:
        return "已停止（等待中用户停止了生成）。", None, None, ""
    if ok and seconds is not None:
        head = f"等满了 {secs:.1f} 秒"
    elif ok:
        what = (f"元素 {ref} 消失" if ref else
                (f"文字「{text}」{'消失' if gone else '出现'}" if text else "页面安静下来"))
        head = f"等到了：{what}（用了 {secs:.1f} 秒）"
    elif gone and text and not seen:
        # 以前只判「现在找不到」：省略号写成 ...、页面上是 …，也报「等到了：文字消失」（审查 B5）
        head = (f"没见到文字「{text}」，谈不上消失（看了 {secs:.1f} 秒）：可能早就没了，也可能和页面上的写法"
                "不一样（省略号、空格、繁简）。下面是这段时间页面的变化；要确认就 browser_snapshot 看一眼。")
    else:
        what = (f"元素 {ref} 还在页面上" if ref else
                (f"没看到文字「{text}」" if not gone else f"文字「{text}」还在") if text else
                "页面一直没安静下来（还在加载或内容一直在变）")
        head = f"等了 {secs:.1f} 秒超时：{what}。超时不是失败，下面是这段时间页面实际的变化。"
    return head + scope_note, before, frame, frame_url


# ── 一次做几步（browser_steps）──────────────────────────────

_STEPS_MAX = 10              # 一次最多这么多步：再多中间出岔子的机会大，结果也难核对
_STEP_HEAD_CHARS = 300       # 每一步在结果里留多长（第一行：点了什么 / 输了什么）


class BrowserStep(BaseModel):
    """browser_steps 的一步。"""
    action: Literal["click", "type", "press_key", "wait"] = Field(
        description="click 点击 / type 输入 / press_key 按键 / wait 等待")
    ref: str | None = Field(None, description="要操作的元素 ref（click / type 要给 ref 或 name；press_key 可选：先把焦点交给它）")
    name: str | None = Field(None, description="没有 ref 时按可见文字找元素，如「下一张」；要正好对上一个元素")
    text: str | None = Field(None, description="type：要输入的文字；wait：等这段文字出现（text 和 seconds 都不给就等页面安静下来）")
    key: str | None = Field(None, description="press_key：键名，如 Escape、Enter、ArrowDown")
    seconds: float | None = Field(None, description="wait：不给 text 时固定等满这么多秒；给了 text 时是最多等几秒，默认 10")


def _step_of(raw) -> BrowserStep:
    return raw if isinstance(raw, BrowserStep) else BrowserStep(**dict(raw))


def _ref_by_name(name, frame):
    """按可见文字找到正好一个元素的 ref。返回 (ref, 错误, 是不是「还没出来」)。名字完全相同的优先
    （「下一张」不撞「下一张卡包」）。只有「没找到」值得再等等，对上好几个是写法问题、等也没用。"""
    r = _lx("find", {"text": name, "limit": 10}, frame)
    if not r.get("ok"):
        return None, _err(r, "查找"), False
    _remember_refs(r, frame)
    matches = r.get("matches") or []
    exact = [m for m in matches if (m.get("name") or "").strip() == name.strip()]
    pick = exact or matches
    if len(pick) == 1:
        return pick[0].get("ref"), "", False
    if not pick:
        return None, f"没找到文字是「{name}」的元素（等了 {_STEP_READY_WAIT_S} 秒也没出来）", True
    return None, f"「{name}」对上了 {len(pick)} 个元素，这一步改用 ref 指定是哪个", False


_STEP_READY_WAIT_S = 6       # 点击 / 输入之前最多等目标「点得到」这么久


def _ready_target(step, frame):
    """点击 / 输入之前先等目标真的能操作：按名字找得到、有大小、中心点没被别的东西挡着。
    返回 (ref, 错误)。

    为什么要等：页面动画期间按钮常常已经在 DOM 里，但还是 0×0 或 visibility:hidden。2026-12-08
    在抽卡站实测：开包后「下一包」前 1.2 秒是 0×0、到 1.9 秒是隐藏的，2 秒才点得到；太早点会被
    页面悄悄忽略。单个工具碰到 0×0 会退回脚本点击、报「已点击」，连做几步时这就成了假的成功，
    后面每一步都跟着错。单步调用时模型自己会等（中间隔着它想的那两三秒），连做时只能由这里等。

    判据就是 tree.js pointOf（真实点击取落点的那个）：给出落点（没被挡）就算好了。原生下拉框的
    选项、滚不进可见区域的元素 pointOf 本来就只能脚本点，不等；0×0、被挡住才等。等不到也不硬拦：
    把 ref 交给单个工具，由它照常报「被挡住」或退回脚本点击。"""
    import time as _t
    deadline = _t.monotonic() + _STEP_READY_WAIT_S
    while True:
        ref, err, retry = step.ref, "", False
        if not ref:
            ref, err, retry = _ref_by_name(step.name, frame)
            if err and not retry:
                return None, err
        if ref:
            p = _lx("pointOf", {"ref": ref}, frame)
            if p.get("ok") and (not p.get("synthetic") or p.get("why") != "no-box"):
                return ref, ""
        if _t.monotonic() >= deadline or state.stop_flag:
            return ref, ("" if ref else err)
        _bridge_call("settle", ms=_WAIT_POLL_MS)


def steps_summary(steps) -> str:
    """工具行上的一行：「点击「下一张」→ 按 Escape → 等「已领取」」。参数是模型给的原样（dict），坏的跳过。"""
    parts = []
    for raw in steps or []:
        s = raw if isinstance(raw, dict) else getattr(raw, "__dict__", {})
        target = f"「{s.get('name')}」" if s.get("name") else (s.get("ref") or "")
        act = s.get("action")
        if act == "click":
            parts.append(f"点击{target}")
        elif act == "type":
            text = str(s.get("text") or "")
            parts.append(f"在{target}输入「{text[:20]}{'…' if len(text) > 20 else ''}」")
        elif act == "press_key":
            parts.append(f"按 {s.get('key') or ''}")
        elif act == "wait":
            parts.append(f"等「{s.get('text')}」" if s.get("text") else
                         f"等 {s.get('seconds')} 秒" if s.get("seconds") is not None else "等页面安静")
    return f"{len(parts)} 步：" + " → ".join(parts) if parts else ""


def _step_ok(action, out) -> bool:
    if action == "wait":
        return out.startswith(("等到了", "等满了"))
    return out.startswith("已") and not out.startswith(("已拒绝", "已停止"))


def _run_step(step, frame):
    """做一步：照常走单个工具的全部检查（确认卡、ref 是否失效、被挡住、密钥……），返回结果文字。"""
    ref = step.ref
    if step.action in ("click", "type"):
        if not ref and not (step.name or "").strip():
            return f"{step.action} 要给 ref 或 name。"
        ref, err = _ready_target(step, frame)
        if err:
            return err
    if step.action == "click":
        return inspect.unwrap(browser_click.func)(ref=ref, frame=frame)
    if step.action == "type":
        if step.text is None:
            return "type 要给 text（要输入的文字）。"
        return inspect.unwrap(browser_type.func)(ref=ref, text=step.text, frame=frame)
    if step.action == "press_key":
        if not (step.key or "").strip():
            return "press_key 要给 key。"
        return inspect.unwrap(browser_press_key.func)(key=step.key, ref=ref, frame=frame)
    if step.seconds is not None and not (step.text or "").strip():
        return _wait(None, None, False, 10, frame, step.seconds)[0]
    return _wait(step.text, None, False, step.seconds or 10, frame, None)[0]


@tool(parse_docstring=True)
@_exclusive
@_page_shown
def browser_steps(steps: list[BrowserStep], frame: str | None = None) -> str:
    """按顺序做几步页面操作（点击 / 输入 / 按键 / 等待），一次调用做完，最后附整体的页面变化。连点「下一张」、点开再关掉、填完再点按钮这类不用看中间结果的操作用它，省掉每步一轮。每一步照样问用户、照样查「被挡住」；点击 / 输入前会等目标出来、点得到（动画放完）再点，中间不用加 wait；页面要求停留几秒才能点的，前面加 {"action": "wait", "seconds": 5}。有一步没做成就停在那里，后面的不做。

    Args:
        steps: 要做的步骤，最多 10 步，每项如 {"action": "click", "name": "下一张"}、{"action": "press_key", "key": "Escape"}、{"action": "wait", "text": "已领取"}。
        frame: 这些步骤所在的 iframe。
    """
    try:
        steps = [_step_of(s) for s in (steps or [])]
    except Exception as e:
        return f"steps 写法不对：{e}"
    if not steps:
        return "steps 至少给一步。"
    if len(steps) > _STEPS_MAX:
        return f"一次最多 {_STEPS_MAX} 步（这次 {len(steps)} 步），分几次做。"
    url, err = _page_url()
    if err:
        return err
    frame_url = url
    if frame:
        frame_url, err = _page_url(frame)
        if err:
            return err
    before = _plain_before(frame)
    tabs0, cur0 = _tab_ids(), _cur_tab()
    lines, failed = [], None
    for i, step in enumerate(steps, 1):
        if state.stop_flag:
            failed = (i, "已停止（用户停止了生成）。")
            break
        out = _run_step(step, frame) or ""
        if not _step_ok(step.action, out):
            failed = (i, out)
            break
        head = out.split("\n", 1)[0]
        lines.append(f"{i}. {head[:_STEP_HEAD_CHARS]}")
    done = len(lines)
    if failed is None:
        head = f"做完了 {done} 步："
    else:
        n, why = failed
        head = f"做了 {done} / {len(steps)} 步，第 {n} 步没做成，后面的没做："
        lines.append(f"{n}. ✗ {why.strip()}")
    return head + "\n" + "\n".join(lines) + _after_action(before, frame, frame_url, tabs0, cur0)


@tool(parse_docstring=True)
@_exclusive
def browser_console(level: str = "error", clear: bool = False,
                    include_previous: bool = False) -> str:
    """读页面控制台（console 报错 / 警告、被拦下的弹窗和下载、资源加载失败）。前端排查：打开页面 → 读控制台 → 改代码 → browser_open 同一地址重开（会拿到新代码）→ 再读。

    Args:
        level: "error"（默认）/ "warn" / "all"（含 console.log）。
        clear: 读完清空。
        include_previous: True 时连之前几次加载的一起列（默认只给最近一次加载的）。
    """
    if level not in ("error", "warn", "all"):
        return "level 只能是 error / warn / all。"
    from .browser import page
    if page._browser is None:
        return _NO_PAGE
    r = _bridge_call("console", timeout=10, clear=clear)
    if not r.get("ok"):
        return _err(r, "读控制台")
    entries = r.get("entries") or []
    _note_browser_check(r, entries)
    if clear:
        load = _session.get_verification().get("browser_last_load")
        if isinstance(load, dict) and load.get("nav") == r.get("nav") \
                and load.get("tab") == r.get("tab"):
            load["cleared"] = True  # 这次加载之后的读数看不到清掉的那些报错，不再算检查
    if level != "all":
        entries = [e for e in entries if e.get("level") == level]
    earlier = 0
    if not include_previous and r.get("nav") is not None:
        current = [e for e in entries if e.get("nav", r["nav"]) == r["nav"]]
        earlier = len(entries) - len(current)
        entries = current
    entries = entries[-50:]
    cleared = "（缓冲已清空）" if clear else ""
    note = (f"\n（之前的页面加载还有 {earlier} 条，那是旧代码的输出；要看用 include_previous=True）"
            if earlier else "")
    if not entries:
        scope = "" if include_previous else "本次页面加载"
        return f"{_console_whose(r)}{scope}没有 {level} 级别的控制台输出。{cleared}{note}"
    lines = [f"[{e.get('level')}] {e.get('text', '')}" for e in entries]
    body = tree.truncate("\n".join(lines), tree.CONSOLE_DEFAULT_CHARS)
    scope = "全部加载" if include_previous else "本次页面加载"
    return (f"{_console_whose(r)}控制台（{level}，{scope}，{len(entries)} 条）:\n"
            + tree.fence(body, r.get("url", "")) + cleared + note)


def _console_whose(r):
    """开着不止一个标签时，说清这是哪个标签的控制台：模型点开新标签后接着读控制台，
    读到的是新标签的，却当成了原来那页的结论（用户实测：「关于」页没报错被说成待办页没报错）。"""
    if len(_tab_ids()) < 2:
        return ""
    from .browser.security import fence_url
    return f"[标签 #{r.get('tab')} · {fence_url(r.get('url') or '')}] "


@tool(parse_docstring=True)
@_exclusive
def browser_tabs(action: str = "list", tab_id: int | None = None) -> str:
    """管理浏览器标签。点开「在新标签打开」的链接会自动开新标签并切过去；之后的操作都作用于当前标签。

    Args:
        action: "list" 列出所有标签（当前的标 *）；"select" 切到 tab_id；"close" 关掉 tab_id（关最后一个等于关浏览器）。
        tab_id: 标签编号。
    """
    from .browser import page
    if page._browser is None:
        return _NO_PAGE
    if action not in ("list", "select", "close"):
        return f"action 只能是 list / select / close，收到: {action}"
    if action != "list":
        try:
            tab_id = int(tab_id)
        except (TypeError, ValueError):
            return f"{action} 要给 tab_id（browser_tabs 列出的 #号）"
    if action == "select":
        r = _bridge_call("tab_select", id=tab_id)
        if not r.get("ok"):
            return _err(r, "切换标签")
        # 明确切过去 = 接过来：原来占着它的会话不再占着（这个会话由 _exclusive 记上）
        for k in [k for k, v in _session_tabs.items() if v == tab_id]:
            _session_tabs.pop(k)
        return f"已切到标签 #{tab_id}，之后的操作都作用于它；先 browser_snapshot 看看。\n" + _tab_lines(r)
    if action == "close":
        r = _bridge_call("tab_close", id=tab_id)
        if not r.get("ok"):
            return _err(r, "关闭标签")
        if r.get("last"):
            return f"已关闭标签 #{tab_id}，这是最后一个，浏览器也关了（{page.closed_note()}）。"
        _bridge_call("settle", ms=50)
        lst = _bridge_call("tabs")
        return f"已关闭标签 #{tab_id}。\n" + (_tab_lines(lst) if lst.get("ok") else "")
    r = _bridge_call("tabs")
    if not r.get("ok"):
        return _err(r, "列标签")
    return _tab_lines(r)


def _tab_lines(r):
    tabs = r.get("tabs") or []
    cur = r.get("current")
    lines = []
    for t in tabs:
        mark = "*" if t.get("id") == cur else " "
        state_ = "（加载中）" if t.get("loading") else ""
        lines.append(f"{mark} #{t.get('id')} {t.get('title') or '（无标题）'} — {t.get('url') or 'about:blank'}{state_}")
    # 标题、地址是页面写的：进围栏
    return (f"共 {len(tabs)} 个标签，当前 #{cur}：\n"
            + tree.fence("\n".join(lines), (next((t for t in tabs if t.get("id") == cur), {}) or {}).get("url", "")))


@tool(parse_docstring=True)
@_exclusive
def browser_close() -> str:
    """关闭浏览器，清 cookie 和缓存。调试完、不再需要页面时调用。"""
    r = _bridge_call("close", timeout=10)
    if not r.get("ok"):
        return _err(r, "关闭浏览器")
    from .browser import page
    return f"浏览器已关闭（{page.closed_note()}）。"