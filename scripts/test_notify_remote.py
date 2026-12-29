"""通知 + 遥控逻辑测试：notify 分级/节流 · notify_long · push_long 分段 ·
telegram callback 解析+白名单 · 遥控敏感文件黑名单。

全部 mock 掉网络（telegram_push.push / push_long / answer_callback），只测逻辑。
"""
import pytest

import src.notify as notify_mod
import src.telegram_push as tp
import src.telegram_poll as poll
import src.control.remote_confirm as cb
from src.streaming import _hits_remote_blocklist


# ─────────────────────── notify 分级 / 节流 / 开关 ───────────────────────
@pytest.fixture()
def notify_env(monkeypatch):
    calls = []
    monkeypatch.setattr(tp, "push", lambda level, title, msg: calls.append((level, title, msg)) or True)
    monkeypatch.setattr(notify_mod.config, "NOTIFY_ENABLED", True)
    monkeypatch.setattr(notify_mod.config, "NOTIFY_LEVELS", ["error", "action_needed", "done"])
    monkeypatch.setattr(notify_mod.config, "NOTIFY_THROTTLE_SECONDS", 10)
    notify_mod._last_sent.clear()
    return calls


class TestNotify:
    def test_basic_send(self, notify_env):
        assert notify_mod.notify("done", "T", "M", "evt") is True
        assert len(notify_env) == 1

    def test_disabled_blocks(self, notify_env, monkeypatch):
        monkeypatch.setattr(notify_mod.config, "NOTIFY_ENABLED", False)
        assert notify_mod.notify("done", "T", "M", "evt") is False
        assert notify_env == []

    def test_level_not_in_list_blocked(self, notify_env):
        # "info" 不在 NOTIFY_LEVELS → 不发
        assert notify_mod.notify("info", "T", "M", "evt") is False
        assert notify_env == []

    def test_throttle_same_event(self, notify_env):
        assert notify_mod.notify("done", "T", "M", "evt") is True
        # 10s 内同 event_type 再发 → 被节流
        assert notify_mod.notify("done", "T", "M2", "evt") is False
        assert len(notify_env) == 1

    def test_different_event_not_throttled(self, notify_env):
        notify_mod.notify("done", "T", "M", "evt_a")
        notify_mod.notify("done", "T", "M", "evt_b")
        assert len(notify_env) == 2


# ─────────────────────── notify_long（完整分段 + 同样判断） ───────────────────────
@pytest.fixture()
def notify_long_env(monkeypatch):
    calls = []
    monkeypatch.setattr(tp, "push_long", lambda level, title, msg: calls.append((level, title, msg)) or True)
    monkeypatch.setattr(notify_mod.config, "NOTIFY_ENABLED", True)
    monkeypatch.setattr(notify_mod.config, "NOTIFY_LEVELS", ["error", "action_needed", "done"])
    monkeypatch.setattr(notify_mod.config, "NOTIFY_THROTTLE_SECONDS", 10)
    notify_mod._last_sent.clear()
    return calls


class TestNotifyLong:
    def test_sends_via_push_long(self, notify_long_env):
        assert notify_mod.notify_long("done", "回复", "很长的完整内容", "agent_done") is True
        assert notify_long_env == [("done", "回复", "很长的完整内容")]

    def test_respects_disabled(self, notify_long_env, monkeypatch):
        monkeypatch.setattr(notify_mod.config, "NOTIFY_ENABLED", False)
        assert notify_mod.notify_long("done", "回复", "x", "agent_done") is False
        assert notify_long_env == []

    def test_respects_throttle(self, notify_long_env):
        notify_mod.notify_long("done", "回复", "x", "agent_done")
        assert notify_mod.notify_long("done", "回复", "y", "agent_done") is False
        assert len(notify_long_env) == 1


