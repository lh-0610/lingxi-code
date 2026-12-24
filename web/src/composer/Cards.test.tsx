import { act, fireEvent } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { CardButton, CardEvent, CardOp, ComposerOp, WaitCard } from '../protocol.gen';

const told: { t: string }[] = [];
vi.mock('../shared/bridge', () => ({ send: (e: { t: string }) => told.push(e) }));
let apply: (...batch: (ComposerOp | CardOp)[]) => void;
const at = document.createElement('div');
const $ = <T extends Element = HTMLElement>(s: string) => at.querySelector<T & HTMLElement>(s)!;
const said = () => told.filter(e => !['typing', 'typed', 'composerHeight', 'cardDrawn'].includes(e.t)) as CardEvent[];
const wait = (ms: number) => act(() => { vi.advanceTimersByTime(ms); });
const input = () => $<HTMLTextAreaElement>('#input');
const card = (id: string) => $(`[data-id="${id}"]`);
const button = (text: string, id = 'a') => [...card(id).querySelectorAll('button')].find(b => b.textContent!.endsWith(text))!;
/** 快捷键现在归谁：输入框代哪张卡接着就是哪张卡，不然就是焦点所在的那个。 */
const keyboard = () => $('.gate.keys') ?? document.activeElement;
const key = (k: string, el: Element = document.activeElement!, more = {}) => fireEvent.keyDown(el, { key: k, ...more });

const b = (key: string, text: string, number = 0, look: CardButton['look'] = 'plain', enabled = true): CardButton => ({ key, text, number, look, tip: '', enabled });
const base = { icon: '', badge: '', danger: false, desc: '', hint: '', warn: false, placeholder: '', text: '' };
const command = (id = 'a', over: Partial<WaitCard> = {}): WaitCard => ({
  ...base, id, kind: 'command', title: '确认执行命令', placeholder: '意见', body: [['name', 'git'], ['', ' '], ['word', 'status']], alert: false, stdin: '', rewrite: '', cwd: '',
  buttons: [b('allow', '允许', 1, 'main'), b('deny', '拒绝', 2, 'danger'), b('remember', '允许并记住', 3)], ...over });
const plan = (over: Partial<WaitCard> = {}): WaitCard => ({
  ...base, id: 'a', kind: 'plan', title: '方案', placeholder: '要改的话', plan: '<p>第一步</p>', modes: [{ key: 'manual', text: '手动', tip: '', on: true }, { key: 'auto', text: '自动', tip: '', on: false }], modeDesc: '',
  buttons: [b('cancel', '先不做'), b('revise', '按意见改方案', 0, 'plain', false), b('approve', '按这个做', 0, 'main')], ...over });
const trust = (): WaitCard => ({ ...base, id: 'a', kind: 'hooks_trust', title: '钩子', rows: [{ label: '改完文件后', name: '<b>x</b>', run: '<title>nul 偷跑 & rem </title>pytest' }], more: '还有 3 个',
  buttons: [b('view', '查看 hooks.json'), b('skip', '这次不运行'), b('trust', '信任并运行', 0, 'main')] });
const ask = (over = {}): WaitCard => ({ ...base, id: 'a', kind: 'ask', title: '灵犀想问你', buttons: [b('skip', '跳过，你看着办'), b('prev', '上一题'), b('next', '提交', 0, 'main')],
  ask: { idx: 1, question: '用 <i>哪个</i>？', multi: false, tabs: [{ text: '一', state: 'done' }, { text: '二', state: 'cur' }], other: '', rev: 0,
    options: [{ label: '甲<b>', desc: '说明', recommended: true, on: true }, { label: '乙', desc: '', recommended: false, on: false }], ...over } });

beforeAll(async () => {
  document.body.append(at);
  vi.useFakeTimers({ toFake: ['performance', 'setTimeout', 'clearTimeout'] });
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  const app = await import('./app');
  act(() => app.mount(at));
  apply = (...batch) => act(() => app.apply(batch));
  apply(['composer', '说点什么']);
});
afterAll(() => vi.useRealTimers());
let version = 0;
const draft = (text: string) => apply(['draft', ++version, text, input().value]);
/** 弹出这些卡；默认等过了刚出来的那半秒。 */
const show = (cards: WaitCard[], { keyboard = true, settled = true } = {}) => { apply(['waitCards', cards, keyboard]); if (settled) wait(600); told.length = 0; };
beforeEach(() => {
  apply(['waitCards', [], false]);
  draft('');
  input().focus();
  wait(5000);                           // 上一条用例打的字不算「刚刚」
  told.length = 0;
});

