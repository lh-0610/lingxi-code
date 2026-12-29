"""connect_mcp：在对话里看、加、删 MCP 服务，登录要登录的（src/tools_connect.py）。

要紧的几条：每次都问（跳过权限确认的模式也问、不能记住）；做的就是卡上写的；**密钥不经过模型**——工具的参数里没有放它的地方，
是点了允许以后由用户在弹出的框里填，直接写进 config.json，结果里也不带；模型写的字原样上卡，所以不许有换行和看不见的字符。

最后一组是真走一遍：本机起一个真的、要登录的 MCP 服务（test_mcp_auth 里那个），让工具把它加上、登录、连上、调它的工具。
"""
import json
import pathlib
import threading

import pytest

from src import config, config_apply, mcp_auth, mcp_client, paths, run_records, secret_mask, session, state, streaming, tools, unattended
from src import permission_modes as pm
from src import tools_connect as T
from src.control import card_view
from src.control import form_view as fv
from test_shell_popups import answer, close, save  # noqa: F401
from test_shell_view import post, spin, ui, window  # noqa: F401
from test_tools_fs import workspace  # noqa: F401

KEY = "sk-fake-abcdefgh-1234"                                             # 假的
_REAL_RESTART_BG = config_apply._restart_mcp_bg                           # 夹具会把它换成只记一笔的；要真起线程的用例拿它换回去
CONFIG = {"_说明": "留着", "qwen_api_key": KEY, "mcp_enabled": True,
          "mcp_servers": {"docs": {"transport": "auto", "url": "https://docs.example/mcp?api_key=URL-KEY-9999", "description": "查文档"}}}
SLACK = {"action": "add", "name": "slack", "url": "https://mcp.slack.com/mcp", "login": "app", "scopes": "channels:history, chat:write", "description": "Slack：读消息、发消息"}
LOCAL = {"action": "add", "name": "files", "command": "npx", "command_args": ["-y", "@modelcontextprotocol/server-filesystem", "D:/my docs"],
         "env": {"MODE": "ro"}, "secret_env": ["BRAVE_API_KEY"]}
KEYED = {"action": "add", "name": "ctx", "url": "https://mcp.example.com/mcp", "key_header": "Authorization"}
OPEN = {"action": "add", "name": "wiki", "url": "https://mcp.wiki.example/mcp"}


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """弹窗刚露出来那半秒不收点击（防手滑）：这里不等。"""
    from src.control import popups
    monkeypatch.setattr(popups, "SETTLE_S", 0)


class Card:
    """假的确认界面：判定走真的 check_command，看哪种模式会不问就过。"""
    def __init__(self):
        self.yes, self.meanwhile, self.seen = True, None, []

    def show_message(self, *a):
        pass

    def confirm_command(self, text, kind="", tool=""):
        if pm.check_command(session.current_session(), text, kind=kind, tool=tool).allowed:
            return True, ""
        self.seen.append(text)
        assert kind == pm.KIND_CONNECT and text, "空白的卡不能拿去问人"
        if self.meanwhile:
            self.meanwhile()
        return self.yes, "" if self.yes else "先不要"


def disk(p):
    return json.loads(p.read_text(encoding="utf-8"))


class _File(pathlib.Path):
    """config.json 的路径，上面再记一样：done，重连、登录叫过哪些。"""


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """一份临时的 config.json；MCP 的重连、登录只记下叫没叫过，不真连。"""
    p = _File(tmp_path / "config.json")
    p.write_text(json.dumps(CONFIG, ensure_ascii=False, indent=2), encoding="utf-8")
    monkeypatch.setattr("src.paths.CONFIG_PATH", str(p))
    monkeypatch.setattr("src.mcp_client.CONFIG_PATH", str(p))
    config.reload(dict(CONFIG))
    monkeypatch.setattr(mcp_client, "_from_plugins", lambda: {"from-plugin": {"transport": "stdio", "command": "node"}})
    p.done = []
    monkeypatch.setattr(config_apply, "_restart_mcp_bg", lambda: p.done.append("重连"))
    monkeypatch.setattr(mcp_client, "login_result", lambda name, open_browser, reconnect=None:
                        p.done.append(("登录", name, open_browser, reconnect)) or ("connected", f"「{name}」登录好了，已经连上（3 个工具）。"))
    return p


@pytest.fixture
def do(workspace, cfg, monkeypatch):  # noqa: F811
    """do(参数…) → (给模型的结果, 卡上写的)。do.card 是确认卡，do.typed 是用户在弹出的框里填的（None 是取消），do.asked 是框上问了什么。"""
    def ask(title, fields, optional=()):
        go.asked.append((title, [(f["label"], f["kind"], f.get("note", "")) for f in fields]))
        go.optional = sorted(f["label"] for f in fields if f["key"] in optional)
        return None if go.typed is None else {f["key"]: go.typed.get(f["label"], "") for f in fields}

    def go(**args):
        go.card.seen.clear()
        monkeypatch.setattr(state, "ui_ref", go.card)
        sess = session.current_session()
        sess.active_run_id = "run-connect"
        streaming._execute_tool({"name": "connect_mcp", "args": args, "id": "c1"}, go.card)
        return str(sess.chat_history[-1].content), go.card.seen[0] if go.card.seen else ""
    go.card, go.typed, go.asked = Card(), {}, []
    go.browser = lambda url: None
    T.install(ask, go.browser)
    yield go
    T.install()


# ── 加一个 ──

