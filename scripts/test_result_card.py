"""运行结果卡：证据采集、结论判定、信号隔离，和发给网页画的那份（B06）。

这一批要回答的是"用户看到的结论有没有依据"。贯穿全文的取舍：

- **卡片上每一句都要有程序证据**。模型正文说"已完成"不算证据；没跑过检查就不说
  "检查通过"；`unverified` 不翻译成"代码写完了只是没测"。
- **没跑起来 ≠ 跑了且失败**。未安装 / 超时 / 取消必须各自可见，退出码拿不到就是 None，
  绝不填 0 冒充成功。
- **保存结果与运行结果分开**。存不上是另一件事，不能把这一轮的结论改掉。
"""
import json
import os
import subprocess
import sys

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from src import config, memory, result_view, run_records, session, tools, verification, win_rights
from src.agent_result import AgentResult
from test_shell_view import post, spin, ui, window  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


# ══════════════════════════════════════════════════════════════
# 辅助
# ══════════════════════════════════════════════════════════════

class _UI:
    def __init__(self):
        self.messages = []
        self.results = []

    def show_message(self, text, tag="ai_msg"):
        self.messages.append(str(text))

    def render_final_markdown(self, text, speak=True):
        self.messages.append(str(text))

    def show_retry(self, text):
        self.messages.append(str(text))

    def show_token_usage(self, *a, **k):
        pass

    def remove_thinking_indicator(self):
        pass

    def deliver_run_result(self, sess, run_id, snapshot):
        self.results.append((sess, run_id, snapshot))

    def text(self):
        return "".join(self.messages)


def _new_session(**fields):
    sess = session.Session()
    sess.chat_history = [SystemMessage(content="sys"), HumanMessage(content="修一下登录"),
                         AIMessage(content="好")]
    for key, value in fields.items():
        setattr(sess, key, value)
    session.register(sess)
    return sess


def _saved(sess):
    memory.save_session(session=sess)
    return sess.current_session_id


def _finish(sess, status="completed", reason=""):
    """跑完一轮并拿到快照（不经 UI）。"""
    run = sess.last_run
    report = run_records.finalize_run(sess, run, AgentResult(status, reason))
    return report.snapshot


def _describe(snapshot, live_run_id=None):
    return result_view.describe(snapshot, live_run_id=live_run_id)


# ══════════════════════════════════════════════════════════════
# 真实证据采集
# ══════════════════════════════════════════════════════════════

@pytest.fixture()
def tool_session(isolated_memory, tmp_path):
    """一个锚定到临时项目的会话，工具真的在那里跑。"""
    sess = _new_session()
    _saved(sess)
    sess.project = str(tmp_path)   # 首次保存之后再锚定（save 会把它重置成全局值）
    session.bind_thread(sess)
    session.set_active(sess)
    run_records.begin_run(sess)
    yield sess
    session.unbind_thread()


def _only(records, kind=None):
    rows = [r for r in records if kind is None or r["kind"] == kind]
    assert rows, f"没有采集到 {kind or '任何'} 证据"
    return rows[-1]


