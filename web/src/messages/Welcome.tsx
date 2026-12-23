/** 空白页：字标、标题、几条建议（点了填进输入框）；一个可用的模型都没有时换成「去设置」。 */
import { send } from '../shared/bridge';
import { Icon } from '../shared/ui';
import type { Welcome as View } from './types';

export function Welcome({ view: v }: { view: View }) {
  return (
    <div className="welcome">
      <div className="logo">灵</div>
      <h1>{v.title}</h1>
      <p>{v.lines.map((line, i) => <span key={i}>{line}</span>)}</p>
      {v.setup && <button type="button" className="tip" onClick={() => send({ t: 'openSettings' })}>打开设置</button>}
      <div className="tips">
        {v.suggestions.map((s, i) => (
          <button key={s.text} type="button" className="tip" title={s.text} onClick={() => send({ t: 'suggest', index: i })}>
            <Icon name={s.icon} /><span className="long">{s.text}</span><span className="short">{s.short}</span>
          </button>
        ))}
      </div>
    </div>
  );
}
