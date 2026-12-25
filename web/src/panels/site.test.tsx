import { act, fireEvent } from '@testing-library/react';
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { FileShell, PanelEvent, PanelOp, SiteAsk, SiteView } from '../protocol.gen';

const told: PanelEvent[] = [];
vi.mock('../shared/bridge', () => ({ send: (e: PanelEvent) => told.push(e) }));
let apply: (...batch: PanelOp[]) => void;
const at = document.createElement('section');
at.id = 'file';
const $ = <T extends Element = HTMLElement>(s: string) => at.querySelector<T & HTMLElement>(s)!;
const all = (s: string) => [...at.querySelectorAll<HTMLElement>(s)];
const wait = (ms: number) => act(() => { vi.advanceTimersByTime(ms); });
const button = (text: string) => all('button').find(b => b.textContent === text)!;
const tool = (tip: string) => all('.stool').find(b => b.title.startsWith(tip)) as HTMLButtonElement | undefined;
const press = (el: Element) => { fireEvent.pointerDown(el); fireEvent.mouseDown(el); fireEvent.mouseUp(el); fireEvent.click(el); };
const said = (t: string) => told.filter(e => e.t === t);

const blank: SiteView = {
  key: 'w1', url: 'http://a.example/x', loading: false, back: true, forward: false, reload: true, chip: { text: '外部网站', tone: 'warn', tip: '说明' }, says: '', body: 'page',
  services: [], recents: [], fail: null, ask: null, status: null, saved: null, tools: false, toolsHeight: 0, phone: false, frame: null,
};
const shell: FileShell = { tabs: [], web: true, expanded: false, banner: '', said: '', path: '', hint: '', body: 'site', at: 'w1' };
const show = (over: Partial<SiteView> = {}) => apply(['fileShell', shell], ['site', { ...blank, ...over }]);
const box = (over: Partial<SiteAsk> = {}): SiteAsk => ({ id: 'q1', kind: 'confirm', title: '网页要你确认', local: false, host: 'evil.example', text: '删除吗', value: '', note: '', ...over });

beforeAll(async () => {
  vi.useFakeTimers();
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  Object.assign(Element.prototype, { scrollIntoView: vi.fn(), setPointerCapture: vi.fn(), hasPointerCapture: () => true });
  document.body.append(at);
  const app = await import('./app');
  act(() => app.mount(at, document.createElement('aside')));
  apply = (...batch) => act(() => app.apply(batch));
});
afterAll(() => { vi.useRealTimers(); });
beforeEach(() => {
  apply(['site', null]);
  (document.activeElement as HTMLElement | null)?.blur();
  wait(5000);
  told.length = 0;
});

describe('地址栏', () => {
  const input = () => $<HTMLInputElement>('.saddr');
  const type = (text: string) => fireEvent.change(input(), { target: { value: text } });

  it('改到一半不被网页跳转冲掉；回车原样报给 Python；Esc 还原', () => {
    show();
    expect(input().value).toBe('http://a.example/x');
    act(() => input().focus());
    type('b.exa');
    show({ url: 'http://a.example/jumped', loading: true });
    expect(input().value).toBe('b.exa');
    fireEvent.keyDown(input(), { key: 'Escape' });
    expect(input().value).toBe('http://a.example/jumped');
    type(' localhost:5173 ');
    fireEvent.keyDown(input(), { key: 'Enter', repeat: true });
    fireEvent.keyDown(input(), { key: 'Enter', isComposing: true });
    expect(told).toEqual([]);
    fireEvent.keyDown(input(), { key: 'Enter' });
    expect(told).toEqual([{ t: 'siteGo', key: 'w1', text: ' localhost:5173 ' }]);
    expect(document.activeElement).not.toBe(input());
  });

  it('没在改就跟着走；换了标签，上一个改到一半的不带过来', () => {
    show();
    show({ url: 'http://a.example/2' });
    expect(input().value).toBe('http://a.example/2');
    type('半');
    show({ key: 'w2', url: 'http://b.example/' });
    expect(input().value).toBe('http://b.example/');
  });

  it('Python 说了才拿键盘，只认正看着的那个', () => {
    show({ url: '', body: 'empty' });
    apply(['siteAddress', 'w9']);
    expect(document.activeElement).not.toBe(input());
    apply(['siteAddress', 'w1']);
    expect(document.activeElement).toBe(input());
  });

  it('没在改的时候按 Esc 只是放下键盘，不传给窗口（窗口拿它停下灵犀这一轮）', () => {
    show();
    const out = vi.fn();
    document.body.addEventListener('keydown', out);
    act(() => input().focus());
    fireEvent.keyDown(input(), { key: 'Escape' });
    document.body.removeEventListener('keydown', out);
    expect(out).not.toHaveBeenCalled();
    expect(document.activeElement).not.toBe(input());
  });
});

