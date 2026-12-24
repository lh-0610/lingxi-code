import { act, fireEvent } from '@testing-library/react';
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { CardOp, ComposerOp, OuterEvent, OuterOp, PopupView, WaitCard } from '../protocol.gen';
import { place } from './Menu';

const told: { t: string }[] = [];
vi.mock('../shared/bridge', () => ({ send: (e: { t: string }) => told.push(e) }));
let popup: typeof import('./app');
let composer: typeof import('../composer/app');
const add = (tag: string, id: string) => document.body.appendChild(Object.assign(document.createElement(tag), { id }));
const [box, layer, foot] = [add('div', 'composer'), add('div', 'popups'), add('footer', 'foot')];
const $ = <T extends Element = HTMLElement>(s: string) => layer.querySelector<T & HTMLElement>(s)!;
const $$ = (s: string) => [...layer.querySelectorAll<HTMLElement>(s)];
const outside = vi.fn();
const said = () => told.filter(e => /^popup(Press|Enter|Close|Copy)|^projectMenu|^fieldCopied|^textMenu|^inputMenu|^enter$|^paste$|^cardPress/.test(e.t)) as OuterEvent[];
const wait = (ms: number) => act(() => { vi.advanceTimersByTime(ms); });
const input = () => box.querySelector<HTMLTextAreaElement>('#input')!;
const key = (k: string, el: Element = document.activeElement!, more = {}) => fireEvent.keyDown(el, { key: k, ...more });
const press = (el: Element) => { fireEvent.pointerDown(el); if (fireEvent.mouseDown(el)) (el as HTMLElement).focus(); fireEvent.mouseUp(el); fireEvent.click(el); };
const button = (text: string) => $$('.pbtn').filter(b => b.textContent === text).at(-1)!;

const apply = (...batch: OuterOp[]) => act(() => popup.apply(batch));
const compose = (...batch: (ComposerOp | CardOp)[]) => act(() => composer.apply(batch));
const dialog = (over: Partial<PopupView> = {}): PopupView => ({
  id: 'a', kind: 'dialog', title: '删除？', text: '正文', info: '', bullets: [], detail: '', detailLabel: '详情', copyable: true, footnote: '', banner: '', tone: 'error', glyph: 'trash',
  danger: true, stacked: false, focus: 'b0', buttons: [{ key: 'b0', text: '取消', look: 'secondary' }, { key: 'b1', text: '删除', look: 'danger' }], ...over });
const plain = (over: Partial<PopupView> = {}) => dialog({ danger: false, focus: 'b1', buttons: [{ key: 'b0', text: '取消', look: 'secondary' }, { key: 'b1', text: '确定', look: 'primary' }], ...over });
const rename = (over: Partial<PopupView> = {}) => plain({ title: '重命名', glyph: '', field: { label: '标题', text: '旧名', placeholder: '', multiline: false, rows: 4 }, ...over });
const item = (key: string, text: string, over = {}) => ({ key, text, shortcut: '', icon: '', danger: false, checked: false, enabled: true, tip: '', ...over });
const menu = (over: Partial<PopupView> = {}): PopupView => ({ id: 'm', kind: 'menu', x: 10, y: 20, right: false, items: [item('m0', '复制'), item('', ''), item('m2', '灰的', { enabled: false }), item('m3', '全选')], ...over });
const card = (id = 'c'): WaitCard => ({ id, kind: 'command', icon: '', title: '执行？', badge: '', danger: false, desc: '', hint: '', warn: false, placeholder: '', text: '', body: [['', 'git']],
  buttons: [{ key: 'allow', text: '允许', number: 1, look: 'main', tip: '', enabled: true }] });
/** 弹出来，等过了刚露出来那半秒。 */
const show = (view: PopupView) => { apply(['popup', view]); wait(600); told.length = 0; };

