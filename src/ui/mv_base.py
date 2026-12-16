"""消息流的底层：配色（_P）、栏宽常量、样式表 mv_qss、图标（SVG 渲染与缓存）、文字小工具、
基础控件（省略号标签、正文 BodyText、元信息行 MetaLine、时间线节点）和展开 / 收起时的布局同步。

只依赖 Qt 和主题，不导入消息流的其它模块。

从 message_view.py 拆出（2026-12-14）。
"""
import math
import re
import time

from PySide6.QtCore import QByteArray, QEvent, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QFont, QPainter, QPen, QPixmap, QTextDocument,
)
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QPushButton, QSizePolicy,
    QWidget,
)

from .fonts import MONO_CSS, UI_CSS
from .theme import color as theme_color

try:
    from PySide6.QtSvg import QSvgRenderer
except Exception:  # QtSvg 理论上随 PySide6 自带；缺了降级成无图标
    QSvgRenderer = None


class _ViewRoot:
    """消息流最外层（MessageView）的标记：_hold_scroll / _settle_layout 往上找到它为止。

    MessageView 在 message_view.py、要用到这一层的全部控件；放个标记在底层，底层就不用反过来导入它。"""


class _ThemePalette:
    """消息流配色：_P["indigo"] 取的是当前主题的 mv_indigo（定义在 theme.THEMES）。

    每次取都现查当前主题，所以控件要在构造 / 绘制时取色；切主题后由 ChatUI 重绘消息流。
    """
    def __getitem__(self, key):
        return theme_color("mv_" + key)


_P = _ThemePalette()

_SANS = UI_CSS
_MONO = MONO_CSS

GUTTER = 38          # 每轮左侧线槽的宽度
_ANSWER_DY = 12      # 回答节点对正文第一行的中线（14px 字、1.7 倍行高）
_CX = 11             # 竖线和节点的中心 x（节点最宽 22px，留足不被裁）
COLUMN_MAX = 820     # 消息栏最大宽度（含线槽）；窗口再宽，两侧留白
COLUMN_SIDE = 24     # 消息栏两侧至少留这么宽（窄窗口时就是这么宽）


