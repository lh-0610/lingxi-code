"""消息区里的文字怎么拆、怎么说：去掉表情、提示的轻重、等待和恢复说明、引用、链接的悬停提示。"""
import re
from typing import NamedTuple

# 界面不显示 emoji（用户偏好）。✓ ✗ ✕ ☰ 这类单色文字符号不算，照常保留。
# 后端文字里的状态 emoji（⚠️ ✅ ❌ …）同时也是发给模型的内容，不在源头删，只在显示时去掉。
_EMOJI = ("(?![✓✗✕☰])[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF"
          "\u23E9-\u23FA\u231A\u231B\uFE0F\u200D]")
_EMOJI_RUN = re.compile(f"(?:{_EMOJI})+ ?")
_LEADING_EMOJI = re.compile(f"(?m)^([ \\t]*)(?:{_EMOJI})+ ?")


def strip_emoji(text):
    """去掉文本里所有 emoji（连同紧跟的一个空格）。用于界面自己的短提示，如 toast。"""
    return _EMOJI_RUN.sub("", text or "")


def strip_leading_emoji(text):
    """只去掉每行行首的 emoji 状态图标。用于显示后端/工具输出：
    「⚠️ 保存失败」→「保存失败」，而行中间的内容（比如文件里本来就有的 emoji）原样显示。"""
    return _LEADING_EMOJI.sub(r"\1", text or "")


def notice_tone(text: str) -> str:
    s = (text or "").lstrip()
    if s.startswith(("❌", "⛔")):
        return "bad"
    if s.startswith(("⚠", "🔒", "⏱", "⏹")):
        return "orange"
    return "muted2"


_WAITING_LABEL = "等待响应"
# 一个 chunk 都没收到超过这么久，多半是服务商在排队（DeepSeek 高峰期会让请求排到 10 分钟）
QUEUE_HINT_AFTER_S = 30
QUEUE_HINT = "服务商可能在排队，高峰期常见。可以先停止，过会儿再继续。"


def waiting_phase(text: str) -> tuple[str, bool]:
    """streaming 发来的指示器整句 → (标签, 是不是还没收到任何东西)。

    整句形如「等待响应... (12s)」「模型思考中... (12s)」「🔧 正在生成工具调用 write_file... (3s)」，
    秒数由指示器自己走，这里只取前面的标签。只有「等待响应」才可能是服务商在排队：
    后两种说明 chunk 已经在来了，只是还没有正文。
    """
    label = strip_leading_emoji((text or "").strip())
    label = re.sub(r"(\.\.\.|…)?\s*(\(\d+s\))?$", "", label).strip() or _WAITING_LABEL
    return label, label == _WAITING_LABEL


def split_recovery_text(text: str):
    """恢复说明 → (标题, 细节行)：第一行去掉开头的表情是标题，其余是细节。"""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return "", []
    return strip_leading_emoji(lines[0]).strip(), lines[1:]


# ── 引用：拼装 / 拆开（发给模型的是 Markdown 引用）──

MAX_QUOTES = 5


def clean_quote(text: str) -> str:
    # 选中的富文本里段落之间可能是 U+2029 / U+2028
    return (text or "").replace(" ", "\n").replace(" ", "\n").strip()


class Quote(NamedTuple):
    text: str
    reply: str = ""              # 只针对这一段说的话；没有就是纯引用，和别的引用共用正文


_RULE = "---"


def with_quotes(quotes, text: str) -> str:
    """引用 + 正文 → 发给模型的文字（Markdown）。没有引用时原样返回正文。

    带回复的在前，每段引用后面跟它自己的那句话；后面隔一条 `---`，再是纯引用和正文。一段带回复的都没有时就是「引用、引用、正文」。"""
    def marked(q):
        lines = [ln.rstrip() for ln in clean_quote(q).splitlines()]
        return "\n".join(("> " + ln) if ln.strip() else ">" for ln in lines)
    quotes = [Quote(marked(q.text), q.reply.strip()) for q in quotes or () if clean_quote(q.text)]
    said = [part for q in quotes if q.reply for part in (q.text, "\\" + q.reply if q.reply.startswith((">", _RULE)) else q.reply)]      # 「> 5 才对」不是引用
    rest = [q.text for q in quotes if not q.reply] + ([text.strip()] if (text or "").strip() else [])
    return "\n\n".join(said + ([_RULE] if said and rest else []) + rest)


def split_quotes(text: str) -> tuple[list, str]:
    """把 with_quotes 拼的拆回来：([Quote…], 正文)。开头不是引用的整个是正文。

    空行分段；一段「> 」后面跟着字，再来一段「> 」，前面那些字就是它的回复。单独一段引用后面的字算正文（以前发的都是这样）。
    正文里紧跟在别的字后面的「> 」原样留着。"""
    if not (text or "").lstrip("\n").startswith(">"):
        return [], text or ""
    parts, blank, body = [], True, None                      # parts：[是不是引用, 几行字]
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if not line.strip():
            blank = True
            if parts and not parts[-1][0]:
                parts[-1][1].append("")
            continue
        quoted = line.startswith(">") and (blank or parts[-1][0])
        if line.strip() == _RULE and blank and parts and not parts[-1][0]:
            body = "\n".join(lines[i + 1:])
            break
        if not parts or parts[-1][0] != quoted or quoted and blank:
            parts.append((quoted, []))
        parts[-1][1].append((line[2:] if line.startswith("> ") else line[1:]) if quoted else line)
        blank = False
    quotes = []
    for quoted, some in parts:
        said = "\n".join(some).strip()
        if quoted:
            quotes.append(Quote(said))
        else:
            quotes[-1] = Quote(quotes[-1].text, said[1:] if said.startswith(("\\>", "\\" + _RULE)) else said)
    if body is not None:
        more, body = split_quotes(body)
        quotes += more
    elif sum(bool(q.reply) for q in quotes) == 1 and quotes[-1].reply:
        body, quotes[-1] = quotes[-1].reply, Quote(quotes[-1].text)
    quotes = [q for q in quotes if q.text]
    return (quotes, (body or "").strip()) if quotes else ([], text)


def link_tip(href: str) -> str:
    """正文链接的悬停提示文字；不是链接（移开了）返回 ""。"""
    href = href or ""
    if href.startswith(("http://", "https://")):
        from .. import config as _cfg
        from ..browser import security
        if security.is_localhost(href) or _cfg.LINK_OPEN_MODE == "panel":
            how = "点击在侧栏浏览器打开"
        else:
            how = "点击用系统浏览器打开"
        return f"{href}\n{how} · 右键更多"
    if href.startswith("lingxi-file:"):
        return "在右侧文件面板里打开"
    return ""
