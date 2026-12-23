# 网页界面（web/ + src/ui/web_*.py）

> Qt 界面正在一块块换成 React + TypeScript。Qt 窗口先留着当外壳，每换一块，旧的留开关能切回。
> 已换：消息区、输入区（含空白页、排队面板），在同一个网页里。`main.py --web-chat` 或 `LINGXI_WEB_CHAT=1` 才用；默认仍是 Qt 版，网页起不来自动退回，见 `ChatUI._make_message_view`。
> 还是 Qt 的：确认类卡片（先放在网页下面）、侧栏、顶栏、右侧面板、对话框。

## 工程
```
web/                       # 只有改界面时才需要 Node；跑灵犀、跑 pytest、打包都不用
  src/protocol.gen.ts      # 生成的，不手改
  src/shared/              # 各块共用：bridge 通道、html 不可信内容、ui 图标 / 按钮 / 展开收起、clock 走秒、format
  src/main.tsx             # 入口：一批操作按名字分给下面两块
  src/messages/            # 消息区：state 状态推导 → app 应用操作 → Round / blocks / Tools / ResultCard / Welcome 画
  src/composer/            # 输入区：editor 输入框 · lists 两种列表的状态机 · app 应用操作和整块布局 · 其余是画的
  build.json               # 源码和产物的指纹
src/ui/web/messages.{js,css}   # 构建产物，一起提交（逐字节比对，见 .gitattributes）
src/ui/web_protocol.py     # 两边消息的唯一定义
src/ui/web_message_view.py # Python 端：接口同 MessageView；页面、通道、崩溃恢复都在这里
src/ui/web_composer.py     # Python 端的输入区：接在 WebMessageView 上（view.composer）
src/ui/web_markdown.py     # Markdown → 语义化 HTML、代码着色、流式切分
```
- **改了 `web/` 源码**：`python scripts/web_build.py`（类型检查 + 构建 + 记指纹），产物一起提交。忘了构建或手改产物，`test_web_protocol.py` 和 `installer/build.py` 会报出来；CI 从源码重新构建一遍逐字节比
- **改了协议**：改 `web_protocol.py`，跑 `python scripts/gen_web_protocol.py`，再构建
- **依赖**：版本写死、`npm ci` 按 lock 装、安装脚本一律不跑（`web/.npmrc`）；新加的包至少发布一周以上

## Python 和网页怎么分工
- **Python 定，网页画**。工具成败（直接借用 `ToolCallCard._command_outcome`）、摘要、Markdown、恢复说明拆分都在 Python 算好，网页不重写规则
- **通道是 QWebChannel，不开本机端口**：操作攒成一批 JSON 发过去（`_Channel.ops`），点击发回来（`_Channel.post` → `_got_<事件名>`）。页面没就绪时排队。每条操作、每个事件都写在 `web_protocol.py`，`test_every_op_python_sends_fits_the_protocol` 把真发出去的逐条核对
- **网页发来的事件排队处理**（`QueuedConnection`），不在通道的调用里直接做：处理时弹了对话框（嵌套事件循环），堵在里面的话网页后面的消息一条也到不了（实测）
- **规则在 `src/control/`**（发送、排队、准入、继续任务）：换输入区、确认卡时实现 `ui_port.ControlUI` 里对应的几个方法，不重写判断，见 [core.md](core.md)「控制逻辑」
- **接口和被换掉的 Qt 控件一样**，宿主照常 `chat_area.xxx()`。例外由宿主认能力、不认类：`semantic_html`、`result_card_class`、`find_text_async`（网页里搜索是异步的）。`test_has_everything_the_host_uses` 扫 `src/ui` 核对，给消息区加方法两版都要加

## 输入区
消息在 `#scroll` 里滚（不是整页滚），输入区在它下面，滚动条只在消息旁边。菜单、`/` 和 `@` 列表从输入框往上弹、盖住消息，所以两块必须在同一页，**盖在网页上面的 Qt 控件会挡住它们**——空白页和「回到底部」因此也画在网页里。
- **草稿有两份，网页那份是真的**。窗口上的 `entry` 是 `WebEntry`：接口取宿主用到的那几个 QTextEdit 方法，内容是网页最近一次报上来的
  - Python 要改（发出去后清空、填建议）用 `setPlainText`：先改自己这份、**版本号加一**，把「以为的原文」一起发过去。网页比它多打的字留在后面，再按新版本号报一次；旧版本号的报告不收——不然刚清空又被路上那份旧草稿填回来
  - 插入（粘贴、拖进来的文件）用 `insertPlainText` / `insert_block`，由网页插在光标处，Ctrl+Z 能撤销
  - 超过两万字不一字一报，停一下再报；点发送之类的动作前先补报（网页里的动作一律经 `editor.tell` 发）
