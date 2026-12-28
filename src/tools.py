"""工具注册表：ALL_TOOLS（发给模型的内置工具和顺序）、TOOL_DISPLAY_NAMES（界面中文名）、
MCP 工具的组装（build_all_tools / get_tool_map）。

工具实现按领域放在各个 tools_*.py，这里不写实现。新增工具：在对应模块里写 @tool，
再在这里导入、加进 ALL_TOOLS 和 TOOL_DISPLAY_NAMES。
"""
from langchain_core.tools import tool

# ══════════════════════════════════════
# 各领域的工具实现（2026-12-14 起按领域拆开）。
# 这里把拆出去的名字原样转出来：现有的 `tools.X`、`from src.tools import X` 照常可用。
# **替换（monkeypatch）要替换到定义它的那个模块**（如 tools_check._run_test_process）——
# 改的是这里的转出名字，实际调用方看不到。
# ══════════════════════════════════════
from .tools_read import (  # noqa: F401  转出给外部 / 测试用
    _READ_MANY_MAX_FILES, _READ_MANY_MAX_CHARS, read_file, read_files, _read_many, _read_one,
    _COUNT_CHUNK_CHARS, _LineWindow, _read_window, _paginate_lines, _BINARY_KINDS, _binary_note,
    list_directory, _clip_search_line, search_in_file, search_files,
)
from .tools_edit import (  # noqa: F401  转出给外部 / 测试用
    _confirm_file_write, _read_pre_raw, _undo_note, _write_failure_result, _locked_write,
    write_file, append_file, _get_indent, _realign_indent, _matched_span_end,
    _locate_edit, edit_file, _EDIT_ECHO_CONTEXT, _EDIT_ECHO_MAX_LINES, _edit_echo, _parse_patch,
    apply_patch,
)
from .tools_exec import (  # noqa: F401  转出给外部 / 测试用
    BLOCKED_COMMANDS, _SECRET_ENV_PARTS, _scrubbed_env, _command_env, run_command,
    _COMMAND_CHANGES_LIST_MAX, _report_command_changes, _run_command, read_background_output, send_input,
    _background_status, list_background_commands, stop_background_command, stop_all_background,
)
from .tools_check import (  # noqa: F401  转出给外部 / 测试用
    _parse_pytest_output, _resolve_python, _evidence_now, _first_lines, _record_run_evidence,
    _TestsStopped, _TEST_STOP_POLL_S, _run_test_process, _register_test_process, _pump_test_output,
    _tests_stopped, run_tests, _run_other_tests, _record_command_test_result, _bundled_ruff,
    _TYPE_ERROR_CODES, _run_code_check, _run_ruff_check, _run_type_check, _CMD_UNQUOTABLE,
    _fill_file_placeholder, _run_check_subprocess, _py_syntax_check, _auto_check_suffix,
    _syntax_hint_suffix, check_code, _check_with_project_tools,
)
from .tools_nav import (  # noqa: F401  转出给外部 / 测试用
    _locate_symbol, _locate_all_symbols, _fmt_jedi_name, _pick_symbol_pos, _non_python_nav_hint,
    find_definition, find_references,
)
from .tools_plan import (  # noqa: F401  转出给外部 / 测试用
    remember, forget, search_chats, get_project_instructions, notify_user, _auto_advance_plan, update_plan,
    _STEP_STATUS_ALIASES, _normalize_step_status, _plan_status_regresses, set_step_status,
)
from .tools_agents import (  # noqa: F401  转出给外部 / 测试用
    spawn_agents, _format_agent_result, _agent_parent, agent_status, message_agent, stop_agent,
)
from .tools_common import (  # noqa: F401  共用底座：外部 / 测试一直按 tools.X 取
    fence,
    _project_cwd, _resolve_path, _subagent_path_rejection, _subagent_command_rejection,
    _mark_current_dirty, _mark_current_check, _shell_cwd, _parse_cd, _norm_vpath, _no_ui_refusal,
)

