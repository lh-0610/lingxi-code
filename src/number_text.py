"""一格数按它的数字格式显示成什么字，和 Excel 里看到的一样。

往 Word 里填表格的数要用它：直接拿存着的值，日期会变成 46027、金额会少了千分号和小数。真 Excel 的 .Text 逐个比过
（test_office_real.py）。认不全的写法（分数、只对个别地区有意义的）照「常规」显示，不猜。
"""
from __future__ import annotations

import datetime as _dt
import re
from decimal import ROUND_HALF_UP, Decimal

# 一段格式拆成记号。方括号要有 ] 收尾才算（第 5 组）；后面再没有 ] 的那个 [ 连同剩下的整截进第 8 组，交给不认方括号的 _LOOSE 接着拆。
# 那以后的 [ 都配不上，让每个都往后找一遍 ] 的话，一长串 [ 就按长度的平方变慢（re 跑的时候整个程序都停着）
_HEAD = r'"([^"]*)"|\\(.)|_(.)|\*(.)|'
_TAIL = r'|(General|AM/PM|A/P|上午/下午|E[+-]0+|y+|m+|d+|h+|s+(?:\.0+)?|a{3,}|[0#?]|[.,%@])|'
_TOKEN = re.compile(_HEAD + r'\[([^\]]*)\]' + _TAIL + r'([^\[])|(\[.*)', re.I | re.S)
_LOOSE = re.compile(_HEAD + r'(?!)()' + _TAIL + r'(.)', re.I | re.S)          # (?!)()：这一支永远配不上，只占住第 5 组的位置
_PIECE = re.compile(r'"[^"]*"|\\.|\[[^\]]*\]|;|[^\[]|(\[.*)', re.S)            # 分段用的，同样的办法：第 1 组是没有 ] 收尾的那一截
_PIECE_LOOSE = re.compile(r'"[^"]*"|\\.|;|.', re.S)
_WEEK, _WEEK_EN = "一二三四五六日", ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_MONTH_EN = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]


def sections(fmt: str) -> list:
    """分号隔开的几段；引号、反斜杠、方括号里的分号不算。"""
    out, now = [], ""
    for m in _PIECE.finditer(fmt):
        for piece in _PIECE_LOOSE.findall(m[1]) if m[1] else (m[0],):
            if piece == ";":
                out.append(now)
                now = ""
            else:
                now += piece
    return [*out, now]


def _tokens(section: str) -> list:
    """[(种类, 文字)]：text 原样的字、tag 方括号里的、code 有意义的记号。"""
    out, found = [], _TOKEN.findall(section)
    if found and found[-1][7]:                           # 没有 ] 收尾的那一截只会是最后一个
        found[-1:] = [(*t, "") for t in _LOOSE.findall(found[-1][7])]
    for quoted, escaped, gap, _fill, tag, code, other, _rest in found:
        if tag:
            if tag.startswith("$"):                      # [$¥-804]：货币符号 + 地区
                sign, _, place = tag[1:].partition("-")
                if sign:
                    out.append(("text", sign))
                tag = "$-" + place
            out.append(("tag", tag))
        elif code:
            out.append(("code", code))
        elif gap:
            out.append(("text", " "))
        elif quoted or escaped or other:
            out.append(("text", quoted or escaped or other))
    return out


# ── 中文数字 ──────────────────────────────────────────

_DIGITS = ("〇一二三四五六七八九", "零壹贰叁肆伍陆柒捌玖")
_UNITS = (("", "十", "百", "千"), ("", "拾", "佰", "仟"))


def chinese(n: int, capital: bool) -> str:
    """1234 → 一千二百三十四 / 壹仟贰佰叁拾肆。"""
    digits, units, zero = _DIGITS[capital], _UNITS[capital], "零" if capital else "〇"
    if n == 0:
        return zero
    if n >= 10 ** 16:
        return "".join(digits[int(d)] for d in str(n))
    out, gap = "", False
    for level, big in ((3, "万亿"), (2, "亿"), (1, "万"), (0, "")):
        part = n // 10000 ** level % 10000
        if not part:
            gap = gap or bool(out)
            if big == "亿" and out:                      # 一万亿零三：前面那段已经带着亿
                gap = True
            continue
        if out and (gap or part < 1000):
            out += zero
        text, seen = "", False
        for i in (3, 2, 1, 0):
            d = part // 10 ** i % 10
            if d:
                text += digits[d] + units[i]
                seen = True
            elif seen and part % 10 ** i:
                text += "" if text.endswith(zero) else zero
        if big == "万亿" and n // 10 ** 8 % 10000:       # 一万二千亿：亿只写一次
            big = "万"
        out, gap = out + text + big, False
    return out


