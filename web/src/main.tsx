/** 整个窗口这一页：侧栏、顶栏、右侧面板、对话区（上面消息，下面输入），各块各画各的（打字不重画消息，来消息不重画侧栏）。 */
import './popup/keyboard';                                // 排在最前：弹窗开着时，按键先归它，别处一个也收不到
import { connect, inShell, send } from './shared/bridge';
import * as composer from './composer/app';
import { isComposing } from './composer/editor';
import * as header from './header/app';
import * as messages from './messages/app';
import { closeSearch, nextHit, toggleSearch } from './messages/SearchBar';
import * as panels from './panels/app';
import * as popup from './popup/app';
import * as shell from './shell/layout';
import * as side from './side/app';
import './messages/messages.css';
import './composer/composer.css';
import './side/side.css';
import './header/header.css';
import './panels/panels.css';
import './panels/site.css';
import './popup/popup.css';

side.mount(document.getElementById('side')!);
header.mount(document.getElementById('top')!);
panels.mount(document.getElementById('file')!, document.getElementById('task')!);
messages.mount(document.getElementById('col')!);
composer.mount(document.getElementById('composer')!);
popup.mount(document.getElementById('popups')!, document.getElementById('foot')!);
connect(batch => {
  shell.apply(batch.filter(shell.isMine));              // 先摆好位置，再定输入区的高度，消息区最后滚到底
  side.apply(batch.filter(side.isMine));
  header.apply(batch.filter(header.isMine));
  panels.apply(batch.filter(panels.isMine));
  composer.apply(batch.filter(composer.isMine));
  popup.apply(batch.filter(popup.isMine));
  messages.apply(batch.filter(messages.isMine));
});

/** 按住 Ctrl 滚、触摸板双指缩放：网页内核会把整个界面放大，和 Python 的摆法错开（实测）。文档预览自己接着用它缩放。 */
addEventListener('wheel', e => { if (e.ctrlKey) e.preventDefault(); }, { passive: false });

/** 没人接的 Esc 交给窗口：收起浮层、关搜索、停下这一轮。网页没接的键 QtWebEngine 本来会往外传，唯独真键盘的 Esc 不传
    （它带着一个控制字符，实测），所以自己报。 */
addEventListener('keydown', e => {
  if (e.key !== 'Escape' || e.defaultPrevented || isComposing(e)) return;
  e.preventDefault();
  if (!e.repeat && !closeSearch()) send({ t: 'escape' });
});

/** 窗口的快捷键。画在 Qt 窗口里时网页没接的键会传给 Qt（chat_window.keyPressEvent），外壳里没有这一层，自己接。 */
if (inShell) addEventListener('keydown', e => {
  if (e.defaultPrevented || e.repeat || e.altKey || e.metaKey || isComposing(e)) return;
  if (e.ctrlKey && !e.shiftKey && e.code === 'KeyF') toggleSearch();
  else if (e.ctrlKey) return;
  else if (e.key === 'F3') nextHit(e.shiftKey);
  else if (e.key === 'F12') send({ t: 'debug' });
  else return;
  e.preventDefault();
});
