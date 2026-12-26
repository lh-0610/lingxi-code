"""一条命令会不会动 Git、发到外面、删东西、改这台电脑的设置：没人看着时（unattended.py）跑命令前看一遍。

按词拆开看真正跑的是哪个程序、给了什么参数，不在整串文字里找坏词：找坏词两头不讨好——`git "commit"`、`git stage`、交给
`python -` 的脚本里的 `git push` 都漏过去，`git log -- src/push.py` 却被拦下（2026-12-26 审查实测）。
- **Git 只放行认得的只读用法**，不认得的一律算会改。
- 标准输入、脚本文件、`cmd /c "…"`、`bash -c "…"` 里面的也看；看不到内容的、程序名是个变量的，算不行。
- **拦不全**：Python / JS 脚本只找明写着的 `git commit`、`npm publish`，自己删文件、发请求、拼出来的命令看不出来；`npm run 某某`
  背后做什么也看不出来。所以界面上写明「只交给信得过的活」，不说成「一律不行」。
"""
import os
import re

from .permission_modes import _CD_COMMANDS, _GIT_VALUE_OPTIONS, _follow_dir, _script_source, _split_segments, _stdin_script, _unwrap

GIT, OUT, GONE, SYSTEM, HIDDEN = "没有人看着，Git 只能看", "会发到外面，收不回来", "删掉的找不回来", "会改这台电脑的设置", "看不出它要跑什么"
HOOKS = "这里面的钩子、设置写了就会自己跑起来"
_DEPTH = 4

_GIT_READS = frozenset("""status log diff show blame annotate ls-files ls-tree ls-remote rev-parse rev-list shortlog describe grep cat-file show-ref for-each-ref
    name-rev merge-base diff-tree diff-index diff-files whatchanged count-objects check-ignore check-attr var version help range-diff cherry show-branch""".split())
# 只读子命令里也会跑程序、写文件的选项
_GIT_TRAPS = ("--ext-diff", "--textconv", "--output", "--open-files-in-pager", "--exec")
_GIT_QUIET_CONFIG = re.compile(r"(?:core\.quotepath|color\.[\w.]+|i18n\.\w+|log\.\w+|core\.pager)=(?:[\w-]*|cat)", re.I)
_BRANCH_WRITES = re.compile(r"-[a-z]*[dDmMcCfut]|--(?:delete|move|copy|force|set-upstream-to.*|unset-upstream|edit-description|track.*|no-track|create-reflog)")
_LISTING = re.compile(r"-l|--list|--contains.*|--no-contains.*|--merged.*|--no-merged.*|--points-at.*|-n\d*")

_SENDS = frozenset("publish push deploy release upload unpublish dist-tag".split())
_BUILDERS = frozenset("""npm pnpm yarn bun npx pnpx bunx lerna nx turbo cargo poetry uv uvx pipx hatch flit pdm twine docker docker-compose podman buildah skopeo helm
    dotnet nuget gem rake mvn mvnw gradle gradlew sbt lein mix hg svn bzr jj sl vsce ovsx changeset make just task invoke fab""".split())
_SERVICES = frozenset("""ssh scp sftp ftp tftp rsync rclone telnet nc ncat plink pscp psftp winscp goreleaser semantic-release release-it wrangler vercel netlify firebase
    heroku fly flyctl serverless sls eb aws az gcloud gsutil kubectl terraform pulumi ansible ansible-playbook cap surge gh-pages start-bitstransfer send-mailmessage""".split())
_RUNNERS = frozenset("npx pnpx bunx uvx pipx".split())                         # 后面跟着的是另一个程序：npx vercel --prod
# 往这些文件夹里写（> .git\config）：里面的钩子、设置会自己跑起来，同 unattended.off_limits
_INTO_HOOKS = re.compile(r"""(?:>|\b(?:tee|copy|cp|xcopy|robocopy|move|mv|ren|ln|mklink|set-content|add-content|out-file|copy-item|move-item|new-item)\b)[^&|\n]*?"""
                         r"""(?<![\w.])\.(?:git|lingxi|claude|husky)[\\/]""", re.I)
_SYSTEM = frozenset("""msg schtasks reg regedit regsvr32 setx sc netsh net net1 bcdedit wmic diskpart format shutdown takeown icacls attrib runas sudo gpupdate msiexec winget choco
    scoop at crontab systemctl service set-executionpolicy register-scheduledtask new-service set-service stop-computer restart-computer new-itemproperty
    set-itemproperty taskkill stop-process kill pkill killall""".split())