def mv_qss() -> str:
    """消息流全部控件的样式：一张表，挂在 MessageView 上（apply_theme），按当前主题现生成。

    控件只打标记（objectName 或 mv 属性），不各自 setStyleSheet。早先每个控件构造时
    单独设一份：每次都要解析 CSS、重算这一枝的样式，一张工具卡十几次，重画 92 张工具卡的
    长会话光这一项就几百毫秒；内容区还挂了一条不带选择器的 background，会级联到每个
    子控件，于是每个子控件又得写 background:transparent 盖回去。
    规则都限定在 mvRoot 属性下（不影响别处）；悬停提示不受影响——带选择器的规则不会
    让提示框变黑（那是不带选择器的声明才有的问题，见 _ElidedLabel.setStyleSheet）。"""
    P = _P
    # 范围用属性限定，不用 objectName：ChatUI 把消息区的 objectName 改成了 chatArea，
    # 按 #messageView 写的规则一条都匹配不上（实测：气泡没底色、按钮成了默认样式）
    mv = 'QScrollArea[mvRoot="true"]'
    return f"""
{mv} {{ background:{P['view_bg']}; border:none; }}
{mv} #mvContent {{ background:{P['view_bg']}; }}
{mv} QLabel[mv="body"] {{ color:{P['text2']}; font-family:{_SANS}; font-size:14px; }}
{mv} QLabel[mv="meta"] {{ color:{P['text_sec']}; font-size:12px; }}
{mv} QLabel[mv="secondary12"] {{ color:{P['text_sec']}; font-size:12px; }}
{mv} QLabel[mv="secondary13"] {{ color:{P['text_sec']}; font-size:13px; }}
{mv} QLabel[mv="muted12"] {{ color:{P['muted']}; font-size:12px; }}
{mv} QPushButton[mv="flat"] {{ border:none; background:transparent; color:{P['indigo']};
    font-size:12px; padding:2px 6px; border-radius:6px; }}
{mv} QPushButton[mv="flat"]:hover {{ background:{P['indigo_soft']}; }}
{mv} #thinkChip {{ border:1px solid {P['chip_border']}; background:{P['header_bg']};
    border-radius:8px; padding:3px 10px; color:{P['text_sec']}; font-size:12px; }}
{mv} #thinkChip:hover {{ border-color:{P['chip_hover']}; }}
{mv} #thinkPanel {{ background:{P['header_bg']}; border-left:2px solid {P['panel_accent']};
    border-top-right-radius:8px; border-bottom-right-radius:8px; }}
{mv} QLabel[mv="thinkText"] {{ color:{P['muted']}; font-size:13px; background:transparent; }}
{mv} #toolRowHead {{ background:transparent; border-radius:7px; }}
{mv} #toolRowHead:hover {{ background:{P['header_bg']}; }}
{mv} #toolRow[open="true"] #toolRowHead {{ background:{P['header_bg']}; }}
{mv} QLabel[mv="toolVerb"] {{ color:{P['text_sec']}; font-size:13px; }}
{mv} QLabel[mv="toolTarget"] {{ color:{P['text3']}; font-family:{_MONO}; font-size:12px; }}
{mv} QLabel[mv="toolStats"] {{ font-family:{_MONO}; font-size:12px; }}
{mv} QLabel[mv="toolStatus"] {{ color:{P['muted']}; font-size:12px; }}
{mv} QLabel[mv="toolStatus"][tone="bad"] {{ color:{P['bad']}; }}
{mv} QLabel[mv="toolStatus"][tone="warn"] {{ color:{P['orange']}; }}
{mv} QLabel[mv="toolClock"] {{ color:{P['indigo']}; font-size:12px; }}
{mv} #toolArgs {{ color:{P['text_sec']}; padding-left:11px; }}  /* 和输出框里的字对齐：边框 1 + 内边距 6 + 文档边距 4 */
{mv} #toolTail {{ color:{P['muted']}; font-family:{_MONO}; font-size:12px; padding:0px 0px 4px 31px; }}
{mv} #toolFiles {{ color:{P['text_sec']}; font-size:12px; padding:0px 0px 4px 31px; }}
{mv} #toolGroupHead {{ background:transparent; border-radius:7px; }}
{mv} #toolGroupHead:hover {{ background:{P['header_bg']}; }}
{mv} QLabel[mv="groupSummary"] {{ color:{P['text_sec']}; font-size:13px; }}
{mv} QLabel[mv="groupFail"] {{ color:{P['bad']}; font-size:13px; }}
{mv} QLabel[mv="groupDur"] {{ color:{P['muted2']}; font-size:13px; }}
{mv} #toolGroupRows[framed="true"] {{ border:none; border-left:2px solid {P['card_border']}; margin-left:10px; }}
{mv} QPlainTextEdit#toolOut, {mv} QPlainTextEdit#toolScript {{ background:{P['result_bg']}; color:{P['text_sec']};
    border:1px solid {P['result_border']}; border-radius:8px; padding:4px 6px; }}
{mv} QPlainTextEdit#toolOut QScrollBar:vertical, {mv} QPlainTextEdit#toolScript QScrollBar:vertical {{
    background:transparent; width:6px; margin:2px 0; }}
{mv} QPlainTextEdit#toolOut QScrollBar::handle:vertical, {mv} QPlainTextEdit#toolScript QScrollBar::handle:vertical {{
    background:{P['chip_border']}; border-radius:3px; min-height:20px; }}
{mv} QPlainTextEdit#toolOut QScrollBar::add-line:vertical, {mv} QPlainTextEdit#toolScript QScrollBar::add-line:vertical,
{mv} QPlainTextEdit#toolOut QScrollBar::sub-line:vertical, {mv} QPlainTextEdit#toolScript QScrollBar::sub-line:vertical {{ height:0; }}
{mv} QPlainTextEdit#toolOut QScrollBar::add-page:vertical, {mv} QPlainTextEdit#toolScript QScrollBar::add-page:vertical,
{mv} QPlainTextEdit#toolOut QScrollBar::sub-page:vertical, {mv} QPlainTextEdit#toolScript QScrollBar::sub-page:vertical {{ background:transparent; }}
{mv} QLabel[mv="toolBoxLabel"] {{ color:{P['muted']}; font-size:12px; padding-left:2px; }}
{mv} QLabel[mv="toolScriptInfo"] {{ color:{P['muted2']}; font-size:12px; }}
{mv} #hookHead {{ background:transparent; border:none; border-left:2px solid {P['card_border']}; }}
{mv} #hookHead[failed="true"] {{ background:{P['err_bg']}; border-left:2px solid {P['err_border']};
    border-top-right-radius:6px; border-bottom-right-radius:6px; }}
{mv} QLabel[mv="hookKind"] {{ color:{P['indigo']}; font-size:12px; font-weight:600; }}
{mv} #hookHead[failed="true"] QLabel[mv="hookKind"] {{ color:{P['bad']}; }}
{mv} QLabel[mv="hookName"] {{ color:{P['text_sec']}; font-size:12px; }}
{mv} QLabel[mv="hookCmd"] {{ color:{P['muted']}; font-family:{_MONO}; font-size:11.5px; }}
{mv} QLabel[mv="hookStatus"] {{ color:{P['muted']}; font-size:12px; }}
{mv} QLabel[mv="hookStatus"][tone="ok"] {{ color:{P['ok']}; }}
{mv} QLabel[mv="hookStatus"][tone="bad"] {{ color:{P['bad']}; }}
{mv} QLabel[mv="hookStatus"][tone="warn"] {{ color:{P['orange']}; }}
{mv} QPlainTextEdit#hookOut {{ background:{P['result_bg']}; color:{P['text_sec']};
    border:1px solid {P['result_border']}; border-radius:7px; padding:4px 6px; }}
{mv} #notice {{ color:{P['text_sec']}; font-size:12px; background:{P['header_bg']};
    border-radius:8px; padding:6px 10px; }}
{mv} QLabel[mv="stepTitle"] {{ color:{P['text']}; font-size:13px; font-weight:600; }}
{mv} #userBubble {{ background:{P['indigo_soft']}; border-radius:10px; }}
{mv} QLabel[mv="userBody"] {{ color:{P['text']}; font-family:{_SANS}; font-size:14px; }}
{mv} #msgAction {{ border:none; background:transparent; border-radius:6px; }}
{mv} #msgAction:hover {{ background:{P['header_bg']}; }}
{mv} #procSummary {{ border:none; background:transparent; padding:2px 6px 2px 0; text-align:left; }}
{mv} #procSummary QLabel {{ color:{P['text_sec']}; font-size:13px; }}
{mv} #procSummary:hover QLabel {{ color:{P['text']}; }}
{mv} QLabel[mv="recTitle"] {{ color:{P['muted2']}; font-size:12px; }}
{mv} QLabel[mv="recDetail"] {{ color:{P['muted']}; font-size:12px; }}
{mv} QPushButton[mv="recLink"] {{ border:none; background:transparent; color:{P['indigo']};
    font-size:12px; padding:0 2px; }}
{mv} QPushButton[mv="recLink"]:hover {{ text-decoration:underline; }}
{mv} #roundSep {{ background:{P['result_border']}; border:none; }}
{mv} #retryCard {{ background:{P['err_bg']}; border:1px solid {P['err_border']}; border-radius:10px; }}
{mv} QLabel[mv="retryMsg"] {{ color:{P['err_text']}; font-size:13px; }}
{mv} QPushButton[mv="retryBtn"] {{ background:{P['card_bg']}; border:1px solid {P['err_border']};
    border-radius:8px; padding:5px 14px; color:{P['err_text']}; font-size:13px; }}
{mv} QPushButton[mv="retryBtn"]:hover {{ background:{P['err_bg']}; }}
"""


