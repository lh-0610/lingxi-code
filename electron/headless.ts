/** 命令行无界面运行（python main.py -p）用的：只有侧栏浏览器和排 PDF，不露面、不出声、不抢焦点。由 src/electron_app.py 起。

    标准输入一行一条：{ site } 说给浏览器听（同外壳），{ print } / { frames } / { unprint } 排 PDF、抽视频的帧，{ bye } 要走了；标准输出回 { site }、{ printed }、{ up }。
    - **没有人在看**：窗口在所有屏幕外面，不进任务栏。网页一直当露着，不用每个动作挪一遍。
    - **不碰用户的东西**：网站的数据只在内存里，数据目录是一个用完就删的临时文件夹，剪贴板用自己的一份（browser_input.ts、browser_preload.ts）。
    - **管道一断就走**：起我们的那个进程没了（被杀了来不及说 bye），收掉网页就退，留一个帮手等我们退干净以后把临时文件夹删掉。 */
import { app, BaseWindow, screen } from 'electron';
import { spawn } from 'node:child_process';
import { read } from 'node:fs';
import { dirname } from 'node:path';
import type { Browser as Site, SiteWords } from './browser';
import type { Box, FramesRequest, PrintRequest } from './types';

const opts: { data: string } = JSON.parse(process.env.LX_HEADLESS!);
delete process.env.LX_HEADLESS;
for (const out of [process.stdout, process.stderr]) out.on('error', () => {});        // 那头没了：标准输入跟着断，从那里走
process.on('uncaughtException', e => { console.error(e); sweep(); app.exit(70); });
app.setPath('userData', opts.data);
app.setPath('temp', opts.data);             // 没下完的文件也在这里，一起删
app.enableSandbox();
app.commandLine.appendSwitch('disable-features', 'CalculateNativeWinOcclusion');        // 盖住了、在屏幕外也照画
app.commandLine.appendSwitch('mute-audio');
app.on('window-all-closed', () => {});

// 上面几样都设好了才加载，所以不写在最前面
const { Browser } = require('./browser') as typeof import('./browser');
const paper = require('./print') as typeof import('./print');
const film = require('./frames') as typeof import('./frames');
const SIZE = { width: 1280, height: 800 };
const say = (words: object) => process.stdout.write(`${JSON.stringify(words)}\n`);
let site: Site | undefined, left = false, bye = false, swept = false;

/** 帮手：普通的 Node，等我们退干净了再删，删不掉隔一会儿再试；十来秒还不行就算了，下次起的时候会扫掉。 */
const HELPER = `const [dir] = process.argv.slice(-1), { rmSync } = require('fs'); let n = 0;
const go = () => { try { rmSync(dir, { recursive: true, force: true }); } catch { if (++n < 60) setTimeout(go, 200); } }; setTimeout(go, 300);`;

/** 那头没说 bye 就没了：没有别人会删这个文件夹。说过的由那头删。 */
function sweep() {
  if (bye || swept) return;
  swept = true;
  spawn(process.execPath, ['-e', HELPER, opts.data], { env: { ...process.env, ELECTRON_RUN_AS_NODE: '1' }, cwd: dirname(process.execPath), detached: true, stdio: 'ignore', windowsHide: true }).unref();
}

async function leave() {
  if (left) return;
  left = true;
  setTimeout(() => app.exit(0), 3000);          // 网页卡住了也要走
  sweep();
  paper.stopAll();
  film.stopAll();
  await site?.shut().catch(() => {});
  app.exit(0);
}

app.whenReady().then(() => {
  const x = Math.min(...screen.getAllDisplays().map(d => d.bounds.x)) - 20000;
  const win = new BaseWindow({ x, y: 0, ...SIZE, show: false, frame: false, skipTaskbar: true, focusable: false, type: 'toolbar', title: '灵犀 -p' });
  win.showInactive();
  const place = () => {                     // 当前的标签一直露着
    const id = site!.current;
    if (id !== null && site!.place?.tab !== id) { const box: Box = [0, 0, SIZE.width, SIZE.height]; site!.put({ tab: id, box, page: box }); }
  };
  site = new Browser({ win, muted: true, quiet: true, apart: true, partition: 'browse', tell: words => { if ((words as { now?: object }).now) setImmediate(place); say({ site: words }); } });
  const hear = (words: { site?: SiteWords; print?: PrintRequest; frames?: FramesRequest; unprint?: number; bye?: boolean }) => {
    if (words.site) site!.hear(words.site);
    else if (words.print) paper.print(words.print).then(got => say({ printed: words.print!.id, ...got }));
    else if (words.frames) film.frames(words.frames).then(got => say({ printed: words.frames!.id, ...got }));
    else if (words.unprint) { paper.stop(words.unprint); film.stop(words.unprint); }
    else if (words.bye) bye = true;
  };
  const chunk = Buffer.alloc(1 << 16);
  let rest: Buffer = Buffer.alloc(0);
  const listen = () => read(0, chunk, 0, chunk.length, null, (error, n) => {
    if (error || !n) return void leave();
    rest = Buffer.concat([rest, chunk.subarray(0, n)]);
    for (let at: number; (at = rest.indexOf(10)) >= 0; rest = rest.subarray(at + 1)) if (at) hear(JSON.parse(rest.toString('utf8', 0, at)));
    listen();
  });
  listen();
  say({ up: true });
});
