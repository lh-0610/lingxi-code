"""从锁文件里读依赖（src/dep_files.py）：每种格式一小份。"""
import time

import pytest

from src import dep_files as D

NPM = """{"lockfileVersion": 3, "packages": {"": {"name": "我的", "version": "1.0.0"}, "node_modules/lodash": {"version": "4.17.15", "resolved": "https://registry.npmmirror.com/lodash"},
 "node_modules/a/node_modules/@b/c": {"version": "1.2.3"}, "node_modules/x": {"name": "real-x", "version": "2.0.0"}, "node_modules/自己的": {"link": true, "resolved": "packages/p"},
 "node_modules/g": {"version": "1.0.0", "resolved": "git+ssh://git@github.com/a/g.git#1"}, "packages/p": {"version": "9.9.9"}}}"""
NPM1 = '{"dependencies": {"a": {"version": "1.0.0", "dependencies": {"b": {"version": "2.0.0"}}}, "c": {"version": "npm:real-c@3.0.0"}, "d": {"version": "git+https://x/d.git"}}}'
YARN = '''# yarn lockfile v1


"@babel/core@^7.0.0", "@babel/core@^7.1.0":
  version "7.1.0"
  resolved "https://registry.yarnpkg.com/x"

lodash@^4.0.0:
  version "4.17.15"

mine@./mine:
  version "0.0.0"
  resolved "file:./mine"
'''
YARN2 = '''__metadata:
  version: 6

"lodash@npm:^4.0.0":
  version: 4.17.15
  resolution: "lodash@npm:4.17.15"

"nick@npm:real@^1.0.0":
  version: 1.2.0
  resolution: "real@npm:1.2.0"

"app@workspace:.":
  version: 0.0.0-use.local
  resolution: "app@workspace:."
'''
PNPM = """lockfileVersion: '9.0'

importers:
  .:
    dependencies:
      lodash:
        specifier: ^4
        version: 4.17.15

packages:

  '@babel/core@7.0.0':
    resolution: {integrity: x}
  lodash@4.17.15:
    resolution: {integrity: x}
  /old/1.2.3:
    dev: true
  /@o/ld/2.0.0_react@17.0.0:
    dev: true
  /peer@1.0.0(react@18.0.0):
    dev: true
  '@types/babel__core@7.20.5':
    resolution: {integrity: x}
  /string_decoder/1.3.0_x@1.0.0:
    dev: true
  lodash._getnative@3.9.1:
    resolution: {integrity: x}

snapshots:

  never@9.9.9: {}
"""
REQ = """# 说明 a==1
Django==3.2.0  # 注释
requests[socks]==2.32.5 ; python_version > "3"
hashed==1.0 \\
    --hash=sha256:abc
loose>=1
star==1.*
-r other.txt
-e ./mine
git+https://x/y.git
"""
POETRY = '[[package]]\nname = "a"\nversion = "1.0"\n[[package]]\nname = "g"\nversion = "2.0"\n[package.source]\ntype = "git"\nurl = "x"\n'
UV = '[[package]]\nname = "a"\nversion = "1.0"\nsource = { registry = "https://pypi.org/simple" }\n[[package]]\nname = "me"\nversion = "0.1"\nsource = { editable = "." }\n'
CARGO = '[[package]]\nname = "me"\nversion = "0.1.0"\n[[package]]\nname = "serde"\nversion = "1.0.1"\nsource = "registry+https://github.com/rust-lang/crates.io-index"\n[[package]]\nname = "g"\nversion = "1.0.0"\nsource = "git+https://x"\n'
BUN = """{
  "lockfileVersion": 1,
  "workspaces": { "": { "name": "app", "dependencies": { "lodash": "^4" } } },
  "packages": {
    "@babel/core": ["@babel/core@7.0.0", "", { "dependencies": { "x": "1.0.0" } }, "sha512-a=="],
    "lodash": ["lodash@4.17.15", "", {}, "sha512-b=="],
    "mine": ["mine@workspace:packages/mine"],
    "nick": ["real@2.0.0", "", {}, "sha512-c=="],
  }
}
"""
GO = "module example.com/me\n\ngo 1.22\n\nrequire (\n\tgithub.com/gin-gonic/gin v1.6.0\n\tgithub.com/old/x v2.0.0+incompatible // indirect\n\tgithub.com/swap/y v1.0.0\n)\nrequire golang.org/x/net v0.1.0\n\nreplace github.com/swap/y => ../y\n"
GO2 = """module me

require (
	go.starlark.net v0.1.0
	example.com/one v1.0.0
	example.com/two v1.5.0
	"example.com/three" v1.0.0
)

exclude (
	example.com/never v9.9.9
)
replace (
	example.com/one => example.com/one v1.0.9
	example.com/two v1.4.0 => ../two
	example.com/three => example.org/fork v3.0.0
)
retract v1.0.0
tool example.com/cmd/x
"""
GEM = "PATH\n  remote: .\n  specs:\n    mine (0.1)\n\nGEM\n  remote: https://rubygems.org/\n  specs:\n    rack (2.0.1)\n      x (>= 1)\n    nokogiri (1.13.0-x86_64-linux)\n\nPLATFORMS\n  ruby\n"
POM = """<project><properties><v.log>2.14.0</v.log></properties><dependencies><dependency><groupId>org.apache.logging.log4j</groupId><artifactId>log4j-core</artifactId>
<version>${v.log}</version></dependency><dependency><groupId>a</groupId><artifactId>b</artifactId></dependency></dependencies><!-- <dependency><groupId>x</groupId></dependency> --></project>"""


