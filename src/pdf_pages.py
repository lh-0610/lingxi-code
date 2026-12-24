"""把 PDF 的页画成图：给模型看文档（doc_convert）、右侧预览（ui/pdf_tiles）、核对打印出来几页（pdf_web）。不碰 Qt。

用 pypdfium2（PDFium，和 QtPdf、Chrome 里那个是同一个引擎）。**PDFium 不能几个线程同时用**，哪怕是两份不相干的文档：所有
调用都在 `_lock` 里，一次只画一块。画的时候不攥着解释器锁，界面线程照跑。
打开的要自己关（`with` 或 close）：留给垃圾回收的话会在别的线程、锁外面去关。
"""
import base64
import io
import threading

_lock = threading.RLock()
_PNG_MAX = 2 * 1024 * 1024       # 超过就改存 JPEG（满页照片的那种）


class PdfError(Exception):
    """打不开、画不出来。why：locked 设了打开密码 / security 加密方式不支持 / missing 文件不在了 / broken 可能坏了。"""

    def __init__(self, why, text=""):
        super().__init__(text or why)
        self.why = why


class Pdf:
    """一份打开着的。source：路径或者字节。"""

    def __init__(self, source):
        import pypdfium2
        reasons = {pypdfium2.raw.FPDF_ERR_PASSWORD: "locked", pypdfium2.raw.FPDF_ERR_SECURITY: "security", pypdfium2.raw.FPDF_ERR_FILE: "missing"}
        self._doc = None
        with _lock:
            try:
                self._doc = pypdfium2.PdfDocument(source)
                self.total = len(self._doc)
            except pypdfium2.PdfiumError as e:
                raise PdfError(reasons.get(e.err_code, "broken"), str(e)) from e
            except FileNotFoundError as e:
                raise PdfError("missing", str(e)) from e

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def close(self):
        with _lock:
            if self._doc is not None:
                self._doc.close()
                self._doc = None

    def sizes(self) -> list:
        """每页的宽高，1/72 英寸。"""
        with _lock:
            return [tuple(float(n) for n in self._doc.get_page_size(i)) for i in range(self.total)]

    def draw(self, page: int, wide: int, high: int, box=None):
        """第 page 页（从 1 数）整页画成 wide × high 时的样子，box=(左, 上, 宽, 高) 只要其中一块。返回 PIL 图，底是白纸。"""
        import pypdfium2
        from PIL import Image
        raw = pypdfium2.raw
        x, y, w, h = box or (0, 0, wide, high)
        with _lock:
            if self._doc is None:
                raise PdfError("broken", "已经关了")
            sheet = self._doc[page - 1]
            try:
                paper = pypdfium2.PdfBitmap.new_native(w, h, raw.FPDFBitmap_BGRx)
                try:
                    paper.fill_rect((255, 255, 255, 255), 0, 0, w, h)
                    raw.FPDF_RenderPageBitmap(paper.raw, sheet.raw, -x, -y, wide, high, 0, 0)
                    return Image.frombuffer("RGB", (w, h), bytes(paper.buffer), "raw", "BGRX", paper.stride, 1)
                finally:
                    paper.close()
            except pypdfium2.PdfiumError as e:
                raise PdfError("broken", f"第 {page} 页渲染失败") from e
            finally:
                sheet.close()


def page_count(source) -> int:
    """一共几页；打不开是 0。"""
    try:
        with Pdf(source) as pdf:
            return pdf.total
    except (PdfError, OSError, ValueError):
        return 0


def pack(image, *, quality=85, fast=False) -> tuple[str, bytes]:
    """PIL 图存成 (mime, 字节)：一般是 PNG，太大改存 JPEG。fast：压得快、大一点。"""
    out = io.BytesIO()
    image.save(out, "PNG", compress_level=1 if fast else 6)
    if out.tell() <= _PNG_MAX:
        return "image/png", out.getvalue()
    out = io.BytesIO()
    image.save(out, "JPEG", quality=quality)
    return "image/jpeg", out.getvalue()


def data_url(image) -> str:
    mime, raw = pack(image, quality=90, fast=True)
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
