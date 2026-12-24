"""文档预览的两件后台活（转页面、对比「改动」）：开线程，结果回到界面线程。Qt 版（doc_preview.py）和网页版（web_docs.py）共用。"""
import threading

from PySide6.QtCore import QObject, Signal

from ..control import doc_view


class _Relay(QObject):
    """后台线程 → 主线程。整个进程一个、不销毁：线程手里不攥着预览控件，关了标签也不会在后台线程里拆界面对象。"""
    done = Signal(int, str, object)         # 第几次请求、哪种活（pages / changes）、结果（或异常）


_relay_obj = None
_tickets = iter(range(1, 1 << 62))


def relay() -> _Relay:
    global _relay_obj
    if _relay_obj is None:
        _relay_obj = _Relay()
    return _relay_obj


def start(desk, kind, changes) -> int:
    """后台做一件活（DocDesk 要的）：转页面，或者算「改动」。结果从 relay().done 回来，返回这次的编号。"""
    path, ticket, back = desk.path, next(_tickets), relay()
    work = changes if kind == "changes" else lambda: doc_view.convert(path)

    def run():
        try:
            result = work()
        except Exception as e:
            result = e
        back.done.emit(ticket, kind, result)
    threading.Thread(target=run, name=f"doc-preview-{kind}", daemon=True).start()
    return ticket
