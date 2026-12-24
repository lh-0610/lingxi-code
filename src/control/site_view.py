"""侧栏浏览器的界面上写什么：来源标签、空白页列什么、打不开时怎么说、地址栏怎么补、下载叫什么名字。

Qt 版（ui/browser_panel.py、browser_dialogs.py）和外壳（ui/shell_site.py）共用，不碰 Qt。网址、标题、文件名都来自网站，这里只拼字，
两边都当纯文本画。
"""
import os
import re
import time
import unicodedata
import urllib.parse

from ..browser import security

BLANK = "about:blank"
RECENT_MAX = 6
_recent: list = []               # 本次运行里打开过的页面 [{title, url}]，面板重开也还在（不落盘）

ASK_TITLES = {"alert": "网页提示", "confirm": "网页要你确认", "prompt": "网页要你输入", "download": "下载文件"}
STATUS_TIP = "停下模型这一轮（页面留着，你可以接手）"
EMPTY_NOTE = "还没有。让灵犀在后台起一个 dev server（比如 npm run dev），会出现在这里。"
CURSOR_LABELS = {"type": "灵犀 · 输入中", "submit": "灵犀 · 回车", "blocked": "被挡住了"}


# ── 网址 ──

def is_blank(url: str) -> bool:
    return not url or url == BLANK


def host_port(url: str) -> str:
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return url
    return parsed.netloc or url


def who(url: str) -> str:
    """是哪个网站：主机名和端口，网址里带的账号不算（http://bank.com@evil.com 是 evil.com）。"""
    try:
        parsed = urllib.parse.urlparse(url)
        host, port = parsed.hostname or "", parsed.port
    except ValueError:
        return url
    if ":" in host:
        host = f"[{host}]"
    return (f"{host}:{port}" if port else host) or url


def complete(text: str) -> str:
    """地址栏里填的：「localhost:5173」这种直接补上协议。"""
    text = (text or "").strip()
    return "http://" + text if text and "://" not in text else text


def tab_title(url: str, title: str, failed: bool) -> str:
    """标签上显示的文字：出错「无法访问」，空白「新标签页」，否则页面标题（没有就用主机名）。"""
    if failed:
        return "无法访问"
    if is_blank(url):
        return "新标签页"
    if title and title != url and not title.startswith(("http://", "https://")):
        return title
    return host_port(url)


def trusting_session():
    """信不信任看哪个会话的：正在驱动浏览器的优先（它的白名单决定模型这一步问不问）；没在跑就看前台那个。"""
    from .. import session
    from ..browser.bridge import get_bridge
    driver = get_bridge().driver_session()
    return driver if driver is not None and getattr(driver, "is_generating", False) else session.get_active()


def chip(url: str, sess) -> tuple[str, str, str] | None:
    """来源标签：(写什么, ok / plain / warn, 悬停说明)。空白页、不是网页的没有。"""
    if is_blank(url) or security.validate_url(url):
        return None
    kind = security.origin_kind(url, getattr(sess, "browser_origin_allowlist", set()) if sess is not None else set())
    if kind == security.ORIGIN_TRUSTED:
        return "本机 · 已信任" if security.is_localhost(url) else "已信任", "ok", "来源已被这个会话信任：模型在这里的普通操作不再逐个问你"
    if kind == security.ORIGIN_LOCALHOST:
        return "本机", "plain", "本机地址：模型在这里输入、点击仍按权限模式询问"
    return "外部网站", "warn", "外部网站：模型的操作都会先问你"


# ── 空白页 ──

def remember_page(title: str, url: str):
    """加载成功的 http(s) 页面记进「最近打开」（去重，新的在前）。"""
    if not url or security.validate_url(url):
        return
    _recent[:] = [{"title": title or url, "url": url}, *(p for p in _recent if p["url"] != url)][:RECENT_MAX]


def recent_pages() -> list:
    return list(_recent)


def ago(started_at: float) -> str:
    sec = max(0, int(time.time() - (started_at or time.time())))
    if sec < 60:
        return f"{sec} 秒前启动"
    if sec < 3600:
        return f"{sec // 60} 分钟前启动"
    return f"{sec // 3600} 小时前启动"


