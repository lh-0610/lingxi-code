/** 灵犀的外壳：开窗口、起后台、在两边传话。规则都不在这里——能不能放行、点了算不算由后台定（src/control）。

    界面页当不可信的看：它里面有模型写的字。沙箱、隔离、不许跳走、不许开窗、不许联网（page.js），传回来的只当「点了哪个」，
    原样包一层交给后台，绝不拆开当外壳自己的话。 */
const { app, BaseWindow, BrowserWindow, clipboard, dialog, ipcMain, protocol, screen, session, shell } = require('electron');
const { existsSync } = require('node:fs');
const { randomBytes } = require('node:crypto');
const { join, normalize } = require('node:path');
const { SCHEME, pageHtml, plainPage, closeOff } = require('./page');
const { Backend } = require('./backend');
const { SideBrowser } = require('./browser');

const opts = JSON.parse(process.env.LX_SHELL || '{}');       // scripts/run_shell.py 给的
delete process.env.LX_SHELL;
const root = opts.root ?? join(__dirname, '..');
const t0 = process.getCreationTime();

// quiet：自动检查用。窗口放在所有屏幕外面、不进任务栏、不要焦点、不碰剪贴板、不开选文件的对话框（用 picks 里备好的）、出错也不弹框——用户多半正用着这台电脑
if (opts.quiet) process.on('uncaughtException', e => { console.error(e); app.exit(70); });
if (opts.userData) app.setPath('userData', opts.userData);
app.enableSandbox();
// 窗口被别的窗口盖住时别停画：灵犀在后台操作侧栏浏览器，页面停画就收不到点击（实测）。最小化照旧停
app.commandLine.appendSwitch('disable-features', 'CalculateNativeWinOcclusion');
app.setAppUserModelId('lingxi.ai.desktop.shell');
protocol.registerSchemesAsPrivileged([{ scheme: SCHEME, privileges: { standard: true, secure: true } }]);
if (!app.requestSingleInstanceLock()) app.exit(0);

let win, backend, page = '', html = '', leaving = false;
let offered = [];                       // 说明页上露着哪几个按钮；对话页面上一个都不认
const marks = {};                       // 启动到哪一步了（毫秒，从进程创建算起）
const mark = name => { marks[name] ??= Math.round(Date.now() - t0); };
const address = () => `${SCHEME}://app/?n=${page}`;

function show(newPage, content, buttons = []) {
  page = newPage;
  offered = buttons;
  html = content;
  if (win && !win.isDestroyed()) win.loadURL(address()).catch(() => {});      // 被下一次加载顶掉时会报「中断」，不算事
}
const freshId = () => randomBytes(8).toString('hex');
const say = (text, ms = 2500) => { if (!win.isDestroyed()) win.webContents.send('toast', text, ms); };

/** 界面归外壳自己画的时候（后台没了、页面反复崩）：换成一页说明，和后台、旧页面都不再有关系。 */
const explain = (title, text, buttons) => show(freshId(), plainPage(title, text, buttons), buttons.map(([name]) => name));

