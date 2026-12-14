"""项目代码的语义索引（semantic_search 的后端）：按符号切块 → 嵌入 → 存进向量库，按文件增量更新。

- 每个项目一个索引，项目键 = 项目根真实路径的哈希。向量放 paths.code_index_dir()/chroma
  （复用 rag.store.VectorStore，collection 名 kb_code_<键>_v1），每个文件索引时的 mtime / 大小 /
  内容哈希记在 code_index_dir()/<键>.json（下面叫「清单」）。目录都在调用时取，跟着数据根走。
- 哪些文件：git 仓库按 `git ls-files -co --exclude-standard`（遵守 .gitignore，含未跟踪的新文件），
  不是 git 仓库就遍历、跳过依赖 / 构建目录（和 search_files、code_map 同一套 code_graph.project_files）；
  只收 codeintel.SOURCE_EXTENSIONS 里的源码，跳过二进制、超大文件、压缩过的代码。
- 增量：先比 mtime + 大小，变了再读内容算哈希，哈希也变了才重新切块；改过的文件里没变的块按
  嵌入文本的哈希复用旧向量，只嵌真正变了的块。删掉的文件把它的块移出索引。
- 换了嵌入模型 / 端点或切块规则（CHUNKER_VERSION）：旧向量不能再比，整个索引作废重建。
- 首次建索引、或一次改动太多文件：放后台线程做，工具先如实说「还在建、进度多少」；改动少就当场更新。
- 崩溃安全：处理一批文件时先把它们从清单里摘掉并落盘，再删旧块、加新块，最后记回清单。中途崩了，
  下次这些文件不在清单里，会被当成新文件重做（加块前总会先删一遍同名来源的块）；索引里残留的
  不在清单上的来源，在一次完整更新结束时清掉。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time

from .. import paths
from ..limits import (
    CODE_INDEX_FIRST_WAIT_S,
    CODE_INDEX_MAX_FILE_BYTES,
    CODE_INDEX_MAX_FILES,
    CODE_INDEX_MAX_LINE_CHARS,
    CODE_INDEX_RETRY_AFTER_S,
    CODE_INDEX_SYNC_FILES,
)
from ..paths import logger
from . import embed as _embed
from .code_chunk import chunk_code, ehash, embed_text
from .store import VectorStore

# 切块规则变了就加一：旧索引里的块边界、嵌入文本格式和现在的对不上，整库重建
CHUNKER_VERSION = 1
_STATE_VERSION = 1
# 一批处理多少个文件再落一次盘（清单 + 向量）：太小频繁写清单，太大中途崩了重做得多
_BATCH_FILES = 20
# 嵌入请求分组并发：每组交给 embed_texts（它再按 10 条一批发），同时最多几组在飞
_EMBED_GROUP = 50
_EMBED_WORKERS = 4
_SKIP_SUFFIXES = (".min.js", ".min.mjs", ".bundle.js", ".chunk.js", "_pb2.py", ".pb.go", ".g.dart")

_JOBS: dict[str, "_Job"] = {}
_JOBS_LOCK = threading.Lock()
_KEY_LOCKS: dict[str, threading.Lock] = {}


class EmbedConfig:
    """嵌入配置（模型 / 端点 / key），在用的时候从 config 读。"""

    def __init__(self, model: str, base_url: str, api_key: str):
        self.model, self.base_url, self.api_key = model or "", base_url or "", api_key or ""

    @classmethod
    def from_config(cls) -> "EmbedConfig":
        from .. import config
        return cls(config.RAG_EMBED_MODEL, config.RAG_EMBED_BASE_URL, config.RAG_EMBED_API_KEY)

    def missing(self) -> str:
        """没配好时说缺什么；配好了返回 ""。"""
        if not self.api_key:
            return "嵌入 API key 为空（config.json 的 rag.embed_api_key，默认复用 qwen_api_key）"
        if not self.model:
            return "嵌入模型为空（config.json 的 rag.embed_model）"
        if not self.base_url:
            return "嵌入端点为空（config.json 的 rag.embed_base_url，默认复用千问兼容端点）"
        return ""

    def anchor(self) -> dict:
        return {"embed_model": self.model, "embed_base_url": self.base_url.strip().rstrip("/"),
                "chunker": CHUNKER_VERSION}

    def embed(self, texts: list[str]) -> list[list[float]]:
        """按输入顺序返回向量。量大时分组并发请求：首次给几百个文件建索引是上千次请求，
        一个个串着发要十来分钟。"""
        def one(group):
            # 走模块属性：测试把 rag.embed.embed_texts 换成假嵌入
            return _embed.embed_texts(group, model=self.model, base_url=self.base_url, api_key=self.api_key)
        groups = [texts[i:i + _EMBED_GROUP] for i in range(0, len(texts), _EMBED_GROUP)]
        if len(groups) <= 1:
            return one(texts) if texts else []
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(_EMBED_WORKERS, thread_name_prefix="code-embed") as ex:
            parts = list(ex.map(one, groups))
        return [v for part in parts for v in part]


# ── 项目键 / 存储位置 ──

def norm_root(root: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(root)))


def project_key(root: str) -> str:
    return hashlib.sha1(norm_root(root).encode("utf-8")).hexdigest()[:16]


def _state_path(key: str) -> str:
    return os.path.join(paths.code_index_dir(), f"{key}.json")


def _store(key: str) -> VectorStore:
    return VectorStore(f"code_{key}", root=paths.code_index_dir())


def _key_lock(key: str) -> threading.Lock:
    """这个项目索引的更新锁。按清单文件路径区分：同一项目在不同数据根（测试 / 多用户）下是两份索引。"""
    with _JOBS_LOCK:
        return _KEY_LOCKS.setdefault(_state_path(key), threading.Lock())


def _load_state(key: str) -> dict | None:
    try:
        with open(_state_path(key), encoding="utf-8") as f:
            st = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        logger.warning(f"[代码索引] 清单读不出来，按未建索引处理: {e}")
        return None
    if not isinstance(st, dict) or st.get("version") != _STATE_VERSION or not isinstance(st.get("files"), dict):
        return None
    return st


def _save_state(key: str, st: dict) -> None:
    path = _state_path(key)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(tmp, path)


# ── 收哪些文件 ──

def _skip_reason(rel: str, data: bytes) -> str:
    """不该进索引的文件说原因；该进返回 ""。"""
    if rel.lower().endswith(_SKIP_SUFFIXES):
        return "生成 / 压缩的代码"
    if b"\0" in data[:8192]:
        return "二进制"
    if any(len(ln) > CODE_INDEX_MAX_LINE_CHARS for ln in data.split(b"\n")):
        return "有超长行（压缩过的代码 / 数据）"
    return ""


def list_files(root: str) -> tuple[list[tuple[str, str, int, int]], int]:
    """项目里要索引的源码文件：([(绝对路径, 相对路径, mtime_ns, 大小)], 超出上限没收的个数)。"""
    from .. import code_graph, codeintel
    out = []
    for abs_path, rel in code_graph.project_files(root, codeintel.SOURCE_EXTENSIONS):
        try:
            st = os.stat(abs_path)
        except OSError:
            continue
        if st.st_size == 0 or st.st_size > CODE_INDEX_MAX_FILE_BYTES:
            continue
        out.append((abs_path, rel, st.st_mtime_ns, st.st_size))
    out.sort(key=lambda x: x[1])
    extra = max(0, len(out) - CODE_INDEX_MAX_FILES)
    return out[:CODE_INDEX_MAX_FILES], extra


def _read(abs_path: str) -> bytes | None:
    try:
        with open(abs_path, "rb") as f:
            return f.read()
    except OSError:
        return None


def compute_delta(root: str, st: dict | None):
    """和清单比，返回 (要重做的 [(abs, rel, mtime, size, 内容哈希)], 删掉的 [rel],
    只是 mtime 变了、内容没变的 {rel: 新记录}, 超上限没收的个数)。"""
    files, extra = list_files(root)
    known = (st or {}).get("files", {})
    changed, touched = [], {}
    seen = set()
    for abs_path, rel, mtime, size in files:
        seen.add(rel)
        rec = known.get(rel)
        if rec and rec.get("mtime_ns") == mtime and rec.get("size") == size:
            continue
        data = _read(abs_path)
        if data is None:
            continue
        h = hashlib.sha1(data).hexdigest()
        if rec and rec.get("sha1") == h:
            touched[rel] = dict(rec, mtime_ns=mtime, size=size)
            continue
        changed.append((abs_path, rel, mtime, size, h))
    deleted = [rel for rel in known if rel not in seen]
    return changed, deleted, touched, extra


# ── 建 / 更新 ──

def _vectors_lost(st: dict, store: VectorStore) -> bool:
    """清单说有块、向量库里却一块都没有：照清单增量会以为什么都没变，检索永远查空。"""
    return any(r.get("chunks") for r in st.get("files", {}).values()) and store.count() == 0


def _chunks_for(abs_path: str, rel: str) -> tuple[list[dict], str]:
    """一个文件的块；跳过时返回 ([], 原因)。"""
    from .. import codeintel
    data = _read(abs_path)
    if data is None:
        return [], "读不了"
    reason = _skip_reason(rel, data)
    if reason:
        return [], reason
    text = data.decode("utf-8", errors="replace")
    try:
        symbols = codeintel.file_symbols(text, abs_path)
    except Exception:
        symbols = []
    return chunk_code(text, rel, symbols), ""


def _process_batch(store: VectorStore, st: dict, key: str, ecfg: EmbedConfig, batch) -> int:
    """重做一批文件：摘出清单 → 删旧块 → 嵌入（复用没变的块）→ 加新块 → 记回清单。返回新嵌入的块数。"""
    rels = [rel for _a, rel, *_ in batch]
    for rel in rels:
        st["files"].pop(rel, None)
    _save_state(key, st)

    reuse: dict[str, list[float]] = {}
    for rel in rels:
        reuse.update(store.source_vectors(rel))
    store.delete_sources(rels)

    ids, docs, metas, texts, records = [], [], [], [], {}
    for abs_path, rel, mtime, size, h in batch:
        chunks, skipped = _chunks_for(abs_path, rel)
        records[rel] = {"mtime_ns": mtime, "size": size, "sha1": h, "chunks": len(chunks)}
        if skipped:
            records[rel]["skipped"] = skipped
        for c in chunks:
            et = embed_text(rel, c["kind"], c["symbol"], c["code"])
            eh = ehash(et)
            ids.append(hashlib.sha1(f"{rel}\0{c['start']}\0{eh}".encode("utf-8")).hexdigest())
            docs.append(c["code"])
            metas.append({"source": rel, "start": c["start"], "end": c["end"], "kind": c["kind"],
                          "symbol": c["symbol"], "ehash": eh})
            texts.append(et)

    need = [i for i, m in enumerate(metas) if m["ehash"] not in reuse]
    vecs: list = [reuse.get(m["ehash"]) for m in metas]
    if need:
        fresh = ecfg.embed([texts[i] for i in need])
        for j, i in enumerate(need):
            vecs[i] = fresh[j]
    store.add_items(ids, vecs, docs, metas)

    st["files"].update(records)
    _save_state(key, st)
    return len(need)


def update(root: str, ecfg: EmbedConfig, progress=None) -> dict:
    """把 root 的索引更新到磁盘上的现状。调用方持有这个项目的锁。返回统计。

    progress(done, total)：每处理完一批文件回调一次。抛异常（嵌入失败等）时已处理完的批次留着，
    清单是一致的，下次从剩下的接着做。"""
    key = project_key(root)
    store = _store(key)
    st = _load_state(key)
    anchor = ecfg.anchor()
    if st is not None and (st.get("anchor") != anchor or st.get("root") != norm_root(root)):
        logger.info(f"[代码索引] 嵌入模型 / 端点或切块规则变了，整个索引重建: {root}")
        st = None
    elif st is not None and _vectors_lost(st, store):
        logger.warning(f"[代码索引] 清单在、向量库却是空的（数据目录被清过？），整个索引重建: {root}")
        st = None
    if st is None:
        store.drop()
        st = {"version": _STATE_VERSION, "root": norm_root(root), "anchor": anchor,
              "complete": False, "files": {}}
        _save_state(key, st)

    changed, deleted, touched, extra = compute_delta(root, st)
    total = len(changed)
    if progress:
        progress(0, total)
    if deleted:
        store.delete_sources(deleted)
        for rel in deleted:
            st["files"].pop(rel, None)
    if touched:
        st["files"].update(touched)
    if deleted or touched:
        _save_state(key, st)

    embedded = 0
    for i in range(0, total, _BATCH_FILES):
        embedded += _process_batch(store, st, key, ecfg, changed[i:i + _BATCH_FILES])
        if progress:
            progress(min(total, i + _BATCH_FILES), total)

    if changed or deleted:
        stray = store.sources() - set(st["files"])
        if stray:
            store.delete_sources(sorted(stray))
    st["complete"] = True
    st["truncated"] = extra
    st["updated_at"] = time.time()
    _save_state(key, st)
    stats = {"changed": total, "deleted": len(deleted), "embedded": embedded,
             "files": len(st["files"]), "chunks": store.count(), "truncated": extra}
    if total or deleted:
        logger.info(f"[代码索引] 更新完成 {root}: {stats}")
    return stats


# ── 后台任务 ──

class _Job:
    def __init__(self, root: str, ecfg: EmbedConfig, first: bool):
        self.root, self.ecfg, self.first = root, ecfg, first
        self.done = 0
        self.total = None       # 还在列文件时是 None
        self.error = ""
        self.finished_at = 0.0
        # 数据根是线程本地的（paths.set_data_dir）：后台线程要落在发起检索的那个上下文里
        self.data_dir = getattr(paths._data_ctx, "dir", None)
        self.thread = threading.Thread(target=self._run, name="code-index", daemon=True)

    @property
    def running(self) -> bool:
        return self.thread.is_alive()

    def _progress(self, done, total):
        self.done, self.total = done, total

    def _run(self):
        if self.data_dir:
            paths.set_data_dir(self.data_dir)
        key = project_key(self.root)
        lock = _key_lock(key)
        with lock:
            try:
                update(self.root, self.ecfg, self._progress)
            except Exception as e:
                logger.warning(f"[代码索引] 建索引失败 {self.root}: {e}")
                self.error = f"{type(e).__name__}: {e}" if not isinstance(e, RuntimeError) else str(e)
            finally:
                self.finished_at = time.time()


def _start_job(root: str, ecfg: EmbedConfig, first: bool) -> _Job:
    jk = _state_path(project_key(root))
    with _JOBS_LOCK:
        job = _JOBS.get(jk)
        if job is not None and job.running:
            return job
        job = _Job(root, ecfg, first)
        _JOBS[jk] = job
        job.thread.start()
        return job


def job_for(root: str) -> "_Job | None":
    with _JOBS_LOCK:
        return _JOBS.get(_state_path(project_key(root)))


# ── 给工具用的入口 ──

class NotReady(Exception):
    """索引还不能用（在建 / 建失败 / 项目里没源码）。消息就是给模型看的说明。"""


def _progress_text(job: _Job) -> str:
    if job.total is None:
        return "正在列出项目里的源码文件"
    if job.total == 0:
        return "正在收尾"
    pct = int(job.done * 100 / job.total)
    return f"已处理 {job.done}/{job.total} 个文件（{pct}%）"


def ensure_ready(root: str, ecfg: EmbedConfig, wait_s: float = CODE_INDEX_FIRST_WAIT_S) -> dict:
    """保证 root 的索引可查，返回 {notes: [给模型的附注], stale: {可能过时的相对路径}, truncated}；
    不可查时抛 NotReady。

    - 从没建过 / 换了模型：后台开建，最多等 wait_s 秒（小项目当场建好），还没好就 NotReady 报进度。
    - 已建好：比一遍磁盘；改动不超过 CODE_INDEX_SYNC_FILES 个文件当场更新，更多的交给后台，
      这次先查旧索引并把这些文件标成可能过时。
    """
    key = project_key(root)
    job = job_for(root)
    if job is not None and job.running and job.first:
        raise NotReady(f"代码语义索引正在首次建立：{_progress_text(job)}。")

    st = _load_state(key)
    usable = (st is not None and st.get("anchor") == ecfg.anchor() and st.get("root") == norm_root(root)
              and not _vectors_lost(st, _store(key)))
    if not usable or not st.get("complete"):
        # 上次建失败、不久前的：报那次的错，别每次检索都再打一遍坏掉的接口
        if (job is not None and job.error and not job.running
                and time.time() - job.finished_at < CODE_INDEX_RETRY_AFTER_S):
            raise NotReady(f"代码语义索引建立失败：{job.error}")
        job = _start_job(root, ecfg, first=True)
        job.thread.join(wait_s)
        if job.running:
            raise NotReady(f"代码语义索引正在首次建立：{_progress_text(job)}。")
        if job.error:
            raise NotReady(f"代码语义索引建立失败：{job.error}")
        return {"notes": [], "stale": set(), "truncated": (_load_state(key) or {}).get("truncated", 0)}

    notes: list[str] = []
    stale: set = set()
    if job is not None and job.running:
        notes.append(f"后台正在更新索引（{_progress_text(job)}），改动过的文件结果可能过时。")
        return {"notes": notes, "stale": stale, "truncated": st.get("truncated", 0)}

    lock = _key_lock(key)
    if not lock.acquire(blocking=False):
        notes.append("索引正在被另一个检索更新，这次查的是更新前的内容。")
        return {"notes": notes, "stale": stale, "truncated": st.get("truncated", 0)}
    try:
        changed, deleted, touched, _extra = compute_delta(root, st)
        if len(changed) > CODE_INDEX_SYNC_FILES:
            # 改得太多（切了分支、批量重构）：当场嵌入要等很久，交给后台，这次先查旧索引
            stale = {c[1] for c in changed}
            _start_job(root, ecfg, first=False)    # 线程等这把锁放开才开始
            notes.append(f"有 {len(stale)} 个文件在上次建索引后改过，正在后台更新，它们的结果可能过时。")
        elif changed or deleted or touched:
            try:
                update(root, ecfg)
            except Exception as e:
                logger.warning(f"[代码索引] 增量更新失败 {root}: {e}")
                stale = {c[1] for c in changed}
                notes.append(f"{len(changed)} 个改动过的文件没能更新进索引（{e}），它们的结果可能过时。")
    finally:
        lock.release()
    st = _load_state(key) or st
    return {"notes": notes, "stale": stale, "truncated": st.get("truncated", 0)}


def search(root: str, query: str, ecfg: EmbedConfig, top_k: int = 5, path_prefix: str = "") -> dict:
    """语义检索。返回 {hits: [{score, source, start, end, kind, symbol, text, stale}], notes, truncated, files}；
    索引不能用时抛 NotReady。"""
    info = ensure_ready(root, ecfg)
    key = project_key(root)
    store = _store(key)
    st = _load_state(key) or {}
    n_files = sum(1 for r in st.get("files", {}).values() if r.get("chunks"))
    if store.count() == 0:
        raise NotReady("这个项目里没有可索引的源码文件（只收常见编程语言的源码，"
                       "遵守 .gitignore，跳过依赖 / 构建目录、二进制和超大文件）。")
    qv = ecfg.embed([query])[0]
    prefix = path_prefix.replace("\\", "/").strip("/")
    pool = top_k * 8 if prefix else top_k * 2
    hits = []
    for score, md in store.search(qv, pool):
        src = md.get("source", "")
        if prefix and not (src == prefix or src.startswith(prefix + "/")):
            continue
        if not os.path.isfile(os.path.join(root, *src.split("/"))):
            continue    # 已经删了（后台还没来得及移出索引）
        hits.append({"score": round(score, 4), "source": src, "start": int(md.get("start", 1)),
                     "end": int(md.get("end", 1)), "kind": md.get("kind", ""),
                     "symbol": md.get("symbol", ""), "text": md.get("text", ""),
                     "stale": src in info["stale"]})
        if len(hits) >= top_k:
            break
    return {"hits": hits, "notes": info["notes"], "truncated": info.get("truncated", 0), "files": n_files}
