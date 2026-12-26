"""check_dependencies：项目装的依赖有没有已知漏洞。版本从锁文件里读（dep_files.py），到公开的漏洞库 OSV（api.osv.dev，谷歌维护）核对。

- **发出去的只有包名和版本号**，不发代码、不发路径。内部的包名也会在里面，所以每次先问，卡上列出来；可以记住（记的是这一个用处，
  不是「发往这个地址的请求」）。
- 同一个漏洞常有好几个编号（GHSA / PYSEC / CVE），按别名并成一条。
- **没查到不等于没有**：读不了的文件、没写死版本的、没锁文件的、漏洞库没答上来的，都在结果里说清楚。
- 版本先后按各家自己的规矩排：npm / Go / Cargo / NuGet 的 `-` 后面一律是预发布（15.0.0-canary.1 比 15.0.0 旧），Python 的 rc / b / dev 才是。
"""
from __future__ import annotations

import os
import re
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, wait

from langchain_core.tools import tool

from . import dep_files, state
from .paths import logger
from .tools_common import confined, fence

API = "https://api.osv.dev/v1"
REMEMBER = "依赖漏洞库 api.osv.dev"            # 卡上「记住」记的；http_request 记的是「协议://主机:端口」，对不上它
BATCH, DETAILS, SECONDS, PAGES = 500, 300, 90, 50
_SEMVER = frozenset(("npm", "Go", "crates.io", "NuGet"))
LEVELS = {"CRITICAL": "严重", "HIGH": "高", "MODERATE": "中", "MEDIUM": "中", "LOW": "低"}
_ORDER = {"严重": 0, "高": 1, "中": 2, "低": 3, "没写": 4}
_seen, _lock = {}, threading.Lock()              # 漏洞编号 → 详情，这次启动里查过的不再要


class _Bad(Exception):
    """查不了，说明直接给模型看。"""


def _collect(path) -> tuple:
    """(根, [Found], [没读的], 依赖 → 在哪几个文件里)。"""
    full, root = confined(path)
    if not root:
        raise _Bad("只能查项目里的")
    if not os.path.exists(full):
        raise _Bad(f"没有这个文件或文件夹：{path}")
    found, bare = dep_files.scan(full, root)
    where = defaultdict(list)
    for f in found:
        for dep in f.deps:
            where[dep].append(os.path.relpath(f.path, root).replace("\\", "/"))
    return root, found, bare, where


def confirmation(args) -> tuple:
    """(卡上写的, 能记住的)。"""
    try:
        _root, found, _left, where = _collect(str((args or {}).get("path") or ""))
    except _Bad as e:
        return f"将核对依赖有没有已知漏洞\n\n查不了：{e}", ""
    inner = {n for f in found for n in f.inner}
    ours, names = sorted(inner, key=str.lower), sorted({d.name for d in where} - inner, key=str.lower)
    lines = [f"将把 {len(where)} 个依赖的名字和版本号发给公开的漏洞库 api.osv.dev（谷歌维护），查有没有已知漏洞。不发代码。\n"]
    if ours:
        lines.append(f"⚠️ 这 {len(ours)} 个不是从公开仓库装的，可能是内部的包，名字也会发出去：\n{'、'.join(ours)}\n")
    lines += ["、".join(names), "\n是否允许？"]
    return "\n".join(lines), REMEMBER


# ── 问漏洞库 ──

def _call(session, method, url, **how):
    import requests

    from .tools_http import _proxies
    try:
        resp = session.request(method, url, timeout=(10, 30), proxies=_proxies(url), allow_redirects=False, headers={"User-Agent": "lingxi"}, **how)
    except requests.exceptions.RequestException as e:
        raise _Bad(f"连不上漏洞库：{type(e).__name__}") from e
    if resp.status_code != 200:
        raise _Bad(f"漏洞库回了 {resp.status_code}")
    try:
        got = resp.json()
    except ValueError:
        got = None
    if not isinstance(got, dict):
        raise _Bad("漏洞库回的看不懂")
    return got


