"""一次工具调用算成了还是没成、一行里写什么、行尾给什么（设计稿「消息区：工具调用改成一行一条」）。

看的是发给网页的那份；一条条怎么收成组、组头写什么在 web/src/messages/state.test.ts、shared/format.test.ts，
点开收起在 test_message_flow_tidy.py。
"""
import pytest

from test_message_view import _round_with_reply, _start, _tool, mv, rows  # noqa: F401 - 夹具
from test_shell_view import post, ui, window  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


class TestOutcome:
    @pytest.mark.parametrize("output, tone, label", [
        ("退出码: 1\nFAILED test_x\n", "bad", "退出码 1"),
        ("collected 3 items\n3 passed\n\n✓ 退出码 0\n", "", ""),
        ("失败：文件不存在 /x\n", "bad", "失败"),
        ("读取失败: Permission denied\n", "bad", "读取失败"),
        ("❌ 测试失败\n", "bad", "失败"),
        ("⏹ 用户中断\n", "warn", "已停止"),
    ])
    def test_clear_signals_mark_the_row(self, mv, output, tone, label):
        _round_with_reply(mv)
        _tool(mv, "⚡ 执行命令", "pytest", output)
        assert [(r["tone"], r["status"]) for r in rows(mv)] == [(tone, label)]

    @pytest.mark.parametrize("output", [
        "退出码: 0\ntests/test_error_handling.py::test_error PASSED\nFAILED=0\n",
        "def handle_error():\n    raise ValueError('失败的情况')\n",
        "Error: 这一行只是文件内容里的字\n",
    ])
    def test_words_like_error_or_failed_in_normal_output_are_not_a_failure(self, mv, output):
        """宁可不标也不错标：正常输出里出现 error / FAILED / 失败字样不算失败。"""
        _round_with_reply(mv)
        _tool(mv, "📖 读取文件", "src/errors.py", output)
        assert [(r["tone"], r["status"]) for r in rows(mv)] == [("", "")]

    # 2026-12-15 审查 V5：命令成败只认退出码

    @pytest.mark.parametrize("lines, tone, label", [
        (("检查依赖…\n", "❌ 可选依赖没装\n", "登录失败: 测试用的错误密码\n", "\n✓ 退出码 0\n"), "", ""),
        (("❌ 第一行就是叉\n", "继续\n", "\n✓ 退出码 2\n"), "bad", "退出码 2"),
        (("❌ 用户拒绝执行\n",), "bad", "失败"),
        (("a\n", "b\n", "\n⏹ 用户中断\n"), "warn", "已停止"),
    ])
    def test_a_command_is_judged_by_its_exit_code(self, mv, lines, tone, label):
        """命令自己打印的一行 ❌ /「登录失败:」不算失败；没跑起来（被拒绝）、被中断的照样标。"""
        _round_with_reply(mv)
        _tool(mv, "⚡ 执行命令", "python check.py", *lines)
        assert [(r["tone"], r["status"]) for r in rows(mv)] == [(tone, label)]

    def test_a_running_command_is_not_judged_yet(self, mv):
        _round_with_reply(mv)
        _start(mv, "⚡ 执行命令", "python check.py")
        mv.handle("❌ 用户拒绝执行\n", "tool_result")
        assert rows(mv)[0]["tone"] == "", "还在跑：先不下结论"
        mv.stop_tool_clock()
        assert rows(mv)[0]["tone"] == "bad"


