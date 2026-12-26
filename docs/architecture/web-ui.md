# 界面（web/ + electron/ + src/ui/ + src/shell/）

> 整个界面是一个网页（React + TypeScript），开在 Electron 窗口里；干活的是 Python 后台，两边走管道。2026-12-25 起只有这一套，原来的 Qt 界面删了。
> **界面只管画、只报点了什么**：能不能发、要不要先问、点的算不算数都由 Python 定（`src/control/`）。

三个进程各管什么：
- **Electron 主进程**（`electron/`）：窗口、托盘、系统对话框、侧栏浏览器的网页、排 PDF。没有规则
- **界面页**（`web/`）：画、滚动、选字、输入法。不联网、不读文件
- **后台**（`src/shell_main.py` 起的 Python）：整个应用。窗口在这边的样子是 `src/shell/app.py` 的 `ShellApp`，自己什么都不画

## 工程
```
web/                       # 只有改界面时才需要 Node；跑灵犀、跑 pytest、打包都不用
  src/protocol.gen.ts      # 生成的，不手改
  src/shared/              # 各块共用：bridge 通道、html 不可信内容、ui 图标 / 按钮 / 展开收起、clock 走秒、format
  src/main.tsx             # 入口：一批操作按名字分给下面几块
  src/shell/               # 窗口的摆法：各块离窗口四边多远（layout）、启动画面（boot.css）
  src/side/                # 侧栏：app 应用操作和整块布局 · List 会话列表 · SearchBox
  src/header/              # 顶栏
  src/panels/              # 右侧面板：app 应用操作 · Shell 文件面板的外壳 · Bodies 文件差异和文档预览 · diff 差异正文 · pages 文档的页面 · picking 拖着选字 · held 选中的字 · Task 任务面板 · Background 后台任务页 · output 命令输出 · Edge 左边缘的拖动条
  src/messages/            # 消息区：state 状态推导 → app 应用操作 → Round / blocks / Tools / ResultCard / Welcome 画
  src/popup/               # app 应用操作 · keyboard 键盘归谁、半秒内不算 · Dialog 弹窗 · Menu 菜单 · Settings 设置窗口 · Form 编辑框和每一种输入框；底下那行项目和用量也在这里
  src/composer/            # 输入区：editor 输入框 · lists 两种列表的状态机 · app 应用操作和整块布局 · Cards 等用户点的卡 · 其余是画的
  build.json               # 源码和产物的指纹
src/ui/web/messages.{js,css}   # 构建产物，一起提交（逐字节比对，见 .gitattributes）
electron/*.ts → electron/dist/*.js   # 外壳和注入网页的 tree.ts：一个源文件编译成一个，配置在 electron/tsconfig.json；同样一起提交
src/ui/web/page.html       # 整页的模板（不是构建出来的），`electron/page.ts` 照它拼
src/ui/web_protocol.py     # 两边消息的唯一定义
src/ui/web_message_view.py # Python 端：消息区，和整张页面的底座；崩溃恢复都在这里
src/ui/web_composer.py     # Python 端的输入区：接在 WebMessageView 上（view.composer）
src/ui/web_sidebar.py      # Python 端的侧栏（view.sidebar）
src/ui/web_header.py       # Python 端的顶栏（view.header）
src/ui/web_panels.py       # Python 端的右侧面板（view.panels，窗口上是 web_panels）：摆在哪、文件面板的外壳
src/ui/web_task.py         # Python 端的任务面板（window.plan_panel）
src/ui/web_background.py   # Python 端的「后台任务」页（文件面板的一个标签）
src/ui/web_debug.py        # Python 端的「调试」标签（F12）；写什么在 control/debug_view.py
src/ui/web_bodies.py       # Python 端的文件差异，和差异、预览共用的那部分
src/ui/web_docs.py         # Python 端的文档预览；页面图由 pdf_tiles.py 按需画
src/ui/web_cards.py        # Python 端的卡：接在输入区上（composer.cards）
src/ui/web_popups.py       # Python 端的弹窗和菜单（view.popups）：弹出来、等结果
src/ui/web_settings.py     # Python 端的设置窗口和三个编辑框（popups.settings）
src/ui/web_markdown.py     # Markdown → 语义化 HTML、代码着色、流式切分
```
- **改了 `web/` 或者 `electron/` 的源码**：`python scripts/web_build.py`（类型检查 + 构建 + 记指纹），产物一起提交。忘了构建或手改产物，`test_web_protocol.py` 和打包脚本会报出来；CI 从源码重新构建一遍逐字节比
- **外壳只编译、不打包成一个**：`tsc` 去掉类型和注释，别的照原样，出错时行里看得懂；`frames.ts` 的 `draw`、`browser_input.ts` 里塞进网页跑的函数是按源码字符串送过去的，不能用会往里加帮手函数的编译目标。Electron 的类型说明来自 npm 的 `electron` 包（只在开发时用，不下载程序），版本跟着 `electron_app.VERSION`
- **改了协议**：改 `web_protocol.py`，跑 `python scripts/gen_web_protocol.py`，再构建
- **依赖**：版本写死、`npm ci` 按 lock 装、安装脚本一律不跑（`web/.npmrc`）；新加的包至少发布一周以上

## 网页铺满整个窗口
只有一张界面页，铺满窗口；不要每块开一个网页：每个多占几十 MB，菜单也会被各自的边界裁掉。侧栏浏览器的网页是盖在它上面的另一层。
- **各块多大由 Python 算**（`ShellApp.arrange` → `control/layout.py`）。`src/box.py` 的 `Box` 是「占着一块地方的东西」：多大、在哪、露没露着，自己不画；`chat_area` 就是占位的，搜索框、提示都按它定位。摆完各块说「我动了」，网页那边再听一次、再摆一次：没变就得停下来，`test_it_comes_to_rest` 守着——转个不停的话界面线程就占满了，别的线程连导入一个模块都要十来秒
- **告诉网页的是边距，不是大小**（`ShellOps.layout`）：拖窗口边时边距不变，不用一帧一帧追。网页写成 CSS 变量，`#chat` 用它摆；`shell/layout.ts` 按屏幕像素取整，不然 150% 缩放时整块字偏一个像素
- **对话区里别用 `vh` / `vw` / `position: fixed`**：那是整个窗口的。用 `cqh` / `cqw`（`#chat` 是容器）和 `absolute`
- **放大浏览器时对话区盖在底下**，留着原来的位置，`shown` 是 false：网页把 `#chat` 设成 `inert`、`WebCards._take_keyboard` 不给键盘。不拦的话，盲按一下 1 就放行了看不见的确认卡。露出来那一刻卡片重新等半秒（`Cards.again`）
- 测试 `scripts/test_web_shell.py`、`test_layout.py`

