/** 一块画面的数据：改了才通知，组件用 use 取。 */
import { useSyncExternalStore } from 'react';

export function createStore<T extends object>(initial: T) {
  let now = initial;
  const listeners = new Set<() => void>();
  const subscribe = (f: () => void) => { listeners.add(f); return () => { listeners.delete(f); }; };
  return {
    get: () => now,
    set(patch: Partial<T>) { now = { ...now, ...patch }; listeners.forEach(f => f()); },
    use: () => useSyncExternalStore(subscribe, () => now),
  };
}
