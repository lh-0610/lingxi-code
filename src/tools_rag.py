"""语义检索工具（只读、Plan 放行、不弹确认）：
- search_knowledge：对 config.rag.kb_dir 下的 md 资料库做语义检索，返回带出处的片段，供 agent 据实回答。
  索引由 rag.index.reindex 预先建好（知识库 tab 的「重建索引」或首次检索时提示）。
- semantic_search：按语义在当前项目代码里找函数 / 类 / 代码段（rag/code_index.py，首次使用时后台建索引）。
"""
import os

from langchain_core.tools import tool

from .paths import logger


@tool(parse_docstring=True)
def search_knowledge(query: str, scope: str = "all") -> str:
    """检索知识库里和问题最相关的片段，返回带编号 [1][2] 和出处的片段。只依据这些片段作答并标注来源；检索不到就如实说「知识库中没有」，不要编造。

    Args:
        query: 要检索的问题（自然语言，越贴近问题越好）。
        scope: 只在某个分域里检索（出处路径的第一段就是分域名），默认 "all"。问题明确只针对某一批资料时传它，免得把另一批的说法当答案。
    """
    from . import config
    if not config.RAG_KB_DIR:
        return "知识库未配置：请在 config.json 的 rag.kb_dir 指向一个 md 目录，并先重建索引。"
    if not config.RAG_EMBED_API_KEY:
        return "知识库检索需要 embedding key（默认复用 qwen_api_key），当前为空，请在 config.json 配置。"
    # 会话锚点强校验（工具层是所有发送路径的最后一道闸）：本会话锚定的知识库必须与
    # 当前配置目录一致，避免历史会话（锚定 A）在配置切到 B 后静默检索到 B 的内容。
    try:
        from . import session as _session
        from .rag.index import norm_kb_dir
        _sess = _session.current_session()
    except Exception:
        _sess = None
    _bind_target = None
    if _sess is not None and getattr(_sess, "session_kind", "code") == "rag":
        _cur = norm_kb_dir(config.RAG_KB_DIR)
        _anchor = getattr(_sess, "rag_kb_dir", "") or ""
        if not _anchor:
            _bind_target = _cur   # 空锚点：等检索成功再绑定（失败/不一致的检索不该钉死空会话）
        elif _anchor != _cur:
            return ("本对话锚定的知识库与当前配置目录不同，已停止检索以免答错库——"
                    "请切回该对话原本的知识库目录，或新建一个知识库对话。")
    scope = (scope or "all").strip() or "all"
    if scope != "all":
        # 分域名写错就直接把可用分域告诉模型，别让它对着空结果瞎猜（返回 [] 会被误读成
        # "知识库里没有"，而实际只是域名拼错）。
        from .rag.store import VectorStore
        _cats = VectorStore().categories()
        if _cats and scope not in _cats:
            return f"分域 {scope!r} 不存在。当前知识库的可用分域：{'、'.join(_cats)}（或用 all 检索全部）。"
    try:
        from .rag.retriever import retrieve, format_context, IndexMismatchError
        hits = retrieve(
            query,
            scope=scope,
            embed_model=config.RAG_EMBED_MODEL,
            embed_base_url=config.RAG_EMBED_BASE_URL,
            embed_api_key=config.RAG_EMBED_API_KEY,
            top_k=config.RAG_TOP_K,
            min_score=config.RAG_MIN_SCORE,
            kb_dir=config.RAG_KB_DIR,   # 索引锚校验：换目录/换模型/改切块未重建 → 明确拒绝
            chunk_size=config.RAG_CHUNK_SIZE,
            chunk_overlap=config.RAG_CHUNK_OVERLAP,
            rerank=config.RAG_RERANK,
            rerank_model=config.RAG_RERANK_MODEL,
            rerank_url=config.RAG_RERANK_URL,
            rerank_top_n=config.RAG_RERANK_TOP_N,
        )
    except IndexMismatchError as e:
        # 索引不存在/未建 或 与配置不一致——都不算检索成功，不绑定会话锚点
        return f"知识库索引不可用：{e}"
    except Exception as e:
        logger.warning(f"[RAG] 检索失败: {e}")
        return f"知识库检索出错: {e}"
    # 走到这里说明检索确实跑在一个有效、已建的索引上（未建会在上面抛错）——
    # 此时才把空锚点绑定到当前库（"有效索引未命中"也算成功用过这个库）
    if _bind_target is not None:
        _sess.rag_kb_dir = _bind_target
    if not hits:
        return "知识库中没有与该问题相关的内容（该问题可能不在资料范围内）。"
    return format_context(hits)


