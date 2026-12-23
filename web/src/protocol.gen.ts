// 由 scripts/gen_web_protocol.py 从 src/ui/web_protocol.py 生成，不要手改

export interface Setup {
  css: Record<string, string>;
  icons: Record<string, string>;
  hint: string;
  hintAfter: number;
  clockAfter: number;
}

export interface ToolInfo {
  name: string;
  verb: string;
  kind: "edit" | "read" | "list" | "search" | "cmd" | "web" | "browser" | "other";
  icon: string;
  live: boolean;
  alone: boolean;
  multi: boolean;
}

export interface ToolPatch {
  detail?: string;
  line?: string;
  args?: boolean;
  script?: string;
  scriptHtml?: string;
  scriptLang?: string;
  tone?: "" | "bad" | "warn";
  status?: string;
  doc?: string;
  stats?: string[];
  files?: string[];
  live?: boolean;
}

export interface HookView {
  head: string;
  name: string;
  cmd: string;
  status: string;
  failed: boolean;
  out: string;
  tone: "ok" | "bad" | "warn";
}

export interface CheckRow {
  checker: string;
  status: string;
  label: string;
  path?: string;
  detail?: string;
  summary?: string;
  stale?: boolean;
  superseded?: boolean;
}

export interface CardView {
  tone?: string;
  short_title?: string;
  title?: string;
  meta?: string[];
  display_source?: string;
  can_view_diff?: boolean;
  can_view_output?: boolean;
  reason?: string;
  resumable?: boolean;
  resume_lines?: string[];
  files?: string[];
  files_caption?: string;
  files_folded?: boolean;
  validations?: CheckRow[];
  primary_rows?: CheckRow[];
  folded_rows?: CheckRow[];
  folded_note?: string;
  has_pending?: boolean;
  pending_reason?: string;
  save_note?: string;
  usage_lines?: string[];
  default_open?: boolean;
}

/** Python → 网页 */
export type PageOp =
  | [op: "setup", o: Setup]
  | [op: "clear"]
  | [op: "toEnd"]
  | [op: "toStep", n: number, title: string]
  | [op: "find", text: string, back: boolean]
  | [op: "selectBody", id: string]
  | [op: "user"]
  | [op: "userText", quotes: string[], parts: [0 | 1, string][]]
  | [op: "userCommand", name: string, args: string, full: string]
  | [op: "userActions", index: number]
  | [op: "image", key: string, src: string, width: number]
  | [op: "turn", model: string, mode: string, live: boolean]
  | [op: "stream", id: string, fixed: string, tail: string]
  | [op: "final", id: string, html: string]
  | [op: "actions", id: string, regen: boolean]
  | [op: "retireActions"]
  | [op: "endRun"]
  | [op: "collapse"]
  | [op: "think"]
  | [op: "thinkText", text: string]
  | [op: "thinkEnd"]
  | [op: "tool", id: string, info: ToolInfo]
  | [op: "toolSet", id: string, patch: ToolPatch]
  | [op: "toolOut", id: string, text: string]
  | [op: "toolImage", id: string, key: string, src: string, tip: string]
  | [op: "hook", toolId: string, view: HookView]
  | [op: "step", n: number, title: string, status: "pending" | "in_progress" | "done"]
  | [op: "stepStatus", statuses: Record<string, string>]
  | [op: "notice", text: string, tone: string]
  | [op: "recovery", title: string, details: string[]]
  | [op: "recoveryMore", details: string[]]
  | [op: "waiting", label: string, queue: boolean]
  | [op: "waitingPhase", label: string, queue: boolean]
  | [op: "waitingOff"]
  | [op: "retry", id: string, message: string]
  | [op: "card", id: string, view: CardView]
  | [op: "cardButton", id: string, text: string, enabled: boolean];

/** 网页 → Python */
export type HostEvent =
  | { t: "ready" }
  | { t: "scroll"; v: number; max: number }
  | { t: "link"; href: string }
  | { t: "file"; path: string }
  | { t: "image"; key: string }
  | { t: "user"; action: "edit" | "rewind" | "fork" | "save"; index: number }
  | { t: "button"; key: string; action: "copy" | "regen" | "retry" }
  | { t: "card"; key: string; action: "diff" | "output" | "continue" | "file"; path?: string }
  | { t: "doc"; key: string; action: "view" | "open" | "reveal" }
  | { t: "copy"; text: string; what?: string }
  | { t: "quote"; text: string }
  | { t: "find"; n: number; total: number }
  | { t: "menu"; x: number; y: number; text?: string; href?: string; label?: string; body?: string };