beforeAll(async () => {
  vi.useFakeTimers({ toFake: ['performance', 'setTimeout', 'clearTimeout'] });
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  vi.stubGlobal('CSS', { highlights: new Map() });
  popup = await import('./app');
  composer = await import('../composer/app');
  act(() => { composer.mount(box); popup.mount(layer, foot); });
  compose(['composer', '说点什么']);
  addEventListener('keydown', e => { if (!e.defaultPrevented) outside(e.key); });
});
afterAll(() => vi.useRealTimers());
beforeEach(() => {
  for (const id of ['a', 'b', 'm', 'm2']) apply(['popupGone', id]);
  compose(['waitCards', [], false]);
  input().value = '';
  act(() => input().focus());
  wait(5000);                             // 上一条打的字不算「刚刚」
  fireEvent.pointerDown(document.body);
  told.length = 0;
  outside.mockClear();
});

describe('画', () => {
  it('标题、正文、路径、报错、文件名都是纯文本', () => {
    const nasty = '<img src=x onerror=1><b>x</b>';
    apply(['popup', dialog({ title: nasty, text: nasty, info: nasty, bullets: [[nasty, 'D:/<i>x</i>']], detail: nasty, detailLabel: nasty, footnote: nasty, banner: nasty,
      buttons: [{ key: 'b0', text: nasty, look: 'secondary' }], field: { label: nasty, text: nasty, placeholder: nasty, multiline: true, rows: 3 }, note: nasty })]);
    expect(layer.querySelectorAll('img, i, .pcard b b')).toHaveLength(0);
    for (const s of ['.pcard b', '.ptext', '.pwords .pinfo', '.pdetail pre', '.pbanner > span:last-child', '.pfoot', '.pnote', '.pbtn', '.pfield .pcap']) expect($(s).textContent, s).toBe(nasty);
    expect($('li').textContent).toBe(`${nasty}D:/<i>x</i>`);
    expect($<HTMLTextAreaElement>('.pinput').value).toBe(nasty);
    apply(['popupGone', 'a'], ['popup', { id: 'b', kind: 'sheet', title: nasty, text: nasty, copyable: true, buttons: [], focus: '' }]);
    expect([$('header b').textContent, $('.plong').textContent]).toEqual([nasty, nasty]);
    apply(['popupGone', 'b'], ['popup', menu({ items: [item('m0', nasty, { shortcut: nasty })] })]);
    expect($('.pitem').textContent).toBe(nasty);
    expect(layer.querySelectorAll('img, i')).toHaveLength(0);
  });

  it('读屏认得出是什么、标题是哪句；危险的是 alertdialog', () => {
    apply(['popup', dialog()]);
    const el = $('.pcard');
    expect([el.getAttribute('role'), el.getAttribute('aria-modal'), document.getElementById(el.getAttribute('aria-labelledby')!)!.textContent]).toEqual(['alertdialog', 'true', '删除？']);
    apply(['popupGone', 'a'], ['popup', menu({ items: [item('m0', '甲', { checked: true }), item('m1', '乙', { enabled: false })] })]);
    expect($$('.pmenu > div').map(e => [e.getAttribute('role'), e.getAttribute('aria-checked'), e.getAttribute('aria-disabled')])).toEqual([['menuitemcheckbox', 'true', null], ['menuitem', null, 'true']]);
  });

  it('画出来报一声；画不出来的当场算取消，不连累别的', () => {
    const quiet = vi.spyOn(console, 'error').mockImplementation(() => {});
    apply(['popup', dialog()], ['popup', dialog({ id: 'b', bullets: 1 as never, buttons: 1 as never })]);
    expect(told.filter(e => /^popup/.test(e.t))).toEqual([{ t: 'popupDrawn', id: 'a' }, { t: 'popupClose', id: 'b' }]);
    quiet.mockRestore();
  });

  it('底下那行：点了弹项目菜单，不拿走键盘', () => {
    apply(['footer', '当前项目 <b>', '提示', '用量 1', '']);
    const b = foot.querySelector('button')!;
    expect([b.textContent, b.title, foot.querySelector('span')!.textContent]).toEqual(['当前项目 <b>', '提示', '用量 1']);
    expect(fireEvent.mouseDown(b)).toBe(false);
    fireEvent.click(b);
    expect(said()).toEqual([{ t: 'projectMenu' }]);
  });
});

