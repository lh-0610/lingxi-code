"""定时任务到点开跑、跑完记下来、错过了问一声。什么时候算到点在 schedules.py，没人看着时准做什么在 unattended.py。

- 每隔一会儿看一眼（`look_at_schedules`）。一次只跑一个，别的排着：同时开好几个，机器和账单都受不了。
- 跑在一个自己的后台会话里，和用户正看着的会话互不影响；结果就是那个会话，在左侧它的项目下面。
- 没跑成也要说出来：静悄悄地没跑，用户会以为跑过了。
"""
import os
import time
from datetime import datetime

from langchain_core.messages import HumanMessage, SystemMessage

from .. import agent, models, roles, schedules, unattended
from .. import session as _session
from .. import task_state as _ts
from ..paths import logger
from .message_text import strip_emoji
from .notices import one_line

FIRST_MS, EVERY_MS = 6000, 20_000        # 刚打开的几秒界面还没画好，问了也没人看得见
LIMIT_S = 3600                           # 一次最多跑多久：没人看着，卡住了不能占着一整天
_STATUS = {"completed": schedules.DONE, "cancelled": schedules.STOPPED, "unverified": schedules.UNCHECKED}


class _Run:
    def __init__(self, task, sess, last):
        self.id, self.name, self.sess, self.last = task["id"], task["name"], sess, last
        self.denied = sess.unattended["denied"]      # 跑完标记就摘了，这份还要数
        self.began, self.overtime = time.monotonic(), False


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
        i = models.last_model_index()
        if i is None:
            i = models.fallback_model_index()
    if models.MODEL_LIST[i][1] == "claude-code":
        return -1, "Claude Code 有自己的一套权限，管不住它，不能用来跑定时任务。换一个模型"
    return i, "；".join(models.get_model_config_issues(i))


class ScheduleControl:
    def start_schedules(self):
        """界面起来以后叫一次。"""
        schedules.after_restart()
        self.ui.later(FIRST_MS, self.look_at_schedules)

    def look_at_schedules(self):
        self.ui.later(EVERY_MS, self.look_at_schedules)      # 先排好下一次：后面出了错、问话没人答，都不能从此不看了
        run, missed = schedules.due()
        for task in run + [t for t in missed if t["late"]]:
            self.line_up_schedule(task["id"])
        self.schedule_missed += [t for t in missed if not t["late"]]
        now = self.schedule_run
        if now is not None and time.monotonic() - now.began > LIMIT_S and not now.overtime:
            logger.warning(f"定时任务「{now.name}」跑了 {LIMIT_S // 60} 分钟还没完，停下它")
            now.overtime = now.sess.stop_flag = True
        self.next_schedule()
        if missed:
            self.ui.schedules_changed()
        self._ask_about_missed()

    def line_up_schedule(self, task_id) -> bool:
        """排进去等着跑。已经排着、正在跑的不再加一遍。"""
        if task_id in self.schedule_queue or (self.schedule_run is not None and self.schedule_run.id == task_id):
            return False
        self.schedule_queue.append(task_id)
        return True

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
            task = schedules.get(self.schedule_queue.pop(0))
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
            sess.chat_history = [SystemMessage(content=roles.get_system_prompt()), _ts.tag_user_message(HumanMessage(content=task["prompt"]))]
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
        if self.schedule_run is not None:
            self.schedule_run.last["session"] = sess.current_session_id or ""
            self._write_down(task["id"], self.schedule_run.last)
        self.ui.refresh_sessions()
        return ""

    def _write_down(self, task_id, last):
        try:
            schedules.update(task_id, last=dict(last))
        except (OSError, schedules.Unreadable) as e:
            logger.warning(f"定时任务的结果没能写进文件: {e}")
        self.ui.schedules_changed()

    def schedule_finished(self, sess) -> bool:
        """一轮跑完了，是不是定时任务的那一轮；是就记下结果、说一声、接着跑下一个。"""
        run = self.schedule_run
        if run is None or run.sess is not sess:
            return False
        self.schedule_run = None
        snap = sess.last_result or {}
        status = _STATUS.get(snap.get("outcome"), schedules.FAILED)
        notes = [f"跑满 {LIMIT_S // 60} 分钟停下了"] if run.overtime else []
        if status == schedules.FAILED and snap.get("reason"):
            notes.append(one_line(snap["reason"]))
        if run.denied:
            notes.append(f"有 {len(run.denied)} 步没获准，没做")
        run.last.update(status=status, note="；".join(notes), session=sess.current_session_id or "")
        self._write_down(run.id, run.last)
        self.ui.notify_schedule(sess, status == schedules.DONE, "；".join([f"「{run.name}」{schedules.SAID[status]}", *notes]))
        if sess is _session.get_active():
            self.ui.sync_mode()                              # 放开的权限跟着这一次收回去了
        self.next_schedule()
        return True

    def _ask_about_missed(self):
        """错过了的问要不要补跑。窗口收着、别的弹窗开着就等一等，先弹个通知。"""
        if not self.schedule_missed or self._asking_missed:
            return
        if not self.ui.can_ask():
            self.ui.notify_missed([t["name"] for t in self.schedule_missed])
            return
        rows, self.schedule_missed, self._asking_missed = self.schedule_missed, [], True
        try:
            yes = self.ui.ask_missed([f"「{t['name']}」，{when_said(t['last']['at'])}" for t in rows])
        finally:
            self._asking_missed = False
        if yes:
            for t in rows:
                self.line_up_schedule(t["id"])
            self.next_schedule()
