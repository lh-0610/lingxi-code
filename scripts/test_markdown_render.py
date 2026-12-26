"""Markdown 渲染：正文里的单个 * 保持字面量，代码里的一个字都不动；列表、表格、网址认得出来。

出来的是语义化 HTML，长什么样归网页的 CSS；按白名单重建那一道在 web/src/shared/html.test.tsx。
"""
import html as _html
import re
import time

import pytest

from src.ui import markdown_render as mr
from src.ui.markdown_render import _protect_literal_asterisks as protect
from src.ui.web_markdown import to_html as render


def plain(html):
    """去掉标签，剩下看得到的字。"""
    return _html.unescape(re.sub(r"<[^>]+>", "", html))


# ── 复审 12：行内代码 / 裸文本里的 localhost 地址要能点（浏览器面板打开）──

def test_inline_code_localhost_linkified():
    html = render("开 `http://localhost:5173/` 看看")
    assert '<a class="local" href="http://localhost:5173/"' in html
    assert "<code>http://localhost:5173/</code></a>" in html, "链接文字仍保留行内代码样式"


def test_bare_localhost_linkified():
    html = render("dev server 在 http://localhost:5173/x 已起")
    assert '<a class="local" href="http://localhost:5173/x"' in html


def test_existing_localhost_md_link_not_doubled():
    html = render("[dev](http://localhost:5173/)")
    assert html.count('href="http://localhost:5173/"') == html.count("<a ") == 1


def test_code_block_localhost_not_linkified():
    html = render("```\nhttp://localhost:5173/\n```")
    assert "<a " not in html and "http://localhost:5173/" in html


def test_public_url_becomes_a_short_link():
    """设计稿「回复里的链接」：公网网址以前不是链接、点不了；现在变成链接，显示简短形式。"""
    html = render("见 http://www.example.com/docs/guide 文档")
    assert '<a class="web" href="http://www.example.com/docs/guide"' in html
    assert ">example.com/docs/guide<" in html, "去掉协议和 www."


def test_fenced_code_keeps_asterisks():
    src = "看这段：\n```python\np, *rest = xs\nprint(*args, **kwargs)\n```\n"
    out = protect(src)
    assert "p, *rest = xs" in out
    assert "print(*args, **kwargs)" in out
    assert "\\" not in out


def test_inline_code_keeps_asterisks():
    assert protect("用 `*args` 收参数") == "用 `*args` 收参数"


def test_single_asterisk_in_prose_stays_literal():
    assert protect("*笑* 好的") == "\\*笑\\* 好的"
    assert plain(render("*笑* 好的")) == "*笑* 好的"


def test_bold_still_works():
    assert protect("**重点** 和 *动作*") == "**重点** 和 \\*动作\\*"


def test_prose_and_code_mixed():
    src = "*注意*：`a * b` 会溢出\n~~~\nx = *y\n~~~"
    out = protect(src)
    assert out.startswith("\\*注意\\*：`a * b` 会溢出")
    assert "x = *y" in out


def test_a_code_block_says_its_language():
    html = render("```python\np, *rest = xs\n```")
    assert html.startswith('<pre data-lang="Python"><code>') and plain(html) == "p, *rest = xs"


def test_bold_around_inline_code_is_bold_not_literal_stars():
    """**`src/x.py`**（DeepSeek 常这么写）：开头结尾的 ** 不能被当成字面星号露出来。"""
    out = render("**`scripts/test_agent_outcomes.py`**（夹具 4 处）")
    assert "**" not in plain(out)
    assert "<strong>" in out and "scripts/test_agent_outcomes.py" in out


def test_list_right_under_a_line_of_text_is_a_list():
    """列表紧跟在一行文字下面、中间没空行，也要渲染成列表，不能每行露出一个 "- "。"""
    out = render("改了两处：\n- 第一处\n- 第二处\n\n验证：\n1. 跑测试\n2. 看差异")
    assert "- 第一处" not in plain(out)
    assert re.findall(r"<(ul|ol)>\s*<li>(.*?)</li>\s*<li>(.*?)</li>\s*</\1>", out) == [("ul", "第一处", "第二处"), ("ol", "跑测试", "看差异")]


def test_nested_and_loose_lists_stay_one_list():
    out = render("步骤：\n\n1. 改代码\n\n2. 跑测试\n    - 只跑相关的\n")
    assert out.count("<ol>") == 1 and plain(out).split() == ["步骤：", "改代码", "跑测试", "只跑相关的"]
    # 嵌套的那层落在外层「跑测试」那项里面
    assert re.search(r"跑测试</p>\s*<ul>\s*<li>只跑相关的</li>\s*</ul>\s*</li>\s*</ol>", out), out


def test_list_fix_leaves_code_blocks_and_single_stars_alone():
    out = protect("说明：\n```\n- not a list\n**x**\n```\n看 *动作* 和 `p, *rest = xs`")
    assert "```\n- not a list\n**x**\n```" in out, "代码块里一个字都不动"
    assert r"\*动作\*" in out and "`p, *rest = xs`" in out
    from src.ui.markdown_render import _blank_line_before_lists
    fenced = "说明：\n```\n- a\n```"
    assert _blank_line_before_lists(fenced) == fenced


# ── 2026-11-24 排查（docs/bug_review_2026-11-24.md R3 R4 R6）──

