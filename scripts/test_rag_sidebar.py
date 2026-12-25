"""侧栏「编码 / 知识库」切换 + 知识库管理卡片（ui/rag_sidebar.py）：卡片此刻写什么、读状态不卡界面、重建索引的来回。

真窗口、假外壳，看的是发给网页的那份。卡片六种样子在 test_sidebar_view.py，网页真画出来在 test_web_sidebar.py，
切工作区、建会话的先后规则在 test_session_window_rules.py。
"""
import threading
import time

import pytest

import src.rag.index as idx_mod
import src.rag.retriever as rmod
from src import agent, config
from src import session as _session
from src.control.sidebar_view import RAG_FOLD_KEY
from test_shell_view import post, spin, ui, window  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


@pytest.fixture()
def host(ui, monkeypatch):
    """编码工作区、没在重建、没读过状态。"""
    monkeypatch.setattr(config, "RAG_KB_DIR", "")

    def fresh():
        ui._kb_reindexing, ui._kb_status_cache = False, None
        ui._last_ws_key.clear()
        ui._apply_rag_mode_to_ui(False)
    fresh()
    ui.wire.said.clear()
    yield ui
    monkeypatch.undo()
    fresh()


def toasts(w):
    return w.wire.told("toast")


def card(w) -> dict:
    """知识库卡片此刻画着什么（locked：两个按钮点不了）。"""
    return w.web_sidebar._shown["kbCard"][1]


def workspace(w):
    """(选中的是不是知识库, 新对话按钮上写什么)。"""
    return w.web_sidebar._shown["workspace"][1:]


@pytest.fixture()
def kb(host, monkeypatch, tmp_path):
    """选好了的知识库目录。"""
    path = tmp_path / "产品资料库"
    path.mkdir()
    monkeypatch.setattr(config, "RAG_KB_DIR", str(path))
    return path


class _FakeThread:
    """同步执行的假线程：让后台那一趟确定性跑完（含结果信号），便于断言。"""

    def __init__(self, target=None, daemon=None, **kw):
        self._target = target

    def start(self):
        self._target()


@pytest.fixture()
def sync_threads(monkeypatch):
    monkeypatch.setattr(threading, "Thread", _FakeThread)


class TestWorkspace:
    def test_apply_rag_mode_to_ui(self, host):
        """段控选中 + 新对话文案 + 附件入口随工作区。"""
        for on, new_chat in ((True, "新知识库对话"), (False, "新对话")):
            host._apply_rag_mode_to_ui(on)
            assert workspace(host) == (on, new_chat)
            enabled, tip = host.web_composer._shown["plusButton"][1:]
            assert enabled is not on and ("暂不支持附件" in tip) is on, "知识库模式不收附件，说清楚，不静默忽略"

    def test_sync_from_session_by_kind(self, host):
        """侧栏跟随当前会话的 session_kind（会话级）。"""
        kb_sess = _session.Session()
        kb_sess.session_kind = "rag"
        _session.set_active(kb_sess)
        host._sync_rag_sidebar_from_session()
        assert workspace(host)[0] is True
        _session.set_active(_session.Session())   # 默认 code
        host._sync_rag_sidebar_from_session()
        assert workspace(host)[0] is False

    def test_generating_blocks_mode_switch(self, host):
        """生成期间拒绝切换工作区，选中态不变，也不改会话类型。"""
        active = _session.get_active()          # 默认 code
        active.is_generating = True
        try:
            post(host, t="pickWorkspace", kb=True)
        finally:
            active.is_generating = False
        assert _session.get_active() is active and active.session_kind == "code"
        assert workspace(host)[0] is False
        assert any("生成中" in t for t in toasts(host))


class TestWorkspaceHelpers:
    """工作区 helper 的纯逻辑（不激活 UI）：会话构造 / 模型兼容 / 最近会话选取 / 锚点校验。"""

    def test_create_code_session(self, host):
        s = host.create_session_for_kind("code")
        assert s.session_kind == "code" and s.rag_mode is False

    def test_create_rag_session_decoupled(self, host, kb):
        s = host.create_session_for_kind("rag")
        assert s.session_kind == "rag" and s.rag_mode is True
        assert s.project is None                       # 与代码项目彻底解耦
        assert s.rag_kb_dir                             # 锚定当前知识库目录（规范化）

    def test_rag_session_avoids_claude_code(self, host, monkeypatch):
        # 造一个 Claude Code 在前、API 模型在后的列表
        fake = [("Claude Code", "claude-code", "claude", False),
                ("Qwen", "cloud", "qwen-max", False)]
        monkeypatch.setattr(agent, "MODEL_LIST", fake)
        _session.get_active().current_model_index = 0   # 当前是 CC
        s = host.create_session_for_kind("rag")
        assert fake[s.current_model_index][1] != "claude-code"   # 换成了兼容模型

    def test_recent_of_kind_prefers_remembered_unsaved(self, host):
        s = _session.Session()
        s.session_kind = "rag"
        _session.register(s)                             # 无 id 的未存盘空会话
        host._last_ws_key["rag"] = s.key
        try:
            sid, live = host._recent_of_kind("rag")
            assert sid is None and live is s             # 未存盘 → 返回内存对象
        finally:
            _session.drop(s.key)

    def test_check_anchor_warns_on_mismatch(self, host, kb):
        s = _session.Session()
        s.session_kind = "rag"
        s.rag_kb_dir = "/some/other/kb"
        host._check_rag_session_anchor(s)
        assert any("知识库与当前配置不同" in t for t in toasts(host))