## Python 和网页怎么分工
- **Python 定，网页画**。工具成败（`control/tool_view.py`）、摘要、Markdown、恢复说明拆分都在 Python 算好，网页不重写规则
- **通道是管道，不开本机端口**（见「外壳」）：操作攒成一批 JSON 发过去，点击发回来（→ `_got_<事件名>`）。页面没就绪时排队。每条操作、每个事件都写在 `web_protocol.py`，`test_every_op_python_sends_fits_the_protocol` 把真发出去的逐条核对
- **网页发来的事件排到界面线程处理**（`loop.QUEUED`），不在读管道的线程里直接做：处理时弹了对话框（嵌套等待），堵在里面的话网页后面的消息一条也到不了
- **规则在 `src/control/`**（发送、排队、准入、继续任务）：界面这边只实现 `ui_port.ControlUI` 里的能力，不重写判断，见 [core.md](core.md)「控制逻辑」

## 侧栏和顶栏（web_sidebar.py、web_header.py + web/src/side、web/src/header）
列什么、按钮什么样由 `control/` 的 `sidebar_view` / `header_view` / `kb_view` 算，换会话、删除、搜索的规则在 `control/sessions.py`，见 [core.md](core.md)「控制逻辑」。
- **网页只报点了哪个编号**。每个会话、分组第一次列出来时由 Python 发一个编号，之后一直是它、不给别人用（`WebSidebar._key`），所以列表重排过，迟到的点击还落在原来那个会话上；已经不在列表里的整个当没点。路径和会话编号不进网页
- **顶栏的点击带着「第几次换会话」**（`scene`）：换过会话才到的「撤销」「隔离」不算，不能撤掉刚换过来的那个会话的改动。灰着的、没露出来的按钮也不认
- **删除**：菜单和确认框里说的、最后删的，都是弹菜单那一刻的那个会话，中间列表怎么变都一样
- **菜单**（`context_menus.make_menu`）右上角贴着那一行。弹着的时候鼠标在菜单上，那一行要自己保持悬停的样子（`held`），收起后 Python 发 `sideMenuClosed`
- **没变就不发**（`PagePart.show`、`WebSidebar.refresh_sessions` 比对）：刷新的地方很多，大多数时候什么都没变。网页那边每行用 `memo`，几百行里只重画变了的
- **搜索框**的字归网页管，停手 250 毫秒才搜由 Python 的定时器定；Python 清空时版本号加一，之前打的字迟到了不算
- **有没有可撤销的要翻磁盘**（一百条记录约 10 毫秒）：只在换会话、跑完一轮、撤销之后算，改窗口大小不算
- **拖窗口**：顶栏和侧栏的空白处，由主进程写成 `-webkit-app-region`（`main.ts` 的 `insertCSS`），能点的都不算。弹窗开着时顶上空白处照样能拖；菜单开着时哪儿都不能拖，点一下是收起它。拖动、双击最大化、贴边、分屏布局都是系统的
- **窗口按钮是系统画的**（`titleBarOverlay`；宽 46 是系统定的，高也给 46，指着「关闭」时那块红是方的）。顶栏高 47 = 按钮 46 + 底下那条线（`electron/main.ts` 的 `BUTTON`、`header.css`、`control/layout.py` 的 `TOP` 一起改），两边的图标在一条线上、红块正好到底，顶栏按 `--window-buttons` 让出地方，最窄的窗口（600）开着侧栏时按钮挤一挤也不伸到它底下
- **样式一律带 `#side` / `#top` 前缀**：几份 CSS 拼在一起，短名字会和别处撞

## 右侧面板（web_panels.py、web_task.py、web_background.py、web_bodies.py、web_docs.py + web/src/panels）
两块各多宽、停靠还是浮层、谁让位由 `control/panels.py` 定，任务面板写什么由 `control/task_view.py`、后台任务页和停一条命令的先后由 `control/background_view.py` 定，见 [core.md](core.md)「控制逻辑」。
- **点击要落在画出来的那一份上**：每条命令、每个标签、步骤、文件、「撤销任务切换」各有一个编号，由 Python 发、只认它自己、不给别人用。
  - **停命令**停的是按钮画出来时看着的那条：列表刷新、选了别的、换了会话或筛选都一样；停之前按编号重新核对，已经不在列表里的整个不算。网页那边换看一条就把那排按钮整个重建，按下和松开之间换了人不算点
  - 任务面板的编号带着「第几次换会话」（按会话的运行期令牌认，「新对话」会把会话对象回收再用），换过会话才到的不算；「撤销任务切换」还要再核对一遍切换记录——横幅刷新之前模型可能又切了一次
  - 要打开的网址、路径都由 Python 查自己那份，网页不传
