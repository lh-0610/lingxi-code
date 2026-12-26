"""长期记忆存储（跨会话持久化）。

- 独立于 memory.py（那个管会话历史，这个管长期记忆）
- scope：GLOBAL 是所有项目，别的是一个项目的路径（scope_of），只在那个项目里用
- suggested：聊天里自动挑出来、等用户点头的（auto_memory.py），点了才进 memories；declined：点过「不用」的，不再提
- 使用 threading.RLock 串行化所有读写（参考 memory.py 模式）
- 存储文件：chat_memory/long_term_memory.json
- 文件不存在/损坏时静默返回空，不崩主流程
"""
import os
import json
import uuid
import threading
from datetime import datetime

from .paths import logger, memory_dir, long_term_memory_file
from .limits import MEMORY_FACT_MAX_LENGTH


# 串行化 chat_memory/long_term_memory.json 的读-改-写。
# 用 RLock 是因为同一线程内可能嵌套调用。
_LOCK = threading.RLock()
GLOBAL = "global"
DECLINED_MAX, SUGGESTED_MAX = 200, 30

# 存储文件路径(按当前用户上下文动态解析)→ paths.long_term_memory_file()


def _ensure_file():
    """确保存储文件存在，不存在则创建空结构。"""
    with _LOCK:
        os.makedirs(memory_dir(), exist_ok=True)
        if not os.path.exists(long_term_memory_file()):
            with open(long_term_memory_file(), "w", encoding="utf-8") as f:
                json.dump({"memories": []}, f, ensure_ascii=False, indent=2)


class MemoryStoreError(Exception):
    """这次没读成 / 没写成磁盘。调用方要如实告诉模型，不能当成「已记住」「已删除」。"""


class _MemoryLoadError(MemoryStoreError):
    """读取记忆文件时的非"损坏"错误（如文件被占用 / 临时 IO 错）。

    区别于 JSON 损坏：这类错误**不能**当成空结构返回，否则后续 _save 会把空写回去、
    把真实记忆清光。调用方（add/delete 等会写盘的）遇到它要中止本次操作，绝不 _save。
    """


def _load() -> dict:
    """加载记忆数据。

    - 文件**真损坏**（JSON 解析失败 / 结构不对）→ 返回空结构（可被覆盖重置）。
    - 文件**读取异常**（IO / 被占用等瞬时错）→ 抛 _MemoryLoadError，**不**返回空，
      避免后续 _save 把空结构写回去导致记忆全丢。
    """
    _ensure_file()
    with _LOCK:
        try:
            with open(long_term_memory_file(), "r", encoding="utf-8") as f:
                raw = f.read()
        except UnicodeDecodeError as e:
            # 字节级损坏（非法编码）= 真损坏，重置允许重建
            logger.warning(f"长期记忆文件编码损坏，已重置: {e}")
            return {"memories": []}
        except OSError as e:
            # IO / 权限 / 文件被占用 = 瞬时错误，绝不当空返回（否则后续 _save 会写空丢数据）
            logger.warning(f"读取长期记忆失败（瞬时，跳过本次操作）: {e}")
            raise _MemoryLoadError(getattr(e, "strerror", None) or str(e)) from e
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            # JSON 语法损坏 = 真损坏，重置
            logger.warning(f"长期记忆文件损坏，已重置: {e}")
            return {"memories": []}
        if not isinstance(data, dict) or "memories" not in data:
            return {"memories": []}
        return data


def _save(data: dict):
    """原子保存（和会话文件同一个出口：临时文件 → os.replace，被占用时短暂重试）。

    崩溃 / 断电时要么是旧文件、要么是新文件，不会留下半截损坏的 JSON——
    对"珍贵且不可重建"的长期记忆很重要。写不进去抛 MemoryStoreError：以前只记一条日志，
    remember 照样回「已记住」，磁盘上什么都没变（审查 D8）。
    """
    from .memory import _atomic_write_json
    with _LOCK:
        try:
            _atomic_write_json(long_term_memory_file(), data)
        except Exception as e:
            logger.error(f"保存长期记忆失败: {e}")
            raise MemoryStoreError(getattr(e, "strerror", None) or str(e)) from e


