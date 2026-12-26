"""从锁文件里读出装了哪些依赖、哪个版本：核对已知漏洞用（tools_deps.py）。

只认**写死了版本**的：锁文件，和 requirements 里 `==` 的那些。`>=1.0` 这种装出来是哪个版本看不出来，数出来有几条、照实说，不猜。
本地路径、git 地址、工作区里自己的包不算：漏洞库里没有它们，名字也不该发出去。不是从公开仓库装的（`inner`）名字照样要查，确认卡上单独列在最前面。
认不出来的、没读的都要留下话（`bad`、`scan` 的第二个返回值）：漏查了还说「没有已知漏洞」，比不查更糟。
"""
import json
import os
import re
import tomllib
from collections import namedtuple
from urllib.parse import unquote

Dep = namedtuple("Dep", "ecosystem name version")
SKIP_DIRS = frozenset("node_modules .git .venv venv env site-packages dist build target vendor __pycache__ .tox .nox .gradle .idea .lingxi .claude bin obj".split())
MAX_FILE, MAX_FILES = 30_000_000, 200
_HOSTS = re.compile(r"://(?:[\w.-]+\.)?(?:npmjs\.org|yarnpkg\.com|npmmirror\.com|npm\.taobao\.org|pypi\.org|pythonhosted\.org|crates\.io|rubygems\.org|packagist\.org|nuget\.org|"
                    r"tencent\.com|tencentyun\.com|aliyun\.com|huaweicloud\.com|edu\.cn|cnpmjs\.org|nlark\.com|163\.com|pytorch\.org|github\.com/rust-lang|github\.com)(?=[:/]|$)", re.I)


def _private(url) -> bool:
    """不是公开仓库、也不是认得的镜像站。"""
    return "://" in str(url or "") and not _HOSTS.search(str(url))


class Found:
    """一个文件里读出来的。loose：没写死版本的有几条；bad：读不了的原因；inner：不是从公开仓库装的名字；more：里面引用的别的清单。"""

    def __init__(self, path, bad=""):
        self.path, self.deps, self.loose, self.bad, self.inner, self.more = path, set(), 0, bad, set(), []

    def add(self, ecosystem, name, version, source=""):
        """source：从哪个地址装的。"""
        name, version = str(name or "").strip(), str(version or "").strip()
        if re.fullmatch(r"[\w.@/:~+*!'()-]{1,199}", name) and re.fullmatch(r"[\w.+!~-]{1,79}", version):          # 名字要写在确认卡上：带换行的能冒充卡上的话
            self.deps.add(Dep(ecosystem, name, version))
            if _private(source):
                self.inner.add(name)
        else:
            self.loose += 1


def _npm(found, text):
    data = json.loads(text)
    if isinstance(data.get("packages"), dict):                                   # npm 7 以后
        for place, p in data["packages"].items():
            if "node_modules/" in place and not p.get("link") and _public(p.get("resolved")):
                found.add("npm", p.get("name") or place.rpartition("node_modules/")[2], p.get("version"), p.get("resolved"))
        return

    def walk(deps):
        for name, p in (deps or {}).items():
            version, resolved = str(p.get("version") or ""), p.get("resolved")
            if alias := re.fullmatch(r"npm:(@?[^@]+)@(.+)", version):
                name, version = alias.groups()
            if _public(resolved) and _public(version):
                found.add("npm", name, version, resolved)
            walk(p.get("dependencies"))
    walk(data.get("dependencies"))


def _public(resolved) -> bool:
    """从包仓库装的。镜像站的地址各式各样，只排掉明摆着不是的：git、本地文件。"""
    return not re.match(r"(?:git|file|link|workspace|ssh)[+:]|\.{0,2}/|https?://(?:codeload\.)?github\.com/", str(resolved or ""))