# 其余领域模块的工具（拆分前就已独立的模块）
from .tools_web import fetch_url, web_search
from .tools_git import (
    git_diff, git_log, git_show, git_status, git_stage, git_unstage, git_commit,
    build_git_write_confirmation,  # noqa: F401  re-export 给 streaming（tools.py 不直接用）
)
from .tools_codemap import code_map, find_tests, related_files
# codemap 私有 helper：test_related_files 直接 import，tools.py 不直接用 → noqa 防 ruff 删
from .tools_codemap import _extract_imports_py, _find_test_files, _module_name_for_py, _module_to_path, _score_test_candidate  # noqa: F401
from .tools_rag import search_knowledge
from .tools_notebook import notebook_edit
from .tools_office import write_excel, edit_excel, write_document, edit_document
from .skills import load_skill
from .tools_window import window_screenshot
from .notebook_run import notebook_run
from .tools_rename import rename_symbol
from .tools_deps import check_dependencies
from .tools_schedule import schedule_task
from .tools_connect import connect_mcp
from .tools_http import http_request
from .tools_git_remote import git_switch, git_push, create_pr, read_pr, review_pr
from .tools_template import fill_template
from .tools_pdf import edit_pdf
from .tools_table import query_table
from .tools_explore import explore
from .tools_code import run_code
from .tools_fs import delete_path, move_path, copy_path, make_directory
from .tools_image import read_image
from .tools_ask import ask_user, propose_plan
from .tools_browser import (
    browser_open, browser_snapshot, browser_find, browser_read_text,
    browser_click, browser_type, browser_console, browser_close, browser_screenshot,
    browser_tabs, browser_press_key, browser_drag,
    browser_click_at, browser_scroll, browser_hover, browser_wait, browser_fill_form,
    browser_navigate, browser_upload, browser_steps,
)

# 导出
ALL_TOOLS = [
    read_file, read_files, write_file, append_file, edit_file, notebook_edit, notebook_run,
    query_table, write_excel, edit_excel, write_document, edit_document, fill_template, edit_pdf, http_request, check_dependencies, schedule_task, connect_mcp,
    delete_path, move_path, copy_path, make_directory,
    list_directory, run_command,
    search_in_file, search_files,
    find_definition, find_references, rename_symbol,
    find_tests, related_files,
    explore, run_code,
    read_image, window_screenshot, load_skill,
    remember, forget, search_chats,
    spawn_agents, agent_status, message_agent, stop_agent,
    update_plan,
    set_step_status,
    get_project_instructions,
    notify_user,
    ask_user,
    propose_plan,
    read_background_output, send_input, list_background_commands, stop_background_command,
    code_map,
    git_diff, git_log, git_show,
    git_status, git_stage, git_unstage, git_commit, git_switch, git_push, create_pr, read_pr, review_pr,
    run_tests, check_code,
    apply_patch,
    fetch_url, web_search,
    search_knowledge,
    browser_open, browser_snapshot, browser_find, browser_read_text,
    browser_click, browser_type, browser_console, browser_close, browser_screenshot,
    browser_tabs, browser_press_key, browser_drag,
    browser_click_at, browser_scroll, browser_hover, browser_wait, browser_fill_form,
    browser_navigate, browser_upload, browser_steps,
]


def build_rag_tools() -> list:
    """知识库（RAG）模式的工具集：只有 search_knowledge。

    纯检索问答——不给文件/命令/git 等编码工具（模型看不见就不会调），
    双保险是 streaming._execute_tool 的 rag_mode 硬拦截。"""
    return [search_knowledge]


@tool(parse_docstring=True)
def describe_mcp_tools(server: str) -> str:
    """列出一个外部工具服务（MCP）有哪些工具，以及每个工具的说明和参数。调用 call_mcp_tool 之前先看这个。

    Args:
        server: 服务名，系统提示「外部工具服务」那一节列出的名字。
    """
    from . import mcp_client
    return mcp_client.describe(server)


@tool(parse_docstring=True)
def call_mcp_tool(server: str, tool: str, arguments: dict) -> str:
    """调用外部工具服务（MCP）的一个工具。工具名和参数先用 describe_mcp_tools 查。

    Args:
        server: 服务名。
        tool: 工具名，describe_mcp_tools 列出的名字。
        arguments: 传给这个工具的参数，按它的参数说明填。
    """
    from . import mcp_client
    return mcp_client.call(server, tool, arguments)


