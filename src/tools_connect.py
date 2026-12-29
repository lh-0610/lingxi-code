"""connect_mcp：在对话里看、加、删外部工具服务（MCP），登录要登录的。连接和登录本身在 mcp_client.py / mcp_auth.py，
这里只管把一句话变成 config.json 里的一条、先给用户看。

- **每次都弹卡，跳过权限确认的模式也问，不能记住**（KIND_CONNECT）：加一个服务等于让灵犀以后能调它的工具；本机起的服务是在
  用户电脑上跑一条命令，灵犀开着它就一直在跑。卡上写全：名字、网址或整条命令、要不要登录、只要哪些权限、要用户填什么。
- **做的就是卡上写的**：弹卡的时候算好记着（`_cards`），点了允许再算一遍，对不上（配置刚被改过）就不做。同 schedule_task。
- **密钥不经过模型**：Client ID / Secret、请求头里的密钥、环境变量里的密钥，都是点了允许以后由用户在弹出的小表单里填
  （界面装上的 `_ask`），直接写进 config.json。工具的参数里没有放它们的地方，结果里也不带。
- 只动 config.json 里 mcp_servers 的那一条。插件带来的服务不归这里管。
- **用不上的参数不悄悄扔掉**：login / remove 带了 add 才用的参数就说出来。真模型试的第一次（2026-12-28，Slack）就是
  `action="login"` 带着 `login="app"`，想改成用自己建的应用登录，被当成普通的登录又原样失败了一遍。现在这就是那个意思。
- 子 Agent、定时任务不能用（streaming._no_one_to_ask、unattended._NEVER）。
"""
from __future__ import annotations

import re
import subprocess
import threading
from typing import Literal
from urllib.parse import urlsplit

from langchain_core.tools import tool

from . import paths
from .paths import logger

_cards, _lock = {}, threading.Lock()             # 会话 → 卡上写的那份（_plan 的结果）
_ask = _open = None                              # 界面装上的：让用户填凭据的小表单、开系统浏览器。没有界面时是 None

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
_HEADER = re.compile(r"[A-Za-z0-9-]{1,60}")
_ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,79}")
_LOCAL = ("localhost", "127.0.0.1", "::1")
_ADD_ONLY = ("url", "command", "command_args", "env", "description", "key_header", "secret_env")
NOTE = "只写进 config.json，不会发给模型。"
# 可以不填的：应用是公开客户端的（Slack：应用里开了 PKCE，本机回调要开它）不带 Client Secret
_MAY_SKIP = {"client_secret": "应用是公开客户端的（在服务那边开了 PKCE）不用填。"}
_OLD_KEY = "config.json 里的 MCP 服务写在老的键名 mcp 下面。请用户把它改名成 mcp_servers 再来"


def install(ask=None, open_url=None) -> None:
    """界面起来时装上。ask(标题, 字段, 可以不填的那几项的 key) → {项: 值}，取消 / 没人能填是 None（在工作线程里叫，等到用户填完）；open_url(网址)。"""
    global _ask, _open
    _ask, _open = ask, open_url


# ── 把参数变成配置里的一条 ──

def _plain(text, what) -> str:
    """模型写的字要原样上卡：不许有换行和看不见的字符（能在卡上假造一行、把字倒着排）。"""
    text = str(text or "")
    if not text.isprintable():
        raise ValueError(f"{what} 里有换行或看不见的字符")
    return text.strip()


def _own() -> dict:
    """config.json 里自己写的那些（不含插件带的）。"""
    from . import config
    return {n: s for n, s in (config.MCP_SERVERS or {}).items() if isinstance(n, str)}


def _scopes(args) -> str:
    return " ".join(_plain(args.get("scopes"), "scopes").replace(",", " ").split())


