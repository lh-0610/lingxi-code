"""老格式（.doc / .xls / .ppt）先转成新格式（.docx / .xlsx / .pptx），再走读取、看页面的老路。

老格式是二进制，打开之前没法像新格式那样把指向外面的引用去掉（doc_sanitize）：直接交给 Word，文档里一个自动更新
的链接就会往外发请求；Excel 重算时能把格子里的内容带出去。所以**用 Office 自带的隔离转换器**：`Wordconv.exe`、
`excelcnv.exe` 本来就是给不可信老文件准备的，2026-12-17 实测带 LINK 域、链接图片、WEBSERVICE 的老文件一个请求都
不发，宏也不跑。转出来的新格式再照常去引用、查公式。

- PowerPoint 没有这种转换器，用看不见的 PowerPoint 打开再另存。实测链接图片不会去取；里面有指向别的电脑的
  路径（\\\\服务器\\共享）的不打开，那种没法试、宁可不看。
- 没有转换器就用 LibreOffice。它**会**去取链接图片，所以灵犀那份配置给它设了不通的代理（doc_convert._LO_SETTINGS），
  同样不碰带 \\\\服务器 路径的。
- 转换器写完文件常常不退（Wordconv 要再等 10 秒，excelcnv 见过不退的）：产物写完整了就结束它，是我们自己起的进程。
- 扩展名是老的、内容不是：其实是新格式的直接当新格式用；是网页、文本的（网站导出的 .xls 多半这样）说清楚。
- 转好的按内容缓存，和页面缓存放一起。
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import time
import zipfile

from . import doc_convert, office_host
from .doc_convert import ConvertError
from .doc_formats import OLD_FORMATS
from .office_host import OfficeError, Stopped
from .paths import logger

TIMEOUT_S = 60
_VERSION = 1                    # 转法变了就加一，旧缓存作废
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_PPT_ENCRYPTED = b"\xdf\xc4\xd1\xf3"        # 加密的 .ppt 在「当前用户」流里的标记；没加密的是另一个值
# \\服务器\共享，或 file://服务器/…：ASCII 和 UTF-16 两种存法
_OTHER_COMPUTER = re.compile(
    rb"\\\\[\w.\-]{2,}\\[\w$]|file://[\w.\-]{2,}/"
    rb"|\\\x00\\\x00(?:[\w.\-]\x00){2,}\\\x00[\w$]\x00|f\x00i\x00l\x00e\x00:\x00/\x00/\x00(?:[\w.\-]\x00){2,}/\x00", re.I)

_CONVERTERS = {".doc": ("Word", "Wordconv.exe", ["-oice", "-nme"]), ".xls": ("Excel", "excelcnv.exe", ["-oice"])}


class NotOldFormat(ConvertError):
    """扩展名是老格式，内容是网页、文本之类。"""


def upgrade(path: str, should_stop=None) -> tuple:
    """返回 (新格式的内容, 新扩展名, 说明)。转不了抛 ConvertError。"""
    ext = os.path.splitext(path)[1].lower()
    new_ext = OLD_FORMATS[ext]
    size = os.path.getsize(path)
    if size > doc_convert.MAX_SOURCE_BYTES:
        raise ConvertError(f"文件太大（{size // (1024 * 1024)} MB，上限 {doc_convert.MAX_SOURCE_BYTES // (1024 * 1024)} MB）")
    with open(path, "rb") as f:
        data = f.read()
    if not data:
        raise ConvertError("是空文件")
    if data.startswith(b"PK\x03\x04"):
        return data, new_ext, f"扩展名是 {ext}，内容其实已经是 {new_ext}"
    if data.startswith(b"{\\rtf"):
        raise ConvertError(f"扩展名是 {ext}，内容其实是 RTF，读不了：在 Word / WPS 里另存为 .docx 再来")
    if not data.startswith(_OLE_MAGIC) and b"\0" in data[:8192] and data[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        raise ConvertError(f"文件已损坏，或者不是真正的 {ext} 文件")
    if not data.startswith(_OLE_MAGIC):
        raise NotOldFormat(f"扩展名是 {ext}，内容却不是 Office 文件（网站导出的表格常常其实是网页或文本）")
    note = f"原文件是老格式（{ext}），先转成 {new_ext} 再看的"
    key = f"{hashlib.sha256(data).hexdigest()[:40]}{ext[1:]}old{_VERSION}"
    workdir = tempfile.mkdtemp(prefix="lingxi_old_")
    try:
        with doc_convert._one_at_a_time(key, should_stop):
            kept = os.path.join(doc_convert._cache_entry(key), "new" + new_ext)
            if not os.path.isfile(kept):
                made = _convert(data, ext, new_ext, workdir, should_stop)
                staged = os.path.join(workdir, "entry")
                os.makedirs(staged)
                shutil.move(made, os.path.join(staged, "new" + new_ext))
                doc_convert.keep_in_cache(key, staged)
            else:
                os.utime(os.path.dirname(kept))
            with open(kept, "rb") as f:
                return f.read(), new_ext, note
    except OfficeError as e:
        raise ConvertError(str(e)) from None
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _convert(data, ext, new_ext, workdir, should_stop) -> str:
    src, out = os.path.join(workdir, "old" + ext), os.path.join(workdir, "new" + new_ext)
    with open(src, "wb") as f:
        f.write(data)
    deadline = time.monotonic() + TIMEOUT_S
    far = bool(_OTHER_COMPUTER.search(data))
    why = ""
    if ext == ".ppt":
        if _PPT_ENCRYPTED in data:
            raise OfficeError("这份 .ppt 设了打开密码，看不了")
        if office_host.installed("PowerPoint"):
            if far:
                raise OfficeError("里面有指向别的电脑的路径（链接的图片或文件）。老格式没法先去掉，打开就可能去连，所以没有打开："
                                  "在 PowerPoint 里另存为 .pptx 再来")
            try:
                office_host.run("PowerPoint", _ppt_job(src, out), TIMEOUT_S, should_stop)
                return out
            except (Stopped, office_host.TimedOut):
                raise
            except OfficeError as e:
                why = str(e)
    else:
        program, exe, args = _CONVERTERS[ext]
        home = os.path.dirname(office_host.program_path(program))
        converter = os.path.join(home, exe) if home else ""
        if os.path.isfile(converter):
            if _run_converter([converter, *args, src, out], out, deadline, should_stop):
                return out
            # 转换器只说不行、不说为什么。LibreOffice 再试也是同一份坏文件 / 有密码的文件
            raise OfficeError(f"{program} 的转换器转不了这份 {ext}：可能设了打开密码，或者文件已损坏")
    if not doc_convert.soffice_path():
        raise OfficeError(why or f"这台电脑没有能转 {ext} 的程序（装 Office 或 LibreOffice 都行）")
    if far:
        raise OfficeError("里面有指向别的电脑的路径（链接的图片或文件，也可能只是保存记录）。老格式没法先去掉，LibreOffice 打开"
                          f"就可能去连，所以没有打开：另存为 {new_ext} 再来")
    target = {".docx": "docx", ".xlsx": "xlsx:Calc MS Excel 2007 XML", ".pptx": "pptx"}[new_ext]
    return doc_convert.libreoffice_convert(src, workdir, target, new_ext, deadline, should_stop)


def _ppt_job(src, out):
    def work(ppt):
        # 「::密码::」给个假密码：要密码的直接报错，不弹框等人
        deck = ppt.get("Presentations").call("Open", src + "::-::", -1, 0, 0)
        try:
            deck.call("SaveAs", out, 24)
        finally:
            deck.call("Close")
    return work


def _run_converter(cmd, out, deadline, should_stop) -> bool:
    """跑 Office 自带的转换器，产物写完整就算成；它自己退不退不管。"""
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    size = -1
    try:
        while True:
            exited = proc.poll() is not None        # 先看退没退，再看产物：不然会漏掉刚写完就退的
            now = os.path.getsize(out) if os.path.isfile(out) else -1
            # zip 的目录写在最后：认得出目录、大小又不再变，就是写完了
            if now > 0 and (exited or now == size) and zipfile.is_zipfile(out):
                return True
            if exited:
                logger.info(f"{os.path.basename(cmd[0])} 没转出来（返回 {proc.returncode}）")
                return False
            size = now
            doc_convert._check_limits(deadline, should_stop, os.path.basename(cmd[0]))
            time.sleep(0.1)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(5)            # 等它松开产物文件
