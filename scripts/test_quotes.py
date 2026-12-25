"""引用（设计稿「消息区：引用」）：

① 选中消息流里的文字 → 浮出「引用 · 复制」；点别处 / Esc / 滚动就收（test_message_flow_tidy.py）
② 引用不往输入框塞「> 」，是输入框上方一张卡；最多 5 张，× 去掉
③ 气泡里开头的「> 」行画成引用块，不再显示「>」和空行（以前发过的消息也一样）
发给模型的仍是 Markdown 引用。
"""
import pytest

from src.control import queue_view
from src.control.message_text import MAX_QUOTES, Quote, split_quotes, with_quotes
from test_message_view import mv, sent  # noqa: F401 - 夹具
from test_shell_view import post, ui, window  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


def compose(quotes, text):
    """纯引用写成字、带回复的写成 (引用, 回复)。"""
    return with_quotes([Quote(q) if isinstance(q, str) else Quote(*q) for q in quotes], text)


def split_leading_quotes(text):
    quotes, body = split_quotes(text)
    return [q.text if not q.reply else tuple(q) for q in quotes], body


# ── 文本 ─────────────────────────────────────────────────────

def test_compose_and_split_round_trip():
    t = compose(["61,570,595,788 字节"], "这是多少？")
    assert t == "> 61,570,595,788 字节\n\n这是多少？"
    assert split_leading_quotes(t) == (["61,570,595,788 字节"], "这是多少？")
    two = compose(["第一段\n\n还是第一段", "第二段"], "问题")
    assert two == "> 第一段\n>\n> 还是第一段\n\n> 第二段\n\n问题"
    assert split_leading_quotes(two) == (["第一段\n\n还是第一段", "第二段"], "问题")
    assert compose([], " 只有正文 ") == "只有正文"
    assert compose(["只引用"], "") == "> 只引用"
    assert split_leading_quotes("> 只引用") == (["只引用"], "")


def test_split_only_takes_leading_quotes():
    """只认开头：正文里的「>」是用户自己写的，原样留着；旧格式（右键引用塞进输入框的
    「> …」+ 两个空行）也认得。"""
    assert split_leading_quotes("普通 > 不是引用") == ([], "普通 > 不是引用")
    assert split_leading_quotes("x\n> 中间的") == ([], "x\n> 中间的")
    assert split_leading_quotes("> 61\n\n\n这是多少？\n\n") == (["61"], "这是多少？")
    assert split_leading_quotes(">a\n>b\nrest") == (["a\nb"], "rest")
    assert split_leading_quotes("") == ([], "")


def test_each_quote_with_its_own_reply():
    t = compose([("甲\n\n还是甲", "改成 1"), ("乙", "删掉")], "")
    assert t == "> 甲\n>\n> 还是甲\n\n改成 1\n\n> 乙\n\n删掉"
    assert split_leading_quotes(t) == ([("甲\n\n还是甲", "改成 1"), ("乙", "删掉")], "")
    t = compose([("甲", "改成 1"), ("乙", "删掉")], "改完跑测试\n\n再提交")
    assert t == "> 甲\n\n改成 1\n\n> 乙\n\n删掉\n\n---\n\n改完跑测试\n\n再提交", "正文不会被当成最后一段的回复"
    assert split_leading_quotes(t) == ([("甲", "改成 1"), ("乙", "删掉")], "改完跑测试\n\n再提交")


def test_plain_quotes_stay_with_the_text():
    """纯引用说的是正文那句话：夹在带回复的中间，模型会当成它们也归那句回复。"""
    t = compose(["丙", ("甲", "改成 1"), "丁"], "这两个呢？")
    assert t == "> 甲\n\n改成 1\n\n---\n\n> 丙\n\n> 丁\n\n这两个呢？"
    assert split_leading_quotes(t) == ([("甲", "改成 1"), "丙", "丁"], "这两个呢？")
    t = compose([("甲", "改成 1"), "丙"], "")
    assert split_leading_quotes(t) == ([("甲", "改成 1"), "丙"], "")


def test_one_quote_with_a_reply_is_a_quote_with_text():
    assert compose([("甲", "是什么")], "") == compose(["甲"], "是什么") == "> 甲\n\n是什么"
    assert split_leading_quotes("> 甲\n\n是什么") == (["甲"], "是什么")