def running_services() -> list:
    """后台任务里正在跑、能认出本机地址的服务 [{url, command, started_at, owner_id}]。"""
    from .. import background
    out, seen = [], set()
    try:
        snaps = background.list_snapshots()
    except Exception:
        return []
    for snap in sorted(snaps, key=lambda s: s.get("started_at") or 0, reverse=True):
        if snap.get("running") is not True:
            continue
        url = background.dev_server_url(snap)
        if not url or url in seen:
            continue
        seen.add(url)
        out.append({"url": url, "command": " ".join((snap.get("command") or "").split())[:80],
                    "started_at": snap.get("started_at"), "owner_id": snap.get("owner_id")})
    return out


def trust_service(url: str, owner_id):
    """空白页点「打开」：人主动打开灵犀自己起的服务，来源加进那个会话的白名单（同后台面板）。"""
    from .. import session
    sess = next((s for s in session.live_sessions() if getattr(s, "background_owner_id", None) == owner_id), None) or session.get_active()
    origin = security.parse_origin(url)
    if origin and sess is not None:
        sess.browser_origin_allowlist.add(origin)


# ── 打不开 ──

def failure(url: str, error: str, code: int = 0) -> dict:
    """连不上：{title, body, code, local}。local：本机地址，给「去后台看看」。"""
    host = host_port(url)
    local = security.is_localhost(url) if url else False
    text = (error or "").upper()
    if "REFUSED" in text:
        body = "这个地址上没有服务在运行。" + ("如果它是灵犀在后台启动的，可能已经停了。" if local else "")
    elif "NAME_NOT_RESOLVED" in text or "ADDRESS_UNREACHABLE" in text:
        body = "找不到这个网址的服务器，检查一下拼写或网络。"
    elif "TIMED_OUT" in text:
        body = "等了太久没有响应。服务可能卡住了，或者网络不通。"
    elif "CERT" in text or "SSL" in text:
        body = "这个网站的安全证书有问题，没有继续打开。"
    else:
        body = "页面没能打开。"
    # Qt 的 errorString 可能带未替换的翻译模板（<strong>$1</strong>）：去标签、填错误码
    clean = re.sub(r"<[^>]+>", "", error or "")
    if code:
        clean = clean.replace("$1", str(code))
    return {"title": f"连不上 {host}" if host else "页面没能打开", "body": body, "code": clean or (f"错误 {code}" if code else ""), "local": local}


def cert_failure(url: str, desc: str, local: bool, overridable: bool) -> dict:
    """证书不受信任：本机开发服务常用自签证书，可以「仍然访问」（through）；公网网站这样可能有人冒充，不给。"""
    body = (f"{host_port(url)} 用的是自己签发的证书。本机开发服务常这样，确认是你自己起的服务就可以继续。" if local
            else "可能有人在冒充这个网站，灵犀不打开它。")
    return {"title": "这个网站的证书不受信任", "body": body, "code": desc or "", "through": bool(local and overridable)}


# ── 下载 ──

def size_text(n: int) -> str:
    if n is None or n < 0:
        return "大小未知"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}".replace(".0 ", " ")
        n /= 1024
    return ""


_NOT_IN_NAMES = re.compile(r'[<>:"/\\|?*]')
_DEVICES = re.compile(r"(?i)^(con|prn|aux|nul|com\d|lpt\d)(\.|$)")


def file_name(name: str) -> str:
    """网站给的文件名收拾干净：不带路径、不带控制字符和看不见的字（能让 exe 看着像 pdf 的那种）、不是系统设备名、不太长。"""
    name = re.split(r"[/\\]", name or "")[-1]
    name = "".join(c for c in name if unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Zl", "Zp"))
    name = _NOT_IN_NAMES.sub("_", name).strip().rstrip(". ").lstrip(".")
    if not name:
        return "download"
    if _DEVICES.match(name):
        name = "_" + name
    base, ext = os.path.splitext(name)
    return base[:max(1, 180 - len(ext))] + ext if len(ext) <= 40 else name[:180]


def unique_name(folder: str, name: str) -> str:
    """「下载」里已有同名文件就加 (1) (2)：不覆盖用户原来的文件。"""
    base, ext = os.path.splitext(name)
    cand, i = name, 1
    while os.path.exists(os.path.join(folder, cand)):
        cand = f"{base} ({i}){ext}"
        i += 1
    return cand


def saved_text(path: str, ok: bool) -> str:
    name = os.path.basename(path)
    return f"已下载 {name}" if ok else f"下载没完成：{name}"


def auth_note(realm: str) -> str:
    return f"这个网站要求登录{f'（「{realm}」）' if realm else ''}。账号密码只交给这个网站，不会发给模型。"