def _yarn(found, text):
    for block in re.split(r"\n(?=\S)", text):
        head, _, body = block.partition("\n")
        version = re.search(r'^[^\S\n]+"?version"?:?\s+"?([^"\s]+)"?', body, re.M)
        came = (re.search(r'^[^\S\n]+resolved\s+"([^"]+)"', body, re.M) or [0, ""])[1]
        if not version or head.startswith("#") or not _public(came):
            continue
        came = came or unquote((re.search(r"__archiveUrl=([^\"&\s]+)", body) or [0, ""])[1])
        spec = re.search(r'^[^\S\n]+resolution:\s+"([^"]+)"', body, re.M)                # yarn 2 以后，别名解开的在这里
        first = (spec[1] if spec else head.split(",")[0]).strip().strip('":')
        if re.search(r"@(?:workspace|portal|link|file|patch|git)[:+]", first):
            continue
        m = re.match(r"(@?[^@]+)@(?:npm:(@?[^@]+)@)?", first)
        if m:
            found.add("npm", m[2] or m[1], version[1], came)


def _pnpm(found, text):
    section = re.search(r"^packages:\n(.*?)(?=^\S|\Z)", text, re.M | re.S)
    for key, rest in re.findall(r"^ {2}(\S[^\n]*?):[^\S\n]*((?:\{.*)?(?:\n {3,}.*|\n(?=\n))*)", section[1] if section else "", re.M):
        key = key.strip("'\"").lstrip("/").split("(")[0]
        # 前面可能写着从哪个仓库来的；版本后面的 _… 是配套的包，名字里也有下划线（@types/babel__core）
        m = re.fullmatch(r"([\w-]+(?:\.[\w-]+)+(?::\d+)?/)?(@[^/]+/[^/@]+|[^/@]+)[@/](\d[^/@_]*)(?:_.*)?", key)
        if m:
            found.add("npm", m[2], m[3], f"https://{m[1]}" if m[1] else (re.search(r"tarball: ([^\s,}]+)", rest) or [0, ""])[1])


def _bun(found, text):
    """带尾逗号的 JSON：每一条是 "放在哪": ["名字@版本", …]。"""
    section = re.search(r'^[^\S\n]*"packages":\s*\{\n(.*)', text, re.M | re.S)
    for name, version, came in re.findall(r'^[^\S\n]*"[^"\n]+":\s*\["(@?[^@"\n]+)@(\d[^"\n]*)"(?:,\s*"([^"\n]*)")?', section[1] if section else "", re.M):
        found.add("npm", name, version, came)


def _requirements(found, text):
    private = any(_private(u) for u in re.findall(r"^[^\S\n]*(?:-i|--index-url|--extra-index-url)[\s=]+(\S+)", text, re.M))
    for line in re.sub(r"\\\n", " ", text).splitlines():
        line = re.split(r"\s#|^#", line)[0].strip()
        if m := re.match(r"(?:-r|-c|--requirement|--constraint)[\s=]*(\S+)", line):
            found.more.append(m[1])
        if not line or line.startswith("-") or "://" in line or line.startswith((".", "/")):
            continue
        m = re.match(r"([A-Za-z0-9][\w.-]*)\s*(?:\[[^\]]*\])?\s*(?:===?\s*([\w.+!-]+)(?=\s*(?:;|--|,|$)))?", line)
        if m and m[2] and "*" not in line.split(";")[0]:
            found.add("PyPI", m[1], m[2])
            if private:                                  # 看不出哪个是从那儿来的，都当是
                found.inner.add(m[1])
        elif m:
            found.loose += 1


def _toml(ecosystem):
    def read(found, text):
        for p in tomllib.loads(text).get("package") or []:
            source = p.get("source")
            if p.get("path") or p.get("git") or p.get("url"):                       # pdm 这样写本地的、git 的
                continue
            if ecosystem == "crates.io" and not source:                             # 工作区里自己的
                continue
            if isinstance(source, dict) and not (source.get("registry") or source.get("type") in ("legacy", "pypi", "primary", "supplemental", "explicit")):
                continue
            if isinstance(source, str) and not source.startswith(("registry+", "sparse+")):
                continue
            found.add(ecosystem, p.get("name"), p.get("version"), source if isinstance(source, str) else (source or {}).get("registry") or (source or {}).get("url"))
    return read


def _pipfile(found, text):
    data = json.loads(text)
    urls = {s.get("name"): s.get("url") for s in (data.get("_meta") or {}).get("sources") or []}
    for part in ("default", "develop"):
        for name, p in (data.get(part) or {}).items():
            version = str(p.get("version") or "")
            if version.startswith("=="):
                found.add("PyPI", name, version[2:], urls.get(p.get("index")))