_ICON_CACHE: dict = {}
_ICON_CACHE_MAX = 512


def _icon(svg: str, color: str, size: int = 16) -> QPixmap:
    """把内联 SVG（用 currentColor 占位描边）渲染成单色 QPixmap。

    按 (svg, 颜色, 尺寸) 缓存：重画长会话时每张工具卡、每个箭头都要一张，同样几种图标
    反复解析 SVG、渲染（两个长会话 500 多次）。返回副本——QPixmap 隐式共享，复制不拷像素，
    调用方在副本上画东西也不会改到缓存里那张。"""
    key = (svg, color, size)
    pm = _ICON_CACHE.get(key)
    if pm is None:
        pm = _render_icon(svg, color, size)
        if len(_ICON_CACHE) >= _ICON_CACHE_MAX:
            _ICON_CACHE.clear()
        _ICON_CACHE[key] = pm
    return QPixmap(pm)


def _render_icon(svg: str, color: str, size: int) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    if QSvgRenderer is None:
        return pm
    data = svg.replace("currentColor", color)
    r = QSvgRenderer(QByteArray(data.encode("utf-8")))
    p = QPainter(pm)
    r.render(p)
    p.end()
    return pm


def _set_prop(w, name: str, value) -> bool:
    """设动态属性；值真的变了才返回 True（调用方据此决定要不要重新套样式）。"""
    if w.property(name) == value:
        return False
    w.setProperty(name, value)
    return True


