"""文档看一眼：把 Word / PPT / Excel 转成 PDF、把 PDF 渲染成图。read_image 用它给模型看成品的样子。

按这个顺序找能用的（用户 2026-12-16 定的）：PDF 不用转 → 本机 Office（看不见的实例，office_host）→ LibreOffice
兜底（灵犀自己的一份配置，和用户开着的互不影响）→ 都没有就如实说转不了。**结果里一定带「是谁排的版」**：
LibreOffice 和 Word 的换行、分页实测不一样，不说清楚的话模型会把近似当成品。

- 不动原文件：内容读进来写成临时副本，只读打开，关宏。副本里指向外面的引用先去掉，有取外部数据公式的
  表格根本不打开（doc_sanitize）。
- 表格另外核对数值、出错的格、显示成 #### 的格（sheet_check），只有本机 Excel 做得了。
- 按文件内容缓存，最多 KEEP 份，记着是谁排的版：后来装上 Office，就不再用 LibreOffice 的旧结果。
- 能停止；超过 TIMEOUT_S 放弃。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field

from . import office_host
from .doc_formats import OLD_FORMATS
from .doc_sanitize import BadDocument, make_safe_copy, scan_workbook
from .office_host import OfficeError, Stopped, TimedOut
from .paths import logger

TIMEOUT_S = 120
KEEP = 40                       # 缓存最多留多少份
MAX_SOURCE_BYTES = 100 * 1024 * 1024
_CACHE_VERSION = 3              # 转换或核对的做法变了就加一，旧缓存作废

PROGRAM_OF = {".docx": "Word", ".pptx": "PowerPoint", ".xlsx": "Excel", ".xlsm": "Excel"}
SUPPORTED = (".pdf", *PROGRAM_OF)


class ConvertError(Exception):
    """转不了；文字直接给模型 / 用户看。"""


@dataclass
class Converted:
    pdf: str = ""               # PDF 的路径；空 = 没有页面可看（原因在 notes 里）
    engine: str = ""            # 谁排的版：Word / PowerPoint / Excel / LibreOffice；PDF 原件是空串
    printer: str = ""           # 排版时用的打印机（Word / Excel）：没指定纸张的文档，分页跟着它的默认纸张走
    removed: int = 0            # 去掉了几处指向外面的引用
    sheet_lines: list = field(default_factory=list)     # 表格核对结果（本机 Excel 才有）
    charts: list = field(default_factory=list)          # [(说明, 图片路径)]
    page_sheets: list = field(default_factory=list)     # 表格：每一页是哪个工作表（本机 Excel 排的才有）
    notes: list = field(default_factory=list)

    def layout_note(self) -> str:
        if not self.engine:
            return "PDF 原件"
        if self.engine == "LibreOffice":
            return "由 LibreOffice 排版，分页和换行和用 Office 打开可能有出入，别当成最终版面"
        return f"由 {self.engine} 排版"

    def page_name(self, page: int) -> str:
        """「第 2 页」；表格带上工作表名。"""
        sheet = self.page_sheets[page - 1] if 0 < page <= len(self.page_sheets) else ""
        return f"第 {page} 页" + (f"（工作表「{sheet}」）" if sheet else "")


# ══════════════════════════════════════
# 缓存
# ══════════════════════════════════════

_cache_lock = threading.Lock()


def _cache_entry(key) -> str:
    from .paths import doc_cache_dir
    return os.path.join(doc_cache_dir(), key)


def _cache_get(key, program):
    entry = _cache_entry(key)
    try:
        with open(os.path.join(entry, "meta.json"), encoding="utf-8") as f:
            meta = json.load(f)
        got = Converted(pdf=os.path.join(entry, "doc.pdf"), engine=meta["engine"], removed=meta["removed"],
                        sheet_lines=meta["sheet_lines"], notes=meta["notes"], printer=meta["printer"],
                        page_sheets=meta["page_sheets"],
                        charts=[(label, os.path.join(entry, os.path.basename(name))) for label, name in meta["charts"]])
        if not all(os.path.isfile(p) for p in [got.pdf, *(p for _, p in got.charts)]):
            return None
        if got.engine == "LibreOffice" and office_host.installed(program):
            return None                         # 后来装上了 Office：重新排
        if got.printer and got.printer not in (office_host.VIRTUAL_PRINTER, office_host.default_printer()):
            return None                         # 按别的打印机排的，现在不是那台了
        os.utime(entry)
        return got
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _cache_put(key, made: Converted, workdir) -> Converted:
    """把转好的挪进缓存。存不进去（磁盘满、文件被占用）就抛 OSError。"""
    staged = os.path.join(workdir, "entry")
    os.makedirs(staged)
    shutil.move(made.pdf, os.path.join(staged, "doc.pdf"))
    charts = []
    for label, path in made.charts:
        shutil.move(path, os.path.join(staged, os.path.basename(path)))
        charts.append((label, os.path.basename(path)))
    with open(os.path.join(staged, "meta.json"), "w", encoding="utf-8") as f:
        json.dump({"engine": made.engine, "removed": made.removed, "sheet_lines": made.sheet_lines,
                   "notes": made.notes, "charts": charts, "printer": made.printer,
                   "page_sheets": made.page_sheets}, f, ensure_ascii=False)
    entry = keep_in_cache(key, staged)
    made.pdf = os.path.join(entry, "doc.pdf")
    made.charts = [(label, os.path.join(entry, name)) for label, name in charts]
    return made


def keep_in_cache(key, staged) -> str:
    """把准备好的目录挪进缓存，只留最近用过的 KEEP 份。返回它在缓存里的位置。"""
    entry = _cache_entry(key)
    with _cache_lock:
        root = os.path.dirname(entry)
        os.makedirs(root, exist_ok=True)
        shutil.rmtree(entry, ignore_errors=True)
        shutil.move(staged, entry)
        os.utime(entry)
        entries = sorted((os.path.join(root, n) for n in os.listdir(root)), key=os.path.getmtime, reverse=True)
        for old in entries[KEEP:]:
            shutil.rmtree(old, ignore_errors=True)
    return entry


# ══════════════════════════════════════
# 本机 Office
# ══════════════════════════════════════

def _word_job(src, pdf):
    def work(word):
        skip = word.SKIP
        # 给个假密码：要密码的文档直接报错，不弹框等人输；没密码的不受影响
        doc = word.get("Documents").call("Open", src, False, True, False, "-", "-", False, "-", "-", 0, skip, False)
        try:
            doc.call("ExportAsFixedFormat", pdf, 17)
            return office_host.active_printer(word)
        finally:
            doc.call("Close", 0)
    return work


def _ppt_job(src, pdf):
    def work(ppt):
        deck = ppt.get("Presentations").call("Open", src, -1, 0, 0)      # 只读、不改标题、不露窗口
        try:
            deck.call("SaveAs", pdf, 32)
        finally:
            deck.call("Close")
    return work


def _excel_job(src, pdf, book_info, workdir, made):
    """先核对、再导出：核对会改副本（隐藏行列、另存），所以各开一次。核对结果先放进 made，导出超时也还在。"""
    from . import sheet_check

    def work(xl):
        checked = sheet_check.inspect(xl, src, book_info, workdir, charts_dir=workdir)
        made.sheet_lines, made.charts = checked["lines"], checked["charts"]
        book = sheet_check.open_workbook(xl, src)
        try:
            xl.call("CalculateFull")
            made.page_sheets = sheet_check.one_page_per_sheet(xl, book)
            book.call("ExportAsFixedFormat", 0, pdf)
        except Exception as e:
            made.notes.append(f"页面没导出来：{office_host.com_message(e)}")
        finally:
            book.call("Close", False)
        return office_host.active_printer(xl)
    return work


# ══════════════════════════════════════
# LibreOffice
# ══════════════════════════════════════

_lo_lock = threading.Lock()     # 一份配置同时只能给一个 soffice 用

# 灵犀自己那份配置：不跑宏；代理指到一个不通的地方，让它连不出去——老格式没法先去掉外部引用，它读 .doc 时会去取
# 链接图片，自带的几个「不加载外部内容」开关都管不住（2026-12-17 实测），设代理管得住
_LO_SETTINGS = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetProxyType" oor:op="fuse"><value>2</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetHTTPProxyName" oor:op="fuse"><value>127.0.0.1</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetHTTPProxyPort" oor:op="fuse"><value>9</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetHTTPSProxyName" oor:op="fuse"><value>127.0.0.1</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetHTTPSProxyPort" oor:op="fuse"><value>9</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetNoProxy" oor:op="fuse"><value></value></prop></item>
</oor:items>
"""

