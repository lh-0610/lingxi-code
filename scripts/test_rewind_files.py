"""时间轴「回退对话和文件」：回到某条用户消息时，把它及之后 AI 改过的文件一起恢复。

写入一律走真实入口 `streaming._execute_tool`，每一轮先 `begin_run`（和生产一样，
撤销记录的来源消息 id 取自这一轮的运行记录）。恢复走 file_history 的
plan_rewind / rewind_files，界面层用时间轴 mixin 驱动。

要钉住的几件事：
- 只恢复回退点那条消息及之后的改动，之前几轮的改动原样保留；
- 同一文件被连改几次，从新到旧逐次退回到回退点之前的样子；
- 新建的删掉、删掉的放回、挪走的挪回；
- 文件之后被外部改过 / 被别的会话改过 → 整体不动文件（不做半截恢复）；
- 缺恢复材料的改动列为「跳过」，不挡其余可恢复的；
- 界面：选「对话和文件」才动文件；一个文件都没恢复成就连对话也不回退。
"""
import json

import pytest
from langchain_core.messages import HumanMessage

from src import file_history as fh
from src import run_records, session, task_state
from test_b11a_file_history import (  # noqa: F401  夹具按名字导入才会生效
    _drive, _memory_write_guard, _no_real_models, _second_session, bound_session, workspace,
)


def _turn(sess, text):
    """模拟一轮：发送入口打标的用户消息 + begin_run（运行记录的来源指向这条消息）。"""
    msg = task_state.tag_user_message(HumanMessage(content=text))
    sess.chat_history.append(msg)
    run_records.begin_run(sess)
    return msg.id, len(sess.chat_history) - 1


def _plan(sess, ids):
    return fh.plan_rewind(sess.current_session_id, fh.session_workspace(), ids)


def _rewind(sess, ids):
    plan = _plan(sess, ids)
    out = fh.rewind_files(plan, session_id=sess.current_session_id, workspace=fh.session_workspace())
    return plan, out


class TestRecordsCarryTheirMessage:
    def test_undo_record_knows_which_user_message_caused_it(self, bound_session, workspace):
        mid, _ = _turn(bound_session, "写个文件")
        _drive("write_file", {"path": "a.txt", "content": "v1\n"})
        rec = fh.latest_undoable(bound_session.current_session_id, fh.session_workspace())
        assert rec["source_message_id"] == mid

    def test_a_run_without_a_matching_record_gets_no_message(self, bound_session, workspace):
        """运行记录不是这一轮的（run_id 对不上）就不填，不拿上一轮的来源充数。"""
        _turn(bound_session, "第一轮")
        bound_session.active_run_id = "run-somewhere-else"
        _drive("write_file", {"path": "a.txt", "content": "v1\n"})
        rec = fh.latest_undoable(bound_session.current_session_id, fh.session_workspace())
        assert rec["source_message_id"] == ""


