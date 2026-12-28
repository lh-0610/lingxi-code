"""mcp_client 测试：stdio 命令的路径解析（_resolve_stdio_command）。

纯函数，只依赖 os + 模块级 CONFIG_PATH。monkeypatch CONFIG_PATH 到一个假目录后断言：
- 绝对路径原样返回
- 裸命令名（npx / uvx / python）不动 —— 交给 PATH 查找
- 相对路径（以 . 开头 / 含分隔符 / .. 上跳）相对 config.json 所在目录解析为绝对路径
- ~ 和 $VAR 先展开再分类

注：mcp_client 顶层不 import mcp（懒导入在各函数内），所以无需装 mcp 包即可测这个函数。
"""
import os
import sys

import pytest

from src import mcp_client


# config.json 假装放在 /fake/cfgdir/ 下（平台相关的绝对路径）
CFG_DIR = os.path.join(os.path.abspath(os.sep), "fake", "cfgdir")
FAKE_CONFIG = os.path.join(CFG_DIR, "config.json")


@pytest.fixture()
def fake_config(monkeypatch):
    """把 mcp_client 模块级 CONFIG_PATH 指到固定假路径，让相对解析可断言。"""
    monkeypatch.setattr(mcp_client, "CONFIG_PATH", FAKE_CONFIG)
    return FAKE_CONFIG


def _expected_rel(rel):
    """函数对相对路径的预期结果：相对 config 目录拼接后取 abspath。"""
    return os.path.abspath(os.path.join(CFG_DIR, rel))


class TestBareCommandUnchanged:
    def test_plain_names(self, fake_config):
        for cmd in ("npx", "uvx", "python", "node", "docker"):
            assert mcp_client._resolve_stdio_command(cmd) == cmd

    def test_dotless_word_is_path_command(self, fake_config):
        # "server" 没分隔符也不以 . 开头 → 当成 PATH 上的命令，不解析成路径
        assert mcp_client._resolve_stdio_command("server") == "server"


class TestAbsoluteKept:
    def test_absolute_returned_asis(self, fake_config):
        abspath = os.path.join(os.path.abspath(os.sep), "usr", "local", "bin", "mcp-fs")
        result = mcp_client._resolve_stdio_command(abspath)
        assert result == abspath
        assert os.path.isabs(result)


class TestRelativeResolvedToConfigDir:
    def test_leading_dot_slash(self, fake_config):
        rel = os.path.join(".", "servers", "fs.py")
        result = mcp_client._resolve_stdio_command(rel)
        assert result == _expected_rel(rel)
        assert os.path.isabs(result)

    def test_contains_separator_without_leading_dot(self, fake_config):
        # 含分隔符但不以 . 开头，仍应解析成相对 config 目录的绝对路径
        rel = os.path.join("servers", "fs.py")
        result = mcp_client._resolve_stdio_command(rel)
        assert result == _expected_rel(rel)
        assert os.path.isabs(result)

    def test_parent_dir(self, fake_config):
        rel = os.path.join("..", "shared", "server.js")
        result = mcp_client._resolve_stdio_command(rel)
        assert result == _expected_rel(rel)
        assert os.path.isabs(result)
        # .. 应跳出 cfgdir（落到 /fake/shared）
        assert "cfgdir" not in os.path.normpath(result).split(os.sep)


class TestExpansion:
    def test_expandvars_to_bare_command(self, fake_config, monkeypatch):
        # $VAR 展开成裸命令 → 仍当 PATH 命令，不动
        monkeypatch.setenv("MCP_TEST_CMD", "npx")
        assert mcp_client._resolve_stdio_command("$MCP_TEST_CMD") == "npx"

    def test_expandvars_to_absolute(self, fake_config, monkeypatch):
        absdir = os.path.join(os.path.abspath(os.sep), "opt", "tools")
        monkeypatch.setenv("MCP_TOOLS_DIR", absdir)
        result = mcp_client._resolve_stdio_command(os.path.join("$MCP_TOOLS_DIR", "srv"))
        assert result == os.path.join(absdir, "srv")
        assert os.path.isabs(result)

    def test_expanduser_tilde_is_absolute(self, fake_config):
        rel = os.path.join("~", "some", "srv")
        expanded = os.path.expanduser(rel)
        if expanded == rel:
            pytest.skip("无可展开的 home 目录")
        result = mcp_client._resolve_stdio_command(rel)
        # ~ 展开后通常是绝对路径 → 原样返回（不再相对 config 解析）
        assert result == os.path.expandvars(expanded)


