import { act, fireEvent } from '@testing-library/react';
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { FormField, OuterEvent, OuterOp, PopupView, SetList, SetRow, UsageView } from '../protocol.gen';

const told: OuterEvent[] = [];
vi.mock('../shared/bridge', () => ({ send: (e: OuterEvent) => told.push(e) }));
let popup: typeof import('./app');
const add = (tag: string, id: string) => document.body.appendChild(Object.assign(document.createElement(tag), { id }));
add('div', 'composer');
const [layer, foot] = [add('div', 'popups'), add('footer', 'foot')];
const $ = <T extends Element = HTMLElement>(s: string) => layer.querySelector<T & HTMLElement>(s)!;
const $$ = (s: string) => [...layer.querySelectorAll<HTMLElement>(s)];
const apply = (...batch: OuterOp[]) => act(() => popup.apply(batch));
const wait = (ms: number) => act(() => { vi.advanceTimersByTime(ms); });
const press = (el: Element) => { fireEvent.pointerDown(el); if (fireEvent.mouseDown(el)) (el as HTMLElement).focus(); fireEvent.mouseUp(el); fireEvent.click(el); };
const key = (k: string, el: Element = document.activeElement!, more = {}) => fireEvent.keyDown(el, { key: k, ...more });
const button = (text: string, within = '') => $$(`${within} button`).filter(b => b.textContent === text).at(-1)!;
const box = <T extends HTMLElement = HTMLInputElement>(name: string) => $<T>(`[data-field="${name}"]`);
const type = (name: string, value: string) => fireEvent.change(box(name), { target: { value } });
const said = (...kinds: string[]) => told.filter(e => kinds.includes(e.t));
const saved = () => { told.length = 0; press(button('保存')); return (said('formSave')[0] as { values: object } | undefined)?.values; };

const secret = (over: Partial<FormField> = {}): FormField => ({ key: 'api', kind: 'secret', label: 'API Key', value: '', hint: 'sk-...', filled: true, tail: '1234', ...over });
const row = (over: Partial<SetRow>): SetRow => ({ key: 'r1', badge: '', name: '名', text: '', tip: '', where: '', whereTip: '', state: '', bad: false, on: null, buttons: [], ...over });
const hooks = (rows: SetRow[], over: Partial<SetList> = {}): SetList => ({ name: 'hooks', errors: [], empty: '', groups: [{ title: '调用工具前', rows }], ...over });
const buttons: PopupView['buttons'] = [{ key: 'no', text: '取消', look: 'secondary' }, { key: 'save', text: '保存', look: 'primary' }];
const settings = (over: Partial<PopupView> = {}): PopupView => ({
  id: 's', kind: 'settings', title: '设置', foot: '保存后立即生效', note: '', banner: '', page: 0, buttons, links: [{ what: 'about', text: '关于', icon: 'i.svg', tip: '' }],
  pages: [
    { title: '模型', icon: 'bot.svg', blocks: [{ kind: 'title', text: '大模型' }, { kind: 'card', text: '甲家', hint: '说明', note: '底下', fields: [
      secret(), { key: 'url', kind: 'text', label: 'Base URL', value: 'https://a', hint: 'https://…' }, { key: 'models', kind: 'lines', label: '模型', value: 'm1\nm2', hint: '', height: 56 }] }] },
    { title: '高级', icon: 'x.svg', blocks: [
      { kind: 'field', fields: [{ key: 'rounds', kind: 'text', label: '轮次', value: '100', hint: '100' }] }, { kind: 'field', fields: [{ key: 'deep', kind: 'bool', label: '深度', on: false, note: '小字' }] },
      { kind: 'field', fields: [{ key: 'who', kind: 'pick', label: '谁', value: 'a', options: [{ text: '甲', value: 'a', enabled: true }, { text: '乙', value: 'b', enabled: true }] }] },
      { kind: 'field', fields: [{ key: 'dir', kind: 'folder', label: '文件夹', value: '', hint: '留空' }] },
      { kind: 'buttons', buttons: [{ what: 'newHook', text: '新建', tip: '', enabled: true }, { what: 'openProjectHooks', text: '打开', tip: '没有项目', enabled: false }] },
      { kind: 'list', table: hooks([row({ on: true, name: '守门', text: 'python <b>x</b>', state: '没通过', bad: true, buttons: [{ what: 'deleteHook', text: '删除', tip: '', enabled: true }] })]) }] },
  ], ...over });
