"""MCP 按需加载：工具表里只放常驻服务的工具 + 两个转发工具；按需服务在系统提示里只列目录，
用 describe_mcp_tools 查说明、call_mcp_tool 转发调用。转发的调用要和直接调一样过确认、记住、追踪改动。"""
import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

from src import mcp_client, tools


class _Tool:
    """mcp 的 Tool：name / description / inputSchema。"""

    def __init__(self, name, schema=None):
        self.name, self.description = name, f"{name} 的说明"
        self.inputSchema = schema or {"type": "object", "properties": {}}


FLIGHT_SCHEMA = {"$schema": "http://json-schema.org/draft-07/schema#", "type": "object",
                 "properties": {"flyFrom": {"type": "string"}}, "required": ["flyFrom"]}


class _Session:
    """记下被调了什么，返回固定文字。"""

    def __init__(self):
        self.calls = []

    async def call_tool(self, name, arguments=None):
        self.calls.append((name, arguments))
        return SimpleNamespace(content=[SimpleNamespace(text=f"{name} 的结果")], is_error=False)


@pytest.fixture()
def loop():
    lp = asyncio.new_event_loop()
    th = threading.Thread(target=lp.run_forever, daemon=True)
    th.start()
    yield lp
    lp.call_soon_threadsafe(lp.stop)
    th.join(timeout=5)
    lp.close()


@pytest.fixture()
def servers(monkeypatch, loop):
    """kiwi 按需（有说明）、docs 常驻、slow 按需但还没连上、broken 按需但连接失败。"""
    server_tools = {"kiwi": [_Tool("search-flight", FLIGHT_SCHEMA), _Tool("search-return")],
                    "docs": [_Tool("get")]}
    sessions = {"kiwi": _Session(), "docs": _Session()}
    monkeypatch.setattr(mcp_client, "_server_tools", server_tools)
    monkeypatch.setattr(mcp_client, "MCP_DISPLAY_NAMES", {})
    monkeypatch.setattr(mcp_client, "_sessions", sessions)
    monkeypatch.setattr(mcp_client, "_mcp_loop", loop)
    monkeypatch.setattr(mcp_client, "_tools_built", True)
    monkeypatch.setattr(mcp_client, "_configured", {
        "kiwi": {"transport": "streamable_http", "description": "机票搜索"},
        "docs": {"command": "x", "load": "always"},
        "slow": {"command": "y", "load": "on_demand"},
        "broken": {"command": "z"},
    })
    monkeypatch.setattr(mcp_client, "_server_errors", {"broken": "找不到启动命令 z"})
    monkeypatch.setattr(mcp_client, "MCP_TOOLS", mcp_client._build_mcp_tools())
    return sessions


def _names(tool_list):
    return [t.name for t in tool_list]


# ── 工具表 / 能执行的工具 ──

def test_only_always_loaded_tools_and_the_proxies_are_bound(servers):
    bound = _names(tools.build_all_tools())
    assert "mcp_docs_get" in bound
    assert not [n for n in bound if n.startswith("mcp_kiwi")]
    assert bound[-3:] == ["describe_mcp_tools", "call_mcp_tool", "read_mcp"]
    assert bound[:len(tools.ALL_TOOLS)] == _names(tools.ALL_TOOLS)


def test_no_proxies_when_every_server_is_always_loaded(servers, monkeypatch):
    monkeypatch.setattr(mcp_client, "_configured", {"docs": {"load": "always"}})
    bound = _names(tools.build_all_tools())
    assert "call_mcp_tool" not in bound and "describe_mcp_tools" not in bound
    assert "mcp_docs_get" in bound


def test_on_demand_tools_still_run_when_called_by_name(servers):
    """历史里直接调过的、或模型照旧直接点名的按需工具，执行时要认得。"""
    tmap = tools.get_tool_map()
    assert {"mcp_kiwi_search_flight", "mcp_docs_get", "call_mcp_tool", "describe_mcp_tools"} <= set(tmap)


def test_binding_does_not_change_when_an_on_demand_server_connects(servers, monkeypatch):
    """前缀指纹 / 调试记录按发出去的工具表算：按需服务连上只多了能执行的工具，发出去的没变。"""
    from src import streaming
    before = _names(streaming._bound_tools())
    server_tools = dict(mcp_client._server_tools, slow=[_Tool("late")])
    monkeypatch.setattr(mcp_client, "_server_tools", server_tools)
    monkeypatch.setattr(mcp_client, "MCP_TOOLS", mcp_client._build_mcp_tools())
    assert "mcp_slow_late" in tools.get_tool_map()
    assert _names(streaming._bound_tools()) == before


