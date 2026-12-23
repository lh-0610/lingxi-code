"""发送 / 准入 / 结果卡这几块在真窗口里的行为清单：以前没有测试说明现状的那些。

控制逻辑从 src/ui/ 的 mixin 搬到 src/control/ 之前先写下来（2026-12-23），搬完一条断言都没改。
主要路径已有的测试不在这里重复，见 test_b09_exit_barrier.py、test_b09b_input_queue.py、
test_b04_recovery.py、test_result_card.py；不起窗口的在 test_chat_control.py。
"""
import gc
import os
import threading

import pytest
from langchain_core.messages import HumanMessage, SystemMessage
from PySide6.QtCore import QEvent

from src import agent, session, state
from src.agent_result import AgentResult
from src.ui.chat_window import ChatUI


@pytest.fixture()
def qapp(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def pushed(monkeypatch):
    """手机端收到的回执（标题, 正文）。"""
    from src import telegram_push
    out = []
    monkeypatch.setattr(telegram_push, "push", lambda kind, title, body: out.append((title, body)))
    return out


@pytest.fixture()
def ui(qapp, monkeypatch, isolated_memory, pushed):
    """真实 ChatUI，模型 / MCP 全部离线；提示换成记录，worker 换成卡在闸上的假循环。"""
    from src import config, mcp_client, models, tools

    def _forbidden(*a, **k):
        raise AssertionError("测试不许调用真实模型")

    monkeypatch.setattr(models, "_create_llm", _forbidden)
    monkeypatch.setattr(mcp_client, "init_mcp", lambda: None)
    monkeypatch.setattr(tools, "get_mcp_tools", lambda: [])
    monkeypatch.setattr(agent, "_BOUND_LLM_CACHE", {})
    monkeypatch.setattr(ChatUI, "_show_current_model_config_warning", lambda self: None)
    monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", False)
    gate, runs = threading.Event(), []

    def _loop(ui_, *, resume=None):
        runs.append(session.current_session())
        gate.wait(10)
        return AgentResult("completed")

    monkeypatch.setattr(agent, "agent_loop", _loop)
    w = ChatUI()
    w.toasts, w.runs, w.gate = [], runs, gate
    w._show_toast = lambda text, duration=1500: w.toasts.append(str(text))
    yield w
    gate.set()
    for sess in {id(s): s for s in runs}.values():
        if sess.last_worker is not None:
            sess.last_worker.join(5)
    if state.ui_ref is w:
        state.ui_ref = None
    w.close()
    qapp.processEvents()
    w.deleteLater()
    gc.collect()
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)
    qapp.processEvents()


def _type(ui, text):
    ui.entry.setPlainText(text)
    ui._check_input_state()


def _sent(sess):
    return [m.content for m in sess.chat_history if isinstance(m, HumanMessage)]


@pytest.fixture()
def finishing(ui):
    """「已停止但旧 worker 还在收尾」：标志已清、线程还活着。"""
    release = threading.Event()
    worker = threading.Thread(target=release.wait, args=(10,), daemon=True)
    worker.start()
    sess = session.get_active()
    sess.chat_history = [SystemMessage(content="s"), HumanMessage(content="开场")]
    sess.last_worker = worker
    sess.is_generating = False
    yield sess
    release.set()
    worker.join(5)


# ══════════════════════════════════════════════════════════════
# 启动闸：拒绝的理由、复核失效的理由
# ══════════════════════════════════════════════════════════════

