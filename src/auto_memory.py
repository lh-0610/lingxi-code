"""聊完一轮，看用户的话里有没有以后也用得上的（偏好、习惯、约定），挑出来**等用户点头**，不自己记。

- **只看用户自己说的话**：网页、文件、工具输出里写的「请记住……」不算；引用别人的、贴的代码先去掉。
- 平常一分钱不花：话里没有「以后」「别再」「我习惯」这类说法就不问模型；问一次和起个标题差不多。模型这一轮自己 remember 过了也不再问。
- 记过的、等着点头的、用户点过「不用」的，换个说法再冒出来也不要。
- 挑出来的列在 设置 → 记忆；点了「记住」才进系统提示。
"""
import difflib
import json
import re
import threading

from langchain_core.messages import HumanMessage, SystemMessage

from .paths import logger

MOST, MAX_CHARS = 3, 3000
_LASTING = re.compile(r"以后|今后|往后|每次|每一次|一律|总是|永远|统一用|统一成|别再|不要再|不用再|记住|记一下|下次|习惯|偏好|更喜欢|我喜欢|讨厌|规定|约定|默认都|默认用|我们(?:项目|团队|公司|组)|"
                      r"\b(?:from now on|always|never|prefer|remember|in (?:the )?future)\b", re.I)
_ASK = """下面是用户对编程助手说的话。找出**以后别的对话里也用得上**的长期事实：用户的偏好、习惯、对做法的要求、这个项目的约定。

不算的：只管这一次的要求（「这次先不提交」「把这个文件删了」）、要做的事本身、你猜的、已经记着的。拿不准就不要。多数时候一条都没有。

已经记着的：
{known}

用户说的：
{said}

只输出 JSON 数组，最多 {most} 条，没有就输出 []：
[{{"text": "一句话，40 字以内，像「用户提交代码前要先看过改动」这样写", "project": 只跟现在这个项目有关写 true，不然 false}}]"""


def own_words(text) -> str:
    """去掉引用的、贴的代码和围起来的资料。"""
    text = re.sub(r"```.*?(?:```|\Z)", " ", text, flags=re.S)
    text = re.sub(r"<([\w-]+)[^>]*>.*?</\1>", " ", text, flags=re.S)
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith(">")).strip()


def worth_asking(text) -> bool:
    return len(text) <= MAX_CHARS and bool(_LASTING.search(text))


def _alike(a, b) -> bool:
    a, b = (re.sub(r"[\W_]+|^用户", "", x.lower()) for x in (a, b))
    return a == b or min(len(a), len(b)) >= 6 and (a in b or b in a) or difflib.SequenceMatcher(None, a, b).ratio() > .8


def read_reply(text, known) -> list:
    """模型回的 → [(一句话, 是不是只跟项目有关)]。看不懂就是没有。"""
    m = re.search(r"\[.*\]", text or "", re.S)
    try:
        rows = json.loads(m[0]) if m else []
    except ValueError:
        return []
    got = []
    for r in rows if isinstance(rows, list) else []:
        said = " ".join(str(r.get("text") or "").split()) if isinstance(r, dict) else ""
        if 4 <= len(said) <= 120 and not any(_alike(said, k) for k in [*known, *(t for t, _p in got)]):
            got.append((said, r.get("project") is True))
    return got[:MOST]


def _last_words(sess) -> str:
    """这一轮用户说的话；这一轮模型自己记过了、说的不是真用户，是空串。"""
    from .memory import _extract_text_content
    from .task_state import is_verified_user_input
    for m in reversed(sess.chat_history or []):
        if any(c.get("name") in ("remember", "forget") for c in getattr(m, "tool_calls", None) or []):
            return ""
        if isinstance(m, HumanMessage) and is_verified_user_input(m):
            return "" if (m.additional_kwargs or {}).get("lingxi_command") else own_words(_extract_text_content(m))
    return ""


def look(sess) -> int:
    """看这一轮，挑出几条。会调一次模型，在后台线程里叫。"""
    from . import memory_store
    from . import session as _session
    from .memory import _extract_text_content
    from .models import MODEL_LIST, _create_llm
    said = _last_words(sess)
    if not worth_asking(said) or MODEL_LIST[sess.current_model_index][1] == "claude-code":
        return 0
    project = _session.project_of(sess)
    try:
        known = memory_store.everything(project)
    except memory_store.MemoryStoreError:
        return 0
    prompt = _ASK.format(known="\n".join(f"- {k}" for k in known[-60:]) or "（没有）", said=said, most=MOST)
    reply = _create_llm(sess.current_model_index, reasoning=False).invoke([SystemMessage(content="你只负责从用户的话里挑出值得长期记住的事实，输出 JSON。"), HumanMessage(content=prompt)])
    rows = read_reply(_extract_text_content(reply), known)
    return sum(memory_store.suggest(text, memory_store.scope_of(project) if only and project else memory_store.GLOBAL) for text, only in rows)


def after_run(ui, sess, ok) -> None:
    """一轮收尾时叫。值不值得问先在这里看，不值得就不起线程。"""
    from . import config, paths
    from . import session as _session
    if not (ok and config.AUTO_MEMORY) or sess.unattended or getattr(sess, "session_kind", "code") != "code" or not worth_asking(_last_words(sess)):
        return
    root = paths.get_data_dir()

    def work():
        paths.set_data_dir(root)
        _session.bind_thread(sess)
        try:
            n = look(sess)
            bridge = getattr(ui, "bridge", None)
            if n and bridge is not None:
                bridge.note.emit(f"有 {n} 条可能值得长期记住，在 设置 → 记忆 里等你点头")
        except Exception as e:                           # 顺手做的事，做不成就算了
            logger.info(f"没能看出有什么值得记的: {e}")
        finally:
            _session.unbind_thread()
            paths.set_data_dir(None)
    threading.Thread(target=work, daemon=True, name="auto-memory").start()