_DELETES = frozenset("del erase rd rmdir rm remove-item ri unlink shred".split())
_FETCHERS = frozenset("curl wget iwr irm invoke-webrequest invoke-restmethod http https xh httpie".split())
_SENDING = re.compile(r"-[a-zA-Z]*[dFTK].*|--(?:data|form|upload-file|json|post|body|config|method|request).*|-X.+|-[a-zA-Z]+X.*|-(?:method|body|infile|form)(?::.*)?")
# 后面跟的才是真正要跑的；或者一条里别处也可能是命令（if … { git push }）：逐个词往后看
_CARRIERS = frozenset("""if for foreach while until do then else elif elseif try catch finally function in not exist { ( ! time env xargs nohup timeout nice winpty wsl busybox
    parallel watch command exec eval invoke-expression iex invoke-command start-process measure-command & . call start""".split())
_EXTS = (".exe", ".cmd", ".bat", ".com", ".ps1")

_CODE_GIT = re.compile(r"\bgit(?:\.exe)?(?:\s+-\S+(?:\s+[^\s-]\S*)?)*?\s+(?:add|stage|commit|push|merge|rebase|switch|checkout|restore|reset|revert|cherry-pick|am|stash|"
                       r"tag|pull|clean|rm|mv|update-ref|worktree|branch\s+-\w)\b", re.I)
_CODE_OUT = re.compile(r"\b(?:npm|pnpm|yarn|cargo|poetry|uv|twine|docker|podman|dotnet|gem|mvn|gradle)(?:\.\w+)?(?:\s+\S+){0,4}?\s+(?:publish|push|deploy|upload)\b|"
                       r"\bgh(?:\.exe)?\s+(?:pr|release|issue|repo|workflow|secret)\s+(?:create|merge|close|edit|delete|comment|review|run|set)\b", re.I)


def why_not(command: str, stdin: str = "", cwd: str = "") -> str:
    """不能在没人看着时跑的原因；能跑返回空串。"""
    why = _line(command, stdin, cwd or os.getcwd(), "cmd", 0)
    # 认不出是交给谁的标准输入（笔记本里的代码也走这里）：照脚本看一遍
    return why or (_code(stdin) if stdin else "")


def _line(text, stdin, cwd, lang, depth) -> str:
    if depth > _DEPTH:
        return HIDDEN
    if lang == "cmd":
        text = re.sub(r"\^(.)", r"\1", text, flags=re.S)                         # g^it、git ^commit
    elif lang == "ps1":
        text = text.replace("`\n", " ").replace("`", "")
    else:
        text = text.replace("\\\n", " ")
    quotes = '"' if lang == "cmd" else "\"'"
    if lang != "cmd":
        for inner in re.findall(r"\$\(([^()]*)\)", text) + (re.findall(r"`([^`]*)`", text) if lang == "sh" else []):
            if why := _line(inner, "", cwd, lang, depth + 1):
                return why
    if _INTO_HOOKS.search(text):
        return HOOKS
    lines = [ln for ln in text.splitlines() if not re.match(r"\s*(?:#|::|@?rem\b)", ln, re.I)]
    text = "\n&".join(lines)
    before = None
    for words, infile, piped in _split_segments(text, quotes) or _split_segments(text, quotes="") or []:
        words = [w for w in words if w]
        if not words:
            continue
        seg, at, nested = _unwrap(words, cwd)
        why = _line(nested, stdin, at, "cmd", depth + 1) if nested else ""
        if not why and seg:
            why = _program(seg) or _script(seg, stdin, at, infile, before if piped else None, depth)
            if _name(seg[0]) in _CD_COMMANDS and len(seg) > 1:
                cwd = _follow_dir(cwd, seg[-1])
        if why:
            return why
        before = words
    return ""


def _name(word) -> str:
    name = os.path.basename(word.replace("/", os.sep).lstrip("({@&").strip("'\"")).lower()
    return next((name[:-len(e)] for e in _EXTS if name.endswith(e)), name)


def _script(seg, stdin, cwd, infile, before, depth) -> str:
    """这一段跑的是脚本：看脚本里写了什么。"""
    if _name(seg[0]) == "cmd":                                                   # 没带 /c 的 cmd：命令从标准输入来
        text = _stdin_script("cmd", stdin, cwd, infile, before)[0]
        return HIDDEN if text is None else _line(text, "", cwd, "cmd", depth + 1) if text else ""
    source, lang, _inline = _script_source(seg, stdin, cwd, infile, before)
    if source is None:
        return HIDDEN
    if not source:
        return ""
    return _line(source, "", cwd, lang, depth + 1) if lang in ("cmd", "ps1", "sh") else _code(source)


def _code(source) -> str:
    """Python / JS：["git", "commit"]、'git commit' 这样明写着的。"""
    flat = re.sub(r"[^\w./:-]+", " ", source)
    return GIT if _CODE_GIT.search(flat) else OUT if _CODE_OUT.search(flat) else ""