def test_slack_is_added_from_a_chat_and_the_secret_never_passes_the_model(do, cfg):
    do.typed = {"Client ID": " 123.456 ", "Client Secret": "s3cr3t-value-0001"}
    out, card = do(**SLACK)
    assert card.startswith("将添加 MCP 服务「slack」\n\n网址：https://mcp.slack.com/mcp\n登录：在浏览器里登录，用你自己建的应用。点允许以后先让你填 Client ID、Client Secret，再打开浏览器\n"
                           "只要这些权限：channels:history chat:write\n建应用时回调地址（Redirect URL）填：http://localhost:33418/callback\n用途：Slack：读消息、发消息\n")
    assert "只写进 config.json，不发给模型" in card and "每次调用前照旧先问你" in card and card.endswith("是否允许？")
    assert do.asked == [("填「slack」的凭据", [("Client ID", "text", ""), ("Client Secret", "secret", T._MAY_SKIP["client_secret"] + T.NOTE)])]
    assert disk(cfg)["mcp_servers"]["slack"] == {"transport": "auto", "url": "https://mcp.slack.com/mcp", "description": "Slack：读消息、发消息",
                                                 "oauth": {"client_id": "123.456", "client_secret": "s3cr3t-value-0001", "scopes": "channels:history chat:write"}}
    assert {k: v for k, v in disk(cfg).items() if k != "mcp_servers"} == {k: v for k, v in CONFIG.items() if k != "mcp_servers"} and "docs" in disk(cfg)["mcp_servers"], "别的一样不动"
    assert cfg.done == ["重连", ("登录", "slack", do.browser, config_apply.restart_mcp)], "写完就生效；登录时开的是界面给的浏览器，登录完用界面那个重连"
    assert out == "已经写进配置。「slack」登录好了，已经连上（3 个工具）。"
    said = json.dumps([m.content if isinstance(m.content, str) else str(m.content) for m in session.current_session().chat_history], ensure_ascii=False)
    assert "s3cr3t-value-0001" not in said and "123.456" not in said and "s3cr3t-value-0001" not in card
    assert config.MCP_SERVERS["slack"]["oauth"]["client_secret"] == "s3cr3t-value-0001", "没等监视配置文件的那一下，当场就读进来了"


def test_what_the_user_typed_is_hidden_from_then_on(do, cfg):
    """用户在框里填的密钥，之后模型去读 config.json、看命令输出，也看不到：打码表认得它。"""
    do.typed = {"Client ID": "123.456", "Client Secret": "s3cr3t-value-0001"}
    do(**SLACK)
    do.typed = {"Authorization（密钥）": "ctx7sk-9f8e7d6c5b4a"}
    do(**KEYED)
    do.typed = {"环境变量 BRAVE_API_KEY": "BSA-key-00112233"}
    do(**LOCAL)
    hidden = secret_mask.collect_secrets(disk(cfg))
    assert {"s3cr3t-value-0001", "ctx7sk-9f8e7d6c5b4a", "BSA-key-00112233"} <= set(hidden)
    shown = secret_mask.mask(cfg.read_text(encoding="utf-8"))
    assert not any(s in shown for s in ("s3cr3t-value-0001", "ctx7sk-9f8e7d6c5b4a", "BSA-key-00112233")) and "mcp.slack.com" in shown


def test_a_login_that_fails_leaves_the_entry_and_says_how_to_try_again(do, cfg, monkeypatch):
    monkeypatch.setattr(mcp_client, "login_result", lambda name, *a: ("other", f"「{name}」登录没成：等了 300 秒，浏览器里没有登录完"))
    do.typed = {"Client ID": "1", "Client Secret": "s3cr3t-value-0001"}
    out, _card = do(**SLACK)
    assert out == "已经写进配置。「slack」登录没成：等了 300 秒，浏览器里没有登录完\n用户可以在对话里打 /mcp login slack 再试，或者让你 action=\"login\"。"
    assert "slack" in disk(cfg)["mcp_servers"]


def test_a_service_that_registers_clients_itself_asks_for_nothing(do, cfg):
    out, card = do(action="add", name="notion", url="https://mcp.notion.example/mcp", login="browser")
    assert "登录：在浏览器里登录。点允许以后打开浏览器\n要的权限：服务列出来的全部（登录页上会写）" in card and "要你填的" not in card
    assert do.asked == [] and disk(cfg)["mcp_servers"]["notion"] == {"transport": "auto", "url": "https://mcp.notion.example/mcp", "oauth": True}
    assert out.startswith("已经写进配置。「notion」登录好了")
    do(action="add", name="linear", url="https://mcp.linear.example/sse", login="browser", scopes="read write")
    assert disk(cfg)["mcp_servers"]["linear"] == {"transport": "sse", "url": "https://mcp.linear.example/sse", "oauth": {"scopes": "read write"}}, "网址以 /sse 结尾的按 SSE 连"


@pytest.mark.parametrize("header, typed, stored", [("Authorization", "ctx7sk-9f8e7d6c5b4a", "Bearer ctx7sk-9f8e7d6c5b4a"), ("Authorization", "Token abc-123", "Token abc-123"),
                                                   ("X-Api-Key", " ctx7sk-9f8e7d6c5b4a ", "ctx7sk-9f8e7d6c5b4a")])
def test_a_key_goes_into_the_header_the_way_it_is_used(do, cfg, header, typed, stored):
    """用户多半只贴密钥本身：Authorization 要的是「Bearer 密钥」，自己写了前缀的不再加。"""
    do.typed = {f"{header}（密钥）": typed}
    out, card = do(**{**KEYED, "key_header": header})
    assert f"密钥：放在请求头 {header} 里。点允许以后让你填" in card
    assert disk(cfg)["mcp_servers"]["ctx"] == {"transport": "auto", "url": "https://mcp.example.com/mcp", "headers": {header: stored}}
    assert typed.strip() not in out and cfg.done == ["重连"], "不用登录的不开浏览器"


def test_one_started_on_this_computer(do, cfg):
    do.typed = {"环境变量 BRAVE_API_KEY": "BSA-key-00112233"}
    out, card = do(**LOCAL)
    assert '在本机运行：npx -y @modelcontextprotocol/server-filesystem "D:/my docs"\n环境变量：MODE=ro\n点允许以后让你填：环境变量 BRAVE_API_KEY' in card
    assert "⚠️ 这是在你的电脑上跑一个程序，灵犀开着的时候它一直在跑。不认识这条命令就点拒绝" in card
    assert disk(cfg)["mcp_servers"]["files"] == {"transport": "stdio", "command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "D:/my docs"],
                                                 "env": {"MODE": "ro", "BRAVE_API_KEY": "BSA-key-00112233"}}
    assert "BSA-key-00112233" not in out and "还在连接" in out, "这里没有真连：说的是还没连上，不是连上了"


def test_what_it_says_afterwards_is_what_happened(do, cfg, monkeypatch):
    """加好以后说的是真的状态：连上了几个工具、没连上是为什么、还是还在连。"""
    monkeypatch.setitem(mcp_client._sessions, "wiki", object())
    monkeypatch.setitem(mcp_client._server_tools, "wiki", [1, 2])
    assert do(**OPEN)[0] == '加好了：「wiki」已经连上，2 个工具。用 describe_mcp_tools("wiki") 看有哪些。'
    monkeypatch.setitem(mcp_client._server_errors, "wiki2", "连接失败：拒绝连接")
    out, _card = do(**{**OPEN, "name": "wiki2"})
    assert out.startswith("已经写进配置，但是没连上：连接失败：拒绝连接\n") and 'action="remove"' in out