const form = (over: Partial<PopupView> = {}): PopupView => ({
  id: 'f', kind: 'form', title: '编辑钩子', foot: '说明', focus: 'run', buttons,
  fields: [
    { key: 'event', kind: 'pick', label: '什么时候', value: 'Stop', note: '结束前', options: [{ text: '结束', value: 'Stop', enabled: true }, { text: '开始', value: 'Start', enabled: true }] },
    { key: 'match', kind: 'text', label: '没有匹配', value: '', hint: '', off: true }, { key: 'run', kind: 'text', label: '运行', value: 'x', hint: 'pytest', mono: true },
    { key: 'timeout', kind: 'text', label: '超时', value: '60', hint: '', unit: '秒' },
    { key: 'scope', kind: 'parts', label: '存到', value: 'mine', note: '没有项目', options: [{ text: '我的', value: 'mine', enabled: true }, { text: '本项目', value: 'project', enabled: false }] },
    { key: 'err', kind: 'parts', label: '出错', value: 'allow', options: [{ text: '放行', value: 'allow', enabled: true }, { text: '拦下', value: 'block', enabled: true }] }],
  swaps: { event: { Stop: { event: { note: '结束前' }, match: { label: '没有匹配', hint: '', off: true } }, Start: { event: { note: '开始时' }, match: { label: '只在', hint: 'startup', off: false } } } }, ...over });

beforeAll(async () => {
  vi.useFakeTimers();
  popup = await import('./app');
  act(() => popup.mount(layer, foot));
});
afterAll(() => { vi.useRealTimers(); });
beforeEach(() => {
  for (const id of ['f', 's', 'x']) apply(['popupGone', id]);
  fireEvent.pointerDown(document.body);
  wait(3000);
  told.length = 0;
});
const open = (view: PopupView) => { apply(['popup', view]); wait(600); told.length = 0; };