def _patiently(work):
    """在旁边的线程里问，这里等：漏洞库一个字节一个字节地挤，点停止也得马上停得下来。"""
    box, end = {}, time.monotonic() + SECONDS

    def run():
        try:
            box["got"] = work()
        except _Bad as e:
            box["bad"] = e
        except Exception as e:
            logger.warning("问漏洞库时出错", exc_info=True)
            box["bad"] = _Bad(f"{type(e).__name__}: {e}")
    worker = threading.Thread(target=run, daemon=True, name="osv")
    if not state.stop_flag:
        worker.start()
    while worker.is_alive():
        worker.join(.1)
        if time.monotonic() > end:
            raise _Bad(f"漏洞库 {SECONDS} 秒还没答完")
        if state.stop_flag:
            break
    if state.stop_flag:
        raise _Bad("用户停止了")
    if "bad" in box:
        raise box["bad"]
    return box["got"]


def _ids(session, deps) -> tuple[dict, set]:
    """(依赖 → 命中的漏洞编号, 漏洞库没答上来的)。"""
    hits, silent, turned, asking = defaultdict(list), set(), 0, [(d, "") for d in deps]
    while asking:
        turned += 1
        if turned > PAGES + len(deps) // BATCH:
            silent |= {d for d, _page in asking}
            break
        now, asking = asking[:BATCH], asking[BATCH:]
        queries = [{"package": {"name": d.name, "ecosystem": d.ecosystem}, "version": d.version, **({"page_token": page} if page else {})} for d, page in now]
        results = _call(session, "POST", f"{API}/querybatch", json={"queries": queries}).get("results")
        if not isinstance(results, list) or len(results) != len(now):              # 对不上号就不能猜是谁的
            raise _Bad("漏洞库回的条数和问的对不上")
        for (d, page), r in zip(now, results, strict=True):
            if not isinstance(r, dict) or r.get("error") or not isinstance(r.get("vulns") or [], list):          # 没有漏洞是空的 {}
                silent.add(d)
                continue
            hits[d] += [v["id"] for v in r.get("vulns") or [] if isinstance(v, dict) and isinstance(v.get("id"), str)]
            if (more := r.get("next_page_token")) and more != page:
                asking.append((d, more))
    return {d: list(dict.fromkeys(v)) for d, v in hits.items() if v}, silent


def _details(session, ids) -> dict:
    """编号 → 详情。要不到的不在里面。"""
    def one(vuln):
        if not re.fullmatch(r"[\w.:-]+", vuln):
            return
        with _lock:
            if vuln in _seen:
                return
        try:
            got = _call(session, "GET", f"{API}/vulns/{vuln}")
        except _Bad as e:
            logger.info(f"漏洞 {vuln} 的详情没要到：{e}")
            return
        with _lock:
            _seen[vuln] = got
    pool = ThreadPoolExecutor(max_workers=8)
    try:
        going = [pool.submit(one, v) for v in sorted(ids, key=lambda v: not v.startswith("GHSA-"))[:DETAILS]]          # 写着程度的先要
        end = time.monotonic() + SECONDS
        while wait(going, timeout=.2).not_done and time.monotonic() < end and not state.stop_flag:
            pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    with _lock:
        return {v: _seen[v] for v in ids if v in _seen}


# ── 看懂 ──

