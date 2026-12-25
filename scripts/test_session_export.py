"""会话导出（src/session_export.py）：导出看得到的，别的不带；网页打开是安全的。"""
import base64
import html
import json
import os
import re
import time

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from src import memory, session, session_export as X
from src.control.input_text import _MENTION_HINT

PIC = "data:image/png;base64," + base64.b64encode(b"\x89PNG123").decode()


def talk():
    return [SystemMessage(content="系统提示机密"),
            HumanMessage(content="帮我看看 <b>a.py</b>" + _MENTION_HINT + " a.py）"),
            AIMessage(content=[{"type": "thinking", "thinking": "心里话"}, {"type": "text", "text": "先看一下"}], tool_calls=[{"name": "read_file", "args": {"path": "a.py"}, "id": "t1"}], additional_kwargs={"lingxi_model": "DeepSeek"}),
            ToolMessage(content="文件内容\n```\n<script>alert(1)</script>\n```" + "长" * 3000, tool_call_id="t1"),
            AIMessage(content="## 结论\n\n有**问题**：\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n```python\nprint('<x>')\n```\n\n[网站](https://a.com/?x=1&y=2) [坏](javascript:alert(1)) <img src=x onerror=alert(1)><script>alert(2)</script>"),
            HumanMessage(content="内部提醒", additional_kwargs={"lingxi_internal": True}),
            HumanMessage(content=[{"type": "text", "text": "看图"}, {"type": "image_url", "image_url": {"url": PIC}}, {"type": "image_url", "image_url": {"url": "https://evil.com/x.png"}}])]


def test_what_is_taken():
    got = X.entries(talk())
    assert [e[0] for e in got] == ["me", "reply", "tool", "reply", "me"]
    assert got[0][1] == "帮我看看 <b>a.py</b>" and got[1][1:] == ("DeepSeek", "先看一下") and "a.py" in got[2][2] and got[3][1] == "" and got[4][1:] == ("看图", [PIC])
    assert not any(w in str(got) for w in ("机密", "心里话", "内部提醒", "evil.com"))


def test_markdown():
    text = X.to_markdown("标题", "2026-12-26 08:00", X.entries(talk()))
    assert text.startswith("# 标题\n\n*2026-12-26 08:00") and "## 我\n\n帮我看看" in text and "## DeepSeek\n\n先看一下" in text and "## 结论" in text and "附了 1 张图" in text
    fold = text.split("<details>")[1].split("</details>")[0]
    assert "\n````\n文件内容\n```\n" in fold and "只导出前 2000" in fold, "里面有 ``` 的用更长的围栏，不会提前断开"


def test_the_page_is_safe_to_open():
    page = X.to_html("a<b>", "今天", X.entries(talk()))
    assert "<h2>结论</h2>" in page and "<strong>问题</strong>" in page and "<td>1</td>" in page and "print('&lt;x&gt;')" in page and f'<img src="{PIC}"' in page
    assert '<a href="https://a.com/?x=1&amp;y=2" rel="noopener noreferrer">网站</a>' in page and "<title>a&lt;b&gt;</title>" in page and "帮我看看 &lt;b&gt;a.py&lt;/b&gt;" in page
    live = re.sub(r"<style>.*?</style>", "", page, flags=re.S)
    assert "default-src 'none'" in page and "<script" not in live and not re.search(r"<[^>]*\son\w+=", live) and not re.search(r"<[^>]*javascript:", live) and live.count("<img") == 1


def test_quotes_look_like_quotes():
    page = X.to_html("t", "今天", [("me", "> 甲<b>\n\n针对这段： 改成 <i>1</i>\n\n> 乙\n\n完", [])])
    assert '<div class="me"><blockquote>甲&lt;b&gt;</blockquote><div>改成 &lt;i&gt;1&lt;/i&gt;</div><blockquote>乙</blockquote>完</div>' in page


@pytest.mark.parametrize("dirty, clean", [
    ("<p onclick=x>a<script>b</script>c</p>", "<p>ac</p>"), ("<a href='file:///C:/x'>f</a>", "f"), ("<p><strong>a</p>b", "<p><strong>a</strong></p>b"), ("</p>a<ul><li>b", "a<ul><li>b</li></ul>"), ("<svg><a href='https://x.com/\"><b'>t</a></svg>", '<a href="https://x.com/&quot;&gt;&lt;b" rel="noopener noreferrer">t</a>'),
    ("&lt;script&gt;", "&lt;script&gt;"), ("a<br>b", "a<br>b"), ("<style>x{}</style>y", "y")])
def test_rebuilding(dirty, clean):
    assert X._rebuild(dirty) == clean


