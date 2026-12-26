/** 只有侧栏浏览器的小外壳，给自动检查用（scripts/shell_browser_host.py）：窗口在所有屏幕外面、不要焦点、不出声。
    标准输入一行一条：{ site } 是后台说给浏览器听的；{ id, code } 在主进程里跑一段，回 { id, got }。 */
const { app, BaseWindow, session } = require('electron');
const { read } = require('node:fs');
const { join } = require('node:path');

const opts = JSON.parse(process.env.LX_HOST);
const root = join(__dirname, '..', '..');
const { Browser } = require(join(root, 'electron', 'dist', 'browser.js'));
process.on('uncaughtException', e => { console.error(e); app.exit(70); });
app.setPath('userData', opts.data);
app.enableSandbox();
app.commandLine.appendSwitch('disable-features', 'CalculateNativeWinOcclusion');
app.commandLine.appendSwitch('mute-audio');
app.commandLine.appendSwitch('force-device-scale-factor', String(opts.scale ?? 1));
const say = words => process.stdout.write(`${JSON.stringify(words)}\n`);

app.on('window-all-closed', () => {});
app.whenReady().then(() => {
  const win = new BaseWindow({ x: -20000, y: 0, width: 1000, height: 900, show: false, frame: false, skipTaskbar: true, focusable: false });
  win.showInactive();
  const focus = [];
  const browser = new Browser({ win, tell: words => say({ site: words }), focused: (tab, on) => focus.push([tab.id, on]) });
  global.host = { browser, win };
  for (const name of ['show', 'hide', 'minimize', 'restore']) win.on(name, () => browser.changed());
  const run = async line => {
    const words = JSON.parse(line);
    if (words.site) return browser.hear(words.site);
    let answer;
    try { answer = { id: words.id, got: await new Function('browser', 'win', 'session', 'app', 'focus', 'require', `return (async () => { ${words.code} })()`)(browser, win, session, app, focus, require) ?? null }; } catch (e) { answer = { id: words.id, error: String(e?.stack ?? e) }; }
    say(answer);
  };
  const chunk = Buffer.alloc(1 << 16);
  let left = Buffer.alloc(0);
  const listen = () => read(0, chunk, 0, chunk.length, null, (error, n) => {
    if (error || !n) return void browser.shut().then(() => app.exit(0));
    left = Buffer.concat([left, chunk.subarray(0, n)]);
    for (let at; (at = left.indexOf(10)) >= 0; left = left.subarray(at + 1)) if (at) run(left.toString('utf8', 0, at));
    listen();
  });
  listen();
  say({ up: true });
});
