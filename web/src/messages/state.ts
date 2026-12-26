/** 消息区的全部内容，和 Python 发来的每个操作怎么改它。纯函数，不碰 DOM、不读时钟（时间由调用方给）。

    展开 / 收起这种只关乎画面的状态不在这里，放在各组件自己身上。 */
import type { SaidQuote } from '../protocol.gen';
import type { CardView, HookView, PageOp, StepStatus, ToolInfo, Welcome } from './types';

export interface Tool extends ToolInfo {
  id: string; t0: number;
  detail: string; line: string; args: boolean;
  script: string; scriptHtml: string; scriptLang: string;
  tone: string; status: string; doc: string;
  stats: string[]; files: string[];
  out: string[]; lines: number;                      // 输出按到达的一段段存，只追加：展开着时不用整段重画
  thumbs: { key: string; src: string; tip: string }[];
  hooks: HookView[];
}

interface Base { id: string; folded?: boolean }
export type Block = Base & (
  | { kind: 'body'; fixed: string[]; tail: string }
  | { kind: 'think'; parts: string[]; size: number; live: boolean; t0: number; took: number | null; done: boolean }
  | { kind: 'group'; rows: Tool[]; closed: boolean; t0: number | null; t1: number }
  | { kind: 'tool'; tool: Tool }
  | { kind: 'hook'; view: HookView }
  | { kind: 'notice'; text: string; tone: string }
  | { kind: 'recovery'; title: string; details: string[] }
  | { kind: 'step'; n: number; title: string; status: StepStatus }
  | { kind: 'wait'; label: string; queue: boolean; t0: number }
  | { kind: 'retry'; message: string }
  | { kind: 'actions'; regen: boolean; pinned: boolean }
  | { kind: 'sum'; text: string });
export type BlockOf<K extends Block['kind']> = Extract<Block, { kind: K }>;

export interface Turn { kind: 'turn'; id: string; model: string; mode: string; live: boolean; t0: number; took: number | null; blocks: Block[] }
export interface Picture { kind: 'image'; id: string; src: string; width: number }
export interface Card { kind: 'card'; id: string; view: CardView; go: { text: string; enabled: boolean } }
export interface User {
  quotes: SaidQuote[]; parts: [0 | 1, string][];
  command: { name: string; args: string; full: string } | null;
  index: number | null;
}
export interface Round { id: string; user: User | null; items: (Turn | Picture | Card)[] }
export interface State {
  welcome: Welcome | null;                           // 空白页：没有消息时才画
  rounds: Round[];
  open: string | null;                               // 新的块加进哪段回复；卡片后面、新一轮开头是 null
  seq: number;
}
export const EMPTY: State = { welcome: null, rounds: [], open: null, seq: 0 };

const MAX_LINES = 4000;                              // 一次工具调用最多留这么多行输出，更早的丢掉
const isTurn = (x: Turn | Picture | Card): x is Turn => x.kind === 'turn';

// ── 就地改某一层（都返回新的，没变的部分共用，组件才能跳过不用重画的） ──

function lastRound(s: State, f: (r: Round) => Round): State {
  const r = s.rounds.at(-1);
  if (!r) return s;
  const next = f(r);
  return next === r ? s : { ...s, rounds: [...s.rounds.slice(0, -1), next] };
}
function mapTurns(r: Round, f: (t: Turn) => Turn): Round {
  let changed = false;
  const items = r.items.map(x => {
    if (!isTurn(x)) return x;
    const y = f(x);
    changed ||= y !== x;
    return y;
  });
  return changed ? { ...r, items } : r;
}
function openTurn(s: State, f: (t: Turn) => Turn): State {
  return lastRound(s, r => mapTurns(r, t => (t.id === s.open ? f(t) : t)));
}
/** 从最新的往回找第一个 f 肯改的块（返回 null = 不是它）。 */
function patchBlock(s: State, f: (b: Block) => Block | null): State {
  for (let i = s.rounds.length - 1; i >= 0; i--) {
    const round = s.rounds[i]!;
    for (let j = round.items.length - 1; j >= 0; j--) {
      const item = round.items[j]!;
      if (!isTurn(item)) continue;
      for (let k = item.blocks.length - 1; k >= 0; k--) {
        const next = f(item.blocks[k]!);
        if (!next) continue;
        const turn = { ...item, blocks: item.blocks.with(k, next) };
        return { ...s, rounds: s.rounds.with(i, { ...round, items: round.items.with(j, turn) }) };
      }
    }
  }
  return s;
}
function patchTool(s: State, id: string, f: (t: Tool) => Tool): State {
  return patchBlock(s, b => {
    if (b.kind === 'tool') return b.tool.id === id ? { ...b, tool: f(b.tool) } : null;
    if (b.kind !== 'group') return null;
    const i = b.rows.findLastIndex(t => t.id === id);
    return i < 0 ? null : { ...b, rows: b.rows.with(i, f(b.rows[i]!)) };
  });
}

