/** 对话内搜索（Ctrl+F）。直接在画好的页面上找：同一块里跨标签的文字也搜得到，命中用 CSS 高亮画，不改 DOM。
    可搜的块带类名 f；命中在收着的地方时，从里往外一层层打开（各组件用 useDisclosure 登记）。 */
import { flushSync } from 'react-dom';
import { send } from '../shared/bridge';
import { disclosures } from '../shared/ui';
import { box, hold } from './scroll';

/** 工具的参数和脚本点开才建：里面有要找的字的，搜之前先建出来（保持收着）。 */
export interface Lazy { has(needle: string): boolean; build(): void }
export const lazy = new Set<Lazy>();

let last: { needle: string; i: number } | null = null;

/** 只清自己画的：文件差异里选中的字也是高亮（panels/held.ts）。 */
const clear = () => { CSS.highlights.delete('found'); CSS.highlights.delete('current'); };
export function forget() { last = null; clear(); }

export function reveal(target: Element) {
  const layers: Element[] = [];
  for (let p: Element | null = target; p; p = p.parentElement) if (disclosures.has(p)) layers.push(p);
  flushSync(() => layers.forEach(p => disclosures.get(p)?.(target)));
}

function hitsIn(box: Element, needle: string): Range[] {
  const nodes: [number, Text][] = [];
  const walker = document.createTreeWalker(box, NodeFilter.SHOW_TEXT);
  let all = '';
  while (walker.nextNode()) {
    const n = walker.currentNode as Text;
    if (n.parentElement?.closest('button, .node, .code-head')) continue;
    nodes.push([all.length, n]);
    all += n.data;
  }
  all = all.toLowerCase();
  const place = (i: number): [Text, number] => { const [at, n] = nodes.findLast(x => x[0] <= i)!; return [n, i - at]; };
  const out: Range[] = [];
  for (let i = all.indexOf(needle); i >= 0; i = all.indexOf(needle, i + needle.length)) {
    const [a, ao] = place(i), [z, zo] = place(i + needle.length - 1);
    const range = new Range();
    range.setStart(a, Math.min(ao, a.length));
    range.setEnd(z, Math.min(zo + 1, z.length));
    out.push(range);
  }
  return out;
}

export function search(text: string, back: boolean) {
  clear();
  const needle = text.toLowerCase();
  if (!needle) { last = null; return; }
  flushSync(() => lazy.forEach(x => { if (x.has(needle)) x.build(); }));
  const hits = [...document.querySelectorAll('#col .f')].flatMap(box => hitsIn(box, needle));
  if (!hits.length) { last = { needle, i: -1 }; send({ t: 'find', n: 0, total: 0 }); return; }
  const from = last?.needle === needle ? last.i : back ? hits.length : -1;
  const i = (from + (back ? -1 : 1) + hits.length) % hits.length;
  last = { needle, i };
  const hit = hits[i]!;
  CSS.highlights.set('found', new Highlight(...hits));
  CSS.highlights.set('current', Object.assign(new Highlight(hit), { priority: 1 }));
  const at = hit.startContainer.parentElement!;
  reveal(at);
  hold();
  at.scrollIntoView({ block: 'center', behavior: 'instant' });
  const top = hit.getBoundingClientRect().top - box.getBoundingClientRect().top;
  if (top < 40 || top > box.clientHeight - 60) box.scrollTop += top - box.clientHeight / 3;
  send({ t: 'find', n: i + 1, total: hits.length });
}

export function toStep(n: number, title: string) {
  const all = [...document.querySelectorAll<HTMLElement>(`#col .step[data-n="${n}"]`)];
  const step = all.findLast(e => e.dataset.title === title) ?? all.at(-1);
  if (!step) return;
  reveal(step);
  hold();
  box.scrollTo({ top: box.scrollTop + step.getBoundingClientRect().top - box.getBoundingClientRect().top - 24, behavior: 'smooth' });
  step.classList.add('flash');
  setTimeout(() => step.classList.remove('flash'), 1400);
}
