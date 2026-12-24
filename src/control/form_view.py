"""一张表单发给网页时长什么样、网页交上来的怎么收。设置窗口和三个编辑框（自定义模型、命令、钩子）共用。不碰 Qt。

字段就是一个字典（样子见 ui/web_protocol.py 的 FormField）。规矩：
- **已经存着的密钥不发给网页**：只说填过没有和末四位；没动过的网页不交，照旧留着；交上来空的是真的要清掉。
- **交上来的一律重查**（`take`）：只收这张表单上有的、能改的那几项，类型和取值不对就整份不收。
"""

MAX_TEXT, MAX_LINES = 4000, 100_000
TAIL_FROM = 12               # 这么长以上才给看末四位：短的给四个字就等于给了一大半


class Refused(ValueError):
    """不收：原因可以直接给用户看。"""


FOREIGN = "交上来的内容对不上这张表单，没有保存。"


def text(key, label, value="", hint="", **more) -> dict:
    return {"key": key, "kind": "text", "label": label, "value": value, "hint": hint, **more}


def lines(key, label, value="", hint="", height=70, **more) -> dict:
    return {**text(key, label, value, hint, **more), "kind": "lines", "height": height}


def secret(key, label, current="", hint="") -> dict:
    """current 是现在存着的，只拿来算末四位。"""
    return {**text(key, label, "", hint), "kind": "secret", "filled": bool(current), "tail": current[-4:] if len(current) >= TAIL_FROM else ""}


def tick(key, label, on) -> dict:
    return {"key": key, "kind": "bool", "label": label, "on": bool(on)}


def pick(key, label, value, options, kind="pick", **more) -> dict:
    """options：[(显示的字, 值)]。kind：pick 下拉框，parts 并排几块选一块。"""
    return {"key": key, "kind": kind, "label": label, "value": value, "options": [{"text": t, "value": v, "enabled": True} for t, v in options], **more}


def take(fields: list, values) -> dict:
    """网页交上来的 {项: 值}，对着这张表单查一遍。抛 Refused 就是整份不收。"""
    known = {f["key"]: f for f in fields}
    if not isinstance(values, dict) or not values.keys() <= known.keys():
        raise Refused(FOREIGN)
    for key, value in values.items():
        f = known[key]
        kind = f["kind"]
        if kind == "bool":
            fine = isinstance(value, bool)
        elif not isinstance(value, str):
            fine = False
        elif kind in ("pick", "parts"):
            fine = any(o["value"] == value and o["enabled"] for o in f["options"])
        else:
            if len(value) > (MAX_LINES if kind == "lines" else MAX_TEXT):
                raise Refused(f"「{f['label']}」太长了，没有保存。")
            fine = _writable(value, kind == "lines")
        if not fine:
            raise Refused(FOREIGN)
    return values


def _writable(value, many) -> bool:
    """存得进文件：单行的里面没有换行，没有别的控制字符，没有落单的半个字符（写盘时会报错）。"""
    allowed = "\t\n\r" if many else "\t"
    if any(ord(c) < 32 and c not in allowed for c in value):
        return False
    try:
        value.encode()
        return True
    except UnicodeEncodeError:
        return False


def filled(fields: list, values: dict) -> dict:
    """没交上来的（没动过的）照表单上原来的补齐。密钥不补：表单上没有它。"""
    was = {f["key"]: f["on"] if f["kind"] == "bool" else f["value"] for f in fields if f["kind"] != "secret"}
    return {**was, **values}
