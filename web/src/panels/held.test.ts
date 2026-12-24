import { beforeEach, expect, it, vi } from 'vitest';

const marks = new Map<string, unknown>();
vi.stubGlobal('CSS', { highlights: marks });
vi.stubGlobal('Highlight', class { constructor(public range: Range) {} });
vi.mock('../shared/bridge', () => ({ send: () => {} }));
const { held, pickAll, pickedText, press, release } = await import('./held');
const editor = await import('../composer/editor');

document.body.innerHTML = '<div id="wrap"><textarea id="input"></textarea></div><div id="tab"><div class="diff"><div class="dblock"><div class="dno">1</div><div>甲乙丙丁\n</div></div></div></div>'
  + '<p>别处</p><button>不拿焦点</button><div class="diff" id="two">另一份</div>';
const $ = <T extends Element = HTMLElement>(s: string) => document.querySelector<T & HTMLElement>(s)!;
const input = $<HTMLTextAreaElement>('#input'), box = $('.diff'), words = $('.dblock > div:not(.dno)').firstChild!;
editor.adopt(input);
$('button').addEventListener('mousedown', e => e.preventDefault());

const fire = (at: Element, kind: string) => at.dispatchEvent(new MouseEvent(kind, { bubbles: true, cancelable: true }));
/** 从第几个字拖到第几个字，松手。 */
async function pick(from: number, to: number) {
  press(box, 1, 1);
  fire(box, 'mousedown');
  getSelection()!.setBaseAndExtent(words, from, words, to);
  fire(box, 'mouseup');
  await new Promise(r => setTimeout(r));
  getSelection()!.removeAllRanges();    // 键盘一走，真浏览器就不再选着正文里的字了；jsdom 不会
}
function copy(at: Element = document.activeElement!) {
  const got: string[] = [], e = Object.assign(new Event('copy', { bubbles: true, cancelable: true }), { clipboardData: { setData: (_: string, t: string) => got.push(t) } });
  at.dispatchEvent(e);
  return got[0];
}
beforeEach(() => { release(); input.value = ''; input.focus(); $('#tab').hidden = false; });

it('松了手键盘就回输入框，选中的样子还在，Ctrl+C 复制它', async () => {
  await pick(1, 3);
  expect(document.activeElement).toBe(input);
  expect(marks.has('picked')).toBe(true);
  expect(copy()).toBe('乙丙');
});

it('只点一下：没选中什么，复制不归它管', async () => {
  await pick(2, 2);
  expect(document.activeElement).toBe(input);
  expect(marks.has('picked')).toBe(false);
  expect(copy()).toBeUndefined();
});

it('只点一下：键盘当场就还，马上打的字不会落空', () => {
  press(box, 1, 1);
  box.tabIndex = 0;
  box.focus();
  getSelection()!.collapse(words, 2);
  fire(box, 'mouseup');
  fire(box, 'click');
  expect(document.activeElement).toBe(input);
});

it('回到按下之前打字的那个框，不一定是输入框', async () => {
  const other = $('#wrap').appendChild(document.createElement('input'));
  other.focus();
  await pick(1, 3);
  expect(document.activeElement).toBe(other);
  other.remove();
});

it.each(['input', 'compositionstart'])('打了字就不选了：%s', async kind => {
  await pick(1, 3);
  input.dispatchEvent(new Event(kind, { bubbles: true }));
  expect([held(), marks.has('picked'), copy()]).toEqual([null, false, undefined]);
});

it('在别处按了鼠标就不选了；不拿焦点的按钮不算', async () => {
  await pick(1, 3);
  fire($('button'), 'mousedown');
  expect(copy()).toBe('乙丙');
  fire($('p'), 'mousedown');
  expect(copy()).toBeUndefined();
});

it('输入框里后来又选了字：Ctrl+C 归输入框；按下之前就选着的不算', async () => {
  input.value = '一二三';
  input.setSelectionRange(0, 2);
  await pick(1, 3);
  expect(copy()).toBe('乙丙');
  input.setSelectionRange(1, 3);
  expect(copy()).toBeUndefined();
});

it('Ctrl+A 选整份，行号不算；没选着的时候归输入框', async () => {
  const all = () => input.dispatchEvent(new KeyboardEvent('keydown', { key: 'a', ctrlKey: true, bubbles: true, cancelable: true }));
  expect(all()).toBe(true);
  await pick(1, 3);
  expect(all()).toBe(false);
  expect(copy()).toBe('甲乙丙丁\n');
  expect(document.activeElement).toBe(input);
});

it('切到别的标签、内容换掉了：复制不到看不见的字，切回来还选着', async () => {
  await pick(1, 3);
  $('#tab').hidden = true;
  expect(copy()).toBeUndefined();
  $('#tab').hidden = false;
  expect(copy()).toBe('乙丙');
  const old = [...box.childNodes];
  box.replaceChildren('新的');
  expect(copy()).toBeUndefined();
  box.replaceChildren(...old);
});

it('再按下时换回浏览器自己的选择，按住 Shift 才接得上；在另一份上按下不带过去', async () => {
  await pick(3, 1);
  press(box, 1, 1);
  const s = getSelection()!;
  expect([s.anchorOffset, s.focusOffset, s.anchorNode]).toEqual([3, 1, words]);
  expect(pickedText(), '还没松手也照样认').toBe('乙丙');
  await pick(1, 3);
  s.removeAllRanges();
  press($('#two'), 1, 1);
  expect([s.rangeCount, held()]).toEqual([0, null]);
});

it('拖滚动条：选中的还在，键盘不动', async () => {
  await pick(1, 3);
  const size = vi.spyOn(box, 'clientWidth', 'get').mockReturnValue(100), high = vi.spyOn(box, 'clientHeight', 'get').mockReturnValue(100);
  press(box, 105, 50);
  expect(held()).not.toBeNull();
  press(box, 50, 105);
  expect(held()).not.toBeNull();
  size.mockRestore(); high.mockRestore();
});

it('刚松开右键就全选：前面那一下还没定完，不能把选中的清掉', async () => {
  press(box, 1, 1);
  fire(box, 'mouseup');
  pickAll(box);
  getSelection()!.removeAllRanges();
  await new Promise(r => setTimeout(r));
  expect(pickedText()).toBe('甲乙丙丁\n');
});

it('右键菜单里的全选也一样：键盘不留在正文上', () => {
  pickAll(box);
  expect([pickedText(), document.activeElement]).toEqual(['甲乙丙丁\n', input]);
});
