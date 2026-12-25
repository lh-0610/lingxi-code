"""跨会话的用量和费用（src/usage_stats.py、control/usage_view.py）和设置里那一页。"""
import json
import os
from datetime import date, datetime, timedelta

import pytest

from src import paths, usage_stats as U
from src.control import usage_view as V
from test_shell_popups import answer  # noqa: F401 - 夹具
from test_shell_settings import cfg, no_waiting  # noqa: F401 - 夹具
from test_shell_view import post, spin, ui, window  # noqa: F401 - 夹具

# ruff: noqa: F811
TODAY = date(2026, 12, 26)


def usage(inp=1000, out=100, cached=600, rounds=2):
    return {"rounds": rounds, "input": inp, "output": out, "total": None if inp is None else inp + (out or 0), "cache_read": cached, "cache_write": 0, "reasoning": 0}


def row(model="m1", cost=None, scope="main", name=None, **u):
    return {"model": {"id": model, "name": name or model.upper(), "type": "t"}, "scope": scope, "usage": usage(**u),
            "cost": None if cost is None else {"currency": cost[0], "amount": cost[1]}, "equivalent_tokens": None}


def line(n, *rows, day=TODAY, session="s1", **over):
    noon = datetime(day.year, day.month, day.day, 12).astimezone()
    return {"run_id": f"r{n}", "session_id": session, "model": None, "started_at": noon.isoformat(), "ended_at": noon.isoformat(), "outcome": "completed",
            "ledger": {"version": 1, "main": usage(), "subagents": usage(), "total": usage(), "tools": {}, "subagent_tools": {}, "models": list(rows), "cache_breaks": [], "cost": None, "equivalent_tokens": None},
            **over}


@pytest.fixture
def book(tmp_path):
    def write(*lines):
        p = tmp_path / "book.jsonl"
        p.write_text("".join((x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)) + "\n" for x in lines), encoding="utf-8")
        return U.read(str(p))
    return write


def test_only_good_lines(book, tmp_path):
    wrong = line(9, row())
    wrong["ledger"]["models"][0]["usage"]["input"] = -5
    got = book(line(1, row(), day=TODAY - timedelta(1)), "写到一半 {", "[]", "3", json.dumps({"run_id": "x"}), {**line(2, row()), "ledger": None}, wrong,
               {**line(3, row()), "ended_at": None}, {**line(4, row()), "ended_at": "哪天"}, line(5, row(inp=1), day=TODAY - timedelta(5)), line(1, row(inp=7)))
    assert [(r.day, r.rows[0]["usage"]["input"]) for r in got] == [(TODAY - timedelta(5), 1), (TODAY, 7)], "同一次运行用后一行；按时间排"
    assert U.read(str(tmp_path / "没有.jsonl")) == []


def test_the_day_is_the_local_one(book):
    from datetime import timezone
    for hour in (0, 23):                     # 东边的凌晨、西边的深夜，在 UTC 里是另一天
        [r] = book({**line(1, row()), "ended_at": datetime(2026, 12, 25, hour, 30).astimezone().astimezone(timezone.utc).isoformat()})
        assert r.day == date(2026, 12, 25), "存的是 UTC，算的是本机哪天"


def test_adding_up_and_what_is_not_known(book):
    s = U.summarize(book(line(1, row(cost=("CNY", .5)), row(scope="subagent", cost=("CNY", .25), inp=500, cached=None)),
                         line(2, row(inp=None, out=None, cached=None), session="s2"),
                         line(3, row("m2", cost=("USD", 1.0), inp=3000, cached=0), session="s2"),
                         line(4, row(inp=0, out=0, cached=0, rounds=0))), TODAY)
    t = s.total
    assert (t.runs, t.rounds, t.input, t.output) == (3, 8, 4500, 300), "没用过的那次不算一次"
    assert (t.cached, t.known) == (600, 4000), "没报缓存的那 500 不进命中率"
    assert (t.unknown, t.unpriced, dict(t.cost)) == (1, 1, {"CNY": .75, "USD": 1.0}), "不同的钱不相加"
    assert [(n, x.runs) for n, x in s.models] == [("M2", 1), ("M1", 2)] and [(k, x.runs) for k, x in s.sessions] == [("s2", 2), ("s1", 1)], "多的在前"


def test_half_priced_is_not_priced(book):
    s = U.summarize(book(line(1, row(cost=("CNY", 1)), row("m2")), line(2, row(cost=("CNY", 2)))), TODAY)
    assert (s.total.unpriced, dict(s.total.cost)) == (1, {"CNY": 3})


