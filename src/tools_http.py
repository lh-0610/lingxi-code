"""http_request：调接口（任意方法、请求头、请求体），看状态码和响应。

`fetch_url` 只管把公开网页抓下来读，碰不到本机和内网；这个是给开发用的：试自己刚改的接口、调第三方 API。

- **每次都问**（KIND_HTTP），卡上写清楚发到哪、带什么；只有本机地址（localhost / 127.0.0.1 / ::1）能在卡上「记住」，
  记的是「协议://主机:端口」。发到公网的每次都要看一眼：请求可能花钱、改数据、把东西发出去。
- **不跟着跳转**：同意的是这个地址，跳到哪由模型看了 Location 再说。
- **卡上写的就是发出去的**：不带用户 `.netrc` 里的账号（`_proxies`）。子 Agent 没人点卡，只许它调本机的（`streaming._no_one_to_ask`）。
  地址也是：卡上写着「发到公网（某地址）」，请求就连那几个地址（`_shown` 记着卡上那一份，`tools_web._Pin` 钉住），不在发的时候
  再解析一次——域名可以在用户看卡的那一会儿换个指向。没弹卡的（记住了的本机地址、跳过确认的模式）解析一次，查的和连的是同一批。
- 云主机的元数据地址（169.254.x.x 这一段）一律不发：那里能拿到整台机器的凭证。
"""
from __future__ import annotations

import contextlib
import ipaddress
import json as _json
import os
import re
import socket
import threading
import time
from urllib.parse import urlsplit

from langchain_core.tools import tool

from . import state
from .paths import logger
from .tools_common import fence
from .tools_web import _canonical_url, _decode_body, _not_public, _Pin, _safe_close

METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
MAX_BYTES = 2 * 1024 * 1024
MAX_SECONDS = 300
_HIDE = re.compile(r"authorization|cookie|token|secret|key|password", re.I)
_SHOW_HEADERS = ("content-type", "content-length", "location", "set-cookie", "www-authenticate", "retry-after", "allow", "etag", "access-control-allow-origin", "x-request-id")


_shown, _lock = {}, threading.Lock()             # 会话 → 确认卡上写的那一份（_read 的结果）


class _Bad(Exception):
    """发不了，说明直接给模型看。"""


def _place(host) -> tuple:
    """这个主机在哪：(local 本机 / inner 内网 / public 公网, 解析到的地址——给人看的, 同一批地址——照解析出来的先后，连的时候用)。"""
    if host.lower() == "localhost" or host.lower().endswith(".localhost"):
        return "local", "127.0.0.1", []
    try:
        order = list(dict.fromkeys(info[4][0].split("%")[0] for info in socket.getaddrinfo(host, None)))
        found = {ipaddress.ip_address(one) for one in order}
    except (OSError, ValueError, UnicodeError):
        raise _Bad(f"找不到主机 {host}") from None
    for ip in found:
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified or str(ip) in ("100.100.100.200", "fd00:ec2::254"):
            raise _Bad(f"{host} 是 {ip}，这种地址（云主机的元数据、组播）不发")
    shown = "、".join(sorted(map(str, found)))
    if all(ip.is_loopback for ip in found):
        # 名字解析到本机的不算「本机地址」：别人的域名也能指过来，不能记住它
        return ("local" if _is_literal(host) else "inner"), shown, order
    return ("inner" if any(_not_public(ip) for ip in found) else "public"), shown, order


def _is_literal(host) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _read(args) -> tuple:
    """参数 → (方法, 网址, 请求头, 请求体字节或 None, 在哪, 地址——给人看的, 地址——连的时候用)。卡片和真发用同一份解读。"""
    method, url, headers, data, host = _parse(args)
    return method, url, headers, data, *_place(host)


def _parse(args) -> tuple:
    """参数 → (方法, 网址, 请求头, 请求体字节或 None, 主机名)。不联网。"""
    method = str(args.get("method") or "GET").strip().upper()
    if method not in METHODS:
        raise _Bad(f"method 只能是 {'、'.join(METHODS)}")
    try:
        url = _canonical_url(str(args.get("url") or "").strip())
        parts = urlsplit(url)
        host = parts.hostname
    except Exception as e:
        raise _Bad(f"网址不对：{e}") from None
    if parts.scheme not in ("http", "https") or not host:
        raise _Bad("网址要以 http:// 或 https:// 开头")
    if parts.username or parts.password:
        raise _Bad("别把账号密码写在网址里，放到 headers 的 Authorization 里")
    headers = args.get("headers") or {}
    if not isinstance(headers, dict) or any(re.search(r"[\r\n]", f"{k}{v}") for k, v in headers.items()):
        raise _Bad('headers 要写成 {"名字": "值"}，里面不能有换行')
    headers = {str(k).strip(): str(v).strip() for k, v in headers.items()}
    body = args.get("body")
    try:
        data = None if body in (None, "") else (body if isinstance(body, str) else _json.dumps(body, ensure_ascii=False)).encode("utf-8")
    except (UnicodeEncodeError, TypeError, ValueError) as e:            # 半个表情之类写不出来的字
        raise _Bad(f"body 写不出来：{e}") from None
    if data is not None and not any(k.lower() == "content-type" for k in headers):
        text = data.decode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8" if not isinstance(body, str) or _is_json(text) else "text/plain; charset=utf-8"
    return method, url, headers, data, host