describe('危险操作', () => {
  it('一打开焦点在取消上；回车报上去的是焦点在哪，算哪个由 Python 定', () => {
    show(dialog());
    expect(document.activeElement).toBe(button('取消'));
    key('Enter');
    button('删除').focus();
    expect(key('Enter'), '拦下，浏览器不会替它点').toBe(false);
    expect(said()).toEqual([{ t: 'popupEnter', id: 'a', on: 'b0', text: '' }, { t: 'popupEnter', id: 'a', on: 'b1', text: '' }]);
  });

  it('有「复制」时焦点停在它上面，回车也还是取消', () => {
    show(dialog({ detail: 'D:/x' }));
    $('.pcopy').focus();
    expect(key('Enter')).toBe(false);
    expect(said()).toEqual([{ t: 'popupEnter', id: 'a', on: '', text: '' }]);
  });

  it('底下的勾选框：勾上、取消各报一次；焦点在它上面时空格是勾它，回车照旧按默认按钮', () => {
    show(dialog({ danger: false, check: '记住' }));
    const tick = $<HTMLInputElement>('.ptick input');
    expect(document.activeElement, '一打开不停在它上面').not.toBe(tick);
    fireEvent.click(tick);
    fireEvent.click(tick);
    tick.focus();
    expect(key(' ', tick), '放给浏览器去勾').toBe(true);
    expect(key('Enter', tick)).toBe(false);
    expect(told.filter(e => /popup(Check|Enter)/.test(e.t))).toEqual([{ t: 'popupCheck', id: 'a', on: true }, { t: 'popupCheck', id: 'a', on: false }, { t: 'popupEnter', id: 'a', on: '', text: '' }]);
  });

  it('刚弹出来的半秒里点了不算；按下时还没到、松开时到了也不算', () => {
    apply(['popup', dialog()]);
    press(button('删除'));
    wait(490);
    fireEvent.pointerDown(button('删除'));
    wait(50);
    fireEvent.click(button('删除'));
    expect(said()).toEqual([]);
    press(button('删除'));
    expect(said()).toEqual([{ t: 'popupPress', id: 'a', key: 'b1', text: '' }]);
  });

  it('Tab 走到按钮上按空格也算，但刚弹出来那半秒、按住不放的不算', () => {
    apply(['popup', dialog()]);
    key('Tab');
    expect(document.activeElement).toBe(button('删除'));
    expect(key(' '), '拦下').toBe(false);
    fireEvent.pointerDown($('.pcard'));                              // 早早按了一下空白处，不影响后面用键盘点的
    act(() => button('删除').focus());
    wait(600);
    expect(key(' ', button('删除'), { repeat: true })).toBe(false);
    expect(key(' ', button('删除')), '放给浏览器去点').toBe(true);
    fireEvent.click(button('删除'));
    expect(said()).toEqual([{ t: 'popupPress', id: 'a', key: 'b1', text: '' }]);
  });
});

