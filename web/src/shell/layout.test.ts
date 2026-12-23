import { expect, it, vi } from 'vitest';

vi.mock('../shared/bridge', () => ({ send: () => {} }));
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
  apply([['layout', 1, { ...edges, left: 0 }, true, 260, 138], ['layout', 2, edges, true, 260, 138]]);
  expect(at('left')).toBe('260px');
  document.documentElement.style.setProperty('--chat-left', '');
  dispatchEvent(new Event('resize'));
  expect(at('left')).toBe('260px');
});