def _set_style_prop(w, name: str, value):
    """设选择器里用到的动态属性，变了才 unpolish / polish 让样式表重新匹配。"""
    if _set_prop(w, name, value):
        w.style().unpolish(w)
        w.style().polish(w)


def _icon_label(svg: str, color: str, size: int = 16) -> QLabel:
    lbl = QLabel()
    lbl.setFixedSize(size, size)
    lbl.setPixmap(_icon(svg, color, size))
    return lbl


def _svg(body: str) -> str:
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="currentColor" stroke-width="1.4" stroke-linecap="round" '
            f'stroke-linejoin="round">{body}</svg>')


# 内联 SVG（currentColor 占位）
SVG_CLIPBOARD = _svg('<rect x="3" y="2.5" width="10" height="11.5" rx="1.5"/><path d="M5.5 6h5M5.5 8.5h5M5.5 11h3"/>')
SVG_STAR = _svg('<path d="M8 1.8l1.7 3.9 4.2.4-3.2 2.8 1 4.1L8 10.8l-3.7 2.2 1-4.1-3.2-2.8 4.2-.4z"/>')
SVG_COPY = _svg('<rect x="5.5" y="5.5" width="8" height="8" rx="1.5"/><path d="M3 10.5V3.5A1 1 0 014 2.5h6.5"/>')
SVG_REFRESH = _svg('<path d="M13.5 3v3.2h-3.2"/><path d="M13.3 6.2A5.5 5.5 0 102.6 9.5"/>')
SVG_UNDO = _svg('<path d="M2.5 3v3.2h3.2"/><path d="M2.7 6.2A5.5 5.5 0 1113.4 9.5"/>')
SVG_FORK = _svg('<circle cx="4" cy="3.3" r="1.7"/><circle cx="4" cy="12.7" r="1.7"/><circle cx="12" cy="5.3" r="1.7"/><path d="M4 5v6M12 7v.5a2 2 0 01-2 2H4"/>')
SVG_TERMINAL = _svg('<rect x="1.8" y="2.5" width="12.4" height="11" rx="1.5"/><path d="M4.5 6l2 2-2 2M8.5 10h3"/>')
SVG_FILE = _svg('<path d="M9 1.8H4.5A1.5 1.5 0 003 3.3v9.4a1.5 1.5 0 001.5 1.5h7a1.5 1.5 0 001.5-1.5V5.8z"/><path d="M9 1.8v4h4"/>')
SVG_PEN = _svg('<path d="M10.5 2.5l3 3L6 13H3v-3z"/>')
SVG_BOOKMARK = _svg('<path d="M4 2.5h8v11l-4-2.6-4 2.6z"/>')
SVG_SEARCH = _svg('<circle cx="7" cy="7" r="4.5"/><path d="M10.5 10.5l3.5 3.5"/>')
SVG_TOOL = _svg('<path d="M10 2.2a3.3 3.3 0 00-3.9 4.3L2.3 10.3a1.4 1.4 0 002 2l3.8-3.8A3.3 3.3 0 0012.4 4.6l-2 2-1.7-.4-.4-1.7z"/>')
SVG_CHEVRON_RIGHT = _svg('<path d="M6 4l4 4-4 4"/>')
SVG_CHEVRON_DOWN = _svg('<path d="M4 6l4 4 4-4"/>')
SVG_CHEVRON_UP = _svg('<path d="M4 10l4-4 4 4"/>')
SVG_QUESTION = _svg('<circle cx="8" cy="8" r="6"/><path d="M6.2 6.2a1.9 1.9 0 013.7.6c0 1.3-1.9 1.9-1.9 1.9M8 11.2h.01"/>')
SVG_ANCHOR = _svg('<circle cx="8" cy="3.6" r="1.7"/><path d="M8 5.3V14M5 8H2.6a5.4 5.4 0 0010.8 0H11"/>')
SVG_GLOBE = _svg('<circle cx="8" cy="8" r="6"/><path d="M2 8h12M8 2c1.8 1.7 2.6 3.7 2.6 6S9.8 12.3 8 14c-1.8-1.7-2.6-3.7-2.6-6S6.2 3.7 8 2z"/>')