describe('键盘只归最上面那个', () => {
  it('底下的输入框、确认卡、窗口的快捷键一个也收不到；焦点被拿走了就拿回来', () => {
    compose(['waitCards', [card()], true]);
    wait(600);
    expect(box.querySelector('.gate.keys'), '卡正拿着快捷键').toBeTruthy();
    show(dialog());
    expect(box.querySelector('.gate.keys')).toBeNull();
    for (const k of ['Enter', '1', 'Escape', 'F3', 'a']) expect(key(k, input()), k).toBe(false);
    expect(said(), '焦点不在弹窗里时按的回车也不算按了它').toEqual([{ t: 'popupClose', id: 'a' }]);
    expect(outside).not.toHaveBeenCalled();
    act(() => input().focus());                                      // 比如确认卡收起时把键盘还给输入框
    expect($('.pcard').contains(document.activeElement)).toBe(true);
    apply(['popupGone', 'a']);
    expect(document.activeElement).toBe(input());
    key('1', input());
    expect(told.filter(e => e.t === 'cardPress'), '弹窗收起以后要点一下卡才算').toEqual([]);
    fireEvent.click(box.querySelector('.gate button')!);
    expect(told.filter(e => e.t === 'cardPress'), '卡又露出来：重新等半秒').toEqual([]);
    wait(600);
    fireEvent.click(box.querySelector('.gate button')!);
    expect(told.filter(e => e.t === 'cardPress')).toHaveLength(1);
  });

  it('开着时来的确认卡拿不到键盘', () => {
    show(dialog());
    compose(['waitCards', [card()], true]);
    wait(600);
    expect(box.querySelector('.gate.keys')).toBeNull();
    apply(['popupGone', 'a']);
    key('1', input());
    expect(told.filter(e => e.t === 'cardPress')).toEqual([]);
  });

  it('叠着的：只认最上面；上面收起以后焦点回到底下原来的地方，重新等半秒', () => {
    show(rename());
    const field = $<HTMLInputElement>('.pinput');
    apply(['popup', dialog({ id: 'b' })]);
    wait(600);
    expect(document.activeElement).toBe(button('取消'));
    key('Escape');
    press($$('.pbtn')[1]!);                                         // 底下那个的「确定」
    expect(said()).toEqual([{ t: 'popupClose', id: 'b' }]);
    apply(['popupGone', 'b']);
    expect(document.activeElement).toBe(field);
    told.length = 0;
    press(button('确定'));
    expect(said()).toEqual([]);
    wait(600);
    press(button('确定'));
    expect(said()).toEqual([{ t: 'popupPress', id: 'a', key: 'b1', text: '旧名' }]);
  });

  it('底下的先没了：上面收起时焦点直接回到最开始的地方', () => {
    const from = document.body.appendChild(document.createElement('button'));
    act(() => from.focus());
    show(dialog());
    apply(['popup', dialog({ id: 'b' })], ['popupGone', 'a'], ['popupGone', 'b']);
    expect(document.activeElement).toBe(from);
    from.remove();
  });

  it('刚在卡上按过键时弹出来：键盘还在输入框，卡也不再接快捷键', () => {
    compose(['waitCards', [card()], true]);
    wait(600);
    expect(key('9', input()), '归卡管').toBe(false);
    apply(['popup', dialog()]);
    expect([document.activeElement, box.querySelector('.gate.keys')]).toEqual([input(), null]);
    key('1', input());
    expect(told.filter(e => e.t === 'cardPress')).toEqual([]);
  });

  it('Tab 只在里面转，× 不算一站；Esc 和 × 随时都算', () => {
    apply(['popup', dialog({ detail: 'x' })]);
    const seen = [];
    for (let i = 0; i < 4; i++) { seen.push(document.activeElement!.textContent); key('Tab'); }
    key('Tab', document.activeElement!, { shiftKey: true });
    expect([seen, document.activeElement!.textContent]).toEqual([['取消', '删除', '复制', '取消'], '取消']);
    key('Escape');
    fireEvent.click($('.pclose'));
    expect(said()).toEqual([{ t: 'popupClose', id: 'a' }, { t: 'popupClose', id: 'a' }]);
  });

  it('点遮罩不算取消，也不拿走焦点', () => {
    show(dialog());
    expect(fireEvent.mouseDown($('.pscrim'))).toBe(false);
    fireEvent.click($('.pscrim'));
    expect([said(), document.activeElement]).toEqual([[], button('取消')]);
  });
});

