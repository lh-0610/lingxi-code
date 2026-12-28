"""全流式调用 + 工具执行。

- `_extract_usage`: 从累积的 AIMessageChunk 提取 token 用量
- `_stream_with_tools`: 边出 chunk 边显示 + 收集 tool_calls + 解析思考过程
- `_execute_tool`: 执行单个工具调用，把结果回写到 chat_history
"""
import json
import os
import queue as _queue
import re
import time
import threading as _threading
import uuid

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

from . import state
from . import debug_log
from .paths import logger
from .models import MODEL_LIST, current_model_supports_vision
from .content_blocks import is_text_block, is_think_block, block_text, block_thinking
from .tool_images import has_images
from .tools import TOOL_DISPLAY_NAMES, build_git_write_confirmation, get_tool_map
from .limits import (
    COMPACTION_SUMMARY_MAX_CHARS,
    CONTEXT_TRIM_TOKENS_DEFAULT,
    HISTORY_KEEP_RECENT,
    HISTORY_SAFETY_MARGIN,
    HISTORY_TOKEN_BUDGET,
    MAX_HISTORY_BUDGET,
    STREAM_RETRY_ATTEMPTS,
    TOOL_RESULT_EVICT_KEEP_RECENT,
    TOOL_RESULT_EVICT_MIN_CHARS,
    TOOL_RESULT_EVICT_PREVIEW_CHARS,
    TOOL_RESULT_HARD_CAP_CHARS,
    TOOL_RESULT_HARD_CAP_HEAD,
    TOOL_RESULT_HARD_CAP_TAIL,
    TOOL_RESULT_PREVIEW_CHARS,
)
from .images import (
    _normalize_image_blocks_for_current_model,
    _strip_images_in_followup_rounds,
    _strip_images_for_text_only_model,
    _strip_reasoning_for_deepseek,
)


# run_command 交了脚本（stdin）时，工具卡参数里命令和脚本之间的分隔：换行 + U+2063（不可见分隔符，
# 不算空白、也不算换行，strip / splitlines 都不会动它）。只在界面里用（ui/message_view 的工具卡）。
SCRIPT_MARK = "\n\u2063"


def describe_tool_call(name: str, args: dict) -> tuple[str, str]:
    """工具调用在界面上的（显示名, 参数摘要）。实时执行和重绘历史共用，两边画出来一致。"""
    try:
        return _describe_tool_call(name, args if isinstance(args, dict) else {})
    except (TypeError, ValueError, AttributeError, KeyError, IndexError):          # 模型把参数的类型写错了（paths=5）：参数对不对由工具自己说，不能在这里断掉整轮
        return TOOL_DISPLAY_NAMES.get(name, f"🔧 {name}"), " ".join(str(args).split())[:200]


def _describe_tool_call(name: str, args: dict) -> tuple[str, str]:
    display_name = TOOL_DISPLAY_NAMES.get(name, f"🔧 {name}")
    if name == "run_code":
        code_lines = str(args.get("code") or "").strip().splitlines()
        detail = str(args.get("description") or "").strip() or (code_lines[0][:80] if code_lines else "")
    elif name == "explore":
        who = f"「{args['agent']}」" if args.get("agent") else ""
        detail = f"{who}{str(args.get('question', ''))[:80]}（{args.get('thoroughness', 'medium')}）"
    elif name == "read_files":
        detail = "、".join(str(p) for p in (args.get("paths") or []))
    elif name == "query_table":
        files, sql = args.get("paths") or [], " ".join(str(args.get("sql") or "").split())
        detail = "、".join(str(p) for p in (files if isinstance(files, list) else [files])) + (f" · {sql}" if sql else "")
    elif name in ("read_file", "write_file", "append_file", "edit_file", "delete_path"):
        detail = args.get("path", "")
    elif name == "notebook_edit":
        detail = f"{args.get('path', '')} · 第 {args.get('cell', '?')} 格 · {args.get('mode') or 'replace'}"
    elif name in ("write_excel", "write_document"):
        detail = args.get("path", "")
    elif name in ("edit_excel", "edit_document"):
        n = len(args.get("changes") or []) if isinstance(args.get("changes"), list) else 0
        detail = f"{args.get('path', '')}" + (f" · {n} 处改动" if n else "")
    elif name == "fill_template":
        detail = " → ".join(str(args[k]) for k in ("template", "output") if args.get(k)) + (f" · 数据 {args['data']}" if args.get("data") else "")
    elif name == "notebook_run":
        detail = str(args.get("path", "")) + (f" · 到第 {args['cell']} 格" if args.get("cell") else "")
    elif name == "load_skill":
        detail = str(args.get("name", "")) + (f" / {args['file']}" if args.get("file") else "")
    elif name == "window_screenshot":
        detail = str(args.get("title") or "这个会话起的程序")
    elif name == "send_input":
        detail = f"{args.get('bg_id', '')} ← {str(args.get('text') or '')[:80]!r}"
    elif name == "rename_symbol":
        detail = f"{args.get('name', '')} → {args.get('new_name', '')}（{args.get('path', '')}）"
    elif name == "http_request":
        detail = f"{str(args.get('method') or 'GET').upper()} {args.get('url', '')}"
    elif name == "schedule_task":
        detail = {"list": "看有哪些", "create": "新建", "update": "修改", "delete": "删除"}.get(args.get("action"), "") + " ".join(f" {args[k]}" for k in ("name", "task_id") if args.get(k))
    elif name == "connect_mcp":
        detail = {"list": "看有哪些", "add": "添加", "remove": "删除", "login": "登录"}.get(args.get("action"), "") + (f" {args['name']}" if args.get("name") else "")
    elif name == "check_dependencies":
        detail = str(args.get("path") or "整个项目")
    elif name == "edit_pdf":
        files = list(dict.fromkeys(os.path.basename(str(p.get("file", ""))) for p in args.get("parts") or [] if isinstance(p, dict)))
        detail = "、".join(files[:4]) + ("…" if len(files) > 4 else "") + f" → {args.get('output', '')}"
    elif name == "read_image":
        detail = args.get("path", "")
        if str(args.get("pages") or "").strip():
            part = str(args["pages"]).strip()[:20]
            detail += f" {part}" if ":" in part or "：" in part else f" 第 {part} 页"          # 视频写的是时间段
        if str(args.get("question") or "").strip():
            detail += f"（{str(args['question']).strip()[:60]}）"
    elif name in ("move_path", "copy_path"):
        detail = f"{args.get('source', '')} → {args.get('destination', '')}"
    elif name == "make_directory":
        detail = args.get("path", "")
    elif name == "list_directory":
        detail = args.get("path", ".")
    elif name == "run_command":
        detail = args.get("command", "")
        if str(args.get("stdin") or "").strip():
            # 头部只露命令（python -），展开看交进去的整段脚本。中间夹 SCRIPT_MARK：工具卡据此
            # 分清哪段是命令、哪段是脚本（命令本身也可能多行，不能按第一个换行切）
            detail = f"{detail}{SCRIPT_MARK}{args['stdin']}"
    elif name == "run_tests":
        # 原来走通用的参数 JSON：只给了 timeout 时头部就剩一个「900」，看不出跑的是什么
        detail = str(args.get("path") or "").strip() or "全部"
        if str(args.get("k") or "").strip():
            detail += f"，筛选 {str(args['k']).strip()}"
    elif name == "fetch_url":
        # 只给网址：通用的参数串会把 max_chars 也带出来（「打开网页 https://… 12000」）
        detail = str(args.get("url") or "")
    elif name == "web_search":
        detail = str(args.get("query") or "")
    elif name == "call_mcp_tool":
        # 显示成被转发的那个工具，和直接调 MCP 工具时一样（mcp_client 的显示名也是这个格式）
        display_name = f"🔌 {args.get('tool', '')}（{args.get('server', '')}）"
        detail = _pretty_args(args.get("arguments") or {})
    elif name == "read_mcp":
        detail = f"{args.get('server', '')} · {args.get('uri') or args.get('prompt') or ''}"
    elif name == "describe_mcp_tools":
        detail = str(args.get("server") or "")
    elif name == "propose_plan":
        detail = str(args.get("title") or "").strip()[:24]     # 工具行只放标题，方案正文在卡上
    elif name == "ask_user":
        # 题目短名（答完以后 _execute_tool 换成「短名 → 答案」）；通用参数串会把整套选项铺在头上
        from .tools_ask import normalize, summary
        questions, _ = normalize(args.get("questions") or [])
        detail = summary(questions) if questions else ""
    elif name == "browser_steps":
        # 一行写成「点击「下一张」→ 按 Escape → 等「已领取」」，通用参数串会把每步的 JSON 铺开
        from .tools_browser import steps_summary
        detail = steps_summary(args.get("steps") or [])
    elif name == "browser_fill_form":
        # 通用参数串会把几百个字段整段铺在头上
        n = len(args.get("fields") or [])
        detail = f"{n} 个字段" + (f"（frame {args['frame']}）" if args.get("frame") else "")
    elif name == "search_in_file":
        detail = f"{args.get('path', '')} → '{args.get('keyword', '')}'"
    elif name == "apply_patch":
        # 一行摘要是补丁涉及的文件（原来是参数 JSON 的第一行「*** Begin Patch」，看不出改了啥）；
        # 补丁全文放在后面几行，展开看
        patch = str(args.get("patch") or "")
        files = []
        for ln in patch.splitlines():
            for mark in ("*** Update File:", "*** Add File:", "*** Delete File:"):
                if ln.strip().startswith(mark):
                    f = ln.strip()[len(mark):].strip()
                    if f and f not in files:
                        files.append(f)
        detail = "、".join(files) or "补丁"
        if patch.strip():
            detail += "\n" + patch.strip()
    else:
        detail = _pretty_args(args)
    return display_name, detail


def describe_edit_stats(name: str, args: dict) -> str:
    """改文件类工具在界面上那一行右边的增删行数（「编辑 app.js +12 −3」）。

    工具本身不返回这个，按参数算：edit_file 比对新旧两段（真实的行级差异，不是两段各多少行）；
    apply_patch 数补丁里的 +/- 行；append_file 追加了多少行。replace_all 的编辑不知道替换了几处、
    write_file 不知道原文件多少行——这两种不报「+N」，免得把整文件覆盖说成新增（write_file 只报
    写了多少行）。算不出来返回空串。"""
    import difflib
    try:
        if name == "edit_file":
            if args.get("replace_all"):
                return ""
            old = str(args.get("old_string") or "").splitlines()
            new = str(args.get("new_string") or "").splitlines()
            added = removed = 0
            for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
                if tag in ("replace", "delete"):
                    removed += i2 - i1
                if tag in ("replace", "insert"):
                    added += j2 - j1
        elif name == "append_file":
            added, removed = len(str(args.get("content") or "").splitlines()), 0
        elif name == "apply_patch":
            added = removed = 0
            for line in str(args.get("patch") or "").splitlines():
                if line.startswith("+") and not line.startswith("+++"):
                    added += 1
                elif line.startswith("-") and not line.startswith("---"):
                    removed += 1
        elif name == "write_file":
            n = len(str(args.get("content") or "").splitlines())
            return f"{n} 行" if n else ""
        else:
            return ""
    except Exception:
        return ""
    parts = ([f"+{added}"] if added else []) + ([f"−{removed}"] if removed else [])
    return " ".join(parts)


