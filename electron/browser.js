/** 侧栏浏览器：开着哪些标签、哪个是当前的、哪个露在外面，照后台说的操作。

    后台（src/browser/shell_engine.py）一句 { id, op, args } 过来，做完回 { id, got }。**编号只用一次**：叫停、关标签、关浏览器都当场
    回话，之后才做完的不再说，算不到下一个动作头上。网页自己弄出来的事（弹框、下载、要登录、要选文件）问后台，后台不在、没回答
    就是不行。

    网站一个标签一个进程、单独一个会话（登录数据单独落盘），和界面页不共用任何东西。规矩在 browser_rules.js，标签在 browser_tab.js。 */
const { app, BaseWindow, screen, session } = require('electron');
const { randomBytes } = require('node:crypto');
const { copyFile, rename, rm } = require('node:fs/promises');
const { join } = require('node:path');
const { Tab, wait } = require('./browser_tab');
const input = require('./browser_input');
const shot = require('./browser_shot');
const { topOk, prefs, guardSession } = require('./browser_rules');

const PARTITION = 'persist:browse';     // 带 persist 才落盘：下次打开还登录着
const MAX_TABS = 10;                    // 同 page.MAX_TABS
const MODEL_MS = 1500;                  // 灵犀动过手以后，多久内弹的新窗口算它点出来的
const UNSHOW_MS = 150;                  // 动作做完再等这么久才让页面睡：刚发的事件它还没处理完
const HANDS = new Set(['mouse', 'key', 'drag']), LX_HANDS = new Set(['click', 'type', 'act']);
const UNDO = new Set([...HANDS, 'grab_full']);          // 叫停了要还原的。别的叫停就完了：等一个转死的网页回话，后面的动作跟着白等
const SIZE = { width: 760, height: 800 };       // 还没在面板里露过的标签先按这么大排

/** 后台要的一件事。end：到此为止，只算第一次；onStop：叫停时要收拾的。 */
class Job {
  constructor(secs) {
    this.secs = secs;
    this.over = false;
    this.ended = new Promise(done => { this.finish = done; });
    this.stops = [];
  }

  onStop(stop) { this.stops.push(stop); }

  end(got) {
    if (this.over) return;
    this.over = true;
    for (const stop of this.stops) stop();
    this.finish(got);
  }
}

class Browser {
  /** win：画在哪个窗口上；tell(话)：说给后台听；focused(标签, 是)：键盘在网页里（点进去了、按了键）；不是：它拿着键盘的时候被收起来了。 */
  constructor({ win, root, tell, focused, muted = false, partition = PARTITION }) {
    Object.assign(this, { win, tell, focused, muted });
    this.session = session.fromPartition(partition, { cache: false });          // 不留 HTTP 缓存：改完代码重开要跑新的
    this.prefs = prefs(this.session);
    if (!this.session.getPreloadScripts().length) {
      this.session.registerPreloadScript({ type: 'frame', id: 'lx-tree', filePath: join(root, 'src', 'browser', 'tree.js') });
      this.session.registerPreloadScript({ type: 'frame', id: 'lx-tree-calls', filePath: join(__dirname, 'browser_preload.js') });
      guardSession(this.session, { tabOf: web => this.tabOf(web), download: (tab, item) => this.download(tab, item) });
    }
    this.fresh();
    this.last = 0;                      // 标签编号：关了浏览器再开也接着数
    this.seed = 0;                      // tree.js 的编号接着数：换了页面，旧编号撞不上新元素
    this.asked = 0;
    this.asking = new Map();
    this.leftovers = new Set();         // 叫停了、还在收尾的（松开鼠标、把页面收回原样）：收完才做下一件
  }

  fresh() {
    this.tabs = new Map();
    this.current = null;
    this.place = null;                  // 哪个标签露在哪儿：{ tab, box, page }
    this.awake = null;                  // 没露着、为了干活叫醒的那个；dozy 是刚做完、马上要睡的
    this.dozy = null;
    this.jobs = new Map();
    this.trusted = new Set();
    this.modelAt = 0;
  }

  get tab() { return this.tabs.get(this.current); }

  tabOf(web) { return [...this.tabs.values()].find(t => t.web === web); }

  // ── 后台说的 ──

