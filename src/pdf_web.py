"""PDF 用浏览器排版：Markdown → HTML + CSS → Qt WebEngine（Chromium）打印成 PDF。

旧办法是 QTextDocument（doc_writers.build_pdf）：只认一小部分 CSS，排不出像样的版面，模型也控制不了样式。
这里用灵犀本来就带的 Chromium 内核排版，完整 CSS 都能用：默认一套文档样式，模型可以再给 CSS
（配合 Markdown 里直接写的 HTML 标签做版式），`@page` 的 size / margin 交给打印参数（Chromium 打印时
不认 CSS 里的页边距，实测按打印参数走）。

安全：页面里不跑 JS，除了本地文件和 data: 什么都不加载（网络图片、字体、样式一律拦下并在结果里说明）。

线程：WebEngine 只能在主线程用。工具在 worker 线程里调 build_pdf → 信号交给主线程的 _Printer →
worker 分片等结果（每 0.3 秒看一次停止标志，超时就放弃）。主线程自己调（测试）时开一个局部事件循环等。
浏览器排版用不了（没装 WebEngine、主线程没在跑事件循环、打印失败）就退回 QTextDocument，结果里说一句。

界面画在 Electron 外壳里时不走 Qt：交给外壳的内核排（`outside`，见 shell_print.py、electron/print.js），规矩一样。
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
import time

from . import pdf_pages
from .paths import logger

TIMEOUT_S = 60

DEFAULT_CSS = """
@page { size: A4; margin: 15mm 17mm; }
html { font-size: 10pt; }
body { margin: 0; color: #1f2328; line-height: 1.55;
       font-family: "Segoe UI", "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
       -webkit-print-color-adjust: exact; print-color-adjust: exact; }
