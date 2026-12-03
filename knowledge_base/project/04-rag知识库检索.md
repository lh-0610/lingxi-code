# RAG 知识库检索

## 功能概览
灵犀能对一个本地资料目录（`config.json` 的 `rag.kb_dir`，放 `.md` / `.pdf`）做语义检索，让 AI"只依据资料回答并标注来源"。整条链路：

摄取（Markdown 标题分层切块 / PDF 按页切）→ DashScope embedding → **Chroma** 向量库 → 向量召回（分域配额 + 相似度阈值）→ cross-encoder 精排（可选）→ 拼成带 `[1][2]` 编号和出处的上下文喂给模型。

代码在 `src/rag/`（`chunk.py` 切块、`embed.py` 向量化、`index.py` 摄取与重建、`store.py` 向量库、`retriever.py` 检索、`rerank.py` 精排），工具入口是 `search_knowledge`（`src/tools_rag.py`）。`kb_dir` 为空 = 未启用。

## 摄取与切块（`src/rag/index.py` + `chunk.py`）
- **Markdown**：先按标题分层，保留"标题路径"（`文档标题 › 二级 › 三级`），检索时显示出处，也拼进 embedding 文本（`标题路径\n\n正文`）提升召回。代码围栏 ``` / ~~~ 内的 `#` 不当标题。
- **PDF**（可选依赖 pypdf）：**按页切**，heading 填「第 N 页」，引用能定位页码；且**不做 Markdown 解析**——PDF 正文里的 `#` 和 ``` 只是普通字符，当语法会凭空造出错误标题，还会因围栏状态翻转让后面整篇切错（`iter_plain_chunks`）。没装 pypdf 而目录里有 PDF → 重建时明确报错，不静默跳过（"放进来却没被索引"比报错更难发现）。
- **按大小切**：默认 chunk_size=800、overlap=120。关键设计是**任意相邻块都保留 overlap 字符的上下文**：短段落打包成块，每关闭一个块就用它尾部 overlap 字符作为下一块的开头；超长段落滑窗步进 `size-overlap` 硬切。（早期只在硬切超长单段时才有重叠，短段拼块前后完全无重叠——已修。）
- **分域（category）**：`kb_dir` 下的**顶层子目录名**就是分域名，根目录下的文件归 `default`。分域随每块写进 Chroma metadata。

## 向量库：从 numpy 换成 Chroma（`src/rag/store.py`）
- **早期方案**：numpy 暴力 cosine + 自己写的 manifest / 分代数据文件，理由是零重依赖。
- **为什么换**：不是为了性能——当时 78 块的规模下 numpy 点积本就够快。换库是为了 **metadata 过滤**（按 category 分域检索，见下）和**主流选型的可迁移性**。依赖 `chromadb>=1.5`。
- 落盘：`chat_memory/rag_index/chroma/`（一个 Chroma `PersistentClient` 数据目录，collection 名 `kb_<store>_v1`，cosine 空间）。旧版 numpy 散文件索引（`rag_index/<name>/*.npy`）不兼容，检测到只在日志提示一次"请重建"，按未建索引处理。
- 面试可讲点：换库时把旧实现的三项保证逐条找了等价物，一项没丢——这比"换了个更流行的库"更值得讲。

### 保证一：块级增量复用 → chunk hash 当 document ID
- 每块的 ID = `sha1(标题路径 + 正文)`。「哪些块已经 embed 过」退化成「哪些 ID 已存在」，不再需要单独的向量缓存文件。
- 重建时只对新增 / 改动的块调 embedding API，没变的块直接复用库里的向量（省钱、快）；删掉的块在重建时自然消失。
- **换了 embedding 模型 / 端点 → 整库重新 embed**，绝不复用异空间的向量。端点比较前先规范化（`/v1` 与 `/v1/` 算同一个，否则会误判"端点变了"整库重刷）。
- 附赠**内容去重**：同 hash 只会有一条，同一份资料的多个副本不会各占一个 top-k 名额；重建统计里报实际入库数和去重数。

### 保证二：事务性 → staging + 三段式改名提交
Chroma 没有事务，用改名补：
1. 新数据全部写进 `kb_x_v1__staging`（此刻 main 还是完整旧索引；写失败就删掉半成品，main 不动）；
2. **提交点**：main → `__old`、staging → main；
3. 删 `__old`（失败也不影响正确性）。

任一步崩溃后，`load()` 里的 `_recover` 从残留状态推断：main 在 → 清掉 staging / old 废数据；main 不在、old 在 → 崩在两次改名之间，**回滚**（old 改回 main，丢弃 staging）。所以绝不会出现「新向量 + 旧元数据」，也不会索引凭空消失。

### 保证三：索引锚 → manifest 存进 collection metadata
- manifest（`generation / kb_dir / embed_model / embed_base_url / chunk_size / chunk_overlap / chunks / dim`）整体 `json.dumps` 存进 collection metadata 的 `lingxi_manifest` 键。
- 存成一个字符串而不是摊成多个键：绕开 Chroma metadata 的取值类型限制和保留键前缀，且能原样往返。manifest 读不出来 → 当空处理，锚校验会 fail-closed 要求重建。

### 读写安全
- 所有索引读写持模块级 `RLock`（后台重建线程 vs agent 检索线程 vs 多 worker 并发检索）；同一数据目录复用同一个 client（重复构造在 Chroma 里会因 settings 冲突报错）。
- `load(for_write=True)`：读不出活动索引（目录损坏 / 被占用）就**抛出中止**，绝不把"读不出来"当"空索引"拿新数据顶掉一个其实完好的旧索引；纯读路径按空返回、不缓存，下次重试。
- 提交前把关整块矩阵：必须二维、全有限，否则拒绝提交、保留旧索引（防"重建报成功、检索却查不到"）。复用的旧向量也逐条校验（维度、nan/inf），坏的丢掉重新 embed。

## 检索（`src/rag/retriever.py`）
- `retrieve()`：query → embed → 向量 top-k → `min_score` 过滤 → 可选 rerank。
- **分域配额**（`_balanced_search`）：`scope="all"` 且索引里有多个域时，**每个域各查一遍、按名次轮转合并**（先取每域第 1 名，再取第 2 名……），某域取完名额自动让给别的域。解决的问题：同一个库里放两批同题材资料（比如本项目的实现文档和通用学习资料都在讲 MCP / RAG / Agent 主循环），标题几乎一样、向量空间里天然难分，不分域的话 top-k 会被一批占满，模型把别人的做法当成你的——**张冠李戴比返回噪声更难发现**。
- 工具参数 `scope` 可指定只查某个域；域名写错时工具直接把可用分域列给模型，不返回空结果让它误以为"知识库里没有"。
- **`min_score` 必须设**：只有 `min_score > 0` 才过滤，设 0 等于整个阈值机制关闭，问什么都硬凑满 top_k 条，「知识库中没有相关内容」的兜底路径成了死代码。分域配额保证另一个域也拿到名额，正是靠 `min_score` 把其中不相关的剔掉，两者配套。代码默认 0，`config.example.json` 给的起点是 0.32（text-embedding-v3 下的保守值，建索引后按实际分数微调）。
- **两阶段 rerank**：开启时向量先粗召回 `max(top_k, rerank_top_n)` 条，再用 DashScope `gte-rerank-v2`（cross-encoder，把 query 和候选拼在一起打分）精排成 top_k。rerank 失败或响应不可信（index 重复 / 越界、分数非有限）→ 回退向量顺序，保证总能出结果。
- `format_context()`：拼成 `[n] 来源: 路径 › 标题（相关度 x）` + 正文，有重排分优先显示重排分。
- 面试可讲点：向量召回是双塔（query、doc 分开编码），快但粗；rerank 是交叉编码，准但贵，所以只对小候选池做。

## 索引锚一致性校验（fail-closed，单一判据）
换了知识库目录 / embedding 模型或端点 / 切块参数却没重建，旧索引就不该拿来答题。`anchor_mismatch()` 是 `index_status`（UI 状态行）和 `retrieve`（实际检索）**共用的唯一判据**，缺字段一律 fail-closed，抛 `IndexMismatchError`。所以绕过 GUI 直接调工具也不会用错索引。

还区分了两件事：**索引未建**（count==0）抛错；**有效索引但没命中**才返回空列表。绝不把"没建索引"当成"检索成功、没有相关内容"。

## 知识库工作区与会话锚定
- 知识库是一个独立工作区：会话 `session_kind="rag"`、`rag_mode=True`，只绑 `search_knowledge` 一个工具（`tools.build_rag_tools`），执行层还有一道硬拦截（`streaming._execute_tool` 在 rag_mode 下拒绝其它工具）；system prompt 换成 `RAG_SYSTEM_PROMPT`（只依据检索内容作答、标引用、查不到如实说）。新建知识库会话避开 Claude Code（CLI 没有 search_knowledge）。
- **会话锚定知识库** `Session.rag_kb_dir`：历史会话锚定库 A、配置切到库 B 后，**三层都校验**——发送前（`ui/send.py` 直接拦下并提示）、加载历史会话时（`rag_sidebar._check_rag_session_anchor` 提示）、工具层（`search_knowledge` 是所有发送路径的最后一道闸，拒绝检索），绝不静默检索到 B。
- **空锚点只在检索确实跑在有效索引上之后才绑定**：未建索引、锚不一致的失败检索不该把一个空会话钉死在某个库上（"有效索引但未命中"算用过这个库，会绑定）。
- 发送前还会即时查一次 `index_status`，索引不可用就不发——避免一次注定无果的模型调用。

## Embedding（`src/rag/embed.py`）
默认复用千问 key 和 DashScope OpenAI 兼容端点的 `/embeddings`，模型 `text-embedding-v3`，每批 10 条、失败重试 3 次。每批返回要校验：条数对得上、每条非空、维度一致、全是有限数——HTTP 200 但数量不符也按失败处理，防向量与块错位。

## 重建与界面
- 侧栏「知识库」卡片选目录、点「重建索引」；重建跑在后台线程，**开始时给全部配置拍快照**，worker 全程用快照，完成时发现配置已变就把结果标成"已过期"，不冒充成功。重建期间禁止切目录。
- 读取索引状态也在后台线程（第一次要打开向量库，实测 1.77s，以前放主线程会卡住界面），结果带请求序号、只认最新一次；启动 2.5s 后空闲预热一次。
- 设置弹窗有「知识库」页可视化编辑参数。

## 成本与稳健性保护
- 切块参数：chunk_size 下限 100（防 `chunk_size=1` 把 1MB 文档切成百万块、十万级 embedding 请求）；`0 <= overlap < chunk_size`。
- 上限（`src/limits.py`）：单文件 50 MiB、单次扫描源文件总量 200 MiB、切片总数 10 万；切片数在调 API 前**边切边查**，不等全切完再 len（否则保护触发前内存就可能先爆）。
- 任一文件读取失败 → 中止重建、保留旧索引（只跳过失败文件会把"读不出来"当"文件没了"，清掉它的索引）。
- 布尔配置严格解析（`config._cfg_bool`）：`bool("false") == True`，手改配置写 `"false"` 会静默打开付费的 rerank；现在只认 true/false/1/0/yes/no/on/off，乱写回退默认并告警。数值参数非法也回退默认。

## 配置（config.json 的 rag 段）
`kb_dir` / `embed_model` / `embed_base_url` / `embed_api_key` / `top_k`（5）/ `chunk_size`（800）/ `chunk_overlap`（120）/ `min_score` / `rerank`（false）/ `rerank_model`（gte-rerank-v2）/ `rerank_top_n`（20）/ `rerank_url`。RAG 配置都是用的时候现读，热更新后直接生效，不会触发聊天模型重建。
