"""定时任务：有哪些、下次什么时候跑、错过了没有。只管记和算，真正开跑在 control/schedule_runs.py。

- 存在 chat_memory/schedules.json。灵犀开着（收在托盘里也算）才跑；没开着、电脑睡着时到点的算错过，不悄悄补跑。
- **读不出来就当没有，而且不写回去**：被占用时写一份空的，会把用户建的全清掉。
- 时间都是本机的钟点，不带时区：换了时区、调了钟，「每天 9 点」还是看着墙上的钟 9 点。
"""
import calendar
import contextlib
import json
import os
import threading
import time
import uuid
from collections import namedtuple
from datetime import date, datetime, timedelta

from . import paths, watches
from .paths import logger

_LOCK = threading.RLock()

DAILY, WEEKDAYS, WEEKLY, MONTHLY, ONCE = CLOCKS = ("daily", "weekdays", "weekly", "monthly", "once")
REPEATS = CLOCKS + watches.KINDS         # 后两种不看钟：有新提交、文件夹里有新文件就跑（noticed）
# 没人看着的时候准它做到哪一步：只读 / 改项目里的文件 / 再加跑命令
READ, EDIT, RUN = ACCESS = ("read", "edit", "run")
ACCESS_NOTES = {                         # 设置里、对话里建的确认卡上，说的是同一句
    READ: "只看不动：读文件、查 Git 记录、搜网页。记住过的权限也不算，只有核对依赖漏洞例外",
    EDIT: "能改这个项目里的文件，命令只能跑你记住过的，不跑测试。删除、移动、改项目外的不行",
    RUN: "再加上命令和测试。删除、Git 提交和推送、发布、改系统设置的会拦下，但它自己写的脚本里做的拦不全：只交给信得过的活",
}
WEEK = "一二三四五六日"
CORRECTED = timedelta(hours=2)           # 刚跑过又往回拨了这么多以内：对时、夏令时，不是钟错了
GRACE = timedelta(minutes=10)            # 晚这么久以内照跑（上一个还没跑完、机器正忙），再晚算错过
STREAK, A_DAY = 20, 100                  # 有事就跑、又会改东西的：一跑完就又被叫起来最多连着几次、一天最多几次。两个任务互相触发、自己触发自己时有个头
PATIENCE, LOOK_S = timedelta(minutes=2), 10          # 还有文件没落定时最多再等多久；看一眼最多等几秒
GAP = timedelta(minutes=5)               # 有事就跑的，两次之间至少隔这么久：连着来十个提交，跑一次就够
NAME_MAX, PROMPT_MAX, COUNT_MAX = 40, 20_000, 50

QUEUED, RUNNING, DONE, UNCHECKED, FAILED, STOPPED, MISSED, BROKEN = "queued", "running", "done", "unchecked", "failed", "stopped", "missed", "broken"
SAID = {QUEUED: "排着队", RUNNING: "正在跑", DONE: "做完了", UNCHECKED: "做完了，改的没核对过", FAILED: "没跑完", STOPPED: "停下了", MISSED: "错过了", BROKEN: "跑到一半灵犀退出了"}


set_aside = ""                           # 文件坏了挪到哪儿去了：说给用户听，设置里那一页也写着


class Unreadable(Exception):
    """文件现在读不出来（被占用、磁盘错）：不能当成一个都没有再写回去。"""


# ── 存取 ─────────────────────────────────────────────────

def _valid(t) -> bool:
    """用得了的一条：手改坏了哪一项都不能让灵犀打不开。"""
    try:
        last = t["last"]
        next_after(t["when"], datetime.now())
        words(t["when"])
        return (all(isinstance(t[k], str) and t[k] for k in ("id", "name", "prompt")) and isinstance(t["model"], str) and t["access"] in ACCESS
                and isinstance(t["project"], str | None) and isinstance(t["next"], str | None) and isinstance(t.get("ask"), str | None) and isinstance(t.get("why"), str | None)
                and isinstance(t.get("blind"), str | None) and isinstance(t.get("fires"), list | None) and isinstance(t.get("ran"), str | None) and (last is None or all(isinstance(last[k], str) for k in (
                    "at", "status", "note", "session"))))
    except (KeyError, TypeError, ValueError, AttributeError, IndexError, OverflowError):
        return False