# ── 远程工具包装（mcp 1.x 驼峰 / 2.x 下划线字段都要认）──

class _OldStyleTool:
    """mcp 1.x 的 Tool：字段是 inputSchema。"""

    def __init__(self, name, schema):
        self.name, self.description, self.inputSchema = name, f"old {name}", schema


@pytest.fixture()
def server_tools(monkeypatch):
    registry = {}
    monkeypatch.setattr(mcp_client, "_server_tools", registry)
    monkeypatch.setattr(mcp_client, "MCP_DISPLAY_NAMES", {})
    return registry


def _args(tool):
    return set(tool.args_schema.model_fields)


def test_wraps_tools_from_the_installed_mcp_and_the_old_field_name(server_tools):
    """mcp 2.x 把 inputSchema 改成了 input_schema：只认旧名字时整个 MCP 守护线程会崩，一个工具都注册不上。"""
    from mcp.types import Tool
    schema = {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}
    server_tools["docs"] = [Tool(name="search-docs", description="搜文档", inputSchema=schema)]
    server_tools["legacy"] = [_OldStyleTool("read", schema)]
    tools = {t.name: t for t in mcp_client._build_mcp_tools()}
    assert set(tools) == {"mcp_docs_search_docs", "mcp_legacy_read"}
    assert _args(tools["mcp_docs_search_docs"]) == {"query"} == _args(tools["mcp_legacy_read"])


def test_list_typed_parameters(server_tools):
    """sequential-thinking 的参数类型写成 ["integer", "null"]：拿列表查表会抛 unhashable。"""
    schema = {"type": "object", "properties": {"revisesThought": {"type": ["integer", "null"]},
                                               "thought": {"type": "string"}},
              "required": ["thought"]}
    server_tools["seq"] = [_OldStyleTool("think", schema)]
    (tool,) = mcp_client._build_mcp_tools()
    model = tool.args_schema
    assert model(thought="x", revisesThought=None).revisesThought is None
    assert model(thought="x", revisesThought=2).revisesThought == 2


def test_one_broken_tool_does_not_take_the_others_down(server_tools):
    class Broken:
        name = "broken"
        description = ""

        @property
        def input_schema(self):
            raise RuntimeError("schema 读不出来")

    schema = {"type": "object", "properties": {}}
    server_tools["srv"] = [Broken(), _OldStyleTool("fine", schema)]
    assert [t.name for t in mcp_client._build_mcp_tools()] == ["mcp_srv_fine"]


def test_tool_errors_are_reported_as_errors(server_tools, monkeypatch):
    """工具自己报错（is_error）时要标明是错：不标的话模型会把报错文字当成正常结果。"""
    import asyncio
    import threading
    from types import SimpleNamespace

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()

    class FakeSession:
        def __init__(self, failing):
            self.failing = failing

        async def call_tool(self, name, arguments=None):
            return SimpleNamespace(content=[SimpleNamespace(text="找不到这个文档")], is_error=self.failing)

    try:
        monkeypatch.setattr(mcp_client, "_mcp_loop", loop)
        server_tools["docs"] = [_OldStyleTool("get", {"type": "object", "properties": {}})]
        (tool,) = mcp_client._build_mcp_tools()
        monkeypatch.setattr(mcp_client, "_sessions", {"docs": FakeSession(True)})
        assert tool.invoke({}) == "MCP 工具报错：找不到这个文档"
        monkeypatch.setattr(mcp_client, "_sessions", {"docs": FakeSession(False)})
        assert tool.invoke({}) == "找不到这个文档"
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()


def test_missing_start_command_is_caught_before_spawning(tmp_path):
    env = dict(os.environ)
    assert not mcp_client._command_exists(str(tmp_path / ".venv" / "Scripts" / "uvx.exe"), env)
    assert mcp_client._command_exists(sys.executable, env)
    assert not mcp_client._command_exists("surely-not-a-real-command-xyz", env)