# 工具名（显示名）里出现这些词，就用对应图标
_TOOL_ICONS = (
    (("执行命令", "测试", "代码检查", "后台"), SVG_TERMINAL),
    (("写入", "编辑", "追加", "补丁"), SVG_PEN),
    (("搜索", "查找", "跳转", "检索", "探索"), SVG_SEARCH),
    (("读取", "目录", "文件", "地图", "改动", "历史", "状态", "查看"), SVG_FILE),
    (("计划", "步骤", "方案"), SVG_CLIPBOARD),
    (("问你",), SVG_QUESTION),
)


def _tool_icon(name: str) -> str:
    if "浏览器" in name or name in ("抓取网页", "网络搜索"):
        return SVG_GLOBE
    for words, svg in _TOOL_ICONS:
        if any(w in name for w in words):
            return svg
    return SVG_TOOL


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _fmt_secs(secs) -> str:
    s = max(0, int(secs))
    if s < 60:
        return f"{s} 秒"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m} 分 {s:02d} 秒"
    h, m = divmod(m, 60)
    return f"{h} 小时 {m:02d} 分"


def _one_line(detail: str) -> str:
    """工具参数压成一行摘要：路径 / 命令原样；多行 JSON 依次取各字段的值（多行的值只取第一行）。"""
    s = (detail or "").strip()
    if not s:
        return ""
    if not s.startswith("{"):
        return s.splitlines()[0]
    values = []
    for line in s.splitlines()[1:]:
        m = re.match(r'\s*"[^"]*"\s*:\s*(.*)', line)
        if not m:
            continue        # 多行字符串值的后续行 / 结构括号
        value = m.group(1).strip().rstrip(",").strip('"')
        if value and value not in ("{", "[", "true", "false", "null"):
            values.append(value)
    return "  ".join(values)


def highlight_json(text: str) -> str:
    """极简 JSON 着色 → rich HTML（key/字符串/数字/标点分色），用于工具卡展开后的参数。
    非严格解析,够用就行;失败退化为转义纯文本。"""
    out = []
    s = text or ""
    token = re.compile(r'"(?:[^"\\]|\\.)*"|-?\d+\.?\d*|[{}\[\],:]|\s+|[^\s{}\[\],:"]+')
    for m in token.finditer(s):
        t = m.group(0)
        if t.isspace():
            out.append(_esc(t))
        elif t.startswith('"'):
            # 字符串：后面紧跟冒号的算 key
            rest = s[m.end():].lstrip()
            color = _P["json_key"] if rest.startswith(":") else _P["json_str"]
            out.append(f'<span style="color:{color}">{_esc(t)}</span>')
        elif re.fullmatch(r'-?\d+\.?\d*', t):
            out.append(f'<span style="color:{_P["json_num"]}">{_esc(t)}</span>')
        elif t in "{}[],:":
            out.append(f'<span style="color:{_P["json_punct"]}">{_esc(t)}</span>')
        else:
            out.append(_esc(t))
    body = "".join(out)
    return (f'<pre style="margin:0; font-family:{_MONO}; font-size:12px; '
            f'line-height:1.7; white-space:pre-wrap; word-break:break-word;">{body}</pre>')


