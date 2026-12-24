import { act, fireEvent } from '@testing-library/react';
import { beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { FileShell, PanelEvent, PanelOp, PanelTab } from '../protocol.gen';

const told: PanelEvent[] = [];
vi.mock('../shared/bridge', () => ({ send: (e: PanelEvent) => told.push(e) }));
let apply: (...batch: PanelOp[]) => void;
const at = document.createElement('section');
const $ = <T extends Element = HTMLElement>(s: string) => at.querySelector<T & HTMLElement>(s)!;
const all = (s: string) => [...at.querySelectorAll<HTMLElement>(s)];
const captured = new Set<number>();
beforeAll(async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  Object.assign(Element.prototype, {
    scrollIntoView: vi.fn(), setPointerCapture: (id: number) => captured.add(id), hasPointerCapture: (id: number) => captured.has(id),
  });
  document.body.append(at);
  const app = await import('./app');
  act(() => app.mount(at, document.createElement('aside')));
  apply = (...batch) => act(() => app.apply(batch));
});
beforeEach(() => { told.length = 0; captured.clear(); });

const tab = (key: string, over: Partial<PanelTab> = {}): PanelTab => ({ key, text: key, tip: '', close: `关闭 ${key}`, icon: '', busy: false, wants: false, current: false, ...over });
const show = (tabs: PanelTab[], over: Partial<FileShell> = {}) => apply(['fileShell', { tabs, web: false, expanded: false, banner: '', said: '', path: '', hint: '', body: '', at: '', ...over }]);
const tool = (tip: string) => all('button').find(b => b.title.startsWith(tip))!;

it('点标签和 × 报的是它自己的编号，不拿走焦点', () => {
  show([tab('p1', { text: 'a.py' }), tab('p2', { text: 'b.py', current: true })]);
  const [pick, close] = all('.ftab')[0]!.querySelectorAll('button');
  expect(fireEvent.mouseDown(pick!) || fireEvent.mouseDown(close!), '焦点留在输入框').toBe(false);
  fireEvent.click(all('.ftab')[0]!);
  expect(told.splice(0), '标签上哪儿都能点，不只是字上面').toEqual([{ t: 'pickTab', key: 'p1' }]);
  fireEvent.click(pick!);
  fireEvent.click(close!);
  expect(told).toEqual([{ t: 'pickTab', key: 'p1' }, { t: 'closeTab', key: 'p1' }]);
  expect(all('.cur').map(e => e.textContent)).toEqual(['b.py']);
  expect(all('[role=tab]').map(e => e.getAttribute('aria-selected'))).toEqual(['false', 'true']);
});

it('按下以后标签条变了，松开的还是原来那个', () => {
  show([tab('p1'), tab('p2')]);
  const was = all('.ftab')[1]!.querySelector('button')!;
  show([tab('p2'), tab('p3')]);
  fireEvent.click(was);
  expect(told).toEqual([{ t: 'pickTab', key: 'p2' }]);
});

it('标题、路径、提示里的标签原样显示', () => {
  const bad = '<img src=x onerror=alert(1)><b>x</b>';
  show([tab('p1', { text: bad, tip: bad, busy: true })], { path: `src/${bad}`, hint: bad, banner: 'done', said: bad });
  expect($('.ftab span').textContent).toBe(bad);
  expect($('.fpath').textContent).toBe(`src/${bad}`);
  expect(all('img, b')).toEqual([]);
  expect($('.ftab i'), '灵犀正在操作这个网页').not.toBeNull();
});

it('路径太长省的是目录，文件名留全', () => {
  show([], { path: 'src/ui/web/a.py' });
  expect([$('.mhead').textContent, $('.mtail').textContent]).toEqual(['src/ui/web/', 'a.py']);
  show([], { path: 'a.py' });
  expect($('.mhead')).toBeNull();
  show([]);
  expect($('.fpath')).toBeNull();
});