def scope_of(project) -> str:
    """只跟这个项目有关的记在哪；没有项目就是全局。"""
    return os.path.normcase(os.path.normpath(project)) if project else GLOBAL


def _normalize_text(text: str) -> str:
    """规范化文本用于去重比较。"""
    return " ".join(text.split()).lower()


def _one_line(text) -> str:
    """一条就是一行：它原样进系统提示，带着换行就能在里面冒充另起的一节。"""
    text = " ".join(str(text or "").split())
    return text[:MEMORY_FACT_MAX_LENGTH] + "..." if len(text) > MEMORY_FACT_MAX_LENGTH else text


def _has(rows, text, scope) -> bool:
    """这个范围里（和管所有项目的里）有没有一样的。"""
    return any(_normalize_text(m.get("text", "")) == _normalize_text(text) and m.get("scope") in (scope, GLOBAL) for m in rows)


def add_memory(text: str, scope: str = "global") -> dict:
    """添加一条长期记忆（自动去重）。
    
    Args:
        text: 一句话事实（短）
        scope: 记忆范围，默认 "global"
    
    Returns:
        添加的记忆条目，如果已存在（或内容为空）则返回 None；读写磁盘失败抛 MemoryStoreError
    """
    text = _one_line(text)
    if not text:
        return None

    with _LOCK:                # 读 - 改 - 写整段持锁：两个会话同时记，后写的不能盖掉先写的
        data = _load()         # 读失败（瞬时）直接抛出去：绝不写盘，否则可能把空结构覆盖真实记忆
        if _has(data["memories"], text, scope):
            logger.info(f"记忆已存在，跳过: {text}")
            return None

        # 生成新条目
        mem_id = uuid.uuid4().hex[:8]  # 随机 id，避免同毫秒撞 ID
        new_mem = {
            "id": mem_id,
            "text": text,
            "created": datetime.now().isoformat(),
            "scope": scope,
        }

        data["memories"].append(new_mem)
        _save(data)
    logger.info(f"添加长期记忆: {text}")
    return new_mem


def known(project=None) -> tuple[list, list[str]]:
    """(这个项目里管用的那些, 等着点头的和点过「不用」的那些话)。读不了抛 MemoryStoreError。"""
    data, mine = _load(), (GLOBAL, scope_of(project))
    kept, waiting = ([m for m in data.get(part) or [] if m.get("id") and m.get("text") and m.get("scope") in mine] for part in ("memories", "suggested"))
    return kept, [*(data.get("declined") or []), *(m["text"] for m in waiting)]


def suggest(text, scope=GLOBAL, replaces="") -> bool:
    """放进等用户点头的那一堆。replaces：点了「记住」就换掉的那一条的编号；只管一个项目的换不掉管所有项目的，两条都留着。返回放没放进去。"""
    text = _one_line(text)
    with _LOCK:
        data = _load()
        if scope != GLOBAL and any(m.get("id") == replaces and m.get("scope") == GLOBAL for m in data["memories"]):
            replaces = ""
        waiting = data.setdefault("suggested", [])
        if not text or _has([*data["memories"], *waiting], text, scope):
            return False
        waiting.append({"id": uuid.uuid4().hex[:8], "text": text, "created": datetime.now().isoformat(), "scope": scope, **({"replaces": replaces} if replaces else {})})
        del waiting[:-SUGGESTED_MAX]
        _save(data)
        return True


def suggestions() -> list:
    """等用户点头的，新的在前。读不了抛 MemoryStoreError。"""
    return list(reversed(_load().get("suggested") or []))


def all_kept() -> list:
    """记住了的，不分全局还是哪个项目。读不了抛 MemoryStoreError。"""
    return [m for m in _load()["memories"] if isinstance(m, dict) and m.get("id") and m.get("text")]