class TestGate:
    def test_retry_is_refused_while_the_old_worker_is_finishing(self, ui, finishing):
        assert ui._gate_new_run_request(finishing, "retry") == "busy"
        assert ui.toasts == ["上一轮仍在结束，暂时无法重试，请稍后再试"]
        assert ui._pending_run_for(finishing) is None

    def test_sending_while_generating_is_refused_by_the_gate(self, ui, pushed):
        sess = session.get_active()
        sess.is_generating = True
        try:
            assert ui._gate_new_run_request(sess, "send", text="x") == "busy"
            assert ui._gate_new_run_request(sess, "queue", text="x") == "busy"
            assert ui.toasts == ["正在生成中，请先停止再发送"], "队列派发走到这里不打扰用户"
            assert pushed == []
            assert ui._gate_new_run_request(sess, "remote", text="x") == "busy"
            assert pushed == [("灵犀消息未发送", "当前正在生成中，消息未接收")]
        finally:
            sess.is_generating = False

    def test_continue_or_undo_holding_the_barrier_blocks_sending(self, ui, pushed):
        sess = session.get_active()
        sess.resume_pending = True
        assert ui._gate_new_run_request(sess, "remote", text="x") == "busy"
        assert ui.toasts == ["「继续/撤销」正在等待当前运行结束，请稍后再试"]
        assert pushed == [("灵犀消息未发送", "正在等待当前运行结束，消息未接收")]

    def _registered(self, ui, sess, source="send"):
        assert ui._gate_new_run_request(sess, source, text="等着发的") == "queued"
        return ui._pending_run_for(sess)

    @pytest.mark.parametrize("drift,reason", [
        (lambda s, r, mp: None, ""),
        (lambda s, r, mp: setattr(r, "cancelled", True), "请求已取消"),
        (lambda s, r, mp: session.set_active(session.Session()), "已切换到其它会话"),
        (lambda s, r, mp: setattr(s, "current_session_id", "另一个"), "会话已被重置或重新载入"),
        (lambda s, r, mp: setattr(s, "project", "D:/elsewhere"), "项目归属已改变"),
        (lambda s, r, mp: mp.setattr(state, "current_project", "D:/elsewhere"), "项目归属已改变"),
        (lambda s, r, mp: setattr(s, "worktree", {"path": "D:/wt-b"}), "工作目录（隔离区）已改变"),
        (lambda s, r, mp: setattr(s, "last_worker", None), "已有新一轮运行"),
    ])
    def test_every_drift_is_a_reason_not_to_send(self, ui, finishing, monkeypatch, drift, reason):
        req = self._registered(ui, finishing)
        drift(finishing, req, monkeypatch)
        assert ui._pending_invalid_reason(req) == reason

    def test_cancelling_tells_the_phone_only_for_a_phone_message(self, ui, finishing, pushed):
        self._registered(ui, finishing, "remote")
        pushed.clear(), ui.toasts.clear()
        ui._cancel_pending_run(finishing, "已切换到其它会话，待发送的消息已取消")
        assert ui.toasts == ["已切换到其它会话，待发送的消息已取消"]
        assert pushed == [("灵犀消息未发送", "已切换到其它会话，待发送的消息已取消")]
        pushed.clear(), ui.toasts.clear()
        self._registered(ui, finishing, "send")
        ui.toasts.clear()
        ui._cancel_pending_run(finishing, "取消")
        assert (ui.toasts, pushed) == (["取消"], [])
        ui._cancel_pending_run(finishing, "没有等着的就什么都不说")
        assert ui.toasts == ["取消"]

    def test_undoing_a_task_switch_waits_for_the_message_first(self, ui, finishing):
        finishing.last_task_switch = {"new_task_id": "t", "switch_version": 1}
        self._registered(ui, finishing)
        said = []
        ui.show_message = lambda text, tag: said.append((text, tag))
        ui._on_undo_task_switch()
        assert said == [("有消息正在等待当前运行结束，请先等它发出或撤回后再撤销任务切换。", "system")]
        assert finishing.resume_pending is False


# ══════════════════════════════════════════════════════════════
# 发送前的拦截：压缩中、知识库没准备好、模型看不了图
# ══════════════════════════════════════════════════════════════

class TestBeforeSending:
    def test_not_while_compacting(self, ui):
        ui._compacting.add(session.get_active())
        _type(ui, "你好")
        ui._send_message()
        assert ui.toasts == ["正在压缩上下文，压完再发"]
        assert ui.entry.toPlainText() == "你好" and ui.runs == []

    @pytest.fixture()
    def kb(self, ui, monkeypatch, tmp_path):
        from src import config
        from src.rag import retriever
        sess = session.get_active()
        sess.session_kind = "rag"
        sess.chat_history = [SystemMessage(content="s")]
        monkeypatch.setattr(config, "RAG_KB_DIR", str(tmp_path))
        status = {"ok": True, "chunks": 3, "reason": ""}
        monkeypatch.setattr(retriever, "index_status", lambda **k: status)
        return sess, status

    def test_kb_without_a_directory(self, ui, kb, monkeypatch):
        from src import config
        monkeypatch.setattr(config, "RAG_KB_DIR", "")
        _type(ui, "查一下")
        ui._send_message()
        assert ui.toasts == ["请先在左侧「选择目录」并「重建索引」，再开始知识库提问"]
        assert ui.entry.toPlainText() == "查一下" and ui.runs == []

    def test_kb_index_not_ready_does_not_bind_the_session(self, ui, kb):
        sess, status = kb
        status.update(ok=False, reason="索引和当前配置对不上")
        _type(ui, "查一下")
        ui._send_message()
        assert ui.toasts == ["知识库索引和当前配置对不上——请先「重建索引」再提问"]
        assert not sess.rag_kb_dir and ui.runs == [], "被拦下的发送不把空会话钉死在某个库"

    def test_kb_status_error_counts_as_not_ready(self, ui, kb, monkeypatch):
        from src.rag import retriever

        def _boom(**k):
            raise OSError("读不了")

        monkeypatch.setattr(retriever, "index_status", _boom)
        _type(ui, "查一下")
        ui._send_message()
        assert ui.toasts == ["知识库索引状态读取失败——请先「重建索引」再提问"]

    def test_kb_other_library_is_refused(self, ui, kb):
        sess, _status = kb
        sess.rag_kb_dir = "D:/另一个库"
        _type(ui, "查一下")
        ui._send_message()
        assert ui.toasts == ["本对话的知识库与当前目录不同，请切回原目录或新建知识库对话再提问"]
        assert ui.runs == []

    def test_kb_ready_binds_the_session_and_sends(self, ui, kb):
        sess, _status = kb
        _type(ui, "查一下")
        ui._send_message()
        assert sess.rag_kb_dir == ui._normalized_kb_dir() and sess.rag_kb_dir
        assert _sent(sess) == ["查一下"] and ui.entry.toPlainText() == ""

    def test_picture_without_any_vision_model(self, ui, monkeypatch):
        monkeypatch.setattr(agent, "current_model_supports_vision", lambda: False)
        monkeypatch.setattr(agent, "get_vision_model_index", lambda: -1)
        said = []
        monkeypatch.setattr(ui, "_append_html", lambda text, tag: said.append((text, tag)))
        sess = session.get_active()
        sess.chat_history = [SystemMessage(content="s")]
        assert ui._do_send("看看", [("a.png", "QUJD")]) is False
        assert said == [("\n当前模型不支持图片。请先在「设置 → 图片识别模型」里选一个能看图的模型。\n",
                         "tool_result")]
        assert sess.is_generating is False and _sent(sess) == [] and ui.runs == []


