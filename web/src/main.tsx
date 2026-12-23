/** 整个窗口这一页：对话区（上面消息，下面输入），各块各画各的（打字不重画消息，来消息不重画输入区）。 */
import { connect } from './shared/bridge';
import * as composer from './composer/app';
import * as messages from './messages/app';
import * as shell from './shell/layout';
import './messages/messages.css';
import './composer/composer.css';

messages.mount(document.getElementById('col')!);
composer.mount(document.getElementById('composer')!);
connect(batch => {
  shell.apply(batch.filter(shell.isMine));              // 先摆好位置，再定输入区的高度，消息区最后滚到底
  composer.apply(batch.filter(composer.isMine));
  messages.apply(batch.filter(messages.isMine));
});