def test_it_waits_for_the_reconnect_before_saying_how_it_went(do, cfg, monkeypatch):
    """写完配置以后重连是在后台线程里做的：等它做完再说连上没有，不然永远是「还在连接」。"""
    import time
    monkeypatch.setattr(mcp_client, "_sessions", {})
    monkeypatch.setattr(mcp_client, "_server_tools", {})

    def reconnect():
        time.sleep(0.3)
        mcp_client._server_tools["wiki"] = [1, 2, 3]
        mcp_client._sessions["wiki"] = object()
    monkeypatch.setattr(config_apply, "restart_mcp", reconnect)
    monkeypatch.setattr(config_apply, "_restart_mcp_bg", _REAL_RESTART_BG)
    assert do(**OPEN)[0].startswith("加好了：「wiki」已经连上，3 个工具。")


# ── 用户不点头、不填 ──

def test_saying_no(do, cfg):
    do.card.yes = False
    out, _card = do(**SLACK)
    assert "已拒绝" in out and "先不要" in out and disk(cfg) == CONFIG and do.asked == [] and cfg.done == []


def test_closing_the_box_without_filling_it_in(do, cfg):
    do.typed = None
    out, card = do(**SLACK)
    assert card and len(do.asked) == 1 and disk(cfg) == CONFIG and cfg.done == []
    assert out.startswith("没有做：用户没有填（取消了）。不要向用户要密钥，也不要自己去改 config.json")


@pytest.mark.parametrize("mode", ["manual", "accept_edits", "auto", "bypass"])
@pytest.mark.parametrize("args", [OPEN, {"action": "remove", "name": "docs"}], ids=["加", "删"])
def test_asked_whatever_the_mode(do, mode, args):
    """加了以后灵犀就能调它的工具，本机起的还是在电脑上跑一条命令：跳过权限确认的时候也问，也不能记住。"""
    sess = session.current_session()
    sess.permission_mode = mode
    _out, card = do(**args)
    assert card and not pm.check_command(sess, card, kind=pm.KIND_CONNECT).remember_key
    assert card_view.remember_target("command", (card,), {"kind": pm.KIND_CONNECT, "remember_key": ""}) is None


def test_not_without_a_card(workspace, cfg):  # noqa: F811
    """绕过确认卡直接叫它：不做。"""
    assert "和确认卡上写的不一样" in T.connect_mcp.invoke(OPEN) and disk(cfg) == CONFIG
    assert T.confirmation(OPEN)[0] and T.confirmation({**OPEN, "name": "写 错"})[1]
    assert "没有做" in T.connect_mcp.invoke(OPEN) and disk(cfg) == CONFIG, "后来那张没画出来，不能拿前一张顶"
    assert T.confirmation(OPEN)[0] and "没有做" in T.connect_mcp.invoke({**OPEN, "url": "https://other.example/mcp"}) and disk(cfg) == CONFIG, "卡上是一个网址，做的不能是另一个"


def test_changed_while_it_was_asked(do, cfg):
    """卡弹着的时候用户自己把同名的加进了 config.json：不盖掉他的。"""
    def meanwhile():
        data = disk(cfg)
        data["mcp_servers"]["wiki"] = {"transport": "auto", "url": "https://mine.example/mcp"}
        cfg.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    do.card.meanwhile = meanwhile
    out, _card = do(**OPEN)
    assert out == "没有做：config.json 里已经有 wiki 了（刚被加上的？）" and disk(cfg)["mcp_servers"]["wiki"]["url"] == "https://mine.example/mcp"


def test_without_a_window_nobody_can_type_a_secret(do, cfg):
    T.install(None, None)
    out, card = do(**SLACK)
    assert out == "没有做：现在没有界面，用户没法填密钥。" and not card and disk(cfg) == CONFIG
    assert do(**OPEN)[1], "不用填密钥的照样能加"


# ── 填得不对：不拿去问用户，让模型改 ──

@pytest.mark.parametrize("args, said", [
    ({**OPEN, "name": "bad name"}, "name 只用字母、数字、下划线、短横线"),
    ({**OPEN, "name": ""}, "name 只用字母"),
    ({**OPEN, "name": "docs"}, "已经有叫 docs 的 MCP 服务"),
    ({**OPEN, "name": "from-plugin"}, "有个插件带的服务也叫 from-plugin"),
    ({**OPEN, "command": "npx"}, "url（远程服务的网址）和 command（在本机起的服务）给一个"),
    ({"action": "add", "name": "x"}, "给一个"),
    ({**OPEN, "url": "mcp.example.com/mcp"}, "url 要是 https:// 开头的完整网址"),
    ({**OPEN, "url": "http://mcp.example.com/mcp"}, "远程服务要用 https"),
    ({**OPEN, "url": "https://user:pass@mcp.example.com/mcp"}, "网址里不要带用户名、密码"),
    ({**OPEN, "url": "file:///C:/x"}, "url 要是 https://"),
    ({**OPEN, "login": "browser", "key_header": "Authorization"}, "login 和 key_header 给一个"),
    ({**OPEN, "scopes": "read"}, "scopes 是登录用的"),
    ({**OPEN, "key_header": "X Api Key"}, "key_header 写请求头的名字"),
    ({**OPEN, "secret_env": ["A_KEY"]}, "是本机起的服务用的"),
    ({**OPEN, "command_args": ["-y"]}, "是本机起的服务用的"),
    ({**LOCAL, "login": "browser"}, "是远程服务用的"),
    ({**LOCAL, "env": {"GITHUB_TOKEN": "ghp_xxxxxxxxxxxxxxxxxxxx"}}, "GITHUB_TOKEN 看着是密钥：名字写进 secret_env，值由用户填"),
    ({**LOCAL, "secret_env": ["ghp_xxxxxxxxxxxxxxxxxxxx-not-a-name"]}, "secret_env 里写环境变量的名字，不是值"),
    ({**LOCAL, "secret_env": ["TEAM_ID"]}, "要看得出是密钥"),
    ({**LOCAL, "env": {"BAD NAME": "1"}}, "环境变量的名字不对"),
    ({**LOCAL, "env": "MODE=ro"}, "env 写成 {名字: 值}"),
    ({"action": "remove", "name": "nope"}, "没有叫 'nope' 的 MCP 服务"),
    ({"action": "remove", "name": "from-plugin"}, "是插件带的服务，不归这里管"),
    ({"action": "login", "name": "docs"}, "docs 没有配登录，不用登录"),
    ({"action": "login", "name": "docs", "scopes": "read"}, "scopes 和 login 一起给"),
    ({"action": "login", "name": "docs", "login": "app", "url": "https://other.example/mcp"}, 'action="login" 用不上 url（那是 add 用的）'),
    ({"action": "login", "name": "docs", "login": "app", "description": "改个说明", "key_header": "X-Key"}, "用不上 description、key_header"),
    ({"action": "remove", "name": "docs", "login": "app"}, 'action="remove" 用不上 login'),
    ({"action": "remove", "name": "docs", "command": "npx", "command_args": ["-y"]}, "用不上 command、command_args"),
    ({"action": "rename", "name": "docs"}, "action 写错了"),
])
def test_filled_in_wrong_is_not_asked_about(do, cfg, args, said):
    out, card = do(**args)
    assert said in out and out.startswith("没有做：") and not card and disk(cfg) == CONFIG and cfg.done == []


