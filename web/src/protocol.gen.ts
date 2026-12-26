// 由 scripts/gen_web_protocol.py 从 src/ui/web_protocol.py 生成，不要手改

export interface SaidQuote {
  text: string;
  reply: [0 | 1, string][];
}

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
  kind: "edit" | "ask" | "read" | "list" | "search" | "cmd" | "web" | "browser" | "other";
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

export interface Suggestion {
  icon: string;
  text: string;
  short: string;
}

export interface Welcome {
  title: string;
  lines: string[];
  suggestions: Suggestion[];
  setup: boolean;
}

export interface Edges {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

export interface FilePlace {
  right: number;
  width: number;
  top: number;
}

export interface TaskPlace {
  width: number;
  over: boolean;
}

export interface SessionRow {
  key: string;
  title: string;
  current: boolean;
  mark: "" | "generating" | "pending" | "done";
  elapsed: number;
  time: string;
  tip: string;
}

export interface SessionGroup {
  key: string;
  name: string;
  tip: string;
  active: boolean;
  current: boolean;
  listed: boolean;
  section: boolean;
  collapsed: boolean;
  count: number;
  rows: SessionRow[];
  hidden: number;
}

export interface FoundRow {
  key: string;
  title: string;
  current: boolean;
  sub: string;
  tip: string;
}

export interface SideList {
  groups: SessionGroup[];
  found: FoundRow[] | null;
  note: string;
  empty: string;
}

export interface KbCard {
  state: "none" | "reading" | "ok" | "stale" | "indexing" | "error";
  name: string;
  name_tip: string;
  icon: string;
  word: string;
  text: string;
  tip: string;
  busy: boolean;
  reindex: string;
  reindex_main: boolean;
  pick_main: boolean;
  locked: boolean;
}

export interface HeaderButton {
  key: "sidebar" | "undo" | "isolation" | "role" | "search" | "theme" | "browser" | "task_panel";
  icon: string;
  text: string;
  tip: string;
  on: boolean;
  enabled: boolean;
}

export interface PanelTab {
  key: string;
  text: string;
  tip: string;
  close: string;
  icon: string;
  busy: boolean;
  wants: boolean;
  current: boolean;
}

export interface FileShell {
  tabs: PanelTab[];
  web: boolean;
  expanded: boolean;
  banner: "" | "confirm" | "done";
  said: string;
  path: string;
  hint: string;
  body: "" | "background" | "debug" | "diff" | "doc" | "site";
  at: string;
}

export interface SiteChip {
  text: string;
  tone: "ok" | "plain" | "warn";
  tip: string;
}

export interface SiteRow {
  key: string;
  title: string;
  note: string;
  tip: string;
}

export interface SiteAct {
  what: "reload" | "background" | "proceed" | "leave";
  text: string;
}

export interface SiteFail {
  cert: boolean;
  title: string;
  body: string;
  code: string;
  acts: SiteAct[];
}

export interface SiteAsk {
  id: string;
  kind: "alert" | "confirm" | "prompt" | "download" | "auth";
  title: string;
  local: boolean;
  host: string;
  text: string;
  value: string;
  note: string;
}

export interface SiteStatus {
  title: string;
  sub: string;
}

export interface SiteSaved {
  text: string;
  ok: boolean;
}

export interface SiteFrame {
  left: number;
  top: number;
  width: number;
  height: number;
}

export interface SiteView {
  key: string;
  url: string;
  loading: boolean;
  back: boolean;
  forward: boolean;
  reload: boolean;
  chip: SiteChip | null;
  says: string;
  body: "page" | "empty" | "fail" | "ask";
  services: SiteRow[];
  recents: SiteRow[];
  fail: SiteFail | null;
  ask: SiteAsk | null;
  status: SiteStatus | null;
  saved: SiteSaved | null;
  tools: boolean;
  toolsHeight: number;
  phone: boolean;
  frame: SiteFrame | null;
}

export interface DiffRun {
  numbers: string;
  text: string;
  rows: number;
  color: string;
  ground: string;
  percent: number;
  marks: [number, number, string][];
}

export interface DiffView {
  runs: DiffRun[];
  gutter: number;
  row: number;
}

export interface DocBar {
  changes: boolean;
  tools: boolean;
  page: string;
  arrows: boolean;
  prev: boolean;
  next: boolean;
  percent: boolean;
  zoom: string;
  note: string;
  message: string;
  busy: boolean;
  can_open: boolean;
}

export interface DocSheets {
  n: number;
  sizes: [number, number][];
}

export interface DocTile {
  page: number;
  wide: number;
  high: number;
  col: number;
  row: number;
}

export interface TaskRequest {
  label: string;
  id: string;
  note: string;
  text: string;
  full: string;
}

export interface TaskStep {
  key: string;
  text: string;
  status: "pending" | "in_progress" | "done";
}

export interface TaskChange {
  summary: string;
  reason: string;
}

export interface TaskStatus {
  text: string;
  color: string;
  bold: boolean;
  rest: string;
  items: string[];
  more: string;
}

export interface TaskView {
  progress: string;
  percent: number | null;
  switched: string;
  undo: string;
  requests: TaskRequest[];
  limits: string[];
  steps: TaskStep[];
  change: TaskChange;
  status: TaskStatus;
}

export interface TaskEvidence {
  name: string;
  label: string;
  color: string;
}

export interface TaskFile {
  key: string;
  path: string;
  added: number | null;
  removed: number | null;
  fresh: boolean;
}

export interface BgRow {
  key: string;
  command: string;
  status: string;
  color: string;
  badge: string;
  elapsed: string;
  tip: string;
}

export interface BgPage {
  mine: boolean;
  counts: string;
  stale: boolean;
  note: string;
  tip: string;
  rows: BgRow[];
  current: string;
  split: number;
}

export interface BgDetail {
  key: string;
  title: string;
  command: string;
  cwd: string;
  info: string;
  expanded: boolean;
  feedback: string;
  receipt: string;
  stop: string;
  can_stop: boolean;
  can_open: boolean;
  open_tip: string;
  note: string;
  warn: boolean;
  follow: boolean;
}

export interface DbgRow {
  key: string;
  text: string;
  bad: boolean;
}

export interface DbgPage {
  rows: DbgRow[];
  current: string;
  follow: boolean;
  split: number;
}

export interface DbgMessage {
  head: string;
  color: string;
  text: string;
  calls: string;
}

export interface DbgDetail {
  key: string;
  bad: boolean;
  error: string;
  facts: [string, string][];
  asked: string;
  system_note: string;
  system: string;
  messages: DbgMessage[];
  tools_note: string;
  tools: string;
  text_note: string;
  text: string;
  thinking_note: string;
  thinking: string;
  calls: string[];
}

export interface Attachment {
  key: string;
  name: string;
  path: string;
  src: string;
}

export interface QuoteItem {
  key: string;
  text: string;
  reply: string;
}

export interface MenuItem {
  key: string;
  title: string;
  desc: string;
  icon: string;
  checked: boolean;
  number: number;
  more: boolean;
}

export interface CommandRow {
  name: string;
  desc: string;
  source: "builtin" | "project" | "mine" | "plugin";
}

export interface FileRow {
  name: string;
  folder: boolean;
  hits: number[];
}

export interface QueueButton {
  action: "process_now" | "edit" | "delete" | "retry" | "discard";
  text: string;
  tip: string;
  primary: boolean;
}

export interface QueueRow {
  id: string;
  quotes: string[];
  quoteCount: number;
  body: string;
  tip: string;
  label: string;
  tone: string;
  result: string;
  note: string;
  buttons: QueueButton[];
  editing: boolean;
  text: string;
}

export interface QueueView {
  paused: boolean;
  title: string;
  state: string;
  rows: QueueRow[];
  done: QueueRow[];
}

export interface CardButton {
  key: string;
  text: string;
  number: number;
  look: "main" | "danger" | "plain";
  tip: string;
  enabled: boolean;
}

export interface HookRow {
  label: string;
  name: string;
  run: string;
}

export interface PlanMode {
  key: string;
  text: string;
  tip: string;
  on: boolean;
}

export interface AskTab {
  text: string;
  state: "" | "cur" | "done";
}

export interface AskOption {
  label: string;
  desc: string;
  recommended: boolean;
  on: boolean;
}

export interface AskView {
  idx: number;
  question: string;
  multi: boolean;
  tabs: AskTab[];
  options: AskOption[];
  other: string;
  rev: number;
}

export interface WaitCard {
  id: string;
  kind: "command" | "edit" | "ask" | "plan" | "hooks_trust";
  icon: string;
  title: string;
  badge: string;
  danger: boolean;
  desc: string;
  hint: string;
  warn: boolean;
  placeholder: string;
  text: string;
  buttons: CardButton[];
  body?: [string, string][];
  alert?: boolean;
  stdin?: string;
  rewrite?: string;
  path?: string;
  cwd?: string;
  plan?: string;
  modes?: PlanMode[];
  modeDesc?: string;
  rows?: HookRow[];
  more?: string;
  ask?: AskView;
}

export interface PopupButton {
  key: string;
  text: string;
  look: "primary" | "secondary" | "danger" | "text";
}

export interface PopupField {
  label: string;
  text: string;
  placeholder: string;
  multiline: boolean;
  rows: number;
}

export interface PopupItem {
  key: string;
  text: string;
  shortcut: string;
  icon: string;
  danger: boolean;
  checked: boolean;
  enabled: boolean;
  tip: string;
}

export interface FormOption {
  text: string;
  value: string;
  enabled: boolean;
}

export interface FormField {
  key: string;
  kind: "text" | "secret" | "lines" | "folder" | "bool" | "pick" | "parts";
  label: string;
  value?: string;
  on?: boolean;
  hint?: string;
  note?: string;
  unit?: string;
  options?: FormOption[];
  height?: number;
  mono?: boolean;
  off?: boolean;
  gone?: boolean;
  filled?: boolean;
  tail?: string;
}

export interface FieldPatch {
  label?: string;
  hint?: string;
  note?: string;
  off?: boolean;
  gone?: boolean;
}

export interface SetButton {
  what: "addModel" | "editModel" | "deleteModel" | "revoke" | "newCommand" | "editCommand" | "deleteCommand" | "openMyCommands" | "openProjectCommands" | "newHook" | "editHook" | "deleteHook" | "openMyHooks" | "openProjectHooks" | "rowOn" | "rowOff" | "newMemory" | "editMemory" | "deleteMemory" | "keepMemory" | "dropMemory" | "newSchedule" | "editSchedule" | "deleteSchedule" | "runSchedule" | "installPlugin" | "installPluginZip" | "showPlugin" | "updatePlugin" | "deletePlugin" | "browse" | "roles" | "logs" | "config" | "about" | "addFolder" | "dropFolder" | "usage";
  text: string;
  tip: string;
  enabled: boolean;
}

export interface SetRow {
  key: string;
  badge: string;
  name: string;
  text: string;
  tip: string;
  where: string;
  whereTip: string;
  state: string;
  bad: boolean;
  on: boolean | null;
  buttons: SetButton[];
}

export interface SetGroup {
  title: string;
  rows: SetRow[];
}

export interface SetList {
  name: "models" | "rules" | "commands" | "hooks" | "folders" | "schedules" | "memories" | "plugins";
  errors: string[];
  empty: string;
  groups: SetGroup[];
}

export interface SetBlock {
  kind: "title" | "note" | "card" | "field" | "buttons" | "list" | "usage";
  text?: string;
  hint?: string;
  note?: string;
  fields?: FormField[];
  buttons?: SetButton[];
  table?: SetList;
}

export interface UsageRange {
  key: string;
  text: string;
}

export interface UsageTile {
  name: string;
  text: string;
  tip: string;
}

export interface UsageBar {
  at: string;
  text: string;
  tall: number;
}

export interface UsageRow {
  name: string;
  tip: string;
  cells: string[];
}

export interface UsageTable {
  title: string;
  heads: string[];
  rows: UsageRow[];
  more: string;
}

export interface UsageView {
  range: string;
  ranges: UsageRange[];
  empty: string;
  tiles: UsageTile[];
  chart: string;
  bars: UsageBar[];
  tables: UsageTable[];
  notes: string[];
}

export interface SetPage {
  title: string;
  icon: string;
  blocks: SetBlock[];
}

export interface SetLink {
  what: "addModel" | "editModel" | "deleteModel" | "revoke" | "newCommand" | "editCommand" | "deleteCommand" | "openMyCommands" | "openProjectCommands" | "newHook" | "editHook" | "deleteHook" | "openMyHooks" | "openProjectHooks" | "rowOn" | "rowOff" | "newMemory" | "editMemory" | "deleteMemory" | "keepMemory" | "dropMemory" | "newSchedule" | "editSchedule" | "deleteSchedule" | "runSchedule" | "installPlugin" | "installPluginZip" | "showPlugin" | "updatePlugin" | "deletePlugin" | "browse" | "roles" | "logs" | "config" | "about" | "addFolder" | "dropFolder" | "usage";
  text: string;
  icon: string;
  tip: string;
}

export interface PopupView {
  id: string;
  kind: "dialog" | "sheet" | "menu" | "picture" | "settings" | "form";
  title?: string;
  buttons?: PopupButton[];
  focus?: string;
  danger?: boolean;
  tone?: "info" | "success" | "warning" | "error";
  glyph?: string;
  text?: string;
  info?: string;
  infoTip?: string;
  bullets?: [string, string][];
  banner?: string;
  detail?: string;
  detailLabel?: string;
  copyable?: boolean;
  footnote?: string;
  stacked?: boolean;
  field?: PopupField;
  note?: string;
  check?: string;
  items?: PopupItem[];
  x?: number;
  y?: number;
  right?: boolean;
  foot?: string;
  fields?: FormField[];
  blocks?: SetBlock[];
  swaps?: Record<string, Record<string, Record<string, FieldPatch>>>;
  pages?: SetPage[];
  page?: number;
  links?: SetLink[];
}

/** Python → 网页 */
export type PageOp =
  | [op: "setup", o: Setup]
  | [op: "clear"]
  | [op: "toEnd"]
  | [op: "toStep", n: number, title: string]
  | [op: "selectBody", id: string]
  | [op: "welcome", view: Welcome]
  | [op: "user"]
  | [op: "userText", quotes: SaidQuote[], parts: [0 | 1, string][]]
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
  | [op: "toolThumb", id: string, key: string, src: string]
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

/** 窗口的摆法 */
export type ShellOp =
  | [op: "layout", chat: Edges, shown: boolean, side: number, buttons: number, seq: number, file: FilePlace | null, task: TaskPlace | null];

/** Python → 侧栏 */
export type SideOp =
  | [op: "brand", src: string]
  | [op: "workspace", kb: boolean, newChat: string]
  | [op: "kbCard", card: KbCard]
  | [op: "sessions", view: SideList]
  | [op: "searchBox", n: number, text: string]
  | [op: "running", n: number, tip: string]
  | [op: "sideMenuClosed"];

/** Python → 顶栏 */
export type HeaderOp =
  | [op: "header", scene: number, buttons: HeaderButton[]];

/** Python → 右侧面板 */
export type PanelOp =
  | [op: "fileShell", view: FileShell]
  | [op: "taskPanel", scene: number, view: TaskView | null]
  | [op: "taskEvidence", rows: TaskEvidence[], more: string]
  | [op: "taskFiles", rows: TaskFile[], total: number, more: string]
  | [op: "taskRunning", on: boolean]
  | [op: "bgPage", view: BgPage]
  | [op: "bgDetail", view: BgDetail]
  | [op: "bgOutput", cut: number, text: string]
  | [op: "dbgPage", view: DbgPage]
  | [op: "dbgDetail", view: DbgDetail | null]
  | [op: "dbgWhole", key: string, text: string]
  | [op: "panelScroll", name: "task" | "bgList" | "bgOutput" | "dbgList" | "dbgDetail", top: number]
  | [op: "textSelectAll"]
  | [op: "diff", key: string, view: DiffView]
  | [op: "bodyScroll", key: string, top: number, left: number]
  | [op: "docBar", key: string, view: DocBar]
  | [op: "docSheets", key: string, sheets: DocSheets | null]
  | [op: "docZoom", key: string, zoom: number | null]
  | [op: "docGo", key: string, page: number, place: number]
  | [op: "docTile", key: string, n: number, tile: DocTile, src: string]
  | [op: "dropBody", key: string]
  | [op: "site", view: SiteView | null]
  | [op: "siteAddress", key: string]
  | [op: "siteStill", page: string, tools: string, width: number];

/** Python → 输入区 */
export type ComposerOp =
  | [op: "composer", placeholder: string]
  | [op: "draft", n: number, text: string, was: string]
  | [op: "insert", text: string, block: boolean, atEnd: boolean]
  | [op: "focusInput"]
  | [op: "quotes", items: QuoteItem[], full: boolean]
  | [op: "images", items: Attachment[]]
  | [op: "sendButton", state: "disabled" | "enabled" | "stop" | "queue", tip: string]
  | [op: "plusButton", enabled: boolean, tip: string]
  | [op: "modelButton", text: string, tip: string]
  | [op: "modeButton", text: string, tip: string, warn: boolean]
  | [op: "openMenu", name: "plus" | "model" | "effort" | "more" | "mode", title: string, note: string, items: MenuItem[]]
  | [op: "commands", prefix: string, rows: CommandRow[], more: number]
  | [op: "files", query: string, up: boolean, rows: FileRow[], more: number]
  | [op: "pickedFile", path: string]
  | [op: "queue", view: QueueView | null];

/** Python → 等用户点的卡 */
export type CardOp =
  | [op: "waitCards", cards: WaitCard[], keyboard: boolean];

/** Python → 外壳才用的 */
export type OuterOp =
  | [op: "popup", view: PopupView]
  | [op: "popupGone", id: string]
  | [op: "popupNote", id: string, note: string, bad: boolean, ok: boolean]
  | [op: "fieldDo", what: "undo" | "redo" | "cut" | "copy" | "paste" | "selectAll", text: string]
  | [op: "popupPicture", id: string, src: string, width: number, height: number]
  | [op: "footer", project: string, tip: string, usage: string, usageTip: string]
  | [op: "searchBar"]
  | [op: "formSecret", id: string, key: string, text: string]
  | [op: "formSet", id: string, key: string, text: string]
  | [op: "formBad", id: string, keys: string[]]
  | [op: "settingsList", id: string, table: SetList]
  | [op: "settingsUsage", id: string, view: UsageView];

/** 网页 → Python */
export type HostEvent =
  | { t: "ready" }
  | { t: "painted"; seq: number; width: number; height: number }
  | { t: "link"; href: string }
  | { t: "file"; path: string }
  | { t: "image"; key: string }
  | { t: "user"; action: "edit" | "rewind" | "fork" | "save"; index: number }
  | { t: "button"; key: string; action: "copy" | "regen" | "retry" }
  | { t: "card"; key: string; action: "diff" | "output" | "continue" | "file"; path?: string }
  | { t: "doc"; key: string; action: "view" | "open" | "reveal" }
  | { t: "copy"; text: string; what?: string }
  | { t: "quote"; text: string; reply?: string }
  | { t: "menu"; x: number; y: number; text?: string; href?: string; label?: string; body?: string }
  | { t: "suggest"; index: number }
  | { t: "openSettings" }
  | { t: "escape" };

/** 侧栏 → Python */
export type SideEvent =
  | { t: "pickWorkspace"; kb: boolean }
  | { t: "kbPick" }
  | { t: "kbReindex" }
  | { t: "newChat" }
  | { t: "searchSessions"; n: number; text: string; now: boolean }
  | { t: "openSession"; key: string }
  | { t: "sessionMenu"; key: string; x: number; y: number }
  | { t: "foldGroup"; key: string }
  | { t: "groupMenu"; key: string; x: number; y: number }
  | { t: "moreSessions"; key: string }
  | { t: "openBackground" };

/** 顶栏 → Python */
export type HeaderEvent =
  | { t: "headerClick"; scene: number; key: "sidebar" | "undo" | "isolation" | "role" | "search" | "theme" | "browser" | "task_panel"; x: number; y: number };

/** 右侧面板 → Python */
export type PanelEvent =
  | { t: "pickTab"; key: string }
  | { t: "closeTab"; key: string }
  | { t: "newWebTab" }
  | { t: "expandBrowser"; on: boolean }
  | { t: "collapsePanel" }
  | { t: "grabEdge"; panel: "file" | "task"; x: number }
  | { t: "dragEdge"; panel: "file" | "task"; x: number }
  | { t: "dropEdge"; panel: "file" | "task" }
  | { t: "panelScrolled"; name: "task" | "bgList" | "bgOutput" | "dbgList" | "dbgDetail"; top: number }
  | { t: "textMenu"; x: number; y: number; text: string; row?: number }
  | { t: "taskUndo"; key: string }
  | { t: "taskStep"; key: string }
  | { t: "taskFile"; key: string }
  | { t: "taskLimits"; scene: number }
  | { t: "taskMore"; what: "files" | "evidence" }
  | { t: "bgScope"; mine: boolean }
  | { t: "bgRefresh" }
  | { t: "bgPick"; key: string }
  | { t: "bgInfo"; on: boolean }
  | { t: "bgFollow"; on: boolean }
  | { t: "bgSplit"; height: number }
  | { t: "bgStop"; key: string }
  | { t: "bgOpen"; key: string }
  | { t: "dbgPick"; key: string }
  | { t: "dbgFollow"; on: boolean }
  | { t: "dbgClear" }
  | { t: "dbgCopy"; key: string }
  | { t: "dbgWhole"; key: string; on: boolean }
  | { t: "dbgSplit"; height: number }
  | { t: "bodyScrolled"; key: string; top: number; left: number }
  | { t: "docTab"; key: string; changes: boolean }
  | { t: "docStep"; key: string; n: number; by: number }
  | { t: "docScale"; key: string; n: number; by: -1 | 0 | 1; scale: number }
  | { t: "docAt"; key: string; n: number; page: number; place: number }
  | { t: "docWant"; key: string; n: number; tiles: DocTile[] }
  | { t: "docFile"; key: string; what: "open" | "reveal" }
  | { t: "siteGo"; key: string; text: string }
  | { t: "siteDo"; key: string; what: "back" | "forward" | "reload" | "stop" | "phone" | "tools" | "popTools" | "background" | "proceed" | "leave" }
  | { t: "siteMore"; key: string; x: number; y: number }
  | { t: "siteOpen"; key: string; row: string }
  | { t: "siteHalt"; key: string }
  | { t: "siteAnswer"; key: string; id: string; how: "yes" | "no" | "save" | "saveAs"; text: string; mute: boolean }
  | { t: "siteLogin"; key: string; id: string; user: string; password: string }
  | { t: "siteSaved"; key: string; what: "open" | "reveal" }
  | { t: "siteTools"; key: string; height: number };

/** 输入区 → Python */
export type ComposerEvent =
  | { t: "typed"; n: number; text: string }
  | { t: "enter" }
  | { t: "sendClick" }
  | { t: "paste" }
  | { t: "removeImage"; key: string }
  | { t: "removeQuote"; key: string }
  | { t: "composerHeight"; h: number }
  | { t: "inputMenu"; x: number; y: number; selected: boolean; empty: boolean; undo?: boolean; redo?: boolean }
  | { t: "askMenu"; name: "plus" | "model" | "effort" | "more" | "mode" }
  | { t: "pickMenu"; key: string }
  | { t: "askCommands"; prefix: string }
  | { t: "runCommand"; name: string }
  | { t: "newCommand"; prefix: string }
  | { t: "askFiles"; query: string; fresh: boolean }
  | { t: "pickFile"; name: string }
  | { t: "queueAction"; id: string; action: "process_now" | "edit" | "delete" | "retry" | "discard" }
  | { t: "queueSave"; text: string }
  | { t: "queueCancel" }
  | { t: "queueResume" };

/** 等用户点的卡 → Python */
export type CardEvent =
  | { t: "cardDrawn"; id: string }
  | { t: "cardPress"; id: string; action: "allow" | "deny" | "remember" | "cancel" | "revise" | "approve" | "enter" | "view" | "skip" | "trust" }
  | { t: "cardText"; id: string; text: string }
  | { t: "planMode"; id: string; mode: string }
  | { t: "askPick"; id: string; q: number; k: number }
  | { t: "askOther"; id: string; rev: number; text: string }
  | { t: "askGo"; id: string; q: number; to: number }
  | { t: "askNext"; id: string; q: number };

/** 外壳才用的 → Python */
export type OuterEvent =
  | { t: "popupDrawn"; id: string }
  | { t: "popupPress"; id: string; key: string; text: string }
  | { t: "popupEnter"; id: string; on: string; text: string }
  | { t: "popupClose"; id: string }
  | { t: "popupText"; id: string; text: string }
  | { t: "popupCheck"; id: string; on: boolean }
  | { t: "popupCopy"; id: string }
  | { t: "fieldCopied"; text: string }
  | { t: "projectMenu" }
  | { t: "debug" }
  | { t: "formSave"; id: string; values: Record<string, string | boolean> }
  | { t: "formReveal"; id: string; key: string }
  | { t: "settingsDo"; id: string; what: "addModel" | "editModel" | "deleteModel" | "revoke" | "newCommand" | "editCommand" | "deleteCommand" | "openMyCommands" | "openProjectCommands" | "newHook" | "editHook" | "deleteHook" | "openMyHooks" | "openProjectHooks" | "rowOn" | "rowOff" | "newMemory" | "editMemory" | "deleteMemory" | "keepMemory" | "dropMemory" | "newSchedule" | "editSchedule" | "deleteSchedule" | "runSchedule" | "installPlugin" | "installPluginZip" | "showPlugin" | "updatePlugin" | "deletePlugin" | "browse" | "roles" | "logs" | "config" | "about" | "addFolder" | "dropFolder" | "usage"; key?: string };