describe('打字的时候弹出来', () => {
  const type = (ch: string) => { const went = key(ch, input()); if (went) fireEvent.input(input(), { target: { value: input().value + ch } }); return went; };

  it('字接着进原来的框，回车发不出去、也按不到按钮上；停手两秒才拿键盘，还是不停在按钮上', () => {
    type('a');
    apply(['popup', plain({ tone: 'error' })]);
    expect(document.activeElement).toBe(input());
    for (let i = 0; i < 4; i++) { wait(600); expect(type('b')).toBe(true); }
    expect(input().value).toBe('abbbb');
    expect(key('Enter', input())).toBe(false);
    expect(document.activeElement).toBe(input());
    wait(1800);
    expect(document.activeElement, '还没到两秒').toBe(input());
    wait(400);
    expect(document.activeElement).toBe($('.pcard'));
    for (const k of ['Enter', ' ', 'c']) expect(key(k)).toBe(false);
    expect([said(), input().value]).toEqual([[], 'abbbb']);
    key('Tab');
    wait(600);
    key('Enter');
    expect(said(), '自己走到按钮上再按才算').toEqual([{ t: 'popupEnter', id: 'a', on: 'b0', text: '' }]);
  });

  it('字打在侧栏浏览器的网页里（外壳说的）：一样等停手两秒，不停在按钮上；来的卡不接快捷键，接着的也放手', () => {
    const elsewhere = () => act(() => { dispatchEvent(new Event('lx-elsewhere')); });
    compose(['waitCards', [card()], true]);
    expect(document.querySelector('.gate.keys')).not.toBeNull();
    elsewhere();
    expect(document.querySelector('.gate.keys')).toBeNull();
    compose(['waitCards', [], false], ['waitCards', [card('d')], true]);
    expect(document.querySelector('.gate.keys')).toBeNull();
    apply(['popup', dialog()]);
    for (let i = 0; i < 3; i++) { wait(1500); elsewhere(); }
    expect(layer.contains(document.activeElement)).toBe(false);
    wait(2300);
    expect(document.activeElement).toBe($('.pcard'));
    key('Enter');
    expect(said()).toEqual([]);
  });

  it('正在选字：不打断，选多久等多久', () => {
    fireEvent.compositionStart(input());
    apply(['popup', dialog()]);
    for (let i = 0; i < 5; i++) { wait(3000); expect(key('Process', input(), { keyCode: 229, isComposing: true })).toBe(true); }
    expect(document.activeElement).toBe(input());
    key('Enter', input(), { keyCode: 229, isComposing: true });
    expect([said(), told.filter(e => e.t === 'enter')], '上屏的回车归输入法').toEqual([[], []]);
    fireEvent.compositionEnd(input());
    wait(2300);
    expect([document.activeElement, said()]).toEqual([$('.pcard'), []]);
  });

  it('打字时接连来两个：上面的收起以后，底下的照样等停手了再拿键盘', () => {
    type('a');
    apply(['popup', plain()], ['popup', plain({ id: 'b' })], ['popupGone', 'b']);
    wait(1000);
    expect(document.activeElement).toBe(input());
    wait(1300);
    expect(document.activeElement).toBe($('.pcard'));
  });

  it('点一下弹窗就归它；点在按钮上的那一下照样算', () => {
    type('a');
    apply(['popup', plain()]);
    wait(600);
    press(button('确定'));
    expect(said()).toEqual([{ t: 'popupPress', id: 'a', key: 'b1', text: '' }]);
    key('Enter');
    expect(said().at(-1)).toEqual({ t: 'popupEnter', id: 'a', on: 'b1', text: '' });
  });

  it('一直没拿过键盘就收起了：焦点原地不动', () => {
    type('a');
    apply(['popup', plain()], ['popupGone', 'a']);
    expect(document.activeElement).toBe(input());
    expect(type('b')).toBe(true);
  });

  it('刚好那时按的 Esc 不是冲着它的；过了半秒才算', () => {
    type('a');
    apply(['popup', plain()]);
    expect(key('Escape', input())).toBe(false);
    expect(said()).toEqual([]);
    wait(600);
    key('Escape', input());
    expect(said()).toEqual([{ t: 'popupClose', id: 'a' }]);
  });

  it('打完字又用鼠标点出来的：马上拿键盘', () => {
    type('a');
    fireEvent.pointerDown(document.body);
    apply(['popup', dialog()]);
    expect(document.activeElement).toBe(button('取消'));
  });

  it('没在打字时弹出来、这时才开始打：夹在字里的空格、回车不算', () => {
    apply(['popup', plain()]);
    expect(document.activeElement).toBe(button('确定'));
    for (const k of ['h', 'i', ' ', 'y', 'o', 'Enter']) { wait(400); expect(key(k)).toBe(false); }
    expect(said()).toEqual([]);
    wait(600);
    key('Enter');
    expect(said()).toEqual([{ t: 'popupEnter', id: 'a', on: 'b1', text: '' }]);
  });
});

