"""看视频：按时间抽几帧拼成一张图，每格标着几分几秒（electron/frames.ts 抽，借浏览器的解码器，不用装 ffmpeg）。

给 read_image 用：录屏里哪一步出错、动画卡在哪。只看画面，听不到声音。先看整段的大概，再挑一段细看，
比把整个视频塞给模型省得多，也不挑模型支不支持视频。
"""
import os
import re

KINDS = frozenset((".mp4", ".webm", ".mov", ".m4v", ".mkv"))
COUNT, WIDE, SECONDS = 12, 1680, 90


class FrameError(Exception):
    """抽不出来，说明直接给模型看。"""


def _seconds(text) -> float:
    """1:02:03.5、02:03、7.5 → 秒。"""
    parts = text.strip().replace("：", ":").split(":")
    if len(parts) > 3 or not all(re.fullmatch(r"\d+(?:\.\d+)?", p) for p in parts):
        raise ValueError(text)
    total = 0.0
    for p in parts:
        total = total * 60 + float(p)
    return total


def span(text) -> tuple[float, float]:
    """「0:05-0:20」→ (5, 20)；空着是整段 (0, 0)；只写一个时间就看它前后一秒。"""
    text = str(text or "").strip().replace("～", "-").replace("~", "-").replace("—", "-")
    if not text:
        return 0.0, 0.0
    first, dash, last = text.partition("-")
    try:
        start = _seconds(first)
        end = _seconds(last) if last.strip() else 0.0
    except ValueError:
        raise FrameError(f"看哪一段写不对：{text!r}。写成 0:05-0:20 这样") from None
    if not dash:
        return max(0.0, start - 1), start + 1
    if end and end <= start:
        raise FrameError(f"看哪一段写反了：{text!r}")
    return start, end


def clock(t) -> str:
    t = round(t, 1)                          # 先四舍五入再拆：59.97 秒是 1:00.0，不是 0:60.0
    return f"{int(t // 60)}:{t % 60:04.1f}"


def sheet(path, part="") -> tuple[bytes, str]:
    """(拼图的 jpeg, 一句说明)。抽不出来抛 FrameError。"""
    from . import electron_app, pdf_web, state
    start, end = span(part)
    outside = getattr(pdf_web.outside, "frames", None) or electron_app.frames
    got = outside(os.path.abspath(path), start, end, COUNT, WIDE, SECONDS, lambda: state.stop_flag)
    if got is None:
        raise FrameError("用户停止了")
    if got.get("error"):
        raise FrameError(got["error"])
    times = got["times"]
    return got["jpeg"], (f"视频一共 {clock(got['duration'])}，画面 {got['width']}×{got['height']}。这是从 {clock(times[0])} 到 {clock(times[-1])} 均匀抽的 {len(times)} 帧，"
                         "按时间从左到右、从上到下，左上角是时间。两帧之间发生了什么看不到；要细看哪一段，用 pages 写时间段再看，如 \"0:05-0:08\"。听不到声音。")
