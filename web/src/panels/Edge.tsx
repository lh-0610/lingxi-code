/** 面板左边缘的拖动条。只报鼠标到哪了，多宽、停在哪由 Python 定，网页和浮在上面的 Qt 控件才摆得到一起。
    按住以后指针归它（setPointerCapture），拖到 Qt 控件上面、窗口外面也不断。 */
import { useEffect, useRef } from 'react';

export function Edge({ grab, drag, drop }: { grab: (x: number) => void; drag: (x: number) => void; drop: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  const run = useRef({ grab, drag, drop });
  run.current = { grab, drag, drop };
  useEffect(() => {
    const el = ref.current!;
    const down = (e: PointerEvent) => {
      if (e.button) return;
      e.preventDefault();
      el.setPointerCapture(e.pointerId);
      run.current.grab(e.clientX);
    };
    const move = (e: Event) => { if (el.hasPointerCapture((e as PointerEvent).pointerId)) run.current.drag((e as PointerEvent).clientX); };
    const lost = () => run.current.drop();
    el.addEventListener('pointerdown', down);
    // pointermove 攒到下一帧才发，Python 的回话就又晚一帧；raw 的鼠标一动就发，赶得上这一帧
    el.addEventListener('pointerrawupdate', move);
    el.addEventListener('lostpointercapture', lost);
    return () => { el.removeEventListener('pointerdown', down); el.removeEventListener('pointerrawupdate', move); el.removeEventListener('lostpointercapture', lost); };
  }, []);
  return <div ref={ref} className="edge" />;
}