def _go(found, text):
    needs, swaps, block = [], {}, ""
    for line in text.splitlines():
        words = line.split("//")[0].split()
        if not words or words[0] == ")":
            block = "" if words else block
            continue
        if not block and words[-1] == "(":
            block = words[0]
            continue
        kind, words = (block, words) if block else (words[0], words[1:])
        words = [w.strip('"`') for w in words]
        if kind == "require" and len(words) > 1:
            needs.append((words[0], words[1]))
        elif kind == "replace" and "=>" in words:
            i = words.index("=>")
            old, new = words[:i], words[i + 1:]
            if old and new:
                swaps[old[0], old[1] if len(old) > 1 else ""] = new
    for name, version in needs:
        new = swaps.get((name, version)) or swaps.get((name, ""))
        if new:                                          # 换成另一个模块就查换上的；换成本地文件夹的不查
            if len(new) < 2:
                continue
            name, version = new[:2]
        found.add("Go", name, version.removeprefix("v").removesuffix("+incompatible"))


def _gem(found, text):
    for section in re.findall(r"^GEM\n(.*?)(?=^\S|\Z)", text, re.M | re.S):          # 几个源就有几段
        came = max(re.findall(r"^ {2}remote: (\S+)", section, re.M), key=_private, default="")
        for name, version in re.findall(r"^ {4}(\S+) \(([^)]+)\)$", section, re.M):
            found.add("RubyGems", name, re.split(r"-(?=[a-z])", version)[0], came)


def _composer(found, text):
    data = json.loads(text)
    for p in [*(data.get("packages") or []), *(data.get("packages-dev") or [])]:
        if (p.get("dist") or {}).get("type") != "path":
            found.add("Packagist", p.get("name"), str(p.get("version") or "").removeprefix("v"), (p.get("dist") or {}).get("url"))


def _nuget(found, text):
    for one in (json.loads(text).get("dependencies") or {}).values():
        for name, p in one.items():
            if p.get("type") != "Project":
                found.add("NuGet", name, p.get("resolved"))


def _packages_config(found, text):
    for tag in re.findall(r"<package\b[^>]*>", re.sub(r"<!--.*?-->", "", text, flags=re.S)):
        part = dict(re.findall(r"""\b(id|version)\s*=\s*["']([^"']+)""", tag))
        found.add("NuGet", part.get("id"), part.get("version"))


def _csproj(found, text):
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S).replace("'", '"')
    for tag in re.findall(r"<PackageReference\b[^>]*?(?:/>|>.*?</PackageReference>)", text, re.S):
        name, version = re.search(r'Include\s*=\s*"([^"]+)"', tag), re.search(r'Version\s*=\s*"([^"]+)"|<Version>([^<]+)<', tag)
        if name and version and re.fullmatch(r"\d[\w.+-]*", (version[1] or version[2]).strip()):
            found.add("NuGet", name[1], (version[1] or version[2]).strip())
        elif name:
            found.loose += 1


def _gradle(found, text):
    for group, name, version in re.findall(r"^([\w.-]+):([\w.-]+):([\w.+-]+)=", text, re.M):
        found.add("Maven", f"{group}:{name}", version)


def _pom(found, text):
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    given = dict(re.findall(r"<([\w.-]+)>([^<>]+)</\1>", (re.search(r"<properties>(.*?)</properties>", text, re.S) or [0, ""])[1]))
    for one in re.findall(r"<dependency>(.*?)</dependency>", text, re.S):
        one = re.sub(r"<exclusions>.*?</exclusions>", "", one, flags=re.S)          # 里面也有 groupId / artifactId，是不要的那几个
        part = dict(re.findall(r"<(groupId|artifactId|version)>\s*([^<>]+?)\s*</\1>", one))
        version = re.sub(r"\$\{([\w.-]+)\}", lambda m: given.get(m[1], m[0]).strip(), part.get("version", ""))
        if part.get("groupId") and part.get("artifactId") and re.fullmatch(r"\d[\w.+-]*", version):
            found.add("Maven", f"{part['groupId']}:{part['artifactId']}", version)
        else:
            found.loose += 1