def amount(value) -> str:
    """人民币大写：1234.5 → 壹仟贰佰叁拾肆元伍角整。"""
    cents = int((Decimal(repr(value)) if isinstance(value, float) else Decimal(value)).quantize(Decimal("0.01"), ROUND_HALF_UP) * 100)
    sign, cents = "负" if cents < 0 else "", abs(cents)
    yuan, jiao, fen = cents // 100, cents // 10 % 10, cents % 10
    if yuan >= 10 ** 16:
        raise ValueError("金额太大，写不成大写")
    out = chinese(yuan, True) + "元" if yuan or not cents else ""
    if jiao:
        out += _DIGITS[1][jiao] + "角"
    elif fen and yuan:
        out += "零"
    out += _DIGITS[1][fen] + "分" if fen else "整"
    return sign + out


# ── 数字 ──────────────────────────────────────────────

def general(value) -> str:
    """「常规」：整数全写出来，小数最多 10 位有效数字上下，和格子够宽时看到的一样。"""
    if isinstance(value, int) or float(value).is_integer() and abs(value) < 1e15:
        return str(int(value))
    if not 1e-9 <= abs(value) < 1e11:
        mantissa, _, power = f"{value:.5E}".partition("E")
        return f"{mantissa.rstrip('0').rstrip('.')}E{power[0]}{power[1:].zfill(2)}"
    whole = len(str(int(abs(value))))
    text = f"{Decimal(repr(value)).quantize(Decimal(1).scaleb(-max(0, 10 - whole)), ROUND_HALF_UP):f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _number(value, tokens) -> str:
    """一段里有 0 # ? 的：把数字一位一位放进去，中间的字留在原位。"""
    codes = [t for kind, t in tokens if kind == "code"]
    if any(c.lower() == "general" for c in codes):
        capital = next((tag for kind, tag in tokens if kind == "tag" and tag.upper().startswith("DBNUM")), "")
        inside = general(value)
        if capital and "E" not in inside:
            left, _, right = inside.partition(".")
            inside = chinese(int(left), capital[-1] == "2") + ("." + "".join(_DIGITS[capital[-1] == "2"][int(d)] for d in right) if right else "")
        return "".join(inside if kind == "code" and t.lower() == "general" else t if kind != "tag" else "" for kind, t in tokens)
    slots = [i for i, (kind, t) in enumerate(tokens) if kind == "code" and t in "0#?"]
    if not slots:
        return "".join(t for kind, t in tokens if kind != "tag")
    power = next((i for i, (kind, t) in enumerate(tokens) if kind == "code" and t[0] in "Ee"), None)
    dot = next((i for i, (kind, t) in enumerate(tokens) if kind == "code" and t == "."), None)
    ends = min(x for x in (dot, power, len(tokens)) if x is not None)
    whole = [i for i in slots if i < ends]
    after = [i for i in slots if dot is not None and dot < i and (power is None or i < power)]
    number = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
    commas = [i for i, (kind, t) in enumerate(tokens) if kind == "code" and t == ","]
    last = max(slots if power is None else [*whole, *after])
    number = number.scaleb(2 * codes.count("%") - 3 * sum(1 for i in commas if i > last or whole and dot is not None and whole[-1] < i < dot))
    grouped = any(whole and whole[0] < i < whole[-1] for i in commas)
    exponent = 0
    if power is not None and number:
        step = max(len(whole), 1)                        # ##0.0E+0：指数是 3 的倍数
        exponent = number.adjusted() // step * step
        number = number.scaleb(-exponent)
        if number.quantize(Decimal(1).scaleb(-len(after)), ROUND_HALF_UP) >= 10 ** step:
            exponent, number = exponent + step, number.scaleb(-step)
    digits = f"{number.quantize(Decimal(1).scaleb(-len(after)), ROUND_HALF_UP):f}"
    left, _, right = digits.partition(".")
    left = "" if left == "0" else left
    put = {}
    for n, i in enumerate(reversed(whole)):              # 从个位往左放，最左边的位置收下剩下的全部
        rest = left[:len(left) - n] if n < len(left) else ""
        d = (rest if i == whole[0] else rest[-1:]) or {"0": "0", "#": "", "?": " "}[tokens[i][1]]
        if grouped:
            if i == whole[0] and len(d) > 1:
                d = "".join(ch + ("," if (len(d) - 1 - k + n) % 3 == 0 and (len(d) - 1 - k + n) else "") for k, ch in enumerate(d))
            elif d.strip() and n and n % 3 == 0:
                d += ","
        put[i] = d
    keep = len(right.rstrip("0"))
    for n, i in enumerate(after):
        put[i] = right[n] if n < keep or tokens[i][1] == "0" else {"#": "", "?": " "}[tokens[i][1]]
        if tokens[i][1] == "0":                          # 0.0#0 这种少见的写法：后面有 0，前面的 # 也得写
            for k in after[:n]:
                put[k] = right[after.index(k)]
    out = ""
    for i, (kind, t) in enumerate(tokens):
        if kind == "text":
            out += t
        elif i in put:
            out += put[i]
        elif kind == "code" and i == power:
            out += f"E{'-' if exponent < 0 else '+' if t[1] == '+' else ''}{abs(exponent):0{len(t) - 2}d}"
        elif kind == "code" and t in ".%":
            out += t
        elif kind == "code" and t not in ",@" and i not in slots:
            out += t
    return out