@tool(parse_docstring=True)
def read_mcp(server: str, uri: str = "", prompt: str = "", arguments: dict | None = None) -> str:
    """读外部工具服务（MCP）的一个资源，或者取它的一段提示词。有哪些先用 describe_mcp_tools 看。uri 和 prompt 给一个。

    Args:
        server: 服务名。
        uri: 资源的地址，照 describe_mcp_tools 列出的写；带 {} 的把里面换成要查的。
        prompt: 提示词的名字。
        arguments: 提示词的参数 {"名字": "值"}。
    """
    from . import mcp_client
    return _show_mcp(server, uri or prompt, mcp_client.read(server, uri.strip(), prompt.strip(), arguments))


def _show_mcp(server, what, got):
    """外面来的内容：文字围起来当资料；图片交给看图的那条路；别的只说是什么、多大。"""
    import base64
    if isinstance(got, str):
        return got
    out, picture = [], None
    for text, blob, kind in got:
        if text is not None:
            out.append(text)
            continue
        try:
            raw = base64.b64decode(blob or "")
        except ValueError:
            raw = b""
        ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}.get(kind)
        if ext and picture is None and raw:
            picture = raw, ext
        else:
            out.append(f"（{kind or '类型没写'}，{len(raw)} 字节，不显示）")
    text = "\n".join(out)
    if len(text) > 40_000:
        text = text[:40_000] + f"\n……（一共 {len(text)} 字，只给了前 40000）"
    fenced = fence("mcp-content", text, f"server={server!r} untrusted") if text else ""
    if picture:
        from .tools_image import show_picture
        return show_picture(picture[0], picture[1], f"{server} · {what}", note="\n" + fenced if fenced else "")
    return fenced or "（没有内容）"


# 按需加载的 MCP 服务靠这几个工具查说明、转发调用、读资源（见 mcp_client「按需加载」）
MCP_PROXY_TOOLS = [describe_mcp_tools, call_mcp_tool, read_mcp]


def get_mcp_tools() -> list:
    """延迟导入 MCP 工具列表（mcp_client.init_mcp 后才填充）。"""
    try:
        from .mcp_client import MCP_TOOLS
        return list(MCP_TOOLS)
    except Exception:
        return []


def build_all_tools() -> list:
    """发给模型的工具表：内置工具 + 常驻的 MCP 工具，有按需加载的 MCP 服务时再加两个转发工具。"""
    try:
        from . import mcp_client
        always, on_demand = mcp_client.always_loaded_tools(), mcp_client.on_demand_servers()
    except Exception:
        always, on_demand = [], []
    return ALL_TOOLS + always + (MCP_PROXY_TOOLS if on_demand else [])


def get_tool_map() -> dict:
    """能执行的工具 name→tool 映射（动态，每次调用重新计算）：比发给模型的工具表多——
    按需加载的 MCP 工具不在工具表里，但经 call_mcp_tool 转发、或历史里直接调过，都要认得。"""
    tool_map = {t.name: t for t in ALL_TOOLS + MCP_PROXY_TOOLS}
    for t in get_mcp_tools():
        tool_map[t.name] = t
    # 合并 MCP display names 到 TOOL_DISPLAY_NAMES（运行时注入）
    try:
        from .mcp_client import MCP_DISPLAY_NAMES
        TOOL_DISPLAY_NAMES.update(MCP_DISPLAY_NAMES)
    except Exception:
        pass
    return tool_map