# 不让它去读打印机：转 PDF 前它也要连默认打印机，网络打印机不通时每份等 50 秒（2026-12-17 实测，关掉后 1 秒，
# 三种文档逐像素一样）。LibreOffice 自己认的两个环境变量
LO_NO_PRINTER = {"SAL_DISABLE_PRINTERLIST": "1", "SAL_DISABLE_DEFAULTPRINTER": "1"}


def soffice_path() -> str:
    """LibreOffice 的程序文件；没装返回空串。"""
    found = shutil.which("soffice") or ""
    if found or sys.platform != "win32":
        return found
    import winreg
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(root, r"SOFTWARE\LibreOffice\UNO\InstallPath", 0, winreg.KEY_READ | view) as key:
                    path = os.path.join(winreg.QueryValue(key, None), "soffice.exe")
            except OSError:
                continue
            if os.path.isfile(path):
                return path
    return ""


def _lo_profile() -> str:
    from .paths import doc_cache_dir
    # 放在缓存目录旁边：里面的内容不按份数清理
    profile = os.path.join(os.path.dirname(doc_cache_dir()), "libreoffice_profile")
    settings = os.path.join(profile, "user", "registrymodifications.xcu")
    try:
        with open(settings, encoding="utf-8") as f:
            ready = "ooInetHTTPSProxyPort" in f.read()      # 早先建的配置里没有代理那几条：重建
    except OSError:
        ready = False
    if not ready:
        shutil.rmtree(profile, ignore_errors=True)
        os.makedirs(os.path.dirname(settings), exist_ok=True)
        with open(settings, "w", encoding="utf-8") as f:
            f.write(_LO_SETTINGS)
    return profile


