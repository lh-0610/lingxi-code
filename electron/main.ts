/** 灵犀的外壳：开窗口、起后台、在两边传话。规则都不在这里——能不能放行、点了算不算由后台定（src/control）。

    界面页当不可信的看：它里面有模型写的字。沙箱、隔离、不许跳走、不许开窗、不许联网（page.ts），传回来的只当「点了哪个」，
    原样包一层交给后台，绝不拆开当外壳自己的话。

    点 × 先问收进托盘还是退出（可以记住）；真的退出、重启走 wantOut：后台说能走才走，后台没了就直接走，没反应、页面画不出来就用系统的框问（outside.ts）。 */
import {
  app, BrowserWindow, clipboard, dialog, ipcMain, protocol, screen, session, shell, type FileFilter, type IpcMainEvent, type WebContentsWillNavigateEventParams, type Event,
} from 'electron';
import { existsSync } from 'node:fs';
import { randomBytes } from 'node:crypto';
import { join, normalize } from 'node:path';
import { SCHEME, pageHtml, plainPage, closeOff, type Button } from './page';
import { Backend } from './backend';
import { Browser, type SiteWords } from './browser';
import type { Tab } from './browser_tab';
import { Outside } from './outside';
import * as paper from './print';
import * as film from './frames';
import * as place from './place';
import type { FramesRequest, PrintRequest, Rect } from './types';
import { where } from './where';

const opts = where(), { root } = opts;
const t0 = process.getCreationTime()!;

// quiet：自动检查用。窗口放在所有屏幕外面、不进任务栏、不要焦点、不碰剪贴板、不开选文件的对话框（用 picks 里备好的）、出错也不弹框，
// 托盘、气泡、闪任务栏、系统的确认框一样也不真做（outside.ts）——用户多半正用着这台电脑
if (opts.quiet) process.on('uncaughtException', e => { console.error(e); app.exit(70); });
// 打好的包不给人从外面接调试口：接上了就能替用户点「允许」。--inspect 那类在 exe 里关掉了（installer/build_shell.py）
if (app.isPackaged && process.argv.some(a => /^--?remote-debugging/i.test(a))) app.exit(64);
if (opts.userData) app.setPath('userData', opts.userData);
app.enableSandbox();
// 窗口被别的窗口盖住时别停画：灵犀在后台操作侧栏浏览器，页面停画就收不到点击（实测）。最小化照旧停
app.commandLine.appendSwitch('disable-features', 'CalculateNativeWinOcclusion');
app.setAppUserModelId('lingxi.ai.desktop.shell');
protocol.registerSchemesAsPrivileged([{ scheme: SCHEME, privileges: { standard: true, secure: true } }]);
if (!app.requestSingleInstanceLock()) app.exit(0);

const ANSWER_MS = opts.answerMs ?? 4000;                      // 点了退出，后台多久没回话就当它卡住了
const PLACE = join(app.getPath('userData'), 'window.json'), LOOK = join(app.getPath('userData'), 'look.json');
const MIN = { width: 600, height: 400 };

let win: BrowserWindow, backend: Backend, page = '', html = '';
let site: Browser;                               // 侧栏浏览器（browser.ts）
let look = place.loadLook(LOOK);         // 上次的颜色，启动画面用
let leaving = false;                    // 正等后台收拾：退出或者重启
let then: (() => void) | null = null;                        // 等它收拾完做什么
let over = false;                       // 都收拾完了，窗口可以真关
let refused = false;                    // 后台说没能打开：它随后就退，那一页别换成「后台没了」
let waiting: ReturnType<typeof setTimeout> | null = null, wish = '';          // 点了退出（或者重启），在等后台回话
let closing: ReturnType<typeof setTimeout> | null = null;                     // 点了 ×，在等后台回话
let box: AbortController | null = null;                         // 系统的确认框开着
let out: Outside;                                // 托盘、气泡这些窗口外面的
let offered: string[] = [];                       // 说明页上露着哪几个按钮；对话页面上一个都不认
const marks: Record<string, any> = {};                       // 启动到哪一步了（毫秒，从进程创建算起）
const mark = (name: string) => { marks[name] ??= Math.round(Date.now() - t0); };
const address = () => `${SCHEME}://app/?n=${page}`;

