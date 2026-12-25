"""把一个会话导出成 Markdown 或网页，给别人看、存档。

导出的是**界面上看得到的**：用户的话（剥掉程序追加给模型的提示）、回复、做了哪些事（工具名、对什么做的、结果收短）；
程序注入的内部消息、模型的思考不导出。设置里存的密钥打码。
网页是给别人用浏览器打开的：回复里的 HTML 按白名单重建，不带脚本，页面本身也不许加载任何外面的东西。
"""
from __future__ import annotations

import datetime as _dt
import html as _html
import os
import re
from html.parser import HTMLParser

RESULT_CHARS = 2000
_KEEP = {"p", "br", "hr", "ul", "ol", "li", "table", "thead", "tbody", "tr", "th", "td", "pre", "code", "span", "strong", "em", "del", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "a"}
_ALONE = {"br", "hr"}
_CSS = """body{max-width:860px;margin:32px auto;padding:0 20px;font:15px/1.7 "Segoe UI","Microsoft YaHei UI",sans-serif;color:#1f2328;background:#fff}
h1{font-size:22px}h2{font-size:18px}h3,h4,h5,h6{font-size:15px}.when{color:#6e7781;font-size:13px}.me{background:#f0f4fa;border-radius:10px;padding:10px 14px;margin:24px 0 12px;white-space:pre-wrap}.who{color:#6e7781;font-size:13px;margin:16px 0 4px}
pre{background:#f6f8fa;border-radius:8px;padding:12px;overflow:auto;font:13px/1.5 Consolas,monospace}code{font-family:Consolas,monospace;font-size:.92em}table{border-collapse:collapse;margin:8px 0}th,td{border:1px solid #d0d7de;padding:4px 10px}
details{margin:6px 0;color:#57606a;font-size:13px}details pre{white-space:pre-wrap;color:#57606a}img{max-width:100%;border-radius:8px}blockquote{margin:8px 0;padding-left:12px;border-left:3px solid #d0d7de;color:#57606a}
@media(prefers-color-scheme:dark){body{background:#16181c;color:#d8dade}.me{background:#22262d}pre{background:#1f2227}th,td,blockquote{border-color:#3a3f47}details,details pre,.when,.who,blockquote{color:#9aa0a8}a{color:#7ab0ff}}"""


def entries(messages) -> list:
    """[(种类, …)]：("me", 字, [图片 data 网址]) / ("reply", 谁, 字) / ("tool", 名字, 对什么, 结果) / ("note", 字)。"""
    from langchain_core.messages import HumanMessage, ToolMessage

    from .content_blocks import block_text
    from .control.input_text import strip_injected_hints
    from .control.replay import is_hidden_bridge_message, recovery_note_text
    from .streaming import describe_tool_call
    from .tool_images import content_without_images
    results = {m.tool_call_id: content_without_images(m.content or "", "") for m in messages if isinstance(m, ToolMessage)}
    out, named = [], False
    for m in messages:
        if is_hidden_bridge_message(m):
            continue
        if (note := recovery_note_text(m)) is not None:
            out.append(("note", note))
            named = False
        elif isinstance(m, HumanMessage):
            parts = m.content if isinstance(m.content, list) else [{"type": "text", "text": str(m.content or "")}]
            text = "\n".join(strip_injected_hints(p.get("text", "")) for p in parts if isinstance(p, dict) and p.get("type") == "text").strip()
            out.append(("me", text, [url for p in parts if isinstance(p, dict) and (url := _picture(p))]))
            named = False
        elif type(m).__name__ == "AIMessage":
            text = m.content if isinstance(m.content, str) else "\n".join(t for b in m.content or [] if (t := block_text(b)))
            calls = [c for c in getattr(m, "tool_calls", None) or [] if isinstance(c, dict)]
            if text and text.strip():
                out.append(("reply", "" if named else (m.additional_kwargs or {}).get("lingxi_model") or "灵犀", text.strip()))
                named = True
            for c in calls:
                name, detail = describe_tool_call(c.get("name") or "?", c.get("args") if isinstance(c.get("args"), dict) else {})
                out.append(("tool", name, str(detail or "").strip(), str(results.get(c.get("id")) or "")))
    return out


def _picture(part) -> str:
    if part.get("type") == "image_url":
        url = str((part.get("image_url") or {}).get("url") or "")
        return url if re.match(r"data:image/(?:png|jpe?g|gif|webp);base64,[A-Za-z0-9+/=]+$", url) else ""
    source = part.get("source") or {}
    if part.get("type") == "image" and source.get("type") == "base64" and re.fullmatch(r"image/(?:png|jpe?g|gif|webp)", str(source.get("media_type"))) and re.fullmatch(r"[A-Za-z0-9+/=]+", str(source.get("data"))):
        return f"data:{source['media_type']};base64,{source['data']}"
    return ""


