"""src/ 里写死的正则，碰上单调的长串不能按长度的平方（或更糟）变慢。

Python 的 re 跑的时候不放 GIL：一个正则在几万字的输入上回溯几十秒，整个程序就停着，「停止」也按不动
（出过两次，最近一次是 win_rights.denied_note 里开头没锚住的 `[ \\t]*\\r?\\n[ \\t]*`）。命令输出、测试输出、依赖文件、
网页正文、模型的回复、用户的文档都可以很长，里面一长串空格、换行、`<`、`[` 再平常不过。

做法：用 AST 把写死的正则都找出来，在**子进程**里对几十种单调长串各跑一遍（卡住了杀得掉，不连累 pytest），
超过时限的点名到文件和行。
- 找的是 `re.compile / sub / search / match / findall / finditer / split …` 的第一个参数：字符串和 bytes，几段相加的、
  f-string 里只插了模块里写死的字符串的；还有放在写死的列表 / 字典里、`for p in 列表: re.search(p, …)` 这样挨个拿出来用的；
- `X = re.compile(…)` 的看这个名字后面是怎么用的：只 `.match` / `.fullmatch` 就只量这两样（从头配一次是线性的，
  拿去 search 才是平方）；用法看不全的（放进了列表、传给了别人、被别的文件 import 走了）按 search + sub 量；
- 先量 2 万字，超过 1 秒算慢；2 万字上就可疑的（超过 0.05 秒）再量 10 万字：系数小的平方在 2 万字上只有零点几秒，
  到 10 万字就是几秒，线性的还是零点几秒。

量不到的，改这类代码时自己当心：
- 运行时才拼出来的正则（插了变量的 f-string、`re.escape(名字)` 拼的、`"|".join(…)`）；
- `.match(text, pos)` 一段一段往后配的循环，这里只按一次 match 量；
- 不是单调长串的慢法：「开了头、一直没有结尾」重复很多遍（一堆 `<a …>` 没有 `</a>`）、正则里的字面量开头再接一长串空格。

自己当脚本跑能看全部结果：`python scripts/test_regex_speed.py --report [字数] [目录]`。
"""
import ast
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time

SRC = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
_SKIP_DIRS = {"__pycache__", "web"}          # src/ui/web 是构建产物，里面没有 Python
_CALLS = {"compile", "sub", "subn", "search", "match", "fullmatch", "findall", "finditer", "split"}
_METHODS = _CALLS - {"compile"}
_FLAG_AT = {"compile": 1, "search": 2, "match": 2, "fullmatch": 2, "findall": 2, "finditer": 2, "split": 3, "sub": 4, "subn": 4}
_UNKNOWN = ("search", "sub")                 # 用法看不全时按最坏的量
_LITERALS = (ast.List, ast.Tuple, ast.Set, ast.Dict)

SIZE = 20_000            # 平方的在这个规模上是几秒：量得出来，又卡不死测试
LIMIT = 1.0
BIG = 100_000            # 可疑的再放大一次
SUSPECT = 0.05
STUCK = 20               # 一次这么久没出来就结束那个进程，算超时
TOTAL = 300              # 整体的上限
JOBS = 4                 # 分几个进程量：全量一遍单进程要一分钟

# 单调长串的一节。前 8 种再各加一个「后面跟个别的字」「前面有个别的字」的：`\s*$`、`\d+$` 这类要到最后才知道配不上
_BASES = [" ", "\t", "\n", "\r\n", "a", "a ", " a", "0", "<", ">", "[", "]", "(", "{", "\\", "/", '"', "'", "#", "-", "*", "`", "$", ".", ",", ":",
          "=", "|", "_", "x=", "a.", "a/", "a\\", "a-", "- ", "* ", "# ", "</", "<a", "&&", "::", "中", "\u3000", "a\n", " \n", "\n ", "//", "/*",
          "--", "${", "{{", "%", "@", "!", "?", ";", "+", "~", "^", "&"]

