/** 对话这一页：上面消息区，下面输入区，两块各画各的（打字不重画消息，来消息不重画输入区）。 */
import { connect } from './shared/bridge';
import * as composer from './composer/app';
import * as messages from './messages/app';
import './messages/messages.css';
import './composer/composer.css';

messages.mount(document.getElementById('col')!);
composer.mount(document.getElementById('composer')!);
connect(batch => {
  composer.apply(batch.filter(composer.isMine));        // 先定输入区的高度，消息区再滚到底
  messages.apply(batch.filter(messages.isMine));
});
