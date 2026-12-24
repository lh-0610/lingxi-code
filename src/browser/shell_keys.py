"""按键名字 → 浏览器内核要的样子（外壳用，不碰 Qt）。认哪些名字和 page.parse_key 一样，test_shell_browser 守着。"""

_NAMED = {                       # 名字（小写）→ (KeyboardEvent.key, code, Windows 键码, 打出来的字)
    "escape": ("Escape", "Escape", 27, ""), "enter": ("Enter", "Enter", 13, "\r"), "tab": ("Tab", "Tab", 9, ""),
    "space": (" ", "Space", 32, " "), "backspace": ("Backspace", "Backspace", 8, ""), "delete": ("Delete", "Delete", 46, ""),
    "insert": ("Insert", "Insert", 45, ""), "home": ("Home", "Home", 36, ""), "end": ("End", "End", 35, ""),
    "pageup": ("PageUp", "PageUp", 33, ""), "pagedown": ("PageDown", "PageDown", 34, ""),
    "arrowup": ("ArrowUp", "ArrowUp", 38, ""), "arrowdown": ("ArrowDown", "ArrowDown", 40, ""),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37, ""), "arrowright": ("ArrowRight", "ArrowRight", 39, ""),
}
_ALSO = {"esc": "escape", "return": "enter", "spacebar": "space", "del": "delete", "up": "arrowup", "down": "arrowdown",
         "left": "arrowleft", "right": "arrowright"}
_MODS = {"control": "Control", "ctrl": "Control", "shift": "Shift", "alt": "Alt", "meta": "Meta", "cmd": "Meta"}
# 标点在美式键盘的哪个键上：(不按 Shift, 按 Shift, code, 键码)
_MARKS = [(";", ":", "Semicolon", 186), ("=", "+", "Equal", 187), (",", "<", "Comma", 188), ("-", "_", "Minus", 189),
          (".", ">", "Period", 190), ("/", "?", "Slash", 191), ("`", "~", "Backquote", 192), ("[", "{", "BracketLeft", 219),
          ("\\", "|", "Backslash", 220), ("]", "}", "BracketRight", 221), ("'", '"', "Quote", 222)]
_CODES = {ch: (code, vk) for low, high, code, vk in _MARKS for ch in (low, high)}
_CODES |= {ch: (f"Digit{n}", 48 + n) for n, ch in enumerate(")!@#$%^&*(")}


def parse(spec: str) -> dict | None:
    """「Escape」「a」「Control+a」「Shift+Tab」→ {key, code, vk, text, mods}；认不出返回 None。"""
    parts = [p.strip() for p in (spec or "").replace(" + ", "+").split("+")]
    if not parts[-1]:
        if (spec or "").strip() != "+":
            return None
        parts = ["+"]
    *names, name = parts
    mods = [_MODS.get(m.lower()) for m in names]
    if None in mods:
        return None
    low = _ALSO.get(name.lower(), name.lower())
    if low in _NAMED:
        key, code, vk, text = _NAMED[low]
    elif low[:1] == "f" and low[1:].isascii() and low[1:].isdigit() and 1 <= int(low[1:]) <= 12:
        key = code = low.upper()
        vk, text = 111 + int(low[1:]), ""
    elif len(name) == 1:
        key = text = name.upper() if "Shift" in mods else name
        up = name.upper()
        if up.isascii() and up.isalpha():
            code, vk = f"Key{up}", ord(up)
        elif name.isascii() and name.isdigit():
            code, vk = f"Digit{name}", ord(name)
        else:
            code, vk = _CODES.get(name, ("", 0))
    else:
        return None
    if set(mods) & {"Control", "Alt", "Meta"}:
        text = ""                # 按着这几个时是快捷键，不打字
    return {"key": key, "code": code, "vk": vk, "text": text, "mods": mods}