# 量出来慢、但不用改的：{(文件, 正则): 理由}。文件用 / 分隔、相对 src；不写行号（上面加一行就变了）。这些不量。
# 只放「输入有硬上限」这一种——只用 .match 的不用列，提取时已经按实际用法量了。
ALLOWED = {
    ("ui/shell_files.py", r"\s*(.*?)\s*\((.*)\)\s*$"):
        "选文件对话框的过滤器「图片文件 (*.png *.jpg)」：只有代码里写死的那几句（FileDialog 的 filter 参数），几十个字，不来自模型、文件和用户输入。"
        "它在一长串空格上是三次方的——哪天过滤器要从外面来，先改它",
}


# ── 提取 ──────────────────────────────────────────────────────

def _text(node, consts):
    """写死的正则：字符串或 bytes、几段相加、名字指着模块里写死的字符串、只插了这种名字的 f-string。别的返回 None。"""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, (str, bytes)) else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _text(node.left, consts), _text(node.right, consts)
        return a + b if a is not None and type(a) is type(b) else None
    if isinstance(node, ast.Name):
        return consts.get(node.id)
    if isinstance(node, ast.JoinedStr):
        parts = []
        for v in node.values:
            if isinstance(v, ast.FormattedValue):
                if v.conversion != -1 or v.format_spec is not None:
                    return None
                v = v.value
            got = _text(v, consts)
            if not isinstance(got, str):
                return None
            parts.append(got)
        return "".join(parts)
    return None


def _named_once(tree) -> tuple:
    """整个文件里只赋过一次的名字（同名的局部变量、循环变量分不清是哪个，不算）：
    ({模块顶层写死的字符串}, {写成列表 / 元组 / 字典的字面量，在哪一层都算})。"""
    stored = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            stored[node.id] = stored.get(node.id, 0) + 1
        elif isinstance(node, ast.arg):
            stored[node.arg] = stored.get(node.arg, 0) + 1
    consts, lists = {}, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and stored.get(node.targets[0].id) == 1:
            if isinstance(node.value, _LITERALS):
                lists[node.targets[0].id] = node.value
    for node in tree.body:                                      # 按先后：后面的可以用前面的拼
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and stored.get(node.targets[0].id) == 1:
            got = _text(node.value, consts)
            if got is not None:
                consts[node.targets[0].id] = got
    return consts, lists


def _strings(node, consts, pick=None) -> list:
    """列表 / 元组 / 字典字面量里的字符串：字典取值，往里一层层找。pick：每一项是元组时只取第几个。"""
    if isinstance(node, ast.Dict):
        return [s for v in node.values for s in _strings(v, consts, pick)]
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        if pick is not None and node.elts and all(isinstance(e, (ast.Tuple, ast.List)) for e in node.elts):
            return [s for e in node.elts if pick < len(e.elts) for s in _strings(e.elts[pick], consts)]
        return [s for e in node.elts for s in _strings(e, consts, pick)]
    got = _text(node, consts)
    return [got] if got is not None else []


def _held(arg, consts, lists) -> list:
    """`re.search(p, …)` 的 p 不是写死的，是从写死的列表里挨个拿的（`for p in 列表`、`for 说明, p in 列表`、`字典[键]`）：
    列表里的字符串都算。认不出来返回 []。"""
    def literal(node):
        if isinstance(node, ast.Subscript):
            node = node.value
        return lists.get(node.id) if isinstance(node, ast.Name) else None

    if isinstance(arg, ast.Subscript):
        return _strings(literal(arg), consts) if literal(arg) is not None else []
    if not isinstance(arg, ast.Name):
        return []
    up = arg
    while (up := getattr(up, "parent", None)) is not None:
        loops = up.generators if isinstance(up, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)) else [up] if isinstance(up, ast.For) else []
        for loop in loops:
            names = [loop.target] if isinstance(loop.target, ast.Name) else loop.target.elts if isinstance(loop.target, (ast.Tuple, ast.List)) else []
            at = next((i for i, n in enumerate(names) if isinstance(n, ast.Name) and n.id == arg.id), None)
            if at is not None:
                held = literal(loop.iter)
                return _strings(held, consts, None if isinstance(loop.target, ast.Name) else at) if held is not None else []
    return []


