"""画在网页里的弹窗和菜单：开着哪几个、谁在最上面、点的那一下算不算数。不碰 Qt，也不管怎么等（ui/web_popups.py）。

- **没回答就是取消**：结果一开始就是「取消」那一项，真点了才换掉。页面崩了、换过页、断线、要退出都叫 `release_all` / `shut`，
  开着的全部按取消结束，等着的地方马上返回。
- **编号只用一次**，每开一个换一个。对不上的、已经关掉的、不是最上面那层的点击都不算。
- **网页只报按了哪个按钮的编号**，它代表什么查自己存的这份；没给过的、灰着的不收，不降级成别的。
- **危险操作**回车等于取消，不管焦点在哪个按钮上；只有真按了那个按钮才算。刚露出来不到半秒的点击，除了取消都不算
  （网页自己先挡一道，见 web/src/popup）。
- 选文件用的是系统的对话框，不是网页画的：它的结果按编号收，不看是不是最上面。
"""
import secrets
import time

SETTLE_S = 0.45              # 网页从画出来算起等 0.5 秒，比这里晚开始：正常的点击到这儿早就过了
YES = "primary"              # 主按钮的样子（同 ui/dialogs.py）：没说默认是哪个时就是它


DEFAULT_GLYPH = {"info": "info", "success": "check", "warning": "warning", "error": "error"}      # 没说用哪个图标时，按类型


def default_key(actions, default, escape, danger):
    """默认按钮（一打开焦点在哪、回车算哪个）。危险的永远是取消；其余按给的，没给就是主按钮。actions 是 [(键, 样子)]。"""
    keys = [k for k, _role in actions]
    if danger and escape in keys:
        return escape
    if default in keys:
        return default
    return next((k for k, role in actions if role == YES), escape if escape in keys else keys[-1] if keys else None)


def split_bullet(item: str) -> tuple[str, str]:
    """列表里的一条拆成「说明：」和路径（路径用等宽字垫底色）；不是路径就整条算说明。"""
    import re
    head, sep, tail = item.partition("：")
    if sep and re.match(r"([A-Za-z]:[\\/]|[\\/]{2}|~?/)\S", tail.strip()):
        return head + sep, tail.strip()
    return item, ""


def dialog_view(*, title, actions, text="", informative="", bullets=(), detail="", detail_label="", footnote="", banner="", tone="info",
                glyph=None, default=None, escape=None, danger=False, stacked=False, rich_text=False, input_label=None, input_text="",
                input_placeholder="", multiline=False, show_icon=True, copyable=True, input_rows=4, check="") -> "Popup":
    """一个弹窗。参数同 ui/dialogs.ThemedDialog；actions 里每个有 key / label / role。所有的字都当纯文字画，rich_text 不认。"""
    named = {f"b{i}": a for i, a in enumerate(actions)}
    of = {a.key: name for name, a in named.items()}
    focus = of.get(default_key([(a.key, a.role) for a in actions], default, escape, danger), "")
    view = {
        "title": title, "text": text, "info": informative, "bullets": [split_bullet(b) for b in bullets or ()],
        "detail": detail, "detailLabel": detail_label or "详情", "copyable": copyable, "footnote": footnote, "banner": banner,
        "tone": tone, "glyph": (glyph or DEFAULT_GLYPH[tone]) if show_icon else "", "danger": danger, "stacked": stacked, "focus": focus,
        "buttons": [{"key": name, "text": a.label, "look": a.role} for name, a in named.items()],
    }
    if check:
        view["check"] = check
    if input_label is not None:
        view["field"] = {"label": input_label, "text": input_text, "placeholder": input_placeholder, "multiline": multiline, "rows": max(2, int(input_rows))}
    return Popup("dialog", view, {name: a.key for name, a in named.items()}, no=escape, enter=focus, danger=danger, text=input_text)


