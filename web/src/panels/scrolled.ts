/** 几个能滚的地方滚到哪了：停下来报给 Python，页面重新加载后它再说一遍，滚回原来的地方。 */
import { useEffect, type RefObject } from 'react';
import type { PanelEvent } from '../protocol.gen';
import { send } from '../shared/bridge';

type Name = Extract<PanelEvent, { t: 'panelScrolled' }>['name'];
const boxes = new Map<Name, HTMLElement>();
const owed = new Map<Name, number>();   // 藏着的时候滚不动：露出来再滚

export function scrollBack(name: Name, top: number) {
  const box = boxes.get(name);
  if (box?.closest('[hidden]')) owed.set(name, top);
  else if (box) box.scrollTop = top;
}

export function settleScroll() {
  for (const [name, top] of owed) scrollBack(name, top);
  owed.clear();
}

export function useScrolled(name: Name, ref: RefObject<HTMLElement | null>) {
  useEffect(() => {
    const box = ref.current!;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const told = () => {
      clearTimeout(timer);
      timer = setTimeout(() => send({ t: 'panelScrolled', name, top: Math.round(box.scrollTop) }), 200);
    };
    boxes.set(name, box);
    box.addEventListener('scroll', told);
    return () => { clearTimeout(timer); boxes.delete(name); box.removeEventListener('scroll', told); };
  }, []);
}
