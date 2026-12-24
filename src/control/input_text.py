"""用户输入 → 发给模型的内容：图片块、程序追加的提示（@ 引用、图片路径），以及把提示剥回去。

追加和剥掉放在一起：剥的时候靠提示的开头认，两边改一处就要一起改。
"""
import os
import re

from .. import agent

_MENTION_HINT = "[用户用 @ 引用了以下文件/目录"
_IMAGES_HINT = "[本次随消息上传了"


def expand_file_mentions(text: str) -> str:
    """扫描 @相对路径，【不注入文件内容】，而是末尾追加强提示，让 AI 自己用
    read_file / list_directory 工具读取（历史干净 + 与工具体系一致）。"""
    from ..tools_common import _project_cwd
    project_root = _project_cwd()          # 与工具 cwd 同源（无项目时是无项目工作区）
    refs = []
    for m in re.finditer(r'(?<!\S)@([^\s@]+)', text):
        rel_path = m.group(1)
        abs_path = os.path.join(project_root, rel_path)
        if os.path.isdir(abs_path):
            refs.append((rel_path, "目录", "list_directory"))
        elif os.path.isfile(abs_path):
            refs.append((rel_path, "文件", "read_file"))
    if not refs:
        return text
    lines = [f"  - {rel}（{kind}）→ 用 {tool} 读取" for rel, kind, tool in refs]
    hint = (
        f"\n\n{_MENTION_HINT}，请【务必先调用对应工具读取其内容】"
        "再据此回答，不要凭空作答]：\n" + "\n".join(lines)
    )
    return text + hint


def add_image_paths(text: str, images) -> str:
    """上传/拖拽/粘贴的图片都带本地路径——把路径注入给模型（像 @文件一样），需要把图片
    当文件处理时它能拿去用。视觉看图仍走 base64 block，这里只多给个"文件句柄"。"""
    if not images:
        return text
    paths = "、".join(p for p, _ in images)
    hint = (f"{_IMAGES_HINT} {len(images)} 张图片，本地路径"
            f"（需要把图片当文件处理时可直接把路径传给工具）：{paths}]")
    return (text + "\n\n" + hint) if text else hint


def strip_injected_hints(text: str) -> str:
    """剥掉发送时程序追加给模型的提示（@ 引用要先读文件、上传图片的本地路径），只留用户
    自己打的字。编辑消息和重画历史里的用户气泡都用它——气泡里只该是用户的原话，
    编辑重发时不剥掉的话提示会越叠越多。"""
    text = text or ""
    cut = len(text)
    for marker in (_MENTION_HINT, _IMAGES_HINT):
        i = text.find(marker)
        if i != -1:
            cut = min(cut, i)
    return text[:cut].rstrip()


def image_block(ext, b64):
    """根据当前模型类型，构造正确格式的图片内容块
    - Anthropic 协议 (mimo, anthropic): {"type": "image", "source": {...}}
    - OpenAI 协议 (cloud, ollama, etc): {"type": "image_url", "image_url": {...}}
    """
    mime = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png",
            "gif": "gif", "bmp": "bmp", "webp": "webp"}.get(ext, "png")
    mtype = agent.MODEL_LIST[agent.current_model_index][1]
    if mtype in ("anthropic", "mimo"):
        return {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": f"image/{mime}",
                "data": b64,
            }
        }
    return {
        "type": "image_url",
        "image_url": {"url": f"data:image/{mime};base64,{b64}"}
    }


def content_with_images(text, images) -> list:
    """Anthropic / MiMo 官方建议：图片在前、文字在后，模型才能正确关联问题与图片。"""
    content = [image_block(os.path.splitext(path)[1].lower().lstrip("."), b64) for path, b64 in images]
    if text:
        content.append({"type": "text", "text": text})
    return content


# ── @ 列表的模糊匹配 ──

def fuzzy_score(query: str, text: str) -> int:
    """简单的子序列模糊匹配得分，用于后续排序（阶段2预置接口）。"""
    qi = 0
    score = 0
    prev_match = False
    for ch in text.lower():
        if qi < len(query) and ch == query[qi]:
            score += 10 if prev_match else 5  # 连续匹配加分
            # 路径分隔符后匹配额外加分（更像文件名匹配）
            if not prev_match and score > 5:
                score += 2
            prev_match = True
            qi += 1
        else:
            prev_match = False
    return score if qi == len(query) else -1


def fuzzy_match_positions(query: str, text: str):
    """子序列匹配，返回 (score, positions)。

    positions: query 各字符在 text.lower() 中命中的下标列表；
    未完全匹配时返回 (-1, [])。
    """
    q = query.lower()
    t = text.lower()
    qi = 0
    score = 0
    prev_match = False
    positions = []
    for i, ch in enumerate(t):
        if qi < len(q) and ch == q[qi]:
            score += 10 if prev_match else 5
            if not prev_match and score > 5:
                score += 2
            prev_match = True
            positions.append(i)
            qi += 1
        else:
            prev_match = False
    return (score, positions) if qi == len(q) else (-1, [])
