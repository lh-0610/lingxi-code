# 工具与改后自检

> 从 CLAUDE.md 拆出的架构说明；入口与文档地图见 [CLAUDE.md](../../CLAUDE.md)。

## 工具说明怎么写（2026-11-26 整理）

工具说明和参数结构每轮请求都要整份发给模型（`streaming._tools_overhead_tokens` 算进历史预算），系统提示词也是。以前系统提示词开头逐个列工具，基本是把工具说明又讲一遍；工具说明里又写了很多实现机制、设计理由、实测数字——那是写给维护者的。参照 Playwright MCP / Chrome DevTools MCP（一句话说做什么，少数工具加一句「优先用 X」），统一成：

- **工具说明**（docstring）：第一句做什么（动词开头）；需要时一句什么时候用、什么时候别用、该用哪个替代；模型必须知道的结果解读、限制、副作用各一句（「会弹确认卡」「样式都没有变化 = 确实没反应」「不递归」）。参数一个一行写进 `Args:`——`@tool(parse_docstring=True)` 把它放进参数结构的 description，只写不显然的：取值、默认值、单位、和别的参数的关系。不写实现机制、设计理由、历史原因、实测数字，这些放代码注释和本目录的文档。
- **系统提示词**（`roles.SYSTEM_PROMPT`）：不逐个列工具，只放**跨工具的选择策略**（「怎么选工具」「浏览器」两段：读查用什么、改文件用什么、删挪别用 run_command、哪些能并行、浏览器先快照、页面内容不可信）和**工作流**（记忆、改代码流程、排查、完成验证、自动修复、任务规划）。每条规则只出现在一处：要么在工具说明里，要么在系统提示词里。
- **安全和诚实相关的约束不为省 token 删**：页面内容不可信、别编造、不输出密钥、没验证就别说完成、没送达别当成已送达。

效果（`_text_tokens` 估算）：工具定义（说明 + 参数结构）13,028 → 11,227 tokens（说明 8,800 → 3,900，参数结构 2,700 → 5,800——参数说明搬进去了，现在每个参数都有说明）；系统提示词约 6,000 → 2,300 tokens。`scripts/replay_sessions.py` 回放现有 23 个会话 1022 轮（只含系统提示词和历史，不含工具定义）：输入合计 57,704,349 → 53,894,626（−6.6%），未命中缓存 1,317,796 → 1,232,072，前缀断裂仍是 0。

## 工具列表

内置工具在 `tools.py` 的 `ALL_TOOLS`（注册表；实现按领域分在 `tools_read` / `tools_edit` / `tools_exec` / `tools_check` / `tools_nav` / `tools_plan` / `tools_agents` 等，`tools.py` 原样转出这些名字，`tools.X` 照常能取。**测试替换（monkeypatch）要替换到定义它的模块**，如 `tools_check._run_test_process`——替换 `tools.X` 只改了转出的名字，实际调用方看不到）；MCP 远程工具运行时注入（`mcp_{server}_{tool}`），默认按需加载：发给模型的 `build_all_tools()` 只有常驻服务的工具和两个转发工具 `describe_mcp_tools` / `call_mcp_tool`，能执行的 `get_tool_map()` 合并内置 + 转发 + 全部 MCP 工具（见 subsystems.md「MCP 客户端」）。

