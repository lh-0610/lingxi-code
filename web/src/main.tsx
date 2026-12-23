/** 整个窗口这一页：侧栏、顶栏、右侧面板、对话区（上面消息，下面输入），各块各画各的（打字不重画消息，来消息不重画侧栏）。 */
import { connect } from './shared/bridge';
import * as composer from './composer/app';
import * as header from './header/app';
import * as messages from './messages/app';
import * as panels from './panels/app';
import * as shell from './shell/layout';
import * as side from './side/app';
import './messages/messages.css';
import './composer/composer.css';
import './side/side.css';
import './header/header.css';
import './panels/panels.css';

side.mount(document.getElementById('side')!);
header.mount(document.getElementById('top')!);
panels.mount(document.getElementById('file')!);
messages.mount(document.getElementById('col')!);
composer.mount(document.getElementById('composer')!);
connect(batch => {
  shell.apply(batch.filter(shell.isMine));              // 先摆好位置，再定输入区的高度，消息区最后滚到底
  side.apply(batch.filter(side.isMine));
  header.apply(batch.filter(header.isMine));
  panels.apply(batch.filter(panels.isMine));
  composer.apply(batch.filter(composer.isMine));
  messages.apply(batch.filter(messages.isMine));
});