// ── 轮次、回复、块 ──

function needRound(s: State): State {
  return s.rounds.length ? s : { ...s, seq: s.seq + 1, rounds: [{ id: `r${s.seq}`, user: null, items: [] }] };
}
function newTurn(s: State, model: string, mode: string, live: boolean, now: number): State {
  s = needRound(s);
  const t: Turn = { kind: 'turn', id: `t${s.seq}`, model, mode, live, t0: now, took: null, blocks: [] };
  return { ...lastRound(s, r => ({ ...r, items: [...r.items, t] })), open: t.id, seq: s.seq + 1 };
}
const needTurn = (s: State, now: number) => (s.open ? s : newTurn(s, '', '', false, now));

function closeGroup(t: Turn, now: number): Turn {
  const i = t.blocks.findLastIndex(b => b.kind === 'group');
  const g = t.blocks[i];
  return g?.kind === 'group' && !g.closed ? { ...t, blocks: t.blocks.with(i, { ...g, closed: true, t1: now }) } : t;
}
type NewBlock = Block extends infer B ? (B extends Block ? Omit<B, 'id'> & { id?: string } : never) : never;
/** 加一块。来了别的块，正在收的工具组就结束；后面又有东西，上一段就只是过渡回复，它的按钮拿掉。 */
function add(s: State, block: NewBlock, now: number): State {
  s = needTurn(s, now);
  const b = { ...block, id: block.id ?? `b${s.seq}` } as Block;
  return {
    ...openTurn(s, t => {
      t = closeGroup(t, now);
      const old = b.kind !== 'actions' && t.blocks.at(-1)?.kind === 'actions' ? t.blocks.slice(0, -1) : t.blocks;
      return { ...t, blocks: [...old, b] };
    }),
    seq: s.seq + 1,
  };
}

/** 停下来问用户的那一行（选项、交方案）。 */
const asks = (b: Block) => b.kind === 'tool' && b.tool.kind === 'ask';

/** 收起过程：思考、工具、步骤和中间的过渡回复收成一行，只露最后一段回答。
    问过用户的，问的那一行和它前面最近的一段话也露着：用户是看着那段话选的，往往正文就在那里，收掉就只剩一句「好，那就这样」。
    needAnswer：最后一块是回答才收（运行结束时用）；停在工具上、报了错的那轮要看得到停在哪。 */
function collapse(r: Round, needAnswer: boolean): Round {
  return mapTurns(r, t => {
    const all = t.blocks;
    if (all.some(b => b.kind === 'sum')) return t;
    const at = all.findLastIndex(b => b.kind === 'body');
    const end = at < 0 ? -1 : all[at + 1]?.kind === 'actions' ? at + 1 : at;
    const answers = (i: number) => at >= 0 && i >= at && i <= end;
    if (needAnswer && (!all.length || !answers(all.length - 1))) return t;
    const told = new Set(all.flatMap((b, i) => (asks(b) ? [all.findLastIndex((x, j) => j < i && x.kind === 'body')] : [])));
    const process = (b: Block) => !asks(b) && ['think', 'group', 'tool', 'hook', 'step'].includes(b.kind);
    const tools = all.reduce((n, b) => n + (b.kind === 'group' ? b.rows.length : b.kind === 'tool' && !asks(b) ? 1 : 0), 0);
    const thinks = all.filter(b => b.kind === 'think').length;
    if (!tools && !thinks) return t;
    const hide = (b: Block, i: number) => process(b) || (!answers(i) && !told.has(i) && (b.kind === 'body' || b.kind === 'actions'));
    const text = [tools && `调用了 ${tools} 次工具`, thinks && `思考 ${thinks} 次`].filter(Boolean).join('，');
    const blocks = all.map((b, i) => (hide(b, i) ? { ...b, folded: true } : b));
    blocks.splice(all.findIndex(hide), 0, { id: `${t.id}-sum`, kind: 'sum', text });
    return { ...t, blocks };
  });
}
const unpin = (s: State) => patchBlock(s, b => (b.kind === 'actions' && b.pinned ? { ...b, pinned: false } : null));