- **输入框是原生 `<textarea>`，React 不回写它的值**：输入法选字期间被回写会打断。选字期间不报字（和 Qt 一样，没选定的拼音不算打了字），这时的 Enter 不算发送。@文件 的底色是后面垫的一层同样排版的影子
- **列表要问 Python 才有**（命令每次重读文件，目录由它列）：回答没到时按的 Enter / 方向键先记着，到了再按顺序做，不然打得快会把 `/pl` 当消息发出去；回答带着问的是什么，对不上就不用
- **菜单里有什么、排队面板画什么**，两版用同一份描述：`ModelMenuMixin._menu_content`、`queue_panel.describe`。窗口的 `_refresh_model_btn`、`_update_btn_state` 这类方法算好内容，按 `self.web_composer` 是不是 None 决定画到哪边
- **别贴着网页底边画线**：缩放 150% 时网页高度可能差半个物理像素，最底下一行会被裁掉（最大化时输入框的下边框就这样没过）。`.composer` 底下留了 3px
- **按钮不留焦点**（`mousedown` 里拦下）：留着的话之后按空格会再点一次，运行中就是误停。菜单开着时键盘归它，收起后还给输入框；列表和菜单接了的 Esc 不再往外传，没接的回到主窗口（停止、关搜索）
- **粘贴、拖放、选文件都由 Python 读**：网页只说「要粘贴」；拖放由主窗口接（网页和里面收事件的那层都关掉 `acceptDrops`）；`@` 列表选中时只报名字，而且必须是刚列出来的那一层里的（`_Files.pick`）
- **页面重新加载**：`WebComposer._shown` 记着每样东西上次发的，照着再发一遍；草稿等新页面就绪才填，免得漏掉旧页面最后报的几个字
- 和 Qt 版有意不同的几处：进了文件夹再打字只按新打的筛选、默认选第一个匹配的（Qt 版连前面的字一起筛、停在「..」上）；@文件 是垫底色不是改字色；排队消息就地改，不弹对话框

## 页面里
- **内容在 `state.ts` 的纯函数 `reduce` 里推导**（不碰 DOM、不读时钟，Vitest 直接测）；没变的部分共用同一个对象，组件靠 `memo` 跳过。展开 / 收起这类只关乎画面的状态放组件自己身上
- **一批操作画一次**（`app.tsx` 的 `apply`）。滚动、搜索、定位要看着画面做，先 `flushSync` 画出来再做——Python 靠搜索回执判断前面的都画完了，这个顺序不能乱
- **一处画不出来不能拖垮整页**：React 里没人接的错误会把整页清空，所以每一轮外面套 `Contain`，坏了只有那一轮换成一句提示，内容更新后再试；新的面板也要这样套
- **收着的地方**用 `useDisclosure` 登记怎么打开，搜索命中在里面时 `reveal` 从里往外打开；工具的参数和脚本点开才建，搜之前按 `lazy` 登记补建
- **流式**：`web_markdown.stable_cut` 切出不会再变的部分只追加一次，没写定的尾巴每 40ms 起重渲染，渲染越慢间隔越长；停止或来了别的块时整段再渲染一次

## 安全：模型写的、工具输出的都是不可信输入
1. Markdown 阶段原始 HTML 当文字
2. `html.tsx` 按标签 / 属性白名单重建成 React 元素。**`dangerouslySetInnerHTML` 只许图标那一处用**（程序自带的 SVG），`html.test.tsx` 扫全部源码守着
3. CSP 只认带一次性 nonce 的那段脚本、不许任何网络请求；请求拦截器只放 `data:`
4. `_Page` 不许导航。`about:blank` Qt 不问就放（实测），所以页面被换掉或渲染进程崩了都会重新加载并发 `content_lost`，宿主重画；一分钟内崩超过 3 次就不再重来
5. 网页发回来的只当「用户点了哪个」：图片、生成的文档、结果卡、按钮、菜单项都按编号查 Python 自己存的那份；会带路径的只有「在右侧看这个文件」和正文链接，走的是和 Qt 版同一个入口（只在文件面板 / 浏览器里打开，不执行）

退出时 `shutdown` 按「页面 → 视图 → profile」的顺序拆，Qt 要求 profile 活得比页面久。

## 实测（2026-12-23，真主窗口、真实会话副本）
- 原型对 Qt 版（各两遍，当时机器上有别的测试在跑）：空闲内存 403~405 → 524 MB，建窗口 1.9~2.1 → 2.4~2.5 秒，切长会话看到内容 312~1008 → 325~718 ms；流式九千字主线程间隔 p95 两版都在 18~20 ms
- React 版对原型（机器较空时）：切长会话 227~286 对 253~305 ms，空闲内存 537~540 对 523 MB；同一份内容截图逐像素比，对齐滚动位置后只差走秒和转圈
- 限制：QtWebEngine 不带 H.264 / AAC
