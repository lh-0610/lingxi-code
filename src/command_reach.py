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

from .permission_modes import _CD_COMMANDS, _GIT_VALUE_OPTIONS, _follow_dir, _script_source, _split_segments, _stdin_script, _unwrap

GIT, OUT, GONE, SYSTEM, HIDDEN, HOOKS = ("没有人看着，Git 只能看", "会发到外面，收不回来", "删掉的找不回来", "会动到这台电脑的设置或别的程序", "看不出它要跑什么",
                                         "这里面的钩子、设置写了就会自己跑起来")
_DEPTH = 5
_TO = "\x01"                                     # 这个词是写进去的文件
_EXTS = (".exe", ".cmd", ".bat", ".com", ".ps1")


def why_not(command: str, stdin: str = "", cwd: str = "", root: str = "") -> str:
    """不能在没人看着时跑的原因；能跑返回空串。root：项目根，判断写到哪儿时用。"""
    cwd = cwd or os.getcwd()
    look = _Look(root or cwd)
    # 认不出标准输入是交给谁的（笔记本里的代码也走这里）：照脚本看一遍
    return look.line(command, stdin, cwd, "cmd", 0) or (_code(stdin) if stdin else "")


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
        self.root = root

    def line(self, text, stdin, cwd, lang, depth, strict=True) -> str:
        """一段命令行。strict：用户命令行上写的（看不出跑什么就不让）；脚本文件里的变量太常见，看不出就算了。"""
        if depth > _DEPTH:
            return HIDDEN
        quotes = '"' if lang == "cmd" else "\"'"
        if lang == "cmd":
            text = re.sub(r"\^(.)", r"\1", text, flags=re.S)                     # g^it、git ^commit
            for inner in re.findall(r"\bin\s*\(\s*'([^']*)'\s*\)", text, re.I):  # for /f %i in ('git push') do
                if why := self.line(inner, "", cwd, "cmd", depth + 1, strict):
                    return why
            text = re.sub(r"\bin\s*\([^)]*\)", " ", text, flags=re.I)
        else:
            text = text.replace("`\n" if lang == "ps1" else "\\\n", " ")
            text = text.replace("`", "") if lang == "ps1" else text
            if lang == "ps1" and strict and re.search(r"(?:^|[;{(|\n])\s*[&.]\s*[($]", text):     # & $g commit
                return HIDDEN
            for inner in re.findall(r"\$\(([^()]*)\)", text) + (re.findall(r"`([^`]*)`", text) if lang == "sh" else []):          # 双引号里的 $( )
                if why := self.line(inner, "", cwd, lang, depth + 1, strict):
                    return why
        text = "\n".join(ln for ln in text.splitlines() if not re.match(r"\s*(?:#|::|@?rem\b)", ln, re.I))
        text = _mark_writes(text, quotes)
        # 括号、花括号当成分隔：(git push)、if (…) { git push }。; 在 cmd 里只是空格
        text = _outside_quotes(text, quotes, {**dict.fromkeys("(){}\n", "&"), **({";": " "} if lang == "cmd" else {})}) if lang != "sh" else _outside_quotes(
            text, quotes, dict.fromkeys("()\n", "&"))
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
        if _name(words[0]) == "cmd":                                             # cmd /cgit push
            words = [p for w in words for p in ((w[:2], w[2:]) if re.match(r"/[ck]\S", w, re.I) else (w,))]
        started = _name(words[0]) == "start" and lang == "cmd"
        seg, at, nested = _unwrap(words, cwd)
        if nested:
            return self.line(nested, stdin, at, "cmd", depth + 1, strict), cwd
        if not seg:
            return "", cwd
        why = self.program(seg, at, lang, depth, strict) or self.script(seg, stdin, at, infile, before, depth)
        if not why and started:
            why = self.opens(seg) or (self.program(seg[1:], at, lang, depth, False) if len(seg) > 1 else "")          # start "标题" git push
        if _name(seg[0]) in _CD_COMMANDS and len(seg) > 1:
            cwd = _follow_dir(cwd, seg[-1])
        return why, cwd

    def script(self, seg, stdin, cwd, infile, before, depth) -> str:
        """这一段跑的是脚本：看脚本里写了什么。"""
        name = _name(seg[0])
        if name == "cmd":                                                        # 没带 /c 的 cmd：命令从标准输入来
            text = _stdin_script("cmd", stdin, cwd, infile, before)[0]
            return HIDDEN if text is None else self.line(text, "", cwd, "cmd", depth + 1, False) if text else ""
        if name == "python":
            seg = ["python", *seg[1:]]
        elif not os.path.splitext(seg[0])[1]:                                    # .\rel 跑的是 rel.bat
            seg = [next((seg[0] + e for e in (".bat", ".cmd") if os.path.isfile(os.path.join(cwd, seg[0] + e))), seg[0]), *seg[1:]]
        source, lang, inline = _script_source(seg, stdin, cwd, infile, before)
        if source is None:
            return HIDDEN
        if lang not in ("cmd", "ps1", "sh"):
            return _code(source) if source else ""
        source = source.strip()
        if inline and len(source) > 1 and source[0] == source[-1] == "'":        # bash -c 'git push'：cmd 不认单引号，还粘在上面
            source = source[1:-1]
        return self.line(source, "", cwd, lang, depth + 1, inline) if source else ""

    # ── 是哪个程序 ──

    def program(self, seg, cwd, lang, depth, strict=False) -> str:
        """strict=False：只是猜这个词是个程序名，认得出来的才算。"""
        while seg and re.match(r"\w+\+?=", seg[0]):                               # GIT_DIR=x git push
            seg = seg[1:]
        if seg and seg[0].startswith(("$", "[")) and lang == "ps1":               # $x = git push；$x -replace …、$x.Foo( 不是在跑程序
            return self.program(seg[2:], cwd, lang, depth) if seg[1:2] and seg[1] in ("=", "+=") else ""
        if not seg:
            return ""
        name, args = _name(seg[0]), [a.strip("'") if lang == "cmd" else a for a in seg[1:]]
        if strict and re.search(r"%\w+%|![\w]+!|^\$", name):
            return HIDDEN
        low = [a.lower() for a in args]
        again = lambda rest: self.start(rest, cwd, lang, depth)         # noqa: E731
        if name == "if":
            return again(_after_if(args) if lang == "cmd" else args)
        if name in ("for", "foreach", "case", "select", "read", "function"):     # for push in …：后面跟的是变量名
            return again(args[low.index("do") + 1:]) if "do" in low else ""
        if name in ("do", "then", "else", "elif", "while", "until", "not", "!", "time", "nohup", "winpty", "wsl", "busybox", "command", "exec", "call", "return", "try", "catch",
                    "finally", "measure-command", "invoke-command", "foreach-object", "where-object", "where", "%", "?", "nice", "caffeinate"):
            return again(_positionals(args, ("-n",)) if name in ("nice", "wsl") else args)
        if name in ("env", "xargs", "timeout", "parallel", "watch", "cross-env", "sudo-prompt", "stdbuf", "dotenv", "conda", "mamba", "pipenv", "rye", "bundle"):
            return self.anywhere(args, cwd, lang, depth)
        if name in ("iex", "invoke-expression", "eval"):
            return self.line(" ".join(args).strip("'\""), "", cwd, lang, depth + 1, False)
        if name in ("perl", "ruby", "php", "lua", "deno"):
            return _code(" ".join(args))
        if name in ("start-process", "saps", "start", "explorer", "rundll32", "open", "xdg-open", "msedge", "chrome", "firefox", "mshta"):
            return self.opens(args) or self.anywhere(args, cwd, lang, depth)
        if name == "python":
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
            return OUT if _sends(name, args) and not _only_here(args) else ""
        if name in _COPIERS:
            return self.copies(name, args, cwd)
        if name == "find":                                                       # Unix 的；Windows 的 find 没有这些选项
            at = next((i for i, a in enumerate(low) if a in ("-exec", "-execdir", "-ok")), None)
            return GONE if "-delete" in low else again(args[at + 1:]) if at is not None else ""
        if name == "forfiles":
            return next((why for a in args if " " in a and (why := self.line(a, "", cwd, "cmd", depth + 1, False))), "")
        if seg[0].lower().endswith((".bat", ".cmd", ".ps1")):                    # 自己的脚本叫 format.bat
            return ""
        if name in _SYSTEM_READS:
            return "" if _SYSTEM_READS[name](low) else SYSTEM
        return next((why for names, why in _ALWAYS if name in names), "")

    def start(self, seg, cwd, lang, depth) -> str:
        """夹在别的命令里跑起来的：time bash -c "git push"。"""
        return (self.program(seg, cwd, lang, depth) or self.script(seg, "", cwd, "", None, depth)) if seg else ""

    def anywhere(self, args, cwd, lang, depth) -> str:
        """真正要跑的在后面某处，前面几个选项有没有带值说不准：从每个词起都看看。"""
        for i, a in enumerate(args):
            look = self.start if _name(a) in ("bash", "sh", "powershell", "pwsh", "cmd", "python", "node") else self.program
            if not a.startswith("-") and (why := look(args[i:], cwd, lang, depth)):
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
        if verb in spec.get("scripts", ()) or not verb and spec.get("shorthand"):          # npm run X、yarn X：看名字
            return OUT if rest and re.split(r"[:_-]", rest[0].lower())[0] in _SENDS else ""
        if "--push" in args:
            return OUT
        if verb in spec.get("groups", ()):                                       # docker image push、dotnet nuget push
            return OUT if next((w.lower() for w in rest if w.lower() in _GROUP_VERBS), "") in _SENDS else ""
        if spec.get("goals"):                                                    # mvn deploy、gradle :app:publish、make deploy
            return OUT if any(spec["goals"](w.lower()) for w in words) else ""
        if verb in spec["sends"] and not (verb == "dist-tag" and rest[:1] in (["ls"], ["list"], [])):
            return OUT
        return ""

    def opens(self, args) -> str:
        """拿浏览器打开一个外面的网址。"""
        return OUT if any("://" in a for a in args) and not _only_here(args) else ""

    # ── 写到哪儿 ──

    def writes_hooks(self, target, cwd) -> bool:
        from .unattended import runs_by_itself
        return bool(target) and "%" not in target and runs_by_itself(os.path.join(cwd, target.strip("'\"")), self.root)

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


