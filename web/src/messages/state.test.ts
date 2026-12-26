import { describe, expect, it } from 'vitest';
import { EMPTY, reduce, type Block, type BlockOf, type State, type Turn } from './state';
import type { PageOp, ToolInfo } from './types';

let clock = 0;
const run = (ops: PageOp[], from: State = EMPTY) => ops.reduce((s, op) => reduce(s, op, (clock += 1000)), from);
const turns = (s: State) => s.rounds.flatMap(r => r.items.filter((x): x is Turn => x.kind === 'turn'));
const blocks = (s: State) => turns(s).flatMap(t => t.blocks);
const kinds = (s: State) => blocks(s).map(b => b.kind + (b.folded ? '（收）' : ''));
const find = <K extends Block['kind']>(s: State, kind: K) => blocks(s).filter((b): b is BlockOf<K> => b.kind === kind);
const tool = (id: string, over: Partial<ToolInfo> = {}): PageOp =>
  ['tool', id, { name: '读取文件', verb: '读取', kind: 'read', icon: 'file', live: true, alone: false, multi: false, ...over }];

describe('工具分组', () => {
  it('连着的收成一组，来了别的块就结束，之后另起一组', () => {
    const s = run([['user'], ['turn', 'm', '', true], tool('a'), tool('b'), ['notice', '提示', 'muted2'], tool('c')]);
    const [one, two] = find(s, 'group');
    expect(one!.rows.map(r => r.id)).toEqual(['a', 'b']);
    expect(one!.closed).toBe(true);
    expect(two!.closed).toBe(false);
  });
  it('改文件的单独一行，也会结束前面那一组', () => {
    const s = run([['user'], ['turn', 'm', '', true], tool('a'), tool('e', { kind: 'edit', alone: true })]);
    expect(kinds(s)).toEqual(['group', 'tool']);
    expect(find(s, 'group')[0]!.closed).toBe(true);
  });
  it('重画历史：组一开始就是结束的，照样接着往里收', () => {
    const s = run([['user'], ['turn', '', '', false], tool('a', { live: false }), tool('b', { live: false }), tool('c', { live: false })]);
    expect(find(s, 'group')).toHaveLength(1);
    expect(find(s, 'group')[0]!.rows).toHaveLength(3);
  });
  it('改一行只换那一行的对象，别的行原样（组件靠这个跳过重画）', () => {
    const a = run([['user'], ['turn', 'm', '', true], tool('a'), tool('b')]);
    const b = run([['toolSet', 'b', { tone: 'bad', status: '失败' }]], a);
    expect(find(b, 'group')[0]!.rows[0]).toBe(find(a, 'group')[0]!.rows[0]);
    expect(find(b, 'group')[0]!.rows[1]).toMatchObject({ tone: 'bad', status: '失败', detail: '' });
  });
  it('输出只留最近四千行', () => {
    const many = Array.from({ length: 4100 }, (_, i) => String(i)).join('\n');
    const row = find(run([['user'], ['turn', '', '', true], tool('a'), ['toolOut', 'a', many]]), 'group')[0]!.rows[0]!;
    expect(row.lines).toBe(4000);
    expect(row.out.join('\n').split('\n')[0]).toBe('100');
  });
});

describe('收起过程', () => {
  const answered: PageOp[] = [['user'], ['turn', 'm', '', true], ['think'], ['thinkEnd'], ['final', 'b1', '先看看'], ['actions', 'a1', false],
    tool('t'), ['notice', '超时重试', 'orange'], ['final', 'b2', '好了'], ['actions', 'a2', true]];
  it('以回答收尾才收：过程和过渡回复收起，提示和最终回答留着', () => {
    const s = run([...answered, ['endRun']]);
    expect(kinds(s)).toEqual(['sum', 'think（收）', 'body（收）', 'group（收）', 'notice', 'body', 'actions']);
    expect(find(s, 'sum')[0]!.text).toBe('调用了 1 次工具，思考 1 次');
  });
  it('停在工具上的先不收；开了新的一轮才收', () => {
    const stopped = run([['user'], ['turn', 'm', '', true], ['final', 'b', '我来看看'], tool('t'), ['endRun']]);
    expect(kinds(stopped)).not.toContain('sum');
    expect(kinds(run([['user']], stopped))).toEqual(['body', 'sum', 'group（收）']);
  });
  const ask = tool('q', { name: '问你', verb: '问你', kind: 'ask', alone: true });
  it('问过用户的：问的那一行和前面那段话留着，别的照收，次数只算收起来的', () => {
    const s = run([['user'], ['turn', 'm', '', true], ['final', 'b1', '先看看'], tool('t'), ['think'], ['thinkEnd'], ['final', 'b2', '一长段清单'], ask,
      ['toolSet', 'q', { line: '做哪块 → 先不做' }], ['think'], ['thinkEnd'], ['final', 'b3', '好，那先不动'], ['actions', 'a', true], ['endRun']]);
    expect(kinds(s)).toEqual(['sum', 'body（收）', 'group（收）', 'think（收）', 'body', 'tool', 'think（收）', 'body', 'actions']);
    expect(find(s, 'body').filter(b => !b.folded).map(b => b.id)).toEqual(['b2', 'b3']);
    expect(find(s, 'sum')[0]!.text).toBe('调用了 1 次工具，思考 2 次');
  });
  it('说完又动了别的才问：前面那段话照样留着；问了几次，每次前面的都留', () => {
    const s = run([['user'], ['turn', 'm', '', true], ['final', 'b1', '方案一'], tool('t'), ask, ['final', 'b2', '方案二'], tool('q2', { kind: 'ask', alone: true }), tool('u'), ['final', 'b3', '好了'], ['endRun']]);
    expect(kinds(s)).toEqual(['body', 'sum', 'group（收）', 'tool', 'body', 'tool', 'group（收）', 'body']);
  });
  it('只问了一句、没有别的过程：没什么可收', () =>
    expect(kinds(run([['user'], ['turn', 'm', '', true], ask, ['final', 'b', '好'], ['endRun']]))).toEqual(['tool', 'body']));
  it('只收一次', () => expect(find(run([...answered, ['endRun'], ['collapse'], ['user']]), 'sum')).toHaveLength(1));
});

