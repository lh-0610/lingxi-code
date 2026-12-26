/** 窗口上次摆在哪、多大、是不是最大化，上次是什么颜色：存在外壳自己的数据目录里，下次照样开。 */
import { readFileSync, writeFileSync } from 'node:fs';
import type { Rect, Size } from './types';

export interface Place extends Rect { maximized?: boolean }

const GRIP = { width: 120, height: 24 };        // 顶上那一条至少露出这么多，才拖得动

/** 上次的位置放到现在的屏幕上（areas：每块屏幕能用的那块）：顶上那条还看得见就照旧，屏幕拔了、看不见了就只留大小、居中开。
    比屏幕还大的缩到屏幕那么大。看不懂的返回 null，用默认的。 */
export function fit(saved: Partial<Place> | null, areas: Rect[], min: Size): (Size & Partial<Rect>) | null {
  const { x, y, width, height } = (saved ?? {}) as Rect;
  if (![x, y, width, height].every(Number.isFinite) || !areas.length) return null;
  const seen = (a: Rect) => ({
    a, wide: Math.min(x + width, a.x + a.width) - Math.max(x, a.x), high: Math.min(y + GRIP.height, a.y + a.height) - Math.max(y, a.y),
  });
  const best = areas.map(seen).filter(s => s.wide >= Math.min(GRIP.width, width) && s.high >= GRIP.height).sort((p, q) => q.wide - p.wide)[0];
  const room = best?.a ?? areas[0]!;
  const size = { width: Math.round(Math.max(min.width, Math.min(width, room.width))), height: Math.round(Math.max(min.height, Math.min(height, room.height))) };
  return best ? { x: Math.round(x), y: Math.round(y), ...size } : size;
}

export const same = (a: Rect, b?: Rect | null) => !!b && (['x', 'y', 'width', 'height'] as const).every(k => a[k] === b[k]);

export function load(file: string): Partial<Place> | null {
  try { return JSON.parse(readFileSync(file, 'utf8')); } catch { return null; }
}

export function save(file: string, place: Place) {
  try { writeFileSync(file, JSON.stringify(place)); } catch (e) { console.error('窗口位置没存下：', e); }
}

/** 底色、字的颜色：后台就绪之前的启动画面用上次主题的，深色的人不会先被白屏闪一下。 */
export interface Look { back: string; ink: string }

/** 会写进页面的样式里：不是颜色的一律不要，用默认的（浅色主题）。 */
export function loadLook(file: string): Look {
  try {
    const { back, ink } = JSON.parse(readFileSync(file, 'utf8'));
    if ([back, ink].every(c => typeof c === 'string' && /^#[0-9a-f]{6}$/i.test(c))) return { back, ink };
  } catch { /* 第一次开，还没有 */ }
  return { back: '#ffffff', ink: '#222838' };
}

export function saveLook(file: string, look: Look) {
  try { writeFileSync(file, JSON.stringify(look)); } catch (e) { console.error('颜色没存下：', e); }
}