def _entry(args) -> tuple[dict, list]:
    """(要写进配置的那一条——密钥的位置先空着, 要用户填的 [(项, 标签, 是不是密钥)])。填得不对抛 ValueError，话直接给模型看。"""
    from . import secret_mask
    url, command = _plain(args.get("url"), "url"), _plain(args.get("command"), "command")
    if bool(url) == bool(command):
        raise ValueError("url（远程服务的网址）和 command（在本机起的服务）给一个")
    login, key_header = args.get("login") or "", _plain(args.get("key_header"), "key_header")
    scopes = _scopes(args)
    secret_env = [_plain(n, "secret_env") for n in args.get("secret_env") or []]
    argv, env = list(args.get("command_args") or []), args.get("env") or {}
    if not isinstance(env, dict):
        raise ValueError("env 写成 {名字: 值}")
    need = []
    if url:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or " " in url:
            raise ValueError("url 要是 https:// 开头的完整网址")
        if parts.scheme == "http" and parts.hostname not in _LOCAL:
            raise ValueError("远程服务要用 https（本机的可以是 http）")
        if parts.username or parts.password:
            raise ValueError("网址里不要带用户名、密码：用密钥的服务写 key_header，密钥由用户填")
        if argv or env or secret_env:
            raise ValueError("command_args / env / secret_env 是本机起的服务用的；远程服务的密钥写 key_header")
        if login and key_header:
            raise ValueError("login 和 key_header 给一个")
        if scopes and not login:
            raise ValueError("scopes 是登录用的：login 写 browser 或 app")
        entry = {"transport": "sse" if parts.path.rstrip("/").endswith("/sse") else "auto", "url": url}
        if login == "browser":
            entry["oauth"] = {"scopes": scopes} if scopes else True
        elif login == "app":
            entry["oauth"] = {"client_id": "", "client_secret": "", **({"scopes": scopes} if scopes else {})}
            need += [("client_id", "Client ID", False), ("client_secret", "Client Secret", True)]
        elif login:
            raise ValueError(f"login 写错了：{login!r}")
        if key_header:
            if not _HEADER.fullmatch(key_header):
                raise ValueError("key_header 写请求头的名字，如 Authorization 或 X-Api-Key")
            entry["headers"] = {key_header: ""}
            need.append(("header", f"{key_header}（密钥）", True))
    else:
        if login or scopes or key_header:
            raise ValueError("login / scopes / key_header 是远程服务用的；本机起的服务要的密钥写 secret_env（环境变量的名字）")
        argv = [_plain(a, "command_args") for a in argv]
        plain_env = {}
        for name, value in env.items():
            name = _plain(name, "env")
            if not _ENV.fullmatch(name):
                raise ValueError(f"环境变量的名字不对：{name!r}")
            if secret_mask._looks_secret_name(name):
                raise ValueError(f"{name} 看着是密钥：名字写进 secret_env，值由用户填，不要写在 env 里")
            plain_env[name] = _plain(value, f"env 的 {name}")
        for name in secret_env:
            if not _ENV.fullmatch(name):
                raise ValueError(f"secret_env 里写环境变量的名字，不是值：{name[:20]!r}")
            if not secret_mask._looks_secret_name(name):
                raise ValueError(f"secret_env 里的名字要看得出是密钥（带 KEY / TOKEN / SECRET / PASSWORD）：{name} 不像，不是密钥就写进 env")
            if name in plain_env:
                raise ValueError(f"{name} 同时写在 env 和 secret_env 里")
        entry = {"transport": "stdio", "command": command, "args": argv}
        if plain_env or secret_env:
            entry["env"] = {**plain_env, **{n: "" for n in secret_env}}
        need += [(f"env:{n}", f"环境变量 {n}", True) for n in secret_env]
    described = " ".join(_plain(args.get("description"), "description").split())
    if described:
        entry["description"] = described[:200]
    return entry, need