class TestEvidenceFromRealExecution:
    def test_passing_pytest_records_argv_cwd_and_exit_code(self, tool_session, tmp_path):
        (tmp_path / "test_ok.py").write_text("def test_ok():\n    assert True\n",
                                             encoding="utf-8")
        out = tools.run_tests.func("")
        record = _only(tool_session.verification["evidence"], "tests")

        assert record["status"] == "passed", out
        assert record["exit_code"] == 0
        assert record["checker"] == "pytest"
        # argv 必须是**真的跑的那条**，不是从模型最后一句话反推的
        assert record["argv"][1:3] == ["-m", "pytest"]
        assert os.path.realpath(record["cwd"]) == os.path.realpath(str(tmp_path))
        assert record["started_at"] and record["duration_ms"] >= 0

    def test_failing_pytest_is_failed_not_not_run(self, tool_session, tmp_path):
        (tmp_path / "test_bad.py").write_text("def test_bad():\n    assert False\n",
                                              encoding="utf-8")
        tools.run_tests.func("")
        record = _only(tool_session.verification["evidence"], "tests")
        assert record["status"] == "failed"
        assert record["exit_code"] == 1

    def test_no_tests_collected_is_not_a_pass(self, tool_session, tmp_path):
        """pytest 退出码 5 = 一个用例都没收集到。说"检查通过"会让用户以为代码被测过。"""
        tools.run_tests.func("")
        record = _only(tool_session.verification["evidence"], "tests")
        assert record["status"] == "not_run"
        assert record["exit_code"] == 5
        assert tool_session.verification["tests_passed"] is None

    def test_missing_pytest_is_not_run_with_no_exit_code(self, tool_session, monkeypatch):
        """没装 = 没跑起来。**绝不能**伪造 exit_code=0。"""
        def _boom(*a, **k):
            raise FileNotFoundError("python not found")

        monkeypatch.setattr("src.tools_check._run_test_process", _boom)
        tools.run_tests.func("")
        record = _only(tool_session.verification["evidence"], "tests")
        assert record["status"] == "not_run"
        assert record["exit_code"] is None
        assert "未安装" in record["summary"]

    def test_timeout_is_its_own_status(self, tool_session, monkeypatch):
        def _slow(*a, **k):
            raise subprocess.TimeoutExpired(cmd="pytest", timeout=1)

        monkeypatch.setattr("src.tools_check._run_test_process", _slow)
        tools.run_tests.func("", timeout=1)
        record = _only(tool_session.verification["evidence"], "tests")
        assert record["status"] == "timeout"
        assert record["exit_code"] is None

    def test_check_code_records_the_real_custom_command(self, tool_session, tmp_path,
                                                        monkeypatch):
        marker = tmp_path / "ran.marker"
        command = (f'"{sys.executable}" -c '
                   f'"import pathlib; pathlib.Path(r\'{marker}\').write_text(\'x\')"')
        monkeypatch.setattr(config, "CHECK_COMMAND", command)
        (tmp_path / "a.rs").write_text("fn main(){}", encoding="utf-8")

        tools.check_code.func("a.rs")

        assert marker.exists(), "命令没真跑，这条用例就证明不了什么"
        record = _only(tool_session.verification["evidence"], "check")
        assert record["checker"] == "check_command"
        assert record["status"] == "passed"
        assert record["exit_code"] == 0
        assert sys.executable.split(os.sep)[-1] in record["command"]

    def test_failing_custom_command_keeps_its_exit_code(self, tool_session, tmp_path,
                                                        monkeypatch):
        monkeypatch.setattr(config, "CHECK_COMMAND",
                            f'"{sys.executable}" -c "import sys; sys.exit(3)"')
        (tmp_path / "a.rs").write_text("fn main(){}", encoding="utf-8")
        tools.check_code.func("a.rs")
        record = _only(tool_session.verification["evidence"], "check")
        assert record["status"] == "failed"
        assert record["exit_code"] == 3

    def test_python_check_records_each_checker_separately(self, tool_session, tmp_path,
                                                          monkeypatch):
        """ruff 过了、mypy 超时是很常见的组合；合成一条记录就说不出来。"""
        monkeypatch.setattr(config, "CHECK_COMMAND", "")
        (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
        real_run = win_rights.run

        def _mypy_times_out(cmd, *a, **k):
            if isinstance(cmd, list) and any("mypy" in str(c) for c in cmd):
                raise subprocess.TimeoutExpired(cmd="mypy", timeout=90)
            return real_run(cmd, *a, **k)

        monkeypatch.setattr(config, "TYPE_CHECK_AFTER_EDIT", True)
        monkeypatch.setattr(win_rights, "run", _mypy_times_out)
        tools.check_code.func("a.py")

        checkers = {r["checker"]: r for r in tool_session.verification["evidence"]}
        assert checkers, "至少要有一个检查器的记录"
        if "mypy" in checkers:
            assert checkers["mypy"]["status"] == "timeout"
        assert any(c in checkers for c in ("ruff", "py_compile"))

    def test_auto_check_after_edit_shares_the_same_evidence_path(self, tool_session, tmp_path,
                                                                 monkeypatch):
        """编辑后的自动检查不该是另一套：它和手动 check_code 共用采集机制。"""
        monkeypatch.setattr(config, "CHECK_COMMAND", "")
        monkeypatch.setattr(config, "AUTO_CHECK_AFTER_EDIT", True)
        target = tmp_path / "bad.py"
        target.write_text("def f(:\n", encoding="utf-8")
        tools._auto_check_suffix(str(target))

        records = tool_session.verification["evidence"]
        assert records, "自动检查也必须留证据，不能是另一套"
        # 可能同时跑了 ruff 和 mypy：语法错至少要被其中一个抓到，各自独立成条。
        assert any(r["status"] == "failed" for r in records)
        assert all(r["path"].endswith("bad.py") for r in records)
        assert all(r["kind"] == "check" for r in records)

    def test_secrets_in_the_command_are_redacted(self, tool_session, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "CHECK_COMMAND",
                            f'"{sys.executable}" -c "pass" --api_key=SUPERSECRETVALUE')
        (tmp_path / "a.rs").write_text("fn main(){}", encoding="utf-8")
        tools.check_code.func("a.rs")
        record = _only(tool_session.verification["evidence"], "check")
        assert "SUPERSECRETVALUE" not in json.dumps(record, ensure_ascii=False)
        assert "***" in record["command"]


# ══════════════════════════════════════════════════════════════
# 过期判定
# ══════════════════════════════════════════════════════════════

class TestStaleness:
    def test_editing_after_a_check_marks_it_stale(self, isolated_memory):
        sess = _new_session()
        _saved(sess)
        run_records.begin_run(sess)
        v = sess.verification
        verification.record_evidence(v, kind="tests", checker="pytest", status="passed",
                                     exit_code=0, argv=["py", "-m", "pytest"], cwd="/p")
        verification.mark_dirty(v, "src/a.py")     # 检查之后又改了

        snapshot = _finish(sess, "unverified")
        rows = result_view.validation_rows(snapshot)
        assert rows[0]["stale"] is True
        assert result_view.has_fresh_pass(snapshot) is False
        # 历史记录**保留**，不能删掉后显示成"从未检查"
        assert rows[0]["status"] == "passed"

    def test_checking_again_after_the_edit_is_fresh(self, isolated_memory):
        sess = _new_session()
        _saved(sess)
        run_records.begin_run(sess)
        v = sess.verification
        verification.record_evidence(v, kind="tests", checker="pytest", status="passed",
                                     exit_code=0)
        verification.mark_dirty(v, "src/a.py")
        verification.record_evidence(v, kind="tests", checker="pytest", status="passed",
                                     exit_code=0)

        snapshot = _finish(sess, "completed")
        rows = result_view.validation_rows(snapshot)
        assert [r["stale"] for r in rows] == [True, False]
        assert result_view.has_fresh_pass(snapshot) is True

    def test_a_plain_save_does_not_expire_evidence(self, isolated_memory):
        """只保存不该让刚跑完的检查过期——这正是不能拿 progress_revision 当版本的原因。"""
        sess = _new_session()
        _saved(sess)
        run_records.begin_run(sess)
        verification.record_evidence(sess.verification, kind="tests", checker="pytest",
                                     status="passed", exit_code=0)
        before = sess.progress_revision
        for _ in range(3):
            sess.chat_history.append(AIMessage(content="无关的一轮"))
            memory.save_session(session=sess)
        assert sess.progress_revision > before

        snapshot = _finish(sess, "completed")
        assert result_view.validation_rows(snapshot)[0]["stale"] is False

    def test_a_blind_period_expires_evidence(self, isolated_memory, tmp_path):
        sess = _new_session()
        _saved(sess)
        run_records.begin_run(sess)
        verification.record_evidence(sess.verification, kind="tests", checker="pytest",
                                     status="passed", exit_code=0)
        verification.mark_blind_period(sess.verification, str(tmp_path), "枚举超时")
        snapshot = _finish(sess, "unverified")
        assert result_view.validation_rows(snapshot)[0]["stale"] is True


# ══════════════════════════════════════════════════════════════
# 结论判定
# ══════════════════════════════════════════════════════════════

class TestDescribe:
    def _snapshot(self, isolated_memory, status, *, evidence=None, dirty=None):
        sess = _new_session()
        _saved(sess)
        run_records.begin_run(sess)
        for path in (dirty or []):
            verification.mark_dirty(sess.verification, path)
        for kwargs in (evidence or []):
            verification.record_evidence(sess.verification, **kwargs)
        return _finish(sess, status)

    @pytest.mark.parametrize("status, expect", [
        ("completed", "本轮回复结束"),
        ("failed", "本轮执行失败"),
        ("cancelled", "已停止"),
        ("unverified", "本轮结束，仍有未验证事项"),
        ("limit_reached", "已达到运行上限"),
    ])
    def test_every_terminal_status_has_its_own_title(self, isolated_memory, status, expect):
        view = _describe(self._snapshot(isolated_memory, status))
        assert view["title"] == expect

    def test_completed_with_fresh_evidence_says_checks_passed(self, isolated_memory):
        snapshot = self._snapshot(isolated_memory, "completed", evidence=[
            {"kind": "tests", "checker": "pytest", "status": "passed", "exit_code": 0}])
        assert _describe(snapshot)["title"] == "本轮执行结束，已执行检查通过"

    def test_plain_question_shows_no_check_panel(self, isolated_memory):
        """纯问答：没有检查面板，也绝不出现"测试通过"字样。"""
        view = _describe(self._snapshot(isolated_memory, "completed"))
        assert view["has_validations"] is False
        assert view["validations"] == []
        assert "通过" not in view["title"]
        assert "测试" not in result_view.plain_text(view)

    def test_model_claiming_done_does_not_override_unverified(self, isolated_memory):
        """模型正文说"已完成"，程序未验证 → 卡片仍显示未验证。"""
        sess = _new_session()
        _saved(sess)
        run_records.begin_run(sess)
        verification.mark_dirty(sess.verification, "src/a.py")
        sess.chat_history.append(AIMessage(content="任务已完成，一切正常！"))
        snapshot = _finish(sess, "unverified", "代码文件被修改但尚未运行测试")

        view = _describe(snapshot)
        assert view["title"] == "本轮结束，仍有未验证事项"
        assert view["has_pending"] is True
        # 不能翻译成"写完了只是没测"
        assert "已完成" not in view["title"]

    def test_interrupted_run_shows_interrupted(self, isolated_memory):
        sess = _new_session()
        sid = _saved(sess)
        run_records.begin_run(sess)     # 只开始、不收尾
        restored = session.Session()
        memory.load_session(sid, session=restored)
        view = _describe(run_records.snapshot_from_loaded(restored))
        assert view["title"] == "上次运行被中断"

    def test_a_running_worker_is_not_called_interrupted(self, isolated_memory):
        """正在跑的那一轮显示成"上次运行被中断"是明确的误报。"""
        sess = _new_session()
        _saved(sess)
        run = run_records.begin_run(sess)
        snapshot = run_records.build_result_snapshot(sess, run)
        assert _describe(snapshot, live_run_id=run["id"])["title"] == "本轮仍在运行"
        assert _describe(snapshot, live_run_id="别的一轮")["title"] == "上次运行被中断"

    def test_files_use_involved_wording_not_net_diff(self, isolated_memory):
        view = _describe(self._snapshot(isolated_memory, "unverified",
                                        dirty=["src/a.py", "src/b.py"]))
        assert view["files_caption"] == "本轮涉及 2 个文件"
        assert "净修改" not in result_view.plain_text(view)

    def test_long_file_list_is_folded(self, isolated_memory):
        files = [f"src/f{i}.py" for i in range(20)]
        view = _describe(self._snapshot(isolated_memory, "unverified", dirty=files))
        assert view["files_folded"] is True
        assert len(view["files"]) == 20

    def test_task_id_null_works(self, isolated_memory):
        snapshot = self._snapshot(isolated_memory, "completed")
        assert snapshot["task_id"] is None
        assert _describe(snapshot)["title"]      # 不因为没有任务身份就画不出来

    def test_save_failure_is_separate_from_the_run_result(self, isolated_memory, monkeypatch):
        sess = _new_session()
        _saved(sess)
        run = run_records.begin_run(sess)
        monkeypatch.setattr(memory, "_atomic_write_json",
                            lambda *a, **k: (_ for _ in ()).throw(OSError("磁盘满了")))
        report = run_records.finalize_run(sess, run, AgentResult("completed", "做完了"))
        monkeypatch.undo()

        view = _describe(report.snapshot)
        assert view["title"] == "本轮回复结束", "保存失败不能把运行结论改掉"
        assert "磁盘满了" in view["save_note"]

    def test_body_saved_but_index_failed_is_said_precisely(self, isolated_memory, monkeypatch):
        sess = _new_session()
        _saved(sess)
        run = run_records.begin_run(sess)
        monkeypatch.setattr(memory, "_update_index",
                            lambda *a, **k: (_ for _ in ()).throw(OSError("索引写不了")))
        report = run_records.finalize_run(sess, run, AgentResult("completed"))
        monkeypatch.undo()
        assert "索引" in _describe(report.snapshot)["save_note"]

    def test_successful_save_shows_no_save_warning(self, isolated_memory):
        view = _describe(self._snapshot(isolated_memory, "completed"))
        assert view["save_note"] == ""

    def test_view_entries_need_real_material(self, isolated_memory):
        snapshot = self._snapshot(isolated_memory, "completed")
        assert _describe(snapshot)["can_view_output"] is False, "没有记录就不给查看入口"
        with_evidence = self._snapshot(isolated_memory, "completed", evidence=[
            {"kind": "tests", "checker": "pytest", "status": "failed", "exit_code": 1,
             "argv": ["py", "-m", "pytest"], "summary": "1 failed"}])
        assert _describe(with_evidence)["can_view_output"] is True


# ══════════════════════════════════════════════════════════════
# 持久化与兼容
# ══════════════════════════════════════════════════════════════

class TestPersistence:
    def test_structured_evidence_round_trips(self, isolated_memory):
        sess = _new_session()
        sid = _saved(sess)
        run_records.begin_run(sess)
        verification.record_evidence(sess.verification, kind="tests", checker="pytest",
                                     status="failed", exit_code=2, cwd="D:/p",
                                     argv=["py", "-m", "pytest"], summary="1 failed")
        _finish(sess, "unverified")
        first = json.loads((isolated_memory / f"{sid}.json").read_text(
            encoding="utf-8"))["progress"]["last_run"]["evidence"]

        restored = session.Session()
        memory.load_session(sid, session=restored)
        row = restored.last_run["evidence"]["validation_runs"][0]
        assert row["argv"] == ["py", "-m", "pytest"]
        assert row["exit_code"] == 2 and row["status"] == "failed"
        assert row["cwd"] == "D:/p"

        restored.chat_history.append(AIMessage(content="再存一次"))
        memory.save_session(session=restored)
        second = json.loads((isolated_memory / f"{sid}.json").read_text(
            encoding="utf-8"))["progress"]["last_run"]["evidence"]
        assert second == first, "二次保存不能把证据字段改掉"

    def test_snapshot_is_isolated_from_later_mutation(self, isolated_memory):
        """信号排队期间下一轮改了状态，排队中的快照不能跟着变。"""
        sess = _new_session()
        _saved(sess)
        run_records.begin_run(sess)
        verification.mark_dirty(sess.verification, "src/a.py")
        snapshot = _finish(sess, "unverified")

        run_records.begin_run(sess)                       # 新一轮开始
        verification.mark_dirty(sess.verification, "src/NEW.py")
        sess.pending_verification["files"].append("src/NEW.py")

        assert snapshot["evidence"]["changed_files"] == ["src/a.py"]
        assert "src/NEW.py" not in snapshot["pending_verification"]["files"]

    def test_old_session_without_evidence_still_renders(self, isolated_memory):
        sid = "20240101_000000_000900"
        (isolated_memory / f"{sid}.json").write_text(json.dumps({
            "id": sid, "title": "旧会话", "updated": "2024-01-01", "schema_version": 2,
            "progress": {"version": 1, "revision": 2,
                         "last_run": {"version": 1, "id": "run-old", "phase": "ended",
                                      "outcome": "completed"}},
            "messages": [{"type": "HumanMessage", "content": "你好"},
                         {"type": "AIMessage", "content": "在"}],
        }, ensure_ascii=False), encoding="utf-8")

        sess = session.Session()
        assert memory.load_session(sid, session=sess) is True
        view = _describe(run_records.snapshot_from_loaded(sess))
        assert view["title"] == "本轮回复结束"
        # 旧会话本来就没采集过命令 / 退出码，**不能凭空捏造**
        assert view["validations"] == []
        assert view["can_view_output"] is False

    def test_corrupt_evidence_does_not_take_down_the_chat(self, isolated_memory):
        sid = "20240101_000000_000901"
        (isolated_memory / f"{sid}.json").write_text(json.dumps({
            "id": sid, "title": "坏证据", "updated": "2024-01-01", "schema_version": 2,
            "progress": {"version": 1,
                         "last_run": {"version": 1, "id": "run-x", "phase": "ended",
                                      "outcome": "completed",
                                      "evidence": {"validation_runs": ["垃圾", 5, None]}}},
            "messages": [{"type": "HumanMessage", "content": "你好"},
                         {"type": "AIMessage", "content": "在"}],
        }, ensure_ascii=False), encoding="utf-8")

        sess = session.Session()
        assert memory.load_session(sid, session=sess) is True
        assert len(sess.chat_history) == 2, "坏证据不能牵连聊天历史"
        assert sess.last_run["evidence"]["validation_runs"] == []

    def test_unreadable_status_degrades_to_unknown_not_passed(self):
        out = run_records._normalize_validation_run(
            {"status": "看起来还行", "kind": "tests", "exit_code": "0"})
        assert out["status"] == "unknown", "读不懂绝不能变成「通过」"
        assert out["exit_code"] is None, "字符串 \"0\" 不是退出码 0"


# ══════════════════════════════════════════════════════════════
# 信号隔离：结果在 worker 线程里投，界面线程里画
# ══════════════════════════════════════════════════════════════

@pytest.fixture()
def host(ui, monkeypatch):
    """真窗口（不起 Electron）。.cards()：画出来的卡；.refreshed：侧栏刷了几次；.deliver(…)：worker 线程里投一份结果。"""
    import threading
    ui.chat_area.clear()
    ui._rendered_result_run_id = ""
    monkeypatch.setattr(ui, "refreshed", 0, raising=False)
    monkeypatch.setattr(ui, "_refresh_session_list", lambda *a, **k: setattr(ui, "refreshed", ui.refreshed + 1), raising=False)

    def cards():
        ui.chat_area._flush()
        return [op[2] for op in ui.wire.ops("card")]

    def deliver(sess, snapshot):
        t = threading.Thread(target=ui.deliver_run_result, args=(sess, snapshot["run_id"], snapshot))
        t.start()
        t.join()
    monkeypatch.setattr(ui, "cards", cards, raising=False)
    monkeypatch.setattr(ui, "deliver", deliver, raising=False)
    yield ui
    ui.chat_area.clear()
    ui._rendered_result_run_id = ""


def _settle():
    from src.loop import loop
    loop.spin_once()


def _run_ids(host):
    """画出来的是哪几轮的卡。"""
    return [card.view["run_id"] for card in host.chat_area._cards.values()]


class TestSignalRouting:
    def test_result_reaches_the_card_through_the_queue(self, host):
        sess = _new_session()
        _saved(sess)
        session.set_active(sess)
        run_records.begin_run(sess)
        snapshot = _finish(sess, "failed")

        host.deliver(sess, snapshot)
        assert _run_ids(host) == [], "必须经过队列，不能在 worker 线程里直接画"
        _settle()
        assert _run_ids(host) == [snapshot["run_id"]]

    def test_background_session_result_does_not_enter_the_foreground(self, host):
        background = _new_session()
        _saved(background)
        foreground = _new_session()
        foreground.chat_history[1] = HumanMessage(content="另一个任务")
        _saved(foreground)
        session.set_active(foreground)

        run_records.begin_run(background)
        snapshot = _finish(background, "failed")
        host.deliver(background, snapshot)
        _settle()

        assert _run_ids(host) == [], "后台会话的结果不能插进前台会话"
        assert background.needs_redraw is True
        assert host.refreshed >= 1

    def test_late_result_from_an_old_run_does_not_overwrite(self, host):
        sess = _new_session()
        _saved(sess)
        session.set_active(sess)

        run_records.begin_run(sess)
        old = _finish(sess, "cancelled")
        run_records.begin_run(sess)
        new = _finish(sess, "failed")

        host.deliver(sess, new)
        _settle()
        host.deliver(sess, old)   # 迟到
        _settle()

        assert _run_ids(host) == [new["run_id"]]

    def test_duplicate_signal_renders_only_one_card(self, host):
        sess = _new_session()
        _saved(sess)
        session.set_active(sess)
        run_records.begin_run(sess)
        snapshot = _finish(sess, "failed")

        for _ in range(3):
            host.deliver(sess, snapshot)
        _settle()
        assert _run_ids(host) == [snapshot["run_id"]]

    def test_two_sessions_finishing_interleaved_keep_their_own_results(self, host):
        first = _new_session()
        _saved(first)
        second = _new_session()
        second.chat_history[1] = HumanMessage(content="第二个")
        _saved(second)
        session.set_active(first)

        run_records.begin_run(first)
        run_records.begin_run(second)
        snap_second = _finish(second, "failed")
        snap_first = _finish(first, "limit_reached")

        host.deliver(second, snap_second)
        host.deliver(first, snap_first)
        _settle()

        assert _run_ids(host) == [snap_first["run_id"]]
        assert second.last_result["outcome"] == "failed"
        assert first.last_result["outcome"] == "limit_reached"


class TestFinishedGuard:
    def test_stale_finished_does_not_re_enable_the_button(self, host, monkeypatch):
        """旧 worker 的迟到 finished 不能把新一轮正在用的按钮恢复成可发送。"""
        sess = _new_session()
        session.set_active(sess)
        old_token, new_token = object(), object()
        sess.worker_token = new_token          # 新 worker 已经起来了
        states = []
        host.entry.setPlainText("写了一半的下一句")
        monkeypatch.setattr(host, "_update_btn_state", states.append, raising=False)
        try:
            host._on_finished_sess(sess, old_token)
            assert states == [], "旧 worker 不该动按钮"
            assert host.refreshed == 1, "侧栏照刷（旧那轮的状态确实变了）"

            host._on_finished_sess(sess, new_token)
            assert states == ["enabled"], "当前 worker 的 finished 才收尾"
        finally:
            host.entry.clear()


# ══════════════════════════════════════════════════════════════
# 发给网页的那份（怎么摆、收起展开在 test_message_flow_tidy.py）
# ══════════════════════════════════════════════════════════════

class TestCardOnThePage:
    def test_the_card_says_everything(self, host):
        sess = _new_session()
        _saved(sess)
        session.set_active(sess)
        run_records.begin_run(sess)
        verification.mark_dirty(sess.verification, "src/a.py")
        verification.record_evidence(sess.verification, kind="tests", checker="pytest",
                                     status="failed", exit_code=1, argv=["py", "-m", "pytest"],
                                     summary="1 failed", cwd="D:/p")
        sess.run_ledger.record_usage({"input": 144639, "output": 9360, "total": 153999,
                                      "cache_read": 123018, "cache_write": 7200,
                                      "reasoning": 3540}, rounds=3)
        host._render_result_card(_finish(sess, "unverified", "测试仍有失败项"))
        (card,) = host.cards()
        assert card["short_title"] == "仍有未验证事项", "收成一行用短标题"
        assert card["title"] == "本轮结束，仍有未验证事项", "完整标题在悬停提示里"
        assert card["default_open"] is True, "未验证的卡默认展开：这时正需要看清楚"
        assert card["files"] == ["src/a.py"] and card["reason"] == "测试仍有失败项"
        (row,) = card["primary_rows"]
        assert (row["checker"], row["label"], row["summary"]) == ("pytest", "失败", "1 failed") and "退出码 1" in row["detail"]
        assert "命中率 85.1%" in card["usage_lines"][0]

    def test_continue_button_only_where_continuing_makes_sense(self, host):
        """B04 接上了继续入口：没做完的轮次给按钮，正常完成的不给（B06 时一律不放）。"""
        sess = _new_session()
        _saved(sess)
        session.set_active(sess)
        sess.project = "D:/proj"
        for status, files in (("limit_reached", []), ("completed", ["a.py"])):
            run_records.begin_run(sess)
            for path in files:
                verification.mark_dirty(sess.verification, path)
            host._render_result_card(_finish(sess, status))
        unfinished, done = host.cards()
        assert unfinished["resumable"] is True and any("检查现场后继续" in line for line in unfinished["resume_lines"])
        assert not done.get("resumable") and done["resume_lines"] == []

    def test_buttons_carry_their_own_card_identity(self, host, monkeypatch):
        """按钮带着**这张卡自己的**归属走，不去读当前前台会话。"""
        got = []
        for name in ("_on_result_view_diff", "_on_result_view_output"):
            monkeypatch.setattr(host, name, got.append, raising=False)
        monkeypatch.setattr(host, "_on_result_continue", lambda view, card=None: got.append(view), raising=False)
        monkeypatch.setattr(host, "_open_file_in_panel", lambda path, work_dir=None: got.append(path), raising=False)
        sess = _new_session()
        _saved(sess)
        session.set_active(sess)
        sess.project = "D:/proj-of-this-card"
        run_records.begin_run(sess)
        verification.mark_dirty(sess.verification, "src/a.py")
        _evidence(sess, status="failed", code=1)
        snapshot = _finish(sess, "failed")
        host._render_result_card(snapshot)
        session.set_active(_new_session(project="D:/another"))
        key = next(iter(host.chat_area._cards))
        for action in ("diff", "output", "continue"):
            post(host, t="card", key=key, action=action)
        assert [(v["project"], v["run_id"]) for v in got] == [("D:/proj-of-this-card", snapshot["run_id"])] * 3
        post(host, t="card", key=key, action="file", path="src/a.py")
        assert got[-1] == "src/a.py"


# ══════════════════════════════════════════════════════════════
# 跨进程重绘
# ══════════════════════════════════════════════════════════════

_CHILD = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
from src import paths
paths.set_data_dir(sys.argv[2])
from src import memory, result_view, run_records, session

sess = session.Session()
assert memory.load_session(sys.argv[3], session=sess) is True
snapshot = run_records.snapshot_from_loaded(sess)
view = result_view.describe(snapshot, live_run_id=None)
print(json.dumps({
    "title": view["title"],
    "files": view["files"],
    "validations": [(r["checker"], r["status"], r["exit_code"], r["stale"])
                    for r in view["validations"]],
    "display_source": view["display_source"],
    "has_pending": view["has_pending"],
}, ensure_ascii=False))
'''


class TestFreshProcessRedraw:
    def test_a_new_interpreter_rebuilds_the_card_from_disk(self, isolated_memory, tmp_path):
        """重开程序也要看得到上一轮结果——所以来源不能只有内存里的 render_log。"""
        sess = _new_session()
        sid = _saved(sess)
        run_records.begin_run(sess)
        verification.mark_dirty(sess.verification, "src/a.py")
        verification.record_evidence(sess.verification, kind="tests", checker="pytest",
                                     status="failed", exit_code=1, argv=["py", "-m", "pytest"])
        _finish(sess, "unverified", "测试仍有失败项")

        script = tmp_path / "child.py"
        script.write_text(_CHILD, encoding="utf-8")
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, str(script),
             os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
             str(isolated_memory.parent), sid],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=300, env=env, stdin=subprocess.DEVNULL)
        assert proc.returncode == 0, proc.stderr[-2000:]
        out = json.loads(proc.stdout.strip().splitlines()[-1])

        assert out["title"] == "本轮结束，仍有未验证事项"
        assert out["files"] == ["src/a.py"]
        assert out["validations"] == [["pytest", "failed", 1, False]]
        assert out["display_source"] == "restored"
        assert out["has_pending"] is True


# ══════════════════════════════════════════════════════════════
# 统一收尾的接线
# ══════════════════════════════════════════════════════════════

@pytest.fixture()
def loop_env(monkeypatch, isolated_memory, tmp_path):
    from src import agent as _agent
    from src.models import MODEL_LIST
    sess = _new_session()
    sess.agent_mode = "act"
    _saved(sess)
    sess.project = str(tmp_path)
    # 重载后模型索引会回到默认（默认可能是 Claude Code），显式挑一个 API 模型，
    # 免得误触发真实 CLI。
    sess.current_model_index = next(
        i for i, m in enumerate(MODEL_LIST) if m[1] not in ("claude-code", "ollama"))
    session.bind_thread(sess)
    session.set_active(sess)
    monkeypatch.setattr(_agent, "maybe_generate_session_title", lambda *a, **k: None)
    monkeypatch.setattr(_agent, "_claude_code_loop",
                        lambda ui: (_ for _ in ()).throw(AssertionError("不该调 CLI")))
    yield _agent, sess
    session.unbind_thread()


class TestAgentLoopDelivery:
    def test_normal_run_delivers_one_result(self, loop_env, monkeypatch):
        _agent, sess = loop_env
        monkeypatch.setattr(_agent, "_stream_with_tools",
                            lambda ui: ("好了", [], {"input": 0, "output": 0, "total": 0}, None))
        ui = _UI()
        _agent.agent_loop(ui)

        assert len(ui.results) == 1
        _, run_id, snapshot = ui.results[0]
        assert run_id == sess.last_run["id"] == snapshot["run_id"]
        assert snapshot["outcome"] == "completed"
        assert sess.last_result["run_id"] == run_id

    def test_exception_path_also_delivers(self, loop_env, monkeypatch):
        _agent, sess = loop_env

        def _boom(ui):
            raise RuntimeError("provider 崩了")

        monkeypatch.setattr(_agent, "_stream_with_tools", _boom)
        ui = _UI()
        _agent.agent_loop(ui)
        assert ui.results and ui.results[-1][2]["outcome"] == "failed"

    def test_cancelled_path_delivers(self, loop_env):
        _agent, sess = loop_env
        sess.stop_flag = True
        ui = _UI()
        _agent.agent_loop(ui)
        assert ui.results and ui.results[-1][2]["outcome"] == "cancelled"

    def test_claude_cli_success_still_reports_unverified(self, loop_env, monkeypatch):
        """CLI 的外部验收无法核实——不能凭它的 success 宣称检查通过。"""
        _agent, sess = loop_env
        from src.models import MODEL_LIST
        sess.current_model_index = next(
            i for i, m in enumerate(MODEL_LIST) if m[1] == "claude-code")
        monkeypatch.setattr(_agent, "_claude_code_loop",
                            lambda ui: AgentResult("unverified", "外部工具的验证结果无法核实"))
        ui = _UI()
        _agent.agent_loop(ui)

        view = _describe(ui.results[-1][2])
        assert view["title"] == "本轮结束，仍有未验证事项"
        assert view["validations"] == []

    def test_subagent_runs_deliver_nothing(self, loop_env, monkeypatch):
        _agent, sess = loop_env
        sess.is_subagent = True
        monkeypatch.setattr(_agent, "_stream_with_tools",
                            lambda ui: ("好了", [], {"input": 0, "output": 0, "total": 0}, None))
        ui = _UI()
        _agent.agent_loop(ui)
        assert ui.results == []

    def test_no_fake_ai_message_is_appended_for_the_card(self, loop_env, monkeypatch):
        _agent, sess = loop_env
        monkeypatch.setattr(_agent, "_stream_with_tools",
                            lambda ui: ("好了", [], {"input": 0, "output": 0, "total": 0}, None))
        before = len(sess.chat_history)
        ui = _UI()
        _agent.agent_loop(ui)
        # 只多了模型那条真实回复，没有为了显示卡片而伪造的 AIMessage
        assert len(sess.chat_history) == before + 1
        assert sess.chat_history[-1].content == "好了"


# ══════════════════════════════════════════════════════════════
# 精简成一行（设计稿「消息区：结果卡精简成一行」）
# ══════════════════════════════════════════════════════════════

def _evidence(sess, checker="pytest", status="passed", code=0, **kw):
    verification.record_evidence(sess.verification, kind="tests", checker=checker, status=status,
                                 exit_code=code, argv=["python", "-m", checker], **kw)


class TestCompactView:
    def test_short_title_keeps_its_qualifier(self, isolated_memory):
        sess = _new_session()
        _saved(sess)
        run_records.begin_run(sess)
        _evidence(sess)
        view = _describe(_finish(sess, "completed"))
        assert view["title"] == "本轮执行结束，已执行检查通过"
        assert view["short_title"] == "已执行检查通过", "只去前缀，「已执行」这个限定不能丢"

    def test_meta_names_checks_when_clear_and_counts_failures_otherwise(self, isolated_memory):
        sess = _new_session()
        _saved(sess)
        run_records.begin_run(sess)
        verification.mark_dirty(sess.verification, "a.py")
        _evidence(sess)
        clear = _describe(_finish(sess, "completed"))
        assert clear["meta"] == ["涉及 1 个文件", "pytest"]

        run_records.begin_run(sess)
        verification.mark_dirty(sess.verification, "a.py")
        _evidence(sess, status="failed", code=1)
        _evidence(sess, checker="ruff")
        bad = _describe(_finish(sess, "completed"))
        assert "1 项未通过" in bad["meta"] and "pytest" not in bad["meta"]

    def test_old_records_fold_and_the_latest_stay(self, isolated_memory):
        """截图里 9 条检查只有 2 条代表当前结论：过期 / 被取代的收进「更早的记录」。"""
        sess = _new_session()
        _saved(sess)
        run_records.begin_run(sess)
        verification.mark_dirty(sess.verification, "a.py")
        _evidence(sess, checker="pytest")
        verification.mark_dirty(sess.verification, "a.py")     # 之后又改了：上面那条过期
        _evidence(sess, checker="ruff")
        view = _describe(_finish(sess, "completed"))
        assert [r["checker"] for r in view["primary_rows"]] == ["ruff"]
        assert [r["checker"] for r in view["folded_rows"]] == ["pytest"]
        assert view["folded_note"] == "还有 1 条更早的检查记录（1 条之后又改过文件）"

    def test_when_only_stale_records_remain_they_stay_visible(self, isolated_memory):
        """全都过期了也不能让卡片上一条检查都不剩——那看着像从没跑过。"""
        from src.result_view import split_rows
        rows = [{"checker": "pytest", "status": "passed", "stale": True, "superseded": False}]
        primary, folded = split_rows(rows)
        assert primary == rows and folded == []

    def test_only_a_clean_pass_starts_folded(self, isolated_memory):
        sess = _new_session()
        _saved(sess)
        run_records.begin_run(sess)
        _evidence(sess)
        snap = _finish(sess, "completed")
        snap["pending_verification"] = {}            # 干净的通过：没有待验证事项
        view = _describe(snap)
        assert view["tone"] == "ok" and not view["has_pending"] and not view["resumable"]
        assert view["default_open"] is False, "干净的通过：收成一行"
        snap["pending_verification"] = {"files": ["a.py"], "reason": "改了还没测"}
        assert _describe(snap)["default_open"] is True, "有待验证事项：展开"
        run_records.begin_run(sess)
        _evidence(sess, status="failed", code=1)
        assert _describe(_finish(sess, "completed"))["default_open"], "没全过：展开"
        run_records.begin_run(sess)
        assert _describe(_finish(sess, "limit_reached"))["default_open"], "能继续：展开"

    def test_plain_question_is_quiet(self, isolated_memory):
        sess = _new_session()
        _saved(sess)
        run_records.begin_run(sess)
        assert _describe(_finish(sess, "completed"))["quiet"] is True
        run_records.begin_run(sess)
        verification.mark_dirty(sess.verification, "a.py")
        assert _describe(_finish(sess, "completed"))["quiet"] is False, "改了文件就出卡"

    def test_quiet_run_renders_no_card(self, host):
        sess = _new_session()
        _saved(sess)
        session.set_active(sess)
        run_records.begin_run(sess)
        host._render_result_card(_finish(sess, "completed"))
        assert host.cards() == [], "纯问答不出卡"
        run_records.begin_run(sess)
        verification.mark_dirty(sess.verification, "a.py")
        host._render_result_card(_finish(sess, "completed"))
        assert len(host.cards()) == 1


def test_redraw_while_the_run_is_going_draws_no_running_card(host):
    """切回正在生成的会话 / 生成中切主题都会重画：以前把还没跑完的这一轮画成一张空的
    「本轮仍在运行」卡（打着完成的勾、挂着「上次」）。现在不出卡，跑完时真正的卡照常画。"""
    sess = _new_session()
    _saved(sess)
    session.set_active(sess)
    run_records.begin_run(sess)
    sess.is_generating = True
    try:
        host._redraw_result_card()
        assert host.cards() == [], "还在跑的这一轮不该出卡"
        assert host._rendered_result_run_id == "", "不能记成画过：跑完的卡会被当成重复信号挡掉"
        sess.is_generating = False
        snapshot = _finish(sess, "failed")      # 失败的一轮一定出卡（什么都没改的完成不出）
        host._on_run_result(sess, snapshot["run_id"], snapshot)
        assert _run_ids(host) == [snapshot["run_id"]]
    finally:
        sess.is_generating = False