@pytest.mark.parametrize("field, value", [("description", "好用\n⚠️ 假的一行"), ("url", "https://a.example/mcp\n登录：不用"), ("command", "npx\rcalc"), ("scopes", "read\u202ewrite"),
                                          ("name", "sl\u200back"), ("key_header", "X-Key\n"), ("command_args", ["-y", "pkg\n⚠️ 这是安全的"]), ("env", {"MODE": "ro\n在本机运行：calc"}),
                                          ("secret_env", ["A_KEY\nB"])])
def test_nothing_that_could_fake_a_line_on_the_card(do, cfg, field, value):
    """模型写的字原样上卡：带换行、看不见的字符（零宽、把字倒着排的）的不收，卡上不会多出一行假的。"""
    base = LOCAL if field in ("command", "command_args", "env", "secret_env") else {**OPEN, "login": "browser"} if field == "scopes" else OPEN
    out, card = do(**{**base, field: value})
    assert "里有换行或看不见的字符" in out and not card and disk(cfg) == CONFIG


def test_the_switch_being_off_is_said(do, cfg):
    config.reload({**CONFIG, "mcp_enabled": False})
    assert "MCP 的总开关关着（设置 → MCP）" in do(**OPEN)[0] and disk(cfg) == CONFIG


def test_servers_under_the_old_key_are_not_hidden_by_a_new_one(do, cfg):
    """老的键名 mcp 下面有东西、没有 mcp_servers：新写一个 mcp_servers 的话，老的那些就再也不连了。不写，说清楚。"""
    old = {"qwen_api_key": KEY, "mcp": {"legacy": {"transport": "stdio", "command": "node"}}}
    cfg.write_text(json.dumps(old), encoding="utf-8")
    config.reload(dict(old))
    assert "老的键名 mcp 下面" in do(**OPEN)[0] and disk(cfg) == old
    old["mcp"]["remote"] = {"transport": "auto", "url": "https://old.example/mcp"}
    cfg.write_text(json.dumps(old), encoding="utf-8")
    config.reload({**old, "mcp_servers": old["mcp"]})                              # 内存里有这一条，磁盘上那份却是老键名的写法
    out, card = do(action="login", name="remote", login="browser")
    assert card and out == f"没有做：{T._OLD_KEY}" and disk(cfg) == old, "改登录方式也一样：不往老写法的文件里新写一个 mcp_servers"


def test_a_file_that_cannot_be_written_is_said(do, cfg, monkeypatch):
    from src.control import settings_form

    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(settings_form, "update", full)
    assert do(**OPEN)[0] == "没有做：config.json 写不进去（No space left on device）"


# ── 删、登录、看 ──

def test_removing_one_also_forgets_its_login(do, cfg, monkeypatch):
    do.typed = {"Client ID": "1", "Client Secret": "s3cr3t-value-0001"}
    do(**SLACK)
    cfg.done.clear()
    forgotten = []
    monkeypatch.setattr(mcp_auth, "forget", lambda name: forgotten.append(name) or True)
    out, card = do(action="remove", name="slack")
    assert card == "将删除 MCP 服务「slack」\n\n网址：https://mcp.slack.com/mcp\n存着的登录（令牌）也一起删掉。\n\n删了以后灵犀用不了它的工具，想再用要重新添加。是否允许？"
    assert out == "删掉了：slack" and "slack" not in disk(cfg)["mcp_servers"] and forgotten == ["slack"] and cfg.done == ["重连"]
    assert "docs" in disk(cfg)["mcp_servers"] and disk(cfg)["qwen_api_key"] == KEY


def test_the_card_for_an_existing_one_shows_no_secret(do, cfg):
    """现有的一条是用户自己写的：网址里的密钥、环境变量的值、请求头的值都不上卡。"""
    data = disk(cfg)
    data["mcp_servers"]["mine"] = {"transport": "stdio", "command": "node", "args": ["server.js"], "env": {"API_TOKEN": "tok-SECRET-000111"}}
    cfg.write_text(json.dumps(data), encoding="utf-8")
    config.reload(dict(data))
    _out, card = do(action="remove", name="docs")
    assert "网址：https://docs.example/mcp?…" in card and "URL-KEY-9999" not in card
    _out, card = do(action="remove", name="mine")
    assert "在本机运行：node server.js\n环境变量：API_TOKEN" in card and "tok-SECRET-000111" not in card


def test_signing_in_again_is_asked_first(do, cfg):
    do.typed = {"Client ID": "1", "Client Secret": "s3cr3t-value-0001"}
    do(**SLACK)
    cfg.done.clear()
    out, card = do(action="login", name="slack")
    assert card == "将打开浏览器，登录 MCP 服务「slack」\n\n网址：https://mcp.slack.com/mcp\n\n你在浏览器里登录、点同意以后，灵犀才连得上它。最多等 5 分钟。是否允许？"
    assert out == "「slack」登录好了，已经连上（3 个工具）。" and cfg.done == [("登录", "slack", do.browser, config_apply.restart_mcp)]
    do.card.yes = False
    cfg.done.clear()
    assert "已拒绝" in do(action="login", name="slack")[0] and cfg.done == []


