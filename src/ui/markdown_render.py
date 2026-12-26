"""Markdown 的预处理（围栏、列表、表格、文件路径、网址），和窗口里管回复渲染的那几个方法。

- `render_final_markdown`：agent 线程入口（通过 Signal 走界面线程）
- `_render_markdown`：界面线程这边，把流式纯文本换成排好版的
- `_md_to_html`：核心转换，出口在 web_markdown.to_html（只出语义化 HTML，颜色、字体归网页的 CSS）
- `_remove_thinking` / `_update_thinking`：思考指示器原地替换

依赖窗口提供：self.bridge / self.chat_area / self._msg_buffers
"""
import bisect
import os
import re
from contextlib import contextmanager


_BOLD = re.compile(r"\*\*([^*]+)\*\*")
_BOLD_OPEN = "\x01B\x02"     # 控制字符做占位，不会和正常文本冲突
_BOLD_CLOSE = "\x01E\x02"

# ── 代码块 / 行内代码的切分（预处理只动代码以外的文字）──────────────
# 规则照抄最后真正渲染的 Python-Markdown：围栏代码块（fenced_code）开头那行在行首、
# 可跟语言名或 {属性}，结尾是**一模一样**的围栏单独成行，没有结尾的不算代码块；行内代码
# （BACKTICK_RE）是一串反引号配同样长的一串，不跨行。以前用非贪婪的 ```.*?``` 从任意位置
# 配对，代码里出现 ```（字符串里、四反引号包三反引号的示例、行内代码 `` ``` ``）就切错位：
# 后半段代码被当成正文——单个 * 被转义成 \*、路径被改写成链接原文、被插空行
_FENCE_OPEN_LINE = re.compile(
    r"(`{3,}|~{3,})[ ]*(?:\{[^\n]*\}|\.?[\w#.+-]*[ ]*(?:hl_lines=(\"|').*?\2[ ]*)?)")
_TICKS = re.compile(r"`+")


def _inline_code_spans(text: str) -> list:
    r"""[(开头, 结尾)]，每一对是一段行内代码：一串反引号，配同一行后面头一串**一样长**的（那一串两边不再挨着反引号），中间至少一个字。
    开头那串可以只用它前面的几个（先试整串，再一个一个少下去，多出来的算内容）；前面紧挨着反斜杠的，从第二个反引号算起。

    和 Python-Markdown 的 BACKTICK_RE 一个结果。以前就是那条正则 `(?<!\\)(`+)(.+?)(?<!`)\1(?!`)`，碰上一长串反引号按长度的三次方
    回溯（一行 1200 个要 5 秒，一次渲染跑三遍，re 跑的时候整个程序都停着）。现在先把每串反引号找出来再配，是线性的。"""
    runs = [(m.start(), m.end() - m.start()) for m in _TICKS.finditer(text)]
    if len(runs) < 2:
        return []
    lines, where, line, nl = [], {}, 0, text.find("\n")
    for i, (start, n) in enumerate(runs):
        while nl != -1 and nl < start:
            line, nl = line + 1, text.find("\n", nl + 1)
        lines.append(line)
        where.setdefault((line, n), []).append(i)          # 这一行里这么长的串都是第几个
    spans, pos = [], 0
    for i, (start, n) in enumerate(runs):
        if start < pos:
            continue                                       # 已经在上一段里了
        if start and text[start - 1] == "\\":
            start, n = start + 1, n - 1
        for size in range(n, 0, -1):
            same = where.get((lines[i], size), ())
            at = bisect.bisect_right(same, i)
            if at < len(same):
                pos = runs[same[at]][0] + size
                spans.append((start, pos))
                break
    return spans