# ─────────────────────── push_long 分段 ───────────────────────
class TestPushLongChunking:
    def test_short_single_chunk(self, monkeypatch):
        calls = []
        monkeypatch.setattr(tp, "push", lambda l, t, m: calls.append((t, m)) or True)
        tp.push_long("done", "标题", "hello", chunk_size=3500)
        assert len(calls) == 1
        assert calls[0] == ("标题", "hello")

    def test_long_splits_and_rejoins(self, monkeypatch):
        calls = []
        monkeypatch.setattr(tp, "push", lambda l, t, m: calls.append((t, m)) or True)
        msg = "x" * 8000
        tp.push_long("done", "标题", msg, chunk_size=3500)
        assert len(calls) == 3                          # 3500 + 3500 + 1000
        assert "".join(m for _, m in calls) == msg      # 拼回原文不丢
        assert calls[0][0] == "标题"
        assert "续" in calls[1][0] and "续" in calls[2][0]

    def test_empty_message_placeholder(self, monkeypatch):
        calls = []
        monkeypatch.setattr(tp, "push", lambda l, t, m: calls.append((t, m)) or True)
        tp.push_long("done", "标题", "", chunk_size=3500)
        assert len(calls) == 1
        assert calls[0][1] == "(无内容)"


# ─────────────────────── telegram callback 解析 + 白名单 ───────────────────────
@pytest.fixture()
def callback_env(monkeypatch):
    answers = []
    resolves = []
    monkeypatch.setattr(tp, "answer_callback", lambda cid, text="": answers.append((cid, text)) or True)
    monkeypatch.setattr(cb, "_resolve_remote_confirm",
                        lambda cid, allow, remember=False, msg_id=None: resolves.append((cid, allow, remember)) or True)
    monkeypatch.setattr(poll.config, "TELEGRAM_CHAT_ID", "12345")
    return answers, resolves


def _cbq(data, from_id=12345):
    return {"id": "q1", "from": {"id": from_id}, "data": data,
            "message": {"chat": {"id": 12345}}}


class TestCallbackQuery:
    def test_whitelist_rejects_other_user(self, callback_env):
        answers, resolves = callback_env
        poll._handle_callback_query(_cbq("c:5:a", from_id=999))
        assert resolves == []                           # 没人有权解析
        assert answers and "无权限" in answers[0][1]

    def test_allow(self, callback_env):
        answers, resolves = callback_env
        poll._handle_callback_query(_cbq("c:5:a"))
        assert resolves == [("5", True, False)]
        assert answers                                  # answerCallbackQuery 必须回

    def test_deny(self, callback_env):
        _, resolves = callback_env
        poll._handle_callback_query(_cbq("c:5:d"))
        assert resolves == [("5", False, False)]

    def test_remember(self, callback_env):
        _, resolves = callback_env
        poll._handle_callback_query(_cbq("c:5:r"))
        assert resolves == [("5", True, True)]

    def test_legacy_format(self, callback_env):
        # 兼容旧格式 "allow:CID"
        _, resolves = callback_env
        poll._handle_callback_query(_cbq("allow:7"))
        assert resolves == [("7", True, False)]

    def test_a_button_from_this_run_that_is_no_longer_waiting_is_expired(self, callback_env, monkeypatch):
        answers, _resolves = callback_env
        monkeypatch.setattr(cb, "_resolve_remote_confirm", lambda cid, allow, remember=False, msg_id=None: False)
        for act in "adr":
            poll._handle_callback_query(_cbq(f"c:{cb._CONFIRM_PREFIX}7:{act}"))
        assert [text for _id, text in answers] == ["已过期"] * 3

    def test_a_button_from_another_lingxi_says_so(self, callback_env, monkeypatch, caplog):
        """同一个 bot 的消息只有一处收得到。两个灵犀一起开着（装好的那份和源码那份），这个收走了那个发的确认：
        回「已过期」会让人再点一遍，那一个的卡还是挂着。说清楚是别的灵犀发的（重启之前发的也是这句）。"""
        import logging
        answers, _resolves = callback_env
        monkeypatch.setattr(cb, "_resolve_remote_confirm", lambda cid, allow, remember=False, msg_id=None: False)
        with caplog.at_level(logging.INFO):
            poll._handle_callback_query(_cbq("c:0123456789ab7:a"))
        assert "不是现在这个灵犀发的" in answers[0][1] and "另一个灵犀也开着" in answers[0][1] and len(answers[0][1]) <= 200
        assert "同一个 bot 还有另一个灵犀在收" in caplog.text

    def test_unknown_data(self, callback_env):
        answers, resolves = callback_env
        poll._handle_callback_query(_cbq("garbage_no_colon"))
        assert resolves == []
        assert answers and "未知操作" in answers[0][1]