it('正用键盘在侧栏、顶栏、右侧面板里走：新来的卡不抢，接下来的回车是给那儿的', () => {
  for (const id of ['side', 'top', 'file', 'task']) {
    const area = document.body.appendChild(Object.assign(document.createElement('div'), { id }));
    const row = area.appendChild(document.createElement('button'));
    row.focus();
    show([plan({ id })]);
    expect(document.activeElement, id).toBe(row);
    area.remove();
    show([]);
  }
  input().focus();
  show([plan()]);
  expect(keyboard(), '闲着的空输入框照旧让').toBe(card('a'));
});

describe('画', () => {
  it('来自模型和仓库的文字都是纯文本，原文一个字不少', () => {
    show([command('a', { body: [['str', '"<img src=x>"'], ['', '\n  '], ['danger', 'rm']], stdin: '<script>1</script>', rewrite: '改写了\n<b>前</b>\n后', desc: '依据：<u>1</u>', cwd: '工作目录  D:/<x>' })]);
    expect($('.ctext').textContent).toBe('"<img src=x>"\n  rm');
    expect([$('.cstdin'), $('.cwas'), $('.crewrite'), $('.cdesc-long')].map(e => e.textContent)).toEqual(['<script>1</script>', '<b>前</b>\n后', '改写了', '依据：<u>1</u>']);
    show([trust()]);
    expect([...at.querySelectorAll('.crow > *')].map(e => e.textContent)).toEqual(['改完文件后', '<b>x</b>', '<title>nul 偷跑 & rem </title>pytest']);
    show([ask()]);
    expect($('.aq').textContent).toBe('用 <i>哪个</i>？');
    expect($('.alabel > span').textContent).toBe('甲<b>推荐');
    expect(at.querySelectorAll('img, script, i, u, title')).toHaveLength(0);
  });

  it('画出来了报一声，每张一次；画不出来的不报，也不连累别的卡', () => {
    const quiet = vi.spyOn(console, 'error').mockImplementation(() => {});
    const broken = command('坏的', { buttons: null as never });
    apply(['waitCards', [broken, command('好的')], true]);
    apply(['waitCards', [broken, command('好的', { danger: true })], false]);
    expect(told.filter(e => e.t === 'cardDrawn')).toEqual([{ t: 'cardDrawn', id: '好的' }]);
    quiet.mockRestore();
    expect($('#input')).toBeTruthy();
  });

  it('又发来一遍（选了一项、换了主题）：写了一半的意见和键盘都不动', () => {
    show([command()]);
    const field = $<HTMLInputElement>('.cfield');
    field.focus();
    fireEvent.input(field, { target: { value: '换 pnpm' } });
    show([command('a', { danger: true })]);
    expect([field.value, document.activeElement, $('.cfield')]).toEqual(['换 pnpm', field, field]);
  });
});

describe('点击', () => {
  it('报的是哪张卡上的哪一项', () => {
    show([command('a'), command('b')]);
    fireEvent.click(button('拒绝', 'b'));
    fireEvent.click(button('允许并记住', 'a'));
    expect(said()).toEqual([{ t: 'cardPress', id: 'b', action: 'deny' }, { t: 'cardPress', id: 'a', action: 'remember' }]);
  });

  it('刚弹出来的半秒里点了不算；按下时还没到、松开时到了也不算', () => {
    show([command()], { settled: false });
    expect($('.gates').className).toContain('settling');
    fireEvent.mouseDown(button('允许'));
    fireEvent.click(button('允许'));
    wait(490);
    fireEvent.mouseDown(button('允许'));
    wait(50);
    fireEvent.click(button('允许'));
    expect(said()).toEqual([]);
    expect($('.gates').className).not.toContain('settling');
    fireEvent.mouseDown(button('允许'));
    fireEvent.click(button('允许'));
    expect(said()).toEqual([{ t: 'cardPress', id: 'a', action: 'allow' }]);
  });

  it('双击「允许」：第二下落在紧接着弹出来的下一张上，不算', () => {
    show([command('a')]);
    fireEvent.click(button('允许'));
    show([command('b')], { settled: false });
    fireEvent.mouseDown(button('允许', 'b'));
    fireEvent.click(button('允许', 'b'));
    expect(said()).toEqual([]);
  });

  it('旁边那张收起了、按钮挪了地方：也重新等半秒', () => {
    show([command('a'), command('b')]);
    show([command('b')], { settled: false });
    fireEvent.click(button('允许', 'b'));
    expect(said()).toEqual([]);
  });

  it('对话区藏过一阵再露出来：也重新等半秒', () => {
    show([command()]);
    document.dispatchEvent(new Event('visibilitychange'));
    fireEvent.click(button('允许'));
    expect(said()).toEqual([]);
  });

  it('点按钮不拿走输入框的焦点；没给的按钮点不了', () => {
    show([plan()], { keyboard: false });
    expect(fireEvent.mouseDown(button('按这个做'))).toBe(false);
    fireEvent.click(button('按意见改方案'));
    expect(said()).toEqual([]);
    fireEvent.click(button('自动'));
    expect(said()).toEqual([{ t: 'planMode', id: 'a', mode: 'auto' }]);
  });
});