- **命令输出只发新增的那一截**（`bgOutput(cut, text)`）：注册表最多留二十万字、边跑边丢开头。按「总共读到第几个字」算出开头丢了多少、后面多了多少，再和手里那份逐字核对，对不上就整份重发，不丢段。网页那边（`output.ts`）这块 DOM 不归 React 管：按行切成一段段，添字只动最后一段，选中的字才留得住。二十万字时界面线程每次刷新约 1.5 毫秒
- **跟随到底**：往上翻了才停，框变矮、重新排版不算；翻着的时候开头丢掉几行，眼前的不动（自己补滚动位置，关了浏览器的 `overflow-anchor`，不然补两遍）
- **看不见就停刷新、不停命令**：`WebBackground` 是文件面板里一个占位的标签页，跟着露出来、藏起来；窗口收进托盘也算看不见
- **浮层盖不住侧栏浏览器的网页**（它在界面页上面）：任务面板当浮层时，被压住的网页只露浮层左边那一截，里面不重排，看上去和真盖着一样
- **浮层压着对话区时确认卡不收键盘**（`Cards.cover`，Python 这边是 `WebCards._take_keyboard`）：卡可能只露一条边，盲按 1、回车不能放行；Esc 往外传，先收起浮层，露出来以后重新等半秒。看得见的那截照样能点
- `#chat` 上有 `isolation: isolate`：里面的 z-index 只在里面比。少了它，输入框会压到浮层上面
- **标签条、提示条、每种标签的内容都归界面页画**，侧栏浏览器的网页由主进程画在留出来的那块上（`fileShell.body` 是 `site`，工具条这些照样归界面页）。标签在 `stack` 里是一个占位的，跟着露出来、藏起来，`fileShell` 的 `body` / `at` 告诉网页现在画哪种、哪一份。网站只有标题（纯文本）和图标的像素（重新编码过的 PNG）到界面页上
- **`WebFilePanel` 是 `FilePanel` 的子类**：标签怎么开关、浏览器标签怎么跟着走都用它的，只换掉画的那几个方法；`tabs` 是 `_Tabs`（一列数据，换位、关掉以后停在哪有测试逐步对着）
- **内容区等网页说画好了再挪**：浮着的网页一挪就上屏，界面页要晚一两帧。每次说摆法带一个序号（`layout` 的 `seq`），网页画出来报 `painted(seq, 窗口大小)`，内容就挪到**那一次**该在的地方（`WebPanels.aim` / `land`）。不再该占的地方马上让开，绝不伸到外壳外面。网页一直不报（窗口被挡住）就 120 毫秒后照挪。窗口收进托盘时面板并没有关：内容区照摆不清空（灵犀在托盘里也会打开网页），只有面板自己关了才清，等下次外壳画好再露。
- **外壳顶上几行的高矮两边都写了**（`web_panels._TABS` 那几个数、`panels.css`），改一边要改两边，`test_the_content_fits_the_hole_in_every_state` 量着核对
- **拖宽**：网页只报鼠标在哪（`grabEdge` / `dragEdge` / `dropEdge`），多宽由 Python 定。按住以后指针归那条边（`setPointerCapture`），拖到浮着的网页上面也不断；用 `pointerrawupdate` 而不是 `pointermove`，后者攒到下一帧才发，来回就多一帧
- **一行里有几块占位的**，一块块摆：摆到一半就告诉网页会先错一次。占位控件动了只叫 `place_soon`，这一轮过完说一次（画面在这之后才画，不晚一帧）
- **页面反复崩、不再重来时内容一起藏起来**（`show_content`）：标签条和 × 都没了，浮着的内容会盖在那儿关不掉。标签都留着，重新加载就回来

### 文件差异和文档预览
每行画成什么、停在哪一行由 `control/diff_view.py`，预览什么时候转、停在哪一页、放多大、写什么由 `control/doc_view.DocDesk` 定，见 [core.md](core.md)「控制逻辑」。
- **每开一份一个新编号，关掉就作废**（`WebBody.key`）：迟到的点击找不到人。文档每转一次 `n` 加一，翻页、缩放、要图都带着它，按旧的那份点的不算。打开哪个文件由 Python 查自己那份，网页不传路径
- **差异整份放进页面，不只放看得见的**：每 50 行一块，块上 `content-visibility: auto`，看不见的浏览器不排版，但字都在，选中、复制、翻到底都是真的。种类一样的几行是一个元素。先量好最宽一行有多宽，不然横着滚到一半会变长、底色会断。这块 DOM 不归 React 管（`diff.ts`）
- **有一行超过两万字就不上色**（`COLOUR_MAX`，同 VS Code）：四十万字一行的压缩脚本要排三秒、涨到七百 MB；不上色 0.1 秒
- **面板可能比正文晚露出来**（摆法是另一批发的）：滚到哪一行要等 `ResizeObserver` 说真有大小了再做，不然滚不动，静悄悄停在开头
- **拖着选字自己接管**（`picking.ts`）：鼠标滑出正文时选到离它最近的字，停在外面接着滚。浏览器自己会一下选到文件末尾，松手时还会把对话里的字选进来（实测）
- **复制走自己那份**（`pickedText`）：行号不算，块和块之间不多出换行
- **「调试」标签**（`web_debug.py`、`Debug.tsx`）：看不见时只记不发；完整记录（JSON）可能有几 MB，点开才发，分段画、看不见的不排版。全是模型、工具、网页来的字，只当纯文本。
- **看文件不抢输入框的键盘**（`panels/held.ts`）：点一下、选了字，松手键盘就还给刚才打字的地方，选中的样子用 CSS 高亮自己画，Ctrl+C、Ctrl+A、右键照样认它；打了字、在别处按了鼠标就不选了。**键盘不能等打字时再切回去**：输入法只在能打字的地方才开，按下第一个字母才切的话，那个字母直接成了英文（实测 `ImEnabled` 是关的）
- **正看着文件时来的确认卡不拿键盘**（`shared/reading.ts`、`Cards.busy`）：最近一次点、滚轮在正文上就算在看，回车、1 不是给卡的，点一下卡才算；在别处点了、打了字就不算了
- **画 PDF 只走 `src/pdf_pages.py`**（pypdfium2，和 Chrome 里那个是同一个引擎）：预览、给模型看文档都用它（有测试守着）。**PDFium 不能几个线程同时用**，哪怕是两份不相干的文档，所以全在一把锁里；打开的要自己关，留给垃圾回收会在锁外面关
- **页面图按需画**（`pdf_tiles.py`）：网页报看得见的几块（边长 1024 个屏幕像素），Python 画好以 `data:` 图发过去。画和压 PNG 都在一个后台线程，一块接一块；画的时候不攥着解释器锁，界面线程最长停 2 毫秒。又说了一遍要什么，之前没画的就作废，飞快翻过去的页不补画
- **只有眼前几页在页面上**（`pages.ts`），走远的连图一起扔。位置和大小按屏幕像素取整，图和格子一比一。换大小、重新转过时旧图拉伸着顶上，新的来齐了再换，不闪白
- **退出前要停干净**（`pdf_tiles._stop`）：正画着时退出，解释器收尾会段错误、还拖八秒（实测）
- **按住 Ctrl 滚**：网页内核会把整个界面放大，和 Python 的摆法错开（实测）。整页拦下（`main.tsx`），文档预览自己接着用它缩放
- **关标签时结果可能已经排在队里**，断开信号挡不住（`WebDoc._on_done` 看 `key` 还在不在）
- PDF 只有像素到页面上，里面的脚本和链接到不了；网页照旧不联网、不读文件
- 测试：规则 `test_pane_rules.py`，窗口 `test_pane_window_rules.py`，真页面 `test_web_files.py`