  hear(words) {
    if ('op' in words) this.run(words);
    else if ('cancel' in words) this.jobs.get(words.cancel)?.end(null);
    else if ('answer' in words) { this.asking.get(words.answer)?.(words.value); this.asking.delete(words.answer); }
    else if ('place' in words) this.put(words.place);
    else if ('trust' in words) this.trusted.add(words.trust);
    // 用户在面板上点的，当场做完：后面跟着的状态要是做完以后的（n 是后台给的序号）
    else if ('select' in words) { if (this.tabs.has(words.select)) this.current = words.select; }
    else if ('shutTab' in words) { const tab = this.tabs.get(words.shutTab); if (tab) this.gone(tab); }
    else if ('shut' in words) this.shut();
    if ('n' in words) { this.heard = words.n; this.changed(); }
  }

  async run({ id, op, args = {}, secs = 30 }) {
    const job = new Job(secs);
    this.jobs.set(id, job);
    const work = (async () => {
      if (this.leftovers.size) { await Promise.race([Promise.allSettled([...this.leftovers]), wait(2000)]); this.leftovers.clear(); }
      if (!this.tabs.size && !NO_TAB.has(op)) this.add();
      await this.tab?.ready;
      if (!OWN.has(op)) job.tab = this.tab;
      if (job.tab && this.lit()) await job.tab.hold(true);
      if (HANDS.has(op) || (op === 'lx' && LX_HANDS.has(args.method))) this.modelAt = Date.now();
      return job.over ? null : OPS[op].call(this, args, job);
    })().catch(e => ({ ok: false, error: `浏览器出错：${e.message}` }));
    const got = await Promise.race([work, job.ended]);
    if (job.over && UNDO.has(op)) { this.leftovers.add(work); work.finally(() => this.leftovers.delete(work)); }
    job.over = true;
    if (this.jobs.get(id) === job) this.jobs.delete(id);
    if (got === null) return;                   // 叫停的那位早走了
    this.push();
    this.tell({ id, got });
  }

  /** 问后台要个主意：网页弹了框、要登录、要选文件。浏览器关了、后台不在，算没答应。 */
  ask(what) {
    const id = ++this.asked;
    return new Promise(done => { this.asking.set(id, done); this.tell({ ask: id, ...what }); });
  }

  // ── 标签 ──

  add(given = {}, front = true) {
    const tab = new Tab(this, ++this.last, given);
    this.tabs.set(tab.id, tab);
    if (front || this.current === null) this.current = tab.id;
    // 先露着量好大小再藏：一建出来就藏着的，页面以为自己是零乘零
    const { width, height } = this.size ?? SIZE;
    tab.box.setBounds({ x: 0, y: 0, width: 0, height: 0 });
    tab.view.setBounds({ x: 0, y: 0, width, height });
    this.win.contentView.addChildView(tab.box);
    tab.in = this.win;
    tab.box.setVisible(false);
    tab.web.setAudioMuted(this.muted);          // 自动检查时不出声
    tab.web.on('focus', () => this.focused?.(tab, true));
    tab.web.on('before-input-event', () => this.focused?.(tab, true));
    this.changed();
    return tab;
  }

  /** 网站要开新窗口：用户点的、灵犀点出来的开成新标签，自己弹的（广告、定时的）拦下。保留 window.opener：第三方登录要靠它把结果传回来。 */
  popup(from, { url, disposition }) {
    const wanted = from.takeActive() || Date.now() - this.modelAt < MODEL_MS;
    const full = this.tabs.size >= MAX_TABS;
    if (!wanted || full || !topOk(url || 'about:blank')) {
      from.note('warn', !wanted ? `已拦截页面自己弹出的新窗口: ${url}` : full ? `标签已开满 ${MAX_TABS} 个，新窗口没打开: ${url}` : `已拦截非 http(s) 新窗口: ${url}`);
      this.tell({ event: ['popup', from.url(), url] });
      return { action: 'deny' };
    }
    return {
      action: 'allow', outlivesOpener: true, overrideBrowserWindowOptions: { webPreferences: this.prefs },
      createWindow: ({ webContents }) => this.add({ web: webContents, opener: from.id }, disposition !== 'background-tab').web,
    };
  }

  /** 标签没了：我们关的、网站自己 window.close() 的都从这里走。回到打开它的那一个，没有就最后一个。 */
  gone(tab) {
    if (this.tabs.get(tab.id) !== tab) return;
    this.tabs.delete(tab.id);
    if (!tab.in.isDestroyed()) tab.in.contentView.removeChildView(tab.box);
    this.empty();
    if (this.current === tab.id) this.current = this.tabs.has(tab.opener) ? tab.opener : [...this.tabs.keys()].at(-1) ?? null;
    if (this.place?.tab === tab.id) this.put(null);
    if (this.awake === tab) this.awake = null;
    for (const job of this.jobs.values()) if (job.tab === tab) job.end({ ok: false, error: this.tabs.size ? '这个标签已关闭' : '浏览器已关闭' });
    if (!this.tabs.size) this.trusted.clear();
    tab.close();
    this.changed();
  }

