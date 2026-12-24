"""图片：多大、缩成多大、变成网页能用的 data: 地址。用 Pillow，不碰 Qt，哪个线程都能叫。

「图」可以是路径、字节，或者已经打开的 PIL 图。读不了、不是图的一律返回 None / 空串，不抛。照片转没转过（EXIF 方向）不管，和以前一样按存着的样子显示。
"""
import base64
import io
import os

from .paths import logger

_BIG_MAX = 4 * 1024 * 1024       # 存成 PNG 超过这么大就改存 JPEG（满屏照片的那种）
_KINDS = {"PNG": "png", "JPEG": "jpeg"}
# 只认这几种：图可能来自网站，Pillow 还会解几十种冷门格式（有的要调外部程序），没必要给它们机会
FORMATS = ("PNG", "JPEG", "GIF", "WEBP", "BMP", "ICO", "TIFF", "AVIF")


def _open(source):
    from PIL import Image
    return Image.open(io.BytesIO(source) if isinstance(source, bytes) else source, formats=FORMATS) if isinstance(source, (str, os.PathLike, bytes)) else source


def size(source) -> tuple[int, int] | None:
    """多宽多高，只看文件头；不是图、读不了是 None。"""
    try:
        got = _open(source).size
        return got if min(got) > 0 else None
    except Exception:
        return None


def _plain(image):
    """只剩 RGB 或者 RGBA 两种：索引色、灰度、CMYK 之类先转好，缩放和存盘才不出岔子。"""
    if image.mode in ("RGB", "RGBA"):
        return image
    seen_through = "A" in image.getbands() or "a" in image.getbands() or "transparency" in image.info
    return image.convert("RGBA" if seen_through else "RGB")


def cover(source, width, height):
    """铺满 width × height：横向居中、从顶上裁（截图看的多是页面上部）。读不了是 None。"""
    from PIL import Image
    try:
        image = _open(source)
        image.load()
        iw, ih = image.size
        s = max(width / iw, height / ih)
        cw, ch = width / s, height / s
        left = (iw - cw) / 2
        return _plain(image).resize((width, height), Image.Resampling.BOX, box=(left, 0, left + cw, ch), reducing_gap=2.0)
    except Exception as e:
        logger.info(f"图片读不了：{type(e).__name__}")
        return None


def shrink(source, width, height=None):
    """缩到 width × height 这么大（不给高就按比例），本来就不比它大的不动。读不了是 None。"""
    from PIL import Image
    try:
        image = _open(source)
        image.load()
        iw, ih = image.size
        height = max(1, round(ih * width / iw)) if height is None else height
        image = _plain(image)
        return image.resize((width, height), Image.Resampling.LANCZOS, reducing_gap=3.0) if iw > width or ih > height else image
    except Exception as e:
        logger.info(f"图片读不了：{type(e).__name__}")
        return None


def zoom(source, left, top, width, height, times):
    """裁出一块放大 times 倍。读不了是 None。"""
    from PIL import Image
    try:
        image = _open(source)
        image.load()
        return _plain(image.crop((left, top, left + width, top + height))).resize((round(width * times), round(height * times)), Image.Resampling.BICUBIC)
    except Exception as e:
        logger.info(f"图片读不了：{type(e).__name__}")
        return None


def png(image) -> bytes:
    return _bytes(image, "PNG")


def url(image, *, small=False) -> str:
    """变成 data: 地址；image 是 None 就是空串。small：小图，没有透明的存 JPEG（省地方）；不然存 PNG，太大才改 JPEG。"""
    if image is None:
        return ""
    clear = image.mode == "RGBA"
    if small and not clear:
        return _url("JPEG", _bytes(image, "JPEG", quality=88))
    raw = _bytes(image, "PNG", compress_level=1)
    if len(raw) > _BIG_MAX and not clear:
        return _url("JPEG", _bytes(image, "JPEG", quality=92, subsampling=0))
    return _url("PNG", raw)


def as_it_is(source, width, height) -> str:
    """不用缩的 PNG 原样给，不解开再压一遍；别的情形是空串。"""
    if not isinstance(source, (str, os.PathLike)):
        return ""
    from PIL import Image
    try:
        with open(source, "rb") as f:
            image = Image.open(f, formats=FORMATS)
            if image.format != "PNG" or image.width > width or image.height > height:
                return ""
            f.seek(0)
            return _url("PNG", f.read())
    except Exception:
        return ""


def _bytes(image, kind, **how) -> bytes:
    out = io.BytesIO()
    image.save(out, kind, **how)
    return out.getvalue()


def _url(kind, raw) -> str:
    return f"data:image/{_KINDS[kind]};base64,{base64.b64encode(raw).decode('ascii')}"