describe('正文和按钮', () => {
  it('流式：写定的往后接，尾巴整段换，定稿替换全部', () => {
    let s = run([['user'], ['turn', 'm', '', true], ['stream', 'b', '', '一'], ['stream', 'b', '<p>一</p>', '二'], ['stream', 'b', '<p>二</p>', '三']]);
    expect(find(s, 'body')).toMatchObject([{ fixed: ['<p>一</p>', '<p>二</p>'], tail: '三' }]);
    s = run([['final', 'b', '<p>全文</p>']], s);
    expect(find(s, 'body')).toMatchObject([{ fixed: ['<p>全文</p>'], tail: '' }]);
  });
  it('后面又来了别的块：上一段是过渡回复，按钮拿掉', () =>
    expect(kinds(run([['user'], ['turn', 'm', '', true], ['final', 'b', 'x'], ['actions', 'a', false], tool('t')]))).toEqual(['body', 'group']));
  it('只有最新一条回答的按钮常显', () => {
    const one: PageOp[] = [['user'], ['turn', 'm', '', true], ['final', 'b', 'x'], ['actions', 'a', true]];
    expect(find(run([...one, ['user'], ['turn', 'm', '', true], ['final', 'c', 'y'], ['actions', 'd', true]]), 'actions').map(b => b.pinned)).toEqual([false, true]);
    expect(find(run([...one, ['retireActions']]), 'actions')[0]!.pinned).toBe(false);
  });
});

describe('其余', () => {
  it('结果卡后面的内容另起一段，不加进卡片前面那段回复', () => {
    const s = run([['user'], ['turn', 'm', '', true], ['final', 'b', 'x'], ['card', 'c', { tone: 'ok' }], ['notice', '继续任务', 'muted2']]);
    expect(s.rounds[0]!.items.map(x => x.kind)).toEqual(['turn', 'card', 'turn']);
  });
  it('按钮改的是那张卡', () => {
    const s = run([['user'], ['card', 'c1', {}], ['user'], ['card', 'c2', {}], ['cardButton', 'c1', '已继续', false]]);
    expect(s.rounds.map(r => r.items[0])).toMatchObject([{ go: { text: '已继续', enabled: false } }, { go: { text: '继续任务', enabled: true } }]);
  });
  it('还没有用户消息，程序提示先到：照样有地方放', () => expect(kinds(run([['notice', '缺模型', 'orange']]))).toEqual(['notice']));
  it('同一步再来一次是改状态，不重复插', () => {
    const s = run([['user'], ['turn', 'm', '', true], ['step', 1, '查', 'in_progress'], ['stepStatus', { 1: 'done', 2: 'pending' }], ['step', 1, '查', 'in_progress']]);
    expect(find(s, 'step')).toMatchObject([{ n: 1, status: 'in_progress' }]);
  });
  it('等待提示只有一个，拿掉就没了', () => {
    const s = run([['user'], ['turn', 'm', '', true], ['waiting', '等待响应', true], ['waiting', '等待响应', true], ['waitingPhase', '模型思考中', false]]);
    expect(find(s, 'wait')).toMatchObject([{ label: '模型思考中', queue: false }]);
    expect(kinds(run([['waitingOff']], s))).toEqual([]);
  });
  it('清空后编号接着往下走，不会和旧的撞', () => {
    const s = run([['user'], ['turn', 'm', '', true], ['clear']]);
    expect(s.rounds).toEqual([]);
    expect(s.seq).toBeGreaterThan(0);
  });
});

describe('缩略图', () => {
  const row = (s: State) => find(s, 'group')[0]!.rows;
  const from = run([['user'], ['turn', '', '', false], tool('a', { live: false }), ['toolImage', 'a', 'i1', '', '一'], ['toolImage', 'a', 'i2', '', '二'],
    tool('b', { live: false }), ['toolImage', 'b', 'i3', '', '三']]);
  it('画好了补在自己那一格，别的行不动', () => {
    const s = run([['toolThumb', 'a', 'i2', 'data:x']], from);
    expect(row(s).map(t => t.thumbs.map(p => p.src))).toEqual([['', 'data:x'], ['']]);
    expect(row(s)[1]).toBe(row(from)[1]);
  });
  it('画不出来的拿掉；对不上号的不管', () => {
    expect(row(run([['toolThumb', 'a', 'i1', '']], from))[0]!.thumbs.map(p => p.key)).toEqual(['i2']);
    expect(row(run([['toolThumb', 'a', 'i9', 'data:x']], from))[0]!.thumbs.map(p => p.src)).toEqual(['', '']);
  });
});