# ── 日期 ──────────────────────────────────────────────

def is_date(fmt: str) -> bool:
    return any(kind == "code" and re.fullmatch(r"y+|m+|d+|h+|s+(\.0+)?|a{3,}", t, re.I) or kind == "tag" and re.fullmatch(r"h+|m+|s+", t, re.I)
               for part in sections(fmt)[:1] for kind, t in _tokens(part))


def _date(value, tokens) -> str:
    if isinstance(value, _dt.timedelta):
        total = value.total_seconds()
        moment = _dt.datetime(1899, 12, 30) + value
    else:
        if isinstance(value, _dt.time):
            value = _dt.datetime.combine(_dt.date(1900, 1, 1), value)
        elif not isinstance(value, _dt.datetime):
            value = _dt.datetime.combine(value, _dt.time())
        moment, total = value, (value - _dt.datetime(1899, 12, 30)).total_seconds()
    decimals = max((len(t.partition(".")[2]) for kind, t in tokens if kind == "code" and t[0] in "sS"), default=0)
    if not decimals and moment.microsecond >= 500_000:
        moment += _dt.timedelta(seconds=1)
    half = any(kind == "code" and t.upper() in ("AM/PM", "A/P", "上午/下午") for kind, t in tokens)
    tags = [t.upper() for kind, t in tokens if kind == "tag"]
    in_chinese = any(t.startswith("$-") and t.endswith("804") for t in tags)
    capital = next((t[-1] == "2" for t in tags if t in ("DBNUM1", "DBNUM2")), None)

    def count(n, wide):
        return f"{n:0{wide}d}" if capital is None else re.sub("^一十", "十", chinese(n, capital))         # 十二月，不是一十二月
    marks = [(i, t.lower()) for i, (kind, t) in enumerate(tokens) if kind == "code" and t[0].lower() in "ymdhs" or kind == "tag" and re.fullmatch(r"h+|m+|s+", t, re.I)]
    minutes = {i for n, (i, t) in enumerate(marks) if t[0] == "m" and len(t) <= 2 and (n and marks[n - 1][1][0] == "h" or n + 1 < len(marks) and marks[n + 1][1][0] == "s")}
    out = ""
    for i, (kind, t) in enumerate(tokens):
        low = t.lower()
        if kind == "text":
            out += t
        elif kind == "tag":
            if re.fullmatch(r"h+|m+|s+", low):
                out += f"{int(total // {'h': 3600, 'm': 60, 's': 1}[low[0]]):0{len(low)}d}"
        elif low[0] == "y":
            year = f"{moment.year:04d}" if len(low) > 2 else f"{moment.year % 100:02d}"
            out += year if capital is None else "".join(_DIGITS[capital][int(d)] for d in year)
        elif i in minutes:
            out += count(moment.minute, len(low))
        elif low[0] == "m" and low != "am/pm":
            name = _MONTH_EN[moment.month - 1]
            out += count(moment.month, len(low)) if len(low) <= 2 else (chinese(moment.month, False) + "月" if in_chinese else name[:3] if len(low) == 3 else name if len(low) == 4 else name[0])
        elif low[0] == "d":
            name = _WEEK_EN[moment.weekday()]
            zh = _WEEK[moment.weekday()]
            out += count(moment.day, len(low)) if len(low) <= 2 else (("周" if len(low) == 3 else "星期") + zh if in_chinese else name[:3] if len(low) == 3 else name)
        elif low.startswith("aaa"):
            out += ("星期" if len(low) > 3 else "") + _WEEK[moment.weekday()]
        elif low[0] == "h":
            out += count((moment.hour - 1) % 12 + 1 if half else moment.hour, len(low))
        elif low[0] == "s":
            size = len(low.partition(".")[0])
            out += f"{moment.second:0{size}d}" + (f".{moment.microsecond:06d}"[:decimals + 1] if decimals else "")
        elif low == "am/pm":
            out += "AM" if moment.hour < 12 else "PM"
        elif low == "a/p":
            out += "A" if moment.hour < 12 else "P"
        elif low == "上午/下午":
            out += "上午" if moment.hour < 12 else "下午"
        elif low != "@":
            out += t
    return out


