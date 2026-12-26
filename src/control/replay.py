"""切会话 / 重画时把历史消息按实时那一套画回消息流：哪些消息不画、工具卡配哪条结果、
计划推演到哪一步，以及正在生成的那一轮怎么接上。
"""
import base64
import json
import re

from langchain_core.messages import HumanMessage, ToolMessage

from .. import agent, state
from .. import session as _session
from ..content_blocks import block_text
from ..hooks import clean_views
from ..limits import TOOL_RESULT_PREVIEW_CHARS
from ..recovery import RECOVERY_KINDS
from ..streaming import describe_edit_stats, describe_tool_call
from ..tool_images import content_without_images, view_names, view_path
from .input_text import strip_injected_hints


def is_hidden_bridge_message(msg):
    """程序注入、只给模型看的消息，历史界面不当作用户聊天展示。

    判据以 `lingxi_internal` 标记为准：早先只认视觉桥接的文字前缀，自动修复 / 完成闸门
    的内部提示在重开会话后会被画成"你"说的话——实时界面从来不这么显示它们。
    恢复说明（B04）不在这里隐藏，它另有画法（`recovery_note_text`）。
    """
    if not isinstance(msg, HumanMessage):
        return False
    kwargs = getattr(msg, "additional_kwargs", None) or {}
    if kwargs.get("lingxi_internal") is True:
        return kwargs.get("lingxi_kind") not in RECOVERY_KINDS
    if isinstance(msg.content, list):
        return False
    content = str(msg.content or "").lstrip()
    return (
        content.startswith("[[LINGXI_INTERNAL_VISION_BRIDGE]]")
        or content.startswith("[图片识别结果，由 ")
    )


def recovery_note_text(msg):
    """恢复说明（继续任务 / 中断后的恢复提示）在历史里的显示文字；不是恢复说明返回 None。

    优先用当时实时显示的那段（随消息落盘在 `lingxi_recovery.note`），
    重开后看到的与当时看到的是同一段话；没有就退回给模型的全文。
    """
    if not isinstance(msg, HumanMessage):
        return None
    kwargs = getattr(msg, "additional_kwargs", None) or {}
    if kwargs.get("lingxi_internal") is not True or kwargs.get("lingxi_kind") not in RECOVERY_KINDS:
        return None
    record = kwargs.get("lingxi_recovery")
    if isinstance(record, dict) and isinstance(record.get("note"), str) and record["note"]:
        return record["note"]
    return str(msg.content or "")


def replay_plan_change(plan, name, args, result):
    """重绘历史时推演计划：只认被工具接受了的变化（结果里写着已更新）。

    推演出的计划只用来画消息流里的步骤分段；任务面板仍以会话保存的计划为准。
    返回新计划，这次调用没改计划时返回 None。"""
    if name not in ("update_plan", "set_step_status") or not result:
        return None
    if not any(k in result for k in ("计划已更新", "已开启新任务", "已把第", "计划已清空")):
        return None
    if name == "update_plan":
        text = re.split(r"(?<!\s)\s*\[(?:历史摘要|之前已有摘要|新增对话)\]\s*:?",
                        str(args.get("plan") or ""), maxsplit=1)[0]
        return state.parse_plan(text)
    from ..tools_plan import _auto_advance_plan, _normalize_step_status
    try:
        idx = int(args.get("step"))
    except (TypeError, ValueError):
        return None
    status = _normalize_step_status(args.get("status", ""))
    if status is None or not 1 <= idx <= len(plan):
        return None
    new_plan = [dict(it) for it in plan]
    new_plan[idx - 1]["status"] = status
    _auto_advance_plan(new_plan)
    return new_plan