| 工具 | 功能 |
|------|------|
| `read_file` | 读取文件（`offset`/`limit` 分页，行号前缀；按需读：只把要显示的那段留在内存，后面的只按块数行数，`_read_window`）。**按扩展名分派**：`.ipynb` 解析 JSON 渲染每个 cell 的源码与输出（stream/error/display_data 的 text/plain），`.pdf` 用 pypdf 逐页提取文字（可选依赖，没装明确提示 `pip install pypdf`；加密试空密码、扫描件无文字如实说明）；图片扩展名直接指向 `read_image`；其它二进制**前 8KB 嗅探到 NUL 就给清晰说明**（Office/压缩包/可执行文件/音视频…），不再 utf-8 硬解出乱码或抛 codec 错。**编码**（`_text_encoding`）：先认 UTF-16 / UTF-32 的 BOM（PowerShell 5.1 的 `> out.txt`，满篇 NUL 但不是二进制），再判二进制；不能完整按 UTF-8 解开时逐行数——多数行是 UTF-8 就当混进了几个坏字节（显示成 �），否则按 GB18030 读，末尾注明按什么编码读的；`search_in_file` / `search_files` 同一口径。结构化结果与纯文本共用同一套按行分页（`_paginate_lines`）。**非纯文本文档都在 `doc_formats.py`**：`read_file` 只调 `read_document(path, ext)`，拿回 (行列表, 提示)——提示非空（出错、空文档、老格式怎么转）原样交给模型，否则行列表走同一套 `_paginate_lines` 分页；Notebook、PDF 的解析 2026-12-14 也从 tools.py 挪了过来，文案一字未改。**Office 文档**（2026-12-14）：Excel（`.xlsx/.xlsm`，openpyxl 可选依赖，没装就提示安装）每个工作表一张带行号和列字母的表（模型能说「B12」），公式格给「结果（=公式）」（`data_only` 读一遍值、再读一遍公式；文件超过 8 MB 用只读模式、只给值），日期给日期不给序号，浮点按 15 位有效数字（0.1+0.2 不写成 0.30000000000000004），整行空的不列但行号照实，合并单元格单独列，隐藏工作表标出；每表最多 5000 行、合计 2 万行，多的说清楚并指去写 pandas / openpyxl 脚本。Word（`.docx`）/ PPT（`.pptx`）用标准库 zipfile + ElementTree：Word 按原文顺序给段落和表格，标题按样式名（heading N / 标题 N / Title）或大纲级别标 #，列表标 -，图片留 [图片]，修订里删掉的字（`w:delText`）不读；PPT 按 `sldIdLst` 的顺序（不是文件名顺序）每页一节，标题占位符标 ##，文本框 / 表格 / 组合（递归）/ 图片，演讲者备注只取正文占位符（不要备注页里的缩略图、页码）。老格式（`.xls/.doc/.ppt`）先转成新格式再读（见下面「老格式」一节）。加密 / 损坏的文件给明确错误；单个 XML 部件解压后超过 64 MB 不读（压缩炸弹：先看 zip 头里声明的大小，读的时候再数一遍——Python 的 zipfile 本来就按声明的大小截断，头被改过会在校验时报错，第二道是多一层保险）。测试 `scripts/test_doc_formats.py`（Excel 用 openpyxl 生成再往 XML 里补 Excel 才会写的公式缓存值和 17 位浮点；Word / PPT 按真实 XML 结构手搓；11 组变异 + 两道压缩炸弹同时去掉都被抓住），另在本机真实的 Excel / Word 文件上核对过能解析 |
| `read_files` | 一次读多个文件（最多 8 个、总共 6 万字，超出的列出不读；遥控只读模式下每个路径都过黑名单） |
| `run_code` | 代码模式：一小段 Python 一轮里连着调好几次只读工具，只交回 print 的内容（`tools_code.py`；执行前语法树检查——不许 import / class / 生成器 / 下划线属性 / 栈帧属性 / .format，只给基本内置函数，60 秒限时；只读、可并行、Plan 放行、遥控拦）。`re` 直接可用（也可以写 `import re`），给的是只有正则函数和标志的精简版——完整模块挂着 enum / functools，顺着 `re.enum.sys` 能摸到整个运行环境；别的 import 被拒时指向 `run_command` 的 stdin（日志里 11 次 import 被拒，5 次是 re）。没有的 `tools.xxx`、`open` 报错时说清该用什么 |
| `explore` | 派只读探索子代理弄清一个问题，只交回带 `路径:行号` 的报告（`tools_explore.py`；只读、可并行、Plan 放行、遥控拦） |
| `read_image` | 读图（`tools_image.py`）：**当前主模型能看图时原图直接交给它**（png/jpg/gif/webp、不超过 5MB；同 `browser_screenshot`，见 `tool_images.py` 和 subsystems.md 截图一节）；否则 png/jpg/jpeg/gif/bmp/webp/tiff → 视觉模型识别成**文本**交回（`question` 指定侧重），复用用户上传图片时非视觉模型走的同一条 OCR 桥接（`models.describe_images_with_vision`），代价是拿到识别文本而非原图。只认栅格图（SVG 是文本→read_file，ico 各家支持不一不收）；20MB 上限防超大 base64；没配视觉模型 / 识别出错 / 空结果都给明确文案。闸门同 fetch_url/web_search（只读+网络外发）：进 Plan 只读、可并行、不建运行记录；**不进遥控只读白名单、不进 explore 子代理工具集**（网络外发默认不给远程/子代理）。**也看文档成品的样子**（PDF / Word / PPT / Excel，`pages` 选页），见下面「文档看一眼」。**视频**（mp4 / webm / mov，2026-12-26）：`video_frames.py` 按时间抽 12 帧拼成一张，左上角标时间，`pages` 写时间段（"0:05-0:20"）细看；`electron/frames.js` 用浏览器的解码器抽，不用装 ffmpeg，窗口里由窗口的外壳做、`-p` 由不露面的那个做。没有声音，两帧之间的看不到，结果里写明 |
| `window_screenshot` | 看一个桌面窗口现在的样子（`tools_window.py` + `win_windows.py`），做桌面程序时核对界面。**这个会话自己起的后台程序**（连同子进程，核对编号和出生时间，防系统重用编号认错）直接看；**别的窗口每次都问、不能记住**（`KIND_SCREEN`），卡上写窗口标题、哪个程序、画面会交给模型。对不上、对上好几个时只说几个，**不把标题列给模型**：标题里就有聊天对象、文件名。用 PrintWindow 让窗口自己画一遍，被挡住也拍得到，不弄到前面、不抢焦点；最小化的不替用户还原；对方卡住时最多等 6 秒。**照那个窗口自己认不认缩放来拍**：不认的老程序在 150% 的屏幕上按放大后的大小拍是一片黑。图和 `read_image` 走同一条路交给模型（`tools_image.show_picture`）。测试 `test_window_screenshot.py` 用自己的小窗口（`quiet_window.py`，在所有屏幕之外、不抢焦点），不拍用户桌面上的 |
| `write_file` | 创建/覆盖（**写盘前弹 diff 确认卡**；全量覆盖比 edit 危险） |
| `append_file` | 追加（**弹 diff 确认卡**） |
| `edit_file` | 精确字符串替换（比 write_file 安全省 token；**弹 diff 预览卡** + 路径白名单）；成功后回显改完的那一段（带行号、前后各 2 行，超过 16 行只露头尾）——以前只回"第 N 行附近替换 1 处"，模型常再读一遍确认 |
| `notebook_edit` | 按单元格改 Jupyter 笔记本（`tools_notebook.py`，对标 Claude Code 的 NotebookEdit）：`mode` = replace（默认）/ insert / delete，`cell` 从 1 数、和 `read_file` 的「### Cell N」一致（insert 时是新格的位置，总数 + 1 = 加在最后），`cell_type` 换类型。以前只能 edit_file 改 JSON 原文，要对齐引号、转义、按行切的 source 数组，极易改坏。**写盘走 write_file 同一条路**：子 Agent 沙箱 → 写前快照 → 确认卡 → `_locked_write`（锁内核对、留撤销记录）→ 作废旧验证结论；确认卡给人看的是单元格文字的 diff（`_render`，同 read_file 的样子），不是 JSON。**尽量保持文件原样**（`_dump`）：缩进按原文件（Jupyter 默认 1 格）、键顺序照读进来的、source 原来是按行切的数组就还切成数组、是字符串就还是字符串、末尾换行照旧。改了代码格的源码就**清掉旧输出和执行序号**（那是旧代码的结果，留着会被当成新代码跑出来的）；换成非代码格去掉输出字段，换成代码格补空的。nbformat 4.5 起（或已有单元格带 id）给新格配不重复的 8 位 id。不是 .ipynb、文件不存在（新建用 write_file）、坏 JSON、越界都不写。Plan 模式拦（不在只读白名单）。测试 `scripts/test_notebook_edit.py`（真实 `_execute_tool` 入口；9 组变异全部被抓住） |
| `notebook_run` | 跑笔记本（`notebook_run.py`，只会 Python）：**从第一格、干净的状态**跑到第几格，输出写回文件。不需要装 Jupyter：执行器只用标准库，写到临时目录，交给项目自己的 Python（和 `run_tests` 挑的同一个），每跑完一格写一行 JSON，中途停止、超时、Python 自己崩了，跑完的几格照样留得下来。认得 `!命令`、`%matplotlib`、`%time`、`%cd`、`%pip`、最外层的 await、分号结尾不显示；没装 IPython 时给一个够用的 `IPython.display`；别的 % 命令碰到就停下说明，不装作跑过了（本来就是合法 Python 的，一个字不动，字符串里有 `!` 开头的行不会被当成命令）。出错就停，说清楚后面几格还是旧的输出。确认卡和跑脚本一样（`python -` 加全部代码），危险命令、会写文件的脚本照样认得出来，「执行命令前」的钩子也管它；写回项目外的笔记本另外问。图存到临时目录给 `read_image` 看。测试 `test_notebook_run.py`（真的起 Python；没用真的 matplotlib 和装了 IPython 的环境试过） |
| `query_table` | 用 SQL 查 Excel / CSV / SQLite 数据库文件（`tools_table.py`），一次最多 6 个文件，可以对着查；不给 `sql` 就介绍有哪些表和列。只读：不弹卡、Plan 放行、可并行、`run_code` 里能调；拦「读文件」的钩子（`Read`）也管它。见下面「查表」 |
| `write_excel` / `edit_excel` | 生成 / 修改 Excel（`tools_office.py` + `doc_writers.py`，openpyxl）。生成按 `sheets` 结构：`=` 开头写公式（结果在写盘前算好填进去，见下面「公式结果写进文件」；另外标着 `fullCalcOnLoad`，Excel / WPS 打开时以它重算的为准）、`YYYY-MM-DD` 存成日期、`'` 开头原样存文字；表头（默认开：加粗、冻结首行、筛选）、按内容自动列宽（汉字算两格；公式算完后数字放不下的再加宽，见下面「列宽」）、`formats` 按列数字格式、`merge`、`freeze`、`charts`（柱 / 条 / 折线 / 饼；没给位置时放在数据右边、几个图从上往下排开）。**图表要显式写 `delete=0`（坐标轴）和 `overlay=0`（标题、图例）**：openpyxl 3.1 缺省不写，LibreOffice 照样画，Excel 却不显示坐标轴、把标题和图例压在绘图区上（用 Excel 导出 PDF 实测）。修改：`set`（一格或从某格起写一块）/ `append_rows` / `clear` / `add_sheet` / `delete_sheet` / `rename_sheet`（顺带改公式、定义名称、图表、数据验证、条件格式、文档内超链接、透视表来源里对旧表名的引用，openpyxl 自己不改；存好后再扫一遍成品，还剩的列出来让用户手动改）。**openpyxl 不写公式的结果**，连没碰过的公式格原来存着的也会丢，所以每次修改都要全部重算、重填（同上）；一格里局部加粗 / 变色用 `rich_text=True` 保住。另有插删行列、排序、筛选、格式、合并、冻结、加图表。**openpyxl 读不全**，会丢东西的文件拒绝修改。都见下面「改已有的表格」 |
| `write_document` / `edit_document` | Markdown 生成 Word / PPT / PDF（按扩展名），修改 Word / PPT（`tools_office.py` + `doc_writers.py`）。Markdown 先用 markdown 库转 HTML 再收成块（标题、段落、列表、表格、代码、引用、图片、分页），Word / PPT 从块生成，PDF 用 HTML + CSS 交给浏览器内核排版（`pdf_web.py`）。单独一行的 `---`（前一行是空行；「文字\\n---」是 setext 二级标题，代码块里的不算）在 Word / PDF 里分页、在 PPT 里分页。Word：默认版面改成 A4、四边 2cm、五号（10.5 磅）正文单倍行距、段后 4 磅，一级标题 20 磅；英文数字用 Calibri、中文微软雅黑，并去掉主题字体属性（自带模板是 Letter 纸、左右边距 3.17cm、正文主题字体 Cambria 衬线体、段后 10 磅——实测一份简历内容比原 PDF 少两成却排成 7 页对 4 页，改后 5 页；同一个 rFonts 上主题属性比明确字体优先，所以要删掉）、链接是真超链接、有序列表写明编号（python-docx 的 List Number 会跨列表接着数）、宽图缩到 15.5cm。PPT：16:9——自带模板是 4:3，改页面尺寸后要把母版和各版式的占位符横向拉开，且**四个位置值先读后一起写**（版式里没写位置的占位符，单设 left / width 会新建 top / height 为 0 的位置，PowerPoint 里标题被挤到最上面切掉一半，LibreOffice 看不出来；先拉版式后拉母版，免得继承的值被拉两遍）；有序列表自己写编号并去掉占位符默认的项目符号（不然是「• 1.」）；第一页只有一级标题加一段文字做封面，有表格 / 图片的页用「仅标题」版式自己摆，其余「标题和内容」；`>` 引用块是演讲者备注；版式按名字找、找不到按占位符组成找（自定义模板）。PDF：**浏览器排版**——Markdown（加 `md_in_html`，`<div markdown="1">` 里照样解析）拼成完整 HTML，默认一套文档样式（A4、上下 15mm 左右 17mm、10 磅正文、二级标题带色条下划线、表格细线），可选参数 `css` 接在默认样式后面覆盖；交给不露面的 Electron 页面打印（`electron/print.js`；界面里用外壳那个，`-p` 用 `electron_app.printer`），工具线程分片等（看停止标志，60 秒超时）。**Chromium 打印时认 CSS `@page` 的纸张大小，不认页边距**（实测内容贴纸边），所以 `page_setup` 解析 `@page` 的 size / margin 交给打印参数。页面不跑 JS；拦截器只放行 file: / data:，拦下的网络资源在结果里列出。排不了（没有 Electron、打印失败、超时）就报错说原因，不留半份文件。测试 `test_pdf_web.py`、真打印 `test_shell_print.py`。`write_document` 可以给 `template`（公司的 Word / PPT），见下面「照模板」。修改：`replace`（只在同一段落里找，跨 run 替换，换上的字沿用匹配开头那个 run 的格式；多处要 `all`）；Word 另有 `insert_after` / `insert_before` / `delete`（按段落里的原文定位，要唯一）/ `append` / `add_rows` / `delete_row` / `comment` / `header` / `footer` / `toc`，可以留痕（`track`），见下面「改 Word」；`fill_cell`（表单里写着「姓名」的格子，填它右边或下面那格；空格子没有原文可找，`replace` 碰不到）；PPT 另有 `add_slide` / `set_slide` / `delete_slide` / `move_slide`。**python-pptx 只在第一次取 `prs.slides` 时给幻灯片部件编号**，新页按「页数 + 1」起名：删过页再加页会和留下的某页重名、保存时互相覆盖（实测），所以每次删 / 挪之后 `_renumber`。PDF 里的字不支持修改，动页用 `edit_pdf`。写盘：确认卡上是 `render_text`（read_file 的读法）的新旧对比，`_locked_write(new_bytes=...)` 写字节、留撤销记录；完成前的 `git_diff` 对这几种扩展名也按文字对比（Git 里替换 "Binary files differ"，未跟踪的新文件和非 Git 项目同样处理） |
| `fill_template` | 照 Word / PPT 模板填内容（`tools_template.py`），一份，或者表格里一行一份。只给 `template` 就列出有哪些字段。见下面「照模板」 |
| `edit_pdf` | 拼 PDF（`tools_pdf.py` + `pdf_edit.py`）：合并、抽页、删页、调顺序、旋转都是「挑哪几页、什么顺序、转几度，写成新的一份」（`parts`），拆分是写成好几份（`split`，名字里带 `{n}`）。Word / PPT / Excel 先经 `doc_convert` 转成 PDF 再拼，图片放到 A4 上（照片留边、方向按照片信息、A4 比例的扫描件铺满）。用 pypdf，**不重画**：文字能选、图不重新压，书签和链接跟着页走，几份里一样的字体和图只留一份；几份拼在一起时每份开头加一个书签，两份表单里的格子重名会改名（不然填一个另一个跟着变）。写之前用 PDFium 再打开一遍，页数和每页大小对得上才算数。加了密码的、作者设了不许改动的不做；有电子签名的会说签名要失效。旋转在文字对比里看不出来，所以卡上和结果里都逐段写明每段从哪来、转了几度；拆分只弹一张卡（同 `fill_template`）。测试 `test_pdf_edit.py`：页对不对靠画出来逐点比，不靠 pypdf 自己说 |
| `list_directory` | 列目录 |
| `run_command` | 执行命令（默认 300s 超时、可传 `timeout`；屏蔽交互式，**执行前弹内联确认卡**；cwd = 项目根；流式输出 + taskkill 杀进程树；**`background=True` 转后台**跑 dev server/长服务，立即返回 bg_id；**`stdin` 交给命令标准输入**：多行脚本用 `command="python -"` 加代码一次跑完，不用拼 `python -c`、不在项目里写临时脚本——文件面板语法高亮那次 87 轮里有 25 条 `python -c` 在试库的用法。确认卡在命令下面列出整段输入，危险判定和子 Agent 沙箱检查也扫它；「记住」和 python 命令共用（信任所有 python 类），旧版精确白名单不覆盖带 stdin 的调用；不能和 background 一起用） |
| `read_background_output` / `list_background_commands` / `stop_background_command` | 管理本会话后台命令（read·list 进 `PLAN_MODE_READONLY_TOOLS`、不弹确认）；通过 `background.py` 获取快照/请求停止，停止后保留结果，失败可重试；应用退出时 `stop_all_background` 统一有界清理 |
| `send_input` | 给用 `interactive=True` 起的后台命令输入一行，返回新的输出；每次都问。见 [background.md](background.md)「给后台命令输入」 |
| `search_in_file` | 单文件关键词（`offset`/`limit` 分页）；单行超过 300 字只显示匹配附近 |
| `search_files` | 跨文件正则搜索，与 `code_map` 共用 `code_graph.project_files` 清单，**默认遵守 Git 忽略规则、包含未跟踪新文件**；`file_pattern` 按文件名筛选，支持 `*.{ts,tsx}`。非 Git 项目自动遍历；`include_ignored=True` 用于跨目录查被忽略的日志/会话/生成文件，仍跳过噪声目录。`path` 点名单文件时不受忽略规则、文件名筛选和大小上限影响；点名的子目录整个被忽略时才回退遍历该目录（普通子目录照旧遵守忽略规则），细则见下。**单行超过 300 字只显示匹配附近的一段、一次最多交回 8000 字**（按行截，说明列了几处、还剩几处） |
| `find_definition` / `find_references` | 跳符号定义 / 找所有引用（LSP→jedi→search 降级链，比正则准；只读、Plan 放行）。LSP **多语言**：按扩展名选服务器（Python/TS/JS/Go/Rust/C-C++/Java），jedi 只兜 Python，非 Python 且无服务器时提示装服务器 / 用 search_files |
| `rename_symbol` | 改名（`tools_rename.py`）：给函数 / 类 / 变量改名，全项目按真实绑定一起改，同名的别的东西不动。谁要改由语言服务器算（LSP rename），Python 没服务器用 jedi，别的语言没服务器就说明装哪个。给了行号而那一行没有这个名字就不改（行号过时时照第一处改会改错东西）；定义在标准库、装的包里的不改；原来就有新名字的文件点出来。一张卡列出全部改动，每个文件单独能撤销；中途写不成就把写好的还原。注释、字符串、文档里的旧名字不改，列出来。测试 `test_rename.py`（假语言服务器 `fake_lsp.py`，真 pylsp 和 jedi 各走一遍） |
| `find_tests` / `related_files` | 找某源文件的相关测试 / 列出导入·被导入·相关测试（只读、Plan 放行） |
| `remember` / `forget` | 长期记忆存取（本地安全操作，**不弹确认**，Plan 模式放行） |
| `spawn_agents` | 并行派生子 Agent 处理独立子任务（各自隔离 worktree、跑完合并；写工具，Plan/遥控拦）。`wait=False` 派出即返回编号（a1、a2…），后台运行 |
| `agent_status` | 看后台子 Agent 的进度（跑了几轮、最近调的工具、离时限多久、信箱里几条没收到），`wait_seconds` 最多等 300 秒；跑完的在这里收回，完成的合并回项目——所以**不在** Plan 只读名单里 |
| `message_agent` | 给子 Agent 发消息：在跑的下一次调用模型前收到；已结束、没合并、隔离区还在的带着原上下文在原隔离区续跑（后台） |
| `stop_agent` | 停掉在跑的子 Agent，不合并、隔离区保留、之后可续跑；不改项目，进 Plan 只读名单 |
| `update_plan` / `set_step_status` | 任务计划：创建或显式调整 / 增量改单步状态（Plan 放行；驱动计划面板） |
| `get_project_instructions` | 读目标路径适用的项目规则（CLAUDE.md / AGENTS.md / .lingxirules；只读、Plan 放行） |
| `notify_user` | 主动给用户推 Telegram 通知（分级；本地安全、Plan 放行） |
| `ask_user` | 要用户拍板时弹选择卡（`tools_ask.py`，卡在 `control/cards.py`，见下面「选择卡」）；没副作用，Plan 放行、不写执行前记录 |
| `propose_plan` | Plan 模式下把方案交给用户批（`tools_ask.py`，卡在 `control/cards.py`，见下面「方案好了」卡）；批准就切 Act、这一轮接着做；Plan 放行、不写执行前记录 |
| `code_map` | 代码库符号地图（命名组正则提取函数/类，commonpath 防越界；Plan 只读放行）；`path` 给单个文件就只列这一个 |
| `run_tests` | 跑项目测试，**自动认测试工具**（`test_runners.detect`）：Python→pytest、package.json→npm/pnpm/yarn test、pom.xml/build.gradle→Maven/Gradle（优先 mvnw/gradlew）、go.mod→go test、Cargo.toml→cargo test、.sln/.csproj→dotnet test；`k` 按名字筛用例各家语法各自映射。认不出的项目返回说明、改用 `run_command` 跑它自己的测试命令。Python 解释器由 `_resolve_python()` 选：项目 venv → 开发期 sys.executable → PATH；精炼失败定位 + 总耗时；`encoding=utf-8` 防 GBK 崩 |
| `git_diff` / `git_log` / `git_status` | 只读 git（看改动/历史/状态；commonpath 越界防护；Plan 只读放行）。`git_diff` **不指到单个文件时一次最多 8000 字，`max_chars` 传得再大也不超过**（模型常传 2–3 万把全部改动再看一遍，和它自己发出的改动重复）；超了按文件整段取舍，列出没展示的文件和各自的 `+增 −删`。**指到单个文件不设这个上限**——那是看全一个大改动的唯一办法，非 Git 项目的审阅义务也靠它了结。"还有没覆盖到的改动"那句在截断之后才附上，不会被截掉。**路径与范围都相对项目根**（`git diff --relative`）：项目根是仓库子目录时默认输出相对仓库根，按项目根拼会拼出不存在的路径；顺带把已跟踪改动的范围也收到项目内，与未跟踪新文件一致。截断时**整段展示出来的文件按文件记审阅**、范围看全了（或范围里的改动已被逐个看全）才记范围；**部分暂存的文件按「文件 + 哪一侧」记**（`git diff` 与 `--staged` 各只展示一半），两侧都看过才算这个文件看完，输出点名另一半用哪条命令看。**带路径的视图两个方向都核对另一侧**（未暂存视图查范围内的暂存改动、暂存视图查未暂存 + 未跟踪），完全没出现的文件挡住范围级记录并点名补看命令。判据见 [undo-and-verification.md](undo-and-verification.md) |
| `git_stage` / `git_unstage` / `git_commit` | git 写操作（暂存/取消暂存/本地提交，**无 push**）；**执行前强制弹确认卡**（按危险操作处理、不给"记住"选项）；路径白名单防注入，commit 不自动暂存、校验信息非空 |
| `git_switch` / `git_push` / `create_pr` | 换分支、推送当前分支、在 GitHub 上开 PR（`tools_git_remote.py`）。和 `git_commit` 同一张确认卡，每次都问、不能记住。见下面「Git 后半程」 |
| `review_pr` | 把评审意见写到 PR 上，每条落在它说的那一行（`tools_git_remote.py`）。先弹卡，卡上是全文；**只发评论**，不替用户点「同意」「要求修改」。不在这次改动里的行 GitHub 会整份拒收，挪进总评并在卡上说明；确认的时候 PR 又有新提交就不发 |
| `read_pr` | 看一个 PR：能不能合并、检查、评审结论、代码上没解决的评论（文件:行）、讨论；`diff=true` 看它改了什么，每行带新文件里的行号；编号是 issue 的话看 issue（谁在做、有没有 PR、内容和讨论），`/issue` 用它从看问题一路做到开 PR。只读，Plan 放行、可并行 |
| `check_code` | 静态检查（lint/语法/类型/编译）：Python 用 `ruff check --select F,E9`（没装退化到 `py_compile`）+ mypy；其它语言用 config 的 `check_command`，没配就跑项目的编译 / 类型检查（`static_checks.py`）；不弹确认；**Plan 模式拦截**（见下） |
| `apply_patch` | 多文件补丁（Codex 风格 `*** Begin Patch`）：统一校验、确认后，暂存新内容和原文件备份再写入。写入失败回滚，回滚受阻保留备份并报告；审批期间目标变化拒绝覆盖。不承诺崩溃时跨文件原子性。补丁里有 Delete File 就按 `op="delete"` 确认，和 `delete_path` 一样每次必问；补丁不留撤销记录，结果里写明。写工具、Plan/遥控自动拦 |
| `delete_path` / `move_path` / `copy_path` / `make_directory` | 文件系统动词（`tools_fs.py`）：删文件 / 移动·重命名 / 复制 / 建目录。**别用 `run_command` 跑 del、mv、cp、mkdir**——那样确认卡上只有一条命令，用户看不到动的是哪个文件，撤销也接不住。四条边界是刻意的：① **不递归删除**（非空目录直接拒绝，逐个文件删才能逐个确认、逐个撤销，备份量也有界）；② **不覆盖**（目标已存在就拒绝，移动/复制都不偷偷盖掉别人的文件）；③ **删 / 挪永远问、永远不给"记住"**（`permission_modes.ALWAYS_ASK_PATH_OPS`，信任过的路径、accept_edits / auto 模式都不免；只有 bypass 跳过卡片，但仍留撤销记录），复制按普通写盘规则弹卡；**建目录（`make_directory`）只建空目录、不动已有文件，项目内刻意不弹卡**（建错随时删，无数据丢失风险），但仍守两道闸：**只能在项目根内建**（`_path_inside`，主 Agent 也不许往项目外 / 系统目录乱建）、**无确认界面时默认拒绝**（`_no_ui_refusal`，子 Agent 已在 worktree 沙箱内放行），同名**文件**已存在也拒绝；④ **目录操作不进撤销记录**（备份是逐文件字节的，目录树没有恢复材料），结果里如实写"本次改动不可撤销"。删/挪/复制都过 `_confirm_file_write(op=...)` 弹卡：删除给逐行 `-` 预览（超 200 行只露头尾并说明省了多少），移动给"从哪 → 挪到哪"，二进制文件只报大小和类型不硬塞乱码。符号链接一律拒绝（撤销按 realpath 认路径，链接顶替会恢复错地方）。Plan / 遥控只读 / RAG / 子 Agent 白名单**自动拦住这四个**（那些闸门是白名单，新写工具默认进不去），有测试钉住 |
| `search_knowledge` | 知识库语义检索（`query` + `scope` 分域，默认 all 各域按配额取；只读、Plan 放行、不弹确认；`kb_dir` 未配置/索引未建/索引锚不一致都返回明确提示而非空结果） |
| `fetch_url` / `web_search` | 网络只读：`fetch_url` 抓网址（http(s) only、二进制拒绝、无需 key；校验和请求用同一个规范化网址（`_canonical_url`），非公网按 `not is_global` 判，连上后核对实际对端地址、取不到就拒绝（跳转响应除外，下一跳照样从头校验）；网站自己拒绝（401/403/429/451/5xx、超时、连接失败）且有 DeepSeek key 时改用 DeepSeek Fetch API 再读一次，被我们 SSRF 检查拦下的和 404 绝不转给第三方；解码依次信响应头 charset → 页面 meta charset → 能完整按 UTF-8 解开 → GB18030（响应头没写 charset 时 requests 给 ISO-8859-1，中文页曾经整页乱码）；HTML 只留正文——去掉导航 / 页眉页脚 / 侧栏 / 维基目录和引用角标，优先取 main / article，表格按行转成「列 | 列」；请求头中文优先，User-Agent 如实写灵犀，冒充 Chrome 实测无益反而被部分站拒）；`web_search` 用 DeepSeek / Tavily / 博查。DeepSeek 是它自家的 Search API（`/v1/tools/search`，和模型共用 `deepseek_api_key`，按成功请求计费、失败和空结果不收；时间范围用查询语法 `after:日期`，查询限 128 字；深度搜索时带 `need_content` 直接拿正文），实测中文结果最好、每次不到 1 秒、都带发布时间，英文会混进其它语言。（`web_search_provider`：auto = 中文先 DeepSeek → 博查 → Tavily，其余先 Tavily → DeepSeek → 博查，没配 key 的跳过；一个出错（超时 / 4xx / 额度用完 / 业务错误码）换下一个；deepseek / tavily / bocha = 只用它、不偷偷换。博查只接普通 Web Search，不接带大模型总结的 AI Search——总结由灵犀自己的模型做；time_range→freshness，news 没给范围按一周。深度搜索开关 `web_search_deep`：并发读前 3 个结果的原文（`_fetch_text`，与 fetch_url 同一套 SSRF/正文提取），按问题词（英文按词、中文按相邻两字）覆盖度挑 3 段，其余结果只留一句话；评测里每次结果更小更准，但模型照样多次追问，总 token 不一定更省，所以默认关。设置 → 高级 → 网络搜索 改这几项即时生效；可选 topic=news、time_range=day/week/month/year，depth=advanced 时段落挑得更准但每次多花一份额度，说明里要求先 basic；开 include_answer 把直接答案放最前；Tavily 的 content 是用 [...] 隔开的几段相关原文，按段保留、每段限 350 字、清掉引用标记——整条硬截会把后几段相关内容砍掉）。均进 Plan 只读、**不进遥控白名单**（网络外发默认不给远程） |
| `http_request` | 调接口（`tools_http.py`）：任意方法、请求头、请求体，看状态码、响应头、内容（JSON 排好版）。`fetch_url` 只读公开网页、碰不到本机和内网，这个是给开发用的。**每个请求都问**（`KIND_HTTP`，Plan 拦），卡上写方法、地址、请求头（令牌遮掉一半）、内容、发到公网还是内网、有没有带着设置里存的密钥；只有本机地址能「记住」，记到「协议://主机:端口」——别人的域名也能解析到本机，所以只认 localhost 和写成 IP 的。不跟着跳转（同意的是这个地址）；云主机的元数据地址一律不发；本机和内网不走系统代理；一直在推的流到时间就收。响应围在 `<http-response untrusted>` 里。测试 `test_tools_http.py`（本机起小服务器，不连公网） |
| `check_dependencies` | 查依赖有没有已知漏洞（`tools_deps.py` + `dep_files.py`）：读锁文件里写死的版本（npm / yarn / pnpm、requirements / poetry / uv / pdm / Pipenv、Go、Cargo、Maven / Gradle、NuGet、Gem、Composer），到公开漏洞库 OSV（api.osv.dev）核对，列严重程度和升到哪个版本。**发出去的只有包名和版本号**，先问，卡上列出每个名字；可以记住，记的是这一个用处（`http:依赖漏洞库 api.osv.dev`），不等于放行 `http_request` 往那儿发。同一个漏洞的几个编号按别名并成一条。读不了的、没写死版本的、没锁文件的都在结果里说清楚，没查到不等于没有。子 Agent 不能用（没人点卡）；只读档的定时任务能用，前提是卡上记住过 |