## 输入区
消息在 `#scroll` 里滚（不是整页滚），输入区在它下面，两块一起在 `#chat` 里，滚动条只在消息旁边。菜单、`/` 和 `@` 列表从输入框往上弹、盖住消息，所以两块在同一页，空白页和「回到底部」也是。
- **草稿有两份，网页那份是真的**。窗口上的 `entry` 是 `WebEntry`：内容是网页最近一次报上来的
  - Python 要改（发出去后清空、填建议）用 `setPlainText`：先改自己这份、**版本号加一**，把「以为的原文」一起发过去。网页比它多打的字留在后面，再按新版本号报一次；旧版本号的报告不收——不然刚清空又被路上那份旧草稿填回来
  - 插入（粘贴、拖进来的文件）用 `insertPlainText` / `insert_block`，由网页插在光标处，Ctrl+Z 能撤销
  - 超过两万字不一字一报，停一下再报；点发送之类的动作前先补报（网页里的动作一律经 `editor.tell` 发）
- **输入框是原生 `<textarea>`，React 不回写它的值**：输入法选字期间被回写会打断。选字期间不报字（没选定的拼音不算打了字），这时的 Enter 不算发送。@文件 的底色是后面垫的一层同样排版的影子
- **列表要问 Python 才有**（命令每次重读文件，目录由它列）：回答没到时按的 Enter / 方向键先记着，到了再按顺序做，不然打得快会把 `/pl` 当消息发出去；回答带着问的是什么，对不上就不用
- **菜单里有什么**由 `ModelMenuMixin._menu_content` 给，**排队面板画什么**由 `control/queue_view.describe` 给，网页只画
- **别贴着网页底边画线**：缩放 150% 时网页高度可能差半个物理像素，最底下一行会被裁掉（最大化时输入框的下边框就这样没过）。`.composer` 底下留了 3px
- **按钮不留焦点**（`mousedown` 里拦下）：留着的话之后按空格会再点一次，运行中就是误停。菜单开着时键盘归它，收起后还给输入框；列表和菜单接了的 Esc 不再往外传，没接的回到主窗口（停止、关搜索、收起浮层）
- **没人接的 Esc 由网页报**（`main.tsx` 的 `escape`）：窗口据此收浮层、关搜索、停下这一轮
- **粘贴、拖放、选文件都由 Python 读**：网页只说「要粘贴」；拖进来的由主进程报路径，接在正文后面；`@` 列表选中时只报名字，而且必须是刚列出来的那一层里的（`_Files.pick`）
- **页面重新加载**：`WebComposer._shown` 记着每样东西上次发的，照着再发一遍；草稿等新页面就绪才填，免得漏掉旧页面最后报的几个字

## 等用户点的卡（web_cards.py + composer/Cards.tsx）
写文件、跑命令之前的最后一道闸：**宁可多问一次，绝不能误放行**。谁能放行、能不能记住、归哪个会话在 `control/cards.py`，卡上写什么在 `control/card_view.py`，见 [subsystems.md](subsystems.md)「确认卡」。画在网页里才有的风险，规矩在这里：
- **点击要对得上号**：每弹一次换一个编号，网页报回来的带着它（`CardDesk.press`）。旧卡的迟到点击、重复点击、被取代的、切走会话后才到的，编号对不上就丢掉。提问卡切题不换编号，所以选择和「下一题」还带着第几题
- **没给的选项整个当没点**：网页报了一个这张卡没给的（比如危险命令上的「记住」），不降级成「允许」
- **打字时弹出来不抢键盘**。抢的话正打着的 1 会变成「允许」、回车会批准方案（`Cards.tsx` 的 `busy` / `settling`）：
  - 输入框里有字、两秒内按过键（刚发出去、输入框空了也算：常有人接着打下一句）、正在选字、开着菜单、焦点在别的输入框或侧栏浏览器里、正用键盘在侧栏和顶栏里走：键盘留在原处，卡上写「先点一下这张卡，快捷键才管用」，点了卡才接 1 / 2 / 3、Enter、Esc
  - **刚出来的半秒里点击和按键都不算**（Esc 除外：它是拒绝，急着停下来的人会连按），这期间还在按就重新等，按钮发灰看得出来：双击「允许」的第二下落不到紧接着弹出的下一张上。旁边的卡收起、对话区藏过再露出来也重新等——按钮会挪地方
  - 按住不放的重复按键不算；按到不是快捷键的字，键盘还给输入框，字也落在那里
  - **卡接快捷键时，焦点其实留在输入框里，由输入框代接**（`keyForCard`，卡上挂着 `.keys`）。焦点真挪到卡上的话，那里不是打字的地方，内核告诉系统「不要输入法」：接着打中文，第一个字母直接成了英文，再把焦点还回去已经晚了（实测）。每按一个键都按上面那几条重新看：输入框空着、没在选字（`isComposing`、`keyCode` 229 一律不算）、没刚打过字、没被盖住、没在看文件才归卡；一旦开始选字、按了别的字、进了字、在别处按了鼠标、焦点走开过，就不再代接（`letGo`），要点一下卡才算
  - 点了卡也一样由输入框代接；输入框里写着草稿、或者在卡上选了字的，焦点才真的在卡上
