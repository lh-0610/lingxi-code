/** 看大图：整页压暗，图在中间，点一下、按 Esc 收起。先压暗，图在 Python 的后台线程里画好了再补上来。 */
import { useLayoutEffect, useRef } from 'react';
import { focus as idle } from '../composer/editor';
import { send } from '../shared/bridge';
import type { PopupView } from '../protocol.gen';
import { counts, opened, pointed } from './keyboard';

export interface Pic { src: string; width: number; height: number }

export function Picture({ view: { id }, pic }: { view: PopupView; pic: Pic | undefined }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    send({ t: 'popupDrawn', id });
    return opened({ id, el: ref.current!, menu: false, danger: false, text: () => '', first: () => null }, idle);
  }, []);
  // 双击缩略图：第二下落在刚露出来的这层上，不能又把它收了
  return <div ref={ref} className="ppic" role="dialog" aria-modal aria-label="看大图" tabIndex={-1} title="点一下收起"
    onPointerDown={() => pointed(id)} onClick={() => { if (counts(id)) send({ t: 'popupClose', id }); }}>
    {pic?.src ? <img src={pic.src} width={pic.width} height={pic.height} alt="" />
      : <span className={pic ? '' : 'pwait'} role="status">{pic ? '这张图打不开' : '正在打开'}</span>}
  </div>;
}
