"""画在网页里的弹窗和菜单：点的算不算数（src/control/popups.py）、固定限制的表单（src/control/pinned_limits.py）。不起 Qt。

接到真窗口上的在 test_shell_popups.py，网页那半在 web/src/popup/popup.test.tsx，真 Electron 的在 test_shell_electron.py。
"""
import ast
import os
from types import SimpleNamespace as Act

import pytest

from src.control import popups
from src.control.popups import Popup, PopupDesk, dialog_view

YES, NO = "yes!", "no!"


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(popups.time, "monotonic", lambda: now[0])
    return lambda secs: now.__setitem__(0, now[0] + secs)


@pytest.fixture
def desk(clock):
    said = []
    d = PopupDesk(lambda p: said.append(("show", p.id)), lambda p: said.append(("hide", p.id)), lambda p, *note: said.append(("note", p.id, *note)))
    d.said = said
    return d


def ask(desk, clock=None, danger=True, **more):
    """弹一个「取消 / 删除」，等过了半秒。"""
    p = dialog_view(title="删除？", actions=[Act(key=NO, label="取消", role="secondary"), Act(key=YES, label="删除", role="danger" if danger else "primary")],
                    escape=NO, danger=danger, **more)
    p.woke = []
    p.wake = lambda: p.woke.append(p.result)
    desk.add(p)
    if clock:
        clock(1)
    return p


def key_of(p, value):
    return next(k for k, v in p.keys.items() if v == value)


# ── 真按了才算 ──

def test_nothing_is_an_answer_until_a_button_is_pressed(desk, clock):
    p = ask(desk, clock)
    assert p.result == NO and not p.done and p.woke == []
    desk.press(p.id, key_of(p, YES))
    assert p.result == YES and p.done and p.woke == [YES] and desk.open == [] and desk.said == [("show", p.id), ("hide", p.id)]


def test_a_number_is_good_for_one_answer(desk, clock):
    first = ask(desk, clock)
    desk.press(first.id, key_of(first, NO))
    second = ask(desk, clock)
    assert first.id != second.id
    for go in (lambda: desk.press(first.id, "b1"), lambda: desk.press_enter(first.id, "b1"), lambda: desk.dismiss(first.id), lambda: desk.write(first.id, "x")):
        go()
    assert first.result == NO and not second.done, "迟到的那几下落不到后来这个上"


def test_only_the_top_one_can_be_answered(desk, clock):
    under, over = ask(desk, clock), ask(desk, clock)
    desk.press(under.id, "b1")
    desk.press_enter(under.id, "b1")
    desk.dismiss(under.id)
    desk.write(under.id, "x")
    assert not under.done and under.text == ""
    desk.dismiss(over.id)
    desk.press(under.id, "b1")
    assert not under.done, "刚重新露出来：按钮刚出现在鼠标底下"
    clock(1)
    desk.press(under.id, "b1")
    assert under.result == YES


@pytest.mark.parametrize("key", ["b2", "", None, "yes!", "删除", 1, "no"])
def test_a_button_that_was_never_there(desk, clock, key):
    p = ask(desk, clock)
    desk.press(p.id, key)
    assert not p.done


def test_the_first_half_second_only_takes_a_no(desk, clock):
    p = ask(desk)
    clock(0.4)
    desk.press(p.id, "b1")
    assert not p.done
    desk.press(p.id, "b0")
    assert p.result == NO and p.done
    late = ask(desk)
    clock(0.5)                                               # 网页自己等满 0.5 秒才放出来的，这里不能再拦
    desk.press(late.id, "b1")
    assert late.result == YES


# ── 回车、Esc ──

@pytest.mark.parametrize("on", ["", "b0", "b1", "b9"])
def test_enter_on_something_dangerous_is_always_a_no(desk, clock, on):
    p = ask(desk, clock)
    desk.press_enter(p.id, on)
    assert p.done and p.result == NO