class Popup:
    """开着的一个。view 是发给网页的（可以是空的：系统的选文件对话框）；keys：给过的按钮，编号 → 它代表什么。"""

    def __init__(self, kind, view, keys, *, no=None, enter=None, danger=False, text="", typed=None, submit=None):
        self.id = secrets.token_hex(8)
        self.kind, self.keys = kind, dict(keys)              # kind：dialog / sheet / menu / files / settings / form
        self.view = {**view, "id": self.id, "kind": kind}
        self.no, self.result = no, no                        # 没回答时的结果
        self.enter = enter                                   # 回车按哪个（编号）
        self.danger = danger
        self.text = text                                     # 填的字，随打随报
        self.typed = typed                                   # typed(字) → 框底下改成什么：{"note", "bad", "ok"}
        self.submit = submit                                 # submit(字，表单是 {项: 值}) → 不让交的原因，空就是交了。没给就是点了就交
        self.checked = False                                 # 底下那个勾选框勾了没有
        self.done = False
        self.dropped = False                                 # 不是用户选的取消，是没人能点了（页面没了、画不出来、要退出）
        self.since = 0.0                                     # 什么时候露到最上面的
        self.wake = lambda: None                             # 有结果了叫一声


class PopupDesk:
    """show(popup) 画出来；hide(popup) 收起；note(popup, …) 改框底下那行字。都由界面那边给。"""

    def __init__(self, show, hide, note):
        self._show, self._hide, self._note = show, hide, note
        self.open = []                                       # 从下往上
        self.away = False                                    # 页面没了，没人能点：之后来的当场算取消，直到它回来
        self.closed = False                                  # 要退出了：同上，不再开

    @property
    def top(self):
        return self.open[-1] if self.open else None

    def find(self, id):
        return next((p for p in self.open if p.id == id), None)

    def add(self, popup) -> bool:
        """弹出来。底下开着的菜单收起（算没选）。没人能点就不弹，返回 False：结果已经是取消。"""
        if self.away or self.closed:
            popup.done = popup.dropped = True
            return False
        while self.top is not None and self.top.kind == "menu":
            self._end(self.top)
        self.open.append(popup)
        popup.since = time.monotonic()
        self._show(popup)
        return True

    # ── 网页报上来的 ──

    def press(self, id, key, text=None):
        """按了一个按钮、选了菜单里的一项。"""
        p = self._mine(id)
        if p is None or key not in p.keys:
            return
        value = p.keys[key]
        if value != p.no:
            if p.kind != "menu" and time.monotonic() - p.since < SETTLE_S:
                return                                       # 刚露出来：多半不是冲着它点的
            if text is not None:
                p.text = text
            if p.submit is not None:
                why = p.submit(p.text)
                if why:
                    self._note(p, why, True, True)
                    return
        self._end(p, value)

    def press_enter(self, id, on, text=None):
        """按了回车，on 是焦点所在的按钮（空：不在按钮上）。"""
        p = self._mine(id)
        if p is not None:
            self.press(id, p.enter if p.danger or on not in p.keys else on, text)

    def dismiss(self, id):
        """Esc、×、点在菜单外面。"""
        p = self._mine(id)
        if p is not None:
            self._end(p)

    def write(self, id, text):
        p = self._mine(id)
        if p is not None:
            p.text = text
            if p.typed is not None:
                self._note(p, *p.typed(text))

    def counts(self, id) -> bool:
        """在 id 这个弹窗自己的内容上点的一下算不算数：它在最上面，露出来也够半秒了。"""
        p = self._mine(id)
        return p is not None and time.monotonic() - p.since >= SETTLE_S

    def tick(self, id, on):
        p = self._mine(id)
        if p is not None and p.view.get("check"):
            p.checked = on is True

    def files(self, id, paths):
        """系统的选文件对话框关了。"""
        p = self.find(id)
        if p is not None and p.kind == "files":
            self._end(p, paths or p.no)

    def _mine(self, id):
        p = self.top
        return p if p is not None and p.id == id and p.kind != "files" else None

    # ── 没人能回答了 ──

    def leave(self):
        self.away = True
        self.release_all()

    def back(self):
        self.away = False

    def again(self):
        """窗口藏过又露出来：按钮刚出现在鼠标底下，重新等半秒。"""
        if self.top is not None:
            self.top.since = time.monotonic()

    def release_all(self):
        while self.open:
            self.top.dropped = True
            self._end(self.top)

    def shut(self):
        self.closed = True
        self.release_all()

    def _end(self, popup, *value):
        self.open.remove(popup)
        popup.result = value[0] if value else popup.no
        popup.done = True
        if self.top is not None:
            self.top.since = time.monotonic()                # 重新露到最上面：按钮刚出现在鼠标底下
        self._hide(popup)
        popup.wake()
