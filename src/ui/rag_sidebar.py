"""侧栏「编码 / 知识库」模式入口 + 知识库管理卡片。

位置：侧栏 Logo 下方、"+ 新对话"按钮上方。编码模式只显示模式段控；知识库模式
展开管理卡片（状态行 + 选择目录 / 重建索引）。业务槽函数从 header.py 整体迁入
（顶栏不再有任何知识库控件）。

卡片六态（kbState 属性驱动卡片底色 / 边框 / 文字颜色，见 theme.py 的 #kbCard 段；
设计稿「左侧栏：编码与知识库两个工作区」）：
  none=还没选目录（只给「选择目录」主按钮）/ reading=读取中 / ok=就绪·N 块 /
  stale=需要重建（「重建索引」变主按钮）/ indexing=索引中（忙碌条，按钮禁用）/
  error=读取或重建失败（「重建索引」改叫「重试」）

线程规则：重建在后台线程跑，完成经 bridge.kb_status(state, text, done) 信号回到
主线程更新界面。读状态（index_status）同样在后台线程：
第一次要加载向量库、打开索引，约 1.8s，放在主线程上第一次切到知识库会卡住整个界面
（实测）。结果经 bridge.kb_status_read 回来，带请求序号——只认最新一次，旧结果
（期间换了目录 / 开始重建）直接丢弃。启动后空闲时预热一次（_prewarm_kb_status）。

卡片上写什么在 control/kb_view.py；切工作区、建会话的规则在 control/sessions.py。
"""
from ..control import ChatControl, kb_view
from . import dialogs
from .control_host import control_of
from .desktop import FileDialog


