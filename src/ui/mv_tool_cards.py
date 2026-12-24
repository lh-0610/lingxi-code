"""消息流里的工具调用：工具行 / 工具卡 ToolCallCard（参数、输出、脚本高亮、缩略图）、
钩子行 HookRow、连续同类工具的折叠组 _ToolGroup。

从 message_view.py 拆出（2026-12-14）。
"""
import json
import math
from collections import deque
import os
import re
import time

from PySide6.QtCore import QEvent, QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QFontMetricsF, QPainter, QPen, QPixmap, QSyntaxHighlighter, QTextCharFormat, QTextCursor,
)
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QSizePolicy,
    QVBoxLayout, QWidget,
)

from .helpers import open_with_default_app, reveal_in_folder, strip_leading_emoji
from .fonts import mono_font
from .theme import color as theme_color
from .mv_base import (
    _ElidedLabel, _esc, _fmt_secs, _hold_scroll, _icon, _one_line, _P, _set_prop, _set_style_prop,
    _settle_layout, _tool_icon, highlight_json, SVG_ANCHOR, SVG_CHEVRON_DOWN, SVG_CHEVRON_RIGHT,
    SVG_CHEVRON_UP,
)



# ── 工具调用：一行一条，连续的收成一组（设计稿「消息区：工具调用改成一行一条」）──

# 改文件的工具单独一行、不进组：改了什么要一眼看得到
_EDIT_TOOLS = ("写入文件", "追加文件", "精确编辑", "批量补丁", "删除文件", "移动/重命名",
               "复制文件", "新建目录")
_COMMAND_TOOLS = ("执行命令",)      # 输出逐行推来、最后一行是退出码的
# 生成 / 修改办公文档：做成了行尾给「打开」「在文件夹中显示」。也单独一行，收进折叠的组里就看不到了
_DOC_TOOLS = ("生成表格", "修改表格", "生成文档", "修改文档")
_DOC_DONE_RE = re.compile(r"^已(?:生成|修改) (?:Word|PPT|PDF|Excel)：(.+\.(?:docx|pptx|pdf|xlsx|xlsm))$", re.I)
_TOOL_VERBS = {
    "执行命令": "运行", "读取文件": "读取", "读取多个文件": "读取", "读取图片": "读取",
    "列出目录": "列出", "单文件搜索": "搜索", "跨文件搜索": "搜索", "精确编辑": "编辑",
    "写入文件": "写入", "追加文件": "追加", "批量补丁": "补丁", "删除文件": "删除",
    "移动/重命名": "移动", "复制文件": "复制", "网络搜索": "搜索网页",
    # 不叫「打开网页」：fetch_url 是直接抓网页正文、不经过侧栏浏览器，叫「打开」看着像
    # 浏览器该打开了却没开（用户实测）
    "抓取网页": "抓取网页",
}
_KIND_OF = (
    ("read", ("读取文件", "读取多个文件", "读取图片")),
    ("list", ("列出目录",)),
    ("search", ("单文件搜索", "跨文件搜索", "跳转定义", "查找引用", "查找测试", "关联文件",
                "探索代码", "知识库检索", "代码地图")),
    ("cmd", ("执行命令", "跑测试", "代码检查", "批量查看（程序）")),
    ("web", ("网络搜索", "抓取网页")),
)


def _tool_kind(name: str) -> str:
    if name in _EDIT_TOOLS:
        return "edit"
    if "浏览器" in name:
        return "browser"
    for kind, names in _KIND_OF:
        if name in names:
            return kind
    return "other"


_SCRIPT_LANGS = {
    "python": "python", "python3": "python", "py": "python", "pythonw": "python",
    "node": "javascript", "nodejs": "javascript",
}


def _script_language(command: str) -> str:
    """交了脚本的命令按解释器认语言（python / python3 / py → python，node → javascript），
    认不出返回空串（不着色）。路径和 .exe 后缀去掉再认：C:\\Python314\\python.exe -。"""
    first = (command or "").strip().split()
    if not first:
        return ""
    exe = re.split(r"[\\/]", first[0].strip('"'))[-1].lower()
    exe = exe[:-4] if exe.endswith(".exe") else exe
    exe = re.sub(r"\d+(\.\d+)*$", "", exe) if exe.startswith("python") else exe
    return _SCRIPT_LANGS.get(exe, "")


class _ScriptHighlighter(QSyntaxHighlighter):
    """脚本框按语言着色：范围由文件面板那套 syntax_highlight 算（tree-sitter），这里只按行上色。
    颜色按当前主题取；认不出语言 / 没装语法库时什么都不做（等宽纯文本）。"""

    _PATHS = {"python": "script.py", "javascript": "script.js"}

    def __init__(self, document, text, lang):
        super().__init__(document)
        self._spans = {}
        path = self._PATHS.get(lang)
        if path:
            from . import syntax_highlight as _sh
            rows = [(i + 1, "ctx", line) for i, line in enumerate(text.split("\n"))]
            self._spans = _sh.highlight_rows(rows, path)
        if self._spans:
            self.rehighlight()

    def highlightBlock(self, text):
        spans = self._spans.get(self.currentBlock().blockNumber())
        if not spans:
            return
        from . import syntax_highlight as _sh
        for start, end, category in spans:
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(theme_color(_sh.token_for(category))))
            self.setFormat(start, end - start, fmt)


def _tool_verb(name: str) -> str:
    return _TOOL_VERBS.get(name, name)


_EXIT_RE = re.compile(r"^[✓\s]*退出码[:：]?\s*(-?\d+)")
_FAIL_RE = re.compile(r"^(\S{0,8}?失败)[:：]")


