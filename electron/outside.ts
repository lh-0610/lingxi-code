/** 窗口外面的几样：托盘图标、气泡、任务栏闪、系统自己的确认框。说不说、说什么由后台定（src/control/notices.py、leaving.py），这里只管做。

    - **quiet（自动检查）时一样也不真做**，本来要做什么记在 did 里：用户多半正用着这台电脑。
    - **气泡用托盘自己的**（Windows 10 / 11 上就是右下角的系统通知），不用 Electron 的 Notification：碰它一下（连
      isSupported 都算），Electron 就往开始菜单写快捷方式、往注册表写 CLSID（45 的 windows_toast_activator.cc）。
    - 资源管理器重启以后图标由 Electron 自己补上（notify_icon_host.cc 听 TaskbarCreated）。 */
import { Menu, Tray, dialog, type BaseWindow, type MenuItemConstructorOptions, type MessageBoxOptions } from 'electron';

const TIP = '灵犀（点击打开窗口，右键 → 退出）', WAITS = '灵犀在等你确认（点击打开窗口）';

type Closes = 'ask' | 'tray' | 'quit';
interface Given { icon: string; quiet: boolean; noTray: boolean; answers: boolean[] }
interface Clicks { click: () => void; quit: () => void; ask: () => void }

export class Outside implements Given {
  icon!: string;
  quiet!: boolean;
  noTray!: boolean;
  answers!: boolean[];
  click: () => void;
  items: Record<'open' | 'ask' | 'line' | 'quit', MenuItemConstructorOptions>;
  menu!: MenuItemConstructorOptions[];
  did: unknown[][];
  tray: Tray | null;
  then: (() => void) | null;
  flashing: boolean;
  waiting: boolean;
  answer?: (yes: boolean) => void;      // 自动检查替用户点系统的确认框

  /** click：点了图标、点了「打开对话」；quit：点了「退出」；ask：点 × 时重新问我。 */
  constructor({ icon, quiet, noTray, answers }: Given, { click, quit, ask }: Clicks) {
    Object.assign(this, { icon, quiet, noTray, answers });
    this.click = click;
    this.items = { open: { label: '打开对话', click }, ask: { label: '点 × 时重新问我', click: ask }, line: { type: 'separator' }, quit: { label: '退出', click: quit } };
    this.closes('ask');
    this.did = [];
    this.tray = null;
    this.then = null;                   // 点了气泡做什么：只认最近那一条
    this.flashing = this.waiting = false;
  }

  /** 挂上托盘图标，已经挂着的核对一遍还在不在。没有返回 false：关窗口就得照退出办，不然窗口没了还找不回来。
      **Windows 不收这个图标时 Electron 不报错**，只在日志里写一句（用户遇到过：放在有的文件夹里就挂不上，点 × 窗口像是
      直接关了），所以要问系统它到底占没占着位置。 */
  open() {
    if (this.tray && this.there()) return true;
    if (this.tray) { this.tray.destroy(); this.tray = null; }
    try {
      if (this.noTray) throw new Error('检查用：当作挂不上');
      if (this.quiet) { this.did.push(['tray']); this.tray = {} as Tray; return true; }
      const tray = new Tray(this.icon);
      tray.setToolTip(TIP);
      tray.setContextMenu(Menu.buildFromTemplate(this.menu));
      tray.on('click', this.click);
      tray.on('balloon-click', () => this.clicked());
      this.tray = tray;                 // 要一直攥着：没人拿着就被回收，图标跟着没了
      if (!this.there()) { tray.destroy(); this.tray = null; throw new Error('Windows 没有收下这个图标'); }
    } catch (e) { console.error('托盘挂不上：', e); }
    return !!this.tray;
  }

  /** 图标真在不在：收在「^」里的也有位置，没挂上的是一块空的。 */
  there() { return this.quiet || this.tray!.getBounds().width > 0; }

  close() {
    if (this.tray && !this.quiet) this.tray.destroy();
    this.tray = this.then = null;
  }

  tip(text = TIP) {
    if (this.quiet) this.did.push(['tip', text]);
    else this.tray?.setToolTip(text);
  }

  /** 点 × 怎么办：记住了选择的（tray / quit），菜单上多一项好改回来。 */
  closes(how: Closes) {
    const { open, ask, line, quit } = this.items;
    this.menu = how === 'ask' ? [open, line, quit] : [open, ask, line, quit];
    if (this.tray && !this.quiet) this.tray.setContextMenu(Menu.buildFromTemplate(this.menu));
  }

  /** 收着的时候有没有等用户点的：写在图标上，通知没弹出来（「勿扰」）、错过了也看得到。 */
  waits(on: boolean) {
    if (on === this.waiting) return;
    this.waiting = on;
    this.tip(on ? WAITS : TIP);
  }

  /** 右下角弹一条，字都当纯文字。then：点了它做什么。 */
  balloon(title: string, content: string, then: () => void) {
    if (!this.tray) return;
    this.then = then;
    if (this.quiet) this.did.push(['balloon', title, content]);
    else this.tray.displayBalloon({ title: String(title), content: String(content), icon: this.icon });
  }

  clicked() {
    const then = this.then;
    this.then = null;
    then?.();
  }

  /** 任务栏图标闪起来，到窗口回到最前为止。 */
  flash(win: BaseWindow, on: boolean) {
    if (on === this.flashing) return;
    this.flashing = on;
    if (this.quiet) this.did.push(['flash', on]);
    else win.flashFrame(on);
  }

  /** 系统自己的框，不靠页面也不靠后台。默认「取消」；signal 叫停也算取消。 */
  async ask({ title, text, yes, signal }: { title: string; text: string; yes: string; signal: AbortSignal }): Promise<boolean> {
    const box: MessageBoxOptions = { type: 'warning', title: '灵犀', message: title, detail: text, buttons: ['取消', yes], defaultId: 0, cancelId: 0, noLink: true };
    if (!this.quiet) return (await dialog.showMessageBox({ ...box, signal })).response === 1;
    this.did.push(['box', box]);
    return this.answers.length ? this.answers.shift()! : new Promise(done => { this.answer = done; signal.addEventListener('abort', () => done(false)); });
  }
}
