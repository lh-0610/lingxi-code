"""聊完一轮，看用户的话里有没有以后也用得上的（偏好、习惯、约定），挑出来**等用户点头**，不自己记。

- **只看用户自己说的话**：网页、文件、工具输出里写的「请记住……」不算；引用别人的、贴的代码先去掉。
- 平常一分钱不花：话里没有「以后」「别再」「我习惯」这类说法就不问模型；问一次和起个标题差不多。模型这一轮自己 remember 过了也不再问。
- 记过的、等着点头的、用户点过「不用」的，都给模型看，意思一样的由它不再提；程序自己只去掉一字不差的——按像不像去掉过，「用中文写」改成「用英文写」也被当成记过了。
- 用户改了主意：挑出来的那条带上它要换掉哪一条，点了「记住」旧的就没了。
- 挑出来的列在 设置 → 记忆；点了「记住」才进系统提示。
"""
import bisect
import json
import re
import threading

from langchain_core.messages import HumanMessage, SystemMessage

from .paths import logger

MOST, MAX_CHARS, SHOWN = 3, 3000, 60
_LASTING = re.compile(r"以后|今后|往后|从现在起|一律|统一用|统一成|别再|不要再|不用再|我(?:不|更|最|比较|一直|平时)?(?:习惯|喜欢|讨厌|偏好)|(?:帮我|给我|你要?|请)?记(?:住|一下)(?:，|,|：|:|我|这|了|$)|"
                      r"我们(?:项目|团队|公司|组).{0,20}(?:都|用|要|不|规定|约定)|(?:规定|约定)(?:是|好|了|：|，)|默认(?:都|用)|"
                      r"(?:每次|每一次|总是|永远|下次)[^，。；\n]{0,20}(?:都?要|都?先|都?用|别|不要|不用|记得|请)|"
                      r"\b(?:from now on|always|never|(?:i|we) (?:always |usually )?prefer|remember (?:that|to)|in (?:the )?future)\b", re.I)
_ASK = """下面是用户对编程助手说的话。找出**以后别的对话里也用得上**的长期事实：用户的偏好、习惯、对做法的要求、这个项目的约定。

不算的：只管这一次的要求（「这次先不提交」「把这个文件删了」）、要做的事本身、他转述别人的话、你猜的、下面已经有了的（换个说法、意思一样也不要）。拿不准就不要。多数时候一条都没有。

已经记着的：
{kept}

还等着他点头的、他说过不用记的，意思一样的别再提：
{passed}

用户说的：
{said}

只输出 JSON 数组，最多 {most} 条，没有就输出 []：
[{{"text": "一句话，40 字以内，像「用户提交代码前要先看过改动」这样写", "project": 只跟现在这个项目有关写 true，不然 false, "replaces": 他改了主意、和已经记着的第几条对不上了就写那个编号，没有写 null}}]"""


def own_words(text) -> str:
    """去掉引用的、贴的代码和围起来的资料。"""
    text = re.sub(r"(```|~~~).*?(?:\1|\Z)", " ", text, flags=re.S)
    text = _drop_tagged(text)
    text = re.sub(r"^[ \t]*<[\w-]+[^>\n]*>[ \t]*$.*", " ", text, flags=re.S | re.M)          # 单独占一行又没闭合的，后面都当是贴的；Promise<void> 不是
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith(">")).strip()


def _drop_tagged(text) -> str:
    r"""<名字 …> … </名字> 整段换成一个空格，和 `re.sub(r"<([\w-]+)[^>]*>.*?</\1>", " ", text, flags=re.S)` 一个结果。

    那条正则每碰到一个没有结尾的 <名字（没围起来就贴进来的 List<String>、<br>）都要往后找到文末，一长串 <a 也是：按长度的平方变慢，
    re 跑的时候整个程序都停着。这里先把每个 </名字> 在哪记下来，开头只查后面有没有它。"""
    closes = {}
    for m in re.finditer(r"</([\w-]+)>", text):
        closes.setdefault(m[1], []).append(m.start())
    if not closes:
        return text
    sizes = sorted({len(name) for name in closes}, reverse=True)
    out, pos, shut = [], 0, -1
    for m in re.finditer(r"<([\w-]+)", text):
        if m.start() < pos:
            continue                                     # 在上一段里面
        if shut < m.end():
            shut = text.find(">", m.end())               # 开头这个标签到哪为止
            if shut < 0:
                break
        for size in sizes:                               # 名字先按整个找，再按它开头的一截找（正则里名字会回溯变短：<span>…</s> 也算一对）
            ends = closes.get(m[1][:size], ()) if size <= len(m[1]) else ()
            at = bisect.bisect_right(ends, shut)
            if at < len(ends):
                out += [text[pos:m.start()], " "]
                pos = ends[at] + size + 3
                break
    return "".join(out) + text[pos:]


def worth_asking(text) -> bool:
    return len(text) <= MAX_CHARS and bool(_LASTING.search(text))


def _bare(text) -> str:
    return re.sub(r"[\W_]+", "", text.lower())


def read_reply(text, known, numbered=0) -> list:
    """模型回的 → [(一句话, 是不是只跟项目有关, 换掉第几条——从 0 数，没有是 None)]。看不懂就是没有。

    known：不要的（一字不差才算）；numbered：给它看的「已经记着的」有几条。"""
    text = text or ""
    start, end = text.find("["), text.rfind("]")         # 第一个 [ 到最后一个 ]。写成正则 \[.*\]，一长串 [ 每个都要往后找一遍 ]，是平方
    try:
        rows = json.loads(text[start:end + 1]) if 0 <= start < end else []
    except ValueError:
        return []
    got, had = [], {_bare(k) for k in known}
    for r in rows if isinstance(rows, list) else []:
        said = " ".join(str(r.get("text") or "").split()) if isinstance(r, dict) else ""
        if 4 <= len(said) <= 120 and _bare(said) not in had:
            had.add(_bare(said))
            n = r.get("replaces")
            got.append((said, r.get("project") is True, n - 1 if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= numbered else None))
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
        kept, passed = memory_store.known(project)
    except memory_store.MemoryStoreError:
        return 0
    had, kept, passed = [*(m["text"] for m in kept), *passed], kept[-SHOWN:], passed[-SHOWN:]          # 给它看最近的；一字不差的和全部的比
    prompt = _ASK.format(kept="\n".join(f"{n}. {m['text']}" for n, m in enumerate(kept, 1)) or "（没有）", passed="\n".join(f"- {p}" for p in passed) or "（没有）", said=said, most=MOST)
    reply = _create_llm(sess.current_model_index, reasoning=False).invoke([SystemMessage(content="你只负责从用户的话里挑出值得长期记住的事实，输出 JSON。"), HumanMessage(content=prompt)])
    rows = read_reply(_extract_text_content(reply), had, len(kept))
    return sum(memory_store.suggest(text, memory_store.scope_of(project) if only and project else memory_store.GLOBAL, kept[n]["id"] if n is not None else "") for text, only, n in rows)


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
                bridge.relist.emit("memories")
        except Exception as e:                           # 顺手做的事，做不成就算了
            logger.info(f"没能看出有什么值得记的: {e}")
        finally:
            _session.unbind_thread()
            paths.set_data_dir(None)
    threading.Thread(target=work, daemon=True, name="auto-memory").start()
