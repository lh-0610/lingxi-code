"""外壳里排 PDF、抽视频的帧：交给 Electron 的浏览器内核做（electron/print.js、frames.js），这里写好文件、等它回话。

工作线程里叫，分片等：停下、超时、外壳没了都马上返回。编号只用一次，晚到的回话没人认。
"""
import os
import secrets
import shutil
import tempfile
import threading
import time

from . import pdf_pages

GRACE_S = 5                  # 外壳自己到点会说「超时」，比它多等一会儿


class ShellPrinter:
    """pdf_web.outside。tell(**话)：说给外壳听。"""

    def __init__(self, tell, folder=None):
        self._tell, self._folder = tell, folder  # folder：临时文件放哪，不给就是系统的临时文件夹
        self._waiting = {}                       # 编号 → (等着的, 结果放这里)
        self._closed = False

    def __call__(self, html, setup, timeout, stopped) -> dict:
        """返回 {"pdf", "pages", "blocked"} 或 {"error", "blocked"}；stopped() 说停了就返回 None。"""
        if threading.current_thread() is threading.main_thread():
            return {"error": "界面线程里不能等", "blocked": []}
        id, done, got = secrets.token_hex(8), threading.Event(), {}
        folder = tempfile.mkdtemp(prefix="lingxi_pdf_", dir=self._folder)
        try:
            page, to = os.path.join(folder, "doc.html"), os.path.join(folder, "doc.pdf")
            with open(page, "w", encoding="utf-8") as f:
                f.write(html)
            self._waiting[id] = done, got
            if self._closed:
                return {"error": "外壳没了", "blocked": []}
            width, height = setup["paper_mm"]
            self._tell(print={"id": id, "html": page, "to": to, "paper": [width / 25.4, height / 25.4], "landscape": setup["landscape"],
                              "margins": [mm / 25.4 for mm in setup["margins_mm"]], "ms": int(timeout * 1000)})
            deadline = time.monotonic() + timeout + GRACE_S
            while not done.wait(0.3):
                if stopped():
                    self._tell(unprint=id)
                    return None
                if time.monotonic() > deadline:
                    self._tell(unprint=id)
                    return {"error": "外壳没有回应", "blocked": []}
            blocked = [str(url)[:120] for url in got.get("blocked") or []]
            if got.get("error"):
                return {"error": str(got["error"]), "blocked": blocked}
            with open(to, "rb") as f:
                data = f.read()
            return {"pdf": data, "pages": pdf_pages.page_count(data), "blocked": blocked} if data else {"error": "打印出来是空的", "blocked": blocked}
        except OSError as e:
            return {"error": f"{type(e).__name__}: {e}", "blocked": []}
        finally:
            self._waiting.pop(id, None)
            shutil.rmtree(folder, ignore_errors=True)

    def frames(self, video, start, end, count, wide, timeout, stopped) -> dict | None:
        """视频抽成一张拼图（video_frames.py）。返回 {"jpeg", "times", "duration", "width", "height"} 或 {"error"}；停了是 None。"""
        if threading.current_thread() is threading.main_thread():
            return {"error": "界面线程里不能等"}
        id, done, got = secrets.token_hex(8), threading.Event(), {}
        folder = tempfile.mkdtemp(prefix="lingxi_frames_", dir=self._folder)
        try:
            to = os.path.join(folder, "sheet.jpg")
            self._waiting[id] = done, got
            if self._closed:
                return {"error": "外壳没了"}
            self._tell(frames={"id": id, "video": video, "to": to, "from": start, "until": end, "count": count, "wide": wide, "ms": int(timeout * 1000)})
            deadline = time.monotonic() + timeout + GRACE_S
            while not done.wait(0.2):
                if stopped() or time.monotonic() > deadline:
                    self._tell(unprint=id)
                    return None if stopped() else {"error": "外壳没有回应"}
            if got.get("error"):
                return {"error": str(got["error"])[:300]}
            with open(to, "rb") as f:
                return {"jpeg": f.read(), "times": [float(t) for t in got["times"]], "duration": float(got["duration"]), "width": int(got["width"]), "height": int(got["height"])}
        except (OSError, KeyError, TypeError, ValueError) as e:
            return {"error": f"{type(e).__name__}: {e}"}
        finally:
            self._waiting.pop(id, None)
            shutil.rmtree(folder, ignore_errors=True)

    def done(self, id, said):
        """外壳回话了（界面线程里叫）。对不上的不管。"""
        waiting = self._waiting.get(id)
        if waiting is not None:
            waiting[1].update(said)
            waiting[0].set()

    def shut(self):
        """外壳没了、要退出了：等着的都放掉。"""
        self._closed = True
        for id in list(self._waiting):
            self.done(id, {"error": "外壳没了"})
