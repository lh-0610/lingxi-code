"""输入框底栏的模型按钮（模型 + 思考强度一个菜单）和权限模式按钮。

从 chat_window.py 的 ChatUI 拆出（2026-12-14），作为 mixin 混进 ChatUI；
方法里的 self 就是主窗口，跨 mixin 照常 self.xxx() 调用。

菜单里有什么由 `_menu_content` 给出，Qt 菜单（`_open_menu`）和网页版的菜单（web_composer）画的是同一份。
"""
from dataclasses import dataclass, field

from .. import agent
from ..loop import PLAIN
from .prefs import _load_ui_prefs, _save_ui_prefs

if not PLAIN:                # 画按钮和 Qt 菜单要的；外壳里的窗口（shell/app.py）用同一个类，菜单画在网页里
    from PySide6.QtCore import QPoint, Qt, QTimer
    from PySide6.QtWidgets import QLabel


@dataclass
class MenuRow:
    """菜单里的一项。sub 非空：点了打开另一个菜单，不执行 run。"""
    title: str
    desc: str
    run: object = None
    checked: bool = False
    number: int = 0              # 数字键直接选它；0 = 没有
    sub: str = ""
    icon: str = ""


@dataclass
class MenuContent:
    title: str = ""
    note: str = ""               # 一项能用的都没有时，标题下面说一句为什么
    rows: list = field(default_factory=list)     # MenuRow；None 是一条分隔线


