/** 几份脚本共用的形状。后台说来的话是 JSON，在用到的地方按这里写的认。 */
export interface Size { width: number; height: number }
export interface Rect extends Size { x: number; y: number }
/** [左, 上, 宽, 高]，后台摆网页时这样写。 */
export type Box = [number, number, number, number];
export type Tell = (words: object) => void;

/** 从哪里跑、东西都在哪（where.ts）。后面那些只有自动检查用（scripts/run_shell.py）。 */
export interface Options {
  root: string;
  home: string;
  backend: string[];
  python?: string;
  userData?: string;
  logs?: string;
  answerMs?: number;
  window?: Partial<Rect>;
  quiet?: boolean;
  drive?: boolean;
  devTools?: boolean;
  noTray?: boolean;
  stay?: boolean;
  answers?: boolean[];
  picks?: string[][];
}

/** 后台点名要做的一件事，做完带着编号回话。 */
export interface PrintRequest { id: number; html: string; to: string; paper: [number, number]; landscape: boolean; margins: Box; ms: number }
export interface FramesRequest { id: number; video: string; to: string; from: number; until: number; count: number; wide: number; ms: number }

/** WebContents 真的会发、但 Electron 没写进类型说明里的两个事件：网页弹框、弹框不用答了。 */
export interface Dialogs {
  on(event: '-run-dialog', heard: (info: { dialogType: string; messageText: string; defaultPromptText: string }, answer: (ok: boolean, text: string) => void) => void): void;
  on(event: '-cancel-dialogs', heard: () => void): void;
}
