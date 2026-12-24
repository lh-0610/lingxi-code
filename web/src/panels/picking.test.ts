import { beforeEach, expect, it, vi } from 'vitest';

const frames: (() => void)[] = [];
vi.stubGlobal('requestAnimationFrame', (f: () => void) => frames.push(f));
vi.stubGlobal('cancelAnimationFrame', () => { frames.length = 0; });
const { startPicking } = await import('./picking');

/** 框在 (100, 100)，宽 200 高 300；里面的字：一行 16 高、一个字 10 宽。 */
let box: HTMLElement, words: Text, rolled: [number, number][];
const rect = (left: number, top: number, width: number, height: number) => ({ left, top, right: left + width, bottom: top + height, width, height }) as DOMRect;
beforeEach(() => {
  frames.length = 0;
  rolled = [];
  box = document.createElement('div');
  box.append(document.createElement('div'));
  words = box.firstElementChild!.appendChild(document.createTextNode('x'.repeat(1000)));
  Object.defineProperties(box, { clientWidth: { value: 200 }, clientHeight: { value: 300 }, clientLeft: { value: 0 }, clientTop: { value: 0 } });
  box.getBoundingClientRect = () => rect(100, 100, 210, 310);
  box.firstElementChild!.getBoundingClientRect = () => rect(100, 100, 200, 2000);
  box.scrollBy = ((x: number, y: number) => { rolled.push([x, y]); }) as typeof box.scrollBy;
  document.body.replaceChildren(box);
  document.caretPositionFromPoint = ((x: number, y: number) => ({ offsetNode: words, offset: Math.floor((y - 100) / 16) * 20 + Math.round((x - 100) / 10) })) as unknown as typeof document.caretPositionFromPoint;
  getSelection()!.collapse(words, 5);
});
const down = (x: number, y: number, detail = 1, more: MouseEventInit = {}) => startPicking(box, new MouseEvent('mousedown', { clientX: x, clientY: y, detail, buttons: 1, ...more }));
const fire = (type: string, x: number, y: number, buttons = 1) => { const e = new MouseEvent(type, { clientX: x, clientY: y, buttons, bubbles: true, cancelable: true }); window.dispatchEvent(e); return e.defaultPrevented; };
const end = () => getSelection()!.focusOffset;

it('拖着走：浏览器自己那套拦下，选到鼠标底下的字', () => {
  down(150, 105);
  expect(fire('mousemove', 180, 120)).toBe(true);
  expect(end()).toBe(20 + 8);
  expect(frames.length, '在里面不自己滚').toBe(0);
  fire('mouseup', 200, 140, 0);
  expect(end(), '松手的地方也算').toBe(40 + 10);
  expect(fire('mousemove', 110, 110), '松手以后不管了').toBe(false);
});

it('滑到外面：选到离它最近的字；停着不动也接着滚，回到里面就停', () => {
  down(150, 105);
  fire('mousemove', -500, 150);
  expect(end()).toBe(60);
  expect(rolled.at(-1)).toEqual([-40, 0]);
  fire('mousemove', 150, 420);
  const n = rolled.length;
  for (let i = 0; i < 5; i++) frames.splice(0).forEach(f => f());
  expect(rolled.length).toBe(n + 5);
  expect(rolled.at(-1)).toEqual([0, 5]);
  fire('mousemove', 150, 200);
  frames.splice(0).forEach(f => f());
  expect(frames.length).toBe(0);
  fire('mouseup', 150, 200, 0);
});

it('双击、按着 Shift、右键、滚动条上：不接管', () => {
  for (const go of [() => down(150, 105, 2), () => down(150, 105, 1, { shiftKey: true }), () => down(150, 105, 1, { button: 2 }), () => down(305, 150), () => down(150, 405)]) {
    go();
    expect(fire('mousemove', 180, 120)).toBe(false);
    fire('mouseup', 180, 120, 0);
  }
});

it('只点了一下：不动选区；松手没收到也不会一直跟着', () => {
  down(150, 105);
  fire('mouseup', 180, 120, 0);
  expect(end()).toBe(5);
  down(150, 105);
  expect(fire('mousemove', 180, 120, 0)).toBe(false);
  expect(fire('mousemove', 180, 120, 1)).toBe(false);
});