> 写盘类（edit/write/append）与路径类（delete/move/copy）工具共用 `tools_edit.py:_confirm_file_write(full, old, new, op="edit", preview="")`：算 unified diff（`preview` 非空就直接用它——移动没有内容 diff，要展示的是"从哪挪到哪"）→ `ui.confirm_edit(path, diff_text, op)` 弹卡片 → worker 阻塞等审批。`op` 决定卡片标题/图标/徽标（`card_view.PATH_OPS`）和能不能"记住"；它随 `result["_op"]` 走，Signal 签名和侧栏 `pending_confirm` 回放都不用改。**无界面时默认拒绝**（`_no_ui_refusal`，按 op 说清是"不能改文件"还是"不能删除文件"），只有显式打开 `state.headless_auto_approve`（测试这类明确的无界面环境）才放行——以前 `ui_ref is None` 就直接放行，等于哪条路径没挂上界面就什么都不问。

> **原文件不是 UTF-8**（`tools_edit._decode_existing`）：`write_file` 覆盖时卡片第一行写明「原文件不是 UTF-8，将被整份替换」并按 GBK 把旧内容列成减号行，结果里也告诉模型；`append_file` 直接拒绝（接上去两种编码混在一起）。以前旧内容解不开就当成空文件，卡片像在新建。