it('开着网页才有新建和放大；放大报的是要变成哪样', () => {
  show([tab('p1')]);
  expect(all('.fnew, .ftool').map(b => b.title.slice(0, 4))).toEqual(['收起面板']);
  show([tab('p1')], { web: true });
  fireEvent.click(tool('新建网页标签'));
  fireEvent.click(tool('放大浏览器'));
  fireEvent.click(tool('放大浏览器'));
  show([tab('p1')], { web: true, expanded: true });
  fireEvent.click(tool('还原'));
  fireEvent.click(tool('收起面板'));
  expect(told).toEqual([{ t: 'newWebTab' }, { t: 'expandBrowser', on: true }, { t: 'expandBrowser', on: true }, { t: 'expandBrowser', on: false }, { t: 'collapsePanel' }]);
});

it('提示条上的「回到对话」就是还原', () => {
  show([tab('p1')], { web: true, expanded: true, banner: 'confirm', said: '灵犀在等你确认，回到对话里处理' });
  expect($('.fbanner').className).toContain('confirm');
  fireEvent.click($('.fbanner button'));
  expect(told).toEqual([{ t: 'expandBrowser', on: false }]);
});

const pointer = (type: string, x: number, over = {}) => fireEvent($('.edge'), new MouseEvent(type, { bubbles: true, cancelable: true, clientX: x, buttons: 1, ...over }));

it('拖左边缘：按住才算，拖到哪报到哪，松手或者断了报一次；放大着没有这条边', () => {
  show([tab('p1')]);
  pointer('pointerrawupdate', 400);
  expect(told, '没按着只是经过').toEqual([]);
  pointer('pointerdown', 500, { button: 2 });
  expect(told, '右键不算').toEqual([]);
  pointer('pointerdown', 500);
  pointer('pointerrawupdate', 460);
  pointer('pointerrawupdate', 2000);
  pointer('lostpointercapture', 0);
  expect(told).toEqual([{ t: 'grabEdge', panel: 'file', x: 500 }, { t: 'dragEdge', panel: 'file', x: 460 }, { t: 'dragEdge', panel: 'file', x: 2000 }, { t: 'dropEdge', panel: 'file' }]);
  told.length = 0;
  const released = vi.fn();
  Object.assign(Element.prototype, { releasePointerCapture: released });
  pointer('pointerdown', 500);
  pointer('pointerrawupdate', 400, { buttons: 0 });
  expect([told, released.mock.calls.length], '松手那一下没收到：没按着就不跟了').toEqual([[{ t: 'grabEdge', panel: 'file', x: 500 }], 1]);
  show([tab('p1')], { web: true, expanded: true });
  expect($('.edge')).toBeNull();
});

it('标签放不下时两头出箭头', () => {
  show([tab('p1'), tab('p2')]);
  const strip = $('.ftabs');
  Object.defineProperties(strip, { scrollWidth: { value: 900, configurable: true }, clientWidth: { value: 300, configurable: true } });
  fireEvent.scroll(strip);
  expect(all('.fmore').map(b => b.title)).toEqual(['右边还有标签']);
  fireEvent.click(tool('右边还有'));
  fireEvent.scroll(strip);
  expect([strip.scrollLeft, all('.fmore').length]).toEqual([120, 2]);
  fireEvent.wheel(strip, { deltaY: 480 });
  fireEvent.scroll(strip);
  expect(all('.fmore').map(b => b.title)).toEqual(['左边还有标签']);
  Reflect.deleteProperty(strip, 'scrollWidth');
  Reflect.deleteProperty(strip, 'clientWidth');
});

it('这一份画不出来，下一份来了照样画', () => {
  const quiet = vi.spyOn(console, 'error').mockImplementation(() => {});
  apply(['fileShell', { tabs: null } as unknown as FileShell]);
  expect(at.textContent).toContain('没能显示出来');
  show([tab('p1', { text: 'a.py' })]);
  expect($('.ftab').textContent).toBe('a.py');
  quiet.mockRestore();
});