# ─────────────────────── 遥控敏感文件黑名单 ───────────────────────
class TestRemoteBlocklist:
    @pytest.mark.parametrize("path", [
        "config.json",
        "src/config.json",                # basename 命中
        "config.example.json",
        ".env",
        "long_term_memory.json",
        "role_config.json",
        "secret.key",                     # 后缀
        "server.pem",
        "store.pfx",
        "CONFIG.JSON",                    # 大小写不敏感
    ])
    def test_blocked(self, path):
        assert _hits_remote_blocklist(path) is True, f"应拦截: {path}"

    @pytest.mark.parametrize("path", [
        "main.py",
        "README.md",
        "src/agent.py",
        "data.json",                      # 普通 json 不拦
        "",
    ])
    def test_allowed(self, path):
        assert _hits_remote_blocklist(path) is False, f"不应拦截: {path}"


# ─────────────────────── 只开了「命令确认推送到手机」：按钮要点得动 ───────────────────────
class _Updates:
    text = ""

    def __init__(self, result):
        self.result, self.status_code = result, 200

    def json(self):
        return {"ok": True, "result": self.result}


@pytest.fixture
def poller(monkeypatch):
    """telegram_poll，配好了 token 和 chat_id；轮询线程换成只记一笔的，不联网。poller.began 是起过几回。"""
    from src import config, telegram_poll
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "1:abc")
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(telegram_poll, "_thread", None)
    monkeypatch.setattr(telegram_poll, "_running", False)
    telegram_poll.began = []
    monkeypatch.setattr(telegram_poll, "_poll_loop", lambda gen, base: telegram_poll.began.append(base))
    yield telegram_poll
    if telegram_poll._thread is not None:
        telegram_poll._thread.join(5)
    del telegram_poll.began


@pytest.mark.parametrize("remote, confirm, starts", [(True, True, True), (True, False, True), (False, True, True), (False, False, False)],
                         ids=["都开", "只开遥控", "只开确认推送", "都关"])
def test_the_poller_runs_whenever_something_is_to_be_received(poller, monkeypatch, remote, confirm, starts):
    """「命令确认推送到手机」默认开着，配了 token 确认就会推到手机上。轮询以前只跟着「启用遥控」起：
    没开遥控的话按钮推得出去、点了没反应，电脑前没人时那张卡就一直等着。"""
    from src import config
    monkeypatch.setattr(config, "REMOTE_CONTROL", remote)
    monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", confirm)
    poll.start()
    if poll._thread is not None:
        poll._thread.join(5)
    assert poll.began == (["https://api.telegram.org/bot1:abc"] if starts else [])


