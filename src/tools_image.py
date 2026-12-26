"""读图工具：当前模型能看图时把原图直接交给它；看不了图时交给视觉模型识别，返回文本描述。
也看文档成品的样子：PDF / Word / PPT / Excel 先由 doc_convert 排成页，再把要看的几页当图给。

直接给图走 tool_images.WithImages（工具照旧返回字符串，图挂在上面，streaming 存进历史时拼成
图片块；Anthropic / MiMo 协议不走这条）。看不了图时复用用户上传图片时**非视觉模型**走的同一条
OCR 桥接（models.describe_images_with_vision）：读图 → 视觉模型转文本 → 当普通字符串结果交回，
代价是拿到的是识别文本而非原图。

文档的结果里一定写明是谁排的版（LibreOffice 排的和 Word 打开有出入）；表格另外给核对结果：数值、出错的格、
显示成 #### 的格，宽表缩成一页后这些看图看不出来。没看、没查完的都照实写，不让模型当成看过了。

闸门与 fetch_url / web_search 同类（只读 + 网络外发）：进 Plan 只读白名单、可并行、
不建运行记录（转文档只写临时目录和缓存，不动原文件）；**不进遥控只读白名单**（网络外发默认不给远程），也不进 explore 子代理
工具集（子代理不给网络工具）。
"""
import base64
import os

from langchain_core.tools import tool

from . import video_frames
from .tools_common import _find_path, _subagent_path_rejection

# 只认视觉模型能直接吃的栅格图。SVG 是文本（XML）→ 交给 read_file 当文本读；
# ico 各家支持不一，不收。mime 由 models._image_content_block_for_model 按扩展名推。
_IMAGE_EXTS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tiff", ".tif",
})
_MAX_IMAGE_BYTES = 20 * 1024 * 1024   # 防把超大文件整份塞进 base64 请求
# 直接交给主模型看的格式（各家都收的几种）；更大的或 bmp / tiff 照旧走识别模型。
# 原图会留在对话历史里、随会话落盘，所以设个上限
_DIRECT_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".gif": "image/gif", ".webp": "image/webp"}
_DIRECT_MAX_BYTES = 5 * 1024 * 1024
# 存给界面看的图（识别模型那条路也存）：按扩展名定 mime，决定存盘的后缀
_VIEW_MIME = {**_DIRECT_MIME, ".bmp": "image/bmp", ".tiff": "image/tiff", ".tif": "image/tiff"}

_DOC_EXTS = frozenset({".pdf", ".docx", ".pptx", ".xlsx", ".xlsm", ".doc", ".ppt", ".xls"})
_DEFAULT_PAGES = 2
_MAX_PAGES = 4                  # 一次最多看几页；表格没指定页码时，图表的图另外算，也最多这么多张


@tool(parse_docstring=True)
def read_image(path: str, question: str = "", pages: str = "") -> str:
    """看一张图片（截图里的报错、设计稿、图表、照片里的文字）、一段视频（录屏；按时间抽成一张拼图，没有声音），或者看 PDF / Word / PPT / Excel 排成页的样子。当前模型能看图时图片直接交给你看；看不了图时用图片识别模型转成文字交回（那是识别结果，不是原图）。
    生成或改完文档，要核对版面时看一眼；只要文字内容用 read_file。结果里写明是谁排的版：LibreOffice 排的和用 Office 打开可能有出入。Excel 另外列出公式结果、出错的格、因为列太窄显示成 #### 的格（要装了 Excel）。

    Args:
        path: 图片（png / jpg / gif / bmp / webp / tiff）、视频（mp4 / webm / mov）或文档（pdf / docx / pptx / xlsx / xlsm，老格式 doc / ppt / xls 也行）的路径。
        question: 交给识别模型时想让它侧重什么，如「读出完整的报错和行号」。
        pages: 视频写看哪一段，如 "0:05-0:20"，不写看整段。文档：看哪几页，如 "3" 或 "1-3"，一次最多 4 页。不写看前两页。Excel 一个工作表排成一页（行多的接着往下排），不写 pages 时另外带上图表的图。
    """
    try:
        full = _find_path(path)
        reject = _subagent_path_rejection(full, "文件")
        if reject:
            return reject
        if not os.path.isfile(full):
            return f"读图失败: 不是文件或不存在 {full}"
        ext = os.path.splitext(full)[1].lower()
        if ext in _DOC_EXTS:
            return _read_document_pages(full, question, pages)
        if ext in video_frames.KINDS:
            try:
                jpeg, said = video_frames.sheet(full, pages)
            except video_frames.FrameError as e:
                return f"看视频失败: {e}"
            return show_picture(jpeg, ".jpg", os.path.basename(full), question or "这是一段视频按时间抽出来的几帧，左上角是时间。按时间顺序说清每一格里有什么、和前一格比变了什么。", note=f"\n{said}")
        if ext not in _IMAGE_EXTS:
            return (f"读图失败: 扩展名 {ext or '(无)'} 不是支持的图片格式"
                    f"（{', '.join(sorted(_IMAGE_EXTS))}），也不是能排成页看的文档（pdf / docx / pptx / xlsx / xlsm）。"
                    "SVG 是文本、notebook 会自动提取文字，都用 read_file。")
        size = os.path.getsize(full)
        if size > _MAX_IMAGE_BYTES:
            return (f"读图失败: 文件太大（{size} 字节，上限 {_MAX_IMAGE_BYTES}），"
                    "不整份塞进识别请求；先裁剪或压缩再读")
        with open(full, "rb") as f:
            data = f.read()
        if not data:
            return f"读图失败: 空文件 {full}"
        return show_picture(data, ext, os.path.basename(full), question, full=full)
    except Exception as e:
        return f"读图失败: {e}"