def _public(entry) -> dict:
    """现有的一条里能给人看的：网址（去掉里面的密钥）、命令、环境变量和请求头只有名字、怎么登录。"""
    from . import mcp_auth, mcp_client
    entry = entry if isinstance(entry, dict) else {}
    wants = mcp_auth.settings(entry) if entry.get("url") else None
    return {"url": mcp_client.no_url_secrets(entry.get("url") or ""), "command": str(entry.get("command") or ""),
            "args": [str(a) for a in entry.get("args") or []] if isinstance(entry.get("args"), list) else [],
            "env": sorted(str(k) for k in entry.get("env") or {}) if isinstance(entry.get("env"), dict) else [],
            "headers": sorted(str(k) for k in entry.get("headers") or {}) if isinstance(entry.get("headers"), dict) else [],
            "login": ("app" if wants["client_id"] else "browser") if wants else "", "scopes": wants["scopes"] if wants else ""}


def _plan(args) -> tuple:
    """(做什么, 名字, 现在的那一条（给人看的样子）, 要写的那一条, 要用户填的)。填得不对抛 ValueError。"""
    from . import config, mcp_auth, mcp_client
    action, name = args.get("action"), _plain(args.get("name"), "name")
    own = _own()
    if action == "add":
        if not _NAME.fullmatch(name):
            raise ValueError("name 只用字母、数字、下划线、短横线，40 个字以内，如 slack")
        if name in own:
            raise ValueError(f"已经有叫 {name} 的 MCP 服务。要换掉它先 action=\"remove\"，或者换个名字")
        if name in mcp_client._from_plugins():
            raise ValueError(f"有个插件带的服务也叫 {name}，换个名字")
        if not config.MCP_ENABLED:
            raise ValueError("MCP 的总开关关着（设置 → MCP）。请用户打开以后再来")
        entry, need = _entry(args)
        return action, name, None, entry, need
    if action not in ("remove", "login"):
        raise ValueError(f"action 写错了：{action!r}")
    if name not in own:
        if name and name in mcp_client._from_plugins():
            raise ValueError(f"{name} 是插件带的服务，不归这里管：在 设置 → 插件 里关掉或删掉那个插件")
        raise ValueError(f"没有叫 {name!r} 的 MCP 服务，先用 action=\"list\" 看有哪些")
    old = own[name]
    extra = [k for k in _ADD_ONLY + (("login", "scopes") if action == "remove" else ()) if args.get(k)]
    if extra:
        raise ValueError(f"action=\"{action}\" 用不上 {'、'.join(extra)}（那是 add 用的）。要换网址或命令，先 remove 再 add")
    if action == "remove":
        return action, name, _public(old), None, []
    if not (isinstance(old, dict) and old.get("url")):
        raise ValueError(f"{name} 是在本机起的服务，没有登录这回事")
    wants, mode, scopes = mcp_auth.settings(old), args.get("login") or "", _scopes(args)
    if not mode:
        if scopes:
            raise ValueError("scopes 和 login 一起给：login 写 browser 或 app，就是把这个服务的登录方式改成它")
        if not wants:
            raise ValueError(f"{name} 没有配登录，不用登录。它要是说要登录（回 401），login 写 browser 或 app 给它配上")
        return action, name, _public(old), None, []
    if mode not in ("browser", "app"):
        raise ValueError(f"login 写错了：{mode!r}")
    # 带了 login：把这个服务的登录方式改成它（只动 oauth 这一项），再登录
    raw = old.get("oauth") if isinstance(old.get("oauth"), dict) else {}
    keep = {k: raw[k] for k in ("callback_port", "callback_host") if k in raw}
    scopes = scopes or (wants["scopes"] if wants else "")
    if mode == "app":
        oauth = {"client_id": "", "client_secret": "", **({"scopes": scopes} if scopes else {}), **keep}
        return action, name, _public(old), {"oauth": oauth}, [("client_id", "Client ID", False), ("client_secret", "Client Secret", True)]
    if wants and wants["client_id"]:
        raise ValueError(f"{name} 现在是用用户自己建的应用登录的。要改回自动登记客户端，先 remove 再 add")
    if wants and scopes == wants["scopes"]:
        return action, name, _public(old), None, []          # 本来就是这样：只登录，不改配置
    return action, name, _public(old), {"oauth": {**({"scopes": scopes} if scopes else {}), **keep} or True}, []


# ── 确认卡 ──

