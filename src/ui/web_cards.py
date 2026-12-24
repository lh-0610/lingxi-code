"""等用户点的卡画在网页里的那一半：确认命令 / 改文件、提问、方案、钩子信任，在输入框上方。

规则全在 control/cards.py，画什么在 control/card_view.py；这里把卡发给网页、把点击按编号转给确认台。
- 网页只报「哪张卡上点了哪一项」。编号对不上正显示着的卡、或那张卡没给这一项，整个当没点（`CardDesk.press`）。
- 用户填的随时记在 `card.form` 上：页面崩了重来、切走会话再回来，都照着它原样再画。
- **网页说画出来了才算数**（cardDrawn）。迟迟等不到，或者页面反复崩、不再重来，就改用 Qt 卡
  （`give_up`）：不能让用户既点不了确认、又点不了停止。页面重新就绪后换回来。
"""
import sys
from itertools import groupby

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton

from ..control.card_view import describe
from ..loop import Object, Timer
from ..paths import logger
from ..tools_ask import PLAN_EXEC_MODES
from .control_host import control_of
from .web_protocol import WaitCard

DRAW_WAIT_MS = 8000          # 等网页画出卡最多多久（切长会话、机器很忙时页面也要两三秒）


class WebCards(Object):
    """接在 WebComposer 上：`composer.cards`。window 是主窗口。"""

    def __init__(self, composer, window):
        super().__init__(composer)
        self._composer, self._w = composer, window
        self._cards = []                 # 交给网页画着的 Card，按弹出的先后
        self._undrawn = set()            # 其中还没听到「画出来了」的编号
        self.lost = False                # 网页画不了：卡都画成 Qt 的
        self._wait = Timer(self, singleShot=True, interval=DRAW_WAIT_MS)
        self._wait.timeout.connect(lambda: self.give_up("等了一阵没画出来"))

    @property
    def _desk(self):
        return control_of(self._w).cards

    # ── 窗口要画的 ──

    def show(self, card):
        self._cards.append(card)
        self._expect({card.id})
        self._push(self._take_keyboard())

    def has(self, card) -> bool:
        return card in self._cards

    def hide(self, card):
        self._cards.remove(card)
        self._undrawn.discard(card.id)
        if not self._undrawn:
            self._wait.stop()
        self._push()

    def restore(self):
        """页面重新加载：挂着的卡照原样再发一遍。不抢键盘：用户可能正接着刚才的话往下打。"""
        if self._cards:
            self._expect({c.id for c in self._cards})
            self._push()

    def page_ready(self):
        if self.lost:
            self._come_back()

    def _expect(self, ids):
        self._undrawn |= ids
        self._wait.start()

    def _push(self, keyboard=False):
        self._composer.send("waitCards", [self._view(c) for c in self._cards], keyboard)

    def _take_keyboard(self) -> bool:
        """新来的卡能不能要键盘：用户正在别处打字（搜索框、侧栏浏览器里的网页）就不抢。能要的话先把
        键盘交给网页，在网页里打着字的话由网页自己再判一次（Cards.tsx）。"""
        web_engine = sys.modules.get("PySide6.QtWebEngineWidgets")      # 没加载过就一个这样的控件也没有（外壳里不加载它）
        if not self._w.chat_area.isVisible() or self._w.web_panels.covers_chat():
            return False                     # 放大浏览器时对话区盖在底下，任务面板的浮层压着它：看不见的卡不能收键盘
        view, at = self._composer._view.view, self._w.focusWidget()
        inside = at
        while inside is not None and not (web_engine and isinstance(inside, web_engine.QWebEngineView)):
            inside = inside.parentWidget()
        if at is not None and inside is not view and (inside is not None or at.testAttribute(Qt.WA_InputMethodEnabled)):
            return False
        view.setFocus()
        return True

    def _view(self, card) -> dict:
        v = describe(card)
        view = {k: v[k] for k in WaitCard.__annotations__ if k in v}
        view.update(id=card.id, kind=card.kind, text=getattr(card.form, "feedback", ""))
        if card.kind == "plan":
            view.update(plan=self._w._md_to_html(v["markdown"]), modeDesc=v["mode_desc"])
        elif card.kind == "edit":
            # 样式相同的行并成一段，大差异不至于一行一个元素
            view["body"] = [(style, "".join(f"{line}\n" for _s, line in lines))
                            for style, lines in groupby(v["body"], key=lambda seg: seg[0])]
        return view

    # ── 网页画不了：退回 Qt 卡 ──

    def give_up(self, why):
        if self.lost:
            return
        logger.error(f"确认卡改用 Qt 画：{why}")
        self.lost = True
        self._wait.stop()
        cards, self._cards, self._undrawn = self._cards, [], set()
        self._push()
        self._w._use_spare_cards(True)
        for card in cards:
            self._w._show_card(card)

    def _come_back(self):
        """页面又行了：Qt 卡收起，挂着的换回网页画。"""
        logger.info("对话页面恢复了，确认卡换回网页画")
        self.lost = False
        self._w._use_spare_cards(False)
        for card in self._desk.open.values():
            self.show(card)

    # ── 网页报上来的 ──

    def _got_cardDrawn(self, id):
        self._undrawn.discard(id)
        if not self._undrawn:
            self._wait.stop()
        if self.lost and self._desk.find(id) is not None:
            self._come_back()            # 页面只是慢

    def _got_cardPress(self, id, action):
        self._desk.press(id, action)

    def _got_cardText(self, id, text):
        card = self._desk.find(id)
        if card is None or card.kind not in ("command", "edit", "plan"):
            return
        had, card.form.feedback = bool(card.form.feedback.strip()), text
        if card.kind == "plan" and had != bool(text.strip()):
            self._push()                 # 「按意见改方案」点不点得了、Enter 是哪一项跟着变

    def _got_planMode(self, id, mode):
        card = self._desk.find(id)
        if card is not None and card.kind == "plan" and mode in PLAN_EXEC_MODES:
            card.form.mode = mode
            self._push()

    def _ask(self, id, q):
        """这张提问卡还停在第 q 题上才返回：题已经换了，迟到的点击不能落到新的题上。"""
        card = self._desk.find(id)
        return card if card is not None and card.kind == "ask" and card.form.idx == q else None

    def _got_askPick(self, id, q, k):
        card = self._ask(id, q)
        if card is not None:
            card.form.pick(k)
            self._push()

    def _got_askOther(self, id, rev, text):
        card = self._desk.find(id)
        if card is not None and card.kind == "ask" and card.form.rev == rev:
            card.form.write_other(text)
            self._push()

    def _got_askGo(self, id, q, to):
        card = self._ask(id, q)
        if card is not None:
            card.form.go(to)
            self._push()

    def _got_askNext(self, id, q):
        if self._ask(id, q) is not None:
            self._desk.press(id, "next")
            if self._desk.find(id) is not None:
                self._push()