def _raw() -> list:
    path = paths.schedules_file()
    try:
        with open(path, encoding="utf-8-sig") as f:          # 记事本存的带 BOM
            data = json.load(f)
    except FileNotFoundError:
        return []
    except ValueError as e:                              # 内容坏了：留个底再从头来，别每次都读不出来
        global set_aside
        logger.warning(f"定时任务文件坏了，另存成 .bad 后重来: {e}")
        with contextlib.suppress(OSError):
            os.replace(path, path + ".bad")
            set_aside = f"定时任务的文件坏了，原来那些现在用不了。原文件另存在 {path}.bad"
        return []
    except OSError as e:
        raise Unreadable(f"定时任务文件现在读不出来：{e}") from e
    tasks = data.get("tasks") if isinstance(data, dict) else None
    return tasks if isinstance(tasks, list) else []


def _load() -> list:
    """认得出来的那些。认不出来的（手改坏了、新版本写的）不用，存的时候原样留着。"""
    return [t for t in _raw() if _valid(t)]


def _save(tasks) -> None:
    """写不进去抛 OSError。"""
    tasks = [*tasks, *(t for t in _raw() if not _valid(t))]
    path = paths.schedules_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"tasks": tasks}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def listed() -> list:
    """现在有哪些。读不出来抛 Unreadable：不能说成一个都没有。"""
    with _LOCK:
        return _load()


def get(task_id):
    """没有这一条是 None；读不出来抛 Unreadable。"""
    return next((t for t in listed() if t["id"] == task_id), None)


def update(task_id, **changes) -> bool:
    """改一条里的几项。已经删了返回 False；写不进去抛 OSError / Unreadable。"""
    with _LOCK:
        tasks = _load()
        for t in tasks:
            if t["id"] == task_id:
                t.update(changes)
                _save(tasks)
                return True
        return False


def check(*, name, prompt, project, access, when, now=None, **_more) -> tuple:
    """填得对不对，不对抛 ValueError，话可以直接给用户看。返回 (下一次, 看着的那个地方现在的样子)。"""
    name, prompt = " ".join(name.split()), prompt.strip()
    if not name or not prompt:
        raise ValueError("名字和要做的事都要写")
    if len(name) > NAME_MAX or len(prompt) > PROMPT_MAX:
        raise ValueError(f"名字最多 {NAME_MAX} 个字，要做的事最多 {PROMPT_MAX} 个字")
    if access not in ACCESS:
        raise ValueError("权限认不出来")
    if access != READ and not project:
        raise ValueError("要改文件、跑命令就得选一个项目：没有项目时不知道该在哪个文件夹里动手")
    now = now or datetime.now()
    at, watching = next_after(when, now), when["repeat"] in watches.KINDS
    if when["repeat"] == watches.COMMIT and not project:
        raise ValueError("看哪个项目的提交？选一个项目")
    if watching:
        try:
            state = watches.look(when, project)
        except watches.Blind as e:
            raise ValueError(str(e)) from e
    if at is None and not watching:
        raise ValueError(f"这个时间已经过了，现在是 {now:%Y-%m-%d %H:%M}")
    return at, watches.first(when, state) if watching else None