def _format_code_hits(res: dict, root: str) -> str:
    from .limits import CODE_SEARCH_SNIPPET_LINES
    hits = res["hits"]
    lines = [f"按语义在项目代码里找到 {len(hits)} 处（越靠前越相关；相关度是余弦相似度，"
             "都很低时多半没有对应的代码）："]
    for i, h in enumerate(hits, 1):
        if h["kind"] == "file":
            sym = f"整个文件（定义了 {h['symbol']}）" if h["symbol"] else "整个文件"
        else:
            sym = f"{h['kind']} {h['symbol']}" if h["symbol"] else "模块级代码"
        flag = "（文件改过，行号可能不准）" if h["stale"] else ""
        lines.append(f"\n[{i}] {h['source']}:{h['start']}-{h['end']}  {sym}（相关度 {h['score']}）{flag}")
        code = h["text"].splitlines()
        for k, ln in enumerate(code[:CODE_SEARCH_SNIPPET_LINES]):
            lines.append(f"{h['start'] + k:>5}| {ln}")
        if len(code) > CODE_SEARCH_SNIPPET_LINES:
            lines.append(f"     …（这块共 {len(code)} 行，用 read_file 看全）")
    for note in res["notes"]:
        lines.append(f"\n注意：{note}")
    if res.get("truncated"):
        lines.append(f"\n注意：项目源码文件太多，有 {res['truncated']} 个没进索引（按路径排序取前面的），"
                     "没找到时再用 search_files 搜。")
    return "\n".join(lines)


@tool(parse_docstring=True)
def semantic_search(query: str, max_results: int = 5, path: str = "") -> str:
    """按意思在当前项目的代码里找相关的函数 / 类 / 代码段，返回 路径:起止行 和代码片段。只知道「它做什么」、不知道叫什么名字时用（如「哪里处理登录超时」「token 在哪写进磁盘」）；知道要搜的确切文字或正则用 search_files，知道符号名找定义用 find_definition，要弄清一个牵涉多个文件的问题派 explore。结果是候选，动手前用 read_file 核对。首次使用会在后台给项目建索引，建好之前会如实说明，这时改用 search_files。

    Args:
        query: 用自然语言描述要找的代码做什么，中英文都行。
        max_results: 返回几处（1–15）。
        path: 只在这个子目录（相对项目根）里找，留空为整个项目。
    """
    from .rag import code_index
    from .tools_common import _project_cwd, no_project_dir

    query = (query or "").strip()
    if not query:
        return "失败：query 为空，请用一句话描述要找的代码做什么。"
    ecfg = code_index.EmbedConfig.from_config()
    missing = ecfg.missing()
    if missing:
        return (f"semantic_search 不可用：{missing}。它和知识库共用嵌入配置，配好之前请用 "
                "search_files 按关键词 / 正则搜索、find_definition 按名字找定义。")
    from . import session as _session
    sess = _session.current_session()
    wt, proj = getattr(sess, "worktree", None), getattr(sess, "project", None)
    if (getattr(sess, "is_subagent", False) and wt and proj
            and os.path.normcase(os.path.abspath(wt)) != os.path.normcase(os.path.abspath(proj))):
        # spawn_agents 的子 Agent 在自己的 worktree 副本里：每个副本各建一遍索引太贵
        return "semantic_search 在并行子 Agent 的工作副本里不可用。请用 search_files / find_definition。"
    root = _project_cwd()
    if not root or not os.path.isdir(root):
        return "semantic_search 不可用：当前没有项目目录。请用 search_files。"
    try:
        if os.path.samefile(root, no_project_dir()):
            return "semantic_search 只在打开了项目时可用（当前是无项目的全局工作区）。请用 search_files。"
    except OSError:
        pass
    max_results = max(1, min(15, int(max_results or 5)))
    try:
        res = code_index.search(root, query, ecfg, top_k=max_results, path_prefix=path or "")
    except code_index.NotReady as e:
        return (f"{e}索引还不能用，这次没有检索（不是「没找到」）。请先用 search_files 按关键词 / "
                "正则搜索，或 code_map 看结构；过一会儿再用 semantic_search。")
    except Exception as e:
        logger.warning(f"[代码索引] 检索失败: {e}")
        return (f"semantic_search 出错：{e}。这次没有检索（不是「没找到」），请改用 search_files。")
    if not res["hits"]:
        where = f"「{path}」下" if path else "项目里"
        return f"索引已建好，但{where}没有检索到代码（共索引 {res['files']} 个文件）。换个说法再试，或用 search_files。"
    return _format_code_hits(res, root)