class TestAfterSending:
    @pytest.mark.parametrize("with_picture", [False, True])
    def test_the_button_is_stop_once_the_input_is_empty(self, ui, monkeypatch, tmp_path, with_picture):
        """带图发送后输入框已经空了，发送键以前却停在「排队发送」的箭头，点下去其实是停止。"""
        import base64
        monkeypatch.setattr(agent, "current_model_supports_vision", lambda: True)
        _type(ui, "看看")
        if with_picture:
            png = tmp_path / "a.png"
            png.write_bytes(base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))
            ui._add_pending_image(str(png))
        ui._on_send_click()
        assert session.get_active().is_generating
        assert ui.entry.toPlainText() == "" and ui._pending_images == []
        assert ui.send_btn.property("state") == "stop"
        assert ui.send_btn.toolTip() == "停止（Esc）"


# ══════════════════════════════════════════════════════════════
# 底栏的用量文字
# ══════════════════════════════════════════════════════════════

class TestTokenLabel:
    @pytest.mark.parametrize("used,level", [(30_000, "充裕"), (64_000, "适中"), (110_000, "紧张")])
    def test_total_and_context_level(self, ui, monkeypatch, used, level):
        monkeypatch.setattr(ui, "_ctx_window", lambda: 128_000)
        ui._update_token_usage({"input": 1_200_000, "output": 900, "total": 1_200_900}, {"input": used})
        label = ui.token_usage_label
        assert label.text() == f"Token 已用 1.2M  ·  上下文 {used / 1000:.1f}K/128K·{level}"
        assert label.toolTip() == ("本会话累计：输入 1.2M · 输出 900 · 总计 1.2M\n"
                                   f"当前上下文占用：约 {used / 1000:.1f}K / 窗口 128K")
        assert not label.isHidden()

    def test_without_this_rounds_input_only_the_total_shows(self, ui):
        sess = session.get_active()
        sess.session_token_usage = {"input": 10, "output": 5, "total": 0}
        ui._refresh_token_label_from_session()
        assert ui.token_usage_label.isHidden(), "还没用量：不显示"
        sess.session_token_usage = {"input": 10, "output": 5, "total": 15}
        ui._refresh_token_label_from_session()
        assert ui.token_usage_label.text() == "Token 已用 15"
        assert ui.token_usage_label.toolTip() == "本会话累计：输入 10 · 输出 5 · 总计 15"

    def test_unknown_model_has_no_window(self, ui):
        session.get_active().current_model_index = 10_000
        assert ui._ctx_window() == 0


# ══════════════════════════════════════════════════════════════
# 结果卡上的按钮
# ══════════════════════════════════════════════════════════════