def put(*, name, prompt, project, access, model, when, late, editing=None, now=None) -> str:
    """新建，或者改 editing（编号）那一条。返回编号；填得不对抛 ValueError。"""
    at, seen = check(name=name, prompt=prompt, project=project, access=access, when=when, now=now)
    name, prompt = " ".join(name.split()), prompt.strip()
    new = {"name": name, "prompt": prompt, "project": project or None, "access": access, "model": model, "when": when, "late": bool(late),
           "enabled": True, "next": _stamp(at) if at else None, "over": False, "seen": seen}          # 建好以后放进来的就算新的，不等第一眼
    with _LOCK:
        tasks = _load()
        old = next((t for t in tasks if t["id"] == editing), None)
        if old is not None:
            if old["when"] == when and old["project"] == new["project"]:
                new["seen"] = old.get("seen")
            else:                                        # 换了看的地方、改成看钟：以前攒的由头不算了
                new["why"] = new["blind"] = ""
            on = old.get("enabled") or old.get("over") and old["when"] != when        # 跑过的「只一次」改了时间就是还要跑；自己关掉的改什么都还是关着
            old.update(new, enabled=bool(on), over=bool(old.get("over") and not on))
        else:
            if len(tasks) >= COUNT_MAX:
                raise ValueError(f"最多 {COUNT_MAX} 个")
            old = {"id": uuid.uuid4().hex[:12], **new, "last": None}
            tasks.append(old)
        _save(tasks)
        return old["id"]


def drop(task_id) -> None:
    with _LOCK:
        _save([t for t in _load() if t["id"] != task_id])


def switch(task_id, on: bool, now=None) -> None:
    """开 / 关。重新打开从现在往后算，关着的时候到点的不算错过；因为停不下来被关掉的（held）接着没看的看。「只一次」又过了时间的打不开，抛 ValueError。"""
    t = get(task_id)
    if t is None:
        return
    at = next_after(t["when"], now or datetime.now())
    if on and at is None and t["when"]["repeat"] not in watches.KINDS:
        raise ValueError("它只跑一次，时间已经过了。点「编辑」换个时间。")
    update(task_id, enabled=bool(on), next=_stamp(at) if at else None, over=False, seen=t.get("seen") if on and t.get("held") else None, held=False, why="", fires=[], blind="")


# ── 什么时候 ──────────────────────────────────────────────

def _stamp(at) -> str:
    return at.strftime("%Y-%m-%dT%H:%M")


def _clock(text) -> tuple[int, int]:
    h, m = text.strip().replace("：", ":").split(":")
    if not (h.isdecimal() and m.isdecimal() and len(m) == 2 and int(h) < 24 and int(m) < 60):
        raise ValueError(text)
    return int(h), int(m)


def make_when(repeat, clock, *, weekday=0, day="", folder="", match="") -> dict:
    """填的 → 什么时候。看不懂抛 ValueError，话可以直接给用户看。weekday：0 是周一。day：每月几号，或者只一次的那天。
    folder、match：看哪个文件夹、哪些文件（*.pdf，多个用 | 隔开，空是全部）。"""
    if repeat == watches.COMMIT:
        return {"repeat": repeat}
    if repeat == watches.FILES:
        if not os.path.isabs(folder.strip()):
            raise ValueError("要看哪个文件夹？点「浏览」选一个")
        return {"repeat": repeat, "folder": os.path.normpath(folder.strip()), "match": match.strip()}
    try:
        h, m = _clock(clock)
    except ValueError:
        raise ValueError("几点要写成 09:00 这样（24 小时制）") from None
    when = {"repeat": repeat, "at": f"{h:02}:{m:02}"}
    if repeat == WEEKLY:
        when["weekday"] = int(weekday)
    elif repeat == MONTHLY:
        text = day.strip().rstrip("号日")
        if not (text.isdecimal() and 1 <= int(text) <= 31):
            raise ValueError("每月几号要写 1 到 31 之间的数")
        when["day"] = int(text)
    elif repeat == ONCE:
        try:
            when["date"] = date(*(int(p) for p in day.strip().replace("/", "-").split("-"))).isoformat()
        except (ValueError, TypeError):
            raise ValueError("哪一天要写成 2026-12-31 这样") from None
    elif repeat not in REPEATS:
        raise ValueError("多久一次认不出来")
    return when


def _on(when, day) -> bool:
    repeat = when["repeat"]
    if repeat == DAILY:
        return True
    if repeat == WEEKDAYS:
        return day.weekday() < 5
    if repeat == WEEKLY:
        return day.weekday() == when["weekday"]
    if repeat == MONTHLY:                                # 没有 31 号的月份算最后一天
        return day.day == min(when["day"], calendar.monthrange(day.year, day.month)[1])
    return day.isoformat() == when["date"]


