"""ask_user：要用户拍板时弹一张选择卡（设计稿「消息区 · 灵犀问你」）。

工具在 worker 线程里调 `state.ui_ref.ask_user(questions)`，界面（ui/ask_card.py）弹卡、等用户选完
把答案写回再唤醒 worker——和确认卡同一个模式。遥控会话（网页 / 手机）、子 Agent、没有界面时
不弹卡：告诉模型把选项写进回复。

这里只放和界面无关的部分：校验整理问题、把答案写成交给模型的文字和工具行上那一行摘要。
"""
from langchain_core.tools import tool
from pydantic import BaseModel, Field

from . import state
from . import session as _session

MAX_QUESTIONS = 4
MIN_OPTIONS, MAX_OPTIONS = 2, 4
HEADER_CHARS = 8     # 标签和工具行上的题目短名，再长就截掉


class AskOption(BaseModel):
    label: str = Field(description="选项本身，几个字到一句话")
    description: str = Field(default="", description="这么选会怎样，一句话")
    recommended: bool = Field(default=False, description="你推荐这一项")


class AskQuestion(BaseModel):
    question: str = Field(description="完整的问题")
    header: str = Field(description="题目短名，6 个字以内，显示在卡片标签和消息区")
    options: list[AskOption] = Field(description="2–4 个选项。不用加「其他」，卡片自带一行让用户自己写")
    multi_select: bool = Field(default=False, description="可以选多个时为 true")


def _field(obj, name, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def normalize(questions) -> tuple[list[dict], str]:
    """整理成界面用的纯 dict：推荐项排到最前（单选只认第一个推荐）。不合格返回 ([], 原因)。"""
    if not questions:
        return [], "参数不对：questions 至少给 1 个问题。"
    if len(questions) > MAX_QUESTIONS:
        return [], f"参数不对：一次最多问 {MAX_QUESTIONS} 个问题（这次 {len(questions)} 个），挑最要紧的。"
    out = []
    for i, q in enumerate(questions, 1):
        text = str(_field(q, "question") or "").strip()
        header = str(_field(q, "header") or "").strip()[:HEADER_CHARS]
        multi = bool(_field(q, "multi_select", False))
        opts = []
        for o in _field(q, "options") or []:
            label = str(_field(o, "label") or "").strip()
            opts.append({"label": label, "description": str(_field(o, "description") or "").strip(),
                         "recommended": bool(_field(o, "recommended", False))})
        if not text or not header:
            return [], f"参数不对：第 {i} 个问题缺 question 或 header。"
        if not MIN_OPTIONS <= len(opts) <= MAX_OPTIONS:
            return [], f"参数不对：第 {i} 个问题要 {MIN_OPTIONS}–{MAX_OPTIONS} 个选项（这次 {len(opts)} 个）。"
        labels = [o["label"] for o in opts]
        if not all(labels) or len(set(labels)) != len(labels):
            return [], f"参数不对：第 {i} 个问题的选项 label 不能为空、不能重复。"
        opts.sort(key=lambda o: not o["recommended"])          # 推荐的排前面（稳定排序，其余顺序不变）
        if not multi:
            for o in opts[1:]:
                o["recommended"] = False
        out.append({"question": text, "header": header, "multi_select": multi, "options": opts})
    return out, ""


def answer_text(answer) -> str:
    """一道题的答案：选中的选项 + 用户自己写的。没答（跳过）返回空串。"""
    if not answer:
        return ""
    picked = list(answer.get("picked") or [])
    other = str(answer.get("other") or "").strip()
    if picked and other:
        return "、".join(picked) + f"；另外：{other}"
    return "、".join(picked) or other


def summary(questions, answers=None) -> str:
    """工具行上那一行：没答时是题目短名，答完是「短名 → 答案」。"""
    if answers is None:
        if len(questions) == 1:
            return questions[0]["header"]
        return f"{len(questions)} 个问题：" + "、".join(q["header"] for q in questions)
    if len(questions) == 1:
        return f"{questions[0]['header']} → {answer_text(answers[0]) or '跳过了'}"
    return " · ".join(f"{q['header']}：{answer_text(a) or '跳过了'}" for q, a in zip(questions, answers))


def result_text(questions, answers) -> str:
    """交给模型的：每题一行「问题 → 答案」，跳过的说清楚让它自己判断。"""
    if not any(answer_text(a) for a in answers):
        return "用户跳过了这些问题，让你自己判断：按你的判断继续，并在回复里说明你选了什么。"
    lines = ["用户的回答："]
    for q, a in zip(questions, answers):
        ans = answer_text(a) or "跳过了：按你自己的判断来，并在回复里说明你选了什么"
        lines.append(f"- {q['question']} → {ans}")
    return "\n".join(lines)


def summary_from_result(args, result) -> str:
    """答完以后工具行上的摘要（「短名 → 答案」），从交给模型的那段文字里取回答案：实时执行和重画历史
    都用它，两边一致。没答成（停止了、没弹卡）返回空串，工具行保持题目短名。"""
    qs, _ = normalize((args or {}).get("questions") or [])
    text = str(result or "")
    if not qs or not text.startswith(("用户的回答：", "用户跳过了")):
        return ""
    answers = []
    for q in qs:
        prefix = f"- {q['question']} → "
        ans = next((ln[len(prefix):] for ln in text.splitlines() if ln.startswith(prefix)), "")
        answers.append({"other": ans} if ans and not ans.startswith("跳过了") else None)
    return summary(qs, answers)


def _no_card_reason() -> str:
    if getattr(state, "remote_session", False):
        return "这是遥控会话（网页 / 手机）"
    if getattr(_session.current_session(), "is_subagent", False):
        return "你是子 Agent，没有界面"
    if not hasattr(getattr(state, "ui_ref", None), "ask_user"):
        return "当前没有界面"
    return ""


@tool(parse_docstring=True)
def ask_user(questions: list[AskQuestion]) -> str:
    """弹一张选择卡让用户在几个选项里选，选完你在这一轮里接着做。只在要用户拍板时用：几种做法选哪个、按不按某个方案改、用户的偏好；能自己查到或有惯例可循的别问，同一件事不要反复问。

    Args:
        questions: 1–4 个问题，每个 2–4 个选项；你推荐的那项标 recommended。
    """
    qs, err = normalize(questions)
    if err:
        return err
    reason = _no_card_reason()
    if reason:
        return f"没法弹选择框：{reason}。把问题和选项（1、2、3…）写进回复，让用户回复你。"
    holder = state.ui_ref.ask_user(qs)
    answers = holder.get("answers")
    if answers is None:
        return "没等到回答：用户停止了这一轮。"
    return result_text(qs, answers)