describe('键盘给谁', () => {
  it('输入框空着、没在打字：给卡；卡走了还回来', () => {
    show([command()]);
    expect(keyboard()).toBe(card('a'));
    show([]);
    expect(keyboard()).toBe(input());
  });

  it('刚按回车发出去：两秒内照样算在打字，接着打的下一句开头是 1 也不会落到卡上', () => {
    draft('第一句');
    key('Enter', input());
    draft('');
    show([command('a')]);
    expect(document.activeElement).toBe(input());
    key('1', input());
    expect(said().filter(e => e.t === 'cardPress')).toEqual([]);
    show([]);
    wait(2100);
    show([command('b')]);
    expect(keyboard(), '停手两秒以后才让').toBe(card('b'));
  });

  it.each<[string, () => void]>([
    ['输入框里有字', () => draft('写了一半')],
    ['刚按过键', () => key('Backspace', input())],
    ['正在选字', () => fireEvent.compositionStart(input())],
    ['开着菜单', () => apply(['openMenu', 'plus', '', '', [{ key: 'x', title: 'x', desc: '', icon: '', checked: false, number: 1, more: false }]])],
  ])('%s：不抢，落下来的 1、Enter、空格都不算', (_name, busy) => {
    busy();
    const before = document.activeElement!;
    show([command('a')]);
    expect(document.activeElement).toBe(before);
    for (const k of ['1', 'Enter', ' ']) key(k, before);
    expect(said().filter(e => e.t === 'cardPress')).toEqual([]);
    fireEvent.compositionEnd(input());
  });

  it('Python 说别处在打字、或焦点在另一张卡的意见框里：不抢', () => {
    show([command('a')], { keyboard: false });
    expect(document.activeElement).toBe(input());
    $<HTMLInputElement>('.cfield').focus();
    show([command('a'), command('b')]);
    expect(document.activeElement).toBe(card('a').querySelector('.cfield'));
  });

  it('卡上按到不是快捷键的字：键盘还给输入框，字也落在那里', () => {
    show([command()]);
    expect(key('h'), '不拦下，字才打得进去').toBe(true);
    expect(document.activeElement).toBe(input());
    expect(said()).toEqual([]);
  });

  describe('焦点留在输入框里，由它代卡接快捷键：接着打中文，第一个字母就在选字', () => {
    const pressed = () => said().filter(e => e.t === 'cardPress');

    it('焦点一直在输入框，1 归卡、不进输入框', () => {
      show([command()]);
      expect([document.activeElement, keyboard()]).toEqual([input(), card('a')]);
      expect(key('1', input()), '拦下，字不进输入框').toBe(false);
      expect(pressed()).toEqual([{ t: 'cardPress', id: 'a', action: 'allow' }]);
      expect(told.filter(e => e.t === 'typing'), '不算在打字').toEqual([]);
    });

    it.each<[string, () => void]>([
      ['开始选字', () => fireEvent.compositionStart(input())],
      ['输入法接走了一个键', () => key('Process', input(), { keyCode: 229 })],
      ['按了别的字', () => key('h', input())],
      ['按了 Shift（多半是切中英文）', () => key('Shift', input())],
      ['粘贴、拖进来了字', () => fireEvent.input(input(), { target: { value: '' } })],
      ['Python 往输入框里填了字又清掉', () => { draft('建议'); draft(''); }],
      ['窗口把键盘交给输入框', () => apply(['focusInput'])],
      ['在卡以外按了鼠标', () => fireEvent.pointerDown(document.body)],
      ['点了一下输入框', () => fireEvent.pointerDown(input())],
      ['焦点去别处转了一圈', () => act(() => { const b = document.body.appendChild(document.createElement('button')); b.focus(); b.remove(); input().focus(); })],
      ['在右边翻文件', () => { const f = document.body.appendChild(Object.assign(document.createElement('div'), { className: 'fbody' })); fireEvent.wheel(f); f.remove(); }],
      ['开过菜单', () => { apply(['openMenu', 'plus', '', '', [{ key: 'x', title: 'x', desc: '', icon: '', checked: false, number: 1, more: false }]]); key('Escape'); }],
    ])('%s：从此不再代接，1、回车、Esc 都不是给卡的，点一下卡才算', (_name, turned) => {
      show([command()]);
      turned();
      fireEvent.compositionEnd(input());
      wait(5000);
      for (const k of ['1', 'Enter', 'Escape']) key(k, input());
      expect([pressed(), keyboard()]).toEqual([[], input()]);
      fireEvent.pointerDown(card('a'));
      fireEvent.click(card('a').querySelector('.chead')!);
      expect([document.activeElement, keyboard()], '还是由输入框代接').toEqual([input(), card('a')]);
      key('1', input());
      expect(pressed()).toEqual([{ t: 'cardPress', id: 'a', action: 'allow' }]);
    });

    it('选字的那几个键一个都不算：1 是选词，回车是上屏，Esc 是取消选字', () => {
      show([command()]);
      for (const [k, more] of [['1', { isComposing: true }], ['Enter', { keyCode: 229 }], ['Escape', { isComposing: true }]] as const) key(k, input(), more);
      expect(pressed()).toEqual([]);
    });

    it('输入框里有字就不代接，哪怕是没报过的', () => {
      show([command()]);
      input().value = '半句';
      key('1', input());
      expect(pressed()).toEqual([]);
      input().value = '';
    });

    it('按住不放、带 Ctrl 的不算；Ctrl 组合照旧归输入框', () => {
      show([command()]);
      expect(key('1', input(), { repeat: true })).toBe(false);
      for (const more of [{ ctrlKey: true }, { altKey: true }, { metaKey: true }]) expect(key('1', input(), more)).toBe(true);
      expect(key('v', input(), { ctrlKey: true })).toBe(true);
      expect(pressed()).toEqual([]);
    });

    it('卡收起了、又来一张要等点的：不接着代它', () => {
      show([command('a')]);
      show([command('b')], { keyboard: false });
      expect(keyboard()).toBe(input());
      key('1', input());
      expect(pressed()).toEqual([]);
    });

    it('点卡时输入框里写着草稿，或者是在卡上选字：焦点留在卡上，草稿不动', () => {
      draft('写了一半');
      show([command()]);
      card('a').focus();
      fireEvent.click(card('a').querySelector('.chead')!);
      expect(document.activeElement).toBe(card('a'));
      key('1');
      expect([pressed(), input().value]).toEqual([[{ t: 'cardPress', id: 'a', action: 'allow' }], '写了一半']);
      draft('');
      show([command('b')]);
      card('b').focus();
      getSelection()!.selectAllChildren(card('b').querySelector('.ctext')!);
      fireEvent.click(card('b').querySelector('.ctext')!);
      expect(document.activeElement).toBe(card('b'));
      getSelection()!.removeAllRanges();
    });
  });

  it('刚出来的半秒里按的键不算，还在按就接着等', () => {
    show([command()], { settled: false });
    for (let i = 0; i < 5; i++) { wait(300); key('1'); }
    expect(said()).toEqual([]);
    wait(510);
    key('1');
    expect(said()).toEqual([{ t: 'cardPress', id: 'a', action: 'allow' }]);
  });
});