  /** 整个关掉。登录数据留着，写进硬盘。 */
  async shut(mine) {
    for (const tab of [...this.tabs.values()]) this.gone(tab);
    for (const job of this.jobs.values()) if (job !== mine) job.end({ ok: false, error: '浏览器已关闭' });
    for (const answer of this.asking.values()) answer(null);
    this.asking.clear();
    await this.keep();
  }

  /** 登录数据写进硬盘。内核自己隔一阵才写一次，等不到就退的话最近登录的会丢。 */
  async keep() {
    this.session.clearAuthCache().catch(() => {});        // 弹框里填的账号密码不留：关掉浏览器就忘
    this.session.flushStorageData();
    await Promise.race([this.session.cookies.flushStore().catch(() => {}), wait(1500)]);
  }

  /** 网站要下载：先存在临时名字下、停住，问后台存到哪。灵犀点出来的、没人答的一律不要。 */
  download(tab, item) {
    const name = item.getFilename(), url = item.getURL(), part = join(app.getPath('temp'), `lingxi-${randomBytes(6).toString('hex')}.part`);
    item.setSavePath(part);
    item.pause();
    this.ask({ kind: 'download', url, text: name, size: item.getTotalBytes() }).then(to => {
      const drop = () => rm(part, { force: true, maxRetries: 5, retryDelay: 100 }).catch(() => {});
      if (!to) {
        item.once('done', drop);        // 小文件这时已经下完了，取消它不会替我们删
        item.cancel();
        tab?.note('warn', `下载已拦下: ${name}`);
        return;
      }
      item.once('done', async (_e, how) => {
        // 临时目录和要存的地方不在一个盘上：改名不行，得抄过去
        const ok = how === 'completed' && await rename(part, to).catch(() => copyFile(part, to)).then(() => true, () => false);
        await drop();
        this.tell({ saved: [to, ok] });
      });
      item.resume();
    });
  }

  // ── 露在哪 ──

  /** 只有一个标签露着，或者都不露。box：露出来的那块在窗口里的位置；page：整个网页在那块里的位置，比它大的裁掉、不重排。 */
  put(place) {
    const was = this.tabs.get(this.place?.tab), tab = this.tabs.get(place?.tab), had = was && was !== tab && was.web.isFocused();
    this.place = tab ? place : null;
    if (tab) this.size = { width: place.page[2], height: place.page[3] };
    if (was && was !== tab) this.lay(was);
    if (tab) this.lay(tab);
    if (had) this.focused?.(was, false);
    this.changed();
  }

  /** 把一个网页摆到它这会儿该在的地方。露着的在灵犀的窗口里；没露着、叫醒了干活的挪到屏幕外面的一个小窗口里，做完再挪回来；
      其余的藏着。不挪不行：没有人把它的画面画出来，内核过一两帧就不再给它帧，靠帧来画的网页（动画、画布小游戏）会卡住，
      只是藏着、窗口收在托盘里都这样（实测）。 */
  lay(tab) {
    if (this.win.isDestroyed()) return;
    const away = tab.up && !this.seen(tab), to = away ? this.outside() : this.win, spot = this.place?.tab === tab.id ? this.place : null;
    if (tab.in !== to) {
      tab.in?.contentView.removeChildView(tab.box);
      to.contentView.addChildView(tab.box);
      tab.in = to;
      tab.drawn = false;                // 换了窗口，要重新画过才收得到点击
    }
    const rect = ([x, y, width, height]) => ({ x, y, width, height }), { width, height } = spot ? { width: spot.page[2], height: spot.page[3] } : tab.view.getBounds();
    if (away) { tab.view.setBounds({ x: 0, y: 0, width, height }); tab.box.setBounds({ x: 0, y: 0, width, height }); this.spare.setContentSize(width, height); }
    else if (spot) { tab.view.setBounds(rect(spot.page)); tab.box.setBounds(rect(spot.box)); }
    tab.box.setVisible(away || !!spot);
    this.empty();
  }

  /** 小窗口里没有网页了就收起来。 */
  empty() { if (this.spare && !this.spare.isDestroyed() && ![...this.tabs.values()].some(t => t.in === this.spare)) this.spare.hide(); }