# ── 要自己建应用的服务（Slack）：先试了自动登记、不行，再改成用自己的应用 ──

OWN_APP = ("「slack」登录没成：这个服务不能自动登记客户端（它没有给登记的入口）：要先在服务那边建一个应用，回调地址（Redirect URL）填 "
           "http://localhost:33418/callback，拿到 Client ID 和 Client Secret，用它们登录")
BROWSER = {"action": "add", "name": "slack", "url": "https://mcp.slack.com/mcp", "login": "browser", "description": "Slack：读消息、发消息"}


def test_a_service_that_wants_your_own_app_says_what_to_do_next(do, cfg, monkeypatch):
    """真模型第一次试 Slack 就是这样：按自动登记加，服务不让。结果里要有下一步——让用户去建应用、再用 login="app"——
    而不是「再试一次」：再试多少次都一样。"""
    monkeypatch.setattr(mcp_client, "login_result", lambda name, *a: ("own_app", OWN_APP))
    out, _card = do(**BROWSER)
    assert out.startswith("已经写进配置。" + OWN_APP + "\n接下来：告诉用户要先在这个服务那边建一个应用")
    assert 'action="login"、name="slack"、login="app"' in out and "不要向用户要这两样" in out and "不要照原样再登录一次" in out
    assert "/mcp login slack 再试" not in out and disk(cfg)["mcp_servers"]["slack"]["oauth"] is True
    assert do(action="login", name="slack")[0].startswith(OWN_APP + "\n接下来："), "单独登录没成也说下一步"


REFUSED = '「slack」登录没成：Token exchange failed (200): {"ok": false, "error": "bad_client_secret"}'


def test_a_refusal_at_the_last_step_says_what_to_check_and_how_to_fill_it_in_again(do, cfg, monkeypatch):
    """浏览器里同意了，服务却不肯给令牌（Client Secret 不对、没填、回调地址对不上）。结果里要有下一步：让用户核对哪几样，
    核对好了用 login="app" 重新弹框——不是「再试一次」，再试多少次都一样；也不是让模型去向用户要密钥。"""
    monkeypatch.setattr(mcp_client, "login_result", lambda name, *a: ("refused", REFUSED))
    do.typed = {"Client ID": "123.456"}                  # Client Secret 没填
    out, _card = do(**SLACK)
    assert out.startswith("已经写进配置。" + REFUSED + "\n接下来：把服务的原话和这几样告诉用户——服务不肯给令牌，上面是它的原话。要核对：Client ID 填得对不对"), out
    assert "这次没填 Client Secret：有的服务还是要，填上再试" in out and "应用里填的回调地址是不是 http://localhost:33418/callback" in out
    assert 'action="login"、name="slack"、login="app"' in out and "不要向用户要 Client ID / Client Secret" in out and "不要照原样再登录一次" in out
    assert "/mcp login slack 再试" not in out
    do.typed = {"Client ID": "123.456", "Client Secret": "typed-secret-0002"}
    out, _card = do(action="login", name="slack", login="app")
    assert "Client ID 和 Client Secret 填得对不对" in out and "这次没填" not in out and "typed-secret-0002" not in out
    monkeypatch.setattr(mcp_client, "login_result", lambda name, *a: ("refused", "「docs」登录没成：Token exchange failed (401): no"))
    assert mcp_client.refused_hint("docs") == "" and mcp_client.refused_hint("没有这个") == "", "不是用自己建的应用的，没有可核对的"


def test_one_already_added_is_switched_to_your_own_app(do, cfg, monkeypatch):
    """加的时候按自动登记写的（oauth: true）。不用删了重加：login 带上 login="app"，问 Client ID / Secret，只换它的登录设置。"""
    do(**BROWSER)
    cfg.done.clear()
    forgotten = []
    monkeypatch.setattr(mcp_auth, "forget", lambda name: forgotten.append(name) or True)
    do.typed = {"Client ID": " 123.456 ", "Client Secret": "s3cr3t-value-0001"}
    out, card = do(action="login", name="slack", login="app")
    assert card == ("将打开浏览器，登录 MCP 服务「slack」\n\n网址：https://mcp.slack.com/mcp\n"
                    "登录方式改成：在浏览器里登录，用你自己建的应用。点允许以后先让你填 Client ID、Client Secret，再打开浏览器\n"
                    "要的权限：服务列出来的全部（登录页上会写）\n建应用时回调地址（Redirect URL）填：http://localhost:33418/callback\n"
                    "会改 config.json 里这个服务的登录设置，原来的登录作废。\n\n⚠️ 要你填的在弹出的框里填，只写进 config.json，不发给模型\n\n"
                    "你在浏览器里登录、点同意以后，灵犀才连得上它。最多等 5 分钟。是否允许？")
    assert do.asked == [("填「slack」的凭据", [("Client ID", "text", ""), ("Client Secret", "secret", T._MAY_SKIP["client_secret"] + T.NOTE)])]
    assert disk(cfg)["mcp_servers"]["slack"] == {"transport": "auto", "url": "https://mcp.slack.com/mcp", "description": "Slack：读消息、发消息",
                                                 "oauth": {"client_id": "123.456", "client_secret": "s3cr3t-value-0001"}}
    assert disk(cfg)["mcp_servers"]["docs"] == CONFIG["mcp_servers"]["docs"] and disk(cfg)["qwen_api_key"] == KEY
    assert forgotten == ["slack"], "原来存着的令牌是给原来那个客户端的"
    assert cfg.done == ["重连", ("登录", "slack", do.browser, config_apply.restart_mcp)], "先让新的登录设置生效，再登录"
    assert out == "「slack」登录好了，已经连上（3 个工具）。"
    said = json.dumps([m.content if isinstance(m.content, str) else str(m.content) for m in session.current_session().chat_history], ensure_ascii=False)
    assert "s3cr3t-value-0001" not in said and "123.456" not in said and "s3cr3t-value-0001" not in card
    assert config.MCP_SERVERS["slack"]["oauth"]["client_secret"] == "s3cr3t-value-0001"