function show(newPage: string, content: string, buttons: string[] = []) {
  page = newPage;
  offered = buttons;
  html = content;
  if (win && !win.isDestroyed()) win.loadURL(address()).catch(() => {});      // 被下一次加载顶掉时会报「中断」，不算事
}
const freshId = () => randomBytes(8).toString('hex');
/** 底下弹一句话。侧栏的网页画在界面上面，会盖住它：停靠着就在剩下的那截里居中，放大了就挪到顶栏上。 */
const say = (text: string, ms = 2500) => {
  if (win.isDestroyed()) return;
  const left = site?.place?.box[0] ?? win.getContentBounds().width;
  win.webContents.send('toast', text, ms, left > 500 ? { left: left / 2, bottom: 150, width: left - 24 } : { top: 10 });
};

/** 界面归外壳自己画的时候（后台没了、页面反复崩、正在重启）：换成一页说明，和后台、旧页面都不再有关系。 */
const explain = (title: string, text: string, buttons: Button[]) => show(freshId(), plainPage(title, text, buttons), buttons.map(([name]) => name));

const BUTTON = 46;                               // 系统画的窗口按钮多高：宽是系统定的 46，一样高，指着「关闭」时那块红是方的。顶栏照着它定高（header.css），改了要一起改

// ── 后台说的 ──
interface Pick { id: number; what: string; title?: string; at?: string; filters: FileFilter[] }
const HEARD: Record<string, (what: any, words: any) => void> = {
  load: (id: string) => show(id, pageHtml(root, look)),
  paint: (color: string, { ink }: { ink: string }) => {
    win.setBackgroundColor(color);
    win.setTitleBarOverlay({ color: '#00000000', symbolColor: ink, height: BUTTON });
    if (color !== look.back || ink !== look.ink) place.saveLook(LOOK, look = { back: color, ink });
  },
  toast: (text: string, { ms }: { ms?: number }) => say(text, ms),
  blocked: (name: string) => say(`原型里还没有「${name}」，按取消处理`, 3500),
  clip: (text: string) => { if (opts.quiet) marks.clip = text; else clipboard.writeText(text); },
  front: () => reveal(),
  // 来了弹窗，或者来了要点的卡、而确认的通知关着：收在托盘里就露出来，最小化的只闪一下
  emerge: () => { marks.emerge = (marks.emerge ?? 0) + 1; if (win.isMinimized()) out.flash(win, true); else if (!opts.stay) reveal(); },
  // 后台按它知道的判过一遍「在不在最前」；这会儿正好切回来了就不弹
  notify: ([title, text]: [string, string]) => { if (!inFront()) { out.balloon(title, text, () => { reveal(); backend.tell({ noticed: true }); }); out.flash(win, true); } },
  closes: how => out.closes(how),
  waiting: (on: boolean) => out.waits(on && !shows()),
  out: (verdict: string, { how, title, text, yes }: { how: string; title?: string; text?: string; yes?: string }) => {
    clearTimeout(closing!);              // 点 × 有了回话。选了退出、记住了退出，回的是 quit 那种
    closing = null;
    if (how === 'close') { if (verdict === 'tuck') tuck(); return; }
    clearTimeout(waiting!);
    waiting = null;
    dropBox();                          // 刚才以为它卡住了，其实只是慢
    if (verdict === 'outside') askOutside(how, title, text, yes);
    else if (verdict === 'go') go(how);
  },
  open: (target: string) => {
    if (opts.quiet) marks.open = target;
    else if (/^https?:\/\//i.test(target)) shell.openExternal(target);
    else if (existsSync(target)) shell.openPath(target);
  },
  pick: (request: Pick) => pick(request),
  print: (request: PrintRequest) => { const from = backend; paper.print(request).then(got => from.tell({ printed: request.id, ...got })); },
  frames: (request: FramesRequest) => { const from = backend; film.frames(request).then(got => from.tell({ printed: request.id, ...got })); },
  unprint: (id: number) => { paper.stop(id); film.stop(id); },
  site: (words: SiteWords) => site.hear(words),
  lost: (why: string) => {
    explain('对话页面画不出来了', `${why}。等着你确认的操作都已经按「没同意」处理。`, [['reload', '重新加载'], ['quit', '退出']]);
    trouble('灵犀的对话页面画不出来了', '等着你确认的操作都已经按「没同意」处理。点这里看看。');
  },
  // came：那一个已经把窗口拿出来了，这边不用再说
  refused: (why: string, { came }: { came?: boolean }) => { refused = true; if (came) leave(); else explain('没能打开', why, [['restart', '再试一次'], ['quit', '退出']]); },
};

// ── 窗口露着没有 ──
let pretend = false, stood = '';        // pretend：自动检查时窗口拿不到焦点，要当它在最前就由检查说
const shows = () => win.isVisible() && !win.isMinimized();
const inFront = () => shows() && (opts.quiet ? pretend : win.isFocused());

/** 变了就告诉后台：藏着时等你点的卡一直等、点击不算，不在最前才弹通知。页面发来的每一条前面也核对一遍，漏听了哪个事件也不会一直错着。 */
function stand(anyway = false) {
  const now = [shows(), inFront()], said = JSON.stringify(now);
  if (now[1]) out.flash(win, false);
  if (now[0]) out.waits(false);
  if (said === stood && !anyway) return;
  stood = said;
  backend?.tell({ stand: now });
  site.changed();                       // 窗口藏着，网页也就不算露着
}

/** 把窗口拿到眼前。收起来之前是最大化的还是最大化。 */
function reveal() {
  if (win.isMinimized()) win.restore();
  if (opts.quiet) win.showInactive(); else win.show();
}

/** 收着的时候出了事：右下角说一声，不看通知设置——这不是哪个对话的事，不说就没人知道。 */
function trouble(title: string, text: string) {
  if (inFront()) return;
  out.balloon(title, text, reveal);
  out.flash(win, true);
}

// ── 退出、重启 ──
const bye = () => { over = true; app.quit(); };
const begin = () => { leaving = false; out.open(); start(); };

/** 收进托盘：对话、命令、等你确认的都原样留着。 */
function tuck() {
  keepPlace();
  win.hide();
}

/** 真的走：窗口、托盘马上收起；后台按没同意处理、收掉子进程，都完了再退。 */
function leave() {
  keepPlace();
  win.hide();
  out.close();
  site.shut();
  wrapUp(bye);
}

/** 重启：等旧的后台收拾完、让出这份数据，再起新的。没等就起会被它当成「已经有一个」。 */
function restart() {
  site.shut();
  explain('正在重新启动', '等刚才的收拾完，马上就好。', []);
  wrapUp(begin);
}

function wrapUp(next: () => void) {
  then = next;
  if (leaving) return;
  leaving = true;
  clearTimeout(waiting!);
  clearTimeout(closing!);
  waiting = closing = null;
  dropBox();
  backend.tell({ quit: true });
  backend.end().then(() => site.keep()).then(() => then!());      // 网站的登录数据写完再走
}

const go = (how?: string) => (how === 'restart' ? restart() : leave());

/** 用户要退出（托盘、说明页上的按钮，或者没有托盘时关窗口）、要重启。连点只是再问一遍，不算确定。 */
function wantOut(how = 'quit') {
  if (leaving || refused || backend.gone || !backend.up) return go(how);      // 没有在跑的：后台没了、没能打开、还没起来，或者已经在收拾
  if (box) return;
  wish = how;
  backend.tell({ out: how });
  waiting ??= setTimeout(() => { waiting = null; askOutside(how); }, ANSWER_MS);
}

/** 收掉开着的系统的框，当没答过。 */
function dropBox() {
  box?.abort();
  box = null;
}

/** 页面和后台都指望不上时，用系统的框问。点了才走；没点就什么都不变。 */
async function askOutside(how: string, title = '灵犀没有反应，仍然退出？', text = '不知道还有没有任务在跑。退出会中断它们，等着你确认的操作一律不会执行。', yes = '仍然退出') {
  if (box || leaving) return;
  const mine = box = new AbortController();
  const sure = await out.ask({ title, text, yes, signal: mine.signal });
  if (box !== mine) return;             // 已经收掉了
  box = null;
  if (sure && !leaving) go(how);
}

/** 选文件、选文件夹、另存为：系统的对话框（只认反斜杠的路径）。选了哪些只从这里交给后台，不经过页面。没选、出错都是空的。 */
const picks = opts.picks ?? [], asked: object[] = marks.asked = [];
async function pick({ id, what, title, at, filters }: Pick) {
  const given = { title: title || undefined, defaultPath: at ? normalize(at) : undefined, filters: filters.length ? filters : undefined };
  const from = backend;
  let paths: string[] = [];
  try {
    if (opts.quiet) { asked.push({ what, ...given }); paths = picks.shift() ?? []; }
    else if (what === 'save') paths = [(await dialog.showSaveDialog(win, given)).filePath].filter(Boolean);
    else paths = (await dialog.showOpenDialog(win, { ...given, properties: [what === 'folder' ? 'openDirectory' : 'openFile', ...(what === 'opens' ? ['multiSelections' as const] : [])] })).filePaths;
  } catch (e) { console.error(e); }
  from.tell({ picked: id, paths });      // 开着的时候后台换过一个的话，这句是说给原来那个的，没人听了
}

// ── 键盘在网页里还是在界面上 ──
const TYPING_MS = 2000;                 // 停手这么久才算不打字了（同 web/src/popup/keyboard.ts）
let siteKeyAt = 0, handing: ReturnType<typeof setTimeout> | undefined;

/** 键盘进了网页、在网页里按了键：界面上的确认卡不再接快捷键，刚来的弹窗也先不拿键盘。
    正拿着键盘的网页被收起来（弹窗盖上来、标签关了）：等用户停手了才把键盘给界面，正打着的字落不到弹窗、确认卡上。 */
function siteFocus(tab: Tab, on: boolean) {
  if (on) {
    if (!tab.web.isFocused()) return;     // 灵犀按的键，键盘其实不在它那儿
    siteKeyAt = Date.now();
    clearTimeout(handing);
    win.webContents.send('elsewhere');
    backend.tell({ site: { focus: true } });
    return;
  }
  clearTimeout(handing);
  handing = setTimeout(() => { if (win.isFocused() && !site.hasFocus()) win.webContents.focus(); }, Math.max(0, siteKeyAt + TYPING_MS - Date.now()));
}

function heard(line: Buffer) {
  backend.up = true;
  // 一批操作可能有几 MB：不拆开，掐头去尾原样递给页面
  const tail = `,"n":"${page}"}`;
  if (line.subarray(0, 7).toString() === '{"ops":') {
    if (line.subarray(-tail.length).toString() === tail) { mark('ops'); win.webContents.send('ops', line.toString('utf8', 7, line.length - tail.length)); }
    return;                             // 给上一页的：不要了
  }
  const words = JSON.parse(line as unknown as string);
  for (const [name, act] of Object.entries(HEARD)) if (name in words) act(words[name], words);
}

function start() {
  mark('spawn');
  refused = false;
  site.heard = 0;                       // 新的后台从头数
  out.tip();
  const env = { ...process.env };
  delete env.ELECTRON_RUN_AS_NODE;
  const { width, height } = win.getContentBounds();
  const id = freshId();
  backend = new Backend({
    command: opts.backend, home: opts.home, logs: opts.logs ?? join(app.getPath('userData'), 'logs'), env,
    args: ['--page', id, '--scale', String(screen.getDisplayMatching(win.getBounds()).scaleFactor), '--size', String(width), String(height), ...(opts.quiet ? ['--quiet'] : [])],
  }, {
    line: heard,
    gone: why => {
      paper.stopAll();
      film.stopAll();
      site.shut();                      // 网页跟着后台一起收掉：没人管得着它了
      if (leaving || refused) return;
      if (waiting) return go(wish);      // 正等它回话：没有什么可问的了
      explain('后台进程没了', `${why}。没做完的事都停了，等着你确认的操作一律没有执行。`, [['restart', '重新启动'], ['quit', '退出']]);
      out.waiting = false;
      out.tip('灵犀的后台停了（点击查看）');
      trouble('灵犀的后台停了', '没做完的事都停了，等着你确认的操作一律没有执行。点这里看看。');
    },
  });
  stand(true);
  show(id, pageHtml(root, look));             // 不等后台：页面先加载，它说的话在管道里排着
}

const DO: Record<string, () => void> = { restart, reload: () => backend.tell({ reload: true }), quit: () => wantOut() };

// ── 页面说的 ──
const ours = (event: IpcMainEvent) => event.sender === win?.webContents && event.senderFrame === win.webContents.mainFrame;
ipcMain.on('lx', (event, id, raw) => {
  if (!ours(event) || id !== page || typeof raw !== 'string') return;
  if (raw.startsWith('{"t":"ready"')) mark('ready');
  stand();
  backend.tell({ n: id, post: raw });   // 整条当一个字符串包起来：里面写什么都变不成外壳自己的话
});
ipcMain.on('drop', (event, id, paths) => { if (ours(event) && id === page) backend.tell({ drop: paths.map(String) }); });

// 上次摆在哪。自动检查时照样算，只是整个挪到所有屏幕外面去（aside），存的时候再挪回来
const aside = () => (opts.quiet ? Math.min(...screen.getAllDisplays().map(d => d.bounds.x)) - 8000 : 0);
let shift = 0, settling: ReturnType<typeof setTimeout> | undefined, wide = false;  // wide：是不是最大化。最小化的时候系统说「不是」，要记着之前的
let untouched: { put: Rect; seen: Rect } | undefined;                          // untouched：刚摆好时系统报的样子，和要的差一两个像素（缩放取整）
function keepPlace() {
  clearTimeout(settling);
  const now = win.getNormalBounds(), { x, y, width, height } = place.same(now, untouched?.seen) ? untouched!.put : now;
  if (!win.isMinimized()) wide = win.isMaximized();
  place.save(PLACE, { x: x - shift, y, width, height, maximized: wide });
}
const placed = () => { clearTimeout(settling); settling = setTimeout(keepPlace, 1000); };

function open() {
  const ui = session.fromPartition('lx-ui');      // 不带 persist：不落盘，和侧栏浏览器的分开
  closeOff(ui, () => html);
  const last = place.load(PLACE), main = screen.getPrimaryDisplay().workArea;
  const areas = [main, ...screen.getAllDisplays().map(d => d.workArea).filter(a => a.x !== main.x || a.y !== main.y)];
  const at: Partial<Rect> & { width: number; height: number } = { width: 1200, height: 820, ...opts.window, ...place.fit(last, areas, MIN) };
  shift = aside();
  if (opts.quiet) { marks.place = { ...at, maximized: !!last?.maximized }; at.x = (at.x ?? 0) + shift; at.y ??= 0; }
  win = new BrowserWindow({
    ...at, minWidth: MIN.width, minHeight: MIN.height, skipTaskbar: !!opts.quiet, show: false, title: '灵犀', icon: join(root, 'icon.ico'),
    titleBarStyle: 'hidden', titleBarOverlay: { color: '#00000000', symbolColor: look.ink, height: BUTTON }, backgroundColor: look.back,
    webPreferences: {
      preload: join(__dirname, 'preload.js'), session: ui, sandbox: true, contextIsolation: true, nodeIntegration: false,
      webviewTag: false, navigateOnDragDrop: false, spellcheck: false, devTools: !!opts.devTools,
    },
  });
  mark('window');
  win.removeMenu();
  if (at.x !== undefined) {
    win.setBounds(at as Rect);                  // 建的时候按主屏幕的缩放算，落在另一块缩放不同的屏上大小会不对：在那儿再摆一次
    untouched = { put: at as Rect, seen: win.getNormalBounds() };      // 没人动过就照原来的存，不然每开一次就大一圈
  }
  site = new Browser({
    win, muted: !!opts.quiet, quiet: !!opts.quiet, tell: words => backend.tell({ site: words }), focused: siteFocus,
    downloads: opts.quiet ? app.getPath('userData') : app.getPath('downloads'),
    // 垫着的截图直接给界面页：来回都是网站的画面，不经过后台
    still: (...images) => { if (!win.isDestroyed()) win.webContents.send('ops', JSON.stringify([['siteStill', ...images]])); },
  });
  win.once('ready-to-show', () => { mark('shown'); if (leaving) return; if (last?.maximized && !opts.quiet) win.maximize(); reveal(); });
  const size = () => { const { width, height } = win.getContentBounds(); if (!win.isMinimized()) backend.tell({ size: [width, height] }); };
  win.on('resize', size);
  for (const name of ['resize', 'move', 'maximize', 'unmaximize'] as const) win.on(name as 'move', placed);
  win.on('maximize', () => { wide = true; });
  win.on('unmaximize', () => { if (!win.isMinimized()) wide = false; });
  for (const name of ['show', 'hide', 'minimize', 'restore', 'maximize', 'unmaximize', 'focus', 'blur'] as const) win.on(name as 'focus', () => stand());

  const web = win.webContents;
  web.on('focus', () => backend?.tell({ site: { focus: false } }));
  const stay = (event: Event<WebContentsWillNavigateEventParams>) => {
    event.preventDefault();
    const name = event.url.match(/^lx:\/\/app\/do\/(\w+)$/)?.[1];
    if (offered.includes(name!)) DO[name!]!();
  };
  web.on('will-navigate', stay);
  web.on('will-frame-navigate', e => { if (!e.isMainFrame) e.preventDefault(); });
  web.on('will-redirect', e => e.preventDefault());
  web.on('will-attach-webview', e => e.preventDefault());
  web.setWindowOpenHandler(() => ({ action: 'deny' }));
  // about:blank 不问 will-navigate 就跳过去了（实测）：当页面没了处理，重新加载、重画
  web.on('did-navigate', (_event, url) => { if (url !== address()) lost('页面被换掉了'); });
  web.on('did-finish-load', () => mark('loaded'));
  // 空白处拖窗口：能点的都不算。写在这里，不写进网页的样式。弹窗开着时顶上空白处照样能拖；
  // 菜单开着时哪儿都不能拖，点一下是收起它
  web.on('dom-ready', () => web.insertCSS(`
    #top, #side, #boot { -webkit-app-region: drag } #top :is(button, a, input, [role]), #side > :not(.brand), #file, #task, #popups .pscrim > *, #popups .pback { -webkit-app-region: no-drag }`));
  const lost = (why: string) => {
    if (leaving) return;
    if (backend.gone) explain('后台进程没了', '没做完的事都停了，等着你确认的操作一律没有执行。', [['restart', '重新启动'], ['quit', '退出']]);
    else backend.tell({ gone: why, n: page });
  };
  web.on('render-process-gone', (_event, { reason, exitCode }) => lost(`${reason}，代码 ${exitCode}`));

  // 点 ×、Alt+F4：后台来定是问一句、收进托盘还是退出（control/leaving.py）。它没反应、还在加载就收进托盘，什么都不丢。
  // 没有托盘可收、后台已经没了，照退出办
  win.on('close', event => {
    if (over) return;
    event.preventDefault();
    if (leaving ? !out.tray : !out.open() || backend.gone) return wantOut();      // 收起来之前核对图标真在，没有就找不回来了
    if (leaving || refused || !backend.up) return tuck();
    backend.tell({ closing: true });
    closing ??= setTimeout(() => { closing = null; tuck(); }, ANSWER_MS);
  });

  // 关机、注销，或者安装程序要换文件：不拦、不问。这个事件一完 Electron 就当场结束自己（native_window_views_win.cc），异步的来不及，
  // 所以在这儿等：后台按没同意处理、存好、收掉子进程，一般一两秒；系统最多给五秒
  win.on('session-end', () => {
    leaving = true;
    keepPlace();
    site.keep();
    backend.tell({ quit: true });
    const nap = new Int32Array(new SharedArrayBuffer(4)), until = Date.now() + 4000;
    const alive = () => { try { return process.kill(backend.child.pid!, 0); } catch { return false; } };
    while (alive() && Date.now() < until) Atomics.wait(nap, 0, 0, 40);
  });
}

// 又点了一次图标。正在退的话，等旧的收拾完接着开新的
app.on('second-instance', () => {
  marks.again = (marks.again ?? 0) + 1;
  if (leaving && then === bye) restart();
  reveal();
});
app.on('window-all-closed', () => app.quit());
app.whenReady().then(() => {
  mark('app');
  out = new Outside({ icon: join(root, 'icon.ico'), quiet: !!opts.quiet, noTray: !!opts.noTray, answers: opts.answers ?? [] }, { click: () => reveal(), quit: () => wantOut(), ask: () => backend.tell({ ask_again: true }) });
  out.open();
  open();
  start();
  // 只给自动检查用（scripts/run_shell.py --drive）：从标准输入听命令
  if (!opts.drive) return;
  const remote = (require('./drive') as typeof import('./drive')).drive({ win, site, marks, DO, picks, mark, out, leave, wantOut, shows, stand, opts, front: (on: boolean) => { pretend = on; stand(); }, backend: () => backend, page: () => page });
  HEARD.drive = async words => backend.tell({ driven: await remote(words) });      // 和别的话同一条管道：先后不乱
});
