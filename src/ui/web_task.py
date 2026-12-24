"""网页版任务面板在 Python 这边的一半。写什么由 control/task_view.py 算（和 Qt 版同一份），这里发给网页、把点击转回去。

**点击要落在画出来的那一份上**：「撤销任务切换」、每一步、每个文件各有一个编号，只认它自己；换过会话、换过计划以后
才到的，编号已经不在了，整个当没点。撤销还要再核对一遍切换记录：横幅刷新之前模型可能又切了一次任务。
"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget

from .. import session as _session
from ..control import panels, task_view
from ..loop import Signal, Timer
from .task_panel import edit_constraints
from .web_panels import Place

_TIP_MAX = 1000          # 悬停提示最多显示这么多字（QtWebEngine 到 1024 就截了），再多不发


class WebTaskPanel(Place, QWidget):
    """接口取窗口用到的那几个 TaskPanel 方法。自己在布局里只占地方，画由网页画。"""

    MIN_WIDTH, DEFAULT_WIDTH, MAX_WIDTH = panels.TASK_MIN, panels.TASK_DEFAULT, panels.TASK_MAX

    width_changed = Signal(int)
    step_clicked = Signal(int, str)
    file_clicked = Signal(str)

    def __init__(self, part):
        super().__init__()
        self._part, self._view = part, part.view
        part.task = self
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.hide()
        self.max_width_fn = self.files_provider = self.on_undo_request = None    # 窗口给
        self._sess = None
        self._owner, self._scene = None, 0   # 画的是哪段对话、第几次换
        self._keys = {}                      # (种类, 第几次换, …) → 编号
        self._steps, self._files, self._undo = {}, {}, ""       # 现在画着的：编号 → 第几步 / 哪个文件
        self._expanded = {"files": False, "evidence": False}
        self._timer = Timer(self, interval=2000)       # 工具跑完、后台命令走秒：不必等下一次计划更新
        self._timer.timeout.connect(self._refresh)

    def _key(self, kind, *of) -> str:
        return self._keys.setdefault((kind, self._scene, *of), f"{kind}{len(self._keys)}")

    # ── 窗口要画的 ──

    def set_collapsed(self, collapsed):
        self.setVisible(not collapsed)

    def set_overlay(self, _overlay):
        self._moved()

    def apply_theme(self):
        """颜色跟着页面的 CSS 变量走。"""

    def set_running(self, running):
        self._part.show("taskRunning", bool(running))

    def render_session(self, sess):
        self._sess = sess
        if sess.background_owner_id != self._owner:      # 按运行期令牌认：同一个会话对象会被「新对话」回收再用
            self._owner, self._scene = sess.background_owner_id, self._scene + 1
        view = task_view.describe(sess)
        self._steps, self._undo = {}, ""
        if view is not None:
            for n, step in enumerate(view["steps"], 1):
                step["key"] = self._key("step", n, step["text"])
                step["status"] = step["status"] if step["status"] in ("done", "in_progress") else "pending"
                self._steps[step["key"]] = (n, step["text"])
            self._undo = view["undo"] = self._undo_key(sess) if view["switched"] else ""
            for r in view["requests"]:
                r["full"] = "" if r["full"] == r["text"] else task_view.one_line(r["full"], _TIP_MAX)
        self._part.show("taskPanel", self._scene, view)
        self._refresh()

    def _undo_key(self, sess) -> str:
        switch = sess.last_task_switch or {}
        return self._key("undo", switch.get("new_task_id"), switch.get("switch_version"))

    def _refresh(self):
        if self._sess is None:
            return
        rows = task_view.evidence(self._sess)
        shown, more = self._cut("evidence", rows, task_view.EVIDENCE_MAX, "项")
        self._part.show("taskEvidence", shown, more)
        try:
            files = list(self.files_provider(self._sess) or [])
        except Exception:
            files = []                       # 查不出来就不列，不连累别的
        shown, more = self._cut("files", files, task_view.FILES_MAX, "个")
        self._files = {self._key("file", path): path for path, *_rest in shown}
        self._part.show("taskFiles", [{"key": self._key("file", path), "path": path, "added": added, "removed": removed, "fresh": bool(fresh)}
                                      for path, added, removed, fresh in shown], len(files), more)
        self.set_running(self._sess.is_generating)

    def _cut(self, what, rows, most, unit) -> tuple:
        extra = len(rows) - most
        if extra <= 0:
            return rows, ""
        return (rows, "收起") if self._expanded[what] else (rows[:most], f"展开全部（还有 {extra} {unit}）")

    def showEvent(self, event):
        super().showEvent(event)
        self._timer.start()
        if self._sess is None:
            self.render_session(_session.get_active())
        self._refresh()                      # 收起期间可能跑完了检查

    def hideEvent(self, event):
        super().hideEvent(event)
        self._timer.stop()

    # ── 网页报上来的 ──

    def _mine(self) -> bool:
        """画着的还是不是眼前这段对话：换过以后才到的点击不算。"""
        return self._sess is not None and self._sess is _session.get_active() and self._sess.background_owner_id == self._owner

    def _got_taskUndo(self, key):
        if key and key == self._undo and self._mine() and key == self._undo_key(self._sess):
            self.on_undo_request()

    def _got_taskStep(self, key):
        if key in self._steps and self._mine():
            self.step_clicked.emit(*self._steps[key])

    def _got_taskFile(self, key):
        if key in self._files and self._mine():
            self.file_clicked.emit(self._files[key])

    def _got_taskLimits(self, scene):
        if scene == self._scene and self._mine():
            edit_constraints(self)

    def _got_taskMore(self, what):
        self._expanded[what] = not self._expanded[what]
        self._refresh()