class _ElidedLabel(QLabel):
    """单行文字，放不下时末尾省略；完整内容放在 tooltip 里。"""
    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full = ""
        self.setTextFormat(Qt.PlainText)     # 命令、路径、输出原样显示：默认会把 <div> 当 HTML 画
        self.setProperty("elided", True)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setMinimumWidth(0)
        self.set_full(text)

    def setStyleSheet(self, css: str):
        # 悬停提示按"所属控件"的样式表级联：不带选择器的 background:transparent 会让提示框
        # 在 Windows 上变成黑底，字体也跟着成了等宽。套上只匹配自己的选择器，提示框回到主题样式。
        if css and "{" not in css:
            css = f'QLabel[elided="true"] {{ {css} }}'
        super().setStyleSheet(css)

    def set_full(self, text: str):
        self._full = " ".join((text or "").split())
        # 包成富文本：Qt 只给富文本提示自动换行，长命令不会拉成一整行盖住下面的输出
        self.setToolTip(f"<p>{_esc(self._full)}</p>" if len(self._full) > 40 else "")
        self._apply()

    def full(self) -> str:
        return self._full

    def minimumSizeHint(self):
        # 放不下就省略，所以能压到任意窄：最小宽度如实报 0。不报的话 QLabel 按当前文字宽度报，
        # 一条长摘要就把整张卡 / 整行顶出可视区
        return QSize(0, super().minimumSizeHint().height())

    def sizeHint(self):
        # 想要的宽度按【完整文字】报：QLabel 默认按当前（已经省略过的）文字算，按想要的宽度排的
        # 地方（工具卡头上交了脚本的命令）会一直拿到 0 宽、只剩空白。尺寸策略是 Ignored 时不看这个。
        # 文字宽度记着：布局一轮要问很多遍，现量的话拖窗口时这里就占好几毫秒（实测）
        key = (self._full, self.font().key())
        if getattr(self, "_hint_key", None) != key:
            self._hint_key = key
            self._hint = QSize(self.fontMetrics().horizontalAdvance(self._full) + 4,
                               super().sizeHint().height())
        return self._hint

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply()

    def _apply(self):
        width = max(0, self.width() - 2)
        super().setText(self.fontMetrics().elidedText(self._full, Qt.ElideRight, width))


class _FitLabel(QLabel):
    """自动换行的富文本，但宽度先按"不换行要多宽"来要：短话不被提前折行，长话撑到可用宽度再折。
    QLabel 自带的换行宽度是它自己估的"好看"宽度，气泡里一长句会被折成二十来字一行。"""
    def sizeHint(self):
        doc = QTextDocument()
        doc.setDefaultFont(self.font())
        doc.setDocumentMargin(0)
        doc.setHtml(self.text())
        width = math.ceil(doc.idealWidth()) + 2
        return QSize(width, self.heightForWidth(width))


class _FlatButton(QPushButton):
    """消息流里的文字按钮（展开 / 收起 / 展开过程）：无边框，主题色字。"""
    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self.setCursor(Qt.PointingHandCursor)
        self.setProperty("mv", "flat")


# ── 一轮：线槽 + 节点 ─────────────────────────────────────────

_RESULT_TONE = {"ok": "indigo", "warn": "orange", "interrupted": "orange", "bad": "bad",
                "muted": "muted3", "running": "indigo"}


