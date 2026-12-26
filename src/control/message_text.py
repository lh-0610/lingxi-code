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
    label = re.sub(r"(\.\.\.|…)?(?<!\s)\s*(\(\d+s\))?$", "", label).strip() or _WAITING_LABEL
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


_FOR_IT = "针对这段："             # 引用下面这样开头的一行，是只说这一段的


def with_quotes(quotes, text: str) -> str:
    """引用 + 正文 → 发给模型的文字（Markdown）。没有引用时原样返回正文。

    带回复的，紧跟在自己那段引用下面写一行「针对这段： …」：不写明的话，模型分不清后面那句是说这一段、还是说全部；
    拆回来（split_quotes）也只认这个记号，用户自己在正文里写的引用、分隔线不会被认错。"""
    blocks = []
    for q in quotes or ():
        lines = [ln.rstrip() for ln in clean_quote(q.text).splitlines()]
        if not lines:
            continue
        blocks.append("\n".join(("> " + ln) if ln.strip() else ">" for ln in lines))
        if q.reply.strip():
            blocks.append(f"{_FOR_IT} {' '.join(q.reply.split(chr(10)))}")       # 空一格：@文件 前面得是空白才认
    text = (text or "").strip()
    return "\n\n".join(blocks + ([text] if text else []))


def split_quotes(text: str) -> tuple[list, str]:
    """把 with_quotes 拼的拆回来：([Quote…], 正文)。只认开头连着的引用（空行分段）和紧跟着的「针对这段：」；
    后面的全是正文，里面的「> 」是用户自己写的 Markdown，原样留着。"""
    lines = (text or "").split("\n")
    quotes, cur, i = [], None, 0

    def end():
        nonlocal cur
        if cur is not None and (said := "\n".join(cur).strip()):
            quotes.append(Quote(said))
        cur = None
    while i < len(lines):
        line = lines[i]
        if line.startswith(">"):
            cur = [*(cur or []), line[2:] if line.startswith("> ") else line[1:]]
        elif not line.strip():
            end()                        # 开头的空行、段与段 / 引用与正文之间的空行都跳过
        elif line.startswith(_FOR_IT):
            end()
            if not quotes or quotes[-1].reply:           # 前面没有引用、那段已经有回复了：是正文
                break
            quotes[-1] = Quote(quotes[-1].text, line[len(_FOR_IT):].strip())
        else:
            break
        i += 1
    end()
    return (quotes, "\n".join(lines[i:]).strip()) if quotes else ([], text or "")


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