def test_a_week_adds_its_days(book):
    first = TODAY - timedelta(70)
    monday = first + timedelta(7 - first.weekday())
    s = U.summarize(book(line(0, row(), day=first), *(line(i, row(cost=("CNY", i)), row(inp=None), day=monday + timedelta(i)) for i in (1, 2))), TODAY)
    [week] = [x for a, _b, x in s.spans if a == monday]
    assert (dict(week.cost), week.runs, week.rounds, week.input, week.cached, week.known, week.unknown, week.unpriced) == ({"CNY": 3}, 2, 8, 2000, 1200, 2000, 2, 2)


def test_a_model_without_a_name(book):
    assert U.summarize(book(line(1, {**row(), "model": {"id": "gpt-x", "name": "", "type": "t"}})), TODAY).models[0][0] == "gpt-x"


def test_a_renamed_model_is_one_row(book):
    s = U.summarize(book(line(1, row(name="旧名"), day=TODAY - timedelta(1)), line(2, row(name="新名")), line(3, {**row(), "model": {"id": "", "name": "", "type": ""}})), TODAY)
    assert [(n, t.runs) for n, t in s.models] == [("新名", 2), ("没记下是哪个模型", 1)]


@pytest.mark.parametrize("days, runs", [(1, 1), (7, 2), (8, 3), (0, 4)])
def test_a_range_counts_today(book, days, runs):
    got = book(*(line(i, row(), day=TODAY - timedelta(ago)) for i, ago in enumerate((0, 6, 7, 40))))
    s = U.summarize(got, TODAY, days)
    assert s.total.runs == runs and s.spans[-1][1] == TODAY and sum(x.runs for _a, _b, x in s.spans) == runs
    if days:
        assert len(s.spans) == days and s.spans[0][0] == TODAY - timedelta(days - 1), "没用过的日子也占一格"


@pytest.mark.parametrize("ago, step, word", [(61, 1, "每天"), (62, 7, "每周"), (433, 7, "每周"), (434, 31, "每月")])
def test_long_ranges_get_wider_bars(book, ago, step, word):
    runs = book(line(1, row(cost=("CNY", 1)), day=TODAY - timedelta(ago)), line(2, row(cost=("CNY", 2)), day=TODAY - timedelta(ago)), line(3, row()))
    spans = U.summarize(runs, TODAY).spans
    assert max((b - a).days + 1 for a, b, _x in spans) == step and spans[0][0] == TODAY - timedelta(ago) and spans[-1][1] == TODAY
    assert all(a2 - b1 == timedelta(1) for (_a, b1, _x), (a2, _b, _y) in zip(spans, spans[1:])), "一天不漏、一天不重"
    assert spans[0][2].runs == 2 and dict(spans[0][2].cost) == {"CNY": 3} and spans[0][2].input == 2000
    assert V.view(runs, TODAY, "0")["chart"].startswith(word)


def test_the_first_month_may_be_short(book):
    """从月底开始的：第一格只有两天，也还是「每月」。"""
    assert V.view(book(line(1, row(), day=date(2025, 8, 30))), TODAY, "0")["chart"].startswith("每月")


SESSIONS = {"s1": ("改 <b>登录</b>", "D:/代码/甲"), "s2": ("闲聊", None)}


def test_the_words_with_prices(book):
    v = V.view(book(line(1, row(cost=("CNY", .5), inp=1500000)), line(2, row(cost=("CNY", .0012)), session="s2", day=TODAY - timedelta(1)), line(3, row(cost=("CNY", 1)), session="删了")), TODAY, "7", SESSIONS)
    assert v["tiles"][0] == {"name": "费用", "text": "CNY 1.50", "tip": ""} and v["tiles"][1]["text"] == "1.5M" and v["tiles"][1]["tip"] == "1,502,000"
    assert v["chart"] == "每天的费用" and [b["tall"] for b in v["bars"]] == [0, 0, 0, 0, 0, .0008, 1] and v["bars"][-1] == {"at": "12月26日", "text": "CNY 1.50 · 2 次运行", "tall": 1}
    assert v["bars"][5]["text"] == "CNY 0.0012 · 1 次运行" and v["bars"][0]["text"] == "没有用"
    assert [t["title"] for t in v["tables"]] == ["按模型", "按项目", "用得最多的会话"] and all(t["heads"][-1] == "费用" for t in v["tables"])
    assert [(r["name"], r["tip"]) for r in v["tables"][1]["rows"]] == [(V.GONE, ""), ("甲", "D:/代码/甲"), ("无项目", "")], "画钱的时候按钱排"
    assert [r["name"] for r in v["tables"][2]["rows"]] == [V.GONE, "改 <b>登录</b>", "闲聊"]
    assert v["notes"] == [V.COUNTED] and v["empty"] == "" and v["range"] == "7"