def _draw_node(p, kind, c, w, info):
    bg = QColor(_P["view_bg"])
    thread = QColor(_P["indigo"])
    if kind == "user":                       # 用户消息：空心圆
        p.setPen(QPen(thread, 2))
        p.setBrush(bg)
        p.drawEllipse(c, 6, 6)
    elif kind == "answer":                   # 最终回答：实心圆（和用户消息的空心圆一对）
        p.setPen(Qt.NoPen)
        p.setBrush(thread)
        p.drawEllipse(c, 5, 5)
    elif kind == "dot":                      # 思考 / 提示 / 收起的过程：小圆点
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(_P[info.get("color", "muted2")]))
        p.drawEllipse(c, 3, 3)
    elif kind == "tool":                     # 工具调用（一组 / 改文件的一行）：带点的圆环；有失败变红
        ring = QColor(_P["bad"]) if getattr(w, "node_tone", lambda: "")() == "bad" else thread
        p.setPen(QPen(ring, 2))
        p.setBrush(bg)
        p.drawEllipse(c, 5, 5)
        p.setPen(Qt.NoPen)
        p.setBrush(ring)
        p.drawEllipse(c, 2, 2)
    elif kind == "step":                     # 计划步骤：带编号的圆
        status = getattr(w, "status", "pending")
        r = 8
        if status == "done":
            p.setPen(Qt.NoPen)
            p.setBrush(thread)
            ink = bg
        elif status == "in_progress":
            p.setPen(QPen(thread, 2))
            p.setBrush(bg)
            ink = thread
        else:
            ink = QColor(_P["muted2"])
            p.setPen(QPen(ink, 1.5))
            p.setBrush(bg)
        p.drawEllipse(c, r, r)
        f = QFont(p.font())
        f.setPixelSize(10)
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        p.setPen(ink)
        p.drawText(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r), Qt.AlignCenter, str(getattr(w, "n", "")))
    elif kind == "result":                   # 结果卡：实心圆 + 勾 / 叉 / 感叹号
        tone = info.get("tone") or "muted"
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(_P[_RESULT_TONE.get(tone, "muted3")]))
        p.drawEllipse(c, 10, 10)
        pen = QPen(bg, 2.2)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        x, y = c.x(), c.y()
        if tone in ("ok", "running"):
            p.drawPolyline([QPointF(x - 4.4, y + 0.2), QPointF(x - 1.2, y + 3.4), QPointF(x + 4.6, y - 3.4)])
        elif tone == "bad":
            p.drawLine(QPointF(x - 3.5, y - 3.5), QPointF(x + 3.5, y + 3.5))
            p.drawLine(QPointF(x + 3.5, y - 3.5), QPointF(x - 3.5, y + 3.5))
        else:
            p.drawLine(QPointF(x, y - 4.8), QPointF(x, y + 1.0))
            p.drawPoint(QPointF(x, y + 4.4))


# ── 块 ────────────────────────────────────────────────────────

class _HfwCachedLabel(QLabel):
    """自动换行的富文本标签，自己记着「这个宽度要多高」。

    QLabel 不缓存，每问一次就把整段富文本重新排一遍版。布局一轮要问好几次、还按不同宽度问（实测
    流式时每来一段，前面写完的每一段都被问了 782 / 266 两个宽度），文字一长每段就要几十毫秒。
    文字 / 字体 / 样式一变就清。正文段落（BodyText）和思考块的分块都用它。"""

    def __init__(self, parent=None):
        self._hfw_cache = {}
        super().__init__(parent)

    def setText(self, text):
        self._hfw_cache = {}
        super().setText(text)

    def heightForWidth(self, w):
        h = self._hfw_cache.get(w)
        if h is None:
            h = super().heightForWidth(w)
            if len(self._hfw_cache) >= 6:
                self._hfw_cache.clear()
            self._hfw_cache[w] = h
        return h

    def changeEvent(self, event):
        if event.type() in (QEvent.FontChange, QEvent.StyleChange, QEvent.ContentsRectChange):
            self._hfw_cache = {}
        super().changeEvent(event)


class BodyText(_HfwCachedLabel):
    """正文段落。富文本，流式时是转义后的纯文本，结束后换成渲染好的 markdown。

    回复里的项目文件路径渲染成链接（见 markdown_render），点了发 link_clicked。
    文字照常能选中复制——链接和选择两种交互 Qt 里可以并存。
    """
    link_clicked = Signal(str)     # 点了正文里的链接（原样转发 href）

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self.setWordWrap(True)
        self.setTextFormat(Qt.RichText)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse)
        self.setProperty("mv", "body")
        self.linkActivated.connect(self.link_clicked)
        # 右键菜单要知道点在哪个链接上：QLabel 不给按位置查链接，跟着悬停记下来
        self.linkHovered.connect(lambda href: self.setProperty("lx_hover_link", href or ""))
        self.linkHovered.connect(self._show_link_tip)
        self.setText(text)

    def _show_link_tip(self, href):
        """悬停链接：完整网址 + 点了会怎样（设计稿「回复里的链接」）。链接上只显示标题或
        缩短的网址，真实地址要在这里看得到——点之前知道会去哪。"""
        from PySide6.QtGui import QCursor
        from PySide6.QtWidgets import QToolTip
        tip = link_tip(href)
        if tip:
            QToolTip.showText(QCursor.pos(), tip, self)
        else:
            QToolTip.hideText()