@pytest.mark.parametrize("reply", ["> 5 才对", ">=3", "---", "---都删掉", "a > b", "\\ 斜杠"])
def test_a_reply_that_looks_like_markdown(reply):
    t = compose([("甲", reply), ("乙", reply)], "完")
    assert split_leading_quotes(t) == ([("甲", reply), ("乙", reply)], "完")


def test_other_text_is_left_alone():
    assert split_leading_quotes(">\n\n空的引用") == ([], ">\n\n空的引用")
    assert split_leading_quotes("普通\n\n> 后面才有引用\n\n---\n\n完") == ([], "普通\n\n> 后面才有引用\n\n---\n\n完")
    assert split_leading_quotes("> q\n\n正文 a\n> 紧跟着的\n还有") == (["q"], "正文 a\n> 紧跟着的\n还有"), "没空行的不是新的一段"
    assert split_leading_quotes("> q\n> ---\n\n正文\n---\n标题") == (["q\n---"], "正文\n---\n标题")
    assert split_leading_quotes("> q\n\n---\n\n正文") == (["q"], "---\n\n正文")
    assert compose(["", ("  ", "没有引用的回复")], "x") == "x"


# ── 气泡：[引用, 正文里的一段段（1 是 @文件，加粗）] ─────────────


def plain(*texts):
    return [{"text": t, "reply": []} for t in texts]


def test_bubble_draws_quotes_without_the_marker(mv):
    """用户实测：气泡里原样显示「> 61,570,595,788 字节」和两行空白。"""
    mv.handle("你\n", "user_label")
    mv.handle("> 61,570,595,788 字节\n\n\n这是多少？\n\n", "user_msg")      # 旧格式，重画历史
    assert sent(mv, "userText")[-1][1:] == [plain("61,570,595,788 字节"), [[0, "这是多少？"]]], "正文只剩用户的话，没有空行"


def test_bubble_with_only_a_quote(mv):
    mv.append_user_text(compose(["只引用的一段"], ""))
    assert sent(mv, "userText")[-1][1:] == [plain("只引用的一段"), []]


def test_live_send_and_redraw_look_the_same(mv):
    """实时发送（append_user_text）和重画历史（handle user_msg）同一套渲染，@文件 都加粗。"""
    text = compose(["引用"], "看 @src/agent.py")
    mv.append_user_text(text + "\n\n")
    mv.handle("你\n", "user_label")
    mv.handle(text + "\n\n", "user_msg")
    live, redrawn = sent(mv, "userText")
    assert live == redrawn == ["userText", plain("引用"), [[0, "看 "], [1, "@src/agent.py"]]]


def test_bubble_puts_each_reply_under_its_quote(mv):
    text = compose([("甲", "照 @src/a.py 改"), "丙"], "完")
    mv.append_user_text(text)
    mv.handle("你\n", "user_label")
    mv.handle(text + "\n\n", "user_msg")
    live, redrawn = sent(mv, "userText")
    assert live == redrawn == ["userText", [{"text": "甲", "reply": [[0, "照 "], [1, "@src/a.py"], [0, " 改"]]}, *plain("丙")], [[0, "完"]]]


# ── 输入框上方的卡 ───────────────────────────────────────────

@pytest.fixture()
def box(ui):
    """输入区：没有引用、没有字。"""
    ui._clear_quotes()
    ui.entry.clear()
    ui.wire.said.clear()
    yield ui
    ui._clear_quotes()
    ui.entry.clear()


def _cards(ui):
    ui.chat_area._flush()
    got = ui.wire.ops("quotes")
    return got[-1][1] if got else []


def test_quote_goes_to_a_card_not_into_the_text(box):
    box.entry.setPlainText("这是多少？")
    post(box, t="quote", text="61,570,595,788 字节")
    assert box.entry.toPlainText() == "这是多少？", "输入框里不再塞「> 」"
    assert [c["text"] for c in _cards(box)] == ["61,570,595,788 字节"]
    assert box._compose_input() == "> 61,570,595,788 字节\n\n这是多少？"
    post(box, t="quote", text="61,570,595,788 字节")                    # 同一段不重复
    assert len(_cards(box)) == 1
    post(box, t="removeQuote", key=_cards(box)[0]["key"])
    assert _cards(box) == [] and box._compose_input() == "这是多少？"


