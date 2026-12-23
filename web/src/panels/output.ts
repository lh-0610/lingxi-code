/** 后台命令的输出：可能有二十万字，每半秒添一点。这块 DOM 不归 React 管，添多少改多少，选中的字才留得住、也不卡。

    正文按行切成一段段的 <div>，每段一个文字节点：添字只动最后一段，去掉开头只动最前面几段，浏览器不用整块重排。
    原样纯文本，只经文字节点写进去。 */
export const BLOCK = 8000;              // 一段写到这么长，下一行就另起一段

class Output {
  private box: HTMLElement | null = null;
  private text = '';                    // 还没挂上时先记着
  follow = true;                        // 跟着新输出滚到底。用户往上翻就停，翻回底部接着跟
  private top = 0;
  onFollow: (on: boolean) => void = () => {};

  mount(box: HTMLElement) {
    this.box = box;
    this.replace(this.text);
    const sized = new ResizeObserver(() => { if (this.follow) this.toEnd(); });       // 变矮、重新露出来：还贴着底
    sized.observe(box);
    const scrolled = () => {
      const atEnd = box.scrollHeight - box.clientHeight - box.scrollTop <= 4;
      // 只有往上走了才算用户在翻：框变矮、添了字时位置没动，离开底部不是他的意思
      const follow = atEnd || (this.follow && box.scrollTop >= this.top - 1);
      this.top = box.scrollTop;
      if (follow !== this.follow) this.onFollow(this.follow = follow);
    };
    const copied = (e: ClipboardEvent) => {            // 段和段之间没有多余的换行
      const range = getSelection()?.rangeCount ? getSelection()!.getRangeAt(0) : null;
      if (!range || range.collapsed || !box.contains(range.commonAncestorContainer)) return;
      e.clipboardData?.setData('text/plain', range.cloneContents().textContent ?? '');
      e.preventDefault();
    };
    box.addEventListener('scroll', scrolled);
    box.addEventListener('copy', copied);
    return () => { sized.disconnect(); box.removeEventListener('scroll', scrolled); box.removeEventListener('copy', copied); this.text = box.textContent ?? ''; this.box = null; };
  }

  /** 开头去掉 cut 个字，后面接上 text；cut 是 -1 就整个换掉。 */
  patch(cut: number, text: string) {
    if (!this.box) { this.text = cut < 0 ? text : this.text.slice(cut) + text; return; }
    if (cut < 0) { this.replace(text); return; }
    if (cut) {
      const was = this.box.scrollHeight;
      this.trim(cut);
      if (!this.follow) this.box.scrollTop -= was - this.box.scrollHeight;       // 上面少了几行：正看着的那几行不动
    }
    this.append(text);
    if (this.follow) this.toEnd();
    this.top = this.box.scrollTop;
  }

  setFollow(on: boolean) {
    this.follow = on;
    if (on) this.toEnd();
  }

  private replace(text: string) {
    this.box!.replaceChildren();
    this.append(text);
    if (this.follow) this.toEnd(); else this.box!.scrollTop = 0;                 // 换了一条：从头看
    this.top = this.box!.scrollTop;
  }

  private toEnd() {
    if (this.box) this.top = this.box.scrollTop = this.box.scrollHeight;
  }

  private append(text: string) {
    let last = this.box!.lastChild?.firstChild as Text | null | undefined;
    while (text) {
      if (!last || (last.length >= BLOCK && last.data.endsWith('\n'))) {
        last = document.createTextNode('');
        this.box!.appendChild(document.createElement('div')).appendChild(last);
      }
      const line = last.length + text.length > BLOCK ? text.indexOf('\n', Math.max(0, BLOCK - last.length)) + 1 : 0;
      last.appendData(line ? text.slice(0, line) : text);
      text = line ? text.slice(line) : '';
    }
  }

  private trim(cut: number) {
    for (let first = this.box!.firstChild; first && cut > 0; first = this.box!.firstChild) {
      const text = first.firstChild as Text;
      if (text.length > cut) { text.deleteData(0, cut); return; }
      cut -= text.length;
      first.remove();
    }
  }
}

export const output = new Output();