READERS = {
    "package-lock.json": _npm, "npm-shrinkwrap.json": _npm, "yarn.lock": _yarn, "pnpm-lock.yaml": _pnpm, "bun.lock": _bun, "poetry.lock": _toml("PyPI"), "uv.lock": _toml("PyPI"),
    "pdm.lock": _toml("PyPI"), "pipfile.lock": _pipfile, "cargo.lock": _toml("crates.io"), "go.mod": _go, "gemfile.lock": _gem, "composer.lock": _composer,
    "packages.lock.json": _nuget, "packages.config": _packages_config, "gradle.lockfile": _gradle, "pom.xml": _pom,
}
# 有它没有锁文件：说得出为什么没查
WITHOUT_LOCK = {"package.json": ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock"), "cargo.toml": ("cargo.lock",),
                "gemfile": ("gemfile.lock",), "composer.json": ("composer.lock",), "pyproject.toml": ("poetry.lock", "uv.lock", "pdm.lock", "requirements.txt"), "pipfile": ("pipfile.lock",),
                "build.gradle": ("gradle.lockfile",), "build.gradle.kts": ("gradle.lockfile",), "setup.py": ("requirements.txt", "poetry.lock", "uv.lock", "pdm.lock", "pipfile.lock"),
                "setup.cfg": ("requirements.txt", "poetry.lock", "uv.lock", "pdm.lock", "pipfile.lock"), "environment.yml": (), "environment.yaml": ()}
# 里面写了这些才算真有依赖：每个 pyproject.toml 都说一句「没有锁文件」就没人看了
_HAS_DEPS = {"pyproject.toml": r"^[^\S\n]*dependencies\s*=\s*\[\s*[\"'\n]|^\[tool\.poetry\.(?:group\.[\w.-]+\.)?dependencies\]|^\[project\.optional-dependencies\]|^\[dependency-groups\]",
             "setup.py": r"\binstall_requires\s*=", "setup.cfg": r"^install_requires\s*=", "environment.yml": r"^dependencies:", "environment.yaml": r"^dependencies:", "build.gradle": r"^[^\S\n]*dependencies\s*\{", "build.gradle.kts": r"^[^\S\n]*dependencies\s*\{"}          # 行首的空白不写 \s*：\s 跨行，一长串空行是平方
_WORKSPACE = {"package.json": ("package.json", "pnpm-workspace.yaml"), "cargo.toml": ("cargo.toml",), "pyproject.toml": ("pyproject.toml",)}          # Gradle 不算：它的锁文件每个子项目各一份


def reader(path):
    folder, low = os.path.basename(os.path.dirname(path)).lower(), os.path.basename(path).lower()
    if low in READERS:
        return READERS[low]
    if re.fullmatch(r"(?:[\w.-]*requirements[\w.-]*|constraints[\w.-]*)\.(?:txt|lock|in)", low) or folder in ("requirements", "reqs") and low.endswith((".txt", ".in")):          # requirements/base.txt
        return _requirements
    return _csproj if low.endswith((".csproj", ".fsproj", ".vbproj")) else None


def read(path) -> Found:
    found = Found(path)
    try:
        if os.path.getsize(path) > MAX_FILE:
            raise ValueError("文件太大")
        text = _text(path)
        reader(path)(found, text)
        if text.strip() and not (found.deps or found.loose or found.more or found.bad):
            found.bad = "一条依赖都没读出来，可能本来就没有"
    except (OSError, ValueError, AttributeError, TypeError, KeyError, RecursionError) as e:          # 手改坏了、格式不认识：说出来，不当成没有依赖
        found.bad = f"{type(e).__name__}: {str(e)[:120]}"
    return found


def _text(path) -> str:
    """Windows 自带的 PowerShell 里 pip freeze > requirements.txt 存的是 UTF-16。读不了抛 OSError。"""
    with open(path, "rb") as f:
        raw = f.read(MAX_FILE)
    code = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    return raw.decode(code, "replace").replace("\r\n", "\n").replace("\r", "\n")


def _peek(path) -> str:
    try:
        return _text(path)
    except OSError:
        return ""