def test_the_words_without(book):
    v = V.view(book(line(1, row()), line(2, row(inp=None, out=None, cached=None))), TODAY, "乱写", {})
    assert v["range"] == "30" and v["chart"].startswith("每天的 token") and v["bars"][-1]["text"] == "1.1K token · 2 次运行"
    assert [t["name"] for t in v["tiles"]] == ["输入 token", "输出 token", "缓存命中", "运行"] and v["tiles"][2]["text"] == "60%"
    assert v["notes"] == [V.COUNTED, "有 1 次运行没上报全用量，合计里只加了知道的。", V.NO_PRICE]
    half = V.view(book(line(1, row(cost=("CNY", 1))), line(2, row())), TODAY)
    assert half["chart"].startswith("每天的 token") and half["notes"][-1] == "有 1 次运行算不出金额（没配单价，或者服务商没报缓存命中），费用里没算进去。", "只有一半有价的，柱子不画钱"
    two = V.view(book(line(1, row(cost=("CNY", 1))), line(2, row(cost=("USD", 2)))), TODAY)
    assert two["chart"].startswith("每天的 token") and two["tiles"][0]["text"] == "CNY 1.00 + USD 2.00"


def test_nothing_yet():
    v = V.view([], TODAY)
    assert v["empty"] and v["notes"] == [V.COUNTED] and len(v["bars"]) == 30 and not any(b["tall"] for b in v["bars"])
    assert V.view([], TODAY, "0")["empty"]


def test_only_the_first_ten(book):
    v = V.view(book(*(line(i, row(inp=100 * i + 1), session=f"s{i}") for i in range(13))), TODAY)
    assert len(v["tables"][2]["rows"]) == 10 and v["tables"][2]["more"] == "还有 3 个没列出来" and v["tables"][0]["more"] == ""


# ── 设置里那一页 ──

def test_the_page_in_settings(ui, cfg, answer, tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "LOG_DIR", str(tmp_path / "logs"))
    os.makedirs(paths.LOG_DIR)
    with open(os.path.join(paths.LOG_DIR, "run_ledger.jsonl"), "w", encoding="utf-8") as f:
        f.writelines(json.dumps(line(i, row(), day=date.today() - timedelta(ago)), ensure_ascii=False) + "\n" for i, ago in enumerate((0, 10)))
    reads, real = [], U.read
    monkeypatch.setattr(U, "read", lambda: reads.append(1) or real())
    seen = []

    def go(p):
        assert p.view["pages"][p.view["page"]]["title"] == "用量" and {"kind": "usage"} in p.view["pages"][p.view["page"]]["blocks"]
        assert reads == [], "没翻到这一页不去数"
        post(ui, t="settingsDo", id=p.id, what="usage", key="7")          # 还没数完又换了一段：不读第二遍，出来的是后点的
        for key in ("30", "7"):
            post(ui, t="settingsDo", id=p.id, what="usage", key=key)
            spin(lambda: ui.wire.ops("settingsUsage")[-1:] and ui.wire.ops("settingsUsage")[-1][2]["range"] == key, what="用量")
            ui.chat_area._flush()
            seen.append(ui.wire.ops("settingsUsage")[-1])
        post(ui, t="popupClose", id=p.id)
    answer(go)
    ui.wire.said.clear()
    ui.web_popups.settings.open("usage")
    assert [v[2]["tiles"][-1]["text"] for v in seen] == ["2", "1"] and reads == [1], "换一段时间不用再读一遍"


def test_it_counts_in_the_first_half_second(ui, cfg, answer, monkeypatch):
    """直接打开到这一页：别的按钮那半秒不算，只看数的算。"""
    from src.control import popups
    monkeypatch.setattr(popups, "SETTLE_S", 60)
    did = []
    from src.ui.web_settings import SettingsWindow
    monkeypatch.setattr(SettingsWindow, "do", lambda self, what, key: did.append(what))

    def go(p):
        post(ui, t="settingsDo", id=p.id, what="logs", key="")
        post(ui, t="settingsDo", id=p.id, what="usage", key="30")
        ui.web_popups.desk.release_all()
    answer(go)
    ui.web_popups.settings.open("usage")
    assert did == ["usage"]