def settle(mem_id, keep) -> bool:
    """用户点了：记住 / 不用。返回还有没有这一条。"""
    with _LOCK:
        data = _load()
        one = next((m for m in data.get("suggested") or [] if m.get("id") == mem_id), None)
        if one is None:
            return False
        data["suggested"] = [m for m in data["suggested"] if m is not one]
        if keep:
            old = one.pop("replaces", "")
            data["memories"] = [m for m in data["memories"] if not old or m.get("id") != old]
            if not _has(data["memories"], one["text"], one.get("scope")):        # 等着点头的时候模型自己又记了一遍
                data["memories"].append({**one, "created": datetime.now().isoformat()})
        else:
            data["declined"] = [*(data.get("declined") or []), one["text"]][-DECLINED_MAX:]
        _save(data)
        return True


def rewrite(mem_id, text) -> bool:
    """改一条的字。返回还有没有这一条。"""
    text = _one_line(text)
    with _LOCK:
        data = _load()
        one = next((m for m in data["memories"] if m.get("id") == mem_id), None)
        if one is None or not text:
            return False
        one["text"] = text
        _save(data)
        return True


def list_memories(scope: str = "global") -> list:
    """列出指定范围的所有记忆。
    
    Args:
        scope: 记忆范围，默认 "global"
    
    Returns:
        记忆条目列表
    """
    try:
        data = _load()
    except _MemoryLoadError:
        return []  # 读失败：本次当作没有记忆，不影响下次（且没写盘，无数据风险）
    return [m for m in data["memories"] if m.get("scope") == scope]


def delete_memory(mem_id: str) -> bool:
    """删除指定 ID 的记忆。
    
    Args:
        mem_id: 记忆 ID
    
    Returns:
        有没有这条（有就删了）；读写磁盘失败抛 MemoryStoreError
    """
    with _LOCK:
        data = _load()
        original_len = len(data["memories"])
        data["memories"] = [m for m in data["memories"] if m.get("id") != mem_id]

        if len(data["memories"]) < original_len:
            _save(data)
            logger.info(f"删除长期记忆: {mem_id}")
            return True
    return False


def search_memories(query: str, scope: str = "global") -> list:
    """按关键词搜索记忆。
    
    Args:
        query: 搜索关键词
        scope: 记忆范围，默认 "global"
    
    Returns:
        匹配的记忆条目列表；读不了文件抛 MemoryStoreError（不能当成「没有匹配」）
    """
    query_lower = query.strip().lower()
    if not query_lower:
        return []
    data = _load()

    results = []
    for mem in data["memories"]:
        if mem.get("scope") != scope:
            continue
        if query_lower in mem.get("text", "").lower():
            results.append(mem)
    return results


def render_memories_for_prompt(scope: str = "global", max_chars: int = 4000, project=None) -> str:
    """渲染记忆为 system prompt 注入文本。
    
    Args:
        scope: 记忆范围，默认 "global"
        project: 现在的项目：只跟它有关的那些也带上
        max_chars: 最大字符数，超出时保留最近的
    
    Returns:
        渲染后的文本，无记忆时返回空字符串
    """
    memories = list_memories(scope) + (list_memories(scope_of(project)) if project else [])
    if not memories:
        return ""
    
    # 按创建时间排序（最新的在前）
    memories.sort(key=lambda m: m.get("created", ""), reverse=True)
    
    lines = []
    lines.append("【关于用户的长期记忆（你应自然地运用这些，不要生硬复述）】")
    
    total_chars = 0
    for mem in memories:
        text = " ".join(mem.get("text", "").split())     # 以前存的可能带换行
        if not text:
            continue
        line = f"- {text}" + ("（只管这个项目）" if mem.get("scope") != GLOBAL else "")
        if total_chars + len(line) + 1 > max_chars:
            break
        lines.append(line)
        total_chars += len(line) + 1  # +1 for newline
    
    return "\n".join(lines)
