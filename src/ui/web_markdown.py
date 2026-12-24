"""回复正文 Markdown → 语义化 HTML（网页版消息区用）。

和 markdown_render._md_to_html 共用同一套预处理（围栏、列表、表格、文件路径、网址），区别只在出口：
那边要迁就 Qt 富文本，样式全部写进标签、列表摊平成段落；这边保留 <ul> / <table> / <h2>，
外观交给 web/src/messages/messages.css，代码块按语言着色（和文件面板同一套 tree-sitter 高亮）。

产出的 HTML 仍然当作不可信内容：网页端按白名单重建一遍才放进页面（web/src/shared/html.tsx）。
"""
import html as _html
import re

from ..control.message_text import link_tip
from . import markdown_render as _mr
from . import syntax_highlight as _sh

# 围栏上写的语言名 → (显示名, 交给高亮器认语言的后缀)
_LANGS = {
    "python": ("Python", "py"), "py": ("Python", "py"),
    "javascript": ("JavaScript", "js"), "js": ("JavaScript", "js"), "jsx": ("JSX", "jsx"),
    "typescript": ("TypeScript", "ts"), "ts": ("TypeScript", "ts"), "tsx": ("TSX", "tsx"),
    "bash": ("Bash", "sh"), "sh": ("Shell", "sh"), "shell": ("Shell", "sh"), "zsh": ("Shell", "sh"),
    "powershell": ("PowerShell", "ps1"), "ps1": ("PowerShell", "ps1"),
    "json": ("JSON", "json"), "yaml": ("YAML", "yaml"), "yml": ("YAML", "yaml"), "toml": ("TOML", "toml"),
    "html": ("HTML", "html"), "xml": ("XML", "xml"), "css": ("CSS", "css"), "vue": ("Vue", "vue"),
    "go": ("Go", "go"), "rust": ("Rust", "rs"), "rs": ("Rust", "rs"), "java": ("Java", "java"),
    "kotlin": ("Kotlin", "kt"), "c": ("C", "c"), "cpp": ("C++", "cpp"), "c++": ("C++", "cpp"),
    "csharp": ("C#", "cs"), "cs": ("C#", "cs"), "sql": ("SQL", "sql"), "php": ("PHP", "php"),
    "ruby": ("Ruby", "rb"), "diff": ("Diff", ""), "text": ("", ""), "txt": ("", ""),
    "markdown": ("Markdown", "md"), "md": ("Markdown", "md"),
}
_LINK = re.compile(r'<a href="(https?://[^"]*)"[^>]*>(.*?)</a>', re.DOTALL)
_FILE_LINK = re.compile(r'<a href="(lingxi-file:[^"]*)"[^>]*>')


def code_html(code: str, ext: str = "") -> str:
    """代码 → 转义好的 HTML，认得语言就按类别包 <span class="tok-…">；认不出就是纯文本。"""
    lines = code.split("\n")
    spans = _sh.highlight_rows([(i + 1, "ctx", ln) for i, ln in enumerate(lines)], "x." + ext) if ext else {}
    out = []
    for i, line in enumerate(lines):
        pos, parts = 0, []
        for start, end, category in sorted(spans.get(i) or ()):
            if start < pos:
                continue
            parts.append(_html.escape(line[pos:start], quote=False))
            parts.append(f'<span class="tok-{category}">{_html.escape(line[start:end], quote=False)}</span>')
            pos = end
        parts.append(_html.escape(line[pos:], quote=False))
        out.append("".join(parts))
    return "\n".join(out)


def _code_block(lang: str, code: str, highlight: bool) -> str:
    name, ext = _LANGS.get(lang.lower().lstrip("."), (lang, ""))
    body = code_html(code, ext if highlight else "")
    return f'<pre data-lang="{_html.escape(name, quote=True)}"><code>{body}</code></pre>'


def _web_link(m) -> str:
    from ..browser import security
    href, inner = m.group(1), m.group(2)
    raw = _html.unescape(href)
    text = _html.unescape(re.sub(r"<[^>]+>", "", inner)).strip()
    bare = raw.split("://", 1)[-1]
    if text in (raw, raw.rstrip("/"), bare, bare.rstrip("/")) and "<code" not in inner:
        inner = _html.escape(_mr.short_url(href))
    kind = "local" if security.is_localhost(raw) else "web"
    return f'<a class="{kind}" href="{href}" title="{_html.escape(link_tip(raw), quote=True)}">{inner}</a>'


def to_html(md_text: str, *, highlight: bool = True) -> str:
    blocks, langs = [], {}
    text = _mr._stash_fences(_mr._CTRL.sub("", md_text or ""), blocks, langs)
    text = _mr._stash_costly(text, blocks)
    text = _mr._blank_line_before_lists(text)
    text = _mr._blank_line_before_tables(text)
    text = _mr._protect_literal_asterisks(text)
    text = _mr._linkify_file_paths(text, _mr._link_root())
    text = _mr._linkify_localhost(text)
    html = _mr._autolink_bare_urls(_mr._markdown(text))
    html = _LINK.sub(_web_link, html)
    html = _FILE_LINK.sub(r'<a class="file" href="\1" title="在右侧文件面板里打开">', html)
    for i, (lang, code) in langs.items():
        blocks[i] = _code_block(lang, code, highlight)
    return _mr._BLOCK_MARK.sub(lambda m: blocks[int(m.group(1))], html)


# ── 流式：哪一段已经写定了 ──────────────────────────────────────

_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
_CONTINUES = re.compile(r"\s|[-+*]\s|\d{1,3}[.)]\s|\|")     # 缩进 / 列表项 / 表格行：可能接着上面那块


def stable_cut(text: str, start: int = 0) -> int:
    """text[start:] 里最后一个「前面的不会再变」的位置：代码块外的空行之后、并且后面已经起了新的一块。

    流式时这个位置之前的只渲染一次、以后不动，每次只重渲染它后面那一小截。"""
    cut, pos, fence, blank = start, start, "", False
    for line in text[start:].split("\n"):
        m = _FENCE.match(line)
        if fence:
            if m and m.group(1).startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
        elif not line.strip():
            blank = True
        else:
            if blank and pos > start and not _CONTINUES.match(line):
                cut = pos
            blank = False
            if m:
                fence = m.group(1)
        pos += len(line) + 1
    return cut
