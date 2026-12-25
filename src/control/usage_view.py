"""设置里「用量」那一页写什么：数从 usage_stats 来，这里换成字。不知道的写明有几次，不当 0。"""
from __future__ import annotations

import os
from datetime import date

from .. import usage_stats
from .usage_text import _short

RANGES = (("7", "近 7 天"), ("30", "近 30 天"), ("0", "全部"))
DEFAULT = "30"
TOP = 10
COUNTED = "只算对话里的运行，包括子 Agent 和压缩上下文；给会话起标题、用看图模型转述图片没有记账，不在里面。"
NO_PRICE = "没有金额：config.json 的 model_pricing 里没配单价，或者服务商没报缓存命中、算不出来。配好以后的运行才有，以前的不补算。"


def index() -> dict:
    """会话编号 → (标题, 项目路径或 None)。"""
    from .. import memory
    return {s["id"]: (str(s.get("title") or "未命名"), s.get("project")) for s in memory.list_sessions("__all__")}


def money(cost) -> str:
    return " + ".join(f"{c} {a:,.2f}" if a >= 0.995 else f"{c} {a:.4f}" for c, a in sorted(cost.items()))


def hit(t) -> str:
    return f"{t.cached * 100 / t.known:.0f}%" if t.known else "未知"


def _row(name, t, priced, tip="") -> dict:
    return {"name": name, "tip": tip, "cells": [str(t.runs), _short(t.input), hit(t), _short(t.output), *([money(t.cost) or "—"] if priced else [])]}


def _table(title, rows, priced, more=0) -> dict:
    return {"title": title, "heads": ["运行", "输入", "缓存命中", "输出", *(["费用"] if priced else [])], "rows": rows,
            "more": f"还有 {more} 个没列出来" if more > 0 else ""}


def _date(first: date, last: date) -> str:
    one = f"{first.month}月{first.day}日"
    return one if first == last else f"{one} – {last.month}月{last.day}日"


def view(runs, today, picked=DEFAULT, sessions=None) -> dict:
    sessions = sessions or {}
    if picked not in dict(RANGES):
        picked = DEFAULT
    s = usage_stats.summarize(runs, today, int(picked), lambda sid: sessions[sid][1] if sid in sessions else "")
    t, priced = s.total, bool(s.total.cost)
    by_cost = len(t.cost) == 1 and not t.unpriced        # 每一次都有金额、又是同一种货币，柱子才画钱
    size = (lambda x: next(iter(x.cost.values()), 0)) if by_cost else (lambda x: x.tokens)          # 柱子多高、表里谁在前，看的是同一个数
    tall = [size(x) for _a, _b, x in s.spans]
    top = max(tall, default=0)

    def by_size(some):
        return sorted(some, key=lambda kt: -size(kt[1]))
    bars = [{"at": _date(a, b), "text": (money(x.cost) if by_cost and x.cost else f"{_short(x.tokens)} token") + f" · {x.runs} 次运行" if x.runs else "没有用",
             "tall": round(v / top, 4) if top else 0} for (a, b, x), v in zip(s.spans, tall)]
    notes = [COUNTED]
    if t.unknown:
        notes.append(f"有 {t.unknown} 次运行没上报全用量，合计里只加了知道的。")
    if t.runs and not priced:
        notes.append(NO_PRICE)
    elif t.unpriced:
        notes.append(f"有 {t.unpriced} 次运行算不出金额（没配单价，或者服务商没报缓存命中），费用里没算进去。")
    longest = max((b - a).days for a, b, _x in s.spans)
    wide = "每天" if longest == 0 else "每周" if longest < 7 else "每月"
    return {
        "range": picked, "ranges": [{"key": k, "text": text} for k, text in RANGES], "empty": "" if t.runs else "这段时间没有用过。",
        "tiles": [*([{"name": "费用", "text": money(t.cost), "tip": ""}] if priced else []),
                  {"name": "输入 token", "text": _short(t.input), "tip": f"{t.input:,}"}, {"name": "输出 token", "text": _short(t.output), "tip": f"{t.output:,}"},
                  {"name": "缓存命中", "text": hit(t), "tip": "输入里有多少是读缓存的，便宜得多"},
                  {"name": "运行", "text": f"{t.runs:,}", "tip": f"一共 {t.rounds:,} 轮模型调用"}],
        "chart": f"{wide}的{'费用' if by_cost else ' token（输入 + 输出）'}", "bars": bars,
        "tables": [_table("按模型", [_row(name, x, priced) for name, x in by_size(s.models)], priced),
                   _table("按项目", [_row(_project(p), x, priced, p or "") for p, x in by_size(s.projects)[:TOP]], priced, len(s.projects) - TOP),
                   _table("用得最多的会话", [_row(sessions[i][0] if i in sessions else GONE, x, priced) for i, x in by_size(s.sessions)[:TOP]], priced, len(s.sessions) - TOP)],
        "notes": notes}


GONE = "（已删除、没保存的会话）"


def _project(path) -> str:
    return "无项目" if path is None else os.path.basename(path.rstrip("\\/")) or path if path else GONE