def _key(version, ecosystem="PyPI") -> list:
    """版本号排大小用的。1.10 比 1.9 大，1.0rc1 比 1.0 小。"""
    if ecosystem in _SEMVER:
        main, _, pre = str(version).lower().lstrip("v").split("+")[0].partition("-")
        numbers = [int(n) for n in re.findall(r"\d+", main)]
        while numbers and not numbers[-1]:
            numbers.pop()
        return [numbers, 0 if pre else 1, [(0, int(w), "") if w.isdigit() else (1, 0, w) for w in pre.split(".") if w], []]
    plain, _, post = re.sub(r"[-_.]?(?:post|rev)[-_.]?(\d+)", r"\0\1", str(version).lower().lstrip("v").split("+")[0]).partition("\0")          # 1.0.post1 在 1.0 后面、1.0.1 前面
    main, *rest = re.split(r"(?<=\d)[-_.]?(?=(?:a|b|c|rc|cr|alpha|beta|dev|pre|preview|m|milestone|snapshot)\.?\d*\b)", plain, maxsplit=1)
    numbers = [int(n) for n in re.findall(r"\d+", main)]
    while numbers and not numbers[-1]:
        numbers.pop()
    return [numbers, 0 if rest else 1, re.sub(r"[^a-z]", "", rest[0]) if rest else "", [int(n) for n in re.findall(r"\d+", rest[0] if rest else post)]]


def _fixed(vuln, dep) -> str | None:
    """修好它的、离现在最近的版本；还没有修好的版本是空串；看不出来（没要到详情、只写了到哪个版本为止还有）是 None。
    装着正式版的，有正式版就不说预发布版。"""
    later, known, vague, now = [], False, False, _key(dep.version, dep.ecosystem)
    for a in vuln.get("affected") or []:
        p = a.get("package") or {}
        same = re.sub(r"[-_.]+", "-", str(p.get("name"))).lower() == re.sub(r"[-_.]+", "-", dep.name).lower()
        if same and str(p.get("ecosystem", "")).split(":")[0] == dep.ecosystem:
            events = [e for r in a.get("ranges") or [] if r.get("type") != "GIT" for e in r.get("events") or [] if isinstance(e, dict)]
            later += [e["fixed"] for e in events if "fixed" in e and _key(e["fixed"], dep.ecosystem) > now]
            known, vague = known or bool(events), vague or any("last_affected" in e for e in events)
    later.sort(key=lambda v: (now[1] == 1 and _key(v, dep.ecosystem)[1] == 0, _key(v, dep.ecosystem)))
    return later[0] if later else "" if known and not vague else None


def _merge(ids, about, dep) -> list:
    """命中的编号 → [(严重程度, 编号, 一句话, 修好的版本)]，别名并成一条。"""
    groups = []
    for v in ids:
        d = about.get(v) or {}
        if d.get("withdrawn"):
            continue
        names = {v, *(a for a in d.get("aliases") or [] if isinstance(a, str))}
        same = [g for g in groups if g[0] & names]
        groups = [g for g in groups if g not in same] + [(names.union(*(g[0] for g in same)), [d, *(x for g in same for x in g[1])])]
    out = []
    for names, all_ in groups:
        level = min((LEVELS.get(str((d.get("database_specific") or {}).get("severity")).upper(), "没写") for d in all_), key=_ORDER.get)
        shown = next((n for p in ("CVE-", "GHSA-") for n in sorted(names) if n.startswith(p)), sorted(names)[0])
        about_it = next((s for d in all_ if (s := d.get("summary"))), "") or next((str(d.get("details")).split("\n")[0] for d in all_ if d.get("details")), "")
        fixes = [_fixed(d, dep) for d in all_]
        fix = min((f for f in fixes if f), key=lambda v: _key(v, dep.ecosystem), default=None if None in fixes else "")
        out.append((level, shown, " ".join(str(about_it).split())[:160], fix))
    return sorted(out, key=lambda x: (_ORDER[x[0]], x[1]))


