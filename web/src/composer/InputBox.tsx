/** 输入框，和它背后那层「影子」：同样的字、同样的换行，用来量 @ 的位置、给选定的 @文件 垫底色
    （原生 <textarea> 里不能给一部分字单独上色，自己仿一个可编辑区输入法又不稳）。 */
import { useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { keyForCard } from './Cards';
import * as editor from './editor';
import { lists, look, close, press, takes } from './lists';
import { Lists } from './Popups';

const SHADOW_MAX = 20_000;              // 再长就不画影子：每打一个字都要重排一遍

function shadow(text: string, files: ReadonlySet<string>, mark: number | null): ReactNode[] {
  const out: ReactNode[] = [];
  let from = 0;
  for (const m of text.matchAll(/@[^\s@]+/g)) {
    if (!files.has(m[0]) || /\S/.test(text[m.index - 1] ?? ' ')) continue;
    out.push(text.slice(from, m.index), <mark key={m.index}>{m[0]}</mark>);
    from = m.index + m[0].length;
  }
  if (mark !== null && mark >= from) { out.push(text.slice(from, mark), <i key="mark" />); from = mark; }
  out.push(text.slice(from));
  return out;
}

export function InputBox({ placeholder }: { placeholder: string }) {
  const { list } = lists.use();
  const [text, setText] = useState('');
  const files = useRef(new Set<string>());
  const behind = useRef<HTMLDivElement>(null);
  const [left, setLeft] = useState(0);
  const mark = list?.kind === 'files' ? list.mark : null;

  useLayoutEffect(() => {
    editor.watch((now, caret) => { setText(now); look(now, caret); }, () => { setText(document.querySelector<HTMLTextAreaElement>('#input')!.value); close(); });
    editor.onPicked(path => files.current.add(`@${path}`));
  }, []);
  useLayoutEffect(() => {
    const at = behind.current?.querySelector<HTMLElement>('i');
    if (at) setLeft(at.offsetLeft);
  }, [mark]);

  const key = (e: KeyboardEvent) => {
    if (keyForCard(e.nativeEvent)) return;
    editor.typing();
    if (editor.isComposing(e.nativeEvent)) { if (e.key === 'Enter') e.preventDefault(); return; }
    if (takes(e.key, e.shiftKey)) { e.preventDefault(); press(e.key); return; }
    if (e.key === 'Enter' && e.location !== 3 && !e.shiftKey) {      // 小键盘的 Enter 照旧是换行
      e.preventDefault();
      editor.tell({ t: 'enter' });
    } else if (e.key === 'Tab' && !e.shiftKey && !e.ctrlKey && !e.altKey) {      // 打进一个制表符，焦点不跳走（同 Qt 版）
      e.preventDefault();
      editor.insert('\t', false, false);
    }
  };
  const show = text.length <= SHADOW_MAX && (mark !== null || (files.current.size > 0 && text.includes('@')));
  return <>
    <Lists left={left + 4} />
    <div className="field">
      {show && <div className="behind" aria-hidden><div ref={behind}>{shadow(text, files.current, mark)}</div></div>}
      <textarea ref={editor.adopt} id="input" placeholder={placeholder} aria-label="输入框" spellCheck={false}
        onInput={e => editor.changed((e.nativeEvent as InputEvent).isComposing)} onKeyDown={key} onContextMenu={editor.rightClick}
        onScroll={e => { if (behind.current) behind.current.style.transform = `translateY(${-e.currentTarget.scrollTop}px)`; }}
        onCompositionStart={() => editor.compose(true)} onCompositionEnd={() => editor.compose(false)}
        onPaste={e => { e.preventDefault(); editor.tell({ t: 'paste' }); }} />
    </div>
  </>;
}