def test_code_blocks_are_split_like_python_markdown_splits_them():
    """R3：以前用非贪婪的 ```.*?``` 从任意位置配对，代码里出现 ``` 就切错位，后半段代码被当成正文。"""
    from src.ui.markdown_render import _split_code, _split_fences
    cases = {
        '```python\nif s.startswith("```"):\n    y = a*b\n```\n': ["a*b"],
        "````markdown\n```python\nx = a*b\n```\n````\n": ["a*b"],                # 四反引号包三反引号
        "用 `` ``` `` 包住代码，例如：\n\n```py\nx = c*d\n```\n": ["c*d"],          # 行内代码里有 ```
    }
    for md, inside in cases.items():
        for split in (_split_fences, _split_code):
            parts = split(md)
            assert "".join(parts) == md, "切完拼回去要和原文一模一样"
        text = plain(render(md))
        for s in inside:
            assert s in text and "\\*" not in text, f"代码里的 * 被转义了：{text!r}"
    # 没有结尾的围栏不算代码块（Python-Markdown 也不认）；行内代码按同样长的一串反引号配对
    assert _split_fences("```\n没有结尾 *x*") == ["```\n没有结尾 *x*"]
    assert _split_code("a `x` b ``c`d`` e")[1::2] == ["`x`", "``c`d``"]


def test_code_block_text_is_not_rewritten(tmp_path, monkeypatch):
    """R3：代码里的 `src/app.py` 不改写成链接、列表前不插空行。"""
    from src.ui import markdown_render as mr
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n")
    monkeypatch.setattr(mr, "_link_root", lambda: str(tmp_path))
    md = '```python\nFENCE = "```"\nprint("`src/app.py`")\nHELP = """用法\n- a\n"""\n```\n'
    text = plain(render(md))
    assert "lingxi-file:" not in render(md) and "用法\n- a" in text, repr(text)
    # 代码块外面的照常变链接
    assert "lingxi-file:src/app.py" in render(md + "\n见 `src/app.py`")


def test_table_right_under_a_line_of_text_is_a_table():
    """R6：「对比如下：」下一行紧跟表格（不空行），以前原样显示竖线和 |---|。"""
    html = render("对比如下：\n| 方案 | 耗时 |\n|---|:--:|\n| A | 1s |\n")
    assert "<table" in html and "|---|" not in plain(html)
    # 上面那行正文自己带竖线（「用 a | b 表示」）也照样补
    html = render("用 a | b 表示：\n| x | y |\n|---|---|\n| 1 | 2 |\n")
    assert "<table" in html and "|---|" not in plain(html), plain(html)
    # 代码块里的不动
    md = "```\n说明\n| a | b |\n|---|---|\n```\n"
    assert "说明\n| a | b |" in plain(render(md))


def test_the_code_comes_out_exactly_as_written():
    """R4 附带：代码里本来写着 &lt;div&gt; 的不能还原成 <div>（「复制」拿的就是页面上这段字）。"""
    assert plain(render("```html\n&lt;div&gt; <p>a & b</p>\n```\n")) == "&lt;div&gt; <p>a & b</p>"


# ── 一长串反引号、方括号不卡住（re 跑的时候整个程序都停着），结果和以前那几条正则一样 ──

# 行内代码以前是这一条（照 Python-Markdown 的 BACKTICK_RE 写的），在一长串反引号上按长度的三次方回溯，现在不用正则找
_OLD_INLINE_CODE = re.compile(r"(?<!\\)(`+)(.+?)(?<!`)\1(?!`)")


@pytest.mark.parametrize("text", [
    "`a` 和 ``b`c`` 和 ```d```", "``a`", "```a``", "`a``b`", "\\`a` `b`", "\\``a`` b`", "`a\nb` `c`", "``` `` ` x ` `` ```", "a ` b", "`` `", "`a` `` ``",
    "```\n```", "`````", "`a`b`c`", "**`src/x.py`** 和 `p, *rest = xs`", "` `` ``` ```` ``` `` `", "\\\\`a`", "``\\`` `"])
def test_inline_code_is_found_where_the_old_regex_found_it(text):
    assert mr._inline_code_spans(text) == [(m.start(), m.end()) for m in _OLD_INLINE_CODE.finditer(text)]


@pytest.mark.parametrize("text, want", [
    ("[本地](http://localhost:3000) 和 http://localhost:3000", "[本地](http://localhost:3000) 和 [http://localhost:3000](http://localhost:3000)"),
    ("- [ ] 待办 http://localhost:8000/x", "- [ ] 待办 [http://localhost:8000/x](http://localhost:8000/x)"),          # [ ] 不是链接，后面的照常加
    ("[x] [y](http://127.0.0.1:1/) [z", "[x] [y](http://127.0.0.1:1/) [z"),
    ("[没写完 http://localhost:1 [a](b)", "[没写完 http://localhost:1 [a](b)"),                                         # 第一个 [ 到第一个 ] 再跟 (…)：整段算一个链接，和以前一样
    ("[a](http://localhost:9000", "[a]([http://localhost:9000](http://localhost:9000)")])                             # 没有 ) 就不是链接
def test_links_already_written_are_left_alone_as_before(text, want):
    assert mr._linkify_localhost(text) == want


def test_a_long_run_of_backticks_or_brackets_does_not_freeze_the_render():
    """量得出来又卡不死的规模：这一行 1500 个反引号，以前切一次行内代码要十秒（渲染一遍切三次）；十万段各一个 [，以前找一遍已有的链接要十几秒。"""
    ticks, brackets = "看 " + "`" * 1500 + " 这里", "[\n\n" * 100_000
    start = time.monotonic()
    assert mr._split_code(ticks) == [ticks] and protect(ticks) == ticks
    assert mr._linkify_localhost(brackets) == brackets
    assert time.monotonic() - start < 3