describe('设置窗口', () => {
  it('说画好了；七页在一起，只露一页；没翻过的页也在', () => {
    apply(['popup', settings({ page: 1 })]);
    expect(told).toEqual([{ t: 'popupDrawn', id: 's' }]);
    expect($$('[role=tabpanel]').map(p => p.hidden)).toEqual([true, false]);
    expect(document.activeElement).toBe(button('高级'));
    press(button('模型'));
    expect($$('[role=tabpanel]').map(p => p.hidden)).toEqual([false, true]);
  });

  it('只交动过的；改回原样就不算动过；翻页不丢', () => {
    open(settings());
    expect(saved()).toEqual({});
    type('url', 'https://b');
    type('models', 'm1');
    press(button('高级'));
    type('rounds', '7');
    fireEvent.click(box('deep'));
    fireEvent.change(box('who'), { target: { value: 'b' } });
    press(button('模型'));
    expect(box('url').value).toBe('https://b');
    expect(saved()).toEqual({ url: 'https://b', models: 'm1', rounds: '7', deep: true, who: 'b' });
    type('url', 'https://a');
    fireEvent.click(box('deep'));
    expect(saved()).toEqual({ models: 'm1', rounds: '7', who: 'b' });
  });

  it('外面来的字一律是纯文本', () => {
    open(settings({ page: 1 }));
    expect($('.stext').textContent).toBe('python <b>x</b>');
    expect($('.stext b')).toBeNull();
  });

  it('列表里的按钮当场就做，带着是哪一行；灰着的点不了；半秒内不算', () => {
    apply(['popup', settings({ page: 1 })]);
    told.length = 0;
    press(button('删除'));
    press(button('关于'));
    const tick = $<HTMLInputElement>('.srow input');
    press(tick);
    expect(said('settingsDo')).toEqual([]);
    expect(tick.checked).toBe(true);                      // 不算的话也别画得像是改了
    wait(600);
    press(button('删除'));
    press(button('打开'));
    press(tick);
    press(tick);
    press(button('关于'));
    expect(said('settingsDo')).toEqual([
      { t: 'settingsDo', id: 's', what: 'deleteHook', key: 'r1' }, { t: 'settingsDo', id: 's', what: 'hookOff', key: 'r1' }, { t: 'settingsDo', id: 's', what: 'hookOn', key: 'r1' },
      { t: 'settingsDo', id: 's', what: 'about', key: '' }]);
  });

  it('列表换了：别处填的还在，开关照新的画', () => {
    open(settings({ page: 1 }));
    type('rounds', '7');
    apply(['settingsList', 's', hooks([row({ key: 'r9', on: false, name: '新的' })], { errors: ['第 2 个不是对象'] })]);
    expect($('.srow b').textContent).toBe('新的');
    expect($<HTMLInputElement>('.srow input').checked).toBe(false);
    expect($('.stable .bad').textContent).toContain('第 2 个不是对象');
    expect(saved()).toEqual({ rounds: '7' });
    apply(['settingsList', 's', hooks([], { groups: [], empty: '还没有' })]);
    expect($('.stable').textContent).toBe('还没有');
  });

  it('填得不对的：标出来，翻到那一页，焦点过去；一改就不标了', () => {
    open(settings());
    apply(['formBad', 's', ['rounds']]);
    expect($$('[role=tabpanel]')[1]!.hidden).toBe(false);
    expect(document.activeElement).toBe(box('rounds'));
    expect(box('rounds').getAttribute('aria-invalid')).toBe('true');
    type('rounds', '8');
    expect(box('rounds').getAttribute('aria-invalid')).toBeNull();
  });

  it('底栏：平时的说明，没存成的原因，有卡在等', () => {
    open(settings());
    const line = () => [$('.ffoot').textContent, $('.ffoot').className.trim()];
    expect(line()).toEqual(['保存后立即生效', 'ffoot']);
    apply(['popupNote', 's', '还没有保存', true, true]);
    expect(line()).toEqual(['还没有保存', 'ffoot bad']);
    apply(['popupNote', 's', '灵犀在等你确认', false, true]);
    expect(line()).toEqual(['灵犀在等你确认', 'ffoot tell']);
    expect(button('保存').hasAttribute('disabled')).toBe(false);
  });

  it('config.json 读不出来：顶上说一声', () => {
    open(settings({ banner: '读不出来' }));
    expect($('.fbanner').textContent).toBe('读不出来');
  });

  it('浏览选好的文件夹填进框里，保存时交', () => {
    open(settings({ page: 1 }));
    press(button('浏览…'));
    expect(said('settingsDo')).toEqual([{ t: 'settingsDo', id: 's', what: 'browse', key: 'dir' }]);
    apply(['formSet', 's', 'dir', 'D:/x']);
    expect(box('dir').value).toBe('D:/x');
    expect(saved()).toEqual({ dir: 'D:/x' });
  });

  it('捎给别的弹窗的不收', () => {
    open(settings({ page: 1 }));
    apply(['formSet', 'x', 'dir', 'D:/x'], ['formBad', 'x', ['rounds']], ['formSecret', 'x', 'api', 'sk']);
    expect(box('dir').value).toBe('');
    expect(box('rounds').getAttribute('aria-invalid')).toBeNull();
  });
});