def _is_re(node) -> bool:
    return isinstance(node, ast.Attribute) and node.attr in _CALLS and isinstance(node.value, ast.Name) and node.value.id in ("re", "_re")


def _flags(call) -> str:
    for kw in call.keywords:
        if kw.arg == "flags":
            return ast.unparse(kw.value)
    at = _FLAG_AT[call.func.attr]
    return ast.unparse(call.args[at]) if len(call.args) > at else ""


def _used_as(node):
    """node 是不是 `node.方法(…)` 里被调用的那个：是就返回方法名。"""
    up = getattr(node, "parent", None)
    if isinstance(up, ast.Attribute) and up.value is node and up.attr in _METHODS:
        call = getattr(up, "parent", None)
        if isinstance(call, ast.Call) and call.func is up:
            return up.attr
    return None


def _parse(root: str) -> dict:
    trees = {}
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
        for f in sorted(files):
            if f.endswith(".py"):
                path = os.path.join(base, f)
                with open(path, encoding="utf-8") as fh:
                    tree = ast.parse(fh.read())
                for node in ast.walk(tree):
                    for child in ast.iter_child_nodes(node):
                        child.parent = node
                trees[os.path.relpath(path, root).replace("\\", "/")] = tree
    return trees


_found = {}


def extract(root: str = SRC) -> list:
    """[{file, line, pattern, bytes, flags, hows}]：hows 是这个正则实际被怎么用（match / search / sub / findall / split …）。
    bytes 的正则 pattern 里放的是按 latin-1 转成的字符串（要进 json）。"""
    if root not in _found:
        _found[root] = _extract(root)
    return [dict(it) for it in _found[root]]


def _extract(root: str) -> list:
    trees = _parse(root)
    # `模块.名字.方法(…)`、`self.名字.方法(…)` 的用法，和「名字另作他用了」（from x import 名字、当参数传走、放进列表）
    far_use, far_lost = {}, set()
    for tree in trees.values():
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                far_lost.update(a.name for a in node.names)
            elif isinstance(node, ast.Attribute) and not _is_re(node):
                how = _used_as(node)
                if how:
                    far_use.setdefault(node.attr, set()).add(how)
                else:
                    far_lost.add(node.attr)
    out = []
    for file, tree in trees.items():
        consts, lists = _named_once(tree)
        near_use, near_lost = {}, set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                how = _used_as(node)
                if how:
                    near_use.setdefault(node.id, set()).add(how)
                else:
                    near_lost.add(node.id)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and _is_re(node.func) and node.args):
                continue
            pattern = _text(node.args[0], consts)
            patterns = [pattern] if pattern is not None else _held(node.args[0], consts, lists)
            fn = node.func.attr
            hows = sorted(_compiled_hows(node, near_use, near_lost, far_use, far_lost) if fn == "compile" else {fn})
            for p in patterns:
                raw = isinstance(p, bytes)
                out.append({"file": file, "line": node.lineno, "col": node.col_offset, "pattern": p.decode("latin-1") if raw else p, "bytes": raw,
                            "flags": _flags(node), "hows": hows})
    return sorted(out, key=lambda it: (it["file"], it["line"], it["col"]))


def _compiled_hows(call, near_use, near_lost, far_use, far_lost) -> set:
    how = _used_as(call)
    if how:                                                    # re.compile(…).sub(…)
        return {how}
    up, name = call.parent, None
    if isinstance(up, ast.Assign) and len(up.targets) == 1 and isinstance(up.targets[0], ast.Name) and up.value is call:
        name = up.targets[0].id
    elif isinstance(up, ast.AnnAssign) and isinstance(up.target, ast.Name) and up.value is call:
        name = up.target.id
    if name is None:
        return set(_UNKNOWN)                                   # 放在列表、字典里的，直接传给别人的
    hows, lost = set(near_use.get(name, ())), name in near_lost
    if isinstance(up.parent, (ast.Module, ast.ClassDef)):      # 别的文件、别的方法够得着
        hows |= far_use.get(name, set())
        lost = lost or name in far_lost
    return hows | set(_UNKNOWN) if lost or not hows else hows


