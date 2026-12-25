"""跨会话的用量和费用：把运行账本（logs/run_ledger.jsonl，一次运行一行）按时间、模型、项目、会话加起来。

- 只有「跑过一轮」的对话在账本里：起标题、整理长期记忆这类后台的小调用没有记，这里也就没有。
- **不知道的不当 0**：没上报用量的、没配单价的，单独数出来有几次，由界面写明；合计只加知道的。
- 金额用每次收尾时算好的那个，不按现在的单价重算（同 run_ledger.normalize）；不同货币不相加。
"""
from __future__ import annotations

import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from .run_ledger import normalize


@dataclass
class Tally:
    runs: int = 0
    rounds: int = 0
    input: int = 0
    output: int = 0
    cached: int = 0
    known: int = 0                           # 上报了缓存命中的那些输入，命中率除以它
    unknown: int = 0                         # 有几次运行没上报全用量
    unpriced: int = 0                        # 有几次运行算不出金额
    cost: dict = field(default_factory=lambda: defaultdict(float))       # 货币 → 金额

    @property
    def tokens(self) -> int:
        return self.input + self.output

    def add(self, rows):
        """一次运行里归这一堆的那几行。"""
        used = [r for r in rows if any(r["usage"][k] for k in ("rounds", "input", "output"))]
        if not used:
            return
        self.runs += 1
        self.unknown += any(r["usage"][k] is None for r in used for k in ("input", "output"))
        self.unpriced += any(r["cost"] is None for r in used)
        for r in used:
            u = r["usage"]
            self.rounds += u["rounds"] or 0
            self.input += u["input"] or 0
            self.output += u["output"] or 0
            if u["cache_read"] is not None and u["input"] is not None:
                self.cached += u["cache_read"]
                self.known += u["input"]
            if r["cost"] is not None:
                self.cost[r["cost"]["currency"].strip()] += r["cost"]["amount"]


@dataclass(frozen=True)
class Run:
    day: date                                # 收尾那一刻，按本机时间算是哪天
    session: str
    rows: tuple


def read(path=None) -> list:
    """账本里读得懂的那些运行，按时间先后。写到一半的行、旧格式、别的内容跳过；同一次运行记了两行的用后一行。"""
    if path is None:
        from . import paths
        path = os.path.join(paths.LOG_DIR, "run_ledger.jsonl")
    runs = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for n, line in enumerate(f):
                try:
                    r = json.loads(line)
                    ledger = normalize(r["ledger"])
                    day = datetime.fromisoformat(r["ended_at"]).astimezone().date()
                except (ValueError, KeyError, TypeError, AttributeError, OSError, OverflowError, RecursionError):
                    continue
                if ledger is not None:
                    runs[r.get("run_id") or n] = Run(day, str(r.get("session_id") or ""), tuple(ledger["models"]))
    except FileNotFoundError:
        return []
    return sorted(runs.values(), key=lambda r: r.day)


@dataclass
class Summary:
    total: Tally
    spans: list                              # [(第一天, 最后一天, Tally)]，中间没用过的也在
    models: list                             # [(名字, Tally)]，用得多的在前
    projects: list                           # [(项目路径；None：无项目；""：不在会话列表里了, Tally)]
    sessions: list                           # [(会话编号, Tally)]


def summarize(runs, today: date, days: int = 0, project_of=lambda session: None) -> Summary:
    """最近 days 天（算上今天；0：全部）。"""
    if days:
        runs = [r for r in runs if today - timedelta(days - 1) <= r.day]
    total, by_day, models, projects, sessions, names = Tally(), *(defaultdict(Tally) for _ in range(4)), {}
    for r in runs:
        total.add(r.rows)
        by_day[r.day].add(r.rows)
        projects[project_of(r.session)].add(r.rows)
        sessions[r.session].add(r.rows)
        mine = defaultdict(list)
        for row in r.rows:
            key = (row["model"]["id"], row["model"]["type"])
            mine[key].append(row)
            names[key] = row["model"]["name"] or row["model"]["id"] or "没记下是哪个模型"        # 改过显示名的用最近那个
        for key, rows in mine.items():
            models[key].add(rows)
    first = today - timedelta(days - 1) if days else runs[0].day if runs else today
    return Summary(total, _spans(first, max(today, runs[-1].day if runs else today), by_day),
                   [(names[k], t) for k, t in _most(models)], _most(projects), _most(sessions))


def _most(tallies) -> list:
    return sorted(((k, t) for k, t in tallies.items() if t.runs), key=lambda kt: -kt[1].tokens)


def _spans(first, last, by_day) -> list:
    """两个月以内一天一根，一年多以内一周一根，再长一个月一根。"""
    long = (last - first).days + 1
    start = (lambda d: d) if long <= 62 else (lambda d: d - timedelta(d.weekday())) if long <= 62 * 7 else (lambda d: d.replace(day=1))
    out, d = [], first
    while d <= last:
        if not out or start(d) != start(out[-1][0]):
            out.append([d, d, Tally()])
        out[-1][1] = d
        if d in by_day:
            _merge(out[-1][2], by_day[d])
        d += timedelta(1)
    return [tuple(s) for s in out]


def _merge(into: Tally, more: Tally):
    for name in ("runs", "rounds", "input", "output", "cached", "known", "unknown", "unpriced"):
        setattr(into, name, getattr(into, name) + getattr(more, name))
    for currency, amount in more.cost.items():
        into.cost[currency] += amount