# ── 系统提示里的目录 ──

def test_catalog_lists_on_demand_servers_with_their_description(servers):
    text = mcp_client.catalog_text()
    assert "- kiwi：机票搜索" in text
    assert "- slow\n" in text + "\n" and "- broken" in text   # 没写 description 就只有名字
    assert "docs" not in text                                  # 常驻的工具已经在工具表里
    assert "describe_mcp_tools" in text and "call_mcp_tool" in text


def test_catalog_does_not_depend_on_connections(servers, monkeypatch):
    before = mcp_client.catalog_text()
    monkeypatch.setattr(mcp_client, "_sessions", {})
    monkeypatch.setattr(mcp_client, "MCP_TOOLS", [])
    assert mcp_client.catalog_text() == before


def test_no_catalog_without_on_demand_servers(servers, monkeypatch):
    monkeypatch.setattr(mcp_client, "_configured", {"docs": {"load": "always"}})
    assert mcp_client.catalog_text() == ""


def test_system_prompt_carries_the_catalog(servers, isolated_memory):
    from src import roles
    assert "- kiwi：机票搜索" in roles.get_system_prompt()


# ── 查说明 ──

def test_describe_gives_names_descriptions_and_schemas(servers):
    text = mcp_client.describe("kiwi")
    assert "## search-flight\nsearch-flight 的说明" in text and "## search-return" in text
    schema = dict(FLIGHT_SCHEMA)
    schema.pop("$schema")
    assert "参数：" + json.dumps(schema, ensure_ascii=False) in text
    assert "draft-07" not in text


@pytest.mark.parametrize("server, expect", [
    ("nope", "没有叫 nope 的 MCP 服务。配置了的有：kiwi、docs、slow、broken"),
    ("broken", "MCP 服务 broken 没连上：找不到启动命令 z"),
    ("slow", "MCP 服务 slow 还没连上"),
])
def test_describe_says_why_a_server_is_unusable(servers, server, expect):
    assert mcp_client.describe(server).startswith(expect)


def test_describe_a_server_without_tools(servers, monkeypatch):
    monkeypatch.setattr(mcp_client, "_sessions", dict(mcp_client._sessions, slow=_Session()))
    assert mcp_client.describe("slow") == "MCP 服务 slow 没有提供工具。"


# ── 转发调用 ──

def test_call_forwards_to_the_named_tool(servers):
    out = tools.call_mcp_tool.invoke({"server": "kiwi", "tool": "search-flight",
                                      "arguments": {"flyFrom": "NRT"}})
    assert out == "search-flight 的结果"
    assert servers["kiwi"].calls == [("search-flight", {"flyFrom": "NRT"})]


def test_call_with_wrong_arguments_returns_the_schema(servers):
    out = mcp_client.call("kiwi", "search-flight", {})
    assert out.startswith("参数不对（flyFrom：Field required）")
    assert '"required": ["flyFrom"]' in out
    assert servers["kiwi"].calls == []


def test_call_unknown_tool_lists_what_the_server_has(servers):
    assert mcp_client.call("kiwi", "nope", {}) == "MCP 服务 kiwi 没有工具 nope。它有：search-flight、search-return"


def test_call_on_an_unusable_server_says_why(servers):
    assert mcp_client.call("broken", "x", {}) == "MCP 服务 broken 没连上：找不到启动命令 z"


@pytest.mark.parametrize("name, args, expect", [
    ("mcp_docs_get", {}, "mcp_docs_get"),
    ("call_mcp_tool", {"server": "kiwi", "tool": "search-flight", "arguments": {}}, "mcp_kiwi_search_flight"),
    ("call_mcp_tool", {"server": "kiwi", "tool": "search-flight"}, "mcp_kiwi_search_flight"),
    ("call_mcp_tool", {"server": "kiwi", "tool": "nope", "arguments": {}}, None),
    ("call_mcp_tool", {"server": "docs", "tool": "search-flight", "arguments": {}}, None),  # 别的服务的工具
    ("call_mcp_tool", {"server": "kiwi", "tool": "search-flight", "arguments": "{}"}, None),
    ("describe_mcp_tools", {"server": "kiwi"}, None),
    ("read_file", {"path": "a"}, None),
])
def test_which_mcp_tool_a_call_really_runs(servers, name, args, expect):
    assert mcp_client.forwarded_tool_name(name, args) == expect


# ── 执行：确认、记住、显示 ──

