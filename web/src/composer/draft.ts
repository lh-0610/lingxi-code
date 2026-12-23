/** 输入框里的字怎么改：纯函数，不碰页面。 */

/** Python 要把草稿改成 text，它以为原文是 was。消息在路上时用户可能又接着打了几个字：
    那几个字留在新内容后面，光标跟着走。对不上（中间改过）就按 Python 的来。 */
export function replaced(now: string, caret: number, text: string, was: string) {
  const typed = now.startsWith(was) ? now.slice(was.length) : '';
  return { text: text + typed, caret: text.length + Math.max(0, Math.min(typed.length, caret - was.length)) };
}

/** 贴进来的一整块（文件内容、路径）：前面不在行首就先换行，和前面的话分开。 */
export function asBlock(before: string, text: string) {
  return before && !before.endsWith('\n') ? '\n' + text : text;
}
