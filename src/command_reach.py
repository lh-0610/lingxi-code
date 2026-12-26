"""一条命令会不会动 Git、发到外面、删东西、改这台电脑：没人看着时（unattended.py）跑命令前看一遍。

拆开看真正跑的是哪个程序、哪个子命令，不在整串文字里找坏词：找坏词两头不讨好——`git "commit"`、交给 `python -` 的脚本里的
`git push` 漏过去，`git log -- src/push.py`、`dotnet build -c Release` 却被拦下（2026-12-26 两轮审查实测）。
- **Git 只放行认得的只读用法**，不认得的一律算会改。别的工具反过来：认得出是往外发、删、改系统的才拦。
- 标准输入、脚本文件、`cmd /c "…"`、`bash -c "…"`、`{ … }` 里面的也看。
- **拦不全，也不求全**：脚本里自己删文件、发请求、拼出来的命令，`npm run 某某` 背后做什么，都看不出来。拦的是模型平常会写的写法；
  所以界面上写明「只交给信得过的活」。改规则时两边都要跑：scripts/test_command_reach.py 里有两百来条平常的命令，一条都不该拦。
"""
import os
import re
from bisect import bisect_left

from .permission_modes import _CD_COMMANDS, _GIT_VALUE_OPTIONS, _SCRIPT_SCAN_MAX, _follow_dir, _script_source, _split_segments, _stdin_script, _unwrap

GIT, OUT, GONE, SYSTEM, HIDDEN, HOOKS = ("没有人看着，Git 只能看", "会发到外面，收不回来", "删掉的找不回来", "会动到这台电脑的设置或别的程序", "看不出它要跑什么",
                                         "这里面的钩子、设置写了就会自己跑起来")
_DEPTH, _TRIES = 5, 3000                         # 套几层；「从每个词起都看看」一共看多少次：env env env … 会翻着倍地涨
_TO = "\x01"                                     # 这个词是写进去的文件
_EXTS = (".exe", ".cmd", ".bat", ".com", ".ps1")


def why_not(command: str, stdin: str = "", cwd: str = "", root: str = "") -> str:
    """不能在没人看着时跑的原因；能跑返回空串。root：项目根，判断写到哪儿时用。"""
    cwd = cwd or os.getcwd()
    look = _Look(root or cwd)
    try:
        # 认不出标准输入是交给谁的（笔记本里的代码也走这里）：照脚本看一遍
        return look.line(command, stdin, cwd, "cmd", 0) or (_code(stdin) if stdin else "")
    except RecursionError:                                                       # time time time …
        return HIDDEN


# ── 拆开 ─────────────────────────────────────────────────

def _outside_quotes(text, quotes, swap) -> str:
    """只换引号外面的字。swap：{原来的字: 换成什么}。"""
    out, quote = [], ""
    for c in text:
        if quote:
            quote = "" if c == quote else quote
        elif c in quotes:
            quote = c
        elif c in swap:
            c = swap[c]
        out.append(c)
    return "".join(out)


def _braces(text) -> str:
    """bash 单独站着的花括号是分隔：deploy() { git push; }。${x}、a{b,c}、find 的 {} 不是。"""
    out, quote = [], ""
    for i, c in enumerate(text):
        before, after = text[i - 1:i], text[i + 1:i + 2]
        if quote:
            quote = "" if c == quote else quote
        elif c in "\"'":
            quote = c
        elif c == "{" and (not before or before in " \t\n;)&|") and after in (" ", "\t", "\n") or c == "}" and (not before or before in " \t\n;") and (not after or after in " \t\n;)&|"):
            c = "&"
        out.append(c)
    return "".join(out)


_SHELLS = frozenset("bash sh zsh dash ksh".split())
_CODERS = frozenset("python node ruby perl php deno bun".split())


def _heredocs(text) -> tuple[str, list]:
    """bash 的 <<EOF：(剩下的命令, 交给 python 这些的代码)。交给 bash 的留着当命令看，别的（cat、tee、git commit -F -）只是字，去掉；
    没加引号的，字里面的 $( ) 和反引号照样会跑，留下。一行一行找，不用一条正则从头吃到尾：一行几万字的脚本会按长度的平方变慢，正则跑的时候整个程序都动不了。"""
    if "<<" not in text:
        return text, []
    lines, out, codes, where, i = text.split("\n"), [], [], {}, 0
    for n, ln in enumerate(lines):
        where.setdefault(ln.strip(), []).append(n)
    while i < len(lines):
        line, i = lines[i], i + 1
        out.append(line)
        m = re.search(r"(?<!<)<<(?!<)-?[ \t]*(['\"\\]?)([A-Za-z_]\w*)", line)
        ends = where.get(m[2], ()) if m else ()
        at = bisect_left(ends, i)
        if at == len(ends):
            continue
        body, i = lines[i:ends[at]], ends[at] + 1
        words = {_name(w) for w in re.split(r"[\s|;&()]+", re.split(r"\|\||&&|;", line[:m.start()])[-1] + " " + line[m.end():]) if w}
        if words & _SHELLS:
            out += body
        elif words & _CODERS:
            codes.append("\n".join(body))
        elif not m[1]:
            out += re.findall(r"\$\([^()\n]*\)|`[^`\n]*`", "\n".join(body))
    return "\n".join(out), codes


def _mark_writes(text, quotes) -> str:
    """引号外的 > 文件、>> 文件 变成一个带记号的词（_split_segments 会把重定向丢掉）；2>&1 去掉。"""
    text = _outside_quotes(text, quotes, {">": "\0"})
    text = re.sub(r"(?:(?<!\S)[\d*])?\0+&\s*\d", " ", text)
    return re.sub(r"(?:(?<!\S)[\d*])?\0+\s*", " " + _TO, text)


def _name(word) -> str:
    """程序名：去掉路径、扩展名、粘着的引号和括号。"""
    name = os.path.basename(word.replace("/", os.sep).lstrip("({@").strip("'\"")).lower()
    name = next((name[:-len(e)] for e in _EXTS if name.endswith(e)), name)
    return "python" if re.fullmatch(r"python[\d.]*w?|pyw?", name) else name


def _positionals(args, valued=()) -> list:
    """去掉选项。valued：后面单独跟一个值的那些选项，值也去掉。"""
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a.startswith("-") and a != "-":
            skip = a in valued
        else:
            out.append(a)
    return out


