"""从锁文件里读出装了哪些依赖、哪个版本：核对已知漏洞用（tools_deps.py）。

只认**写死了版本**的：锁文件，和 requirements 里 `==` 的那些。`>=1.0` 这种装出来是哪个版本看不出来，数出来有几条、照实说，不猜。
本地路径、git 地址、工作区里自己的包不算：漏洞库里没有它们，名字也不该发出去。
"""
import json
import os
import re
import tomllib
from collections import namedtuple

Dep = namedtuple("Dep", "ecosystem name version")
SKIP_DIRS = frozenset("node_modules .git .venv venv env site-packages dist build target vendor __pycache__ .tox .nox .gradle .idea .lingxi .claude bin obj".split())
MAX_FILE, MAX_FILES = 30_000_000, 60


class Found:
    """一个文件里读出来的。loose：没写死版本的有几条；bad：读不了的原因。"""

    def __init__(self, path):
        self.path, self.deps, self.loose, self.bad = path, set(), 0, ""

    def add(self, ecosystem, name, version):
        version = str(version or "").strip()
        if name and re.fullmatch(r"[\w.+!~-]+", version) and len(version) < 80 and len(name) < 200:
            self.deps.add(Dep(ecosystem, name.strip(), version))


def _npm(found, text):
    data = json.loads(text)
    if isinstance(data.get("packages"), dict):                                   # npm 7 以后
        for place, p in data["packages"].items():
            if "node_modules/" in place and not p.get("link") and _public(p.get("resolved")):
                found.add("npm", p.get("name") or place.rpartition("node_modules/")[2], p.get("version"))
        return

    def walk(deps):
        for name, p in (deps or {}).items():
            version, resolved = str(p.get("version") or ""), p.get("resolved")
            if alias := re.fullmatch(r"npm:(@?[^@]+)@(.+)", version):
                name, version = alias.groups()
            if _public(resolved):
                found.add("npm", name, version)
            walk(p.get("dependencies"))
    walk(data.get("dependencies"))


def _public(resolved) -> bool:
    """从包仓库装的。镜像站的地址各式各样，只排掉明摆着不是的：git、本地文件。"""
    return not re.match(r"(?:git|file|link|workspace|ssh)[+:]|\.{0,2}/|https?://(?:codeload\.)?github\.com/", str(resolved or ""))


def _yarn(found, text):
    for block in re.split(r"\n(?=\S)", text):
        head, _, body = block.partition("\n")
        version = re.search(r'^\s+"?version"?:?\s+"?([^"\s]+)"?', body, re.M)
        if not version or head.startswith("#") or not _public((re.search(r'^\s+resolved\s+"([^"]+)"', body, re.M) or [0, ""])[1]):
            continue
        spec = re.search(r'^\s+resolution:\s+"([^"]+)"', body, re.M)                # yarn 2 以后，别名解开的在这里
        first = (spec[1] if spec else head.split(",")[0]).strip().strip('":')
        if re.search(r"@(?:workspace|portal|link|file|patch|git)[:+]", first):
            continue
        m = re.match(r"(@?[^@]+)@(?:npm:(@?[^@]+)@)?", first)
        if m:
            found.add("npm", m[2] or m[1], version[1])


def _pnpm(found, text):
    section = re.search(r"^packages:\n(.*?)(?=^\S|\Z)", text, re.M | re.S)
    for key in re.findall(r"^ {2}(\S[^\n]*?):[^\S\n]*(?:\{.*)?$", section[1] if section else "", re.M):
        key = re.split(r"[(_]", key.strip("'\"").lstrip("/"))[0]
        m = re.fullmatch(r"(@[^/]+/[^/@]+|[^/@]+)[@/](\d[^/@]*)", key)
        if m:
            found.add("npm", *m.groups())


def _requirements(found, text):
    for line in re.sub(r"\\\n", " ", text).splitlines():
        line = re.split(r"\s#|^#", line)[0].strip()
        if not line or line.startswith("-") or "://" in line or line.startswith((".", "/")):
            continue
        m = re.match(r"([A-Za-z0-9][\w.-]*)\s*(?:\[[^\]]*\])?\s*(?:===?\s*([\w.+!-]+)(?=\s*(?:;|--|,|$)))?", line)
        if m and m[2] and "*" not in line.split(";")[0]:
            found.add("PyPI", m[1], m[2])
        elif m:
            found.loose += 1


def _toml(ecosystem):
    def read(found, text):
        for p in tomllib.loads(text).get("package") or []:
            source = p.get("source")
            if ecosystem == "crates.io" and not source:                             # 工作区里自己的
                continue
            if isinstance(source, dict) and not (source.get("registry") or source.get("type") in ("legacy", "pypi", "primary", "supplemental", "explicit")):
                continue
            if isinstance(source, str) and not source.startswith(("registry+", "sparse+")):
                continue
            found.add(ecosystem, p.get("name"), p.get("version"))
    return read