@pytest.mark.parametrize("name, text, want, loose", [
    ("package-lock.json", NPM, {("npm", "lodash", "4.17.15"), ("npm", "@b/c", "1.2.3"), ("npm", "real-x", "2.0.0")}, 0),
    ("package-lock.json", NPM1, {("npm", "a", "1.0.0"), ("npm", "b", "2.0.0"), ("npm", "real-c", "3.0.0")}, 0),
    ("yarn.lock", YARN, {("npm", "@babel/core", "7.1.0"), ("npm", "lodash", "4.17.15")}, 0),
    ("yarn.lock", YARN2, {("npm", "lodash", "4.17.15"), ("npm", "real", "1.2.0")}, 0),
    ("pnpm-lock.yaml", PNPM, {("npm", "@babel/core", "7.0.0"), ("npm", "lodash", "4.17.15"), ("npm", "old", "1.2.3"), ("npm", "@o/ld", "2.0.0"), ("npm", "peer", "1.0.0"),
                                 ("npm", "@types/babel__core", "7.20.5"), ("npm", "string_decoder", "1.3.0"), ("npm", "lodash._getnative", "3.9.1")}, 0),
    ("bun.lock", BUN, {("npm", "lodash", "4.17.15"), ("npm", "@babel/core", "7.0.0"), ("npm", "real", "2.0.0")}, 0),
    ("requirements-dev.txt", REQ, {("PyPI", "Django", "3.2.0"), ("PyPI", "requests", "2.32.5"), ("PyPI", "hashed", "1.0")}, 2),
    ("poetry.lock", POETRY, {("PyPI", "a", "1.0")}, 0),
    ("uv.lock", UV, {("PyPI", "a", "1.0")}, 0),
    ("Pipfile.lock", '{"default": {"a": {"version": "==1.0"}, "b": {"path": "."}}, "develop": {"c": {"version": "==2"}}}', {("PyPI", "a", "1.0"), ("PyPI", "c", "2")}, 0),
    ("Cargo.lock", CARGO, {("crates.io", "serde", "1.0.1")}, 0),
    ("go.mod", GO, {("Go", "github.com/gin-gonic/gin", "1.6.0"), ("Go", "github.com/old/x", "2.0.0"), ("Go", "golang.org/x/net", "0.1.0")}, 0),
    ("go.mod", GO2, {("Go", "go.starlark.net", "0.1.0"), ("Go", "example.com/one", "1.0.9"), ("Go", "example.com/two", "1.5.0"), ("Go", "example.org/fork", "3.0.0")}, 0),
    ("Gemfile.lock", "GEM\n  remote: https://gems.corp/\n  specs:\n    pay (1.0)\n\n" + GEM, {("RubyGems", "rack", "2.0.1"), ("RubyGems", "nokogiri", "1.13.0"), ("RubyGems", "pay", "1.0")}, 0),
    ("pdm.lock", '[[package]]\nname = "a"\nversion = "1.0"\n[[package]]\nname = "mine"\nversion = "1.0"\npath = "./mine"\n[[package]]\nname = "g"\nversion = "1.0"\ngit = "x"\n', {("PyPI", "a", "1.0")}, 0),
    ("b.csproj", "<!-- <PackageReference Include='Old' Version='1.0' /> --><PackageReference Include='X' Version='1.0.0' />", {("NuGet", "X", "1.0.0")}, 0),
    ("pom.xml", "<dependency><groupId>org.apache.zookeeper</groupId><artifactId>zookeeper</artifactId><version>3.4.13</version><exclusions><exclusion><groupId>log4j</groupId><artifactId>log4j</artifactId></exclusion></exclusions></dependency>",
     {("Maven", "org.apache.zookeeper:zookeeper", "3.4.13")}, 0),
    ("yarn.lock", 'a@1:\n  version "1.0.0"\n\n"带\\n换行 是否允许@1":\n  version "1.0.0"\n', {("npm", "a", "1.0.0")}, 1),
    ("Gemfile.lock", GEM, {("RubyGems", "rack", "2.0.1"), ("RubyGems", "nokogiri", "1.13.0")}, 0),
    ("composer.lock", '{"packages": [{"name": "a/b", "version": "v1.2.0"}], "packages-dev": [{"name": "c/d", "version": "2.0.0", "dist": {"type": "path"}}]}', {("Packagist", "a/b", "1.2.0")}, 0),
    ("packages.lock.json", '{"dependencies": {"net8.0": {"Newtonsoft.Json": {"type": "Direct", "resolved": "12.0.1"}, "me": {"type": "Project"}}}}', {("NuGet", "Newtonsoft.Json", "12.0.1")}, 0),
    ("a.csproj", '<PackageReference Include="X" Version="1.0.0" /><PackageReference Include="Y"><Version>2.0</Version></PackageReference><PackageReference Include="Z" />', {("NuGet", "X", "1.0.0"), ("NuGet", "Y", "2.0")}, 1),
    ("gradle.lockfile", "# x\ncom.a:b:1.0=compileClasspath\nempty=\n", {("Maven", "com.a:b", "1.0")}, 0),
    ("pom.xml", POM, {("Maven", "org.apache.logging.log4j:log4j-core", "2.14.0")}, 1),
])
def test_each_kind(tmp_path, name, text, want, loose):
    (tmp_path / name).write_text(text, encoding="utf-8")
    got = D.scan(str(tmp_path))[0][0]
    assert (got.bad, {tuple(d) for d in got.deps}, got.loose) == ("", want, loose)
    (tmp_path / name).write_text(text.replace("\n", "\r\n"), encoding="utf-8-sig")
    assert {tuple(d) for d in D.read(str(tmp_path / name)).deps} == want, "Windows 的换行、带 BOM 也一样"