> **`edit_file` / `apply_patch` 的缩进换算**（L3 / L4，`tools_edit._shift_indent`）：逐行比 old_string 和文件那几行的缩进差，只认「首行少带缩进」「整体多 / 少同一段前缀」「缩进单位不同（tab ↔ 空格、2 ↔ 4）」三种，别的一律拒绝并列出真实的那几行。以前拿两边各自最短的缩进当一级，片段整体少带外层缩进时会写错位还报成功。

> **「允许并记住」逐段判**（`permission_modes.command_trust`）：命令链按 cmd 的规矩切段（只认双引号，换行也算分隔），每段的程序都记住过、或只看不改（cd / dir / type / findstr / head…），而且没有往文件里写输出，才不再询问；`if` / `for` / `start` 后面跑的是什么拆不准，不沿用也不给记。记的是第一个还没记住的那段（`cd web && npm test` 记 npm）。危险命令除了正则再按词判一遍（`_destructive_words`）：开关在哪个位置、git 前面带不带 `-C 目录` 都认。

> **命令留下的后台进程**（`start /b …`）占着输出管道时，主进程退出后最多再等 2 秒就返回，结果里提示改用 `background=True`；读线程继续把它的输出读走扔掉，不去关管道（关会卡住，也会让那个进程一打印就出错）。

### 查表（query_table，2026-12-25）

`read_file` 读表一次最多 2 万行，而且整张进上下文；写 pandas 脚本每次要确认。`query_table` 读进内存的 sqlite 里查，只交回结果。10 万行 4 列：CSV 读 2 秒，xlsx 读 6 秒，分组汇总几十毫秒。

**算错比报错糟得多**，两份代码里大半是在防这个。改的时候守住：拿不准就不动它，动了就进 `Table.notes` 说清是哪几行；说明带着它讲的是哪一列，查询只把用到的列的说明带给模型。

- **读表**（`table_load.py`）
  - 数字：CSV 里什么都是文字，一列非空的都像数字才当数字。0 开头、超过 15 位、列名叫编号 / 电话 / 身份证的留成文字。八成以上像数字、剩几格不是的，那几格当空着，原文另放一列 `列名_原文`
  - 「—」「无」在数字列、日期列里是没填，在文字列里是正经的值，留着
  - 日期统一成 `2026-01-05`；`01/02/2026` 分不清日和月的不认，说一声
  - 合计行不算进来（不然会加两遍），另放在 `表名_合计行`；近一半都写着合计的不动它
  - 表头自己找：跳过大标题、认两层合并的表头、认年份 / 月份当表头；没有表头就用字母叫，第一行数据不丢
  - 竖着合并的格：文字填到每一行，数字不填（会重复加）
  - 公式没存结果的格、藏着的行、错误值、同一页上的第二张表，都说一声
  - 读之前重新认范围（`reset_dimensions`）：有的程序把范围写成 A1，不重认只读得到一格
  - 太大就不查（500 万格），不查一部分
- **查**（`table_query.py`），sqlite 不报错、直接给错数的几处：
  - 双引号里的列名写错，默认当成一段文字，`SUM` 给 0：关掉（`SQLITE_DBCONFIG_DQS_*`）；单引号写列名的，结果最前面提醒
  - 整数除整数去掉小数：`/` 一律改写成 `* 1.0 /`（引号、注释里的不动）
  - 日期条件没写成 `2026-01-05`，按字比会比错：退回去让改
- **只读**：授权回调只放行查询，加上只收 `SELECT` / `WITH` 开头的；20 秒没完就停，点停止也停；内存上限是整个进程的，sqlite 只许调低，所以定在平时碰不到的 1.5 GB
- 同一组文件没变（大小、修改时间）就不重读，10 分钟没人用就丢掉
- 测试：`test_table_load.py`、`test_table_query.py`、`test_tools_table.py`；和真 Excel 算的对一遍在 `test_office_real.py`（xlsx、CSV、制表符文本三种存法）

**SQLite 数据库文件**（`.db` / `.sqlite`，2026-12-26）：不读进来，只读地挂到同一个库里查（`ATTACH … ?mode=ro`），所以能和 Excel / CSV 对着查，程序正开着、正在写也读得到。两层只读：连接本身写不了，授权回调也只放行查询。查完就松手（不进缓存）：Windows 上占着文件，别的程序删不掉、换不了。MySQL / PostgreSQL 没做：要驱动，还要存连接密码。测试 `test_query_database.py`。

### 文档看一眼（read_image 看文档 + 右侧预览，2026-12-17）

模型生成 Word / PPT / Excel 之后，模型（`read_image`）和用户（右侧面板的预览）都能看到成品的真实版面，看的是同一份转换结果。

- **谁来排版**（`doc_convert._make_pdf`）：PDF 不用转 → 本机 Office → LibreOffice 兜底（灵犀自己的配置目录 `chat_memory/libreoffice_profile`，宏关着）→ 都没有就如实说转不了。结果第一行一定写明是谁排的：LibreOffice 和 Word 的换行、分页实测不一样，`####` 在 LibreOffice 里也看不出来，所以要标成「可能有出入」。Office 报错时换 LibreOffice 并说明原因；超时和用户停止不再换一家重来。
- **给模型的**：不写 `pages` 看前两页，一次最多 4 页；能看图的直接给图，看不了的交给识别模型（`as_question=True`，问法里要求客观描述、没看到问题就不提）。表格另外给核对结果，不靠看图，没有识别模型也照样给；没指定页码时图表单独导出成图（打印分页会把图表切成两半）。没看、没查完、近似的都写进结果。
- **不动原文件**：内容读进来写成临时副本，只读打开、关宏；要密码的给个假密码让它直接报错，不弹框等人。
- **打开前处理副本**（`doc_sanitize.make_safe_copy`）：关宏、只读都挡不住 Office 自己去取远程模板、链接图片。指向外面的关系（超链接除外）**改成指向不存在的本地位置，不能删**——正文还引用着它，删了 PPT 和 Excel 打不开、Word 报错（2026-12-16 实测）。Word 的 `LINK` 域一打开就发请求，还会弹「安全声明」把看不见的 Word 卡住，连同 INCLUDEPICTURE / DDEAUTO 等一起换成 QUOTE，显示的结果不动；邮件合并的数据源、Excel 数据连接的「打开时刷新」也关掉。一处都没有时副本和原文件逐字节相同。
- **会联网 / 取外部数据的表格根本不打开**（`doc_sanitize.scan_workbook`，判定只在 `external_source` 一处）：`_xlfn.WEBSERVICE` 在只读打开的那一刻就把格子里的内容发出去了。认 WEBSERVICE / RTD / IMAGE / STOCKHISTORY / PY / CUBE* 等和 `=程序名|…`（DDE），带不带 `_xlfn.` 前缀都认；单元格、名称、条件格式、数据验证、表的列公式都扫；Excel 4.0 宏表也算（「禁用宏」管不住它）。LibreOffice 同样不给。
- **`####` 怎么找**（`sheet_check`）：逐格问显示文字每格 4 毫秒，20 万格要 13 分钟；把只读副本的工作表另存成「带格式文本」2.4 秒，再按规矩对回每一格。规矩是实测的：从 A1 起一行一条、CRLF 结尾（格子里的换行只写 LF）；隐藏行列不写；每列占「列宽去掉小数」个**字节**（列宽要按整列 `A:G` 问，按单元格 `A1:G1` 问时各列不一样也只给第一列的）；放不下的文字溢到旁边的空格子里；横着合并的格按整块的宽度写，这一行后面的位置推不准，只能逐个问；一条最多 240 字节，更宽的按列分批、把别的列藏起来（核对前要先露出来，藏着的列问不出显示文字）；**隐藏的工作表激活不了也不报错，写出来的是别的表**，存之前要核对当前是哪张。对回来的再问一次显示文字（150 处以内逐个问，多了抽查），对不上就说没查清。每个工作簿 10 秒，没查完写明查到哪。
- **进程**（`office_host`）：一种程序一个线程，COM 用多线程套间，直接用 IDispatch（不经 win32com，没有 gen_py 缓存和循环引用）。实例空闲 60 秒退（`IDLE_EXIT_S`）；PowerPoint 是单实例，转完马上放手，本来就开着的绝不动（没见过它等打印机，不换）。超时 / 停止按进程号结束，卡住的调用立刻报错返回。
- **实例会被用户用上**（2026-12-16 实测）：看不见的 Word / PowerPoint 还在时，用户双击一份文档就在**我们那个进程**里打开（Excel 会另起一个）。所以退出、结束、下次启动收尾之前都先看有没有露出主窗口（只认主窗口类名，卡住时弹的提示框不算），有就松手让给用户（空闲时每秒看一眼，不等 60 秒：还攥着引用的话，用户关了窗口它也不退）；每件活干完就把「不弹提示」改回默认，不然用户关没保存的文档时 Word 不会问。
- **异常退出后的收尾**：每起一个实例在 `chat_memory/office_instances/<进程号>.json` 记下进程号、创建时间、起它的灵犀是谁。下次启动时起它的灵犀已经不在、且创建时间和命令行都对上，才结束它；窗口版和命令行版可以同时在跑，还活着的那个的实例不动。
- **表格一个工作表一页**（`sheet_check.one_page_per_sheet`，只在副本上设）：按打印分页的话，宽表和图表会被切成几块。压进一页后缩到 45% 以下就看不清了，改成一页宽、往下排多页（1500 行的表硬压成一页会缩到 4%）。表自己的纸张、方向、打印区域在这里不作数；隐藏的、空的工作表不出页。设页面时关掉 `PrintCommunication` 攒着一次设，每张表约 0.4 秒。`page_sheets` 记着每页是哪张表，和 PDF 页数对不上就不说。
- **同一份只转一次**（`_one_at_a_time`）：模型和预览常常同时要同一份，后来的等前一个转完拿缓存。
- **右侧预览**（`ui/web_docs.py`，`FilePanel.open_document` 开的标签）：生成 / 修改文档那一行的「在右侧查看」、回复里的文档路径、任务面板和结果卡里的改动文件，都走 `side_panels._open_file_in_panel`，按扩展名分到预览还是代码差异，同一份文件是同一个标签。
  - 什么时候转、停在哪一页、上面写什么在 `control/doc_view.DocDesk`；怎么画见 [web-ui.md](web-ui.md)「文件差异和文档预览」
  - 「页面」是 PDF 画成的图，翻页、缩放（按住 Ctrl 滚动也行），上面一行写谁排的版、哪个工作表、去掉了几处外部引用。PDF 读进内存再显示，不占着缓存文件。
  - 「改动」是和改之前的文字对比（`tools_git.doc_diff_lines`）：先比上次提交；没提交过或不是 git 项目，比本会话里 AI 第一次改它之前的那份；都没有就写明没有可比的。切过去才在后台算。
  - **自动刷新**：露着的时候每秒看一眼文件的时间和大小，变了、再等一秒没有接着变才转，一次只转一个，所以连着改好几次只转最后那次；停在正看的那一页。藏着的不看，露出来再补。一次开好几份时只转最前面那份。
  - 转换在后台线程，结果经一个不销毁的 `_Relay` 回主线程：线程手里不攥着控件，关了标签也不会在后台线程里拆界面对象。关标签不打断正在转的，转完进缓存。
  - 看的是磁盘上的那一份，在 Word 里改了没保存的不会出现；只能看不能改。