class TestKbStatusStates:
    @pytest.fixture(autouse=True)
    def _sync(self, sync_threads):
        pass

    def test_unconfigured(self, host):
        host._refresh_kb_status()
        v = card(host)
        assert (v["state"], v["name"]) == ("none", "还没选知识库目录")
        assert v["reindex"] == "" and v["pick_main"], "没目录时只给「选择目录」"

    def test_available_with_chunks(self, host, kb, monkeypatch):
        monkeypatch.setattr(rmod, "index_status", lambda **kw: {"chunks": 11, "ok": True, "reason": ""})
        host._refresh_kb_status()
        v = card(host)
        assert (v["state"], v["text"], v["name"]) == ("ok", "11 块", "产品资料库")
        assert str(kb) in v["tip"]                        # 悬停提示完整路径

    def test_needs_rebuild_makes_reindex_the_primary_button(self, host, kb, monkeypatch):
        monkeypatch.setattr(rmod, "index_status", lambda **kw: {
            "chunks": 5, "ok": False, "reason": "知识库目录已切换（或索引缺目录信息），需重建索引"})
        host._refresh_kb_status()
        v = card(host)
        assert (v["state"], v["word"], v["reindex_main"], v["pick_main"]) == ("stale", "需要重建", True, False)

    def test_failed_rebuild_offers_retry(self, host, kb):
        host.bridge.kb_status.emit("error", "重建失败: embed down", True)
        v = card(host)
        assert (v["state"], v["word"], v["reindex"]) == ("error", "重建失败", "重试")
        assert v["text"] == "embed down", "说明行不重复「重建失败」"
        assert "重建失败" in v["tip"]

    def test_indexing_shows_a_busy_bar_only_while_indexing(self, host, kb):
        host._set_kb_status("indexing", "切走也不会中断，完成后会提示。")
        assert card(host)["busy"] is True
        host._set_kb_status("ok", "3 块")
        assert card(host)["busy"] is False


class TestKbStatusOffMainThread:
    """第一次读知识库状态要加载向量库、打开索引（实测约 1.8s）。早先在主线程读，
    第一次从编码切到知识库整个界面卡住。"""

    def test_slow_read_does_not_block_the_ui(self, host, kb, monkeypatch):
        def slow(**kw):
            time.sleep(0.8)
            return {"chunks": 7, "ok": True, "reason": ""}

        monkeypatch.setattr(rmod, "index_status", slow)
        t0 = time.perf_counter()
        host._refresh_kb_status()
        assert time.perf_counter() - t0 < 0.3, "读状态不该占着主线程"
        assert (card(host)["state"], card(host)["word"]) == ("reading", "读取中…")
        spin(lambda: card(host)["state"] == "ok", what="读完")
        assert card(host)["text"] == "7 块"

    @pytest.fixture()
    def three(self, host, kb, monkeypatch, sync_threads):
        """读过一次：3 块。"""
        monkeypatch.setattr(rmod, "index_status", lambda **kw: {"chunks": 3, "ok": True, "reason": ""})
        host._refresh_kb_status()
        assert card(host)["text"] == "3 块"
        return host

    def test_an_older_result_never_overwrites_a_newer_one(self, three, kb):
        three._on_kb_status_read(three._kb_status_seq - 1, str(kb), {"chunks": 999, "ok": True, "reason": ""})
        assert card(three)["text"] == "3 块", "上一次（序号更小）的结果迟到：丢掉"

    def test_a_result_for_another_directory_is_dropped(self, three, tmp_path):
        three._on_kb_status_read(three._kb_status_seq, str(tmp_path / "别的目录"), {"chunks": 999, "ok": True, "reason": ""})
        assert card(three)["text"] == "3 块"

    def test_reindex_drops_the_cached_count(self, three):
        assert three._kb_status_cache is not None
        three.bridge.kb_status.emit("error", "重建失败: boom", True)
        assert three._kb_status_cache is None, "索引变了，缓存的块数不能再拿来显示"

    def test_second_switch_shows_the_last_result_without_flashing(self, host, kb, monkeypatch):
        monkeypatch.setattr(rmod, "index_status", lambda **kw: {"chunks": 5, "ok": True, "reason": ""})
        host._refresh_kb_status()
        spin(lambda: card(host)["text"] == "5 块", what="读完")
        gate, done = threading.Event(), threading.Event()

        def blocked(**kw):
            gate.wait(5)
            done.set()
            return {"chunks": 5, "ok": True, "reason": ""}

        monkeypatch.setattr(rmod, "index_status", blocked)
        host._refresh_kb_status()
        assert card(host)["text"] == "5 块", "读过的直接显示，不闪「读取中」"
        gate.set()
        assert done.wait(5)

    def test_reading_fails_shows_error(self, host, kb, monkeypatch, sync_threads):
        def boom(**kw):
            raise RuntimeError("chroma 打不开")

        monkeypatch.setattr(rmod, "index_status", boom)
        host._refresh_kb_status()
        assert card(host)["state"] == "error" and "chroma 打不开" in card(host)["tip"]


