"""工具结果带图：当前主模型能看图时，截图 / 读图直接把原图交给它，不再先让识别模型转成文字。

以前截图、读图一律另调一次图片识别模型，按一个问题看图、转成文字交回——哪怕主模型自己就能
看图（DeepSeek V4.1 Flash 就是，第四次簿记复测里识别模型和主模型是同一个）。转述有损：没问到
的就没了，看错了主模型也发现不了，纳付书前后裁了五六次；每次还多一次十几秒的调用。直接给图
主模型自己看，一张 980×600 的截图只多约 380 个输入 token（2026-11-30 实测）。

工具照旧返回字符串（打码、账本、日志、界面都按文字走），图片挂在 ``WithImages.images`` 上，
streaming 存进历史时才拼成「文字 + 图片块」。图片块用 OpenAI 风格的 ``image_url``，和用户
贴图同一种格式（LangChain 发 Responses 时转成 input_image，实测能读出图里的数）。

只在 OpenAI 风格协议上直接给图：Anthropic / MiMo 在 tool_result 里带图有过
「Multimodal data is corrupted」（images._strip_images_in_followup_rounds），没实测前照旧走识别模型。

界面上也要看得到这些图（用户要看灵犀截了什么）：streaming 把图存成 chat_memory/tool_images/
下的文件，文件名记在 ToolMessage 的 ``lingxi_images`` 里（随会话落盘，重画历史照样画，删会话时
一起删）。交给识别模型的那种（``to_model=False``）不进模型上下文，只给界面看。
"""
import base64
import os
import re
import uuid


class WithImages(str):
    """工具结果文字，外加这次看的图 ``[(mime, base64), ...]``。

    ``to_model=True``：图直接交给主模型看（拼进 ToolMessage）；False：图已经交给识别模型转成
    文字了，只存下来给界面看。"""

    def __new__(cls, text, images, to_model=True):
        obj = super().__new__(cls, text)
        obj.images = list(images)
        obj.to_model = to_model
        return obj


_VIEW_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp",
             "image/bmp": "bmp", "image/tiff": "tiff"}
# 只认自己起的名字：会话文件是能手改的，不让它指到别处的文件（删会话时要按名字删）
_VIEW_NAME = re.compile(r"^[0-9a-f]{32}\.(png|jpg|gif|webp|bmp|tiff)$")


def view_dir() -> str:
    from .paths import memory_dir
    return os.path.join(memory_dir(), "tool_images")


def save_for_view(images) -> list:
    """把工具看的图存成文件给界面用，返回文件名（存不下的跳过，不影响工具结果）。"""
    names = []
    for mime, b64 in images or []:
        try:
            data = base64.b64decode(b64)
            if not data:
                continue
            os.makedirs(view_dir(), exist_ok=True)
            name = f"{uuid.uuid4().hex}.{_VIEW_EXT.get(mime, 'png')}"
            with open(os.path.join(view_dir(), name), "wb") as f:
                f.write(data)
            names.append(name)
        except Exception:
            continue
    return names


def clean_view_names(names) -> list:
    """认得出的图文件名（会话文件里读出来的、消息上记的，认不出的丢掉）。"""
    return [n for n in names if isinstance(n, str) and _VIEW_NAME.match(n)] if isinstance(names, list) else []


def view_names(msg) -> list:
    """ToolMessage 上记的图的文件名。"""
    return clean_view_names((getattr(msg, "additional_kwargs", None) or {}).get("lingxi_images"))


def view_path(name: str) -> str:
    return os.path.join(view_dir(), name)


def discard_views(names):
    for n in names or []:
        if isinstance(n, str) and _VIEW_NAME.match(n):
            try:
                os.remove(view_path(n))
            except OSError:
                pass


def model_sees_images() -> bool:
    """这一轮的主模型能不能直接看工具结果里的图。"""
    from . import state
    from .models import MODEL_LIST, current_model_supports_vision
    try:
        mtype = MODEL_LIST[state.current_model_index][1]
    except Exception:
        return False
    return current_model_supports_vision() and mtype not in ("anthropic", "mimo")


def tool_content(text, images):
    """存进 ToolMessage 的内容：有图 → 文字块 + 图片块；没图 → 原样的字符串。"""
    if not images:
        return text
    return [{"type": "text", "text": text}] + [
        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}
        for mime, b64 in images]


IMAGE_PLACEHOLDER = "[这里原有一张图，已不在上下文里]"


def is_image_block(block) -> bool:
    return isinstance(block, dict) and block.get("type") in ("image_url", "image")


def content_without_images(content, placeholder=IMAGE_PLACEHOLDER) -> str:
    """消息内容的文字部分，图片块换成一行占位（回收、截断、换成看不了图的模型时用）。
    绝不把 base64 当文字带出去。"""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return str(content or "")
    parts = []
    for b in content:
        if isinstance(b, str):
            parts.append(b)
        elif is_image_block(b):
            parts.append(placeholder)
        elif isinstance(b, dict) and isinstance(b.get("text"), str):
            parts.append(b["text"])
    return "\n".join(p for p in parts if p)


def has_images(content) -> bool:
    return isinstance(content, list) and any(is_image_block(b) for b in content)