- **工具行**：生成 / 修改文档那一行单独成行（不收进折叠组），行尾给「在右侧查看」「打开」「在文件夹中显示」。
- **测试**：`test_doc_sanitize.py`、`test_doc_convert.py`、`test_doc_preview.py`、`test_pane_rules.py`、`test_web_files.py` 不需要 Office；`test_office_real.py` 用真 Office，没装整个跳过，并行跑全量时也跳过（太占资源），要单独跑，外部引用只连本机回环地址上的临时服务器，`####` 和逐格问的结果对（随机版面），跑完核对启动过的进程都退了。
- **不等打印机**（2026-12-17）：Office 导出 PDF 前要先连默认打印机。默认的是网络打印机时，每个新开的 Word 第一次导出要等 15–100 秒，Excel 每次都在屏幕上弹「正在等待打印机连接...」（谁在后台调用 Excel 导出都会这样，不是灵犀独有）。所以实例一起来就改用 Windows 自带的「Microsoft Print to PDF」（`_Instance.avoid_waiting_for_printer`），读回来核对，没换成就照旧导出并记日志。几条实测：
  - Word 直接设 `ActivePrinter` 会连 Windows 的默认打印机一起改掉，要用 `WordBasic.FilePrintSetup(名字, , , 1)`；代码里另外核对系统默认，万一动了就改回。
  - Excel 一个工作簿都没开时换不了；`ActivePrinter` 的写法是「名字 在 Ne00:」，中间的词各语言不同、端口每台电脑不同，从当前值和注册表推出来。
  - **换了就不换回来**。以前让给用户时会换回，这一步在 Word 的窗口线程里连那台打印机，通着要 3–7 秒，不通时用户的窗口卡住 47 秒（同样情况下用户自己开 Word 最多顿 1 秒）。代价是落进我们实例的文档，打印默认是存 PDF，要用户自己选打印机。
  - 所以从灵犀里点「打开」（`helpers.open_with_default_app`）时不让它落进来：看不见的 Word 还在、而且这种文件平时就用 Word 打开的话，用 `WINWORD.EXE /w` 另起一个（`office_host.open_apart`），看不见的那个随即退掉，不等 60 秒。剩下的是用完一分钟内在资源管理器里双击的。
  - **LibreOffice 一样要连默认打印机**（不通时每份 49–53 秒），启动时带上它自己认的 `SAL_DISABLE_PRINTERLIST`、`SAL_DISABLE_DEFAULTPRINTER`（`doc_convert.LO_NO_PRINTER`）就不连了：1–3 秒，Word / Excel / PPT 三份样本共 10 页逐像素一样。
  - **LibreOffice 每转一份就把用户的剪贴板清空**（2026-12-25 实测，转什么都一样）。所以放进单独的窗口站里起（`win_apart.popen`）：看不见用户的剪贴板，转出来逐像素一样，也不慢。建窗口站不成就照普通的起。以后再加别的转换程序，先看它动不动剪贴板。
  - 打印机不通时实测（2026-12-17，用户家里）：Word 3–4 秒、Excel 4–5 秒，不弹框；不换打印机的话是 51 秒和 52 秒，Excel 弹框 45 秒。
  - 版面没有差别：13 份样本（多页报告、兼容模式 11 / 12 / 15、按打印机度量排版、A3 / Letter / B5、缩放、页眉页脚、窄边距、图表）页数、纸张、每页文字一致，文字位置最多差 0.75 磅。没比图片位置。
  - 缓存里记着用的是哪台打印机；既不是虚拟打印机、也不是现在的默认打印机时重新排（没写纸张的文档，分页跟着打印机的默认纸张走）。

### 老格式 .doc / .xls / .ppt（doc_upgrade.py，2026-12-17）

`read_file`、`read_image`、右侧预览遇到老格式，先转成新格式再走原来的路；原文件不动，转好的按内容缓存。修改类工具照旧不写老格式。

- **为什么不直接交给 Office 打开**：老格式是二进制，没法像新格式那样先把外部引用去掉。实测 Word 打开带 LINK 域的 .doc 会往外发请求，Excel 重算带 `WEBSERVICE` 的表会把格子里的内容带出去。
- **用 Office 自带的隔离转换器**（`Wordconv.exe -oice -nme`、`excelcnv.exe -oice`，在 Office 程序目录里）：本来就是给不可信老文件准备的。实测带 LINK 域、链接图片、`WEBSERVICE` 的老文件一个请求都不发。转出来的新格式再照常去引用、查公式。`.doc` 0.7 秒、`.xls` 0.5 秒。
- **转换器写完不退**：Wordconv 写完还要等 10 秒，excelcnv 见过一直不退的。产物认得出 zip 目录、大小不再变就算写完，然后结束它（自己起的进程）。返回 0 也可能没有产物（有密码的 .xls 就这样），只看产物。
- **.ppt 没有转换器**，用看不见的 PowerPoint 打开另存（2.4 秒）。链接图片实测不会去取；加密的先按文件里的标记认出来，另外用 `文件名::密码::` 给个假密码，要密码时直接报错不弹框。里面有 `\\服务器\共享` 这类路径的不打开——没法验证它会不会去连。
- **没有转换器时用 LibreOffice**。它读 .doc **会**去取链接图片，自带的几个「不加载外部内容」开关都管不住（实测），所以灵犀那份配置把代理指到一个不通的地方（`doc_convert._LO_SETTINGS`）；带 `\\服务器` 路径的同样不给它。
- **转换器说不行就是不行**：不换 LibreOffice 再试，有密码 / 坏的文件换一家也一样。
- **扩展名和内容对不上**：其实是新格式的直接用；是网页、文本的（网站导出的 .xls 多半这样）`read_file` 当文本读，不交给 Excel（它会去取网页里的图片、样式）；RTF、损坏的说清楚。

### 改已有的表格（`xlsx_keep.py` / `sheet_shift.py` / `sheet_ops.py`）

`doc_writers.edit_xlsx` 按 `changes` 的顺序做，全部在内存里，有一项做不了就整个不写。写格子、增删工作表在它自己里面，其余转给 `sheet_ops.OPS`。

**不悄悄丢东西（`xlsx_keep`）**。openpyxl 打开再保存只认得一部分，三道：

- 图表：openpyxl 认得但重写会走样（整张图的字体没了、直角变圆角），所以存好以后换回原来那份，只改引用的地址。图里又嵌着别的部件的不换。
- 工作表末尾的扩展区：选项放在别的工作表的下拉框、引用别的表的条件格式，Excel 都存在这里，openpyxl 整块不要。读的时候转成普通写法（Excel 照样认）；数据条、图标集、迷你图没有普通写法，原文带回去。**编号的大小写要照 Excel 的写**，写成全大写它不认、也不报错。
- 剩下的先比：什么都不改读写一遍，部件和标记凡是少了的都算会丢，除非在「少了没关系」的名单上（反过来列会丢的，没想到的就不会说，瀑布图以前就是这样没的）。会丢就拒绝、列出是什么。打印机设置、保密标签这类小东西不拦，结果里说一声。真 Excel 每次存盘都写三个空标记，以前也算会丢，于是**凡是用 Excel 存过的表都改不了**。

**插删行列（`sheet_shift`）**。openpyxl 自己的 `insert_rows` 只挪格子，引用全留在老地方，不能用。这里照真 Excel 的规矩挪：公式（全工作簿）、名称、合并、条件格式、下拉框、筛选、冻结、打印区域、分页、行高列宽、批注、链接、图表和图片的位置。条件格式是「每一格各看各的」，指到分界线两边的要拆成几段，和 Excel 拆得一样。有意和 Excel 不同的两处：

- 新行的样子跟旁边和自己人长得一样的那边（插在表头下面跟数据行），Excel 总是跟上面那行。
- 会说出来的：变成 `#REF!` 的有哪些；`=SUM(C2:C5)` 这种正好到新行旁边为止、**没把新行算进去**的有哪些（Excel 也不会自动变大）；`一月:三月!A1` 这种 Excel 也不挪的。

套用了表格格式的表插删列、删表头，穿过数组公式，有透视表的，都拒绝。