function addOutput(t: Tool, text: string): Tool {
  let out = [...t.out, text], lines = t.lines + text.split('\n').length;
  if (lines > MAX_LINES) {
    const keep = out.join('\n').split('\n').slice(-MAX_LINES);
    out = [keep.join('\n')];
    lines = keep.length;
  }
  return { ...t, out, lines };
}

export function reduce(s: State, op: PageOp, now: number): State {
  switch (op[0]) {
    case 'clear': return { ...EMPTY, seq: s.seq };
    case 'welcome': return { ...s, welcome: op[1] };
    case 'user': {
      s = lastRound(s, r => collapse(mapTurns(r, t => closeGroup(t, now)), false));
      const round: Round = { id: `r${s.seq}`, user: { quotes: [], parts: [], command: null, index: null }, items: [] };
      return { ...s, rounds: [...s.rounds, round], open: null, seq: s.seq + 1 };
    }
    case 'userText': return lastRound(s, r => ({ ...r, user: r.user && { ...r.user, quotes: op[1], parts: op[2], command: null } }));
    case 'userCommand': return lastRound(s, r => ({ ...r, user: r.user && { ...r.user, quotes: [], parts: [], command: { name: op[1], args: op[2], full: op[3] } } }));
    case 'userActions': return lastRound(s, r => ({ ...r, user: r.user && { ...r.user, index: op[1] } }));
    case 'image': return lastRound(needRound(s), r => ({ ...r, items: [...r.items, { kind: 'image', id: op[1], src: op[2], width: op[3] }] }));

    case 'turn': return newTurn(openTurn(s, t => closeGroup(t, now)), op[1], op[2], op[3], now);
    case 'stream': {
      const [, id, fixed, tail] = op;
      const next = patchBlock(s, b => (b.kind === 'body' && b.id === id ? { ...b, fixed: fixed ? [...b.fixed, fixed] : b.fixed, tail } : null));
      return next !== s ? next : add(s, { kind: 'body', id, fixed: fixed ? [fixed] : [], tail }, now);
    }
    case 'final': {
      const [, id, html] = op;
      const next = patchBlock(s, b => (b.kind === 'body' && b.id === id ? { ...b, fixed: [html], tail: '' } : null));
      return next !== s ? next : add(s, { kind: 'body', id, fixed: [html], tail: '' }, now);
    }
    case 'actions': return add(unpin(s), { kind: 'actions', id: op[1], regen: op[2], pinned: true }, now);
    case 'retireActions': return unpin(s);
    case 'endRun':
      return lastRound(s, r => collapse(mapTurns(r, t => ({ ...closeGroup(t, now), took: t.live ? t.took ?? (now - t.t0) / 1000 : t.took })), true));
    case 'collapse': return lastRound(s, r => collapse(r, true));

    case 'think': {
      s = needTurn(s, now);
      const live = s.rounds.at(-1)!.items.some(t => t.id === s.open && isTurn(t) && t.live);
      return add(s, { kind: 'think', parts: [], size: 0, live, t0: now, took: null, done: false }, now);
    }
    case 'thinkText': return patchBlock(s, b => (b.kind === 'think' && !b.done ? { ...b, parts: [...b.parts, op[1]], size: b.size + op[1].length } : null));
    case 'thinkEnd':
      return patchBlock(s, b => (b.kind === 'think' && !b.done
        ? { ...b, done: true, parts: [b.parts.join('')], took: b.live ? Math.max(1, Math.round((now - b.t0) / 1000)) : null } : null));

    case 'tool': {
      const [, id, info] = op;
      const tool: Tool = {
        ...info, id, t0: now, detail: '', line: '', args: false, script: '', scriptHtml: '', scriptLang: '',
        tone: '', status: '', doc: '', stats: [], files: [], out: [], lines: 0, thumbs: [], hooks: [],
      };
      if (tool.alone) return add(s, { kind: 'tool', tool }, now);
      s = needTurn(s, now);
      const turn = s.rounds.at(-1)!.items.find(t => t.id === s.open) as Turn;
      // 组一直开着就接着往里加：中间来过别的块的话 add() 已经把它关了。重画历史的组生来就是关的，看它是不是最后一块
      const last = turn.blocks.at(-1);
      if (last?.kind === 'group' && (turn.live ? !last.closed : true)) {
        return openTurn(s, t => ({ ...t, blocks: t.blocks.with(-1, { ...last, rows: [...last.rows, tool] }) }));
      }
      return add(s, { kind: 'group', rows: [tool], closed: !turn.live, t0: turn.live ? now : null, t1: now }, now);
    }
    case 'toolSet': return patchTool(s, op[1], t => ({ ...t, ...op[2] }));
    case 'toolOut': return patchTool(s, op[1], t => addOutput(t, op[2]));
    case 'toolImage': return patchTool(s, op[1], t => ({ ...t, thumbs: [...t.thumbs, { key: op[2], src: op[3], tip: op[4] }] }));
    case 'toolThumb': return patchTool(s, op[1], t => ({ ...t, thumbs: op[3] ? t.thumbs.map(p => (p.key === op[2] ? { ...p, src: op[3] } : p)) : t.thumbs.filter(p => p.key !== op[2]) }));
    case 'hook': return op[1] ? patchTool(s, op[1], t => ({ ...t, hooks: [...t.hooks, op[2]] })) : add(s, { kind: 'hook', view: op[2] }, now);
    case 'step': {
      const [, n, title, status] = op;
      s = needTurn(s, now);
      const shown = (s.rounds.at(-1)!.items.find(t => t.id === s.open) as Turn).blocks.some(b => b.kind === 'step' && b.n === n && !b.folded);
      return shown ? openTurn(s, t => setSteps(t, { [n]: status })) : add(s, { kind: 'step', n, title, status }, now);
    }
    case 'stepStatus': return lastRound(s, r => mapTurns(r, t => setSteps(t, op[1])));

    case 'notice': return add(s, { kind: 'notice', text: op[1], tone: op[2] }, now);
    case 'recovery': return add(s, { kind: 'recovery', title: op[1], details: op[2] }, now);
    case 'recoveryMore': return patchBlock(s, b => (b.kind === 'recovery' ? { ...b, details: [...b.details, ...op[1]] } : null));
    case 'waiting': return add(dropWait(s), { kind: 'wait', label: op[1], queue: op[2], t0: now }, now);
    case 'waitingPhase': return patchBlock(s, b => (b.kind === 'wait' ? { ...b, label: op[1], queue: op[2] } : null));
    case 'waitingOff': return dropWait(s);
    case 'retry': return add(s, { kind: 'retry', id: op[1], message: op[2] }, now);

    case 'card': {
      const card: Card = { kind: 'card', id: op[1], view: op[2], go: { text: '继续任务', enabled: true } };
      s = openTurn(needRound(s), t => closeGroup(t, now));
      return { ...lastRound(s, r => ({ ...r, items: [...r.items, card] })), open: null };       // 卡后面的内容另起一段
    }
    case 'cardButton':
      return { ...s, rounds: s.rounds.map(r => (r.items.some(c => c.id === op[1])
        ? { ...r, items: r.items.map(c => (c.kind === 'card' && c.id === op[1] ? { ...c, go: { text: op[2], enabled: op[3] } } : c)) } : r)) };

    case 'setup': case 'toEnd': case 'toStep': case 'selectBody': return s;       // 不改内容，见 app.tsx
    default: return op satisfies never;
  }
}

function setSteps(t: Turn, status: Record<string, string>): Turn {
  if (!t.blocks.some(b => b.kind === 'step' && status[b.n] && status[b.n] !== b.status)) return t;
  return { ...t, blocks: t.blocks.map(b => (b.kind === 'step' && status[b.n] ? { ...b, status: status[b.n] as StepStatus } : b)) };
}
function dropWait(s: State): State {
  return lastRound(s, r => mapTurns(r, t => (t.blocks.some(b => b.kind === 'wait') ? { ...t, blocks: t.blocks.filter(b => b.kind !== 'wait') } : t)));
}
