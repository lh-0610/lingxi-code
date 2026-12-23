# 网页界面（web/ + src/ui/web_*.py）

> Qt 界面正在一块块换成 React + TypeScript。Qt 窗口先留着当外壳，每换一块，旧的留开关能切回。
> 已换：消息区（`main.py --web-chat`，或 `LINGXI_WEB_CHAT=1`；默认仍是 Qt 版，网页起不来自动退回，见 `ChatUI._make_message_view`）。

## 工程
```
web/                       # 只有改界面时才需要 Node；跑灵犀、跑 pytest、打包都不用
  src/protocol.gen.ts      # 生成的，不手改
  src/shared/              # 各块共用：bridge 通道、html 不可信内容、ui 图标 / 按钮 / 展开收起、clock 走秒、format
  src/messages/            # 消息区：state 状态推导 → app 应用操作 → Round / blocks / Tools / ResultCard 画
  build.json               # 源码和产物的指纹
src/ui/web/messages.{js,css}   # 构建产物，一起提交（逐字节比对，见 .gitattributes）
src/ui/web_protocol.py     # 两边消息的唯一定义
src/ui/web_message_view.py # Python 端：接口同 MessageView
src/ui/web_markdown.py     # Markdown → 语义化 HTML、代码着色、流式切分
```
- **改了 `web/` 源码**：`python scripts/web_build.py`（类型检查 + 构建 + 记指纹），产物一起提交。忘了构建或手改产物，`test_web_protocol.py` 和 `installer/build.py` 会报出来；CI 从源码重新构建一遍逐字节比
- **改了协议**：改 `web_protocol.py`，跑 `python scripts/gen_web_protocol.py`，再构建
- **依赖**：版本写死、`npm ci` 按 lock 装、安装脚本一律不跑（`web/.npmrc`）；新加的包至少发布一周以上

## Python 和网页怎么分工
- **Python 定，网页画**。工具成败（直接借用 `ToolCallCard._command_outcome`）、摘要、Markdown、恢复说明拆分都在 Python 算好，网页不重写规则
- **通道是 QWebChannel，不开本机端口**：操作攒成一批 JSON 发过去（`_Channel.ops`），点击发回来（`_Channel.post` → `_got_<事件名>`）。页面没就绪时排队。每条操作、每个事件都写在 `web_protocol.py`，`test_every_op_python_sends_fits_the_protocol` 把真发出去的逐条核对
- **规则在 `src/control/`**（发送、排队、准入、继续任务）：换输入区、确认卡时实现 `ui_port.ControlUI` 里对应的几个方法，不重写判断，见 [core.md](core.md)「控制逻辑」
- **接口和被换掉的 Qt 控件一样**，宿主照常 `chat_area.xxx()`。例外由宿主认能力、不认类：`semantic_html`、`result_card_class`、`find_text_async`（网页里搜索是异步的）。`test_has_everything_the_host_uses` 扫 `src/ui` 核对，给消息区加方法两版都要加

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
5. 网页发回来的只当「用户点了哪个」：图片、生成的文档、结果卡、按钮都按编号查 Python 自己存的那份；会带路径的只有「在右侧看这个文件」和正文链接，走的是和 Qt 版同一个入口（只在文件面板 / 浏览器里打开，不执行）

退出时 `shutdown` 按「页面 → 视图 → profile」的顺序拆，Qt 要求 profile 活得比页面久。

## 实测（2026-12-23，真主窗口、真实会话副本）
- 原型对 Qt 版（各两遍，当时机器上有别的测试在跑）：空闲内存 403~405 → 524 MB，建窗口 1.9~2.1 → 2.4~2.5 秒，切长会话看到内容 312~1008 → 325~718 ms；流式九千字主线程间隔 p95 两版都在 18~20 ms
- React 版对原型（机器较空时）：切长会话 227~286 对 253~305 ms，空闲内存 537~540 对 523 MB；同一份内容截图逐像素比，对齐滚动位置后只差走秒和转圈
- 限制：QtWebEngine 不带 H.264 / AAC
