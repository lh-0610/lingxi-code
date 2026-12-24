import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { DocTile, PanelEvent } from '../protocol.gen';

let sized: () => void = () => {};
vi.stubGlobal('ResizeObserver', class { constructor(f: () => void) { sized = f; } observe() {} disconnect() {} });
vi.stubGlobal('requestAnimationFrame', (f: () => void) => { f(); return 0; });
const { current, lay, pageOn, Pages, TILE, wanted } = await import('./pages');

const A4: [number, number] = [595, 842], WIDE: [number, number] = [960, 540];

it('按宽度铺满：每页一样宽，都是整数个屏幕像素', () => {
  const { pages, wide, high } = lay([A4, WIDE, A4], null, 655, 1.5);
  expect(pages.map(p => p.w)).toEqual([637, 637, 637]);
  expect(pages[1]!.h).toBe(Math.round(637 * 540 / 960));
  expect(pages.flatMap(p => Object.values(p)).every(Number.isInteger)).toBe(true);
  expect([wide, pages[0]!.x, pages[0]!.y]).toEqual([655, 9, 9]);
  expect(pages[1]!.y).toBe(9 + pages[0]!.h + 5);
  expect(high).toBe(pages[2]!.y + pages[2]!.h + 9);
});

it('放大：100% 就是纸的大小；窄的那页居中；比框窄也居中', () => {
  const big = lay([A4, WIDE], 1, 600, 1);
  expect(big.pages.map(p => p.w)).toEqual([793, 1280]);
  expect(big.pages[0]!.x).toBe(6 + Math.round((1280 - 793) / 2));
  expect(big.wide).toBe(1280 + 12);
  expect(lay([A4], 0.25, 600, 1).pages[0]!.x).toBe(6 + 195);
  expect(lay([], null, 600, 1)).toMatchObject({ pages: [], high: 0 });
});

it('正看着第几页：四成处那条线，滚到头是第一页 / 最后一页', () => {
  const { pages, high } = lay(Array(5).fill(WIDE), null, 460, 1);       // 一屏能露三页
  const one = pages[0]!.h;
  expect(current(pages, 0, 700, high)).toBe(1);
  expect(current(pages, high - 700, 700, high)).toBe(5);
  expect(current(pages, one, 700, high)).toBe(pageOn(pages, one + 280) + 1);
  expect(pageOn(pages, pages[2]!.y - 1)).toBe(1);
});

it('只要看得见的几块，上下各多半屏的排在后面', () => {
  const { pages } = lay(Array(100).fill(A4), null, 655, 1.5);
  const want = wanted(pages, 0, pages[50]!.y + 10, 655, 1000);
  expect(want[0]!.page).toBe(51);
  expect(want.every(t => t.page >= 49 && t.page <= 53 && t.col === 0 && t.wide === 637)).toBe(true);
  const near = want.findIndex(t => t.page < 51);
  expect(want.slice(0, near).every(t => t.page >= 51), '看得见的在前').toBe(true);
  const deep = lay([A4], 5, 655, 1.5), here = wanted(deep.pages, 3000, 4000, 655, 1000);
  expect(here.filter(t => t.col >= 2 && t.col <= 3 && t.row >= 3 && t.row <= 4).length).toBeGreaterThan(0);
  expect(here.length, '放到五倍也只要眼前几块').toBeLessThanOrEqual(8);
  expect(here.every(t => t.col * TILE < t.wide && t.row * TILE < t.high)).toBe(true);
  expect(wanted([], 0, 0, 655, 1000)).toEqual([]);
});

// ── 真的摆上去 ──

const told: PanelEvent[] = [];
let box: HTMLElement, p: InstanceType<typeof Pages>, size: [number, number], top: number;
beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
  told.length = 0;
  size = [460, 700];
  top = 0;
  box = document.createElement('div');
  Object.defineProperties(box, {
    clientWidth: { get: () => size[0] }, clientHeight: { get: () => size[1] },
    scrollTop: { get: () => top, set: v => { top = Math.max(0, Math.min(v, parseFloat((box.firstChild as HTMLElement | null)?.style.height || '0') - size[1])); } },
  });
  document.body.replaceChildren(box);
  p = new Pages(box, 'doc1', e => told.push(e));
  p.show(true);
  p.use({ n: 1, sizes: Array(20).fill(A4) });
});
afterEach(() => { p.close(); vi.useRealTimers(); });
const scroll = (to: number) => { box.scrollTop = to; box.dispatchEvent(new Event('scroll')); };
const wants = () => told.filter(e => e.t === 'docWant').at(-1)!.tiles;
const at = () => told.filter(e => e.t === 'docAt').at(-1);
const put = (tiles: DocTile[], n = 1) => tiles.forEach(t => p.tile(n, t, `data:${n}.${t.page}.${t.wide}`));
const pics = () => [...box.querySelectorAll<HTMLImageElement>('img')].map(i => i.getAttribute('src'));