class TestPlanAndRestore:
    def test_only_changes_from_the_message_on_are_restored(self, bound_session, workspace):
        (workspace / "a.txt").write_text("v0\n", encoding="utf-8")
        (workspace / "old.txt").write_text("keep me\n", encoding="utf-8")
        m1, _ = _turn(bound_session, "第一轮")
        _drive("write_file", {"path": "a.txt", "content": "v1\n"})
        _drive("write_file", {"path": "first.txt", "content": "第一轮新建\n"})
        m2, _ = _turn(bound_session, "第二轮")
        _drive("edit_file", {"path": "a.txt", "old_string": "v1", "new_string": "v2"})
        _drive("write_file", {"path": "new.txt", "content": "第二轮新建\n"})
        _drive("delete_path", {"path": "old.txt"})

        plan, out = _rewind(bound_session, [m2])
        assert not plan["conflicts"] and not out["stopped"], (plan, out)
        assert len(plan["records"]) == 3
        assert (workspace / "a.txt").read_text(encoding="utf-8") == "v1\n"    # 退到第一轮之后
        assert not (workspace / "new.txt").exists()                          # 第二轮新建的删掉
        assert (workspace / "old.txt").read_text(encoding="utf-8") == "keep me\n"  # 删掉的放回
        assert (workspace / "first.txt").exists()                            # 第一轮的不动

    def test_a_file_changed_in_several_turns_goes_back_to_before_the_message(
            self, bound_session, workspace):
        (workspace / "a.txt").write_text("v0\n", encoding="utf-8")
        m1, _ = _turn(bound_session, "一")
        _drive("write_file", {"path": "a.txt", "content": "v1\n"})
        m2, _ = _turn(bound_session, "二")
        _drive("write_file", {"path": "a.txt", "content": "v2\n"})
        _drive("write_file", {"path": "a.txt", "content": "v3\n"})
        plan, out = _rewind(bound_session, [m1, m2])
        assert [r["status"] for r in out["results"]] == ["ok", "ok", "ok"], out
        assert (workspace / "a.txt").read_text(encoding="utf-8") == "v0\n"

    def test_moved_file_is_moved_back(self, bound_session, workspace):
        (workspace / "src.txt").write_text("内容\n", encoding="utf-8")
        mid, _ = _turn(bound_session, "挪一下")
        _drive("move_path", {"source": "src.txt", "destination": "dst.txt"})
        assert (workspace / "dst.txt").exists()
        plan, out = _rewind(bound_session, [mid])
        assert not plan["conflicts"] and not out["stopped"], (plan, out)
        assert (workspace / "src.txt").read_text(encoding="utf-8") == "内容\n"
        assert not (workspace / "dst.txt").exists()

    def test_nothing_after_the_message_means_an_empty_plan(self, bound_session, workspace):
        _turn(bound_session, "一")
        _drive("write_file", {"path": "a.txt", "content": "v1\n"})
        m2, _ = _turn(bound_session, "二：只聊天")
        plan = _plan(bound_session, [m2])
        assert plan == {"records": [], "conflicts": [], "skipped": []}

    def test_old_records_without_a_message_are_left_alone(self, bound_session, workspace):
        mid, _ = _turn(bound_session, "一")
        _drive("write_file", {"path": "a.txt", "content": "v1\n"})
        rec = fh.latest_undoable(bound_session.current_session_id, fh.session_workspace())
        path = fh._record_path(rec["checkpoint_id"])
        raw = json.loads(open(path, encoding="utf-8").read())
        raw.pop("source_message_id")                     # 加这个字段之前写下的旧记录
        open(path, "w", encoding="utf-8").write(json.dumps(raw))
        assert fh.plan_rewind(bound_session.current_session_id, fh.session_workspace(), [mid])["records"] == []
        assert fh.latest_undoable(bound_session.current_session_id, fh.session_workspace())  # 旧记录仍有效


