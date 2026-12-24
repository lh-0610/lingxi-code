"""一份文档的预览：什么时候转、转哪一次算数、停在哪一页、放多大、上面写什么。画页面、开线程、量控件归界面。

- 一次只转一个：转的时候文件又变了，等这一次回来再转最新的，连着改好几次只转最后那次。
- 露在外面时每秒看一眼文件的时间和大小（`check`），变了、再等一秒没有接着变才转；藏着的时候不看，露出来（`shown`）再补。
- 「改动」切过去才算，文件变了重新算；转页面的时候也能先看它。
- 文件不在了、转不出来，写清楚原因；文件又变了就再试。
"""
import os
from typing import Callable

from .. import doc_convert
from ..doc_formats import OLD_FORMATS

# 这些走预览；老格式由 doc_convert 先转成新格式
PREVIEW_EXTS = frozenset({".pdf", ".docx", ".pptx", ".xlsx", ".xlsm", *OLD_FORMATS})
POLL_MS = 1000                                   # 多久看一眼文件变没变
ZOOM_STEP, ZOOM_MIN, ZOOM_MAX = 1.25, 0.25, 5.0
_ARROWS_FROM, _PERCENT_FROM = 400, 340           # 窄了先让出翻页箭头（滚动也能翻），再让缩放比例


def is_previewable(path: str) -> bool:
    return os.path.splitext(path or "")[1].lower() in PREVIEW_EXTS


def signature(path):
    """文件的时间和大小；不在了返回 None。"""
    try:
        st = os.stat(path)
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def convert(path):
    """后台线程里：转换，把 PDF 读进内存（不占着缓存里的文件）。返回 (转换结果, PDF 的字节)。"""
    made = doc_convert.convert(path)
    if not made.pdf:
        return made, b""
    with open(made.pdf, "rb") as f:
        return made, f.read()