TOOL_DISPLAY_NAMES = {
    "read_file": "📖 读取文件",
    "read_files": "📖 读取多个文件",
    "explore": "🔎 探索代码",
    "run_code": "🧩 批量查看（程序）",
    "read_image": "🖼 读取图片",
    "window_screenshot": "🖥 看窗口",
    "load_skill": "📖 翻开手册",
    "write_file": "✏️ 写入文件",
    "append_file": "📝 追加文件",
    "edit_file": "🪄 精确编辑",
    "notebook_edit": "📓 编辑笔记本",
    "notebook_run": "📓 运行笔记本",
    "query_table": "🧮 查询表格",
    "write_excel": "📊 生成表格",
    "edit_excel": "📊 修改表格",
    "write_document": "📄 生成文档",
    "edit_document": "📄 修改文档",
    "fill_template": "📄 套模板生成",
    "edit_pdf": "📄 拼接 PDF",
    "delete_path": "🗑 删除文件",
    "move_path": "📦 移动/重命名",
    "copy_path": "📄 复制文件",
    "make_directory": "📁 新建目录",
    "list_directory": "📂 列出目录",
    "run_command": "⚡ 执行命令",
    "search_in_file": "🔍 单文件搜索",
    "search_files": "🌐 跨文件搜索",
    "find_definition": "🔎 跳转定义",
    "find_references": "🔗 查找引用",
    "rename_symbol": "🏷️ 改名",
    "find_tests": "🧪 查找测试",
    "related_files": "📁 关联文件",
    "remember": "🧠 记住事实",
    "forget": "🗑️ 遗忘记忆",
    "search_chats": "💬 找以前的对话",
    "spawn_agents": "🤖 并行子 Agent",
    "update_plan": "📋 更新计划",
    "set_step_status": "📍 更新步骤",
    "read_background_output": "📋 读取后台输出",
    "send_input": "⌨️ 给后台命令输入",
    "list_background_commands": "📋 列出后台命令",
    "stop_background_command": "⏹ 停止后台命令",
    "code_map": "🗺 代码地图",
    "git_diff": "🔀 查看改动",
    "git_log": "📜 提交历史",
    "git_show": "🧾 查看提交",
    "git_status": "📌 Git 状态",
    "git_stage": "➕ 暂存文件",
    "git_unstage": "➖ 取消暂存",
    "git_commit": "✅ 创建提交",
    "git_switch": "🌿 切换分支",
    "git_push": "⬆️ 推送",
    "create_pr": "🔀 开 PR",
    "review_pr": "💬 写评审意见",
    "read_pr": "🔀 查看 PR",
    "http_request": "📡 发送请求",
    "check_dependencies": "🛡️ 查依赖漏洞",
    "schedule_task": "⏰ 定时任务",
    "connect_mcp": "🔌 外部工具服务",
    "run_tests": "🧪 跑测试",
    "check_code": "🔎 代码检查",
    "apply_patch": "📦 批量补丁",
    "fetch_url": "🌐 抓取网页",
    "web_search": "🔍 网络搜索",
    "search_knowledge": "📚 知识库检索",
    "get_project_instructions": "📜 项目规则",
    "browser_open": "🌐 浏览器打开",
    "browser_navigate": "🌐 浏览器后退 / 前进 / 刷新",
    "browser_upload": "🌐 浏览器上传文件",
    "browser_snapshot": "🌐 浏览器快照",
    "browser_find": "🌐 浏览器找元素",
    "browser_read_text": "🌐 浏览器读正文",
    "browser_click": "🌐 浏览器点击",
    "browser_click_at": "🌐 浏览器坐标点击",
    "browser_type": "🌐 浏览器输入",
    "browser_fill_form": "🌐 浏览器填表",
    "browser_press_key": "🌐 浏览器按键",
    "browser_drag": "🌐 浏览器拖拽",
    "browser_steps": "🌐 浏览器连做几步",
    "browser_scroll": "🌐 浏览器滚动",
    "browser_hover": "🌐 浏览器悬停",
    "browser_wait": "🌐 浏览器等待",
    "browser_console": "🌐 浏览器控制台",
    "browser_screenshot": "🌐 浏览器截图",
    "browser_tabs": "🌐 浏览器标签",
    "browser_close": "🌐 关闭浏览器",
    "describe_mcp_tools": "🔌 查看 MCP 服务",
    "read_mcp": "🔌 读 MCP 资源",
    "ask_user": "🙋 问你",
    "propose_plan": "📋 方案",
}


TOOL_MAP = get_tool_map()
