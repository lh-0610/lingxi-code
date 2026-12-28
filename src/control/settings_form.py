"""设置窗口有哪些页、哪些项，怎么读、怎么核对、怎么存进 config.json。
画和问在 ui/web_settings.py。

- **存之前重读一遍磁盘**，只改交进来的那几项，不认识的项原样留着；写到一半不会留下半截文件，写的那一下发现别人刚改过就在新的
  那份上重来（`update`）。
- 网页交上来的当不可信：不认识的项、类型不对、不在下拉框里的值一律整份不收（`Refused`），填错的数字列出来（`check`）。
- 密钥只在这里和 config.json 之间走，给网页看的那份由 form_view.secret 做，只有「填过没有」和末四位。
"""
import copy
import json
import os
import re
import time
import traceback
from dataclasses import dataclass, field

from ..limits import (
    AGENT_MAX_ROUNDS_DEFAULT, CONTEXT_TRIM_TOKENS_DEFAULT, CONTEXT_TRIM_TOKENS_MIN, OLLAMA_NUM_CTX_DEFAULT, OLLAMA_NUM_CTX_MIN, RAG_MIN_CHUNK_SIZE,
)
from ..paths import logger
from .form_view import Refused


# ── 有哪些 ───────────────────────────────────────────────

@dataclass(frozen=True)
class Item:
    """config.json 里的一项。key 带点的是嵌套的。"""
    key: str
    kind: str                    # text / secret / number / bool / pick / lines / folder / model（从模型列表里选一个，hint 是不选时显示的字）
    label: str
    hint: str = ""               # 框里的提示字
    default: object = ""
    options: tuple = ()          # pick：(显示的字, 值)，第一个是默认
    height: int = 70             # lines：框至少多高
    note: str = ""               # 紧跟在框下面的说明（model）


@dataclass(frozen=True)
class Title:
    text: str


@dataclass(frozen=True)
class Note:
    text: str


@dataclass(frozen=True)
class Card:
    title: str
    items: tuple
    hint: str = ""
    note: str = ""               # 最后一项下面的说明


@dataclass(frozen=True)
class Part:
    """不在表单里的一块列表：自定义模型 / 权限规则 / 命令 / 钩子（settings_lists.py）。"""
    name: str


@dataclass(frozen=True)
class Usage:
    """用量统计（usage_view.py）：翻到这一页才去数。"""


@dataclass(frozen=True)
class Page:
    name: str
    title: str
    icon: str
    blocks: tuple = field(repr=False)


def _models(key):
    return Item(key, "lines", "可用模型 ID（每行一个）", "例如：mimo-v2.5-pro\nmimo-v2.5", height=56)


def _key(key, hint):
    return Item(key, "secret", "API Key", hint)


def _url(key, hint):
    return Item(key, "text", "Base URL", hint)


def _builtin_commands():
    from .. import slash_commands
    return "\n".join(f"/{c.name}　{c.description}" for c in slash_commands.BUILTINS) + "\n（在本机执行，不发给模型；只能看，不能改）\n" + "\n".join(
        f"/{c.name}　{c.description}" for c in slash_commands.SHIPPED) + "\n（展开成一段话发给模型；想改就自己新建一个同名的）"