def test_servers_switched_off_in_config_are_not_started(tmp_path, monkeypatch):
    """每个 server 的 "enabled": false（或 "disabled": true）要生效：原来只看总开关，单个关不掉。"""
    import json
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"mcp_servers": {
        "memory": {"enabled": True, "command": "npx"},
        "fetch": {"enabled": False, "command": "uvx"},
        "other": {"disabled": True, "command": "uvx"},
        "plain": {"command": "npx"},
    }}), encoding="utf-8")
    monkeypatch.setattr(mcp_client, "CONFIG_PATH", str(cfg))
    assert set(mcp_client._load_mcp_config()) == {"memory", "plain"}


def test_http_transport_works_with_both_mcp_client_names(monkeypatch):
    """mcp 2.x 把 streamablehttp_client 改名 streamable_http_client（返回 2 个值）；锁定的 2.3.0 里
    旧名没了，远程 MCP（Kiwi 机票、DeepWiki……）一个都连不上。1.x 只有旧名（返回 3 个值）。"""
    import asyncio
    import contextlib
    import types

    def fake_client(n_values):
        if n_values == 2:                                # 2.x：HTTP 客户端由我们建好交给它（头、登录挂在上面）
            @contextlib.asynccontextmanager
            async def client(url, *, http_client=None):
                assert http_client is not None
                yield ("read:" + url, "write:" + url)
        else:                                            # 1.x：没配头、没配登录时只给网址
            @contextlib.asynccontextmanager
            async def client(url):
                yield ("read:" + url, "write:" + url, "session-id")
        return client

    async def connect():
        async with contextlib.AsyncExitStack() as stack:
            return await mcp_client._connect_http(stack, "https://example.test/mcp", "streamable_http")

    new = types.ModuleType("mcp.client.streamable_http")
    new.streamable_http_client = fake_client(2)
    monkeypatch.setitem(sys.modules, "mcp.client.streamable_http", new)
    assert asyncio.run(connect()) == ("read:https://example.test/mcp", "write:https://example.test/mcp",
                                      "streamable_http")

    old = types.ModuleType("mcp.client.streamable_http")
    old.streamablehttp_client = fake_client(3)
    monkeypatch.setitem(sys.modules, "mcp.client.streamable_http", old)
    assert asyncio.run(connect())[:2] == ("read:https://example.test/mcp", "write:https://example.test/mcp")


def test_installed_mcp_has_an_http_client_we_can_import():
    """防回归：照锁定版本装的 mcp 里，_connect_http 认得的两个名字至少有一个在。"""
    import mcp.client.streamable_http as http
    assert hasattr(http, "streamable_http_client") or hasattr(http, "streamablehttp_client")


# ── 只审修复的那一轮（2026-12-27）真跑出来的 ──

def test_the_address_in_the_log_has_no_key_either(caplog):
    """上一轮只遮了记报错的两句；「正在连接 … → 网址」每次连接都写进日志（留 30 天），密钥原样在里面。真走一遍连接。"""
    import asyncio
    import http.server
    import logging
    import threading

    import pytest

    from src import mcp_client
    pytest.importorskip("mcp")

    class Refuse(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(401)
            self.end_headers()
        do_POST = do_GET

        def log_message(self, *a):
            pass
    server = http.server.HTTPServer(("127.0.0.1", 0), Refuse)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    secret = "sk-THIS-MUST-NOT-APPEAR-1234567890"
    try:
        with caplog.at_level(logging.DEBUG):
            for transport in ("sse", "streamable_http", "auto"):
                url = f"http://127.0.0.1:{server.server_address[1]}/mcp?api_key={secret}#frag-{secret}"
                asyncio.run(asyncio.wait_for(mcp_client._server_loop(f"带密钥-{transport}", {"transport": transport, "url": url}, stop=asyncio.Event()), 30))
    finally:
        server.shutdown()
    said = "\n".join(r.getMessage() for r in caplog.records)
    assert "正在连接 server" in said and f"127.0.0.1:{server.server_address[1]}/mcp?…" in said
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name in ("agent", "lingxi"))
    assert secret not in ours and all(secret not in str(v) for v in mcp_client._server_errors.values())
    assert logging.getLogger("httpx2").level >= logging.WARNING and logging.getLogger("httpx").level >= logging.WARNING, "库自己的 INFO 里有完整网址，压掉"