def _tool_outcome(text: str):
    """从工具输出判断这次调用是不是失败了：(tone, 标签)；看不出来返回 ("", "")。

    宁可不标也不错标：只认确定的信号——非零退出码、❌ / ⛔ 开头、「失败：」「读取失败:」这类
    开头，以及用户中断。输出里出现 error / 失败字样不算（测试名、正常日志里常有）。"""
    for line in (text or "").splitlines():
        m = _EXIT_RE.match(line)
        if m:
            code = int(m.group(1))
            return ("bad", f"退出码 {code}") if code else ("ok", "")
    first = next((ln.strip() for ln in (text or "").splitlines() if ln.strip()), "")
    if not first:
        return "", ""
    if first.startswith(("❌", "⛔")):
        return "bad", "失败"
    if first.startswith("⏹") or first.startswith(("用户中断", "已停止")):
        return "warn", "已停止"
    m = _FAIL_RE.match(strip_leading_emoji(first))
    if m:
        return "bad", m.group(1)
    return "", ""


class _RowHead(QWidget):
    """工具行的那一行：整行可点（展开 / 收起，改文件的点文件名看差异），悬停有底色。"""
    clicked = Signal(QPoint)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("toolRowHead")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setAttribute(Qt.WA_Hover, True)
        self.setFixedHeight(30)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit(e.position().toPoint())
        super().mouseReleaseEvent(e)

    def enterEvent(self, e):
        super().enterEvent(e)
        p = self.parentWidget()
        if isinstance(p, ToolCallCard):
            p._set_hover(True)

    def leaveEvent(self, e):
        super().leaveEvent(e)
        p = self.parentWidget()
        if isinstance(p, ToolCallCard):
            p._set_hover(False)


# 工具看过的图（截图、读图）：那一行最右端露一张缩略图，点了看原图
_THUMB_W, _THUMB_H = 36, 26


def _render_thumb(path: str, dpr: float):
    """读图做缩略图：(QPixmap, 原图宽, 原图高)，读不了返回 None。"""
    from PySide6.QtGui import QImageReader
    img = thumb_image(path, dpr, _P["chip_border"])
    if img is None:
        return None
    size = QImageReader(path).size()
    return QPixmap.fromImage(img), size.width(), size.height()


def thumb_image(path: str, dpr: float, border: str):
    """铺满 36×26（横向居中、从顶上裁：截图看的多是页面上部），读不了返回 None。只用 QImage，后台线程里也能叫（web_thumbs）。"""
    from PySide6.QtGui import QImage, QPainterPath
    src = QImage(path)
    if src.isNull():
        return None
    iw, ih = src.width(), src.height()
    w, h, radius = _THUMB_W, _THUMB_H, 5
    s = max(w / iw, h / ih)
    pm = QImage(round(w * dpr), round(h * dpr), QImage.Format_ARGB32_Premultiplied)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, w, h), radius, radius)
    p.setClipPath(clip)
    sw, sh = iw * s, ih * s
    scaled = src.scaled(max(1, round(sw * dpr)), max(1, round(sh * dpr)),
                        Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    p.drawImage(QRectF((w - sw) / 2, 0, sw, sh), scaled)
    p.setClipping(False)
    p.setPen(QPen(QColor(border), 1))
    p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), radius, radius)
    p.end()
    return pm


class _Thumb(QLabel):
    """一张缩略图：点了看原图。松开自己吃掉，不让所在的行头当成「展开 / 收起」
    （松开总是先交给按下时鼠标下的控件，按下不用拦）。"""
    clicked = Signal(str)

    def __init__(self, path: str, parent=None):
        super().__init__(parent)
        self.path = path
        self.ok = False
        made = _render_thumb(path, self.devicePixelRatioF())
        if made is None:
            return
        pm, iw, ih = made
        self.ok = True
        self.setPixmap(pm)
        self.setFixedSize(pm.deviceIndependentSize().toSize())
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(f"看原图（{iw}×{ih}）")

    def mouseReleaseEvent(self, e):
        e.accept()
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit(self.path)


