/** 选中文字浮出「引用 · 复制」。滚动、点别处、按 Esc 就收。 */
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { send } from '../shared/bridge';
import { Button } from '../shared/ui';

/** 消息区里选中的文字。输入框里选中的不算：浏览器的选区里也有它。 */
export function picked() {
  const s = getSelection();
  return s && document.getElementById('col')?.contains(s.anchorNode) ? s.toString().trim() : '';
}
let hide = () => {};
export const hideBar = () => hide();

export function SelectionBar() {
  const [at, setAt] = useState<{ x: number; y: number; text: string } | null>(null);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    hide = () => setAt(null);
    const outside = (e: Event) => !ref.current?.contains(e.target as globalThis.Node);
    const down = (e: MouseEvent) => { if (outside(e)) hide(); };
    // 等浏览器自己处理完这次松开（选区定下来）再看
    const up = (e: MouseEvent) => {
      if (e.button === 0 && outside(e)) setTimeout(() => { const text = picked(); setAt(text ? { x: e.clientX, y: e.clientY, text } : null); });
    };
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') hide(); };
    addEventListener('mousedown', down);
    addEventListener('mouseup', up);
    addEventListener('keydown', key);
    return () => { removeEventListener('mousedown', down); removeEventListener('mouseup', up); removeEventListener('keydown', key); hide = () => {}; };
  }, []);
  useLayoutEffect(() => {
    const bar = ref.current;
    if (!bar || !at) return;
    const { offsetWidth: w, offsetHeight: h } = bar;
    const room = bar.closest('#chat')?.getBoundingClientRect() ?? { left: 0, right: innerWidth, top: 0 };      // 别伸到 Qt 面板底下去
    bar.style.left = `${Math.max(room.left + 4, Math.min(at.x - w / 2, room.right - w - 4))}px`;
    bar.style.top = `${at.y - h - 10 > room.top + 4 ? at.y - h - 10 : at.y + 14}px`;
  }, [at]);
  if (!at) return null;
  return (
    <div id="bar" ref={ref} onMouseDown={e => e.preventDefault()}>
      <Button cls="" onClick={() => { send({ t: 'quote', text: at.text }); hide(); getSelection()?.removeAllRanges(); }}>引用</Button>
      <Button cls="" onClick={() => { send({ t: 'copy', text: at.text }); hide(); }}>复制</Button>
    </div>
  );
}
