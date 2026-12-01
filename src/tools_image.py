"""读图工具：当前模型能看图时把原图直接交给它；看不了图时交给视觉模型识别，返回文本描述。

直接给图走 tool_images.WithImages（工具照旧返回字符串，图挂在上面，streaming 存进历史时拼成
图片块；Anthropic / MiMo 协议不走这条）。看不了图时复用用户上传图片时**非视觉模型**走的同一条
OCR 桥接（models.describe_images_with_vision）：读图 → 视觉模型转文本 → 当普通字符串结果交回，
代价是拿到的是识别文本而非原图。

闸门与 fetch_url / web_search 同类（只读 + 网络外发）：进 Plan 只读白名单、可并行、
不建运行记录；**不进遥控只读白名单**（网络外发默认不给远程），也不进 explore 子代理
工具集（子代理不给网络工具）。
"""
import base64
import os

from langchain_core.tools import tool

from .tools_common import _resolve_path, _subagent_path_rejection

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


@tool(parse_docstring=True)
def read_image(path: str, question: str = "") -> str:
    """读一张图片看（截图里的报错、设计稿、图表、照片里的文字）。当前模型能看图时图片直接交给你看；看不了图时用图片识别模型转成文字交回（那是识别结果，不是原图）。

    Args:
        path: 图片路径（png / jpg / gif / bmp / webp / tiff）。
        question: 交给识别模型时想让它侧重什么，如「读出完整的报错和行号」。
    """
    try:
        full = _resolve_path(path)
        reject = _subagent_path_rejection(full, "文件")
        if reject:
            return reject
        if not os.path.isfile(full):
            return f"读图失败: 不是文件或不存在 {full}"
        ext = os.path.splitext(full)[1].lower()
        if ext not in _IMAGE_EXTS:
            return (f"读图失败: 扩展名 {ext or '(无)'} 不是支持的图片格式"
                    f"（{', '.join(sorted(_IMAGE_EXTS))}）。"
                    "SVG 是文本、PDF / notebook 会自动提取文字，都用 read_file。")
        size = os.path.getsize(full)
        if size > _MAX_IMAGE_BYTES:
            return (f"读图失败: 文件太大（{size} 字节，上限 {_MAX_IMAGE_BYTES}），"
                    "不整份塞进识别请求；先裁剪或压缩再读")
        with open(full, "rb") as f:
            data = f.read()
        if not data:
            return f"读图失败: 空文件 {full}"
        b64 = base64.b64encode(data).decode("ascii")

        # 当前模型能看图：原图直接给它（见 tool_images），常见格式、不太大的才直接给
        from .tool_images import WithImages, model_sees_images
        mime = _DIRECT_MIME.get(ext)
        if mime and size <= _DIRECT_MAX_BYTES and model_sees_images():
            return WithImages(f"[图片 · {os.path.basename(full)} · {size // 1024} KB]\n直接看图", [(mime, b64)])

        from .models import describe_images_with_vision, get_vision_model_index
        if get_vision_model_index() < 0:
            return ("读图失败: 没有可用的图片识别模型。请在「设置 → 图片识别模型」里选一个"
                    "能看图的模型（如 GPT-4o / Claude / Gemini / Qwen-VL），再调 read_image。")
        try:
            vision_name, desc = describe_images_with_vision(question, [(full, b64)])
        except Exception as e:
            return f"读图失败: 视觉模型识别出错（{e}）"
        if not desc:
            return f"读图完成: 视觉模型（{vision_name}）没返回可识别的内容 {full}"
        # 识别模型看过了，原图不进主模型上下文；挂上只为界面上看得到读的是哪张
        return WithImages(f"[图片识别结果 · {vision_name} · {os.path.basename(full)}]\n{desc}",
                          [(_VIEW_MIME.get(ext, "image/png"), b64)], to_model=False)
    except Exception as e:
        return f"读图失败: {e}"