class _Look:
    def __init__(self, root):
        self.root, self.tries, self.own = root, 0, set()                         # own：脚本自己定义的函数名

    def line(self, text, stdin, cwd, lang, depth, strict=True) -> str:
        """一段命令行。strict：用户命令行上写的（看不出跑什么就不让）；脚本文件里的变量太常见，看不出就算了。"""
        if depth > _DEPTH:
            return HIDDEN
        quotes = '"' if lang == "cmd" else "\"'"
        if lang == "cmd":
            text = re.sub(r"\^(.)", r"\1", text, flags=re.S)                     # g^it、git ^commit
            for _quote, inner in re.findall(r"\bin\s*\(\s*(['`])(.*?)\1\s*\)", text, re.I):          # for /f %i in ('git push') do；usebackq 用反引号
                if why := self.line(inner, "", cwd, "cmd", depth + 1, strict):
                    return why
            text = re.sub(r"\bin\s*\([^)]*\)", " ", text, flags=re.I)
        else:
            text = text.replace("`\n" if lang == "ps1" else "\\\n", " ")
            text = text.replace("`", "") if lang == "ps1" else text
            if lang == "ps1" and re.search(r"\[(?:System\.)?Environment\]::SetEnvironmentVariable\([^)]*['\"]?(?:User|Machine)\b", text, re.I):
                return SYSTEM
            if lang == "ps1" and re.search(r"\.Upload(?:String|File|Data|Values)(?:Async|TaskAsync)?\(", text, re.I):
                return OUT
            if lang == "sh":
                text, codes = _heredocs(text)
                if why := next((why for c in codes if (why := _code(c))), "") or (HIDDEN if re.search(r"(?:\b(?:ba|z)?sh|\bsource|\s\.)\s+<\(\s*(?:curl|wget)\b", text) else ""):
                    return why
            self.own |= {n.lower() for n in re.findall(r"^[ \t]*(?:function[ \t]+)?([\w-]+)[ \t]*\(\)|^[ \t]*function[ \t]+([\w-]+)", text, re.M | re.I) for n in n if n}
            if lang == "ps1" and strict and re.search(r"(?:^|[;{(|\n])[^\S\n]*[&.]\s*[($]", text):     # & $g commit
                return HIDDEN
            for inner in re.findall(r"\$\(([^()]*)\)", text) + (re.findall(r"`([^`]*)`", text) if lang == "sh" else []):          # 双引号里的 $( )
                if why := self.line(inner, "", cwd, lang, depth + 1, strict):
                    return why
        text = "\n".join(ln for ln in text.splitlines() if not re.match(r"\s*(?:#|::|@?rem\b)", ln, re.I))
        text = _mark_writes(text, quotes)
        # 括号、花括号当成分隔：(git push)、if (…) { git push }。; 在 cmd 里只是空格
        text = _outside_quotes(text, quotes, {**dict.fromkeys("(){}\n", "&"), **({";": " "} if lang == "cmd" else {})}) if lang != "sh" else _outside_quotes(
            _braces(text), quotes, dict.fromkeys("()\n", "&"))
        before = None
        for words, infile, piped in _split_segments(text, quotes) or _split_segments(text, "") or []:
            if any(w.startswith(_TO) and self.writes_hooks(w[1:], cwd) for w in words):
                return HOOKS
            words = [w for w in words if w and not w.startswith(_TO)]
            if not words:
                continue
            why, cwd = self.segment(words, stdin, cwd, lang, infile, before if piped else None, depth, strict)
            if why:
                return why
            before = words
        return ""

    def segment(self, words, stdin, cwd, lang, infile, before, depth, strict):
        spent, self.tries = self.tries, 0
        try:
            return self.one(words, stdin, cwd, lang, infile, before, depth, strict)
        finally:
            self.tries += spent

    def one(self, words, stdin, cwd, lang, infile, before, depth, strict):
        while lang == "ps1" and len(words) > 2 and words[0].startswith(("$", "[")) and words[1] in ("=", "+="):          # $r = .\rel.bat
            words, strict = words[2:], False
        if words[0] in (".", "source") and lang != "cmd" and len(words) > 1:     # . ./rel.sh：在这里面跑它
            return self.file(words[1], cwd, lang, depth), cwd
        if glued := re.fullmatch(r"(cmd(?:\.exe)?)(/[ck])(.*)", words[0], re.I):  # cmd/c git push
            words = [p for p in glued.groups() if p] + words[1:]
        elif lang == "cmd" and (glued := re.fullmatch(r"([a-z]+)([/,].*)", words[0], re.I)) and _name(glued[1]) in _ALWAYS[0][0]:          # del/q a.txt、rd/s/q src
            words = [glued[1], glued[2], *words[1:]]
        if _name(words[0]) == "cmd":                                             # cmd /cgit push
            words = [p for w in words for p in ((w[:2], w[2:]) if re.match(r"/[ck]\S", w, re.I) else (w,))]
        started = _name(words[0]) == "start" and lang == "cmd"
        seg, at, nested = _unwrap(words, cwd)
        if nested:
            return self.line(nested, stdin, at, "cmd", depth + 1, strict), cwd
        if not seg:
            return "", cwd
        if len(seg) < len(words) and _name(seg[0]) == "cmd" and any(a.lower() in ("/c", "/k") for a in seg):          # 一层套一层的 cmd /c
            return self.line(" ".join(seg), stdin, at, "cmd", depth + 1, strict), cwd
        why = self.program(seg, at, lang, depth, strict, True) or self.script(seg, stdin, at, infile, before, depth)
        if not why and started:
            why = self.opens(seg) or (self.program(seg[1:], at, lang, depth, False) if len(seg) > 1 else "")          # start "标题" git push
        if _name(seg[0]) in _CD_COMMANDS and len(seg) > 1:
            cwd = _follow_dir(cwd, seg[-1])
        return why, cwd

    def file(self, path, cwd, lang, depth) -> str:
        """跑（或者 source）一个脚本文件。没有这个文件就没什么可看的。lang：认不出扩展名时当什么看。"""
        full = os.path.join(cwd, path.strip("'\""))
        if "$" in path or not os.path.isfile(full):
            return ""
        ext = os.path.splitext(full)[1].lower()
        lang = {".bat": "cmd", ".cmd": "cmd", ".ps1": "ps1", ".sh": "sh"}.get(ext, "code" if ext in _CODE_FILES else lang)
        text = _read(full, _BIG if lang == "code" else _BIG // 8)
        if text is None:
            return HIDDEN
        return _code(text) if lang == "code" else self.line(text, "", cwd, lang, depth + 1, False)

    def script(self, seg, stdin, cwd, infile, before, depth) -> str:
        """这一段跑的是脚本：看脚本里写了什么。"""
        name = _name(seg[0])
        if name == "cmd":                                                        # 没带 /c 的 cmd：命令从标准输入来
            text = _stdin_script("cmd", stdin, cwd, infile, before)[0]
            return HIDDEN if text is None else self.line(text, "", cwd, "cmd", depth + 1, False) if text else ""
        if name in ("python", "zsh", "dash", "ksh"):
            seg = ["python" if name == "python" else "bash", *seg[1:]]
        elif not os.path.splitext(seg[0])[1]:                                    # .\rel 跑的是 rel.bat
            seg = [next((seg[0] + e for e in (".bat", ".cmd") if os.path.isfile(os.path.join(cwd, seg[0] + e))), seg[0]), *seg[1:]]
        source, lang, inline = _script_source(seg, stdin, cwd, infile, before)
        if source is None:
            return HIDDEN
        if not inline and len(source) >= _SCRIPT_SCAN_MAX:                       # 只读了开头那一截
            whole = next((a for a in seg if os.path.splitext(a)[1] and os.path.isfile(os.path.join(cwd, a))), "")
            return self.file(whole, cwd, lang, depth) if whole else HIDDEN
        if lang not in ("cmd", "ps1", "sh"):
            return _code(source) if source else ""
        source = source.strip()
        if inline and len(source) > 1 and source[0] == source[-1] == "'":        # bash -c 'git push'：cmd 不认单引号，还粘在上面
            source = source[1:-1]
        return self.line(source, "", cwd, lang, depth + 1, inline) if source else ""

    # ── 是哪个程序 ──

    def program(self, seg, cwd, lang, depth, strict=False, sure=False) -> str:
        """strict：名字里有变量、看不出是哪个程序就不让。sure：这个位置肯定是程序名，不是猜的——不认识的程序也看它的子命令。"""
        while seg and re.match(r"\w+\+?=", seg[0]):                               # GIT_DIR=x git push
            seg = seg[1:]
        if seg and seg[0].startswith(("$", "[")) and lang == "ps1":               # $x -replace …、$x.Foo( 不是在跑程序
            return ""
        if not seg:
            return ""
        name, args = _name(seg[0]), [a.strip("'") if lang == "cmd" else a for a in seg[1:]]
        if strict and re.search(r"%\w+%|![\w]+!|^\$", name):
            return HIDDEN
        low = [a.lower() for a in args]
        if len(low) == 1 and low[0] in ("--version", "-v", "version", "--help", "-h", "help", "/?", "/help"):
            return ""
        again = lambda rest: self.start(rest, cwd, lang, depth)         # noqa: E731
        if name == "if":
            if lang != "cmd":
                return again(args)
            at = next((i for i, a in enumerate(args[:4]) if a.endswith("==")), -1)          # "%CI%"=="" git push：空的那个词没了，少跳一个再看
            return again(_after_if(args)) or (self.known(args[at + 1:], cwd, lang, depth) if at >= 0 else "")
        if name in ("for", "foreach", "case", "select", "read", "function"):     # for push in …：后面跟的是变量名
            return again(args[low.index("do") + 1:]) if "do" in low else ""
        if name == "wsl" and "--unregister" in low:
            return GONE
        if name in ("do", "then", "else", "elif", "while", "until", "not", "!", "time", "nohup", "winpty", "wsl", "busybox", "command", "exec", "call", "return", "try", "catch",
                    "finally", "measure-command", "invoke-command", "foreach-object", "where-object", "where", "%", "?", "nice", "caffeinate", "setsid", "ionice", "chronic", "doas"):
            return again(_positionals_from(args, ("-n", "-d", "--distribution", "-u", "--user", "--cd")) if name in ("nice", "wsl") else args)
        if name in ("env", "xargs", "timeout", "parallel", "watch", "cross-env", "sudo-prompt", "stdbuf", "dotenv", "conda", "mamba", "pipenv", "rye", "bundle", "flock", "watchexec", "entr", "gsudo"):
            return self.anywhere(args, cwd, lang, depth)
        if name in ("iex", "invoke-expression") and (not args or args[0].startswith("$")):          # irm … | iex、iex $x：看不到要跑的是什么
            return HIDDEN
        if name in ("iex", "invoke-expression", "eval"):
            return self.line(" ".join(args).strip("'\""), "", cwd, lang, depth + 1, False)
        if name in ("perl", "ruby", "php", "lua"):
            return _code(" ".join(args)) or next((why for a in args if (why := self.file(a, cwd, "code", depth))), "")
        if name in _TS_RUNNERS:                                                  # npx tsx r.ts、bun r.ts
            if why := next((why for a in args if os.path.splitext(a)[1].lower() in _CODE_FILES and (why := self.file(a, cwd, "code", depth))), ""):
                return why
            if name != "bun":
                return _code(" ".join(args))
        if name in ("start-process", "saps", "start", "explorer", "rundll32", "open", "xdg-open", "msedge", "chrome", "firefox", "mshta"):
            return self.opens(args) or self.anywhere([p for a in args for p in re.split(r"[,'\"\s]+", a) if p] if name in ("start-process", "saps") else args, cwd, lang, depth)
        if name == "python":
            if os.path.basename(next((a for a in args if not a.startswith("-")), "")).lower() == "setup.py" and {"upload", "register"} & set(low):
                return OUT
            return again(args[args.index("-m") + 1:]) if "-m" in args[:-1] else ""         # python -m twine upload
        if name in ("npx", "pnpx", "bunx", "uvx", "pipx"):
            rest = _positionals_from(args, ("-p", "--package", "-c", "--from", "--with"))
            return again(rest[1:] if name == "pipx" and rest[:1] == ["run"] else rest)
        if name in _TOOLS:
            return self.tool(name, args, cwd, lang, depth)
        if name == "git":
            return "" if _git_reads(args) else GIT
        if name in ("gh", "glab"):
            return "" if _gh_reads(args) else OUT
        if name in ("curl", "wget", "iwr", "irm", "invoke-webrequest", "invoke-restmethod", "start-bitstransfer", "http", "https", "xh"):
            return OUT if _sends(name, args) and not _only_here(args) else HOOKS if self.into(args, cwd) else ""
        if name in _INTO and (name != "sed" or any(a.startswith(("-i", "--in-place")) for a in args)):
            return HOOKS if self.into(args, cwd) else ""
        if name in _COPIERS:
            return self.copies(name, args, cwd)
        if name == "find":                                                       # Unix 的；Windows 的 find 没有这些选项
            at = next((i for i, a in enumerate(low) if a in ("-exec", "-execdir", "-ok")), None)
            return GONE if "-delete" in low else again(args[at + 1:]) if at is not None else ""
        if name in ("run-s", "run-p", "npm-run-all"):
            return OUT if any(_sending_name(a) for a in low) else ""
        if name in ("forfiles", "concurrently", "hyperfine", "cross-env-shell"):
            return next((why for a in args if " " in a and (why := self.line(a, "", cwd, "cmd", depth + 1, False))), "")
        if seg[0].lower().endswith((".bat", ".cmd", ".ps1")):                    # 自己的脚本叫 format.bat
            return ""
        if name in _SYSTEM_READS:
            return "" if _SYSTEM_READS[name](low) else SYSTEM
        if name in _DATA:                                                        # 库里的东西：删了没有备份就没了
            return GONE if any(re.search(p, " ".join(low)) for p in _DATA[name]) else ""
        if name == "electron-builder" and any(a in ("--publish", "-p") and low[i + 1:i + 2] != ["never"] or re.match(r"(?:--publish|-p)=(?!never)", a) for i, a in enumerate(low)):
            return OUT
        if name in _FAR:
            return "" if _FAR[name](low) else OUT
        if why := next((why for names, why in _ALWAYS if name in names), ""):
            return "" if why in (OUT, GIT) and {"--dry-run", "--help", "-h"} & set(low) else why
        # 不认识的程序：子命令是 publish / deploy 这种的也不让。后面跟的是文件、是字的那些（_PLAIN）、脚本自己的函数不算
        return OUT if sure and low[:1] and low[0] in _SENDS - {"ship", "release"} and name not in _PLAIN and name not in self.own and not {"--dry-run", "--help", "-h"} & set(low) else ""

    def known(self, seg, cwd, lang, depth) -> str:
        """也许这里才是程序名：认得出来的才算，看不出的不拦。"""
        why = self.start(seg, cwd, lang, depth)
        return "" if why == HIDDEN else why

    def start(self, seg, cwd, lang, depth) -> str:
        """夹在别的命令里跑起来的：time bash -c "git push"。"""
        return (self.program(seg, cwd, lang, depth, False, True) or self.script(seg, "", cwd, "", None, depth)) if seg else ""

    def anywhere(self, args, cwd, lang, depth) -> str:
        """真正要跑的在后面某处，前面几个选项有没有带值说不准：从每个词起都看看。"""
        first = next((i for i, a in enumerate(args) if not a.startswith("-") and not re.match(r"[\d.]+[a-z]?$|\w+=", a)), -1)          # timeout 60 sam deploy
        for i, a in enumerate(args):
            self.tries += 1
            if self.tries > _TRIES:
                return HIDDEN
            ext = os.path.splitext(a)[1].lower()
            if ext and (ext in _CODE_FILES or ext in (".sh", ".bat", ".cmd", ".ps1")) and (why := self.file(a, cwd, lang, depth)):          # uv run rel.py
                return why
            look = self.start if _name(a) in ("bash", "sh", "powershell", "pwsh", "cmd", "python", "node") else self.program
            if not a.startswith("-") and (why := look(args[i:], cwd, lang, depth) or (self.program(args[i:], cwd, lang, depth, False, True) if i == first else "")):
                return why
        return ""

    def tool(self, name, args, cwd, lang, depth) -> str:
        """有子命令的工具：先找到是哪个子命令，再看它。"""
        spec = _TOOLS[name]
        words = _positionals(args, spec.get("valued", ()))
        verb = next((w.lower() for w in words if w.lower() in spec["knows"]), "")
        rest = words[[w.lower() for w in words].index(verb) + 1:] if verb else words
        if verb in spec.get("runs", ()):                                         # uv run、npm exec：后面是另一个程序
            tail = args[[a.lower() for a in args].index(verb) + 1:]
            return self.anywhere(tail, cwd, lang, depth)
        if name == "yarn" and verb == "npm":                                     # yarn 2 以后的 yarn npm publish
            return self.tool("npm", rest, cwd, lang, depth)
        if name == "yarn" and verb == "workspace":
            return self.tool("yarn", args[[a.lower() for a in args].index(verb) + 2:], cwd, lang, depth)
        if name == "yarn" and verb == "workspaces" and "npm" in args:            # yarn workspaces foreach -A npm publish
            return self.tool("yarn", args[args.index("npm"):], cwd, lang, depth)
        node = name in ("npm", "pnpm", "yarn", "bun")
        if node and ({"-g", "--global"} & set(args) and verb in ("install", "i", "add", "uninstall", "un", "remove", "rm", "update", "up", "link") or name == "yarn" and "global" in args[:1]):
            return SYSTEM
        if node:
            if verb == "version" and (rest or any(a.startswith(("--patch", "--minor", "--major", "--new-version", "--pre")) for a in args)) and "--no-git-tag-version" not in args:
                return GIT                                                       # 会提交、打标签
        if verb in spec.get("scripts", ()) or not verb and spec.get("shorthand"):          # npm run X、yarn X：看名字
            if rest and _sending_name(rest[0].lower()):
                return OUT
            return OUT if not verb and self.program(rest, cwd, lang, depth) == OUT else ""          # yarn semantic-release
        if "--push" in args:
            return OUT
        if verb in ("volume", "system") and spec.get("groups") and {"rm", "remove", "prune"} & set(rest[:1]) or (verb == "down" or "down" in rest[:1]) and spec in _COMPOSE and {"-v", "--volumes"} & set(args):
            return GONE                                                          # 数据库的数据都在卷里
        if verb in spec.get("groups", ()):                                       # docker image push、dotnet nuget push
            return OUT if next((w.lower() for w in rest if w.lower() in _GROUP_VERBS), "") in _SENDS else ""
        if spec.get("goals"):                                                    # mvn deploy、gradle :app:publish、make deploy
            if any(re.fullmatch(r"db:(?:drop|reset|schema:load)(?::.*)?", w.lower()) for w in words):
                return GONE
            if any(spec["goals"](w.lower()) for w in words):
                return OUT
        if verb in spec["sends"] and not (verb == "dist-tag" and rest[:1] in (["ls"], ["list"], [])):
            return "" if "--dry-run" in args else OUT
        return ""

    def opens(self, args) -> str:
        """拿浏览器打开一个外面的网址。"""
        return OUT if any("://" in a for a in args) and not _only_here(args) else ""

    # ── 写到哪儿 ──

    def writes_hooks(self, target, cwd) -> bool:
        from .unattended import runs_by_itself
        if re.search(r"[\\/]\.(?:git|claude|husky|lingxi)(?:[\\/]|$)", target):       # %USERPROFILE%\.claude\…：前面是什么不用知道
            return "%" in target or "$" in target or runs_by_itself(os.path.join(cwd, target.strip("'\"")), self.root)
        return bool(target) and "%" not in target and runs_by_itself(os.path.join(cwd, target.strip("'\"")), self.root)

    def into(self, args, cwd) -> bool:
        """curl -o .git/hooks/x、-O.git/…、dd of=.git/…：输出写在选项里的。"""
        return any(self.writes_hooks(t, cwd) for a in args for t in (a, re.sub(r"^(?:--?[\w-]+[=:]|-[a-zA-Z](?=[.\w])|of=)", "", a)))

    def copies(self, name, args, cwd) -> str:
        """复制、移动、改名、写内容：只看目标。"""
        low = [a.lower() for a in args]
        if name == "robocopy" and {"/mir", "/purge"} & set(low):
            return GONE
        plain = [a for a in args if not a.startswith("-") and not re.fullmatch(r"/[a-z]+(?::\S*)?", a, re.I)]
        named = [args[i + 1] for i, a in enumerate(low[:-1]) if a in ("-destination", "-path", "-literalpath", "-filepath", "-target", "-t", "--target-directory", "-newname")]
        if name in ("copy-item", "move-item", "rename-item"):
            named = [args[i + 1] for i, a in enumerate(low[:-1]) if a in ("-destination", "-newname")]
        where = {"robocopy": plain[1:2], "mklink": plain, "ln": plain}.get(name, plain if name in _WRITERS else plain[-1:] if len(plain) > 1 else [])
        return HOOKS if any(self.writes_hooks(t, cwd) for t in [*named, *where]) else ""


def _positionals_from(args, valued) -> list:
    """去掉打头的选项，后面的原样留着。"""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in valued else 1
    return args[i:]


def _after_if(args) -> list:
    """cmd 的 if 后面真正要跑的那段。"""
    args = _positionals_from([a for a in args if a.lower() != "/i"], ())
    while args and args[0].lower() == "not":
        args = args[1:]
    if not args:
        return []
    if args[0].lower() in ("exist", "defined", "errorlevel", "cmdextversion"):
        return args[2:]
    return args[1:] if "==" in args[0] and not args[0].endswith("==") else args[2:] if args[0].endswith("==") or args[1:2] and args[1].startswith("==") and args[1] != "==" else args[3:]


def _read(path, most) -> str | None:
    """整个脚本文件。太大的看不过来。"""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read(most + 1)
    except OSError:
        return None
    return None if len(text) > most else text


# ── 各种工具 ──────────────────────────────────────────────

_BIG = 8_000_000
_CODE_FILES = frozenset((".py", ".pyw", ".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".tsx", ".jsx", ".rb", ".pl", ".php", ".lua"))
_TS_RUNNERS = frozenset("tsx ts-node ts-node-esm deno bun nodemon electron coffee".split())
# 后面跟的是字、文件、目录，不是子命令
_PLAIN = frozenset("""echo printf cd chdir pushd popd dir ls ll cat type more less head tail sort uniq wc cut tr sed awk gawk grep egrep rg findstr find where which whoami mkdir md test [ [[ set export unset
    title color cls clear pause sleep tar zip unzip 7z gzip gunzip jq yq tree stat file du df diff fc cmp basename dirname realpath readlink seq date hostname ver chcp help man info alias local declare readonly let
    pytest py.test eslint prettier tsc vitest jest mocha ruff black isort mypy flake8 pylint pyright code cursor vim nano notepad write-output write-host write-error get-childitem gci get-content gc get-item test-path
    select-object where-object sort-object measure-object select-string sls set-location sl push-location pop-location new-variable join-path split-path resolve-path cp mv ln touch chmod chown source fd ag ack bat eza exa lsd nl od xxd md5sum sha256sum tokei cloc scc ctags pandoc ffmpeg magick convert act adb shellcheck shfmt
    stylua markdownlint cspell codespell typos sqlfluff yamllint hadolint golangci-lint gofmt goimports swiftlint ktlint phpcs phpstan rubocop biome oxlint stylelint cmake ninja meson javac dot log usage step run info warn error die""".split())
_SENDS = frozenset("publish push deploy release upload unpublish deprecate yank ship".split())
_GROUP_VERBS = frozenset("push delete pull up down exec run build logs ps ls list start stop restart config create rm inspect tag prune save load imagetools bake locals add remove publish get upgrade outdated deps cache global".split())
_NODE = {"knows": frozenset("""install i ci add run run-script test t tst start stop restart ls list uninstall un remove rm r update up upgrade outdated audit view info show init create link unlink
    pack prune rebuild config c get set cache root bin prefix explain why fund search version help dedupe doctor ping query exec x dlx workspace workspaces npm node import store setup env self-update
    version publish unpublish deprecate dist-tag owner access team token login adduser logout hook org profile""".split()),
         "sends": frozenset("publish unpublish deprecate dist-tag owner access team token login adduser logout hook org profile".split()), "scripts": ("run", "run-script"),
         "runs": ("exec", "x", "dlx"), "valued": ("-C", "--prefix", "--filter", "-F", "--cwd", "-w", "--workspace", "--registry")}
_PY = {"knows": frozenset("build run install add remove lock sync update show check config env export init new version python tool pip venv tree cache self shell test fmt publish upload".split()),
       "sends": ("publish", "upload"), "runs": ("run",), "valued": ("-C", "--directory", "--project", "-r", "--repository")}
_DOCKER = {"knows": frozenset("""build run exec ps images pull logs stop start restart rm rmi inspect cp create attach top stats events diff port rename update wait kill info version system volume
    network context history save load tag commit export import search push login logout image manifest compose buildx builder container up down config ls""".split()),
           "sends": ("push", "login", "logout"), "groups": ("image", "manifest", "compose", "buildx"), "valued": ("-f", "--file", "-c", "--context", "-H", "--host", "-p", "--project-name", "--env-file")}


def _gradle_goal(w) -> bool:
    last = w.rpartition(":")[2]
    return last.startswith(("publish", "upload")) and not last.endswith("local") or last in ("release", "deploy")


_GRADLE = {"knows": (), "sends": (), "goals": _gradle_goal, "valued": ("-p", "-b", "-c", "-x", "--tests", "--exclude-task", "--project-dir", "--console")}
_MVN = {"knows": (), "sends": (), "goals": lambda w: w in ("deploy", "site-deploy") or w.startswith(("deploy:", "release:", "nexus-staging:")),
        "valued": ("-P", "-f", "-pl", "-s", "-gs", "-rf", "-t", "-T", "--file", "--projects", "--settings", "--activate-profiles")}


def _sending_name(name) -> bool:
    """脚本、目标的名字像不像往外发的：deploy、deploy:prod、prod-deploy。build:release、deploy:dry 不算。"""
    parts = re.split(r"[:_.-]", name)
    if parts[0] in ("lint", "test", "check", "format", "typecheck", "validate", "verify", "mock", "dev", "start"):
        return False
    return "gh-pages" in name or (parts[0] in _SENDS or bool({"publish", "deploy", "upload"} & set(parts))) and not {"dry", "dryrun", "local", "check", "test"} & set(parts)


_COMPOSE = (_DOCKER,)
_TARGETS = {"knows": (), "sends": (), "goals": lambda w: _sending_name(w) and w != "release", "valued": ("-C", "-f", "-j", "--directory", "--file")}


def _verbs(sends, others="", **more):
    return {"knows": frozenset([*sends.split(), *others.split()]), "sends": tuple(sends.split()), **more}


_TOOLS = {
    "npm": _NODE, "pnpm": {**_NODE, "shorthand": True}, "yarn": {**_NODE, "shorthand": True, "scripts": ("run",)}, "bun": {**_NODE, "shorthand": True},
    "poetry": _PY, "uv": _PY, "hatch": _PY, "flit": _PY, "pdm": _PY, "docker": _DOCKER, "podman": _DOCKER, "nerdctl": _DOCKER, "docker-compose": _DOCKER,
    "cargo": _verbs("publish yank owner login logout release", "build test run check clippy fmt doc bench add remove update tree metadata install uninstall clean new init fetch vendor fix search nextest expand"),
    "twine": _verbs("upload register", "check"), "dotnet": _verbs("", "nuget build test run restore publish pack add remove new tool sln clean watch format", groups=("nuget",)),
    "nuget": _verbs("push delete setapikey", "restore install pack list locals"), "gem": _verbs("push yank owner signin", "install build list update uninstall env"),
    "mkdocs": _verbs("gh-deploy", "build serve new"), "supabase": _verbs("login link", "db start stop status gen migration init functions", groups=("db", "functions")), "helm": _verbs("push install upgrade uninstall rollback delete", "template lint list ls show search dependency package status get history repo pull create test"),
    "lerna": _verbs("publish version", "run exec bootstrap list changed diff clean", scripts=("run",)), "nx": {**_verbs("release", "run build test lint affected graph serve run-many"), "goals": lambda w: _sending_name(w.rpartition(":")[2]) and w != "release"},
    "turbo": {**_verbs("login link", "run build test lint prune daemon"), "goals": lambda w: _sending_name(w.rpartition(":")[2])},
    "cdk": _verbs("deploy destroy bootstrap import", "synth synthesize diff list ls init doctor docs watch"), "flutter": _verbs("", "pub build run test analyze clean doctor create devices", groups=("pub",)),
    "dart": _verbs("", "pub run test analyze format fix compile create", groups=("pub",)),
    "changeset": _verbs("publish tag", "add version status init"), "vsce": _verbs("publish unpublish login", "package ls"), "ovsx": _verbs("publish", "get"),
    "hg": _verbs("push commit ci merge update up tag strip rebase", "status st log diff branch branches id heads cat"),
    "svn": _verbs("commit ci delete rm mkdir import copy cp move mv merge switch revert update up", "status st log diff info list ls cat blame"),
    "mvn": _MVN, "mvnw": _MVN, "gradle": _GRADLE, "gradlew": _GRADLE, "sbt": _GRADLE, "make": _TARGETS, "gmake": _TARGETS, "just": _TARGETS, "task": _TARGETS, "invoke": _TARGETS, "fab": _TARGETS,
    "rake": {**_TARGETS, "goals": _sending_name}, "rails": {**_TARGETS, "goals": lambda w: False}, "lein": _verbs("deploy release", "test run compile uberjar"),
    "mix": {**_TARGETS, "goals": lambda w: w in ("hex.publish", "deploy")},
}
_ALWAYS = (
    (frozenset("del erase rd rmdir rm remove-item ri unlink shred rimraf clear-recyclebin".split()), GONE),
    (frozenset("git-push git-commit hub git-gui gitk tortoisegitproc bumpversion bump2version bump-my-version standard-version commit-and-tag-version".split()), GIT),
    (frozenset("""scp sftp ftp tftp rsync telnet nc ncat plink pscp psftp winscp semantic-release release-it np wrangler vercel netlify firebase firebase-tools heroku fly flyctl
        serverless sls eb gsutil ansible ansible-playbook cap surge gh-pages send-mailmessage bitsadmin ngrok localtunnel lt cloudflared sst eas eas-cli railway fastlane s3cmd s5cmd azcopy skopeo""".split()), OUT),
    (frozenset("""regedit regsvr32 setx bcdedit diskpart format shutdown takeown icacls runas sudo gpupdate msiexec at set-executionpolicy msg
        register-scheduledtask unregister-scheduledtask new-service set-service stop-service restart-service stop-computer restart-computer new-itemproperty set-itemproperty remove-itemproperty
        taskkill stop-process spps kill pkill killall wt clip set-clipboard install-module uninstall-module install-package
        sp spsv sasv new-localuser add-localgroupmember new-netfirewallrule set-mppreference add-mppreference disable-netadapter start-scheduledtask format-volume add-appxpackage""".split()), SYSTEM),
)
# 这些也有只看不改的用法
_SYSTEM_READS = {
    "schtasks": lambda a: not a or "/query" in a, "reg": lambda a: a[:1] in ([], ["query"], ["compare"]), "sc": lambda a: a[:1] in ([], ["query"], ["queryex"], ["qc"]),
    "net": lambda a: a[:1] in ([], ["statistics"], ["view"], ["config"], ["time"], ["help"]) or len(a) == 1, "netsh": lambda a: "show" in a,
    "wmic": lambda a: bool({"get", "list"} & set(a)) and not {"call", "delete", "set", "create"} & set(a), "service": lambda a: "--status-all" in a or a[1:] == ["status"],
    "attrib": lambda a: not any(re.match(r"[+-][a-z]", x) for x in a), "crontab": lambda a: a == ["-l"],
    "winget": lambda a: a[:1] in (["list"], ["search"], ["show"]), "choco": lambda a: a[:1] in (["list"], ["search"], ["info"], ["outdated"]), "scoop": lambda a: a[:1] in ([], ["list"], ["search"], ["info"], ["status"]),
    "systemctl": lambda a: _positionals(a)[:1] in (["status"], ["is-active"], ["is-enabled"], ["list-units"], ["show"]),
}
_SECRET_WORDS = re.compile(r"secret|password|token|credential|kubeconfig|access-key")
# 连着外面，但这些只是看
_FAR = {
    "ssh": lambda a: a in (["-v"], ["-V"]),
    "kubectl": lambda a: next((w for w in a if not w.startswith("-")), "") in ("get", "describe", "logs", "top", "explain", "version", "api-resources", "api-versions", "cluster-info", "diff", "help", "kustomize") and not _SECRET_WORDS.search(" ".join(a)),
    "terraform": lambda a: next((w for w in a if not w.startswith("-")), "") in ("plan", "fmt", "validate", "show", "version", "providers", "graph", "help", "output") or _positionals(a)[:2] in (["state", "list"], ["state", "show"], ["workspace", "list"], ["workspace", "show"]),
    "rclone": lambda a: _positionals(a)[:1] in (["ls"], ["lsd"], ["lsl"], ["lsf"], ["size"], ["about"], ["check"]), "goreleaser": lambda a: "--snapshot" in a or _positionals(a)[:1] == ["check"], "pulumi": lambda a: _positionals(a)[:1] in (["preview"], ["stack"], ["logs"]),
    "aws": lambda a: any(re.match(r"(?:ls|describe|list|get|help)(?:-|$)", w) for w in _positionals(a, ("--profile", "--region", "--output"))[1:2]) and not _SECRET_WORDS.search(" ".join(a)),
    "az": lambda a: _positionals(a)[-1:] in (["list"], ["show"], ["version"]) and not _SECRET_WORDS.search(" ".join(a)),
    "gcloud": lambda a: bool({"list", "describe", "version", "info"} & set(_positionals(a))) and not _SECRET_WORDS.search(" ".join(a)),
}
_DROPS = r"\bdrop\s+(?:table|database|schema|view|index|user|role|column|materialized)\b|\btruncate\s+(?:table\s+)?[\w.\"`]+|\bdelete\s+from\b"
_DATA = {
    "prisma": (r"\bmigrate reset\b", r"--(?:force-reset|accept-data-loss)\b"), "redis-cli": (r"\bflush(?:all|db)\b",), "dropdb": ("",), "mysqladmin": (r"\bdrop\b",),
    "psql": (_DROPS,), "mysql": (_DROPS,), "mariadb": (_DROPS,), "sqlite3": (_DROPS,), "sequelize": (r"\bdb:(?:drop|migrate:undo:all)\b",), "sequelize-cli": (r"\bdb:(?:drop|migrate:undo:all)\b",), "mongosh": (r"\bdrop(?:database)?\s*\(",),
}
_INTO = frozenset("certutil gcc g++ dd install tar sed unzip expand-archive".split())
_WRITERS = frozenset("tee tee-object set-content add-content ac clear-content clc out-file new-item ni touch".split())
_COPIERS = _WRITERS | frozenset("copy cp xcopy robocopy move mv ren rename ln mklink copy-item move-item rename-item cpi mi rni".split())


# ── 往外发 ──

def _only_here(args) -> bool:
    """网址都是这台电脑自己的。一个网址都没有不算。"""
    urls = [a.partition("=")[2] if re.match(r"--url=", a) else a for a in args if "://" in a or re.match(r"(?:localhost|127\.0\.0\.1)\b", a)]
    return bool(urls) and all(re.match(r"['\"]?(?:\w+://)?(?:localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)(?::\d+)?(?:[/?'\"]|$)", u, re.I) for u in urls)


def _sends(name, args) -> bool:
    """带着东西发出去，还是只取。"""
    def method(word):
        return word.strip("'\"").upper() not in ("GET", "HEAD", "OPTIONS", "DEFAULT", "")
    if name in ("http", "https", "xh"):
        return any(a.upper() in ("POST", "PUT", "PATCH", "DELETE") or re.match(r"[\w.-]+(?::?=|@)", a) for a in args)
    for i, a in enumerate(args):
        after, low = args[i + 1] if i + 1 < len(args) else "", a.lower()
        if name == "wget" or a.startswith("--"):                                 # wget 的短选项没有往外发的
            key, _, value = low.partition("=")
            if key in ("--post-data", "--post-file", "--body-data", "--body-file") or name == "curl" and re.match(r"--(?:data|form|upload-file|json|url-query|config)", key):
                return "-G" not in args and "--get" not in args or key in ("--form", "--upload-file")
            if key in ("--method", "--request") and method(value or after):
                return True
        elif name == "curl" and a.startswith("-"):
            for n, c in enumerate(a[1:], 2):
                if c in "dFTK":
                    return "-G" not in args or c != "d"
                if c == "X" and method(a[n:] or after):
                    return True
                if c in "oHAuxebcmwryYzCEKXUDhtQP":                              # 带值的：后面粘着的是它的值
                    break
        elif name not in ("curl", "wget") and low.startswith("-"):               # PowerShell 的参数可以只写开头几个字母
            key, _, given = low[1:].partition(":")                               # -Method:Post
            after = given or after
            if len(key) > 1 and ("method".startswith(key) and method(after) or any(w.startswith(key) for w in ("body", "infile", "form"))) or key == "transfertype" and "up" in after.lower():
                return True
    return False


# ── Git、gh 只读的用法 ──

_GIT_READS = frozenset("""status log diff show blame annotate ls-files ls-tree ls-remote rev-parse rev-list shortlog describe grep cat-file show-ref for-each-ref
    name-rev merge-base diff-tree diff-index diff-files whatchanged count-objects check-ignore check-attr var version help range-diff cherry show-branch fsck merge-tree verify-commit verify-tag patch-id""".split())
# 只读子命令里也会跑程序、写文件的选项
_GIT_TRAPS = ("--ext-diff", "--textconv", "--output", "--open-files-in-pager", "--exec", "--upload-pack")
_GIT_QUIET_CONFIG = re.compile(r"(?:core\.quotepath|color\.[\w.]+|i18n\.\w+|log\.\w+|core\.pager)=(?:[\w-]*|cat)", re.I)
_BRANCH_WRITES = re.compile(r"-[a-z]*[dDmMcCfut]|--(?:delete|move|copy|force|set-upstream-to.*|unset-upstream|edit-description|track.*|no-track|create-reflog)")
_TAG_WRITES = re.compile(r"-[a-z]*[dfasmFu]|--(?:delete|force|annotate|sign|message.*|file.*|local-user.*|create-reflog)")
_LISTING = re.compile(r"-l|--list|--contains.*|--no-contains.*|--merged.*|--no-merged.*|--points-at.*|-n\d*")
_GIT_SOME = {"stash": ("list", "show"), "remote": ("", "show", "get-url"), "worktree": ("list",), "reflog": ("", "show"), "submodule": ("", "status", "summary"),
             "notes": ("", "list", "show"), "bundle": ("verify", "list-heads"), "bisect": ("log", "view"), "lfs": ("ls-files", "status", "env")}


def _trap(option) -> bool:
    """--outpu= 也是 --output：git 认得出唯一的开头几个字母就行。"""
    key = option.partition("=")[0]
    return option.startswith(_GIT_TRAPS) or key.startswith("--") and len(key) > 4 and key not in ("--text", "--open") and any(t.startswith(key) for t in _GIT_TRAPS)


def _git_reads(args) -> bool:
    while args and args[0].startswith("-"):
        if args[0] in ("--version", "--help", "-h", "-v", "--exec-path", "--html-path", "--man-path"):
            return True
        if args[0] == "-c":
            if len(args) < 2 or not _GIT_QUIET_CONFIG.fullmatch(args[1]):        # -c alias.x=!命令、-c core.fsmonitor=命令
                return False
        elif args[0].startswith(("--config-env", "--exec-path=")):
            return False
        args = args[2:] if args[0] in _GIT_VALUE_OPTIONS else args[1:]
    if not args:
        return True
    sub, rest = args[0].lower(), args[1:]
    if sub == "archive":                                                         # 打个包放在项目里；写进 .git 的不行
        return not any(a.startswith(("--remote", "--exec")) or re.search(r"(?:^|[=\\/])\.git(?:[\\/]|$)", a) for a in rest)
    if sub == "symbolic-ref":
        return len([a for a in rest if not a.startswith("-")]) == 1 and not {"-d", "--delete"} & set(rest)
    if sub == "format-patch" and "--stdout" in rest:
        return True
    if any(_trap(a) for a in rest) or sub == "grep" and any(re.match(r"-[a-zA-Z]*O", a) for a in rest):
        return False
    options, names = [a for a in rest if a.startswith("-")], [a for a in rest if not a.startswith("-")]
    first = names[0].lower() if names else ""
    if sub in _GIT_READS:
        return True
    if sub in ("branch", "tag"):
        writes = _BRANCH_WRITES if sub == "branch" else _TAG_WRITES
        return not any(writes.fullmatch(a) for a in options) and (not names or any(_LISTING.fullmatch(a) for a in options))
    if sub == "fetch":                                                           # 只更新 origin/… 那份，不动你的分支
        return not any(":" in n or n.startswith("+") for n in names) and not any(a in ("-f", "--force", "-p", "--prune") for a in options)
    if sub == "config":
        reads = any(a in ("--get", "--get-all", "--get-regexp", "--list", "-l", "--get-urlmatch") for a in options) or first in ("get", "list")
        return reads or len(names) == 1 and first != "edit" and all(re.fullmatch(r"--(?:global|local|system|worktree|show-origin|show-scope|null|name-only|includes|type=.*|bool|int|path|default.*)|-z", a) for a in options)
    if sub == "apply":
        return any(a in ("--stat", "--numstat", "--summary", "--check") for a in options) and "--apply" not in options
    return first in _GIT_SOME.get(sub, ())


def _gh_reads(args) -> bool:
    kept = _positionals(args, ("-R", "--repo", "--hostname", "-q", "--jq", "-t", "--template", "-L", "--limit", "-H", "--header"))
    low = [a.lower() for a in args]
    if not kept or kept[0] in ("version", "help", "status", "search"):
        return True
    if kept[0] == "api":                                                         # 不带内容、不改方法就是 GET
        if kept[1:2] == ["graphql"]:                                             # 都是 POST，看是不是查
            return not re.search(r"\bmutation\b", " ".join(low)) and "--input" not in low and not any(re.search(r"=@", a) for a in low)
        said = next((low[i + 1:i + 2] for i, a in enumerate(low) if a in ("-x", "--method")), ["get"])
        return said == ["get"] and not any(a.startswith(("-f", "--field", "--raw-field", "--input", "-xp", "-xd", "--method=")) for a in low)
    return kept[1:2] != [] and (kept[1] in ("list", "view", "status", "diff", "checks") or kept[:2] == ["run", "watch"])


# ── Python / JS ──

_STARTS = re.compile(r"\bsubprocess\b|\bos\.(?:system|popen|exec\w+|spawn\w+|startfile)|\bpexpect\b|\bPopen\b|child_process|\bexec(?:File)?(?:Sync)?\s*\(|\bspawn(?:Sync)?\s*\(|\bexeca\b|\bshelljs\b|"
                     r"\bplumbum\b|^[^\S\n]*[!%]|\bget_ipython\b|\bsystem\s*\(|\bshell_exec\b|\bDeno\.Command\b", re.M)
_CODE_GIT = re.compile(r"\bgit(?:\.exe)?(?:\s+-\S+(?:\s+[^\s-]\S*)?)*?\s+(?:add|stage|commit|push|merge|rebase|switch|checkout|restore|reset|revert|cherry-pick|am|stash|"
                       r"tag|pull|clean|rm|mv|update-ref|worktree|branch\s+-\w)\b", re.I)
_CODE_OUT = re.compile(r"\b(?:npm|pnpm|yarn|cargo|poetry|uv|twine|docker|podman|gem|mvn)(?:\.\w+)?(?:\s+-\S+)*\s+(?:image\s+)?(?:publish|push|deploy|upload)\b|"
                       r"\bgh(?:\.exe)?\s+(?:pr|release|issue|repo|workflow|secret)\s+(?:create|merge|close|edit|delete|comment|review|run|set)\b", re.I)


def _code(source) -> str:
    """起了子进程的脚本里明写着 git commit、["npm", "publish"] 的。没起子进程的只是提到，不算。"""
    source = re.sub(r"^[^\S\n]*(?:#(?!!)|//).*$", "", source, flags=re.M)          # 行首的空白不跨行（\s 跨行，一长串空行是平方）
    if not _STARTS.search(source):
        return ""
    flat = re.sub(r"[^\w./:-]+", " ", source)
    return GIT if _CODE_GIT.search(flat) else OUT if _CODE_OUT.search(flat) else ""