@pytest.mark.parametrize("on, got", [("", YES), ("b1", YES), ("b0", NO), ("b9", YES)])
def test_enter_otherwise_is_the_focused_button_or_the_default(desk, clock, on, got):
    p = ask(desk, clock, danger=False)
    desk.press_enter(p.id, on)
    assert p.done and p.result == got


def test_enter_counts_no_sooner_than_a_click(desk):
    p = ask(desk, danger=False)
    desk.press_enter(p.id, "")
    assert not p.done


@pytest.mark.parametrize("given, danger, focus", [(None, False, YES), (NO, False, NO), ("别的", False, YES), (YES, True, NO)])
def test_where_the_focus_starts(given, danger, focus):
    p = dialog_view(title="t", actions=[Act(key=NO, label="", role="secondary"), Act(key=YES, label="", role="primary")], default=given, escape=NO, danger=danger)
    assert p.keys[p.view["focus"]] == focus and p.keys[p.enter] == focus


def test_a_menu_takes_the_choice_at_once_and_dangerous_looks_do_not_matter(desk):
    p = Popup("menu", {"items": []}, {"m0": "重命名", "m2": "删除"})
    desk.add(p)
    desk.press(p.id, "m1")                                   # 分隔线、灰着的没有编号
    assert not p.done
    desk.press(p.id, "m2")
    assert p.result == "删除"


def test_a_new_popup_puts_the_menu_away(desk, clock):
    menu = Popup("menu", {}, {"m0": "x"})
    desk.add(menu)
    p = ask(desk, clock)
    assert menu.done and menu.result is None and desk.open == [p]
    second = Popup("menu", {}, {"m0": "x"})
    desk.add(second)
    assert desk.open == [p, second], "弹窗里点右键：菜单叠在它上面"


# ── 填字 ──

def test_what_was_written_comes_back(desk, clock):
    p = ask(desk, clock, danger=False, input_label="名字", input_text="旧的")
    assert p.view["field"]["text"] == "旧的" and p.text == "旧的"
    desk.write(p.id, "新的")
    desk.press(p.id, "b1", "新的，刚打完")
    assert (p.result, p.text) == (YES, "新的，刚打完"), "以按下那一刻框里的为准"


def test_a_form_that_refuses_stays_open(desk, clock):
    why = ["太长了", ""]
    p = Popup("sheet", {}, {"no": False, "save": True}, no=False, enter="save", typed=lambda t: (f"{len(t)} 字", len(t) > 3, len(t) <= 3),
              submit=lambda t: why.pop(0))
    desk.add(p)
    clock(1)
    desk.write(p.id, "四个字啊")
    desk.press(p.id, "save", "四个字啊")
    assert not p.done and desk.said[1:] == [("note", p.id, "4 字", True, False), ("note", p.id, "太长了", True, True)]
    desk.press_enter(p.id, "", "改好了")
    assert p.done and p.result is True and p.text == "改好了"


# ── 没人能回答了 ──

def test_letting_go_is_a_no_for_every_one_of_them(desk, clock):
    files = Popup("files", {}, {}, no=[])
    under = ask(desk, clock)
    desk.add(files)
    over = ask(desk, clock)
    desk.release_all()
    assert [p.done for p in (under, files, over)] == [True] * 3 and (under.result, files.result, over.result) == (NO, [], NO)
    assert under.woke == over.woke == [NO] and desk.open == []
    assert [s for s in desk.said if s[0] == "hide"] == [("hide", over.id), ("hide", files.id), ("hide", under.id)], "从上往下收"


def test_with_nobody_there_it_is_a_no_on_the_spot(desk, clock):
    before = ask(desk, clock)
    desk.leave()
    p = ask(desk)
    assert before.woke == [NO] and p.done and p.result == NO and p.woke == [] and ("show", p.id) not in desk.said
    menu = Popup("menu", {}, {"m0": "删除"})
    assert desk.add(menu) is False and menu.done and menu.result is None
    desk.back()
    assert not ask(desk).done
    desk.shut()
    desk.back()
    assert ask(desk).done, "要退出了就不再开，页面回来也一样"