describe('填字', () => {
  it('一打开就全选着旧的，回车交，报的是框里现在的字；选字时的回车不算', () => {
    show(rename());
    const field = $<HTMLInputElement>('.pinput');
    expect([document.activeElement, field.selectionStart, field.selectionEnd]).toEqual([field, 0, 2]);
    fireEvent.compositionStart(field);
    field.value = 'xin';
    fireEvent(field, new InputEvent('input', { bubbles: true, isComposing: true }));
    expect(key('Enter', field, { isComposing: true })).toBe(true);
    expect(told.filter(e => /popup(Text|Enter)/.test(e.t))).toEqual([]);
    field.value = '新';
    fireEvent.compositionEnd(field);
    key('Enter');
    expect(told.filter(e => /popup(Text|Enter)/.test(e.t))).toEqual([{ t: 'popupText', id: 'a', text: '新' }, { t: 'popupEnter', id: 'a', on: '', text: '新' }]);
  });

  it('回车交了以后紧接着弹出来的报错：不当成还在打字', () => {
    show(rename());
    key('x', $('.pinput'));
    key('Enter');
    apply(['popupGone', 'a'], ['popup', plain({ id: 'b' })]);
    expect(document.activeElement).toBe(button('确定'));
    apply(['popupGone', 'b'], ['popup', rename()]);
    key('x', $('.pinput'));
    key('Escape');
    apply(['popupGone', 'a'], ['popup', plain({ id: 'b' })]);
    expect(document.activeElement, 'Esc 收起的也一样').toBe(button('确定'));
  });

  it('多行：回车换行，Ctrl+回车交；字数超了「保存」点不了', () => {
    show(rename({ kind: 'sheet', field: { label: '', text: '一\n二', placeholder: '', multiline: true, rows: 9 }, note: '2 / 10 字' }));
    const field = $<HTMLTextAreaElement>('.pinput');
    expect([key('Enter', field), key('Enter', field, { ctrlKey: true })]).toEqual([true, false]);
    expect(said()).toEqual([{ t: 'popupEnter', id: 'a', on: '', text: '一\n二' }]);
    apply(['popupNote', 'a', '11 / 10 字', true, false]);
    expect([$('.pnote').textContent, $('.pnote').className, button('确定').hasAttribute('disabled'), field.value]).toEqual(['11 / 10 字', 'pnote bad', true, '一\n二']);
    apply(['popupNote', '别的', 'x', true, true]);
    expect($('.pnote').textContent).toBe('11 / 10 字');
  });

  it('右键菜单里选的，对刚才那个框做；收起菜单以后焦点还在框里', () => {
    const ran: unknown[] = [];
    document.execCommand = ((...a: unknown[]) => { ran.push(a); return true; }) as never;
    show(rename());
    const field = $<HTMLInputElement>('.pinput');
    field.setSelectionRange(0, 1);
    fireEvent.contextMenu(field, { clientX: 5, clientY: 6 });
    expect(said()).toEqual([{ t: 'inputMenu', x: 5, y: 6, selected: true, empty: false, undo: false, redo: false }]);
    apply(['popup', menu()], ['popupGone', 'm'], ['fieldDo', 'cut', '']);
    expect([document.activeElement, said().at(-1), ran.at(-1)]).toEqual([field, { t: 'fieldCopied', text: '旧' }, ['delete']]);
    apply(['fieldDo', 'paste', '贴的']);
    expect(ran.at(-1)).toEqual(['insertText', false, '贴的']);
    apply(['fieldDo', 'selectAll', '']);
    expect([field.selectionStart, field.selectionEnd]).toEqual([0, 2]);
    apply(['popupGone', 'a']);
    fireEvent.contextMenu(input());
    apply(['fieldDo', 'paste', '贴的']);
    expect(said().at(-1), '主输入框的粘贴照旧由 Python 读（图片、文件）').toEqual({ t: 'paste' });
  });
});