def _where(shown) -> list:
    if shown["url"]:
        return [f"网址：{shown['url']}"]
    lines = [f"在本机运行：{subprocess.list2cmdline([shown['command'], *shown['args']])}"]
    return lines + ([f"环境变量：{'、'.join(shown['env'])}"] if shown["env"] else [])


def _login_lines(oauth, changed=False) -> list:
    """卡上说登录的那几行。oauth：配置里的那一项（True，或者 {…}）。"""
    from . import mcp_auth
    app = isinstance(oauth, dict) and "client_id" in oauth
    scopes = oauth.get("scopes") if isinstance(oauth, dict) else ""
    lines = [("登录方式改成：" if changed else "登录：") + "在浏览器里登录" + ("，用你自己建的应用" if app else "") + "。点允许以后"
             + ("先让你填 Client ID、Client Secret，再" if app else "") + "打开浏览器",
             f"只要这些权限：{scopes}" if scopes else "要的权限：服务列出来的全部（登录页上会写）"]
    if app:
        lines.append(f"建应用时回调地址（Redirect URL）填：{mcp_auth.redirect_uri(mcp_auth.settings({'oauth': oauth}))}")
    return lines


def confirmation(args) -> tuple[str, str]:
    """(卡上写的, 弹不了的原因)。"""
    from . import session
    key = id(session.current_session())
    with _lock:
        _cards.pop(key, None)
    try:
        action, name, old, new, need = made = _plan(args)
    except ValueError as e:
        return "", f"没有做：{e}"
    if need and _ask is None:
        return "", "没有做：现在没有界面，用户没法填密钥。"
    if action == "remove":
        lines = [f"将删除 MCP 服务「{name}」\n", *_where(old)]
        if old["login"]:
            lines.append("存着的登录（令牌）也一起删掉。")
        lines.append("\n删了以后灵犀用不了它的工具，想再用要重新添加。是否允许？")
    elif action == "login":
        lines = [f"将打开浏览器，登录 MCP 服务「{name}」\n", *_where(old)]
        if new:
            lines += _login_lines(new["oauth"], changed=True)
            lines.append("会改 config.json 里这个服务的登录设置" + ("，原来的登录作废。" if old["login"] else "。"))
            if need:
                lines.append("\n⚠️ 要你填的在弹出的框里填，只写进 config.json，不发给模型")
        lines.append("\n你在浏览器里登录、点同意以后，灵犀才连得上它。最多等 5 分钟。是否允许？")
    else:
        fill = "、".join(label for _key, label, _secret in need)
        lines = [f"将添加 MCP 服务「{name}」\n"]
        if new.get("url"):
            lines.append(f"网址：{new['url']}")
            if new.get("oauth"):
                lines += _login_lines(new["oauth"])
            if new.get("headers"):
                lines.append(f"密钥：放在请求头 {next(iter(new['headers']))} 里。点允许以后让你填")
        else:
            lines.append(f"在本机运行：{subprocess.list2cmdline([new['command'], *new['args']])}")
            plain = {k: v for k, v in (new.get("env") or {}).items() if v}
            if plain:
                lines.append("环境变量：" + "　".join(f"{k}={v}" for k, v in plain.items()))
            if need:
                lines.append(f"点允许以后让你填：{fill}")
        if new.get("description"):
            lines.append(f"用途：{new['description']}")
        warn = []
        if not new.get("url"):
            warn.append("这是在你的电脑上跑一个程序，灵犀开着的时候它一直在跑。不认识这条命令就点拒绝")
        warn.append("连上以后灵犀能调用它提供的工具，每次调用前照旧先问你")
        if need:
            warn.append("要你填的在弹出的框里填，只写进 config.json，不发给模型")
        lines.append("\n" + "\n".join(f"⚠️ {w}" for w in warn))
        lines.append("\n会写进 config.json 的 mcp_servers。以后不要了，跟灵犀说一声就能删。是否允许？")
    with _lock:
        _cards[key] = made
    return "\n".join(lines), ""


# ── 做 ──