def _pretty_args(args) -> str:
    """把工具参数 dict 美化成多行 JSON（给 UI 展示用，非合法 JSON）。

    json.dumps(indent=2) 只让 JSON 结构换行，但字符串值里的【真换行符】会被
    转义成字面 "\\n" 压成一行（如 sequentialthinking 的 thought 长文本）。展示
    时把这些换行还原成真换行，更好读。

    坑：不能无脑 replace("\\n")——Windows 路径 `C:\\name`（dumps 后是 `C:\\\\name`）
    里的反斜杠会被误伤。先用占位符保护字面双反斜杠，再还原换行/制表，最后把
    双反斜杠还原成单个（展示一个反斜杠即可）。
    """
    import json as _json
    try:
        text = _json.dumps(args, indent=2, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(args)
    return (
        text.replace("\\\\", "\x00")   # 保护字面反斜杠
            .replace("\\n", "\n")      # 字符串值内换行 → 真换行
            .replace("\\t", "\t")      # 制表
            .replace("\x00", "\\")     # 还原：字面反斜杠展示成单个
    )


# 这些工具在执行过程中会自己把进度/输出 push 到 UI（边跑边显示），
# `_execute_tool` 完成后不再二次 display 工具结果，避免重复
STREAMING_TOOLS = {"run_command"}
# 这几个能把网页下载下来：取的正好是浏览器里开着的页面时，结果后面提一句用浏览器工具看
_OPEN_PAGE_NOTE_TOOLS = {"run_command", "run_code", "fetch_url"}


# Plan mode 下允许调用的"只读"工具白名单。AI 若试图调其它工具会被 _execute_tool 拦
PLAN_MODE_READONLY_TOOLS = {
    "read_file", "read_files", "explore", "run_code", "list_directory", "search_in_file", "search_files",
    "remember", "forget",  # 记笔记不该被 Plan 拦
    "search_chats",  # 翻这个项目以前的对话：只读
    "update_plan",  # 列计划是 Plan 模式的核心动作
    "set_step_status",  # 更新单步状态是 Plan 模式的核心动作
    "notify_user",  # 通知用户不该被 Plan 拦
    "ask_user",  # 问用户选哪个方案正是 Plan 模式该做的
    "propose_plan",  # 把方案交给用户批：Plan 模式的收尾，批准了才切 Act
    "read_background_output", "list_background_commands",  # 读后台输出也算只读
    "stop_agent",  # 停掉子 Agent 不改项目。agent_status 不在这里：它收回时会把改动合并进项目
    "code_map",  # 代码地图只读扫描
    "query_table",  # 用 SQL 查 Excel / CSV：读进内存的库里查，只放行 SELECT
    "describe_mcp_tools",  # 只是查 MCP 工具的说明，不调用它们
    "load_skill",  # 读操作手册
    "read_pr",  # 看 PR 的状态和评论
    "git_diff", "git_log", "git_show", "git_status",  # 只读 git：只看 diff/log/show/status，绝不碰 commit/add/push
    # 注意 `check_code` **不在**这份白名单里：配了 config 的 `check_command` 之后它就执行
    # 那条命令，那是用户配的任意命令，无法保证只读（`_run_code_check` 先判 check_command、
    # 再判扩展名，所以 Python 文件同样走它，不限于非 Python 项目）；非 Python 文件跑项目自己的
    # 构建工具（cargo check 会跑 build.rs，Maven / Gradle 会跑构建脚本，都是项目代码）。名字听起来
    # 像"检查"不代表它只读——同理 `run_tests` 起的是项目自己的测试代码，也不在这里。
    "fetch_url",  # 抓取网页只读
    "web_search",  # 网络搜索只读
    "read_image",  # 读图只读（视觉模型识别成文本，网络外发同 web_search）
    "search_knowledge",  # 知识库语义检索只读
    "find_definition", "find_references",  # jedi 代码导航，只读分析
    "find_tests", "related_files",  # 测试发现 / 关联文件，只读分析
    "get_project_instructions",  # 读取项目规则文件，只读
    # 浏览器只读五件套：开页/快照/找元素/读正文/读控制台都不改页面状态。
    # browser_click / browser_type 是动作，**不在**这里（Plan 拦下）；browser_close 改状态也不在
    "browser_open", "browser_snapshot", "browser_find", "browser_read_text", "browser_console",
    "browser_navigate",  # 后退 / 前进 / 刷新：同 browser_open，只换页面、不改页面数据
    "browser_screenshot",  # 截图交识别模型：只读页面（滚动到 ref 不改页面数据），网络外发同 read_image
    "browser_tabs",  # 列 / 切 / 关标签：不改页面数据（关标签同关浏览器，只清本地浏览状态）
    "browser_scroll", "browser_hover", "browser_wait",  # 滚动 / 悬停 / 等待：只读，不改页面数据
}


# 个别工具被 Plan 拦下时，给模型一句**针对性**的说明。
# 通用文案只说"只能用只读工具"，模型看到 `check_code` 被拦会以为是误判（它确实像只读），
# 于是换个花样再试一次（比如用 run_command 跑 ruff）。点明原因 + 指明出路才能止住。
_PLAN_REJECT_NOTES = {
    "check_code": (
        "Plan 模式只进行调研；执行代码检查请切换到 Act 模式。"
        "（配置了 check_command 时它就执行那条命令——任何文件都走，不限于非 Python 项目；"
        "其它语言跑项目的构建工具（cargo / Maven / Gradle 会执行项目的构建脚本）——"
        "属于执行命令、不保证只读。）"
        "不要自行改模式，也不要改用别的工具跑等价的检查命令——"
        "把需要做哪些检查写进方案里，由用户切到 Act 后再执行。"
    ),
    "browser_click": (
        "Plan 模式只调研：浏览器点击会改页面状态（可能提交表单/触发写操作）。"
        "可以用 browser_open / browser_snapshot / browser_find / browser_read_text 看页面，"
        "把要点什么、预期什么结果写进方案，由用户切到 Act 后再操作。"
    ),
    "browser_click_at": (
        "Plan 模式只调研：按坐标点击和 browser_click 一样会改页面状态（可能提交表单/触发写操作）。"
        "可以用 browser_screenshot(locate=True) 看位置、把要点哪里写进方案，由用户切到 Act 后再操作。"
    ),
    "browser_type": (
        "Plan 模式只调研：浏览器输入会改页面状态（回车还可能提交表单）。"
        "可以用只读的浏览器工具看页面，把要填什么写进方案，由用户切到 Act 后再操作。"
    ),
    "browser_fill_form": (
        "Plan 模式只调研：浏览器填表会改页面状态。"
        "可以用只读的浏览器工具看页面，把每个字段要填什么写进方案，由用户切到 Act 后再操作。"
    ),
    "browser_press_key": (
        "Plan 模式只调研：浏览器按键会改页面状态（回车还可能提交表单）。"
        "可以用只读的浏览器工具看页面，把要按什么写进方案，由用户切到 Act 后再操作。"
    ),
    "browser_steps": (
        "Plan 模式只调研：连做几步里的点击、输入、按键会改页面状态。"
        "可以用只读的浏览器工具看页面，把要做的步骤写进方案，由用户切到 Act 后再操作。"
    ),
    "browser_drag": (
        "Plan 模式只调研：浏览器拖拽会改页面状态。"
        "可以用只读的浏览器工具看页面，把要拖什么写进方案，由用户切到 Act 后再操作。"
    ),
}


# 遥控 safe_readonly 模式的敏感文件黑名单（内置默认，用户可在 config 追加）。
# 命中则远程禁止读取，防 config 密钥 / 长期记忆 / 角色配置等隐私外流到 Telegram。
_DEFAULT_REMOTE_BLOCK = {
    "config.json", "config.example.json",
    ".env", ".env.local",
    "long_term_memory.json", "role_config.json",
    "ui_prefs.json", "theme_config.json",
}
_DEFAULT_REMOTE_BLOCK_SUFFIX = (".key", ".pem", ".pfx", ".keystore")


def _hits_remote_blocklist(path: str) -> bool:
    """路径 basename 是否命中遥控敏感黑名单（内置 + config 追加）。大小写不敏感。"""
    if not path:
        return False
    from .config import REMOTE_BLOCKLIST
    base = os.path.basename(str(path)).lower()
    names = _DEFAULT_REMOTE_BLOCK | {n.lower() for n in (REMOTE_BLOCKLIST or [])}
    if base in names:
        return True
    return any(base.endswith(s) for s in _DEFAULT_REMOTE_BLOCK_SUFFIX)


# 会话长度阈值现在【按模型】算（见 _current_history_budget：窗口 − 输出预留 − 余量，再夹
# MAX_HISTORY_BUDGET 上限）。超阈值先回收旧工具结果(M2)、再 LLM 压缩中段(保留首条 system +
# 最近 KEEP_RECENT 条)。HISTORY_TOKEN_BUDGET(80K) 现仅作预算计算出错时的兜底默认。
def _history_has_image_blocks(messages) -> bool:
    for msg in messages or []:
        content = getattr(msg, "content", None)
        if not isinstance(content, list):
            continue
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") in ("image", "image_url"):
                return True
    return False


def _normalize_nonleading_system_messages(messages):
    """把历史中段的 SystemMessage 转成内部 HumanMessage。

    Anthropic 允许开头有连续 system 消息，但拒绝 human/assistant/tool 消息之后
    再出现 system。旧会话可能已经保存过这种消息；这里只清洗发送副本，不修改
    state.chat_history。
    """
    normalized: list = []   # 异质：SystemMessage / HumanMessage / 透传的原消息都进这里
    seen_non_system = False
    for msg in messages or []:
        if isinstance(msg, SystemMessage):
            if seen_non_system:
                normalized.append(HumanMessage(
                    content=f"[内部系统指令]\n{msg.content or ''}"
                ))
            else:
                normalized.append(msg)
            continue
        seen_non_system = True
        normalized.append(msg)
    return normalized


_INTERRUPTED_PLACEHOLDER = (
    "应用恢复提示：未取得执行结果（这次调用被中断，不代表执行成功或失败）。"
    "如仍需要，请先核对现场，不要直接重复这个操作。")


def _sanitize_tool_pairs(messages):
    """保证发给 API 的历史里 tool_use 必配 tool_result（Anthropic / MiMo 硬性要求）。

    停止生成 / 删除会话 / 历史压缩都可能留下"AIMessage 有 tool_call 但缺对应
    ToolMessage"（或反之的孤儿 ToolMessage），原样发出去会 400
    （tool_use ids must have corresponding tool_result）。这里统一兜底：
      - AIMessage 的某个 tool_call 没人应答 → 紧跟其后补一条占位 ToolMessage
      - 没有对应 tool_use 的孤儿 ToolMessage（如压缩把 tool_use 压走了）→ 丢弃
    只清洗发送副本，不动 state.chat_history。一处兜住停止/删除/压缩的悬空块。
    """
    from langchain_core.messages import AIMessage, ToolMessage

    def _tcid(tc):
        return tc.get("id") if isinstance(tc, dict) else getattr(tc, "id", None)

    valid_ids = set()
    answered = set()
    for m in messages or []:
        if isinstance(m, AIMessage):
            for tc in (getattr(m, "tool_calls", None) or []):
                if _tcid(tc):
                    valid_ids.add(_tcid(tc))
        elif isinstance(m, ToolMessage) and getattr(m, "tool_call_id", None):
            answered.add(m.tool_call_id)

    out = []
    for m in messages or []:
        if isinstance(m, ToolMessage):
            if getattr(m, "tool_call_id", None) in valid_ids:
                out.append(m)          # 有对应 tool_use 才保留
            continue                   # 否则丢弃孤儿 result
        out.append(m)
        if isinstance(m, AIMessage):
            for tc in (getattr(m, "tool_calls", None) or []):
                tid = _tcid(tc)
                if tid and tid not in answered:
                    # 措辞不能冒充工具真的返回了什么："无结果"会被读成"执行了、没输出"，
                    # 而这里只知道没拿到结果——可能执行了，也可能没有。
                    out.append(ToolMessage(content=_INTERRUPTED_PLACEHOLDER, tool_call_id=tid))
                    answered.add(tid)   # 防同一 id 重复补
    return out


_STOP_POLL_S = 0.2   # 等模型 / 等重试时多久看一次停止标志


def _stoppable_stream(llm_with_tools, messages):
    """在旁路线程里拉流，本线程每 _STOP_POLL_S 秒看一次停止标志。

    模型迟迟不回 chunk 时（服务端卡住，请求超时是 30 分钟），worker 卡在网络读上，
    停止标志要等下一个 chunk 到了才看得到：停止后转圈一直走秒，旧 worker 不退，
    下一条消息排队 15 秒就放弃。拉流放到旁路线程后，停止时 worker 立刻返回；
    旁路线程等到下一个 chunk 或请求结束，自己关掉连接退出，拿到的东西都丢掉。
    """
    from . import paths as _paths, session as _session
    sess = _session.current_session()
    data_root = _paths.get_data_dir()
    inbox = _queue.Queue()
    abandoned = _threading.Event()

    def _pump():
        # 和 worker 绑同一个会话和数据根：模型调用里读到的 state 得是这条会话的
        _session.bind_thread(sess)
        _paths.set_data_dir(data_root)
        gen = None
        try:
            gen = llm_with_tools.stream(messages)
            for chunk in gen:
                if abandoned.is_set():
                    break
                inbox.put(("chunk", chunk))
            inbox.put(("end", None))
        except BaseException as exc:
            inbox.put(("error", exc))
        finally:
            close = getattr(gen, "close", None)
            if close is not None:
                try:
                    close()   # 生成器收尾时关掉 HTTP 响应
                except Exception:
                    pass
            _paths.set_data_dir(None)
            _session.unbind_thread()

    _threading.Thread(target=_pump, name="llm-stream", daemon=True).start()
    try:
        while True:
            try:
                kind, item = inbox.get(timeout=_STOP_POLL_S)
            except _queue.Empty:
                if state.stop_flag:
                    return
                continue
            if kind == "chunk":
                yield item
            elif kind == "error":
                raise item
            else:
                return
    finally:
        abandoned.set()


def _sleep_unless_stopped(delay: float) -> bool:
    """退避等待，期间停止了就提前返回 False。"""
    for _ in range(max(1, int(delay / _STOP_POLL_S))):
        if state.stop_flag:
            return False
        time.sleep(min(_STOP_POLL_S, delay))
    return not state.stop_flag


def _stream_chunks_with_retry(llm_with_tools, messages, ui=None):
    """流式请求；开始吐 chunk 之前的失败按**错误类别**决定怎么办（见 llm_errors）。

    已经吐过 chunk 就直接抛：此时 UI 上已经显示了半截回复，重试会让内容重复。
    上下文溢出转成 ContextOverflowError 抛出，由 agent 主循环压缩后重发——在这里
    原样退避重试是纯粹的浪费，必然再溢出。
    停止时（等模型或等重试期间）不吐 chunk 直接结束，和收到 chunk 后再停一样处理。
    """
    from .llm_errors import ContextOverflowError, CONTEXT_OVERFLOW, classify, retry_plan
    for attempt in range(STREAM_RETRY_ATTEMPTS):
        yielded = False
        try:
            for chunk in _stoppable_stream(llm_with_tools, messages):
                yielded = True
                yield chunk
            return
        except Exception as exc:
            if yielded or state.stop_flag:
                raise
            kind = classify(exc)
            if kind == CONTEXT_OVERFLOW:
                logger.warning(f"模型报告上下文溢出，转交压缩重试: {exc}", exc_info=True)
                raise ContextOverflowError(str(exc)) from exc
            should_retry, delay, reason = retry_plan(exc, attempt, STREAM_RETRY_ATTEMPTS)
            if not should_retry:
                logger.warning(f"模型请求失败，不再重试（{kind}）：{reason}", exc_info=True)
                if ui is not None and kind == "auth":
                    try:
                        ui.show_message(f"\n❌ {reason}\n", "tool_result")
                    except Exception:
                        pass
                raise
            logger.warning(
                f"{reason}（{kind}），{delay:.1f}s 后重试（{attempt + 1}/{STREAM_RETRY_ATTEMPTS}）",
                exc_info=True)
            if ui is not None:
                try:
                    ui.show_message(f"\n⚠️ {reason}，{delay:.1f}s 后自动重试...\n", "tool_result")
                except Exception:
                    pass
            if not _sleep_unless_stopped(delay):
                return


_CJK_CHARS = re.compile(r"[　-鿿가-힯＀-￯]")


# 系数来自真实用量（2026-11-24）：8 次运行、120 多轮，服务商报的输入 token 对会话文件重建出的
# 每轮历史拟合，得中日韩 0.91 token / 字、其余 0.242 token / 字符（约 4.1 字符一个）、每轮固定
# 约 1.36 万（就是工具定义，见 _tools_overhead_tokens），误差 ±8%。都往偏多的方向留一点。
_CJK_TOKENS_PER_CHAR = 0.95
_OTHER_TOKENS_PER_CHAR = 0.26


def _text_tokens(text: str) -> float:
    """中日韩字符 ≈ 0.95 token / 字，其余（代码、英文、空白）≈ 0.26 token / 字符。

    以前统一按 0.7 算：中文合适，代码却高估两倍多——读了几个源文件，实际十万出头的上下文就被
    当成超了 20 万的预算，旧的读文件结果被回收成存根，模型只好一遍遍重读同一个文件（评测 011
    里 models.py 一次任务读了 19 遍）。后来改成 0.8 / 0.3，真实用量一对仍是代码估高约四分之一、
    中文估低约一成；按拟合值改，两种都往偏多的方向留一点，宁可早一点回收也不撑爆窗口。"""
    if not text:
        return 0.0
    cjk = len(_CJK_CHARS.findall(text))
    return cjk * _CJK_TOKENS_PER_CHAR + (len(text) - cjk) * _OTHER_TOKENS_PER_CHAR


# 工具名的组合 → 这份工具表占多少 token。几个会话的工具表可以不一样（知识库会话只带查资料的、只读子 Agent 带得少），各记各的：
# 只记最后算的那一份的话，两个会话同时在跑时一个刚更新、另一个接着读，读到的是别人的数，来回切还每次重算
_TOOLS_OVERHEAD: dict = {}


def _bound_tools() -> list:
    """当前会话发给模型的那份工具表（知识库模式 / 只读子代理绑的少），和 agent.resolve_bound_llm 同一判据。"""
    from . import session as _session
    from .tools import build_all_tools, build_rag_tools
    sess = _session.current_session()
    if getattr(sess, "rag_mode", False):
        return build_rag_tools()
    tools = build_all_tools()
    allowed = getattr(sess, "allowed_tools", None)
    return [t for t in tools if t.name in allowed] if allowed else tools


def _tools_overhead_tokens() -> int:
    """每次请求都带着的工具定义（function schema）有多少 token：消息估算里不含它，可它占窗口、
    算钱。实测内置 53 个工具约 1.1 万，加上 MCP 工具，和拟合出的「每轮固定约 1.36 万」对得上。
    按当前会话实际绑定的那份算，按工具名缓存。算不出来返回 0。"""
    try:
        import json
        from langchain_core.utils.function_calling import convert_to_openai_tool
        tools = _bound_tools()
        key = tuple(sorted(t.name for t in tools))
        tokens = _TOOLS_OVERHEAD.get(key)
        if tokens is None:
            schema = json.dumps([convert_to_openai_tool(t) for t in tools], ensure_ascii=False)
            tokens = int(_text_tokens(schema))
            if len(_TOOLS_OVERHEAD) >= 16:               # MCP 工具增减会让组合变多：不让它一直涨
                _TOOLS_OVERHEAD.clear()
            _TOOLS_OVERHEAD[key] = tokens
        return tokens
    except Exception:
        return 0


def _estimate_tokens(messages) -> int:
    """粗估 token 数，不引外部库（tiktoken）：中文和代码分开算（见 _text_tokens）。
    多模态 image block 估 1000 token / 张，其它非 text block 估 200 token。"""
    total = 0.0
    for msg in messages:
        content = getattr(msg, "content", "") or ""
        if isinstance(content, str):
            total += _text_tokens(content)
        elif isinstance(content, list):
            for blk in content:
                if isinstance(blk, dict):
                    bt = blk.get("type")
                    if bt == "text":
                        total += _text_tokens(blk.get("text", "") or "")
                    elif bt in ("image", "image_url"):
                        total += 1000
                    elif bt == "thinking":
                        total += _text_tokens(blk.get("thinking", "") or "")
                    elif bt == "reasoning" and block_thinking(blk):
                        # 回传的思考原文服务端照算输入（DeepSeek 实测），按字数算，不能按 200 估
                        total += _text_tokens(block_thinking(blk))
                    else:
                        total += 200
        # tool_calls 里的 args
        tcs = getattr(msg, "tool_calls", None) or []
        for tc in tcs:
            if isinstance(tc, dict):
                total += _text_tokens(str(tc.get("args", {})))
    return int(total)


def _maybe_trim_history(messages, budget=HISTORY_TOKEN_BUDGET, keep_recent=HISTORY_KEEP_RECENT):
    """估算 token 超阈值就裁中段，保留 system + 最近 keep_recent 条。

    返回 (新 messages, dropped_count)。dropped_count > 0 表示真的裁了。
    被裁掉的中段会被替换成一条 SystemMessage 占位 "[已自动裁剪 N 条旧消息]"，
    让 AI 知道历史里有空白，不会因为缺失上下文困惑。
    """
    from langchain_core.messages import SystemMessage as _SM
    est = _estimate_tokens(messages)
    if est <= budget:
        return messages, 0
    if len(messages) <= keep_recent + 1:
        return messages, 0  # 实在裁不动了

    has_system = bool(messages) and isinstance(messages[0], _SM)
    head = messages[:1] if has_system else []
    tail = messages[-keep_recent:]
    # 去重：head 可能跟 tail 头一条重合（极端短历史）
    if head and head[0] in tail:
        tail = [m for m in tail if m is not head[0]]
    dropped = len(messages) - len(head) - len(tail)
    if dropped <= 0:
        return messages, 0
    placeholder = _SM(
        content=f"[历史已自动裁剪：跳过中间 {dropped} 条消息以控制上下文长度。"
        f"如需查阅，请在 UI 上滚动查看完整对话。]"
    )
    return head + [placeholder] + tail, dropped


# ── 会话历史压缩（Compaction）──
# 超 token 预算时把中段旧消息总结成一条摘要，替代直接丢弃。


def _cap_oversized_tool_results(
    messages,
    budget=HISTORY_TOKEN_BUDGET,
    cap=TOOL_RESULT_HARD_CAP_CHARS,
    head=TOOL_RESULT_HARD_CAP_HEAD,
    tail=TOOL_RESULT_HARD_CAP_TAIL,
):
    """超预算时,把【任何】内容超过 cap 字符的 ToolMessage(含最近的)截成 头 + 尾 + 标记。

    与 M2 回收互补:回收只削"旧"结果(削成存根),这里管"巨无霸"(含最近的,削成头+尾)——
    防一串大结果堆在受保护的最近区、躲过回收和压缩、撑爆预算。
    只动发送副本,保留 ToolMessage 本体和 tool_call_id(不破坏配对)。
    返回 (新 messages, capped_count)。未超预算 → 原样返回, 0。
    """
    from langchain_core.messages import ToolMessage
    if _estimate_tokens(messages) <= budget:
        return messages, 0
    out = []
    capped = 0
    for m in messages:
        if isinstance(m, ToolMessage):
            content = _tool_text(m)
            if len(content) > cap:
                cut = len(content) - head - tail
                trimmed = (
                    content[:head]
                    + f"\n\n…[工具结果过大,中段 {cut} 字符已截断;"
                      f"需要这部分请重新调用对应工具读指定范围]…\n\n"
                    + content[-tail:]
                )
                out.append(ToolMessage(content=trimmed, tool_call_id=m.tool_call_id))
                capped += 1
                continue
        out.append(m)
    return out, capped


# ── 工具结果回收（水位线式）──
# 回收会改写前文。DeepSeek / Anthropic 的前缀缓存要求前缀逐字节不变，所以两条规矩：
# 1. 一次折够（高水位触发、折到低水位），不是每轮折一点；
# 2. 折过哪些记在会话里（state.evicted_tool_results），之后每轮照同样的字节发。
# 以前是无状态的"超预算就把最近 6 条之外的全折掉"：每轮都从完整历史重算，刚滑出最近 6 条的
# 那条当轮才变成存根，前缀每轮都从那里断（评测 011 基线回收 107 次、models.py 重读 13–19 遍）。


def _evicted_stub(content: str) -> str:
    """回收后的存根。只由原内容决定：同一条结果每一轮折出来都逐字节相同。"""
    preview = content[:TOOL_RESULT_EVICT_PREVIEW_CHARS].replace("\n", " ")
    return (
        f"{preview}…\n"
        f"[旧工具结果已回收：原 {len(content)} 字符。需要完整内容请重新调用对应工具获取。]"
    )


def _tool_text(msg) -> str:
    """工具结果的文字；带的图换成一行占位——回收 / 截断时绝不能把 base64 当文字发出去。"""
    from .tool_images import content_without_images
    return content_without_images(msg.content)


def _context_trim_tokens() -> int:
    """用户设的上下文回收线（config.json 的 context_trim_tokens；0 = 不提前回收）。"""
    try:
        from . import config as _cfg
        return max(0, int(getattr(_cfg, "CONTEXT_TRIM_TOKENS", CONTEXT_TRIM_TOKENS_DEFAULT)))
    except Exception:
        return CONTEXT_TRIM_TOKENS_DEFAULT


def _trim_watermarks(budget: int) -> tuple[int, int]:
    """(高水位, 低水位)：涨过高水位触发回收，折到低水位（高水位的一半）为止。

    高水位 = 用户设的回收线，但不超过历史预算——窗口小的模型预算本来就不到这条线，
    设成 0（不提前回收）也一样，都是到预算才回收。"""
    line = _context_trim_tokens()
    if line > 0:
        # 回收线是用户在设置里填的「上下文多长」，指整个请求（服务商算的那个数）：工具定义那份要扣掉
        line = max(1, line - _tools_overhead_tokens())
    high = min(line, budget) if line > 0 else budget
    return high, high // 2


def _trim_tool_results(
    messages,
    evicted_ids,
    high,
    low,
    hard_limit=None,
    keep_recent=TOOL_RESULT_EVICT_KEEP_RECENT,
    min_chars=TOOL_RESULT_EVICT_MIN_CHARS,
):
    """先把以前折过的工具结果照原样折好；估算超过 high 时再折一批旧的，折到 low 为止。

    evicted_ids：会话里记着的"已回收的 tool_call_id"（list，新折的原地追加）。
    从最老的折起；最近 keep_recent 条、不超过 min_chars 的小结果不动。试过按内容排先后
    （先折"之后被改过的文件"的旧读取、先折搜索 / 命令输出、把正在改的文件留到最后…共五种），
    回放五个真实任务没有区别：降到低水位要把能折的几乎折完，折谁在先不改变结果
    （改文件时它的读取已全被折掉 6–7 次，成本差 1% 以内）。所以用最简单的。

    能折出来的不到两条水位线间距的一半就先不折：折不动多少还要重建一次缓存，下一轮又会
    再触发，等于回到每轮都断。只有超过 hard_limit（真正的历史预算）时不管多少都折。

    只动发送副本，保留 ToolMessage 本体和 tool_call_id（不破坏 tool_use/tool_result 配对）。
    返回 (新 messages, 本次新折的条数)。什么都没折 → 原列表, 0。
    """
    known = set(evicted_ids)
    out = messages
    if known:
        applied = [
            m.model_copy(update={"content": _evicted_stub(_tool_text(m))})
            if isinstance(m, ToolMessage) and m.tool_call_id in known else m
            for m in messages
        ]
        if any(a is not b for a, b in zip(applied, messages)):
            out = applied

    est = _estimate_tokens(out)
    if est <= high:
        return out, 0

    tool_idx = [i for i, m in enumerate(out) if isinstance(m, ToolMessage)]
    protected = set(tool_idx[-keep_recent:]) if keep_recent > 0 else set()
    candidates = []     # (下标, 折掉能省的 token)，从老到新
    for i in tool_idx:
        m = out[i]
        if i in protected or m.tool_call_id in known:
            continue
        content = _tool_text(m)
        # 带图的结果文字常常很短，可图本身占几百上千 token：也算能折的（折掉就只剩文字 + 占位）
        if len(content) <= min_chars and not has_images(m.content):
            continue
        gain = _estimate_tokens([m]) - _text_tokens(_evicted_stub(content))
        if gain > 0:
            candidates.append((i, gain))

    over_hard = hard_limit is not None and est > hard_limit
    if not candidates or (not over_hard and sum(g for _, g in candidates) < (high - low) / 2):
        return out, 0

    out = list(out)
    picked = 0
    for i, gain in candidates:
        if est <= low:
            break
        m = out[i]
        out[i] = m.model_copy(update={"content": _evicted_stub(_tool_text(m))})
        evicted_ids.append(m.tool_call_id)
        est -= gain
        picked += 1
    return out, picked


_COMPACT_SYSTEM_PROMPT = (
    "下面是一段较早的对话历史。请压缩成一段简洁摘要，保留对后续工作有用的信息：\n"
    "- 用户最初的核心需求 / 目标\n"
    "- 已经完成的操作（改过哪些文件、跑了什么命令/测试、结论）\n"
    "- 重要的发现、决定、踩过的坑\n"
    "- 尚未完成的事项\n"
    f"丢掉寒暄和中间试错的冗余细节。用中文，{COMPACTION_SUMMARY_MAX_CHARS} 字以内，分点列出。"
)


def _msg_to_plain_text(msg) -> str:
    """把单条消息渲染成可读纯文本（给压缩调用用，避免 tool_use/tool_result 配对问题）。"""
    cls = msg.__class__.__name__
    content = getattr(msg, "content", "") or ""

    # 提取文本：content 可能是 str 或 list of content blocks
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts = []
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") == "text" and blk.get("text"):
                parts.append(blk["text"])
        text = "\n".join(parts)
    else:
        text = str(content)

    if cls == "HumanMessage":
        return f"用户: {text}"
    elif cls == "AIMessage":
        tcs = getattr(msg, "tool_calls", None) or []
        if tcs:
            tc_str = ", ".join(
                f"{tc.get('name', '?')}({tc.get('args', {})})" for tc in tcs
            )
            return f"助手: [调用工具 {tc_str}]" + (f"\n{text}" if text.strip() else "")
        return f"助手: {text}"
    elif cls == "ToolMessage":
        tc_id = getattr(msg, "tool_call_id", "") or ""
        return f"[工具 {tc_id} 结果]: {text[:500]}"
    elif cls == "SystemMessage":
        return f"[系统]: {text}"
    return text


def _compaction_llm():
    """写摘要用哪个模型：当前会话自己的，不是全局 state.llm——那个只跟着前台切模型走，后台会话的
    历史会被发给前台选的另一家服务商；前台是 Claude Code 或没填 key 时压缩还会失败。

    state.llm 被换成占位实例时（离线回放 scripts/replay_sessions.py 不许联网）用占位的那个。"""
    from langchain_core.language_models import BaseChatModel
    if state.llm is not None and not isinstance(state.llm, BaseChatModel):
        return state.llm
    from . import agent as _agent
    from . import session as _session
    if MODEL_LIST[state.current_model_index][1] == "claude-code":
        raise RuntimeError("Claude Code 走本地命令行，没有可以直接调用的模型来写摘要")
    return _agent.resolve_bound_llm(_session.current_session())[0]


def _record_compaction_usage(resp):
    """写摘要也是一次模型调用，而且把整段中段历史重发了一遍：记进本轮账本，不然用量和费用都少算。"""
    from . import run_records as _rr
    from . import session as _session
    try:
        sess = _session.current_session()
        ledger = getattr(sess, "run_ledger", None)
        if ledger is not None:
            ledger.record_usage(_extract_usage(resp), model=_rr._model_of(sess))
    except Exception as error:      # 记账失败不能把压缩好的摘要丢掉
        logger.warning(f"压缩上下文的用量没记上: {error}")


# 预算涨到压缩那会儿的这么多倍以上（换了窗口更大的模型、调高了回收线），才考虑放回完整历史。
# 工具定义多几个少几个也会让预算小幅变动，不能因为这个在「摘要」和「完整历史」之间来回切
_SUMMARY_RELEASE_RATIO = 1.25


def _summary_in_use(messages, budget) -> int:
    """压缩过的会话：摘要盖住了前多少条（[1, n) 用摘要代替）；没压过 / 不用了返回 0。

    **压过一次就一直用，到「摘要 + 后面的消息」又超预算才再压。** 以前只看完整历史超没超：它只会越来越长，
    于是每一轮都算超预算、都调模型把摘要重写一遍，前缀缓存每轮从头断，模型每轮只看得到最近 20 条
    （2026-12-16 实测一段长会话连着 106 轮都在压，光等摘要就花了 8 分半，命中率从 98% 掉到 43%~65%）。"""
    comp = state.compaction
    upto = comp.get("covered_upto", 0)
    if not comp.get("summary") or not isinstance(upto, int) or not 1 < upto <= len(messages):
        return 0
    if comp.get("forced_upto"):
        return upto                         # 用户自己要求压的（/compact）：一直用，不看预算
    made_for = comp.get("budget")
    if not isinstance(made_for, int):
        return 0
    if budget >= made_for * _SUMMARY_RELEASE_RATIO and _estimate_tokens(messages) <= budget:
        return 0
    return upto


def _with_summary(messages, upto):
    """[1, upto) 换成摘要，后面的原样。"""
    head = [messages[0]] if messages and isinstance(messages[0], SystemMessage) else []
    return head + [SystemMessage(content=f"[历史摘要]:\n{state.compaction['summary']}")] + list(messages[upto:])


def _compact_history(
    messages, budget=HISTORY_TOKEN_BUDGET, keep_recent=HISTORY_KEEP_RECENT, before_llm=None,
    trigger="auto",
):
    """超预算时用 LLM 压缩中段消息为摘要（滚动缓存 + 失败降级）。

    返回 (新 messages, dropped_count)。不 mutate state.chat_history。
    压过的摘要一直沿用（_summary_in_use），「摘要 + 后面的消息」没超预算就不调 LLM、条数报 0：
    这一轮没有新压东西，再提示「本轮自动压缩」就是假信号。
    before_llm(trigger)：真要调 LLM 写摘要之前调一次（「压缩上下文前」的钩子；离线回放不传）。
    """
    upto = _summary_in_use(messages, budget)
    if upto:
        kept = _with_summary(messages, upto)
        if _estimate_tokens(kept) <= budget:
            return kept, 0
    elif _estimate_tokens(messages) <= budget:
        return messages, 0

    # 分离：system + tail（保留最近 keep_recent 条原始消息）
    has_system = bool(messages) and isinstance(messages[0], SystemMessage)
    system_msg = messages[0] if has_system else None
    tail = messages[-keep_recent:] if keep_recent > 0 else messages[-1:]
    # 去重：system 可能和 tail 头一条重合
    if system_msg and tail and system_msg is tail[0]:
        tail = list(tail[1:])

    # 压缩区间 [1, cut)，cut = len(messages) - keep_recent
    cut = len(messages) - keep_recent
    if cut <= 1:
        return messages, 0  # 没有中段可压缩

    comp = state.compaction
    prev_summary = comp.get("summary", "")
    prev_covered = comp.get("covered_upto", 0)

    if prev_covered >= cut and prev_summary:
        # ── 最近这几条自己就超预算了，中段没有新东西可压：沿用旧摘要，不调 LLM ──
        return ([system_msg] if system_msg else []) + [
            SystemMessage(content=f"[历史摘要]:\n{prev_summary}")] + list(tail), 0
    else:
        # ── 需要压缩：旧摘要 + 「上次覆盖点之后的新增中段」喂 LLM 总结 ──
        # 有旧摘要时只取 messages[prev_covered:cut] 的新增段，避免把已压进
        # prev_summary 的旧消息又作为原文重发一遍（滚动压缩的关键，否则二次
        # 压缩反而比不压更费 token）。首次压缩（无旧摘要）取整个中段 [1:cut]。
        mid_start = prev_covered if (prev_summary and prev_covered >= 1) else 1
        mid_msgs = messages[mid_start:cut]
        mid_msgs = _strip_images_for_text_only_model(mid_msgs)
        mid_text = "\n".join(_msg_to_plain_text(m) for m in mid_msgs)

        if prev_summary:
            full_text = f"[之前已有摘要]:\n{prev_summary}\n\n[新增对话]:\n{mid_text}"
        else:
            full_text = mid_text

        compress_msgs = [
            SystemMessage(content=_COMPACT_SYSTEM_PROMPT),
            HumanMessage(content=full_text),
        ]

        if before_llm is not None:
            try:
                if before_llm(trigger):
                    # 钩子 continue:false：这次不压缩（自动压缩时它还结束了这一轮，见 hooks.pre_compact）
                    return messages, 0
            except Exception as _hook_err:
                logger.warning(f"压缩上下文前的钩子没跑完（照常压缩）: {_hook_err}")
        try:
            resp = _compaction_llm().invoke(compress_msgs)
            _record_compaction_usage(resp)
            # 提取纯文本（兼容 Anthropic content block list 和 OpenAI 字符串）
            raw = getattr(resp, "content", "") or ""
            if isinstance(raw, list):
                parts = [
                    b.get("text", "")
                    for b in raw
                    if isinstance(b, dict) and b.get("type") == "text"
                ]
                summary = "\n".join(parts).strip()
            else:
                summary = str(raw).strip()
            if not summary:
                raise ValueError("模型没有返回摘要")
            # 裁剪过长摘要（留 1 字符给省略号）
            if len(summary) > COMPACTION_SUMMARY_MAX_CHARS:
                summary = summary[: COMPACTION_SUMMARY_MAX_CHARS - 1] + "…"
            # 更新缓存
            comp["summary"] = summary
            comp["covered_upto"] = cut
            if trigger == "auto":
                comp["budget"] = int(budget)      # 按多大的预算压的：之后沿用，见 _summary_in_use
                comp.pop("forced_upto", None)
        except Exception:
            # ── 失败降级：回退到现有的直接裁剪 ──
            logger.warning("会话历史压缩失败，降级到直接裁剪", exc_info=True)
            comp["trimmed_only"] = True       # 这次没有摘要：界面上不能说「压缩为摘要」
            return _maybe_trim_history(messages, budget, keep_recent)

    # ── 组装：system + 摘要 + tail ──
    summary_msg = SystemMessage(content=f"[历史摘要]:\n{summary}")
    result = ([system_msg] if system_msg else []) + [summary_msg] + list(tail)
    dropped = len(messages) - len(result)
    return result, dropped


def compact_now(messages, keep_recent=HISTORY_KEEP_RECENT):
    """/compact：不看预算，现在就把中段压成摘要，之后没超预算的轮次也用它（_summary_in_use）。
    返回 (压掉几条, 压前估算 token, 压后估算 token)。没有可压的、或调模型失败返回 (0, 压前, 压前)，
    不留半截状态（失败时 _compact_history 会退到裁剪，那不算压缩成功）。"""
    before = _estimate_tokens(messages)
    cut = len(messages) - keep_recent
    if cut <= 1:
        return 0, before, before
    from . import hooks as _hooks
    result, _dropped = _compact_history(messages, budget=0, keep_recent=keep_recent,
                                        before_llm=_hooks.pre_compact, trigger="manual")
    comp = state.compaction
    comp.pop("trimmed_only", None)    # /compact 失败按返回值报，不留给下一次发送
    if not comp.get("summary") or comp.get("covered_upto") != cut:
        return 0, before, before
    comp["forced_upto"] = cut
    comp["forced_fresh"] = True       # 下一次发送前缀会变：记成压缩，不报前缀断裂
    return cut - 1, before, _estimate_tokens(result)


def _wrap_system_for_cache(messages, fresh_system_text: str, provider: str):
    """生成发送用的 history。第一条 SystemMessage 用 `fresh_system_text` 替换掉
    （让 .lingxirules / 画图按需注入等"最新状态"生效）；对 Anthropic / MiMo 走
    content block + cache_control 形态开启 prompt caching。

    OpenAI 兼容协议（DeepSeek / Qwen 等）的 SDK 期望 content 是字符串，**不能**
    传 content block——它们要么自动 cache（DeepSeek 是），要么不支持 cache（多
    数兼容接口）；这里直接保持纯字符串形态。
    """
    from langchain_core.messages import SystemMessage as _SM
    if not messages:
        return messages
    head = messages[0]
    if not isinstance(head, _SM):
        return messages

    # 判断是否能用 cache_control：内置 anthropic/mimo 直接进；custom 类型要看
    # 用户配的 protocol 是不是 anthropic（openai / responses 均走纯字符串）
    use_anthropic_cache = provider in ("anthropic", "mimo")
    if provider == "custom":
        from .models import MODEL_LIST as _ML, _lookup_custom_model
        model_id = _ML[state.current_model_index][2]
        cm = _lookup_custom_model(model_id) or {}
        use_anthropic_cache = (cm.get("protocol") or "openai").lower() == "anthropic"

    if use_anthropic_cache:
        # Anthropic prompt caching：content 写成 content blocks，给那一块标
        # `cache_control: {"type": "ephemeral"}`。命中缓存后该部分按 ~10% 计费。
        # 注意：完整 prompt 必须超过模型最小缓存阈值（Sonnet 是 1024 token，
        # 一般 system prompt 都够）才会真的进缓存。
        new_head = _SM(content=[
            {
                "type": "text",
                "text": fresh_system_text,
                "cache_control": {"type": "ephemeral"},
            }
        ])
    else:
        # 其它 provider：纯字符串（兼容 OpenAI / Ollama / DeepSeek /
        # **responses** 等）。responses 协议的 SDK 会把 system message 映射到
        # instructions 字段、历史放 input——不能传 content block + cache_control
        # （Responses 无 Anthropic 式缓存块，深链模型也不认）。
        new_head = _SM(content=fresh_system_text)

    return [new_head] + list(messages[1:])


def _llm_endpoint() -> str:
    """从当前 LLM 实例抓出可见的接口地址（给 Debug Inspector 看）。
    Anthropic / OpenAI / Ollama 等都有 base_url 字段；抓不到就返回空字符串。"""
    llm = getattr(state, "llm", None)
    if llm is None:
        return ""
    for attr in ("anthropic_api_url", "openai_api_base", "base_url", "endpoint_url"):
        url = getattr(llm, attr, None)
        if isinstance(url, str) and url:
            return url
    return ""


def _usage_count(data, *keys):
    if not isinstance(data, dict):
        return None
    for key in keys:
        value = data.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
    return None


def _extract_cache_tokens(um) -> tuple[int | None, int | None]:
    """缺失字段保留未知，不能把未上报误当成零命中。"""
    if not isinstance(um, dict):
        return None, None
    details = um.get("input_token_details") or um.get("prompt_tokens_details")
    read = _usage_count(details, "cache_read", "cache_read_input_tokens", "cached_tokens")
    write = _usage_count(details, "cache_creation", "cache_creation_input_tokens")
    if read is None:
        read = _usage_count(um, "prompt_cache_hit_tokens", "cache_read_input_tokens")
    if write is None:
        write = _usage_count(um, "cache_creation_input_tokens")
    return read, write


def _extract_usage(gathered):
    """提取输入、输出、缓存和思考用量；思考是输出的子集。"""
    usage = dict.fromkeys(("input", "output", "total", "cache_read", "cache_write", "reasoning"))
    sources = [getattr(gathered, "usage_metadata", None)]
    for field in ("response_metadata", "additional_kwargs"):
        metadata = getattr(gathered, field, None)
        if isinstance(metadata, dict):
            sources.append(metadata.get("token_usage") or metadata.get("usage"))
    for data in sources:
        if not isinstance(data, dict) or not data:
            continue
        usage["input"] = _usage_count(data, "input_tokens", "prompt_tokens")
        usage["output"] = _usage_count(data, "output_tokens", "completion_tokens")
        usage["total"] = _usage_count(data, "total_tokens")
        usage["cache_read"], usage["cache_write"] = _extract_cache_tokens(data)
        details = data.get("output_token_details") or data.get("completion_tokens_details")
        usage["reasoning"] = _usage_count(details, "reasoning", "reasoning_tokens")
        if usage["input"] is not None and usage["output"] is not None:
            usage["total"] = usage["input"] + usage["output"]
        return usage
    return usage


class _StreamState:
    """一轮流式调用跨 chunk 共享的可变状态。

    把原来散在 _stream_with_tools 里的一堆局部变量收进来，方便 _handle_stream_chunk
    原地改、主循环只管编排。
    """
    __slots__ = ("raw_text", "in_think", "think_started", "think_mode",
                 "think_done", "first_token", "gathered",
                 "tool_call_start", "tool_call_last",
                 "tool_hb_stop", "tool_hb_thread")

    def __init__(self):
        self.raw_text = ""
        self.in_think = False
        self.think_started = False
        self.think_mode = None  # None / "reasoning" / "tag"
        self.think_done = False
        self.first_token = True
        self.gathered = None
        # 工具调用参数流式生成期的指示器状态（None = 没在生成工具调用）
        self.tool_call_start = None   # 开始生成工具调用的时间戳
        self.tool_call_last = 0.0     # 上次刷新指示器的时间戳（节流用）
        self.tool_hb_stop = None      # 工具调用心跳线程的停止事件
        self.tool_hb_thread = None    # 工具调用心跳线程


def _current_history_budget() -> int:
    """根据当前模型的上下文窗口动态计算历史预算。

    公式: 窗口 - max_tokens - SAFETY_MARGIN，上限 MAX_HISTORY_BUDGET。
    用户把上下文回收线（context_trim_tokens）设得比这个上限高时，上限跟着抬到回收线：
    不然线设在 40 万、预算却在 20 万就开始压缩，那条线永远到不了。窗口那一项不受影响。
    异常时回退到 HISTORY_TOKEN_BUDGET。
    """
    try:
        from .models import context_window_for, _max_tokens_for
        name, mtype, model_id, _think = MODEL_LIST[state.current_model_index]
        cwin = context_window_for(mtype, model_id)
        max_out = _max_tokens_for(mtype, model_id)
        budget = cwin - max_out - HISTORY_SAFETY_MARGIN
        budget = min(budget, max(MAX_HISTORY_BUDGET, _context_trim_tokens()))
        # 工具定义每次请求都带着、占同一个窗口：历史能用的要把它让出来。以前不算，按 20 万预算
        # 回收时真实上下文其实才 15 万出头（真实用量拟合，见 _text_tokens）
        budget -= _tools_overhead_tokens()
    except Exception:
        budget = HISTORY_TOKEN_BUDGET
    # provider 报过上下文溢出 → 说明上面这套估算（窗口大小 / token 估算系数）对当前模型
    # 偏乐观，按档位折半收紧。留 8k 地板，别把预算压到没法工作。
    squeeze = 0
    try:
        squeeze = int(getattr(state, "overflow_squeeze", 0) or 0)
    except Exception:
        squeeze = 0
    if squeeze > 0:
        budget = max(8_000, budget // (2 ** min(squeeze, 4)))
    return budget


def _append_volatile_context(messages, extra: str = ""):
    """把 roles.get_volatile_context() 作为一条 HumanMessage 追加到发送历史末尾。

    位置必须是**最末尾**：前面任何一条消息变了，Anthropic 的前缀缓存就从那里断掉，
    追加在最后才能让整段前缀保持可复用。

    追加 HumanMessage 而不是塞进已有消息：Anthropic / OpenAI 都允许连续的 user 轮次，
    而修改已有消息的内容会改变用户真正说过的话（也会打掉那条消息之前的缓存）。
    历史以 ToolMessage 结尾（工具刚跑完、模型要继续）时也安全——tool_result 之后接一条
    user 消息是合法的，不会破坏 tool_use/tool_result 的配对。
    """
    if not messages:
        return messages
    from .roles import get_volatile_context
    try:
        text = get_volatile_context()
    except Exception as e:      # 运行态渲染失败绝不能让整轮请求发不出去
        logger.warning(f"渲染易变上下文失败（本轮跳过）: {e}")
        text = ""
    # 没有运行态也照样追加一条（内容固定）：尾部有没有这条 user 消息，会改变 DeepSeek 对前面
    # 历史的处理——思考模式下它只保留"最后一条 user 消息之后"的思考内容。以前计划一建好
    # 尾部才冒出这条消息，前十几轮累积的思考被整段丢掉，前缀缓存从用户原话之后全部失效
    # （任务七、八各白付一次 5 万 / 8 万 token 的未命中），计划建好之前每轮还在重复发这些思考。
    # lingxi_kind 只给本地指纹用（发送时被各 provider 的转换器忽略），标记"这条是每轮
    # 都会变的尾巴"，比对前缀时把它排除，否则每轮都会误报一次断裂。
    content = text or _EMPTY_VOLATILE
    if extra:
        # 「发消息前」钩子的补充：和运行态一样每轮都可能变，所以也只能放在尾巴里（不打断前缀缓存）
        content += f"\n\n<system-reminder>\n{extra}\n</system-reminder>"
    return list(messages) + [HumanMessage(content=content,
                                          additional_kwargs={"lingxi_kind": "volatile"})]


# 没有运行态时追加的固定内容（见 _append_volatile_context）
_EMPTY_VOLATILE = "<system-reminder>\n当前会话暂无计划和待验证事项。\n</system-reminder>"


def _prepare_stream_history(ui, hook_context: str = "", compact_hook=None):
    """构造本轮真正发给 LLM 的 history + 建 Debug record。

    依次：归一化图片 → 剥跟随轮图片 / 文本模型图片 / DeepSeek reasoning →
    （文本模型有图时提示一次）→ 按需重渲染 system prompt（画图按需注入 +
    .lingxirules + Anthropic 缓存）→ 滑动窗口裁剪 → 开 Debug record。

    hook_context 是「发消息前」钩子打印的补充，跟易变运行态放在一起（只有实时发送才有，
    离线回放不跑钩子）。

    返回 (history_for_send, debug_rec)。
    """
    history_for_send = _normalize_image_blocks_for_current_model(state.chat_history)
    history_for_send = _normalize_nonleading_system_messages(history_for_send)
    text_only_image_warning = (
        not current_model_supports_vision()
        and _history_has_image_blocks(history_for_send)
    )
    history_for_send = _strip_images_in_followup_rounds(history_for_send)
    history_for_send = _strip_images_for_text_only_model(history_for_send)
    history_for_send = _strip_reasoning_for_deepseek(history_for_send)
    if text_only_image_warning:
        warning_key = (state.current_session_id, state.current_model_index)
        if getattr(state, "_last_text_only_image_warning", None) != warning_key:
            state._last_text_only_image_warning = warning_key
            try:
                ui.show_message(
                    "\n⚠️ 当前模型不支持视觉，历史图片已转为文本占位发送；如需让模型看图，请切换到支持图片的模型。\n",
                    "tool_result",
                )
            except Exception:
                pass

    # ── 按需重渲染 system prompt ──
    # 1. 拿到最新的 .lingxirules / 项目上下文（用户中途改这些文件也立刻生效）
    # 2. 对 Anthropic / MiMo 把 system message 转成 content block + cache_control，
    #    开启 prompt caching（缓存命中后该部分按 ~10% 价计费）
    from .roles import get_system_prompt as _get_system_prompt
    if history_for_send and history_for_send[0].__class__.__name__ == "SystemMessage":
        fresh_system = _get_system_prompt()
        history_for_send = _wrap_system_for_cache(
            history_for_send, fresh_system, provider=MODEL_LIST[state.current_model_index][1],
        )

    # ── 易变运行态（Plan/Act 提示 / 任务计划 / 任务台账）追加到**尾部** ──
    # 它们每轮都在变（台账每执行一个工具就更新），拼进 system prompt 会让那个
    # cache_control 块每轮都不同 → prompt caching 必然 miss。放尾部则 system + 前面
    # 整段历史保持逐字节稳定，缓存能真正命中，而模型照样每轮看到最新值。
    # 只改发送副本，不动 state.chat_history（跟压缩同一个原则：UI/持久化保留原始对话）。
    history_for_send = _append_volatile_context(history_for_send, extra=hook_context)

    # 工具结果回收（水位线式，见 _trim_tool_results）：以前折过的照原样折好；涨过高水位再折一批。
    # 放在最前：平时就靠它把上下文压在高水位以下，后面两步（硬上限、LLM 压缩）只在它折不动、
    # 仍超出真正的历史预算时才轮得到。
    _budget = _current_history_budget()
    _high, _low = _trim_watermarks(_budget)
    # 压缩过的会话，前面那段已经由摘要代替、不会再发：估算和回收都只看真正要发的部分。拿完整历史算的话
    # 永远超水位，每轮都会折掉一两条最近的结果，前缀跟着断
    _covered = _summary_in_use(history_for_send, _budget)
    _unfolded = _with_summary(history_for_send, _covered) if _covered else history_for_send
    _head_len = len(_unfolded) - (len(history_for_send) - _covered)      # 开头的提示词 + 摘要占几条
    _sendable, _evicted = _trim_tool_results(
        _unfolded, state.evicted_tool_results, high=_high, low=_low, hard_limit=_budget,
    )
    if _evicted > 0:
        # "折之前"按上一轮的折法算（以前折过的照样折），不是按完整历史——那会把早就折掉的也算进去
        _recorded = state.evicted_tool_results
        _est_before = _estimate_tokens(_trim_tool_results(
            _unfolded, _recorded[:len(_recorded) - _evicted], high=float("inf"), low=0)[0])
        _est_after = _estimate_tokens(_sendable)
        # 提示里说的是整个上下文多长（和设置里的回收线同一口径）：工具定义那份也算上
        _tools_tok = _tools_overhead_tokens()
        _est_before += _tools_tok
        _est_after += _tools_tok
        logger.info(
            f"工具结果回收：上下文估算 {_est_before} 超过水位 {_high + _tools_tok}，本轮把 {_evicted} 条旧的大工具结果"
            f"折成存根，降到 {_est_after}（会话累计已回收 {len(_recorded)} 条）"
        )
        try:
            ui.show_message(
                f"\n♻️ 上下文偏长（约 {_est_before // 1000}k token），本轮把 {_evicted} 条较早的大工具结果"
                f"折叠为摘要存根（约剩 {_est_after // 1000}k；最近 {TOOL_RESULT_EVICT_KEEP_RECENT} 条"
                f"保持完整，需要详情我会重新读）。\n",
                "tool_result",
            )
        except Exception:
            pass
    # M4: 仍超预算时把单条巨无霸(含最近的)截成头+尾,防它躲过回收/压缩撑爆预算
    _sendable, _capped = _cap_oversized_tool_results(_sendable, budget=_budget)
    if _covered:                       # 摘要盖住的那段接回去：压缩按完整历史的下标记盖到哪
        history_for_send = history_for_send[:_covered] + list(_sendable[_head_len:])
    else:
        history_for_send = _sendable
    if _capped > 0:
        logger.info(f"工具结果硬上限:本轮把 {_capped} 条过大结果截成头+尾")
        try:
            ui.show_message(
                f"\n✂️ 有 {_capped} 条过大的工具结果被截断为首尾摘要(需要细节我会重新读指定范围)。\n",
                "tool_result",
            )
        except Exception:
            pass

    # 会话历史压缩：超过预算时用 LLM 压缩中段为摘要（滚动缓存，失败降级裁剪）。
    # state.chat_history 本身不改，UI 上保留完整历史，只是发给 LLM 的 history_for_send 被压缩。
    _fresh_forced = bool(state.compaction.pop("forced_fresh", False))   # 刚 /compact 过
    # compact_hook 只有实时发送才传（离线回放替换了 _compact_history，签名里没有它）
    _compact_kw = {"before_llm": compact_hook} if compact_hook is not None else {}
    history_for_send, _trimmed = _compact_history(history_for_send, budget=_budget, **_compact_kw)
    _no_summary = bool(state.compaction.pop("trimmed_only", False))
    if _trimmed > 0:
        logger.info(f"会话历史超阈值，本轮{'直接裁掉' if _no_summary else '压缩裁剪'} {_trimmed} 条旧消息")
        try:
            ui.show_message(
                (f"\n⚠️ 对话历史过长，想压缩成摘要但没成功，本轮直接去掉了中间 {_trimmed} 条旧消息（没有摘要，"
                 "模型看不到这段内容；保留首条 system 提示 + 最近" if _no_summary else
                 f"\n⚠️ 对话历史过长，本轮自动压缩中间 {_trimmed} 条旧消息为摘要（保留首条 system 提示 + 最近")
                + f" {HISTORY_KEEP_RECENT} 条）。UI 上仍保留完整。\n",
                "tool_result",
            )
        except Exception:
            pass

    # 发送前兜底：保证 tool_use/tool_result 配对（停止/删除/压缩留下的悬空会 400）。
    # 放在压缩之后——压缩切断的 pair 也一并修。
    history_for_send = _sanitize_tool_pairs(history_for_send)

    # ── Debug Inspector：开始一条 record（即使用户没打开 F12 也照收）──
    # 把首条 SystemMessage 单拿出来当 system_prompt 字段，messages 列表里不再重复
    # （否则 Inspector 上同样的提示词会显示两次）
    _model_name, _provider = MODEL_LIST[state.current_model_index][:2]
    _system_prompt = ""
    _messages_for_record = history_for_send
    if history_for_send and history_for_send[0].__class__.__name__ == "SystemMessage":
        _system_prompt = str(history_for_send[0].content or "")
        _messages_for_record = history_for_send[1:]
    debug_rec = debug_log.make_record(
        model=_model_name,
        provider=_provider,
        endpoint=_llm_endpoint(),
        messages=_messages_for_record,
        tools=[t.name for t in _bound_tools()],
        system_prompt=_system_prompt,
        max_tokens=getattr(state.llm, "max_tokens", None),
    )
    _record_prefix_fingerprint(history_for_send, evicted=_evicted > 0,
                               compacted=_trimmed > 0 or _fresh_forced)
    return history_for_send, debug_rec


def _record_prefix_fingerprint(history_for_send, *, evicted, compacted):
    """发送前比对前缀指纹，断裂只进日志和运行账本，不弹给用户。

    必须在这里（真正发出去的那份 history 上）比，不能在 chat_history 上比：回收、
    截断、压缩都只改发送副本，看原始历史会漏掉恰恰最贵的那几种断裂。
    """
    from . import session as _session
    from .cache_fingerprints import compare_prefix, fingerprint_history
    from .run_ledger import record_cache_event
    try:
        sess = _session.current_session()
        _, _mtype, _model_id, _ = MODEL_LIST[state.current_model_index]
        current = fingerprint_history(history_for_send, [t.name for t in _bound_tools()],
                                      model=f"{_mtype}:{_model_id}")
        round_index = int(getattr(sess, "run_round_index", 0) or 0) + 1
        event = compare_prefix(getattr(sess, "cache_prefix", None), current,
                               round_index=round_index, evicted=evicted, compacted=compacted)
        sess.cache_prefix = current
        sess.cache_prefix_changed = event is not None
        record_cache_event(sess, event)
    except Exception as error:      # 诊断失败不能把整轮请求带崩
        logger.warning(f"前缀缓存比对失败（本轮跳过）: {error}")


def _chunk_has_visible(chunk) -> bool:
    """这个 chunk 有没有可显示的内容（reasoning / text / thinking）。
    用来区分"纯工具调用参数 chunk"和"带正文的 chunk"。"""
    if getattr(chunk, 'additional_kwargs', {}).get('reasoning_content'):
        return True
    content = getattr(chunk, "content", None)
    if isinstance(content, str):
        return bool(content)
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict) and b.get("type") in ("text", "thinking"):
                if b.get("text") or b.get("thinking"):
                    return True
    return False


def _current_tool_name(gathered) -> str:
    """从累加结果里取当前正在生成的工具名（拿不到就返回'工具'）。"""
    if gathered is None:
        return "工具"
    tcs = getattr(gathered, "tool_calls", None) or []
    if tcs and tcs[-1].get("name"):
        return tcs[-1]["name"]
    for c in reversed(getattr(gathered, "tool_call_chunks", None) or []):
        if c.get("name"):
            return c["name"]
    return "工具"


def _start_tool_call_heartbeat(st, ui):
    """工具调用参数生成期的独立心跳：主动每秒刷新计时，不依赖 chunk 到达。

    之前计时靠"每个纯 tool_call chunk 到达时刷新"被动驱动；MiMo 一次性吐完
    arguments 后没有后续 chunk，计时就卡在 0s。改成独立 daemon 线程主动 tick。
    """
    if getattr(st, "tool_hb_thread", None) is not None:
        return
    st.tool_hb_stop = _threading.Event()

    def _run():
        # wait(1) 超时返回 False（继续刷新），被 set 时返回 True（退出）
        while not st.tool_hb_stop.wait(1):
            try:
                nm = _current_tool_name(st.gathered)
                el = int(time.time() - st.tool_call_start)
                ui.update_thinking_indicator(f"🔧 正在生成工具调用 {nm}... ({el}s)\n")
            except Exception:
                break

    st.tool_hb_thread = _threading.Thread(target=_run, daemon=True)
    st.tool_hb_thread.start()


def _refresh_tool_call_indicator(st, ui, heartbeat_stop):
    """进入工具调用参数生成期：停主心跳、清残留、显示指示器、起独立心跳主动计时。

    只在首次进入时做这些；后续 chunk 进来啥也不用做（独立心跳线程负责刷新计时）。
    收尾在 _stream_with_tools 末尾统一 remove 指示器 + 停心跳。
    """
    if st.tool_call_start is not None:
        return  # 已在生成期，心跳线程主动刷新中
    st.tool_call_start = time.time()
    st.first_token = False
    heartbeat_stop.set()            # 停掉等待/思考主心跳，避免两个心跳打架
    ui.remove_thinking_indicator()  # 清掉残留的"等待响应/思考中"指示器
    name = _current_tool_name(st.gathered)
    ui.show_message(f"🔧 正在生成工具调用 {name}... (0s)\n", "thinking_indicator")
    _start_tool_call_heartbeat(st, ui)  # 主动每秒刷新，不靠 chunk 驱动


def _handle_stream_chunk(st, chunk, ui, heartbeat_stop, heartbeat_phase):
    """处理单个 chunk：累加 gathered + 解析 reasoning/thinking/正文 + 推送到 UI。

    原地改 st。原 _stream_with_tools 主循环体逐行搬来，`continue` → `return`
    （外层 chunk 循环用；内层 block 循环的 continue 保持不变）。
    """
    # 累加 chunk —— LangChain 自动合并 content 和 tool_call_chunks
    st.gathered = chunk if st.gathered is None else st.gathered + chunk

    # 工具调用参数流式生成期：chunk 带 tool_call_chunks 但没有可显示正文。
    # 这段可能很长（比如生成大文件 write_file 的 content 参数，要几十秒），
    # 期间没有任何可见输出，UI 看着像卡死。挂一个实时指示器。
    if getattr(chunk, "tool_call_chunks", None) and not _chunk_has_visible(chunk):
        _refresh_tool_call_indicator(st, ui, heartbeat_stop)
        return

    # 提取 reasoning_content（思考过程）
    reasoning = getattr(chunk, 'additional_kwargs', {}).get('reasoning_content', '')
    if reasoning:
        if not st.think_started:
            st.think_started = True
            st.in_think = True
            st.think_mode = "reasoning"
            heartbeat_stop.set()
            if st.first_token:
                st.first_token = False
            ui.remove_thinking_indicator()
            ui.show_message("Thinking...\n", "think_header")
        ui.show_message(reasoning, "think_msg")
        return
    elif not chunk.content and st.first_token:
        heartbeat_phase[0] = "thinking"

    # Anthropic 协议（MiMo / Claude Sonnet 等）：content 是 list of content blocks
    if isinstance(chunk.content, list):
        for block in chunk.content:
            if not isinstance(block, dict):
                continue
            # 正文 / 思考的 block 类型判定统一走 content_blocks（兼容 Anthropic 的
            # text/thinking 和 Responses 的 output_text/reasoning），别处漏认会静默丢内容。
            if is_think_block(block):
                r = block_thinking(block)
                if r:
                    if not st.think_started:
                        st.think_started = True
                        st.in_think = True
                        st.think_mode = "reasoning"
                        heartbeat_stop.set()
                        if st.first_token:
                            st.first_token = False
                        ui.remove_thinking_indicator()
                        ui.show_message("Thinking...\n", "think_header")
                    ui.show_message(r, "think_msg")
            elif is_text_block(block):
                t = block_text(block)
                if t:
                    if st.first_token:
                        st.first_token = False
                        ui.remove_thinking_indicator()
                    if st.in_think and st.think_started:
                        st.in_think = False
                        st.think_mode = None
                        st.think_done = True
                        heartbeat_stop.set()
                        ui.show_message("", "think_collapse")
                        ui.show_message("\n\n", "spacer")
                    st.raw_text += t
                    ui.show_message(t, "ai_msg")
        return

    # OpenAI 协议：content 是字符串
    token = chunk.content
    if not token:
        return
    st.raw_text += token

    if st.first_token:
        st.first_token = False
        ui.remove_thinking_indicator()

    # reasoning_content 模式下思考结束，切换到正文。
    # 显式 <think>...</think> 标签需要等到 </think> 再折叠，否则正文会被误塞进思考块。
    if st.in_think and st.think_started and st.think_mode == "reasoning":
        st.in_think = False
        st.think_mode = None
        st.think_done = True
        heartbeat_stop.set()
        ui.show_message("", "think_collapse")
        ui.show_message("\n\n", "spacer")

    # 解析 <think> / <thought> 标签（兼容非 reasoning 模式）
    _has_open = "<think>" in st.raw_text or "<thought>" in st.raw_text
    _open_tag = "<think>" if "<think>" in token else "<thought>" if "<thought>" in token else None
    if _has_open and not st.think_started:
        st.think_started = True
        st.in_think = True
        st.think_mode = "tag"
        heartbeat_phase[0] = "thinking"
        ui.show_message("Thinking...\n", "think_header")
        _first_tag = "<think>" if "<think>" in st.raw_text else "<thought>"
        display = token.split(_first_tag, 1)[-1] if _first_tag in token else st.raw_text.split(_first_tag, 1)[-1]
        if "</think>" in display or "</thought>" in display:
            _close = "</think>" if "</think>" in display else "</thought>"
            before, after = display.split(_close, 1)
            st.in_think = False
            st.think_mode = None
            st.think_done = True
            heartbeat_stop.set()
            if before:
                ui.show_message(before, "think_msg")
            ui.show_message("", "think_collapse")
            ui.show_message("\n\n", "spacer")
            if after:
                ui.show_message(after, "ai_msg")
            return
    elif "</think>" in token or "</thought>" in token:
        _close = "</think>" if "</think>" in token else "</thought>"
        before, after = token.split(_close, 1)
        st.in_think = False
        st.think_mode = None
        st.think_done = True
        heartbeat_stop.set()
        if before:
            ui.show_message(before, "think_msg")
        ui.show_message("", "think_collapse")
        ui.show_message("\n\n", "spacer")
        if after:
            ui.show_message(after, "ai_msg")
        return
    else:
        display = token
        if not st.in_think and st.think_done:
            heartbeat_stop.set()

    if display:
        if st.in_think:
            ui.show_message(display, "think_msg")
        else:
            ui.show_message(display, "ai_msg")


def _collect_tool_calls(gathered):
    """从累加结果提取合法 tool_calls（args 已由 LangChain 自动 JSON 解析为 dict）。"""
    valid_tool_calls = []
    if gathered is None:
        return valid_tool_calls
    # 合成 id 兜底：部分 provider（某些本地模型）不返回 tool_call id。id 必须**会话内唯一**
    # （不只是同一轮内）——工具结果回收按 tool_call_id 记且会持久化，跨轮重复的 id 会让
    # 新一轮的结果顶着旧 id 被当成"已回收"误折，哪怕它就在最近 keep_recent 条里。用 uuid4
    # 随机段：跨轮 / 跨线程不撞，重开程序也不会像进程级序号那样归零后与盘上旧 id 重合。
    # provider 给了真 id 时完全不变（or 短路）。
    for tc in (gathered.tool_calls or []):
        name = tc.get("name", "")
        if name and name in get_tool_map():
            valid_tool_calls.append({
                "name": name,
                "args": tc.get("args") or {},
                "id": tc.get("id") or f"call_{name}_{uuid.uuid4().hex[:12]}",
            })
    # 兼容 args JSON 解析失败的工具调用：保持原 fail-open 行为（args={}）
    for tc in (getattr(gathered, 'invalid_tool_calls', None) or []):
        name = tc.get("name", "") or ""
        if name and name in get_tool_map():
            valid_tool_calls.append({
                "name": name,
                "args": {},
                "id": tc.get("id") or f"call_{name}_{uuid.uuid4().hex[:12]}",
            })
    return valid_tool_calls


def _output_cut_short(gathered) -> bool:
    """这一轮输出是不是写到一半被截断的（输出额度 / 上下文窗口用完），而不是模型自己写完停下。

    各家的说法不一样：OpenAI 系 finish_reason=length，Anthropic stop_reason=max_tokens，Gemini
    MAX_TOKENS，Ollama done_reason=length，Responses 接口 status=incomplete + max_output_tokens。
    按包含匹配：流式累加时同名字段会首尾相接拼在一起，不能要求整个相等。"""
    meta = getattr(gathered, "response_metadata", None) or {}
    if not isinstance(meta, dict):
        return False
    details = meta.get("incomplete_details")
    reasons = [meta.get("finish_reason"), meta.get("stop_reason"), meta.get("done_reason"),
               details.get("reason") if isinstance(details, dict) else None]
    text = " ".join(str(r) for r in reasons if r).lower()
    return any(word in text for word in ("length", "max_tokens", "max_output_tokens", "context_window"))


def _extract_thinking(gathered):
    """从累加结果提取思考文本（Anthropic thinking block / reasoning_content），供 Debug record。"""
    _thinking = ""
    try:
        if gathered is not None and isinstance(gathered.content, list):
            # 兼容 Anthropic thinking 与 Responses reasoning（summary_text）
            _thinking = "\n".join(
                t for t in (block_thinking(b) for b in gathered.content) if t
            )
        if not _thinking and gathered is not None:
            _thinking = (getattr(gathered, "additional_kwargs", {}) or {}).get("reasoning_content", "") or ""
    except Exception:
        pass
    return _thinking


def _stream_with_tools(ui):
    """
    全流式调用：实时显示思考过程和回复，同时收集 tool_calls。
    返回 (raw_text, tool_calls, usage, gathered)

    编排：准备 history → 起心跳线程 → 逐 chunk 派发给 _handle_stream_chunk →
    收尾（折叠思考 / 收 tool_calls / 提 usage / finalize Debug record）。
    """
    st = _StreamState()
    stream_start = time.time()

    ui.show_message("等待响应...\n", "thinking_indicator")

    # 心跳线程：持续更新计时，直到收到第一个文本 token
    heartbeat_stop = _threading.Event()
    heartbeat_phase = ["waiting"]  # "waiting" → "thinking"

    def _heartbeat():
        """心跳线程：更新等待/思考计时指示器。UI 无响应时静默退出。"""
        while not heartbeat_stop.is_set():
            try:
                elapsed = int(time.time() - stream_start)
                if heartbeat_phase[0] == "thinking":
                    ui.update_thinking_indicator(f"模型思考中... ({elapsed}s)\n")
                else:
                    ui.update_thinking_indicator(f"等待响应... ({elapsed}s)\n")
            except Exception as e:
                logger.warning(f"心跳线程 UI 更新失败: {e}")
                break
            heartbeat_stop.wait(1)

    hb_thread = _threading.Thread(target=_heartbeat, daemon=True)
    hb_thread.start()

    # 「发消息前」的钩子：脚本打印的内容作为运行态补充（在等待响应的指示下跑，不另起一行）
    hook_context = ""
    from . import hooks as _hooks
    try:
        hook_context = _hooks.before_send()
    except Exception as _hook_err:
        logger.warning(f"发消息前的钩子没跑完（这次不带补充）: {_hook_err}")
    history_for_send, _debug_rec = _prepare_stream_history(ui, hook_context, compact_hook=_hooks.pre_compact)

    try:
        # 用【本会话】model 的 llm_with_tools（worker 线程绑的会话），不读全局 state.llm_with_tools
        from . import agent as _agent, session as _session
        _lwt = _agent.resolve_bound_llm(_session.current_session())[1]
        # 准备期间（压缩上下文前的钩子 continue:false）已经要求停：不带着没压的历史去调模型
        _chunks = () if state.stop_flag else _stream_chunks_with_retry(_lwt, history_for_send, ui)
        for chunk in _chunks:
            if state.stop_flag:
                break
            _handle_stream_chunk(st, chunk, ui, heartbeat_stop, heartbeat_phase)
    except Exception as _err:
        heartbeat_stop.set()
        _ths = getattr(st, "tool_hb_stop", None)
        if _ths is not None:
            _ths.set()  # 停工具调用心跳
        # 记录失败：把异常信息也写进 record 再 raise，让 Inspector 能看到错误
        try:
            import traceback as _tb
            debug_log.finalize_record(
                _debug_rec, text=st.raw_text,
                error=f"{type(_err).__name__}: {_err}\n{_tb.format_exc(limit=5)}",
            )
        except Exception:
            pass
        raise

    heartbeat_stop.set()
    _ths = getattr(st, "tool_hb_stop", None)
    if _ths is not None:
        _ths.set()  # 停工具调用心跳

    if st.first_token:
        ui.remove_thinking_indicator()

    # 收尾移除工具调用指示器（"🔧 正在生成工具调用..."），随后 _execute_tool 会显示实际工具标签
    if st.tool_call_start is not None:
        ui.remove_thinking_indicator()

    # 兜底：思考过但没在流中折叠（例如思考后直接调工具，没有正文）
    if st.think_started and st.in_think:
        ui.show_message("", "think_collapse")
        ui.show_message("\n", "spacer")

    valid_tool_calls = _collect_tool_calls(st.gathered)
    usage = _extract_usage(st.gathered)
    _thinking = _extract_thinking(st.gathered)

    # 正常路径 finalize 一条完整 record（含 reasoning / tool_calls / usage）
    try:
        debug_log.finalize_record(
            _debug_rec, text=st.raw_text,
            tool_calls=valid_tool_calls, usage=usage, thinking=_thinking,
        )
    except Exception:
        pass

    return st.raw_text, valid_tool_calls, usage, st.gathered


# 纯读、无副作用、无确认卡的工具——同一轮里有多个这种时可并行 invoke 提速 IO
# （写类 / run_command / 生图 / MCP / 改状态的都不在内，保持串行，避免确认卡冲突与副作用竞争）
PARALLEL_SAFE_TOOLS = {
    "read_file", "read_files", "explore", "run_code", "search_in_file", "search_files", "list_directory", "code_map",
    "find_definition", "find_references",  # jedi 代码导航，纯读无副作用
    "find_tests", "related_files",  # 测试发现 / 关联文件，纯读无副作用
    "git_diff", "git_log", "git_show", "git_status", "read_pr", "load_skill", "check_code", "read_background_output", "search_chats",
    "list_background_commands", "fetch_url", "web_search",
    "read_image",  # 读图：只读文件 + 视觉识别，无磁盘副作用
    "query_table",  # 查表：只读；自己有锁，一次查一个
    "get_project_instructions",  # 读取项目规则文件，只读
    "describe_mcp_tools",  # 读已经拉到本地的 MCP 工具说明，不调远程
    # browser_* 一律不并行（连只读的也不）：单页有状态，快照会重置 ref、动作互相踩（§5.3）
}


def _tools_without_required_args():
    """内置工具里没有必填参数的那些：空参（{}）调用合法（全用默认值）。

    必须和 _execute_tool 的空参保护协同：模型空参调它们是对的，别误判成"生成中断"拦掉——
    尤其它们被并行预取成功后，回放阶段若被拦，预取结果会被丢弃（Codex review 4 的 P2）。
    read_file / search_files 等有必填参数的工具不在此列：空参确实是错误调用，该拦下并请模型
    重新完整调用。按工具自己的参数定义算，不手写名单——手写的漏过 run_tests：它的参数全可选，
    空参调用被当成"生成中断"拦下，模型每次都要再调一遍，评测里编码用例几乎每次白多一轮。"""
    from .tools import ALL_TOOLS
    out = set()
    for tool in ALL_TOOLS:
        schema = getattr(tool, "args_schema", None)
        try:
            required = schema.model_json_schema().get("required") if schema is not None else None
        except Exception:
            continue
        if not required:
            out.add(tool.name)
    return out


NO_ARG_OK_TOOLS = _tools_without_required_args()


def _can_parallel(tool_calls):
    """同一轮的多个工具能否并行执行：>1 个、全是只读白名单工具、且非 Plan / 遥控模式。
    混入写类/需确认/改状态的工具，或 Plan / 遥控模式，一律退回串行。
    每个工具还要么带参数、要么是 NO_ARG_OK_TOOLS（默认参数齐全、空参合法）——
    这层和 _execute_tool 的空参保护用同一判据：read_file/search_files 等必填参数工具
    用 {} 调是错误调用，不该进并行预取（否则预取必失败、白白产生失败日志，回放阶段还要
    再被空参保护拦一次），让它走串行被拦下、拿到清晰的重试指引。

    还有一条**硬约束**：需要执行前记录的工具（`run_records.needs_record`）一律不并行预取。
    预取是在 `_execute_tool` 之前就把工具跑掉，那时记录还没写——执行前记录就成了摆设，
    结果是"跑过了、也没有任何线索"。两份清单分开维护必然会漂移（`check_code` 就漂过），
    所以这里直接以 needs_record 为准，而不是再抄一份名单。"""
    from . import run_records as _rr
    from . import hooks as _hooks
    from . import session as _session
    # 只给了部分工具的会话（只读探索子代理）：清单外的工具要在 _execute_tool 里被拒绝，
    # 预取会先把它真的跑掉、再回「已拒绝执行」
    allowed = getattr(_session.current_session(), "allowed_tools", None)
    return (
        len(tool_calls) > 1
        and (not allowed or all(tc.get("name") in allowed for tc in tool_calls))
        and getattr(state, "agent_mode", "act") != "plan"
        and not getattr(state, "rag_mode", False)   # 知识库模式只有检索，不并行预取
        and not getattr(state, "remote_session", False)
        and all(
            tc.get("name") in PARALLEL_SAFE_TOOLS
            and not _rr.needs_record(tc.get("name", ""))
            and (bool(tc.get("args")) or tc.get("name") in NO_ARG_OK_TOOLS)
            for tc in tool_calls
        )
        # 「调用工具前」的钩子要在工具跑之前判断：预取是在判断之前就把工具跑掉了
        and not _hooks.has_pre_tool_hooks(tool_calls)
    )


def _parallel_invoke(tool_calls):
    """并行 invoke 多个只读工具，返回 {index: result}。子线程绑定到 worker 当前的会话，
    让工具内的 _project_cwd / current_session 仍用对会话（不串到 active）。"""
    import concurrent.futures as _cf
    from . import session as _session
    _worker_sess = _session.current_session()
    tmap = get_tool_map()

    def _one(tc):
        _session.bind_thread(_worker_sess)
        try:
            return tmap[tc["name"]].invoke(tc.get("args") or {})
        except Exception as e:
            # 对齐串行 _execute_tool 的失败日志（line ~1049）；并行子线程里不碰 notify/UI
            # （线程安全），但必须留日志，否则并行工具失败时无从排查。exc_info 给出 traceback。
            logger.error(f"工具 {tc.get('name')} 执行失败（并行）: {e}", exc_info=True)
            return f"工具执行失败: {e}"
        finally:
            _session.unbind_thread()

    results = {}
    with _cf.ThreadPoolExecutor(max_workers=min(len(tool_calls), 6)) as ex:
        futs = {ex.submit(_one, tc): i for i, tc in enumerate(tool_calls)}
        for fut in _cf.as_completed(futs):
            results[futs[fut]] = fut.result()
    return results


def _mcp_call_refusal(mcp_name: str, ui) -> str:
    """调 MCP 工具前的两道拦截，返回拒绝说明；放行返回空串（之后照常走确认卡）。

    - 子 Agent：只放行 server 声明了只读的工具（readOnlyHint）。子 Agent 的确认是自动放行的
      （HeadlessUI），改文件没问题——它在自己的 worktree 里；MCP 工具不在隔离里，调一下就作用于
      外部服务和真实数据，派出时那次同意管不到这一下（同浏览器：子 Agent 遇到有后果的动作直接拒绝）。
    - 完全没有确认界面：和写盘一样默认拒绝（tools._no_ui_refusal），以前是不问直接调。"""
    from . import session as _session
    if getattr(_session.current_session(), "is_subagent", False):
        from .mcp_client import declared_read_only
        if declared_read_only(mcp_name):
            return ""
        return (f"已拒绝：子 Agent 只能调用声明了只读的 MCP 工具，`{mcp_name}` 没有声明。"
                "MCP 工具不在 worktree 隔离里，调用会直接作用于外部服务和真实数据。"
                "把要做的这一步写进结果，交回主会话由用户确认后再做。")
    if not hasattr(ui, "confirm_command") and getattr(state, "ui_ref", None) is None:
        from .tools_common import _no_ui_refusal
        return _no_ui_refusal("调用 MCP 工具")
    return ""


def _as_called(name: str, args: dict) -> dict:
    """模型写的参数 → 工具真正会收到的："false" → False、"7" → 7。确认卡按这份画，不然卡上写的和做的不是一回事
    （真模型会把 enabled 写成 "false"，按有没有字判就成了开着）。对不上参数结构的原样返回：工具自己会报错，什么都不做。"""
    schema = getattr(get_tool_map().get(name), "args_schema", None)
    try:
        got = schema.model_validate(args).model_dump()
    except (ValueError, TypeError, AttributeError):
        return args
    return {k: got[k] for k in args if k in got}


def _no_one_to_ask(name: str, args: dict) -> str:
    """每次都要先问的工具，子 Agent 那边没人能答：它的确认是自动放行的（HeadlessUI），派出时那次同意只说了改文件、跑命令，
    管不到往外发请求、读外部服务。返回拒绝说明；放行返回空串。本机的接口可以调：试自己刚改的服务要用。"""
    from . import session as _session
    if not getattr(_session.current_session(), "is_subagent", False):
        return ""
    if name == "read_mcp":
        return "已拒绝：子 Agent 不能读 MCP 服务的资源和提示词，那是用户的外部服务和真实数据。把需要的写进结果，交回主会话去读。"
    if name == "schedule_task" and args.get("action") != "list":
        return "已拒绝：子 Agent 不能动定时任务，那要先问用户。写进结果，交回主会话去建。"
    if name == "connect_mcp" and args.get("action") != "list":
        return "已拒绝：子 Agent 不能动外部工具服务（MCP），那要先问用户。写进结果，交回主会话去做。"
    if name == "check_dependencies":
        return "已拒绝：子 Agent 不能把依赖清单发出去核对，那要先问用户。写进结果，交回主会话去查。"
    if name == "http_request":
        from .tools_http import confirmation
        if not confirmation(args)[1]:            # 第二项是能记住的来源：只有本机地址有
            return "已拒绝：子 Agent 只能请求本机的接口（localhost）。要发到别处的写进结果，交回主会话由用户确认后再发；只是读公开网页用 fetch_url。"
    return ""


def _append_to_result(result, note: str):
    """工具结果后面接一段说明；带图的结果（截图 / 读图）图照样留着。"""
    from .tool_images import WithImages
    if isinstance(result, WithImages):
        return WithImages(str(result) + note, result.images, result.to_model)
    return str(result) + note


def _hook_ask_user(name: str, display_name: str, args, reason: str, ui) -> str:
    """调用工具前的钩子说 ask：弹一张卡问你（任何权限模式都弹、不给「记住」）。
    同意返回空串（之后照常走这个工具自己的确认）；不同意 / 没法问返回交给模型的说明。"""
    from . import session as _session
    why = reason or "（钩子没写原因）"
    if getattr(_session.current_session(), "is_subagent", False):
        return (f"未执行 `{name}`：调用工具前的钩子要求这一步先问用户，子 Agent 没法问。\n{why}\n"
                "把这一步写进结果，交回主会话由用户确认后再做。")
    _ui = ui if hasattr(ui, "confirm_command") else getattr(state, "ui_ref", None)
    if _ui is None or not hasattr(_ui, "confirm_command"):
        return f"未执行 `{name}`：调用工具前的钩子要求先问用户，但现在没有确认界面。\n{why}"
    from .permission_modes import KIND_HOOK_ASK
    text = f"调用 {display_name} 之前，钩子要求先问你：\n{why}\n\n参数:\n" + _pretty_args(args)
    allowed, feedback = _ui.confirm_command(text, kind=KIND_HOOK_ASK, tool=name)
    if allowed:
        return ""
    msg = f"已拒绝：用户不允许执行工具 `{name}`（调用工具前的钩子要求先问）。"
    return msg + (f"\n用户补充说明：{feedback}" if feedback else "")


def _execute_tool(tc, ui, _preinvoked=None):
    """执行一次工具调用。先跑「调用工具前」的钩子（PreToolUse），拿到决定和改写后的参数
    （updatedInput），再用**最终参数**走 `_execute_tool_inner` 里的全部判断——知识库 / Plan / 遥控
    拦截、空参保护、MCP / Git 确认、工具内部的写盘确认、危险命令和脚本写文件判定、路径越界检查。
    钩子改写参数和模型一开始就给出这组参数，结果完全一样；确认卡另外标出「参数已被钩子改写」。"""
    name = tc.get("name", "") if isinstance(tc, dict) else tc["name"]
    args = tc.get("args", {}) if isinstance(tc, dict) else tc["args"]
    call_id = tc.get("id", name) if isinstance(tc, dict) else tc["id"]
    from . import hooks as _hooks
    pre = None
    if _preinvoked is not None:
        # 有「调用工具前」的钩子时不预取（_can_parallel 挡着）；预取之后、执行之前刚加上的钩子才会走到
        # 下面这句。已经跑过了，再说「拦下、没有执行」是假话，参数也来不及改，只能如实跳过。
        # 没有钩子管这个工具就不用说：平常每次并行读文件都会记一条警告，看着像出了问题
        if _hooks.has_pre_tool_hooks([tc]):
            logger.warning(f"{name} 已经并行预取执行过，调用工具前的钩子没有机会判断")
    elif name in get_tool_map():
        _hooks.begin_tool_call()
        try:
            pre = _hooks.pre_tool_use(name, args, call_id)
        except Exception as _pre_err:
            logger.warning(f"调用工具前的钩子没跑完（按没有意见处理）: {_pre_err}")
            pre = _hooks.PreToolResult()
        pre.views = _hooks.end_tool_call()[0]
        if pre.updated is not None and pre.decision in (_hooks.ALLOW, _hooks.ASK):
            new_args, problem = _hooks.validate_rewrite(name, args, pre.updated)
            if problem:
                ui.show_message(f"\n⚠️ 钩子改写的 {name} 参数不合法，没有执行\n", "tool_result")
                _hooks.draw_views(pre.views)
                _kw = {"lingxi_hooks": pre.views} if pre.views else {}
                state.chat_history.append(ToolMessage(
                    content=(f"未执行 `{name}`：调用工具前的钩子「{'、'.join(pre.rewriters)}」改写了参数，"
                             f"但改写后的参数不合法：{problem}\n这不是你给的参数的问题，需要用户修钩子脚本。"),
                    tool_call_id=call_id, additional_kwargs=_kw))
                logger.warning(f"钩子改写的 {name} 参数不合法: {problem}")
                return
            _hooks.set_rewrite(name, args, new_args, pre.rewriters)
            tc = {"name": name, "args": new_args, "id": call_id}
    try:
        return _execute_tool_inner(tc, ui, _preinvoked, pre)
    finally:
        _hooks.clear_rewrite()


def _execute_tool_inner(tc, ui, _preinvoked=None, pre=None):
    name = tc.get("name", "") if isinstance(tc, dict) else tc["name"]
    args = tc.get("args", {}) if isinstance(tc, dict) else tc["args"]
    call_id = tc.get("id", name) if isinstance(tc, dict) else tc["id"]

    if name not in get_tool_map():
        ui.show_message(f"\n⚠️ 未知工具: {name}\n", "tool_tag")
        state.chat_history.append(ToolMessage(content=f"未知工具: {name}", tool_call_id=call_id))
        logger.warning(f"未知工具: {name}")
        return

    # 知识库(RAG)模式硬拦截：纯检索问答，只允许 search_knowledge（正常情况下模型根本
    # 看不到别的工具——resolve_bound_llm 只绑了它；这里是双保险，防缓存/继承的旧绑定）
    if getattr(state, "rag_mode", False) and name != "search_knowledge":
        ui.show_message(f"\n⛔ 知识库模式拒绝调用 {name}（只允许检索）\n", "tool_tag")
        state.chat_history.append(ToolMessage(
            content=(
                f"已拒绝执行 `{name}`：当前是**知识库模式**，只能用 `search_knowledge` 检索资料并"
                "据实回答。若用户需要执行编码/文件操作，请提示切回「编码」模式。"
            ),
            tool_call_id=call_id,
        ))
        logger.info(f"知识库模式拒绝调用 {name}")
        return

    # 只给了部分工具的子 Agent（只读探索、按定义文件派的）：只能用分给它的（正常情况下模型只看得到这些，这里是双保险）
    _allowed = getattr(state, "allowed_tools", None)
    if _allowed and name not in _allowed:
        read_only = bool(getattr(state, "system_prompt_override", None))
        from . import session as _session
        if alone := _session.current_session().unattended:
            alone["denied"].append(name)
        who, why = (("探索子代理", "你是只读的探索子代理，") if read_only else ("定时任务", "定时任务没给这个工具，") if alone
                    else ("这个子 Agent ", "你的定义里没给这个工具，"))
        ui.show_message(f"\n⛔ {who}不能调用 {name}{'（只读）' if read_only else ''}\n", "tool_tag")
        state.chat_history.append(ToolMessage(
            content=f"已拒绝执行 `{name}`：{why}只能用 {', '.join(sorted(_allowed))}。",
            tool_call_id=call_id,
        ))
        logger.info(f"{who.strip()}拒绝调用 {name}")
        return

    # Plan 模式硬拦截：AI 不听话非要调写工具时，挡住并把拒绝信息回灌给 AI。
    # 这道闸在 invoke 之前、也在执行前记录之前——真正拦住的是**子进程有没有起来**，
    # 光靠提示词劝模型别调是不够的。
    if getattr(state, "agent_mode", "act") == "plan" and name not in PLAN_MODE_READONLY_TOOLS:
        ui.show_message(f"\n⛔ Plan 模式拒绝调用 {name}（只允许调研类工具）\n", "tool_tag")
        _why = _PLAN_REJECT_NOTES.get(name, "")
        state.chat_history.append(ToolMessage(
            content=(
                f"已拒绝执行 `{name}`：当前是 **Plan 模式**，只能用只读工具（"
                f"{', '.join(sorted(PLAN_MODE_READONLY_TOOLS))}）。"
                + (_why or "请先给用户一个完整方案，让用户切回 Act 模式后再实际执行。")
            ),
            tool_call_id=call_id,
        ))
        logger.info(f"Plan 模式拒绝调用 {name}")
        return

    # 遥控安全分级拦截（按 config 的 remote_control.mode）：
    #   chat_only     —— 禁所有工具，纯对话
    #   safe_readonly —— 只放行 read/search_in_file/list，且过敏感文件黑名单
    #   unrestricted  —— 不拦
    if getattr(state, "remote_session", False):
        from .config import REMOTE_MODE, REMOTE_ALLOW_WEB
        # 联网查询独立开关:fetch_url / web_search 是只读网络工具(fetch_url 有 SSRF 防护、
        # 拒内网/本机/云元数据)。默认仍不给远程(网络外发保守),但 allow_web_search=true 时
        # 不论 chat_only / safe_readonly 都放行它俩——只加网络查询,不碰文件读写。
        if name in ("fetch_url", "web_search") and REMOTE_ALLOW_WEB:
            pass
        elif REMOTE_MODE == "chat_only":
            ui.show_message(f"\n🔒 远程遥控（纯对话模式），拒绝工具 {name}\n", "tool_tag")
            state.chat_history.append(ToolMessage(
                content=(
                    f"已拒绝 `{name}`：当前遥控为**纯对话模式**（chat_only），"
                    "禁用所有工具以防信息外流。读写文件 / 命令请在 PC 操作。"
                ),
                tool_call_id=call_id,
            ))
            logger.info(f"遥控 chat_only 拒绝工具: {name}")
            return
        elif REMOTE_MODE == "safe_readonly":
            # 跨目录搜(search_files)无法逐一过滤黑名单 → 直接禁；只放行可定位单文件的只读
            _RO_ALLOWED = {"read_file", "read_files", "search_in_file", "list_directory"}
            if name not in _RO_ALLOWED:
                ui.show_message(f"\n🔒 远程遥控（只读模式），拒绝 {name}\n", "tool_tag")
                state.chat_history.append(ToolMessage(
                    content=(
                        f"已拒绝 `{name}`：当前遥控为**只读模式**（safe_readonly），"
                        f"只允许 {', '.join(sorted(_RO_ALLOWED))}。"
                        "写文件 / 命令 / 跨目录搜请在 PC 操作。"
                    ),
                    tool_call_id=call_id,
                ))
                logger.info(f"遥控 safe_readonly 拒绝非只读工具: {name}")
                return
            # read_files 一次读多个文件（paths）：每一个都要过黑名单，不能只看 path
            targets = [args.get("path") or args.get("file") or ""]
            _paths = args.get("paths") or []
            targets += [_paths] if isinstance(_paths, str) else [str(p) for p in _paths if p]
            target = next((t for t in targets if _hits_remote_blocklist(t)), "")
            if target:
                ui.show_message("\n🔒 该文件在遥控敏感黑名单，拒绝远程读取\n", "tool_tag")
                state.chat_history.append(ToolMessage(
                    content=(
                        f"已拒绝读取 `{target}`：该文件在遥控敏感黑名单"
                        "（config / 密钥 / 长期记忆等），不允许远程读取以防泄露。"
                    ),
                    tool_call_id=call_id,
                ))
                logger.info(f"遥控黑名单拒绝读取: {target}")
                return
        # unrestricted: 不拦，照常往下执行

    # 空参数保护：模型流式生成 tool_call 时 arguments 没传全 / JSON 解析失败
    # （常见于 new_string 很长、或服务端流式不稳），会 fallback 成 {}。直接 invoke
    # 只会撞一坨 pydantic 校验错、对模型没指引。这里给清晰中文让它重新完整调用。
    # NO_ARG_OK_TOOLS（没有必填参数的内置工具，如 list_directory / run_tests / git_diff）
    # 空参合法，放行；MCP 工具的空参数由远程 server 自己校验，也放行。
    if not args and name not in NO_ARG_OK_TOOLS and not name.startswith("mcp_"):
        ui.show_message(f"\n⚠️ {name} 的参数为空（生成中断），已请模型重试\n", "tool_result")
        state.chat_history.append(ToolMessage(
            content=(
                f"工具 `{name}` 的调用参数为空——可能是流式生成中断或参数过长没传完整。"
                "请重新调用该工具，一次性完整给出所有必填参数。"
            ),
            tool_call_id=call_id,
        ))
        logger.warning(f"工具 {name} 参数为空，跳过执行并请模型重试")
        return

    display_name, detail = describe_tool_call(name, args)

    ui.show_message(f"\n{display_name}", "tool_tag")
    ui.show_message(f"  {detail}\n", "tool_detail")
    _stats = describe_edit_stats(name, args)
    if _stats:
        ui.show_message(_stats, "tool_stat")          # 改文件那一行右边的 +N −M
    logger.info(f"执行工具: {name}({detail})")

    # ── 调用工具前的钩子（PreToolUse）的决定 ──
    # 钩子已经在 _execute_tool 里跑过（参数改写也已生效），这里在工具行画好之后把钩子行挂上去、
    # 按决定办：排在所有确认卡之前，deny 优先于权限模式的放行（「跳过权限确认」也拦）；allow 不免
    # 确认卡；ask 不管什么权限模式都先弹一张卡问你；continue:false 结束整轮（走停止流程）。
    from . import hooks as _hooks
    pre_hook_views = list(getattr(pre, "views", None) or [])
    if pre is not None:
        _hooks.draw_views(pre_hook_views)
        _refused = ""
        if pre.stop:
            _refused = (f"没有执行 `{name}`：{pre.reason}。这一轮到此结束。")
            _hooks.request_stop(pre.stop)
        elif pre.decision == _hooks.DENY:
            _refused = (f"已被调用工具前的钩子拦下，`{name}` 没有执行：\n{pre.reason}\n"
                        "按上面的原因换个做法，别原样再调用。")
        elif pre.decision == _hooks.ASK:
            _refused = _hook_ask_user(name, display_name, args, pre.reason, ui)
        if _refused:
            _pre_kwargs = {"lingxi_hooks": pre_hook_views} if pre_hook_views else {}
            state.chat_history.append(ToolMessage(content=_refused, tool_call_id=call_id,
                                                  additional_kwargs=_pre_kwargs))
            logger.info(f"调用工具前的钩子没让执行 {name}: {_refused[:60]}")
            return

    # ── MCP / Git 写操作执行前确认 ──
    # call_mcp_tool 转发的按它实际会调的那个 MCP 工具算：确认、"记住"、改动追踪都和直接调一样
    from .mcp_client import forwarded_tool_name
    mcp_name = forwarded_tool_name(name, args)
    if mcp_name:
        _mcp_refusal = _mcp_call_refusal(mcp_name, ui)
        if _mcp_refusal:
            state.chat_history.append(ToolMessage(content=_mcp_refusal, tool_call_id=call_id))
            logger.warning(f"拒绝 MCP 调用 {mcp_name}：{_mcp_refusal[:40]}")
            return
    _git_write_tools = {"git_stage", "git_unstage", "git_commit", "git_switch", "git_push", "create_pr", "review_pr"}
    _asks_first = _git_write_tools | {"http_request", "check_dependencies", "read_mcp"} | ({"schedule_task", "connect_mcp"} if args.get("action") != "list" else set())
    if _refused := _no_one_to_ask(name, args):
        state.chat_history.append(ToolMessage(content=_refused, tool_call_id=call_id))
        logger.warning(f"子 Agent 调 {name} 没让")
        return
    if mcp_name or name in _asks_first:
        _ui = ui if hasattr(ui, "confirm_command") else getattr(state, "ui_ref", None)
        if _ui is None and name in _asks_first:
            state.chat_history.append(ToolMessage(
                content=f"已拒绝执行 `{name}`：当前没有可用的用户确认界面。",
                tool_call_id=call_id,
            ))
            logger.warning(f"无确认界面，拒绝要先问的工具: {name}")
            return
        if _ui is not None:
            from .permission_modes import KIND_GIT_WRITE, KIND_HTTP, KIND_MCP
            _what = mcp_name or name
            if not mcp_name:
                args = _as_called(name, args)
            if name == "http_request":
                from .tools_http import confirmation as _http_card
                _msg, _what = _http_card(args)       # _what：能记住的来源，空串 = 不能记住
                _kind = KIND_HTTP
            elif name == "check_dependencies":
                from .tools_deps import confirmation as _deps_card
                _msg, _what = _deps_card(args)
                _kind = KIND_HTTP
            elif name == "schedule_task":
                from .permission_modes import KIND_SCHEDULE
                from .tools_schedule import confirmation as _schedule_card
                _msg, _wrong = _schedule_card(args)
                if _wrong:                       # 填得不对：不拿去问用户，让模型改
                    state.chat_history.append(ToolMessage(content=_wrong, tool_call_id=call_id))
                    return
                _kind = KIND_SCHEDULE
            elif name == "connect_mcp":
                from .permission_modes import KIND_CONNECT
                from .tools_connect import confirmation as _connect_card
                _msg, _wrong = _connect_card(args)
                if _wrong:                       # 填得不对：不拿去问用户，让模型改
                    state.chat_history.append(ToolMessage(content=_wrong, tool_call_id=call_id))
                    return
                _kind = KIND_CONNECT
            elif name == "read_mcp":
                _msg = f"将从 MCP 服务 {args.get('server', '')} 读取:\n" + _pretty_args({k: v for k, v in args.items() if k != "server" and v})
                _kind, _what = KIND_MCP, f"read:{args.get('server', '')}"            # 「记住」只记读这一个服务
            elif name in _git_write_tools:
                _msg = build_git_write_confirmation(name, args)
                _kind = KIND_GIT_WRITE
            else:
                _mcp_args = args if mcp_name == name else args.get("arguments") or {}
                _msg = (
                    f"将调用 MCP 工具 {display_name}，参数:\n"
                    + _pretty_args(_mcp_args)
                )
                _kind = KIND_MCP
            # 操作类型明说（放行判定按类型，不从文案开头去猜）；MCP 的"记住"只记这一个工具
            allowed, user_feedback = _ui.confirm_command(_msg, kind=_kind, tool=_what)
            if not allowed:
                _reject_msg = f"已拒绝：用户不允许执行工具 `{name}`。"
                if user_feedback:
                    _reject_msg += f"\n用户补充说明：{user_feedback}"
                logger.info(f"用户拒绝执行工具: {name}")
                state.chat_history.append(ToolMessage(
                    content=_reject_msg,
                    tool_call_id=call_id,
                ))
                return

    from contextlib import nullcontext
    from . import run_records as _rr
    from . import session as _session
    from .tools_common import _project_cwd
    from .workspace_changes import refresh_workspace_tracking, track_workspace_changes
    verification = _session.get_verification()
    refresh_workspace_tracking(verification)

    # ── 执行前记录（有副作用的工具）──
    # 位置很关键：所有拒绝闸门（Plan / RAG / 遥控 / 空参 / MCP·Git 确认）都在上面，
    # 走到这里才是真要调用。**写文件工具自己的确认卡在工具内部**，所以这条记录的语义
    # 是"已调度"而不是"已执行"——等确认期间被杀掉的话文件其实没动，但程序分辨不出，
    # 仍按结果未知处理。
    _sess = _session.current_session()
    operation = None
    # 上一个工具若经 BaseException 泄漏了 TLS，这里兜底清掉；本线程本次调用只认
    # 自己 begin_operation 建立的那条记录。
    _rr.clear_current_operation()
    if _rr.needs_record(name):
        if _preinvoked is not None:
            # 不变量被破坏了：`_can_parallel` 本该把需要记录的工具挡在并行预取之外。
            # 预取意味着工具**已经跑完**，这条记录晚了，"执行前"的那一半保障没建立起来。
            # 仍然写——有一条"结果未知"的线索，好过跑过了却什么都没留下。
            logger.error(f"{name} 需要执行前记录却走了并行预取，记录已晚于实际执行")
        try:
            operation = _rr.begin_operation(_sess, tool=name, tool_call_id=call_id, args=args)
        except _rr.InflightWriteError as _if_err:
            # 恢复点没建立起来就**不执行**。假装建立了再动手，比根本没有这套记录更糟：
            # 崩溃后既不知道改了什么，用户还以为有记录可查。
            ui.show_message(f"\n⛔ {_if_err}\n", "tool_tag")
            state.chat_history.append(ToolMessage(
                content=(f"未执行 `{name}`：{_if_err} "
                         "这不是工具本身失败，该操作**没有被调用**，请检查磁盘/权限后重试。"),
                tool_call_id=call_id,
            ))
            logger.error(f"执行前记录写入失败，已中止工具 {name}: {_if_err}")
            return
        # B11a：写文件工具建立撤销记录时从这里取本次调用的运行归属。
        _rr.set_current_operation(operation)

    # 钩子：收集这次调用里跑过的钩子（随工具结果落盘，重画历史照样画）和写过的文件（改完文件后的钩子用）
    _hooks.begin_tool_call()
    try:
        tracking = track_workspace_changes(_project_cwd()) if mcp_name else nullcontext()
        with tracking:
            # 并行预取结果只渲染一次；MCP 的本地写入与命令一样使旧验证失效。
            result = _preinvoked if _preinvoked is not None else get_tool_map()[name].invoke(args)
    except Exception as e:
        result = f"工具执行失败: {e}"
        logger.error(f"工具 {name} 执行失败: {e}")
        # Telegram 通知：工具失败
        try:
            from .notify import notify as _notify
            _notify("error", f"工具失败: {name}", str(e)[:300], "tool_error")
        except Exception:
            pass
    finally:
        refresh_workspace_tracking(verification)
        if operation is not None:
            _rr.clear_current_operation()

    # 参数被调用工具前的钩子改写过：如实告诉模型（不然它对着自己给的参数看结果会糊涂）
    if pre is not None and pre.updated is not None:
        result = _append_to_result(
            result, f"\n\n（调用工具前的钩子「{'、'.join(pre.rewriters)}」改写了这次调用的参数，"
                    f"按改写后的执行：{_hooks._brief(args, 600)}）")

    # 改完文件后的钩子：写文件工具真的写进了文件才跑（失败 / 被拒的写入不记 written），
    # 输出追加到这次的工具结果里给模型看。放在打码之前：脚本输出里的密钥同样要打码
    try:
        _written = _hooks.end_tool_call(keep=True)[1]
        if name in _hooks.EDIT_TOOLS and _written:
            _note = _hooks.after_edit(_written)
            if _note:
                result = str(result) + _note
    except Exception as _hook_err:
        logger.warning(f"改完文件后的钩子没跑完（不影响这次写入）: {_hook_err}")
    # 调用工具后的钩子（PostToolUse）：拿到结果（先打码再给脚本），能追加一段给模型看的说明
    try:
        from .secret_mask import mask as _mask_for_hook
        _post_note = _hooks.post_tool_use(name, args, call_id, _mask_for_hook(str(result)))
        if _post_note:
            result = _append_to_result(result, _post_note)
    except Exception as _hook_err:
        logger.warning(f"调用工具后的钩子没跑完（不影响这次结果）: {_hook_err}")
    hook_views = pre_hook_views + _hooks.end_tool_call()[0]

    # 截图 / 读图直接交给主模型看的原图（tool_images.WithImages）：打码只管文字，图先取下来，
    # 存进历史时再拼成「文字 + 图片块」。界面、日志、账本照旧只看文字
    result_images = getattr(result, "images", None) or []
    # 已经交给识别模型看过的图（to_model=False）不进主模型上下文，只存下来给界面看
    model_images = result_images if getattr(result, "to_model", True) else []
    from .tool_images import save_for_view
    view_names = save_for_view(result_images)

    # 用命令 / 抓网页去取浏览器里正开着的页面：提一句用浏览器工具看（tools_browser.open_page_note）。
    # 浏览器没开着时 open_page_note 直接返回空，不会去开浏览器
    if name in _OPEN_PAGE_NOTE_TOOLS:
        try:
            from .tools_browser import open_page_note
            result = str(result) + open_page_note(json.dumps(args, ensure_ascii=False))
        except Exception as _note_err:
            logger.warning(f"核对浏览器开着的页面失败（不影响结果）: {_note_err}")

    # 工具结果在进历史 / 界面 / 日志之前统一打码：read_file 读 config.json、命令输出里 echo 出
    # key，原文会随 chat_history 落盘并发给模型服务商。放在这里是因为它是所有工具的唯一出口
    # （并行预取的结果也从 _preinvoked 汇到这里）；run_command 的流式输出在 tools 侧另有一道。
    try:
        from .secret_mask import mask as _mask_secrets
        result = _mask_secrets(str(result))
    except Exception as _mask_err:
        logger.warning(f"工具结果打码失败（按原文继续）: {_mask_err}")

    # 运行账本：所有拒绝闸门都在上面，走到这里工具真的跑过了（含并行预取）。
    # 字数按打码后的结果算——那才是进历史、下一轮要重新发出去并计费的内容。
    _ledger = getattr(_sess, "run_ledger", None)
    if _ledger is not None:
        _ledger.record_tool(name, len(str(result)))

    # 流式工具（run_command）执行过程中已经把每行 stdout 实时 push 到 UI 了；
    # 这里若再 push 一次 result，会把所有输出在末尾**重复显示一遍**。
    # 所以对流式工具跳过 UI display；AI 那边仍然拿到完整 result。
    if name not in STREAMING_TOOLS:
        display_result = str(result)
        if len(display_result) > TOOL_RESULT_PREVIEW_CHARS:
            display_result = display_result[:TOOL_RESULT_PREVIEW_CHARS] + "\n... [结果已截断]"
        ui.show_message(f"{display_result}\n", "tool_result")
    # 问用户：答完把工具行那一行换成「短名 → 答案」（重画历史时 chat_window 用同一个函数）
    if name in ("ask_user", "propose_plan"):
        from .tools_ask import plan_summary_from_result, summary_from_result
        _answered = (summary_from_result if name == "ask_user" else plan_summary_from_result)(args, result)
        if _answered:
            ui.show_message(_answered, "tool_detail")
    # 这次看的图进当前工具行（界面上看得到截了什么）
    from .tool_images import view_path
    for _name in view_names:
        ui.show_message(view_path(_name), "tool_image")
    logger.info(f"工具结果: {str(result)[:200]}...")

    # 工具结束后重置 AI 回复跟踪，避免最终 markdown 渲染把工具结果覆盖
    ui.show_message("", "reset_ai_reply")

    from .tool_images import tool_content as _tool_content
    _tool_kwargs = {}
    if view_names:
        _tool_kwargs["lingxi_images"] = view_names
    if hook_views:
        _tool_kwargs["lingxi_hooks"] = hook_views      # 钩子那几行（界面重画用，不发给模型）
    state.chat_history.append(ToolMessage(
        content=_tool_content(str(result), model_images), tool_call_id=call_id,
        additional_kwargs=_tool_kwargs))
    # 自动任务台账（M1）：记"已改文件/已跑命令"，逐轮注入 system prompt、不受压缩影响
    # 持快照锁改：save_session 会在同一把锁内一次性取走"计划 + 台账"，不加锁的话
    # 存盘可能拍到台账改了一半的中间态。临界区只有这一个纯 dict 操作，极短。
    try:
        from . import session as _session_mod
        with _session_mod.current_session().snapshot_lock:
            state.record_tool_in_ledger(state.task_ledger, name, args, result)
    except Exception:
        pass
    # 工具结果已固化到 chat_history → 清 render_log（切回靠 _redraw_chat 画 ToolMessage）
    _session.seal_render_log()

    # ── 提交：工具结果 + 台账 + 进度 + 待验证事项在同一份主快照里落盘，然后才清 inflight ──
    # 顺序不可颠倒。先删标记再保存的话，保存失败就等于把唯一的恢复线索也丢了。
    if operation is not None:
        try:
            _rr.commit_operation(_sess, operation, ui=ui)
        except Exception as _commit_err:
            # 提交失败不改变已经发生的事：工具跑过了、结果已经在 chat_history 里。
            # 标记留着，下次启动按"结果未知"如实报告。
            logger.error(f"提交工具边界快照失败 {name}: {_commit_err}", exc_info=True)
