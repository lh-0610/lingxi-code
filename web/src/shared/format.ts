export function secs(value: number): string {
  const s = Math.max(0, Math.floor(value));
  if (s < 60) return `${s} 秒`;
  const m = Math.floor(s / 60);
  const two = (n: number) => String(n).padStart(2, '0');
  return m < 60 ? `${m} 分 ${two(s % 60)} 秒` : `${Math.floor(m / 60)} 小时 ${two(m % 60)} 分`;
}

export interface Token { cls: string; text: string }

/** 工具参数着色：键 / 字符串 / 数字。 */
export function jsonTokens(text: string): Token[] {
  const out: Token[] = [];
  for (const m of text.matchAll(/"(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?|[^"\d-]+|./gs)) {
    const t = m[0];
    const after = text.slice(m.index + t.length, m.index + t.length + 8);
    const cls = t[0] === '"' && t.length > 1 ? (/^\s*:/.test(after) ? 'j-key' : 'j-str') : /^-?\d/.test(t) ? 'j-num' : '';
    out.push({ cls, text: t });
  }
  return out;
}