describe('密钥', () => {
  beforeEach(() => open(settings()));
  const eye = () => button('显示') ?? button('隐藏');

  it('只说填过没有和末四位，没动过的不交', () => {
    expect([box('api').value, box('api').type, box('api').placeholder]).toEqual(['', 'password', '已填，末四位 1234；不改就留着']);
    expect(saved()).toEqual({});
  });

  it('点了眼睛才要，收起来就丢掉；看过不算动过', () => {
    press(eye());
    expect(said('formReveal')).toEqual([{ t: 'formReveal', id: 's', key: 'api' }]);
    apply(['formSecret', 's', 'api', 'sk-fake-1234']);
    expect([box('api').value, box('api').type]).toEqual(['sk-fake-1234', 'text']);
    expect(saved()).toEqual({});
    press(eye());
    expect([box('api').value, box('api').type]).toEqual(['', 'password']);
    expect(layer.innerHTML).not.toContain('sk-fake-1234');
    apply(['formSecret', 's', 'api', 'sk-fake-1234']);              // 晚到的：眼睛已经关了
    expect(box('api').value).toBe('');
  });

  it('打了新的就交新的；打了又删光，还是留着原来的', () => {
    type('api', 'sk-new');
    expect(saved()).toEqual({ api: 'sk-new' });
    type('api', '');
    expect(saved()).toEqual({});
    expect(box('api').placeholder).toContain('不改就留着');
  });

  it('打着新的时来的旧密钥不盖掉它；这时点眼睛也不去要', () => {
    press(eye());
    type('api', 'sk-new');
    apply(['formSecret', 's', 'api', 'sk-fake-1234']);
    expect(box('api').value).toBe('sk-new');
    type('api', '');
    expect(saved()).toEqual({});                          // 打错了删光：不是要清掉存着的
    type('api', 'sk-new');
    press(eye());
    told.length = 0;
    press(eye());
    expect(said('formReveal')).toEqual([]);
  });

  it('清空要能真的清掉，也能反悔', () => {
    press(button('清空'));
    expect(box('api').placeholder).toBe('保存后清掉');
    expect(saved()).toEqual({ api: '' });
    press(button('撤销'));
    expect(saved()).toEqual({});
  });

  it('看着它删光也是清掉', () => {
    press(eye());
    apply(['formSecret', 's', 'api', 'sk-fake-1234']);
    type('api', '');
    expect(saved()).toEqual({ api: '' });
  });

  it('遮着的时候右键不给复制', () => {
    type('api', 'sk-new');
    box('api').setSelectionRange(0, 6);
    fireEvent.contextMenu(box('api'));
    expect((told.at(-1) as unknown as { t: string; selected: boolean })).toMatchObject({ t: 'inputMenu', selected: false });
    told.length = 0;
    apply(['fieldDo', 'copy', ''], ['fieldDo', 'cut', '']);
    expect(told).toEqual([]);
    press(eye());
    box('api').setSelectionRange(0, 6);
    apply(['fieldDo', 'copy', '']);
    expect(told.at(-1)).toEqual({ t: 'fieldCopied', text: 'sk-new' });
  });

  it('没填过的：没有清空，点眼睛不去要；太短的不说末四位', () => {
    apply(['popupGone', 's']);
    open(settings({ pages: [{ title: 'x', icon: '', blocks: [{ kind: 'field', fields: [secret({ filled: false, tail: '' }), secret({ key: 'b', tail: '' })] }] }] }));
    press($$('.fside')[0]!);
    expect(said('formReveal')).toEqual([]);
    expect([box('api').placeholder, box('b').placeholder]).toEqual(['sk-...', '已填；不改就留着']);
    expect($$('.fside').map(b => b.textContent)).toEqual(['隐藏', '显示', '清空']);
  });
});

describe('编辑框', () => {
  it('选了时机，别的框跟着变；灰着的填不了', () => {
    open(form());
    expect(document.activeElement).toBe(box('run'));
    expect([box('match').disabled, $('.fnote').textContent]).toEqual([true, '结束前']);
    fireEvent.change(box('event'), { target: { value: 'Start' } });
    expect([box('match').disabled, box('match').placeholder, box('match').getAttribute('aria-label'), $('.fnote').textContent]).toEqual([false, 'startup', '只在', '开始时']);
    expect(saved()).toEqual({ event: 'Start' });
  });

  it('并排几块选一块；没有项目时不能选本项目；方向键归浏览器，Tab 只停在选中的那块', () => {
    open(form());
    const part = (text: string) => $$('.fparts label').find(l => l.textContent === text)!.querySelector('input')!;
    act(() => part('本项目').click());
    act(() => part('拦下').click());
    expect(saved()).toEqual({ err: 'block' });
    expect([part('本项目').disabled, $('.fparts + .fnote').textContent]).toEqual([true, '没有项目']);
    part('拦下').focus();
    expect(key('ArrowLeft')).toBe(true);
    box('timeout').focus();
    key('Tab');
    expect(document.activeElement).toBe(part('我的'));
    key('Tab');
    expect(document.activeElement).toBe(part('拦下'));
  });

  it('叠在设置上：底下的收不到点击和回车，收起以后接着填', () => {
    open(settings({ page: 1 }));
    type('rounds', '7');
    open(form());
    key('Enter', box('run'));
    expect(said('formSave')).toEqual([{ t: 'formSave', id: 'f', values: {} }]);
    told.length = 0;
    press([...layer.querySelectorAll<HTMLElement>('.settings .pbtn')].at(-1)!);
    expect(said('formSave')).toEqual([]);
    apply(['popupGone', 'f']);
    wait(600);
    expect(saved()).toEqual({ rounds: '7' });
  });
});