# ── 入口 ──────────────────────────────────────────────

_CONDITION = re.compile(r"(<=|>=|<>|<|>|=)(-?\d+(?:\.\d+)?)$")
_TESTS = {"<": float.__lt__, "<=": float.__le__, ">": float.__gt__, ">=": float.__ge__, "=": float.__eq__, "<>": float.__ne__}


def _local(fmt: str) -> str:
    """跟着系统走的几种日期：文件里存的是英文写法，中文 Excel 显示的是另一回事（2026-12-26 问真 Excel 抄的）。
    直接敲一个 2026/1/5，存的就是 mm-dd-yy 这种；照字面写成「01-05-26」没人看得懂是哪年。"""
    if fmt.upper().startswith("[$-F800]"):
        return 'yyyy"年"m"月"d"日"'
    if fmt.upper().startswith("[$-F400]"):
        return "h:mm:ss"
    return {"mm-dd-yy": "yyyy/m/d", "m/d/yy h:mm": "yyyy/m/d h:mm"}.get(fmt.lower(), fmt)


def show(value, fmt: str = "General") -> str:
    fmt = _local(fmt or "General")
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    parts = sections(fmt)
    if isinstance(value, str):
        part = parts[3] if len(parts) > 3 else next((p for p in parts if any(t == ("code", "@") for t in _tokens(p))), "")
        return "".join(value if t == ("code", "@") else t[1] if t[0] == "text" else "" for t in _tokens(part)) if part else value
    if isinstance(value, (_dt.date, _dt.time, _dt.timedelta)):
        if not is_date(fmt):
            fmt = "yyyy-mm-dd" if isinstance(value, _dt.date) else "h:mm:ss"
            parts = [fmt]
        return _date(value, _tokens(parts[0]))
    if any(t == ("code", "@") for t in _tokens(parts[0])):
        return general(value)
    x, tests = float(value), [_CONDITION.match(tag) for tag in (next((t for k, t in _tokens(p) if k == "tag" and _CONDITION.match(t)), "") for p in parts[:2])]
    if tests[0]:
        first = _TESTS[tests[0][1]](x, float(tests[0][2]))
        second = len(tests) > 1 and tests[1] and _TESTS[tests[1][1]](x, float(tests[1][2]))
        n = 0 if first else 1 if len(parts) > 1 and (second or not tests[1]) else min(2, len(parts) - 1)
        signed = x < 0
    else:
        n = 0 if len(parts) == 1 or x > 0 else 1 if x < 0 else min(2, len(parts) - 1) if len(parts) > 2 else 0
        signed = x < 0 and n == 0
    if re.search(r"[0#?] ?/ ?[0#?\d]", parts[n]):
        return general(value)
    text = _number(abs(value), _tokens(parts[n]))
    if signed and set(text).isdisjoint("123456789一二三四五六七八九壹贰叁肆伍陆柒捌玖"):         # 舍入成 0 的负数不带负号
        return text
    return "-" + text if signed else text