def _split_fences(text: str) -> list:
    """[正文, 代码块, 正文, 代码块, …, 正文]：奇数下标是整个围栏代码块（含开头结尾两行，
    不含结尾那行的换行），拼回去和原文一模一样。"""
    lines = text.split("\n")
    offs, pos = [], 0
    for ln in lines:
        offs.append(pos)
        pos += len(ln) + 1
    parts, last, i = [], 0, 0
    while i < len(lines):
        m = _FENCE_OPEN_LINE.fullmatch(lines[i].rstrip("\r"))
        if m:
            fence = m.group(1)
            j = next((k for k in range(i + 1, len(lines))
                      if lines[k].rstrip("\r").rstrip(" ") == fence), None)
            if j is not None:
                start, end = offs[i], offs[j] + len(lines[j])
                parts += [text[last:start], text[start:end]]
                last, i = end, j + 1
                continue
        i += 1
    parts.append(text[last:])
    return parts


def _split_code(text: str) -> list:
    """同 _split_fences，奇数下标再加上行内代码（`x` / `` a`b ``）。"""
    out = [""]
    for i, chunk in enumerate(_split_fences(text)):
        if i % 2:
            out += [chunk, ""]
            continue
        pos = 0
        for start, end in _inline_code_spans(chunk):
            out[-1] += chunk[pos:start]
            out += [chunk[start:end], ""]
            pos = end
        out[-1] += chunk[pos:]
    return out


def _code_inner(span: str) -> str:
    """行内代码去掉两边的反引号（`` `x` `` 这种两边各一个空格也去掉）。"""
    return span.strip("`").strip()
_CODE_MARK = re.compile(r"\x01C(\d+)\x02")    # 行内代码的占位：\x01C<序号>\x02
# 列表项：- / + / 1. / 1)（* 开头的不算：单个 * 在正文里一律是字面量，见 _protect_literal_asterisks）
_LIST_ITEM = re.compile(r"^ {0,3}(?:[-+]|\d{1,3}[.)])\s+\S")

# ── 行内代码里的项目文件路径 → 可点链接 ──────────────────────────
# 自定义 scheme：正文里点了它由消息区转给窗口，在右边文件面板里打开。
_FILE_LINK_PREFIX = "lingxi-file:"
# `src/ui/task_panel.py` / `src/ui/task_panel.py:835` / `src/ui/task_panel.py:835-860`（只取起始行）
_FILE_LINK_TEXT = re.compile(r"^(?P<path>.+?)(?::(?P<line>\d+)(?:-\d+)?)?$")
_DRIVE = re.compile(r"^[A-Za-z]:")
# 路径的每一段：文字（含中文）、点、横线；空格 / 引号 / 通配符之类都不当路径
_PATH_PART = re.compile(r"[\w.\-]+")
_LINK_TAIL = re.compile(r"^(?P<path>.+?):(?P<line>\d+)$")

