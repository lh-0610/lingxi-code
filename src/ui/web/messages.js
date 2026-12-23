/* 网页版消息区（原型）的网页端。Python（web_message_view.py）发来一批批操作 [名字, 参数…]，
   这里只管搭 DOM、展开收起、走秒、贴底跟随、搜索；成败判断、Markdown 渲染都在 Python 那边。

   来自模型 / 工具的内容只有两条路进页面：textContent，或者 clean()（白名单重建）。
   别处不许用 innerHTML（icon() 除外：那是程序自带的 SVG 常量）。 */
(() => {
  'use strict';
  const root = document.documentElement, col = document.getElementById('col');
  let post = () => {}, cfg = {}, icons = {};
  let round, turn, latest, wait, think, find;          // 当前的轮次 / 回复 / 常显的按钮 / 等待 / 思考 / 搜索
  let follow = true, lastTop = 0;
  const bodies = new Map(), tools = new Map(), cards = new Map(), clocks = new Set(), dirty = new Set();

  // ── 小工具 ──
  const el = (tag, cls, ...kids) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    n.append(...kids.filter(k => k != null && k !== false && k !== ''));
    return n;
  };
  const icon = (name, cls = '') => {
    const s = el('span', 'ic ' + cls);
    s.innerHTML = icons[name] || '';
    return s;
  };
  const button = (cls, label, onclick, tip) => {
    const b = el('button', cls, label);
    b.type = 'button';
    if (tip) { b.title = tip; b.setAttribute('aria-label', tip); }
    b.addEventListener('click', e => { e.stopPropagation(); onclick(b); });
    return b;
  };
  const secs = s => {
    s = Math.max(0, Math.floor(s));
    if (s < 60) return `${s} 秒`;
    const m = Math.floor(s / 60), two = n => String(n).padStart(2, '0');
    return m < 60 ? `${m} 分 ${two(s % 60)} 秒` : `${Math.floor(m / 60)} 小时 ${two(m % 60)} 分`;
  };
  const since = t => (performance.now() - t) / 1000;
  const send = (t, data) => post(JSON.stringify({ t, ...data }));

  // ── 不可信 HTML：解析成惰性文档，再按白名单一个个重建 ──
  const TAGS = new Set(('P BR STRONG B EM I DEL S U CODE PRE SPAN DIV A UL OL LI TABLE THEAD TBODY TR TH TD ' +
    'BLOCKQUOTE H1 H2 H3 H4 H5 H6 HR SUP SUB KBD SMALL').split(' '));
  const DROP = new Set(['SCRIPT', 'STYLE', 'TEMPLATE', 'IFRAME', 'OBJECT', 'SVG', 'MATH', 'TITLE']);
  const CLASS = /^(tok-[a-z]+|web|local|file)$/, HREF = /^(https?:|mailto:|lingxi-file:)/i;
  function clean(from, to) {
    for (const n of from.childNodes) {
      if (n.nodeType === 3) to.append(n.data);
      else if (n.nodeType === 1 && !DROP.has(n.tagName.toUpperCase())) {
        if (!TAGS.has(n.tagName)) { clean(n, to); continue; }
        const e = document.createElement(n.tagName);
        const cls = [...n.classList].filter(c => CLASS.test(c)).join(' ');
        if (cls) e.className = cls;
        if (n.tagName === 'A') {
          const href = n.getAttribute('href') || '';
          if (HREF.test(href)) e.setAttribute('href', href);
          if (n.title) e.title = n.title;
        } else if (n.tagName === 'OL' && /^\d+$/.test(n.getAttribute('start') || '')) e.start = +n.getAttribute('start');
        else if (n.tagName === 'PRE') e.dataset.lang = n.dataset.lang || '';
        else if (/^T[HD]$/.test(n.tagName) && /^(left|right|center)$/.test(n.style.textAlign)) e.style.textAlign = n.style.textAlign;
        clean(n, e);
        to.append(e);
      }
    }
  }
  function render(html) {
    const f = document.createDocumentFragment();
    clean(new DOMParser().parseFromString(html, 'text/html').body, f);
    for (const pre of f.querySelectorAll('pre')) {
      const box = el('div', 'code'), head = el('div', 'code-head', el('span', '', pre.dataset.lang || ''));
      head.append(button('ib', icon('copy'), () => send('copy', { text: pre.textContent.replace(/\n$/, ''), what: '代码' }), '复制代码'));
      pre.replaceWith(box);
      box.append(head, pre);
    }
    for (const t of f.querySelectorAll('table')) { const w = el('div', 'tw'); t.replaceWith(w); w.append(t); }
    return f;
  }
  function json(text) {                               // 工具参数着色：键 / 字符串 / 数字
    const f = document.createDocumentFragment();
    for (const m of text.matchAll(/"(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?|[^"\d-]+|./gs)) {
      const t = m[0];
      const cls = t[0] === '"' && t.length > 1 ? (/^\s*:/.test(text.slice(m.index + t.length, m.index + t.length + 8)) ? 'j-key' : 'j-str')
        : /^-?\d/.test(t) ? 'j-num' : '';
      f.append(cls ? el('span', cls, t) : t);
    }
    return f;
  }

  // ── 贴底跟随：停在底部就跟着内容往下，往上翻了就不动 ──
  const maxTop = () => Math.max(0, root.scrollHeight - innerHeight);
  const toEnd = () => { follow = true; scrollTo({ top: maxTop(), behavior: 'instant' }); };
  let told = '';
  const report = () => {
    const now = `${Math.round(scrollY)}/${maxTop()}`;
    if (now !== told) { told = now; send('scroll', { v: Math.round(scrollY), max: maxTop() }); }
  };
  addEventListener('scroll', () => {
    if (scrollY >= maxTop() - 40) follow = true;
    else if (scrollY < lastTop - 1) follow = false;
    lastTop = scrollY;
    hideBar();
    report();
  }, { passive: true });
  new ResizeObserver(() => { if (follow) toEnd(); report(); }).observe(col);
  addEventListener('resize', () => { if (follow) toEnd(); report(); });
  const hold = () => { follow = false; };

  // ── 轮次 / 回复 / 块 ──
  const isKind = (b, ...kinds) => b && kinds.includes(b._kind);
  const blocks = t => [...t.el.children].filter(c => c._kind);
  function newRound() {
    if (round) { collapse(round, false); dirty.add(round); }
    if (col.childElementCount) col.append(el('div', 'sep'));
    round = el('section', 'round');
    round._turns = [];
    turn = null;
    col.append(round);
  }
  function needTurn() {
    if (turn) return turn;
    if (!round) newRound();
    turn = { el: el('div', 'turn'), live: false, steps: {}, group: null };
    round._turns.push(turn);
    round.append(turn.el);
    return turn;
  }
  const node = (cls, dy, text) => { const n = el('i', 'node n-' + cls, text); n.style.setProperty('--dy', dy + 'px'); return n; };
  function add(kind, inner, gap, mark, proc) {
    const t = needTurn();
    if (kind !== 'group') closeGroup(t);
    if (kind !== 'actions') {                         // 后面又来了别的块：上一段只是过渡回复，按钮拿掉
      const last = blocks(t).at(-1);
      if (isKind(last, 'actions')) { if (latest === last) latest = null; last.remove(); }
    }
    inner.classList.add('blk');
    inner._kind = kind;
    inner._proc = !!proc;
    inner.style.setProperty('--gap', gap + 'px');
    if (mark) inner.prepend(mark);
    t.el.append(inner);
    return inner;
  }

  // 收起过程：思考、工具、步骤和中间的过渡回复收成一行，只露最后一段回答
  function collapse(r, needAnswer) {
    for (const t of r._turns) {
      if (t.sum) continue;
      const all = blocks(t), at = all.findLastIndex(b => isKind(b, 'body'));
      const answer = at < 0 ? [] : all.slice(at, isKind(all[at + 1], 'actions') ? at + 2 : at + 1);
      if (needAnswer && !answer.includes(all.at(-1))) continue;
      const proc = all.filter(b => b._proc);
      const nTools = proc.reduce((n, b) => n + (b._kind === 'group' ? b._g.rows.length : b._kind === 'tool' ? 1 : 0), 0);
      const nThinks = proc.filter(b => b._kind === 'think').length;
      if (!nTools && !nThinks) continue;
      const hide = all.filter(b => b._proc || (!answer.includes(b) && isKind(b, 'body', 'actions')));
      const text = [nTools && `调用了 ${nTools} 次工具`, nThinks && `思考 ${nThinks} 次`].filter(Boolean).join('，');
      const row = el('div', 'blk');
      const btn = button('sum', text, () => { hold(); unfold(t, !t.el.classList.contains('unfolded')); }, '展开过程');
      btn.append(icon('right', 'chev'));
      row.append(node('dot', 12), btn);
      row._kind = 'sum';
      row.style.setProperty('--gap', '10px');
      hide[0].before(row);
      hide.forEach(b => b.classList.add('folded'));
      t.sum = btn;
    }
  }
  function unfold(t, open) {
    t.el.classList.toggle('unfolded', open);
    t.sum.classList.toggle('open', open);
    t.sum.title = open ? '收起过程' : '展开过程';
    for (const r of col.children) if (r._turns?.includes(t)) paintLine([r]);
  }

  // 竖线从第一个节点画到这一轮内容的底；最终回答补一个实心圆点。先全量再写，免得来回排版
  function paintLine(rounds) {
    const jobs = [];
    for (const r of rounds) {
      r.querySelectorAll('.node.n-answer').forEach(n => n.remove());
      const t = r._turns.at(-1);
      const last = t && blocks(t).filter(b => b.offsetParent && !isKind(b, 'actions')).at(-1);
      if (isKind(last, 'body')) last.prepend(node('answer', 12));
    }
    for (const r of rounds) {
      const marks = [...r.querySelectorAll('.node')].filter(n => n.offsetParent);
      const box = r.getBoundingClientRect(), t = r._turns.at(-1);
      let end = r.lastElementChild;
      if (t && end === t.el) end = blocks(t).filter(b => b.offsetParent && !isKind(b, 'actions')).at(-1) || end;
      const mid = n => { const b = n.getBoundingClientRect(); return b.top + b.height / 2; };
      const only = !end || end.classList.contains('user') || !marks.length;
      const bottom = only ? 0 : end.getBoundingClientRect().bottom - 4;
      jobs.push([r, only, only ? 0 : mid(marks[0]) - box.top, box.bottom - bottom, only ? 0 : bottom - mid(marks.at(-1))]);
    }
    for (const [r, only, top, bottom, rest] of jobs) {
      r.classList.toggle('line', !only);
      r.classList.toggle('cap', !only && rest >= 24);
      r.style.setProperty('--top', top + 'px');
      r.style.setProperty('--bottom', bottom + 'px');
    }
  }

  // ── 工具行与分组 ──
  const PHRASES = { list: n => `列了 ${n} 个目录`, read: n => `读取了 ${n} 个文件`, search: n => `搜索了 ${n} 次`,
    cmd: n => `运行了 ${n} 条命令`, web: n => `查了 ${n} 次网页`, browser: n => `在浏览器里操作了 ${n} 次` };
  function closeGroup(t) {
    const g = t.group;
    t.group = null;
    if (g && !g.closed) { g.closed = true; g.t1 = performance.now(); drawGroup(g); }
  }
  function drawGroup(g) {
    const framed = g.rows.length > 2, fails = g.rows.filter(r => r.tone === 'bad').length;
    g.el.classList.toggle('framed', framed);
    g.el.classList.toggle('open', g.user ?? (!g.closed || fails > 0));
    g.mark.classList.toggle('t-bad', fails > 0);      // 只染节点：挂在组上会连没失败的行一起变红
    g.head.hidden = !framed;
    g.mark.style.setProperty('--dy', '14px');
    if (!framed) return;
    const counts = {};
    for (const r of g.rows) counts[r.kind] = (counts[r.kind] || 0) + (r.multi ? Math.max(1, (r.detail || '').split('、').filter(Boolean).length) : 1);
    const parts = Object.keys(PHRASES).filter(k => counts[k]).map(k => PHRASES[k](counts[k]));
    const other = Object.keys(counts).filter(k => !PHRASES[k]).reduce((n, k) => n + counts[k], 0);
    if (other) parts.push(`调用了 ${other} 次${parts.length ? '其他' : ''}工具`);
    const took = g.closed && g.t0 ? (g.t1 - g.t0) / 1000 : 0;
    g.head.replaceChildren(icon('right', 'chev'), parts.join('，'));
    if (fails) g.head.append(el('span', 'bad', `· ${fails} 条失败`));
    if (took >= 1) g.head.append(el('span', 'dur', `· ${secs(took)}`));
  }
  function newTool(id, info) {
    const t = needTurn();
    const r = { id, ...info, detail: '', line: '', out: [], tone: '', status: '', t0: performance.now() };
    r.el = el('div', 'tool' + (r.kind === 'edit' ? ' edit' : ''));
    r.head = el('div', 'th');
    r.head.addEventListener('click', e => {
      if (r.kind === 'edit' && r.line && !r.line.includes('→') && e.target.classList.contains('target')) send('file', { path: r.line });
      else toggleTool(r);
    });
    r.el.append(r.head);
    tools.set(id, r);
    if (r.live) clocks.add(r);
    if (r.alone) {
      closeGroup(t);
      add('tool', r.el, 6, node('tool', 14), true);
    } else {
      if (!t.group) {
        const g = t.group = { rows: [], closed: !t.live, t0: t.live ? performance.now() : 0, el: el('div', 'group'), mark: node('tool', 14) };
        g.head = button('gh', '', () => { hold(); g.user = !g.el.classList.contains('open'); drawGroup(g); dirty.add(round); flushLines(); });
        g.box = el('div', 'rows');
        g.el.append(g.head, g.box);
        g.el._g = g;
        add('group', g.el, 6, g.mark, true);
      }
      r.group = t.group;
      r.group.rows.push(r);
      r.group.box.append(r.el);
    }
    drawTool(r);
  }
  const canOpen = r => r.out.length > 0 || r.args || !!r.script;
  function toggleTool(r, open = !r.el.classList.contains('open')) {
    if (!canOpen(r)) return;
    hold();
    if (open) buildBody(r);
    r.el.classList.toggle('open', open);
    drawTool(r);
    flushLines(r.el.closest('.round'));
  }
  function buildBody(r) {
    if (r.body) return;
    r.body = el('div', 'tbody ui-text');
    if (r.args) { const a = el('pre', 'args f'); a.append(json(r.detail)); r.body.append(a); }
    if (r.script) {
      const s = el('pre', 'box f');
      clean(new DOMParser().parseFromString(r.scriptHtml, 'text/html').body, s);
      r.body.append(el('div', 'lab', r.scriptLang ? `脚本 · ${r.scriptLang}` : '脚本'), s);
    }
    if (r.out.length) {
      if (r.script) r.body.append(el('div', 'lab', '输出'));
      r.box = el('pre', 'box', r.out.join('\n'));
      r.body.append(r.box);
    }
    r.head.after(r.body);
  }
  function drawTool(r) {
    const running = r.live && since(r.t0) >= cfg.clockAfter, open = r.el.classList.contains('open');
    r.el.classList.remove('t-bad', 't-warn');
    if (r.tone) r.el.classList.add('t-' + r.tone);
    r.head.classList.toggle('can', canOpen(r));
    const kids = [running ? el('span', 'spin') : icon(r.icon), el('span', '', r.verb)];
    const target = el('span', 'target', r.line);
    target.title = r.line;
    kids.push(target);
    if (r.script) kids.push(el('span', 'sinfo', `脚本 ${r.script.split('\n').length} 行`));
    kids.push(el('span', 'fill'));
    if (r.stats) kids.push(el('span', 'stats', ...r.stats.map(s => el('span', s[0] === '+' ? 'add' : s[0] === '−' ? 'del' : '', s))));
    if (r.doc) for (const [text, action] of [['在右侧查看', 'view'], ['打开', 'open'], ['在文件夹中显示', 'reveal']])
      kids.push(button('link', text, () => send('doc', { key: r.id, action }), r.doc));
    if (r.tone && r.status && !running) kids.push(el('span', 'status', r.status));
    if (running) kids.push(el('span', 'clock', `运行中 ${secs(since(r.t0))}`));
    if (canOpen(r)) kids.push(icon('right', 'chev'));
    r.head.replaceChildren(...kids, ...(r.thumbs || []));
    if (running && !open && r.out.length) {
      r.tail ??= el('div', 'tail');
      r.tail.textContent = r.out.at(-1).trim();
      r.head.after(r.tail);
    } else r.tail?.remove();
    if (r.body) r.body.hidden = !open;
    if (r.files && !r.fbox) {
      const shown = r.files.slice(0, 6);
      r.fbox = el('div', 'files', `改动了 ${r.files.length} 个文件：`);
      shown.forEach((p, i) => r.fbox.append(i ? '、' : '', button('', p.split('/').at(-1), () => send('file', { path: p }), p)));
      if (r.files.length > 6) r.fbox.append(` 等 ${r.files.length} 个`);
      r.el.append(r.fbox);
    }
    if (r.group) drawGroup(r.group);
  }

  // ── 结果卡 ──
  const STATUS = { passed: 'ok', failed: 'bad', error: 'bad', timeout: 'orange' };
  function newCard(id, v) {
    if (!round) newRound();
    const c = el('div', `card blk ${v.tone || 'muted'}`), act = (action, path) => send('card', { key: id, action, ...(path ? { path } : {}) });
    c.style.setProperty('--gap', '14px');
    const tone = { ok: 'indigo', running: 'indigo', bad: 'bad', warn: 'orange', interrupted: 'orange' }[v.tone] || 'muted';
    const mark = node('result t-' + tone, 20, { ok: '✓', running: '✓', bad: '✕' }[v.tone] || '!');
    const title = el('b', '', v.short_title || v.title || '');
    title.title = v.title || '';
    const h = el('div', 'card-h ui', el('i', 'mark', { ok: '✓', running: '✓', bad: '✕' }[v.tone] || '!'), title, el('span', 'm', (v.meta || []).length ? '· ' + v.meta.join(' · ') : ''));
    if (v.display_source === 'restored') h.append(el('span', 'tag', '上次'));
    if (v.can_view_diff) h.append(button('link', '查看改动', () => act('diff')));
    h.append(icon('right', 'chev'));
    h.addEventListener('click', () => { hold(); c.classList.toggle('open'); flushLines(c.closest('.round')); });
    const b = el('div', 'card-b'), line = (text, cls) => { if (text) b.append(el('div', cls || '', text)); };
    const files = () => {
      if (!v.files?.length) return;
      line(v.files_caption, 'cap');
      const list = el('div', 'flist'), row = p => button('', p, () => act('file', p), '在右侧看这个文件的改动');
      const cut = v.files_folded ? 6 : v.files.length;
      list.append(...v.files.slice(0, cut).map(row));
      if (v.files.length > cut) list.append(button('soft', `展开全部（另有 ${v.files.length - cut} 个）`, x => x.replaceWith(...v.files.slice(cut).map(row))));
      b.append(list);
    };
    const check = r => {
      const faded = r.stale || r.superseded;
      const e = el('div', `chk t-${faded ? 'muted' : STATUS[r.status] || 'muted'}`, el('i'), el('span', '', r.checker + (r.path ? ` · ${r.path}` : '')),
        el('em', '', r.label + (r.stale ? '（已过期）' : r.superseded ? '（已被复查取代）' : '')));
      const note = [r.detail, (r.summary || '').split('\n')[0]].filter(Boolean).join(' · ');
      if (note) e.append(el('small', '', note));
      return e;
    };
    const checks = () => {
      if (!v.validations?.length) return;
      const main = v.primary_rows || v.validations, old = v.primary_rows ? v.folded_rows || [] : [];
      line('实际执行的检查', 'cap');
      b.append(...main.map(check));
      if (main.some(r => r.stale)) line('标为已过期的检查在其之后又有文件改动，结论不再代表当前代码。', 'orange');
      if (old.length) {
        const box = el('div', '', ...old.map(check));
        box.hidden = true;
        b.append(button('soft', '› ' + (v.folded_note || `还有 ${old.length} 条更早的检查记录`), () => { box.hidden = !box.hidden; }), box);
        b.lastElementChild.previousElementSibling.style.justifySelf = 'start';
      }
    };
    const pending = () => { if (v.has_pending) { line('待验证', 'orange'); line(v.pending_reason || '存在尚未验证的改动'); } };
    const buttons = () => {
      const row = el('div', 'btns');
      if (v.resumable) row.append(c._go = button('btn main', '继续任务', () => act('continue')));
      if (v.can_view_diff) row.append(button('btn', '查看改动', () => act('diff')));
      if (v.can_view_output) row.append(button('btn', '查看验证输出', () => act('output')));
      if (row.childElementCount) b.append(row);
    };
    line(v.reason);
    if (v.resumable) { v.resume_lines.forEach(t => line(t)); buttons(); }
    files(); checks(); pending();
    (v.usage_lines || []).forEach(t => line(t, 'soft'));
    line(v.save_note, 'red');
    if (!v.resumable) buttons();
    c.append(mark, h, b);
    c.classList.toggle('open', v.default_open !== false);
    if (turn) closeGroup(turn);
    round.append(c);
    turn = null;                                      // 卡后面的内容另起一段
    cards.set(id, c);
  }

  function newHook(toolId, v) {
    const e = el('div', 'hook' + (v.failed ? ' failed open' : '')), h = el('div', 'hook-h ui' + (v.out.trim() ? ' can' : ''),
      icon('anchor'), el('b', '', v.head), v.name && el('span', '', v.name), el('span', 'target fill', v.cmd), el('span', 'status t-' + v.tone, v.status));
    e.append(h);
    if (v.out.trim()) {
      e.append(el('pre', 'box', v.out));
      h.addEventListener('click', () => { hold(); e.classList.toggle('open'); });
    }
    const r = tools.get(toolId);
    if (r) r.el.append(e); else add('hook', e, 8, node('dot t-' + (v.failed ? 'bad' : 'muted2'), 13), true);
  }

  // ── 走秒：一个定时器管全部，时间按起点现算 ──
  setInterval(() => {
    for (const c of clocks) {
      if (c.meta) c.meta.textContent = `进行中 ${secs(since(c.t0))}`;
      else if (c.wait) drawWait(c);
      else drawTool(c);
    }
  }, 1000);
  function drawWait(w) {
    const s = Math.floor(since(w.t0));
    w.text.textContent = `${w.label} ${s} 秒`;
    w.hint.hidden = !(w.queue && s >= cfg.hintAfter);
  }

  // ── 操作 ──
  const ops = {
    setup(o) {
      cfg = o; icons = o.icons;
      for (const [k, v] of Object.entries(o.css)) root.style.setProperty('--' + k, v);
    },
    clear() {
      col.replaceChildren();
      round = turn = latest = wait = think = find = null;
      for (const m of [bodies, tools, cards, clocks, dirty]) m.clear();
      hideBar(); CSS.highlights.clear();
      follow = true;
    },
    toEnd,
    user() { newRound(); round._user = el('div', 'user blk', node('user', 19), el('div', 'bubble f')); round._user.style.setProperty('--gap', '0px'); round.append(round._user); },
    userText(quotes, parts) {
      const b = round._user.querySelector('.bubble');
      b.replaceChildren(...quotes.map(q => { const e = el('div', 'quote', q); e.addEventListener('click', () => { if (getSelection().isCollapsed) e.classList.toggle('open'); }); return e; }));
      if (parts.length || !quotes.length) b.append(el('div', 'utext', ...parts.map(([at, t]) => at ? el('b', '', t) : t)));
    },
    userCommand(name, args, full) {
      const box = el('div', 'cmd-full', full);
      box.hidden = true;
      const t = button('link', '▸ 展开看发出去的全文', b => { hold(); box.hidden = !box.hidden; b.textContent = box.hidden ? '▸ 展开看发出去的全文' : '▾ 收起发出去的全文'; });
      t.style.padding = '0';
      round._user.querySelector('.bubble').replaceChildren(el('div', 'cmd', el('b', '', name), args && ' ', args && el('span', '', args)), t, box);
    },
    userActions(index) {
      const b = (i, tip, action) => button('ib', icon(i), () => send('user', { action, index }), tip);
      round._user.append(el('div', 'uact', b('pen', '编辑并重发', 'edit'), b('undo', '回退到这里（丢弃这一轮及之后）', 'rewind'),
        b('fork', '从这里分叉新对话', 'fork'), b('bookmark', '存成命令（以后打 / 就能再发）', 'save')));
    },
    turn(model, mode, live) {
      if (turn) closeGroup(turn);
      turn = null;
      needTurn().live = live;
      if (!(model || mode || live)) return;
      const m = el('div', 'meta', model && el('span', '', model), mode && el('span', '', mode));
      if (live) { turn.clock = { meta: el('span', '', '进行中 0 秒'), t0: performance.now() }; clocks.add(turn.clock); m.append(turn.clock.meta); }
      turn.el.append(m);
    },
    endRun() {
      for (const t of round?._turns || []) {
        if (t.clock) { clocks.delete(t.clock); t.clock.meta.textContent = `用时 ${secs(since(t.clock.t0))}`; t.clock = null; }
        closeGroup(t);
      }
      ops.collapse();
    },
    collapse() { if (round) collapse(round, true); },

    // 正文：stream 里写定的部分只追加，没写定的尾巴整段换；final 整段重来
    stream(id, fixed, tail) {
      let b = bodies.get(id);
      if (!b) {
        b = add('body', el('div', 'md f', el('div'), el('div')), 12);
        b.dataset.id = id;
        bodies.set(id, b);
      }
      const [done, rest] = b.querySelectorAll(':scope > div');
      if (fixed) done.append(render(fixed));
      rest.replaceChildren(render(tail));
    },
    final(id, html) {
      let b = bodies.get(id);
      if (!b) { b = add('body', el('div', 'md f'), 12); b.dataset.id = id; bodies.set(id, b); }
      b.replaceChildren(render(html));
    },
    actions(id, regen) {
      const row = el('div', 'actions ui pinned', button('ib', icon('copy'), () => send('button', { key: id, action: 'copy' }), '复制'),
        regen && button('ib', icon('refresh'), () => send('button', { key: id, action: 'regen' }), '重新生成'));
      latest?.classList.remove('pinned');
      latest = add('actions', row, 6);
    },
    retireActions() { latest?.classList.remove('pinned'); latest = null; },

    think() {
      const e = el('div', 'think');
      think = { el: e, t0: performance.now(), n: 0, label: el('span', '', '思考中…'), text: el('div', 'think-text f') };
      const btn = button('think-btn', think.label, () => { hold(); e.classList.toggle('open'); flushLines(e.closest('.round')); });
      btn.append(icon('right', 'chev'));
      e.append(btn, think.text);
      think.live = needTurn().live;
      add('think', e, 12, node('dot', 13), true);
    },
    thinkText(t) { think.text.append(t); think.n += t.length; },
    thinkEnd() {
      think.text.normalize();
      think.label.textContent = think.live ? `思考了 ${secs(Math.max(1, Math.round(since(think.t0))))}` : `思考过程 ${think.n} 字`;
      think = null;
    },

    tool: newTool,
    toolSet(id, patch) {
      const r = tools.get(id);
      if (!r) return;
      Object.assign(r, patch);
      if (patch.live === false) clocks.delete(r);
      if (('detail' in patch) && r.body) { r.body.remove(); r.body = r.box = null; if (r.el.classList.contains('open')) buildBody(r); }
      drawTool(r);
    },
    toolOut(id, text) {
      const r = tools.get(id);
      if (!r) return;
      r.out.push(...text.split('\n'));
      if (r.out.length > 4000) { r.out.splice(0, r.out.length - 4000); if (r.box) r.box.textContent = r.out.join('\n'); }
      else if (r.box) {
        const end = r.box.scrollTop >= r.box.scrollHeight - r.box.clientHeight - 20;
        r.box.append('\n' + text);
        if (end) r.box.scrollTop = r.box.scrollHeight;
      } else if (r.body) { r.body.remove(); r.body = null; if (r.el.classList.contains('open')) buildBody(r); }
      drawTool(r);
    },
    toolImage(id, key, src, tip) {
      const r = tools.get(id), img = el('img', 'thumb');
      if (!r) return;
      img.src = src; img.title = tip;
      img.addEventListener('click', e => { e.stopPropagation(); send('image', { key }); });
      (r.thumbs ??= []).push(img);
      drawTool(r);
    },
    hook: newHook,

    notice(text, tone) { add('notice', el('div', 'f', el('div', 'notice', text)), 10, node('dot t-' + tone, 15)); },
    recovery(title, details) {
      const e = el('div', 'f'), body = el('div', 'rec-body'), link = button('link', '详情', b => { hold(); body.hidden = !body.hidden; b.textContent = body.hidden ? '详情' : '收起'; });
      e._rec = { body, link };
      body.hidden = true;
      e.append(el('div', 'rec-head', icon('refresh'), title, link), body);
      add('recovery', e, 10, node('dot t-muted3', 9));
      e._rec.more = lines => { body.append((body.textContent ? '\n' : '') + lines.join('\n')); link.hidden = !body.textContent.trim(); };
      e._rec.more(details);
    },
    recoveryMore(lines) { if (lines.length) blocks(needTurn()).findLast(b => b._rec)?._rec.more(lines); },
    step(n, title, status) {
      const t = needTurn();
      const old = t.steps[n];
      if (old?.el.offsetParent) return setStep(old, status);
      const s = t.steps[n] = { n, title, el: el('div', 'step', el('b', 'f', title), el('span')), mark: node('step', 14, String(n)) };
      add('step', s.el, 14, s.mark, true)._step = s;
      setStep(s, status);
    },
    stepStatus(map) { for (const t of round?._turns || []) for (const s of Object.values(t.steps)) if (map[s.n]) setStep(s, map[s.n]); },
    toStep(n, title) {
      const all = [...col.querySelectorAll('.step')].map(e => e._step).filter(s => s?.n === n);
      const s = all.findLast(x => x.title === title) || all.at(-1);
      if (!s) return;
      reveal(s.el);
      hold();
      scrollTo({ top: scrollY + s.el.getBoundingClientRect().top - 24, behavior: 'smooth' });
      s.el.classList.add('flash');
      setTimeout(() => s.el.classList.remove('flash'), 1400);
    },

    waiting(label, queue) {
      ops.waitingOff();
      const text = el('span'), hint = el('div', 'wait-hint', cfg.hint);
      wait = { wait: true, label, queue, text, hint, t0: performance.now(), el: el('div', '', el('div', 'wait', el('span', 'spin'), text), hint) };
      add('wait', wait.el, 14);
      clocks.add(wait);
      drawWait(wait);
    },
    waitingPhase(label, queue) { if (wait) { Object.assign(wait, { label, queue }); drawWait(wait); } },
    waitingOff() { if (wait) { clocks.delete(wait); wait.el.remove(); wait = null; } },
    retry(id, msg) {
      add('retry', el('div', 'retry f', el('p', '', msg), button('btn', '重试', () => send('button', { key: id, action: 'retry' }))), 12, node('dot t-bad', 20));
    },
    image(key, src, width) {
      const img = el('img', 'img');
      img.src = src; img.width = width; img.title = '点击放大';
      img.addEventListener('click', () => send('image', { key }));
      if (!round) newRound();
      round.append(img);
    },
    card: newCard,
    cardButton(id, text, enabled) { const b = cards.get(id)?._go; if (b) { b.textContent = text; b.disabled = !enabled; } },
    find: search,
    selectBody(id) { const b = bodies.get(id); if (b) getSelection().selectAllChildren(b); },
  };
  const setStep = (s, status) => {
    s.mark.className = 'node n-step ' + status;
    s.el.lastElementChild.textContent = { in_progress: '进行中', done: '已完成' }[status] || '';
  };
  function flushLines(r) {
    if (r) dirty.add(r);
    if (dirty.size) paintLine([...dirty].filter(x => x.isConnected));
    dirty.clear();
  }

  // ── 搜索（Ctrl+F）：同一块里跨标签的文字也能搜到，命中用 CSS 高亮画，不改 DOM ──
  function reveal(e) {
    for (let p = e; p && p !== col; p = p.parentElement) {
      if (p.classList.contains('think')) p.classList.add('open');
      if (p.classList.contains('quote')) p.classList.add('open');
      if (p.hidden && p.classList.contains('rec-body')) p.hidden = false;
      if (p.classList.contains('tool')) { const r = [...tools.values()].find(x => x.el === p); if (r) toggleTool(r, true); }
      if (p._g) { p._g.user = true; drawGroup(p._g); }
      if (p.classList.contains('folded')) for (const r of col.children) for (const t of r._turns || []) if (t.el === p.parentElement) unfold(t, true);
    }
  }
  function search(text, back) {
    CSS.highlights.clear();
    const needle = text.toLowerCase();
    if (!needle) { find = null; return; }
    for (const r of tools.values()) if (!r.body && ((r.args && r.detail.toLowerCase().includes(needle)) || (r.script || '').toLowerCase().includes(needle))) { buildBody(r); r.body.hidden = !r.el.classList.contains('open'); }
    const hits = [];
    for (const box of col.querySelectorAll('.f')) {
      const nodes = [], w = document.createTreeWalker(box, NodeFilter.SHOW_TEXT);
      let all = '';
      while (w.nextNode()) if (!w.currentNode.parentElement.closest('button, .node, .code-head')) { nodes.push([all.length, w.currentNode]); all += w.currentNode.data; }
      all = all.toLowerCase();
      const place = i => { const [at, n] = nodes.findLast(x => x[0] <= i); return [n, i - at]; };
      for (let i = all.indexOf(needle); i >= 0; i = all.indexOf(needle, i + needle.length)) {
        const range = new Range(), [a, ao] = place(i), [z, zo] = place(i + needle.length - 1);
        range.setStart(a, Math.min(ao, a.length)); range.setEnd(z, Math.min(zo + 1, z.length));
        hits.push(range);
      }
    }
    if (!hits.length) { find = { needle, i: -1 }; return send('find', { n: 0, total: 0 }); }
    const from = find?.needle === needle ? find.i : back ? hits.length : -1;
    const i = (from + (back ? -1 : 1) + hits.length) % hits.length;
    find = { needle, i };
    CSS.highlights.set('found', new Highlight(...hits));
    CSS.highlights.set('current', Object.assign(new Highlight(hits[i]), { priority: 1 }));
    const e = hits[i].startContainer.parentElement;
    reveal(e);
    hold();
    e.scrollIntoView({ block: 'center', behavior: 'instant' });
    const top = hits[i].getBoundingClientRect().top;
    if (top < 40 || top > innerHeight - 60) scrollTo({ top: scrollY + top - innerHeight / 3, behavior: 'instant' });
    send('find', { n: i + 1, total: hits.length });
  }

  // ── 选中文字浮出「引用 · 复制」；链接、右键 ──
  let bar = null;
  const picked = () => getSelection().toString().trim();
  function hideBar() { bar?.remove(); bar = null; }
  function showBar(x, y) {
    hideBar();
    const text = picked();
    if (!text) return;
    bar = el('div', '', button('', '引用', () => { send('quote', { text }); hideBar(); getSelection().removeAllRanges(); }),
      button('', '复制', () => { send('copy', { text }); hideBar(); }));
    bar.id = 'bar';
    bar.addEventListener('mousedown', e => e.preventDefault());
    document.body.append(bar);
    bar.style.left = Math.max(4, Math.min(x - bar.offsetWidth / 2, innerWidth - bar.offsetWidth - 4)) + 'px';
    bar.style.top = (y - bar.offsetHeight - 10 > 4 ? y - bar.offsetHeight - 10 : y + 14) + 'px';
  }
  addEventListener('mousedown', e => { if (!bar?.contains(e.target)) hideBar(); });
  addEventListener('mouseup', e => { if (e.button === 0 && !bar?.contains(e.target)) setTimeout(() => showBar(e.clientX, e.clientY)); });
  addEventListener('keydown', e => { if (e.key === 'Escape') hideBar(); });
  addEventListener('click', e => {
    const a = e.target.closest?.('a[href]');
    if (a) { e.preventDefault(); if (getSelection().isCollapsed) send('link', { href: a.getAttribute('href') }); }
  });
  addEventListener('auxclick', e => { if (e.target.closest?.('a[href]')) e.preventDefault(); });
  addEventListener('dragstart', e => e.preventDefault());
  addEventListener('contextmenu', e => {
    e.preventDefault();
    hideBar();
    const a = e.target.closest?.('a[href]'), b = e.target.closest?.('.md');
    send('menu', { x: e.clientX, y: e.clientY, text: picked(), href: a?.getAttribute('href') || '', label: a?.textContent || '', body: b?.dataset.id || '' });
  });

  function apply(batch) {
    for (const [name, ...args] of batch) {
      try { ops[name](...args); } catch (err) { console.error(`${name}: ${err.stack || err}`); }
      if (round) dirty.add(round);
    }
    flushLines();
    if (follow) toEnd();
    report();
  }
  new QWebChannel(qt.webChannelTransport, ch => {
    const lx = ch.objects.lx;
    post = raw => lx.post(raw);
    lx.ops.connect(raw => apply(JSON.parse(raw)));
    send('ready');
  });
})();