it('工具条：不能退、不能进时灰着；加载时刷新变成停止；网站的字只是字', () => {
  show({ says: '<img src=x onerror=alert(1)>' });
  expect([tool('后退')!.disabled, tool('前进')!.disabled, tool('刷新')!.disabled, tool('停止加载')]).toEqual([false, true, false, undefined]);
  expect($('.ssays').textContent).toBe('<img src=x onerror=alert(1)>');
  expect(at.querySelector('.site img')).toBeNull();
  press(tool('后退')!);
  show({ loading: true });
  press(tool('停止加载')!);
  press(tool('开发者工具')!);
  expect(told).toEqual(['back', 'stop', 'tools'].map(what => ({ t: 'siteDo', key: 'w1', what })));
  expect($('[role=progressbar]')).not.toBeNull();
});

it('手机版：按钮亮着，网页那一框和垫着的截图摆在一处；Ctrl+Shift+M 一样', () => {
  show();
  expect(tool('手机版')!.getAttribute('aria-pressed')).toBe('false');
  press(tool('手机版')!);
  fireEvent.keyDown($('.saddr'), { key: 'M', ctrlKey: true, shiftKey: true });
  expect(said('siteDo')).toEqual([{ t: 'siteDo', key: 'w1', what: 'phone' }, { t: 'siteDo', key: 'w1', what: 'phone' }]);
  const frame = { left: 55, top: 0, width: 390, height: 700 };
  show({ phone: true, frame });
  apply(['siteStill', 'data:image/jpeg;base64,', '', 390]);
  expect(tool('换回电脑版')!.getAttribute('aria-pressed')).toBe('true');
  expect([$('.sphone').style.left, $('.sphone').style.width, $('.sstill').style.left, $('.sstill').style.width]).toEqual(['55px', '390px', '55px', '390px']);
  told.length = 0;
  show({ body: 'empty', url: '', reload: false });
  expect(tool('手机版')!.disabled).toBe(true);
  fireEvent.keyDown($('.saddr'), { key: 'M', ctrlKey: true, shiftKey: true });
  expect(told).toEqual([]);
});

it('按 F12 是开发者工具，不往外传成「调试」', () => {
  show();
  const out = vi.fn();
  document.body.addEventListener('keydown', out);
  fireEvent.keyDown($('.saddr'), { key: 'F12' });
  document.body.removeEventListener('keydown', out);
  expect(told).toEqual([{ t: 'siteDo', key: 'w1', what: 'tools' }]);
  expect(out).not.toHaveBeenCalled();
});

it('空白页、打不开的页：点了哪一行、哪个按钮', () => {
  show({ body: 'empty', services: [{ key: 'r0', title: 'localhost:1', note: 'npm', tip: '' }], recents: [{ key: 'r1', title: '<b>标题</b>', note: 'a.b/c', tip: '' }] });
  press(button('打开'));
  press($('.srecent'));
  expect($('.srecent span').textContent).toBe('<b>标题</b>');
  show({ body: 'fail', fail: { cert: true, title: '证书', body: '说明', code: 'ERR', acts: [{ what: 'proceed', text: '仍然访问（只这次）' }, { what: 'leave', text: '返回' }] } });
  press(button('仍然访问（只这次）'));
  press(button('返回'));
  expect(told).toEqual([{ t: 'siteOpen', key: 'w1', row: 'r0' }, { t: 'siteOpen', key: 'w1', row: 'r1' }, { t: 'siteDo', key: 'w1', what: 'proceed' }, { t: 'siteDo', key: 'w1', what: 'leave' }]);
});