describe('任务面板的浮层压着它', () => {
  let cover: (on: boolean) => void;
  beforeAll(async () => { const m = await import('./Cards'); cover = on => act(() => m.cover(on)); });
  afterEach(() => cover(false));

  it('新来的不拿键盘；本来拿着的也交出来，接着按的 1、回车都不算', () => {
    cover(true);
    show([command()]);
    expect(document.activeElement).toBe(input());
    cover(false);
    show([command('b')]);
    expect(keyboard()).toBe(card('b'));
    cover(true);
    expect(card('b').contains(keyboard())).toBe(false);
    wait(600);
    card('b').focus();
    for (const k of ['1', 'Enter', '2', '3', ' ']) key(k, card('b'));
    expect(said()).toEqual([]);
  });

  it('意见框里照样能写，回车不提交', () => {
    show([command()]);
    cover(true);
    const field = card('a').querySelector<HTMLInputElement>('.cfield')!;
    field.focus();
    expect(key('Enter', field), '也不落到别处').toBe(false);
    expect(key('x', field)).toBe(true);
    expect(said()).toEqual([]);
  });

  it('Esc 不归卡管，传出去收起浮层；露出来以后重新等半秒', () => {
    show([command()]);
    cover(true);
    card('a').focus();
    expect(key('Escape', card('a')), '没被拦下').toBe(true);
    expect(said()).toEqual([]);
    cover(false);
    fireEvent.click(button('允许'));
    expect(said(), '按钮刚露出来').toEqual([]);
    wait(600);
    fireEvent.click(button('允许'));
    expect(said()).toEqual([{ t: 'cardPress', id: 'a', action: 'allow' }]);
  });

  it('看得见的那截照样能点', () => {
    show([command()]);
    cover(true);
    fireEvent.click(button('拒绝'));
    expect(said()).toEqual([{ t: 'cardPress', id: 'a', action: 'deny' }]);
  });
});