// ── 后台说的 ──
const HEARD = {
  load: id => show(id, pageHtml(root)),
  paint: (color, { ink }) => {
    win.setBackgroundColor(color);
    win.setTitleBarOverlay({ color: '#00000000', symbolColor: ink, height: 55 });
  },
  toast: (text, { ms }) => say(text, ms),
  blocked: name => say(`原型里还没有「${name}」，按取消处理`, 3500),
  clip: text => { if (opts.quiet) marks.clip = text; else clipboard.writeText(text); },
  front: () => { if (!opts.quiet) { if (win.isMinimized()) win.restore(); win.show(); } },
  open: target => {
    if (opts.quiet) marks.open = target;
    else if (/^https?:\/\//i.test(target)) shell.openExternal(target);
    else if (existsSync(target)) shell.openPath(target);
  },
  pick: request => pick(request),
  browse: () => browse('https://www.bilibili.com/'),
  lost: why => explain('对话页面画不出来了', `${why}。等着你确认的操作都已经按「没同意」处理。`, [['reload', '重新加载'], ['quit', '退出']]),
  refused: why => explain('没能打开', why, [['quit', '退出']]),
};

/** 选文件、选文件夹、另存为：系统的对话框（只认反斜杠的路径）。选了哪些只从这里交给后台，不经过页面。没选、出错都是空的。 */
const picks = opts.picks ?? [], asked = marks.asked = [];
async function pick({ id, what, title, at, filters }) {
  const given = { title: title || undefined, defaultPath: at ? normalize(at) : undefined, filters: filters.length ? filters : undefined };
  const from = backend;
  let paths = [];
  try {
    if (opts.quiet) { asked.push({ what, ...given }); paths = picks.shift() ?? []; }
    else if (what === 'save') paths = [(await dialog.showSaveDialog(win, given)).filePath].filter(Boolean);
    else paths = (await dialog.showOpenDialog(win, { ...given, properties: [what === 'folder' ? 'openDirectory' : 'openFile', ...(what === 'opens' ? ['multiSelections'] : [])] })).filePaths;
  } catch (e) { console.error(e); }
  from.tell({ picked: id, paths });      // 开着的时候后台换过一个的话，这句是说给原来那个的，没人听了
}

/** 试用侧栏浏览器：原型里先单独开一个窗口。不盖在界面上——盖住了确认卡，看不见的卡就可能收着键盘。 */
let site;
function browse(url) {
  if (site && !site.win.isDestroyed()) return site.win.focus();
  const own = new BaseWindow({ width: 1150, height: 780, title: '侧栏浏览器（原型）', icon: join(root, 'icon.ico'), show: !opts.quiet, skipTaskbar: !!opts.quiet });
  own.setMenu(null);
  site = new SideBrowser(own, root, { opened: next => site.open(next).catch(() => {}) });
  const fill = () => { const { width, height } = own.getContentBounds(); site.show({ x: 0, y: 0, width, height }); };
  own.on('resize', fill);
  own.on('closed', () => site.close());
  fill();
  site.open(url).catch(() => {});
}

function heard(line) {
  // 一批操作可能有几 MB：不拆开，掐头去尾原样递给页面
  const tail = `,"n":"${page}"}`;
  if (line.subarray(0, 7).toString() === '{"ops":') {
    if (line.subarray(-tail.length).toString() === tail) { mark('ops'); win.webContents.send('ops', line.toString('utf8', 7, line.length - tail.length)); }
    return;                             // 给上一页的：不要了
  }
  const words = JSON.parse(line);
  for (const [name, act] of Object.entries(HEARD)) if (name in words) act(words[name], words);
}

function start() {
  mark('spawn');
  const env = { ...process.env };
  delete env.ELECTRON_RUN_AS_NODE;
  const { width, height } = win.getContentBounds();
  const id = freshId();
  backend = new Backend({
    python: opts.python ?? 'python', root, logs: opts.logs ?? join(app.getPath('userData'), 'logs'), env,
    args: ['--page', id, '--scale', String(screen.getDisplayMatching(win.getBounds()).scaleFactor), '--size', String(width), String(height), ...(opts.quiet ? ['--quiet'] : [])],
  }, {
    line: heard,
    gone: why => { if (!leaving) explain('后台进程没了', `${why}。没做完的事都停了，等着你确认的操作一律没有执行。`, [['restart', '重新启动'], ['quit', '退出']]); },
  });
  show(id, pageHtml(root));             // 不等后台：页面先加载，它说的话在管道里排着
}

const DO = { restart: () => start(), reload: () => backend.tell({ reload: true }), quit: () => win.close() };

// ── 页面说的 ──
const ours = event => event.sender === win?.webContents && event.senderFrame === win.webContents.mainFrame;
ipcMain.on('lx', (event, id, raw) => {
  if (!ours(event) || id !== page || typeof raw !== 'string') return;
  if (raw.startsWith('{"t":"ready"')) mark('ready');
  backend.tell({ n: id, post: raw });   // 整条当一个字符串包起来：里面写什么都变不成外壳自己的话
});
ipcMain.on('drop', (event, id, paths) => { if (ours(event) && id === page) backend.tell({ drop: paths.map(String) }); });

function open() {
  const ui = session.fromPartition('lx-ui');      // 不带 persist：不落盘，和侧栏浏览器的分开
  closeOff(ui, () => html);
  const place = opts.quiet ? { x: Math.min(...screen.getAllDisplays().map(d => d.bounds.x)) - 5000, y: 0, skipTaskbar: true } : {};
  win = new BrowserWindow({
    width: 1200, height: 820, minWidth: 600, minHeight: 400, ...opts.window, ...place, show: false, title: '灵犀', icon: join(root, 'icon.ico'),
    titleBarStyle: 'hidden', titleBarOverlay: { color: '#00000000', height: 55 }, backgroundColor: '#f7f8fb',
    webPreferences: {
      preload: join(__dirname, 'preload.js'), session: ui, sandbox: true, contextIsolation: true, nodeIntegration: false,
      webviewTag: false, navigateOnDragDrop: false, spellcheck: false, devTools: !!opts.devTools,
    },
  });
  mark('window');
  win.removeMenu();
  win.once('ready-to-show', () => { mark('shown'); if (opts.quiet) win.showInactive(); else win.show(); });
  const size = () => { const { width, height } = win.getContentBounds(); if (!win.isMinimized()) backend.tell({ size: [width, height] }); };
  win.on('resize', size);

  const web = win.webContents;
  const stay = event => {
    event.preventDefault();
    const name = event.url.match(/^lx:\/\/app\/do\/(\w+)$/)?.[1];
    if (offered.includes(name)) DO[name]();
  };
  web.on('will-navigate', stay);
  web.on('will-frame-navigate', e => { if (!e.isMainFrame) e.preventDefault(); });
  web.on('will-redirect', e => e.preventDefault());
  web.on('will-attach-webview', e => e.preventDefault());
  web.setWindowOpenHandler(() => ({ action: 'deny' }));
  // about:blank 不问 will-navigate 就跳过去了（实测，Qt 那边也这样）：当页面没了处理，重新加载、重画
  web.on('did-navigate', (_event, url) => { if (url !== address()) lost('页面被换掉了'); });
  web.on('did-finish-load', () => mark('loaded'));
  // 空白处拖窗口：能点的都不算。改写在这里，不改网页的样式——Qt 那版不认这个。弹窗开着时顶上空白处照样能拖；
  // 菜单开着时哪儿都不能拖，点一下是收起它
  web.on('dom-ready', () => web.insertCSS(`
    #top, #side { -webkit-app-region: drag } #top :is(button, a, input, [role]), #side > :not(.brand), #file, #task, #popups .pscrim > *, #popups .pback { -webkit-app-region: no-drag }`));
  const lost = why => {
    if (leaving) return;
    if (backend.gone) explain('页面没了', why, [['restart', '重新启动'], ['quit', '退出']]);
    else backend.tell({ gone: why, n: page });
  };
  web.on('render-process-gone', (_event, { reason, exitCode }) => lost(`${reason}，代码 ${exitCode}`));

  // 关窗口就是退出：先收起来，等后台按没同意处理、收掉子进程
  win.on('close', event => {
    if (leaving) return;
    event.preventDefault();
    leaving = true;
    win.hide();
    backend.tell({ quit: true });
    backend.end().then(() => app.quit());
  });
}

app.on('second-instance', () => HEARD.front());
app.on('window-all-closed', () => app.quit());
app.whenReady().then(() => {
  mark('app');
  open();
  start();
  // 只给自动检查用（scripts/run_shell.py --drive）：从标准输入听命令
  if (opts.drive) require('./drive')({ win, marks, DO, picks, mark, backend: () => backend, page: () => page });
});
