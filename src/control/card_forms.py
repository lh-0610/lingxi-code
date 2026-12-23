"""用户在卡上填到哪了：写了什么意见、选了哪几项、切到第几题。Qt 卡和网页卡共用，切会话时跟着卡走。"""
from ..tools_ask import PLAN_EXEC_MODES


class CommentForm:
    """命令 / 改文件卡：一句意见。"""

    def __init__(self):
        self.feedback = ""


class PlanForm:
    def __init__(self, mode):
        self.mode = mode if mode in PLAN_EXEC_MODES else "manual"
        self.feedback = ""

    def primary(self) -> str:
        """Enter 是哪一项：写了意见就是「按意见改方案」，否则「按这个做」。"""
        return "revise" if self.feedback.strip() else "approve"


class AskForm:
    """提问卡：一次最多几道题，一题一屏。每题选中的选项下标（多选可以有几个），加上「其他」里写的字。"""

    def __init__(self, questions):
        self.questions = list(questions)
        self.idx = 0
        # 推荐项默认选中（tools_ask 已把它排到第一）：直接 Enter 就是同意推荐
        self.picked = [[i for i, o in enumerate(q["options"]) if o.get("recommended")] for q in self.questions]
        self.other = [""] * len(self.questions)
        self._saved = [None] * len(self.questions)      # 单选题：写「其他」前选的那项，清空时还原
        self.warned = False                             # 有没答的题时提醒过一次
        self.rev = 0                                    # 「其他」框里的字由程序换过几次（切题、选了选项）

    @property
    def question(self) -> dict:
        return self.questions[self.idx]

    @property
    def multi(self) -> bool:
        return bool(self.question.get("multi_select"))

    @property
    def last(self) -> bool:
        return self.idx == len(self.questions) - 1

    def answered(self, i) -> bool:
        return bool(self.picked[i]) or bool(self.other[i].strip())

    def go(self, idx) -> None:
        if 0 <= idx < len(self.questions):
            self.idx = idx
            self.rev += 1

    def pick(self, k) -> None:
        """选第 k 项：单选换成它（并清掉「其他」），多选勾上 / 取消。"""
        if not 0 <= k < len(self.question["options"]):
            return
        if self.multi:
            self.picked[self.idx] = sorted(set(self.picked[self.idx]) ^ {k})
            return
        self.picked[self.idx] = [k]
        self._saved[self.idx] = None
        if self.other[self.idx]:
            self.other[self.idx] = ""
            self.rev += 1

    def write_other(self, text) -> None:
        """单选题写了「其他」就不算选了上面哪项；删空了回到原来选的。"""
        i = self.idx
        had, self.other[i] = bool(self.other[i].strip()), text
        if self.multi:
            return
        if text.strip() and not had:
            self._saved[i], self.picked[i] = self.picked[i], []
        elif not text.strip() and had:
            self.picked[i], self._saved[i] = self._saved[i] or [], None

    def next(self) -> bool:
        """「下一题」/「提交」。返回 True 才是该交了：还有没答的题先跳过去提醒一次，再按才交。"""
        if not self.last:
            self.go(self.idx + 1)
            return False
        missing = [i for i in range(len(self.questions)) if not self.answered(i)]
        if missing and not self.warned:
            self.warned = True
            if missing[0] != self.idx:
                self.go(missing[0])
            return False
        return True

    def answers(self, skipped) -> list:
        return [None if skipped or not self.answered(i) else
                {"picked": [q["options"][k]["label"] for k in self.picked[i]], "other": self.other[i].strip()}
                for i, q in enumerate(self.questions)]


def new_form(kind, args):
    if kind == "ask":
        return AskForm(args[0])
    if kind == "plan":
        return PlanForm(args[0].get("mode"))
    return CommentForm()
