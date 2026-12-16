"""「这个项目带了钩子，要运行吗？」卡（设计稿「钩子」②）。

项目里的 .lingxi/hooks.json 可能是别人写的（clone 下来的仓库），钩子会在你的电脑上直接运行命令，
所以第一次要用到时先问：
- 信任并运行：记在这个项目上（hooks.json 内容变了会再问一次）；
- 这次不运行（Esc）：只跳过这次会话，下次打开还会问；
- 查看 hooks.json：在右边的文件面板里打开，卡片留着。
和确认卡同一个位置、同一套样式，worker 同步方式也一样（holder + Event）。不设 Enter 快捷键：
信任要你看清楚再点。
"""
import threading

from PySide6.QtCore import Qt, QSize
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from .fonts import MONO_CSS

TRUST_ROWS_MAX = 8      # 卡上最多列这么多个钩子，多的写「还有 N 个」


class HookTrustCardMixin:
    """ChatUI 混入。"""

    def _build_hook_trust_bar(self):
        bar = QFrame()
        bar.setObjectName("hookTrustBar")
        bar.setVisible(False)
        bar.setFixedWidth(920)   # _resize_input_container 同步
        v = QVBoxLayout(bar)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(8)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        self._hook_trust_icon = QLabel()
        self._hook_trust_icon.setFixedSize(16, 16)
        self._hook_trust_title = QLabel()
        self._hook_trust_title.setObjectName("hookTrustTitle")
        badge = QLabel("需要确认")
        badge.setObjectName("hookTrustBadge")
        title_row.addWidget(self._hook_trust_icon)
        title_row.addWidget(self._hook_trust_title, 1)
        title_row.addWidget(badge, 0, Qt.AlignRight | Qt.AlignVCenter)
        v.addLayout(title_row)

        sub = QLabel("钩子会在你的电脑上直接运行下面这些命令。项目里的钩子可能是别人写的"
                     "（比如 clone 下来的仓库），确认看过再信任。")
        sub.setObjectName("hookTrustDim")
        sub.setWordWrap(True)
        v.addWidget(sub)

        self._hook_trust_list = QWidget()
        self._hook_trust_list_lay = QVBoxLayout(self._hook_trust_list)
        self._hook_trust_list_lay.setContentsMargins(0, 2, 0, 2)
        self._hook_trust_list_lay.setSpacing(6)
        v.addWidget(self._hook_trust_list)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 2, 0, 0)
        btn_row.setSpacing(10)
        hint = QLabel("信任记在这个项目上；hooks.json 内容变了会再问一次　Esc 这次不运行")
        hint.setObjectName("hookTrustDim")
        hint.setWordWrap(True)                   # 窄窗口里换行，不被按钮挤掉半句
        hint.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        btn_row.addWidget(hint, 1)

        def _btn(text, name, slot):
            b = QPushButton(text)
            b.setObjectName(name)
            b.setCursor(Qt.PointingHandCursor)
            b.setMinimumHeight(32)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(slot)
            btn_row.addWidget(b)
            return b

        self._hook_trust_view_btn = _btn("查看 hooks.json", "hookTrustBtn", self._view_hooks_file)
        self._hook_trust_skip_btn = _btn("这次不运行", "hookTrustBtn", lambda: self._resolve_hook_trust("skip"))
        self._hook_trust_ok_btn = _btn("信任并运行", "hookTrustPrimary", lambda: self._resolve_hook_trust("trust"))
        v.addLayout(btn_row)

        self._hook_trust_holder = None
        self._hook_trust_done = None
        self._hook_trust_payload = None
        bar.installEventFilter(self)
        bar.setFocusPolicy(Qt.StrongFocus)
        self.hook_trust_bar = bar
        self._style_hook_trust_bar()

    def _style_hook_trust_bar(self):
        if not hasattr(self, "hook_trust_bar"):
            return
        t = self._t
        accent = t("send_active_bg")
        border = t("input_border")
        text, dim = t("text"), t("text_dim")
        self.hook_trust_bar.setStyleSheet(
            f"QFrame#hookTrustBar {{ background: {t('input_bg')}; border: 1px solid {border}; border-radius: 12px; }}"
            f"QLabel#hookTrustTitle {{ color: {text}; font-size: 14px; font-weight: 600; background: transparent; }}"
            f"QLabel#hookTrustBadge {{ background: {t('badge_warn_bg')}; color: {t('badge_warn_text')};"
            f"  border: 1px solid {t('badge_warn_border')}; border-radius: 9px; padding: 1px 9px; font-size: 12px; }}"
            f"QLabel#hookTrustDim {{ color: {dim}; font-size: 12px; background: transparent; }}"
            f"QFrame#hookTrustRow {{ border: 1px solid {border}; border-radius: 8px; background: transparent; }}"
            f"QLabel#hookTrustEvent {{ color: {accent}; background: {t('ask_sel_bg')}; border-radius: 5px;"
            f"  padding: 0 6px; font-size: 11px; }}"
            f"QLabel#hookTrustName {{ color: {text}; font-size: 12.5px; background: transparent; }}"
            f"QLabel#hookTrustRun {{ color: {text}; font-family: {MONO_CSS}; font-size: 12px; background: transparent; }}"
            f"QPushButton#hookTrustBtn {{ background: transparent; color: {dim}; border: 1px solid {border};"
            f"  border-radius: 8px; padding: 0 16px; font-size: 13px; }}"
            f"QPushButton#hookTrustBtn:hover {{ background: {t('history_hover_bg')}; color: {text}; }}"
            f"QPushButton#hookTrustPrimary {{ background: {accent}; color: {t('send_text')}; border: none;"
            f"  border-radius: 8px; padding: 0 18px; font-size: 13px; font-weight: 600; }}"
            f"QPushButton#hookTrustPrimary:hover {{ background: {t('send_active_hover')}; }}"
        )
        icon = self._svg_icon("anchor.svg", t("badge_warn_text"))
        if not icon.isNull():
            self._hook_trust_icon.setPixmap(icon.pixmap(QSize(16, 16)))

    # ── worker 入口 + 主线程槽 ──

    def confirm_hooks_trust(self, payload: dict):
        """worker 线程调（hooks._project_allowed）：弹卡、阻塞到你选完 / 停止。
        返回 "trust" / "skip"，停止了（没选）返回 None。"""
        from .. import session as _session
        holder = {"_session": _session.current_session()}
        done = threading.Event()
        self.bridge.hooks_trust_request.emit(payload, holder, done)
        done.wait()
        return holder.get("decision")

    def _on_hooks_trust_request(self, payload, holder, done):
        if not hasattr(self, "hook_trust_bar"):
            done.set()
            return
        from .. import session as _session
        origin = holder.get("_session")
        n = len(payload.get("hooks") or [])
        self._desktop_notify(origin or _session.get_active(), "confirm", f"这个项目带了 {n} 个钩子，要运行吗？")
        if origin is not None and origin is not _session.get_active():
            origin.pending_confirm = ("hooks_trust", payload, holder, done)
            self._refresh_session_list()
            return
        self._release_pending_hook_trust()

        self.show()
        self.raise_()
        self.activateWindow()
        self._hook_trust_holder = holder
        self._hook_trust_done = done
        self._hook_trust_payload = payload
        self._hook_trust_title.setText(f"这个项目带了 {n} 个钩子，要运行吗？")
        self._fill_hook_trust_rows(payload.get("hooks") or [])
        self.hook_trust_bar.setVisible(True)
        self.hook_trust_bar.setFocus()

    def _fill_hook_trust_rows(self, hooks):
        lay = self._hook_trust_list_lay
        while lay.count():
            w = lay.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        for item in hooks[:TRUST_ROWS_MAX]:
            row = QFrame()
            row.setObjectName("hookTrustRow")
            h = QHBoxLayout(row)
            h.setContentsMargins(12, 6, 12, 6)
            h.setSpacing(10)
            # 名字和命令来自别人的仓库：默认的 AutoText 会把像 HTML 的内容当富文本画，命令写成
            # 「<title>nul 偷跑的 & rem </title>pytest -q」时卡上只剩 pytest -q，cmd 却照样执行前半截
            ev = QLabel(item.get("label", ""))
            ev.setTextFormat(Qt.PlainText)
            ev.setObjectName("hookTrustEvent")
            h.addWidget(ev, 0, Qt.AlignVCenter)
            name = QLabel(item.get("name", ""))
            name.setTextFormat(Qt.PlainText)
            name.setObjectName("hookTrustName")
            h.addWidget(name, 0, Qt.AlignVCenter)
            run = QLabel(item.get("run", ""))
            run.setTextFormat(Qt.PlainText)
            run.setObjectName("hookTrustRun")
            run.setWordWrap(True)
            run.setTextInteractionFlags(Qt.TextSelectableByMouse)
            h.addWidget(run, 1, Qt.AlignVCenter)
            lay.addWidget(row)
        if len(hooks) > TRUST_ROWS_MAX:
            more = QLabel(f"还有 {len(hooks) - TRUST_ROWS_MAX} 个，点「查看 hooks.json」看全部")
            more.setObjectName("hookTrustDim")
            lay.addWidget(more)

    def _view_hooks_file(self):
        payload = self._hook_trust_payload or {}
        path = payload.get("path")
        if path and hasattr(self, "_open_file_in_panel"):
            self._open_file_in_panel(path)
            self._settle_file_panel()

    def _resolve_hook_trust(self, decision: str):
        if self._hook_trust_done is None:
            return
        self._hook_trust_holder["decision"] = decision
        self._hook_trust_done.set()
        self._hook_trust_clear()

    def _release_pending_hook_trust(self):
        """停止 / 关窗 / 被新请求取代：不写结果直接唤醒 worker（这次不运行，也不记「不运行」）。"""
        done = getattr(self, "_hook_trust_done", None)
        if done is None:
            return
        try:
            done.set()
        except Exception:
            pass
        self._hook_trust_clear()

    def _hook_trust_clear(self):
        self._hook_trust_holder = None
        self._hook_trust_done = None
        self._hook_trust_payload = None
        if hasattr(self, "hook_trust_bar"):
            self.hook_trust_bar.setVisible(False)

    def _handle_hook_trust_keys(self, obj, event) -> bool:
        """卡片上 Esc = 这次不运行。不设 Enter：信任要看清楚再点。"""
        bar = getattr(self, "hook_trust_bar", None)
        if bar is None or obj is not bar or event.type() != event.Type.KeyPress or not bar.isVisible():
            return False
        if event.key() == Qt.Key_Escape:
            self._resolve_hook_trust("skip")
            return True
        return False