- **Enter 是哪一项由 Python 看**（方案卡）：写了意见马上回车时，网页上的按钮状态还没跟上，网页自己判会把「按意见改」报成「批准」
- **填了一半的在 Python 手里**（`card.form`，随打随报）：切走会话、页面重来，都照着它原样再画。「其他」框会被 Python 清掉（选了选项、切了题），所以带版本号，旧版本打的字不收
- **网页说画出来了才算数**（`cardDrawn`）。等 8 秒没听到、页面反复崩、加载不出来，都按没同意处理（见「外壳」的「没有人能点就是没同意」）
- **放大浏览器时**对话区藏着，页面照样画、照样报。面板顶上的提示条由 `_show_card` / `_hide_card` 通知（`_sync_expand_banner`）
- **窗口矮的时候**先压排队面板，再压卡中间那块（在里面滚），按钮和输入框总是完整的
- 样式名别和消息区撞（`.wait` 撞过：内容全挤在中间，点击、按键的测试照样过），`test_card_fills_the_column_like_the_box_does` 守着

## 弹窗和菜单（control/popups.py + web_popups.py + web/src/popup）
确认、提示、报错、填字、多选一、看全文、编辑固定限制、所有右键和「⋯」菜单、角色和项目菜单。
- **入口**是 `dialogs.question / confirm_danger / choose / get_text / show_text …` 和 `context_menus.make_menu` / `add_item`（[subsystems.md](subsystems.md)「弹窗和右键菜单」）。菜单是 `WebMenu`（一列普通的数据），图标给 `add_item(icon=文件名)`，网页自己按名字画
- **等结果用嵌套的事件循环**（`WebPopups.wait`）。等的时候别的会话照跑、又来一个就叠上去。**一定等得到**：页面崩了、换过页、八秒没画出来、断线、要退出，`PopupDesk` 从上往下全按取消结束，循环跟着停；没人能点的时候新来的当场算取消，不进循环
- **算不算数由 Python 定**（`control/popups.py`）：每开一个换一个编号，对不上、已经关掉、不是最上面那层的都不算；网页只报按了哪个按钮的编号，没给过的、灰着的不收；危险操作回车一律等于取消；刚露出来不到半秒的只收取消
- **弹窗开着时底下的点击不算**（`WebPopups.lets_in`）：Python 已经弹了、网页还没画出来的几毫秒里，点到底下的「允许」「发送」要丢掉。打了什么字、滚到哪了这类照收。加了新事件要在 `STILL` 或测试的 `HELD` 里二选一（`test_every_event_is_either_a_report_or_held_back`）
- **键盘**（`popup/keyboard.ts`，在 `main.tsx` 里排第一个导入，按键先归它）：
  - 只归最上面那个，底下的输入框、确认卡、窗口的 Esc 都收不到；焦点被别的代码拿走了就拿回来；Tab 只在里面转
  - **不抢正在打的字**：弹窗来的时候用户在打字、在选字，焦点留在原处，字照样进去，回车不算。停手两秒后才拿键盘，而且不停在按钮上，要点一下或按 Tab 才接回车、空格。用户自己点出来的马上拿
  - 刚露出来的半秒里点击、回车、空格不算，还在按就重新等；Esc 和 × 只会取消，随时都算
  - 收起后焦点回原来的地方；确认卡重新等半秒，而且要点一下才接快捷键
- **字一律当纯文本**。复制的是 Python 自己那份，网页只说要复制
- **要填的框**：`typed` 回一行字数、能不能交，`submit` 回没成的原因、留在原处（编辑固定限制，规则在 `control/pinned_limits.py`）
- **文字框的右键菜单**：由网页自己做（`fieldDo`），剪切、复制到的字报回来由 Python 写剪贴板，粘贴的字由 Python 读
- **看大图**（`Picture.tsx`、`WebPopups.picture`）也是弹窗的一种，所以盖着时底下按不到、来的确认等着。先压暗，图在后台线程里照窗口缩好了再补上来（`web_thumbs.enlarge`，几 MB 的截图不整张发过去）；不等结果，不进嵌套循环。双击缩略图的第二下不会把它收了
- **对话内搜索**（`messages/SearchBar.tsx`）整个在网页里，Python 只说开和收
- **窗口的快捷键**（Ctrl+F、F3、F12）由 `main.tsx` 接
- **选文件、选文件夹、另存为**（`shell_files.FileDialog`，从 `desktop.py` 拿）：由主进程开系统的对话框。路径只从主进程来（`picked`），不经过页面；选的时候一样算弹窗开着
- 编辑、回退对话时对话框开着换了会话、又跑起来了、那条不在了：这次不做（`TimelineMixin._timeline_moved`）
- 测试：规则 `test_popups.py`，窗口 `test_shell_popups.py`，组件 `popup.test.tsx`，真后台退出 `test_shell_run.py`，真 Electron `test_shell_electron.py`

## 设置窗口和三个编辑框（control/settings_form.py 等 + web_settings.py + popup/Settings.tsx、Form.tsx）
设置、自定义模型、自己的命令（`/` 列表里的「新建命令」、气泡上的「存成命令」也走它）、钩子。是弹窗的两种（`kind`：`settings` / `form`），编号只用一次、叠放、键盘、没人能点就是取消，全是上一节那一套。
```
src/control/settings_form.py    # 有哪些页哪些项（PAGES）、怎么读、怎么核对、怎么存进 config.json；自定义模型改到一半的草稿
src/control/settings_view.py    # 开着的一次设置：画什么、每一行的编号、交上来的怎么存
src/control/settings_lists.py   # 权限规则、命令、钩子、自定义模型四张列表写什么；撤销、开关怎么做
src/control/edit_forms.py       # 三个编辑框有哪些框、选了时机别的框怎么变、填的怎么变成一条
src/control/form_view.py        # 一个字段发给网页长什么样、交上来的怎么查（take）、密钥只给末四位
```
- **加一个设置项**：在 `PAGES` 里加一个 `Item`；再到 `test_settings_form.EACH` 补上改成什么、管哪个常量（不补会报）
- **填了什么留在网页里，点「保存」才一次交上来，只交动过的**。取消、Esc、×、页面崩了、换页、退出、后台没了，config.json 一个字节都不动。自定义模型改到一半的在 Python 手里（`ModelsDraft`），同样要点「保存」。有没保存的改动时关掉不问
- **命令、钩子、权限规则当场生效**，不等「保存」。设置里只有 `SetAction` 列的那些动作，没有放行、信任的口子；存到本项目的钩子第一次跑之前照样要问
- **存（`settings_form.update`）**：重读磁盘上最新的那份，只改交上来的几项；先写临时文件再替换，替换前再看一眼，别人刚改过就在他那份上重来（最多五次）；没变化就不写。写不进去时原文件不动、说清楚、框留着。文件在但读不出来（手改坏了）就不写，免得盖掉；没了就用打开时读到的那份当底子。自定义模型按条合并，同一条两边都改过就不收，请用户重开
- **密钥**：
  - 表单里只有「填过没有」和末四位（不到 12 个字的连末四位也不给）；点了眼睛才由 `formReveal` 单独要那一个，收起来网页就丢掉；盖在底下的框不给
  - 没动过的不交，原样留着；点「清空」、或者看着它删光，交上来的是空的，真的清掉。打了新的又删光算没动过
  - 不进日志：`formSave` 处理出错时只记哪种错、错在哪一行，不记内容也不记报错的话（`WebMessageView._on_post`）；热更新出错的那段先打码
  - 遮着的时候右键不给剪切、复制
