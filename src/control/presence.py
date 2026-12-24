"""界面画在外壳里时，那个窗口此刻怎样：露没露着、在不在最前。由外壳报来，不碰 Qt（offscreen 的 Qt 窗口永远「露着」，不能问它）。

收进托盘、最小化时页面被浏览器内核放慢，也没有人看得见，所以：
- **藏着时等用户点的都原样等着**，既不算拒绝也绝不算同意；「多久没画好就当没人能点」的钟也停着，露出来才走。
- **藏着时网页发来的动作一律不算**，只收报个数、报打了什么字、问列表里有什么这类（`REPORTS`）：不然两边对不上。
- **重新露出来的半秒里**，会放行什么的点击不算（网站弹的框答应也算在里面）：按钮刚出现在鼠标底下。网页自己先挡一道（web/src/composer/Cards.tsx、
  popup/keyboard.ts），这里比它短一点，正常的点击不会被多挡一次。拒绝、取消照收。
"""
import time

SETTLE_S = 0.45

REPORTS = frozenset((
    "ready painted clickable scroll find composerHeight cardDrawn panelScrolled bodyScrolled docAt docWant "
    "typed typing cardText askOther searchSessions askCommands askFiles grabEdge dragEdge dropEdge bgSplit dbgSplit "
    "popupDrawn popupText fieldCopied").split())
DECIDES = frozenset("cardPress askPick askGo askNext planMode siteAnswer siteLogin".split())
NO = frozenset("deny cancel skip no".split())


class Presence:
    def __init__(self):
        self.shown = True
        self.front = False
        self.since = 0.0                    # 什么时候重新露出来的

    def tell(self, shown: bool, front: bool) -> tuple[bool, bool]:
        """外壳报来的。返回 (露没露着变了吗, 是不是刚回到最前)。"""
        changed, came_back = shown != self.shown, front and not self.front
        if changed and shown:
            self.since = time.monotonic()
        self.shown, self.front = shown, front
        return changed, came_back

    def lets_in(self, event: str, action=None) -> bool:
        """网页发来的这一条算不算数。两个参数都是网页写的，什么都可能是。"""
        event, action = str(event), str(action)
        if event in REPORTS:
            return True
        if not self.shown:
            return False
        return event not in DECIDES or action in NO or time.monotonic() - self.since >= SETTLE_S