class TestReindexFlow:
    @pytest.fixture(autouse=True)
    def _ready(self, host, kb, monkeypatch, sync_threads):
        monkeypatch.setattr(config, "RAG_EMBED_API_KEY", "k")

    def test_buttons_disabled_during_and_restored_after(self, host, monkeypatch):
        """重建期间两个管理按钮禁用 + 状态为「索引中」；结束后恢复。"""
        seen = []

        def _fake_reindex(kb_dir, **kw):
            seen.append((card(host)["locked"], card(host)["state"], host._kb_reindexing))
            return {"files": 1, "chunks": 2, "embedded": 2, "reused": 0}

        monkeypatch.setattr(idx_mod, "reindex", _fake_reindex)
        monkeypatch.setattr(rmod, "index_status", lambda **kw: {"chunks": 2, "ok": True, "reason": ""})
        post(host, t="kbReindex")
        assert seen == [(True, "indexing", True)]
        # 结束后：按钮恢复、状态经 index_status 校验为可用
        assert not card(host)["locked"] and host._kb_reindexing is False
        assert card(host)["state"] == "ok"
        assert any("完成" in t for t in toasts(host))

    def test_failure_restores_buttons_with_error_state(self, host, monkeypatch):
        def _boom(kb_dir, **kw):
            raise RuntimeError("embed down")
        monkeypatch.setattr(idx_mod, "reindex", _boom)
        post(host, t="kbReindex")
        assert not card(host)["locked"] and card(host)["state"] == "error"

    def test_stale_config_marks_expired(self, host, monkeypatch, tmp_path):
        """重建期间配置被改 → 结果标过期（stale），不冒充成功。"""
        def _fake_reindex(kb_dir, **kw):
            monkeypatch.setattr(config, "RAG_KB_DIR", str(tmp_path / "other"))   # 模拟期间改配置
            return {"files": 1, "chunks": 1, "embedded": 1, "reused": 0}

        monkeypatch.setattr(idx_mod, "reindex", _fake_reindex)
        post(host, t="kbReindex")
        assert card(host)["state"] == "stale" and not card(host)["locked"]

    def test_pick_dir_blocked_while_reindexing(self, host, monkeypatch):
        from src.ui import rag_sidebar
        monkeypatch.setattr(rag_sidebar.FileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: pytest.fail("不该问")))
        host._kb_reindexing = True
        post(host, t="kbPick")
        assert any("重建中" in t for t in toasts(host))


def test_rag_session_blocks_project_menu(host):
    """P1#2：知识库模式禁用项目菜单——避免切项目产出 code+RAG 的混合会话。"""
    rag = _session.Session()
    rag.session_kind = "rag"
    _session.set_active(rag)
    host._show_project_menu()          # rag → 早退，不建菜单
    assert host.web_popups.desk.open == [] and host.wire.ops("popup") == []
    assert any("知识库模式" in t for t in toasts(host))


def test_rag_group_uses_distinct_collapse_key(monkeypatch):
    """P2#3：知识库对话与编码「无项目」都没有项目路径，折叠状态必须独立。"""
    from src.control.sidebar_view import SidebarState, describe
    monkeypatch.setattr(agent, "list_sessions", lambda *a, **k: [])
    rag = _session.Session()
    rag.session_kind = "rag"
    _session.set_active(rag)
    (g,) = describe(SidebarState())["groups"]
    assert (g["name"], g["path"], g["key"]) == ("知识库对话", None, RAG_FOLD_KEY) and RAG_FOLD_KEY is not None


def test_string_false_does_not_check_rerank():
    """设置页必须与 config 运行时共用严格布尔解析，不能让 bool("false") 开启重排。"""
    from src.control.settings_form import bool_of
    assert bool_of({"rag": {"rerank": "false"}}, "rag.rerank") is False
    assert bool_of({"rag": {"rerank": True}}, "rag.rerank") is True