- **交上来的不可信**（`form_view.take`）：不认识的项、类型不对、不在下拉框里的、灰着的选项，整份不收。数字的范围也查，不在范围里的 `config.py` 会悄悄换成别的，不如当场说
- **列表里每一行有个编号，重列一次全换新的**，晚到的点击落不到别的行上
- **开着的时候**：
  - 来了确认卡：送到了但盖在底下，点不了，不算同意也不算拒绝；设置底栏写着「灵犀在等你确认，关掉设置就能点」。通知照弹
  - 又来一个弹窗：叠在上面，先答它，这时交上来的保存不算
  - 换了会话、项目：设置照开着，「本项目」一直是打开时那个
  - 别处改了 config.json：热更新照常，这里没动过的项不会盖掉它
- **选了时机别的框跟着变**是一张表（`swaps`）随表单发过去的，不来回问
- 下拉框是原生的 `<select>`：滚轮经过不改选中项（实测）；并排几块选一块是原生单选框，方向键归浏览器管——`keyboard.ts` 在最前面截着按键，组件里自己写 `onKeyDown` 收不到
- 深浅色：原生控件（勾选框、拖高的小角、下拉列表）看 `color-scheme`，由主题变量 `--scheme` 给
- 测试：规则 `test_settings_form.py`（逐项改、存、热更新），窗口 `test_shell_settings.py`，组件 `settings.test.tsx`，真 Electron `test_shell_settings_run.py`

## 外壳（electron/、src/shell_*.py、src/ui/shell_*.py）
`python main.py` 起的就是它（`src/open_shell.py`；要先 `python scripts/get_electron.py` 下载一次 Electron，自己的数据在 `chat_memory/shell`）。`python scripts/run_shell.py` 用假模型、数据在 `.shell-data/`，不碰平时的（`--config` 给的那份也是抄一份来用，在设置里保存改不到原来的）。
```
electron/main.ts        # 开窗口、起后台、两边传话；page.ts 界面页怎么给、怎么关死；preload.ts 页面唯一的口子
electron/outside.ts     # 窗口外面的：托盘、气泡、闪任务栏、系统的确认框；place.ts 窗口上次摆在哪
electron/print.ts       # 把后台给的 HTML 排成 PDF
electron/backend.ts     # 后台子进程；drive.ts 自动检查用的遥控（平时不加载）
electron/browser*.ts    # 侧栏浏览器：网页由 Electron 开，见 subsystems.md「侧栏浏览器：网页那一头」
src/shell_main.py       # 后台入口：整个应用照跑，没有窗口
src/shell/app.py        # ShellApp：窗口在 Python 这边的样子，继承 ui/ 里的各个 mixin
src/shell_pipe.py       # 管道：标准输入输出，一行一条 JSON；win_job.py 后台没了把它起的一起带走
src/control/presence.py # 窗口露没露着、在不在最前，藏着时点的算不算；leaving.py 退出、重启前问不问；notices.py 通知说什么、什么时候说
src/ui/shell_view.py    # 网页那一头：ShellMessageView / ShellCards；shell_clipboard.py 剪贴板；shell_files.py 选文件、用系统的程序打开
```
- **管道占下标准输入输出**（`take_stdio`）：原来的位置换成空设备和标准错误，print、子进程的输出混不进来，子进程也继承不到这两个句柄——拿着的话后台没了外壳都等不到「断开」
- **页面发来的整条当一个字符串包起来再转**（`{n, post}`），外壳自己的话是另外的键：页面里夹带换行也冒充不了外壳
- **每加载一次页面换一个编号**，点击带着它；旧页面、上一个后台的迟到点击不收
- **没有人能点就是没同意**（`ShellCards.give_up`）：页面崩了、被换成 about:blank（内核不问就跳，实测）、八秒没画出来、反复崩，等着的卡都放掉，之后来的也当场放掉，直到页面回来
- **断线、真的退出**（`ShellApp.close_down` → `CardDesk.shut`）：显示着的、停靠在各会话上的、之后才到的一律没同意；都停下、收掉子进程；十秒退不完直接结束自己
- **不留没人管的子进程**：后台自己进一个「句柄关了就全结束」的作业（`win_job.bind`），被杀、崩了都由系统带走它起的（用户点开的外部编辑器除外，它起的时候说了要脱离）；正常退出先逐个停，**有一步没能确认收干净就不撤这条规矩**；都停干净以后 `let_go`，用户让它 `start` 起来的程序留着。通过 COM 起的 Office 不在里面，照旧由 `cleanup_leftovers` 下次启动时认领
- **打包**（`installer/build_shell.py`）：Electron ＋ 页面 ＋ PyInstaller 打的后台拼成一个文件夹，双击就能用。安装程序（`installer/build.py`）装的就是它。`electron/where.ts` 分清是源码跑还是打好的包：**包不听 `LX_SHELL`、不给人接调试口**，`RunAsNode`、`NODE_OPTIONS`、`--inspect` 在 exe 里关掉，遥控（`drive.ts`）只进 `--check` 的包。改了 `electron/` 里按文件名加载的东西，`test_shell_package.py` 会核对包里有没有带上
- **排 PDF 由外壳做**（`electron/print.ts`、`shell_print.py`）：`write_document` 出 PDF 走 `pdf_web.outside`。不露面的窗口、单独不落盘的会话，不跑脚本、只放本地文件和 `data:`、嵌的网页不加载；HTML 和 PDF 都走临时文件夹，不经过界面页。做不成就报错说原因
- **后台用 `detached` 起**：不进 Node 给子进程建的作业。进了的话外壳一被杀，系统马上杀后台，来不及存会话、退 Office、跑 SessionEnd 钩子。用系统程序打开文件、网址由外壳去开，不然会跟着后台一起被结束
- **没有界面可问的一律按没答应**：网站弹的框、下载、登录画在浏览器标签自己那一块里（见 subsystems.md），那个标签没了、页面没了就是没答应。
- **点 ×、Alt+F4 先问**（`Leaving.close`，用户 2026-12-24 要的）：收进托盘还是退出，写明在跑什么，能勾「记住我的选择」（`ui_prefs` 的 `shell_on_close`，托盘菜单的「点 × 时重新问我」改回来）。回车是收进托盘，Esc 是不关了；页面崩了问不出来、后台 4 秒没回话就收进托盘，绝不当成选了退出
- **收进托盘、最小化不等于没人能点**（`control/presence.py`）。收起来以后对话、命令、等你点的都原样留着：
  - 主进程报 `stand: [露没露着, 在不在最前]`，页面发来的每一条前面也核对一遍，漏听了哪个窗口事件不会一直错着。`ShellApp` 自己永远「露着」（`isVisible`），别问它
  - 藏着时页面被内核放慢（五分钟以后定时器一分钟才走一次），所以那 8 秒**停着不走**，卡和弹窗一直等；露出来还画不出来才放掉
  - 藏着时网页发来的动作一律不算，只收 `REPORTS`（打了什么字、画好了没有）。加了新事件要想清楚归哪边
  - 重新露出来：点击重新等半秒（网页一道，Python 短一点再一道，拒绝照收），快捷键要点一下卡才归它；弹窗不停在按钮上
  - **图标挂没挂上要问系统**（`Outside.there`）：Windows 不收的时候 Electron 不报错，当真的话点 × 窗口就没了、也找不回来。启动时、每次收起来之前都核对，没有就重挂一次，还不行就照退出办。实测 Electron 放在 `D:\lingxi-code` 里面就挂不上，同一份放到别处就行，原因在 Windows 那边、没查清，不是权限和文件名
  - 藏着、被挡着时来了要点的卡：**只弹通知、闪任务栏，窗口不自己跳出来**（用户 2026-12-24 定的），托盘图标的提示写着「在等你确认」（`waiting`），「勿扰」时也看得到。确认的通知关了、或者来的是弹窗（它没有通知），才把窗口拿出来（`emerge`），最小化的只闪一下