@pytest.mark.parametrize("name, text", [("package-lock.json", "{"), ("package-lock.json", "[]"), ("poetry.lock", "[[package"), ("composer.lock", '{"packages": 5}'), ("Pipfile.lock", '{"default": [1]}')])
def test_a_broken_one_is_said(tmp_path, name, text):
    (tmp_path / name).write_text(text, encoding="utf-8")
    assert D.read(str(tmp_path / name)).bad


def test_one_nested_too_deep_is_said(tmp_path):
    (tmp_path / "composer.lock").write_text('{"packages":' + "[" * 200_000, encoding="utf-8")
    assert "RecursionError" in D.read(str(tmp_path / "composer.lock")).bad


def test_where_it_looks(tmp_path):
    for place in (".", "web", "node_modules/a", ".venv/x", "web/node_modules/b"):
        (tmp_path / place).mkdir(parents=True, exist_ok=True)
        (tmp_path / place / "requirements.txt").write_text(f"a==1.{len(place)}\n", encoding="utf-8")
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    (tmp_path / "web" / "package.json").write_text("{}", encoding="utf-8")
    (tmp_path / "web" / "yarn.lock").write_text("", encoding="utf-8")
    got, bare = D.scan(str(tmp_path))
    assert sorted(f.path.replace(str(tmp_path), "").replace("\\", "/") for f in got) == ["/requirements.txt", "/web/requirements.txt", "/web/yarn.lock"], "装好的包自己的不算"
    assert [(b.replace(str(tmp_path), "").replace("\\", "/"), "没有锁文件" in why) for b, why in bare] == [("/package.json", True)]


