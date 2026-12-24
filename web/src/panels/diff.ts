/** 文件差异正文的 DOM。可能有几万行，不归 React 管：整份一次建好，换内容时整个换掉。

    每 BLOCK 行一块，块上有 content-visibility: auto：看不见的块浏览器不排版、不画，但字都在，选中、复制、翻到底都是真的。
    种类一样的几行是一个元素。原样纯文本，只经文字节点写进去。 */
import type { DiffRun, DiffView } from '../protocol.gen';

export const BLOCK = 50, LINE = 16;     // LINE 同 panels.css 里 .diff 的行高
const CELL = 6.6;                       // 量不了字宽时（测试环境）按这么宽算

type Piece = DiffRun & { from: number };

/** 把几段切成每块 BLOCK 行。marks 跟着切，隔几个字按这一截重新数。 */
export function blocks(runs: DiffRun[]): Piece[][] {
  const out: Piece[][] = [];
  let room = 0;
  for (const run of runs) {
    let at = 0, no = 0, left = run.rows, mark = 0, told = 0;       // 切到正文、行号的第几个字；标到第几个、第几个字
    while (left > 0) {
      if (!room) { out.push([]); room = BLOCK; }
      const rows = Math.min(left, room), from = at, noFrom = no;
      for (let i = 0; i < rows; i++) { at = run.text.indexOf('\n', at) + 1; no = run.numbers.indexOf('\n', no) + 1; }
      const marks: DiffRun['marks'] = [];
      for (let last = from; mark < run.marks.length; mark++) {
        const [skip, size, kind] = run.marks[mark]!, start = told + skip;
        if (start >= at) break;
        marks.push([start - last, size, kind]);
        last = told = start + size;
      }
      out.at(-1)!.push({ ...run, from, rows, marks, text: run.text.slice(from, at), numbers: run.numbers.slice(noFrom, no) });
      left -= rows;
      room -= rows;
    }
  }
  return out;
}

/** 最宽的一行，差不多宽的几行里挑（中文算两格）。只有一块块地排版，不先说好多宽，横着滚到一半会变长、底色会断。 */
export function widest(runs: DiffRun[], keep = 3): string[] {
  const best: { cells: number; text: string }[] = [];
  for (const { text } of runs) {
    for (let at = 0, end; at < text.length; at = end + 1) {
      end = text.indexOf('\n', at);
      if (end < 0) end = text.length;
      const floor = best.length < keep ? 0 : best.at(-1)!.cells;
      if ((end - at) * 8 <= floor) continue;                       // 全是制表符也排不上
      let cells = 0;
      for (let i = at; i < end; i++) { const c = text.charCodeAt(i); cells += c === 9 ? 8 - cells % 8 : c > 255 ? 2 : 1; }
      if (cells <= floor) continue;
      best.push({ cells, text: text.slice(at, end) });
      best.sort((a, b) => b.cells - a.cells);
      best.length = Math.min(best.length, keep);
    }
  }
  return best.map(b => b.text);
}

const spread = (text: string) => {      // 制表符换成空格：画布不认制表位
  let col = 0;
  return text.replace(/\t|[^\t]+/g, t => { const s = t === '\t' ? ' '.repeat(8 - col % 8) : t; col += s.length; return s; });
};

function measure(box: HTMLElement, lines: string[]): number {
  const pen = document.createElement('canvas').getContext?.('2d');
  if (!pen) return Math.max(0, ...lines.map(l => spread(l).length * CELL));
  const { fontSize, fontFamily } = getComputedStyle(box);
  pen.font = `${fontSize} ${fontFamily}`;
  return Math.max(0, ...lines.map(l => pen.measureText(spread(l)).width));
}

function code(piece: Piece): HTMLElement {
  const at = document.createElement('div');
  at.style.color = `var(--${piece.color.replaceAll('_', '-')})`;
  if (piece.ground) at.style.background = `color-mix(in srgb, var(--${piece.ground.replaceAll('_', '-')}) ${piece.percent}%, var(--mv-view-bg))`;
  let done = 0;
  for (const [skip, size, kind] of piece.marks) {
    if (skip) at.append(piece.text.slice(done, done + skip));
    done += skip;
    const word = document.createElement('span');
    word.className = `tok-${kind}`;
    word.textContent = piece.text.slice(done, done += size);
    at.append(word);
  }
  at.append(piece.text.slice(done));
  return at;
}

export function fill(box: HTMLElement, view: DiffView) {
  const all = document.createElement('div');
  all.className = 'drows';
  all.style.setProperty('--gutter', `${view.gutter}ch`);
  all.style.minWidth = `max(100%, calc(${view.gutter}ch + ${Math.ceil(measure(box, widest(view.runs)))}px + 12px))`;         // 窄的也铺满：底色到边，右边空着的地方也能开始选
  for (const pieces of blocks(view.runs)) {
    const block = document.createElement('div'), numbers = document.createElement('div');
    block.className = 'dblock';
    block.style.height = `${LINE * pieces.reduce((n, p) => n + p.rows, 0)}px`;
    numbers.className = 'dno';
    numbers.setAttribute('aria-hidden', 'true');
    numbers.textContent = view.gutter ? pieces.map(p => p.numbers).join('') : '';
    block.append(numbers, ...pieces.map(code));
    all.append(block);
  }
  box.replaceChildren(all);
}

/** 第 row 行摆在正中间；-1：开头。 */
export const topOf = (row: number, height: number) => (row < 0 ? 0 : Math.max(0, row * LINE - (height - LINE) / 2));

/** 在哪一份差异里选中了字。 */
export function pickedIn(): Element | null {
  const picked = getSelection();
  if (!picked?.rangeCount || picked.isCollapsed) return null;
  const at = picked.getRangeAt(0).commonAncestorContainer;
  return (at instanceof Element ? at : at.parentElement)?.closest('.diff') ?? null;
}

/** 选中的字，照原样：行号不算，一块块之间不多出换行。 */
export function pickedText(): string {
  if (!pickedIn()) return getSelection()?.toString() ?? '';
  const got = getSelection()!.getRangeAt(0).cloneContents();
  for (const no of got.querySelectorAll('.dno')) no.remove();
  return got.textContent ?? '';
}