- **真正退出、重启前先问**（`control/leaving.py`、`main.ts` 的 `wantOut`）。入口是托盘「退出」、说明页上的按钮、没有托盘时关窗口。都是主进程问 Python「能走吗」，Python 回 `go` 才走；`close_down` 是最后一步，不在里面问。平常没人能点算取消，用在这里会变成退不掉，所以：

  | 情形 | 走哪条路 |
  |---|---|
  | 没有在跑的 | 直接走 |
  | 有在跑的 | 画在网页上问，默认取消；连点只是把框再拿到眼前 |
  | 页面崩了、反复崩、八秒没画出来 | `popup.dropped` 和「点了取消」分得开，Python 回 `outside`，主进程用系统的框问 |
  | 后台 4 秒没回话 | 主进程用系统的框问；后台又回话了就收掉那个框 |
  | 后台没了、没能打开、还在加载 | 没有任务，直接走 |
  | 正在重启 | 直接改成退出 |
  | 关机、注销、安装程序要换文件（`session-end`） | 不拦、不问，当场等后台收拾完，最多 4 秒。这个事件一完 Electron 就结束自己，写成异步的来不及 |
- **重启只换后台**：同一个外壳等旧的后台退干净（数据让出来）再起新的，托盘、窗口都不动。没等就起会被当成「已经有一个」
- **通知用托盘的气泡**，不用 Electron 的 `Notification`：碰它一下（连 `isSupported()` 都算），Electron 45 就往开始菜单写快捷方式、往注册表写 CLSID（`windows_toast_activator.cc`）。`test_the_shell_never_touches_electrons_own_notifications` 守着；打包时有了正式的快捷方式再换
- **只开一个**有两层：Electron 的（按 `userData`）管再点图标，把窗口拿出来，正在退的话收拾完接着开；Python 的（`single_instance`，按数据目录）管和别的灵犀（包括装着的旧版）抢同一份数据，把那个窗口叫出来、自己退，叫不应就说清楚，绝不两个一起用
- **后台没了**：窗口换成说明页，不在最前就再弹一条（不看通知设置）。没有后台时关窗口就是退出，没东西可留
- **窗口位置**存在 `userData/window.json`，标题栏那一条落不到现有屏幕上的只留大小
- **启动画面**（`web/src/shell/boot.css`，写在 `page.html` 里）：窗口一秒就开，后台要十来秒，颜色、图标、列表都等它给。第一批（带 `setup` 的那批，什么都齐了）到之前页面是 `body.boot`：只画「正在启动…」，别的藏着、按不到。底色和字色用上次主题的，外壳记在 `userData/look.json`
- **窗口被盖住也不停画**（关掉 `CalculateNativeWinOcclusion`）：不然灵犀在后台点侧栏浏览器，页面收不到
- **侧栏浏览器的网页是盖在界面页上面的单独一层**（`src/ui/shell_browser.py` 的 `place_site`）：画在文件面板给内容留出来的那一块，工具条这些界面页自己画，挪动照旧等界面画到了再挪；弹窗、盖得到它的菜单开着时整个收起来、垫一张截图（先说收、再画弹窗，走同一根管道不会乱），任务面板的浮层压着时只露没被压住的那截、里面不重排。它的界面见 subsystems.md「浏览器的界面」
- **键盘在网页里时界面看不见**，由主进程说一声（`main.ts` 的 `siteFocus` → `lx-elsewhere`）：确认卡不再接快捷键、新来的弹窗等停手两秒；正拿着键盘的网页被收起来，也等停手两秒才把键盘给界面
- **自动检查时**（`quiet`）窗口在屏幕外、不碰系统剪贴板、不开系统的选文件对话框：主进程直接回备好的 `picks`。托盘、气泡、闪任务栏、系统的框一样也不真做，本来要做什么记在 `state.did`；`stay` 拦住「自己露出来」，好试一直藏着会怎样
- 测试：管道 `test_shell_pipe.py`，窗口和规则 `test_shell_view.py`、`test_shell_window.py`、`test_shell_popups.py`，真后台进程 `test_shell_run.py`，真 Electron `test_shell_electron.py`（没有 electron.exe 就跳过）。托盘、退出、通知：规则 `test_shell_rules.py`，窗口 `test_shell_tray.py`，真 Electron `test_shell_daily.py`；真藏着等五分多钟的那条要设 `LINGXI_SLOW_SHELL=1`

