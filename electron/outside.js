/** 窗口外面的几样：托盘图标、气泡、任务栏闪、系统自己的确认框。说不说、说什么由后台定（src/control/notices.py、leaving.py），这里只管做。

    - **quiet（自动检查）时一样也不真做**，本来要做什么记在 did 里：用户多半正用着这台电脑。
    - **气泡用托盘自己的**（Windows 10 / 11 上就是右下角的系统通知，和 Qt 版同一种），不用 Electron 的 Notification：碰它一下（连
      isSupported 都算），Electron 就往开始菜单写快捷方式、往注册表写 CLSID（45 的 windows_toast_activator.cc）。
    - 资源管理器重启以后图标由 Electron 自己补上（notify_icon_host.cc 听 TaskbarCreated）。 */
const { Menu, Tray, dialog } = require('electron');

const TIP = '灵犀（点击打开窗口，右键 → 退出）';

class Outside {
  /** click：点了图标、点了「打开对话」；quit：点了「退出」。 */
  constructor({ icon, quiet, noTray, answers }, { click, quit }) {
    Object.assign(this, { icon, quiet, noTray, answers });
    this.click = click;
    this.menu = [{ label: '打开对话', click }, { type: 'separator' }, { label: '退出', click: quit }];
    this.did = [];
    this.tray = null;
    this.then = null;                   // 点了气泡做什么：只认最近那一条
    this.flashing = false;
  }

  /** 挂上托盘图标。挂不上返回 false：关窗口就得照退出办，不然窗口没了还找不回来。 */
  open() {
    if (this.tray) return true;
    try {
      if (this.noTray) throw new Error('检查用：当作挂不上');
      if (this.quiet) { this.did.push(['tray']); this.tray = {}; return true; }
      const tray = new Tray(this.icon);
      tray.setToolTip(TIP);
      tray.setContextMenu(Menu.buildFromTemplate(this.menu));
      tray.on('click', this.click);
      tray.on('balloon-click', () => this.clicked());
      this.tray = tray;                 // 要一直攥着：没人拿着就被回收，图标跟着没了
    } catch (e) { console.error('托盘挂不上：', e); }
    return !!this.tray;
  }

  close() {
    if (this.tray && !this.quiet) this.tray.destroy();
    this.tray = this.then = null;
  }

  tip(text = TIP) {
    if (this.quiet) this.did.push(['tip', text]);
    else this.tray?.setToolTip(text);
  }

  /** 右下角弹一条，字都当纯文字。then：点了它做什么。 */
  balloon(title, content, then) {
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
  flash(win, on) {
    if (on === this.flashing) return;
    this.flashing = on;
    if (this.quiet) this.did.push(['flash', on]);
    else win.flashFrame(on);
  }

  /** 系统自己的框，不靠页面也不靠后台。默认「取消」；signal 叫停也算取消。 */
  async ask({ title, text, yes, signal }) {
    const box = { type: 'warning', title: '灵犀', message: title, detail: text, buttons: ['取消', yes], defaultId: 0, cancelId: 0, noLink: true };
    if (!this.quiet) return (await dialog.showMessageBox({ ...box, signal })).response === 1;
    this.did.push(['box', box]);
    return this.answers.length ? this.answers.shift() : new Promise(done => { this.answer = done; signal.addEventListener('abort', () => done(false)); });
  }
}

module.exports = { Outside };
