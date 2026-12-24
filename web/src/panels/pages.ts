/** 文档的页面：摆在哪、现在要哪几块图、停在哪一页。图由 Python 画（pdf_tiles.py），这里只说要哪几块。

    - 只有看得见的几页在页面上，上千页的文档也一样；离得远的连图一起扔掉。
    - 尺寸和位置一律按屏幕像素取整，图和格子一比一，字才不糊。
    - 换了大小、重新转过：旧图先拉伸着顶上，新的来齐了再换，不闪白。 */
import type { DocSheets, DocTile, PanelEvent } from '../protocol.gen';

export const TILE = 1024;               // 同 pdf_tiles.TILE
const EDGE = 6, GAP = 3, POINT = 96 / 72;                  // 四周、两页之间留多少；一个点是几个像素（同 Qt 版）
const SETTLED_MS = 200;

export interface Placed { x: number; y: number; w: number; h: number }
/** 每一页在哪（屏幕像素）。zoom 是 null：每页都按宽度铺满。 */
export function lay(sizes: DocSheets['sizes'], zoom: number | null, room: number, ratio: number) {
  const px = (n: number) => Math.max(1, Math.round(n)), edge = px(EDGE * ratio), gap = px(GAP * ratio);
  const fit = Math.max(1, room - 2 * edge);
  const wide = zoom === null ? fit : Math.max(fit, ...sizes.map(([w]) => px(w * POINT * zoom * ratio)));
  let y = edge;
  const pages = sizes.map(([pw, ph]): Placed => {
    const w = zoom === null ? fit : px(pw * POINT * zoom * ratio), h = px(w * ph / (pw || 1)), page = { x: edge + Math.round((wide - w) / 2), y, w, h };
    y += h + gap;
    return page;
  });
  return { pages, wide: wide + 2 * edge, high: pages.length ? y - gap + edge : 0, gap };
}

/** y 这一条线上是第几页（从 0 数）；落在缝里算上面那页。 */
export function pageOn(pages: Placed[], y: number): number {
  let low = 0, high = pages.length - 1;
  while (low < high) {
    const mid = (low + high + 1) >> 1;
    if (pages[mid]!.y <= y) low = mid; else high = mid - 1;
  }
  return low;
}

/** 正看着第几页（从 1 数）：看从上往下四成处那条线，和 Qt 版一样；滚到头就是第一页 / 最后一页——几页一起露着时光看那条线，
    头尾两页永远轮不到。 */
export function current(pages: Placed[], top: number, height: number, high: number): number {
  if (top <= 1) return 1;
  if (top + height >= high - 1) return pages.length;
  return pageOn(pages, top + height * 0.4) + 1;
}

/** 看得见的几块在前，上下各多半屏的在后。 */
export function wanted(pages: Placed[], left: number, top: number, width: number, height: number): DocTile[] {
  const near: DocTile[] = [], spare: DocTile[] = [];
  const last = pages.length ? pageOn(pages, top + height * 1.5) : -1;
  for (let i = last < 0 ? 0 : pageOn(pages, top - height / 2); i <= last; i++) {
    const { x, y, w, h } = pages[i]!;
    for (let row = Math.max(0, Math.floor((top - height / 2 - y) / TILE)); row * TILE < h && y + row * TILE < top + height * 1.5; row++) {
      for (let col = Math.max(0, Math.floor((left - x) / TILE)); col * TILE < w && x + col * TILE < left + width; col++) {
        const seen = y + (row + 1) * TILE > top && y + row * TILE < top + height && y < top + height && y + h > top;
        (seen ? near : spare).push({ page: i + 1, wide: w, high: h, col, row });
      }
    }
  }
  return [...near, ...spare];
}

const same = (a: DocTile, b: DocTile) => a.page === b.page && a.wide === b.wide && a.high === b.high && a.col === b.col && a.row === b.row;
interface Drawn { tile: DocTile; n: number; img: HTMLImageElement }
interface Hold { page: number; fx: number; fy: number; vx: number; vy: number }

export class Pages {
  private sizes: DocSheets['sizes'] = [];
  private n = 0;
  private zoom: number | null = null;
  private laid = lay([], null, 1, 1);
  private ratio = 1;
  private at = 1;                       // 正看着第几页
  private put = 0;                      // 上次是我们自己滚到这儿的：滚动事件来了位置没变，不算用户在滚
  private asked = '';
  private shown = false;
  private sheets = new Map<number, { el: HTMLElement; tiles: Drawn[] }>();
  private paper = document.createElement('div');
  private hold: Hold | null = null;     // 换大小时哪一点不动；没说就是顶上
  private timer: ReturnType<typeof setTimeout> | undefined;
  private frame = 0;

