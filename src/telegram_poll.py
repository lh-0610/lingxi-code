"""Telegram 遥控：后台长轮询收消息 → 白名单 chat_id → 交给界面线程。

httpx getUpdates long-polling（timeout=30），只认自己的 chat_id。
同一时刻只允许一个远程任务——正在生成时回"忙"。

收两样东西：发来的消息（遥控的指令）和确认按钮的点击。**开了哪样收哪样**：
- 「启用遥控」开着：消息和按钮都收。
- 只开了「命令确认推送到手机」（默认就开着，配了 token 就会往手机上推确认）：只收按钮，发来的消息不当指令。
  以前轮询只跟着「启用遥控」起，这种配法下按钮推得出去、点了没反应。
"""
import threading
import time

import httpx

from . import config
from . import state
from .paths import logger

_BASE_URL: str = ""
_thread: threading.Thread | None = None
_running = False          # shutdown 门控
_offset = 0               # getUpdates offset
# 第几代轮询线程。热更新改了 token / 开关会停掉旧线程、起新线程，而旧线程多半正卡在 30s 长轮询里
# 退不掉；它醒来一看代数不是自己的就退，不会和新线程一起收消息（同一条消息执行两遍）。
_gen = 0
_RETRY_S = 5              # 请求失败后隔几秒再试
_SLOW_AFTER = 5           # 连着失败这么多次以后，隔得久一些再试（_RETRY_S 的 12 倍），日志也少记


def _failed(fails: int, text: str) -> float:
    """又失败了一次（连着第 fails 次）：记一句，返回隔多久再试。
    同一个 bot 在别处也在收（另一个灵犀开着、设了 webhook）时每次都是 409，网断了每次都连不上：
    一直 5 秒一试、一试一行，一天一万多行。头几次照旧，之后一分钟一试，每 20 次记一行。"""
    if fails <= _SLOW_AFTER or fails % 20 == 0:
        logger.warning(text + (f"（已经连着 {fails} 次，之后隔得久一些再试）" if fails >= _SLOW_AFTER else ""))
    return _RETRY_S if fails < _SLOW_AFTER else _RETRY_S * 12


# ─── 内部分发 ────────────────────────────────────────────────────────────────────

def _handle_callback_query(cb: dict):
    """处理 inline 按钮回调（允许/拒绝/记住同类）。

    callback_data 格式: ``c:{confirm_id}:a|d|r``
    - a = allow (允许本次)
    - d = deny   (拒绝)
    - r = allow + remember (允许并记住同类命令/文件)
    """
    from . import telegram_push
    from .control.remote_confirm import _resolve_remote_confirm

    # 白名单校验【点按钮的人】 from.id，而非消息所在 chat.id——后者在群组场景下
    # 任何成员都能过，前者保证只有你本人能批准（私聊里两者等价）
    from_id = str(cb.get("from", {}).get("id", ""))
    if from_id != str(config.TELEGRAM_CHAT_ID):
        telegram_push.answer_callback(cb["id"], "无权限操作")
        return

    data = cb.get("data", "")
    msg_id = (cb.get("message") or {}).get("message_id")     # 按钮在哪条消息上：一起核对
    # 格式: "c:{confirm_id}:{action}"
    parts = data.split(":")
    if len(parts) == 3 and parts[0] == "c":
        cid = parts[1]
        act = parts[2]
    elif ":" in data:
        # 兼容旧格式 "allow:CID" / "deny:CID"
        act_legacy, cid = data.split(":", 1)
        act = {"allow": "a", "deny": "d"}.get(act_legacy, "")
    else:
        telegram_push.answer_callback(cb["id"], "未知操作")
        return

    if act == "a":
        ok = _resolve_remote_confirm(cid, allow=True, remember=False, msg_id=msg_id)
        telegram_push.answer_callback(cb["id"], "✅ 已允许" if ok else _not_waiting(cid))
    elif act == "d":
        ok = _resolve_remote_confirm(cid, allow=False, remember=False, msg_id=msg_id)
        telegram_push.answer_callback(cb["id"], "❌ 已拒绝" if ok else _not_waiting(cid))
    elif act == "r":
        ok = _resolve_remote_confirm(cid, allow=True, remember=True, msg_id=msg_id)
        telegram_push.answer_callback(cb["id"], "✅ 已记住同类并允许" if ok else _not_waiting(cid))
    else:
        telegram_push.answer_callback(cb["id"], "未知操作")


def _not_waiting(cid: str) -> str:
    """点的那条确认已经不在等着了，回给手机的话。

    编号开头是这次运行的记号：是这次发的，过期了（电脑上先点了、已经停了）。不是：重启之前发的；或者同一个 bot 还有
    另一个灵犀在收——一个 bot 的消息只有一处收得到，这一下被这里收走了，发它的那个灵犀等不到，卡还挂着。说清楚，
    别让人对着「已过期」再点一遍。"""
    from .control import remote_confirm
    if str(cid).startswith(remote_confirm._CONFIRM_PREFIX):
        return "已过期"
    logger.info("收到的确认按钮不是这次运行发的：重启之前的，或者同一个 bot 还有另一个灵犀在收（按钮会被收错）")
    return "这条确认不是现在这个灵犀发的：它重启过，或者另一个灵犀也开着（那就到那台电脑上点）"


