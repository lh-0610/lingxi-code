"""2026-12-15 审查 V 组（消息渲染）和 P1 的回归：断言的是修好后的行为。

V5（命令成败只认退出码）在 test_tool_rows.py。
"""
import os
import re
import time

import pytest

from src.ui.web_markdown import to_html as render
from test_markdown_render import plain

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def codes(html):
    """里面的代码块，逐个：(语言, 代码)。"""
    return [(lang, plain(body)) for lang, body in re.findall(r'<pre data-lang="([^"]*)"><code>(.*?)</code></pre>', html, re.DOTALL)]


# ── V1 列表项里缩进的代码块 ──

def test_fence_inside_a_list_item_is_a_code_block():
    html = render("1. 安装：\n\n   ```bash\n   pip install x\n   ```\n\n2. 改：\n   ```python\n"
                  "   def total(*items):\n       return 1\n   ```\n\n3. 跑测试\n")
    assert codes(html) == [("Bash", "pip install x"), ("Python", "def total(*items):\n    return 1")]
    assert html.count("<ol") == 1 and html.count("<li>") == 3, "代码块不能把列表截断、重新从 1 数"


def test_fence_in_a_nested_item_and_outside_lists():
    html = render("- 外\n    - 内：\n      ~~~js\n      a < b && c\n      ~~~\n\n正文\n\n  ```\n  缩进两格\n  ```\n")
    assert codes(html) == [("JavaScript", "a < b && c"), ("", "缩进两格")]


def test_unclosed_fence_keeps_its_text():
    """回复被截断、围栏没闭合：里面的字照样看得到，不当 HTML 解释。"""
    shown = plain(render("页面：\n\n```html\n<title>登录页</title>\n<script>checkLogin()</script>\n"))
    assert "<title>登录页</title>" in shown and "checkLogin()" in shown
    # 只是一行以 ``` 开头的话，不把后面整篇当代码
    html = render("``` 这是一句话\n\n正文 **粗**")
    assert "<strong>粗</strong>" in html and "<pre" not in html


# ── V2 原始 HTML 不直通 ──

@pytest.mark.parametrize("md", [
    '看 <IMG SRC="file:///c:/a.png"> 完',
    '<table background="file:///c:/a.png"><tr><td>x</td></tr></table>',
    '<div style="background-image:url(file:///c:/a.png)">x</div>',
    '- 项\n\n    <img src="//host/share/a.png">',
])
def test_raw_html_is_shown_as_text(md):
    html = render(md)
    assert not re.search(r"<(?:img|table background|div style=\"background-image)", html, re.I), html
    assert "a.png" in plain(html), "原文要看得到"


def test_markdown_image_keeps_its_words():
    html = render("效果：![架构图](file:///c:/x.png) 和 ![图](https://x.com/a.png)")
    assert "<img" not in html.lower()
    assert "图片：架构图（file:///c:/x.png）" in plain(html)
    assert 'href="https://x.com/a.png"' in html and "图片：图" in plain(html)


def test_harmless_tags_still_work():
    html = render("| a | b |\n|---|---|\n| 1<br>2 | H<sub>2</sub>O |\n\n<b>粗</b> x < y && y > z")
    assert "<br>" in html and "<sub>2</sub>" in html and "<b>粗</b>" in html
    assert "x < y && y > z" in plain(html)


# ── V4 渲染耗时封顶 ──

@pytest.mark.parametrize("unit, n", [("[", 16000), ("[a](", 16000), ("`a ", 16000), ("<pre>x\n", 4000),
                                     ("_a ", 16000), ("  ```\nx\n", 3000), ("- [\n", 5000)])
def test_repeated_characters_do_not_freeze_rendering(unit, n):
    t0 = time.perf_counter()
    html = render("开头 **粗**\n\n" + unit * n + "\n\n结尾 **粗**")
    assert time.perf_counter() - t0 < 3, unit
    assert html.count("<strong>粗</strong>") >= 1, "正常的段落照常解析"


def test_big_normal_table_is_still_parsed():
    html = render("| 文件 | 说明 |\n|---|---|\n" + "| `a/b.py` | `x` 和 [链接](http://y.com) |\n" * 300)
    assert html.count('href="http://y.com"') == 300


# ── P1 打包要带上 src 下的非 py 资源 ──

def test_spec_ships_every_resource_under_src():
    with open(os.path.join(ROOT, "lingxi.spec"), encoding="utf-8") as f:
        spec = f.read()
    missing = []
    for base, dirs, names in os.walk(os.path.join(ROOT, "src")):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for n in names:
            rel = os.path.relpath(os.path.join(base, n), ROOT).replace("\\", "/")
            folder = os.path.dirname(rel)
            if not n.endswith((".py", ".pyc")) and f"('{rel}', '{folder}')" not in spec:
                missing.append(rel)
    assert not missing, f"lingxi.spec 的 datas 里漏了：{missing}（安装版会缺这些文件）"