class ToolCallCard(QFrame):
    """一次工具调用 = 一行：图标 · 动作 · 对象 · 右边的状态（失败 / 已停止 / 运行中 / 增删行数）。

    做完了不加标记；失败时图标和结果变红（判断见 _tool_outcome，宁可不标不错标）。运行超过
    CLOCK_AFTER_S 秒图标换成转圈、右边走秒，下面露最新一行输出。
    **输出只存成文字，点开这一行才建输出框**：长会话几十上百次调用，收着的输出不建控件——
    早先每张卡都建好一个藏着的 QPlainTextEdit，重画长会话时这一项就占了三分之一。
    类名沿用 ToolCallCard（对外接口不变：set_body / append_output / set_changed_files /
    start_clock / stop_clock / toggle / output_text ……）。"""

    _OUT_MAX_LINES = 16      # 展开后输出框最多这么高，更多的在框里滚动
    _OUT_MAX_BLOCKS = 4000   # 最多保留的行数（长命令的流式输出），更早的丢弃
    _FILES_MAX_LINKS = 6     # "改动了 N 个文件"那一行最多列几个文件名，全部的在悬停提示里
    CLOCK_AFTER_S = 2        # 跑了这么久还没结束才出「运行中 N 秒」：快的工具不闪一下
    # 展开区（参数 + 输出框）和这一行的底色左边对齐：展开时行头整条有底色，框再缩进去一截
    # 看着像错位（用户实测）。最后一行输出 / 改动文件那两行小字没有框，仍和动作文字对齐（QSS 里的 31）
    _BODY_INDENT = 0

    file_clicked = Signal(str)   # 点了改动的文件名（项目相对路径）/ 改文件那一行的文件名
    state_changed = Signal()     # 失败、结束、输出到了：所在的组刷新组头
    image_clicked = Signal(str)  # 点了这次看的图（缩略图）：图片文件路径，宿主弹放大遮罩

    def __init__(self, name: str, code_text: str = "", icon_svg: str | None = None,
                 icon_color: str | None = None, parent=None):
        super().__init__(parent)
        self.setObjectName("toolRow")
        self.name = name
        self.kind = _tool_kind(name)
        self._icon_svg = icon_svg or _tool_icon(name)
        self._icon_color = icon_color
        self._open = False
        self._hover = False
        self._detail = ""
        self._args_needed = False
        self._script = ""            # run_command 交进去的脚本（stdin）；没有就是空串
        self._script_lang = ""       # 按命令认出的语言：python / javascript / ""（不着色）
        self._script_box = None
        self._script_label = None
        self._out_label = None
        self._lines = deque(maxlen=self._OUT_MAX_BLOCKS)
        self._out_lines = 0
        self._chunks = 0
        self._first_line = ""
        self._last_line = ""
        self.tone = ""               # "" 做完了 / bad 失败 / warn 已停止
        self.status_text = ""
        self._held = None            # 命令的第一段输出看着像失败：等结束了再定（见 _command_outcome）
        self._t0 = None
        self._clock_timer = None
        self._spinner = None
        self.duration = None         # 实时运行才有（秒）
        self._body = None            # 展开区：第一次展开才建
        self._args = None
        self._out = None
        self._fitted_width = -1
        self._images = []            # 这次看的图（截图、读图）的文件路径：行最右端各一张缩略图
        self._hook_rows = []         # 这次调用前后跑过的钩子（HookRow），挂在这一行下面
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        self.header = _RowHead(self)
        self.header.clicked.connect(self._on_head_clicked)
        h = QHBoxLayout(self.header)
        h.setContentsMargins(8, 0, 8, 0)
        h.setSpacing(8)
        self._hlay = h
        self._icon = QLabel()
        self._icon.setFixedSize(15, 15)
        h.addWidget(self._icon, 0, Qt.AlignVCenter)
        self._verb = QLabel(_tool_verb(name))
        self._verb.setProperty("mv", "toolVerb")
        h.addWidget(self._verb, 0, Qt.AlignVCenter)
        self._summary = _ElidedLabel()
        self._summary.setProperty("mv", "toolTarget")
        if self.kind == "edit":
            self._summary.setCursor(Qt.PointingHandCursor)
        self._summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        h.addWidget(self._summary, 1, Qt.AlignVCenter)
        # 下面几样大多数卡用不上，要用时才建（_ensure_*）：重画长会话时每张卡少建五个藏着的
        # 控件。头上的顺序：图标 · 动作 · 对象 ·「脚本 N 行」· 增删行数 · 状态 · 走秒 · 箭头；
        # 头下面：展开区 · 最新一行输出（运行中）· 改动的文件
        self._doc_path = ""          # 这次生成 / 修改的文档（办公文档工具做成了才有）
        self._doc_links = []         # 「打开」「在文件夹中显示」
        self._script_info = None     # 交了脚本的命令：命令后面一句浅色的「脚本 N 行」
        self._stats = None           # 改文件的增删行数
        self._clock = None           # 运行中 N 秒（实时运行超过 CLOCK_AFTER_S 才有）
        self._tail = None            # 运行中露最新一行输出
        self._files = None           # 命令运行期间项目里变了的文件：点文件名在文件面板里看差异
        self._status = QLabel()
        self._status.setProperty("mv", "toolStatus")
        self._status.setVisible(False)
        h.addWidget(self._status, 0, Qt.AlignVCenter)
        self._chev = QLabel()
        self._chev.setFixedSize(12, 12)
        self._chev.setVisible(False)
        h.addWidget(self._chev, 0, Qt.AlignVCenter)
        v.addWidget(self.header)

        self._paint_icon()
        self.set_body(code_text)

    # 线上节点对齐这一行的中线
    def header_center(self, _w=None) -> int:
        return max(14, self.header.height() // 2)

    def node_tone(self) -> str:
        return "bad" if self.tone == "bad" else ""

    def stands_alone(self) -> bool:
        """单独一行、不进组：改文件的，和生成 / 修改办公文档的。"""
        return self.kind == "edit" or self.name in _DOC_TOOLS

    def units(self) -> int:
        """组头计数用：一次读多个文件按文件数算。"""
        if self.name == "读取多个文件":
            return max(1, len([p for p in self._detail.split("、") if p.strip()]))
        return 1

    # ── 内容 ──
    def set_body(self, code_text: str):
        """工具参数（tool_detail）到位：行里放一行摘要，多行参数留到展开后看。

        交了脚本的命令（streaming.SCRIPT_MARK 隔开命令和脚本）：头上写命令 +「脚本 N 行」，
        展开后脚本进框、按语言着色，不再把命令和脚本拼成一段按 JSON 规则上色。"""
        from ..streaming import SCRIPT_MARK
        detail = (code_text or "").strip()
        cmd, mark, script = detail.partition(SCRIPT_MARK)
        self._script = script.strip("\n") if mark else ""
        self._detail = cmd.strip() if mark else detail
        self._script_lang = _script_language(self._detail) if self._script else ""
        self._summary.set_full(_one_line(self._detail))
        self._args_needed = "\n" in self._detail
        self._sync_script_info()
        if self._args is not None and self._args_needed:
            self._args.setText(highlight_json(self._detail))
        if self._body is not None and self._script:
            self._ensure_script_widgets()
            self._fill_script()
        self._sync()

    # ── 用到才建的几样 ──
    def _header_label(self, mv: str, before: QWidget) -> QLabel:
        lbl = QLabel()
        lbl.setProperty("mv", mv)
        self._hlay.insertWidget(self._hlay.indexOf(before), lbl, 0, Qt.AlignVCenter)
        return lbl

    def _ensure_script_info(self) -> QLabel:
        if self._script_info is None:
            self._script_info = self._header_label("toolScriptInfo", self._stats or self._status)
        return self._script_info

    def _ensure_stats(self) -> QLabel:
        if self._stats is None:
            self._stats = self._header_label("toolStats", self._status)
            self._stats.setTextFormat(Qt.RichText)
        return self._stats

    def _ensure_clock(self) -> QLabel:
        if self._clock is None:
            self._clock = self._header_label("toolClock", self._chev)
        return self._clock

    def _ensure_tail(self):
        if self._tail is None:
            self._tail = _ElidedLabel()
            self._tail.setObjectName("toolTail")
            lay = self.layout()
            # 展开区（有的话）在头和它之间，改动的文件在它下面
            lay.insertWidget(lay.indexOf(self._files) if self._files is not None else lay.count(),
                             self._tail)
        return self._tail

    def _ensure_files(self) -> QLabel:
        if self._files is None:
            self._files = QLabel()
            self._files.setObjectName("toolFiles")
            self._files.setTextFormat(Qt.RichText)
            self._files.setWordWrap(True)
            self._files.linkActivated.connect(self.file_clicked)
            self.layout().addWidget(self._files)
        return self._files

    def _sync_script_info(self):
        has = bool(self._script)
        if not has and self._script_info is None:
            return                   # 没交脚本：对象占满剩下的宽度（建卡时就是这样摆的）
        n = len(self._script.splitlines()) if has else 0
        info = self._ensure_script_info()
        info.setText(f"脚本 {n} 行" if has else "")
        info.setVisible(has)
        # 有脚本时命令按自己的宽度占位（放不下才省略），「脚本 N 行」紧跟在后面，剩下的空着
        self._summary.setSizePolicy(QSizePolicy.Preferred if has else QSizePolicy.Ignored,
                                    QSizePolicy.Fixed)
        self._hlay.setStretchFactor(self._summary, 0 if has else 1)
        self._hlay.setStretchFactor(info, 1 if has else 0)

    def script_text(self) -> str:
        return self._script

    def set_stats(self, text: str):
        """改文件的增删行数（tool_stat）：+N 绿、−M 红，其余（「48 行」）灰。"""
        parts = []
        for tok in (text or "").split():
            color = _P["ok"] if tok.startswith("+") else _P["bad"] if tok.startswith("−") else _P["muted"]
            parts.append(f'<span style="color:{color}">{_esc(tok)}</span>')
        if not parts and self._stats is None:
            return
        stats = self._ensure_stats()
        stats.setText("&nbsp;".join(parts))
        stats.setVisible(bool(parts))

    def append_output(self, text: str):
        """工具输出（流式命令逐行来，其余工具一次来）：存成文字；展开着就同时进输出框。"""
        raw = text or ""
        if not raw.strip():
            return
        if self.name in _COMMAND_TOOLS:
            self._command_outcome(raw)
        else:
            tone, label = _tool_outcome(raw)
            if tone and (self.tone != "bad" or tone == "bad"):
                self.tone, self.status_text = ("" if tone == "ok" else tone), label
        chunk = strip_leading_emoji(raw).strip("\n")
        new_lines = chunk.split("\n")
        if self.name in _DOC_TOOLS and not self._doc_path:
            done = _DOC_DONE_RE.match(new_lines[0].strip())
            if done:
                self._add_doc_links(done.group(1))
        self._lines.extend(new_lines)
        if self._out is not None:
            cur = self._out.textCursor()
            cur.movePosition(QTextCursor.End)
            if self._out_lines:
                cur.insertText("\n")
            cur.insertText(chunk)
        lines = [ln.strip() for ln in new_lines if ln.strip()]
        self._out_lines += len(lines)
        self._chunks += 1
        if lines:
            self._first_line = self._first_line or lines[0]
            self._last_line = lines[-1]
        self._sync()
        self.state_changed.emit()

    def _add_doc_links(self, path: str):
        """文档做成了：行尾给「在右侧查看」（预览）、「打开」（默认程序）和「在文件夹中显示」。
        重画历史时也给，点的时候再看文件还在不在。"""
        self._doc_path = path
        for text, action in (("在右侧查看", self.file_clicked.emit), ("打开", open_with_default_app),
                             ("在文件夹中显示", reveal_in_folder)):
            btn = QPushButton(text)
            btn.setProperty("mv", "flat")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setToolTip(path)
            btn.clicked.connect(lambda _=False, act=action: self._use_doc(act))
            self._hlay.insertWidget(self._hlay.indexOf(self._status), btn, 0, Qt.AlignVCenter)
            self._doc_links.append(btn)

    def _use_doc(self, action):
        if os.path.isfile(self._doc_path):
            action(self._doc_path)
            return
        self.status_text, self.tone = "文件已经不在了", "warn"
        self._sync()

    def doc_links(self) -> list:
        return list(self._doc_links)

    def _command_outcome(self, raw: str):
        """命令的输出是逐行推来的，成败以最后那行退出码为准。

        输出里有一行以 ❌ /「登录失败:」开头不算失败——那是命令自己打印的（复审 V5：退出码 0 的命令
        被标成红色「失败」，重开会话又不标）。只有一段、又没有退出码的才看开头：命令被拒绝、
        被钩子拦下、没跑起来时就是这样。"""
        first = raw.strip()
        last = first.splitlines()[-1].strip()
        if last.startswith("✓ 退出码") or (not self._chunks and first.startswith("退出码")):
            tone, label = _tool_outcome(last if last.startswith("✓ 退出码") else first.splitlines()[0])
        elif first.startswith("⏹"):
            tone, label = _tool_outcome(first)
        elif not self._chunks:
            tone, label = _tool_outcome(first)
            if self.is_running():
                self._held = (tone, label) if tone else None
                return
        elif self._held is None and self._chunks == 1 and self.tone:
            tone, label = "ok", ""           # 第一段是命令自己的输出，后面还有：撤掉刚才的判断
        else:
            self._held = None
            return
        self._held = None
        if tone:
            self.tone, self.status_text = ("" if tone == "ok" else tone), label

    def set_changed_files(self, paths: list):
        """列出这条命令运行期间变了的文件：前几个是可点的文件名，全部的在悬停提示里。"""
        paths = [p for p in paths if p]
        if not paths:
            return
        links = "、".join(
            f'<a href="{_esc(p)}" style="color:{_P["indigo"]}; text-decoration:none;">'
            f'{_esc(p.rsplit("/", 1)[-1])}</a>'
            for p in paths[:self._FILES_MAX_LINKS])
        more = f" 等 {len(paths)} 个" if len(paths) > self._FILES_MAX_LINKS else ""
        files = self._ensure_files()
        files.setText(f"改动了 {len(paths)} 个文件：{links}{more}")
        files.setToolTip("<p>这条命令运行期间项目里变了的文件（点文件名看差异）：<br>"
                         + "<br>".join(_esc(p) for p in paths) + "</p>")
        files.setVisible(True)

    def add_hook_row(self, view: dict):
        """钩子在这次调用前后跑了一次：挂在这一行下面。执行命令前被拦下时这一行也标「被钩子拦下」。"""
        row = HookRow(view, nested=True)
        self.layout().addWidget(row)
        self._hook_rows.append(row)
        if view.get("failed") and view.get("event") in _HOOK_BLOCKS_TOOL:
            self.tone, self.status_text = "bad", "被钩子拦下"
            self._sync()
            self.state_changed.emit()
        return row

    def hook_rows(self) -> list:
        return list(self._hook_rows)

    def changed_files_text(self) -> str:
        files = self._files
        return files.text() if files is not None and files.isVisibleTo(self) else ""

    def output_text(self) -> str:
        return "\n".join(self._lines)

    def add_image(self, path: str):
        """这次看的图（截图、读图）：这一行最右端露一张缩略图，点了看原图；读不了的图不显示。"""
        thumb = _Thumb(path)
        if not thumb.ok:
            thumb.deleteLater()
            return
        thumb.clicked.connect(self.image_clicked)
        self._hlay.addWidget(thumb, 0, Qt.AlignVCenter)
        self._images.append(path)

    def images(self) -> list:
        return list(self._images)

    # ── 走秒 ──
    def start_clock(self):
        """工具开始执行（只有实时运行才走秒，重绘历史不走）。"""
        self._t0 = time.monotonic()
        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._tick_clock)
        self._clock_timer.start(1000)

    def stop_clock(self):
        """工具结束或用户停止：去掉转圈和走秒（总用时算进组头）。"""
        if self._clock_timer is None:
            return
        self._clock_timer.stop()
        self._clock_timer = None
        self.duration = time.monotonic() - self._t0
        if self._held is not None:           # 从头到尾就这一段、没有退出码：是没跑起来
            (self.tone, self.status_text), self._held = self._held, None
        if self._spinner is not None:
            self._spinner.setParent(None)
            self._spinner.deleteLater()
            self._spinner = None
            self._icon.setVisible(True)
        if self._clock is not None:
            self._clock.setVisible(False)
        self._sync()
        self.state_changed.emit()

    def is_running(self) -> bool:
        return self._clock_timer is not None

    def clock_text(self) -> str:
        clock = self._clock
        return "" if clock is None or clock.isHidden() else clock.text()

    def _tick_clock(self):
        secs = time.monotonic() - self._t0
        if secs < self.CLOCK_AFTER_S:
            return
        if self._spinner is None:
            from .widgets import LoadingSpinner
            self._spinner = LoadingSpinner(size=14, color=_P["indigo"])
            self._hlay.insertWidget(self._hlay.indexOf(self._icon), self._spinner, 0, Qt.AlignVCenter)
            self._icon.setVisible(False)
            self._ensure_clock().setVisible(True)
            self._sync()
        self._clock.setText(f"运行中 {_fmt_secs(secs)}")

    # ── 展开 ──
    def is_open(self) -> bool:
        return self._open

    def _expandable(self) -> bool:
        return self._out_lines > 0 or self._args_needed or bool(self._script)

    def toggle(self):
        if not self._expandable():
            return
        _hold_scroll(self)
        self._open = not self._open
        if self._open and self._body is None:
            self._build_body()
        self._sync()
        _settle_layout(self)

    def _on_head_clicked(self, pos):
        # 改文件那一行：点文件名看差异（只有一个路径时；「a → b」这种不是一个文件）
        target = self._summary.full()
        if (self.kind == "edit" and target and "→" not in target
                and self._summary.geometry().contains(pos)):
            self.file_clicked.emit(target)
            return
        self.toggle()

    def _set_hover(self, on):
        self._hover = on
        self._sync_chevron()

    def ensure_body(self):
        """展开区还没建就建好（保持当前的展开 / 收起状态）。搜索要搜到参数时用。"""
        if self._body is None:
            self._build_body()
            self._sync()

    def _build_body(self):
        """第一次展开才建：参数（多行时）+ 输出框。"""
        self._body = QWidget()
        bl = QVBoxLayout(self._body)
        bl.setContentsMargins(self._BODY_INDENT, 2, 0, 6)
        bl.setSpacing(6)
        self._args = QLabel()
        self._args.setWordWrap(True)
        self._args.setTextFormat(Qt.RichText)
        self._args.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._args.setObjectName("toolArgs")
        if self._args_needed:
            self._args.setText(highlight_json(self._detail))
        bl.addWidget(self._args)
        if self._script:
            self._ensure_script_widgets()
            self._fill_script()
        self._out = QPlainTextEdit()
        self._out.setObjectName("toolOut")
        self._out.setReadOnly(True)
        self._out.setFrameShape(QFrame.NoFrame)
        self._out.setFont(mono_font(12))
        self._out.setMaximumBlockCount(self._OUT_MAX_BLOCKS)
        self._out.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._out.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)   # 放得下时不出滚动条，见 _fit_output
        self._out.setPlainText("\n".join(self._lines))
        # 自动换行后的行数变了就重新定高：内容追加时文档会通知；展开后有了真实宽度、
        # 窗口变宽变窄时它不一定通知，所以输出框显示出来和宽度变化时也重算一次
        self._out.document().documentLayout().documentSizeChanged.connect(lambda _size: self._fit_output())
        self._out.installEventFilter(self)
        bl.addWidget(self._out)
        self.layout().insertWidget(1, self._body)

    def _make_box(self, name):
        box = QPlainTextEdit()
        box.setObjectName(name)
        box.setReadOnly(True)
        box.setFrameShape(QFrame.NoFrame)
        box.setFont(mono_font(12))
        box.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        box.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        box.document().documentLayout().documentSizeChanged.connect(
            lambda _size, b=box: self._fit_box(b))
        box.installEventFilter(self)
        return box

    def _ensure_script_widgets(self):
        """交了脚本才建：「脚本 · Python」+ 脚本框（和输出框同一个样式、行距，最多露 16 行），
        输出框上面相应标「输出」——两个框叠在一起时分得开。没交脚本的命令一个都不建
        （重画长会话时每张卡多建几个藏着的控件，正是早先「点开才建输出框」要省掉的）。"""
        if self._script_box is not None:
            return
        bl = self._body.layout()
        at = bl.indexOf(self._args) + 1
        self._script_label = QLabel()
        self._script_label.setProperty("mv", "toolBoxLabel")
        self._script_box = self._make_box("toolScript")
        self._out_label = QLabel("输出")
        self._out_label.setProperty("mv", "toolBoxLabel")
        for i, w in enumerate((self._script_label, self._script_box, self._out_label)):
            bl.insertWidget(at + i, w)

    def _fill_script(self):
        lang = {"python": "Python", "javascript": "JavaScript"}.get(self._script_lang, "")
        self._script_label.setText(f"脚本 · {lang}" if lang else "脚本")
        box = self._script_box
        box.setPlainText(self._script)
        box._hl = _ScriptHighlighter(box.document(), self._script, self._script_lang)

    def eventFilter(self, obj, event):
        if obj in (self._out, self._script_box) and obj is not None and (
                event.type() == QEvent.Show or (
                event.type() == QEvent.Resize and obj.width() != getattr(obj, "_fitted_w", -1))):
            # 等这一轮布局排完（换行按新宽度算好）再量；显示出来总要重量
            QTimer.singleShot(0, self, lambda b=obj: self._fit_box(b))
        return super().eventFilter(obj, event)

    def _fit_box(self, box):
        if box is self._out:
            self._fit_output()
        elif box is not None and box is self._script_box:
            self._fit_plain(box)

    def _fit_plain(self, box):
        """脚本框定高：同输出框（_fit_output），按换行后的行数，最多 _OUT_MAX_LINES 行，多了在框里滚。"""
        box._fitted_w = box.width()
        doc = box.document()
        lines = max(1, int(round(doc.size().height())))
        shown = min(lines, self._OUT_MAX_LINES)
        line_h = QFontMetricsF(box.font()).lineSpacing()
        # 余量 4 只给「全放得下」时防最后一行被切；要滚动时不留，不然框底露出下一行的上半截
        chrome = doc.documentMargin() * 2 + 8 + 2 + (0 if lines > self._OUT_MAX_LINES else 4)
        box.setFixedHeight((math.floor if lines > self._OUT_MAX_LINES else math.ceil)(shown * line_h + chrome))
        box.setVerticalScrollBarPolicy(
            Qt.ScrollBarAsNeeded if lines > self._OUT_MAX_LINES else Qt.ScrollBarAlwaysOff)

    def _fit_output(self):
        """输出框按【自动换行后】的行数定高，最多 _OUT_MAX_LINES 行；超过才出滚动条。

        QPlainTextEdit 的文档高度单位就是行（含换行折出来的行）。旧算法按段落数 × 行高 + 18：
        18 正好等于边框、内边距和文档边距之和，一点余量都没有，只有一行时也会溢出一两个像素，
        冒出一根矮到只剩两个箭头的滚动条；长行折行后更是直接被截。"""
        if self._out is None:
            return
        self._fitted_width = self._out._fitted_w = self._out.width()
        doc = self._out.document()
        lines = max(1, int(round(doc.size().height())))
        shown = min(lines, self._OUT_MAX_LINES)
        # 行高按小数算：高 DPI 下实际行高常是 14.3 这样的值，按整数乘十几行会差出几个像素
        line_h = QFontMetricsF(self._out.font()).lineSpacing()
        # 文档边距 + 上下内边距 + 边框 + 余量；余量只给「全放得下」时防最后一行被切，要滚动时
        # 不留——不然框底露出第 17 行的上半截
        scrolls = lines > self._OUT_MAX_LINES
        chrome = doc.documentMargin() * 2 + 8 + 2 + (0 if scrolls else 4)
        self._out.setFixedHeight((math.floor if scrolls else math.ceil)(shown * line_h + chrome))
        self._out.setVerticalScrollBarPolicy(
            Qt.ScrollBarAsNeeded if lines > self._OUT_MAX_LINES else Qt.ScrollBarAlwaysOff)
        if lines <= self._OUT_MAX_LINES:
            QTimer.singleShot(0, self, self._grow_if_cut)

    def _grow_if_cut(self):
        """核对一次：本该全部露出来却还有行在框外（滚动范围不为 0），就把差的几行补上。"""
        if self._out is None:
            return
        hidden = self._out.verticalScrollBar().maximum()
        if hidden > 0 and self._out.isVisible():
            line_h = QFontMetricsF(self._out.font()).lineSpacing()
            self._out.setFixedHeight(self._out.height() + math.ceil(hidden * line_h))

    # ── 外观 ──
    def _paint_icon(self):
        color = (self._icon_color if self._icon_color and not self.tone else
                 _P["bad"] if self.tone == "bad" else
                 _P["orange"] if self.tone == "warn" else
                 _P["indigo"] if self.kind == "edit" else _P["muted"])
        if color != getattr(self, "_icon_painted", None):
            self._icon_painted = color
            self._icon.setPixmap(_icon(self._icon_svg, color, 15))

    def _sync_chevron(self):
        show = self._expandable() and (self._open or self._hover)
        if show:
            svg = SVG_CHEVRON_UP if self._open else SVG_CHEVRON_DOWN
            if svg != getattr(self, "_chev_svg", None):
                self._chev_svg = svg
                self._chev.setPixmap(_icon(svg, _P["muted"], 12))
        self._chev.setVisible(show)

    def _sync(self):
        expandable = self._expandable()
        running = self._spinner is not None
        self._paint_icon()
        has_status = bool(self.tone and self.status_text) and not running
        self._status.setText(self.status_text if has_status else "")
        # 样式属性变了才重新套样式（unpolish / polish 不便宜：重画长会话时每张卡要 _sync 三次）
        _set_style_prop(self._status, "tone", self.tone)
        self._status.setVisible(has_status)
        if self._body is not None:
            self._body.setVisible(self._open and expandable)
            self._args.setVisible(self._open and self._args_needed)
            self._out.setVisible(self._open and self._out_lines > 0)
            if self._script_box is not None:
                has_script = bool(self._script)
                self._script_label.setVisible(self._open and has_script)
                self._script_box.setVisible(self._open and has_script)
                self._out_label.setVisible(self._open and has_script and self._out_lines > 0)
        # 运行中露最新一行输出；跑完收掉（结果看右边的状态，要看全文就展开）
        show_tail = running and self._out_lines > 0 and not self._open
        if show_tail:
            self._ensure_tail().set_full(self._last_line)
        if self._tail is not None:
            self._tail.setVisible(show_tail)
        if _set_prop(self, "open", "true" if self._open else "false"):
            self.header.style().unpolish(self.header)
            self.header.style().polish(self.header)
        self._sync_chevron()