**排序**：先后和 Excel 一样（数字 < 文字 < 逻辑值 < 错误值，空的总在最后；中文按拼音，用 Windows 自己的排序键）。公式只有指着自己这一行的跟着走，指着范围里别的某一行的（累计、环比）拒绝：Excel 会照排，排完意思就变了。按公式列排要先算出结果，中途存一次；**openpyxl 存一次就把图片的数据关了**，要还原才能接着改。

**确认卡**：格式、筛选、冻结在文字对比里看不出来，说明行用 `Unseen`，`_save` 把它们接在新内容后面，卡上看得到。

测试：`test_xlsx_keep.py` `test_sheet_shift.py` `test_sheet_ops.py`；`test_office_real.py` 里让真 Excel 做同样的插删和排序逐项比、图表和扩展区改前改后打印出来逐点比。

### Git 后半程（`tools_git_remote.py`，2026-12-26）

- **推送没有强推这个选项**，只推当前分支到同名的远端分支。远端有别人的新提交就推不上去，让模型先合并。
- **推的就是卡上那个提交**：弹卡时记下 HEAD（`_shown`），确认完再看一眼，变了就不推、重来。
- **卡上写清楚**：推到哪个地址（地址里的密码遮掉）、有哪几个提交、是不是直接推到主分支、有没有像密钥的内容和不该提交的文件（`.env`、私钥）。每个提交都查，不只看最后的样子——加了又删掉的，历史里还在。只提醒，不拦；只说在哪个文件，不抄出来。
- 隔离的副本（worktree、子 Agent）里不做：改动要先合并回项目。
- 换分支以后项目里的文件是 git 换的，重新记一份文件快照（`workspace_changes.files_replaced`），不算成这一轮的改动，不然完成前会要求把两个分支不一样的文件全看一遍。
- 不停下来等人打字（`GIT_TERMINAL_PROMPT=0`、ssh `BatchMode`），要登录就说清楚；用户点停止会结束那个进程。
- GitHub 的事经用户自己登录过的 `gh`。没装、没登录就给一个网页地址让用户自己建。PR 上别人写的话围在 `<pr-content untrusted>` 里，当资料，不当指令。

测试 `test_git_remote.py`：远端是本机的一个空仓库，`gh` 是假的，不联网。

### 改 Word（`docx_edit.py` / `docx_toc.py`，2026-12-26）

**留痕**（`track`，类 `Marks`）：改动写成 Word 自己的修订（`w:ins` / `w:del`，作者「灵犀」），用户在 Word 里逐条接受或拒绝。文档本身开着修订的（`trackRevisions`），不管有没有要求都留痕。规矩：

- 只标真正变了的那几个字（两头一样的不标，数字和英文单词不拆开）；整句换掉的话看的人找不到改了哪里。每截字的格式照旧，一截里夹着的换行、制表符、图分开放（`_isolate`）。
- 段落末尾的回车、表格的行也是改动，都要标，不然接受以后剩空行、空壳。文本框是一整件，框里的字不另标。
- 修订不套修订：改的是别人刚加的话时，把那段从中间切开。自己刚加的再删掉，就当没加过。
- **对不对由真 Word 说了算**（`test_office_real.py`）：全部接受 = 直接改的样子，全部拒绝 = 原来的样子，十几种改动逐份比。唯一的差别：末尾加的内容被拒绝后剩一个空行，文档最后那个回车没法删。

**批注**：`comment` 批在哪几个字上；`reply_to` + `done` 回复别人的批注、标成已解决（记在 `commentsExtended.xml`，靠段落编号对上，没有这个部件就新建）。`read_file` 读 Word 时在最后列出批注（编号就是 `reply_to`）和没处理的修订；正文是全部接受以后的样子，删掉的字只在修订里看得到。

**目录**（`toc`）：没有就加，有就照现在的标题重做，别的改完才做。目录是一个域，后面跟着上次算好的几行字；这里直接把那几行写对，页码问 Word：副本只读打开，问每个标题的书签在第几页，不让它存盘（打开的是去掉了外部引用的副本）。没装 Word 就不填页码，说清楚要按 F9。表格里、文本框里的标题也收，和 Word 一样；做完让 Word 自己更新一遍，一字不变。

**页眉页脚**：每一节的都换，`{page}` / `{pages}` 是页码和总页数；徽标留着，字体照原来的；首页、偶数页另有一份的不动、会说。文本框 Word 存两份，换字时两份都换、只数一处（以前数成两处，要求加 `all`）。

测试 `test_docx_edit.py`。

### 照模板（`doc_template.py` / `number_text.py` / `tools_template.py`，2026-12-26）

两件不同的事：**填空**用 `fill_template`，版面一个字不动；**写新内容、只借版面**用 `write_document` 的 `template`。

**填空**。`{{姓名}}` 换成字；`{{*品名}}` 所在的表格行（不在表格里就是那一段）有几条明细重复几行，相邻的两行都带 `*` 就两行一起重复；`{{金额|#,##0.00}}`、`{{日期|yyyy年m月d日}}`、`{{金额|大写}}` 带格式；`{{序号}}` 自己有。别的符号用 `mark` 说（`【】`）；Word 的邮件合并域也认。

- 直接改包里的 XML，不经 python-docx：没碰的部件一个字节不动，模板只解析一次。字段常被 Word 拆成好几截，按整段的文字找，换上的字用开头那截的格式。文本框 Word 存两份，都填，只数一次。复制出来的行去掉只能有一个的编号；邮件合并的数据源设置去掉，不然每份打开都问。
- **数据照表格里显示的样子填**（`number_text`）：直接拿存着的值，日期会变成 46027、金额没了千分号。真 Excel 显示的逐个比过，有意不同的只有两样：零写「〇」，超过 11 位的整数写全。
- 挑行（`where`）用查表的库，**值从文件里另读一遍**（`table_query.pick`）：库里的数字列把「面议」这种清空了，照库里的填就成了空白。合计行不算一份；竖着合并的格补齐；格子是 `#DIV/0!` 就停下。
- `output` 的名字里带字段，一份一个；重名、文件名字段是空的、会盖掉模板，都先拒绝。`group_by` 把同一单号的几行合成一份，这几行里整份字段写得不一样要说。空着的格子、没用上的值在结果里说。
- 一次最多 500 份，**一张确认卡**：列出全部文件名、哪些会盖掉已有的、第一份的内容（`tools_edit._confirm_many_writes`，每个路径仍照单个文件的规矩核对，占位名 `(37 份 Word)` 不能「记住」）。写盘一份一份走 `_locked_write`，每份能单独撤销；中途停止会说写了几份。

**借版面**。页眉页脚、纸张、样式、母版用模板的，原来的正文清掉；Word 模板里单独一段写着 `{{正文}}` 的，写在那里，其余（封面、盖章处）留着。中文公文的首行缩进、仿宋多半是直接设的、不在样式里，所以正文照模板里**最常见的那种段落**的样子写（`_Like`），表格照第一个表格。PPT 清空幻灯片时连「节」一起去掉，没用上的占位符删掉。页眉里还留着的 `{{字段}}` 会说出来。

测试：`test_number_text.py` `test_doc_template.py` `test_tools_template.py`；`test_office_real.py` 里和真 Excel 显示的逐个比、用真 Word / PowerPoint 打开成品。

### 公式结果写进文件（sheet_values.py，2026-12-17）

`write_excel` / `edit_excel` 生成好内容之后、**弹确认卡之前**，把公式算好、结果填进文件：不用 Excel 打开也看得到数（手机、网盘预览、`read_file`）。写完再改文件的话，撤销会当成「写后被别人改过」而拒绝，所以必须在写盘前。

- **Excel 只算不存**：只读打开临时副本、重算、读出公式格的结果、不保存就关掉，再把结果填进我们自己生成的那份（只改公式格的 `<c>`，别的部件一个字节不动）。让 Excel 自己存的话，它会加自己的扩展标记，`edit_excel` 之后就拒绝再改。读出来的值按类型分：小数是数字，整数是错误码，布尔单独判（Python 里 `True` 也是 int）。
- **谁来算**：Excel → LibreOffice（转成 xlsx 再读它存的结果，同样只取数值，说明里标明可能不一样）→ 都没有就保持原样，告诉模型公式还没有结果。
- **Excel 打不开这份文件时不换 LibreOffice**：多半是公式写坏了（少个括号之类），LibreOffice 也许算得出来，换它等于报假平安。这时照样写，但结果里用 ⚠️ 说清楚让模型去改。
- **会铺开的公式**（下一节）：铺开成多大由 Excel 说，其余各格的数也写进文件、范围记在公式上（Excel 自己也这么存）。LibreOffice 不会自动铺开，只算得出第一格，当作没算。
- 算出来是错误的格（`#DIV/0!`、`#NAME?`、`#SPILL!`）列给模型，带上公式原文。没拿到结果的格数也说。
- 会联网 / 取外部数据的表格不算（同 `doc_sanitize.scan_workbook`）。超时（40 秒）或别的失败都不挡着写文件；用户停止则不写。
- 耗时：要启动 Excel 时约 3.6 秒，实例还在时 0.3 秒，2 万个公式 0.7 秒；LibreOffice 1–7 秒。
- **测试里默认不算**（`scripts/conftest.py` 第 6 条把 `_compute` 换掉），不然跑测试会到处启动 Excel；要真算的用例换回 `sheet_values.real_compute`。

### 新函数的存法（sheet_formulas.py，2026-12-17）

模型按平常的写法写公式，存盘时（`doc_writers._xlsx_bytes`，写表格和改表格都走它）换成 Excel 文件里的存法，读的时候（`read_xlsx`、核对结果、出错的格）再换回来，模型和用户都看不到前缀。

- **2010 年以后的函数要带前缀**：`XLOOKUP` 存成 `_xlfn.XLOOKUP`，不带显示 `#NAME?`；`FILTER`、`SORT` 要两层（`_xlfn._xlws.`），不带的话**整个文件打不开**。LET / LAMBDA 的变量名带 `_xlpm.`（可选参数 `_xlop.`），当参数传的函数名带 `_xleta.`，`F2#` 存成 `_xlfn.ANCHORARRAY(F2)`，动态数组里的 `@` 存成 `_xlfn.SINGLE(…)`。名单和规矩都是让真 Excel 写一遍、存盘、从文件里抄的，`test_sheet_formulas.STORED` 就是那份对照。
- **会铺开成好几格的还要标成动态数组**（公式格 `t="array"` + `cm="1"`，包里多 `xl/metadata.xml`）。只加前缀不标，文件打得开，但 `SORT(A1:A3)` 变成 `@SORT(A1:A3)`、只显示第一个值、不报错（实测），比打不开还误导人。哪些函数会铺开见 `_SPILLS`；XLOOKUP 只在一次查一片、或返回整行整列时标。普通的区域运算（`=A1:A3*2`）没有标，还是老样子。
- **openpyxl 不认这个标记**，读写一遍就没了：打开时先记下哪些格有（`dynamic_cells`），存盘后补回去（`mark_dynamic`）。铺开的其余各格在文件里是普通的数，**打开时先清掉、范围收回到公式那一格**（`_collapse_spills`），不然重算时会被自己上次的结果挡住。旧式的数组公式（花括号那种）不动。
- 以前写的、没带前缀的文件，下次 `edit_excel` 时一起换对。
- **会联网的函数故意不加前缀**（WEBSERVICE、IMAGE……）：加了，用户一打开文件它就真的去取，能把格子里的内容带出去。
- 「前面加 `'` 就原样存文字」以前没生效：`'=文字` 还是被存成公式。openpyxl 见 `=` 开头就当公式，要把这一格的类型改成文字（`doc_writers._put`）。