def _fill(entry, need, values) -> None:
    """把用户填的放进那一条里。"""
    for key, _label, _secret in need:
        value = str(values[key]).strip()
        if key in ("client_id", "client_secret"):
            entry["oauth"][key] = value
        elif key == "header":
            name = next(iter(entry["headers"]))
            # 用户多半只贴密钥本身：Authorization 这个头要的是「Bearer 密钥」
            entry["headers"][name] = f"Bearer {value}" if name.lower() == "authorization" and " " not in value else value
        else:
            entry["env"][key.removeprefix("env:")] = value


def _typed(name, entry, need) -> bool:
    """让用户在弹出的框里把要填的填上，放进那一条。取消了、没有人能填是 False。"""
    from .control import form_view
    fields = [(form_view.secret if secret else form_view.text)(f"f{i}", label) for i, (_key, label, secret) in enumerate(need)]
    fields[-1]["note"] = NOTE
    optional = set()
    for i, (key, _label, _secret) in enumerate(need):
        if key in _MAY_SKIP:
            optional.add(f"f{i}")
            fields[i]["note"] = (_MAY_SKIP[key] + fields[i].get("note", "")).strip()
    values = _ask(f"填「{name}」的凭据", fields, optional) if _ask is not None else None
    if not values:
        return False
    _fill(entry, need, {key: values[f"f{i}"] for i, (key, _label, _secret) in enumerate(need)})
    return True


def _set_login(name, oauth) -> None:
    """在磁盘上最新的那份 config.json 上，只换这个服务的登录设置（oauth），它别的项原样。"""
    from .control import settings_form

    def change(data):
        servers = data.get("mcp_servers")
        if not isinstance(servers, dict) and isinstance(data.get("mcp"), dict) and data["mcp"]:
            raise ValueError(_OLD_KEY)
        if not isinstance(servers, dict) or not isinstance(servers.get(name), dict):
            raise ValueError(f"config.json 里已经没有 {name} 了")
        servers[name]["oauth"] = oauth
    settings_form.update(paths.CONFIG_PATH, change)


def _write(name, entry) -> None:
    """在磁盘上最新的那份 config.json 上改这一条（entry 是 None 就是删）。写不了抛 ValueError / OSError。"""
    from .control import settings_form

    def change(data):
        servers = data.get("mcp_servers")
        if not isinstance(servers, dict):
            if isinstance(data.get("mcp"), dict) and data["mcp"]:
                raise ValueError(_OLD_KEY)
            servers = data["mcp_servers"] = {}
        if entry is None:
            if name not in servers:
                raise ValueError(f"config.json 里已经没有 {name} 了")
            del servers[name]
        elif name in servers:
            raise ValueError(f"config.json 里已经有 {name} 了（刚被加上的？）")
        else:
            servers[name] = entry
    settings_form.update(paths.CONFIG_PATH, change)


def _apply() -> None:
    """让刚写的配置生效，等 MCP 重连完。"""
    from . import config_apply
    config_apply.reload_and_apply()
    config_apply.wait_mcp()


def _state(name) -> str:
    from . import mcp_client
    problem = mcp_client._server_errors.get(name)
    if problem:
        return f"已经写进配置，但是没连上：{problem}\n配置留着。是填错了的话 action=\"remove\" 删掉再加一次。"
    if name not in mcp_client._sessions:
        return "已经写进配置，还在连接（本机起的服务第一次要下载，会慢一些）。过一会儿用 action=\"list\" 看状态。"
    return f"加好了：「{name}」已经连上，{len(mcp_client._server_tools.get(name) or [])} 个工具。用 describe_mcp_tools(\"{name}\") 看有哪些。"


