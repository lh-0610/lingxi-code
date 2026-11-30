"""Responses 流里的思考原文：补上 LangChain 丢掉的 ``response.reasoning_text.delta``。

DeepSeek 的 Responses 端点把思考原文按 ``response.reasoning_text.delta`` 一段段流出来。
langchain-openai 只认摘要（``reasoning_summary_text.delta``）和加密内容，原文事件直接丢掉，
于是流式拼出来的思考块是空的（``content: []``）。

空块的后果：灵犀每轮在历史末尾追加一条运行态提醒（user 消息，见
``streaming._append_volatile_context``），DeepSeek 看到后面有 user 消息，就只用我们回传的
思考、不再接它自己存的那份——回传的是空的，模型就看不到上一轮想过什么，每轮从头再想。
实测（2026-11-30）：同一个 4 步任务，空块时后面每轮思考 238–1295 token，带全文时 4–9 token。

做法：包一层 langchain 的流事件转换函数，原函数不处理（返回 None）的
``response.reasoning_text.delta`` 由这里转成思考块的增量，落在当前思考块的 ``content`` 里
（``{"type": "reasoning_text", "text": ...}``，和非流式拿到的块同一形状）。LangChain 按
``index`` 合并增量，拼完就是完整原文。原函数已经处理的事件一律不碰。

这是 patch 一个私有函数：找不到它（langchain 改名 / 改签名）就记一条日志、什么都不做，
退回原来的行为（思考块为空），不影响对话。
"""
import logging

logger = logging.getLogger(__name__)

_FN = "_convert_responses_chunk_to_generation_chunk"
_installed = False


def _wrap(original):
    from langchain_core.messages import AIMessageChunk
    from langchain_core.outputs import ChatGenerationChunk

    def converter(chunk, current_index, current_output_index, current_sub_index, *args, **kwargs):
        result = original(chunk, current_index, current_output_index, current_sub_index, *args, **kwargs)
        try:
            if (getattr(chunk, "type", None) != "response.reasoning_text.delta"
                    or result[3] is not None
                    # 增量必须落在正在流的那一项（思考块 added 时定下的 index）上
                    or getattr(chunk, "output_index", None) != result[1]):
                return result
            block = {
                "type": "reasoning",
                "content": [{"type": "reasoning_text", "text": getattr(chunk, "delta", "") or "",
                             "index": getattr(chunk, "content_index", 0) or 0}],
                "index": result[0],
            }
            return (result[0], result[1], result[2],
                    ChatGenerationChunk(message=AIMessageChunk(content=[block])))
        except Exception as e:      # 补不上就当没这段增量，绝不打断流
            logger.debug(f"思考原文增量没补上: {e}")
            return result

    converter._lingxi_reasoning_text = True
    return converter


def install():
    """装一次；重复调用无副作用。返回装没装上。"""
    global _installed
    if _installed:
        return True
    try:
        from langchain_openai.chat_models import base
        original = getattr(base, _FN)
    except Exception as e:
        logger.warning(f"Responses 思考原文补丁没装上（langchain-openai 结构变了？）: {e}")
        return False
    if not getattr(original, "_lingxi_reasoning_text", False):
        setattr(base, _FN, _wrap(original))
    _installed = True
    return True