it('复制的是 Python 自己那份，网页只说要复制；字变「已复制」一会儿', () => {
  show(dialog({ detail: 'D:/x' }));
  fireEvent.click($('.pcopy'));
  expect([said(), $('.pcopy').textContent]).toEqual([[{ t: 'popupCopy', id: 'a' }], '已复制']);
  wait(1600);
  expect($('.pcopy').textContent).toBe('复制');
});

describe('菜单', () => {
  it('方向键跳过分隔线和灰的，回车选；一打开哪项也没选中', () => {
    apply(['popup', menu()]);
    key('Enter');
    expect(said()).toEqual([]);
    key('ArrowDown');
    key('ArrowDown');
    expect(document.activeElement!.textContent).toBe('全选');
    key('ArrowDown');
    key('End');
    key('Enter');
    expect(said()).toEqual([{ t: 'popupPress', id: 'm', key: 'm3', text: '' }]);
    key('Home');
    key('ArrowUp');
    expect(document.activeElement!.textContent).toBe('全选');
  });

  it('点灰的不算；点外面、Esc、Tab、窗口失去焦点、变了大小都是没选，点外面的那一下不往下落', () => {
    apply(['popup', menu()]);
    fireEvent.click($$('.pmenu > div')[1]!);
    fireEvent.mouseMove($$('.pmenu > div')[1]!);
    expect([said(), document.activeElement]).toEqual([[], $('.pmenu')]);
    fireEvent.mouseMove($$('.pmenu > div')[0]!);
    expect(document.activeElement).toBe($$('.pmenu > div')[0]);
    expect(fireEvent.mouseDown($('.pback'))).toBe(false);
    key('Escape');
    key('Tab');
    fireEvent(window, new Event('blur'));
    fireEvent(window, new Event('resize'));
    expect(said()).toEqual(Array(5).fill({ t: 'popupClose', id: 'm' }));
    apply(['popupGone', 'm']);
    told.length = 0;
    fireEvent(window, new Event('blur'));
    expect(said()).toEqual([]);
  });

  it('打着字点右键也马上归它，收起后接着打', () => {
    key('a', input());
    apply(['popup', menu()]);
    expect(document.activeElement).toBe($('.pmenu'));
    apply(['popupGone', 'm']);
    expect(document.activeElement).toBe(input());
  });

  it('在外面点右键：收起这个，在那儿再弹', () => {
    apply(['popup', menu()]);
    const other = vi.fn();
    document.elementFromPoint = () => box;
    box.addEventListener('contextmenu', other);
    fireEvent.mouseDown($('.pback'), { button: 2 });
    fireEvent.contextMenu($('.pback'), { clientX: 33, clientY: 44 });
    expect([said(), other.mock.calls[0]![0].clientX, other.mock.calls[0]![0].clientY]).toEqual([[{ t: 'popupClose', id: 'm' }], 33, 44]);
    box.removeEventListener('contextmenu', other);
  });

  it.each<[string, [number, number, boolean, number, number], [number, number]]>([
    ['往右下', [100, 100, false, 200, 150], [100, 100]],
    ['右边放不下：翻到左边', [900, 100, false, 200, 150], [700, 100]],
    ['底下放不下：翻上去', [100, 700, false, 200, 150], [100, 550]],
    ['右上角对着', [300, 100, true, 200, 150], [100, 100]],
    ['右上角对着、左边放不下：贴左边', [100, 100, true, 200, 150], [8, 100]],
    ['比上面下面都高：贴着底', [100, 400, false, 200, 600], [100, 192]],
    ['比窗口还高：从顶上开始，里面滚', [100, 400, false, 200, 784], [100, 8]],
  ])('%s', (_name, [x, y, right, w, h], at) => expect(place(x, y, right, w, h, 1000, 800)).toEqual(at));
});