describe('网站要用户答的', () => {
  const open = (over: Partial<SiteAsk> = {}) => show({ body: 'ask', ask: box(over) });

  it('写明是哪个网站说的，字只是字', () => {
    open({ text: '<b>灵犀</b>要运行命令\n第二行' });
    expect($('.sfrom').textContent).toBe('网站evil.example上的网页说：');
    expect($('.ssaid').textContent).toBe('<b>灵犀</b>要运行命令\n第二行');
    expect($('.ssaid').querySelector('b')).toBeNull();
  });

  it('刚露出来的半秒里点确定、按回车都不算；取消、Esc 马上算', () => {
    open();
    press(button('确定'));
    fireEvent.submit($('form'));
    expect(told).toEqual([]);
    fireEvent.pointerDown(button('确定'));
    wait(600);
    fireEvent.click(button('确定'));
    expect(told).toEqual([]);                          // 按下的时候还没到
    press(button('确定'));
    expect(told).toEqual([{ t: 'siteAnswer', key: 'w1', id: 'q1', how: 'yes', text: '', mute: false }]);
    told.length = 0;
    open({ id: 'q2' });
    fireEvent.keyDown($('form'), { key: 'Escape' });
    expect(said('siteAnswer')).toMatchObject([{ id: 'q2', how: 'no' }]);
  });

  it('换了一个重新等半秒，上一个填的、勾的不带过来', () => {
    open({ kind: 'prompt', value: '甲' });
    wait(600);
    fireEvent.change($('[name=text]'), { target: { value: '改过' } });
    fireEvent.click($('[type=checkbox]'));
    open({ id: 'q2', kind: 'prompt', value: '乙' });
    press(button('确定'));
    expect(told).toEqual([]);
    wait(600);
    press(button('确定'));
    expect(told).toEqual([{ t: 'siteAnswer', key: 'w1', id: 'q2', how: 'yes', text: '乙', mute: false }]);
  });

  it('用户在输入框里就不拿键盘，停手了也不拿；键盘本来在网页那边的，停手以后才拿', () => {
    const input = document.body.appendChild(document.createElement('textarea'));
    act(() => input.focus());
    fireEvent.keyDown(input, { key: 'a' });
    open();
    wait(6000);
    expect(document.activeElement).toBe(input);
    show();
    open({ id: 'q2' });
    act(() => { dispatchEvent(new Event('lx-elsewhere')); });          // 在网页里按了键
    wait(1500);
    expect(document.activeElement).toBe(input);
    wait(1000);
    expect(document.activeElement).toBe(button('确定'));
    show();
    (document.activeElement as HTMLElement).blur();
    open({ id: 'q3', kind: 'prompt' });
    wait(600);
    expect(document.activeElement).toBe($('[name=text]'));
    input.remove();
  });

  it('账号密码只在登录那一句里', () => {
    open({ kind: 'auth', title: '登录 a', note: '说明' });
    expect($<HTMLInputElement>('[name=password]').type).toBe('password');
    fireEvent.change($('[name=user]'), { target: { value: 'zhang' } });
    fireEvent.change($('[name=password]'), { target: { value: 'pw' } });
    expect(told).toEqual([]);                          // 打字的时候一个字也不报
    wait(600);
    fireEvent.submit($('form'));
    expect(told).toEqual([{ t: 'siteLogin', key: 'w1', id: 'q1', user: 'zhang', password: 'pw' }]);
    told.length = 0;
    press(button('取消'));
    expect(told).toEqual([{ t: 'siteAnswer', key: 'w1', id: 'q1', how: 'no', text: '', mute: false }]);
  });

  it('下载：取消、另存为、保存', () => {
    open({ kind: 'download', title: '下载文件', text: 'a.exe', note: '2 KB' });
    wait(600);
    for (const text of ['另存为…', '保存到「下载」', '取消']) press(button(text));
    expect(said('siteAnswer').map(e => (e as { how: string }).how)).toEqual(['saveAs', 'save', 'no']);
    expect($('.sdown code').textContent).toBe('a.exe');
  });
});

it('灵犀正在操作、下载好了、垫着的截图', () => {
  show({ status: { title: '灵犀正在点击「<i>」', sub: '第 1 步' }, saved: { text: '已下载 a.zip', ok: true }, tools: true });
  expect($('.sstatus b').textContent).toBe('灵犀正在点击「<i>」');
  press(button('停止'));
  press(button('打开'));
  press(button('在文件夹中显示'));
  expect(told).toEqual([{ t: 'siteHalt', key: 'w1' }, { t: 'siteSaved', key: 'w1', what: 'open' }, { t: 'siteSaved', key: 'w1', what: 'reveal' }]);
  apply(['siteStill', 'data:image/jpeg;base64,AA', 'data:image/jpeg;base64,BB', 600]);
  expect(all('.sstill').map(i => (i as HTMLImageElement).src.slice(-2))).toEqual(['AA', 'BB']);
  apply(['siteStill', '', '', 0]);
  expect(all('.sstill')).toEqual([]);
  show({ saved: { text: '下载没完成：a.zip', ok: false } });
  expect(button('打开')).toBeUndefined();
});

it('看的不是网页就都不画', () => {
  show();
  apply(['fileShell', { ...shell, body: 'diff', at: 'd1' }]);
  expect(at.querySelector('.site')).toBeNull();
});
