"""源码按符号切块（semantic_search 用）：函数、类、方法各成一块，大块按行窗口再拆，小文件整份一块。

符号来自 codeintel.file_symbols（tree-sitter；没有语法库的语言退回通用正则）。每块带
起止行号、符号的完整名（类名.方法名）和种类；拿去嵌入的文本前面加上「路径 + 种类 + 符号名」，
问「哪里刷新 token」时，路径里的 auth、方法名里的 refresh_token 都能帮上召回。

怎么切：
- 整个文件不超过 CODE_CHUNK_WHOLE_FILE_CHARS → 一块（符号名列出文件里定义的名字）。
- 否则按符号树走：类 / 接口 / 命名空间这类容器，把方法各自切出去，剩下的部分（类头、
  文档字符串、类属性）成一块；函数 / 方法整个一块（里面的嵌套函数不拆），超过
  CODE_CHUNK_MAX_CHARS 才拆子符号或按行窗口切。
- 不属于任何符号的代码（模块文档、导入、顶层常量和语句）按连续段落成块；几乎没内容的
  段（只剩一个右括号、几个空行）丢掉。
- 符号上方紧挨着的装饰器和注释并进这个符号（注释往往正是「它做什么」的说明）。
"""
from __future__ import annotations

import hashlib
import re

from ..limits import CODE_CHUNK_MAX_CHARS, CODE_CHUNK_OVERLAP_LINES, CODE_CHUNK_WHOLE_FILE_CHARS

# 只有这两种算「叶子」：有子符号也不拆（嵌套函数跟着外层函数走），除非太大
_LEAF_KINDS = {"function", "method"}
# 不值得单独成块的段：去掉空白后不到这么多字
_MIN_SEGMENT_CHARS = 30
# 紧挨在符号上方、要并进这个符号的行（装饰器、注释、Rust 属性）
_LEAD_RE = re.compile(r"^\s*(@|#|//|/\*|\*|--|;)")


def ehash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def embed_text(rel: str, kind: str, symbol: str, code: str) -> str:
    """拿去嵌入的文本：路径 + 种类 + 符号名放在代码前面。不含行号——行号一挪，整个文件的
    块都会变成「新内容」要重嵌，而路径和符号名不会因为上面加了几行就变。"""
    head = f"{kind} {symbol}".strip()
    return f"{rel}\n{head}\n\n{code}" if head else f"{rel}\n\n{code}"


def _nonblank_chars(lines) -> int:
    return sum(len(ln.strip()) for ln in lines)


def _normalize(symbols: list[dict], n_lines: int) -> list[dict]:
    """去掉越界的，补全结束行：正则退回的符号没有结束行（end_line == line），按「下一个同层或更外层
    符号的前一行」推出来，末尾的空行不算。"""
    syms = []
    for s in symbols:
        try:
            line, end = int(s.get("line", 0)), int(s.get("end_line", 0) or 0)
        except (TypeError, ValueError):
            continue
        if not (1 <= line <= n_lines):
            continue
        syms.append({"kind": str(s.get("kind") or "symbol"), "name": str(s.get("name") or "?"),
                     "line": line, "end_line": max(line, min(end or line, n_lines)),
                     "depth": int(s.get("depth", 0) or 0)})
    syms.sort(key=lambda s: (s["line"], -s["end_line"]))
    if syms and all(s["end_line"] == s["line"] for s in syms):
        for i, s in enumerate(syms):
            end = n_lines
            for t in syms[i + 1:]:
                if t["depth"] <= s["depth"]:
                    end = t["line"] - 1
                    break
            s["end_line"] = max(s["line"], end)
    return syms


def _tree(syms: list[dict], n_lines: int) -> dict:
    """按行范围的包含关系把平铺的符号接成树；根是整个文件。"""
    root = {"kind": "module", "name": "", "line": 1, "end_line": n_lines, "children": []}
    stack = [root]
    for s in syms:
        node = dict(s, children=[])
        while len(stack) > 1 and not (stack[-1]["line"] <= node["line"]
                                      and node["end_line"] <= stack[-1]["end_line"]):
            stack.pop()
        parent = stack[-1]
        # 和前一个兄弟重叠（语法树之外的正则符号偶尔会这样）：截到兄弟结束之后
        if parent["children"] and node["line"] <= parent["children"][-1]["end_line"]:
            continue
        node["end_line"] = min(node["end_line"], parent["end_line"])
        parent["children"].append(node)
        stack.append(node)
    return root


