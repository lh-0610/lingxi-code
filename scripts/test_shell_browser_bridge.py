"""旧的浏览器用例（test_browser_bridge.py）原样在 Electron 上再跑一遍：只换桥和页面，断言一条不改。

跑不了的写在 ELSEWHERE 里：为什么、在哪另测。没有 electron.exe 就跳过。
"""
import sys

import pytest

import shell_browser_host
import test_browser_bridge as old
from src import state
from test_browser_bridge import *  # noqa: F401,F403 - 用例和夹具都要
from test_browser_bridge import _call

pytestmark = pytest.mark.skipif(sys.platform != "win32" or not shell_browser_host.EXE, reason="没有 electron.exe")

NEW = "test_shell_browser.py"
ELSEWHERE = {
    # 有意不一样的
    "test_close_clears_cookies": f"外壳里登录数据要留着，关浏览器不清：{NEW} test_logins_survive_closing_and_restarting",
    "test_h264_video_fails_without_the_transcoder": f"Electron 自己就能放，不转码：{NEW} test_h264_plays_without_the_transcoder",
    # 测的是 QtWebEngine 清缓存和导航撞在一起会卡死，这边没有这道闸门；改过的代码重开跑新的，test_edited_script_* 这里照跑
    "test_navigation_waits_for_an_in_flight_cache_clear": "QtWebEngine 的毛病",
    "test_model_open_during_a_cache_clear": "QtWebEngine 的毛病",
    "test_clears_never_overlap": "QtWebEngine 的毛病",
    "test_close_defers_the_cache_clear_to_the_next_navigation": "QtWebEngine 的毛病",
    # 测的是 Qt 控件怎么挪、焦点怎么还；这边挪的是 Electron 的窗口，也从不碰焦点
    "test_borrowing_the_view_offscreen_puts_it_back_where_it_was": f"分隔栏、堆叠页这些 Qt 布局：{NEW} test_hidden_pages_wake_up_only_while_working",
    "test_borrowed_view_goes_back_as_soon_as_the_panel_is_shown": f"同上：{NEW} test_the_panel_opens_while_the_page_is_awake",
    "test_show_waits_until_the_borrowed_page_is_drawn": f"同上：{NEW} test_pages_that_draw_every_frame_keep_going_while_hidden",
    "test_focus_goes_back_only_when_the_user_was_typing": f"点网页从不拿走输入框的键盘：{NEW} test_the_users_keyboard_stays_where_it_is",
    "test_full_page_segments_are_in_page_pixels_on_high_dpi": f"直接喂 QPixmap：{NEW} test_high_dpi_shots_are_in_page_pixels",
    # 测的是 Qt 版面板（地址栏、错误页），外壳的下一步才有
    "test_panel_reload_and_address_bar_run_the_new_code": f"BrowserView；引擎这半在 {NEW} test_the_panel_opens_local_pages_with_new_code",
    "test_self_signed_local_certificate": f"BrowserView 的证书页；引擎这半在 {NEW} test_certificates",
    "test_public_certificate_error_offers_no_way_through": "只有 Qt 控件，和引擎无关",
    "test_offscreen_close_exit_code_zero": f"QtWebEngine 退出时的段错误；这边退干净在 {NEW} test_it_goes_away_with_the_backend",
}
for _name in ELSEWHERE:
    globals().pop(_name)


def test_the_list_of_what_does_not_run_here_is_up_to_date():
    import test_shell_browser as new
    assert all(hasattr(old, name) for name in ELSEWHERE)
    for why in ELSEWHERE.values():
        assert NEW not in why or hasattr(new, why.rsplit(" ", 1)[1]), why


@pytest.fixture(scope="module")
def host(qapp, tmp_path_factory):  # noqa: F811
    h = shell_browser_host.Host(tmp_path_factory.mktemp("host"))
    yield h
    h.end()


@pytest.fixture()
def browser(qapp, servers, host, monkeypatch):  # noqa: F811
    shell_browser_host.pretend_qt(monkeypatch, host)
    for name in ("_call", "_tool"):              # 发给界面线程的信号排着队，做完再转一圈才都到
        was = getattr(old, name)
        monkeypatch.setattr(old, name, lambda *a, _was=was, **kw: (_was(*a, **kw), qapp.processEvents())[0])
    state.stop_flag = False
    yield qapp
    state.stop_flag = False
    _call(qapp, "close", timeout=10)
    host.engine.place(None)