def _is_json(text) -> bool:
    try:
        return isinstance(_json.loads(text), (dict, list))
    except ValueError:
        return False


def origin(url) -> str:
    parts = urlsplit(url)
    host = f"[{parts.hostname}]" if ":" in (parts.hostname or "") else parts.hostname
    return f"{parts.scheme}://{host}:{parts.port or (443 if parts.scheme == 'https' else 80)}"


def confirmation(args) -> tuple:
    """(卡上写的, 能记住的来源；空串 = 不能记住)。"""
    from . import session
    from .secret_mask import mask
    key = id(session.current_session())
    with _lock:
        _shown.pop(key, None)
    try:
        read = method, url, headers, data, where, address, _ips = _read(args or {})
    except _Bad as e:
        return f"将发送 HTTP 请求\n\n发不了：{e}", ""
    with _lock:
        _shown[key] = read                           # 发的时候就照这一份：连的是卡上写的那几个地址
    lines = [f"将发送 HTTP 请求\n\n{method} {url}\n"]
    if where != "local":
        lines.append(f"发到{'内网' if where == 'inner' else '公网'}（{address}）\n")
    raw = "\n".join([url, *headers.values(), (data or b"").decode("utf-8", "replace")])
    if mask(raw) != raw:
        lines.append("⚠️ 注意：里面带着设置里存的密钥\n")
    if headers:
        def shown(k, v):
            size = 6 if _HIDE.search(k) and len(v) > 8 else 200
            return v if len(v) <= size else f"{v[:size]}…（一共 {len(v)} 字，没显示完）"
        lines.append("请求头：\n" + "\n".join(f"{k}: {shown(k, v)}" for k, v in headers.items()) + "\n")
    if data is not None:
        text = data.decode("utf-8", "replace")
        lines.append(f"内容（{len(data)} 字节）：\n{text[:3000]}" + ("\n……（没显示完）" if len(text) > 3000 else "") + "\n")
    lines.append("是否允许？")
    return "\n".join(lines), origin(url) if where == "local" else ""


@tool(parse_docstring=True)
def http_request(url: str, method: str = "GET", headers: dict | None = None, body: str | dict | list | None = None, timeout: int = 30, max_chars: int = 8000) -> str:
    """发一个 HTTP 请求，看状态码、响应头和内容：试自己写的接口（本机的服务要先在后台跑起来），或者调第三方 API。只是读网页用 fetch_url。不跟着跳转。

    Args:
        url: 完整网址，如 http://localhost:8000/api/users?page=1。
        method: GET / POST / PUT / PATCH / DELETE / HEAD / OPTIONS。
        headers: 请求头 {"Authorization": "Bearer …"}。
        body: 请求体。对象或数组按 JSON 发；文字原样发（表单写 "a=1&b=2" 并在 headers 里给 Content-Type）。
        timeout: 最多等几秒。
        max_chars: 响应内容最多返回多少字。
    """
    from . import session
    try:
        asked = _parse({"url": url, "method": method, "headers": headers, "body": body})
        with _lock:
            shown = _shown.pop(id(session.current_session()), None)
        # 刚弹过卡、问的是同一个请求：照卡上那一份发（地址不再解析一次）。没弹卡的这里解析，查的和连的是同一批
        read = shown if shown is not None and shown[:4] == asked[:4] else (*asked[:4], *_place(asked[4]))
        return _send(*read, max(1, min(int(timeout), MAX_SECONDS)), max(200, min(int(max_chars), 60_000)))
    except _Bad as e:
        return f"请求没发出去：{e}"
    except Exception as e:
        logger.warning("http_request 出错", exc_info=True)
        return f"请求失败：{type(e).__name__}: {e}"


class _Exchange:
    """一次收发，在自己的线程里跑：服务器一点一点地给（SSE、慢慢给的响应头）时，读会一直停在那儿，时间到了、用户点了停止得有人喊停。"""

    def __init__(self, session, method, url, pin=None, **how):
        self.resp = self.error = None
        self.chunks, self.done, self.over = [], threading.Event(), False
        self._session, self._ask, self._pin = session, (method, url, how), pin
        threading.Thread(target=self._work, daemon=True, name="http-request").start()

    def _work(self):
        method, url, how = self._ask
        try:
            with self._pin or contextlib.nullcontext():          # 钉是按线程的，要在发请求的这条线程里钉
                self.resp = resp = self._session.request(method, url, **how)
            size = 0
            while method != "HEAD" and not self.over and size <= MAX_BYTES:
                chunk = resp.raw.read1(65536, decode_content=True)          # 来多少给多少：iter_content 要攒够一块才给
                if not chunk:
                    break
                size += len(chunk)
                self.chunks.append(chunk)
        except Exception as e:                # 喊停时连接是从外面断开的，这里读出什么错都不要紧
            self.error = e
        finally:
            self.done.set()
            if self.resp is not None:
                _safe_close(self.resp)
            self._session.close()

    def stop(self):
        """喊停。**不能从外面 close**：读的那边正拿着锁等下一个字节，close 要等它放锁，等于陪它一起等到超时。
        把套接字断开，它读到头自己收拾；Windows 上断开叫不醒正在等的读，那条线程最多赖到超时才散——这边已经回去了，不陪它。"""
        self.over = True
        raw = getattr(self.resp, "raw", None)
        # 响应没写长度的（SSE），http.client 早把连接上的 sock 摘掉了，套接字只剩正文的文件对象里还有
        for find in (lambda: raw._connection.sock, lambda: raw._fp.fp.raw._sock):
            try:
                find().shutdown(socket.SHUT_RDWR)
            except (AttributeError, OSError):            # 已经收完放掉了，或者还没连上：等它自己到时间
                pass