def _program(seg, sure=True) -> str:
    """这一段跑的是哪个程序、行不行。sure=False：只是猜这个词是个程序名，认得出来的才算。"""
    while seg and re.match(r"\w+=", seg[0]):                                      # GIT_DIR=x git push
        seg = seg[1:]
    if not seg:
        return ""
    head, args = seg[0].lstrip("({@&"), [a.strip("(){}") for a in seg[1:]]
    if head.startswith("$"):                                                     # PowerShell 的变量：$x = git push / & $g commit
        if "=" in head or args[:1] in (["="], ["+="]):
            return _anywhere(seg[1:])
        return HIDDEN if sure and args else ""
    if sure and re.search(r"%\w+%|![\w]+!", head):
        return HIDDEN
    if re.match(r"\w+://", head):                                                # start 网址：拿浏览器打开
        return OUT
    name = _name(head)
    if name in _CARRIERS or not name:
        return _anywhere(seg[1:])
    if name == "git":
        return "" if _git_reads(args) else GIT
    if name in ("gh", "glab", "hub"):
        return "" if _gh_reads(args) else OUT
    if name in ("python", "python3", "py") and "-m" in args[:-1]:                # python -m twine upload
        return _program(args[args.index("-m") + 1:], sure)
    if name in _BUILDERS:
        said = {re.split(r"[:=]", a.lower())[0] for a in args}
        if name in _RUNNERS and (why := _anywhere(args)):
            return why
        return OUT if said & _SENDS or "--push" in said or name in ("hg", "svn", "bzr", "jj", "sl") and "commit" in said else ""
    if name in _SERVICES:
        return OUT
    if name in _FETCHERS:
        return OUT if _sends(name, args) else ""
    return SYSTEM if name in _SYSTEM else GONE if name in _DELETES else ""


def _anywhere(words) -> str:
    return next((why for i in range(len(words)) if (why := _program(words[i:], sure=False))), "")


def _sends(name, args) -> bool:
    """curl 这类带着东西发出去，还是只取。"""
    if name in ("http", "https", "xh", "httpie"):
        return any(a.upper() in ("POST", "PUT", "PATCH", "DELETE") or re.match(r"[\w.-]+(?::?=|@)", a) for a in args)
    low = [a if name in ("curl", "wget") and len(a) > 1 and not a.startswith("--") else a.lower() for a in args]
    for i, a in enumerate(low):
        method = re.fullmatch(r"(?:-X|--request|--method|-method)(?:[=:]?(\w+))?", a) or re.fullmatch(r"-[a-zA-Z]*X(\w*)", a)
        if method:
            if (method[1] or (low[i + 1] if i + 1 < len(low) else "")).upper() not in ("GET", "HEAD", "OPTIONS"):
                return True
        elif _SENDING.fullmatch(a):
            return True
    return False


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
    if sub == "branch":
        return not any(_BRANCH_WRITES.fullmatch(a) for a in options) and (not names or any(_LISTING.fullmatch(a) for a in options))
    if sub == "tag":
        return not rest or not any(re.fullmatch(r"-[a-z]*[dfasmFu]|--(?:delete|force|annotate|sign|message.*|file.*|local-user.*)", a) for a in options) and any(
            _LISTING.fullmatch(a) for a in options)
    if sub == "config":
        reads = any(a in ("--get", "--get-all", "--get-regexp", "--list", "-l", "--get-urlmatch") for a in options) or first in ("get", "list")
        return reads or len(names) == 1 and not any(a in ("--add", "--unset", "--unset-all", "--edit", "-e", "--remove-section", "--replace-all") for a in options)
    if sub == "apply":
        return any(a in ("--stat", "--numstat", "--summary", "--check") for a in options) and "--apply" not in options
    return {"stash": ("list", "show"), "remote": ("", "show", "get-url"), "worktree": ("list",), "reflog": ("", "show"), "submodule": ("", "status", "summary"),
            "notes": ("", "list", "show"), "bundle": ("verify", "list-heads"), "bisect": ("log", "view")}.get(sub, (None,)).__contains__(first)


def _gh_reads(args) -> bool:
    kept, i = [], 0
    while i < len(args):
        if args[i] in ("-R", "--repo", "--hostname"):
            i += 1
        elif not args[i].startswith("-") or args[i] in ("--version", "--help"):
            kept.append(args[i].lower())
        i += 1
    return not kept or kept[0] in ("--version", "--help", "version", "help", "status", "search") or kept[0] != "api" and kept[1:2] != [] and kept[1] in (
        "list", "view", "status", "diff", "checks", "--help")
