"""工具结果带图（tool_images）：截图 / 读图直接给能看图的主模型之后，图在历史里流经的各处。

图片块里是 base64：回收、截断、压缩摘要、界面重画、换成看不了图的模型时，绝不能把它当文字
发出去或画出来；带图的结果也要能被回收（文字短，图本身占几百上千 token）。
"""
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from src import models, state, streaming, tool_images
from src.tool_images import WithImages, content_without_images, has_images, tool_content

B64 = "iVBORw0KGgo" + "A" * 4000          # 假装是一张图的 base64：很长，一眼能认出来漏没漏


def _img_msg(tid, text="[浏览器截图 · 980×600]\n截图是页面可见区域，直接看图"):
    return ToolMessage(content=tool_content(text, [("image/png", B64)]), tool_call_id=tid)


def test_with_images_keeps_its_picture_and_content_never_leaks_base64():
    r = WithImages("文字", [("image/png", B64)])
    assert r == "文字" and r.images == [("image/png", B64)]
    assert tool_content("只有字", []) == "只有字"
    c = tool_content("文字", r.images)
    assert has_images(c) and not has_images("文字")
    assert c[1] == {"type": "image_url", "image_url": {"url": "data:image/png;base64," + B64}}
    plain = content_without_images(c)
    assert "文字" in plain and B64 not in plain and tool_images.IMAGE_PLACEHOLDER in plain


def test_only_openai_style_models_that_can_see_get_pictures(monkeypatch):
    monkeypatch.setattr(models, "current_model_supports_vision", lambda: True)
    monkeypatch.setattr(models, "MODEL_LIST", [("x", "custom", "x", True), ("c", "anthropic", "c", True)])
    monkeypatch.setattr(state, "current_model_index", 0)
    assert tool_images.model_sees_images() is True
    monkeypatch.setattr(state, "current_model_index", 1)
    assert tool_images.model_sees_images() is False, "Anthropic 协议没实测前不在 tool_result 里带图"
    monkeypatch.setattr(models, "current_model_supports_vision", lambda: False)
    monkeypatch.setattr(state, "current_model_index", 0)
    assert tool_images.model_sees_images() is False


def test_a_picture_result_can_be_evicted_and_its_stub_has_no_base64():
    """带图的结果文字很短，以前按字数不算「能折的」；图本身占地方，也要能折，折完只剩文字。"""
    msgs = [SystemMessage(content="sys")]
    ids = []
    for i in range(6):
        tid = f"shot_{i}"
        ids.append(tid)
        msgs += [HumanMessage(content=f"问 {i}"),
                 AIMessage(content="", tool_calls=[{"name": "browser_screenshot", "args": {}, "id": tid}]),
                 _img_msg(tid)]
    out, n = streaming._trim_tool_results(msgs, [], high=50, low=0, keep_recent=2, min_chars=100)
    assert n == 4, n
    folded = [m for m in out if isinstance(m, ToolMessage) and m.tool_call_id in ids[:4]]
    for m in folded:
        assert isinstance(m.content, str) and B64 not in m.content and "已回收" in m.content
    kept = [m for m in out if isinstance(m, ToolMessage) and m.tool_call_id in ids[4:]]
    assert all(has_images(m.content) for m in kept), "最近的照样带图"


def test_hard_cap_and_compaction_text_never_carry_base64():
    long_text = "表格内容 " * 3000
    m = ToolMessage(content=tool_content(long_text, [("image/png", B64)]), tool_call_id="t1")
    out, capped = streaming._cap_oversized_tool_results([m], budget=10, cap=2000, head=500, tail=500)
    assert capped == 1 and B64 not in out[0].content
    assert B64 not in streaming._msg_to_plain_text(m)
    assert B64 not in streaming._tool_text(m)


def test_switching_to_a_model_that_cannot_see_drops_the_pictures(monkeypatch):
    from src.images import _strip_images_for_text_only_model, _strip_images_in_followup_rounds
    hist = [HumanMessage(content="看图"),
            AIMessage(content="", tool_calls=[{"name": "browser_screenshot", "args": {}, "id": "t1"}]),
            _img_msg("t1")]
    monkeypatch.setattr("src.images.current_model_supports_vision", lambda: False)
    out = _strip_images_for_text_only_model(hist)
    assert isinstance(out[2].content, str) and B64 not in out[2].content
    assert "看不了图" in out[2].content and out[2].tool_call_id == "t1"
    assert has_images(hist[2].content), "只改发送副本"

    monkeypatch.setattr("src.images.MODEL_LIST", [("c", "anthropic", "c", True)])
    monkeypatch.setattr(state, "current_model_index", 0)
    out = _strip_images_in_followup_rounds(hist)
    assert isinstance(out[2].content, str) and B64 not in out[2].content


def test_redraw_shows_only_the_text_of_a_picture_result():
    """切回会话重画：工具卡的结果只画文字，不把 base64 画出来。"""
    import inspect
    from src.control.replay import ReplayControl
    src = inspect.getsource(ReplayControl.replay_history)
    assert "content_without_images(m.content" in src
    assert content_without_images(_img_msg("t").content, "") == \
        "[浏览器截图 · 980×600]\n截图是页面可见区域，直接看图"


def test_bookkeeping_hint_is_appended_to_a_picture_result(monkeypatch):
    from src import agent
    state.chat_history = [_img_msg("t1")]
    agent._nudge_bookkeeping_round()
    c = state.chat_history[-1].content
    assert has_images(c) and c[-1] == {"type": "text", "text": agent._BOOKKEEPING_HINT}


def test_browser_tool_wrapper_keeps_the_picture_when_it_adds_a_note(monkeypatch):
    """浏览器工具的外壳会往结果前后拼字（别的会话刚用过浏览器的说明、页面事件）。字符串拼接
    会把 WithImages 变回普通字符串，图就丢了——拼完要挂回去。"""
    from src import tools_browser
    from src.browser import page
    monkeypatch.setattr(page, "_browser", object())
    monkeypatch.setattr(page, "drain_model_events", lambda: [])
    monkeypatch.setitem(tools_browser._last_user, "id", -12345)     # 上一个用浏览器的是别的会话
    wrapped = tools_browser._exclusive(lambda: WithImages("截图", [("image/png", B64)]))
    out = wrapped()
    assert out.startswith(tools_browser._SHARED_NOTE) and out.endswith("截图")
    assert getattr(out, "images", None) == [("image/png", B64)]