def _proxies(url) -> dict:
    """系统代理。不用 requests 的 trust_env：那样还会去读用户的 .netrc，把里面的账号密码发出去、顶掉写好的 Authorization，卡上也看不出来。"""
    from requests.utils import get_environ_proxies
    return get_environ_proxies(url)


def _send(method, url, headers, data, where, _address, ips, timeout, max_chars) -> str:
    import requests
    session = requests.Session()
    session.trust_env = False
    # 本机和内网不走系统代理，走了连的是代理那台机器的 localhost
    proxies = _proxies(url) if where == "public" else {"http": "", "https": ""}
    verify = (os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE") or True) if where != "local" else False
    begin, cut = time.monotonic(), ""
    # 连的就是查过的那几个地址（走代理时连的是代理，钉不着，原样过去）。本机的不钉：localhost 是 ::1 还是 127.0.0.1 由系统定
    pin = _Pin(urlsplit(url).hostname or "", ips) if where != "local" and ips else None
    going = _Exchange(session, method, url, pin=pin, headers={"User-Agent": "lingxi", **headers}, data=data, timeout=(min(timeout, 15), timeout), allow_redirects=False, stream=True, verify=verify, proxies=proxies)
    try:
        while not going.done.wait(.1):
            if state.stop_flag:
                cut = "用户停止了，只收了一部分"
            elif time.monotonic() - begin > timeout:
                cut = f"{timeout} 秒到了还没说完，只收了前面的"
            if cut:
                break
    finally:
        resp, e, raw = going.resp, None if cut else going.error, b"".join(going.chunks)          # 先看清楚再断：断了那边就会报错
        going.stop()
    if resp is None:
        if cut:
            raise _Bad("已停止，还没收到回应" if state.stop_flag else f"等了 {timeout} 秒没有回应")
        if isinstance(e, requests.exceptions.Timeout):
            raise _Bad(f"等了 {timeout} 秒没有回应")
        if isinstance(e, requests.exceptions.ConnectionError):
            why = "没有程序在这个端口上听" if where == "local" and ("refused" in str(e).lower() or "10061" in str(e)) else "连不上"
            raise _Bad(f"{why}（{origin(url)}）" + ("。服务要先用 run_command 在后台跑起来" if where == "local" else f"：{str(e)[:300]}"))
        raise _Bad(str(e)[:400])
    if len(raw) > MAX_BYTES:
        cut = f"内容超过 {MAX_BYTES // 1024 ** 2} MB，只收了前面的"
    elif e is not None and "timed out" in str(e).lower():       # 连接自己的读超时先到了，和上面是一回事
        cut = f"{timeout} 秒到了还没说完，只收了前面的"
    elif e is not None:
        cut = "没收完就断了" if raw else f"没收到内容（{type(e).__name__}）"
    spent = time.monotonic() - begin
    kept = [f"{k}: {v[:300]}" for k, v in resp.headers.items() if k.lower() in _SHOW_HEADERS]
    lines = [f"{resp.status_code} {resp.reason or ''}".strip() + f"（{method} {url}，{spent * 1000:.0f} 毫秒，{len(raw)} 字节）", *kept]
    if 300 <= resp.status_code < 400 and resp.headers.get("location"):
        lines.append("这是跳转，没有跟过去；要看就再请求 Location 里的地址")
    if cut:
        lines.append(f"⚠️ {cut}")
    return "\n".join(lines) + _body(raw, resp, max_chars)


def _body(raw, resp, max_chars) -> str:
    if not raw:
        return "\n（没有内容）"
    kind = resp.headers.get("content-type", "").lower()
    if re.match(r"(image|audio|video|font)/|application/(pdf|zip|octet-stream|x-|vnd\.)", kind) and "json" not in kind and "xml" not in kind or b"\0" in raw[:4096]:
        return f"\n（二进制内容 {kind or '类型没写'}，不显示）"
    text = _decode_body(raw, resp)
    if "json" in kind or text.lstrip()[:1] in "{[":
        try:
            text = _json.dumps(_json.loads(text), ensure_ascii=False, indent=2)
        except ValueError:
            if "json" in kind:
                text = "（说是 JSON，但格式不对）\n" + text
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n……（一共 {len(text)} 字，只显示前 {max_chars}）"
    return "\n\n" + fence("http-response", text)