def _report(root, found, left, where, hits, silent, about) -> str:
    rows = []
    for dep, ids in hits.items():
        if said := _merge(ids, about, dep):
            rows.append((dep, said))
    rows.sort(key=lambda r: (_ORDER[r[1][0][0]], r[0].name.lower()))
    files = [os.path.relpath(f.path, root).replace("\\", "/") for f in found if f.deps]
    lines = ["漏洞库一个都没答上来，等于没查。"] if len(silent) == len(where) else [f"核对了 {len(where) - len(silent)} 个依赖（{'、'.join(files[:8])}{'…' if len(files) > 8 else ''}）：" + (
        f"{len(rows)} 个有已知漏洞，一共 {sum(len(s) for _d, s in rows)} 个漏洞。" if rows else "没有已知漏洞。")]
    body = []
    for dep, said in rows[:60]:
        target = max((f for *_x, f in said if f), key=lambda v: _key(v, dep.ecosystem), default="")
        never, unsure = sum(f == "" for *_x, f in said), sum(f is None for *_x, f in said)
        body.append(f"{dep.name} {dep.version}（{dep.ecosystem}，在 {'、'.join(where[dep][:3])}）" + (f"→ 升到 {target} 或更高" if target else "→ 不清楚修在哪个版本" if unsure else "→ 还没有修好的版本") + (
            f"，其中 {never} 个还没有修好的版本" if target and never else "") + (f"，{unsure} 个不清楚修在哪个版本" if target and unsure else ""))
        body += [f"  [{level}] {name}：{text or '（没写说明）'}" + (f"（{fix} 修好）" if fix else "") for level, name, text, fix in said[:8]]
        if len(said) > 8:
            body.append(f"  …还有 {len(said) - 8} 个")
    if len(rows) > 60:
        body.append(f"…还有 {len(rows) - 60} 个依赖没列")
    if body:
        lines.append(fence("vulnerabilities", "\n".join(body)))
    missing = sum(v not in about for ids in hits.values() for v in ids)
    notes = [f"{len(silent)} 个漏洞库没答上来：{'、'.join(sorted(d.name for d in silent)[:20])}"] if silent else []
    notes += [f"{os.path.relpath(f.path, root)} 读不了（{f.bad}），没查" for f in found if f.bad]
    notes += [f"{os.path.relpath(f.path, root)} 里有 {f.loose} 条没写死版本，没查" for f in found if f.loose]
    notes += [f"{os.path.relpath(p, root)} {why}，没查" for p, why in left]
    if missing:
        notes.append(f"{missing} 条漏洞的详情没要到，程度和修好的版本可能不全")
    if notes:
        lines.append("⚠️ 没查到不等于没有：\n" + "\n".join(f"- {n}" for n in notes[:20]) + (f"\n- …还有 {len(notes) - 20} 处没查" if len(notes) > 20 else ""))
    if rows:
        lines.append("先看用没用到有漏洞的那部分，再决定升不升；升完跑一遍测试。大版本变了的先看更新说明。")
    return "\n\n".join(lines)


@tool(parse_docstring=True)
def check_dependencies(path: str = "") -> str:
    """查项目装的依赖有没有已知漏洞：读锁文件里的版本，到公开漏洞库 OSV 核对，列出严重程度和升到哪个版本。认 Python、npm / yarn / pnpm、Go、Rust、Java、.NET、Ruby、PHP。

    Args:
        path: 只查这个文件夹或锁文件；不填查整个项目。
    """
    import requests
    try:
        root, found, left, where = _collect(path)
        if not where:
            why = [f"{os.path.relpath(f.path, root)}：" + (f.bad or f"{f.loose} 条都没写死版本") for f in found if f.bad or f.loose]
            why += [f"{os.path.relpath(p, root)} {said}" for p, said in left]
            return "没有能核对的依赖。" + ("\n" + "\n".join(f"- {w}" for w in why[:20]) if why else "没找到认得的锁文件。")
        with requests.Session() as session:
            session.trust_env = False
            hits, silent = _patiently(lambda: _ids(session, sorted(where)))
            about = _details(session, sorted({v for ids in hits.values() for v in ids}))
            if state.stop_flag:
                raise _Bad("用户停止了")
        return _report(root, found, left, where, hits, silent, about)
    except _Bad as e:
        return f"没查成：{e}"
    except Exception as e:
        logger.warning("check_dependencies 出错", exc_info=True)
        return f"没查成：{type(e).__name__}: {e}"
