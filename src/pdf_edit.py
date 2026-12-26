"""拼 PDF：挑哪几页、什么顺序、转几度，写成新的一份。合并、抽页、删页、调顺序、旋转都是这一件事，拆分是写成好几份。

用 pypdf，不重画：文字还能选，图不重新压，书签、链接、表单跟着页走。写完用 PDFium 再打开一遍，页数和大小对得上才算数。
加了密码打不开的、作者设了不许改的，不做。
"""
from __future__ import annotations

import io
import os
import re
from dataclasses import dataclass, field

A4 = (595.276, 841.89)           # 1/72 英寸
_MARGIN = 28.35                  # 照片放到 A4 上留 1 厘米
IMAGES = (".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff")
MAX_BYTES = 300 * 1024 * 1024
MAX_PAGES = 5000


class PdfEditError(Exception):
    """做不了，说明直接给模型看。"""


@dataclass
class Part:
    """从一份里拿的几页。"""
    name: str                    # 文件名，给人看
    data: bytes
    pages: list = field(default_factory=list)            # 从 1 数，按要的顺序
    rotate: int = 0


def page_list(text, total: int) -> list:
    """「1-3,8,10-」→ [1,2,3,8,10,…]。空的是全部；5-1 是倒过来。"""
    text = str(text if text is not None else "").replace("，", ",").replace("、", ",").replace("–", "-").replace("—", "-").strip()
    if not text:
        return list(range(1, total + 1))
    out = []
    for piece in filter(None, (p.strip() for p in text.split(","))):
        m = re.fullmatch(r"(\d*+)\s*+(-?)\s*+(\d*)", piece)          # *+：吃了就不退。前后两段数字、两段空白来回让的话，一长串数字或空格是平方
        if not m or not (m[1] or m[3]):
            raise PdfEditError(f"页码写错了：{piece}（例：1-3,8,10-）")
        first = int(m[1] or 1)
        last = int(m[3] or total) if m[2] else first
        for n in (first, last):
            if not 1 <= n <= total:
                raise PdfEditError(f"没有第 {n} 页，一共 {total} 页")
        out += range(first, last + 1) if first <= last else range(first, last - 1, -1)
    return out


def short(pages: list) -> str:
    """[1,2,3,8] → 1–3、8。"""
    out, i = [], 0
    while i < len(pages):
        j, step = i, 0
        while j + 1 < len(pages) and pages[j + 1] - pages[j] in ((1, -1) if not step else (step,)):
            step = pages[j + 1] - pages[j]
            j += 1
        if j == i + 1:                                   # 只有两页连着，分开写
            j = i
        out.append(str(pages[i]) if i == j else f"{pages[i]}–{pages[j]}")
        i = j + 1
    return "、".join(out)


def _open(part: Part):
    from pypdf import PdfReader
    from pypdf.constants import UserAccessPermissions as Allowed
    from pypdf.errors import PyPdfError
    try:
        reader = PdfReader(io.BytesIO(part.data))
        if reader.is_encrypted:
            if not reader.decrypt(""):
                raise PdfEditError(f"{part.name} 加了密码，打不开。请用户先去掉密码")
            allowed = reader.user_access_permissions
            if allowed is not None and not allowed & (Allowed.ASSEMBLE_DOC | Allowed.MODIFY):
                raise PdfEditError(f"{part.name} 的作者设了不许改动（拼页、抽页都不许）")
        len(reader.pages)
    except (PyPdfError, ValueError, KeyError, TypeError, RecursionError, AttributeError) as e:
        raise PdfEditError(f"{part.name} 读不了，可能坏了（{type(e).__name__}）") from None
    return reader


def count(name, data) -> int:
    return len(_open(Part(name, data)).pages)


def signed(name, data) -> bool:
    """有没有电子签名：一动就失效。"""
    fields = _open(Part(name, data)).get_fields() or {}
    return any(str(f.get("/FT")) == "/Sig" and f.get("/V") is not None for f in fields.values())


def build(parts: list) -> bytes:
    """按 parts 的顺序拼成一份。好几份拼在一起时，每份开头加一个书签。"""
    from pypdf import PdfWriter
    from pypdf.errors import PyPdfError
    writer, files, sizes = PdfWriter(), {}, []
    names = [p.name for p in parts]
    several = len(set(map(id, (p.data for p in parts)))) > 1
    if sum(len(p.pages) for p in parts) > MAX_PAGES:
        raise PdfEditError(f"页数太多了，一次最多 {MAX_PAGES} 页")
    for n, part in enumerate(parts):
        if id(part.data) not in files:
            reader = _open(part)
            if several and reader.get_fields():          # 两份表单里的格子重名的话，填一个另一个跟着变
                reader.add_form_topname(f"p{n + 1}")
            files[id(part.data)] = reader
        reader = files[id(part.data)]
        if not part.pages:
            raise PdfEditError(f"{part.name} 没有要拿的页")
        try:
            title = os.path.splitext(part.name)[0] if several and (n == 0 or names[n - 1] != part.name) else None
            start = len(writer.pages)
            writer.append(reader, outline_item=title, pages=[p - 1 for p in part.pages], import_outline=len(set(part.pages)) > 1)
            for page in writer.pages[start:]:
                if part.rotate:
                    page.rotate(part.rotate)
                sizes.append(_size(page))
        except (PyPdfError, ValueError, KeyError, TypeError, RecursionError, AttributeError) as e:
            raise PdfEditError(f"{part.name} 拼不进去（{type(e).__name__}: {e}）") from None
    if len(files) == 1 and (about := next(iter(files.values())).metadata):
        writer.add_metadata({k: str(v) for k, v in about.items() if isinstance(v, str)})
    writer.compress_identical_objects(remove_identicals=True, remove_orphans=True)         # 几份里一样的字体、图只留一份
    out = io.BytesIO()
    writer.write(out)
    _check(out.getvalue(), sizes)
    return out.getvalue()