def test_at_most_five_quotes(box):
    for i in range(MAX_QUOTES + 1):
        box.context_menu_quote(f"第 {i} 段")
        box.chat_area._flush()
        assert box.wire.ops("quotes")[-1][2] is (i >= MAX_QUOTES - 1), "满了要告诉网页：小框里写的字不能收掉"
    assert [c["text"] for c in _cards(box)] == [f"第 {i} 段" for i in range(MAX_QUOTES)]
    assert str(MAX_QUOTES) in box.wire.told("toast")[-1]
    post(box, t="quote", text="第 1 段", reply="满了也能补上回复")
    assert _cards(box)[1]["reply"] == "满了也能补上回复" and len(_cards(box)) == MAX_QUOTES


def test_cards_carry_their_replies(box):
    post(box, t="quote", text="甲", reply=" 改成\n 1 ")
    post(box, t="quote", text="乙")
    first = _cards(box)
    assert [(c["text"], c["reply"]) for c in first] == [("甲", "改成 1"), ("乙", "")]
    box.entry.setPlainText("改完跑测试")
    assert box._compose_input() == "> 甲\n\n改成 1\n\n---\n\n> 乙\n\n改完跑测试"
    post(box, t="quote", text="甲", reply="还是 2 吧")
    post(box, t="quote", text="甲")                            # 又引了一次、没写：不把写过的冲掉
    assert [(c["key"], c["reply"]) for c in _cards(box)] == [(first[0]["key"], "还是 2 吧"), (first[1]["key"], "")]
    post(box, t="removeQuote", key=first[0]["key"])
    assert box._compose_input() == "> 乙\n\n改完跑测试"


def test_quote_alone_can_be_sent_and_send_clears_the_cards(box, monkeypatch):
    """只引用不打字也能发；发出去的是 Markdown 引用；发送后卡片清掉。"""
    from src.control import ChatControl
    out = []
    monkeypatch.setattr(ChatControl, "do_send", lambda self, text, images=None, message_id=None, command=None: out.append(text) or True)
    monkeypatch.setattr(ChatControl, "gate_new_run_request", lambda *a, **k: "start")
    box.context_menu_quote("一段")
    box.chat_area._flush()
    assert box.wire.ops("sendButton")[-1][1] == "enabled", "有引用卡就能发送"
    post(box, t="sendClick")
    assert out == ["> 一段"]
    assert _cards(box) == [] and box.entry.toPlainText() == ""


# ── 收尾：排队面板（设计稿「消息区 · 引用收尾」）─────────────

def test_queue_row_writes_quote_and_text_apart(box):
    """原来整段压成一行：「> 61,570,595,788 字节 这是多少？」——「>」露在外面，分不出哪句是问的。"""
    from src import input_queue
    texts = [
        compose(["61,570,595,788 字节"], "这是多少？"),
        compose(["源码归档：lean.tar.gz，239,275,554 字节", "61,570,595,788 字节"], "这两个哪个大？"),
        compose(["只引用的一段"], ""),
        "普通的一条",
        compose([("甲", "改成 1"), ("乙", "删掉")], "再跑测试"),
    ]
    q = input_queue.new_queue()
    for t in texts:
        input_queue.enqueue(q, input_queue.new_queue_item(t, []))
    box.queue_panel.render_queue(q)
    try:
        box.chat_area._flush()
        rows = box.wire.ops("queue")[-1][1]["rows"]
        assert [(r["quotes"], r["quoteCount"], r["body"]) for r in rows] == [
            (["61,570,595,788 字节"], 1, "这是多少？"), (["源码归档：lean.tar.gz，239,275,554 字节"], 2, "这两个哪个大？"),
            (["只引用的一段"], 1, ""), ([], 0, "普通的一条"), (["甲"], 2, "改成 1 · 删掉 · 再跑测试")]
        assert [r["tip"] for r in rows] == texts, "悬停看全文"
    finally:
        box.queue_panel.render_queue(None)


def test_a_queued_picture_without_words():
    assert queue_view.split_text("", 1) == ([], "（仅附件）　图片 ×1")