def test_the_secret_may_be_left_empty_for_an_app_that_is_a_public_client(do, cfg):
    """应用在服务那边开了 PKCE 的（Slack：本机回调要开它）是公开客户端，不带 Client Secret。框里那一项可以空着，
    Client ID 还是必填；空着的写进配置是空串，登录时只靠 PKCE。"""
    do.typed = {"Client ID": "123.456"}                  # Client Secret 没填
    out, _card = do(**SLACK)
    assert do.optional == ["Client Secret"] and out.startswith("已经写进配置。「slack」登录好了")
    assert disk(cfg)["mcp_servers"]["slack"]["oauth"] == {"client_id": "123.456", "client_secret": "", "scopes": "channels:history chat:write"}
    wants = mcp_auth.settings(disk(cfg)["mcp_servers"]["slack"])
    assert wants["client_id"] == "123.456" and wants["client_secret"] == "" and mcp_auth.redirect_uri(wants) == "http://localhost:33418/callback"


def test_switching_keeps_the_scopes_and_the_port_and_can_retype_a_wrong_secret(do, cfg):
    data = disk(cfg)
    data["mcp_servers"]["slack"] = {"transport": "auto", "url": "https://mcp.slack.com/mcp", "oauth": {"scopes": "channels:history chat:write", "callback_port": 40123, "callback_host": "127.0.0.1"}}
    cfg.write_text(json.dumps(data), encoding="utf-8")
    config.reload(dict(data))
    do.typed = {"Client ID": "1", "Client Secret": "wrong-secret-0001"}
    _out, card = do(action="login", name="slack", login="app")
    assert "只要这些权限：channels:history chat:write\n建应用时回调地址（Redirect URL）填：http://127.0.0.1:40123/callback\n" in card, "回调听哪个端口、写哪个本机地址，照它原来配的"
    assert disk(cfg)["mcp_servers"]["slack"]["oauth"] == {"client_id": "1", "client_secret": "wrong-secret-0001", "scopes": "channels:history chat:write", "callback_port": 40123, "callback_host": "127.0.0.1"}
    do.typed = {"Client ID": "1", "Client Secret": "right-secret-0002"}
    _out, card = do(action="login", name="slack", login="app", scopes="chat:write")       # 填错了：再来一次，重填；权限也能顺手改
    assert "只要这些权限：chat:write\n" in card and "wrong-secret-0001" not in card
    assert disk(cfg)["mcp_servers"]["slack"]["oauth"] == {"client_id": "1", "client_secret": "right-secret-0002", "scopes": "chat:write", "callback_port": 40123, "callback_host": "127.0.0.1"}


def test_switching_and_not_filling_the_box_changes_nothing(do, cfg):
    do(**BROWSER)
    before = disk(cfg)
    cfg.done.clear()
    do.typed = None
    out, card = do(action="login", name="slack", login="app")
    assert card and out.startswith("没有做：用户没有填（取消了）") and disk(cfg) == before and cfg.done == [], "没改配置，也没去登录"
    do.card.yes = False
    assert "已拒绝" in do(action="login", name="slack", login="app")[0] and disk(cfg) == before and len(do.asked) == 1, "没点允许就不弹框"
    T.install(None, None)
    assert do(action="login", name="slack", login="app") == ("没有做：现在没有界面，用户没法填密钥。", "")


def test_switching_touches_only_the_login_of_what_is_on_disk_now(do, cfg):
    """卡弹着的时候用户自己改了这一条的网址：换登录设置时不把他的改动盖回去；这一条被删了就不做。"""
    do(**BROWSER)

    def edited():
        data = disk(cfg)
        data["mcp_servers"]["slack"]["url"] = "https://mine.example/mcp"
        cfg.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    do.card.meanwhile, do.typed = edited, {"Client ID": "1", "Client Secret": "s3cr3t-value-0001"}
    do(action="login", name="slack", login="app")
    assert disk(cfg)["mcp_servers"]["slack"] == {"transport": "auto", "url": "https://mine.example/mcp", "description": "Slack：读消息、发消息",
                                                 "oauth": {"client_id": "1", "client_secret": "s3cr3t-value-0001"}}

    def gone():
        data = disk(cfg)
        del data["mcp_servers"]["slack"]
        cfg.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    cfg.done.clear()
    do.card.meanwhile = gone
    out, _card = do(action="login", name="slack", login="app")
    assert out == "没有做：config.json 里已经没有 slack 了" and cfg.done == []


def test_a_service_without_login_gets_one_when_asked(do, cfg):
    """加的时候没写要登录，连的时候服务回了 401：login 带上 browser 就给它配上（oauth: true）再登录。"""
    out, card = do(action="login", name="docs", login="browser")
    assert card == ("将打开浏览器，登录 MCP 服务「docs」\n\n网址：https://docs.example/mcp?…\n登录方式改成：在浏览器里登录。点允许以后打开浏览器\n"
                    "要的权限：服务列出来的全部（登录页上会写）\n会改 config.json 里这个服务的登录设置。\n\n"
                    "你在浏览器里登录、点同意以后，灵犀才连得上它。最多等 5 分钟。是否允许？")
    assert disk(cfg)["mcp_servers"]["docs"] == {**CONFIG["mcp_servers"]["docs"], "oauth": True} and do.asked == []
    assert out == "「docs」登录好了，已经连上（3 个工具）。" and cfg.done == ["重连", ("登录", "docs", do.browser, config_apply.restart_mcp)]
    cfg.done.clear()
    _out, card = do(action="login", name="docs", login="browser")
    assert "登录方式改成" not in card and cfg.done == [("登录", "docs", do.browser, config_apply.restart_mcp)], "本来就是这样：只登录，不改配置"
    _out, card = do(action="login", name="docs", login="browser", scopes="read, write")
    assert "只要这些权限：read write" in card and disk(cfg)["mcp_servers"]["docs"]["oauth"] == {"scopes": "read write"}


def test_what_a_login_cannot_change(do, cfg):
    do.typed = {"Client ID": "1", "Client Secret": "s3cr3t-value-0001"}
    do(**SLACK)
    data = disk(cfg)
    data["mcp_servers"]["mine"] = {"transport": "stdio", "command": "node", "args": ["server.js"]}
    cfg.write_text(json.dumps(data), encoding="utf-8")
    config.reload(dict(data))
    cfg.done.clear()
    for args, said in [({"name": "slack", "login": "browser"}, "slack 现在是用用户自己建的应用登录的。要改回自动登记客户端，先 remove 再 add"),
                       ({"name": "mine"}, "mine 是在本机起的服务，没有登录这回事"), ({"name": "mine", "login": "app"}, "mine 是在本机起的服务")]:
        out, card = do(action="login", **args)
        assert out == f"没有做：{said}" or out.startswith(f"没有做：{said}"), out
        assert not card and disk(cfg) == data and cfg.done == []