describe('键盘', () => {
  beforeEach(() => open(settings()));

  it('框里、勾选框、下拉框上按回车是保存；多行框里要按 Ctrl；选字时不算', () => {
    box('url').focus();
    key('Enter');
    expect(said('formSave')).toHaveLength(1);
    box('models').focus();
    key('Enter');
    expect(said('formSave')).toHaveLength(1);
    key('Enter', box('models'), { ctrlKey: true });
    expect(said('formSave')).toHaveLength(2);
    key('Enter', box('url'), { isComposing: true });
    key('Enter', box('url'), { repeat: true });
    expect(said('formSave')).toHaveLength(2);
    press(button('高级'));
    box('who').focus();
    key('Enter');
    expect(said('formSave')).toHaveLength(3);
  });

  it('停在「取消」上按回车是取消；停在分类、列表按钮上是按它，不是保存', () => {
    button('取消').focus();
    key('Enter');
    expect(said('popupPress', 'formSave')).toEqual([{ t: 'popupPress', id: 's', key: 'no', text: '' }]);
    told.length = 0;
    button('高级').focus();
    expect(key('Enter')).toBe(true);                          // 没拦：浏览器自己会点它
    expect(told).toEqual([]);
  });

  it('下拉框上的方向键、空格、字母归它自己', () => {
    press(button('高级'));
    box('who').focus();
    for (const k of ['ArrowDown', ' ', 'a']) expect(key(k)).toBe(true);
    expect(key('Tab')).toBe(false);
  });

  it('Tab 只在露着的里面转，藏着的页不进', () => {
    box('models').focus();
    key('Tab');
    expect(document.activeElement).toBe(button('取消'));
  });

  it('刚露出来半秒内的回车和保存不算；Esc 随时算', () => {
    apply(['popupGone', 's'], ['popup', settings()]);
    told.length = 0;
    box('url').focus();
    key('Enter');
    press(button('保存'));
    expect(said('formSave')).toEqual([]);
    key('Escape');
    expect(told).toEqual([{ t: 'popupClose', id: 's' }]);
  });
});

describe('附加目录', () => {
  const folder = (key: string, name: string, over: Partial<SetRow> = {}) => row({ key, name, text: `D:/work/${name}`, buttons: [{ what: 'dropFolder', text: '移除', tip: '', enabled: true }], ...over });
  const list = (rows: SetRow[]): SetList => ({ name: 'folders', errors: [], empty: rows.length ? '' : '（还没有附加目录）', groups: rows.length ? [{ title: '', rows }] : [] });
  const view = (rows: SetRow[]): PopupView => ({ id: 'f', kind: 'form', title: '附加目录', focus: '', foot: '最多 5 个', buttons: [{ key: 'no', text: '完成', look: 'primary' }],
    blocks: [{ kind: 'note', text: '一样对待' }, { kind: 'list', table: list(rows) }, { kind: 'buttons', buttons: [{ what: 'addFolder', text: '＋ 添加文件夹…', tip: '', enabled: true }] }] });

  it('没有框也画得出来：说明、列表、按钮；点了报是哪一行，列表整份换', () => {
    open(view([folder('d1', 'api'), folder('d2', 'types', { state: '找不到了', bad: true })]));
    expect($$('.stext').map(el => el.textContent)).toEqual(['D:/work/api', 'D:/work/types']);
    expect($('.srow .bad').textContent).toBe('找不到了');
    expect(document.activeElement).toBe(button('完成'));
    press($$('.srow button')[1]!);
    press(button('＋ 添加文件夹…'));
    expect(said('settingsDo')).toEqual([{ t: 'settingsDo', id: 'f', what: 'dropFolder', key: 'd2' }, { t: 'settingsDo', id: 'f', what: 'addFolder', key: '' }]);
    apply(['settingsList', 'f', list([])]);
    expect($$('.srow')).toEqual([]);
    expect($('.stable').textContent).toBe('（还没有附加目录）');
    press(button('完成'));
    expect(said('popupPress')).toEqual([{ t: 'popupPress', id: 'f', key: 'no', text: '' }]);
  });
});