it('走远的页连图一起拿掉；回来再要', () => {
  const first = wants();
  put(first);
  expect(pics().length).toBe(first.length);
  scroll(8000);
  expect([...box.querySelectorAll('.dpage')].length).toBeLessThanOrEqual(4);
  expect(pics()).toEqual([]);
  scroll(0);
  expect(wants()).toEqual(first);
});

it('已经有的不再要，没变化不再说', () => {
  const [one, ...rest] = wants();
  put([one!]);
  scroll(1);
  expect(wants()).toEqual(rest);
  const n = told.length;
  scroll(1);
  expect(told.length).toBe(n);
});

it('重新转过：旧图顶着，这一页的新图来了才换；旧版本迟到的不要', () => {
  put(wants());
  const old = pics();
  p.use({ n: 2, sizes: Array(20).fill(A4) });
  expect(pics()).toEqual(old);
  const fresh = wants();
  put([fresh[0]!], 1);
  expect(pics()).toEqual(old);
  put(fresh, 2);
  expect(pics().every(s => s!.startsWith('data:2.')) && pics().length === fresh.length).toBe(true);
});

it('旧版本的图还没来就换了新的：迟到了不贴', () => {
  const was = wants();
  p.use({ n: 2, sizes: Array(20).fill(A4) });
  put(was, 1);
  expect(pics()).toEqual([]);
});

it('换大小：旧图拉伸着顶上，摆满一页', () => {
  put(wants());
  p.scale(1);
  const page = box.querySelector<HTMLElement>('.dpage')!, img = page.querySelector<HTMLElement>('img')!;
  expect(parseFloat(img.style.width)).toBeCloseTo(parseFloat(page.style.width));
  expect(parseFloat(img.style.height)).toBeCloseTo(parseFloat(page.style.height));
  put(wants());
  expect(pics().every(s => s!.endsWith('.793'))).toBe(true);
});

it('翻到第几页就算第几页，直到用户自己滚', () => {
  p.go(20, 19);
  box.dispatchEvent(new Event('scroll'));
  vi.advanceTimersByTime(500);
  expect(told.filter(e => e.t === 'docAt'), '不是用户滚的：不报').toEqual([]);
  scroll(top - 3000);
  expect(at()).toMatchObject({ t: 'docAt', key: 'doc1', n: 1, page: expect.any(Number) });
  expect((at() as { page: number }).page).toBeLessThan(18);
});

it('换宽窄、重新转过、藏起来再露出来，停的都是老地方', () => {
  scroll(5000);
  vi.advanceTimersByTime(500);
  const place = (at() as { place: number }).place;
  const now = () => { told.length = 0; scroll(top + 1); vi.advanceTimersByTime(500); return (at() as { place: number }).place; };
  size = [600, 700];
  sized();
  expect(now()).toBeCloseTo(place, 2);
  p.use({ n: 2, sizes: Array(20).fill(A4) });
  expect(now()).toBeCloseTo(place, 1);
  p.show(false);
  top = 0;                                     // 藏起来浏览器会归零
  p.show(true);
  expect(now()).toBeCloseTo(place, 1);
});

it('还没露出来就说了停在哪：露出来照它滚', () => {
  p.close();
  p = new Pages(box, 'doc1', e => told.push(e));
  p.use({ n: 1, sizes: Array(20).fill(A4) });
  p.go(8, 7.5);
  p.show(true);
  told.length = 0;
  scroll(top + 1);
  vi.advanceTimersByTime(500);
  expect((at() as { place: number }).place).toBeCloseTo(7.5, 1);
});

it('放大以后停在哪也报', () => {
  scroll(3000);
  vi.advanceTimersByTime(500);
  told.length = 0;
  p.scale(2);
  vi.advanceTimersByTime(500);
  expect(at()).toBeDefined();
});

it('刚滚过、还没来得及记就换了大小：不滚回去', () => {
  box.scrollTop = 4000;                        // 滚动事件还没来
  size = [461, 700];
  sized();
  expect(Math.abs(top - 4000)).toBeLessThan(30);
});

it('换到缩放不一样的屏幕：图按新的像素再要一遍', () => {
  const was = wants()[0]!.wide;
  vi.stubGlobal('devicePixelRatio', 2);
  dispatchEvent(new Event('resize'));
  expect(wants()[0]!.wide).toBeGreaterThan(was * 1.9);
  vi.stubGlobal('devicePixelRatio', 1);
});

it('关掉以后什么都不再说', () => {
  p.close();
  told.length = 0;
  scroll(3000);
  sized();
  vi.advanceTimersByTime(500);
  expect(told).toEqual([]);
});