class PageLostBar(QFrame):
    """对话页面没了的时候顶上的一条：说清楚怎么回事，能重新加载、能停止。Qt 卡显示在它下面。"""

    def __init__(self, t, on_reload, on_stop):
        super().__init__()
        self.setObjectName("pageLostBar")
        self._t = t
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 8, 8, 8)
        row.setSpacing(8)
        self.text = QLabel("对话页面没有响应。要你确认的先在这里点，正在跑的可以停止。")
        self.text.setWordWrap(True)
        row.addWidget(self.text, 1)
        self.reload_btn, self.stop_btn = QPushButton("重新加载"), QPushButton("停止")
        for btn, run in ((self.reload_btn, on_reload), (self.stop_btn, on_stop)):
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setMinimumHeight(28)
            btn.clicked.connect(lambda _=False, run=run: run())
            row.addWidget(btn)
        self.apply_theme()

    def apply_theme(self):
        t = self._t
        self.setStyleSheet(
            f"QFrame#pageLostBar {{ background: {t('badge_warn_bg')}; border: 1px solid {t('badge_warn_border')};"
            f"  border-radius: 10px; }}"
            f"QLabel {{ color: {t('badge_warn_text')}; font-size: 12.5px; background: transparent; }}"
            f"QPushButton {{ background: {t('input_bg')}; color: {t('text')}; border: 1px solid {t('input_border')};"
            f"  border-radius: 7px; padding: 0 12px; font-size: 12.5px; }}"
            f"QPushButton:hover {{ background: {t('history_hover_bg')}; }}")