## 后台里的窗口和界面线程（src/shell/、src/loop.py、src/box.py）
- **`ShellApp`** 把 `ui/` 里的 mixin 拼起来（侧栏、顶栏、模型菜单、斜杠命令、时间轴……），各块的数据算好发给网页，点击转成方法调用
- **界面线程是 `src/loop.py`**：投递（`post`）、`Timer`、`Signal`、`Object`、嵌套等待 `EventLoop`。规矩：
  - 工作线程要动界面的东西只能经 `Signal`（连到 `Object` 的方法上会排到界面线程）或 `post`
  - `Timer.singleShot(毫秒, 主人, 做什么)` 带上主人，主人没了就不叫；连到对象方法的信号也不拉住它
  - 别在界面线程里等工作线程，会互相等死；要等用户点就用 `EventLoop`（弹窗就是这样等的）
- **剪贴板、选文件、用系统的程序打开**从 `ui/desktop.py` 拿，不直接找系统
- **测试**：窗口的规则用 `scripts/fake_shell.py`（真的 `ShellApp`、假的管道，不起 Electron）；要看画成什么样、键盘鼠标真落在哪，用 `scripts/live_page.py`（真的界面页开在不露面的 Electron 里，窗口在测试进程里）；整条真的走一遍用 `test_shell_electron.py` 那几份。没有 electron.exe 时后两种跳过

## 页面里
- **内容在 `state.ts` 的纯函数 `reduce` 里推导**（不碰 DOM、不读时钟，Vitest 直接测）；没变的部分共用同一个对象，组件靠 `memo` 跳过。展开 / 收起这类只关乎画面的状态放组件自己身上
- **一批操作画一次**（`app.tsx` 的 `apply`）。滚动、搜索、定位要看着画面做，先 `flushSync` 画出来再做——Python 靠搜索回执判断前面的都画完了，这个顺序不能乱
- **一处画不出来不能拖垮整页**：React 里没人接的错误会把整页清空，所以每一轮外面套 `Contain`，坏了只有那一轮换成一句提示，内容更新后再试；新的面板也要这样套
- **收着的地方**用 `useDisclosure` 登记怎么打开，搜索命中在里面时 `reveal` 从里往外打开；工具的参数和脚本点开才建，搜之前按 `lazy` 登记补建
- **流式**：`web_markdown.stable_cut` 切出不会再变的部分只追加一次，没写定的尾巴每 40ms 起重渲染，渲染越慢间隔越长；停止或来了别的块时整段再渲染一次

- **打开对话时不等截图**（`web_thumbs.py`）：工具截图的缩略图在后台线程里画（`pictures.py`，圆角和边框由样式画），网页先占着同样大的位置，画好一张补一张（`toolThumb`），后面的先画；画过的留着，再开、换主题不重画。以前全在界面线程里解码，25 张要 0.3 秒。排版和高亮用的库在页面好了 1.5 秒后先备好，不留给第一次打开

## 安全：模型写的、工具输出的都是不可信输入
1. Markdown 阶段原始 HTML 当文字
2. `html.tsx` 按标签 / 属性白名单重建成 React 元素。**`dangerouslySetInnerHTML` 只许图标那一处用**（程序自带的 SVG），`html.test.tsx` 扫全部源码守着
3. CSP 只认带一次性 nonce 的那段脚本、不许任何网络请求；主进程那边这个会话里除了自己的 `lx://app/` 一律不放（`electron/page.ts`）
4. 界面页不许导航、不许开新窗口。`about:blank` 内核不问就放（实测），所以页面被换掉或渲染进程崩了都会重新加载并发 `content_lost`，宿主重画；一分钟内崩超过 3 次就不再重来
5. 网页发回来的只当「用户点了哪个」：图片、生成的文档、结果卡、按钮、菜单项都按编号查 Python 自己存的那份；会带路径的只有「在右侧看这个文件」和正文链接（只在文件面板 / 浏览器里打开，不执行）


## 实测（2026-12-24，打开真实的对话，真外壳，从点击到画出来，第一次 / 再开）
- 12 MB（截图多）：350 → 95 ms / 150 → 15 ms；25 张截图、105 块：475 → 170 / 309 → 45；72 段回复、176 块：308 → 229 / 167 → 111
- 真实的长对话是轮数少、一轮里几十条回复和工具调用（31 个会话里最多 10 轮），不是几百轮。造的 300 轮对话要约 1 秒，时间和轮数成正比：真遇到了再做「先画最后几轮」

## 实测（2026-12-24，文件差异和文档预览，缩放 150%）
- 打开文件，界面线程占用 / 到画出来：1122 行带高亮 57 / 95 ms，2000 行共 35 万字带高亮 198 / 311 ms（多半是解析语法），四万行 59 / 189 ms，一行四十万字 1 / 102 ms
- 435 页的 PDF：到第一页出来 0.18 秒，界面线程停 78 ms（打开加量每页大小）；之后翻页、缩放最长停 5 ms。翻到底时页面进程涨到约 310 MB、放到五倍约 400 MB，浏览器自己会回收；强制回收后回到起点附近，开关二十四次四万行的文件也不涨
- 600 个会话全露出来时切会话，点下去到画完 51 ms，重列一次 3.7 ms
- 帧率跟着显示器走（180 Hz 的屏上量到过 180）；原来的 Qt 界面里网页固定 60 帧，这是换掉它的主要原因
