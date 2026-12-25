/** 选中消息里的字，旁边浮出一个小框：引用的那一段、一个写回复的小输入框、「加入」「复制」。

    直接打字就写在小框里，回车加成引用卡（不写就是纯引用），可以接着选下一段。键盘一露出来就给它：输入法只在能打字的地方才开，
    等按下第一个键再切过去，中文的第一个字母会直接成了英文（见 panels/held.ts）。键盘走了浏览器的选中就没了，选中的样子自己画（CSS 高亮）。
    滚动、点别处、按 Esc 就收；已经写了字的只有 Esc 能收，不会白写。 */
import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react';
import { quotesFull } from '../composer/app';
import * as editor from '../composer/editor';
import { send } from '../shared/bridge';
import { Button } from '../shared/ui';

/** 消息区里选中的文字。输入框里选中的不算：浏览器的选区里也有它。 */
export function picked() {
  const s = getSelection();
  return s && document.getElementById('col')?.contains(s.anchorNode) ? s.toString().trim() : '';
}
let hide = (_sure?: boolean) => {};
/** sure：写了字也收（换了会话，那段话已经不在了）。 */
export const hideBar = (sure = false) => hide(sure);

interface Picked { x: number; y: number; text: string; range: Range }
const mark = (range: Range | null) => {
  if (typeof Highlight === 'undefined') return;
  if (range) CSS.highlights.set('quoted', new Highlight(range)); else CSS.highlights.delete('quoted');
};

export function SelectionBar() {
  const [at, setAt] = useState<Picked | null>(null);
  const ref = useRef<HTMLDivElement>(null), input = useRef<HTMLInputElement>(null), now = useRef(at);
  now.current = at;
  useEffect(() => {
    hide = sure => { if (now.current && (sure || !input.current?.value.trim())) { mark(null); setAt(null); } };
    const outside = (e: Event) => !ref.current?.contains(e.target as globalThis.Node);
    const down = (e: MouseEvent) => {
      if (!outside(e)) return;
      const was = now.current;
      if (was && e.button === 2 && !input.current?.value.trim()) getSelection()?.setBaseAndExtent(was.range.startContainer, was.range.startOffset, was.range.endContainer, was.range.endOffset);      // 右键菜单认浏览器自己的选中
      hide();
    };
    // 等浏览器自己处理完这次松开（选区定下来）再看
    const up = (e: MouseEvent) => {
      if (e.button === 0 && outside(e)) setTimeout(() => {
        if (input.current?.value.trim()) return;               // 上一段的回复还没加进去
        const text = picked();
        setAt(text ? { x: e.clientX, y: e.clientY, text, range: getSelection()!.getRangeAt(0).cloneRange() } : null);
      });
    };
    // 抢在前面：这一下 Esc 只收小框，不停下正在跑的那一轮
    const key = (e: globalThis.KeyboardEvent) => {
      if (e.key !== 'Escape' || !now.current || editor.isComposing(e)) return;
      e.preventDefault();
      e.stopPropagation();
      hide(true);
      editor.focus();
    };
    addEventListener('mousedown', down);
    addEventListener('mouseup', up);
    addEventListener('keydown', key, true);
    return () => { removeEventListener('mousedown', down); removeEventListener('mouseup', up); removeEventListener('keydown', key, true); hide = () => {}; };
  }, []);
  useLayoutEffect(() => {
    const bar = ref.current;
    if (!bar || !at) return;
    const { offsetWidth: w, offsetHeight: h } = bar;
    const room = bar.closest('#chat')?.getBoundingClientRect() ?? { left: 0, right: innerWidth, top: 0 };      // 别伸到右侧面板底下去
    bar.style.left = `${Math.max(room.left + 4, Math.min(at.x - w / 2, room.right - w - 4))}px`;
    bar.style.top = `${at.y - h - 10 > room.top + 4 ? at.y - h - 10 : at.y + 14}px`;
    input.current!.focus({ preventScroll: true });
    mark(at.range);
  }, [at]);
  if (!at) return null;
  const add = () => {
    send({ t: 'quote', text: at.text, reply: input.current!.value.trim() });
    if (quotesFull(at.text)) return;                           // 加不进去（Python 会说一声）：写的字留着
    hide(true);
    getSelection()?.removeAllRanges();
  };
  const keys = (e: KeyboardEvent) => {
    if (e.key !== 'Enter' || editor.isComposing(e.nativeEvent)) return;
    e.preventDefault();
    if (!e.repeat) add();
  };
  return (
    <div id="bar" key={`${at.x},${at.y},${at.text}`} ref={ref} role="group" aria-label="引用选中的文字" onMouseDown={e => { if (e.target !== input.current) e.preventDefault(); }}>
      <div className="btext">{at.text}</div>
      <div className="brow">
        <input ref={input} placeholder="针对这一段写点什么，回车加入" aria-label="针对这一段的回复" spellCheck={false} onKeyDown={keys}
          onCopy={e => { if (e.currentTarget.selectionStart === e.currentTarget.selectionEnd) { e.preventDefault(); e.clipboardData.setData('text/plain', at.text); } }} />
        <Button cls="" onClick={add}>加入</Button>
        <Button cls="" onClick={() => { send({ t: 'copy', text: at.text }); hide(true); }}>复制</Button>
      </div>
    </div>
  );
}
