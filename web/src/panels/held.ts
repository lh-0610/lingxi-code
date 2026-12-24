/** 在文件差异里选中的字。松了手键盘就还给刚才打字的地方，选中的样子自己画（CSS 高亮），Ctrl+C、Ctrl+A、右键照样认它。

    键盘不能留在正文上：输入法只在能打字的地方才开。留着的话接着打中文，第一个字母会直接成了英文，等它按下来再把键盘切过去已经晚了（实测）。 */
import * as editor from '../composer/editor';

type Field = HTMLInputElement | HTMLTextAreaElement;
const isField = (e: Element | null | undefined): e is Field => (e instanceof HTMLInputElement || e instanceof HTMLTextAreaElement) && e.isConnected;

let from: Element | null = null;        // 鼠标按在哪一份上
let before: Element | null = null;      // 按下之前谁拿着键盘
let ends: [Node, number, Node, number] | null = null;       // 从哪儿选到哪儿；只点了一下的也记着，按住 Shift 再点从这儿接着选
let range: Range | null = null;
let caret = '';                         // 键盘还回去时那个文字框里选着什么
let settle: (() => void) | null = null;         // 松手以后还没定完的那一下

const spot = (f: Element | null) => (isField(f) ? `${f.selectionStart} ${f.selectionEnd}` : '');
const diffOf = (n: Node | null | undefined) => (n instanceof Element ? n : n?.parentElement)?.closest('.diff') ?? null;

/** 选中的那一段；没选、藏着、内容换掉了都算没有。 */
export function held(): Range | null {
  if (!range || range.collapsed) return null;
  return diffOf(range.commonAncestorContainer)?.closest('[hidden]') === null ? range : null;
}

export function release() {
  if (!range) return;
  range = ends = null;
  CSS.highlights.delete('picked');
}

function keep(box: Element) {
  const s = getSelection();
  release();
  if (!s?.rangeCount || !box.contains(s.anchorNode) || !box.contains(s.focusNode)) return;
  ends = [s.anchorNode!, s.anchorOffset, s.focusNode!, s.focusOffset];
  range = s.getRangeAt(0).cloneRange();
  if (!range.collapsed) CSS.highlights.set('picked', new Highlight(range));
}

function giveBack() {
  if (!isField(before)) editor.focus();
  else {
    before.focus({ preventScroll: true });
    // 本来就拿着键盘的话上面那句什么都不做，光标还停在正文里
    if (!before.parentElement!.contains(getSelection()?.anchorNode ?? null)) before.setSelectionRange(before.selectionStart, before.selectionEnd);
  }
  caret = spot(document.activeElement);
}

/** 按下鼠标：先换回浏览器自己的选择，按住 Shift 接着选、在选中的字上点右键都由它来。拖滚动条不算。 */
export function press(box: Element, x: number, y: number) {
  const r = box.getBoundingClientRect();
  if (box.clientWidth && (x >= r.left + box.clientLeft + box.clientWidth || y >= r.top + box.clientTop + box.clientHeight)) return;
  before = document.activeElement;
  from = box;
  const was = ends && box.contains(ends[0]) && box.contains(ends[2]) ? ends : null;
  release();
  if (was) getSelection()?.setBaseAndExtent(...was);
}

/** 整份都选上。 */
export function pickAll(box: Element) {
  settle = null;                        // 刚松开右键就点了「全选」：那一下还没定完，别让它把这次选的清掉
  before = document.activeElement;
  getSelection()?.selectAllChildren(box);
  keep(box);
  giveBack();
}

// 松手那一下浏览器还要按鼠标底下的东西定一次选择，等它定完。什么都没选（只点了一下）就不用等，键盘当场还回去
addEventListener('mouseup', () => {
  const box = from;
  from = null;
  if (!box) return;
  settle = () => { settle = null; if (box.isConnected && !from) { keep(box); giveBack(); } };
  setTimeout(() => settle?.());
}, true);
addEventListener('click', () => { if (getSelection()?.isCollapsed) settle?.(); }, true);
// 在别处按了鼠标、打了字：和浏览器自己的选择一样，不选了。不拿焦点的按钮不算
addEventListener('mousedown', e => {
  if (diffOf(e.target as Node)) return;
  from = null;
  if (!e.defaultPrevented) release();
});
for (const kind of ['input', 'compositionstart']) addEventListener(kind, release, true);

/** 键盘所在的文字框里后来又选了字：Ctrl+C 归它。 */
const superseded = () => { const f = document.activeElement; return isField(f) && f.selectionStart !== f.selectionEnd && spot(f) !== caret; };

addEventListener('keydown', e => {
  if (e.key.toLowerCase() !== 'a' || !(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey) return;
  const box = diffOf(held()?.commonAncestorContainer);
  if (!box) return;
  e.preventDefault();
  e.stopPropagation();
  pickAll(box);
}, true);

/** 差异里正选着的：松了手的，或者还在拖的。 */
function picked(): Range | null {
  const s = getSelection();
  return held() ?? (s?.rangeCount && !s.isCollapsed && diffOf(s.getRangeAt(0).commonAncestorContainer) ? s.getRangeAt(0) : null);
}

/** 选中的字，照原样：差异里的行号不算，一块块之间不多出换行。 */
export function pickedText(): string {
  const got = picked()?.cloneContents();
  if (!got) return getSelection()?.toString() ?? '';
  for (const no of got.querySelectorAll('.dno')) no.remove();
  return got.textContent ?? '';
}

addEventListener('copy', e => {
  if (!picked() || superseded()) return;
  e.clipboardData?.setData('text/plain', pickedText());
  e.preventDefault();
  e.stopPropagation();
}, true);