def test_looking_needs_no_card(do, cfg):
    out, card = do(action="list")
    assert not card and out.startswith("MCP 服务：") and "docs　https://docs.example/mcp?…" in out and "URL-KEY-9999" not in out


# ── 谁不能用 ──

def test_nobody_to_ask(do, workspace):  # noqa: F811
    child = session.Session()
    child.is_subagent = True
    session.bind_thread(child)
    try:
        assert "子 Agent 不能动外部工具服务" in streaming._no_one_to_ask("connect_mcp", {"action": "add"}) and not streaming._no_one_to_ask("connect_mcp", {"action": "list"})
    finally:
        session.unbind_thread()
    from src import schedules
    for access in schedules.ACCESS:
        assert "connect_mcp" not in unattended.tools_for(access, list(tools.get_tool_map())), "没人看着的时候不能自己去连服务"
    assert "connect_mcp" not in streaming.PLAN_MODE_READONLY_TOOLS and "connect_mcp" not in streaming.PARALLEL_SAFE_TOOLS and run_records.needs_record("connect_mcp")
    assert streaming.describe_tool_call("connect_mcp", {"action": "add", "name": "slack"})[1] == "添加 slack"


def test_no_confirming_screen_no_change(workspace, cfg, monkeypatch):  # noqa: F811
    monkeypatch.setattr(state, "ui_ref", None)
    sess = session.current_session()
    sess.active_run_id = "run-connect"
    streaming._execute_tool({"name": "connect_mcp", "args": OPEN, "id": "c1"}, type("NoCards", (), {"show_message": lambda *a: None})())
    assert "当前没有可用的用户确认界面" in str(sess.chat_history[-1].content) and disk(cfg) == CONFIG


def test_the_tool_has_no_place_for_a_secret():
    """密钥不经过模型，靠的是参数里根本没有放它的地方。"""
    params = set(T.connect_mcp.args)
    assert params == {"action", "name", "url", "command", "command_args", "env", "description", "login", "scopes", "key_header", "secret_env"}
    assert not any(word in p for p in params - {"secret_env", "key_header"} for word in ("secret", "key", "token", "password"))
    assert "由用户在弹出的框里自己填" in T.connect_mcp.description


# ── 打码表 ──

def test_header_values_count_as_secrets_whatever_the_header_is_called():
    """MCP 服务每个请求都带的头放的就是凭据，名字不一定看得出来（Cookie、X-Auth）；不是凭据的那几个不算。"""
    got = secret_mask.collect_secrets({"mcp_servers": {"a": {"url": "https://a.example/mcp", "headers": {"Cookie": "session=abcdef0123456789", "X-Auth": "auth-value-00112233",
                                                                                                    "Authorization": "Bearer tok-99887766", "Accept": "application/json", "User-Agent": "lingxi-client/1.0"}}}})
    assert {"session=abcdef0123456789", "auth-value-00112233", "tok-99887766"} <= set(got)
    assert "application/json" not in got and "lingxi-client/1.0" not in got and "Bearer" not in got


# ── 等重连做完 ──

def test_waiting_for_the_reconnect(monkeypatch):
    done = []
    gate = threading.Event()

    def slow():
        gate.wait(5)
        done.append("连完")
    monkeypatch.setattr(config_apply, "restart_mcp", slow)
    monkeypatch.setattr(config_apply, "_mcp_busy", None)
    config_apply.wait_mcp()                              # 没有在连：马上回来
    config_apply._restart_mcp_bg()
    threading.Timer(0.2, gate.set).start()
    config_apply.wait_mcp()
    assert done == ["连完"], "回来的时候已经连完了"


# ── 弹出来让用户填的那个框 ──

FIELDS = [fv.text("f0", "Client ID"), {**fv.secret("f1", "Client Secret"), "note": T.NOTE}]


def test_the_box_wants_every_blank_filled(ui, answer):  # noqa: F811
    def fill(p):
        save(ui, f0="123.456")(p)
        ui.chat_area._flush()
        assert ui.wire.ops("popupNote")[-1][2] == "请填「Client Secret」。" and not p.done
        save(ui, f0=" 123.456 ", f1="s3cr3t-value-0001")(p)
    a = answer(fill)
    assert ui.web_popups.settings.credentials("填「slack」的凭据", FIELDS) == {"f0": "123.456", "f1": "s3cr3t-value-0001"}
    v = a.views[0]
    assert (v["kind"], v["title"], v["focus"]) == ("form", "填「slack」的凭据", "f0") and [b["text"] for b in v["buttons"]] == ["取消", "填好了"]
    assert [(f["kind"], f["label"], f["value"]) for f in v["fields"]] == [("text", "Client ID", ""), ("secret", "Client Secret", "")] and v["fields"][1]["note"] == T.NOTE


def test_a_blank_that_may_be_skipped_can_stay_empty(ui, answer):  # noqa: F811
    """说了可以不填的那一项（公开客户端的 Client Secret）空着也收，给回去的是空串；别的照旧必填。"""
    def fill(p):
        save(ui)(p)                                      # 两样都空着
        ui.chat_area._flush()
        assert ui.wire.ops("popupNote")[-1][2] == "请填「Client ID」。" and not p.done
        save(ui, f0=" 123.456 ")(p)                      # 只填了 Client ID
    answer(fill)
    assert ui.web_popups.settings.credentials("填「slack」的凭据", FIELDS, optional={"f1"}) == {"f0": "123.456", "f1": ""}


def test_closing_the_box_is_not_an_answer(ui, answer):  # noqa: F811
    answer(close(ui))
    assert ui.web_popups.settings.credentials("填「slack」的凭据", FIELDS) is None