def left(root):
    return {p.replace(str(root), "").replace("\\", "/"): why for p, why in D.scan(str(root))[1]}


def test_what_is_not_read_is_said(tmp_path, monkeypatch):
    """漏查了还说「没有已知漏洞」，比不查更糟。"""
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "a"\ndependencies = ["flask>=1"]\n', encoding="utf-8")
    (tmp_path / "build.gradle").write_text("dependencies {\n implementation 'a:b:1.0'\n}\n", encoding="utf-8")
    (tmp_path / "bun.lockb").write_bytes(b"\0")
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    assert set(left(tmp_path)) == {"/pyproject.toml", "/build.gradle", "/bun.lockb"} and "bun.lock" in left(tmp_path)["/bun.lockb"]
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\nline-length = 100\n", encoding="utf-8")
    (tmp_path / "build.gradle").write_text("task x {}\n", encoding="utf-8")
    assert set(left(tmp_path)) == {"/bun.lockb"}, "里面没有依赖的不唠叨"
    monkeypatch.setattr(D, "MAX_FILES", 2)
    for n in range(5):
        (tmp_path / f"requirements-{n}.txt").write_text(f"a==1.{n}\n", encoding="utf-8")
    got, more = D.scan(str(tmp_path))
    assert len(got) == 2 and any("还有 3 个没读" in why for _p, why in more)


def test_children_of_a_workspace_are_in_the_lock_above(tmp_path):
    child = tmp_path / "packages" / "a"
    child.mkdir(parents=True)
    (child / "package.json").write_text("{}", encoding="utf-8")
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    assert set(left(tmp_path)) == {"/packages/a/package.json"}, "上面有锁文件、但不是工作区：各管各的"
    (tmp_path / "package.json").write_text('{"workspaces": ["packages/*"]}', encoding="utf-8")
    assert left(tmp_path) == {} and [p for p, _ in D.scan(str(child), str(tmp_path))[1]] == [], "只查子文件夹也看得到上面"
    (tmp_path / "Cargo.toml").write_text('[workspace]\nmembers = ["packages/*"]\nexclude = ["packages/fuzz"]\n', encoding="utf-8")
    (tmp_path / "Cargo.lock").write_text("", encoding="utf-8")
    (child / "Cargo.toml").write_text("[package]\n", encoding="utf-8")
    assert left(tmp_path) == {}
    for place, name in (("packages/fuzz", "Cargo.toml"), ("examples/demo", "package.json")):
        (tmp_path / place).mkdir(parents=True)
        (tmp_path / place / name).write_text("{}" if name == "package.json" else "[package]\n", encoding="utf-8")
    assert set(left(tmp_path)) == {"/packages/fuzz/Cargo.toml", "/examples/demo/package.json"}, "名单里没有的、排除掉的，不在根上那份锁文件里"
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    (tmp_path / "pnpm-workspace.yaml").write_text("packages:\n  - 'packages/**'\n  - examples/*\n  - '!packages/a'\n", encoding="utf-8")
    assert set(left(tmp_path)) == {"/packages/fuzz/Cargo.toml", "/packages/a/package.json"}
    (tmp_path / "app").mkdir()
    (tmp_path / "gradle.lockfile").write_text("a:b:1.0=x\n", encoding="utf-8")
    (tmp_path / "settings.gradle").write_text("include 'app'", encoding="utf-8")
    (tmp_path / "app" / "build.gradle").write_text("dependencies {\n}\n", encoding="utf-8")
    assert "/app/build.gradle" in left(tmp_path), "Gradle 的锁文件每个子项目各一份"


def test_what_powershell_writes(tmp_path):
    """Windows 自带的 PowerShell 里 pip freeze > requirements.txt 是 UTF-16：以前一条没读，还说没有已知漏洞。"""
    (tmp_path / "requirements.txt").write_bytes("Django==2.2.0\r\n".encode("utf-16"))
    (tmp_path / "poetry.lock").write_text("# 空的\n", encoding="utf-8")
    got = {f.path.rpartition("\\")[2].rpartition("/")[2]: f for f in D.scan(str(tmp_path))[0]}
    assert {tuple(d) for d in got["requirements.txt"].deps} == {("PyPI", "Django", "2.2.0")} and "一条依赖都没读出来" in got["poetry.lock"].bad


