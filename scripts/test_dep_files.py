"""从锁文件里读依赖（src/dep_files.py）：每种格式一小份。"""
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
GO = "module example.com/me\n\ngo 1.22\n\nrequire (\n\tgithub.com/gin-gonic/gin v1.6.0\n\tgithub.com/old/x v2.0.0+incompatible // indirect\n\tgithub.com/swap/y v1.0.0\n)\nrequire golang.org/x/net v0.1.0\n\nreplace github.com/swap/y => ../y\n"
GEM = "PATH\n  remote: .\n  specs:\n    mine (0.1)\n\nGEM\n  remote: https://rubygems.org/\n  specs:\n    rack (2.0.1)\n      x (>= 1)\n    nokogiri (1.13.0-x86_64-linux)\n\nPLATFORMS\n  ruby\n"
POM = """<project><properties><v.log>2.14.0</v.log></properties><dependencies><dependency><groupId>org.apache.logging.log4j</groupId><artifactId>log4j-core</artifactId>
<version>${v.log}</version></dependency><dependency><groupId>a</groupId><artifactId>b</artifactId></dependency></dependencies><!-- <dependency><groupId>x</groupId></dependency> --></project>"""


@pytest.mark.parametrize("name, text, want, loose", [
    ("package-lock.json", NPM, {("npm", "lodash", "4.17.15"), ("npm", "@b/c", "1.2.3"), ("npm", "real-x", "2.0.0")}, 0),
    ("package-lock.json", NPM1, {("npm", "a", "1.0.0"), ("npm", "b", "2.0.0"), ("npm", "real-c", "3.0.0")}, 0),
    ("yarn.lock", YARN, {("npm", "@babel/core", "7.1.0"), ("npm", "lodash", "4.17.15")}, 0),
    ("yarn.lock", YARN2, {("npm", "lodash", "4.17.15"), ("npm", "real", "1.2.0")}, 0),
    ("pnpm-lock.yaml", PNPM, {("npm", "@babel/core", "7.0.0"), ("npm", "lodash", "4.17.15"), ("npm", "old", "1.2.3"), ("npm", "@o/ld", "2.0.0"), ("npm", "peer", "1.0.0")}, 0),
    ("requirements-dev.txt", REQ, {("PyPI", "Django", "3.2.0"), ("PyPI", "requests", "2.32.5"), ("PyPI", "hashed", "1.0")}, 2),
    ("poetry.lock", POETRY, {("PyPI", "a", "1.0")}, 0),
    ("uv.lock", UV, {("PyPI", "a", "1.0")}, 0),
    ("Pipfile.lock", '{"default": {"a": {"version": "==1.0"}, "b": {"path": "."}}, "develop": {"c": {"version": "==2"}}}', {("PyPI", "a", "1.0"), ("PyPI", "c", "2")}, 0),
    ("Cargo.lock", CARGO, {("crates.io", "serde", "1.0.1")}, 0),
    ("go.mod", GO, {("Go", "github.com/gin-gonic/gin", "1.6.0"), ("Go", "github.com/old/x", "2.0.0"), ("Go", "golang.org/x/net", "0.1.0")}, 0),
    ("Gemfile.lock", GEM, {("RubyGems", "rack", "2.0.1"), ("RubyGems", "nokogiri", "1.13.0")}, 0),
    ("composer.lock", '{"packages": [{"name": "a/b", "version": "v1.2.0"}], "packages-dev": [{"name": "c/d", "version": "2.0.0", "dist": {"type": "path"}}]}', {("Packagist", "a/b", "1.2.0")}, 0),
    ("packages.lock.json", '{"dependencies": {"net8.0": {"Newtonsoft.Json": {"type": "Direct", "resolved": "12.0.1"}, "me": {"type": "Project"}}}}', {("NuGet", "Newtonsoft.Json", "12.0.1")}, 0),
    ("a.csproj", '<PackageReference Include="X" Version="1.0.0" /><PackageReference Include="Y"><Version>2.0</Version></PackageReference><PackageReference Include="Z" />', {("NuGet", "X", "1.0.0"), ("NuGet", "Y", "2.0")}, 1),
    ("gradle.lockfile", "# x\ncom.a:b:1.0=compileClasspath\nempty=\n", {("Maven", "com.a:b", "1.0")}, 0),
    ("pom.xml", POM, {("Maven", "org.apache.logging.log4j:log4j-core", "2.14.0")}, 1),
])
def test_each_kind(tmp_path, name, text, want, loose):
    (tmp_path / name).write_text(text, encoding="utf-8")
    got, = D.scan(str(tmp_path))[0]
    assert (got.bad, {tuple(d) for d in got.deps}, got.loose) == ("", want, loose)
    (tmp_path / name).write_text(text.replace("\n", "\r\n"), encoding="utf-8-sig")
    assert {tuple(d) for d in D.read(str(tmp_path / name)).deps} == want, "Windows 的换行、带 BOM 也一样"


@pytest.mark.parametrize("name, text", [("package-lock.json", "{"), ("package-lock.json", "[]"), ("poetry.lock", "[[package"), ("composer.lock", '{"packages": 5}'), ("Pipfile.lock", '{"default": [1]}')])
def test_a_broken_one_is_said(tmp_path, name, text):
    (tmp_path / name).write_text(text, encoding="utf-8")
    assert D.read(str(tmp_path / name)).bad


def test_where_it_looks(tmp_path):
    for place in (".", "web", "node_modules/a", ".venv/x", "web/node_modules/b"):
        (tmp_path / place).mkdir(parents=True, exist_ok=True)
        (tmp_path / place / "requirements.txt").write_text(f"a==1.{len(place)}\n", encoding="utf-8")
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    (tmp_path / "web" / "package.json").write_text("{}", encoding="utf-8")
    (tmp_path / "web" / "yarn.lock").write_text("", encoding="utf-8")
    got, bare = D.scan(str(tmp_path))
    assert sorted(f.path.replace(str(tmp_path), "").replace("\\", "/") for f in got) == ["/requirements.txt", "/web/requirements.txt", "/web/yarn.lock"], "装好的包自己的不算"
    assert [b.replace(str(tmp_path), "") for b in bare] == ["\\package.json"]
