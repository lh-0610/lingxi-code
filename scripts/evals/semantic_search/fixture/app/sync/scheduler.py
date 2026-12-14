"""Background synchronisation between the local task database and the server."""
import logging
import threading

from ..models import Task

log = logging.getLogger(__name__)


def resolve_conflict(local: Task, remote: Task) -> Task:
    """本地和服务器都改了同一个任务时决定留哪一份：按修改时间，后改的赢；
    时间相同就以服务器为准，保证多台设备最后看到的是同一份。"""
    if local.updated_at > remote.updated_at:
        return local
    return remote


class SyncScheduler:
    def __init__(self, db, api, interval_s: float = 120):
        self.db = db
        self.api = api
        self.interval_s = interval_s
        self._stop = threading.Event()
        self._thread = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="sync", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.sync_once()
            except Exception:
                log.exception("sync failed; will retry next round")
            self._stop.wait(self.interval_s)

    def sync_once(self) -> int:
        """Pull remote changes, merge them with local edits and push the result."""
        remote = {t.id: t for t in self.api.changed_since(self.db.last_sync())}
        merged = 0
        for task in self.db.dirty_tasks():
            other = remote.pop(task.id, None)
            winner = resolve_conflict(task, other) if other else task
            self.api.push(winner)
            self.db.save(winner, dirty=False)
            merged += 1
        for task in remote.values():
            self.db.save(task, dirty=False)
            merged += 1
        self.db.mark_synced()
        return merged