_HOOK_HEADS = {
    "after_edit": "钩子", "before_command": "钩子", "before_finish": "完成前检查",
    "before_send": "发消息前的钩子", "after_turn": "一轮结束后的钩子",
    "PreToolUse": "调用工具前的钩子", "PostToolUse": "调用工具后的钩子",
    "UserPromptSubmit": "提交消息时的钩子", "SessionStart": "会话开始时的钩子",
    "SessionEnd": "会话结束时的钩子", "PreCompact": "压缩上下文前的钩子",
    "SubagentStart": "子 Agent 开始时的钩子", "SubagentStop": "子 Agent 结束前的钩子",
    "Stop": "回答结束前的钩子",
}
# 挂在工具行下面的钩子（调用前后跑的）；其中拦下了这次调用的，工具行也标「被钩子拦下」
_HOOK_ON_TOOL = ("after_edit", "before_command", "PreToolUse", "PostToolUse")
_HOOK_BLOCKS_TOOL = ("before_command", "PreToolUse")


def hook_row_view(text: str):
    """hook_row 那条消息（JSON）→ 一行的数据；坏的返回 None。"""
    try:
        from ..hooks import clean_views
        rows = clean_views([json.loads(text)])
    except Exception:
        return None
    return rows[0] if rows else None


class _HookHead(QFrame):
    """钩子那一行的头：有输出时整行可点（展开 / 收起）。"""
    clicked = Signal()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(e)


