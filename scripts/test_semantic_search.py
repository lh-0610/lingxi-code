"""semantic_search：代码按符号切块、按文件增量更新的语义索引（rag/code_index.py）+ 工具（tools_rag.py）。

全部用假嵌入（词袋哈希，不打网络）。真嵌入的召回评测见 scripts/evals/semantic_search/recall.py（花钱，手动跑）。
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import threading

import pytest

from src import config
from src.rag import code_index, embed as embed_mod
from src.rag.code_chunk import chunk_code, embed_text

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "evals", "semantic_search"))
import recall as recall_eval  # noqa: E402


# ── 假嵌入：英文标识符按驼峰 / 下划线拆词 + 中文二字组，哈希进 512 维 ──

def _tokens(text: str):
    for word in re.findall(r"[A-Za-z][A-Za-z0-9]*", text):
        for part in re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])", word):
            if len(part) > 2:
                yield part.lower()
    for run in re.findall(r"[一-鿿]+", text):
        for i in range(len(run) - 1):
            yield run[i:i + 2]


def fake_vec(text: str, dim: int = 512):
    v = [0.0] * dim
    for t in _tokens(text):
        v[int(hashlib.md5(t.encode("utf-8")).hexdigest()[:8], 16) % dim] += 1.0
    if not any(v):
        v[0] = 1.0
    return v


class FakeEmbedder:
    def __init__(self):
        self.texts = []          # 嵌入过的每一条文本（含查询）
        self.fail = None         # 设成异常实例：下一次调用抛它
        self.gate = None         # 设成 Event：调用先等它

    def __call__(self, texts, **kw):
        if self.gate is not None:
            assert self.gate.wait(10)
        if self.fail is not None:
            err, self.fail = self.fail, None
            raise err
        self.texts.extend(texts)
        return [fake_vec(t) for t in texts]


@pytest.fixture()
def fake_embed(monkeypatch, isolated_memory):
    fe = FakeEmbedder()
    monkeypatch.setattr(embed_mod, "embed_texts", fe)
    monkeypatch.setattr(config, "RAG_EMBED_MODEL", "fake-embed")
    monkeypatch.setattr(config, "RAG_EMBED_BASE_URL", "https://embed.invalid/v1")
    monkeypatch.setattr(config, "RAG_EMBED_API_KEY", "test-key")
    yield fe
    # 等后台任务收尾再拆数据根（否则它会往下一个用例的目录里写）
    for job in list(code_index._JOBS.values()):
        job.thread.join(10)


def _ecfg():
    return code_index.EmbedConfig.from_config()


def _git_init(root):
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True,
                   stdin=subprocess.DEVNULL)


@pytest.fixture()
def fixture_project(project_dir):
    """eval 用的小项目复制进临时项目目录，并初始化成 git 仓库（让 .gitignore 生效）。"""
    shutil.copytree(recall_eval.FIXTURE, project_dir, dirs_exist_ok=True)
    _git_init(project_dir)
    return project_dir


def _sources(root):
    return code_index._store(code_index.project_key(str(root))).sources()


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


# ══════════════ 切块 ══════════════

_BIG_CLASS = '''"""Module docstring that explains what this module is for, long enough to keep."""
import os

LIMIT = 10


class Store:
    """Keeps things."""

    kind = "store"

    # 先查缓存，没有再读盘
    @staticmethod
    def load(path):
        with open(path) as f:
            return f.read()

    def save(self, path, data):
        with open(path, "w") as f:
            f.write(data)
''' + "\n\n".join(f"def helper_{i}(x):\n    return x + {i}  # padding padding padding padding" for i in range(25))


class TestChunk:
    def test_small_file_is_one_chunk(self):
        text = "def a():\n    return 1\n\n\ndef b():\n    return 2\n"
        chunks = chunk_code(text, "m.py", [
            {"kind": "function", "name": "a", "line": 1, "end_line": 2, "depth": 0},
            {"kind": "function", "name": "b", "line": 5, "end_line": 6, "depth": 0}])
        assert len(chunks) == 1
        assert chunks[0]["kind"] == "file" and (chunks[0]["start"], chunks[0]["end"]) == (1, 6)
        assert chunks[0]["symbol"] == "a, b"

    def test_class_methods_and_functions_each_own_chunk(self):
        from src import codeintel
        syms = codeintel.file_symbols(_BIG_CLASS, "store.py")
        chunks = chunk_code(_BIG_CLASS, "pkg/store.py", syms)
        by_sym = {c["symbol"]: c for c in chunks}
        assert "Store.load" in by_sym and "Store.save" in by_sym
        assert "helper_0" in by_sym and "helper_24" in by_sym
        # 方法上方的装饰器和注释并进方法块
        load = by_sym["Store.load"]["code"]
        assert load.lstrip().startswith("# 先查缓存") and "@staticmethod" in load
        # 类头（文档字符串、类属性）单独一块，不含方法体
        head = by_sym["Store"]["code"]
        assert "Keeps things" in head and "kind = " in head and "def load" not in head
        # 模块级代码（文档字符串、导入、常量）成块
        assert any(c["kind"] == "module" and "Module docstring" in c["code"] for c in chunks)
        # 行号和原文对得上
        lines = _BIG_CLASS.splitlines()
        for c in chunks:
            assert "\n".join(lines[c["start"] - 1:c["end"]]) == c["code"]

    def test_big_function_split_by_line_windows(self):
        from src.limits import CODE_CHUNK_MAX_CHARS
        body = "\n".join(f"    total += compute_value_{i}(item)  # step {i}" for i in range(200))
        text = f"def huge(item):\n    total = 0\n{body}\n    return total\n"
        n = len(text.splitlines())
        chunks = chunk_code(text, "h.py", [{"kind": "function", "name": "huge", "line": 1,
                                             "end_line": n, "depth": 0}])
        assert len(chunks) > 2
        assert all(len(c["code"]) <= CODE_CHUNK_MAX_CHARS for c in chunks)
        assert chunks[0]["symbol"].startswith("huge（第 1/")
        assert chunks[0]["start"] == 1 and chunks[-1]["end"] == n
        for a, b in zip(chunks, chunks[1:]):
            assert b["start"] <= a["end"]            # 相邻窗口有重叠，不丢行

    def test_regex_symbols_get_end_lines(self):
        """正则退回的符号没有结束行：按下一个同层符号推出来，每个函数各成一块。"""
        fns = [f"function f{i}()\n" + "\n".join(f"  local v{j} = {j} -- filler filler filler" for j in range(12))
               + "\nend" for i in range(4)]
        text = "\n\n".join(fns) + "\n"
        syms = []
        for i, ln in enumerate(text.splitlines(), 1):
            m = re.match(r"function (\w+)", ln)
            if m:
                syms.append({"kind": "function", "name": m.group(1), "line": i, "end_line": i, "depth": 0})
        chunks = chunk_code(text, "x.lua", syms)
        assert [c["symbol"] for c in chunks] == ["f0", "f1", "f2", "f3"]
        assert all(c["code"].rstrip().endswith("end") for c in chunks)

    def test_embed_text_has_path_and_symbol_but_no_line_numbers(self):
        t = embed_text("app/auth/session.py", "method", "SessionManager.refresh", "def refresh(self): ...")
        assert t.startswith("app/auth/session.py\nmethod SessionManager.refresh\n")
        assert "def refresh" in t


# ══════════════ 索引：增量 / gitignore / 跳过 ══════════════

class TestIndex:
    def test_build_and_search_finds_symbol(self, fake_embed, fixture_project):
        root = str(fixture_project)
        stats = code_index.update(root, _ecfg())
        assert stats["files"] >= 10 and stats["chunks"] > 10
        res = code_index.search(root, "令牌写到用户目录 credentials 只有本人可读", _ecfg(), top_k=5)
        assert res["hits"][0]["source"] == "app/auth/token_store.py"
        h = res["hits"][0]
        assert h["start"] >= 1 and h["end"] >= h["start"] and h["text"]

    def test_incremental_modify_add_delete(self, fake_embed, fixture_project):
        root = str(fixture_project)
        code_index.update(root, _ecfg())
        assert "app/storage/cache.py" in _sources(root)

        # 没改任何东西：一条都不嵌
        fake_embed.texts.clear()
        stats = code_index.update(root, _ecfg())
        assert stats["changed"] == 0 and fake_embed.texts == []

        # 只碰了 mtime、内容没变：不嵌
        p = os.path.join(root, "app", "storage", "cache.py")
        st = os.stat(p)
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        stats = code_index.update(root, _ecfg())
        assert stats["changed"] == 0 and fake_embed.texts == []

        # 改了一个方法：只重嵌这个方法的块，同文件其它块复用旧向量
        text = open(p, encoding="utf-8").read()
        text = text.replace("self._items.popitem(last=False)", "self._items.popitem(last=False)\n        self.evictions = 1")
        _write(p, text)
        stats = code_index.update(root, _ecfg())
        assert stats["changed"] == 1
        assert len(fake_embed.texts) == 1 and "_evict_oldest" in fake_embed.texts[0]

        # 新增文件：进索引
        fake_embed.texts.clear()
        _write(os.path.join(root, "app", "audit.py"), "def record_audit_event(user, action):\n    return (user, action)\n")
        code_index.update(root, _ecfg())
        assert "app/audit.py" in _sources(root)
        assert len(fake_embed.texts) == 1

        # 删文件：它的块移出索引
        os.remove(os.path.join(root, "app", "notify", "email.py"))
        stats = code_index.update(root, _ecfg())
        assert stats["deleted"] == 1
        assert "app/notify/email.py" not in _sources(root)
        res = code_index.search(root, "send reminder email smtp", _ecfg(), top_k=10)
        assert all(h["source"] != "app/notify/email.py" for h in res["hits"])

    def test_gitignore_and_skips(self, fake_embed, fixture_project):
        root = str(fixture_project)
        _write(os.path.join(root, ".gitignore"), "build/\nsecrets.py\n")
        _write(os.path.join(root, "build", "gen.py"), "def generated():\n    pass\n")
        _write(os.path.join(root, "secrets.py"), "API_KEY = 'x'\n")
        _write(os.path.join(root, "node_modules", "lib", "index.js"), "function dep() {}\n")
        _write(os.path.join(root, "web", "vendor.min.js"), "function a(){}\n")
        _write(os.path.join(root, "web", "packed.js"), "var x=" + "1+" * 2000 + "1;\n")
        with open(os.path.join(root, "app", "blob.py"), "wb") as f:
            f.write(b"\x00\x01binary" * 10)
        _write(os.path.join(root, "app", "huge.py"), "x = 1  # pad\n" * 30000)
        code_index.update(root, _ecfg())
        srcs = _sources(root)
        assert "app/models.py" in srcs
        for skipped in ("build/gen.py", "secrets.py", "node_modules/lib/index.js", "web/vendor.min.js",
                        "web/packed.js", "app/blob.py", "app/huge.py"):
            assert skipped not in srcs, skipped

    def test_lost_vectors_trigger_rebuild(self, fake_embed, fixture_project):
        """清单还在、向量库被清空：不能照清单以为没变化、然后永远查空。"""
        root = str(fixture_project)
        code_index.update(root, _ecfg())
        n = code_index._store(code_index.project_key(root)).count()
        code_index._store(code_index.project_key(root)).drop()
        code_index.update(root, _ecfg())
        assert code_index._store(code_index.project_key(root)).count() == n

    def test_model_change_rebuilds_everything(self, fake_embed, fixture_project, monkeypatch):
        root = str(fixture_project)
        code_index.update(root, _ecfg())
        first = len(fake_embed.texts)
        fake_embed.texts.clear()
        monkeypatch.setattr(config, "RAG_EMBED_MODEL", "fake-embed-v2")
        code_index.update(root, _ecfg())
        assert len(fake_embed.texts) == first     # 换模型：旧向量不可比，全部重嵌

    def test_embed_failure_midway_recovers_without_duplicates(self, fake_embed, fixture_project, monkeypatch):
        root = str(fixture_project)
        monkeypatch.setattr(code_index, "_BATCH_FILES", 3)
        calls = {"n": 0}
        real = fake_embed.__call__

        def flaky(texts, **kw):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("embedding 失败: HTTP 503")
            return real(texts, **kw)
        monkeypatch.setattr(embed_mod, "embed_texts", flaky)
        with pytest.raises(RuntimeError):
            code_index.update(root, _ecfg())
        st = code_index._load_state(code_index.project_key(root))
        assert st["complete"] is False and len(st["files"]) == 3   # 第一批记下了，坏掉的那批没记

        code_index.update(root, _ecfg())        # 接着做完
        store = code_index._store(code_index.project_key(root))
        n_after_resume = store.count()
        store.drop()
        os.remove(code_index._state_path(code_index.project_key(root)))
        code_index.update(root, _ecfg())        # 从头建一遍做对照
        assert code_index._store(code_index.project_key(root)).count() == n_after_resume


# ══════════════ 工具 ══════════════

def _tool(**kw):
    from src.tools_rag import semantic_search
    return semantic_search.invoke(kw)


class TestTool:
    def test_not_configured(self, monkeypatch, project_dir):
        monkeypatch.setattr(config, "RAG_EMBED_API_KEY", "")
        out = _tool(query="登录超时")
        assert "不可用" in out and "search_files" in out

    def test_not_ready_reports_progress_not_empty_result(self, fake_embed, fixture_project, monkeypatch):
        monkeypatch.setattr(code_index, "CODE_INDEX_FIRST_WAIT_S", 0.05)
        fake_embed.gate = threading.Event()
        out = _tool(query="登录超时在哪里处理")
        assert "正在首次建立" in out and "不是「没找到」" in out and "search_files" in out
        assert "找到" not in out.replace("没找到", "")
        out2 = _tool(query="登录超时在哪里处理")
        assert "正在首次建立" in out2
        fake_embed.gate.set()
        code_index.job_for(str(fixture_project)).thread.join(10)
        out3 = _tool(query="LoginTimeout 登录超时 wait for login")
        assert "app/auth/session.py:" in out3 and "|" in out3

    def test_build_failure_is_reported(self, fake_embed, fixture_project):
        fake_embed.fail = RuntimeError("embedding 失败: HTTP 401: invalid api key")
        out = _tool(query="登录超时")
        assert "建立失败" in out and "HTTP 401" in out and "search_files" in out
        # 不久之内不自动重试，照报上次的错
        assert "建立失败" in _tool(query="登录超时")

    def test_results_format_and_sync_update(self, fake_embed, fixture_project):
        root = str(fixture_project)
        code_index.update(root, _ecfg())
        out = _tool(query="缓存满了淘汰 evict oldest", max_results=3)
        assert "app/storage/cache.py:" in out and "LRUCache._evict_oldest" in out
        assert out.count("\n[") == 3
        # 改了文件：检索时当场更新，新代码能搜到
        _write(os.path.join(root, "app", "billing.py"),
               "def charge_invoice_overdue_fee(invoice):\n    return invoice.amount * 0.05\n")
        out = _tool(query="charge invoice overdue fee", max_results=1)
        assert "app/billing.py:1-2" in out

    def test_path_filter(self, fake_embed, fixture_project):
        code_index.update(str(fixture_project), _ecfg())
        out = _tool(query="tasks fetch render", path="web")
        hits = re.findall(r"^\[\d+\] (\S+):", out, re.M)
        assert hits and all(h.startswith("web/") for h in hits)

    def test_empty_project_says_no_source(self, fake_embed, project_dir):
        _write(os.path.join(str(project_dir), "README.md"), "# hi\n")
        out = _tool(query="anything")
        assert "没有可索引的源码文件" in out and "不是「没找到」" in out

    def test_registered_as_read_only_tool(self):
        from src import tools, streaming, run_records, tools_explore
        assert "semantic_search" in {t.name for t in tools.ALL_TOOLS}
        assert "semantic_search" in streaming.PLAN_MODE_READONLY_TOOLS
        assert "semantic_search" in streaming.PARALLEL_SAFE_TOOLS
        assert "semantic_search" in run_records.SIDE_EFFECT_FREE_TOOLS
        assert "semantic_search" in tools_explore.EXPLORE_TOOL_NAMES
        assert "semantic_search" in tools.TOOL_DISPLAY_NAMES


# ══════════════ 召回评测（假嵌入基线）══════════════

# 假嵌入只认字面重合（中文二字组 + 英文词），fixture 里有中文注释的地方才对得上中文查询。
# 这个数字是管线基线：切块 / 嵌入文本 / 检索哪一环坏了它会掉；真实语义召回用真嵌入跑 recall.py。
FAKE_EMBED_RECALL_AT_5 = 0.8   # 实测 0.9（10 条命中 9 条，漏的是「登录超时」：代码里写的是「超过」）


def test_recall_at_5_with_fake_embeddings(fake_embed, tmp_path):
    root = recall_eval.copy_fixture(str(tmp_path))
    out = recall_eval.run_recall(root, _ecfg(), k=5)
    misses = [r for r in out["rows"] if not r["rank"]]
    print(f"\n假嵌入 recall@5 = {out['recall']:.2f}", *[f"\n  未命中: {r['query']} → {r['top']}" for r in misses])
    assert len(out["rows"]) >= 5
    assert out["recall"] >= FAKE_EMBED_RECALL_AT_5
