"""读文件与搜索：read_file / read_files（按行分页、按需读）、list_directory、search_files / search_in_file。
非纯文本文档（Notebook / PDF / Office）的解析在 doc_formats.py。

从 tools.py 按领域拆出（2026-12-14）；tools.py 现在只做注册表，并转出这里的名字。
"""
import os
from langchain_core.tools import tool

from .tools_image import _IMAGE_EXTS
from .tools_common import (  # 共享底座（拆包：路径/项目根/子 Agent 沙箱/验证标记/shell cwd/搜索常量）
    _project_cwd, _resolve_path, _subagent_path_rejection,
)
from .limits import (
    READ_FILE_DEFAULT_LIMIT,
    READ_FILE_MAX_CHARS,
    SEARCH_FILES_CONTEXT_MAX_HITS as _SEARCH_CONTEXT_MAX_HITS,
    SEARCH_FILES_MAX_CHARS,
    SEARCH_FILES_MAX_RESULTS,
    SEARCH_LINE_MAX_CHARS,
    SEARCH_IN_FILE_DEFAULT_LIMIT,
    SEARCH_IN_FILE_MAX_LIMIT,
)


_READ_MANY_MAX_FILES = 8
_READ_MANY_MAX_CHARS = 60_000   # 一次批量读的总字数上限（约 1.8 万 token 的代码）


@tool(parse_docstring=True)
def read_file(path: str, offset: int = 1, limit: int = READ_FILE_DEFAULT_LIMIT) -> str:
    """读一个文件，按行返回（带行号，方便 edit_file 定位）。PDF 自动逐页提取文字，.ipynb 渲染 cell 源码和输出，Excel 每个工作表列成带行号和列字母的表（公式格给结果和公式），Word / PPT 读出正文、表格和备注，老格式（.doc / .xls / .ppt）先转成新格式再读；图片、以及看文档排出来的样子用 read_image。
    大文件先用 search_files / code_map 找到行号再读那一段；看好几个文件用 read_files 一次读完。

    Args:
        path: 文件路径（绝对或相对项目根）。
        offset: 起始行号，从 1 开始。
        limit: 最多读多少行，默认 2000；一次最多返回约 3 万字，没读完会提示用 offset 接着读。
    """
    return _read_one(path, offset, limit)


@tool(parse_docstring=True)
def read_files(paths: list[str], offset: int = 1, limit: int = READ_FILE_DEFAULT_LIMIT) -> str:
    """一次读多个文件（最多 8 个），格式同 read_file，每个文件一段、以 `### 路径` 开头。已经知道要看哪几个文件时用它，别一轮读一个。总字数超过 6 万时，剩下的只列出不读。

    Args:
        paths: 文件路径列表。
        offset: 每个文件的起始行号，从 1 开始。
        limit: 每个文件最多读多少行，默认 2000。
    """
    return _read_many(paths, offset, limit)


def _read_many(paths, offset, limit):
    """批量读：每个文件一段，带 `### 路径` 标题。总字数到上限后，剩下的只报没读，不悄悄丢。"""
    wanted = list(dict.fromkeys(str(p) for p in paths if str(p).strip()))
    extra = wanted[_READ_MANY_MAX_FILES:]
    parts, used = [], 0
    for p in wanted[:_READ_MANY_MAX_FILES]:
        if used >= _READ_MANY_MAX_CHARS:
            parts.append(f"### {p}\n（这次批量读取已满 {_READ_MANY_MAX_CHARS} 字，这个文件没读：单独读，或缩小 limit）")
            continue
        # 每个文件都按剩下的预算截：以前只在读之前查总量，第一个文件再大也整个读进来
        body = _read_one(p, offset, limit, max_chars=min(READ_FILE_MAX_CHARS, _READ_MANY_MAX_CHARS - used))
        parts.append(f"### {p}\n{body}")
        used += len(body)
    if extra:
        parts.append(f"（一次最多读 {_READ_MANY_MAX_FILES} 个文件，没读：{'、'.join(extra)}）")
    return "\n\n".join(parts)