it('刚出来的半秒里 Esc 照样算：急着停下来的人会连按', () => {
  show([command()], { settled: false });
  key('Escape');
  expect(said()).toEqual([{ t: 'cardPress', id: 'a', action: 'deny' }]);
});

describe('快捷键', () => {
  it.each([['1', 'allow'], ['2', 'deny'], ['3', 'remember'], ['Escape', 'deny']])('确认卡 %s 是 %s，不再往外传', (k, action) => {
    show([command()]);
    expect(key(k)).toBe(false);
    expect(said()).toEqual([{ t: 'cardPress', id: 'a', action }]);
  });

  it('没给「记住」：按 3 不算；Enter、空格、按住不放、带 Ctrl 的都不算', () => {
    show([command('a', { buttons: command().buttons.slice(0, 2) })]);
    for (const k of ['3', '4', 'Enter', ' ']) expect(key(k)).toBe(false);
    key('1', card('a'), { repeat: true });
    key('1', card('a'), { ctrlKey: true });
    key('1', card('a'), { keyCode: 229 });
    expect(said()).toEqual([]);
  });

  it('焦点在卡里别的东西上时，快捷键不算', () => {
    show([plan({ plan: '<pre>x</pre>' })]);
    const copy = $('.cplan button');
    expect(fireEvent.mouseDown(copy), '点复制不拿走键盘').toBe(false);
    copy.focus();
    key('Enter');
    expect(said()).toEqual([]);
  });

  it('意见框：数字是打字，Enter 和 Esc 都是带着意见拒绝，选字时不算', () => {
    show([command()]);
    const field = $<HTMLInputElement>('.cfield');
    field.focus();
    expect(key('1')).toBe(true);
    fireEvent(Object.assign(field, { value: 'ni' }), new InputEvent('input', { bubbles: true, isComposing: true }));
    key('Enter', field, { isComposing: true });
    expect(said()).toEqual([]);
    field.value = '你好';
    fireEvent.compositionEnd(field);
    key('Enter');
    key('Escape');
    expect(said()).toEqual([{ t: 'cardText', id: 'a', text: '你好' }, { t: 'cardPress', id: 'a', action: 'deny' }, { t: 'cardPress', id: 'a', action: 'deny' }]);
  });

  it('方案卡：Enter 是哪一项交给 Python 定，Esc 先不做；意见框里 Esc 回到卡上', () => {
    show([plan()]);
    key('Enter');
    key('Escape');
    const field = $<HTMLInputElement>('.cfield');
    field.focus();
    key('Enter');
    key('Escape');
    expect(document.activeElement).toBe(card('a'));
    expect(said().map(e => 'action' in e && e.action)).toEqual(['enter', 'cancel', 'enter']);
  });

  it('信任卡只有 Esc', () => {
    show([trust()]);
    for (const k of ['Enter', ' ', '1', '2', '3']) key(k);
    expect(said()).toEqual([]);
    key('Escape');
    expect(said()).toEqual([{ t: 'cardPress', id: 'a', action: 'skip' }]);
  });

  it('提问卡：数字选、最后一个数字进「其他」、← → 切题、Enter 提交、Esc 跳过，都带着第几题', () => {
    show([ask()]);
    key('2');
    key('9');
    key('ArrowLeft');
    key('Enter');
    key('Escape');
    fireEvent.click($('.atab'));
    fireEvent.click(button('上一题'));
    fireEvent.click($('.aopt'));
    const e = { id: 'a', q: 1 };
    expect(said()).toEqual([{ t: 'askPick', ...e, k: 1 }, { t: 'askGo', ...e, to: 0 }, { t: 'askNext', ...e }, { t: 'cardPress', id: 'a', action: 'skip' },
      { t: 'askGo', ...e, to: 0 }, { t: 'askGo', ...e, to: 0 }, { t: 'askPick', ...e, k: 0 }]);
    key('3', card('a'));
    expect(document.activeElement).toBe($('.cother'));
  });

  it('「其他」：带着第几版报；Python 换过就用它的，没换过不动', () => {
    show([ask()]);
    const field = $<HTMLInputElement>('.cother');
    field.focus();
    fireEvent.input(field, { target: { value: '丙' } });
    expect(said()).toEqual([{ t: 'askOther', id: 'a', rev: 0, text: '丙' }]);
    show([ask({ other: '丙' })]);
    expect($('.cother')).toBe(field);
    show([ask({ other: '', rev: 1 })]);
    expect($<HTMLInputElement>('.cother').value).toBe('');
  });
});

