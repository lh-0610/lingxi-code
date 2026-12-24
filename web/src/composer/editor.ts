/** 输入框本身：一个原生 <textarea>，内容由它自己管（React 不回写 value，输入法选字时才不会被打断），
    Python 那边留一份影子。改动报上去，Python 要改时按「它以为的原文」合并。 */
import type { MouseEvent } from 'react';
import { send } from '../shared/bridge';
import type { ComposerEvent } from '../protocol.gen';
import { asBlock, replaced } from './draft';

const LONG = 20_000;                    // 超过这么长就不一字一报：停一下再报，点发送之类的动作前先补报
const LONG_WAIT_MS = 150;
const TYPING_EVERY_MS = 300;
const RECENT_MS = 2000;

let field: HTMLTextAreaElement | null = null;
let version = 0;                        // 第几版草稿：Python 每改一次加一
let told = '';
let composing = false;
let late: ReturnType<typeof setTimeout> | undefined;
let typedAt = -Infinity;                // 上次告诉 Python 正在按键
let keyAt = -Infinity;                  // 上次按键
let onEdit: (text: string, caret: number) => void = () => {};
let onReplaced: () => void = () => {};
let onPick: (path: string) => void = () => {};

export const adopt = (el: HTMLTextAreaElement | null) => { field = el; };
/** 用户改了字、Python 换了草稿：各叫一声（列表据此弹出和收起）。 */
export function watch(edited: typeof onEdit, replacedByHost: typeof onReplaced) { onEdit = edited; onReplaced = replacedByHost; }

/** 从列表里选定的文件：记下来，输入框里给它垫底色。 */
export const onPicked = (f: typeof onPick) => { onPick = f; };
export const picked = (path: string) => onPick(path);

function report() {
  clearTimeout(late);
  late = undefined;
  if (!field || composing || field.value === told) return;
  told = field.value;
  send({ t: 'typed', n: version, text: told });
}

/** 输入区的动作都从这里发：先把还没报的字报上去，Python 收到动作时手里的草稿就是最新的。 */
export function tell(event: ComposerEvent) {
  report();
  send(event);
}

/** 输入框里的字变了。choosing：浏览器说这次还在选字——以它为准，免得哪次没等到「选字结束」就一直不报。 */
export function changed(choosing: boolean) {
  composing = choosing;
  typing();
  if (!field || composing) return;
  if (field.value.length <= LONG) report();
  else { clearTimeout(late); late = setTimeout(report, LONG_WAIT_MS); }
  onEdit(field.value, field.selectionStart);
}

export function compose(on: boolean) {
  composing = on;
  if (!on) changed(false);              // 选定之后浏览器不再另发 input
}

/** 输入法正在选字：这时的 Enter 是选词，不是发送。 */
export const isComposing = (e: { isComposing: boolean; keyCode: number }) => composing || e.isComposing || e.keyCode === 229;

export function typing() {
  const now = performance.now();
  keyAt = now;
  if (now - typedAt < TYPING_EVERY_MS) return;
  typedAt = now;
  send({ t: 'typing' });
}

/** 键盘在侧栏浏览器的网页里（外壳说的）：一样算正忙着打字，新来的卡不接快捷键。 */
addEventListener('lx-elsewhere', () => { keyAt = performance.now(); });

/** 刚刚还在输入框里打字（或者正在选字）。 */
export const typedRecently = () => composing || performance.now() - keyAt < RECENT_MS;

/** 用户点了确认卡，不打字了：之前按的键不再算「刚刚」。输入框里有字、正在选字就不成，返回 false。 */
export function rest(): boolean {
  if (!field || field.value || composing) return false;
  keyAt = -Infinity;
  return true;
}

let clicked: HTMLTextAreaElement | HTMLInputElement | null = null;

/** 在一个文字框上点了右键：菜单由 Python 弹。 */
export function rightClick(e: MouseEvent<HTMLTextAreaElement | HTMLInputElement>) {
  e.preventDefault();
  e.stopPropagation();
  // 遮着的密钥不给剪切、复制
  const el = clicked = e.currentTarget, can = (what: string) => document.queryCommandEnabled?.(what) ?? false;
  tell({ t: 'inputMenu', x: Math.round(e.clientX), y: Math.round(e.clientY), selected: el.type !== 'password' && el.selectionStart !== el.selectionEnd, empty: !el.value, undo: can('undo'), redo: can('redo') });
}

/** 右键菜单里选的那一项，对刚才点了右键的那个框做（外壳用；画在 Qt 里时交给浏览器自己的命令）。 */
export function fieldDo(what: 'undo' | 'redo' | 'cut' | 'copy' | 'paste' | 'selectAll', text: string) {
  const el = clicked;
  if (!el?.isConnected) return;
  el.focus({ preventScroll: true });
  if (what === 'selectAll') el.select();
  else if (what === 'paste') { if (el === field) tell({ t: 'paste' }); else document.execCommand('insertText', false, text); }
  else if (what === 'undo' || what === 'redo') document.execCommand(what);
  else if (el.type !== 'password') {
    const picked = el.value.slice(el.selectionStart ?? 0, el.selectionEnd ?? 0);
    if (picked) send({ t: 'fieldCopied', text: picked });
    if (picked && what === 'cut') document.execCommand('delete');
  }
}

export function setDraft(n: number, text: string, was: string) {
  version = n;
  if (!field) return;
  const next = replaced(field.value, field.selectionEnd, text, was);
  if (field.value !== next.text) {
    field.value = next.text;
    field.setSelectionRange(next.caret, next.caret);
  }
  onReplaced();
  told = '\0';                          // 一定回一个：Python 只认新版本号的
  report();
}

/** 走浏览器自己的编辑命令，Ctrl+Z 能撤销。 */
export function insert(text: string, block: boolean, atEnd: boolean) {
  if (!field) return;
  field.focus();
  if (atEnd) field.setSelectionRange(field.value.length, field.value.length);
  document.execCommand('insertText', false, block ? asBlock(field.value.slice(0, field.selectionStart), text) : text);
}

/** 把第 from 个字到光标（给了 span 就是开头符合它的那一截）换成 text；能撤销。 */
export function replace(from: number, text: string, span?: RegExp) {
  if (!field) return;
  field.focus();
  field.setSelectionRange(from, span ? from + (span.exec(field.value.slice(from))?.[0].length ?? 0) : field.selectionStart);
  document.execCommand('insertText', false, text);
}

export function focus() {
  if (!field) return;
  field.focus();
  // 已经是焦点时上面那句什么都不做，而光标可能停在消息里选中的字上：打的字就没了去处。重设一次把光标拿回来
  if (!field.parentElement!.contains(getSelection()?.anchorNode ?? null)) field.setSelectionRange(field.selectionStart, field.selectionEnd);
}
