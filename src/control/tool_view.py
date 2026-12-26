"""消息区里的一次工具调用：叫什么、算哪一类、成没成、一行里写什么。"""
import json
import re

from .message_text import strip_leading_emoji

CLOCK_AFTER_S = 2        # 跑了这么久还没结束才出「运行中 N 秒」：快的工具不闪一下

# 改文件的工具单独一行、不进组：改了什么要一眼看得到
EDIT_TOOLS = ("写入文件", "追加文件", "精确编辑", "批量补丁", "删除文件", "移动/重命名",
               "复制文件", "新建目录")
# 停下来问用户的：单独一行。问了什么、用户选了什么，收起过程以后也要看得到（web/src/messages/state.ts 的 collapse）
ASK_TOOLS = ("问你", "方案")
COMMAND_TOOLS = ("执行命令",)      # 输出逐行推来、最后一行是退出码的
# 生成 / 修改办公文档：做成了行尾给「打开」「在文件夹中显示」。也单独一行，收进折叠的组里就看不到了
DOC_TOOLS = ("生成表格", "修改表格", "生成文档", "修改文档")
DOC_DONE_RE = re.compile(r"^已(?:生成|修改) (?:Word|PPT|PDF|Excel)：(.+\.(?:docx|pptx|pdf|xlsx|xlsm))$", re.I)
VERBS = {
    "执行命令": "运行", "读取文件": "读取", "读取多个文件": "读取", "读取图片": "读取", "查询表格": "查询",
    "列出目录": "列出", "单文件搜索": "搜索", "跨文件搜索": "搜索", "精确编辑": "编辑",
    "写入文件": "写入", "追加文件": "追加", "批量补丁": "补丁", "删除文件": "删除",
    "移动/重命名": "移动", "复制文件": "复制", "网络搜索": "搜索网页",
    # 不叫「打开网页」：fetch_url 是直接抓网页正文、不经过侧栏浏览器，叫「打开」看着像
    # 浏览器该打开了却没开（用户实测）
    "抓取网页": "抓取网页",
}
_KIND_OF = (
    ("read", ("读取文件", "读取多个文件", "读取图片", "查询表格")),
    ("list", ("列出目录",)),
    ("search", ("单文件搜索", "跨文件搜索", "跳转定义", "查找引用", "查找测试", "关联文件",
                "探索代码", "知识库检索", "代码地图")),
    ("cmd", ("执行命令", "跑测试", "代码检查", "批量查看（程序）")),
    ("web", ("网络搜索", "抓取网页")),
)


def kind_of(name: str) -> str:
    if name in EDIT_TOOLS:
        return "edit"
    if name in ASK_TOOLS:
        return "ask"
    if "浏览器" in name:
        return "browser"
    for kind, names in _KIND_OF:
        if name in names:
            return kind
    return "other"


_SCRIPT_LANGS = {
    "python": "python", "python3": "python", "py": "python", "pythonw": "python",
    "node": "javascript", "nodejs": "javascript",
}


def script_language(command: str) -> str:
    """交了脚本的命令按解释器认语言（python / python3 / py → python，node → javascript），
    认不出返回空串（不着色）。路径和 .exe 后缀去掉再认：C:\\Python314\\python.exe -。"""
    first = (command or "").strip().split()
    if not first:
        return ""
    exe = re.split(r"[\\/]", first[0].strip('"'))[-1].lower()
    exe = exe[:-4] if exe.endswith(".exe") else exe
    exe = re.sub(r"(?<!\d)(?<!\d\.)\d+(\.\d+)*$", "", exe) if exe.startswith("python") else exe
    return _SCRIPT_LANGS.get(exe, "")


def verb_of(name: str) -> str:
    return VERBS.get(name, name)


_EXIT_RE = re.compile(r"^[✓\s]*退出码[:：]?\s*(-?\d+)")
_FAIL_RE = re.compile(r"^(\S{0,8}?失败)[:：]")