def _lead_start(lines: list[str], start: int, floor: int) -> int:
    """把紧挨在 start 上方的装饰器 / 注释行并进来，最多退到 floor（上一个兄弟结束的下一行）。"""
    s = start
    while s - 1 >= floor and s - 1 >= 1 and _LEAD_RE.match(lines[s - 2]) and lines[s - 2].strip():
        s -= 1
    return s


def _windows(start: int, end: int, lines: list[str]):
    """[start, end] 按行切成每块不超过 CODE_CHUNK_MAX_CHARS 字的窗口，相邻窗口重叠几行。"""
    out = []
    i = start
    while i <= end:
        size, j = 0, i
        while j <= end and (j == i or size + len(lines[j - 1]) + 1 <= CODE_CHUNK_MAX_CHARS):
            size += len(lines[j - 1]) + 1
            j += 1
        out.append((i, j - 1))
        if j > end:
            break
        i = max(i + 1, j - CODE_CHUNK_OVERLAP_LINES)
    return out


def _range_chars(lines, a, b) -> int:
    return sum(len(lines[i - 1]) + 1 for i in range(a, b + 1))


def chunk_code(text: str, rel: str, symbols: list[dict]) -> list[dict]:
    """把一个源码文件切成块。返回 [{start, end, kind, symbol, code}]，行号从 1 起、含两端。"""
    lines = text.splitlines()
    n = len(lines)
    if n == 0 or not text.strip():
        return []
    syms = _normalize(symbols, n)

    if len(text) <= CODE_CHUNK_WHOLE_FILE_CHARS:
        names = [s["name"] for s in syms if s["depth"] == 0][:12]
        return [{"start": 1, "end": n, "kind": "file", "symbol": ", ".join(names),
                 "code": "\n".join(lines)}]

    out: list[dict] = []

    def emit(a: int, b: int, kind: str, symbol: str, keep_small: bool):
        # 头尾空行不算
        while a <= b and not lines[a - 1].strip():
            a += 1
        while b >= a and not lines[b - 1].strip():
            b -= 1
        if a > b:
            return
        if not keep_small and _nonblank_chars(lines[a - 1:b]) < _MIN_SEGMENT_CHARS:
            return
        wins = _windows(a, b, lines)
        for k, (x, y) in enumerate(wins, 1):
            label = symbol if len(wins) == 1 else f"{symbol}（第 {k}/{len(wins)} 段）".strip()
            out.append({"start": x, "end": y, "kind": kind, "symbol": label,
                        "code": "\n".join(lines[x - 1:y])})

    def walk(node: dict, qual: str):
        kids = node["children"]
        # 先算每个孩子带上装饰器 / 注释后的起点
        floor = node["line"] + (0 if node["kind"] == "module" else 1)
        spans = []
        for c in kids:
            start = _lead_start(lines, c["line"], floor)
            spans.append((start, c))
            floor = c["end_line"] + 1
        a, b = node.get("_start", node["line"]), node["end_line"]
        split = bool(kids) and (node["kind"] not in _LEAF_KINDS
                                or _range_chars(lines, a, b) > CODE_CHUNK_MAX_CHARS)
        if not split:
            emit(a, b, node["kind"], qual, keep_small=True)
            return
        # 拆开：孩子各自成块，剩下的连续段（类头 / 模块级代码 / 方法之间的属性）按段成块
        cur = a
        for start, c in spans:
            if start > cur:
                emit(cur, start - 1, node["kind"], qual, keep_small=False)
            c["_start"] = start
            child_qual = f"{qual}.{c['name']}" if qual else c["name"]
            walk(c, child_qual)
            cur = c["end_line"] + 1
        if cur <= b:
            emit(cur, b, node["kind"], qual, keep_small=False)

    walk(_tree(syms, n), "")
    out.sort(key=lambda c: (c["start"], c["end"]))
    return out