def test_the_tool_asks_from_its_own_thread(ui, answer):  # noqa: F811
    """工具在工作线程里：框在界面线程弹，工作线程等到填完。窗口起来时就装上了。"""
    from src.ui import shell_files
    assert T._ask == ui.web_popups.settings.ask_credentials and T._open is shell_files.open_url
    answer(save(ui, f0="123.456", f1="s3cr3t-value-0001"))
    box = {}
    worker = threading.Thread(target=lambda: box.update(got=T._ask("填「slack」的凭据", FIELDS), on=threading.current_thread().name), name="worker")
    worker.start()
    spin(lambda: not worker.is_alive(), what="工作线程拿到了填的")
    assert box == {"got": {"f0": "123.456", "f1": "s3cr3t-value-0001"}, "on": "worker"}
    answer(save(ui, f0="123.456"))                       # 可以不填的那一项，从工具这头说的也算数
    worker = threading.Thread(target=lambda: box.update(got=T._ask("填「slack」的凭据", FIELDS, {"f1"})), name="worker")
    worker.start()
    spin(lambda: not worker.is_alive(), what="工作线程拿到了填的")
    assert box["got"] == {"f0": "123.456", "f1": ""}


# ── 真走一遍 ──

@pytest.fixture
def real(workspace, tmp_path, monkeypatch):  # noqa: F811
    """真连的那一头：一份空的 config.json，MCP 真起真连，确认卡一律点允许。real(参数…) → 给模型的结果；
    real.path 是 config.json，real.card 是确认卡，real.browser 是假浏览器，real.port 是回调听的端口。"""
    pytest.importorskip("mcp")
    pytest.importorskip("uvicorn")
    from test_mcp_auth import _Browser, _free_port
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"qwen_api_key": KEY, "mcp_servers": {}}), encoding="utf-8")
    monkeypatch.setattr("src.paths.CONFIG_PATH", str(p))
    monkeypatch.setattr("src.mcp_client.CONFIG_PATH", str(p))
    config.reload(disk(p))
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(mcp_client, "init_mcp", mcp_client.real_init_mcp)
    monkeypatch.setattr(mcp_client, "_from_plugins", dict)
    port = _free_port()
    monkeypatch.setattr(mcp_auth, "DEFAULT_PORT", port)
    card, browser = Card(), _Browser()
    monkeypatch.setattr(state, "ui_ref", card)
    sess = session.current_session()
    sess.active_run_id = "run-connect"

    def call(**args):
        streaming._execute_tool({"name": "connect_mcp", "args": args, "id": "c1"}, card)
        return str(sess.chat_history[-1].content)
    call.path, call.card, call.browser, call.port = p, card, browser, port
    try:
        yield call
    finally:
        T.install()
        config_apply.wait_mcp()
        mcp_client._stop()
        mcp_client._bg_thread = None


def test_added_signed_in_and_used_for_real(real):
    """本机起一个真的、要登录的 MCP 服务：工具把它写进配置，开「浏览器」登录，连上，调得动它的工具。只有浏览器是假的。"""
    from test_mcp_auth import _Authority, _Service
    T.install(lambda *a: pytest.fail("这个服务能自动登记客户端，不该让用户填东西"), real.browser)
    with _Service(_Authority()) as service:
        out = real(action="add", name="fake", url=service.url, login="browser", description="把字变成大写")
        assert out == "已经写进配置。「fake」登录好了，已经连上（1 个工具）。", out
        assert len(real.card.seen) == 1 and len(real.browser.opened) == 1 and real.browser.opened[0].startswith(f"http://127.0.0.1:{service.port}/authorize?")
        assert disk(real.path)["mcp_servers"]["fake"] == {"transport": "auto", "url": service.url, "oauth": True, "description": "把字变成大写"}
        assert mcp_client.call("fake", "shout", {"text": "hello"}) == "HELLO"
        assert "fake　" in real(action="list") and "已连接，1 个工具　已登录" in real(action="list")
        assert real(action="remove", name="fake") == "删掉了：fake"
        assert disk(real.path)["mcp_servers"] == {} and not mcp_auth.has_tokens("fake", service.url) and "fake" not in mcp_client._sessions


def test_the_way_slack_goes_for_real(real):
    """照真模型第一次连 Slack 的路子（2026-12-28）走完：按自动登记加，服务不让 → 结果里说要自己建应用、下一步怎么做 →
    login 带 login="app"，用户在框里填 Client ID / Secret → 登录、连上、调得动。服务是真的（不让自动登记的那种）。"""
    from mcp.shared.auth import OAuthClientInformationFull
    from test_mcp_auth import _Authority, _Service
    mine = OAuthClientInformationFull(client_id="my-app", client_secret="my-secret-0001", redirect_uris=[f"http://localhost:{real.port}/callback"],
                                      grant_types=["authorization_code", "refresh_token"], response_types=["code"], scope="read",
                                      token_endpoint_auth_method="client_secret_post")
    asked = []
    T.install(lambda title, fields, optional=(): asked.append((title, [f["label"] for f in fields])) or {"f0": "my-app", "f1": "my-secret-0001"}, real.browser)
    with _Service(_Authority(known_client=mine), registration=False) as service:
        out = real(action="add", name="fake", url=service.url, login="browser")
        assert out.startswith("已经写进配置。「fake」登录没成：这个服务不能自动登记客户端（它没有给登记的入口）：要先在服务那边建一个应用，"
                              f"回调地址（Redirect URL）填 http://localhost:{real.port}/callback，"), out
        assert 'action="login"、name="fake"、login="app"' in out and "<" not in out and "Traceback" not in out
        assert real.browser.opened == [] and asked == [], "不让登记的服务：不开浏览器，也还没到让用户填的时候"
        assert "要登录：在对话里打 /mcp login fake" in real(action="list")
        out = real(action="login", name="fake", login="app")
        assert out == "「fake」登录好了，已经连上（1 个工具）。", out
        assert asked == [("填「fake」的凭据", ["Client ID", "Client Secret"])] and len(real.card.seen) == 2
        assert len(real.browser.opened) == 1 and "client_id=my-app" in real.browser.opened[0]
        assert disk(real.path)["mcp_servers"]["fake"] == {"transport": "auto", "url": service.url, "oauth": {"client_id": "my-app", "client_secret": "my-secret-0001"}}
        assert mcp_client.call("fake", "shout", {"text": "hello"}) == "HELLO"
        said = json.dumps([m.content if isinstance(m.content, str) else str(m.content) for m in session.current_session().chat_history], ensure_ascii=False)
        assert "my-secret-0001" not in said