  constructor(private box: HTMLElement, private key: string, private send: (e: PanelEvent) => void) {
    this.paper.className = 'dpaper';
    box.append(this.paper);
    box.addEventListener('scroll', this.scrolled);
    addEventListener('resize', this.sized);                // 换到缩放不一样的屏幕：盒子没变大，像素变了
    this.seen = new ResizeObserver(this.sized);
    this.seen.observe(box);
  }
  private seen: ResizeObserver;

  close() {
    this.seen.disconnect();
    removeEventListener('resize', this.sized);
    this.box.removeEventListener('scroll', this.scrolled);
    clearTimeout(this.timer);
    cancelAnimationFrame(this.frame);
    this.sheets.clear();
    this.paper.remove();
  }

  /** 换了一份（重新转过）。页数没变就停在原处。 */
  use(sheets: DocSheets | null) {
    this.sizes = sheets?.sizes ?? [];
    this.n = sheets?.n ?? 0;
    this.at = Math.min(this.at, Math.max(1, this.sizes.length));
    this.asked = '';
    this.layout();
  }

  scale(zoom: number | null) {
    this.zoom = zoom;
    this.hold ??= this.point(this.box.clientWidth / 2 * this.ratio, 0);       // 顶上那一行、左右的正中间不动
    this.layout();
  }

  show(on: boolean) {
    this.shown = on;
    this.put = this.box.scrollTop;                         // 藏着的时候浏览器会把它归零：不是用户滚的，照 place 滚回去
    if (on) this.layout();
  }

  /** 实际放大了多少（适合宽度时按正看着的那页算）。 */
  scaleNow(): number {
    const page = this.laid.pages[this.at - 1], size = this.sizes[this.at - 1];
    return page && size ? page.w / this.ratio / (size[0] * POINT) : 1;
  }

  go(page: number, place: number) {
    this.at = Math.max(1, Math.min(page, this.sizes.length));
    this.place = place;                 // 还没露出来、没排过版也先记着，露出来照它滚
    this.hold = null;
    this.settle();
    this.look();
  }

  /** 下一次换大小时，鼠标底下的那一点不动（clientX / clientY）。 */
  holdAt(x: number, y: number) {
    const r = this.box.getBoundingClientRect();
    this.hold = this.point((x - r.left) * this.ratio, (y - r.top) * this.ratio);
  }

  tile(n: number, tile: DocTile, src: string) {
    const sheet = this.sheets.get(tile.page), page = this.laid.pages[tile.page - 1];
    if (n !== this.n || !sheet || !page || sheet.tiles.some(t => t.n === n && same(t.tile, tile))) return;
    const img = new Image(), drawn = { tile, n, img };
    img.className = 'dtile';
    img.alt = '';
    img.draggable = false;
    img.src = src;
    sheet.tiles.push(drawn);
    this.arrange(drawn, page);
    const ready = () => { if (sheet.tiles.includes(drawn)) { sheet.el.append(img); this.tidy(tile.page); } };
    if (img.decode) img.decode().then(ready, ready); else ready();        // 解好了再放上去，不然闪一下
  }

  // ── 摆 ──

  private place = 0;                    // 顶上露着的是哪儿（2.25 是第三页的四分之一处）；换大小、重新转过以后照它滚回去
  private sized = () => { if (this.shown) this.layout(); };

  private layout() {
    if (!this.shown || !this.box.clientWidth) return;
    if (Math.abs(this.box.scrollTop - this.put) > 0.5) this.note();           // 刚滚过、还没来得及记：别滚回去
    this.box.style.overflowX = this.zoom === null ? 'hidden' : 'auto';         // 宽度取整差半个像素，别为它冒出一条滚动条
    this.ratio = devicePixelRatio || 1;
    this.laid = lay(this.sizes, this.zoom, Math.floor(this.box.clientWidth * this.ratio), this.ratio);
    this.paper.style.width = `${this.laid.wide / this.ratio}px`;
    this.paper.style.height = `${this.laid.high / this.ratio}px`;
    for (const [n, sheet] of this.sheets) {
      const page = this.laid.pages[n - 1];
      if (!page) { sheet.el.remove(); this.sheets.delete(n); continue; }
      this.set(sheet.el, page);
      for (const t of sheet.tiles) this.arrange(t, page);
    }
    this.settle();
    this.look();
  }

  /** 滚到该在的地方。 */
  private settle() {
    const held = this.hold, { pages, gap } = this.laid;
    this.hold = null;
    if (!pages.length) return;
    if (held) {
      const p = pages[Math.min(held.page, pages.length - 1)]!;
      this.box.scrollLeft = (p.x + held.fx * p.w - held.vx) / this.ratio;
      this.box.scrollTop = (p.y + held.fy * p.h - held.vy) / this.ratio;
      this.note();
      this.tellSoon();
    } else {
      const i = Math.min(Math.floor(this.place), pages.length - 1), p = pages[i]!;
      this.box.scrollTop = this.place <= 0 ? 0 : (p.y - gap + Math.min(1, this.place - i) * p.h) / this.ratio;
    }
    this.put = this.box.scrollTop;
  }