def next_after(when, now):
    """now 之后的下一次；再也没有了、不看钟的是 None。when 不对抛 KeyError / ValueError / TypeError。"""
    if when["repeat"] in watches.KINDS:
        if when["repeat"] == watches.FILES and not (os.path.isabs(when["folder"]) and isinstance(when.get("match"), str)):
            raise ValueError(when)
        return None
    h, m = _clock(when["at"])
    if when["repeat"] not in REPEATS:
        raise ValueError(when["repeat"])
    if when["repeat"] == ONCE:
        at = datetime.combine(date.fromisoformat(when["date"]), datetime.min.time()).replace(hour=h, minute=m)
        return at if at > now else None
    for ahead in range(63):                              # 每月一次的最多隔 31 天，多看一个月总找得到
        day = (now + timedelta(days=ahead)).date()
        at = datetime(day.year, day.month, day.day, h, m)
        if at > now and _on(when, day):
            return at
    raise ValueError(f"找不到下一次：{when}")


def due(now=None) -> tuple[list, list]:
    """(现在该跑的, 刚发现错过了的)，并且把它们的下一次往后推。每次看一眼只往后推，所以同一次不会跑两遍。

    写不进去就当什么都没到点：推不动下一次还开跑的话，每看一眼都会再跑一遍。"""
    now = now or datetime.now()
    run, missed = [], []
    with _LOCK:
        try:
            tasks = _load()
        except Unreadable:
            return [], []
        changed = False
        for t in tasks:
            if not t.get("enabled") or t["when"]["repeat"] in watches.KINDS:
                continue
            coming = next_after(t["when"], now)
            try:
                at = datetime.fromisoformat(t["next"])
            except (KeyError, TypeError, ValueError):    # 文件被手改过：从现在往后算
                at = coming
            if at is not None and at > now:
                # 钟往回拨过：不然要等到原来那个日子。对时拨回几秒、下一次又成了刚跑过的那一次，不算
                if coming is not None and at > coming and not (_stamp(coming) == t.get("slot") and _just(t.get("ran"), now)):
                    t["next"], changed = _stamp(coming), True
                continue
            changed = True
            t["next"] = _stamp(coming) if coming else None
            t["enabled"], t["over"] = coming is not None, coming is None
            if at is None:
                continue
            t["slot"], t["ran"] = _stamp(at), _stamp(now)
            if now - at <= GRACE:
                run.append(dict(t))
            else:
                t["last"] = {"at": _stamp(at), "status": MISSED, "note": "", "session": ""}
                t["ask"] = None if t.get("late") else _stamp(at)
                missed.append(dict(t))
        if changed:
            try:
                _save(tasks)
            except OSError as e:
                logger.error(f"定时任务的下一次没能写进文件，这次先不跑: {e}")
                return [], []
    return run, missed


Seen = namedtuple("Seen", "run tired")           # 该跑的编号；叫起来太多次、先关掉了的 [(编号, 怎么说)]
_views = {}                              # 编号 → 上一眼：{"state": 样子, "since": 从什么时候起就有能说的了, "quiet": 上次跑完以后有几眼没事, "blind": 连着几眼看不了}
_jobs = {}                               # 编号 → 正在看它的线程：网络盘可能一卡几分钟，不能拖住别的


def _look(tasks) -> dict:
    """编号 → (那一条, watches.news 的结果 / Blind)。一个一个线程看，等不到的先当看不了。不拿锁。"""
    got = {}

    def one(t):
        view = _views.setdefault(t["id"], {})
        try:
            state = watches.look(t["when"], t["project"])
            if not watches.fits(t["when"], t.get("seen")):
                got[t["id"]] = (t, (watches.first(t["when"], state), "", False))
            else:
                got[t["id"]] = (t, watches.news(t["when"], t["seen"], view.get("state"), state, t["project"]))
            view["state"] = state
        except watches.Blind as e:
            got[t["id"]] = (t, e)
        except Exception as e:                           # 一个出了怪事，不能连累别的
            logger.exception(f"定时任务「{t['name']}」没看成")
            got[t["id"]] = (t, watches.Blind(f"看不了：{type(e).__name__}"))
    for t in tasks:
        if (job := _jobs.get(t["id"])) is None or not job.is_alive():
            _jobs[t["id"]] = threading.Thread(target=one, args=(t,), daemon=True, name="schedule-look")
            _jobs[t["id"]].start()
    end = time.monotonic() + LOOK_S
    for t in tasks:
        _jobs[t["id"]].join(max(0, end - time.monotonic()))
    return {t["id"]: got.get(t["id"]) or (t, watches.Blind("那个位置一直没有回应（网络盘断了？）")) for t in tasks}


