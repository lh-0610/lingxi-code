"""定时任务到点开跑、跑完记下来、错过了问一声。什么时候算到点在 schedules.py，没人看着时准做什么在 unattended.py。

- 每隔一会儿看一眼（`look_at_schedules`）。一次只跑一个，别的排着：同时开好几个，机器和账单都受不了。
- 跑在一个自己的后台会话里，和用户正看着的会话互不影响；结果就是那个会话，在左侧它的项目下面。
- 没跑成也要说出来：静悄悄地没跑，用户会以为跑过了。
"""
import contextlib
import os
import threading
import time
from datetime import datetime

from langchain_core.messages import HumanMessage, SystemMessage

from .. import agent, models, paths, projects, roles, schedules, unattended
from .. import session as _session
from .. import task_state as _ts
from ..paths import logger
from ..tools_common import fence
from .message_text import strip_emoji
from .notices import one_line

FIRST_MS, EVERY_MS = 6000, 20_000        # 刚打开的几秒界面还没画好，问了也没人看得见
LIMIT_S = 3600                           # 一次最多跑多久：没人看着，卡住了不能占着一整天
STUCK_S = 180                            # 叫停了这么久还不停：说一声，后面的都在等它
_STATUS = {"completed": schedules.DONE, "cancelled": schedules.STOPPED, "unverified": schedules.UNCHECKED}


class _Run:
    def __init__(self, task, sess, last):
        self.id, self.name, self.sess, self.last = task["id"], task["name"], sess, last
        self.marks = sess.unattended                 # 跑完标记就摘了，拒绝过几步、怎么结束的还要看
        self.seen, self.spent, self.overtime, self.told = time.monotonic(), 0.0, False, False

    def tick(self):
        """跑了多久。一眼一眼地加：中间电脑睡了一觉，那几个小时不算它的。"""
        now = time.monotonic()
        self.spent += min(now - self.seen, 3 * EVERY_MS / 1000)
        self.seen = now


def when_said(stamp) -> str:
    """「12-26 18:00」。"""
    return stamp[5:].replace("T", " ")


def model_for(task) -> tuple[int, str]:
    """(用哪个模型, 用不了的原因)。没指定就用上次用的。"""
    if task["model"]:
        i = models.resolve_model_ref(task["model"])
        if i < 0:
            return -1, f"找不到模型「{task['model']}」"
    else:
        i = agent._resolve_default_model_index()             # 和打开灵犀时选的是同一个：上次用的 → 设置里默认的 → 能直接用的
    if models.MODEL_LIST[i][1] == "claude-code":
        return -1, "Claude Code 有自己的一套权限，管不住它，不能用来跑定时任务。换一个模型"
    return i, "；".join(models.get_model_config_issues(i))