  private point(vx: number, vy: number): Hold | null {
    const { pages } = this.laid;
    if (!pages.length) return null;
    const x = this.box.scrollLeft * this.ratio + vx, y = this.box.scrollTop * this.ratio + vy, page = pageOn(pages, y), p = pages[page]!;
    return { page, fx: (x - p.x) / p.w, fy: (y - p.y) / p.h, vx, vy };
  }

  /** 记下顶上露着的是哪儿。 */
  private note() {
    const { pages, gap } = this.laid, top = this.box.scrollTop * this.ratio + gap, i = pageOn(pages, top), p = pages[i];
    this.place = !p || this.box.scrollTop <= 0 ? 0 : i + Math.max(0, Math.min(0.9999, (top - p.y) / p.h));
  }

  private set(el: HTMLElement, p: Placed) {
    const [x, y, w, h] = [p.x, p.y, p.w, p.h].map(n => `${n / this.ratio}px`);
    Object.assign(el.style, { left: x, top: y, width: w, height: h });
  }

  /** 旧图按现在的大小拉伸着摆；大小没变时正好一比一。 */
  private arrange({ tile: t, img }: Drawn, page: Placed) {
    const sx = page.w / t.wide, sy = page.h / t.high, x = t.col * TILE, y = t.row * TILE;
    this.set(img, { x: x * sx, y: y * sy, w: Math.min(TILE, t.wide - x) * sx, h: Math.min(TILE, t.high - y) * sy });
  }

  // ── 看见了什么 ──

  private scrolled = () => {
    if (this.shown && !this.frame) this.frame = requestAnimationFrame(() => { this.frame = 0; if (this.shown) this.moved(); });
  };

  private moved() {
    if (Math.abs(this.box.scrollTop - this.put) > 0.5) {
      this.put = this.box.scrollTop;
      this.hold = null;
      this.note();
      const r = this.ratio, at = current(this.laid.pages, this.box.scrollTop * r, this.box.clientHeight * r, this.laid.high);
      if (at !== this.at) { this.at = at; clearTimeout(this.timer); this.tell(); } else this.tellSoon();
    }
    this.look();
  }
  private tellSoon() {
    clearTimeout(this.timer);
    this.timer = setTimeout(this.tell, SETTLED_MS);
  }
  private tell = () => { if (this.sizes.length) this.send({ t: 'docAt', key: this.key, n: this.n, page: this.at, place: this.place }); };

  /** 看得见的页放上来，走远的拿掉；还缺的图去要。 */
  private look() {
    if (!this.shown) return;
    const r = this.ratio, { box } = this;
    const want = wanted(this.laid.pages, box.scrollLeft * r, box.scrollTop * r, box.clientWidth * r, box.clientHeight * r), near = new Set(want.map(t => t.page));
    for (const [n, sheet] of this.sheets) if (!near.has(n)) { sheet.el.remove(); this.sheets.delete(n); }
    for (const n of near) {
      if (this.sheets.has(n)) continue;
      const el = document.createElement('div');
      el.className = 'dpage';
      this.set(el, this.laid.pages[n - 1]!);
      this.paper.append(el);
      this.sheets.set(n, { el, tiles: [] });
    }
    for (const n of near) this.tidy(n, want);
    const lack = want.filter(t => !this.sheets.get(t.page)!.tiles.some(d => d.n === this.n && same(d.tile, t))), say = JSON.stringify(lack);
    if (say === this.asked) return;
    this.asked = say;
    if (lack.length) this.send({ t: 'docWant', key: this.key, n: this.n, tiles: lack });
  }

  /** 这一页现在要的都来了，才扔掉旧大小、旧版本的图；走远了的那几块也扔掉。 */
  private tidy(page: number, want?: DocTile[]) {
    const sheet = this.sheets.get(page), p = this.laid.pages[page - 1];
    if (!sheet || !p) return;
    const r = this.ratio, { box } = this;
    const need = (want ?? wanted(this.laid.pages, box.scrollLeft * r, box.scrollTop * r, box.clientWidth * r, box.clientHeight * r)).filter(t => t.page === page);
    const here = need.map(t => sheet.tiles.find(d => d.n === this.n && d.img.isConnected && same(d.tile, t)));
    if (here.some(d => !d)) return;
    const coming = (d: Drawn) => !d.img.isConnected && d.n === this.n && d.tile.wide === p.w;         // 还在解
    sheet.tiles = sheet.tiles.filter(d => here.includes(d) || coming(d) || d.img.remove());
  }
}