class DocDesk:
    """start(kind) 在后台做一件事（"pages" 转页面 / "changes" 对比），返回这一次的编号；做完把编号和结果（或异常）交给 done。"""

    def __init__(self, path: str, start: Callable[[str], int]):
        self.path = path
        self._start = start
        self._fresh = None               # 刚转好、还没打开的
        self.made = None                 # 现在看着的转换结果；None 就是没有页面可看，message 里写着为什么
        self.total = 0
        self.page = 1                    # 正看着第几页，界面滚到哪报到哪
        self.zoom = None                 # 放大多少；None 是适合宽度
        self.changes_open = False        # 看的是「改动」
        self.rows = []                   # 「改动」的逐行内容
        self.message, self.busy, self.can_open = "", False, False
        self.pages_ticket = self.changes_ticket = 0
        self._shown_sig = None           # 看着的（或正在转的）是文件的哪个版本
        self._last_sig = None            # 上一眼看到的版本：连着两眼一样才算改完了
        self._changes_sig = None         # 「改动」是按哪个版本算的

    # ── 什么时候转 ──

    def shown(self):
        """露出来了。"""
        if signature(self.path) != self._shown_sig or (self.made is None and not self.pages_ticket):
            self.refresh()
        self.compare()

    def check(self):
        """露着的时候每秒一次。"""
        sig = signature(self.path)
        settled, self._last_sig = sig == self._last_sig, sig
        if sig != self._shown_sig and settled:
            self.refresh()
        self.compare()

    def refresh(self):
        """按文件现在的样子重新转；上一次还没转完就等它。"""
        if self.pages_ticket:
            return
        self._shown_sig = self._last_sig = signature(self.path)
        if self._shown_sig is None:
            self._say("文件不在了（被删掉、移走或改了名）", can_open=False)
            return
        self.pages_ticket = self._start("pages")
        if self.made is None:
            self._say("正在转换…\n这时可以先看「改动」", busy=True, can_open=False)

    def compare(self):
        """正看着「改动」、而且文件变过：（重新）对比。"""
        if not self.changes_open or self.changes_ticket:
            return
        sig = (signature(self.path),)
        if sig == self._changes_sig:
            return
        if self._changes_sig is None:
            self.rows = [(None, "note", "正在对比…")]
        self._changes_sig = sig
        self.changes_ticket = self._start("changes")

    # ── 做完了 ──

    def compared(self, ticket, result) -> bool:
        """「改动」算好了。不是等着的那一次就不要，返回 False。"""
        if ticket != self.changes_ticket:
            return False
        self.changes_ticket = 0
        self.rows = [(None, "note", f"对比失败：{result}")] if isinstance(result, Exception) else result
        self.compare()                   # 算的时候文件又变了
        return True

    def converted(self, ticket, result):
        """转好了。返回要打开的 PDF（界面打开以后叫 opened）；没有页面可看、或者不是等着的那一次返回 None。"""
        if ticket != self.pages_ticket:
            return None
        self.pages_ticket = 0
        if isinstance(result, Exception):
            self._say(str(result) if isinstance(result, doc_convert.ConvertError) else f"预览失败：{result}",
                      can_open=signature(self.path) is not None)
            return None
        self._fresh, data = result
        if not data:
            self._say("\n".join(self._fresh.notes) or "没有页面可看")
            return None
        return data

    def opened(self, total: int, *, locked=False) -> int | None:
        """PDF 打开了，一共 total 页（打不开是 0）。返回要翻到第几页；None 是留在原处。"""
        if not total:
            self._say("这份 PDF 设了打开密码，看不了" if locked else "PDF 打不开，可能已损坏")
            return None
        first, was = self.made is None, self.total
        self.made, self.total, self.message, self.busy = self._fresh, total, "", False
        if first:
            self.page = 1
        self.page = min(self.page, total)
        return None if first or total == was else self.page

    def _say(self, text, *, busy=False, can_open=True):
        """没有页面可看，那一栏换成一句话。"""
        self.made, self.message, self.busy, self.can_open = None, text, busy, can_open

    # ── 翻页、缩放 ──

    def has_page(self, page) -> bool:
        return self.made is not None and 1 <= page <= self.total

    def zoom_by(self, ratio, scale):
        """接着现在的大小放大或缩小，不是从 100% 跳。scale：适合宽度时实际是多大。"""
        self.zoom = max(ZOOM_MIN, min(ZOOM_MAX, (scale if self.zoom is None else self.zoom) * ratio))

    # ── 写什么 ──

    def note(self) -> str:
        """谁排的版、哪张工作表、去掉了什么。没有页面时是空的。"""
        made = self.made
        if made is None:
            return ""
        parts = []
        if made.engine:
            parts.append(f"由 {made.engine} 排版" + ("，和用 Office 打开可能有出入" if made.engine == "LibreOffice" else ""))
        sheet = made.page_sheets[self.page - 1] if len(made.page_sheets) >= self.page else ""
        if sheet:
            parts.insert(0, f"工作表「{sheet}」")
        if made.removed:
            parts.append(f"去掉了 {made.removed} 处外部引用（远程模板、链接的图片或数据），和原样可能有出入")
        parts += [n for n in made.notes if "#### " not in n]          # 写给模型的核对说明不放这里
        if self.pages_ticket:
            parts.append("文件变了，正在更新…")
        return " · ".join(parts)

    def describe(self, width) -> dict:
        """顶上那一行和说明。width：预览多宽。"""
        on = self.made is not None and not self.changes_open
        return {
            "changes": self.changes_open, "tools": on, "page": f"{self.page} / {self.total} 页",
            "arrows": on and width >= _ARROWS_FROM and self.total > 1, "prev": self.page > 1, "next": self.page < self.total,
            "percent": on and width >= _PERCENT_FROM, "zoom": "适合宽度" if self.zoom is None else f"{round(self.zoom * 100)}%",
            "note": "" if self.changes_open else self.note(),
            "message": self.message, "busy": self.busy, "can_open": self.can_open,
        }