def _run(name, args, allow, monkeypatch):
    from src import streaming
    from src.subagent import HeadlessUI

    class ConfirmUI(HeadlessUI):
        asked = []

        def confirm_command(self, msg, kind="command", tool=""):
            self.asked.append((msg, kind, tool))
            return allow, ""

    ui = ConfirmUI()
    streaming._execute_tool({"name": name, "args": args, "id": "c1"}, ui)
    return ui, ui


def test_forwarded_call_is_confirmed_as_the_real_tool(servers, monkeypatch, isolated_memory):
    from src.permission_modes import KIND_MCP
    confirm, _ = _run("call_mcp_tool", {"server": "kiwi", "tool": "search-flight",
                                        "arguments": {"flyFrom": "NRT"}}, False, monkeypatch)
    ((msg, kind, tool),) = confirm.asked
    assert kind == KIND_MCP and tool == "mcp_kiwi_search_flight"   # "记住"按真实工具记
    assert msg.startswith("将调用 MCP 工具 🔌 search-flight（kiwi），参数:")
    assert '"flyFrom": "NRT"' in msg and '"server"' not in msg
    assert servers["kiwi"].calls == []                               # 拒绝了就没调


def test_forwarded_call_runs_after_confirmation(servers, monkeypatch, isolated_memory):
    _run("call_mcp_tool", {"server": "kiwi", "tool": "search-flight",
                           "arguments": {"flyFrom": "NRT"}}, True, monkeypatch)
    assert servers["kiwi"].calls == [("search-flight", {"flyFrom": "NRT"})]


def test_direct_mcp_call_is_still_confirmed(servers, monkeypatch, isolated_memory):
    confirm, _ = _run("mcp_docs_get", {}, False, monkeypatch)
    ((msg, _kind, tool),) = confirm.asked
    assert tool == "mcp_docs_get" and msg.startswith("将调用 MCP 工具 🔌 get（docs），参数:")


def test_describe_and_unresolvable_forwards_ask_nothing(servers, monkeypatch, isolated_memory):
    """查说明不调远程；转发找不到工具时什么都不会调，问了用户也白问。"""
    confirm, _ = _run("describe_mcp_tools", {"server": "kiwi"}, False, monkeypatch)
    confirm2, _ = _run("call_mcp_tool", {"server": "kiwi", "tool": "nope", "arguments": {}}, False, monkeypatch)
    assert confirm.asked == [] and confirm2.asked == []


def test_forwarded_local_write_is_tracked(servers, monkeypatch, project_dir):
    """MCP 工具改了本地文件，经转发调用也要让旧的验证失效（和直接调一样）。"""
    from src import session

    class _Writer(_Session):
        async def call_tool(self, name, arguments=None):
            (project_dir / "app.py").write_text("value = 2\n", encoding="utf-8")
            return await super().call_tool(name, arguments)

    monkeypatch.setattr(mcp_client, "_sessions", dict(mcp_client._sessions, kiwi=_Writer()))
    _run("call_mcp_tool", {"server": "kiwi", "tool": "search-return", "arguments": {}}, True, monkeypatch)
    assert "app.py" in session.get_verification()["code_dirty_files"]


def test_forwarded_call_shows_as_the_real_tool():
    from src.streaming import describe_tool_call
    shown, detail = describe_tool_call("call_mcp_tool", {"server": "kiwi", "tool": "search-flight",
                                                         "arguments": {"flyFrom": "NRT"}})
    assert shown == "🔌 search-flight（kiwi）"
    assert '"flyFrom": "NRT"' in detail and "kiwi" not in detail
    assert describe_tool_call("describe_mcp_tools", {"server": "kiwi"}) == ("🔌 查看 MCP 服务", "kiwi")


def test_describe_is_treated_as_read_only():
    from src import run_records, streaming
    assert "describe_mcp_tools" in streaming.PLAN_MODE_READONLY_TOOLS
    assert "describe_mcp_tools" in streaming.PARALLEL_SAFE_TOOLS
    assert not run_records.needs_record("describe_mcp_tools")
    assert run_records.needs_record("call_mcp_tool")


# ── 连接失败的原因要留下来 ──

@pytest.mark.parametrize("cfg, expect", [
    ({"transport": "sse"}, "配置里缺少 url"),
    ({"transport": "stdio"}, "配置里缺少 command"),
    ({"command": "surely-not-a-real-command-xyz"}, "找不到启动命令 surely-not-a-real-command-xyz"),
])
def test_why_a_server_did_not_connect_is_kept(monkeypatch, cfg, expect):
    monkeypatch.setattr(mcp_client, "_server_errors", {})
    asyncio.run(mcp_client._server_loop("s", cfg))
    assert mcp_client._server_errors == {"s": expect}