# ── 正文里的 localhost 地址 → 可点链接（复审 12：行内代码 + 裸文本）──────
# 点了由窗口的 _on_file_link_clicked 在浏览器面板打开（§7.4）。路径字符限 ASCII，
# 避免把紧跟的中文标点/文字吞进 URL。
_LOCALHOST_URL = re.compile(
    r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?(?:/[A-Za-z0-9_./\-?=&%#]*)?",
    re.IGNORECASE)
# 已经写成链接的 [文字](地址)，第 1 组。后一半只为了快：配不成链接的「[ … ]」和后面再没有 ] 或 ) 的那一截整段跳过去、原样留着
# （里面那些 [ 本来也配不上）。不这样的话一长串 [ 每个都要往后找一遍 ]，按长度的平方变慢
_MD_LINK = re.compile(r"(\[[^\]]*\]\([^)]*\))|\[[^\]]*(?:\]|\Z)(?:\([^)]*\Z)?")


# 行内代码里整段是一个网址时也变成链接（2026-12-03：模型把 `xpert.bytedance.com` 写成行内代码，
# 等宽显示、点不了，只能手动复制）。没写协议的域名只认这些后缀，点开补 https://。刻意不收的：
# .info（logger.info）、.app / .dev / .me / .top / .site / .xyz（常见的属性名、方法名）、
# .cc / .so（C++ 源文件、动态库）；.md / .py / .json 这类文件后缀本来就不在里面
_CODE_DOMAIN = re.compile(
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"(?:com|cn|net|org|io|ai|edu|gov|co|uk|jp|de|hk|tw|us)"
    r"(?::\d{1,5})?(?:/[A-Za-z0-9\-._~/?#@!$&'*+,;=%]*)?",
    re.IGNORECASE)


def _code_span_url(text: str) -> str:
    """行内代码里的文字整段就是一个网址时返回链接地址，否则空串。
    括号、空白进不了 Markdown 链接地址，带这些的不处理。"""
    text = (text or "").strip()
    if not text or any(ch in text for ch in "()<> \t"):
        return ""
    if _LOCALHOST_URL.fullmatch(text):
        return text
    if _BARE_URL.fullmatch(text):
        url, tail = _trim_url(text)
        return url if not tail and len(url) > len("https://") else ""
    if _CODE_DOMAIN.fullmatch(text):
        return "https://" + text
    return ""


def _inside_link(parts: list, i: int) -> bool:
    """第 i 段行内代码本来就在链接文字里（[`x.com`](https://x.com/zh)）：不再包一层，不然方括号和网址会原样露出来。"""
    return bool(re.search(r"\[[^\[\]]*$", parts[i - 1]) and re.match(r"[^\[\]]*\]\(", parts[i + 1]))


def _linkify_localhost(md_text: str) -> str:
    """把行内代码里整段是网址的（localhost、公网完整网址、带常见后缀的域名）、以及裸文本里的
    localhost URL 换成 markdown 链接。名字沿用最早只认 localhost 时的叫法。

    代码块、已经在链接文字里的行内代码不动。链接文字保留原样（行内代码仍带反引号）。
    """
    if not md_text:
        return md_text
    parts = _split_code(md_text)
    for i in range(len(parts)):
        seg = parts[i]
        if i % 2 == 1:
            if seg.startswith(("```", "~~~")) or _inside_link(parts, i):
                continue
            href = _code_span_url(_code_inner(seg))
            if href:
                parts[i] = f"[{seg}]({href})"
        else:
            stash = []

            def _st(m):
                if not m.group(1):
                    return m.group(0)
                stash.append(m.group(0))
                return f"\x01L{len(stash) - 1}\x02"

            seg = _MD_LINK.sub(_st, seg)
            seg = _LOCALHOST_URL.sub(lambda m: f"[{m.group(0)}]({m.group(0)})", seg)
            seg = re.sub(r"\x01L(\d+)\x02", lambda m: stash[int(m.group(1))], seg)
            parts[i] = seg
    return "".join(parts)


# ── 网页链接（设计稿「消息区：回复里的链接」）────────────────────
# 正文里光秃秃的网址：中文、空格、尖括号都不算网址的一部分（中文标点紧跟在后面很常见）
_BARE_URL = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+")
_URL_TRAIL = ".,;:!?'\"]"
_NO_LINK_TAGS = ("a", "code", "pre")
_SHORT_URL_MAX = 36


def _trim_url(url: str):
    """网址末尾粘着的标点不算网址（「见 https://x.com/a。」、括号里的网址）。返回 (网址, 剩下的)。"""
    tail = ""
    while url:
        ent = re.search(r"&(?:[a-z]+|#\d+);$", url)
        if ent:
            # 文本节点里的 & < > 是转义过的：末尾的整个实体（如 &gt;）不算网址
            if ent.group(0) in ("&amp;", "&lt;", "&gt;", "&quot;", "&#x27;", "&#39;"):
                tail = ent.group(0) + tail
                url = url[:ent.start()]
                continue
            break
        ch = url[-1]
        if ch in _URL_TRAIL or ch == ";" or (ch == ")" and url.count("(") < url.count(")")):
            tail = ch + tail
            url = url[:-1]
            continue
        break
    return url, tail


def _autolink_bare_urls(html: str) -> str:
    """把 HTML 文本节点里的 http(s) 网址包成 <a>；已经在链接、行内代码、代码块里的不动。"""
    if "http" not in html:
        return html
    depth = dict.fromkeys(_NO_LINK_TAGS, 0)
    out = []
    for part in re.split(r"(<[^<>]+>)", html):          # 标签里不会再有 <（正文和属性里的都转义过）；写成 [^>]+ 的话一长串 < 是平方
        if part.startswith("<"):
            m = re.match(r"<(/?)([a-zA-Z]+)", part)
            if m and m.group(2).lower() in depth:
                tag = m.group(2).lower()
                depth[tag] = max(0, depth[tag] + (-1 if m.group(1) else 1))
            out.append(part)
            continue
        if any(depth.values()) or "http" not in part:
            out.append(part)
            continue

        def wrap(m):
            url, tail = _trim_url(m.group(0))
            if len(url) <= len("https://"):
                return m.group(0)
            return f'<a href="{url}">{url}</a>{tail}'
        out.append(_BARE_URL.sub(wrap, part))
    return "".join(out)


def short_url(url: str, limit: int = _SHORT_URL_MAX) -> str:
    """网址的简短显示：去掉协议和 www.，太长截成「域名/路径前段…」。"""
    import html as _html
    from urllib.parse import urlsplit
    raw = _html.unescape(url)
    try:
        p = urlsplit(raw)
    except ValueError:
        return raw
    host = p.netloc[4:] if p.netloc.startswith("www.") else p.netloc
    rest = p.path.rstrip("/")
    if p.query:
        rest += "?" + p.query
    s = host + rest
    if len(s) > limit:
        s = s[:limit - 1].rstrip("/-_.?&=") + "…"
    return s


def file_link_href(rel_path: str, line: int = 0) -> str:
    """正文里的文件链接 href：`lingxi-file:src/ui/task_panel.py:835`。"""
    return f"{_FILE_LINK_PREFIX}{rel_path}" + (f":{line}" if line else "")


def parse_file_link(href: str):
    """把正文里的文件链接还原成 (项目相对路径, 行号)；不是文件链接返回 None。

    行号缺省是 0（不带行号的写法）。
    """
    s = (href or "").strip()
    if not s.startswith(_FILE_LINK_PREFIX):
        return None
    rest = s[len(_FILE_LINK_PREFIX):]
    m = _LINK_TAIL.match(rest)
    if m:
        rest, line = m.group("path"), int(m.group("line"))
    else:
        line = 0
    return (rest, line) if rest else None


# 重画历史期间的路径缓存（见 cached_paths）：None = 没在重画，每次都问文件系统
_path_cache = None


@contextmanager
def cached_paths():
    """重画一整段历史时，同一个路径、同一个工作区根只问一次文件系统。

    长会话里同几个文件被反复提到（两段长会话 200 多处行内代码），每处都 realpath + isfile；
    Windows 上 realpath 每次都要打开文件问真实路径。重画是同步的一口气，期间文件不会因为
    渲染而变，缓存只活在这一次重画里；实时回复照常每次都查（刚写出来的文件要能认出来）。"""
    global _path_cache
    outer = _path_cache
    if outer is None:
        _path_cache = {}
    try:
        yield
    finally:
        if outer is None:
            _path_cache = None


def _link_root() -> str:
    """路径按哪个目录认：和文件面板取差异用的是同一个（当前会话的实际工作区，含 worktree）。"""
    cache = _path_cache
    if cache is not None and ("root",) in cache:
        return cache[("root",)]
    try:
        from ..file_history import session_workspace
        root = session_workspace()
    except Exception:
        root = ""
    if cache is not None:
        cache[("root",)] = root
    return root


def _real_root(root: str) -> str:
    """root 解析符号链接后的真实路径（重画期间缓存）；解析失败返回 ""。"""
    cache = _path_cache
    if cache is not None and ("real", root) in cache:
        return cache[("real", root)]
    try:
        real = os.path.realpath(root)
    except (OSError, ValueError):
        real = ""
    if cache is not None:
        cache[("real", root)] = real
    return real


def _file_link_target(text: str, root: str, real_root: str = ""):
    """行内代码里的这段文字指向项目里真实存在的文件时，返回 (相对路径, 行号)，否则 None。

    real_root 是 root 解析过符号链接的结果：一段回复里有几十处行内代码时由调用方算一次传进来
    （realpath 在 Windows 上每次都要问一遍文件系统）。"""
    s = (text or "").strip()
    if not s or len(s) > 260 or any(ch.isspace() for ch in s):
        return None
    m = _FILE_LINK_TEXT.match(s)
    if not m:
        return None
    rel, line = m.group("path"), int(m.group("line") or 0)
    rel = rel.replace("\\", "/")
    # 绝对路径 / 家目录 / 盘符都不是项目内的写法；附加目录里的文件例外，它们只有完整路径这一种写法
    if not rel or rel.startswith(("/", "~")):
        return None
    if _DRIVE.match(rel):
        return (rel, line) if in_extra_folder(rel) and os.path.isfile(rel) else None
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts or ".." in parts or not all(_PATH_PART.fullmatch(p) for p in parts):
        return None
    if not root:
        return None
    cache = _path_cache
    key = ("file", root, "/".join(parts))
    if cache is not None and key in cache:
        hit = cache[key]
        return (hit, line) if hit else None
    found = _project_file(root, parts, real_root)
    if cache is not None:
        cache[key] = found
    return (found, line) if found else None


def in_extra_folder(path: str) -> bool:
    """这个完整路径在当前会话的附加目录里（按真实位置）。"""
    from .. import session
    from ..tools_common import _path_inside
    return any(_path_inside(path, root) for root in _extra_roots(session))


def _extra_roots(session) -> list:
    cache = _path_cache
    if cache is not None and ("extra",) in cache:
        return cache[("extra",)]
    roots = session.extra_roots()
    if cache is not None:
        cache[("extra",)] = roots
    return roots


def _project_file(root: str, parts: list, real_root: str = "") -> str:
    """parts 拼成的相对路径是 root 里真实存在的文件（解析符号链接后仍在 root 里）时返回
    「a/b.py」，否则 ""。"""
    try:
        real_root = real_root or _real_root(root)
        if not real_root:
            return ""
        full = os.path.realpath(os.path.join(real_root, *parts))
        if os.path.commonpath([full, real_root]) != real_root:
            return ""
    except (OSError, ValueError):
        return ""
    if not os.path.isfile(full):
        return ""
    return "/".join(parts)


def _linkify_file_paths(md_text: str, root: str) -> str:
    """把行内代码里的项目文件路径换成 markdown 链接；代码块里的原样不动。

    只认项目里真实存在的文件：写错的路径、目录名、命令片段都保持原样，免得把普通代码
    当成链接。链接文字仍包在反引号里，看上去还是一段代码，点了在文件面板里打开。
    """
    if not md_text or not root:
        return md_text
    parts = _split_code(md_text)
    real_root = ""
    for i in range(1, len(parts), 2):
        span = parts[i]
        if span.startswith(("```", "~~~")) or _inside_link(parts, i):
            continue                        # 代码块里的、已经是链接文字的不处理
        if not real_root:
            real_root = _real_root(root)
            if not real_root:
                return md_text
        target = _file_link_target(_code_inner(span), root, real_root)
        if target is None:
            continue
        parts[i] = f"[{span}]({file_link_href(*target)})"
    return "".join(parts)


def _protect_literal_asterisks(md_text):
    """正文里的单个 * 当字面量（动作描写不渲染成斜体），**加粗** 照常生效；
    代码块和行内代码里的 * 原样不动。

    以前对整段文本做替换，代码里的 `p, *rest = xs` 会显示成 `p, \\*rest = xs`。

    行内代码先换成不含 * 的占位再找加粗：以前按代码切段后逐段找，`**` 包着行内代码时
    （**`src/x.py`**，DeepSeek 常这么写）开头和结尾的 `**` 落在两段里配不上对，
    就被当成字面星号原样露出来。代码块仍按段隔开，不让加粗跨过整块代码去配对。
    """
    chunks = _split_fences(md_text)
    for i in range(0, len(chunks), 2):      # 奇数位是代码块，原样不动
        codes, kept, pos = [], [], 0
        for start, end in _inline_code_spans(chunks[i]):
            kept.append(f"{chunks[i][pos:start]}\x01C{len(codes)}\x02")
            codes.append(chunks[i][start:end])
            pos = end
        seg = "".join(kept) + chunks[i][pos:]
        seg = _BOLD.sub(lambda m: f"{_BOLD_OPEN}{m.group(1)}{_BOLD_CLOSE}", seg)
        seg = seg.replace("*", r"\*").replace(_BOLD_OPEN, "**").replace(_BOLD_CLOSE, "**")
        chunks[i] = _CODE_MARK.sub(lambda m: codes[int(m.group(1))], seg)
    return "".join(chunks)


def _blank_line_before_lists(md_text):
    """列表紧跟在一行文字下面（中间没空行）时补一个空行，否则 markdown 不认它是列表。

    DeepSeek 常写"……如下：\\n- 第一项\\n- 第二项"，原样渲染出来每行开头都是一个 "- "。
    前一行本身是列表项、或是缩进的续行时不补（那是同一个列表）；代码块里不动。
    """
    chunks = _split_fences(md_text)
    for i in range(0, len(chunks), 2):
        out, prev = [], ""
        for line in chunks[i].split("\n"):
            if (_LIST_ITEM.match(line) and prev.strip() and not _LIST_ITEM.match(prev)
                    and not prev.startswith((" ", "\t"))):
                out.append("")
            out.append(line)
            prev = line
        chunks[i] = "\n".join(out)
    return "".join(chunks)


# ── 代码块先拿出来，渲染完再放回去 ────────────────────────────────
# Python-Markdown 的围栏代码块只认行首：列表项里缩进的 ``` 成了一行行内代码，换行、缩进、复制按钮
# 全没了；回复被截断、围栏没闭合时整段代码被当正文。所以围栏不交给它认：先换成占位，
# 占位放进所在的列表项（它认的缩进是每层 4 格），渲染完再换回 <pre>。
# 控制字符做占位：先从原文里清掉，不会和正文冲突（\x02 \x03 是 Python-Markdown 自己要用的）
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_BLOCK_MARK = re.compile(r"(?:<p>\s*)?\x0eB(\d+)\x0f(?:\s*</p>)?")
_FENCE_LANG = re.compile(r"[`~]+ *[A-Za-z0-9#.+_-]*")      # 围栏开头那行只跟着一个语言名
_ANY_FENCE = re.compile(r"( *)(`{3,}|~{3,})([^\n]*)")
# Python-Markdown 认的列表项（和 _LIST_ITEM 一样不收 *；「1)」它不认）
_LIST_OWNER = re.compile(r"( *)(?:[-+]|\d{1,3}\.)\s+\S")


def _list_indent(lines: list, i: int, indent: int) -> int:
    """第 i 行缩进了 indent 格的代码块属于哪个列表项：返回放进那一项要用的缩进，不在列表里返回 0。"""
    for k in range(i - 1, max(-1, i - 400), -1):      # 往回找也封顶：几百行以前的列表项不算
        line = lines[k]
        if not line.strip():
            continue
        m = _LIST_OWNER.match(line)
        if m and len(m.group(1)) < indent:
            return (len(m.group(1)) // 4 + 1) * 4
        if not m and not line.startswith(" ") and k and not lines[k - 1].strip():
            return 0                         # 空行后面顶格的一段：前面的列表已经结束了
    return 0


def _stash_fences(md_text: str, blocks: list, langs: dict | None = None) -> str:
    """围栏代码块换成占位，渲染好的 <pre> 放进 blocks。缩进的、没闭合的（到文末为止）都认。

    langs 给了就记下 {blocks 下标: (语言名, 代码原文)}（网页版消息区按语言着色用）。"""
    import html as _html
    lines = md_text.split("\n")
    out, i, unclosed = [], 0, set()
    while i < len(lines):
        m = _ANY_FENCE.fullmatch(lines[i].rstrip("\r"))
        indent = len(m.group(1)) if m else 0
        owner = _list_indent(lines, i, indent) if indent else 0
        # 顶格或在列表项里的才是代码块；` 围栏那行后面再有反引号的是行内代码；
        # 列表外缩进 4 格以上本来就是代码，原样给它
        if not m or (m.group(2)[0] == "`" and "`" in m.group(3)) or (indent > 3 and not owner):
            out.append(lines[i])
            i += 1
            continue
        fence = m.group(2)
        key = (fence[0], len(fence))
        end = None if key in unclosed else next(
            (k for k in range(i + 1, len(lines))
             if (s := lines[k].strip()).startswith(fence) and not s.strip(fence[0])), None)
        if end is None:
            unclosed.add(key)                # 后面都没有能配上的结尾，再遇到同样的不用重找
            if not _FENCE_LANG.fullmatch(lines[i].strip()):
                out.append(lines[i])         # 「``` 后面跟一句话」又没有结尾：不像代码块
                i += 1
                continue
            end = len(lines)
        body = [ln[min(indent, len(ln) - len(ln.lstrip(" "))):].rstrip("\r") for ln in lines[i + 1:end]]
        code = "\n".join(body)
        if langs is not None:
            langs[len(blocks)] = ((m.group(3).strip().split() or [""])[0], code)
        blocks.append(f"<pre><code>{_html.escape(code, quote=False)}\n</code></pre>")
        out += ["", f"{' ' * owner}\x0eB{len(blocks) - 1}\x0f", ""]
        i = end + 1
    return "\n".join(out)


# ── 渲染耗时封顶 ──────────────────────────────────────────────────
# Python-Markdown 找链接 / 行内代码对每个 [ 和 ` 都往后扫到段尾，一段里这类符号多了就是二次方
# （实测 16KB 的「[」在主线程卡 38 秒，48KB 的「_a 」卡 7 秒；模型复读时真会写出来）。按「每段符号数的平方」累计估算，
# 超过预算的那几段不解析，原文照样显示。正常的长回复、几百行带代码的表格离预算还远
_COST_CHARS = re.compile(r"[\[`&<_]|\]\(")
_COST_BUDGET = 1_500_000
_UNIT_BREAK = re.compile(r"\s*$|\s*\||\s*(?:[-+]|\d{1,3}[.)])\s|#{1,6}\s")


def _stash_costly(md_text: str, blocks: list) -> str:
    """把解析起来太慢的段落换成占位（转义后的原文）。"""
    import html as _html
    out, unit, spent = [], [], 0

    def flush():
        nonlocal spent
        text = "\n".join(unit).strip("\n")
        cost = len(_COST_CHARS.findall(text)) ** 2
        if cost and spent + cost > _COST_BUDGET:
            blocks.append("<p>" + _html.escape(text, quote=False).replace("\n", "<br>") + "</p>")
            out.extend(["", f"\x0eB{len(blocks) - 1}\x0f", ""])
        else:
            spent += cost
            out.extend(unit)
        unit.clear()

    for line in md_text.split("\n"):
        if unit and _UNIT_BREAK.match(line):
            flush()
        unit.append(line)
    if unit:
        flush()
    return "\n".join(out)


# 正文里放行的 HTML：换行，和不带属性、里面没有别的标签的几种文字样式（模型在表格里爱写 <br>）
_SAFE_HTML = r"(<br\s*/?>|<(?:b|strong|u|s|del|sub|sup|kbd|small)>[^<>\n]{0,500}</(?:b|strong|u|s|del|sub|sup|kbd|small)>)"


_md = None       # 配好的 Markdown 实例：markdown 库首次渲染时才导入，之后复用（只在主线程用）


def _markdown(md_text: str) -> str:
    """Markdown → HTML。代码以外的原始 HTML 一律当文字显示。

    直通的话 <title> / <script> 里的字整段消失，图片、样式还能往外连（网页那边按白名单再挡一道）。图片也不画：写成「图片：说明」，网址的能点开。"""
    global _md
    if _md is None:
        _md = _build_markdown()
    _md.reset()
    return _md.convert(md_text)


def _build_markdown():
    from xml.etree.ElementTree import Element

    import markdown
    from markdown.inlinepatterns import (HtmlInlineProcessor, ImageInlineProcessor,
                                         ImageReferenceInlineProcessor,
                                         ShortImageReferenceInlineProcessor)

    def _as_text(el):
        if el is None:
            return None
        src, alt = el.get("src") or "", el.get("alt") or ""
        if src.startswith(("http://", "https://")):
            new = Element("a", {"href": src})
            new.text = f"图片：{alt}" if alt else src
        else:
            new = Element("span")
            new.text = f"图片：{alt}（{src}）" if alt else f"图片：{src}"
        return new

    def _no_image(base):
        class _Image(base):
            def handleMatch(self, m, data):
                el, start, end = super().handleMatch(m, data)
                return _as_text(el), start, end
        return _Image

    md = markdown.Markdown(extensions=["tables", "nl2br"])
    md.preprocessors.deregister("html_block")
    md.inlinePatterns.deregister("html")
    md.inlinePatterns.register(HtmlInlineProcessor(_SAFE_HTML, md), "html", 90)
    for name, base, prio in (("image_link", ImageInlineProcessor, 150),
                             ("image_reference", ImageReferenceInlineProcessor, 140),
                             ("short_image_ref", ShortImageReferenceInlineProcessor, 125)):
        pattern = md.inlinePatterns[name].pattern
        md.inlinePatterns.deregister(name)
        md.inlinePatterns.register(_no_image(base)(pattern, md), name, prio)
    return md


# 表格的分隔行：| --- | :--: | ---: |（两边的竖线可省）
_TABLE_SEP = re.compile(r"^ {0,3}\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)+\|?\s*$")


def _blank_line_before_tables(md_text):
    """表格紧跟在一行文字下面（中间没空行）时补一个空行，否则 markdown 把表头那行并进上面的
    段落，整张表原样显示成竖线和 |---|。模型常写「对比如下：\\n| 方案 | 耗时 |」。
    认表格看「这一行带竖线、下一行是分隔行」（表头前面那行不可能属于同一张表，带不带竖线都补，
    「用 a | b 表示：」这种正文也一样）；代码块里不动。"""
    chunks = _split_fences(md_text)
    for i in range(0, len(chunks), 2):
        lines = chunks[i].split("\n")
        out = []
        for j, line in enumerate(lines):
            prev = lines[j - 1] if j else ""
            nxt = lines[j + 1] if j + 1 < len(lines) else ""
            if "|" in line and _TABLE_SEP.match(nxt) and prev.strip():
                out.append("")
            out.append(line)
        chunks[i] = "\n".join(out)
    return "".join(chunks)


class MarkdownRenderMixin:
    """AI 回复 Markdown 渲染 + 思考块原地替换的全部逻辑。"""

    def render_final_markdown(self, md_text, speak=True):
        """通知 UI 渲染最终 Markdown（从 agent 线程调用）。

        speak 参数已废弃（语音模块移除），保留签名以兼容调用方。
        """
        # 记本轮渲染事件供"切走→切回"重放；后台会话不实时渲染（切回时统一重放）
        from .. import session as _session
        _sess = _session.current_session()
        active = _session.get_active()
        with _sess.render_lock:
            _sess.render_log.append(("md", md_text))
            live = _session.renders_live(_sess, active)
        if not live:
            if _sess is not active:
                _sess.needs_redraw = True
            return
        self.bridge.render_md.emit(md_text)

    def _md_to_html(self, md_text):
        from .web_markdown import to_html
        return to_html(md_text)

    def _render_markdown(self, md_text):
        """用 Markdown 渲染结果替换纯文本 AI 回复（MessageView：定格当前正文块为富文本）"""
        from .desktop import clipboard
        styled_html = self._md_to_html(md_text)
        self._msg_buffers[str(len(self._msg_buffers))] = md_text
        self.chat_area.finalize_markdown(styled_html, md_text)
        self.chat_area.add_message_actions(
            on_copy=lambda t=md_text: (clipboard.setText(t), self._show_toast("已复制")),
            on_regen=self._on_retry,
        )

    def _remove_thinking(self):
        """移除等待指示器（MessageView 的 WaitingIndicator）。"""
        self.chat_area.remove_waiting()

    def _update_thinking(self, text):
        """更新等待指示器的阶段——秒数 WaitingIndicator 自己走，这里只换标签、收放排队提示。"""
        self.chat_area.update_waiting(text)