def _libreoffice_pdf(src, workdir, deadline, should_stop) -> str:
    return libreoffice_convert(src, workdir, "pdf", ".pdf", deadline, should_stop)


def libreoffice_convert(src, workdir, target, ext, deadline, should_stop) -> str:
    """用 LibreOffice 转成 target（--convert-to 的写法），返回转出来的文件。"""
    from pathlib import Path

    from .background import _kill_proc_tree
    outdir = os.path.join(workdir, "lo")
    os.makedirs(outdir)
    while not _lo_lock.acquire(timeout=0.2):
        _check_limits(deadline, should_stop, "LibreOffice")
    try:
        cmd = [soffice_path(), "--headless", "--norestore", "--nolockcheck",
               f"-env:UserInstallation={Path(_lo_profile()).resolve().as_uri()}",
               "--convert-to", target, "--outdir", outdir, src]
        proc = subprocess.Popen(cmd, env={**os.environ, **LO_NO_PRINTER},
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            while proc.poll() is None:
                _check_limits(deadline, should_stop, "LibreOffice")
                time.sleep(0.2)
        except OfficeError:
            _kill_proc_tree(proc)
            raise
    finally:
        _lo_lock.release()
    made = os.path.join(outdir, os.path.splitext(os.path.basename(src))[0] + ext)
    if not os.path.isfile(made) or not os.path.getsize(made):
        raise OfficeError("LibreOffice 没转出来（文件可能已损坏）")
    return made


def _check_limits(deadline, should_stop, who):
    if should_stop and should_stop():
        raise Stopped("已停止")
    if time.monotonic() > deadline:
        raise TimedOut(f"{who} 超过 {TIMEOUT_S} 秒没转完，放弃了")


# ══════════════════════════════════════
# 入口
# ══════════════════════════════════════

_running = {}                   # 正在转的内容 → (锁, 几个人在等)：模型和预览常常同时要同一份，只转一次
_running_lock = threading.Lock()


@contextlib.contextmanager
def _one_at_a_time(key, should_stop):
    with _running_lock:
        lock, waiting = _running.get(key) or (threading.Lock(), 0)
        _running[key] = (lock, waiting + 1)
    try:
        while not lock.acquire(timeout=0.2):
            if should_stop and should_stop():
                raise Stopped("已停止")
        try:
            yield
        finally:
            lock.release()
    finally:
        with _running_lock:
            lock, waiting = _running[key]
            if waiting > 1:
                _running[key] = (lock, waiting - 1)
            else:
                del _running[key]


def convert(path: str, should_stop=None) -> Converted:
    """把文档转成能看的 PDF（表格还带核对结果）。转不了抛 ConvertError。"""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        return Converted(pdf=path)
    if ext in OLD_FORMATS:
        from . import doc_upgrade
        data, new_ext, note = doc_upgrade.upgrade(path, should_stop)
        made = _convert_content(data, new_ext, should_stop)
        made.notes = [note, *made.notes]
        return made
    if ext not in PROGRAM_OF:
        raise ConvertError(f"不支持的文件类型 {ext or '（没有扩展名）'}")
    size = os.path.getsize(path)
    if size > MAX_SOURCE_BYTES:
        raise ConvertError(f"文件太大（{size // (1024 * 1024)} MB，上限 {MAX_SOURCE_BYTES // (1024 * 1024)} MB）")
    with open(path, "rb") as f:
        data = f.read()
    if not data:
        raise ConvertError("是空文件")
    return _convert_content(data, ext, should_stop)


def _convert_content(data: bytes, ext: str, should_stop) -> Converted:
    program = PROGRAM_OF[ext]
    workdir = tempfile.mkdtemp(prefix="lingxi_doc_")
    try:
        book_info = None
        if program == "Excel":
            book_info = scan_workbook(data)
            if book_info.blocked:
                raise ConvertError(_blocked_note(book_info.blocked))
        key = f"{hashlib.sha256(data).hexdigest()[:40]}{ext[1:]}{_CACHE_VERSION}"
        with _one_at_a_time(key, should_stop):
            cached = _cache_get(key, program)
            if cached:
                return cached
            src = os.path.join(workdir, "doc" + ext)
            removed = make_safe_copy(data, src)
            made = _make_pdf(src, workdir, program, book_info, should_stop)
            made.removed = removed
            if not made.pdf:
                return made
            if len(made.page_sheets) != _page_count(made.pdf):
                made.page_sheets = []           # 对不上就不说，别把页安到别的表上
            return _cache_put(key, made, workdir)
    except BadDocument as e:
        raise ConvertError(str(e)) from None
    except OfficeError as e:
        raise ConvertError(str(e)) from None
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _blocked_note(blocked) -> str:
    where = "；".join(f"{place} 用了 {what}" for place, what in blocked[:20])
    more = f"……共 {len(blocked)} 处" if len(blocked) > 20 else ""
    return (f"没有打开这份表格，所以没有页面图，数值也没核对。里面有会联网或取外部数据的内容：{where}{more}。"
            "Excel 一打开就会照着去取，可能把表里的内容发出去。内容可以用 read_file 读")


def _make_pdf(src, workdir, program, book_info, should_stop) -> Converted:
    """Office 优先，没装或者没转成就用 LibreOffice。超时和停止不再换一家重来。"""
    deadline = time.monotonic() + TIMEOUT_S
    made, why = Converted(engine=program), ""
    pdf = os.path.join(workdir, "doc.pdf")
    if office_host.installed(program):
        job = {"Word": _word_job, "PowerPoint": _ppt_job}.get(program)
        work = job(src, pdf) if job else _excel_job(src, pdf, book_info, workdir, made)
        try:
            made.printer = office_host.run(program, work, TIMEOUT_S, should_stop) or ""
        except Stopped:
            raise
        except OfficeError as e:
            if made.sheet_lines:                # 表格已经核对完，只是页面没导出来
                made.notes.append(f"页面没导出来：{e}")
            elif isinstance(e, TimedOut):
                raise
            else:
                why = str(e)
                logger.info(f"{program} 没转成，改用 LibreOffice: {why}")
        if not why:
            made.pdf = pdf if os.path.isfile(pdf) and os.path.getsize(pdf) else ""
            if made.pdf or made.notes:
                return made
            why = "没有生成 PDF"
    if not soffice_path():
        if why:
            raise OfficeError(f"{program} 转不了这份文件：{why}")
        raise OfficeError(f"这台电脑没装 {program}，也没装 LibreOffice，看不了成品的版面（装上任意一个就行）")
    made = Converted(engine="LibreOffice", pdf=_libreoffice_pdf(src, workdir, deadline, should_stop))
    if why:
        made.notes.append(f"{program} 没转成（{why}），改用了 LibreOffice")
    if program == "Excel":
        made.notes.append("数值、出错的格、显示成 #### 的格都没核对：只有 Excel 做得了。页面上看着正常，"
                          "不代表在 Excel 里列宽够用")
    return made


# ══════════════════════════════════════
# 渲染
# ══════════════════════════════════════

LONG_EDGE = 1568                # 图的长边；再大多数模型也会自己缩小
_PNG_MAX = 2 * 1024 * 1024      # 超过就改存 JPEG（满页照片的那种）


def parse_pages(text: str, default: int, limit: int):
    """「3」「1-3」→ 页码列表。返回 (页码, 说明, 错误)；不写就是前 default 页。"""
    text = str(text or "").strip()
    if not text:
        return list(range(1, default + 1)), "", ""
    m = re.fullmatch(r"(\d{1,6})(?:\s*-\s*(\d{1,6}))?", text)
    if not m:
        return [], "", f"pages 写法不对：{text}（写一页如 3，或一段如 1-3）"
    first, last = int(m.group(1)), int(m.group(2) or m.group(1))
    if first < 1 or last < first:
        return [], "", f"pages 写法不对：{text}（从 1 开始，前面的数不能比后面的大）"
    pages = list(range(first, min(last, first + limit - 1) + 1))
    return pages, f"一次最多看 {limit} 页，后面的接着看用 pages=\"{pages[-1] + 1}-{last}\"" if pages[-1] < last else "", ""


def _page_count(pdf: str) -> int:
    from PySide6.QtPdf import QPdfDocument
    doc = QPdfDocument()
    doc.load(pdf)
    try:
        return doc.pageCount()
    finally:
        doc.close()


def render_pages(pdf: str, pages: list):
    """把 PDF 的几页渲染成图。返回 (总页数, [(页码, mime, 图片字节)])，超出范围的页码跳过。"""
    from PySide6.QtCore import QBuffer, QIODevice, QSize
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtPdf import QPdfDocument
    doc = QPdfDocument()
    try:
        problem = doc.load(pdf)
        if problem != QPdfDocument.Error.None_:
            raise ConvertError({QPdfDocument.Error.IncorrectPassword: "PDF 设了打开密码，看不了",
                                QPdfDocument.Error.UnsupportedSecurityScheme: "PDF 的加密方式不支持，看不了",
                                QPdfDocument.Error.FileNotFound: "文件不在了",
                                }.get(problem, "PDF 打不开，可能已损坏"))
        total, out = doc.pageCount(), []
        for page in pages:
            if not 1 <= page <= total:
                continue
            size = doc.pagePointSize(page - 1)
            scale = LONG_EDGE / max(size.width(), size.height(), 1)
            image = doc.render(page - 1, QSize(max(1, round(size.width() * scale)), max(1, round(size.height() * scale))))
            if image.isNull():
                raise ConvertError(f"第 {page} 页渲染失败")
            # PDF 没画底色的地方是透明的，垫上白纸
            sheet = QImage(image.size(), QImage.Format.Format_RGB32)
            sheet.fill(0xFFFFFFFF)
            painter = QPainter(sheet)
            painter.drawImage(0, 0, image)
            painter.end()
            for mime, fmt, quality in (("image/png", "PNG", -1), ("image/jpeg", "JPEG", 85)):
                buf = QBuffer()
                buf.open(QIODevice.OpenModeFlag.WriteOnly)
                sheet.save(buf, fmt, quality)
                raw = bytes(buf.data())
                if len(raw) <= _PNG_MAX:
                    break
            out.append((page, mime, raw))
        return total, out
    finally:
        doc.close()
