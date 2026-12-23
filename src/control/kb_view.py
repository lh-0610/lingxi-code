"""侧栏的知识库卡片画什么：目录名、状态词、说明、两个按钮，全算成数据。

Qt 侧栏（ui/rag_sidebar.py）和网页侧栏（ui/web_sidebar.py）画的是同一份。六态见 rag_sidebar 的模块说明。
"""
import os

from .. import config

_WORDS = {"ok": "就绪", "reading": "读取中…", "indexing": "索引中…", "stale": "需要重建", "error": "出错了", "none": ""}


def folder_name() -> str:
    """当前知识库目录的名字；没选目录是空串。"""
    kb = config.RAG_KB_DIR or ""
    return os.path.basename(kb.rstrip("/\\")) or kb


def describe(state, text, tip="", *, word="") -> dict:
    """none 态没有库名：标题改成引导语、只留「选择目录」主按钮。"""
    none = state == "none"
    return {"state": state, "name": "还没选知识库目录" if none else folder_name(),
            "name_tip": "" if none else config.RAG_KB_DIR or "",
            "icon": "" if none else "triangle-alert.svg" if state == "error" else "book.svg",
            "word": word or _WORDS.get(state, ""), "text": text, "tip": tip or text, "busy": state == "indexing",
            "reindex": "" if none else "重试" if state == "error" else "重建索引", "reindex_main": state == "stale",
            "pick_main": none}


def of_index(kb, st) -> dict:
    """读到的索引状态（rag.retriever.index_status 的结果，或者读的时候出的错）→ describe 的参数。"""
    if not isinstance(st, dict):
        return {"state": "error", "text": f"状态读取失败：{st}", "tip": f"{st}\n{kb}", "word": "读取失败"}
    if not st["ok"]:
        return {"state": "stale", "text": f"{st['reason']}。", "tip": f"{st['reason']}\n{kb}"}
    # 分域信息进 tooltip：多域库检索时按域配额取，用户该能一眼看到库里分了哪几域
    cats = st.get("categories") or []
    text, tip = f"{st['chunks']} 块", kb
    if len(cats) > 1:
        text += f" · {len(cats)} 个分域：{'、'.join(cats)}"
        tip += f"\n分域：{'、'.join(cats)}"
    return {"state": "ok", "text": text, "tip": tip}


def empty_note() -> str:
    """知识库还没有对话时的一句说明：新建后会从哪个库检索。"""
    name = folder_name()
    return f"新建一个，回答会从 {name} 里检索资料，并标出出处。" if name else "先在上面选好知识库目录，再新建对话。"