class HookRow(QFrame):
    """钩子跑了一次 = 一行小字（设计稿「钩子」①）：⚓ 钩子 · 名字 · 命令 · 状态。

    挂在对应的工具行下面（改完文件后 / 执行命令前），完成前检查单独一行。默认收着，点开看脚本
    输出（框最多 40 行高，多的在框里滚）；拦下 / 没通过的标红、默认展开——原因要一眼看到。"""

    OUT_MAX_LINES = 40

    def __init__(self, view: dict, nested: bool = False, parent=None):
        super().__init__(parent)
        self.view = view
        self.setObjectName("hookRow")
        self.setAttribute(Qt.WA_StyledBackground, True)
        failed = bool(view.get("failed"))
        self.setProperty("failed", "true" if failed else "false")
        v = QVBoxLayout(self)
        v.setContentsMargins(26 if nested else 0, 0, 0, 0)
        v.setSpacing(0)
        self.head = _HookHead()
        self.head.setObjectName("hookHead")
        self.head.setAttribute(Qt.WA_StyledBackground, True)
        self.head.setProperty("failed", self.property("failed"))
        self.head.setFixedHeight(26)
        h = QHBoxLayout(self.head)
        h.setContentsMargins(8, 0, 8, 0)
        h.setSpacing(7)
        icon = QLabel()
        icon.setFixedSize(13, 13)
        icon.setPixmap(_icon(SVG_ANCHOR, _P["bad"] if failed else _P["muted"], 13))
        h.addWidget(icon, 0, Qt.AlignVCenter)
        event = view.get("event", "")
        head = _HOOK_HEADS.get(event, "钩子")
        if failed and event in _HOOK_BLOCKS_TOOL:
            head = "钩子拦下"
        self.kind_label = QLabel(head)
        self.kind_label.setProperty("mv", "hookKind")
        h.addWidget(self.kind_label, 0, Qt.AlignVCenter)
        if view.get("name") and event != "before_finish":
            name = QLabel(view["name"])
            name.setTextFormat(Qt.PlainText)
            name.setProperty("mv", "hookName")
            h.addWidget(name, 0, Qt.AlignVCenter)
        cmd = _ElidedLabel()
        cmd.setProperty("mv", "hookCmd")
        cmd.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        cmd.set_full(view.get("cmd", ""))
        h.addWidget(cmd, 1, Qt.AlignVCenter)
        status = view.get("status", "")
        if view.get("note"):
            status += f" → {view['note']}"
        self.status_label = QLabel(status)
        self.status_label.setTextFormat(Qt.PlainText)
        self.status_label.setProperty("mv", "hookStatus")
        outcome = view.get("outcome")
        tone = "bad" if failed else ("ok" if outcome == "ok" else "warn")
        self.status_label.setProperty("tone", tone)
        h.addWidget(self.status_label, 0, Qt.AlignVCenter)
        v.addWidget(self.head)
        self._out = None
        self._open = False
        if (view.get("out") or "").strip():
            self.head.setCursor(Qt.PointingHandCursor)
            self.head.setToolTip("点开看脚本输出")
            self.head.clicked.connect(self.toggle)
            if failed:
                self.toggle()

    def output_text(self) -> str:
        return self.view.get("out") or ""

    def is_open(self) -> bool:
        return self._open

    def toggle(self):
        if not self.output_text().strip():
            return
        self._open = not self._open
        if self._open and self._out is None:
            box = QPlainTextEdit()
            box.setObjectName("hookOut")
            box.setReadOnly(True)
            box.setFrameShape(QFrame.NoFrame)
            box.setFont(mono_font(11))
            box.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            box.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            box.setPlainText(self.output_text())
            box.document().documentLayout().documentSizeChanged.connect(lambda _s: self._fit())
            box.installEventFilter(self)
            wrap = QWidget()
            wl = QVBoxLayout(wrap)
            wl.setContentsMargins(8, 2, 0, 4)
            wl.addWidget(box)
            self._out = box
            self._out_wrap = wrap
            self.layout().addWidget(wrap)
        if self._out is not None:
            self._out_wrap.setVisible(self._open)
            if self._open:
                self._fit()

    def eventFilter(self, obj, event):
        if obj is self._out and event.type() in (QEvent.Show, QEvent.Resize):
            QTimer.singleShot(0, self, self._fit)
        return super().eventFilter(obj, event)

    def _fit(self):
        box = self._out
        if box is None:
            return
        doc = box.document()
        lines = max(1, int(round(doc.size().height())))
        shown = min(lines, self.OUT_MAX_LINES)
        line_h = QFontMetricsF(box.font()).lineSpacing()
        scrolls = lines > self.OUT_MAX_LINES
        chrome = doc.documentMargin() * 2 + 8 + 2 + (0 if scrolls else 4)
        box.setFixedHeight((math.floor if scrolls else math.ceil)(shown * line_h + chrome))
        box.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded if scrolls else Qt.ScrollBarAlwaysOff)


