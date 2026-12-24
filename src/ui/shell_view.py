"""界面画在外壳（Electron）里时，网页那一头在 Python 这边的样子。窗口本身在 shell/app.py，这里不碰 Qt。

和 `--web-chat` 的差别只有「网页在哪、怎么连」：消息定义（web_protocol）、规则（control/）都是同一份。

- `ShellMessageView`：页面不在 Qt 里，操作和点击走管道（shell_pipe）。每加载一次页面换一个编号，点击带着它回来，
  旧页面、上一个后台的迟到点击一律不收。
- `ShellCards`：**没有备用的 Qt 卡**（画了也没人看得见）。页面崩了、画不出来，等着的卡一律按没同意处理。
- 弹窗和菜单画在网页里（web_popups），选文件用外壳开的系统对话框（shell_files），底下那行项目和用量也画在网页里。
- 窗口露没露着、在不在最前由外壳报来（control/presence.py）：藏着时卡和弹窗一直等，网页发来的动作不算。
"""
import json
import secrets

from ..box import Widget
from ..browser.bridge import get_bridge
from ..control.presence import Presence
from ..paths import logger
from . import shell_clipboard
from .theme import color as theme_color
from .web_cards import WebCards
from .web_message_view import WebMessageView


class ShellCards(WebCards):
    """页面画不了的时候没有别的地方能点：都放掉（命令 / 改文件算拒绝），之后来的也当场放掉，直到页面回来。

    窗口只是藏着不算「画不了」：页面被放慢，多久才画好没准，卡原样等着，露出来以后才开始算那 8 秒。"""

    gone = ""                    # 为什么画不了
    hidden = False               # 窗口收在托盘里、最小化了

    def show(self, card):
        if self.gone:
            raise RuntimeError(f"页面没了，没人能点：{self.gone}")      # CardDesk.request 接住，按没同意放掉
        super().show(card)
        self._tell_settings()

    def hide(self, card):
        super().hide(card)
        self._tell_settings()

    def _tell_settings(self):
        """设置盖在上面时看不见卡：在它底栏说一声。"""
        popups = self._composer._view.popups
        if popups is not None:
            popups.settings.card_waits(bool(self._cards))

    def give_up(self, why):
        logger.error(f"确认卡没人能点，按没同意处理：{why}")
        self.gone = why
        self._wait.stop()
        self._desk.release_all()

    def page_ready(self):
        self.gone = ""

    def _expect(self, ids):
        super()._expect(ids)
        if self.hidden:
            self._wait.stop()

    def _take_keyboard(self):
        return not self.hidden and not get_bridge().focused and super()._take_keyboard()        # 键盘在侧栏的网页里：不抢

    def window(self, shown):
        self.hidden = not shown
        if shown and self._undrawn:
            self._wait.start()
        else:
            self._wait.stop()


class _Stand(Widget):
    """网页在外壳里，铺满整个窗口：多大、点在哪，照旧问它。"""

    blank_at = None


class ShellMessageView(WebMessageView):
    cards_class = ShellCards

    def __init__(self, parent=None, host=None, wire=None):
        self._wire = wire                # tell(**话) 说给外壳听；first_page：外壳已经在加载的那一页的编号
        self.presence = Presence()
        self._page_id = ""
        super().__init__(parent, host)
        self.page_lost.connect(lambda why: wire.tell(lost=why))

    def _open_page(self, parent):
        return _Stand(parent)

    def _place_page(self):
        """网页一直和窗口一样大。"""
        self.view.setGeometry(self._host.rect())

    def _settle_host(self):
        self._host.arrange()

    def _load(self):
        self._ready = False
        if self.popups is not None:
            self.popups.lost("换了一页")
        first, self._wire.first_page = self._wire.first_page, ""
        self._page_id = first or secrets.token_hex(8)
        if not first:
            self._wire.tell(load=self._page_id)

    def _put(self, raw):
        self._wire.send(f'{{"ops":{raw},"n":"{self._page_id}"}}')

    def _drop_page(self):
        pass

    def _paint_behind(self, color):
        self._wire.tell(paint=color.lower(), ink=theme_color("text"))

    # ── 外壳报来的 ──
    def from_page(self, page_id, raw):
        """网页发回来的一条。不是现在这一页发的不收：点的是已经没了的那张卡。"""
        if page_id != self._page_id or self._closed:
            logger.warning("外壳：旧页面发来的，没算数")
            return
        if self._counts(raw):
            self._on_post(raw)

    def _counts(self, raw) -> bool:
        """窗口藏着时、刚露出来的半秒里，会让灵犀去做什么的不算（control/presence.py）。"""
        try:
            said = json.loads(raw)
            event, action = said["t"], said.get("action", said.get("how"))
        except Exception:
            return True                          # 不成样子的交给 _on_post 去报
        ok = self.presence.lets_in(event, action)
        if not ok:
            logger.info(f"窗口{'刚露出来' if self.presence.shown else '藏着'}，没算数：{event}")
        return ok

    def edit_field(self, what):
        """文字框的右键菜单：由页面自己做，剪切、复制到的字报回来再写进剪贴板。粘贴的字由这里读。"""
        text = ""
        if what == "Paste":
            shell_clipboard.pull()
            text = shell_clipboard.board.text()
        self._send("fieldDo", what[0].lower() + what[1:], text)

    def can_paste(self):
        return shell_clipboard.has_something()

    def typing_elsewhere(self) -> bool:
        """键盘在侧栏的网页里：ShellCards 自己先问过了；窗口里别的地方都是这一页。"""
        return False

    def _page_came(self):
        pass

    def _page_painted(self, _width, _height):
        """网页跟着窗口变大变小由外壳管，露不出没画的边。"""

    def _scrolled(self, _at, _end):
        """「回到底部」由网页自己画。"""

    def _scrolled_to_end(self):
        pass

    def _press_escape(self):
        self._host.press_escape()

    def open_files(self, request):
        self._wire.tell(pick=request)

    def _got_paste(self):
        """先把系统剪贴板抄过来，其余照旧（WebComposer）。"""
        shell_clipboard.pull()
        self.composer._got_paste()

    def _got_image(self, key):
        source = self._images.get(key)
        if source is not None:
            self.popups.picture(source)

    def _on_thumb(self, number, src):
        if not self.popups.pictured(number, src):
            super()._on_thumb(number, src)

    def _got_ready(self):
        super()._got_ready()
        if self.popups is not None:
            self.popups.page_ready()
        if self.composer is not None:
            self.composer.focus()            # 打开就能打字；新页面的焦点默认谁也不在

    def page_gone(self, page_id, why):
        """外壳里的渲染进程没了：等着的卡先按没同意放掉，再照原来的办法重新加载、重画。"""
        if page_id != self._page_id or self._closed:
            return
        if self.composer is not None:
            self.composer.cards.give_up(why)
        if self.popups is not None:
            self.popups.lost(why)
        self._on_crash(why, 0)