def _members(path) -> tuple[list, list]:
    """工作区的根上写着哪些文件夹是它的、哪些不是：(要的, 不要的)。不是工作区就都是空的。"""
    text, name = _peek(path), os.path.basename(path).lower()
    try:
        if name == "package.json":
            had = json.loads(text).get("workspaces") or []
            had = had.get("packages") or [] if isinstance(had, dict) else had
        elif name == "pnpm-workspace.yaml":
            had = re.findall(r"^[^\S\n]+-\s*['\"]?([^'\"\n#]+)", (re.search(r"^packages:[^\n]*\n((?:[ \t]+.*\n?|\n)*)", text, re.M) or [0, ""])[1], re.M)
        else:
            data = tomllib.loads(text)
            data = data.get("workspace") if name == "cargo.toml" else ((data.get("tool") or {}).get("uv") or {}).get("workspace")
            return list((data or {}).get("members") or []), list((data or {}).get("exclude") or [])
    except (ValueError, AttributeError, TypeError):
        return [], []
    had = [str(h).strip() for h in had]
    return [h for h in had if not h.startswith("!")], [h[1:] for h in had if h.startswith("!")]


def _is_one(rel, globs) -> bool:
    def way(glob):
        parts = re.split(r"(\*\*|\*|\?)", str(glob).replace("\\", "/").removeprefix("./").strip("/"))
        return "".join({"**": ".*", "*": "[^/]*", "?": "[^/]"}.get(p, re.escape(p)) for p in parts)
    return any(re.fullmatch(way(g), rel) for g in globs)


def _covered(here, name, within) -> bool:
    """上面某一层是工作区的根、有锁文件，而且名单里有它：依赖都在那一份里。"""
    at = here
    while at != within and os.path.dirname(at) != at:
        at = os.path.dirname(at)
        try:
            names = {n.lower() for n in os.listdir(at)}
        except OSError:
            continue
        if names & set(WITHOUT_LOCK[name]):
            rel = os.path.relpath(here, at).replace("\\", "/")
            for n in _WORKSPACE.get(name, ()):
                mine, out = _members(os.path.join(at, n)) if n in names else ([], [])
                if _is_one(rel, mine) and not _is_one(rel, out):
                    return True
    return False


def _includes(got, within):
    """requirements 里 -r 的那些，名字不一定认得（requirements/base.txt）。"""
    done, waiting = {os.path.normcase(os.path.realpath(f.path)) for f in got}, [(f, m) for f in got for m in f.more]
    while waiting:
        f, name = waiting.pop(0)
        path = os.path.normpath(os.path.join(os.path.dirname(f.path), name))
        real, home = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(within))
        if real in done or len(got) >= MAX_FILES:
            continue
        done.add(real)
        if not real.startswith(home.rstrip(os.sep) + os.sep) or not os.path.isfile(path):
            got.append(Found(f.path, f"里面引用的 {name} {'在项目外面' if '://' not in name and os.path.isfile(path) else '找不到'}"))
            continue
        one = Found(path)
        try:
            _requirements(one, _text(path))
        except (OSError, ValueError, RecursionError) as e:
            one.bad = type(e).__name__
        got.append(one)
        waiting += [(one, m) for m in one.more]


def scan(root, within=None) -> tuple[list, list]:
    """一个文件夹下所有认得的：([Found], [没读的——(路径, 为什么)])。root 也可以就是一个文件；within：项目的根，引用的文件不能出去。"""
    within = within or (os.path.dirname(root) if os.path.isfile(root) else root)
    if os.path.isfile(root):
        got = [read(root)] if reader(root) else []
        _includes(got, within)
        return got, []
    got, left, over = [], [], 0
    for here, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP_DIRS)
        low = {n.lower() for n in names}
        for n in sorted(names):
            path, kind = os.path.join(here, n), n.lower()
            if reader(path):
                if len(got) < MAX_FILES:
                    got.append(read(path))
                else:
                    over += 1
            elif kind == "bun.lockb":
                left.append((path, "是二进制的，读不了：用 bun install --save-text-lockfile 换成 bun.lock"))
            elif kind in WITHOUT_LOCK and not low & {*WITHOUT_LOCK[kind], *(("bun.lockb",) if kind == "package.json" else ())}:
                if (kind not in _HAS_DEPS or re.search(_HAS_DEPS[kind], _peek(path), re.M)) and not _covered(here, kind, within):
                    left.append((path, "没有锁文件，看不出装的是哪个版本"))
    _includes(got, within)
    if over:
        left.append((root, f"认得的文件超过 {MAX_FILES} 个，还有 {over} 个没读：缩小到一个文件夹再查"))
    return got, left