def _dispatch(text: str):
    """收到白名单消息后的分发逻辑（在轮询线程内调用）。"""
    ui = getattr(state, "ui_ref", None)
    if ui is None:
        return

    # 通过 Signal 交给界面线程。不再以"正在生成"为由拒绝：
    # B09b 起运行中的遥控消息与桌面一样进队列（UI 层回执"已排队，当前轮结束
    # 后处理"），保存失败 / 容量拒绝也有明确回执，不再静默丢弃。
    ui.submit_from_remote(text)


# ─── 长轮询主循环 ──────────────────────────────────────────────────────────────

def _skip_backlog(my_gen: int, base_url: str) -> bool:
    """跳过离线期间堆积的旧消息 / 旧按钮：它们不该一上线就当新指令执行。

    offset=-1 只取最新一条，把 _offset 推到它之后就丢掉了全部积压。**没成功就一直重试，不进主循环**：
    开机自启时网络往往还没通，这一步失败又照常往下走的话，网络一通 offset=0 会把积压整批收下来执行。
    返回 False = 等的时候被停掉 / 换了新一代线程。"""
    global _offset
    fails = 0
    while _running and _gen == my_gen:
        fails += 1
        try:
            r = httpx.get(f"{base_url}/getUpdates", params={"offset": -1, "timeout": 0}, timeout=10)
            data = r.json() if r.status_code == 200 else {}
            if data.get("ok"):
                if _gen != my_gen:
                    return False
                if data.get("result"):
                    _offset = data["result"][-1]["update_id"] + 1
                    logger.info(f"Telegram 跳过启动前积压，offset 从 {_offset} 开始")
                return True
            wait = _failed(fails, f"Telegram 跳过积压失败 [{r.status_code}]，稍后重试: {r.text[:200]}")
        except Exception as e:
            wait = _failed(fails, f"Telegram 跳过积压失败，稍后重试: {e}")
        time.sleep(wait)
    return False


def _poll_loop(my_gen: int = 0, base_url: str = ""):
    global _offset, _running
    base_url = base_url or _BASE_URL
    logger.info("Telegram 轮询线程已启动" + ("" if config.REMOTE_CONTROL else "（遥控关着，只收确认按钮）"))
    if not _skip_backlog(my_gen, base_url):
        return
    fails = 0                 # 连着失败了几次
    while _running and _gen == my_gen:
        try:
            r = httpx.get(
                f"{base_url}/getUpdates",
                params={"offset": _offset, "timeout": 30},
                timeout=35,
            )
            if r.status_code != 200:
                fails += 1
                time.sleep(_failed(fails, f"getUpdates [{r.status_code}]: {r.text[:200]}"))
                continue
            fails = 0

            if _gen != my_gen:
                break   # 等这一轮的时候配置改了、换了新线程：这批更新留给新线程收
            data = r.json()
            if not data.get("ok"):
                logger.warning(f"getUpdates 非 ok: {data}")
                continue

            for upd in data.get("result", []):
                _offset = upd["update_id"] + 1

                # ── inline 按钮回调 ──
                cb = upd.get("callback_query")
                if cb:
                    _handle_callback_query(cb)
                    continue

                msg = upd.get("message")
                if not msg or not config.REMOTE_CONTROL:  # 遥控关着（只为收按钮在轮询）：发来的消息不当指令
                    continue
                # 白名单校验【发消息的人】 from.id（群组场景下比 chat.id 更严，私聊等价）
                sender_id = str(msg.get("from", {}).get("id", ""))
                if sender_id != str(config.TELEGRAM_CHAT_ID):
                    logger.debug(f"忽略非白名单消息: from_id={sender_id}")
                    continue
                text = msg.get("text", "")
                if text:
                    logger.info(f"遥控收到: {text[:80]}")
                    _dispatch(text)

        except httpx.TimeoutException:
            pass  # 长轮询超时是正常的
        except Exception as e:
            if _running:
                fails += 1
                time.sleep(_failed(fails, f"Telegram 轮询异常: {e}"))


# ─── 公开 API ──────────────────────────────────────────────────────────────────

def start():
    """启动轮询守护线程。可安全重复调用。"""
    global _thread, _running, _BASE_URL

    if not config.TELEGRAM_BOT_TOKEN or not config.TELEGRAM_CHAT_ID:
        logger.info("没配 telegram_bot_token / telegram_chat_id，Telegram 轮询不启动")       # 没有 chat_id 谁发的都不认，收了也白收
        return
    if not (config.REMOTE_CONTROL or config.REMOTE_TELEGRAM_CONFIRM):
        logger.info("遥控和「命令确认推送到手机」都关着，Telegram 轮询不启动")
        return
    if _thread is not None and _thread.is_alive():
        return  # 已在运行

    _BASE_URL = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}"
    _running = True
    _thread = threading.Thread(target=_poll_loop, args=(_gen, _BASE_URL),
                               daemon=True, name="telegram-poll")
    _thread.start()


def shutdown():
    """停止轮询线程。"""
    global _running, _thread, _gen
    _running = False
    _gen += 1   # 还卡在长轮询里的旧线程醒来就退，不再处理它拿到的那批更新
    if _thread is not None:
        # 轮询线程多半正卡在 30s 长轮询（httpx 同步请求没法中断），久等无益；
        # 给 0.5s 优雅退出，没退就交给 daemon 线程随主进程回收。原 join(3) 白等 3s。
        _thread.join(timeout=0.5)
        _thread = None
    logger.info("Telegram 遥控轮询已停止")