class TestEditRow:
    def test_an_edit_stands_alone_with_its_stats(self, mv):
        _round_with_reply(mv)
        _start(mv, "🪄 精确编辑", "src/app.js")
        mv.handle("+12 −3", "tool_stat")
        mv.handle("成功编辑 src/app.js\n", "tool_result")
        _tool(mv, "📖 读取文件", "b.py", "y\n")
        edit, read = rows(mv)
        assert (edit["kind"], edit["alone"], edit["line"], edit["stats"]) == ("edit", True, "src/app.js", ["+12", "−3"])
        assert not read["alone"], "只有改文件的单独一行，不进组"

    def test_edit_stats_are_real_line_diffs(self):
        from src.streaming import describe_edit_stats
        assert describe_edit_stats("edit_file", {"old_string": "a\nb\nc", "new_string": "a\nB\nc\nd"}) == "+2 −1"
        assert describe_edit_stats("edit_file", {"old_string": "x", "new_string": "y",
                                                 "replace_all": True}) == "", "替换了几处不知道，不报"
        assert describe_edit_stats("write_file", {"content": "1\n2\n3"}) == "3 行", \
            "不知道原文件多少行：只说写了几行，不说成 +3"
        patch = "*** Begin Patch\n*** Update File: a.py\n@@\n-old\n+new\n+more\n*** End Patch"
        assert describe_edit_stats("apply_patch", {"patch": patch}) == "+2 −1"
        assert describe_edit_stats("read_file", {"path": "a"}) == ""

    def test_patch_row_names_its_files(self):
        from src.streaming import describe_tool_call
        patch = "*** Begin Patch\n*** Update File: src/a.py\n@@\n-x\n+y\n*** Add File: b.txt\n+hi\n*** End Patch"
        _name, detail = describe_tool_call("apply_patch", {"patch": patch})
        assert detail.splitlines()[0] == "src/a.py、b.txt", "一行摘要是文件，不是「*** Begin Patch」"
        assert "*** Begin Patch" in detail, "补丁全文留给展开看"

    def test_fetch_url_row_says_fetch_and_shows_only_the_url(self):
        """用户以为「打开网页」该用浏览器打开：fetch_url 是直接抓正文，叫「抓取网页」；
        max_chars 不当成目标显示。"""
        from src.control.tool_view import verb_of
        from src.streaming import describe_tool_call
        name, detail = describe_tool_call("fetch_url", {"url": "https://a.com/x", "max_chars": 12000})
        assert detail == "https://a.com/x"
        assert verb_of(name.split(" ", 1)[1]) == "抓取网页"
        assert describe_tool_call("web_search", {"query": "黎曼猜想", "max_results": 8})[1] == "黎曼猜想"


class TestDocumentRows:
    """生成 / 修改办公文档的那一行：做成了行尾给「在右侧查看」「打开」「在文件夹中显示」（文档看一眼第 1 步）。"""

    def _row(self, mv, out, name="📄 生成文档"):
        _round_with_reply(mv)
        _tool(mv, name, "报告.docx", out)
        return rows(mv)[-1]

    def test_buttons_act_on_the_file_that_was_written(self, ui, mv, tmp_path, monkeypatch):
        from src.ui import web_message_view as wmv
        used = []
        monkeypatch.setattr(wmv, "open_with_default_app", lambda p: used.append(("打开", p)))
        monkeypatch.setattr(wmv, "reveal_in_folder", lambda p: used.append(("显示", p)))
        monkeypatch.setattr(mv, "file_clicked", type("Signal", (), {"emit": staticmethod(lambda p: used.append(("右侧", p)))}), raising=False)
        path = tmp_path / "季度 报告（终稿）.docx"
        path.write_bytes(b"x")
        row = self._row(mv, f"已生成 Word：{path}\n- 共 3 个表格\n⚠️ 本次改动不可撤销（没有运行归属）")
        assert row["doc"] == str(path)
        key = next(reversed(mv._tools))
        for action in ("view", "open", "reveal"):
            post(ui, t="doc", key=key, action=action)
        assert used == [("右侧", str(path)), ("打开", str(path)), ("显示", str(path))]
        path.unlink()
        post(ui, t="doc", key=key, action="open")
        assert len(used) == 3 and rows(mv)[-1]["status"] == "文件已经不在了"

    @pytest.mark.parametrize("name, out", [
        ("📊 生成表格", r"已生成 Excel：D:\a\b.xlsx"), ("📊 修改表格", r"已修改 Excel：D:\a\b.xlsm"),
        ("📄 生成文档", r"已生成 PDF：D:\a\b.pdf"), ("📄 修改文档", r"已修改 PPT：D:\a\b.pptx")])
    def test_every_document_tool_has_them(self, mv, name, out):
        row = self._row(mv, out, name)
        assert row["doc"] == out.split("：", 1)[1]
        assert row["alone"], "收进折叠的组里，按钮就看不到了"

    @pytest.mark.parametrize("name, out", [
        ("📄 生成文档", "没有生成：content 是空的"), ("📄 生成文档", "用户拒绝了这次写入"),
        ("📖 读取文件", r"已生成 Word：D:\a\b.docx"), ("📄 生成文档", r"已生成 Word：D:\a\b.exe")])
    def test_no_buttons_when_nothing_was_written(self, ui, mv, name, out, monkeypatch):
        assert self._row(mv, out, name)["doc"] == ""
        from src.ui import web_message_view as wmv
        monkeypatch.setattr(wmv, "open_with_default_app", lambda p: pytest.fail("没有文件可开"))
        post(ui, t="doc", key=next(reversed(mv._tools)), action="open")