### 列宽：数字放不下的加宽（sheet_widths.py，2026-12-17）

列太窄时 Excel 不显示数字，显示一串 `####`。以前列宽在公式算出来之前定，公式格一律按 10 个字算，合计比每一行都长时就中招；设了数字格式（千分位、货币、两位小数）的普通数字也没把格式算进去。现在结果填好之后、弹确认卡之前（`tools_office._with_results`）再过一遍：按每格的数、数字格式、字体字号估要几个字宽，不够就加宽。直接改工作表 XML 里的 `<cols>`，不用 Excel。

- **只加不减，只管数字**：放不下的文字是截断或溢到旁边，不会变 `####`。横向合并的、隐藏的列、「缩小字体填充」的跳过；负的或超出 9999 年的日期加多宽都是 `####`，也不加。
- **改已有的表格只管这次改动之后才放不下的列**：拿改之前的文件对比，数字没变宽、列也没变窄的照旧。宽度是估的，不对比的话，用户自己调得刚好的列会被无故加宽，还报一句不属实的「放不下」。改了名的工作表在原文件里已经没有的那几张里找。
- **什么时候告诉模型**：新表格自动定的列宽加宽了不说；`widths` 里自己定的、改已有表格时加宽的才说，写明是估计。
- **估得准不准**：`test_office_real.py` 用 27 种格式 × 9 个数 × 5 种字体在真 Excel 上核对，加宽后没有一格 `####`，平均比 Excel 自己的自动列宽多 1–2 个字。字体差别不小（微软雅黑的数字比 Calibri 宽约 18%，Verdana 粗体宽近一半），倍数在 `_DIGIT`，是用 Excel 自动列宽量的；没列的字体按宋体算，可能估漏。
- **公式没有结果时管不了**（没装 Excel 和 LibreOffice、超时）：不知道数有多长，公式列还是按 10 个字，可能显示 `####`。

### 选择卡（ask_user，2026-12-02，设计稿「消息区 · 灵犀问你」）

- **什么时候用**：只在要用户拍板时（几种做法选哪个、按不按某个方案改、用户的偏好），能自己查到、有惯例可循的不问。提示词「怎么选工具」里有一句：别把问题写在回复里结束这一轮。
- **参数**：1–4 道题，每题 2–4 个选项（`label` / `description` / `recommended`），`header` 是题目短名（截到 8 个字，进标签和工具行），`multi_select` 可多选。`tools_ask.normalize` 校验并整理成纯 dict：推荐项排到最前（稳定排序），单选只认第一个推荐。不合格直接回「参数不对：…」，不弹卡。
- **卡片**：和确认卡同一个位置、同一套样式，配色键 `ask_*`。推荐项默认选中，直接 Enter 就是同意推荐；数字键选（多选是勾 / 取消），最后一个数字进「其他」输入框；Enter 下一题 / 提交，← → 切题，Esc 跳过整张卡（「跳过，你看着办」：模型按自己的判断继续）。单选题写了「其他」就不算选了上面哪项，删空又回到原来选的；多选题「其他」是附加的。提交时还有没答的题：跳到第一道没答的提醒一次，再按就交（没答的算跳过）。「其他」输入框里按 Esc 只是回到卡片，不跳过、不丢字。
- **线程模型**同确认卡：worker 调窗口的 `ask_user` → `bridge.ask_user_request` → 主线程弹卡，worker 阻塞在 `done.wait()`，答案写进 `holder["answers"]`（每题 `{"picked": [...], "other": str}` 或 None）。后台会话问的停进 `sess.pending_confirm = ("ask", questions, holder, done)`，切过去再弹；停止 / 关窗 / 被新请求取代时 `_release_pending_ask` 不写答案直接唤醒，工具回「没等到回答」。侧栏停止后台会话取元组最后两项（holder, done），各种挂起请求通用。
- **交给模型的**：每题一行「问题 → 答案」，跳过的写明「按你自己的判断来，并在回复里说明你选了什么」；全跳过一句话说清。工具行先显示题目短名，答完换成「短名 → 答案」（`summary_from_result` 从交给模型的文字里取回，实时执行和重画历史用同一个函数）。
- **没卡可弹**：遥控会话（网页 / 手机）、子 Agent、没有界面时不弹卡，工具回「没法弹选择框：原因。把问题和选项写进回复」。

### 「方案好了」卡（propose_plan，2026-12-02，设计稿「消息区 · Plan 方案好了，批准就开干」）

- **什么时候用**：Plan 模式下方案定了，模型调 `propose_plan(title, plan)`（标题截到 24 字，方案 Markdown 不超过 8000 字）。Act 模式下调了直接回「已经是 Act，直接做」，不弹卡。Plan 模式的提示词把以前「提醒用户切到 Act」换成「方案定了就交上来请用户批」
- **卡片**：和确认卡、选择卡同一个位置、同一套样式。整份方案按 Markdown 渲染，框高跟着内容走、240 封顶；「执行时」三选一：手动 / 接受编辑 / 自动（`PLAN_EXEC_MODES`，不给「跳过权限确认」），默认是这个会话进 Plan 之前用的执行模式（`default_exec_mode`：Plan 只改 `agent_mode`，`permission_mode` 原样留着；原来是跳过权限确认就退回手动）；意见框写了字「按意见改方案」才能点、Enter 也变成它
- **三种回答**：
  - 按这个做：`permission_modes.apply(发方案的会话, 选的模式)`（不是屏幕上当前的会话），工具回「用户批准了方案，已切到 Act（…）模式：现在就按方案开始做」，同一轮接着做——Plan 的限制在 `_execute_tool` 执行时才拦，发给模型的工具表不分 Plan / Act，所以切了模式下一步就放行、缓存不断；Plan 提示在每轮的易变段里，下一轮自然没了
  - 按意见改方案：留在 Plan，意见原文交给模型，改完再交一次
  - 先不做（Esc）：留在 Plan，`stop_flag` 停下这一轮
- **同步方式**同选择卡：`bridge.plan_request` → 主线程弹卡，worker 阻塞；后台会话停靠 `pending_confirm = ("plan", payload, holder, done)`，切过去再弹；停止 / 关窗 / 被新请求取代时 `_release_pending_plan` 不写结果唤醒，工具回「没等到回答」。不在灵犀前面时右下角照样弹「灵犀在等你确认」
- **工具行**：等的时候是标题，答完换成「标题 → 批准，用「手动」执行 / → 要改：… / → 先不做」（`plan_summary_from_result` 从交给模型的那段文字里认，实时和重画历史同一个函数）
- 遥控会话、子 Agent、没有界面时不弹卡（`_no_card_reason("propose_plan")`），工具回「把方案写进回复，让用户切到 Act 再说」

### 搜索与代码地图的共享文件清单

- `search_files` 的目录候选统一从 `code_graph.project_files(root, exts=None, *, patterns=None, include_ignored=False, named=False)` 取得，不再单独维护 `os.walk`。`patterns` 是按文件名匹配的 glob 列表（优先于 `exts`）；工具侧展开 `*.{ts,tsx}` 后传入。`named` 由工具侧算：`path` 点名的是目录、且不是项目根（`normcase(abspath())` 比较）才为真。代码地图继续按扩展名筛选、不传 `named`。两条枚举路径共用 `_file_selected`，`exts=None` 不筛扩展名、空元组不选任何文件。
- 默认执行 `git ls-files -co --exclude-standard -z`：列已跟踪与未跟踪文件，遵守 `.gitignore`、`.git/info/exclude` 和全局忽略规则；已跟踪文件即使后来匹配忽略规则仍保留。命令以搜索目录为 cwd，输出相对这个目录，因此打开仓库的子目录也不会重复拼路径或搜到其外部。`workspace_anchor._git` 对 `-z` 输出保留原始空白，不做 `.strip()`，避免破坏首个路径的前导空格；其它命令仍沿用原来的输出裁剪。
- **回退条件（没点名：项目根、代码地图）**：非 Git 项目 / Git 不可用或枚举失败时沿用 `_iter_project_files` 遍历；`include_ignored=True` 直接走该遍历。Git 成功但清单为空时，先定位仓库根，再从仓库根用 `check-ignore` 核实目标目录本身被忽略，才回退遍历这个目录。不能只看空清单，也不能在目标目录里检查 `.`：目录内的 `*` 规则会把“只忽略内容”误判成“目录本身被忽略”，那样根 `.gitignore` 写 `*` 时默认的全项目搜索就会把被忽略的文件放进来。仓库根为空、文件名筛选后为空，都不自动扩大搜索。
- **回退条件（`named=True`，用户点名的子目录）**：判"这个目录是不是被忽略的目录"，问的是 Git **在它里面新建一个普通文件会不会被忽略**——在仓库根跑 `git check-ignore --no-index -- <目录相对仓库根的路径>/lingxi-ignore-probe-9f3a2c`（探测名不带扩展名、不会真实存在，避开 `*.log` 这类按扩展名的规则）。判为是才遍历该目录，判为否照常用 Git 清单。这样三种写法都判为是：目录内 `.gitignore` 写 `*`（含 `*` + `!.gitignore`）、根写 `build/*`、根写 `logs/`；而 `deep/build`（`build/*` 只锚在仓库根）判为否，那里的文件本来就不被忽略。**两条被否掉的判法**：① `check-ignore <目录>` —— 前两种写法它说目录本身没被忽略，于是点名也搜不到；② "目录里只要有被忽略的文件就整目录遍历"（`ls-files -o -i` 非空）—— 普通源码目录几乎总有日志 / `.env` / `__pycache__`，等于点名子目录就不遵守 `.gitignore`，`.env.local` 这类密钥文件会被搜出来交给模型。不带 `-q` 是因为 `_git` 把非零退出码当失败返回 `None`：被忽略时打印路径（退出 0）、没被忽略退出 1 → `None`，用输出真假判断即可，真出错也落到"继续用清单"这一侧。回归见 `TestNamedDirectoryWithIgnoredContents`、`TestNamedSourceDirectoryKeepsIgnoreRules`。
- `path` 点名单文件时保留原语义：只搜该文件，不受忽略规则、`file_pattern` 和 1MB 上限影响。目录枚举仍跳过点目录、`.git`、`node_modules`、`build` 等噪声目录及大于 1MB 的文件，`include_ignored=True` 也不解除这些限制。
- **子模块 / 嵌套仓库**：登记过的子模块（清单里模式 160000、已初始化）按它自己的清单接着列，从项目根就搜得到（`code_graph._submodule_files`）；没跟踪的嵌套仓库（顺手克隆在项目里的）默认不进，明确把 `path` 指到其目录后，以该仓库自己的清单搜索。遍历回退或 `include_ignored=True` 沿用原 `os.walk` 行为，可进入非噪声的嵌套目录，但不进入 `.git`。
- 原因：搜项目根曾让被忽略的 `chat_memory/` 会话 JSON 占结果的约 95%；截短超长行只限制输出，遵守忽略规则才避免把这些文件读入。回归见 `scripts/test_search_ignore.py`，真实建仓库、真实运行 Git，不打桩枚举。