def test_the_files_come_by_number_even_from_underneath(desk, clock):
    files = Popup("files", {"what": "open"}, {}, no=[])
    desk.add(files)
    over = ask(desk, clock)
    for go in (lambda: desk.press(files.id, "", ""), lambda: desk.dismiss(files.id), lambda: desk.files(over.id, ["C:/a"]), lambda: desk.files("别的", ["C:/a"])):
        go()
    assert not files.done and not over.done, "页面说的话碰不到它，它的结果也落不到弹窗上"
    desk.files(files.id, ["C:/a"])
    assert files.result == ["C:/a"] and not over.done
    desk.files(files.id, ["C:/b"])
    assert files.result == ["C:/a"]


# ── 画什么 ──

def test_every_word_goes_as_it_is():
    p = dialog_view(title="<b>t</b>", text="<i>x</i>", actions=[Act(key=1, label="<u>好</u>", role="primary")], bullets=["原目录：D:\\old\\a", "说明：没有路径", "C:/只有路径"],
                    detail="&lt;", rich_text=True)
    v = p.view
    assert (v["title"], v["text"], v["buttons"][0]["text"], v["detail"]) == ("<b>t</b>", "<i>x</i>", "<u>好</u>", "&lt;")
    assert v["bullets"] == [("原目录：", "D:\\old\\a"), ("说明：没有路径", ""), ("C:/只有路径", "")]
    assert v["glyph"] == "info" and dialog_view(title="", actions=[], show_icon=False).view["glyph"] == ""


def test_the_rules_do_not_touch_qt():
    root = os.path.join(os.path.dirname(__file__), "..", "src", "control")
    for name in ("popups.py", "pinned_limits.py"):
        with open(os.path.join(root, name), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        got = {(n.module or "") if isinstance(n, ast.ImportFrom) else a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
        assert not [m for m in got if "PySide" in m or "ui" in m.split(".")], name


# ── 固定限制 ──

def test_limits_go_to_the_task_that_was_open(monkeypatch, isolated_memory):
    from src import session, task_state
    from src.control.pinned_limits import LimitsForm
    sess = session.Session()
    task = task_state.create_or_attach_task(sess)
    task["pinned_constraints"] = ["旧的"]
    form = LimitsForm(sess)
    assert form.text == "旧的" and form.count("一二三\n四") == ("4 / 1000 字", False) and form.count("字" * 1001)[1] is True
    assert form.save("字" * 1001) and task["pinned_constraints"] == ["旧的"]
    sess.current_task = other = {**task, "id": "另一个", "pinned_constraints": []}
    assert "任务已变化" in form.save("新的") and other["pinned_constraints"] == [] and task["pinned_constraints"] == ["旧的"]
    monkeypatch.setattr("src.memory.save_session_report", lambda session: Act(error=OSError("满了"), body_written=False))
    assert "保存失败" in form.save("新的") and other["pinned_constraints"] == []
    monkeypatch.setattr("src.memory.save_session_report", lambda session: Act(error=OSError("索引"), body_written=True))
    assert form.save("新的") == "" and other["pinned_constraints"] == ["新的"] and "索引" in form.warning


def test_the_tick_box_belongs_to_the_top_one_and_only_when_it_has_one():
    from src.control.popups import Popup, PopupDesk
    desk = PopupDesk(lambda p: None, lambda p: None, lambda *a: None)
    plain, asks = Popup("dialog", {}, {}), Popup("dialog", {"check": "记住"}, {})
    desk.add(asks)
    desk.tick(asks.id, True)
    assert asks.checked
    for junk in ("yes", 1, None, False):
        desk.tick(asks.id, junk)
        assert not asks.checked, "只认真的勾上了"
    desk.add(plain)
    desk.tick(asks.id, True)
    desk.tick(plain.id, True)
    assert not asks.checked and not plain.checked