  /** 屏幕外面的那个小窗口：不进任务栏和 Alt+Tab，不要焦点。摆在灵犀那块屏的正上方老远，好让缩放和那块屏一样。 */
  outside() {
    if (!this.spare || this.spare.isDestroyed()) this.spare = new BaseWindow({ width: 100, height: 100, show: false, frame: false, skipTaskbar: true, focusable: false, type: 'toolbar' });
    const { x, y } = screen.getDisplayMatching(this.win.getBounds()).bounds;
    this.spare.setPosition(x, y - 20000);
    if (!this.spare.isVisible()) this.spare.showInactive();
    return this.spare;
  }

  /** 用户看得见：露在面板里，窗口也开着。 */
  seen(tab) { return !!tab && this.place?.tab === tab.id && this.win.isVisible() && !this.win.isMinimized(); }

  /** 键盘在哪个网页里没有。 */
  hasFocus() { return [...this.tabs.values()].some(t => t.web.isFocused()); }

  // ── 告诉后台现在怎样 ──

  changed() { this.dirty ??= setImmediate(() => this.push()); }

  push() {
    clearImmediate(this.dirty);
    this.dirty = null;
    for (const tab of this.tabs.values()) {
      if (tab.held && !this.seen(tab) && tab !== this.awake && tab !== this.dozy) tab.hold(false);        // 藏起来了：让它睡
      if (tab.up && (tab.in === this.spare) === this.seen(tab)) this.lay(tab);          // 干活干到一半窗口露出来、收起来了
    }
    const tabs = [...this.tabs.values()].filter(t => !t.web.isDestroyed()).map(t => ({
      id: t.id, url: t.url(), title: t.web.getTitle(), loading: t.loading, opener: t.opener, nav: t.nav,
      failed: t.failed && ![-3, -379].includes(t.failed.code) ? t.failed.text : '',            // 停下的、服务器回了 4xx 的不算打不开
    }));
    const now = { tabs, current: this.current, seen: this.seen(this.tab) || (!!this.awake && this.awake === this.tab) }, said = JSON.stringify(now) + this.heard;
    if (said === this.said) return;
    this.said = said;
    this.tell({ now, n: this.heard });
  }
}

const NO_TAB = new Set(['close', 'settle', 'tab_new', 'clear', 'tabs', 'tab_close']);        // 没开着标签也能做，不顺手开一个
const OWN = new Set(['close', 'tab_close', 'clear']);       // 关掉标签的就是它自己，别把自己当成「标签没了」
const unseen = what => ({ ok: false, error: `浏览器面板没显示，${what}` });
const list = browser => ({ ok: true, tabs: [...browser.tabs.values()].map(t => ({ id: t.id, url: t.url(), title: t.web.getTitle(), loading: t.loading, opener: t.opener })), current: browser.current });

