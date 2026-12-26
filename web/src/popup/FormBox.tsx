/** 小的表单框：自定义模型、命令、钩子三个编辑框（一栏栏的框），附加目录（一张列表，当场生效）。 */
import { send } from '../shared/bridge';
import type { PopupView } from '../protocol.gen';
import { Block, useTables, type Act } from './Blocks';
import type { Note } from './Dialog';
import { Field, Frame, useForm } from './Form';
import { counts } from './keyboard';

export function FormBox({ view: v, note }: { view: PopupView; note: Note }) {
  const { id, fields = [], blocks = [] } = v;
  const form = useForm(id, fields, v.swaps), tables = useTables(id);
  const act: Act = (what, key) => { if (counts(id)) send({ t: 'settingsDo', id, what, key }); };
  return <Frame view={v} note={note} form={form} cls="small" first={el => el.querySelector<HTMLElement>(v.focus ? `[data-field="${v.focus}"]` : 'footer button')}>
    <div className="fbody">
      {fields.map(f => <Field key={f.key} f={f} form={form} act={act} />)}
      {blocks.map((b, i) => <Block key={i} b={b} tables={tables} form={form} id={id} act={act} />)}
    </div>
  </Frame>;
}