# ── 量（在子进程里）────────────────────────────────────────────

def _texts(n: int) -> list:
    plain = [(b * (n // len(b) + 1))[:n] for b in _BASES]
    return ([(repr(b), t) for b, t in zip(_BASES, plain)] + [(repr(b) + "…!", t + "!") for b, t in zip(_BASES[:8], plain[:8])]
            + [("x" + repr(b) + "…", "x" + t) for b, t in zip(_BASES[:8], plain[:8])])


def _run(rx, how, text) -> float:
    start = time.perf_counter()
    if how in ("match", "fullmatch", "search", "findall", "split"):
        getattr(rx, how)(text)
    elif how == "finditer":
        for _ in rx.finditer(text):
            pass
    else:
        rx.sub(text[:0], text)
    return time.perf_counter() - start


def _worker(path: str, at: int, size: int, big: int, limit: float, full: bool):
    """一个一个量，每个前后各打一行。full：不在第一次超时就停，把最慢的那次找出来（看报告用）。"""
    with open(path, encoding="utf-8") as fh:
        items = json.load(fh)
    made = {}

    def texts(n, raw):
        if (n, raw) not in made:
            made[n, raw] = [(label, t.encode("utf-8")) for label, t in _texts(n)] if raw else _texts(n)
        return made[n, raw]

    for i in range(at, len(items)):
        it = items[i]
        print(f"B {i}", flush=True)
        try:
            flags = eval(it["flags"], {"re": re, "_re": re}) if it["flags"] else 0
        except Exception:
            flags = 0                                           # 标志是变量：按没有标志量
        try:
            rx = re.compile(it["pattern"].encode("latin-1") if it["bytes"] else it["pattern"], flags if isinstance(flags, int) else 0)
        except Exception as e:                                  # 列表里混着的不是正则的字、后面还要 % 的模板
            print(f"E {i} " + json.dumps({"skip": repr(e)}), flush=True)
            continue
        worst = {"took": 0.0}
        for how in it["hows"]:
            for k, (label, text) in enumerate(texts(size, it["bytes"])):
                took, n = _run(rx, how, text), size
                if SUSPECT < took <= limit and big > size:
                    print("P", flush=True)                      # 还活着：上面按「多久没动静」认卡住
                    took, n = _run(rx, how, texts(big, it["bytes"])[k][1]), big
                if took > SUSPECT:
                    print("P", flush=True)
                if took > worst["took"]:
                    worst = {"took": round(took, 3), "how": how, "text": label, "n": n}
                if took > limit and not full:
                    break
            if worst["took"] > limit and not full:
                break
        print(f"E {i} " + json.dumps(worst, ensure_ascii=False), flush=True)


def _pump(pipe, q):
    for line in pipe:
        q.put(line)
    q.put(None)


def _measure(items: list, results: dict, where: list, deadline: float, size, big, limit, stuck, full):
    """量 items，结果按 where 给的下标放进 results。一个进程卡住了就结束它，从下一个接着起一个新的。"""
    fd, path = tempfile.mkstemp(prefix="lingxi-regex-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(items, fh, ensure_ascii=False)
    try:
        at = 0
        while at < len(items) and time.monotonic() < deadline:
            p = subprocess.Popen([sys.executable, "-X", "utf8", os.path.abspath(__file__), "--worker", path, str(at), str(size), str(big), str(limit), str(int(full))],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            q = queue.Queue()
            threading.Thread(target=_pump, args=(p.stdout, q), daemon=True).start()
            now, heard = None, time.monotonic()
            try:
                while True:
                    try:
                        line = q.get(timeout=max(0.05, min(heard + stuck, deadline) - time.monotonic()))
                    except queue.Empty:
                        if time.monotonic() - heard < stuck or now is None:
                            return                              # 整体的上限到了；或者一个都没开始量：进程起不来
                        results[where[now]] = {"stuck": stuck}
                        at = now + 1
                        break
                    heard = time.monotonic()
                    if line is None:
                        if now is None:
                            return
                        if where[now] not in results:           # 量到一半进程没了：这一个算没量成，接着量后面的
                            results[where[now]] = {"skip": "量的进程中途没了"}
                        at = now + 1
                        break
                    kind, _, rest = line.strip().partition(" ")
                    if kind == "B":
                        now = int(rest)
                    elif kind == "E":
                        i, _, body = rest.partition(" ")
                        results[where[int(i)]] = json.loads(body)
            finally:
                p.kill()
                p.wait()
                p.stdout.close()
    finally:
        os.unlink(path)


def measure(items: list, size=SIZE, big=BIG, limit=LIMIT, stuck=STUCK, total=TOTAL, full=False, jobs=JOBS) -> dict:
    """{下标: {took, how, text, n} | {stuck: 秒} | {skip: 原因}}。没量到的（到了整体上限、量的进程起不来）不在里面。"""
    results, deadline = {}, time.monotonic() + total
    shares = [list(range(k, len(items), jobs)) for k in range(jobs)]
    threads = [threading.Thread(target=_measure, args=([items[i] for i in share], results, share, deadline, size, big, limit, stuck, full), daemon=True)
               for share in shares if share]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def _unique(items: list) -> list:
    """同一个正则、同样的标志和用法只量一次，记下都在哪。"""
    seen, out = {}, []
    for it in items:
        key = (it["pattern"], it["bytes"], it["flags"], tuple(it["hows"]))
        if key not in seen:
            seen[key] = dict(it, where=[])
            out.append(seen[key])
        seen[key]["where"].append(f'{it["file"]}:{it["line"]}')
    return out


def slow_ones(items: list, results: dict, limit=LIMIT) -> list:
    """[(说明, item)]：超时的、超过时限的、没量到的。"""
    out = []
    for i, it in enumerate(items):
        r = results.get(i)
        if r is None:
            out.append(("没量到（到了整体上限，或者量的进程起不来）", it))
        elif "stuck" in r:
            out.append((f"超过 {r['stuck']} 秒没出来，进程已结束", it))
        elif "skip" not in r and r["took"] > limit:
            out.append((f"{r['took']:.2f} 秒：{r['how']}，{r['n']} 字的 {r['text']}", it))
    return out


def _allowed(it) -> bool:
    return any((where.rsplit(":", 1)[0], it["pattern"]) in ALLOWED for where in it["where"])


# ── 测试 ──────────────────────────────────────────────────────

def test_no_regex_in_src_goes_quadratic_on_a_long_monotone_run():
    items = [it for it in _unique(extract()) if not _allowed(it)]
    assert len(items) > 400, "没提取到多少正则：提取坏了"
    bad = slow_ones(items, measure(items))
    assert not bad, "这些正则碰上单调的长串太慢（re 跑的时候整个程序都停着，停止也按不动）：\n" + "\n".join(
        f'  {", ".join(it["where"][:3])}  {why}\n      {it["pattern"][:160]!r}' for why, it in bad)


def test_the_allowed_list_has_no_leftovers():
    """例外表里的每一条都还在源码里：正则改了、删了以后，别留着一条没人对得上的理由。"""
    have = {(it["file"], it["pattern"]) for it in extract()}
    gone = [k for k in ALLOWED if k not in have]
    assert not gone, f"例外表里这些已经对不上源码了：{gone}"


def test_what_the_extraction_finds(tmp_path):
    """提取认得的几种写法，和「这个名字后面是怎么用的」。"""
    (tmp_path / "m.py").write_text(
        "import re\n"
        "WORD = r'[a-z]+'\n"
        "A = re.compile(r'\\s*\\n')\n"                                    # 3：只 sub
        "B = re.compile(rf'^{WORD}\\s' + r'x')\n"                         # 4：拼出来的，只 match
        "C = re.compile(rb'<[^>]+>')\n"                                   # 5：bytes；放进了列表，用法看不全
        "D = re.compile(f'{WORD}{len(WORD)}')\n"                          # 6：插了算出来的，不算写死
        "HELD = [C]\n"
        "RULES = [('说明', r'a+b'), ('说明', r'c+d')]\n"
        "KINDS = {'x': [r'e+f'], 'y': [r'g+h']}\n"
        "def f(t, kind, mine):\n"
        "    for _label, rule in RULES:\n"
        "        re.search(rule, t)\n"                                   # 12：列表里每项的第 2 个
        "    return A.sub('', t), B.match(t), any(re.fullmatch(p, t) for p in KINDS[kind]), re.search(mine, t)\n", encoding="utf-8")   # 13：字典里的；参数不算
    got = [(it["line"], it["pattern"], it["bytes"], it["hows"]) for it in extract(str(tmp_path))]
    assert got == [(3, r"\s*\n", False, ["sub"]), (4, r"^[a-z]+\sx", False, ["match"]), (5, "<[^>]+>", True, ["search", "sub"]),
                   (12, "a+b", False, ["search"]), (12, "c+d", False, ["search"]), (13, "e+f", False, ["fullmatch"]), (13, "g+h", False, ["fullmatch"])]


def test_the_measuring_itself_catches_a_quadratic_one(tmp_path):
    """量法自己没坏：开头没锚住的 `\\s*\\n` 抓得到；系数小的平方（`<[^>]+>`，2 万字才 0.2 秒）靠放大那一步抓到，bytes 的也一样；
    线性的不误报；只 `.match` 的不按 search 量（按 search 量它是平方的）；卡死的（三次方）杀得掉、点得出名，后面的接着量。"""
    (tmp_path / "m.py").write_text(
        "import re\n"
        "A = re.compile(r'\\s*\\n')\n"
        "B = re.compile(r'[ \\t]*(`{3,}|~{3,})')\n"
        "C = re.compile(r'[ \\t]*(`{3,}|~{3,})')\n"
        "def f(t):\n"
        "    re.sub(r'<[^>]+>', '', t)\n"
        "    re.sub(r'(?<!\\s)\\s*\\n', '', t)\n"
        "    re.match(r'\\s*(.*?)\\s*\\((.*)\\)\\s*$', t)\n"
        "    re.sub(rb'<[^>]+>', b'', t)\n"
        "    return A.sub('', t), B.match(t), [C]\n", encoding="utf-8")
    items = _unique(extract(str(tmp_path)))
    assert [(it["line"], it["hows"]) for it in items] == [(2, ["sub"]), (3, ["match"]), (4, ["search", "sub"]), (6, ["sub"]), (7, ["sub"]), (8, ["match"]), (9, ["sub"])]
    slow = {it["line"]: why for why, it in slow_ones(items, measure(items, big=60_000, stuck=8))}
    assert set(slow) == {2, 4, 6, 8, 9}, slow
    assert "进程已结束" in slow[8] and all("60000 字" in slow[n] or "进程已结束" in slow[n] for n in (6, 9)), slow


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        _worker(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5]), float(sys.argv[6]), sys.argv[7] == "1")
    elif sys.argv[1:2] == ["--report"]:
        size = int(sys.argv[2]) if len(sys.argv) > 2 else SIZE
        found = _unique(extract(sys.argv[3] if len(sys.argv) > 3 else SRC))
        began = time.monotonic()
        got = measure(found, size=size, big=size * 5, total=3600, full=True)
        rows = sorted(((r.get("took", 999 if "stuck" in r else -1), i) for i, r in got.items()), reverse=True)
        print(f"{len(found)} 个不同的正则，量了 {time.monotonic() - began:.0f} 秒；超过 {LIMIT} 秒或超时的 {len(slow_ones(found, got))} 个；"
              f"量不了的 {sum('skip' in r for r in got.values())} 个")
        for took, i in rows:
            r, it = got[i], found[i]
            if took >= 0.02 or "skip" in r:
                head = "超时" if "stuck" in r else "量不了" if "skip" in r else f"{took:.2f}s"
                print(f'{head:>7} {r.get("how", ""):9} {str(r.get("n", "")):>6} {r.get("text", r.get("skip", "")):12} [{",".join(it["hows"])}] {", ".join(it["where"][:3])}\n          {it["pattern"][:200]!r}')
