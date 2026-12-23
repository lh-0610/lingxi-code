/** 面板左边缘的拖动条。只报鼠标到哪了，多宽、停在哪由 Python 定，网页和浮在上面的 Qt 控件才摆得到一起。
    按住以后指针归它（setPointerCapture），拖到 Qt 控件上面、窗口外面也不断。 */
import { useEffect, useRef } from 'react';
import type { PanelEvent } from '../protocol.gen';
import { send } from '../shared/bridge';

export function Edge({ panel }: { panel: Extract<PanelEvent, { t: 'dropEdge' }>['panel'] }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current!;
    const down = (e: PointerEvent) => {
      if (e.button) return;
      e.preventDefault();
      el.setPointerCapture(e.pointerId);
      send({ t: 'grabEdge', panel, x: e.clientX });
    };
    const move = (e: Event) => { if (el.hasPointerCapture((e as PointerEvent).pointerId)) send({ t: 'dragEdge', panel, x: (e as PointerEvent).clientX }); };
    const lost = () => send({ t: 'dropEdge', panel });
    el.addEventListener('pointerdown', down);
    // pointermove 攒到下一帧才发，Python 的回话就又晚一帧；raw 的鼠标一动就发，赶得上这一帧
    el.addEventListener('pointerrawupdate', move);
    el.addEventListener('lostpointercapture', lost);
    return () => { el.removeEventListener('pointerdown', down); el.removeEventListener('pointerrawupdate', move); el.removeEventListener('lostpointercapture', lost); };
  }, []);
  return <div ref={ref} className="edge" />;
}
