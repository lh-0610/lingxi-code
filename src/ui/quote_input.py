"""输入框里的引用卡（设计稿「消息区：引用」②）。

引用不再往输入框里塞「> 」文字：每段一张卡，在输入框上方，× 去掉，
最多 ``MAX_QUOTES`` 张。每段可以带一句只针对它的回复（在选区旁的小框里写的）。
发送时 ``_compose_input`` 把卡片和打的字拼成 Markdown 引用——发给模型、进历史、进运行中队列的都是这一份文字。
"""
from __future__ import annotations

import re

from ..control.message_text import MAX_QUOTES, Quote, clean_quote, with_quotes


class QuoteInputMixin:

    # ── 右键 / 选中浮条：引用到输入框 ──
    def context_menu_quote(self, text, reply=""):
        """「引用到输入框」：加一张引用卡，光标留在输入框里接着打字。同一段再加一次：带了新的回复就换上，不然什么都不变。"""
        new = Quote(clean_quote(text), re.sub(r"(?<!\s)\s*[\r\n]\s*", " ", reply).strip())
        if not new.text:
            return
        at = next((i for i, q in enumerate(self._pending_quotes) if q.text == new.text), None)
        if at is not None and not new.reply:
            self.entry.setFocus()
            return
        if at is not None:
            self._pending_quotes[at] = new
        elif len(self._pending_quotes) >= MAX_QUOTES:
            self._show_toast(f"最多引用 {MAX_QUOTES} 段，先去掉几段", 2500)
            return
        else:
            self._pending_quotes.append(new)
        self._refresh_quote_cards()
        self._check_input_state()
        self.entry.setFocus()

    def _refresh_quote_cards(self):
        self.web_composer.set_quotes(self._pending_quotes, full=len(self._pending_quotes) >= MAX_QUOTES)

    def _remove_quote(self, text):
        self._pending_quotes = [q for q in self._pending_quotes if q.text != text]
        self._refresh_quote_cards()
        self._check_input_state()
        self.entry.setFocus()

    def _compose_input(self) -> str:
        """引用卡 + 输入框里的字 → 要发送的文字（没有引用就是输入框里的字）。"""
        return with_quotes(self._pending_quotes, self.entry.toPlainText().strip())

    def _clear_quotes(self):
        if self._pending_quotes:
            self._pending_quotes = []
            self._refresh_quote_cards()