@pytest.mark.parametrize("missing", ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"])
def test_the_poller_needs_the_token_and_someone_to_listen_to(poller, monkeypatch, missing):
    from src import config
    monkeypatch.setattr(config, "REMOTE_CONTROL", True)
    monkeypatch.setattr(config, missing, "")
    poll.start()
    assert poll._thread is None and poll.began == []


@pytest.mark.parametrize("remote, takes_messages", [(False, False), (True, True)], ids=["遥控关着", "遥控开着"])
def test_with_remote_control_off_only_buttons_are_taken(monkeypatch, remote, takes_messages):
    """只为收按钮在轮询的时候，发来的消息不能当指令执行：用户没开遥控。按钮照收。"""
    from src import config, telegram_poll
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(config, "REMOTE_CONTROL", remote)
    updates = [{"update_id": 5, "message": {"from": {"id": 42}, "text": "删掉 build"}},
               {"update_id": 6, "callback_query": {"id": "cb", "from": {"id": 42}, "data": "c:abc:a", "message": {"message_id": 9}}}]

    def fake_get(url, params=None, timeout=None):
        if params["offset"] == -1:
            return _Updates([])
        telegram_poll._running = False
        return _Updates(updates)
    said, pressed = [], []
    monkeypatch.setattr(telegram_poll.httpx, "get", fake_get)
    monkeypatch.setattr(telegram_poll, "_dispatch", said.append)
    monkeypatch.setattr(telegram_poll, "_handle_callback_query", lambda cb: pressed.append(cb["data"]))
    monkeypatch.setattr(telegram_poll, "_running", True)
    monkeypatch.setattr(telegram_poll, "_offset", 0)
    telegram_poll._poll_loop(telegram_poll._gen, "https://stub.invalid/botX")
    assert pressed == ["c:abc:a"] and said == (["删掉 build"] if takes_messages else [])
    assert telegram_poll._offset == 7, "不当指令的那条也算收过了，不会留到开了遥控以后再执行"


def test_failing_again_and_again_slows_down_and_says_less(monkeypatch, caplog):
    """同一个 bot 在别处也在收时每次都是 409：以前 5 秒一试、一试记一行。头几次照旧，之后一分钟一试、每 20 次记一行；
    通了以后从头算。"""
    import logging

    from src import config, telegram_poll
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "42")
    answers = [409] * 45 + [200] + ["断了"] * 2

    class Busy:
        text = "Conflict: terminated by other getUpdates request"

        def __init__(self, code):
            self.status_code = code

        def json(self):
            return {"ok": True, "result": []}

    def fake_get(url, params=None, timeout=None):
        if params["offset"] == -1:
            return _Updates([])
        if not answers:
            telegram_poll._running = False
            return _Updates([])
        now = answers.pop(0)
        if now == "断了":
            raise OSError("网断了")
        return Busy(now)
    waits = []
    monkeypatch.setattr(telegram_poll.httpx, "get", fake_get)
    monkeypatch.setattr(telegram_poll.time, "sleep", waits.append)
    monkeypatch.setattr(telegram_poll, "_running", True)
    with caplog.at_level(logging.WARNING):
        telegram_poll._poll_loop(telegram_poll._gen, "https://stub.invalid/botX")
    assert waits == [5] * 4 + [60] * 41 + [5] * 2, "头几次 5 秒一试，之后一分钟一试；通了一次以后从头算"
    said = [r.getMessage() for r in caplog.records]
    assert len(said) == 5 + 2 + 2 and said[0] == "getUpdates [409]: Conflict: terminated by other getUpdates request", "45 次失败只记 7 行"
    assert said[4].endswith("（已经连着 5 次，之后隔得久一些再试）") and said[5].endswith("（已经连着 20 次，之后隔得久一些再试）") and said[7] == "Telegram 轮询异常: 网断了"


def test_the_first_step_slows_down_the_same_way(monkeypatch, caplog):
    """开头「跳过积压」那一步没成功不往下走，一直重试：同样是头几次 5 秒，之后一分钟，日志少记。"""
    import logging

    from src import telegram_poll
    left = [7]

    class Busy:
        status_code, text = 409, "Conflict"

    def fake_get(url, params=None, timeout=None):
        left[0] -= 1
        if left[0] < 0:
            telegram_poll._running = False
        return Busy()
    waits = []
    monkeypatch.setattr(telegram_poll.httpx, "get", fake_get)
    monkeypatch.setattr(telegram_poll.time, "sleep", waits.append)
    monkeypatch.setattr(telegram_poll, "_running", True)
    with caplog.at_level(logging.WARNING):
        assert telegram_poll._skip_backlog(telegram_poll._gen, "https://stub.invalid/botX") is False
    assert waits == [5] * 4 + [60] * 4 and len(caplog.records) == 5


# ─────────────────────── 启动时开始收 ───────────────────────
def test_the_poller_starts_when_the_window_opens(monkeypatch):
    """删掉 Qt 界面以前是 main.py 起的轮询，迁到 Electron 时那一句丢了：只有改了设置才开始收，重启以后手机上发什么都没反应。"""
    import inspect

    from src import config_apply, telegram_poll
    from src.ui import window_parts
    started = []
    monkeypatch.setattr(telegram_poll, "start", lambda: started.append(1))
    config_apply.start_remote_listeners()
    assert started == [1]
    assert "config_apply.start_remote_listeners()" in inspect.getsource(window_parts), "窗口起来的时候叫它"


def test_a_poller_that_cannot_start_does_not_stop_the_window(monkeypatch):
    from src import config_apply, telegram_poll

    def boom():
        raise RuntimeError("起不来")

    monkeypatch.setattr(telegram_poll, "start", boom)
    config_apply.start_remote_listeners()                    # 不抛