class _GroupHead(QWidget):
    """组头：箭头 + 「读取了 3 个文件，运行了 2 条命令」+「· 1 条失败」+「· 41 秒」。"""
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("toolGroupHead")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setAttribute(Qt.WA_Hover, True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        h = QHBoxLayout(self)
        h.setContentsMargins(4, 0, 8, 0)
        h.setSpacing(6)
        self.chev = QLabel()
        self.chev.setFixedSize(12, 12)
        h.addWidget(self.chev, 0, Qt.AlignVCenter)
        self.summary = QLabel()
        self.summary.setProperty("mv", "groupSummary")
        h.addWidget(self.summary, 0, Qt.AlignVCenter)
        self.fail = QLabel()
        self.fail.setProperty("mv", "groupFail")
        h.addWidget(self.fail, 0, Qt.AlignVCenter)
        self.dur = QLabel()
        self.dur.setProperty("mv", "groupDur")
        h.addWidget(self.dur, 0, Qt.AlignVCenter)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(e)


class _ToolGroup(QWidget):
    """连续的工具调用（改文件的除外）收成一组。一两条直接平铺；第三条起出组头、可折叠。

    实时运行时组是展开的，看得到一条条在跑；这一组结束（后面来了正文 / 思考 / 改文件……）
    就收起。有失败的组不自动收，失败的那一行得看得到。重画历史时组直接按结束了处理。"""
    FLAT_MAX = 2
    _PHRASES = (("list", "列了 {} 个目录"), ("read", "读取了 {} 个文件"), ("search", "搜索了 {} 次"),
                ("cmd", "运行了 {} 条命令"), ("web", "查了 {} 次网页"),
                ("browser", "在浏览器里操作了 {} 次"))

    def __init__(self, live=False, parent=None):
        super().__init__(parent)
        self.rows = []
        self._live = live
        self._closed = not live
        self._user_open = None
        self._t0 = time.monotonic() if live else None
        self._t1 = None
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        self.head = _GroupHead(self)
        self.head.clicked.connect(self.toggle)
        self.head.setVisible(False)
        v.addWidget(self.head)
        self.rows_box = QWidget()
        self.rows_box.setObjectName("toolGroupRows")
        self.rows_box.setAttribute(Qt.WA_StyledBackground, True)
        self._rl = QVBoxLayout(self.rows_box)
        self._rl.setContentsMargins(0, 0, 0, 0)
        self._rl.setSpacing(2)
        v.addWidget(self.rows_box)

    def add_row(self, row):
        self.rows.append(row)
        self._rl.addWidget(row)
        row.state_changed.connect(self.refresh)
        self.refresh()

    def framed(self) -> bool:
        return len(self.rows) > self.FLAT_MAX

    def failed_count(self) -> int:
        return sum(r.tone == "bad" for r in self.rows)

    def node_tone(self) -> str:
        return "bad" if self.failed_count() else ""

    def header_center(self, _w=None) -> int:
        if self.framed():
            return self.head.height() // 2
        return self.rows[0].header_center() if self.rows else 14

    def is_open(self) -> bool:
        if self._user_open is not None:
            return self._user_open
        return (not self._closed) or self.failed_count() > 0

    def finish(self):
        """这一组结束了：后面来了别的块（正文、思考、改文件……）或这一轮跑完。
        （不叫 close：那是 QWidget 自己的方法，Qt 内部也会调。）"""
        if self._closed:
            return
        self._closed = True
        self._t1 = time.monotonic()
        self.refresh()

    def toggle(self):
        _hold_scroll(self)
        self._user_open = not self.is_open()
        self.refresh()
        _settle_layout(self)

    def summary_text(self) -> str:
        counts = {}
        for r in self.rows:
            counts[r.kind] = counts.get(r.kind, 0) + r.units()
        parts = [tpl.format(counts.pop(k)) for k, tpl in self._PHRASES if k in counts]
        other = sum(counts.values())
        if other:
            parts.append(f"调用了 {other} 次{'其他' if parts else ''}工具")
        return "，".join(parts)

    def refresh(self):
        framed = self.framed()
        self.head.setVisible(framed)
        open_ = self.is_open()
        if framed:
            self.head.chev.setPixmap(_icon(SVG_CHEVRON_DOWN if open_ else SVG_CHEVRON_RIGHT,
                                           _P["muted"], 12))
            self.head.summary.setText(self.summary_text())
            fails = self.failed_count()
            self.head.fail.setText(f"· {fails} 条失败" if fails else "")
            self.head.fail.setVisible(bool(fails))
            secs = None
            if self._closed and self._t0 is not None:
                secs = (self._t1 or time.monotonic()) - self._t0
            self.head.dur.setText(f"· {_fmt_secs(secs)}" if secs is not None and secs >= 1 else "")
            self.head.dur.setVisible(bool(self.head.dur.text()))
        self._rl.setContentsMargins(12 if framed else 0, 0, 0, 0)
        _set_style_prop(self.rows_box, "framed", "true" if framed else "false")
        self.rows_box.setVisible((not framed) or open_)
