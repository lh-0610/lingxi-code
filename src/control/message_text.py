"""消息区里的文字怎么拆、怎么说：去掉表情、提示的轻重、等待和恢复说明、引用、链接的悬停提示。两版界面共用，不碰 Qt。"""
import re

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


# ── 引用：拼装 / 拆开（发给模型的是 Markdown 引用，见 ui/quotes.py）──

MAX_QUOTES = 5


def clean_quote(text: str) -> str:
    # QLabel 选中的富文本里段落之间是 U+2029 / U+2028
    return (text or "").replace(" ", "\n").replace(" ", "\n").strip()


def with_quotes(quotes, text: str) -> str:
    """引用 + 正文 → 发给模型的文字（Markdown 引用）。没有引用时原样返回正文。"""
    blocks = []
    for q in quotes or ():
        lines = [ln.rstrip() for ln in clean_quote(q).splitlines()]
        if lines:
            blocks.append("\n".join(("> " + ln) if ln.strip() else ">" for ln in lines))
    text = (text or "").strip()
    if not blocks:
        return text
    head = "\n\n".join(blocks)
    return head + "\n\n" + text if text else head


def split_leading_quotes(text: str):
    """开头连续的「> 」行拆成引用（空行分段），返回 (引用列表, 剩下的正文)。

    只认开头：正文中间的「> 」是用户自己写的 Markdown，照原样留在正文里。"""
    lines = (text or "").split("\n")
    quotes, cur, i = [], None, 0
    while i < len(lines):
        line = lines[i]
        if line.startswith(">"):
            body = line[1:]
            if body.startswith(" "):
                body = body[1:]
            if cur is None:
                cur = []
            cur.append(body)
        elif not line.strip():
            # 空行：结束当前这段引用；开头的空行、段与段 / 引用与正文之间的空行都跳过
            if cur is not None:
                quotes.append(cur)
                cur = None
        else:
            break
        i += 1
    if cur is not None:
        quotes.append(cur)
    out = ["\n".join(q).strip() for q in quotes]
    out = [q for q in out if q]
    if not out:
        return [], text or ""
    return out, "\n".join(lines[i:]).strip()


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