def noticed(busy=(), now=None) -> Seen:
    """有事就跑的那几个看一眼。出了什么事写在那一条的 why 里。会碰磁盘、可能是网络盘，**放后台线程叫**；碰磁盘的都在锁外面，界面线程要同一把锁。

    busy：正在跑、排着队的，这次先不看，出了什么事等它跑完再说。"""
    now = now or datetime.now()
    try:
        mine = [t for t in listed() if t.get("enabled") and t["when"]["repeat"] in watches.KINDS and t["id"] not in busy and not _just(t.get("ran"), now, GAP)]
    except Unreadable:
        return Seen([], [])
    looked = _look(mine)
    run, tired, changed = [], [], False
    with _LOCK:
        try:
            tasks = _load()
        except Unreadable:
            return Seen([], [])
        for t in tasks:
            was, saw = looked.get(t["id"], (None, None))
            if was is None or not t.get("enabled") or any(t.get(k) != was.get(k) for k in ("when", "project", "seen")):          # 看的时候被改了、关了
                continue
            view = _views.setdefault(t["id"], {})
            if isinstance(saw, watches.Blind):
                view["blind"] = view.get("blind", 0) + 1
                if view["blind"] >= 3 and t.get("blind") != str(saw):          # 网络盘断一下不算
                    t["blind"], changed = str(saw), True
                continue
            view["blind"] = 0
            if t.get("blind"):
                t["blind"], changed = "", True
            keep, said, more = saw
            if said and more:                            # 还有没落定的：等一等，一起说；有的（日志）永远落不定，等够了就不等了
                view.setdefault("since", now)
                if now - view["since"] < PATIENCE:
                    continue
            if not said:
                view["quiet"] = view.get("quiet", 0) + (not more)
                if keep is not None:
                    t["seen"], changed = keep, True
                continue
            view.pop("since", None)
            if over := _spinning(t, view, now):
                t.update(enabled=False, held=True, last={"at": _stamp(now), "status": STOPPED, "note": f"{over}，先关掉了：可能是它自己、或者别的任务改的东西又把它叫起来。看清楚再打开，没看的那些到时候接着看", "session": ""})
                tired.append((t["id"], f"「{t['name']}」{over}"))
                changed = True
                continue
            before = t.get("why")                        # 上次没能开跑的，这次一起说
            t.update(seen=keep, ran=_stamp(now), why=f"{before}\n\n{said}"[-8000:] if before else said)
            run.append(t["id"])
            changed = True
        if changed:
            try:
                _save(tasks)
            except OSError as e:                         # 记不住看到哪儿了就不跑：不然每看一眼都算有新的
                logger.warning(f"定时任务看到哪儿了没能写进文件，这次先不跑: {e}")
                return Seen([], [])
    return Seen(run, tired)


def _spinning(t, view, now) -> str:
    """是不是停不下来了：一跑完马上又被叫起来，连着好多次；或者一天里太多次。只看不改的不会把别人叫起来，不管。

    用户自己接连放文件也会有连着几次，所以数得宽；慢的来回触发（每次隔着十几分钟）靠一天的总数。"""
    lately = [s for s in t.get("fires") or [] if _just(s, now, timedelta(days=1))]
    streak = 0 if view.pop("quiet", 0) >= 3 else view.get("streak", 0) + 1
    if t["access"] == READ:
        return ""
    if streak >= STREAK or len(lately) >= A_DAY:
        t["fires"], view["streak"] = [], 0
        return f"一跑完就又被叫起来，连着 {STREAK} 次" if streak >= STREAK else f"一天里被叫起来 {A_DAY} 次"
    t["fires"], view["streak"] = [*lately, _stamp(now)], streak
    return ""