describe('窗口收在托盘里、最小化', () => {
  let hidden = false;
  /** 收起来、露出来。外壳里才有 lxShell。 */
  const tuck = (on: boolean) => { hidden = on; act(() => { document.dispatchEvent(new Event('visibilitychange')); }); };
  beforeEach(() => { vi.stubGlobal('lxShell', {}); Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden }); });
  afterEach(() => { tuck(false); wait(600); vi.stubGlobal('lxShell', undefined); delete (window as { lxShell?: unknown }).lxShell; });
  const pressed = () => said().filter(e => e.t === 'cardPress');

  it('露出来以后点击重新等半秒，快捷键要点一下卡才归它', () => {
    show([command()]);
    expect(keyboard()).toBe(card('a'));
    tuck(true);
    wait(3000);
    tuck(false);
    fireEvent.mouseDown(button('允许'));
    fireEvent.click(button('允许'));
    expect(pressed()).toEqual([]);
    wait(600);
    key('1', input());
    key('Escape', input());
    expect([pressed(), document.activeElement]).toEqual([[], input()]);
    fireEvent.click($('.chead'));
    wait(2100);
    key('1', input());
    expect(pressed()).toEqual([{ t: 'cardPress', id: 'a', action: 'allow' }]);
  });

  it('收着的时候来的不接快捷键', () => {
    tuck(true);
    show([command()]);
    tuck(false);
    wait(600);
    expect(document.activeElement).toBe(input());
    key('1', input());
    expect(pressed()).toEqual([]);
    fireEvent.mouseDown(button('允许'));
    fireEvent.click(button('允许'));
    expect(pressed()).toEqual([{ t: 'cardPress', id: 'a', action: 'allow' }]);
  });

  it('焦点真在卡上的（卡上选了字）：露出来以后也不在了', () => {
    show([command()], { keyboard: false });
    card('a').focus();
    tuck(true);
    tuck(false);
    wait(600);
    key('1');
    expect([document.activeElement, pressed()]).toEqual([document.body, []]);
  });

  it('画在 Qt 窗口里时照旧：快捷键还归它', () => {
    delete (window as { lxShell?: unknown }).lxShell;
    show([command()]);
    tuck(true);
    tuck(false);
    expect(keyboard()).toBe(card('a'));
    show([]);
    tuck(true);
    show([command('b')]);
    expect(keyboard()).toBe(card('b'));
  });
});