def test_places_that_are_easy_to_miss(tmp_path):
    (tmp_path / "requirements").mkdir()
    (tmp_path / "requirements" / "base.txt").write_text("django==2.0\n", encoding="utf-8")
    (tmp_path / "packages.config").write_text('<packages><package id="Newtonsoft.Json" version="9.0.1"/></packages>', encoding="utf-8")
    (tmp_path / "setup.py").write_text("setup(install_requires=['x'])", encoding="utf-8")
    (tmp_path / "environment.yml").write_text("name: a\ndependencies:\n - x\n", encoding="utf-8")
    assert {d.name for f in D.scan(str(tmp_path))[0] for d in f.deps} == {"django", "Newtonsoft.Json"} and set(left(tmp_path)) == {"/setup.py", "/environment.yml"}


def test_following_requirements(tmp_path):
    root = tmp_path / "项目"
    (root / "requirements").mkdir(parents=True)
    (tmp_path / "外面.txt").write_text("secret==1\n", encoding="utf-8")
    (root / "requirements.txt").write_text("-r requirements/base.txt\n-c 没有.txt\n--requirement=../外面.txt\na==1\n", encoding="utf-8")
    (root / "requirements" / "base.txt").write_text("-r ../requirements.txt\nb==2\n", encoding="utf-8")
    got = D.scan(str(root))[0]
    assert {d.name for f in got for d in f.deps} == {"a", "b"} and sorted(f.bad for f in got if f.bad) == ["里面引用的 ../外面.txt 在项目外面", "里面引用的 没有.txt 找不到"]


@pytest.mark.parametrize("name, text", [
    ("package-lock.json", '{"packages": {"node_modules/lodash": {"version": "1.0.0", "resolved": "https://registry.npmjs.org/lodash"}, "node_modules/pay": {"version": "1.0.0", "resolved": "https://npm.corp.example/pay"}}}'),
    ("yarn.lock", 'lodash@1:\n  version "1.0.0"\n  resolved "https://registry.yarnpkg.com/lodash"\n\npay@1:\n  version "1.0.0"\n  resolved "https://npm.corp.example/pay"\n'),
    ("poetry.lock", '[[package]]\nname = "lodash"\nversion = "1.0"\n[[package]]\nname = "pay"\nversion = "1.0"\n[package.source]\ntype = "legacy"\nurl = "https://pypi.corp.example/simple"\n'),
    ("uv.lock", '[[package]]\nname = "lodash"\nversion = "1.0"\nsource = { registry = "https://pypi.org/simple" }\n[[package]]\nname = "pay"\nversion = "1.0"\nsource = { registry = "https://pypi.corp.example/simple" }\n'),
    ("Gemfile.lock", "GEM\n  remote: https://rubygems.org/\n  specs:\n    lodash (1.0)\n\nGEM\n  remote: https://gems.corp.example/\n  specs:\n    pay (1.0)\n"),
    ("pnpm-lock.yaml", "packages:\n\n  lodash@1.0.0:\n    resolution: {integrity: x}\n\n  pay@1.0.0:\n    resolution: {integrity: x, tarball: https://npm.corp.example/pay.tgz}\n"),
    ("pnpm-lock.yaml", "packages:\n\n  registry.npmmirror.com/lodash/1.0.0:\n    dev: true\n\n  npm.corp.example/pay/1.0.0:\n    dev: true\n"),
    ("composer.lock", '{"packages": [{"name": "lodash", "version": "1.0", "dist": {"url": "https://api.github.com/x"}}, {"name": "pay", "version": "1.0", "dist": {"url": "https://php.corp.example/pay.zip"}}]}'),
    ("Pipfile.lock", '{"_meta": {"sources": [{"name": "a", "url": "https://mirrors.sjtug.sjtu.edu.cn/pypi"}, {"name": "b", "url": "https://pypi.corp.example"}]}, "default": {"lodash": {"version": "==1", "index": "a"}, "pay": {"version": "==1", "index": "b"}}}'),
    ("yarn.lock", '"lodash@npm:1":\n  version: 1.0.0\n  resolution: "lodash@npm:1.0.0"\n\n"pay@npm:1":\n  version: 1.0.0\n  resolution: "pay@npm:1.0.0::__archiveUrl=https%3A%2F%2Fnpm.corp.example%2Fpay.tgz"\n'),
])
def test_which_came_from_a_private_place(tmp_path, name, text):
    (tmp_path / name).write_text(text, encoding="utf-8")
    one = D.read(str(tmp_path / name))
    assert one.inner == {"pay"} and {d.name for d in one.deps} == {"lodash", "pay"}