def settle(task_id, wrote) -> None:
    """跑完了：它自己写进看着的那个文件夹的，不算新文件。只认它用工具写过的这几个，别的照常比。在它自己的线程里叫。"""
    try:
        t = get(task_id) if wrote else None
        if t is None or t["when"]["repeat"] != watches.FILES:
            return
        now, when = watches.marks(t["when"], wrote), t["when"]          # 碰磁盘的在锁外面做完
        with _LOCK:
            tasks = _load()
            t = next((t for t in tasks if t["id"] == task_id), None)
            if t is not None and t["when"] == when and watches.fits(when, t.get("seen")):
                t["seen"] = {n: m for n, m in {**t["seen"], **now}.items() if m}
                _save(tasks)
    except (Unreadable, OSError) as e:
        logger.warning(f"定时任务自己写过哪些文件没记上，可能会再把自己叫起来一次: {e}")


def _just(ran, now, within=CORRECTED) -> bool:
    """上次跑的时候，和现在的钟差得不多。钟快了一天时跑过的那次不算数，拨回来以后真正的那一次还要跑。"""
    try:
        return abs(datetime.fromisoformat(ran) - now) <= within
    except (TypeError, ValueError):
        return False


def after_restart(alive=()) -> list | None:
    """启动时把上次没了结的理一遍：「正在跑」的是跑到一半灵犀没了；「排着队」的没轮到，算错过。alive：这次启动以后才排上的，不算。
    返回没轮到、又说好了直接补跑的那些；文件读写不了返回 None，过一会儿再理。"""
    with _LOCK:
        try:
            tasks, again, changed = _load(), [], False
            for t in tasks:
                last = t["last"] or {}
                if t["id"] in alive or last.get("status") not in (RUNNING, QUEUED):
                    if t["id"] not in alive and t.get("why") and t.get("enabled") and (t.get("ran") or "") > last.get("at", ""):          # 看到了、还没排上就关了；没能开跑的不每次启动都试
                        again.append(t["id"])
                    continue
                changed = True
                if last["status"] == RUNNING:
                    last["status"] = BROKEN
                    continue
                last["status"] = MISSED
                if t.get("late") or t["when"]["repeat"] in watches.KINDS:          # 新提交、新文件还在那儿，补上就是
                    again.append(t["id"])
                else:
                    t["ask"] = last["at"]
            if changed:
                _save(tasks)
            return again
        except (Unreadable, OSError) as e:
            logger.warning(f"定时任务上次的结果没改成，过一会儿再来: {e}")
            return None


def unasked() -> list:
    """错过了、还没问过用户要不要补跑的。单独记着，不看 last：后来又跑了一次、上次的结果晚到，都不能把它盖掉。"""
    return [t for t in listed() if t.get("ask")]


def asked(task_ids) -> None:
    """错过的问过用户了，以后不再问。"""
    with _LOCK:
        try:
            tasks = _load()
            for t in tasks:
                if t["id"] in task_ids:
                    t["ask"] = None
            _save(tasks)
        except (Unreadable, OSError) as e:
            logger.warning(f"定时任务「问过了」没记上，下次打开可能再问一遍: {e}")


def words(when) -> str:
    """「每周五 18:00」「有新提交时」。"""
    repeat = when["repeat"]
    if repeat == watches.COMMIT:
        return "有新提交时"
    if repeat == watches.FILES:
        return f"「{os.path.basename(when['folder']) or when['folder']}」里有新文件时" + (f"（{when['match']}）" if when["match"] else "")
    head = {DAILY: "每天", WEEKDAYS: "周一到周五"}.get(repeat) or (
        f"每周{WEEK[when['weekday']]}" if repeat == WEEKLY else f"每月 {when['day']} 号" if repeat == MONTHLY else when["date"])
    return f"{head} {when['at']}"
