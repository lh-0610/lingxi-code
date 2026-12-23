import { afterEach, beforeEach, expect, it, vi } from 'vitest';

let sized: () => void = () => {};
vi.stubGlobal('ResizeObserver', class { constructor(f: () => void) { sized = f; } observe() {} disconnect() {} });
const { BLOCK, output } = await import('./output');

/** 一行 10 像素高、框 100 像素高的假排版：jsdom 不排版。 */
let box: HTMLElement, height: number, unmount: () => void, told: boolean[];
const lines = () => (box.textContent ?? '').split('\n').length;
beforeEach(() => {
  box = document.createElement('div');
  height = 100;
  told = [];
  Object.defineProperties(box, { scrollHeight: { get: () => Math.max(height, lines() * 10) }, clientHeight: { get: () => height } });
  let top = 0;
  Object.defineProperty(box, 'scrollTop', { get: () => top, set: v => { top = Math.max(0, Math.min(v, box.scrollHeight - height)); } });
  output.follow = true;
  output.onFollow = on => told.push(on);
  unmount = output.mount(box);
  output.patch(-1, '');
});
afterEach(() => unmount());

const text = (n: number, from = 0) => Array.from({ length: n }, (_, i) => `第 ${from + i} 行\n`).join('');
const scrollTo = (top: number) => { box.scrollTop = top; box.dispatchEvent(new Event('scroll')); };
const atEnd = () => box.scrollTop === box.scrollHeight - height;

it('一截截添上去，拼起来就是原文；只动最后一段', () => {
  const all = text(3000);
  for (let i = 0; i < all.length; i += 777) output.patch(0, all.slice(i, i + 777));
  expect(box.textContent).toBe(all);
  expect(box.children.length).toBeGreaterThan(2);
  const first = box.firstChild!.firstChild as Text;
  output.patch(0, '再来一行\n');
  expect(box.firstChild!.firstChild, '前面的段没重建').toBe(first);
  expect([...box.children].slice(0, -1).every(b => b.textContent!.endsWith('\n') && b.textContent!.length >= BLOCK), '只在行尾断开：一行不会被劈成两行').toBe(true);
});

it('没有换行的长输出、按块断开后只剩换行的，也不丢不多', () => {
  const long = 'x'.repeat(BLOCK * 3);
  output.patch(-1, long);
  output.patch(0, '\n\n\n尾巴');
  expect(box.textContent).toBe(`${long}\n\n\n尾巴`);
});

it('开头被丢掉的去掉几个字，跨几段也一样', () => {
  const all = text(3000);
  output.patch(-1, all);
  output.patch(7, '新的\n');
  expect(box.textContent).toBe(`${all.slice(7)}新的\n`);
  output.patch(BLOCK * 2 + 5, '');
  expect(box.textContent).toBe(`${all.slice(7 + BLOCK * 2 + 5)}新的\n`);
  output.patch((box.textContent ?? '').length, '全没了又来');
  expect(box.textContent).toBe('全没了又来');
});

it('原样纯文本', () => {
  output.patch(-1, '<img src=x onerror=alert(1)><script>1</script>');
  expect(box.querySelectorAll('img, script').length).toBe(0);
  expect(box.textContent).toBe('<img src=x onerror=alert(1)><script>1</script>');
});

it('跟着新输出滚到底；往上翻就停住不动，翻回底部接着跟', () => {
  output.patch(-1, text(100));
  expect(atEnd()).toBe(true);
  scrollTo(300);
  expect(told).toEqual([false]);
  output.patch(0, text(50, 100));
  expect(box.scrollTop).toBe(300);
  scrollTo(box.scrollHeight);
  expect(told).toEqual([false, true]);
  output.patch(0, text(5));
  expect(atEnd()).toBe(true);
});

it('往回翻着时开头被丢掉几行：正看着的那几行不挪', () => {
  output.patch(-1, text(100));
  scrollTo(500);
  output.patch(text(20).length, text(20, 100));
  expect(box.scrollTop).toBe(300);
});

it('框变矮、重新排版时离开了底部，不算用户在翻', () => {
  output.patch(-1, text(100));
  height = 60;
  box.dispatchEvent(new Event('scroll'));
  expect(told).toEqual([]);
  sized();
  expect(atEnd()).toBe(true);
});

it('换一条：跟着就到底，不跟就从头看', () => {
  output.patch(-1, text(100));
  scrollTo(200);
  output.patch(-1, text(80));
  expect(box.scrollTop).toBe(0);
  output.setFollow(true);
  expect(atEnd()).toBe(true);
  output.patch(-1, text(90));
  expect(atEnd()).toBe(true);
});

it('刷新时选中的字还在', () => {
  document.body.append(box);
  output.patch(-1, 'aaa\nbbb\nccc\n');
  const node = box.firstChild!.firstChild!;
  getSelection()!.setBaseAndExtent(node, 4, node, 7);
  output.patch(0, 'ddd\n');
  output.patch(4, '');
  expect(getSelection()!.toString()).toBe('bbb');
  const got: string[] = [], e = Object.assign(new Event('copy', { bubbles: true, cancelable: true }), { clipboardData: { setData: (_: string, t: string) => got.push(t) } });
  box.dispatchEvent(e);
  expect([got, e.defaultPrevented]).toEqual([['bbb'], true]);
  box.remove();
});

it('还没画出来时来的先记着', () => {
  unmount();
  output.patch(-1, 'abc');
  output.patch(1, 'd');
  unmount = output.mount(box);
  expect(box.textContent).toBe('bcd');
});
