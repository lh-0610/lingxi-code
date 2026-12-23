/** 往上翻了就露出「回到底部」。 */
import { useSyncExternalStore } from 'react';
import { awayFromEnd, toEnd, watchAway } from './scroll';

export function ToBottom() {
  const away = useSyncExternalStore(watchAway, awayFromEnd);
  if (!away) return null;
  return <button type="button" id="toEnd" title="回到底部" aria-label="回到底部" tabIndex={-1} onMouseDown={e => e.preventDefault()} onClick={toEnd}>▼</button>;
}