class TestConflictsLeaveFilesAlone:
    def test_external_edit_after_the_ai_blocks_the_whole_restore(self, bound_session, workspace):
        (workspace / "a.txt").write_text("v0\n", encoding="utf-8")
        (workspace / "b.txt").write_text("b0\n", encoding="utf-8")
        mid, _ = _turn(bound_session, "改两个")
        _drive("write_file", {"path": "a.txt", "content": "v1\n"})
        _drive("write_file", {"path": "b.txt", "content": "b1\n"})
        (workspace / "a.txt").write_text("用户自己又改了\n", encoding="utf-8")
        plan, out = _rewind(bound_session, [mid])
        assert plan["conflicts"] and "外部改过" in plan["conflicts"][0]["reason"]
        assert out["results"] == []
        assert (workspace / "a.txt").read_text(encoding="utf-8") == "用户自己又改了\n"
        assert (workspace / "b.txt").read_text(encoding="utf-8") == "b1\n"   # 没冲突的也不动

    def test_a_later_change_by_another_session_blocks(self, bound_session, workspace):
        (workspace / "a.txt").write_text("v0\n", encoding="utf-8")
        mid, _ = _turn(bound_session, "改")
        _drive("write_file", {"path": "a.txt", "content": "v1\n"})
        first = bound_session
        other = _second_session(workspace)
        _turn(other, "另一个会话也改")
        _drive("write_file", {"path": "a.txt", "content": "其它会话的版本\n"})
        session.bind_thread(first)
        session.set_active(first)
        plan, out = _rewind(first, [mid])
        assert plan["conflicts"], plan
        assert (workspace / "a.txt").read_text(encoding="utf-8") == "其它会话的版本\n"

    def test_another_session_that_wrote_the_same_content_back_still_blocks(
            self, bound_session, workspace):
        """内容碰巧一样不能证明中间没人动过：别的会话改完又改回 v1，仍要先撤它那两次。"""
        (workspace / "a.txt").write_text("v0\n", encoding="utf-8")
        mid, _ = _turn(bound_session, "改")
        _drive("write_file", {"path": "a.txt", "content": "v1\n"})
        first = bound_session
        other = _second_session(workspace)
        _turn(other, "另一个会话")
        _drive("write_file", {"path": "a.txt", "content": "临时\n"})
        _drive("write_file", {"path": "a.txt", "content": "v1\n"})
        session.bind_thread(first)
        session.set_active(first)
        plan, out = _rewind(first, [mid])
        assert plan["conflicts"] and "不在这次回退范围" in plan["conflicts"][0]["reason"], plan
        assert out["results"] == []

    def test_a_change_without_materials_is_skipped_not_blocking(self, bound_session, workspace):
        mid, _ = _turn(bound_session, "改两个")
        _drive("write_file", {"path": "a.txt", "content": "a\n"})
        _drive("write_file", {"path": "b.txt", "content": "b\n"})
        rec = fh.latest_undoable(bound_session.current_session_id, fh.session_workspace())
        path = fh._record_path(rec["checkpoint_id"])
        raw = json.loads(open(path, encoding="utf-8").read())
        raw["phase"] = fh.PHASE_POST_FAILED                # 写后没能定格：没法自动恢复
        open(path, "w", encoding="utf-8").write(json.dumps(raw))
        plan, out = _rewind(bound_session, [mid])
        assert len(plan["skipped"]) == 1 and not plan["conflicts"]
        assert not (workspace / "a.txt").exists()             # 能恢复的照常恢复
        assert (workspace / "b.txt").exists()                 # 没材料的保持现状

    def test_a_failure_during_restore_stops_before_older_changes(self, bound_session, workspace):
        """规划之后、执行之前较新的文件被外部改了：那条被锁内复核拒绝，更早的改动也不再往下撤。"""
        (workspace / "a.txt").write_text("a0\n", encoding="utf-8")
        (workspace / "b.txt").write_text("b0\n", encoding="utf-8")
        mid, _ = _turn(bound_session, "改两个")
        _drive("write_file", {"path": "a.txt", "content": "a1\n"})
        _drive("write_file", {"path": "b.txt", "content": "b1\n"})
        plan = _plan(bound_session, [mid])
        assert not plan["conflicts"]
        (workspace / "b.txt").write_text("规划之后被改\n", encoding="utf-8")
        out = fh.rewind_files(plan, session_id=bound_session.current_session_id,
                              workspace=fh.session_workspace())
        assert out["stopped"] and len(out["results"]) == 1
        assert (workspace / "a.txt").read_text(encoding="utf-8") == "a1\n"

    def test_a_pruned_change_in_range_blocks_instead_of_half_restoring(
            self, bound_session, workspace, monkeypatch):
        """撤销记录有数量上限：回退范围里最早那次改动的材料被淘汰了，只恢复后几次会把文件
        停在中间状态，所以整体不动文件并说明原因。删会话时墓碑一并清掉。"""
        monkeypatch.setattr(fh, "MAX_RECORDS", 2)
        (workspace / "a.txt").write_text("v0\n", encoding="utf-8")
        mid, _ = _turn(bound_session, "连改三次")
        for v in ("v1", "v2", "v3"):
            _drive("write_file", {"path": "a.txt", "content": v + "\n"})
        plan, out = _rewind(bound_session, [mid])
        assert any("已被清理" in c["reason"] for c in plan["conflicts"]), plan
        assert out["results"] == [] and (workspace / "a.txt").read_text(encoding="utf-8") == "v3\n"
        fh.discard_session(bound_session.current_session_id)
        assert fh._read_tombstones() == []

    def test_the_plan_never_writes(self, bound_session, workspace):
        (workspace / "a.txt").write_text("v0\n", encoding="utf-8")
        mid, _ = _turn(bound_session, "改")
        _drive("write_file", {"path": "a.txt", "content": "v1\n"})
        _plan(bound_session, [mid])
        assert (workspace / "a.txt").read_text(encoding="utf-8") == "v1\n"