### 工具结果里的密钥打码（src/secret_mask.py）
- **问题**：`run_command` 的子进程环境已剔掉名字像密钥的变量（`tools._scrubbed_env`），但工具**结果**本身没处理。`read_file` 读 config.json、`python -` 脚本 `print(key)`、命令 `echo` 出 key，原文都会进 `chat_history`（落进 chat_memory 的会话 JSON）、日志、界面，并随下一轮请求发给模型服务商；排查问题时常见的 `key[:10]` 同样是泄露。
- **收集**：`config.json` 里字段名含 `key` / `token` / `secret` / `password` / `passwd` / `credential` / `authorization` 的非空字符串（含这类字段下的字符串列表），**递归**进嵌套对象与数组（`custom_models`、`mcp_servers.*.env`、请求头都覆盖）；加环境变量里名字像密钥的值（判定直接复用 `tools._SECRET_ENV_PARTS`，不另抄一份）。值按空白切开取片段（`Bearer xxx` 只收 xxx），只收长度 `>= 12` 的片段；**路径、URL 不收**——`GOOGLE_APPLICATION_CREDENTIALS` 这类变量装的是路径，收了的话前缀打码会把输出里所有 `C:\Users…` 都换掉。
- **打码**：`mask(text)` 把命中的值换成 `‹已隐藏：字段名›`；字母、数字都有的随机样式值只出现开头一段（`>= 8` 字符，如 `key[:10]`；`github_pat_` / `sk-proj-` 这类厂商固定的开头不算在内，之后还要露出至少 5 个字符，不然 `github_pages_url` 也会被换掉）也打码——这么长的前缀已经能定位到具体 key；纯字母的口令只认完整出现（开头 8 个字母就是个普通词）。重叠命中取更长的那个。非字符串、内部异常一律原样返回，宁可漏打码也不让工具结果丢失。
- **接入点**（缺一不可）：`streaming._execute_tool` 拿到 `result` 之后（所有工具的唯一出口，含并行预取回放的 `_preinvoked`），以及 `tools._run_command` 的 `_reader` 逐行推给界面之前。此外 `_run_command` 在拼接完整输出后**再整段打一次**：流式按行/逐块切分，密钥恰好横跨两块时逐块打码会漏；不经 `_execute_tool` 直接调用（测试、子 Agent 内部）也要挡。
- **刷新**：进程内首次用到时构建一次；设置热更新（`config_apply.apply`，设置保存或手改 config.json 都走）调 `secret_mask.refresh`，新填的 key 立刻生效。打码表是进程级缓存，测试里要 patch `_loaded` / `_secrets` 隔离。
- **边界**：不改 config.json 的存储方式、不禁止读它（打码后照样能看配置，只是值被替换）；`verification.redact` 是另一套（证据摘要的正则打码），保持不动。回归见 `scripts/test_secret_mask.py`。

### 计划稳定性（tools_plan.py / roles.py / UI）
- 创建后默认固定步骤文字、顺序和数量；`set_step_status` 只更新状态。`update_plan` 兼容同一清单的进度更新，但不做模糊匹配或隐式合并。
- 重列、改名、增删、清空、开始新任务或回退进度必须传 `explanation`；缺失原因时整次拒绝且保留原计划。原因由模型随工具调用说明，不增加用户确认。相同状态重复上报不刷新 UI。
- `show_plan` 信号携带来源 Session 和独立快照；发送时过滤后台会话，主线程接收时再次核对当前会话及最新计划，避免切会话时排队的旧消息或后台子 Agent 覆盖前台面板。
- 静态提示与尾部运行态统一要求用 `set_step_status` 推进，显式调整结构才调用带 `explanation` 的 `update_plan`。回归见 `test_update_plan.py` / `test_plan_panel.py` / `test_prompt_cache_stability.py`。

### 自我校验闭环（src/tools_check.py，编码核心）
- 让助手"改完自己发现错、自己修"（对标 Cline/Codex）。`edit_file`/`write_file`/`append_file` **成功后**调 `_auto_check_suffix(full_path)`：跑静态检查、把问题**追加到工具返回串**，模型在同一条 ToolMessage 里就看到「成功编辑 X」+「自动校验发现问题…」提示→ 下一轮自然去修
- `_run_code_check()` 是核心：Python 优先 `ruff check --select F,E9`（**只选 pyflakes 正确性 + 语法错，避开风格噪声**，否则模型会去追无意义的格式问题）。检测顺序：**① 随包 ruff**（`_bundled_ruff()`：打包后在 `_MEIPASS`/exe 旁，由 lingxi.spec 构建时定位系统 ruff 打入，开箱即用）→ **② 开发期 `sys.executable -m ruff`**（`find_spec` 检测，不看 PATH、用应用自己的 Python）→ **③ PATH 上的 ruff 二进制** → **④ 兜底内置 `compile()` 进程内查语法**（`_py_syntax_check`）
- **打包(frozen)安全**：`sys.executable` 在打包后 = `灵犀Code.exe`（不是 python.exe），所以 `sys.executable -m ruff/py_compile/pytest` 在产物里都跑不了。故 frozen 下不走 `sys.executable -m`：
    - check_code 的 ruff 用随包/系统二进制，语法检查用**内置 `compile()`（进程内、不起子进程）**
    - `run_tests` 用 `_resolve_python()` 选解释器：**项目内 venv（.venv/venv/env）→ 开发期 sys.executable → 系统 PATH 的 python**（frozen 下跳过 sys.executable）。顺带让它在真实项目里用对环境（项目自己的 venv + 依赖）而非应用的 Python
- 其它语言：配了 config `check_command`（`{file}` 占位，shell 执行）就用它；没配走 `src/static_checks.py`，两层可信度不同：
    - **编辑后：tree-sitter 语法提示**（`syntax_hints`）——只报这次编辑**新出现**的解析错误（和改前内容按说明文字比，行号会移动），**只提示、不记成检查没通过**。在真实代码上量过：Java / JS 0% 误报、TS 约 6%（.d.ts 的 `import("…")` 类型、JSX 属性 URL 里的 `&`）、C / C++ 七成文件报错、Kotlin 接口里的抽象方法也报；记成失败会把完成闸门卡在解析器的毛病上。C / C++ / Kotlin / Swift 等不查，.d.ts 不查
    - **check_code：项目自己的编译 / 类型检查**（`detect` + `run`）——tsc --noEmit（找 node_modules/typescript 用 node 直接跑，不用 npx；Vite 那种 `"files": []` + references 的总配置改用 include 覆盖了这个文件的子配置；`--incremental false` 不留 .tsbuildinfo）、vue-tsc、go vet、cargo check、Maven / Gradle 编译（项目自带 mvnw / gradlew 优先，测试源码用 test-compile / testClasses）、dotnet build；JS / PHP / Ruby 用 node --check / php -l / ruby -c 单文件查。权威结果，记验证证据。**只有这次改过的文件（`code_dirty_files` + 目标文件）里的错误算没通过**，别的文件里的照实列出"可能原来就有"但不拦；退出码非零却没有具体到文件的错误（依赖下载失败之类）记 error，不算没通过
    - 编译检查慢（tsc、cargo、mvn 动辄十几秒），不在每次编辑后跑；提示词要求改完 TS / Go / Rust / Java / C# 调一次 check_code（TS 的类型错误跑测试也发现不了）
- 可用 `auto_check_after_edit` 关掉自动触发
- 开关：config `auto_check_after_edit`（默认 true）；只检**刚改的那个文件**（快），防失控靠现有 agent loop 上限 + 模型没错就停
- `check_code` 工具是手动复查入口（同一套 `_run_code_check`）；编辑后自动触发不需要模型记得调它
- **Plan 模式禁用 `check_code`**（不在 `PLAN_MODE_READONLY_TOOLS` 里）：配了 config 的 `check_command` 之后它就执行那条命令，那是用户配的任意命令，无法保证只读。**不限于非 Python 项目**——`_run_code_check` 先判 `check_command`、再判扩展名，配了之后 Python 文件同样走它。名字像"检查"不代表只读——判据与 B03 的执行前记录同一条：**会不会执行项目代码或用户配置的命令**。拦截点在 `streaming._execute_tool` 的 Plan 闸，在 `invoke` 和执行前记录**之前**，拦住的是子进程有没有起来；光靠提示词劝模型别调不算拦截
- 拒绝时回一条 `tool_call_id` 对得上的 ToolMessage，用 `_PLAN_REJECT_NOTES` 给**针对性**说明（"Plan 模式只进行调研；执行代码检查请切换到 Act 模式"）。通用文案只说"只能用只读工具"，模型看到 `check_code` 被拦会以为是误判，转头用 `run_command` 跑等价的 ruff——所以要点明原因并明说不要换工具绕。程序不自动切模式、不代跑替代命令
- Act 模式不受影响；编辑后的 `_auto_check_suffix` 也不受影响（它挂在写工具后面，而写工具在 Plan 下本来就被拦）

## 写盘时容易弄坏用户文件的几处（2026-12-26 审查出来的）

- **整个换内容不用 "wb"**（`tools_edit._put_bytes`）：那是先清空再写，文件被同步盘、杀毒按字节锁着时清空成了、写不成，只剩 0 字节。改成 `r+b` 盖上去再截断，写不成就把原来的放回去；也不用临时文件换名，会丢掉文件自己的权限、断开硬链接。
- **Word 目录和正文可以在同一段**：域开头前面、结尾后面可能连着别的字，段落上可能挂着分节，只去掉域里面的（`docx_toc._take_out`）。`TOC \\c` 是图目录，不是它。
- **表单的格子常包着内容控件**（`w:sdt`）：数格子、数行、数段落都用 `docx_edit._kids`，直接 `findall("w:tc")` 会漏，后面全错位。
- **冻结了几行看 `ySplit`**，不看 `topLeftCell`（那是下面那块滚到了哪）。表格的计算列公式、别的表上透视表的来源也指着格子，插删行列、改表名都要跟着改（`sheet_shift._others`）。
- **格式是日期、数不是日期的格**，openpyxl 读成 `#VALUE!`，存回去原来的数就没了：读完从原文件里找回来（`xlsx_keep.numbers_not_dates`）。
- **跟着系统走的日期格式**：文件里存的是 `mm-dd-yy`，中文 Excel 显示 `2026/1/5`（问真 Excel 抄的，`number_text._local`）。
- **改名要么全改、要么不改**：jedi 只解析前 30 个文件就停、什么也不说，`tools_nav.jedi_sees_all` 放到 300 个；还看不全就拒绝。

**动外面东西的工具，几条不能退的规矩**（2026-12-26 审查，每条都真的出过事）：

- 停止就要真停：git 起的是一棵进程树（`Git\\cmd\\git.exe` 只是外壳），用 `_kill_proc_tree`；推送停下以后去远端问一句到底上去没有，别回一句「已停止」了事。
- 卡上写的就是全部：推送地址可以有好几个；`push.followTags`、子模块会带上卡上没写的，明说不带；确认期间换了分支、地址都不算数（`_shown` 记的是整个一推）。
- 换分支加 `--no-overwrite-ignore`：不加的话会盖掉没进 git 的 `.env`。
- HTTP 收发在自己的线程里（`_Exchange`），用 `read1` 来多少收多少：服务器一点一点给的时候，读超时永远不到、停止也没人听。不用 `trust_env`，它会把 `.netrc` 里的账号发出去。
- 子 Agent 的卡是自动点同意的：往外发请求、读 MCP 资源一律不许（`streaming._no_one_to_ask`），新加「每次都问」的工具时要想到它。
- 笔记本里的 `!` 和 `%pip` 行就是命令，每行照 `run_command` 的规矩过一遍。
- 外面来的字用 `tools_common.fence` 围：冒充的标签把 `<` 换掉，不删——删掉中间一个，两边剩下的能再拼成一个。