def _size(page) -> tuple:
    box, unit = page.cropbox, float(page.get("/UserUnit", 1))
    wide, high = float(box.width) * unit, float(box.height) * unit
    return (high, wide) if page.rotation % 180 else (wide, high)


def _check(data, sizes) -> None:
    from .pdf_pages import Pdf, PdfError
    try:
        with Pdf(data) as pdf:
            got = pdf.sizes()
    except PdfError as e:
        raise PdfEditError(f"拼出来的打不开，没有写（{e}）") from None
    if len(got) != len(sizes) or any(abs(a - b) > 2 for one, two in zip(got, sizes) for a, b in zip(one, two)):
        raise PdfEditError(f"拼出来的不对，没有写：要 {len(sizes)} 页，得到 {len(got)} 页，或者页面大小变了")


def split(parts: list, by) -> list:
    """[[Part…], …]：每份由哪些页拼成。by："part" 每项一份；数字 = 每份几页。"""
    if str(by).strip().lower() == "part":
        return [[p] for p in parts]
    try:
        n = int(by)
    except (TypeError, ValueError):
        n = 0
    if n < 1:
        raise PdfEditError(f"split 写每份几页（数字），或者 \"part\"（parts 里每项一份），收到 {by!r}")
    flat = [(p, page) for p in parts for page in p.pages]
    out = []
    for i in range(0, len(flat), n):
        group = []
        for p, page in flat[i:i + n]:
            if not group or group[-1].data is not p.data or group[-1].rotate != p.rotate:
                group.append(Part(p.name, p.data, [], p.rotate))
            group[-1].pages.append(page)
        out.append(group)
    return out


def _eight_bits(one):
    """16 位、浮点的灰度图（扫描仪、医学影像、显微镜的）压到 8 位：直接 convert("RGB") 会把 255 以上全当成白的。"""
    if not one.mode.startswith(("I", "F")):
        return one
    import numpy
    from PIL import Image
    dots = numpy.nan_to_num(numpy.asarray(one, dtype="float64"))
    # 整数的看最亮的点落在几位里：扫描仪、相机存的常是 10、12、14 位，按 16 位压就几乎全黑
    low, high = (0.0, next((2.0 ** bits - 1 for bits in (8, 10, 12, 14) if dots.max() < 2 ** bits), 65535.0)) if one.mode.startswith("I") else (dots.min(), dots.max())
    return Image.fromarray(((dots - low) / ((high - low) or 1) * 255).clip(0, 255).astype("uint8"))


def from_image(name, data) -> bytes:
    """一张照片（多页 TIFF 是几张）→ PDF，放到 A4 上，横的放横页。本来就是 A4 比例的扫描件铺满，不留边。"""
    from PIL import Image, ImageOps
    from pypdf import PageObject, PdfReader, PdfWriter, Transformation
    writer = PdfWriter()
    try:
        with Image.open(io.BytesIO(data)) as picture:
            for i in range(getattr(picture, "n_frames", 1)):
                picture.seek(i)
                one = _eight_bits(ImageOps.exif_transpose(picture))   # 手机竖着拍的，方向记在照片信息里
                if one.mode in ("RGBA", "LA", "P", "PA"):
                    one = one.convert("RGBA")
                    paper = Image.new("RGB", one.size, "white")
                    paper.paste(one, mask=one.getchannel("A"))
                    one = paper
                elif one.mode not in ("RGB", "L"):       # 1 位黑白的 Pillow 存不成 PDF
                    one = one.convert("L" if one.mode == "1" else "RGB")
                buf = io.BytesIO()
                one.save(buf, "PDF", resolution=72, quality=92)
                sheet = PdfReader(buf).pages[0]
                wide, high = float(sheet.mediabox.width), float(sheet.mediabox.height)
                paper = A4 if wide <= high else A4[::-1]
                edge = 0 if abs(max(wide, high) / min(wide, high) - 2 ** .5) < .04 else _MARGIN
                scale = min((paper[0] - 2 * edge) / wide, (paper[1] - 2 * edge) / high)
                page = PageObject.create_blank_page(width=paper[0], height=paper[1])
                page.merge_transformed_page(sheet, Transformation().scale(scale).translate((paper[0] - wide * scale) / 2, (paper[1] - high * scale) / 2))
                writer.add_page(page)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as e:
        raise PdfEditError(f"{name} 这张图读不了（{e}）") from None
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