h1, h2, h3, h4 { color: #111827; line-height: 1.3; break-after: avoid; }
h1 { font-size: 20pt; margin: 0 0 4pt; letter-spacing: 0.5pt; }
h2 { font-size: 12.5pt; color: #1d4e89; margin: 14pt 0 6pt; padding-bottom: 2pt; border-bottom: 1.2pt solid #1d4e89; }
h3 { font-size: 10.5pt; margin: 10pt 0 3pt; }
h4 { font-size: 10pt; margin: 8pt 0 2pt; }
p { margin: 3pt 0; }
ul, ol { margin: 3pt 0; padding-left: 15pt; }
li { margin: 1.5pt 0; }
li::marker { color: #1d4e89; }
strong { font-weight: 600; color: #111827; }
a { color: #1d4e89; text-decoration: none; }
table { border-collapse: collapse; width: 100%; margin: 6pt 0; font-size: 9.5pt; }
th, td { border: 0.6pt solid #c9ced6; padding: 4pt 6pt; text-align: left; vertical-align: top; }
th { background: #eef2f7; font-weight: 600; }
tr, img, pre, blockquote { break-inside: avoid; }
code { font-family: "Cascadia Mono", Consolas, monospace; font-size: 9pt; background: #f3f4f6;
       padding: 0 2.5pt; border-radius: 2.5pt; }
pre { background: #f6f8fa; border: 0.6pt solid #e1e4e8; border-radius: 4pt; padding: 6pt 8pt;
      font-size: 8.8pt; line-height: 1.45; white-space: pre-wrap; word-break: break-all; }
pre code { background: none; padding: 0; }
blockquote { margin: 6pt 0; padding: 2pt 10pt; border-left: 3pt solid #c8d3df; color: #4b5563; }
img { max-width: 100%; }
hr { border: none; border-top: 0.6pt solid #d0d7de; margin: 10pt 0; }
.page-break { break-before: page; }
"""

# ── @page → 纸张与页边距 ──────────────────────────────

_PAGE_SIZES = {"a3": "A3", "a4": "A4", "a5": "A5", "b5": "B5", "letter": "Letter", "legal": "Legal"}
_PAPER_MM = {"A3": (297, 420), "A4": (210, 297), "A5": (148, 210), "B5": (176, 250), "Letter": (215.9, 279.4), "Legal": (215.9, 355.6)}
_UNIT_MM = {"mm": 1.0, "cm": 10.0, "in": 25.4, "pt": 25.4 / 72, "px": 25.4 / 96}


def _length_mm(token: str):
    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)(mm|cm|in|pt|px)?", token.strip().lower())
    if not m:
        return None
    value = float(m.group(1))
    if m.group(2) is None:
        return 0.0 if value == 0 else None        # 只有 0 可以不写单位
    return max(0.0, value * _UNIT_MM[m.group(2)])


def page_setup(css: str) -> dict:
    """从 CSS 的 @page 里取纸张、方向、页边距（后写的覆盖先写的）。

    返回 {"size": "A4", "landscape": False, "margins_mm": (上, 右, 下, 左)}。认不出的写法忽略，保持前面的值。
    """
    setup = {"size": "A4", "landscape": False, "margins_mm": (15.0, 17.0, 15.0, 17.0)}
    css = re.sub(r"/\*.*?\*/", "", css or "", flags=re.S)
    for block in re.findall(r"@page\s*(?::[\w-]+\s*)?\{([^}]*)\}", css):
        for decl in block.split(";"):
            if ":" not in decl:
                continue
            name, value = (s.strip().lower() for s in decl.split(":", 1))
            value = value.replace("!important", "").strip()
            if name == "size":
                for word in value.split():
                    if word in _PAGE_SIZES:
                        setup["size"] = _PAGE_SIZES[word]
                    elif word in ("landscape", "portrait"):
                        setup["landscape"] = word == "landscape"
            elif name == "margin":
                parts = [_length_mm(t) for t in value.split()]
                if not parts or len(parts) > 4 or any(p is None for p in parts):
                    continue
                if len(parts) == 1:
                    parts *= 4
                elif len(parts) == 2:
                    parts = [parts[0], parts[1], parts[0], parts[1]]
                elif len(parts) == 3:
                    parts = [parts[0], parts[1], parts[2], parts[1]]
                setup["margins_mm"] = tuple(parts)
            elif name.startswith("margin-") and name[7:] in ("top", "right", "bottom", "left"):
                mm = _length_mm(value)
                if mm is not None:
                    i = ("top", "right", "bottom", "left").index(name[7:])
                    margins = list(setup["margins_mm"])
                    margins[i] = mm
                    setup["margins_mm"] = tuple(margins)
    return setup


# ── Markdown → 完整 HTML ──────────────────────────────

def _file_url(path: str) -> str:
    """本地路径 → 百分号编码好的 file:// 地址（中文、空格都编码，放进 HTML 属性里不出岔子）。"""
    from PySide6.QtCore import QUrl
    return bytes(QUrl.fromLocalFile(os.path.abspath(path)).toEncoded()).decode("ascii")


def build_html(md: str, resolve_image, css: str, base_dir: str, warnings_out: list) -> str:
    """单独一行的 --- 分页；本地图片换成 file:// 地址，网络图片不加载（说一句）。"""
    import html as _html
    import markdown
    from .doc_writers import split_slides

    def to_html(chunk):
        return markdown.markdown(chunk, extensions=["tables", "fenced_code", "sane_lists", "md_in_html"])

    body = '\n<div class="page-break"></div>\n'.join(to_html(c) for c in split_slides(md))

    def fix_img(m):
        src = _html.unescape(m.group(2))
        path = resolve_image(src)
        if not (path and os.path.isfile(path)):
            if not src.startswith(("http://", "https://", "data:")):
                warnings_out.append(f"图片 {src} 找不到")
            return f"<span>[图：{_html.escape(src)}]</span>"
        return m.group(1) + _file_url(path) + m.group(3)

    body = re.sub(r'(<img\b[^>]*?\bsrc=")([^"]*)("[^>]*>)', fix_img, body)
    base = _file_url(base_dir or ".").rstrip("/") + "/"     # 目录要以 / 结尾，相对地址才按它解析
    return ("<!doctype html><html><head><meta charset=\"utf-8\">"
            f"<base href=\"{base}\"><style>{DEFAULT_CSS}</style><style>{css or ''}</style>"
            f"</head><body>{body}</body></html>")


# ── 主线程打印器 ──────────────────────────────────────

_printer = None
_printer_lock = threading.Lock()


def _make_printer():
    from PySide6.QtCore import QObject, QTimer, QUrl, Signal
    from PySide6.QtWebEngineCore import (QWebEnginePage, QWebEngineProfile, QWebEngineSettings,
                                         QWebEngineUrlRequestInterceptor)

    class _LocalOnly(QWebEngineUrlRequestInterceptor):
        """只放行本地文件和 data:。拦下的记下来告诉调用方（在 WebEngine 的 IO 线程里调）。"""

        def __init__(self, parent=None):
            super().__init__(parent)
            self.blocked = []

        def interceptRequest(self, info):
            url = info.requestUrl()
            if url.scheme() not in ("file", "data"):
                self.blocked.append(url.toString()[:120])
                info.block(True)

    class _Printer(QObject):
        request = Signal(object)

        def __init__(self):
            super().__init__()
            self._profile = None
            self._interceptor = None
            self.request.connect(self._handle)

        def _ensure_profile(self):
            if self._profile is None:
                self._profile = QWebEngineProfile(self)          # 不带名字 = 不落盘（off-the-record）
                self._interceptor = _LocalOnly(self)
                self._profile.setUrlRequestInterceptor(self._interceptor)
            return self._profile

        def _handle(self, req):
            tmpdir = None
            try:
                profile = self._ensure_profile()
                self._interceptor.blocked = []
                tmpdir = tempfile.mkdtemp(prefix="lingxi_pdf_")
                html_path = os.path.join(tmpdir, "doc.html")
                with open(html_path, "w", encoding="utf-8") as f:
                    f.write(req["html"])
                page = QWebEnginePage(profile, self)
                s = page.settings()
                s.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, False)
                # 网络请求交给拦截器拦（拦下的能记下来告诉模型）；这里关掉的话请求在渲染进程里就没了，没法说明
                s.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True)
                s.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)
            except Exception as e:
                self._finish(req, None, tmpdir, error=f"{type(e).__name__}: {e}")
                return
            timer = QTimer(page)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda: self._finish(req, page, tmpdir, error="排版超时"))
            timer.start(int(req["timeout"] * 1000))

            def printed(data):
                self._finish(req, page, tmpdir, data=bytes(data))

            def loaded(ok):
                if req.get("done"):
                    return
                if not ok:
                    self._finish(req, page, tmpdir, error="页面加载失败")
                    return
                try:
                    page.printToPdf(printed, req["layout"])
                except Exception as e:
                    self._finish(req, page, tmpdir, error=f"{type(e).__name__}: {e}")

            page.loadFinished.connect(loaded)
            page.load(QUrl.fromLocalFile(html_path))

        def _finish(self, req, page, tmpdir, data=None, error=""):
            if req.get("done"):
                return
            req["done"] = True
            result = {"blocked": list(self._interceptor.blocked) if self._interceptor else []}
            if error or not data:
                result["error"] = error or "打印出来是空的"
            else:
                result["pdf"] = data
                result["pages"] = pdf_pages.page_count(data)
            req["holder"]["result"] = result
            req["ev"].set()
            if page is not None:
                page.deleteLater()
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)

    return _Printer()


def _get_printer(app):
    global _printer
    with _printer_lock:
        if _printer is None:
            p = _make_printer()
            p.moveToThread(app.thread())
            _printer = p
        return _printer


def _layout(setup):
    from PySide6.QtCore import QMarginsF
    from PySide6.QtGui import QPageLayout, QPageSize
    size = getattr(QPageSize.PageSizeId, setup["size"])
    top, right, bottom, left = setup["margins_mm"]
    orient = QPageLayout.Orientation.Landscape if setup["landscape"] else QPageLayout.Orientation.Portrait
    return QPageLayout(QPageSize(size), orient, QMarginsF(left, top, right, bottom), QPageLayout.Unit.Millimeter)


class _Stopped(Exception):
    pass


# 界面画在外壳里时由它给（shell_print.ShellPrinter）：outside(html, setup, 秒, 停了没有) → 同 render 的返回，停了是 None
outside = None


def render(html: str, setup: dict, timeout: float = TIMEOUT_S) -> dict:
    """在主线程把 HTML 打印成 PDF。返回 {"pdf", "pages", "blocked"} 或 {"error", "blocked"}。"""
    from . import state
    if outside is not None:
        got = outside(html, setup | {"paper_mm": _PAPER_MM[setup["size"]]}, timeout, lambda: state.stop_flag)
        if got is None:
            raise _Stopped()
        return got
    from PySide6.QtCore import QCoreApplication, QEventLoop
    app = QCoreApplication.instance()
    if app is None or not hasattr(app, "thread"):
        return {"error": "没有 Qt 应用", "blocked": []}
    import PySide6.QtWebEngineCore  # noqa: F401  没装 WebEngine 就在这里报 ImportError
    printer = _get_printer(app)
    holder, ev = {}, threading.Event()
    req = {"html": html, "layout": _layout(setup), "timeout": timeout, "holder": holder, "ev": ev}
    if threading.current_thread() is threading.main_thread():
        loop = QEventLoop()
        printer.request.emit(req)               # 同线程：直接调到 _handle
        deadline = time.time() + timeout + 5
        while not ev.is_set() and time.time() < deadline:
            loop.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 100)
    else:
        printer.request.emit(req)               # 跨线程：排队到主线程
        deadline = time.time() + timeout + 5
        while not ev.wait(0.3):
            if state.stop_flag:
                raise _Stopped()
            if time.time() > deadline:
                break
    return holder.get("result") or {"error": "主线程没有回应（事件循环没在跑？）", "blocked": []}


# ── 对外入口 ──────────────────────────────────────────

def build_pdf(md: str, resolve_image, css: str = "", base_dir: str = "") -> tuple:
    """Markdown（+ 可选 CSS）→ PDF 字节。返回 (bytes, 说明行)。浏览器排版用不了时退回 QTextDocument。"""
    from .doc_writers import DocError
    from .doc_writers import build_pdf as build_pdf_plain
    if not (md or "").strip():
        raise DocError("content 是空的")
    warnings_out = []
    reason = ""
    try:
        html = build_html(md, resolve_image, css, base_dir, warnings_out)
        result = render(html, page_setup(DEFAULT_CSS + "\n" + (css or "")))
    except _Stopped:
        raise DocError("已停止：用户停止了生成") from None
    except ImportError as e:
        result, reason = {}, f"没装 Qt WebEngine（{e}）"
    except Exception as e:
        logger.warning(f"浏览器排版 PDF 失败，退回简易排版: {type(e).__name__}: {e}")
        result, reason = {}, f"{type(e).__name__}: {e}"
    if result.get("pdf"):
        notes = [f"共 {result.get('pages') or '?'} 页"]
        blocked = result.get("blocked") or []
        if blocked:
            notes.append(f"网络资源不加载，这些没有用上：{', '.join(blocked[:5])}"
                         + ("…" if len(blocked) > 5 else "") + "（图片先存到本地再引用）")
        return result["pdf"], notes + warnings_out
    reason = reason or result.get("error", "未知原因")
    if outside is not None:
        raise DocError(f"PDF 没排成：{reason}")          # 外壳里的 Qt 一个字体都没有，简易排版也做不了
    logger.info(f"PDF 退回简易排版：{reason}")
    data, notes = build_pdf_plain(md, resolve_image)
    extra = ["浏览器排版用不了（" + reason + "），用了简易排版：CSS 和 HTML 版式没有生效"]
    return data, notes + extra