def show_picture(data: bytes, ext: str, name: str, question: str = "", note: str = "", full: str = ""):
    """一张图交给模型：主模型能看就直接给，看不了就让识别模型说成文字。note 接在说明后面。"""
    size, b64 = len(data), base64.b64encode(data).decode("ascii")
    # 当前模型能看图：原图直接给它（见 tool_images），常见格式、不太大的才直接给
    from .tool_images import WithImages, model_sees_images
    mime = _DIRECT_MIME.get(ext)
    if mime and size <= _DIRECT_MAX_BYTES and model_sees_images():
        return WithImages(f"[图片 · {name} · {size // 1024} KB]\n直接看图{note}", [(mime, b64)])

    from .models import describe_images_with_vision, get_vision_model_index
    if get_vision_model_index() < 0:
        return ("读图失败: 没有可用的图片识别模型。请在「设置 → 图片识别模型」里选一个"
                "能看图的模型（如 GPT-4o / Claude / Gemini / Qwen-VL），再调 read_image。")
    try:
        vision_name, desc = describe_images_with_vision(question, [(full or f"a{ext}", b64)])
    except Exception as e:
        return f"读图失败: 视觉模型识别出错（{e}）"
    if not desc:
        return f"读图完成: 视觉模型（{vision_name}）没返回可识别的内容 {full or name}"
    # 识别模型看过了，原图不进主模型上下文；挂上只为界面上看得到读的是哪张
    return WithImages(f"[图片识别结果 · {vision_name} · {name}]\n{desc}{note}",
                      [(_VIEW_MIME.get(ext, "image/png"), b64)], to_model=False)


def _read_document_pages(full, question, pages):
    """文档：排成页 → 渲染要看的几页 → 给主模型看，或者交给识别模型。"""
    from . import doc_convert as dc
    from . import state
    from .tool_images import WithImages, model_sees_images
    wanted, pages_note, bad = dc.parse_pages(pages, _DEFAULT_PAGES, _MAX_PAGES)
    if bad:
        return f"看文档失败: {bad}"
    name = os.path.basename(full)
    try:
        made = dc.convert(full, should_stop=lambda: bool(state.stop_flag))
        total, shots = dc.render_pages(made.pdf, wanted) if made.pdf else (0, [])
    except dc.ConvertError as e:
        return f"看文档失败: {name}：{e}"

    notes = list(made.notes)
    if made.removed:
        notes.append(f"去掉了 {made.removed} 处指向文档外面的引用（远程模板、链接的图片或对象、外部数据）才排的版，"
                     "靠它们撑版面的地方和原样会有出入")
    if pages_note and wanted[-1] < total:
        notes.append(pages_note)
    if made.pdf and not shots:
        notes.append(f"没有第 {pages} 页，一共 {total} 页")
    shown = _page_range([p for p, _, _ in shots])
    head = f"[文档页面 · {name} · {made.layout_note()}"
    head += f" · {shown}，共 {total} 页]" if shots else " · 没有页面图]"
    lines = [head, *notes, *made.sheet_lines]

    labels = [made.page_name(p) for p, _, _ in shots]
    images = [(mime, base64.b64encode(data).decode("ascii")) for _, mime, data in shots]
    if not str(pages or "").strip():
        for label, path in made.charts[:_MAX_PAGES]:
            with open(path, "rb") as f:
                images.append(("image/png", base64.b64encode(f.read()).decode("ascii")))
            labels.append(label)
    if not images:
        return "\n".join(lines)
    order = "、".join(labels)
    if model_sees_images():
        return WithImages("\n".join([*lines, f"下面的图依次是：{order}"]), images)

    from .models import describe_images_with_vision, get_vision_model_index
    if get_vision_model_index() < 0:
        # 表格的核对结果不靠看图，照样给；图没看要说清楚
        lines.append("页面图没看：当前模型看不了图，也没有可用的图片识别模型（设置 → 图片识别模型）")
        return WithImages("\n".join(lines), images, to_model=False)
    ask = (f"这些图依次是文档「{name}」的：{order}。按顺序客观说清每张上有什么：标题、正文、表格、图表、图片各在哪。"
           "看到文字被切断、重叠、超出页边的，说出在哪一页的什么位置；没看到就不用提，不要猜。"
           + (f"\n重点回答：{question}" if str(question or "").strip() else ""))
    try:
        vision_name, desc = describe_images_with_vision(
            ask, [(f"page.{'jpg' if mime == 'image/jpeg' else 'png'}", b64) for mime, b64 in images],
            as_question=True)
    except Exception as e:
        lines.append(f"页面图没看成：图片识别模型出错（{e}）")
        return WithImages("\n".join(lines), images, to_model=False)
    lines.append(f"[图片识别结果 · {vision_name} · {order}]\n{desc}" if desc else
                 f"页面图没看成：图片识别模型（{vision_name}）没返回内容")
    return WithImages("\n".join(lines), images, to_model=False)


def _page_range(pages):
    if not pages:
        return ""
    return f"第 {pages[0]} 页" if len(pages) == 1 else f"第 {pages[0]}–{pages[-1]} 页"
