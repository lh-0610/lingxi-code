/** 走秒：一个定时器管全部，时间按起点现算（页面被压到后台、定时器变慢也不会算错）。 */
import { useEffect, useReducer } from 'react';

const listeners = new Set<() => void>();
let timer: ReturnType<typeof setInterval> | undefined;

export const since = (t0: number) => (performance.now() - t0) / 1000;

export function useTicker(on: boolean) {
  const [, tick] = useReducer((n: number) => n + 1, 0);
  useEffect(() => {
    if (!on) return;
    listeners.add(tick);
    timer ??= setInterval(() => listeners.forEach(f => f()), 1000);
    return () => {
      listeners.delete(tick);
      if (!listeners.size) { clearInterval(timer); timer = undefined; }
    };
  }, [on]);
}