def _pipfile(found, text):
    data = json.loads(text)
    for part in ("default", "develop"):
        for name, p in (data.get(part) or {}).items():
            version = str(p.get("version") or "")
            if version.startswith("=="):
                found.add("PyPI", name, version[2:])


def _go(found, text):
    swapped = set(re.findall(r"^\s*(?:replace\s+)?(\S+)(?:\s+v\S+)?\s+=>", text, re.M))
    for name, version in re.findall(r"^\s*(?:require\s+)?([\w.-]+\.[\w.-]+/\S+|gopkg\.in/\S+)\s+v(\S+)", text, re.M):
        if name not in swapped:
            found.add("Go", name, version.removesuffix("+incompatible"))


def _gem(found, text):
    section = re.search(r"^GEM\n(.*?)(?=^\S|\Z)", text, re.M | re.S)
    for name, version in re.findall(r"^ {4}(\S+) \(([^)]+)\)$", section[1] if section else "", re.M):
        found.add("RubyGems", name, re.split(r"-(?=[a-z])", version)[0])


def _composer(found, text):
    data = json.loads(text)
    for p in [*(data.get("packages") or []), *(data.get("packages-dev") or [])]:
        if (p.get("dist") or {}).get("type") != "path":
            found.add("Packagist", p.get("name"), str(p.get("version") or "").removeprefix("v"))


def _nuget(found, text):
    for one in (json.loads(text).get("dependencies") or {}).values():
        for name, p in one.items():
            if p.get("type") != "Project":
                found.add("NuGet", name, p.get("resolved"))


def _csproj(found, text):
    for tag in re.findall(r"<PackageReference\b[^>]*?(?:/>|>.*?</PackageReference>)", text, re.S):
        name, version = re.search(r'Include="([^"]+)"', tag), re.search(r'Version="([^"]+)"|<Version>([^<]+)<', tag)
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
        part = dict(re.findall(r"<(groupId|artifactId|version)>\s*([^<>]+?)\s*</\1>", one))
        version = re.sub(r"\$\{([\w.-]+)\}", lambda m: given.get(m[1], m[0]).strip(), part.get("version", ""))
        if part.get("groupId") and part.get("artifactId") and re.fullmatch(r"\d[\w.+-]*", version):
            found.add("Maven", f"{part['groupId']}:{part['artifactId']}", version)
        else:
            found.loose += 1


READERS = {
    "package-lock.json": _npm, "npm-shrinkwrap.json": _npm, "yarn.lock": _yarn, "pnpm-lock.yaml": _pnpm, "poetry.lock": _toml("PyPI"), "uv.lock": _toml("PyPI"),
    "pdm.lock": _toml("PyPI"), "pipfile.lock": _pipfile, "cargo.lock": _toml("crates.io"), "go.mod": _go, "gemfile.lock": _gem, "composer.lock": _composer,
    "packages.lock.json": _nuget, "gradle.lockfile": _gradle, "pom.xml": _pom,
}
# 有它没有锁文件：说得出为什么没查
WITHOUT_LOCK = {"package.json": ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb"), "cargo.toml": ("cargo.lock",),
                "gemfile": ("gemfile.lock",), "composer.json": ("composer.lock",)}


def reader(name):
    low = name.lower()
    if low in READERS:
        return READERS[low]
    if re.fullmatch(r"(?:[\w.-]*requirements[\w.-]*|constraints[\w.-]*)\.(?:txt|lock|in)", low):
        return _requirements
    return _csproj if low.endswith((".csproj", ".fsproj", ".vbproj")) else None


def read(path) -> Found:
    found = Found(path)
    try:
        if os.path.getsize(path) > MAX_FILE:
            raise ValueError("文件太大")
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            reader(os.path.basename(path))(found, f.read().replace("\r\n", "\n"))
    except (OSError, ValueError, AttributeError, TypeError, KeyError) as e:          # 手改坏了、格式不认识：说出来，不当成没有依赖
        found.bad = f"{type(e).__name__}: {str(e)[:120]}"
    return found


def scan(root) -> tuple[list, list]:
    """一个文件夹下所有认得的：([Found], [有清单没锁文件的])。root 也可以就是一个文件。"""
    if os.path.isfile(root):
        return ([read(root)] if reader(os.path.basename(root)) else []), []
    got, bare = [], []
    for here, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP_DIRS)
        low = {n.lower() for n in names}
        for n in sorted(names):
            if reader(n) and len(got) < MAX_FILES:
                got.append(read(os.path.join(here, n)))
            elif n.lower() in WITHOUT_LOCK and not low & set(WITHOUT_LOCK[n.lower()]):
                bare.append(os.path.join(here, n))
    return got, bare