@pytest.mark.parametrize("url, ok", [(PIC, True), ("data:text/html;base64,AAAA", False), ("data:image/svg+xml;base64,AAAA", False), ('data:image/png;base64,AAAA" onerror="x', False)])
def test_only_real_pictures(url, ok):
    assert bool(X._picture({"type": "image_url", "image_url": {"url": url}})) == ok


@pytest.fixture
def saved(isolated_memory):
    s = session.Session()
    s.chat_history = talk()
    memory.save_session(session=s)
    return s


def test_from_disk_to_a_file(saved, tmp_path, monkeypatch):
    from src import secret_mask
    monkeypatch.setattr(secret_mask, "mask", lambda text: text.replace("先看一下", "[打码]"))
    file = os.path.join(memory.memory_dir(), f"{saved.current_session_id}.json")
    assert X.export(file, str(tmp_path / "a.html")) == 5 and X.export(file, str(tmp_path / "a.md")) == 5
    page, text = (tmp_path / "a.html").read_text(encoding="utf-8"), (tmp_path / "a.md").read_text(encoding="utf-8")
    assert page.startswith("<!DOCTYPE html>") and text.startswith("# ") and "[打码]" in page and "先看一下" not in text and not [n for n in os.listdir(tmp_path) if n.endswith(".tmp")]
    title = json.loads(open(file, encoding="utf-8").read())["title"]
    assert f"<h1>{html.escape(title)}</h1>" in page


def test_file_names():
    assert X.file_name('a/b:c*?"<>|\n d.') == "a b c d" and X.file_name("") == "会话" and len(X.file_name("长" * 200)) == 60


def test_keys_are_hidden_before_anything_else_changes_them(isolated_memory, tmp_path, monkeypatch):
    """先转成网页再打码，含 & < 的对不上原文；先截短再打码，跨在截断处的只剩半截，也对不上。"""
    from src import secret_mask
    key, plain = "horse&battery<staple>\"x'", "abcdefghijklmnopqrstuvwx"
    monkeypatch.setattr(secret_mask, "mask", lambda text: text.replace(key, "[打码]").replace(plain, "[打码]"))
    s = session.Session()
    s.chat_history = [SystemMessage(content="x"), HumanMessage(content=f"{key} 开头"), AIMessage(content=f"用的是 {key}", tool_calls=[{"name": "run_command", "args": {"command": f"echo {key}"}, "id": "t"}]),
                      ToolMessage(content="长" * (X.RESULT_CHARS - 10) + plain, tool_call_id="t")]
    memory.save_session(session=s)
    file = os.path.join(memory.memory_dir(), f"{s.current_session_id}.json")
    for name in ("a.html", "a.md"):
        X.export(file, str(tmp_path / name))
        text = html.unescape((tmp_path / name).read_text(encoding="utf-8"))
        assert "horse" not in text and "battery" not in text and "staple" not in text and "abcdefgh" not in text and text.count("[打码]") >= 3, name


def test_when_the_last_words_cannot_be_saved(saved, tmp_path, monkeypatch):
    """磁盘满、会话文件是更新的版本写的：以前直接抛出来，点了没反应。"""
    from src import agent, session as sess
    monkeypatch.setattr(sess, "get", lambda sid: saved)
    monkeypatch.setattr(agent, "save_session", lambda session=None: (_ for _ in ()).throw(OSError("磁盘满了")))
    ui = go(str(tmp_path / "a.md"), saved.current_session_id)
    assert ui.toasts and "磁盘满了" in ui.toasts[0] and ui.said == [("note", "已导出 5 条到 a.md")]


class Ports:
    def __init__(self, path):
        self.path, self.said, self.asked, self.toasts = path, [], [], []

    def toast(self, text, ms=1500):
        self.toasts.append(text)

    def ask_export_file(self, name):
        self.asked.append(name)
        return self.path

    def post(self, event, *args):
        self.said.append((event, *args))


def go(path, sid, title="标题"):
    from src.control.sessions import SessionControl
    control = SessionControl.__new__(SessionControl)
    control.ui = Ports(path)
    control.export_session_dialog(sid, title)
    end = time.monotonic() + 10
    while path and not control.ui.said and time.monotonic() < end:
        time.sleep(.02)
    return control.ui


def test_from_the_menu(saved, tmp_path):
    sid = saved.current_session_id
    ui = go(str(tmp_path / "记录"), sid, "a/b")
    assert ui.asked == ["a b"] and ui.said == [("note", "已导出 5 条到 记录.html")] and (tmp_path / "记录.html").exists(), "没写后缀当网页"
    assert go("", sid).said == [], "取消了什么都不做"
    assert go(str(tmp_path / "没有这个目录" / "a.md"), sid).said[0][1].startswith("没有导出：") and go(str(tmp_path / "b.md"), "没有这个会话").said[0][1].startswith("没有导出：")