/** 每个动作一个函数，名字和 bridge.py 的一样；this 是 Browser。 */
const OPS = {
  open({ url }, job) {
    if (!topOk(url)) return { ok: false, error: '只能打开 http / https 的网址' };
    this.modelAt = this.tab.activeAt = 0;       // 刚才点的是上一页：新页面一上来就弹的窗口不能算到它头上
    return this.tab.open(url, job);
  },
  js({ code }) { return this.tab.ask(this.tab.frame(), 'js', { code }); },
  async lx({ method, args, frame }) {
    const given = ['snapshot', 'find', 'describeAt'].includes(method) ? { ...args, __seed: this.seed } : args ?? {}, tab = this.tab;
    const got = await tab.lx(method, given, frame);
    // 滚到元素、聚焦带出来的动画（「滚到可见才淡入」这种）要画过一帧才开始。工具接着就要记「动作前的样子」，不等的话会把它算成
    // 点击的效果，报出假的变化。Qt 版一问一答慢，恰好躲过去了
    if (method === 'watchPrepare' && this.lit()) await Promise.race([tab.ask(tab.frame(frame), 'drawn'), wait(1000)]);
    return got;
  },
  async frames() {
    const found = [], walk = (frame, path) => frame.frames.forEach((child, i) => { found.push([`${path}.${i}`, child]); walk(child, `${path}.${i}`); });
    const top = this.tab.frame();
    if (top) walk(top, 'f');
    const frames = await Promise.all(found.map(async ([path, frame]) => {
      const url = this.tab.url(frame), got = await Promise.race([this.tab.ask(frame, 'size'), wait(1000)]);
      return { path, url, w: got?.ok ? got.w : -1, h: got?.ok ? got.h : -1 };
    }));
    return { ok: true, frames };
  },
  qturl({ frame }) {
    const at = this.tab.frame(frame);
    if (frame && !at) return { ok: false, error: `frame 不存在 ${frame}` };
    return { ok: true, url: this.tab.url(frame ? at : undefined), loading: this.tab.loading, tab: this.tab.id, nav: this.tab.nav };
  },
  async console({ clear }) {
    const { sink, nav } = this.tab, entries = [...sink];
    if (clear) sink.length = 0;
    const got = await this.tab.lx('console', { clear: !!clear }), seen = new Set(entries.map(e => `${e.level}|${e.text}|${e.nav}`));
    for (const e of got?.entries ?? []) if (!seen.has(`${e.level}|${e.text}|${nav}`)) { seen.add(`${e.level}|${e.text}|${nav}`); entries.push({ ...e, nav }); }
    return { ok: true, entries: entries.sort((a, b) => (a.t || 0) - (b.t || 0)), nav, url: this.tab.url(), tab: this.tab.id };
  },
  upload_prepare({ files }) { this.tab.upload = { files: files ?? [], taken: false }; return { ok: true }; },
  upload_done({ peek }) {
    const taken = !!this.tab.upload?.taken;
    if (!peek) this.tab.upload = null;          // 没取走的收回来，不能留给用户之后自己点的上传按钮
    return { ok: true, taken };
  },
  history({ action }) {
    const back = action === 'back', { navigationHistory: h } = this.tab.web;
    if (!(back ? h.canGoBack() : h.canGoForward())) return { ok: false, error: back ? '没有可后退的页面' : '没有可前进的页面' };
    this.tab.leaving();
    if (back) h.goBack(); else h.goForward();
    return { ok: true };
  },
  grab(args) { return this.lit() ? shot.grab(this.tab, args) : unseen('截不到页面'); },
  grab_full(args, job) { return this.lit() ? shot.grabFull(this.tab, args, job) : unseen('截不到页面'); },
  mouse(args) { return this.lit() ? input.click(this.tab, args) : unseen('收不到鼠标事件'); },
  key(args, job) { return this.lit() ? input.press(this.tab, args, job) : unseen('收不到键盘 / 鼠标事件'); },
  drag(args, job) { return this.lit() ? input.drag(this.tab, args, job) : unseen('收不到键盘 / 鼠标事件'); },
  wheel(args) { return this.lit() ? input.wheel(this.tab, args) : unseen('收不到键盘 / 鼠标事件'); },
  cursor() { return { ok: true }; },            // 「灵犀的鼠标」画在哪由后台告诉界面
  async show() {
    if (this.seen(this.tab)) return { ok: true, borrowed: false };
    const tab = this.awake = this.tab;
    clearTimeout(this.dozing);
    tab.wake(true);
    await tab.painted();
    return { ok: true, borrowed: true };
  },
  unshow() {
    const tab = this.dozy = this.awake;
    this.awake = null;
    if (tab) this.dozing = setTimeout(() => { this.dozy = null; if (this.awake !== tab) tab.wake(false); this.changed(); }, UNSHOW_MS);
    return { ok: true };
  },
  tabs() { return list(this); },
  tab_select({ id }) {
    if (!this.tabs.has(id)) return { ok: false, error: `没有标签 #${id}` };
    this.current = id;
    return list(this);
  },
  tab_close({ id }) {
    const tab = this.tabs.get(id), last = this.tabs.size <= 1;
    if (!tab) return { ok: false, error: `没有标签 #${id}` };
    this.gone(tab);
    return last ? this.keep().then(() => ({ ok: true, last })) : { ok: true, last };
  },
  tab_new() { return this.tabs.size >= MAX_TABS ? { ok: false, error: `标签已开满 ${MAX_TABS} 个` } : { ok: true, id: this.add().id }; },
  settle({ ms = 800 }) { return wait(ms).then(() => ({ ok: true })); },
  zoom({ factor }) {
    const zoom = this.tab.web.getZoomFactor() || 1;
    if (factor) this.tab.web.setZoomFactor(Math.max(0.25, Math.min(5, Number(factor))));
    return { ok: true, zoom };
  },
  close(_args, job) { return this.shut(job).then(() => ({ ok: true })); },
  /** 清掉浏览器数据：登录、网站存的东西、缓存、记住的账号密码。 */
  async clear() {
    await this.session.clearStorageData();
    await Promise.all([this.session.clearCache(), this.session.clearAuthCache(), this.session.clearCodeCaches({})]);
    await this.keep();
    return { ok: true };
  },
};

/** 页面这会儿画不画：露着，或者叫醒了。 */
Browser.prototype.lit = function lit() { return this.seen(this.tab) || (!!this.awake && this.awake === this.tab); };

module.exports = { Browser, MAX_TABS };