def _login(name, again=False) -> str:
    """登录，把结果说给模型。again：没成的时候说不说怎么再试（刚加上的要说）。"""
    from . import config_apply, mcp_client
    kind, said = mcp_client.login_result(name, _open, config_apply.restart_mcp)
    if kind == "own_app":
        return said + ("\n接下来：告诉用户要先在这个服务那边建一个应用（怎么建不清楚就先查），回调地址照上面的填。用户说建好了，再用 "
                       f"action=\"login\"、name=\"{name}\"、login=\"app\"：Client ID 和 Client Secret 由用户在弹出的框里填。"
                       "不要向用户要这两样；也不要照原样再登录一次，结果一样。")
    if kind == "refused" and (hint := mcp_client.refused_hint(name)):
        return said + (f"\n接下来：把服务的原话和这几样告诉用户——{hint}用户说核对好了，再用 action=\"login\"、name=\"{name}\"、login=\"app\"："
                       "会重新弹框让用户填。不要向用户要 Client ID / Client Secret；也不要照原样再登录一次，结果一样。")
    if again and kind != "connected":
        return said + f"\n用户可以在对话里打 /mcp login {name} 再试，或者让你 action=\"login\"。"
    return said


@tool(parse_docstring=True)
def connect_mcp(action: Literal["list", "add", "remove", "login"], name: str = "", url: str = "", command: str = "", command_args: list[str] | None = None,
                env: dict[str, str] | None = None, description: str = "", login: Literal["", "browser", "app"] = "", scopes: str = "",
                key_header: str = "", secret_env: list[str] | None = None) -> str:
    """看、加、删外部工具服务（MCP），登录要登录的。用户要连上 Slack / Notion / 某个 MCP 服务时用它，别去改 config.json。每次都先问用户。密钥不向用户要、不写进参数：由用户在弹出的框里自己填。

    Args:
        action: list 看有哪些、各是什么状态；add 加；remove 删；login 让用户登录一个已经加了的服务（带上 login 就是先把它的登录方式改成那个）。
        name: 名字，字母、数字、短横线，如 slack。
        url: 远程服务的网址。和 command 给一个。
        command: 在本机起的服务要运行的程序，如 npx。
        command_args: command 的参数，一项一个。
        env: 本机服务的环境变量，不是密钥的那些。
        description: 一句话说它什么时候用。
        login: 远程服务要在浏览器里登录时写。browser：服务能自动登记客户端的，拿不准先试它，不行结果里会说；app：要用户先在服务那边建一个应用的（Slack 官方的 mcp.slack.com 就是），Client ID / Secret 由用户填。
        scopes: 登录时只要哪些权限，空格隔开；不写是全部。
        key_header: 远程服务用密钥时写：放密钥的请求头，如 Authorization、X-Api-Key。
        secret_env: 本机服务要的密钥，只写环境变量的名字，如 ["BRAVE_API_KEY"]。
    """
    from . import mcp_auth, mcp_client, session
    given = {"action": action, "name": name, "url": url, "command": command, "command_args": command_args, "env": env, "description": description,
             "login": login, "scopes": scopes, "key_header": key_header, "secret_env": secret_env}
    try:
        if action == "list":
            return mcp_client.overview()
        with _lock:
            shown = _cards.pop(id(session.current_session()), None)
        made = _plan(given)
        if shown != made:
            return "没有做：和确认卡上写的不一样了（配置刚被改过？）。先用 action=\"list\" 看现在的样子，再来一次"
        _action, name, old, new, need = made
        if action == "remove":
            _write(name, None)
            mcp_auth.forget(name)
            _apply()
            return f"删掉了：{name}"
        if need and not _typed(name, new, need):
            return "没有做：用户没有填（取消了）。不要向用户要密钥，也不要自己去改 config.json；等用户准备好了再来一次。"
        if action == "login":
            if new is not None:                          # 登录方式改了：原来存着的令牌是给原来那个客户端的，不留
                _set_login(name, new["oauth"])
                mcp_auth.forget(name)
                _apply()
            return _login(name)
        _write(name, new)
        _apply()
        if new.get("oauth"):
            return "已经写进配置。" + _login(name, again=True)
        return _state(name)
    except ValueError as e:
        return f"没有做：{e}"
    except OSError as e:
        logger.warning("MCP 服务没写进配置", exc_info=True)
        return f"没有做：config.json 写不进去（{e.strerror or e}）"