class RagSidebarMixin:
    """侧栏模式入口 + 知识库管理卡片 + RAG 模式切换/重建索引逻辑。"""

    def _has_kb_card(self) -> bool:
        return self.web_sidebar is not None          # 窗口建到一半时还没有

    @property
    def _last_ws_key(self):
        return control_of(self).last_ws_key

    def _check_rag_session_anchor(self, sess):
        ChatControl.check_rag_session_anchor(control_of(self), sess)

    # ── 状态行渲染 ──

    def _set_kb_status(self, state_key: str, text: str, tooltip: str = "", *, word: str = ""):
        """更新知识库卡片：kbState 属性驱动配色（卡片和说明行都挂），画什么在 control/kb_view.py。"""
        v = kb_view.describe(state_key, text, tooltip, word=word)
        self.web_sidebar.set_kb(v, getattr(self, "_kb_reindexing", False))

    def _refresh_kb_status(self):
        """按 index_status（与检索同一套锚校验）刷新状态行——索引若是旧目录/旧模型建的，
        显示「需要重建」而不是把当前目录名和旧索引块数拼在一起误导用户。

        读取在后台线程（见模块说明）：先显示「读取中…」，结果回来再更新。"""
        if not self._has_kb_card():
            return
        from .. import config
        kb = config.RAG_KB_DIR
        self._kb_status_seq = getattr(self, "_kb_status_seq", 0) + 1
        if not kb:
            self._set_kb_status("none", "指向一个放 .md / .pdf 的文件夹，灵犀会建索引，"
                                        "回答时引用里面的资料。",
                                "点「选择目录」指向存放 .md / .pdf 的文件夹")
            return
        if getattr(self, "_kb_reindexing", False):
            return                      # 重建中：状态行归重建进度管，完成后会再刷新
        snap = self._kb_status_key()
        cached = getattr(self, "_kb_status_cache", None)
        if cached and cached[0] == snap:
            # 同一目录、同一套配置读过：先直接显示上次的结果（不闪「读取中」），后台再静默核对
            self._apply_kb_status(kb, cached[1])
        else:
            self._set_kb_status("reading", "正在读取索引…", kb)
        self._read_kb_status_async(self._kb_status_seq, kb, snap)

    def _kb_status_key(self):
        from .. import config
        return (config.RAG_KB_DIR, config.RAG_EMBED_MODEL, config.RAG_EMBED_BASE_URL,
                config.RAG_CHUNK_SIZE, config.RAG_CHUNK_OVERLAP)

    def _read_kb_status_async(self, seq, kb, key):
        snap = dict(zip(("kb_dir", "embed_model", "embed_base_url", "chunk_size", "chunk_overlap"),
                        key))
        bridge = self.bridge
        import threading

        def _work():
            try:
                from ..rag.retriever import index_status
                st = index_status(**snap)
            except Exception as e:
                st = f"{type(e).__name__}: {e}"
            bridge.kb_status_read.emit(seq, kb, st)

        threading.Thread(target=_work, daemon=True, name="kb-status").start()

    def _prewarm_kb_status(self):
        """启动后空闲时读一次（加载向量库），第一次切到知识库就不用等。界面不在知识库也照样
        读——结果只是落到隐藏的状态行上。"""
        from .. import config
        if config.RAG_KB_DIR and self._has_kb_card() \
                and not getattr(self, "_kb_status_seq", 0):
            self._refresh_kb_status()

    def _on_kb_status_read(self, seq, kb, st):
        """bridge.kb_status_read 槽（主线程）：只认最新一次请求的结果。"""
        if not self._has_kb_card() or seq != getattr(self, "_kb_status_seq", 0):
            return
        if getattr(self, "_kb_reindexing", False):
            return
        from .. import config
        if kb != config.RAG_KB_DIR:
            return
        if isinstance(st, dict):
            self._kb_status_cache = (self._kb_status_key(), st)
        self._apply_kb_status(kb, st)

    def _apply_kb_status(self, kb, st):
        v = kb_view.of_index(kb, st)
        self._set_kb_status(v["state"], v["text"], v["tip"], word=v.get("word", ""))

    # ── 工作区切换（编码 / 知识库）、建会话、设成前台：规则在 src/control/sessions.py ──
    # 左侧段控是【工作区切换器】：切到"另一个会话"，不是改当前会话的 session_kind。

    def _set_ui_mode(self, mode):
        ChatControl.set_ui_mode(control_of(self), mode)

    def switch_workspace(self, kind: str):
        ChatControl.switch_workspace(control_of(self), kind)

    def _remember_ws_active(self, sess):
        ChatControl.remember_ws_active(control_of(self), sess)

    def _recent_of_kind(self, kind: str):
        return ChatControl.recent_of_kind(control_of(self), kind)

    def create_session_for_kind(self, kind: str):
        return ChatControl.create_session_for_kind(control_of(self), kind)

    def _normalized_kb_dir(self) -> str:
        return ChatControl.normalized_kb_dir(control_of(self))

    def _compatible_model_index(self, idx: int) -> int:
        return ChatControl.compatible_model_index(control_of(self), idx)

    def _activate_session(self, sess):
        ChatControl.activate_session(control_of(self), sess)

    def _apply_rag_mode_to_ui(self, is_kb: bool):
        """把 rag_mode 落到侧栏控件：段控选中态 / 卡片可见性 / 新对话文案。
        （纯 UI 状态更新，切工作区与切会话同步共用，不复制业务逻辑）"""
        self.web_sidebar.set_workspace(is_kb)
        # 附件入口：知识库模式暂不支持附件（未做摄取），禁用并提示，绝不静默忽略
        tip = ("知识库模式暂不支持附件，请先把资料加入知识库目录并重建索引"
               if is_kb else "上传图片 / 导入项目")
        if self.web_composer is not None:
            self.web_composer.set_plus(not is_kb, tip)
        if is_kb:
            self._refresh_kb_status()

    def _sync_rag_sidebar_from_session(self):
        """切会话后把侧栏模式入口/卡片同步到当前会话（按 session_kind，会话级）。"""
        from .. import session as _session
        if not self._has_kb_card():
            return
        sess = _session.get_active()
        self._apply_rag_mode_to_ui(getattr(sess, "session_kind", "code") == "rag")

    # ── 目录选择 / 重建索引 ──

    def _kb_pick_dir(self):
        from .. import config
        if getattr(self, "_kb_reindexing", False):
            self._show_toast("索引重建中，暂不能切换目录")
            return
        d = FileDialog.getExistingDirectory(
            self, "选择知识库目录（放 .md 的文件夹）", config.RAG_KB_DIR or "")
        if not d:
            return
        if config.set_rag_kb_dir(d):
            self._refresh_kb_status()   # 切换目录后立即刷新（通常显示「需要重建」）
            self._show_toast("已设知识库目录，点「重建索引」开始建库")
        else:
            dialogs.critical(self, "知识库目录没保存", "写入 config.json 失败，请检查文件权限。")

    def _kb_reindex(self):
        from .. import config
        if getattr(self, "_kb_reindexing", False):
            return   # 防重复任务（按钮已禁用，双保险）
        if not config.RAG_KB_DIR:
            dialogs.information(self, "知识库", "请先选择知识库目录（选择目录）。")
            return
        if not config.RAG_EMBED_API_KEY:
            dialogs.warning(self, "知识库",
                            "缺 embedding key（默认复用 qwen_api_key），请在 config.json 配置。")
            return
        # 开始前快照全部配置：worker 全程用快照（不读活配置），完成时校验快照是否仍与
        # 当前配置一致——期间配置被改（手工编辑 config 等）则结果标过期，不冒充成功。
        snap = dict(kb_dir=config.RAG_KB_DIR,
                    model=config.RAG_EMBED_MODEL,
                    base_url=config.RAG_EMBED_BASE_URL,
                    api_key=config.RAG_EMBED_API_KEY,
                    chunk_size=config.RAG_CHUNK_SIZE,
                    chunk_overlap=config.RAG_CHUNK_OVERLAP)
        self._kb_reindexing = True
        self._kb_status_seq = getattr(self, "_kb_status_seq", 0) + 1   # 作废在途的状态读取
        self._set_kb_status("indexing", "切走也不会中断，完成后会提示。", snap["kb_dir"])
        import threading

        def _work():
            try:
                from ..rag.index import reindex
                s = reindex(snap["kb_dir"],
                            embed_model=snap["model"],
                            embed_base_url=snap["base_url"],
                            embed_api_key=snap["api_key"],
                            chunk_size=snap["chunk_size"],
                            chunk_overlap=snap["chunk_overlap"])
                if (config.RAG_KB_DIR != snap["kb_dir"]
                        or config.RAG_EMBED_MODEL != snap["model"]
                        or config.RAG_EMBED_BASE_URL != snap["base_url"]):
                    self.bridge.kb_status.emit(
                        "stale", "重建期间配置已变更，该索引已过期，请重新重建", True)
                else:
                    _dup = f"·去重 {s['duplicates']}" if s.get("duplicates") else ""
                    _cats = s.get("categories") or {}
                    _cat_txt = ("　分域：" + "、".join(f"{k} {v}" for k, v in sorted(_cats.items()))
                                if len(_cats) > 1 else "")
                    self.bridge.kb_status.emit(
                        "ok",
                        f"完成：{s['files']} 文件 / {s['chunks']} 块"
                        f"（新 {s['embedded']}·复用 {s['reused']}{_dup}）{_cat_txt}",
                        True)
            except Exception as e:
                self.bridge.kb_status.emit("error", f"重建失败: {e}", True)

        threading.Thread(target=_work, daemon=True).start()

    def _on_kb_status(self, state_key, text, done):
        """bridge.kb_status 槽（主线程）：更新状态行 + 结束时恢复按钮。"""
        if not self._has_kb_card():
            return
        if done:
            self._kb_reindexing = False
            self._kb_status_cache = None     # 索引变了：缓存的块数作废
        if done and state_key == "ok":
            # 成功：统计进 toast，状态行用 index_status 重新校验后的真实状态
            self._show_toast(text)
            self._refresh_kb_status()
        else:
            word = "重建失败" if state_key == "error" else ""
            detail = text[len("重建失败: "):] if text.startswith("重建失败: ") else text
            self._set_kb_status(state_key, detail, text, word=word)