def _hide(items) -> list:
    """设置里存的密钥打码。要在排版之前做：转成网页以后 & < 变了样，对不上原文；截短以后只剩半截，也对不上。"""
    from .secret_mask import mask
    return [(kind, *(mask(x) if isinstance(x, str) else x for x in rest)) for kind, *rest in items]


def _short(text) -> str:
    return text if len(text) <= RESULT_CHARS else text[:RESULT_CHARS] + f"\n……（一共 {len(text)} 字，只导出前 {RESULT_CHARS}）"


def _fence(text) -> str:
    """包进代码块：里面本来就有 ``` 的，用更长的围栏。"""
    longest = max((len(m) for m in re.findall(r"`{3,}", text)), default=2)
    mark = "`" * (longest + 1)
    return f"{mark}\n{text}\n{mark}"


def to_markdown(title, when, items) -> str:
    out = [f"# {title}", f"*{when} · 由灵犀 Code 导出*"]
    for kind, *rest in items:
        if kind == "me":
            text, pictures = rest
            out.append("## 我\n\n" + text + (f"\n\n（附了 {len(pictures)} 张图）" if pictures else ""))
        elif kind == "reply":
            who, text = rest
            out.append((f"## {who}\n\n" if who else "") + text)
        elif kind == "tool":
            name, detail, result = rest
            line = _html.escape(f"{name}  {detail}".strip()[:300]).replace("\n", " ")
            out.append(f"<details><summary>{line}</summary>\n\n{_fence(_short(result))}\n\n</details>" if result else f"> {line}")
        else:
            out.append("> " + rest[0].replace("\n", "\n> "))
    return "\n\n".join(out) + "\n"


class _Clean(HTMLParser):
    """只留白名单里的标签，属性只留网址和语言名；别的标签去掉、字留着。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.open, self.mute = [], [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.mute += 1
        if tag not in _KEEP or self.mute:
            return
        extra = ""
        href = dict(attrs).get("href") or ""
        if tag == "a":
            if not re.match(r"https?://", href):
                return                                   # 打开本机文件的链接别人用不上，只留字
            extra = f' href="{_html.escape(href)}" rel="noopener noreferrer"'
        self.out.append(f"<{tag}{extra}>")
        if tag not in _ALONE:
            self.open.append(tag)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.mute = max(self.mute - 1, 0)
        elif tag in self.open:
            while (last := self.open.pop()) != tag:
                self.out.append(f"</{last}>")
            self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.mute:
            self.out.append(_html.escape(data, quote=False))


def _rebuild(html) -> str:
    c = _Clean()
    c.feed(html)
    c.close()
    return "".join(c.out) + "".join(f"</{t}>" for t in reversed(c.open))


def to_html(title, when, items) -> str:
    from .control.message_text import split_quotes
    from .ui.web_markdown import to_html as render
    e, out = _html.escape, []
    for kind, *rest in items:
        if kind == "me":
            text, pictures = rest
            quotes, text = split_quotes(text)
            said = "".join(f"<blockquote>{e(q.text)}</blockquote>" + (f"<div>{e(q.reply)}</div>" if q.reply else "") for q in quotes)
            out.append(f'<div class="me">{said}{e(text)}' + "".join(f'<br><img src="{p}" alt="图片">' for p in pictures) + "</div>")
        elif kind == "reply":
            who, text = rest
            out.append((f'<div class="who">{e(who)}</div>' if who else "") + _rebuild(render(text, highlight=False)))
        elif kind == "tool":
            name, detail, result = rest
            line = e(f"{name}  {detail}".strip()[:300])
            out.append(f"<details><summary>{line}</summary><pre>{e(_short(result))}</pre></details>" if result else f"<details><summary>{line}</summary></details>")
        else:
            out.append(f"<blockquote>{e(rest[0])}</blockquote>")
    return (f'<!DOCTYPE html>\n<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f"<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; img-src data:; style-src 'unsafe-inline'\">"
            f"<title>{e(title)}</title><style>{_CSS}</style></head><body><h1>{e(title)}</h1><p class=\"when\">{e(when)} · 由灵犀 Code 导出</p>\n" + "\n".join(out) + "\n</body></html>\n")


def export(saved: str, path: str) -> int:
    """saved：会话文件。写到 path（.html 是网页，别的是 Markdown）。返回导出了几条。"""
    from . import memory
    from .secret_mask import mask
    data = memory.read_session_file(saved)
    items = _hide(entries([memory._dict_to_msg(d) for d in data.get("messages") or []]))
    title = mask(str(data.get("title") or "").strip()) or "会话"
    when = str(data.get("updated") or _dt.datetime.now().isoformat())[:16].replace("T", " ")
    make = to_html if path.lower().endswith((".html", ".htm")) else to_markdown
    text = make(title, when, items)
    draft = path + ".tmp"
    with open(draft, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(draft, path)
    return len(items)


def file_name(title: str) -> str:
    return re.sub(r'[\\/:*?"<>|\x00-\x1f\s]+', " ", title or "").strip(" .")[:60] or "会话"