# ── 界面：时间轴 mixin ─────────────────────────────────────────────

class _Host:
    """在 test_timeline_ui 的 _Host 上换一个可控的确认结果。"""

    def __new__(cls, choice):
        from test_timeline_ui import _Host as Base
        host = Base()
        host.rewind_choice = choice
        host.confirm = True if choice else None
        return host


class TestTimelineRewind:
    def test_choosing_files_restores_them_and_rewinds_the_chat(self, bound_session, workspace):
        (workspace / "a.txt").write_text("v0\n", encoding="utf-8")
        _, index = _turn(bound_session, "改")
        _drive("write_file", {"path": "a.txt", "content": "v1\n"})
        host = _Host("both")
        host._on_user_rewind(index)
        assert host.rewind_plan["records"]                    # 确认卡拿到了要恢复的文件
        assert (workspace / "a.txt").read_text(encoding="utf-8") == "v0\n"
        assert len(bound_session.chat_history) == index
        assert any("已恢复 1 个文件" in t for t in host.toasts), host.toasts
        assert "a.txt" in " ".join(bound_session.verification["dirty_files"])   # 旧验证结论作废

    def test_chat_only_leaves_files(self, bound_session, workspace):
        _, index = _turn(bound_session, "改")
        _drive("write_file", {"path": "a.txt", "content": "v1\n"})
        host = _Host("chat")
        host._on_user_rewind(index)
        assert (workspace / "a.txt").exists()
        assert len(bound_session.chat_history) == index

    def test_cancel_changes_nothing(self, bound_session, workspace):
        _, index = _turn(bound_session, "改")
        _drive("write_file", {"path": "a.txt", "content": "v1\n"})
        before = len(bound_session.chat_history)
        host = _Host(None)
        host._on_user_rewind(index)
        assert (workspace / "a.txt").exists() and len(bound_session.chat_history) == before

    def test_if_no_file_could_be_restored_the_chat_stays(self, bound_session, workspace, monkeypatch):
        """确认卡停留期间文件被外部改了：锁内复核拒绝，一个都没恢复 → 对话也不回退。"""
        (workspace / "a.txt").write_text("v0\n", encoding="utf-8")
        _, index = _turn(bound_session, "改")
        _drive("write_file", {"path": "a.txt", "content": "v1\n"})
        before = len(bound_session.chat_history)
        host = _Host("both")
        real_confirm = host._confirm_rewind

        def confirm_then_edit(plan=None):
            choice = real_confirm(plan)
            (workspace / "a.txt").write_text("确认期间被改\n", encoding="utf-8")
            return choice

        host._confirm_rewind = confirm_then_edit
        host._on_user_rewind(index)
        assert (workspace / "a.txt").read_text(encoding="utf-8") == "确认期间被改\n"
        assert len(bound_session.chat_history) == before
        assert any("对话未回退" in t for t in host.toasts), host.toasts

    def test_busy_session_is_refused_before_asking(self, bound_session, workspace):
        _, index = _turn(bound_session, "改")
        _drive("write_file", {"path": "a.txt", "content": "v1\n"})
        host = _Host("both")
        host.busy = True
        host._on_user_rewind(index)
        assert host.rewind_plan is None and (workspace / "a.txt").exists()