describe('用量', () => {
  const usage = (over: Partial<UsageView> = {}): UsageView => ({
    range: '30', ranges: [{ key: '7', text: '近 7 天' }, { key: '30', text: '近 30 天' }], empty: '', tiles: [{ name: '费用', text: 'CNY 3.00', tip: '' }], chart: '每天的费用',
    bars: [{ at: '1日', text: '1 元', tall: 0.5 }, { at: '2日', text: '2 元', tall: 1 }, { at: '3日', text: '没有用', tall: 0 }],
    tables: [{ title: '按会话', heads: ['运行'], rows: [{ name: '<b>甲</b>', tip: '', cells: ['3'] }], more: '还有 2 个' }], notes: ['只算对话里的'], ...over });
  const page = (at: number) => settings({ page: at, pages: [{ title: '模型', icon: 'a.svg', blocks: [] }, { title: '用量', icon: 'b.svg', blocks: [{ kind: 'usage' }] }] });
  const status = () => $('.ufig [role=status]').textContent;

  it('翻到这一页才去要，只要一次；刚打开的半秒里也要', () => {
    apply(['popup', page(0)]);
    expect(said('settingsDo')).toEqual([]);
    wait(600);
    press(button('用量'));
    expect(said('settingsDo')).toEqual([{ t: 'settingsDo', id: 's', what: 'usage', key: '30' }]);
    expect($('.spage:not([hidden])').textContent).toBe('正在统计…');
    apply(['settingsUsage', 's', usage()]);
    press(button('模型'));
    press(button('用量'));
    expect(said('settingsDo').length).toBe(1);
    apply(['popupGone', 's'], ['popup', page(1)]);
    expect(said('settingsDo').length).toBe(2);
  });

  it('数和字照 Python 给的画，外面来的字是纯文本', () => {
    apply(['popup', page(1)], ['settingsUsage', 's', usage()]);
    expect($('.utiles').textContent).toBe('费用CNY 3.00');
    expect($('.utable').textContent).toBe('按会话运行<b>甲</b>3还有 2 个');
    expect($$('.ubars i').map(i => i.style.height)).toEqual(['50%', '100%', '0%']);
    expect($('.uends').textContent).toBe('1日3日');
    apply(['settingsUsage', 's', usage({ empty: '没有用过' })]);
    expect([$('.spage:not([hidden])').textContent, $('.ubars')]).toEqual(['近 7 天近 30 天没有用过只算对话里的', null]);
  });

  it('指着哪根说哪根，键盘也能一根根走，离开了说最高的', () => {
    apply(['popup', page(1)], ['settingsUsage', 's', usage()]);
    expect(status()).toBe('最多：2日 · 2 元');
    wait(600);
    fireEvent.pointerEnter($$('.ubars > div')[2]!);
    expect(status()).toBe('3日 · 没有用');
    fireEvent.pointerLeave($('.ubars'));
    expect(status()).toBe('最多：2日 · 2 元');
    const slide = $<HTMLInputElement>('.ubars input');
    expect([slide.value, slide.max, slide.getAttribute('aria-valuetext')]).toEqual(['1', '2', '2日 2 元']);
    fireEvent.change(slide, { target: { value: '0' } });      // 方向键由浏览器管
    expect(status()).toBe('1日 · 1 元');
    fireEvent.blur(slide);
    expect(status()).toBe('最多：2日 · 2 元');
  });

  it('换一段时间：再要一次，按下去的是新的那个', () => {
    apply(['popup', page(1)], ['settingsUsage', 's', usage()]);
    told.length = 0;
    press(button('近 7 天'));
    expect(said('settingsDo')).toEqual([{ t: 'settingsDo', id: 's', what: 'usage', key: '7' }]);
    expect([button('近 7 天').getAttribute('aria-pressed'), button('近 30 天').getAttribute('aria-pressed')]).toEqual(['true', 'false']);
  });
});
