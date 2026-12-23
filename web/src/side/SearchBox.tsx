/** 跨会话搜索框。字由它自己管（React 不回写，输入法选字时才不会被打断），变了就报上去；停手多久才搜由 Python 定。 */
import { useRef, useState } from 'react';
import type { FormEvent, KeyboardEvent } from 'react';
import { rightClick } from '../composer/editor';
import { send } from '../shared/bridge';
import { Icon } from '../shared/ui';

let field: HTMLInputElement | null = null;
let n = 0;                              // 第几版：切工作区时 Python 会清空，之前打的字迟到了不算
let showClear: (on: boolean) => void = () => {};

export function setSearch(version: number, text: string) {
  n = version;
  if (field) field.value = text;
  showClear(!!text);
}

export function SearchBox() {
  const [any, setAny] = useState(false);
  const choosing = useRef(false);
  showClear = setAny;
  const tell = (now: boolean) => { setAny(!!field!.value); send({ t: 'searchSessions', n, text: field!.value, now }); };
  const input = (e: FormEvent<HTMLInputElement>) => {
    choosing.current = (e.nativeEvent as InputEvent).isComposing;
    if (!choosing.current) tell(false);
  };
  const key = (e: KeyboardEvent) => {
    if (e.key === 'Enter' && !choosing.current && !e.nativeEvent.isComposing) { e.preventDefault(); tell(true); }
  };
  return (
    <div className="ssearch">
      <Icon name="search.svg" />
      <input type="text" ref={el => { field = el; }} placeholder="搜索会话（标题 / 内容）" aria-label="搜索会话" spellCheck={false} autoComplete="off"
        onInput={input} onCompositionEnd={() => { choosing.current = false; tell(false); }} onKeyDown={key} onContextMenu={rightClick} />
      {any && <button type="button" className="sclear" title="清空" aria-label="清空搜索" onMouseDown={e => e.preventDefault()}
        onClick={() => { field!.value = ''; tell(true); field!.focus(); }}><svg viewBox="0 0 16 16" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round"><path d="M4.5 4.5l7 7M11.5 4.5l-7 7" /></svg></button>}
    </div>
  );
}