def test_an_index_of_our_own_marks_the_whole_file(tmp_path):
    (tmp_path / "requirements.txt").write_text("--extra-index-url https://pypi.corp.example/simple\npay==1\n", encoding="utf-8")
    assert D.read(str(tmp_path / "requirements.txt")).inner == {"pay"}


# ── 文件里一长串空行不卡住；夹着空行、换了缩进，读出来的没变 ──

@pytest.mark.parametrize("name, text, want, inner", [
    ("yarn.lock", 'a@^1:\n\n  \n\tversion "1.0.0"\n\n\n  resolved "https://registry.yarnpkg.com/a"\n\n"b@npm:^2":\n\n  version: 2.0.0\n   \n  resolution: "b@npm:2.0.0"\n',
     {("npm", "a", "1.0.0"), ("npm", "b", "2.0.0")}, set()),
    ("bun.lock", '{\n\n\n  \n   "packages":   {\n\n\n    "a": ["a@1.0.0", ""],\n\n  \n\t"@s/b": ["@s/b@2.0.0", "https://npm.corp.example/b.tgz"],\n  }\n}\n',
     {("npm", "a", "1.0.0"), ("npm", "@s/b", "2.0.0")}, {"@s/b"}),
    ("requirements.txt", "\n\n   \n  -i https://pypi.org/simple\n\n\na==1.0\n", {("PyPI", "a", "1.0")}, set()),
    ("requirements.txt", "\n\n\u3000--index-url https://pypi.corp.example/simple\n\npay==1\n", {("PyPI", "pay", "1")}, {"pay"}),          # 全角空格缩进的也认
    ("requirements.txt", "\n\n\t--extra-index-url=https://pypi.corp.example/simple\n\npay==1\n", {("PyPI", "pay", "1")}, {"pay"}),
])
def test_blank_lines_and_indents_change_nothing(tmp_path, name, text, want, inner):
    (tmp_path / name).write_text(text, encoding="utf-8")
    one = D.read(str(tmp_path / name))
    assert (one.bad, {tuple(d) for d in one.deps}, one.inner) == ("", want, inner)


def test_blank_lines_in_a_workspace_list_change_nothing(tmp_path):
    (tmp_path / "pnpm-workspace.yaml").write_text("packages:\n\n  - 'apps/*'\n\n\n   \n  - \"packages/*\"\n\t- tools  # 注释\n\n  - '!**/test/**'\nother:\n  - no\n", encoding="utf-8")
    assert D._members(str(tmp_path / "pnpm-workspace.yaml")) == (["apps/*", "packages/*", "tools"], ["**/test/**"])
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "build.gradle").write_text("plugins {}\n\n\n   \n\tdependencies   {\n}\n", encoding="utf-8")
    assert "/app/build.gradle" in left(tmp_path), "前面空着几行、缩进着的 dependencies { 也算有依赖"


def test_a_long_run_of_blank_lines_does_not_freeze_the_reading(tmp_path):
    """一段里六万个空行，以前要八九秒（行首的 \\s+ 跨行，每一行都往后扫到头），re 跑的时候整个程序都停着。"""
    (tmp_path / "yarn.lock").write_text('a@^1:\n' + "\n" * 60_000 + '  version "1.0.0"\n', encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("\n" * 60_000 + "a==1.0\n", encoding="utf-8")
    start = time.monotonic()
    assert {tuple(d) for d in D.read(str(tmp_path / "yarn.lock")).deps} == {("npm", "a", "1.0.0")}
    assert {tuple(d) for d in D.read(str(tmp_path / "requirements.txt")).deps} == {("PyPI", "a", "1.0")}
    assert time.monotonic() - start < 3
