"""手机（Telegram）确认：登记等手机决出的确认、推送、收回按钮的结果。和电脑上的卡先点先到。

按钮的点击由 telegram_poll 收，转到这里的 _resolve_remote_confirm；弹卡和收卡在 cards.py。
"""
import secrets
import threading

from .. import telegram_push
from ..paths import logger

# key = confirm_id, value = {"result": dict, "done": threading.Event, "msg_id": int|None, "label": str,
# "on_decided": 手机决出后叫一声界面，或 None}
# label 是决出后要写到手机那条消息上的结果文案：推送还没回来（不知道消息 id）时先记着
_pending_remote_confirms: dict = {}
_pending_lock = threading.Lock()
_confirm_counter = [0]
# 确认编号的进程前缀。只用从 1 数起的计数，重启后编号会重复：手机上旧消息的「允许」
# 会批准这次运行里编号相同的另一条命令
_CONFIRM_PREFIX = secrets.token_hex(6)


def _new_confirm_id() -> str:
    with _pending_lock:   # 多会话并发确认时 counter 自增不原子会撞 id，覆盖彼此的 pending 条目
        _confirm_counter[0] += 1
        return f"{_CONFIRM_PREFIX}{_confirm_counter[0]}"


def _register_remote_confirm(result: dict, done, on_decided=None) -> str:
    """登记一条等手机决出的确认，返回编号。on_decided()：手机决出了，让界面收掉那张卡（在轮询线程里叫）。"""
    cid = _new_confirm_id()
    with _pending_lock:
        _pending_remote_confirms[cid] = {"result": result, "done": done, "msg_id": None, "label": "",
                                         "on_decided": on_decided}
    return cid


def _push_remote_confirm(cid: str, text: str, is_destructive: bool = False) -> None:
    """把确认推到手机，在旁路线程里做：Telegram 连不上时推送要等满 10 秒超时，
    放在弹卡之前的话，每张电脑上的确认卡都得晚 10 秒才出来。"""
    with _pending_lock:
        entry = _pending_remote_confirms.get(cid)
    if entry is None:
        return

    def _run():
        if entry["done"].is_set():
            return                              # 电脑上已经点了，不用再推
        msg_id = telegram_push.push_confirm(text, cid, is_destructive=is_destructive)
        with _pending_lock:
            entry["msg_id"] = msg_id
            label = entry["label"]
        if msg_id and label:                    # 推送途中已经决出：把按钮换成结果
            telegram_push.edit_message_text(msg_id, label)

    threading.Thread(target=_run, daemon=True, name="telegram-confirm").start()


def _finish_remote_confirm(cid: str, result: dict) -> None:
    """确认已决出：摘掉登记。电脑上点的，给手机那条消息补上结果；手机自己点的
    由 _resolve_remote_confirm 改过了，不再覆盖（避免错标"PC 端操作"）。"""
    with _pending_lock:
        entry = _pending_remote_confirms.pop(cid, None)
        if entry is None or result.get("by_remote"):
            return
        label = ("已允许" if result.get("allow") else "已拒绝") + "（PC 端操作）"
        entry["label"] = label
        msg_id = entry["msg_id"]
    if msg_id:
        # 同样放旁路：手机消息改得慢不该拖住已经批准的命令
        threading.Thread(target=telegram_push.edit_message_text, args=(msg_id, label),
                         daemon=True, name="telegram-confirm").start()


def _resolve_remote_confirm(cid: str, allow: bool, remember: bool = False, msg_id=None) -> bool:
    """从手机端 callback_data 解析操作确认。

    allow: 是否允许操作
    remember: 允许时是否"记住同类"（对命令：加入白名单；对编辑：加入路径白名单）
    msg_id: 被点的按钮在哪条消息上；和这条确认推出去的消息对不上就不认（推送还没回来时没有可比的）
    返回 True 表示找到并处理，False 表示已过期/找不到。
    answerCallbackQuery 由调用方负责，这里不调。
    """
    with _pending_lock:
        entry = _pending_remote_confirms.get(cid)
        if entry is None or (msg_id and entry["msg_id"] and msg_id != entry["msg_id"]):
            return False
        del _pending_remote_confirms[cid]
    # 只有 done 还没被设置时才写入结果（PC 端可能已经先处理了——先点先到）
    won = not entry["done"].is_set()
    if won:
        entry["result"]["allow"] = allow
        entry["result"]["by_remote"] = True  # 标记本次由手机决出，worker 清理时不再覆盖文案
        if remember:
            entry["result"]["remember"] = True
        # 手机端明确拒绝 = 停掉本次生成（和电脑上不写意见的拒绝一样），
        # 否则远程 agent 被拒后会继续往下试别的、反复弹手机确认。
        # 关键：停的是【发起确认的那个会话】（result 里携带的 _session），不是当前 active——
        # 否则在前台聊别的会话时，手机拒绝会误杀前台那个无辜会话。
        if not allow:
            _req_sess = entry["result"].get("_session")
            if _req_sess is not None:
                _req_sess.stop_flag = True
        # 让主线程收掉这张卡（前台显示着的，或停靠在后台会话上的；靠 by_remote 认，只收这一张）。
        # 必须在 done.set() 之前叫：收卡先入界面线程的队列，worker 唤醒后即便
        # 立刻弹下一张卡，先进先出也保证收卡先处理、不会误清掉新卡。
        if entry["on_decided"] is not None:
            try:
                entry["on_decided"]()
            except Exception as e:
                logger.warning(f"手机决出后没能通知界面收卡: {e}")
    entry["done"].set()
    if allow and remember:
        label = "已记住同类并允许"
    elif allow:
        label = "已允许"
    else:
        label = "已拒绝"
    with _pending_lock:
        entry["label"] = label
        pushed_id = entry["msg_id"]
    if pushed_id:
        telegram_push.edit_message_text(pushed_id, label)
    return True
