"""check_dependencies（src/tools_deps.py）。漏洞库是本机起的假的，不连公网。"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from src import permission_modes as pm
from src import session, state, streaming, unattended
from src import tools_deps as T
from src.control import card_view
from src.dep_files import Dep
from test_tools_fs import workspace  # noqa: F401


def vuln(name, *fixed, aliases=(), level=None, summary="坏", eco="PyPI", **more):
    return {"summary": summary, "aliases": list(aliases), "affected": [{"package": {"name": name, "ecosystem": eco}, "ranges": [
        {"type": "ECOSYSTEM", "events": [{"introduced": "0"}, *([{"fixed": f}] if f else [])]} for f in fixed or [""]]}], **({"database_specific": {"severity": level}} if level else {}), **more}


class Osv(BaseHTTPRequestHandler):
    hits, about, asked, status, pages = {}, {}, [], 200, {}

    def log_message(self, *a):
        pass

    def _say(self, got):
        raw = got if isinstance(got, bytes) else json.dumps(got).encode()
        self.send_response(self.status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        Osv.asked.append((dict(self.headers), body.decode()))
        out = []
        for q in json.loads(body)["queries"]:
            key = q["package"]["name"]
            if key in self.pages and not q.get("page_token"):
                out.append({"vulns": [{"id": i} for i in self.hits.get(key, [])], "next_page_token": "2"})
            else:
                out.append({"vulns": [{"id": i} for i in (self.pages.get(key, []) if q.get("page_token") else self.hits.get(key, []))]} if self.hits.get(key) else {})
        self._say(Osv.answer(out) if Osv.answer else {"results": out})

    answer = None

    def do_GET(self):
        Osv.asked.append((dict(self.headers), self.path))
        self._say(self.about.get(self.path.rpartition("/")[2], b"nope"))


@pytest.fixture
def osv(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Osv)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(T, "API", f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setattr("src.tools_http._proxies", lambda url: {"http": "", "https": ""})
    monkeypatch.setattr(T, "_seen", {})
    Osv.hits, Osv.about, Osv.asked, Osv.status, Osv.pages, Osv.answer = {}, {}, [], 200, {}, None
    yield Osv
    server.shutdown()
    server.server_close()


def need(folder, text):
    (folder / "requirements.txt").write_text(text, encoding="utf-8")


def check(path=""):
    return T.check_dependencies.invoke({"path": path})


def test_what_it_says(workspace, osv):  # noqa: F811
    need(workspace, "flask==1.0\nsafe==2.0\njinja2==2.4.1\nloose>=1\n")
    osv.hits = {"flask": ["GHSA-1", "PYSEC-1", "GHSA-2"], "jinja2": ["GHSA-3"]}
    osv.about = {"GHSA-1": vuln("Flask", "1.0.5", "2.2.5", aliases=["CVE-1", "PYSEC-1"], level="HIGH", summary="漏了 cookie"), "PYSEC-1": vuln("flask", "1.0.5", aliases=["CVE-1", "GHSA-1"], summary=""),
                 "GHSA-2": vuln("flask", level="LOW"), "GHSA-3": vuln("jinja2", "2.10.1", level="CRITICAL")}
    out = check()
    assert "核对了 3 个依赖（requirements.txt）：2 个有已知漏洞，一共 3 个漏洞" in out
    assert out.index("jinja2 2.4.1") < out.index("flask 1.0"), "最要紧的排前面"
    assert "[高] CVE-1：漏了 cookie（1.0.5 修好）" in out and out.count("CVE-1") == 1, "同一个漏洞几个编号只算一条"
    assert "升到 1.0.5 或更高，其中 1 个还没有修好的版本" in out and "升到 2.10.1" in out
    assert "1 条没写死版本，没查" in out and "<vulnerabilities untrusted>" in out
    sent = json.loads(osv.asked[0][1])["queries"]
    assert sent[0].keys() == {"package", "version"} and str(workspace) not in osv.asked[0][1] and osv.asked[0][0]["User-Agent"] == "lingxi", "只发名字和版本号"
    osv.asked.clear()
    check()
    assert len(osv.asked) == 1, "详情查过的不再要"


def test_nothing_found_and_nothing_to_check(workspace, osv):  # noqa: F811
    assert "没找到认得的锁文件" in check() and osv.asked == []
    need(workspace, "a>=1\n")
    (workspace / "package.json").write_text("{}", encoding="utf-8")
    assert "没写死版本" in check() and "package.json 没有锁文件" in check() and osv.asked == []
    need(workspace, "a==1\n")
    assert "没有已知漏洞" in check() and "没查到不等于没有" in check()


def test_only_inside_the_project(workspace, osv, tmp_path_factory):  # noqa: F811
    out = tmp_path_factory.mktemp("别处")
    need(out, "a==1\n")
    assert "只能查项目里的" in check(str(out)) and "没有这个文件" in check("没有") and osv.asked == []
    (workspace / "sub").mkdir()
    need(workspace / "sub", "b==1\n")
    need(workspace, "a==1\n")
    check("sub/requirements.txt")
    assert [q["package"]["name"] for q in json.loads(osv.asked[0][1])["queries"]] == ["b"]


def test_many_pages(workspace, osv, monkeypatch):  # noqa: F811
    monkeypatch.setattr(T, "BATCH", 2)
    need(workspace, "".join(f"p{i}==1.0\n" for i in range(5)))
    osv.hits, osv.pages = {"p3": ["GHSA-1"]}, {"p3": ["GHSA-2"]}
    osv.about = {"GHSA-1": vuln("p3", "2.0"), "GHSA-2": vuln("p3", "3.0")}
    assert "一共 2 个漏洞" in check() and "升到 3.0" in check()


def test_when_the_database_misbehaves(workspace, osv, monkeypatch):  # noqa: F811
    need(workspace, "a==1\nb==1\n")
    osv.hits = {"a": ["GHSA-1"]}
    osv.answer = lambda out: {"results": out[:1]}
    assert "对不上" in check(), "少回了一条，就不知道哪条是谁的"
    osv.answer = lambda out: b"<html>"
    assert "看不懂" in check()
    osv.answer, osv.status = None, 503
    assert "503" in check()
    osv.status = 200
    out = check()
    assert "1 条漏洞的详情没要到" in out and "GHSA-1" in out, "详情没有也要列出来"
    monkeypatch.setattr(T, "API", "http://127.0.0.1:9/v1")
    assert "连不上" in check()


def test_unanswered_is_not_clean(workspace, osv, monkeypatch):  # noqa: F811
    need(workspace, "a==1\nb==1\nc==1\n")
    osv.answer = lambda out: {"results": [None, {"error": "x"}, {}]}
    out = check()
    assert "核对了 1 个依赖" in out and "2 个漏洞库没答上来：a、b" in out
    osv.answer = lambda out: {"results": [None] * 3}
    assert "等于没查" in check() and "没有已知漏洞" not in check()
    monkeypatch.setattr(T, "PAGES", 3)
    osv.answer = lambda out: {"results": [{"next_page_token": str(len(osv.asked))} for _ in out]}
    assert "3 个漏洞库没答上来" in check() and len(osv.asked) < 10, "翻页没完没了：有个头"
    osv.answer, osv.hits, osv.about = None, {"a": ["GHSA-1"]}, {}
    assert "不清楚修在哪个版本" in check(), "详情没要到，不能说还没有修好的版本"


def test_stopping_does_not_wait_for_the_server(workspace, osv, monkeypatch):  # noqa: F811
    need(workspace, "a==1\n")
    hold = threading.Event()
    osv.answer = lambda out: hold.wait(20) and {"results": out}
    sess = session.current_session()
    threading.Timer(.3, lambda: setattr(sess, "stop_flag", True)).start()
    began = time.monotonic()
    try:
        assert "停止" in check() and time.monotonic() - began < 5
        sess.stop_flag = False
        monkeypatch.setattr(T, "SECONDS", .5)
        assert "还没答完" in check()
    finally:
        hold.set()
        sess.stop_flag = False


def test_private_ones_come_first_on_the_card(workspace):  # noqa: F811
    packages = {f"node_modules/p{n}": {"version": "1.0.0", "resolved": "https://registry.npmjs.org/x"} for n in range(900)}
    packages["node_modules/z-pay"] = {"version": "1.0.0", "resolved": "https://npm.corp.example/z-pay"}
    (workspace / "package-lock.json").write_text(json.dumps({"packages": packages}), encoding="utf-8")
    text, _ = T.confirmation({})
    assert text.index("z-pay") < text.index("p0") and "可能是内部的包" in text and all(f"p{n}" in text for n in range(900)), "发出去的每个名字都在卡上"


def test_stopping(workspace, osv, monkeypatch):  # noqa: F811
    need(workspace, "a==1\n")
    monkeypatch.setattr(state, "stop_flag", True)
    assert "停止" in check() and osv.asked == []


@pytest.mark.parametrize("small, big", [("1.9", "1.10"), ("1.0rc1", "1.0"), ("1.0a1", "1.0b1"), ("2.0", "10.0"), ("1.0", "1.0.1"), ("4.17.15", "4.17.21"), ("1.0-beta.2", "1.0"), ("5.1.0b1", "5.1"), ("1.0", "1.0.post1"), ("1.0.post1", "1.0.1"), ("1.0.post1", "1.0.post2"), ("4.1.0.CR1", "4.1.0.Final")])
def test_versions(small, big):
    assert T._key(small) < T._key(big) and T._key("v1.0.0") == T._key("1.0")


def test_the_fix_nearest_to_what_is_installed():
    v = vuln("a", "1.5", "2.3", "3.1")
    assert [T._fixed(v, Dep("PyPI", "A", x)) for x in ("1.0", "2.0", "3.0", "4.0")] == ["1.5", "2.3", "3.1", ""]
    assert T._fixed(v, Dep("npm", "a", "1.0")) is None is T._fixed(v, Dep("PyPI", "b", "1.0")), "说的不是这个包：不知道，不能说没有修好的版本"
    assert T._fixed(vuln("a"), Dep("PyPI", "a", "1.0")) == "" and T._fixed({}, Dep("PyPI", "a", "1.0")) is None
    until = vuln("a")
    until["affected"][0]["ranges"][0]["events"].append({"last_affected": "1.0"})
    assert T._fixed(until, Dep("PyPI", "a", "1.0")) is None
    until["affected"] += vuln("a", "0.5")["affected"]
    assert T._fixed(until, Dep("PyPI", "a", "1.0")) is None, "分两段写的，有一段说不清就是说不清"


@pytest.mark.parametrize("eco, small, big", [("npm", "15.0.0-canary.180", "15.0.0"), ("npm", "15.0.0-canary.9", "15.0.0-canary.180"), ("Go", "0.3.1-0.20210101000000-abcdef", "0.3.1"), ("crates.io", "1.0.0-nightly", "1.0.0"),
                                             ("npm", "1.0.0-next.1", "1.0.0"), ("npm", "1.0.0-alpha", "1.0.0-alpha.1"), ("NuGet", "8.0.0-preview.1", "8.0.0"), ("npm", "1.9.0", "1.10.0"), ("npm", "1.0.0-1", "1.0.0-a")])
def test_versions_where_a_dash_means_not_yet(eco, small, big):
    assert T._key(small, eco) < T._key(big, eco) and T._key("v1.0.0+build", eco) == T._key("1.0", eco)


def test_a_release_is_never_told_to_go_back_to_a_preview():
    v = vuln("next", "15.0.0-canary.180", "15.2.0-canary.1", "15.1.0", eco="npm")
    assert T._fixed(v, Dep("npm", "next", "15.0.0")) == "15.1.0" and T._fixed(v, Dep("npm", "next", "15.0.0-canary.5")) == "15.0.0-canary.180"
    assert T._fixed(vuln("next", "15.0.0", eco="npm"), Dep("npm", "next", "15.0.0-canary.200")) == "15.0.0"
    assert T._fixed(vuln("next", "16.0.0-beta.1", eco="npm"), Dep("npm", "next", "15.0.0")) == "16.0.0-beta.1", "只有预发布版修了：照实说"
    assert T._merge(["X"], {"X": vuln("a", withdrawn="2025")}, Dep("PyPI", "a", "1")) == [], "撤回了的不算"


# ── 先问 ──

class Card:
    def __init__(self, yes):
        self.yes, self.seen = yes, []

    def show_message(self, *a):
        pass

    def confirm_command(self, text, kind="", tool=""):
        self.seen.append((text, kind, tool))
        return self.yes, ""


def run(ui):
    sess = session.current_session()
    sess.active_run_id = "run-deps"
    streaming._execute_tool({"name": "check_dependencies", "args": {}, "id": "c1"}, ui)
    return sess.chat_history[-1].content


def test_it_asks_and_shows_every_name(workspace, osv, monkeypatch):  # noqa: F811
    need(workspace, "公司内部==1\ninternal-pay==1.0\nflask==1.0\n")
    ui = Card(False)
    monkeypatch.setattr(state, "ui_ref", ui)
    assert "已拒绝" in run(ui) and osv.asked == []
    (text, kind, tool), = ui.seen
    assert "internal-pay" in text and "flask" in text and "api.osv.dev" in text and (kind, tool) == (pm.KIND_HTTP, T.REMEMBER)
    ui.yes = True
    assert "没有已知漏洞" in run(ui)


def test_remembering_it_is_not_remembering_requests(workspace, isolated_memory):  # noqa: F811
    from src import permission_rules
    sess = session.current_session()
    key = pm.check_command(sess, "x", kind=pm.KIND_HTTP, tool=T.REMEMBER).remember_key
    permission_rules.add_rule("command", key, session.project_of(sess))
    assert pm.check_command(sess, "x", kind=pm.KIND_HTTP, tool=T.REMEMBER).allowed
    assert not pm.check_command(sess, "x", kind=pm.KIND_HTTP, tool="https://api.osv.dev:443").allowed
    assert "核对依赖漏洞" in card_view._remember_tip(("command", key))


def test_sub_agents_and_scheduled_tasks(workspace, isolated_memory):  # noqa: F811
    from src import permission_rules
    child = session.Session()
    child.is_subagent = True
    session.bind_thread(child)
    try:
        assert "已拒绝" in streaming._no_one_to_ask("check_dependencies", {})
    finally:
        session.unbind_thread()
    sess = session.Session()
    sess.project = str(workspace)
    unattended.enter(sess, {"id": "t", "name": "周检", "access": "read"})
    assert "check_dependencies" in sess.allowed_tools

    def ask(tool):
        return unattended.command(sess, pm.check_command(sess, "x", kind=pm.KIND_HTTP, tool=tool), "x", pm.KIND_HTTP, tool=tool)[0]
    assert not ask(T.REMEMBER), "没记住过，半夜没人点"
    permission_rules.add_rule("command", f"http:{T.REMEMBER}", str(workspace))
    permission_rules.add_rule("command", "http:http://localhost:80", str(workspace))
    assert ask(T.REMEMBER) and not ask("http://localhost:80"), "只读档只有它例外"