PAGES = (
    Page("models", "模型", "bot.svg", (
        Title("大模型配置"),
        Card("通义千问 (Qwen)", (_key("qwen_api_key", "sk-..."), _url("qwen_base_url", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
                             _models("qwen_cloud_models"))),
        Card("Anthropic Claude", (_key("anthropic_api_key", "sk-ant-..."), _models("anthropic_models")), hint="API 官方端点，无需 Base URL"),
        Card("MiMo（Anthropic 兼容）", (_key("mimo_api_key", "tp-..."), _url("mimo_base_url", "https://token-plan-sgp.xiaomimimo.com/anthropic"),
                                   _models("mimo_models"))),
        Card("DeepSeek", (_key("deepseek_api_key", "sk-..."), _url("deepseek_base_url", "https://api.deepseek.com"), _models("deepseek_models"))),
        Card("DeepSeek (Responses API)", (_key("responses_api_key", "sk-...（留空复用 DeepSeek key）"),
                                          _url("responses_base_url", "https://api.deepseek.com"), _models("responses_models")),
             hint="OpenAI Responses 协议（DeepSeek 等挂在 /responses 端点）。思考链规整、支持语义化工具调用。"
                  "挂其它支持 /responses 的网关就改 Base URL。"),
        Card("Google Gemini", (_key("google_api_key", "AIza..."), _models("gemini_models")),
             note="默认为空，有需要请自行填入 model ID（如 gemini-2.0-flash）"),
        Card("Ollama 本地", (_url("ollama_base_url", "http://127.0.0.1:11434"), _models("ollama_models"),
                           Item("ollama_num_ctx", "number", "上下文大小（token）", str(OLLAMA_NUM_CTX_DEFAULT), str(OLLAMA_NUM_CTX_DEFAULT))), hint="本机部署，无需 API Key",
             note="灵犀的提示和工具说明就有两万多 token，至少要 32768。越大越占显存，放不下会变慢"),
        Title("Claude Code"),
        Item("claude_code_model", "text", "底层模型（可选，留空 = CLI 默认）", "例如：claude-sonnet-4-20250514"),
        Title("默认模型"),
        Item("default_model_id", "text", "默认模型（打开时先选上次用的模型，没有才用它）——可填模型 ID 或显示名", "mimo-v2.5-pro", "mimo-v2.5-pro"),
        Title("图片识别模型"),
        Item("vision_model_id", "model", "选一个能看图的模型（如 MiMo Omni / Claude / Gemini）", "（不启用图片识别）",
             note="发图片时，若当前对话模型 ≠ 此模型，会先用它把图识别成文字再交给当前模型。选「不启用」= 非视觉模型不能直接收图。"),
        Title("分工"),
        Item("explore_model_id", "model", "派出去查代码的子 Agent 用哪个模型", "（和主 Agent 一样）",
             note="它只读代码、写报告，用便宜的快模型能省不少；报告质量不够时再换回来。"),
        Item("second_model_id", "model", "「第二意见」找哪个模型（对话里打 /second-opinion）", "（还没选）", note="最好和平时用的不是一家：两边看漏的地方不一样。"),
        Title("自定义模型（OpenAI / Anthropic / Responses 兼容）"),
        Part("models"),
    )),
    Page("remote", "远程", "smartphone.svg", (
        Title("Telegram 通知（PC→手机）"),
        Item("notify.enabled", "bool", "启用通知", default=False),
        Item("remote_control.telegram_confirm", "bool", "命令确认推送到手机（关掉后命令/编辑确认只在 PC 弹）", default=True),
        Item("notify.telegram_bot_token", "secret", "Bot Token", "@BotFather 拿"),
        Item("notify.telegram_chat_id", "text", "Chat ID", "getUpdates 里的 chat.id"),
        Title("Telegram 遥控（手机→PC）"),
        Item("remote_control.enabled", "bool", "启用遥控", default=False),
        Item("remote_control.mode", "pick", "安全模式", options=(
            ("纯对话（最安全，禁所有工具）", "chat_only"),
            ("只读代码（敏感文件黑名单）", "safe_readonly"),
            ("不设防（全开，自负）", "unrestricted"))),
        Item("remote_control.readonly_blocklist", "lines", "额外敏感文件黑名单（每行一个）"),
    )),
    # 知识库【目录】不放这里：它和「重建索引」按钮绑在侧栏卡片里更顺手，改目录立刻能重建，不用来回切设置窗
    Page("kb", "知识库", "search.svg", (
        Title("Embedding（向量化模型）"),
        Item("rag.embed_model", "text", "Embedding 模型 ID", "text-embedding-v3", "text-embedding-v3"),
        Item("rag.embed_base_url", "text", "Embedding 端点（留空 = 复用「模型」页的通义千问）", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
        Item("rag.embed_api_key", "secret", "Embedding API Key（留空 = 复用通义千问 Key）", "sk-..."),
        Note("走 OpenAI 兼容的 /embeddings 接口；留空则复用「模型」页的通义千问端点 / Key。\n"
             "改 Embedding 模型 / 端点后，旧索引不再匹配 —— 保存后在侧栏知识库卡片点「重建索引」。"),
        Title("检索"),
        Item("rag.top_k", "number", "返回片段数 top_k", "5", "5"),
        Item("rag.chunk_size", "number", "切块大小（字符）", "800", "800"),
        Item("rag.chunk_overlap", "number", "切块重叠字符数（0 = 关闭）", "120", "120"),
        Item("rag.min_score", "number", "相似度下限 min_score（0 = 不过滤）", "0.0", "0.0"),
        Note("改 chunk_size / chunk_overlap 同样需要重建索引才生效。"),
        Title("重排 Rerank（两阶段精排，可选）"),
        Item("rag.rerank", "bool", "启用重排：先向量粗召回 rerank_top_n 条，再交叉编码器精排到 top_k", default=False),
        Item("rag.rerank_model", "text", "重排模型 ID", "gte-rerank-v2", "gte-rerank-v2"),
        Item("rag.rerank_top_n", "number", "重排候选数 rerank_top_n", "20", "20"),
        Note("知识库【目录】在左侧栏「知识库」卡片里选择并重建（改目录即可当场重建，无需重启）。"),
    )),
    Page("memories", "记忆", "brain_lucide.svg", (
        Title("长期记忆"),
        Note("灵犀在每个对话里都会看到的几句话：你的习惯、偏好、项目的约定。你说「记住……」它会记，也可以在这里加。\n"
             "记得多了每次都要多花一点钱，过时的删掉就好。"),
        Part("memories"),
        Item("auto_memory", "bool", "聊天里说到长期的习惯、要求时，挑出来列在上面等我点头（不会自己记；挑一次的花费和起个标题差不多）", default=True))),
    Page("rules", "权限", "lock.svg", (
        Title("记住的权限"),
        Note("确认卡上点「允许并记住」会记到这里，重启应用、新开会话都照样生效。\n"
             "• 命令按 base 命令记（信任 git = 所有 git 开头的命令）；文件按路径记\n"
             "• 记的时候有当前项目 → 只对该项目生效；没有项目 → 全局生效\n"
             "• 危险命令、会写文件的脚本、Git 写操作、派子 Agent 永远记不住，每次都问\n"
             "• 撤销立即生效，不用重启"),
        Part("rules"),
    )),
    # 斜杠命令、钩子：改动直接写各自的文件，不等「保存」
    Page("commands", "命令", "terminal.svg", (
        Title("自己的命令"),
        Note("在输入框开头打 / 就能用。一条命令就是一段常发的话，里面的 $ARGUMENTS 换成命令后面打的字。\n"
             "• 我的：所有项目都能用；本项目：存在项目的 .lingxi/commands 里，可以提交进仓库大家共用\n"
             "• 存成 .md 文件，直接改文件也行，不用重启；新建、编辑、删除立即生效（不用点「保存」）"),
        Part("commands"),
        Title("内置命令"),
        Note(_builtin_commands()),
    )),
    Page("hooks", "钩子", "anchor.svg", (
        Title("钩子"),
        Note("到了时机自动运行你写的命令或脚本：调用工具前拦下不想要的操作、调用工具后格式化、回答结束前跑测试……\n"
             "• 时机名、标准输入的 JSON 和 Claude Code / Codex 一样（PreToolUse、PostToolUse、Stop……），写给它们的脚本稍改就能用\n"
             "• 退出码 0 = 通过，2 = 拦下（错误输出当原因）；「改完文件后」「说完成之前」非 0 都算没通过，输出交给灵犀接着处理\n"
             "• 我的：所有项目都生效；本项目：存在项目的 .lingxi/hooks.json 里，别人项目里带的钩子第一次运行前会问你\n"
             "• 改了立即生效，不用重启，也不用点「保存」"),
        Part("hooks"),
    )),
    Page("plugins", "插件", "plug.svg", (
        Title("插件"),
        Note("一个文件夹（或 .zip 压缩包）里打包好的命令、操作手册、子 Agent、钩子和 MCP 服务，一次装好，一起开关、一起删。Claude Code 的插件可以直接用。\n"
             "• 从本机的文件夹或 .zip 压缩包装（网上的先下载好）：装的是抄进来的一份，原来的文件夹以后怎么变都不影响，要新的点「更新」\n"
             "• 装之前会列出它要自己运行的命令。装好以后，它的钩子和 MCP 服务不再一次次问你，只装信得过的\n"
             "• 用的时候名字前面带插件名：/插件:命令。装、开关、删除立即生效（不用点「保存」）"),
        Part("plugins"),
    )),
    Page("schedules", "定时", "timer.svg", (
        Title("定时任务"),
        Note("到点、或者有了新提交、新文件，自动开一个新会话去做，做完弹通知。结果就是那个会话，在左侧它的项目下面，可以接着聊。也可以在对话里说一句（「每天早上九点帮我……」），灵犀来建，你点确认。\n"
             "• 灵犀开着才跑，收在托盘里也算；没开着、电脑睡着时错过的，下次打开时问你要不要补跑\n"
             "• 那时候没有人点确认：要你同意的操作一律自动拒绝，结果里写明有几步没获准\n"
             "• 浏览器、桌面窗口、Git 提交和推送都不给它用；一次最多跑 1 小时，同时只跑一个"),
        Part("schedules"))),
    Page("usage", "用量", "chart-column.svg", (Usage(),)),
    Page("advanced", "高级", "settings_lucide.svg", (
        Title("Agent 主循环"),
        Item("agent_max_rounds", "number", "单次交互的最大轮次（0 = 不限）", str(AGENT_MAX_ROUNDS_DEFAULT), str(AGENT_MAX_ROUNDS_DEFAULT)),
        Note("一轮 = 一次模型调用 + 它请求的工具执行。到达上限会自动停下并说明原因。\n"
             "• 正常编码任务 10~20 轮封顶，触顶通常意味着模型陷进了循环\n"
             "• **设 0 = 不限轮次**：一直调用到模型自己停或你点停止。此时没有任何自动刹车，\n"
             "  模型打转时 token 会一直烧下去——只在需要超长自主任务、且你会盯着时才这么设"),
        Title("命令的权限"),
        Item("commands_drop_admin", "bool", "模型跑的命令不带管理员权限（灵犀自己带着时才有区别）", default=True),
        Note("关了 UAC，或者「以管理员身份运行」了灵犀，它起的命令也是管理员：写错一条，系统目录、系统服务都改得了。\n"
             "• 开着时，命令、测试、笔记本、Git、钩子、语言服务器、Claude Code 都去掉管理员权限再跑；MCP 服务不受影响\n"
             "• 真要管理员的（装软件、改系统设置、建符号链接），灵犀会单独申请，每次都问你\n"
             "• 你自己的文件它照样动得了，那部分靠确认卡"),
        Title("上下文长度"),
        Item("context_trim_tokens", "number", "上下文回收线（token）", str(CONTEXT_TRIM_TOKENS_DEFAULT), str(CONTEXT_TRIM_TOKENS_DEFAULT)),
        Note("每轮发给模型的对话历史涨过这条线，就把较早的大工具结果（读过的文件、搜索结果等）折成一行摘要，"
             "降到这条线的一半；模型需要时会重新读。界面上的对话不受影响。\n"
             "• 默认 20 万：一百轮左右的任务一般到不了，不会触发\n"
             "• 设低（比如 100000）：上下文短；但每回收一次要重建一次缓存，实测长任务总花费多 6% 左右，"
             "模型也可能重读文件\n"
             "• 设高：DeepSeek 这类 100 万窗口的模型可以设到几十万，更晚才回收；再高也不会超过模型自己的窗口"),
        Title("侧栏浏览器"),
        Item("agent_cursor", "bool", "模型操作网页时显示「灵犀的鼠标」（指针 + 点击涟漪，不动你的鼠标）", default=True),
        Title("回复里的链接"),
        Item("link_open_mode", "pick", "点击回复里的网页链接", options=(("用系统浏览器打开", "system"), ("在侧栏浏览器打开", "panel"))),
        Note("• 本机地址（localhost）总在侧栏浏览器打开，调试自己的页面时模型也看得到\n"
             "• 右键链接两种打开方式都能选；改完立即生效"),
        Title("外部编辑器"),
        Item("external_editor", "text", "右键「在编辑器中打开」用哪个程序（.exe 的完整路径）", "留空 = 自动找 VS Code、Cursor、PyCharm、Notepad++ 等"),
        Title("网络搜索"),
        Item("web_search_provider", "pick", "用哪个搜索服务", options=(
            ("自动：中文问题先 DeepSeek，其余先 Tavily；出错就换下一个", "auto"),
            ("只用 DeepSeek", "deepseek"), ("只用 Tavily", "tavily"), ("只用博查", "bocha"))),
        Item("web_search_api_key", "secret", "Tavily API Key", "tvly-..."),
        Item("bocha_api_key", "secret", "博查 API Key", "sk-..."),
        Item("web_search_deep", "bool", "深度搜索：自动读前几个结果的原文，按问题挑出最相关的段落", default=False),
        Note("• DeepSeek 搜索直接用「模型」页里 DeepSeek 的 key，中文结果最好，约 5 元 / 千次（失败和空结果不收费）\n"
             "• Tavily（tavily.com）每月有免费额度；博查（open.bochaai.com）只用它的普通搜索\n"
             "• 网站拒绝直接抓取（403 等）时，会改用 DeepSeek 的抓取接口再读一次\n"
             "• 深度搜索更准，但每次搜索会多等几秒（要读网页原文），不额外花搜索额度"),
        Title("无项目工作区"),
        Item("default_workspace", "folder", "没打开项目时，AI 读写文件、运行命令都在这个文件夹", "留空 = 「文档」下的「灵犀工作区」"),
        Title("窗口"),
        Item("desktop_notify_confirm", "bool", "灵犀等你确认、等你选时弹桌面通知（窗口不在最前时，右下角）", default=True),
        Item("desktop_notify_done", "bool", "回复完了弹桌面通知", default=True),
        Item("desktop_notify_content", "bool", "通知里带内容（回复开头、要执行的命令；锁屏和通知中心别人也看得到）", default=False),
        Title("MCP（高级 · 可选）"),
        Item("mcp_enabled", "bool", "启用 MCP（连接外部工具服务器）", default=True),
        Note("连外部 MCP server（filesystem / fetch / github 等），把它们的工具给 AI 用。\n"
             "• 关掉这个开关 = 完全不连 MCP，灵犀内置工具照常用\n"
             "• server 列表在 config.json 的 mcp_servers 里编辑（暂不支持 UI 增删）\n"
             "• 要登录的远程服务（Slack、Notion、Linear 这些）：它那一条里加 \"oauth\": true，再在对话里打 /mcp login 名字；"
             "用密钥的写进 \"headers\"。对话里打 /mcp 看各个服务的状态\n"
             "  —— config.json 在哪？点本弹窗左下角「config」按钮直达目录\n"
             "• 支持 4 种传输方式：stdio（本地进程）/ sse / streamable_http / auto（自动检测）\n"
             "• 工具默认按需加载：AI 只看到服务名和 description，要用时再查；\n"
             "  常用的小服务写 \"load\": \"always\"，工具直接给 AI\n"
             "• stdio 类型的 server 需要你的机器装了 Node.js\n"
             "• 保存设置或改完 config.json 后自动重连，不用重启"),
    )),
)

HINT = "保存后立即生效"
# 导航底下那几个：不是设置项
LINKS = (("roles", "roles", "folder_lucide.svg", "打开角色卡目录"), ("logs", "logs", "logs_lucide.svg", "打开日志目录"),
         ("config", "config", "folder_lucide.svg", "打开 config.json 所在目录（编辑 mcp_servers 等）"), ("about", "关于", "info_lucide.svg", ""))
ABOUT = (("技术栈", "LangChain + Electron + React"), ("支持上游", "MiMo · Qwen · Claude · DeepSeek · Responses(DeepSeek V4) · Ollama · Claude Code"),
         ("本地能力", "多角色卡 · 持久化记忆 · MCP 工具"))
SOURCE_URL = "https://github.com/"


def _all_items():
    for page in PAGES:
        for block in page.blocks:
            yield from block.items if isinstance(block, Card) else (block,) if isinstance(block, Item) else ()


ITEMS = {item.key: item for item in _all_items()}


@dataclass(frozen=True)
class Number:
    cast: type
    default: object              # 空着就是它
    label: str
    ok: object                   # 数在不在能用的范围里
    why: str


# 数字存成数字：文本框里是字，"50" 这种进了配置各处还要各转一遍。ok 只有网页版查：不在范围里的 config.py 会悄悄换成别的
NUMBERS = {
    "rag.top_k": Number(int, 5, "返回片段数 top_k", lambda n: 1 <= n <= 1000, "要 1 到 1000"),
    "rag.chunk_size": Number(int, 800, "切块大小", lambda n: RAG_MIN_CHUNK_SIZE <= n <= 1_000_000, f"至少 {RAG_MIN_CHUNK_SIZE}"),
    "rag.chunk_overlap": Number(int, 120, "切块重叠字符数", lambda n: 0 <= n <= 1_000_000, "不能是负数"),
    "rag.rerank_top_n": Number(int, 20, "重排候选数 rerank_top_n", lambda n: 1 <= n <= 1000, "要 1 到 1000"),
    "rag.min_score": Number(float, 0.0, "相似度下限 min_score", lambda n: 0 <= n <= 1, "要 0 到 1"),
    "agent_max_rounds": Number(int, AGENT_MAX_ROUNDS_DEFAULT, "单次交互的最大轮次", lambda n: 0 <= n <= 1_000_000, "不能是负数"),
    "context_trim_tokens": Number(int, CONTEXT_TRIM_TOKENS_DEFAULT, "上下文回收线", lambda n: n == 0 or CONTEXT_TRIM_TOKENS_MIN <= n <= 100_000_000,
                                  f"要么是 0，要么至少 {CONTEXT_TRIM_TOKENS_MIN}"),
    "ollama_num_ctx": Number(int, OLLAMA_NUM_CTX_DEFAULT, "Ollama 上下文大小", lambda n: OLLAMA_NUM_CTX_MIN <= n <= 10_000_000, f"至少 {OLLAMA_NUM_CTX_MIN}"),
}
BAD_TITLE, BAD_TEXT, BAD_LABEL = "数字填得不对", "下面几项不是数字，改好再保存。还没有写入任何设置。", "需要改的"

# 没写进 config.json 的模型列表显示程序里的默认值：项 → config.py 里的常量名
_LIST_DEFAULTS = {
    "mimo_models": "MIMO_MODELS", "qwen_cloud_models": "QWEN_CLOUD_MODELS", "ollama_models": "OLLAMA_MODELS", "anthropic_models": "ANTHROPIC_MODELS",
    "gemini_models": "GEMINI_MODELS", "deepseek_models": "DEEPSEEK_MODELS", "responses_models": "RESPONSES_MODELS",
}


# ── 读 ───────────────────────────────────────────────────

def get_nested(config, dotted_key, default=""):
    """读嵌套值，如 'notify.enabled' → config['notify']['enabled']。"""
    cur = config
    for part in dotted_key.split("."):
        if not isinstance(cur, dict):
            return default
        cur = cur.get(part, {})
    return cur if cur != {} else default


def set_nested(config, dotted_key, value):
    """写嵌套值，自动创建中间层。中间那层在、但不是对象（损坏的配置 "rag": "oops"）就换成空的，不然下标赋值抛 TypeError、存不下去。"""
    *parts, last = dotted_key.split(".")
    cur = config
    for p in parts:
        nxt = cur.get(p)
        if not isinstance(nxt, dict):
            nxt = cur[p] = {}
        cur = nxt
    cur[last] = value


def raw_of(config, key, default=""):
    return get_nested(config, key, default) if "." in key else config.get(key, default)


def text_of(config, key, default="") -> str:
    """框里显示什么。没填才回填默认；0 是合法值（轮次 0 = 不限），显示成默认值的话随手一存就把 0 改掉了。"""
    raw = raw_of(config, key, default)
    return str(default if raw is None or raw == "" else raw)


def bool_of(config, key, default=False) -> bool:
    """和 config.py 加载时同一种严格解析：字符串 "false" 不能显示成开着，存回去就真开了（重排要花钱）。"""
    from ..config import _parse_bool
    parsed = _parse_bool(raw_of(config, key, default))
    return default if parsed is None else parsed


def lines_of(config, key) -> str:
    raw = raw_of(config, key, None)
    if raw is None and key in _LIST_DEFAULTS:
        from .. import config as _cfg
        raw = getattr(_cfg, _LIST_DEFAULTS[key], [])
    if isinstance(raw, list):
        return "\n".join(str(x) for x in raw)
    return "" if raw is None else str(raw)


def split_lines(text) -> list:
    return [line.strip() for line in text.splitlines() if line.strip()]


def model_options(empty) -> list:
    """能选哪些模型：[(显示的字, 值)]，第一个是不选。值存显示名不存 model_id：两个模型可能共用一个 id，显示名唯一。
    Claude Code 是命令行模式，图片识别、派出去查东西都用不了它。"""
    from ..models import MODEL_LIST, model_ready
    return [(empty, "")] + [(name if model_ready(i) else f"{name}（还没填密钥）", name) for i, (name, mtype, model_id, _) in enumerate(MODEL_LIST) if model_id and mtype != "claude-code"]


def model_of(config, key) -> str:
    """现在选的是哪个。配置里可能是显示名，也可能是 model_id（旧配置 / 手改的），换算成显示名；那个模型已经没了就是没选。"""
    from ..models import MODEL_LIST, resolve_model_ref
    current = str(config.get(key, "") or "")
    offered = {value for _text, value in model_options("")}
    if current and current not in offered:
        at = resolve_model_ref(current, exclude_types=("claude-code",))
        current = MODEL_LIST[at][0] if at >= 0 else ""
    return current if current in offered else ""


# ── 核对 ─────────────────────────────────────────────────

def parse_number(text: str, caster):
    """数字框里的字 → 数字。认千分位（150,000 / 150，000 / 150 000 / 150_000），认不出返回 None。"""
    cleaned = re.sub(r"(?<=\d)[,，_\s](?=\d{3}(?!\d))", "", (text or "").strip())
    try:
        return caster(cleaned)
    except (TypeError, ValueError):
        return None


def numbers(texts: dict) -> tuple[dict, list]:
    """{项: 框里的字} → ({项: 数字}, [(项, 哪儿不对)])。空着 = 用默认值。填错就停下来说清楚：静默换成默认值，用户以为自己填的数在起作用。"""
    found, bad = {}, []
    for key, text in texts.items():
        n, text = NUMBERS[key], text.strip()
        found[key] = n.default if not text else parse_number(text, n.cast)
        if found[key] is None:
            bad.append((key, f"{n.label}：{text}"))
    return found, bad


def check(values: dict) -> tuple[dict, list]:
    """网页交上来的 {项: 值} → ({项: 要写进去的}, [(项, 哪儿不对)])。values 已经过 form_view.take：都是认得的项，类型、下拉框的取值都对。"""
    out, bad = {}, []
    for key, value in values.items():
        item = ITEMS[key]
        if item.kind == "number":
            got, wrong = numbers({key: value})
            n = NUMBERS[key]
            if not wrong and not n.ok(got[key]):            # nan、inf 在这里也不成
                wrong = [(key, f"{n.label}：{value.strip()}（{n.why}）")]
            bad += wrong
            out[key] = got[key]
        elif item.kind == "lines":
            out[key] = split_lines(value)
        else:
            out[key] = value.strip() if isinstance(value, str) else value
    return out, bad


# ── 存 ───────────────────────────────────────────────────

def put(data: dict, changes: dict) -> None:
    for key, value in changes.items():
        if "." in key:
            set_nested(data, key, value)
        else:
            data[key] = value


def check_together(data: dict, changes: dict) -> None:
    """几项放在一起对不对：只在这次动了其中一项时看。"""
    if "rag.chunk_size" in changes or "rag.chunk_overlap" in changes:
        size, overlap = (parse_number(text_of(data, key, NUMBERS[key].default), int) for key in ("rag.chunk_size", "rag.chunk_overlap"))
        if size is not None and overlap is not None and overlap >= size:
            raise Refused(f"切块重叠（{overlap}）要比切块大小（{size}）小。还没有写入任何设置。")


def _bytes(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def read_disk(path):
    """(原样的字节, 内容)。没有这个文件：(None, {})。在，但是读不了、格式不对：内容是 None。"""
    raw = None
    try:
        raw = _bytes(path)
        if raw is None:
            return None, {}
        data = json.loads(raw.decode("utf-8-sig"))
        return raw, data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return raw, None


def _steady(path, expected):
    """读一份。正被别的程序写到一半、替换到一半的，等它一下。expected：打开时有这个文件，没了多半只是一会儿。"""
    for wait in (0.05, 0.15, 0):
        raw, data = read_disk(path)
        settled = data is not None and (raw is not None or not expected)
        if settled or not wait:
            return raw, data
        time.sleep(wait)


def _dump(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def update(path, change, *, missing=None, broken=None) -> dict:
    """在磁盘上最新的那份上改：change(内容) 就地改，抛 Refused 就什么都不写。返回写下的内容。

    missing：文件没了时拿什么当底子（打开设置时读到的那份：别的程序可能正删了再建，只写这几项会丢掉其余的）。
    broken：文件在但读不出来时拿什么当底子；不给就不写（Refused），免得盖掉用户改了一半的。
    先写临时文件再替换，监视 config.json 的热更新读不到半截；替换之前再看一眼，别人刚改过就在新的那份上重来。没变化就不写。"""
    tmp = f"{path}.{os.getpid()}.tmp"
    for _ in range(5):
        raw, data = _steady(path, bool(missing))
        fresh = raw is None or data is None                  # 底子不是磁盘上那份：没变化也要写
        if data is None:
            if broken is None:
                raise Refused("config.json 现在读不出来（格式不对，或者正被别的程序占着），怕盖掉里面的内容，没有写入。改好它再保存。")
            data = copy.deepcopy(broken)
        elif raw is None:
            data = copy.deepcopy(missing or {})
        before = _dump(data)
        change(data)
        text = _dump(data)
        if not fresh and text == before:
            return data
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            if _bytes(path) == raw and _replace(tmp, path):
                return data
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    raise OSError("config.json 一直在被别的程序改，没有写进去")


def _replace(tmp, path) -> bool:
    """替换。文件正被别的程序打开着（杀毒、编辑器）时等一下再试。"""
    for wait in (0.05, 0.15, None):
        try:
            os.replace(tmp, path)
            return True
        except PermissionError:
            if wait is None:
                raise
            time.sleep(wait)


def apply_now(written: dict):
    """热更新：改动当场生效（模型列表、密钥、遥控、MCP……）。返回 ApplyResult；没能当场生效返回 None。
    传刚写下的内容，不再读一遍盘；深拷贝一份，免得和手里的共用。"""
    from .. import config_apply
    try:
        return config_apply.reload_and_apply(copy.deepcopy(written))
    except Exception:
        from .. import secret_mask
        secret_mask.refresh(written)                         # 报错里可能带着刚填的密钥：先认得它再记日志
        logger.warning(f"设置热更新失败\n{secret_mask.mask(traceback.format_exc())}")
        return None


def folder(what: str) -> str:
    """导航底下那几个目录。都是用户的东西，在数据根下，不在只读的程序资源里。"""
    from .. import paths
    return {"roles": paths.roles_dir(), "logs": paths.LOG_DIR, "config": os.path.dirname(os.path.abspath(paths.CONFIG_PATH))}[what]


# ── 自定义模型 ─────────────────────────────────────────────

PROTOCOLS = (("OpenAI 兼容（默认 — 适配大多数第三方 API）", "openai"), ("Anthropic 兼容（Claude 系 / MiMo 风）", "anthropic"),
             ("OpenAI Responses（/responses 端点，如 DeepSeek V4）", "responses"))
MODEL_TIP = "提示：新增 / 修改自定义模型后点「保存」，模型菜单里马上就有"


def model_name(cm: dict) -> str:
    return str(cm.get("name", cm.get("model_id", "?")))


def build_model(initial: dict, *, name, model_id, protocol, api_key, base_url, supports_vision, supports_thinking) -> dict:
    """编辑框里填的 → 一条自定义模型。编辑框里没有的字段（context_window 等）原样带回去。没填必填的抛 Refused。"""
    name, model_id = name.strip(), model_id.strip()
    if not name:
        raise Refused("请填「显示名」。")
    if not model_id:
        raise Refused("请填「Model ID」。")
    return {**initial, "name": name, "model_id": model_id, "protocol": protocol or "openai", "api_key": api_key.strip(), "base_url": base_url.strip(),
            "supports_vision": supports_vision, "supports_thinking": supports_thinking}


def clean_model(cm: dict) -> dict:
    return {k: v for k, v in cm.items() if v not in ("", None)}


class ModelsDraft:
    """改到一半的自定义模型，点「保存」才写。记着每条原来的样子：别处（手改、别的窗口）也动过这个列表时，只把这里加的、改的、删的做上去。"""

    def __init__(self, config: dict):
        found = config.get("custom_models")
        self.rows = [[cm, cm] for cm in (found if isinstance(found, list) else ()) if isinstance(cm, dict)]     # [原来的, 现在的]；新加的原来是 None
        self.gone = []

    def add(self, cm):
        self.rows.append([None, cm])

    def drop(self, row):
        self.rows.remove(row)
        if row[0] is not None:
            self.gone.append(row[0])

    def merge(self, data: dict) -> None:
        changed = [row for row in self.rows if row[0] is not row[1] and row[0] != row[1]]
        if not changed and not self.gone:
            return
        now = data.get("custom_models")
        now = list(now) if isinstance(now, list) else []

        def at(was):
            if was in now:
                return now.index(was)
            same = next((cm for cm in now if isinstance(cm, dict) and model_name(cm) == model_name(was)), None)
            if same is None and was in self.gone:
                return None                                  # 别处也删了
            raise Refused(f"自定义模型「{model_name(was)}」刚在别处改过，怕盖掉，这次没有保存。关掉设置再打开，照最新的改。")
        for was, cm in changed:
            if was is not None:
                now[at(was)] = clean_model(cm)
        for was in self.gone:
            i = at(was)
            if i is not None:
                del now[i]
        now += [clean_model(cm) for was, cm in changed if was is None]
        data["custom_models"] = now