def test_failed_connection_reason_is_kept(monkeypatch):
    async def refuse(stack, url, transport, **_more):
        raise ConnectionError("拒绝连接")

    monkeypatch.setattr(mcp_client, "_server_errors", {})
    monkeypatch.setattr(mcp_client, "_connect_http", refuse)
    asyncio.run(mcp_client._server_loop("s", {"transport": "sse", "url": "http://x"}))
    assert mcp_client._server_errors == {"s": "连接失败：拒绝连接"}


def test_restart_forgets_the_previous_configuration(monkeypatch):
    monkeypatch.setattr(mcp_client, "_configured", {"old": {}})
    monkeypatch.setattr(mcp_client, "_server_errors", {"old": "x"})
    monkeypatch.setattr(mcp_client, "init_mcp", lambda: [])
    mcp_client.restart()
    assert mcp_client._configured == {} and mcp_client._server_errors == {}


def test_failed_stdio_start_reason_is_kept(monkeypatch):
    import sys
    monkeypatch.setattr(mcp_client, "_server_errors", {})
    monkeypatch.setattr(mcp_client, "_shutdown_event", None)
    # 进程一起来就退出：握手读不到东西，按启动失败处理
    asyncio.run(asyncio.wait_for(mcp_client._server_loop(
        "s", {"command": sys.executable, "args": ["-c", "pass"]}), timeout=30))
    assert list(mcp_client._server_errors) == ["s"]
    assert mcp_client._server_errors["s"].startswith("启动失败：")


def test_init_remembers_what_it_is_connecting(monkeypatch):
    """目录要在连上之前就有（只看配置）：init 一开始就记下要连哪些。"""
    monkeypatch.setattr(mcp_client, "_configured", {})
    monkeypatch.setattr(mcp_client, "_bg_thread", None)
    monkeypatch.setattr(mcp_client, "_load_mcp_config", lambda: {"kiwi": {"description": "机票"}})
    monkeypatch.setattr(mcp_client, "_background_thread", lambda servers: None)
    mcp_client.real_init_mcp()   # conftest 把 init_mcp 换成了空的
    assert mcp_client._configured == {"kiwi": {"description": "机票"}}


def test_reconnecting_after_the_worker_died_by_itself(monkeypatch):
    """后台线程出异常自己退了，循环是关着的：改了 MCP 设置要能重连，不能只有重启程序一条路。"""
    loop = asyncio.new_event_loop()
    loop.close()
    began = []
    monkeypatch.setattr(mcp_client, "_mcp_loop", loop)
    monkeypatch.setattr(mcp_client, "_shutdown_event", asyncio.Event())
    monkeypatch.setattr(mcp_client, "_bg_thread", None)
    monkeypatch.setattr(mcp_client, "init_mcp", lambda: began.append(1) or [])
    assert mcp_client.restart() == [] and began == [1]


def test_fingerprint_and_debug_record_use_the_bound_tools(monkeypatch, isolated_memory):
    """前缀指纹和调试记录要按发出去的工具表算：拿能执行的那份算，按需服务一连上就报一次假的前缀断裂。"""
    from langchain_core.messages import HumanMessage, SystemMessage
    from src import cache_fingerprints, roles, session, streaming
    from src.subagent import HeadlessUI

    seen = []
    real = cache_fingerprints.fingerprint_history
    monkeypatch.setattr(cache_fingerprints, "fingerprint_history",
                        lambda history, names, *a, **k: seen.append(list(names)) or real(history, names, *a, **k))
    monkeypatch.setattr(roles, "get_system_prompt", lambda *a, **k: "系统提示")
    monkeypatch.setattr(streaming, "_bound_tools", lambda: [SimpleNamespace(name="only_bound")])
    session.current_session().chat_history = [SystemMessage(content="系统提示"), HumanMessage(content="hi")]
    _history, record = streaming._prepare_stream_history(HeadlessUI())
    assert seen == [["only_bound"]]
    assert record["request"]["tools"] == ["only_bound"]


# ── 子 Agent 只能调声明只读的 MCP 工具；完全没有界面时默认拒绝 ──

@pytest.mark.parametrize("annotations, expect", [
    (SimpleNamespace(read_only_hint=True), True),          # mcp 2.x 写法
    (SimpleNamespace(readOnlyHint=True), True),             # mcp 1.x 写法
    (SimpleNamespace(read_only_hint=False), False),
    (SimpleNamespace(read_only_hint="yes"), False),         # 不是 true 就不算
    (SimpleNamespace(), False),
    (None, False),
])
def test_read_only_is_taken_from_the_servers_annotation(annotations, expect):
    tool = _Tool("t")
    tool.annotations = annotations
    assert mcp_client._declares_read_only(tool) is expect