class ModelMenuMixin:
    # ── 模型（输入框底栏的模型按钮：模型 + 思考强度合在一个菜单里）──

    # 按钮文字的宽度上限（像素）：再长就省略，别把模式键和发送键挤出底栏
    _MODEL_BTN_MAX_TEXT = 320

    def _refresh_model_btn(self):
        """按钮上写「模型名 · 思考强度」（不支持思考的模型只写模型名）。

        档位取【该模型实际能表达的动作】而不是会话里存的原始值：只能开关的本地模型
        存的是 low/high 之类的通用档位，界面上应当显示「开」。
        """
        from .. import models as _models
        from .. import reasoning as _reasoning
        from .. import session as _session
        sess = _session.get_active()
        count = len(_models.MODEL_LIST)
        idx = int(getattr(sess, "current_model_index", 0) or 0)
        if idx < 0 or idx >= count:
            idx = 0
        name = _models.MODEL_LIST[idx][0]
        supported = _models.supported_efforts_for(idx)
        action = _reasoning.effective(sess.reasoning_effort, supported) if supported else None
        text = f"{name} · {_reasoning.LABELS.get(action, '')}" if action else name
        tip = f"模型：{name}（点击切换）"
        if supported:
            tip += f"\n思考强度：{_reasoning.LABELS.get(action, '')}"
        if self.web_composer is not None:
            self.web_composer.set_model(text, tip)
            return
        # 模型名可能很长：底栏的宽度要让给模式键和发送键，超出的用省略号
        metrics = self.model_btn.fontMetrics()
        text = metrics.elidedText(text, Qt.ElideRight, self._MODEL_BTN_MAX_TEXT)
        self.model_btn.setText(text)
        self.model_btn.setToolTip(tip)
        self.model_btn.setAccessibleName(f"模型：{name}")
        self.model_btn.setStyleSheet(
            f"QPushButton#modelBtn {{ background: transparent; border: none; border-radius: 6px;"
            f" padding: 0 10px; font-size: 13px; color: {self._t('mv_text_sec')}; }}"
            f"QPushButton#modelBtn:hover {{ background: {self._t('mv_header_bg')};"
            f" color: {self._t('mv_text')}; }}")

    _EFFORT_DESCS = {
        "off": "不输出推理过程",
        "on": "开启思考（这个模型只能开关）",
        "low": "少量推理，更快",
        "high": "默认档位",
        "max": "尽量多推理，更慢",
    }
    _MENU_NAMES = {"model": "modelMenu", "effort": "effortMenu", "more": "moreModelsMenu", "mode": "modeMenu"}

    # ── 菜单里有什么 ──

    def _menu_content(self, which) -> MenuContent:
        return {"model": self._model_menu, "effort": self._effort_menu, "more": self._more_models_menu,
                "mode": self._mode_menu, "plus": self._plus_menu}[which]()

    def _model_menu(self) -> MenuContent:
        """上面是现在能用的模型（当前打勾、带数字键），中间是「思考强度 ›」，最下面是「更多模型 ›」（还没配 Key 的）。"""
        from .. import models as _models
        from .. import session as _session
        sess = _session.get_active()
        count = len(_models.MODEL_LIST)
        try:
            current = int(getattr(sess, "current_model_index", 0) or 0)
        except (TypeError, ValueError):
            current = 0
        if current < 0 or current >= count:
            current = 0
        ready, needs_config = _models.partition_models()
        menu = MenuContent("模型", "" if ready else "还没有配置好的模型，去设置里填 API Key")
        for pos, idx in enumerate(ready, 1):
            name, mtype, _model_id, _think = _models.MODEL_LIST[idx]
            menu.rows.append(MenuRow(name, _models.model_type_label(mtype), lambda i=idx: self._choose_model(i),
                                     checked=idx == current, number=pos if pos <= 9 else 0))
        if ready or needs_config:
            menu.rows.append(None)
        # 模型不支持思考时干脆没有这一项（不是灰掉——灰掉会让人以为是配置问题）
        if _models.supported_efforts_for(current):
            menu.rows.append(MenuRow("思考强度", self._effort_summary(current), sub="effort"))
        if needs_config:
            menu.rows.append(MenuRow("更多模型", f"{len(needs_config)} 个还没配置好", sub="more"))
        return menu

    def _effort_summary(self, model_index) -> str:
        """「思考强度」那一行的说明：模型不支持思考时说清原因，不显示假档位。"""
        from .. import models as _models
        from .. import reasoning as _reasoning
        from .. import session as _session
        supported = _models.supported_efforts_for(model_index)
        if not supported:
            return "这个模型不支持思考"
        action = _reasoning.effective(_session.get_active().reasoning_effort, supported)
        return f"当前：{_reasoning.LABELS.get(action, '')}"

    def _effort_menu(self) -> MenuContent:
        """档位按 models.supported_efforts_for(当前模型下标) 显示；模型不支持思考时一项都没有。"""
        from .. import models as _models
        from .. import reasoning as _reasoning
        from .. import session as _session
        sess = _session.get_active()
        supported = _models.supported_efforts_for(int(getattr(sess, "current_model_index", 0) or 0))
        current = (_reasoning.effective(sess.reasoning_effort, supported) if supported else None) or "off"
        return MenuContent("思考强度", rows=[
            MenuRow(_reasoning.LABELS.get(e, e), self._EFFORT_DESCS.get(e, ""), lambda e=e: self._choose_effort(e),
                    checked=e == current, number=pos if pos <= 9 else 0)
            for pos, e in enumerate(supported or (), 1)])

    def _more_models_menu(self) -> MenuContent:
        """还没配 Key 的模型，选了提示去设置里补上。"""
        from .. import models as _models
        _ready, needs_config = _models.partition_models()
        menu = MenuContent("更多模型")
        for idx in needs_config:
            issues = _models.get_model_config_issues(idx)
            menu.rows.append(MenuRow(_models.MODEL_LIST[idx][0],
                                     issues[0].rstrip("。") if issues else "还需要在设置里补上配置",
                                     lambda i=idx: self._explain_model_config(i)))
        return menu

    def _mode_menu(self) -> MenuContent:
        """五种模式，当前的打勾，按数字直接选。"""
        from .. import permission_modes as _pm
        from .. import session as _session
        current = _pm.current(_session.get_active())
        return MenuContent("模式", rows=[
            MenuRow(name, desc, lambda m=mode: self._choose_mode(m), checked=mode == current, number=i)
            for i, (mode, name, desc) in enumerate(_pm.MODES, 1)])

    # ── Qt 菜单 ──

    def _show_model_menu(self):
        self._open_menu("model", self.model_btn)

    def _open_effort_menu(self, anchor=None):
        self._open_menu("effort", anchor or self.model_btn)

    def _open_more_models_menu(self, anchor=None):
        self._open_menu("more", anchor or self.model_btn)

    def _show_mode_menu(self):
        self._open_menu("mode", self.mode_btn)

    def _open_menu(self, which, anchor):
        """在 anchor 按钮正上方弹出菜单（输入框在窗口底部）：右边和按钮对齐，底边留 6px 间隙。"""
        from PySide6.QtWidgets import QWidgetAction
        from .widgets import DescribedMenuItem, NumberedMenu
        content = self._menu_content(which)
        if which == "effort" and not content.rows:
            return
        menu = NumberedMenu(self)
        menu.setObjectName(self._MENU_NAMES[which])

        def add_label(text, padding):
            act = QWidgetAction(menu)
            label = QLabel(text)
            label.setStyleSheet(f"color: {self._t('mv_text_sec')}; font-size: 12px;"
                                f" padding: {padding}; background: transparent;")
            act.setDefaultWidget(label)
            act.setEnabled(False)
            menu.addAction(act)
        add_label(content.title, "6px 10px 2px 10px")
        if content.note:
            add_label(content.note, "6px 10px 8px 10px")
        for row in content.rows:
            if row is None:
                menu.addSeparator()
                continue
            slot = row.run
            if row.sub:
                # 子菜单延到下一个事件循环再弹：这一下点击还在主菜单的 exec() 里，
                # 直接嵌套 exec 会叠出第二层事件循环，主菜单收起时才不好收场
                def slot(sub=row.sub):
                    QTimer.singleShot(0, self, lambda: self._open_menu(sub, anchor))
            act = DescribedMenuItem.add_to(
                menu, None, row.title, row.desc, slot,
                text=self._t("mv_text"), sub=self._t("mv_text_sec"), hover=self._t("mv_header_bg"),
                trailing="›" if row.sub else str(row.number or ""), checked=row.checked,
                accent=self._t("mv_indigo"))
            if row.number:
                menu.numbered.append(act)
        menu.setStyleSheet(
            f"QMenu#{menu.objectName()} {{ background: {self._t('mv_card_bg')};"
            f" border: 1px solid {self._t('mv_chip_border')}; border-radius: 10px; padding: 4px; }}")
        size = menu.sizeHint()
        point = anchor.mapToGlobal(QPoint(anchor.width(), 0))
        menu.exec(point - QPoint(size.width(), size.height() + 6))
        menu.deleteLater()

    # ── 选了之后 ──

    def _choose_model(self, index):
        """菜单里选了一个能用的模型：走原下拉框同一条路（停止 / 切换 / 标记 / 提示）。"""
        self._on_model_changed(index)

    def _choose_effort(self, effort):
        """选思考档位：只改当前会话的档位并重建 llm，不动模型。"""
        agent.set_reasoning_effort(effort)
        self._refresh_model_btn()

    def _explain_model_config(self, index):
        """选了还没配好的模型：不切换，只说清缺什么、去哪里补。"""
        from .. import models as _models
        issues = _models.get_model_config_issues(index)
        name = _models.MODEL_LIST[index][0]
        text = issues[0] if issues else f"{name} 还需要在设置里补上配置。"
        self._show_toast(f"{text.rstrip('。')}。在 设置 → 模型 里填好后就能选它。", 6000)

    # ── 权限模式（输入框底栏的"模式"按钮；规则见 permission_modes.py）──

    def _refresh_mode_btn(self):
        """按钮上写当前会话的模式；跳过权限确认用警示色，一眼看得出"现在什么都不问"。"""
        from .. import permission_modes as _pm
        from .. import session as _session
        sess = _session.get_active()
        mode = _pm.current(sess)
        tip = f"模式：{_pm.name(mode)}（点击切换）"
        if self.web_composer is not None:
            # 知识库工作区只读检索，没有权限模式（Qt 版由 _sync_header_from_session 藏掉按钮）
            is_rag = getattr(sess, "session_kind", "code") == "rag"
            self.web_composer.set_mode("" if is_rag else _pm.name(mode), tip, warn=mode == "bypass")
            return
        self.mode_btn.setText(_pm.name(mode))
        self.mode_btn.setToolTip(tip)
        self.mode_btn.setAccessibleName(f"模式：{_pm.name(mode)}")
        color = self._t("mv_orange") if mode == "bypass" else self._t("mv_text_sec")
        self.mode_btn.setStyleSheet(
            f"QPushButton#modeBtn {{ background: transparent; border: none; border-radius: 6px;"
            f" padding: 0 10px; font-size: 13px; color: {color}; }}"
            f"QPushButton#modeBtn:hover {{ background: {self._t('mv_header_bg')}; color: {self._t('mv_text')}; }}")

    def _choose_mode(self, mode):
        from .. import permission_modes as _pm
        from .. import session as _session
        sess = _session.get_active()
        if mode == "bypass" and _pm.current(sess) != "bypass" and not self._confirm_bypass_mode():
            return
        _pm.apply(sess, mode)
        if mode in _pm.EXEC_MODES and mode != "bypass":
            # 记成新会话的默认放行规则；跳过权限确认不记（新会话退回上一次的非跳过模式），
            # 计划也不记（它是 agent_mode，新会话照旧沿用上一个会话的）
            prefs = _load_ui_prefs()
            prefs["permission_mode"] = mode
            _save_ui_prefs(prefs)
        self._refresh_mode_btn()
        self._show_toast(f"已切到「{_pm.name(mode)}」：{_pm.describe(mode)}", 3000)

    def _confirm_bypass_mode(self) -> bool:
        # 危险样式：默认聚焦「取消」、Enter 等于取消，只有点「仍要切换」才切
        from .. import session as _session
        from . import dialogs
        project = _session.current_project()
        return dialogs.confirm_danger(
            self, "跳过权限确认？",
            "切换后，这个会话里 AI 改文件、执行任何命令都不再问你，包括删除文件、"
            "Git 提交和推送、调用 MCP 工具。",
            "仍要切换", tone="warning", glyph="warning",
            detail=f"当前会话 · {project}" if project else "当前会话 · 无项目（全局）",
            detail_label="作用范围", copyable=False,
            footnote="只建议在你信得过、能随时撤回的项目里用。这个模式不会被记住："
                     "重开程序或新建会话会回到原来的模式。")
