/** 从输入框弹上来的两种列表：开头打 / 列命令，打 @ 逐层列文件。

    什么时候弹、按键怎么走在这里；列表里有什么问 Python（命令每次重新读文件，目录由它列）。回答要等
    几毫秒，这期间按的 Enter / 方向键先记着，回答到了再按顺序做——不然手快的人会把「/pl」直接发出去。 */
import { createStore } from '../shared/store';
import type { CommandRow, FileRow } from '../protocol.gen';
import { replace, tell } from './editor';

export type List =
  | { kind: 'commands'; prefix: string; rows: CommandRow[]; more: number; at: number }      // at：-1 没选，rows.length 是「新建命令」
  | { kind: 'files'; up: boolean; rows: FileRow[]; more: number; at: number; mark: number }; // mark：@ 在第几个字

export const KEYS = ['ArrowUp', 'ArrowDown', 'Tab', 'Enter', 'Escape'] as const;
export type Key = typeof KEYS[number];

const ANSWER_MS = 3000;
export const lists = createStore<{ list: List | null }>({ list: null });
let asked: { kind: List['kind']; what: string } | null = null;
let giveUp: ReturnType<typeof setTimeout> | undefined;
let waiting: Key[] = [];
let mark = 0;                           // @ 的位置
let level = 0;                          // 这一层目录从第几个字开始算筛选词（进文件夹以后，前面打的不再算）

/** 光标还在开头那个 /名字 里时返回已经打的名字（可能是空串），否则 null。 */
export function slashPrefix(text: string, caret: number): string | null {
  if (!text.startsWith('/') || caret < 1) return null;
  const typed = text.slice(1, caret);
  return /[\s/]/.test(typed) ? null : typed;
}

/** 光标前面没打完的 @：@ 前面不能是字母数字（邮箱、装饰器不算），后面到光标不能有空白。 */
export function mentionAt(text: string, caret: number): number | null {
  const at = text.lastIndexOf('@', caret - 1);
  if (caret < 1 || at < 0 || (at > 0 && /[\p{L}\p{N}]/u.test(text[at - 1]!)) || /\s/.test(text.slice(at + 1, caret))) return null;
  return at;
}

const open = () => lists.get().list;
export const isOpen = () => !!(open() || asked);
/** Shift+Enter 在命令列表开着时照样是换行。 */
export const takes = (key: string, shift: boolean): key is Key =>
  isOpen() && (KEYS as readonly string[]).includes(key) && !(key === 'Enter' && shift && (open() ?? asked)!.kind === 'commands');

function ask(kind: List['kind'], what: string) {
  asked = { kind, what };
  clearTimeout(giveUp);
  giveUp = setTimeout(() => { close(); }, ANSWER_MS);      // 没有回答：当没有列表，别把 Enter 一直扣着
}

export function close() {
  asked = null;
  clearTimeout(giveUp);
  if (open()) lists.set({ list: null });
  replay();
}

/** 用户改了输入框：看看该不该弹。 */
export function look(text: string, caret: number) {
  const prefix = slashPrefix(text, caret);
  if (prefix !== null) {
    ask('commands', prefix);
    tell({ t: 'askCommands', prefix });
    return;
  }
  const at = mentionAt(text, caret);
  if (at === null) { if (isOpen()) close(); return; }
  const fresh = (open() ?? asked)?.kind !== 'files' || at !== mark;
  mark = at;
  if (fresh || caret < level) level = at + 1;
  const query = text.slice(level, caret);
  ask('files', query);
  tell({ t: 'askFiles', query, fresh });
}

function answered(kind: List['kind'], what: string, list: List | null) {
  if (asked?.kind !== kind || asked.what !== what) return;            // 又接着打字了：等新的那份
  asked = null;
  clearTimeout(giveUp);
  lists.set({ list });
  replay();
}
export function gotCommands(prefix: string, rows: CommandRow[], more: number) {
  // 一个都没匹配上：哪行都不选——Enter 是照原样发出去，选在「新建」上会让人以为 Enter 是新建
  answered('commands', prefix, { kind: 'commands', prefix, rows, more, at: rows.length ? 0 : -1 });
}
export function gotFiles(query: string, up: boolean, rows: FileRow[], more: number) {
  // 有筛选词时先选第一个匹配的：不然进了子文件夹再打字，选着的一直是最上面的「..」，回车就退回去了
  answered('files', query, up || rows.length ? { kind: 'files', up, rows, more, at: up && query && rows.length ? 1 : 0, mark } : null);
}
export function pickedFile(path: string) {
  close();
  replace(mark, `@${path} `);
}

function replay() {
  const keys = waiting;
  waiting = [];
  keys.forEach(press);
}

export function press(key: Key) {
  if (asked) { waiting.push(key); return; }
  const list = open();
  if (!list) {
    if (key === 'Enter') tell({ t: 'enter' });
    return;
  }
  const size = list.kind === 'commands' ? list.rows.length + 1 : list.rows.length + (list.up ? 1 : 0);
  switch (key) {
    case 'Escape': close(); break;
    case 'ArrowUp': case 'ArrowDown': {
      const step = key === 'ArrowUp' ? -1 : 1;
      const at = list.kind === 'files' ? Math.min(size - 1, Math.max(0, list.at + step))
        : ((list.at >= 0 ? list.at : step > 0 ? -1 : 0) + step + size) % size;
      lists.set({ list: { ...list, at } });
      break;
    }
    case 'Tab':
      if (list.kind === 'files') { choose(list.at); break; }
      if (list.rows[list.at]) replace(0, `/${list.rows[list.at]!.name} `, /^\/\S*\s?/);
      break;
    case 'Enter': choose(list.at); break;
  }
}

/** 选了第 i 行（回车或点击）。 */
export function choose(i: number) {
  const list = open();
  if (!list) return;
  if (list.kind === 'files') {
    const name = list.up && i === 0 ? '..' : list.rows[i - (list.up ? 1 : 0)]?.name;
    if (name === undefined) return;
    level = caretOf();
    ask('files', '');                   // 进了文件夹会回来一份新列表；是文件就回 pickedFile
    tell({ t: 'pickFile', name });
    return;
  }
  const row = list.rows[i];
  close();
  if (row) tell({ t: 'runCommand', name: row.name });
  else if (i < 0) tell({ t: 'enter' });
  else tell({ t: 'newCommand', prefix: list.prefix });
}

const caretOf = () => (document.getElementById('input') as HTMLTextAreaElement | null)?.selectionStart ?? 0;