def _read_one(path, offset, limit, max_chars=READ_FILE_MAX_CHARS):
    try:
        full = _resolve_path(path)
        reject = _subagent_path_rejection(full, "文件")
        if reject:
            return reject
        ext = os.path.splitext(full)[1].lower()
        # 结构化非文本（notebook / PDF / Office）：doc_formats 转成可读文本行，再走同一套按行分页
        from . import doc_formats as _docs
        lines, note = _docs.read_document(full, ext)
        if note:
            return note
        if lines is not None:
            return _noted(full, _paginate_lines(lines, offset, limit, max_chars))
        if ext in _IMAGE_EXTS:
            return (f"这是图片文件（{ext}），read_file 只读文本。"
                    f'用 read_image(path="{path}") 让视觉模型识别成文字。')
        encoding, enc_note = _text_encoding(full)
        if encoding is None:
            return _binary_note(ext)
        with open(full, "r", encoding=encoding, errors="replace") as f:
            window = _read_window(f, offset, limit, max_chars)
    except Exception as e:
        return f"读取失败: {e}"
    rendered = _noted(full, _paginate_lines(window, offset, limit, max_chars))
    return f"{rendered}\n{enc_note}" if enc_note else rendered


_BOMS = ((b"\xff\xfe\x00\x00", "utf-32"), (b"\x00\x00\xfe\xff", "utf-32"),
         (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16"))


def _text_encoding(full):
    """这个文件按什么编码读。返回 (编码, 给模型的说明)；像二进制时编码是 None。

    - 有 UTF-16 / UTF-32 BOM：PowerShell 5.1 的 `命令 > out.txt` 就是 UTF-16，满篇 NUL 但不是二进制。
    - 前 8KB 里有 NUL：二进制，不硬解出乱码。
    - 能完整按 UTF-8 解开就是 UTF-8。解不开时一行一行数：带非 ASCII 字符的行里，能按 UTF-8 解开的
      不比解不开的少，就还是 UTF-8 文件里混了几个坏字节（日志里混进子进程按 GBK 写的一行），坏的地方
      显示成 �；否则是中文 Windows 上的 GBK / GB18030（.bat、Excel 导出的 CSV）。"""
    with open(full, "rb") as f:
        head = f.read(8192)
    for bom, name in _BOMS:
        if head.startswith(bom):
            return name, f"[编码 {name.upper()}，已转成文字显示]"
    if b"\x00" in head:
        return None, ""
    try:
        with open(full, "r", encoding="utf-8") as f:
            while f.read(_COUNT_CHUNK_CHARS):
                pass
        return "utf-8", ""
    except UnicodeDecodeError:
        pass
    good = bad = 0
    with open(full, "rb") as f:
        for line in f:
            if line.isascii():
                continue
            try:
                line.decode("utf-8")
                good += 1
            except UnicodeDecodeError:
                bad += 1
    if good >= bad:
        return "utf-8", f"[UTF-8 文件，其中 {bad} 行有不是 UTF-8 的字节，显示成 �]"
    return "gb18030", "[这个文件不是 UTF-8，按 GB18030（GBK）解码显示]"


def _noted(full, rendered: str) -> str:
    """一次读完了整个文件（分页结尾是「完整文件」）：本轮改过的非代码文件记成看过最终内容。"""
    if rendered.endswith("行]") and "\n[完整文件，共 " in rendered[-40:]:
        try:
            from . import session as _session
            from .tools_common import _norm_vpath
            from .verification import note_full_read
            note_full_read(_session.get_verification(), _norm_vpath(full), abs_path=full)
        except Exception as e:
            from .paths import logger
            logger.debug(f"记录读回失败: {e}")
    return rendered


_COUNT_CHUNK_CHARS = 1 << 18


class _LineWindow:
    """文件里要显示的那一段行 + 总行数，冒充一个完整的行列表交给 _paginate_lines（它只按下标取
    [start, end) 那几行、再问一次 len）。"""

    def __init__(self, lines, start, total):
        self._lines, self._start, self._total = lines, start, total

    def __len__(self):
        return self._total

    def __getitem__(self, i):
        return self._lines[i - self._start]


def _read_window(f, offset, limit, max_chars):
    """按需读：只把 offset 起最多 limit 行、约 max_chars 字留在内存里，后面的只数行数不存。

    以前 readlines() 整个文件读进来再切——只要前 50 行也得把几百 MB 的日志全装进内存
    （backlog：read_file 大文件全量 readlines）。行数照旧要报（「共 N 行，还有 M 行未读」），
    剩下的按 25.6 万字一块数换行（文本模式已把 \r\n / \r 统一成 \n，和 readlines 分行一致）。
    收的行宁多勿少：按去掉行尾空白后的长度累计（_paginate_lines 每行还要加行号前缀，只会更早停）。"""
    start = max(1, offset) - 1
    want = max(1, limit)
    lines, size, n = [], 0, 0
    for line in f:
        over = False
        if n >= start:
            # 超过字数后再多收一行：_paginate_lines 先取下一行、算长度，才决定在哪截
            over = size > max_chars
            lines.append(line)
            size += len(line.rstrip())
        n += 1
        if n > start and (len(lines) >= want or over):
            break
    rest_lines, last = 0, ""
    while True:
        chunk = f.read(_COUNT_CHUNK_CHARS)
        if not chunk:
            break
        rest_lines += chunk.count("\n")
        last = chunk[-1]
    if last and last != "\n":
        rest_lines += 1                 # 最后一行没有换行符也算一行（readlines 也是）
    return _LineWindow(lines, start, n + rest_lines)


def _paginate_lines(all_lines, offset, limit, max_chars):
    """把若干行文本按 offset/limit/字数上限渲染成 `cat -n` 样式（read_file 与 pdf/ipynb 共用）。"""
    total = len(all_lines)
    if total == 0:
        return "（空文件）"

    # 1-indexed offset，做边界保护
    if offset < 1:
        offset = 1
    if offset > total:
        return f"[文件共 {total} 行，offset={offset} 超出范围]"
    if limit < 1:
        limit = 1

    start = offset - 1
    end = min(start + limit, total)

    # 行号宽度按总行数算（5 位足够 99999 行）
    width = max(4, len(str(end)))
    out, size, cut_by_size = [], 0, False
    for i in range(start, end):
        row = f"{(i + 1):>{width}}: {all_lines[i].rstrip()}"
        if out and size + len(row) + 1 > max_chars:
            end, cut_by_size = i, True       # 字数到顶：按行截，至少给一行
            break
        out.append(row)
        size += len(row) + 1
    rendered = "\n".join(out)

    if end >= total and offset == 1:
        footer = f"\n[完整文件，共 {total} 行]"
    elif end >= total:
        footer = f"\n[显示第 {offset}-{end} 行 / 共 {total} 行（已读到末尾）]"
    else:
        remaining = total - end
        why = f"（一次最多读约 {max_chars} 字）" if cut_by_size else ""
        footer = (
            f"\n[显示第 {offset}-{end} 行 / 共 {total} 行{why}，"
            f"还有 {remaining} 行未读——继续读用 offset={end + 1}]"
        )
    return rendered + footer


_BINARY_KINDS = {
    ".xlsx": "Excel 工作簿", ".xls": "Excel 工作簿", ".xlsm": "Excel 工作簿",
    ".docx": "Word 文档", ".doc": "Word 文档", ".pptx": "PPT 演示文稿", ".ppt": "PPT 演示文稿",
    ".zip": "压缩包", ".gz": "压缩包", ".tar": "压缩包", ".7z": "压缩包", ".rar": "压缩包",
    ".exe": "可执行文件", ".dll": "动态库", ".so": "动态库", ".dylib": "动态库",
    ".pyc": "Python 字节码", ".class": "Java 字节码", ".o": "目标文件",
    ".db": "数据库", ".sqlite": "数据库", ".sqlite3": "数据库",
    ".mp3": "音频", ".wav": "音频", ".mp4": "视频", ".mov": "视频", ".avi": "视频",
}


def _binary_note(ext):
    kind = _BINARY_KINDS.get(ext, "二进制文件")
    return (f"这是{kind}（{ext or '无扩展名'}），read_file 只读文本，不硬解二进制（避免乱码）。"
            "图片用 read_image；PDF / notebook / Excel（.xlsx）/ Word（.docx）/ PPT（.pptx）用 read_file 会自动提取内容；"
            "其它二进制（压缩包 / 可执行文件 / 音视频等）请用对应工具或 run_command 处理。")


@tool(parse_docstring=True)
def list_directory(path: str = ".") -> str:
    """列出目录下的文件和文件夹。

    Args:
        path: 目录路径，默认项目根。
    """
    try:
        full = _resolve_path(path)
        reject = _subagent_path_rejection(full, "目录")
        if reject:
            return reject
        items = os.listdir(full)
        dirs, files = [], []
        for item in sorted(items):
            full_item = os.path.join(full, item)
            if os.path.isdir(full_item):
                dirs.append(f"📁 {item}/")
            else:
                size = os.path.getsize(full_item)
                if size < 1024:
                    s = f"{size}B"
                elif size < 1024 * 1024:
                    s = f"{size/1024:.1f}KB"
                else:
                    s = f"{size/1024/1024:.1f}MB"
                files.append(f"📄 {item}  ({s})")
        result = dirs + files
        header = f"[目录: {full}]\n"
        return header + ("\n".join(result) if result else "空目录")
    except Exception as e:
        return f"列目录失败: {e}"


def _decode_for_search(raw: bytes) -> str:
    """search_files 看到的文字和 read_file 一致：GBK、UTF-16 的文件也搜得到里面的中文。"""
    for bom, name in _BOMS:
        if raw.startswith(bom):
            return raw.decode(name, errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    if b"\x00" not in raw[:8192]:
        rows = [ln for ln in raw.split(b"\n") if not ln.isascii()]
        if 2 * sum(_is_utf8(ln) for ln in rows) < len(rows):
            return raw.decode("gb18030", errors="replace")
    return raw.decode("utf-8", errors="replace")


def _is_utf8(raw: bytes) -> bool:
    try:
        raw.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def _clip_search_line(line: str, at: int = 0) -> str:
    """搜索结果里的一行：太长就只留匹配位置（at）附近的一段，并说明这一行原本多长。

    一行几万字的多是数据（JSON / 压缩过的 JS / 日志），搜索要的是"在哪"，不是把它整行读进来。"""
    if len(line) <= SEARCH_LINE_MAX_CHARS:
        return line
    start = max(0, min(at - SEARCH_LINE_MAX_CHARS // 4, len(line) - SEARCH_LINE_MAX_CHARS))
    piece = line[start:start + SEARCH_LINE_MAX_CHARS]
    return f"{'…' if start else ''}{piece}…[这一行共 {len(line)} 字，只显示匹配附近]"


@tool(parse_docstring=True)
def search_in_file(path: str, keyword: str, offset: int = 0, limit: int = SEARCH_IN_FILE_DEFAULT_LIMIT) -> str:
    """在单个文件里按关键词（子串）搜，返回匹配的行。跨文件搜用 search_files。

    Args:
        path: 文件路径。
        keyword: 关键词。
        offset: 从第几处匹配开始显示（0 起）。
        limit: 本次最多显示多少处。
    """
    try:
        offset = max(0, int(offset or 0))
        limit = max(1, min(SEARCH_IN_FILE_MAX_LIMIT, int(limit or SEARCH_IN_FILE_DEFAULT_LIMIT)))
        full = _resolve_path(path)
        reject = _subagent_path_rejection(full, "文件")
        if reject:
            return reject
        # search_in_file 是单文件搜索；传目录会让 open() 在 Windows 上报 Errno 13
        # Permission denied，给个清晰提示引导用 search_files，而不是抛系统错。
        if os.path.isdir(full):
            return f"`{path}` 是目录、不是单个文件。跨目录搜索请用 search_files（正则、自动遍历目录、忽略噪声目录）。"
        if not os.path.isfile(full):
            return f"文件不存在: {path}"
        # 一行一行扫，只留这一页要显示的匹配、其余只计数：以前 readlines() 整个文件读进内存
        needle = keyword.lower()
        shown, found = [], 0
        encoding, _note = _text_encoding(full)
        with open(full, "r", encoding=encoding or "utf-8", errors="replace") as f:
            for i, line in enumerate(f, 1):
                at = line.lower().find(needle)
                if at >= 0:
                    if offset <= found < offset + limit:
                        shown.append(f"  L{i}: {_clip_search_line(line.rstrip(), at)}")
                    found += 1
        if found:
            if not shown:
                return (
                    f"找到 {found} 处匹配，但 offset={offset} 已超出范围。"
                    f" 请使用 0 到 {max(0, found - 1)} 之间的 offset。"
                )
            next_offset = offset + len(shown)
            remaining = max(0, found - next_offset)
            tail = (
                f"\n... [本次显示 {offset + 1}-{next_offset} / {found} 处，"
                f"还有 {remaining} 处未列出；继续查看用 offset={next_offset}]"
                if remaining > 0 else
                f"\n[已显示 {offset + 1}-{next_offset} / {found} 处匹配]"
            )
            return f"找到 {found} 处匹配:\n" + "\n".join(shown) + tail
        return f"未找到 '{keyword}'"
    except Exception as e:
        return f"搜索失败: {e}"


@tool(parse_docstring=True)
def search_files(regex: str, path: str = ".", file_pattern: str = "*", max_results: int = SEARCH_FILES_MAX_RESULTS,
                 context: int = 2, include_ignored: bool = False) -> str:
    """跨文件 / 跨目录正则搜索，按文件分组返回匹配行和前后几行（多数时候不用再 read_file）。
    找字符串 / TODO / 文本内容用它；找函数、类的定义或调用优先用 find_definition / find_references。
    默认遵守 .gitignore（包含未跟踪的新文件）；一次最多返回约 8000 字，超出会说还有多少处。

    Args:
        regex: Python 正则，如 `def\\s+\\w+\\(`、`TODO|FIXME`。
        path: 搜索的目录或单个文件，默认项目根。点名单个文件时不受忽略规则限制。
        file_pattern: 文件名 glob，如 `*.py`、`*.{ts,tsx}`、`test_*.py`。
        max_results: 最多列多少处，默认 50（0 或负数按默认）。
        context: 每处匹配前后带几行，默认 2；匹配超过 20 处时只给匹配行。
        include_ignored: True 时连被 .gitignore 忽略的文件（日志、会话、生成文件）一起搜，仍跳过 node_modules 等。
    """
    import re as _re

    from . import code_graph

    if not regex:
        return "失败：regex 不能为空"
    if max_results <= 0:
        max_results = SEARCH_FILES_MAX_RESULTS      # 0 会一处都不列，有匹配也说成「未找到」
    try:
        pat = _re.compile(regex)
    except _re.error as e:
        return f"失败：正则不合法 — {e}"

    full = _resolve_path(path) if path else _project_cwd()
    reject = _subagent_path_rejection(full, "路径")
    if reject:
        return reject
    # 给的是文件就只搜这一个：grep / rg 都能这么用，模型也常这么传。以前一律报"目录不存在"
    # （文件明明在），11/02–11/04 日志里 24 次，每次至少白费一轮
    single = os.path.isfile(full)
    if not single and not os.path.isdir(full):
        return f"失败：路径不存在 {full}"
    base = os.path.dirname(full) if single else full
    # 点名的是子目录（不是项目根）才放宽忽略规则：默认的全项目搜索必须照旧排除被忽略的文件
    named = not single and os.path.normcase(os.path.abspath(full)) != os.path.normcase(
        os.path.abspath(_project_cwd()))

    # 支持 `*.{ts,tsx}` 这种 brace expansion
    def _expand_braces(pattern):
        m = _re.match(r"^(.*)\{([^{}]+)\}(.*)$", pattern)
        if not m:
            return [pattern]
        prefix, choices, suffix = m.group(1), m.group(2).split(","), m.group(3)
        return [f"{prefix}{c.strip()}{suffix}" for c in choices]

    patterns = _expand_braces(file_pattern)

    # 每个文件：(相对路径, 全部行, 要显示的匹配行号)。上下文要到最后才知道给不给，所以先收齐
    hit_files = []
    shown = 0
    total = 0
    truncated = False

    def _candidates():
        # 点名的那个文件不按 file_pattern 筛、也不因为大就跳过：搜不到时只会说"未找到"，更让人摸不着头脑
        if single:
            yield full
            return
        for abs_path, _rel in code_graph.project_files(full, patterns=patterns,
                                                      include_ignored=include_ignored, named=named):
            yield abs_path

    for fpath in _candidates():
        try:
            with open(fpath, "rb") as f:
                lines = _decode_for_search(f.read()).splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        hit_lines = []
        for ln, line in enumerate(lines, 1):
            if pat.search(line):
                total += 1
                if shown < max_results:
                    hit_lines.append(ln)
                    shown += 1
                else:
                    truncated = True
        if hit_lines:
            hit_files.append((os.path.relpath(fpath, base).replace(os.sep, "/"), lines, hit_lines))

    scope = "" if single else f"（file_pattern={file_pattern}）"
    if not hit_files:
        return f"未在 {full} 找到匹配 /{regex}/ 的内容{scope}"

    # 匹配多时只给匹配行：每处带前后几行会把结果撑得很长，这时模型要的是"在哪"
    try:
        ctx = max(0, min(10, int(context)))
    except (TypeError, ValueError):
        ctx = 2
    if shown > _SEARCH_CONTEXT_MAX_HITS:
        ctx = 0
    out_lines = []      # (这一行的文字, 是不是匹配行)
    for rel, lines, hit_lines in hit_files:
        out_lines.append((f"{rel}（{len(hit_lines)} 处）", False))
        hits, last = set(hit_lines), 0
        for ln in hit_lines:
            start, end = max(1, ln - ctx), min(len(lines), ln + ctx)
            if last and start > last + 1:
                out_lines.append(("    …", False))
            for i in range(max(start, last + 1), end + 1):
                text = lines[i - 1].rstrip()
                if i in hits:
                    found = pat.search(text)
                    text = _clip_search_line(text, found.start() if found else 0)
                else:
                    text = _clip_search_line(text)
                out_lines.append((f"  {i:>5}{':' if i in hits else '-'} {text}", i in hits))
            last = max(last, end)

    # 总量上限：按行截，不把一行切成两半；截了就说清楚列了几处、还剩几处
    kept, size, listed, clipped = [], 0, 0, False
    for text, is_hit in out_lines:
        if kept and size + len(text) + 1 > SEARCH_FILES_MAX_CHARS:
            clipped = True
            break
        kept.append(text)
        size += len(text) + 1
        listed += is_hit

    note = "" if ctx or not context else f"；匹配超过 {_SEARCH_CONTEXT_MAX_HITS} 处，只列匹配行"
    header = (f"在 {full} 里找到 {total} 处匹配 /{regex}/{note}:\n" if single else
              f"在 {full} 下找到 {total} 处匹配 /{regex}/{scope}，分布在 {len(hit_files)} 个文件{note}:\n")
    body = "\n".join(kept)
    if clipped:
        body += (f"\n... [结果超过 {SEARCH_FILES_MAX_CHARS} 字，只列了前 {listed} 处，还有 {total - listed} 处未列出；"
                 "请缩小 path 或 file_pattern" + ("，或传 context=0 只看匹配行]" if ctx else "]"))
    elif truncated:
        body += f"\n... [仅显示前 {max_results} 处，还有 {total - max_results} 处未列出，请缩小 path 或 file_pattern]"
    return header + body
