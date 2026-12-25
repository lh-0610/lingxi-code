"""界面字体的唯一来源。

界面文字用 Segoe UI Variable（Windows 11 自带，Windows 10 退到 Segoe UI）配微软雅黑 UI 显示中文；
代码、命令、路径用 Cascadia Mono，没有时退到 Consolas。等宽字体后面必须显式跟上微软雅黑 UI——
不写的话中文会回退到宋体。

字号只有五档（12 元信息 / 13 界面默认 / 14 正文 / 16 小标题 / 20 大标题），字重只用 400 和 600。
"""
from __future__ import annotations

UI_FAMILIES = ["Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI"]
MONO_FAMILIES = ["Cascadia Mono", "Consolas", "Microsoft YaHei UI"]

# QSS 和内联 HTML 里的 font-family 值。用单引号，嵌进 style="…" 属性也不会提前截断。
UI_CSS = ", ".join(f"'{f}'" for f in UI_FAMILIES) + ", sans-serif"
MONO_CSS = ", ".join(f"'{f}'" for f in MONO_FAMILIES) + ", monospace"


