import { expect, it, vi } from 'vitest';

const told: { t: string; seq?: number }[] = [];
vi.mock('../shared/bridge', () => ({ send: (e: { t: string }) => told.push(e) }));
const { apply, snapped } = await import('./layout');

const edges = { left: 260, top: 56, right: 300, bottom: 31 };

it('缩放是整数倍时原样', () => {
  expect(snapped(edges, [1280, 820], [1280, 820], 2)).toEqual(edges);
});

it('落在半个像素上的往外取整，网页实际多大也算进去：和 Qt 摆的控件严丝合缝', () => {
  // 150%：高 733 → 1099.5，Qt 给 1100 个像素；从 84 开始，到 1184 为止
  const a = snapped(edges, [1280, 820], [1280, 820], 1.5);
  expect((820 - a.bottom) * 1.5).toBeCloseTo(1184, 6);
  // 窗口高 821 → 1231.5，网页实际有 1232 个像素（821.33）；对话区高 734 → 1101，到 1185
  const b = snapped(edges, [1280, 821], [1280, 1232 / 1.5], 1.5);
  expect((1232 / 1.5 - b.bottom) * 1.5).toBeCloseTo(1185, 6);
});

it('只说边距：窗口大小变了不用 Python 再说一遍，自己重新取整', () => {
  const at = (side: string) => document.documentElement.style.getPropertyValue(`--chat-${side}`);
  apply([['layout', 1, { ...edges, left: 0 }, true, 260, 138, 1, null, null], ['layout', 2, edges, true, 260, 138, 1, null, null]]);
  expect(at('left')).toBe('260px');
  document.documentElement.style.setProperty('--chat-left', '');
  dispatchEvent(new Event('resize'));
  expect(at('left')).toBe('260px');
});

const css = (name: string) => document.documentElement.style.getPropertyValue(name);

it('文件面板贴着右边量；放大时左边铺到侧栏；收起就不露', () => {
  const panel = document.body.appendChild(Object.assign(document.createElement('section'), { id: 'file' }));
  document.documentElement.getBoundingClientRect = () => ({ width: innerWidth, height: innerHeight }) as DOMRect;
  apply([['layout', 1, edges, true, 260, 138, 1, { right: 360, width: 460, top: 84 }, null]]);
  expect([css('--file-left'), css('--file-right'), panel.hidden]).toEqual([`${innerWidth - 820}px`, '360px', false]);
  Object.defineProperty(window, 'innerWidth', { value: innerWidth + 100, configurable: true });
  dispatchEvent(new Event('resize'));
  expect(css('--file-left'), '拖窗口边：自己跟着走').toBe(`${innerWidth - 820}px`);
  apply([['layout', 1, edges, false, 200, 138, 2, { right: 360, width: 0, top: 44 }, null]]);
  expect(css('--file-left')).toBe('200px');
  apply([['layout', 1, edges, true, 260, 138, 3, null, null]]);
  expect(panel.hidden).toBe(true);
});

it('画出来了每帧报一次，报的是画的时候是第几次摆法：一直拖着也一直报', async () => {
  for (let i = 0; i < 3; i++) await new Promise(requestAnimationFrame);     // 前面几条留下的先报完
  let id = 0;
  const frames = new Map<number, () => void>(), frame = () => { const now = [...frames.values()]; frames.clear(); now.forEach(f => f()); };
  vi.stubGlobal('requestAnimationFrame', (f: () => void) => { frames.set(++id, f); return id; });
  vi.stubGlobal('cancelAnimationFrame', (n: number) => frames.delete(n));
  apply([['layout', 1, edges, true, 260, 138, 6, null, null]]);
  frame(); frame(); frame();
  told.length = 0;
  for (let seq = 7; seq < 12; seq++) {
    apply([['layout', 1, edges, true, 260, 138, seq, null, null]]);
    frame();
  }
  expect(told.filter(e => e.t === 'painted').map(e => e.seq)).toEqual([7, 8, 9, 10]);
  frame();
  expect(told.at(-1)).toMatchObject({ t: 'painted', seq: 11, width: innerWidth, height: innerHeight });
  vi.unstubAllGlobals();
});

it('任务面板：停靠时在自己那一栏，浮层盖在上面', () => {
  const panel = document.body.appendChild(Object.assign(document.createElement('aside'), { id: 'task' }));
  apply([['layout', 1, edges, true, 260, 138, 1, null, { width: 300, over: false }]]);
  expect([css('--task-left'), panel.hidden, panel.classList.contains('over')]).toEqual([`${innerWidth - 300}px`, false, false]);
  apply([['layout', 1, edges, true, 260, 138, 2, null, { width: 420, over: true }]]);
  expect([css('--task-left'), panel.classList.contains('over')]).toEqual([`${innerWidth - 420}px`, true]);
  apply([['layout', 1, edges, true, 260, 138, 3, null, null]]);
  expect(panel.hidden).toBe(true);
});