class ScheduleControl:
    def start_schedules(self):
        """界面起来以后叫一次。"""
        self.ui.later(FIRST_MS, self.look_at_schedules)
        self._tidy_schedules()

    def _tidy_schedules(self) -> bool:
        """上次没了结的理一遍。文件正被占用就没理成，下次看一眼时再来。"""
        if not self.schedules_tidy:
            again = schedules.after_restart({*self.schedule_queue, *([self.schedule_run.id] if self.schedule_run else [])})
            self.schedules_tidy = again is not None
            for task_id in again or ():
                self.line_up_schedule(task_id)
        return self.schedules_tidy

    def look_at_schedules(self):
        self.ui.later(EVERY_MS, self.look_at_schedules)      # 先排好下一次：后面出了错、问话没人答，都不能从此不看了
        if not self._tidy_schedules():
            return
        run, missed = schedules.due()
        if schedules.set_aside and not self._told_set_aside:
            self._told_set_aside = True
            self.ui.toast(schedules.set_aside, 8000)
        for task in run + [t for t in missed if t.get("late")]:
            self.line_up_schedule(task["id"])
        self._look_around()
        for task_id, last in list(self.schedule_unsaved.items()):
            self._write_down(task_id, last)
        self._watch_the_clock()
        self.next_schedule()
        if missed:
            self.ui.schedules_changed()
        self._ask_about_missed()

    def _look_around(self):
        """有事就跑的那几个：看在后台线程里看（网络盘会卡住），这里收上一眼的结果、再放出去看下一眼。"""
        if self._watcher is not None and self._watcher.is_alive():
            return
        with contextlib.suppress(schedules.Unreadable):      # 读不出来就留着，下一眼再收
            while self.schedule_news:
                task_id, tired = self.schedule_news[0]
                task = schedules.get(task_id)
                self.schedule_news.popleft()
                if tired:
                    self.ui.notify_schedule(None, False, f"{tired}，先关掉了。可能是它自己或别的任务改的东西又触发了它，到 设置 → 定时 看一眼")
                    self.ui.schedules_changed()
                elif task is not None and task.get("enabled"):          # 看到以后、收之前关掉了的不跑
                    self.line_up_schedule(task_id)
        busy, root = {*self.schedule_queue, *([self.schedule_run.id] if self.schedule_run else [])}, paths.get_data_dir()

        def look():
            paths.set_data_dir(root)
            try:
                got = schedules.noticed(busy)
                self.schedule_news.extend([*((i, "") for i in got.run), *got.tired])
            except Exception:
                logger.exception("看有没有新提交、新文件时出错了")
            finally:
                paths.set_data_dir(None)
        self._watcher = threading.Thread(target=look, daemon=True, name="schedule-watch")
        self._watcher.start()

    def _watch_the_clock(self):
        now = self.schedule_run
        if now is None:
            return
        now.tick()
        if now.spent > LIMIT_S and not now.overtime:
            logger.warning(f"定时任务「{now.name}」跑了 {LIMIT_S // 60} 分钟还没完，停下它")
            now.overtime = now.sess.stop_flag = True
        elif now.overtime and now.spent > LIMIT_S + STUCK_S and not now.told:
            now.told = True
            self.ui.notify_schedule(now.sess, False, f"「{now.name}」跑满 {LIMIT_S // 60} 分钟了还停不下来，别的定时任务都在等它。重启灵犀能让它停下")

    def line_up_schedule(self, task_id) -> bool:
        """排进去等着跑。已经排着、正在跑的不再加一遍。"""
        if task_id in self.schedule_queue or (self.schedule_run is not None and self.schedule_run.id == task_id):
            return False
        self.schedule_queue.append(task_id)
        self._write_down(task_id, {"at": schedules._stamp(datetime.now()), "status": schedules.QUEUED, "note": "", "session": ""})
        return True

    def unqueue_schedule(self, task_id, why="排着队的时候关掉了"):
        """关掉、删掉、改了：排着的不再跑。正在跑的跑完为止。"""
        if task_id in self.schedule_queue:
            self.schedule_queue.remove(task_id)
            self._write_down(task_id, {"at": schedules._stamp(datetime.now()), "status": schedules.STOPPED, "note": why, "session": ""})

    def run_schedule_now(self, task_id) -> str:
        """「现在跑一次」。返回说给用户的话。"""
        if not self.line_up_schedule(task_id):
            return "它正在跑，或者已经排着了"
        self.next_schedule()
        now = self.schedule_run
        return "开跑了，在左侧的会话列表里" if now is not None and now.id == task_id else "排上了，前一个跑完就跑" if task_id in self.schedule_queue else ""

    def next_schedule(self):
        """手头空着就开跑下一个。"""
        while self.schedule_run is None and self.schedule_queue:
            try:
                task = schedules.get(self.schedule_queue[0])
            except schedules.Unreadable as e:                # 文件正被占用：不是没有了，留在队里下次再看
                logger.warning(str(e))
                return
            self.schedule_queue.pop(0)
            if task is None:                                 # 排着的时候被删了
                continue
            try:
                problem = self._start_schedule(task)
            except Exception as e:                           # 一个起不来，不能连累后面的
                logger.exception(f"定时任务「{task['name']}」没能开跑")
                problem = str(e) or type(e).__name__
            if problem:
                run, self.schedule_run = self.schedule_run, None
                if run is not None:                          # 会话建了、没跑起来：别留着一个「正在跑」的
                    _session.drop(run.sess.key)
                self._write_down(task["id"], {"at": schedules._stamp(datetime.now()), "status": schedules.FAILED, "note": problem, "session": ""})
                self.ui.notify_schedule(None, False, f"「{task['name']}」没能开跑：{problem}")

    def _start_schedule(self, task) -> str:
        """开跑，返回开不了的原因。"""
        project = task["project"]
        if project and not os.path.isdir(project):
            return f"项目文件夹不在了：{project}"
        if project and not any(projects._same(os.path.normpath(p["path"]), os.path.normpath(project)) for p in projects.list_projects()):
            return "这个项目已经从左侧移除了，跑出来的会话没地方放。点「编辑」换一个项目"
        index, problem = model_for(task)
        if problem:
            return problem
        sess, at = _session.Session(), schedules._stamp(datetime.now())
        sess.project, sess.current_model_index = project, index
        unattended.enter(sess, task)
        sess.current_session_title = f"{strip_emoji(task['name'])} · {when_said(at)}"
        was = _session.get_bound()
        _session.bind_thread(sess)
        try:
            why = task.get("why")                                # 文件名是别人起的：围起来当资料
            asked = task["prompt"] + (f"\n\n这次是因为：\n{fence('trigger', why)}" if why else "")
            sess.chat_history = [SystemMessage(content=roles.get_system_prompt()), _ts.tag_user_message(HumanMessage(content=asked))]
            _ts.sync_user_requests(sess)
        finally:
            _session.restore_bound(was)
        _session.register(sess)
        sess.is_generating = True
        self.schedule_run = _Run(task, sess, {"at": at, "status": schedules.RUNNING, "note": "", "session": ""})
        if not self.spawn_worker_thread(sess, self.run_agent, args=(sess,)):
            return "没能开出工作线程"
        try:
            agent.save_session(session=sess)                 # 马上出现在左侧，能点进去看着它跑
        except Exception as e:
            logger.warning(f"定时任务的会话先没存上，跑完再存: {e}")
        if why:                                              # 这个由头用过了；没写成下次多说一遍，不碍事
            with contextlib.suppress(OSError, schedules.Unreadable):
                schedules.update(task["id"], why="")
        if self.schedule_run is not None:
            self.schedule_run.last["session"] = sess.current_session_id or ""
            self._write_down(task["id"], self.schedule_run.last)
        self.ui.refresh_sessions()
        return ""

    def _write_down(self, task_id, last):
        self.schedule_unsaved.pop(task_id, None)
        try:
            schedules.update(task_id, last=dict(last))
        except ValueError as e:                              # 原因里有写不出来的字（半个表情）：不要原因了，状态得留下
            logger.warning(f"定时任务的原因写不出来: {e}")
            if last.get("note"):
                self._write_down(task_id, {**last, "note": ""})
        except (OSError, schedules.Unreadable) as e:         # 正被别的程序开着：先记着，不然永远停在「正在跑」
            logger.warning(f"定时任务的结果没能写进文件，过一会儿再写: {e}")
            self.schedule_unsaved[task_id] = dict(last)
        self.ui.schedules_changed()

    def schedule_finished(self, sess) -> bool:
        """一轮跑完了，是不是定时任务的那一轮；是就记下结果、说一声、接着跑下一个。"""
        run = self.schedule_run
        if run is None or run.sess is not sess:
            return False
        self.schedule_run = None
        result, denied = run.marks["result"], len(run.marks["denied"])
        status = _STATUS.get(getattr(result, "status", ""), schedules.FAILED)
        notes = [f"跑满 {LIMIT_S // 60} 分钟停下了"] if run.overtime else []
        if status == schedules.FAILED or status == schedules.STOPPED and not run.overtime:
            notes.append(one_line(getattr(result, "reason", "") or ("" if result else "出错了，看日志")))
        if denied:
            notes.append(f"有 {denied} 步没获准，没做")
        notes = [n for n in notes if n]
        run.last.update(status=status, note="；".join(notes), session=sess.current_session_id or "")
        self._write_down(run.id, run.last)
        self.ui.notify_schedule(sess, status == schedules.DONE, "；".join([f"「{run.name}」{schedules.SAID[status]}", *notes]))
        if sess is _session.get_active():
            self.ui.sync_mode()                              # 放开的权限跟着这一次收回去了
        self.next_schedule()
        return True

    def _ask_about_missed(self):
        """错过了的问要不要补跑。用户不在灵犀前面的先弹个通知；窗口收着、别的弹窗开着就等一等再问。"""
        if self._asking_missed:
            return
        try:
            rows = schedules.unasked()
        except schedules.Unreadable:
            return
        if not rows:
            return
        self.ui.notify_missed([t["name"] for t in rows])
        if not self.ui.can_ask():
            return
        self._asking_missed = True
        try:
            yes = self.ui.ask_missed([f"「{t['name']}」，{when_said(t['ask'])}" for t in rows])
        finally:
            self._asking_missed = False
        if yes is None:                                      # 页面没了，没人看见过：下次再问
            return
        schedules.asked({t["id"] for t in rows})
        if yes:
            for t in rows:
                self.line_up_schedule(t["id"])
            self.next_schedule()