describe('窗口收在托盘里、最小化', () => {
  let hidden = false;
  const tuck = (on: boolean) => { hidden = on; act(() => { document.dispatchEvent(new Event('visibilitychange')); }); };
  beforeEach(() => { Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden }); });
  const presses = () => said().filter(e => e.t === 'popupPress' || e.t === 'popupEnter');

  it('露出来以后重新等半秒，也不停在按钮上：接着敲的回车不算', () => {
    show(plain());
    expect(document.activeElement).toBe(button('确定'));
    tuck(true);
    tuck(false);
    press(button('确定'));
    expect(presses()).toEqual([]);
    apply(['popupGone', 'a']);
    show(plain());
    tuck(true);
    tuck(false);
    wait(600);
    key('Enter');
    key(' ');
    expect(presses()).toEqual([]);
    press(button('确定'));
    expect(presses()).toEqual([{ t: 'popupPress', id: 'a', key: 'b1', text: '' }]);
  });

  it('收着的时候弹的：不停在按钮上，点了、按 Tab 走过去才算', () => {
    tuck(true);
    apply(['popup', plain()]);
    tuck(false);
    wait(600);
    key('Enter');
    expect(presses()).toEqual([]);
    key('Tab');
    key('Enter');
    expect(presses().length).toBe(1);
  });

  it('正填着的框：字还在，光标还在里面', () => {
    show(rename());
    const field = $<HTMLInputElement>('.pinput');
    field.value = '写了一半';
    tuck(true);
    tuck(false);
    expect([document.activeElement, field.value]).toEqual([field, '写了一半']);
  });
});

describe('看大图', () => {
  const picture = (id = 'a'): PopupView => ({ id, kind: 'picture' });
  it('先压暗，画好了补上来；打不开也说', () => {
    apply(['popup', picture()]);
    expect($('.ppic').textContent).toBe('正在打开');
    apply(['popupPicture', 'a', 'data:image/png;base64,AA==', 300, 200]);
    const img = $<HTMLImageElement>('.ppic img');
    expect([img.getAttribute('src'), img.width, img.height, $('.ppic').textContent]).toEqual(['data:image/png;base64,AA==', 300, 200, '']);
    apply(['popupPicture', 'a', '', 0, 0]);
    expect($('.ppic').textContent).toBe('这张图打不开');
    apply(['popupPicture', 'gone', 'data:image/png;base64,BB==', 1, 1]);
    expect($$('.ppic img')).toHaveLength(0);
  });

  it('点哪儿都收起、Esc 收起；双击打开时第二下不算', () => {
    apply(['popup', picture()]);
    press($('.ppic'));
    expect(said()).toEqual([]);
    wait(600);
    press($('.ppic'));
    expect(said()).toEqual([{ t: 'popupClose', id: 'a' }]);
    told.length = 0;
    key('Escape');
    expect(said()).toEqual([{ t: 'popupClose', id: 'a' }]);
  });

  it('开着时底下的卡和输入框收不到键，收起后键盘还回去', () => {
    compose(['waitCards', [card()], true]);
    show(picture());
    for (const k of ['1', 'Enter', ' ', 'x']) key(k);
    expect([input().value, outside.mock.calls, said().filter(e => e.t !== 'popupEnter')]).toEqual(['', [], []]);
    apply(['popupGone', 'a']);
    expect(document.activeElement).toBe(input());
  });
});