class ReplayControl:
    """重画前台会话。"""

    def redraw_chat_live(self, sess=None):
        """重画前台会话：已进历史的部分（redraw_chat），加上正在生成时本轮还没进历史的部分
        （重放 render_log）。切回会话、切主题都走这里。

        重画期间 replay_pending 开着：worker 这时到的事件只记 log、不发信号；画完在
        render_lock 里取走 log、关掉标志，之后的事件照常实时发。以前重画（长会话 0.7s）期间
        到的片段既被重放、又经信号再画一遍，显示两次。切会话时调用方在 set_active 之前就
        打开标志（sess 传进来），免得这中间到的事件也走两条路。"""
        sess = sess or _session.get_active()
        with sess.render_lock:
            sess.replay_pending = True
        log = []
        try:
            self.redraw_chat()
        finally:
            with sess.render_lock:
                if sess.is_generating:
                    log = list(sess.render_log)
                sess.replay_pending = False
        for ev in log:
            if ev[0] == "msg":
                self.ui.messages.append(ev[1], ev[2])
            elif ev[0] == "md":
                self.ui.messages.render_markdown(ev[1])

    def redraw_chat(self):
        self.ui.messages.clear()
        # 重绘的是历史：回复上方不起秒表、不标当前模式
        with self.ui.messages.replaying():
            rendered_any = self.replay_history(list(agent.chat_history))
            if rendered_any and not _session.get_active().is_generating:
                # 和实时一致：已经以回答收尾的最后一轮也收起过程（还在生成的接着重放，不收）
                self.ui.messages.collapse_answered()
        if not rendered_any:
            self.ui.messages.show_empty_state()
        self.redraw_result_card()
        # 计划面板不在这里刷：换会话 / 切项目时界面先整个复位（窗口的 _reset_render_state），那里刷过了

    def replay_history(self, history_snapshot):
        """把历史消息按实时那一套画回消息流：工具调用画成同样的工具卡（结果取对应的
        ToolMessage），被接受的计划变化推演成步骤分段。返回是否画出了任何内容。"""
        # 直接给过模型的截图在结果里是图片块：重画只画文字（和实时一样），不把 base64 当文字画出来
        results = {m.tool_call_id: content_without_images(m.content or "", "") for m in history_snapshot
                   if isinstance(m, ToolMessage)}
        # 工具看过的图（截图、读图）存在 chat_memory/tool_images：和实时一样进那一行
        pictures = {m.tool_call_id: view_names(m) for m in history_snapshot if isinstance(m, ToolMessage)}
        # 钩子跑过的那几行（改完文件后 / 执行命令前）：和实时一样挂在那一行下面
        hook_rows = {m.tool_call_id: clean_views((getattr(m, "additional_kwargs", None) or {}).get("lingxi_hooks"))
                     for m in history_snapshot if isinstance(m, ToolMessage)}

        def _draw_hooks(rows):
            for row in rows:
                self.ui.messages.append(json.dumps(row, ensure_ascii=False), "hook_row")
        # 正在生成：最后那条 AIMessage 里还没有结果的工具调用不画——正在跑的那个由 render_log
        # 重放画，还没轮到的等它开始时实时画。以前这里先画一遍，重放又画一遍正在跑的那个，
        # 还没开始的也提前画出来，像是跑过了、没有结果
        live_ai = None
        if _session.get_active().is_generating:
            live_ai = next((i for i in range(len(history_snapshot) - 1, -1, -1)
                            if history_snapshot[i].__class__.__name__ == "AIMessage"), None)
        role_name = agent.get_current_role_name()
        rendered_any = False
        labeled = False      # 这一轮的回复已经起过头（实时也是一轮只标一次模型名）
        plan = []
        for idx, msg in enumerate(history_snapshot):
            if is_hidden_bridge_message(msg):
                # 完成前检查没通过、交回给模型的那条：消息本身不画，钩子那几行照实时一样画出来
                _drawn = clean_views((getattr(msg, "additional_kwargs", None) or {}).get("lingxi_hooks"))
                if _drawn:
                    rendered_any = True
                    _draw_hooks(_drawn)
                continue
            note = recovery_note_text(msg)
            if note is not None:
                # 恢复说明是程序写的，画成程序说明，不画成"你"的气泡
                rendered_any = True
                labeled = False
                self.ui.messages.append(note + "\n\n", "recovery_note")
                continue
            if isinstance(msg, HumanMessage):
                rendered_any = True
                labeled = False
                self.ui.messages.append("你\n", "user_label")
                # 气泡里只画用户的原话：发送时追加给模型的提示（@ 引用要先读文件、上传图片的
                # 本地路径）剥掉，和实时发送时一样（以前重画后气泡里多出一大段方括号）
                # 用斜杠命令发的：气泡里是「/review src/tools.py」小标签 + 可展开的全文（同实时发送）
                _cmd = (getattr(msg, "additional_kwargs", None) or {}).get("lingxi_command")
                if isinstance(msg.content, list):
                    _cmd_texts = []
                    for part in msg.content:
                        if isinstance(part, dict) and part.get("type") == "text":
                            shown = strip_injected_hints(part["text"])
                            if shown and _cmd:
                                _cmd_texts.append(shown)
                            elif shown:
                                self.ui.messages.append(shown + "\n", "user_msg")
                        elif isinstance(part, dict) and part.get("type") == "image_url":
                            url = part["image_url"]["url"]
                            if url.startswith("data:image"):
                                self.ui.messages.append_history_image(base64.b64decode(url.split(",", 1)[1]))
                        elif isinstance(part, dict) and part.get("type") == "image":
                            source = part.get("source", {})
                            if source.get("type") == "base64" and source.get("data"):
                                self.ui.messages.append_history_image(base64.b64decode(source["data"]))
                    if _cmd:
                        self.ui.messages.append_user_command(_cmd, "\n".join(_cmd_texts))
                    self.ui.messages.append("\n", "spacer")
                elif _cmd:
                    self.ui.messages.append_user_command(_cmd, strip_injected_hints(msg.content))
                else:
                    self.ui.messages.append(strip_injected_hints(msg.content) + "\n\n", "user_msg")
                # 用户气泡下挂时间轴操作（编辑/回退/分叉），idx 是绝对历史下标
                self.ui.messages.add_user_actions(idx)
            elif hasattr(msg, 'content') and msg.__class__.__name__ == "AIMessage":
                # content 可能是 str 或 list（含 thinking + text blocks）
                _ai_content = msg.content
                if isinstance(_ai_content, list):
                    # 从 content blocks 提取正文(兼容 Anthropic text / Responses output_text)
                    _ai_content = "\n".join(
                        t for t in (block_text(_blk) for _blk in _ai_content) if t
                    )
                _has_text = bool(_ai_content and _ai_content.strip())
                _calls = [tc for tc in (getattr(msg, 'tool_calls', None) or []) if isinstance(tc, dict)]
                if not (_has_text or _calls):
                    continue
                rendered_any = True
                if not labeled:
                    # 角色卡优先（和实时一致）；否则是写这条回复时记下的模型，旧会话没有就不标
                    model = (role_name or (getattr(msg, "additional_kwargs", None) or {})
                             .get("lingxi_model") or "")
                    self.ui.messages.append(f"{model}\n", "ai_label")
                    labeled = True

                # 最后一次完成前检查没通过（不再交回）：那几行在回答前面，和实时一样
                _draw_hooks(clean_views((getattr(msg, "additional_kwargs", None) or {}).get("lingxi_hooks")))
                # 有正文就渲染正文（定格 markdown 富文本）
                if _has_text:
                    # 后面紧跟工具卡：这段是过渡回复，不挂复制按钮——长会话里一半的回复是这种
                    self.ui.messages.append_history_reply(_ai_content, copyable=not _calls)

                # 工具调用画成和实时一样的工具卡——不管这条 AIMessage 有没有正文
                # （MiMo 常把"短文字 + 工具调用"放在同一条里）
                for tc in _calls:
                    if idx == live_ai and tc.get("id") not in results:
                        continue
                    name = tc.get("name") or "?"
                    args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                    display_name, detail = describe_tool_call(name, args)
                    self.ui.messages.append(f"\n{display_name}", "tool_tag")
                    self.ui.messages.append(f"  {detail}\n", "tool_detail")
                    stats = describe_edit_stats(name, args)
                    if stats:
                        self.ui.messages.append(stats, "tool_stat")
                    result = results.get(tc.get("id"))
                    if name in ("ask_user", "propose_plan") and result:
                        # 问用户 / 交方案：工具行写「短名 → 答案」，和实时执行时一样（streaming._execute_tool）
                        from ..tools_ask import plan_summary_from_result, summary_from_result
                        answered = (summary_from_result if name == "ask_user"
                                    else plan_summary_from_result)(args, result)
                        if answered:
                            self.ui.messages.append(answered, "tool_detail")
                    if result:
                        if len(result) > TOOL_RESULT_PREVIEW_CHARS:
                            result = result[:TOOL_RESULT_PREVIEW_CHARS] + "\n... [结果已截断]"
                        self.ui.messages.append(result + "\n", "tool_result")
                    for pic in pictures.get(tc.get("id")) or []:
                        self.ui.messages.append(view_path(pic), "tool_image")
                    _draw_hooks(hook_rows.get(tc.get("id")) or [])
                    self.ui.messages.append("", "reset_ai_reply")
                    new_plan = replay_plan_change(plan, name, args, result)
                    if new_plan is not None:
                        plan = new_plan
                        self.ui.messages.plan_step(plan)
        return rendered_any
