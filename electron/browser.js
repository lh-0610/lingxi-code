/** 侧栏浏览器：开着哪些标签、哪个是当前的、哪个露在外面，照后台说的操作。

    后台（src/browser/shell_engine.py）一句 { id, op, args } 过来，做完回 { id, got }。**编号只用一次**：叫停、关标签、关浏览器都当场
    回话，之后才做完的不再说，算不到下一个动作头上。网页自己弄出来的事（弹框、下载、要登录、要选文件）问后台，后台不在、没回答
    就是不行。

    网站一个标签一个进程、单独一个会话（登录数据单独落盘），和界面页不共用任何东西。规矩在 browser_rules.js，标签在 browser_tab.js。 */
const { app, BaseWindow, screen, session } = require('electron');
const { randomBytes } = require('node:crypto');
const { copyFile, rename, rm, writeFile } = require('node:fs/promises');
const { join } = require('node:path');
const { Tab, wait } = require('./browser_tab');
const { Halo } = require('./browser_halo');
const input = require('./browser_input');
const shot = require('./browser_shot');
const { topOk, prefs, guardSession } = require('./browser_rules');

const PARTITION = 'persist:browse';     // 带 persist 才落盘：下次打开还登录着
const MAX_TABS = 10;                    // 同 page.MAX_TABS
const MODEL_MS = 1500;                  // 灵犀动过手以后，多久内弹的新窗口算它点出来的
const GO_S = 3600;                      // 用户自己打开的，慢就慢着：不替他停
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
  /** win：画在哪个窗口上；tell(话)：说给后台听；focused(标签, 是)：键盘在网页里（点进去了、按了键）；不是：它拿着键盘的时候被收起来了。
      still(网页的截图, 开发者工具的截图, 多宽)：被弹窗盖着时垫在那儿的，空的是不用垫了；downloads：下载默认放哪；quiet：自动检查，不碰剪贴板、不开别的窗口；
      apart：网页里的复制粘贴用自己的一份剪贴板（命令行 -p，没有人在看）。 */
  constructor({ win, root, tell, focused, still = () => {}, downloads = app.getPath('downloads'), muted = false, quiet = false, apart = false, partition = PARTITION }) {
    Object.assign(this, { win, tell, focused, still, downloads, muted, quiet, apart });
    this.board = '';                    // apart 时的那份剪贴板
    this.halo = new Halo(win);
    this.session = session.fromPartition(partition, { cache: false });          // 不留 HTTP 缓存：改完代码重开要跑新的
    this.prefs = { ...prefs(this.session), ...(apart ? { additionalArguments: ['--lx-apart'] } : {}) };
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
    this.stills = 0;                    // 第几次截来垫着的图：晚到的不要
    this.did = [];                      // quiet 时没真做的
  }

  fresh() {
    this.tabs = new Map();
    this.current = null;
    this.place = null;                  // 哪个标签露在哪儿：{ tab, box, page, tools, glow, under }，见 put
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
    else if ('answer' in words) this.answered(words.answer, words.value);
    else if ('place' in words) this.put(words.place);
    else if ('drive' in words) this.drive(words).catch(e => console.error('面板上点的没做成：', e));
    else if ('halo' in words) this.beam(words.halo);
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

  /** 问后台要个主意：网页弹了框、要登录、要选文件、要下载。浏览器关了、后台不在，算没答应。 */
  ask(what, tab) {
    const id = ++this.asked;
    return new Promise(done => { this.asking.set(id, { done, tab, kind: what.kind }); this.tell({ ask: id, tab: tab?.id ?? null, ...what }); });
  }

  answered(id, value) {
    this.asking.get(id)?.done(value);
    this.asking.delete(id);
  }

  /** 这个网页弹着的框不等人答了：它要去别处了、没了。按没答应算，界面上的跟着收。它去别处的时候下载照样等着，标签没了（gone）就没处答了。 */
  unask(tab, gone = false) {
    for (const [id, ask] of [...this.asking]) {
      if (ask.tab !== tab || (ask.kind === 'download' && !gone)) continue;
      this.answered(id, null);
      this.tell({ unask: id });
    }
  }

  /** 灵犀正在操作哪个网页：柔光只画在它露着的时候。鼠标的位置是网页的坐标，按它的缩放换成窗口的。 */
  beam({ tab: id, cursor, ...rest }) {
    const tab = this.tabs.get(id), zoom = tab && !tab.web.isDestroyed() ? (tab.phone && tab.lastScale) || tab.web.getZoomFactor() : 1;
    if (rest.on) this.beamed = id;
    this.halo.set({ ...rest, cursor: cursor && { ...cursor, x: cursor.x * zoom, y: cursor.y * zoom } });
    this.changed();
  }

  /** 用户在面板上点的：工具条、网页的右键菜单。不等结果，也不算灵犀动的手。 */
  async drive({ drive: what, tab: id, url, x, y, size }) {
    const tab = this.tabs.get(id) ?? (what === 'go' ? this.tab ?? this.add() : null);
    if (!tab) return;
    await tab.ready;
    const { web } = tab, history = web.navigationHistory;
    if (['go', 'back', 'forward', 'reload'].includes(what)) { this.unask(tab); tab.leaving(); }
    if (what === 'go') { this.modelAt = tab.activeAt = 0; if (topOk(url)) await tab.open(url, new Job(GO_S)); }
    else if (what === 'back') { if (history.canGoBack()) history.goBack(); }
    else if (what === 'forward') { if (history.canGoForward()) history.goForward(); }
    else if (what === 'phone') {
      await tab.setPhone(size ?? null);
      if (tab.failed && topOk(tab.going)) return tab.open(tab.going, new Job(GO_S));
      if (tab.url() === 'about:blank') return;
      await tab.forget();
      web.reloadIgnoringCache();        // 填了一半没保存的不替用户丢掉：网页拦着就留在原来那页，说一声（不叫 leaving）
    }
    else if (what === 'reload') {
      if (tab.failed && topOk(tab.going)) return tab.open(tab.going, new Job(GO_S));       // 没打开的那一页：再开一次
      await tab.forget();
      tab.leaving();
      web.reloadIgnoringCache();        // 点「刷新」就是要看改过的代码
    }
    else if (what === 'stop') web.stop();
    else if (what === 'tools') tab.dock(true);
    else if (what === 'untools') tab.dock(false);
    else if (what === 'poptools') tab.popTools();
    else if (what === 'inspect') { tab.dock(true); web.inspectElement(x, y); }
    else if (['undo', 'redo', 'cut', 'copy', 'paste', 'selectAll'].includes(what)) {
      if (this.quiet && ['cut', 'copy', 'paste'].includes(what)) { this.did.push(what); return; }
      if (what === 'cut' || what === 'copy') await tab.ask(web.focusedFrame ?? tab.frame(), 'copy');          // 是用户要复制，不是网站自己写剪贴板
      web[what]();
    }
  }

  // ── 标签 ──

  add(given = {}, front = true) {
    const tab = new Tab(this, ++this.last, given);
    this.tabs.set(tab.id, tab);
    if (front || this.current === null) this.current = tab.id;
    // 先露着量好大小再藏：一建出来就藏着的，页面以为自己是零乘零
    tab.room = this.size ?? SIZE;
    tab.box.setBounds({ x: 0, y: 0, width: 0, height: 0 });
    tab.view.setBounds({ x: 0, y: 0, ...this.sized(tab) });
    this.win.contentView.addChildView(tab.box);
    tab.in = this.win;
    tab.box.setVisible(false);
    tab.web.setAudioMuted(this.muted);          // 自动检查时不出声
    tab.web.on('focus', () => this.focused?.(tab, true));
    tab.web.on('before-input-event', (event, key) => { this.focused?.(tab, true); this.shortcut(tab, tab.web, event, key); });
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
      action: 'allow', outlivesOpener: true, overrideBrowserWindowOptions: { webPreferences: { ...this.prefs } },
      createWindow: ({ webContents }) => this.add({ web: webContents, opener: from.id }, disposition !== 'background-tab').web,
    };
  }

  /** 键盘在网页（或者它的开发者工具）里时按的快捷键：右键菜单上写着的那几个。灵犀按的不算。 */
  shortcut(tab, web, event, { type, key, alt, control, shift, meta }) {
    if (type === 'keyDown' && control && shift && !alt && !meta && key.toLowerCase() === 'm' && web.isFocused()) { event.preventDefault(); this.tell({ press: [tab.id, 'phone'] }); return; }        // 同 Chrome
    if (type !== 'keyDown' || control || shift || meta || !web.isFocused()) return;
    const what = alt ? { ArrowLeft: 'back', ArrowRight: 'forward' }[key] : { F5: 'reload', F12: 'tools' }[key];
    if (!what) return;
    event.preventDefault();
    if (what === 'tools') this.tell({ press: [tab.id, what] }); else this.drive({ drive: what, tab: tab.id }).catch(() => {});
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
    this.unask(tab, true);
    tab.dock(false);
    for (const job of this.jobs.values()) if (job.tab === tab) job.end({ ok: false, error: this.tabs.size ? '这个标签已关闭' : '浏览器已关闭' });
    if (!this.tabs.size) this.trusted.clear();
    tab.close();
    this.changed();
  }

  /** 整个关掉。登录数据留着，写进硬盘。 */
  async shut(mine) {
    for (const tab of [...this.tabs.values()]) this.gone(tab);
    for (const job of this.jobs.values()) if (job !== mine) job.end({ ok: false, error: '浏览器已关闭' });
    for (const { done } of this.asking.values()) done(null);
    this.asking.clear();
    this.halo.set({ on: false });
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
    const finished = new Promise(done => item.once('done', (_e, how) => done(how)));        // 停住也拦不住小文件：等用户答的时候它就下完了
    item.setSavePath(part);
    item.pause();
    this.ask({ kind: 'download', url, text: name, size: item.getTotalBytes(), folder: this.downloads }, tab).then(async to => {
      const drop = () => rm(part, { force: true, maxRetries: 5, retryDelay: 100 }).catch(() => {});
      if (!to) {
        item.cancel();                  // 已经下完了的，取消它不会替我们删
        tab?.note('warn', `下载已拦下: ${name}`);
        await finished;
        // 「取消了」说得比内核收尾早，这时删掉的文件它可能随后又写出来（机器忙的时候撞上过）：过一会儿再各删一遍
        for (const ms of [0, 300, 1500]) { await wait(ms); await drop(); }
        return;
      }
      item.resume();
      // 临时目录和要存的地方不在一个盘上：改名不行，得抄过去
      const ok = await finished === 'completed' && await rename(part, to).catch(() => copyFile(part, to)).then(() => true, () => false);
      // 写上「网上下来的」：双击可执行文件时 Windows 自己会提醒。不是 NTFS 的盘写不了，就算了
      if (ok) await writeFile(`${to}:Zone.Identifier`, '[ZoneTransfer]\r\nZoneId=3\r\n').catch(() => {});
      await drop();
      this.tell({ saved: [to, ok] });
    });
  }

  // ── 露在哪 ──

  /** 只有一个标签露着，或者都不露。box：露出来的那块在窗口里的位置；page：整个网页在那块里的位置，比它大的裁掉、不重排；
      room：给网页留的地方多大（手机版的网页只占中间一块）；tools：停靠的开发者工具在窗口里的位置；glow：柔光画在哪一圈；under：弹窗、菜单正盖着这一块，网页要收起来。 */
  put(place) {
    const was = this.tabs.get(this.place?.tab), tab = this.tabs.get(place?.tab), under = !!this.place?.under;
    const had = was && (was !== tab || place.under) && was.focused();
    this.place = tab ? place : null;
    if (tab) { const [width, height] = place.room ?? place.page.slice(2); tab.room = this.size = { width, height }; }
    if (was && was !== tab) this.lay(was);
    if (tab) this.lay(tab);
    if (had) this.focused?.(was, false);
    if (tab && place.under) this.freeze(tab);
    else this.thaw(was !== tab || !under);
    this.changed();
  }

  /** 被盖住、收起来了：把它刚才的样子截下来垫着，那块不至于空着。**先收再截**，弹窗一刻也不等它；藏着、弹着框都截得到（实测十几毫秒）。 */
  async freeze(tab) {
    const n = ++this.stills, shoot = async web => {
      const image = web && !web.isDestroyed() ? await Promise.race([web.capturePage().catch(() => null), wait(1000)]) : null;
      return image && !image.isEmpty() ? `data:image/jpeg;base64,${image.toJPEG(85).toString('base64')}` : '';
    };
    const got = await Promise.all([shoot(tab.web), shoot(tab.tools?.webContents)]);
    if (n !== this.stills || !this.place?.under) return;
    this.frozen = true;
    this.still(...got, tab.view.getBounds().width);
  }

  /** 网页回来了：等它真画出来再撤，不然闪一下。换了标签的马上撤。 */
  thaw(now) {
    const n = ++this.stills;
    if (this.frozen) setTimeout(() => { if (n === this.stills) { this.frozen = false; this.still('', '', 0); } }, now ? 0 : 200);
  }

  /** 网页该多大：给它留的地方有多大就多大，手机版的不超过一块手机屏。 */
  sized(tab, { width, height } = tab.room) { return { width: Math.min(width, tab.phone?.width ?? Infinity), height: Math.min(height, tab.phone?.height ?? Infinity) }; }

  /** 换了手机版、换回来：当时就改成那么大，不等后台重新摆——网页一加载就看自己多宽；面板没开着、没有面板（-p）的也没人来摆。 */
  suit(tab) {
    tab.view.setBounds({ ...tab.view.getBounds(), ...this.sized(tab) });
    if (tab.in === this.spare) this.spare.setContentSize(...Object.values(this.sized(tab)));
  }

  /** 把一个网页摆到它这会儿该在的地方。露着的在灵犀的窗口里；没露着、叫醒了干活的挪到屏幕外面的一个小窗口里，做完再挪回来；
      其余的藏着。不挪不行：没有人把它的画面画出来，内核过一两帧就不再给它帧，靠帧来画的网页（动画、画布小游戏）会卡住，
      只是藏着、窗口收在托盘里都这样（实测）。 */
  lay(tab) {
    if (this.win.isDestroyed()) return;
    const away = tab.up && !this.seen(tab), to = away ? this.outside() : this.win, spot = this.place?.tab === tab.id ? this.place : null, open = !!spot && !spot.under;
    if (tab.in !== to) {
      tab.in?.contentView.removeChildView(tab.box);
      to.contentView.addChildView(tab.box);
      tab.in = to;
      tab.drawn = false;                // 换了窗口，要重新画过才收得到点击
    }
    const rect = ([x, y, width, height]) => ({ x, y, width, height }), { width, height } = this.sized(tab, spot ? { width: spot.page[2], height: spot.page[3] } : tab.view.getBounds());
    if (away) { tab.view.setBounds({ x: 0, y: 0, width, height }); tab.box.setBounds({ x: 0, y: 0, width, height }); this.spare.setContentSize(width, height); }
    else if (spot) { tab.view.setBounds({ ...rect(spot.page), width, height }); tab.box.setBounds(rect(spot.box)); }
    tab.refit();
    tab.box.setVisible(away || open);
    if (tab.tools) {
      if (spot?.tools) tab.tools.setBounds(rect(spot.tools));
      tab.tools.setVisible(open && !!spot.tools);
    }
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

  /** 用户看得见：露在面板里，没被盖着，窗口也开着。 */
  seen(tab) { return !!tab && this.place?.tab === tab.id && !this.place.under && this.win.isVisible() && !this.win.isMinimized(); }

  /** 键盘在哪个网页里没有。 */
  hasFocus() { return [...this.tabs.values()].some(t => t.focused()); }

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
      crashed: !!t.failed?.crashed, going: t.going, cert: t.cert, back: t.web.navigationHistory.canGoBack(), forward: t.web.navigationHistory.canGoForward(), phone: !!t.phone,
    }));
    this.halo.follow(this.place?.tab === this.beamed && this.seen(this.tabs.get(this.beamed)) ? this.place.glow : null);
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

/** 每个动作一个函数，名字和 shell_engine.py 送来的一样；this 是 Browser。 */
const OPS = {
  async open({ url, phone }, job) {
    if (!topOk(url)) return { ok: false, error: '只能打开 http / https 的网址' };
    if (phone !== undefined && !!phone !== !!this.tab.phone) await this.tab.setPhone(phone);         // 没说就照它现在的样子
    this.modelAt = this.tab.activeAt = 0;       // 刚才点的是上一页：新页面一上来就弹的窗口不能算到它头上
    return this.tab.open(url, job);
  },
  js({ code }) { return this.tab.ask(this.tab.frame(), 'js', { code }); },
  async lx({ method, args, frame }) {
    const given = ['snapshot', 'find', 'describeAt'].includes(method) ? { ...args, __seed: this.seed } : args ?? {}, tab = this.tab;
    const got = await tab.lx(method, given, frame);
    // 滚到元素、聚焦带出来的动画（「滚到可见才淡入」这种）要画过一帧才开始。工具接着就要记「动作前的样子」，不等的话会把它算成
    // 点击的效果，报出假的变化。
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
