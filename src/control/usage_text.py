"""底栏那行 Token 用量的文字。"""
from .. import models


def context_window_of(sess) -> int:
    """这个会话所选模型的上下文窗口大小（token）。取不到返回 0。"""
    try:
        _, mtype, model_id, _ = models.MODEL_LIST[sess.current_model_index]
        return models.context_window_for(mtype, model_id)
    except Exception:
        return 0


def _short(n):
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1000:
        return f"{n / 1000:.1f}K"
    return str(int(n))


def _short_window(n):
    if n >= 1_000_000:
        return f"{n / 1_000_000:.0f}M"
    if n >= 1000:
        return f"{n / 1000:.0f}K"
    return str(int(n))


def token_usage_text(session_usage, round_usage, window) -> tuple[str, str]:
    """返回 (底栏文字, 悬停说明)，格式「已用 {累计} · 上下文 {占用}/{窗口}·{级别}」。

    - 已用 = 本会话累计 token（input+输出的总和，session_usage['total']）——"这会话共花了多少"。
    - 上下文 = 本轮输入 token（≈ 当前上下文占用，整段发出去的历史）/ 模型窗口 + 充裕/适中/紧张。
      切会话/刚启动时拿不到本轮 input，只显示「已用」，不瞎报占用。"""
    inp = session_usage.get('input', 0)
    out = session_usage.get('output', 0)
    total = session_usage.get('total', 0) or (inp + out)
    occ = round_usage.get('input', 0)           # 当前上下文占用（仅本轮可得）
    parts = [f"Token 已用 {_short(total)}"]
    tip = f"本会话累计：输入 {_short(inp)} · 输出 {_short(out)} · 总计 {_short(total)}"
    if occ > 0 and window > 0:
        ratio = occ / window
        level = "充裕" if ratio < 0.5 else ("适中" if ratio < 0.8 else "紧张")
        parts.append(f"上下文 {_short(occ)}/{_short_window(window)}·{level}")
        tip += f"\n当前上下文占用：约 {_short(occ)} / 窗口 {_short_window(window)}"
    return "  ·  ".join(parts), tip