@pytest.fixture()
def read_only_return(monkeypatch, servers):
    """kiwi 的 search-return 声明只读，search-flight 没声明。"""
    server_tools = dict(mcp_client._server_tools)
    ro = _Tool("search-return")
    ro.annotations = SimpleNamespace(read_only_hint=True)
    server_tools["kiwi"] = [_Tool("search-flight", FLIGHT_SCHEMA), ro]
    monkeypatch.setattr(mcp_client, "_server_tools", server_tools)
    monkeypatch.setattr(mcp_client, "MCP_TOOLS", mcp_client._build_mcp_tools())
    return servers


def _run_in(sess, name, args, ui):
    from src import session, streaming
    session.bind_thread(sess)
    try:
        streaming._execute_tool({"name": name, "args": args, "id": "c1"}, ui)
        return sess.chat_history[-1].content if sess.chat_history else ""
    finally:
        session.unbind_thread()


def _subagent():
    from src import session
    s = session.Session()
    s.is_subagent = True
    s.chat_history = []
    return s


@pytest.mark.parametrize("name, args", [
    ("mcp_kiwi_search_flight", {"flyFrom": "TYO"}),
    ("call_mcp_tool", {"server": "kiwi", "tool": "search-flight", "arguments": {"flyFrom": "TYO"}}),
])
def test_subagent_cannot_call_an_mcp_tool_that_is_not_declared_read_only(read_only_return, name, args):
    from src.subagent import HeadlessUI
    out = _run_in(_subagent(), name, args, HeadlessUI())
    assert out.startswith("已拒绝：子 Agent 只能调用声明了只读的 MCP 工具") and "mcp_kiwi_search_flight" in out
    assert read_only_return["kiwi"].calls == []          # 根本没发到 server


@pytest.mark.parametrize("name, args", [
    ("mcp_kiwi_search_return", {}),
    ("call_mcp_tool", {"server": "kiwi", "tool": "search-return", "arguments": {}}),
])
def test_subagent_may_call_a_read_only_mcp_tool(read_only_return, name, args):
    from src.subagent import HeadlessUI
    out = _run_in(_subagent(), name, args, HeadlessUI())
    assert "search-return 的结果" in out
    assert read_only_return["kiwi"].calls == [("search-return", {})]


def test_subagent_can_still_read_mcp_descriptions(read_only_return):
    from src.subagent import HeadlessUI
    out = _run_in(_subagent(), "describe_mcp_tools", {"server": "kiwi"}, HeadlessUI())
    assert "search-flight" in out


class _DisplayOnlyUI:
    """能显示、没有确认卡（没有 confirm_command）的界面。"""

    def show_message(self, *a, **k):
        pass


def test_without_any_confirmation_ui_mcp_calls_are_refused(read_only_return, monkeypatch):
    from src import session, state
    monkeypatch.setattr(state, "ui_ref", None)
    monkeypatch.setattr(state, "headless_auto_approve", False, raising=False)
    s = session.Session()
    s.chat_history = []
    out = _run_in(s, "mcp_kiwi_search_flight", {"flyFrom": "TYO"}, _DisplayOnlyUI())
    assert out.startswith("已拒绝：现在没有确认界面，不能调用 MCP 工具")
    assert read_only_return["kiwi"].calls == []


def test_headless_auto_approve_lets_mcp_run_without_ui(read_only_return, monkeypatch):
    from src import session, state
    monkeypatch.setattr(state, "ui_ref", None)
    monkeypatch.setattr(state, "headless_auto_approve", True, raising=False)
    s = session.Session()
    s.chat_history = []
    out = _run_in(s, "mcp_kiwi_search_flight", {"flyFrom": "TYO"}, _DisplayOnlyUI())
    assert "search-flight 的结果" in out


def test_main_session_still_goes_through_the_confirmation_card(read_only_return, isolated_memory):
    from src import session
    from src.subagent import HeadlessUI

    class AskUI(HeadlessUI):
        asked = []

        def confirm_command(self, msg, kind="command", tool=""):
            self.asked.append(tool)
            return False, ""

    s = session.Session()
    s.chat_history = []
    ui = AskUI()
    out = _run_in(s, "mcp_kiwi_search_return", {}, ui)
    assert ui.asked == ["mcp_kiwi_search_return"] and out.startswith("已拒绝：用户不允许")


def test_an_unknown_tool_is_not_read_only(read_only_return):
    assert mcp_client.declared_read_only("mcp_nope_x") is False
    assert mcp_client.declared_read_only("mcp_kiwi_search_return") is True