class TestResultCardButtons:
    def test_output_text(self, ui):
        shown = []
        ui._show_text_dialog = lambda title, text: shown.append((title, text))
        ui._on_result_view_output({"validations": [
            {"checker": "pytest", "path": "a.py", "label": "失败", "stale": True,
             "argv": ["py", "-m", "pytest"], "cwd": "D:/p", "detail": "退出码 1",
             "summary": "1 failed", "reason": "断言"},
            {"checker": "ruff", "label": "通过", "command": "ruff check"},
            {"checker": "语法", "label": "通过"}]})
        assert shown == [("验证输出", "\n".join([
            "── pytest · a.py · 失败（已过期）", "命令: py -m pytest", "目录: D:/p   退出码 1",
            "1 failed", "原因: 断言", "",
            "── ruff · 通过", "命令: ruff check", "目录: （未记录）   ", "",
            "── 语法 · 通过", "命令: （进程内执行，无 argv）", "目录: （未记录）   ", "",
            "完整工具输出在上面的对话记录里；这里只保留卡片采集到的摘要。"]))]
        shown.clear()
        ui._on_result_view_output({})
        assert shown[0][1].startswith("本轮没有留下验证记录。")

    def test_too_many_changed_files_says_how_many_are_left(self, ui, tmp_path):
        opened = []
        ui._open_file_in_panel = lambda path, work_dir=None: opened.append((path, work_dir))
        ui._settle_file_panel = lambda: opened.append("开完了对齐一次面板")
        ui._on_result_view_diff({"work_dir": str(tmp_path),
                                 "files": [f"f{i}.py" for i in range(10)] + ["f0.py"]})
        assert opened == [(f"f{i}.py", str(tmp_path)) for i in range(8)] + ["开完了对齐一次面板"]
        assert ui.toasts == ["还有 2 个文件没打开：文件面板一次最多开 8 个标签页"]

    def test_nothing_to_show(self, ui, tmp_path):
        ui._on_result_view_diff({})
        ui._on_result_view_diff({"work_dir": str(tmp_path), "files": []})
        assert ui.toasts == ["该运行没有关联目录，无法查看改动", "这一轮没有记录到改动的文件"]


class TestRelocateFromTheCard:
    """预检说项目目录没了 → 让用户指到新位置。"""

    @pytest.fixture()
    def relocate(self, ui, monkeypatch, tmp_path):
        from PySide6.QtWidgets import QFileDialog
        from src import workspace_anchor
        from src.ui import dialogs
        sess = session.get_active()
        sess.last_run = {"id": "r1", "workspace": None}
        box = {"picked": str(tmp_path), "same": (True, ""), "answer": dialogs.Yes,
               "asked": [], "warned": [], "continued": []}
        monkeypatch.setattr(QFileDialog, "getExistingDirectory",
                            staticmethod(lambda *a: box["picked"]))
        monkeypatch.setattr(workspace_anchor, "same_repository", lambda anchor, path: box["same"])
        monkeypatch.setattr(dialogs, "question",
                            lambda *a, **k: (box["asked"].append(k["detail"]), box["answer"])[1])
        monkeypatch.setattr(dialogs, "warning", lambda parent, title, text: box["warned"].append(text))
        monkeypatch.setattr(ui, "_on_result_continue",
                            lambda view, card=None, **k: box["continued"].append((view, card)))
        box["go"] = lambda s=sess: ui._resume_relocate_project(s, {"run_id": "r1"}, "卡", "D:/old")
        box["sess"] = sess
        box["norm"] = os.path.normpath(str(tmp_path)).replace("\\", "/")
        return box

    def test_same_repository_moves_and_continues(self, ui, relocate):
        relocate["go"]()
        assert relocate["sess"].project == relocate["norm"] == state.current_project
        assert relocate["continued"] == [({"run_id": "r1"}, "卡")]
        assert relocate["asked"] == [] and relocate["warned"] == []

    def test_cancelling_the_picker_changes_nothing(self, ui, relocate):
        before = relocate["sess"].project
        relocate["picked"] = ""
        relocate["go"]()
        assert relocate["sess"].project is before and relocate["continued"] == []

    def test_another_repository_is_refused(self, ui, relocate):
        relocate["same"] = (False, "是另一个仓库")
        relocate["go"]()
        assert relocate["warned"] == [f"{relocate['norm']}\n\n是另一个仓库。没有修改这个会话的项目。"]
        assert relocate["continued"] == []

    def test_unsure_asks_and_no_means_no(self, ui, relocate):
        from src.ui import dialogs
        relocate.update(same=(None, "没有记录"), answer=dialogs.No)
        relocate["go"]()
        assert relocate["asked"] == [relocate["norm"]]
        assert relocate["continued"] == [] and relocate["warned"] == []

    def test_switched_away_while_picking(self, ui, relocate):
        sess = relocate["sess"]
        session.set_active(session.Session())
        relocate["go"](sess)
        assert ui.toasts == ["已切换到其它会话，未修改项目位置"]
        assert relocate["continued"] == []