def outcome_of(text: str):
    """从工具输出判断这次调用是不是失败了：(tone, 标签)；看不出来返回 ("", "")。

    宁可不标也不错标：只认确定的信号——非零退出码、❌ / ⛔ 开头、「失败：」「读取失败:」这类
    开头，以及用户中断。输出里出现 error / 失败字样不算（测试名、正常日志里常有）。"""
    for line in (text or "").splitlines():
        m = _EXIT_RE.match(line)
        if m:
            code = int(m.group(1))
            return ("bad", f"退出码 {code}") if code else ("ok", "")
    first = next((ln.strip() for ln in (text or "").splitlines() if ln.strip()), "")
    if not first:
        return "", ""
    if first.startswith(("❌", "⛔")):
        return "bad", "失败"
    if first.startswith("⏹") or first.startswith(("用户中断", "已停止")):
        return "warn", "已停止"
    m = _FAIL_RE.match(strip_leading_emoji(first))
    if m:
        return "bad", m.group(1)
    return "", ""


HOOK_HEADS = {
    "after_edit": "钩子", "before_command": "钩子", "before_finish": "完成前检查",
    "before_send": "发消息前的钩子", "after_turn": "一轮结束后的钩子",
    "PreToolUse": "调用工具前的钩子", "PostToolUse": "调用工具后的钩子",
    "UserPromptSubmit": "提交消息时的钩子", "SessionStart": "会话开始时的钩子",
    "SessionEnd": "会话结束时的钩子", "PreCompact": "压缩上下文前的钩子",
    "SubagentStart": "子 Agent 开始时的钩子", "SubagentStop": "子 Agent 结束前的钩子",
    "Stop": "回答结束前的钩子",
}
# 挂在工具行下面的钩子（调用前后跑的）；其中拦下了这次调用的，工具行也标「被钩子拦下」
HOOK_ON_TOOL = ("after_edit", "before_command", "PreToolUse", "PostToolUse")
HOOK_BLOCKS_TOOL = ("before_command", "PreToolUse")


def hook_row_view(text: str):
    """hook_row 那条消息（JSON）→ 一行的数据；坏的返回 None。"""
    try:
        from ..hooks import clean_views
        rows = clean_views([json.loads(text)])
    except Exception:
        return None
    return rows[0] if rows else None


def one_line(detail: str) -> str:
    """工具参数压成一行摘要：路径 / 命令原样；多行 JSON 依次取各字段的值（多行的值只取第一行）。"""
    s = (detail or "").strip()
    if not s:
        return ""
    if not s.startswith("{"):
        return s.splitlines()[0]
    values = []
    for line in s.splitlines()[1:]:
        m = re.match(r'\s*"[^"]*"\s*:\s*(.*)', line)
        if not m:
            continue        # 多行字符串值的后续行 / 结构括号
        value = m.group(1).strip().rstrip(",").strip('"')
        if value and value not in ("{", "[", "true", "false", "null"):
            values.append(value)
    return "  ".join(values)


def parse_tag(text):
    """从 tool_tag 文本里拆出工具名和（同一行带来的）参数摘要：去掉开头的 emoji 图标。

    普通工具的参数随后由 tool_detail 送来；Claude Code 模式把参数和名字放在同一行，
    中间隔两个空格。"""
    s = (text or "").strip()
    s = re.sub(r'^[\U0001F000-\U0001FAFF☀-➿️←-⇿\s]+', '', s)
    name, _, detail = s.partition("  ")
    return name.strip(), detail.strip()


class Outcome:
    """逐行推来的命令输出算成还是没成。混进画工具的类里用：要有 is_running()、_chunks、_held、tone、status_text。"""

    def _command_outcome(self, raw: str):
        """命令的输出是逐行推来的，成败以最后那行退出码为准。

        输出里有一行以 ❌ /「登录失败:」开头不算失败——那是命令自己打印的（复审 V5：退出码 0 的命令
        被标成红色「失败」，重开会话又不标）。只有一段、又没有退出码的才看开头：命令被拒绝、
        被钩子拦下、没跑起来时就是这样。"""
        first = raw.strip()
        last = first.splitlines()[-1].strip()
        if last.startswith("✓ 退出码") or (not self._chunks and first.startswith("退出码")):
            tone, label = outcome_of(last if last.startswith("✓ 退出码") else first.splitlines()[0])
        elif first.startswith("⏹"):
            tone, label = outcome_of(first)
        elif not self._chunks:
            tone, label = outcome_of(first)
            if self.is_running():
                self._held = (tone, label) if tone else None
                return
        elif self._held is None and self._chunks == 1 and self.tone:
            tone, label = "ok", ""           # 第一段是命令自己的输出，后面还有：撤掉刚才的判断
        else:
            self._held = None
            return
        self._held = None
        if tone:
            self.tone, self.status_text = ("" if tone == "ok" else tone), label