# ── 各种工具 ──────────────────────────────────────────────

_SENDS = frozenset("publish push deploy release upload unpublish deprecate yank ship".split())
_GROUP_VERBS = frozenset("push delete pull up down exec run build logs ps ls list start stop restart config create rm inspect tag prune save load imagetools bake locals add remove".split())
_NODE = {"knows": frozenset("""install i ci add run run-script test t tst start stop restart ls list uninstall un remove rm r update up upgrade outdated audit view info show init create link unlink
    pack prune rebuild config c get set cache root bin prefix explain why fund search version help dedupe doctor ping query exec x dlx workspace workspaces npm node import store setup env self-update
    publish unpublish deprecate dist-tag owner access team token login adduser logout hook org profile""".split()),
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
_TARGETS = {"knows": (), "sends": (), "goals": lambda w: re.split(r"[:_.-]", w)[0] in ("publish", "push", "deploy", "upload"), "valued": ("-C", "-f", "-j", "--directory", "--file")}


def _verbs(sends, others="", **more):
    return {"knows": frozenset([*sends.split(), *others.split()]), "sends": tuple(sends.split()), **more}


_TOOLS = {
    "npm": _NODE, "pnpm": {**_NODE, "shorthand": True}, "yarn": {**_NODE, "shorthand": True, "scripts": ("run",)}, "bun": {**_NODE, "shorthand": True},
    "poetry": _PY, "uv": _PY, "hatch": _PY, "flit": _PY, "pdm": _PY, "docker": _DOCKER, "podman": _DOCKER, "nerdctl": _DOCKER, "docker-compose": {**_DOCKER, "groups": ()},
    "cargo": _verbs("publish yank owner login logout", "build test run check clippy fmt doc bench add remove update tree metadata install uninstall clean new init fetch vendor fix search nextest expand"),
    "twine": _verbs("upload register", "check"), "dotnet": _verbs("", "nuget build test run restore publish pack add remove new tool sln clean watch format", groups=("nuget",)),
    "nuget": _verbs("push delete setapikey", "restore install pack list locals"), "gem": _verbs("push yank owner signin", "install build list update uninstall env"),
    "helm": _verbs("push install upgrade uninstall rollback delete", "template lint list ls show search dependency package status get history repo pull create test"),
    "lerna": _verbs("publish version", "run exec bootstrap list changed diff clean", scripts=("run",)), "nx": _verbs("release", "run build test lint affected graph serve run-many"),
    "changeset": _verbs("publish tag", "add version status init"), "vsce": _verbs("publish unpublish login", "package ls"), "ovsx": _verbs("publish", "get"),
    "hg": _verbs("push commit ci merge update up tag strip rebase", "status st log diff branch branches id heads cat"),
    "svn": _verbs("commit ci delete rm mkdir import copy cp move mv merge switch revert update up", "status st log diff info list ls cat blame"),
    "mvn": _MVN, "mvnw": _MVN, "gradle": _GRADLE, "gradlew": _GRADLE, "sbt": _GRADLE, "make": _TARGETS, "gmake": _TARGETS, "just": _TARGETS, "task": _TARGETS, "invoke": _TARGETS, "fab": _TARGETS,
    "rake": {**_TARGETS, "goals": lambda w: re.split(r"[:_.-]", w)[0] in ("publish", "push", "deploy", "upload", "release")}, "lein": _verbs("deploy release", "test run compile uberjar"),
    "mix": {**_TARGETS, "goals": lambda w: w in ("hex.publish", "deploy")},
}
_ALWAYS = (
    (frozenset("del erase rd rmdir rm remove-item ri unlink shred rimraf".split()), GONE),
    (frozenset("git-push git-commit hub git-gui gitk tortoisegitproc".split()), GIT),
    (frozenset("""ssh scp sftp ftp tftp rsync rclone telnet nc ncat plink pscp psftp winscp goreleaser semantic-release release-it np wrangler vercel netlify firebase heroku fly flyctl
        serverless sls eb aws az gcloud gsutil kubectl terraform pulumi ansible ansible-playbook cap surge gh-pages send-mailmessage bitsadmin""".split()), OUT),
    (frozenset("""regedit regsvr32 setx bcdedit diskpart format shutdown takeown icacls runas sudo gpupdate msiexec winget choco scoop at crontab systemctl set-executionpolicy msg
        register-scheduledtask unregister-scheduledtask new-service set-service stop-service restart-service stop-computer restart-computer new-itemproperty set-itemproperty remove-itemproperty
        taskkill stop-process spps kill pkill killall wt""".split()), SYSTEM),
)
# 这些也有只看不改的用法
_SYSTEM_READS = {
    "schtasks": lambda a: not a or "/query" in a, "reg": lambda a: a[:1] in ([], ["query"], ["compare"]), "sc": lambda a: a[:1] in ([], ["query"], ["queryex"], ["qc"]),
    "net": lambda a: a[:1] in ([], ["statistics"], ["view"], ["config"], ["time"], ["help"]) or len(a) == 1, "netsh": lambda a: "show" in a,
    "wmic": lambda a: bool({"get", "list"} & set(a)) and not {"call", "delete", "set", "create"} & set(a), "service": lambda a: "--status-all" in a or a[1:] == ["status"],
    "attrib": lambda a: not any(re.match(r"[+-][a-z]", x) for x in a), "crontab": lambda a: a == ["-l"],
}
_WRITERS = frozenset("tee tee-object set-content add-content out-file new-item ni touch".split())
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
            key = low[1:].partition(":")[0]
            if len(key) > 1 and ("method".startswith(key) and method(after) or any(w.startswith(key) for w in ("body", "infile", "form"))) or key == "transfertype" and "up" in after.lower():
                return True
    return False


# ── Git、gh 只读的用法 ──

_GIT_READS = frozenset("""status log diff show blame annotate ls-files ls-tree ls-remote rev-parse rev-list shortlog describe grep cat-file show-ref for-each-ref
    name-rev merge-base diff-tree diff-index diff-files whatchanged count-objects check-ignore check-attr var version help range-diff cherry show-branch""".split())
# 只读子命令里也会跑程序、写文件的选项
_GIT_TRAPS = ("--ext-diff", "--textconv", "--output", "--open-files-in-pager", "--exec", "--upload-pack")
_GIT_QUIET_CONFIG = re.compile(r"(?:core\.quotepath|color\.[\w.]+|i18n\.\w+|log\.\w+|core\.pager)=(?:[\w-]*|cat)", re.I)
_BRANCH_WRITES = re.compile(r"-[a-z]*[dDmMcCfut]|--(?:delete|move|copy|force|set-upstream-to.*|unset-upstream|edit-description|track.*|no-track|create-reflog)")
_TAG_WRITES = re.compile(r"-[a-z]*[dfasmFu]|--(?:delete|force|annotate|sign|message.*|file.*|local-user.*|create-reflog)")
_LISTING = re.compile(r"-l|--list|--contains.*|--no-contains.*|--merged.*|--no-merged.*|--points-at.*|-n\d*")
_GIT_SOME = {"stash": ("list", "show"), "remote": ("", "show", "get-url"), "worktree": ("list",), "reflog": ("", "show"), "submodule": ("", "status", "summary"),
             "notes": ("", "list", "show"), "bundle": ("verify", "list-heads"), "bisect": ("log", "view"), "lfs": ("ls-files", "status", "env")}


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
    if any(a.startswith(_GIT_TRAPS) for a in rest) or sub == "grep" and any(a.startswith("-O") for a in rest):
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
        return reads or len(names) == 1 and not any(a in ("--add", "--unset", "--unset-all", "--edit", "-e", "--remove-section", "--replace-all") for a in options)
    if sub == "apply":
        return any(a in ("--stat", "--numstat", "--summary", "--check") for a in options) and "--apply" not in options
    return first in _GIT_SOME.get(sub, ())


def _gh_reads(args) -> bool:
    kept = _positionals(args, ("-R", "--repo", "--hostname", "-q", "--jq", "-t", "--template", "-L", "--limit", "-H", "--header"))
    low = [a.lower() for a in args]
    if not kept or kept[0] in ("version", "help", "status", "search"):
        return True
    if kept[0] == "api":                                                         # 不带内容、不改方法就是 GET
        said = next((low[i + 1:i + 2] for i, a in enumerate(low) if a in ("-x", "--method")), ["get"])
        return said == ["get"] and not any(a.startswith(("-f", "--field", "--raw-field", "--input", "-xp", "-xd", "--method=")) for a in low)
    return kept[1:2] != [] and kept[1] in ("list", "view", "status", "diff", "checks")


# ── Python / JS ──

_STARTS = re.compile(r"\bsubprocess\b|\bos\.(?:system|popen|exec\w+|spawn\w+|startfile)|\bpexpect\b|\bPopen\b|child_process|\bexec(?:File)?(?:Sync)?\s*\(|\bspawn(?:Sync)?\s*\(|\bexeca\b|\bshelljs\b|"
                     r"\bplumbum\b|^\s*[!%]|\bget_ipython\b|\bsystem\s*\(|\bshell_exec\b|\bDeno\.Command\b", re.M)
_CODE_GIT = re.compile(r"\bgit(?:\.exe)?(?:\s+-\S+(?:\s+[^\s-]\S*)?)*?\s+(?:add|stage|commit|push|merge|rebase|switch|checkout|restore|reset|revert|cherry-pick|am|stash|"
                       r"tag|pull|clean|rm|mv|update-ref|worktree|branch\s+-\w)\b", re.I)
_CODE_OUT = re.compile(r"\b(?:npm|pnpm|yarn|cargo|poetry|uv|twine|docker|podman|gem|mvn)(?:\.\w+)?(?:\s+-\S+)*\s+(?:image\s+)?(?:publish|push|deploy|upload)\b|"
                       r"\bgh(?:\.exe)?\s+(?:pr|release|issue|repo|workflow|secret)\s+(?:create|merge|close|edit|delete|comment|review|run|set)\b", re.I)


def _code(source) -> str:
    """起了子进程的脚本里明写着 git commit、["npm", "publish"] 的。没起子进程的只是提到，不算。"""
    source = re.sub(r"^\s*(?:#(?!!)|//).*$", "", source, flags=re.M)
    if not _STARTS.search(source):
        return ""
    flat = re.sub(r"[^\w./:-]+", " ", source)
    return GIT if _CODE_GIT.search(flat) else OUT if _CODE_OUT.search(flat) else ""