def link_tip(href: str) -> str:
    """正文链接的悬停提示文字；不是链接（移开了）返回 ""。"""
    href = href or ""
    if href.startswith(("http://", "https://")):
        from .. import config as _cfg
        from ..browser import security
        if security.is_localhost(href) or _cfg.LINK_OPEN_MODE == "panel":
            how = "点击在侧栏浏览器打开"
        else:
            how = "点击用系统浏览器打开"
        return f"{href}\n{how} · 右键更多"
    if href.startswith("lingxi-file:"):
        return "在右侧文件面板里打开"
    return ""


class MetaLine(QWidget):
    """回复上方的一行小字：模型、模式、用时。进行中每秒走一次，这一轮结束后定格。"""
    def __init__(self, model_name: str = "", mode: str = "", live: bool = False, parent=None):
        super().__init__(parent)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(14)
        for text in (model_name, mode):
            if text:
                lbl = QLabel(text)
                lbl.setTextFormat(Qt.PlainText)
                lbl.setProperty("mv", "meta")
                h.addWidget(lbl)
        self._t0 = time.monotonic()
        self._clock = None
        self._timer = None
        if live:
            self._clock = QLabel()
            self._clock.setProperty("mv", "meta")
            h.addWidget(self._clock)
            self._timer = QTimer(self)
            self._timer.timeout.connect(self._tick)
            self._timer.start(1000)
            self._tick()
        h.addStretch(1)

    @property
    def live(self) -> bool:
        return self._timer is not None

    def _tick(self):
        self._clock.setText(f"进行中 {_fmt_secs(time.monotonic() - self._t0)}")

    def finish(self):
        if self._timer is None:
            return
        self._timer.stop()
        self._timer = None
        self._clock.setText(f"用时 {_fmt_secs(time.monotonic() - self._t0)}")


def _hold_scroll(widget):
    """用户点了展开 / 收起：所在消息流停在原处（见 MessageView.hold_position）。"""
    w = widget.parentWidget()
    while w is not None and not isinstance(w, _ViewRoot):
        w = w.parentWidget()
    if w is not None:
        w.hold_position()


def _settle_layout(widget):
    """展开 / 收起之后，从消息流最外层往里把这一串布局同步排一遍。

    不排的话 Qt 是从里往外各排各的：里层先按外层还没缩的旧高度排，多出来的那截平均分给
    兄弟块（用户气泡、正文、按钮行都被拉高），外层下一刻才缩回去——收起时整片闪一下。
    外层先排，里层拿到的就是新高度；消息列表底下有弹性空白，吃掉列表本身还没缩的那截。"""
    chain = []
    w = widget
    while w is not None and not isinstance(w, _ViewRoot):
        chain.append(w)
        w = w.parentWidget()
    if w is None:
        return
    # 外层这时还没被标成要重排（Qt 要等里层排完才往外传），父布局里也还缓存着子块的旧尺寸，
    # 直接 activate 会原样返回：先由里往外 updateGeometry（清缓存、把父布局标成要重排）
    for x in chain:
        x.updateGeometry()
        # updateGeometry 只让父控件的顶层布局失效；嵌在里面的子布局（气泡里的引用盒 _quotes_box）
        # 还缓存着旧高度，第一遍就按旧的排（Qt 要等这一遍激活时才顺手清掉，第二遍才对）
        lay = x.layout()
        if lay is not None:
            _invalidate_sublayouts(lay)
    # 列表本身也立刻改到新高度（滚动区要等下一轮事件才改）：展开时不先把下面的回答挤扁一下
    if w.widget() in chain:
        w.fit_content()
    for x in reversed(chain):
        lay = x.layout()
        if lay is not None:
            lay.activate()


def _invalidate_sublayouts(lay):
    for i in range(lay.count()):
        sub = lay.itemAt(i).layout()
        if sub is not None:
            sub.invalidate()
            _invalidate_sublayouts(sub)


def _label_plain_text(lbl) -> str:
    """标签显示出来的纯文字（富文本标签按 Qt 自己的排版取，位置和 setSelection 对得上）。"""
    if lbl.textFormat() == Qt.PlainText:
        return lbl.text()
    from PySide6.QtGui import QTextDocument
    doc = QTextDocument()
    doc.setHtml(lbl.text())
    return doc.toPlainText()


def _deleted(w) -> bool:
    try:
        w.objectName()
        return False
    except RuntimeError:
        return True
