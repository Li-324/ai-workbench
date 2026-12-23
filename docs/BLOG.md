# 从 0 到 1 搭建企业级 AI 工作台：多模型 RAG + 自动化经营日报 + 监控告警闭环

> 项目地址：Insight Workbench（FastAPI + Vue 3 + PostgreSQL/pgvector + APScheduler + Docker Compose）
> 本文包含：架构设计、关键实现、**真实的效果对比数据**、以及开发过程中踩过的坑。
> 所有对比数据均由仓库内 `backend/scripts/benchmark_report.py` 调用真实大模型（`deepseek-flash`）测得，原始结果见 `docs/benchmark_results.json`。

---

## 一、为什么要做这个项目

很多团队的「AI 落地」停留在“给大模型套一个聊天框”。但企业真正需要的是一条闭环：

1. **入口统一**：员工用同一个工作台对话，自由切换模型，问题能基于企业内部知识库回答，并且**知道答案出自哪份文档的哪一节**；
2. **权限可控**：不同角色能看到、能操作的东西不同，所有关键动作可审计；
3. **重复工作自动化**：每天的经营数据自动取数、清洗、生成简报并推送到飞书/企微群；
4. **出问题能发现**：数据没到、字段脏了、推送失败了，系统自己要能告警，而且**不能告警风暴**。

这就是 Insight Workbench 的目标。它的技术难点不在于“把大模型接进来”，而在于把 AI 放进一条**可靠、可观测、可运维**的工程链路里。

![智能助手：RAG 流式问答与引用溯源](images/chat.png)

## 二、整体架构

```mermaid
flowchart LR
    U["浏览器 · Vue 3 SPA"] --> NG["Nginx 网关<br/>静态资源 / 反代 / 限流 / SSE 透传"]
    NG --> API["FastAPI API ×2<br/>认证 · 对话 · 知识库 · 报表 · 监控"]
    API --> DB[("PostgreSQL 16 + pgvector")]
    API --> VOL[("appdata 卷<br/>raw/processed/reports/uploads/backups")]
    API --> LLM["大模型（OpenAI 兼容）"]
    API --> IM["飞书 / 企微机器人"]
    WK["worker · APScheduler"] --> PIPE["每日 09:15 数据流水线<br/>拉取→清洗→指标→报表→推送"]
    WK --> QC["每 30 分钟数据质量巡检<br/>告警去重 / 恢复"]
    PIPE --> DB & VOL & LLM & IM
    QC --> DB & IM
    UM["Uptime Kuma"] -->|/health| NG
    BK["backup · 每日 03:00"] --> DB & VOL
```

### 选型理由：为什么自研而不是直接套 Dify / Open WebUI？

| 方案 | 优势 | 放弃原因 |
| --- | --- | --- |
| Dify / Open WebUI + 胶水层 | RAG 和模型接入开箱即用 | 认证、RBAC、定时流水线、告警去重都要绕过其架构走 API 或改源码，最后变成一个“配置项目”，工程可控性差 |
| Streamlit 快速原型 | 两三天出 Demo | 流式体验、权限界面和视觉质感撑不起“企业级”，前端还是要重写 |
| **FastAPI + Vue 3 自研（采用）** | 每个环节可控、可测、可演示；核心代码约 3500 行，单人可维护 | 前端需要自己写（约 2500 行） |

模型接入走 **OpenAI 兼容协议**（`LLM_BASE_URL` + `LLM_API_KEY` + `LLM_MODELS`），DeepSeek、通义、智谱、Ollama、LiteLLM 只需改环境变量。数据库使用 PostgreSQL + **pgvector**；本地开发与自动化测试则回退到 SQLite（同一个 ORM 模型、同一个 `VectorType` 方言适配器），测试 47 个用例 4 秒跑完。

## 三、核心实现

### 3.1 认证与 RBAC

- Argon2id 哈希密码；JWT access token（60 分钟）+ refresh token（7 天）。**refresh token 的 `jti` 落库**：每次刷新都轮换并把旧令牌立即置为吊销，登出、改密、停用账号都会批量吊销。偷到旧 refresh token 也无法复用。
- 三级角色 `viewer < analyst < admin`，后端用 `require_min_role()` 依赖强制校验，前端只做展示层隐藏。矩阵见 `docs/ARCHITECTURE.md`。
- 登录防爆破双保险：应用层按 `IP+用户名` 滑动窗口 10 次 / 5 分钟；Nginx 层 `limit_req` 12 次/分钟 + burst 5。
- 审计日志覆盖登录、对话、文档、报表、巡检、用户与设置变更。

### 3.2 流式对话：SSE 事件协议与 Nginx 透传

```
POST /api/chat/conversations/{id}/messages/stream
→ data: {"type":"start","conversation_id":1,"model":"deepseek-flash","title":"出差住宿标准是多少"}
→ data: {"type":"citations","citations":[{"index":1,"title":"差旅与费用报销制度","section":"住宿标准","score":0.13...}]}
→ data: {"type":"delta","content":"根据《差旅与费用报销制度》[1]，"}
→ data: {"type":"delta","content":"一线城市普通员工住宿标准为 600 元/晚。"}
→ data: {"type":"done","message_id":12,"usage":{"prompt_tokens":...,"completion_tokens":...},"latency_ms":1720,"partial":false}
```

几个细节：

- 前端不用 `EventSource`（只支持 GET），而是 `fetch` + `ReadableStream` 手动切帧，因此可以 POST 长文本、带 `AbortController` 中途停止；
- 服务端在**独立会话**中写库：客户端断开（`CancelledError` / `GeneratorExit`）时也会把已生成的部分答案与审计日志落库，页面上“看到一半”的内容刷新后仍在；
- RAG 检索放入线程池（`asyncio.to_thread`），嵌入计算不会阻塞事件循环里其他请求的流式输出；
- Nginx 正则 location 单独关闭 `proxy_buffering / cache / gzip`，读超时放宽到 300 秒；应用响应头再带 `X-Accel-Buffering: no` 兜底。

### 3.3 RAG 知识库：切块策略比模型更影响效果

**切块**：按 Markdown 标题识别章节，同一章节的段落归组，**不跨章节合并**——这保证每个块的 `section` 标签准确、块内语义完整。章节内按 480 字切分、80 字重叠，且每个片段上限取 `max_chars - overlap - 1`，确保加上重叠后仍不超长。

**向量**：项目只配置了一个对话模型的 Key，而 DeepSeek 并不提供 embeddings 接口。因此默认实现了一个**离线特征哈希向量**：中文按字 / 二元 / 三元组、英文按词，带符号哈希（blake2b，跨进程确定）到 384 维并 L2 归一化。它没有语义泛化能力，但对制度问答这类**术语重合度高**的场景足够用，而且零依赖、零成本、可复现。代码里抽象了 `EMBEDDING_PROVIDER=openai`，生产环境可以一行配置切换到任意 OpenAI 兼容 embedding 服务。

有两个影响召回率的小改动值得记录：

1. 入库时对 `"{section}\n{content}"` 编码而不是只编码正文——“出差住宿标准是多少”能命中标题里的“住宿标准”；
2. 短查询与长文档的余弦相似度天然偏低，阈值从 0.12 降到 0.05，并且把块控制在 480 字以内，避免“长文本稀释”。

**密级过滤**：每个文档有 `min_role`，检索 SQL 里直接 `Document.min_role IN (...)`，viewer 搜不到分析师文档，也搜不到管理员文档——权限在检索层生效，而不是在生成后才过滤。

### 3.4 自动化日报：让大模型“只解读、不计算”

这是整个项目最核心的设计。**大模型的数字幻觉在“让它算数”时最容易出现**，所以我们把流水线拆成两段：

1. **pandas 预计算**（`compute_metrics`）：营收 / 成本 / 毛利 / 毛利率、环比、周同比、较 30 日均值、各业务线占比与环比、不良率加权、Top 涨跌业务、7 日趋势、异常波动、数据质量摘要——全部是确定性数字，整理成一个 metrics JSON；
2. **LLM 只负责写解读**：系统提示明确要求“所有数字必须原样引用自 metrics JSON，禁止自行计算”，输出固定四段式结构；
3. **数字回填校验**（`verify_numbers`）：抽取正文中所有数字，逐个核对是否来自指标 JSON（允许 ±0.55 的四舍五入误差；日期与结构性常量单独放行）。抽取到的数字 ≥ 5 个且未核验占比 > 20% → 判定输出不可信，**自动回退到确定性模板**；
4. **模板兜底**（`render_template_report`）：不调用任何大模型，用规则拼出同样结构的 Markdown 表格与建议。模板本身 100% 通过回填校验，保证“日报永不空缺”。

报表详情页会把校验结论直接展示给用户：全部通过是绿色条，有未核验数字是黄色条并列出具体数字，模板回退是橙色条并给出原因。

![报表中心：预计算指标、AI 解读与数字回填校验](images/reports.png)

### 3.5 监控告警：真巡检、去重、恢复，而不是只探活

- **数据质量巡检**（`worker` 每 30 分钟 + 手动触发）：数据缺失、业务线不完整、空值、非法值（负营收 / 不良率越界）、营收较近 30 日中位数偏离超过 45%——五类规则，每条告警都有明确的 key 与级别。
- **告警去重**：`alerts` 表以 key 唯一。同一告警在冷却期（默认 360 分钟）内再次触发只累加 `count`，不重复推送；超过冷却期仍存在则再次提醒。
- **恢复通知**：巡检通过时把仍处于 open、但本轮未触发的告警置为 resolved，并发送一张绿色「已恢复」卡片（含首次发现、恢复时间、影响期间触发次数）。
- **健康检查分级**：`/health` 只证明进程存活，不查库不调 LLM，供 Uptime Kuma 每 60 秒探测；`/ready` 检查数据库、数据目录可写性、worker 心跳（20 秒写入，超过 120 秒视为过期），`REQUIRE_WORKER=true` 时心跳过期返回 503。
- **可演练的故障注入**：管理员在「系统管理」选择“数据缺失 / 数据不完整 / 脏数据”并应用，立即作用于当天的模拟上游数据——巡检会真的报错、真的推送飞书告警；改回“无故障”后点击「拉取今日数据」再巡检，就会收到恢复通知。整个过程与真实事故处理完全一致。
- **Uptime Kuma** 作为独立容器运行在同一 Compose 网络，探测 `http://api:8000/health`，它负责“进程 / 端口 / 探针级”，应用内巡检负责“数据级”。

![监控面板](images/monitor.png)

### 3.6 可靠性与部署

- **调度器独立成 `worker` 容器**：uvicorn 起 2 个 worker 时，如果把 APScheduler 放在 API 进程里，每个进程都会触发一次定时任务，造成重复生成和重复推送。独立进程之外再加一层 `TaskRun(job_name, run_key)` 唯一约束：定时触发遇到当日已成功直接跳过，手动触发可重跑覆盖；无论成功失败，任务记录、告警、报表都在 `finally` 中提交。
- **推送健壮性**：飞书互动卡片（按级别红 / 橙 / 蓝 / 绿）、企微 Markdown 按 3900 字节安全截断（UTF-8 字节边界，不截断汉字）、两张 IM 都不支持的 Markdown 表格自动转成逐行文本；429 / 5xx / 网络错误指数退避重试 3 次，4xx 与业务错误码不重试；Webhook 地址在接口和日志里脱敏。
- **备份与恢复**：`backup` 容器每日 03:00 执行 `pg_dump -Fc` + 业务文件 tar，生成 SHA256 校验和；保留策略为最近 7 天全留、周日备份留 4 周、每月 1–7 日备份留 90 天。恢复脚本先校验 SHA256、停止 api/worker、`pg_restore --clean --if-exists --single-transaction`、只清理并还原业务子目录，再自动重启服务。
- **一键启动**：`docker compose up -d --build` 后由健康检查编排 `db → init(seed) → api/worker → web`；`init` 生成 400 天模拟经营数据、3 篇内置知识库文档和三个演示账号（admin / analyst / viewer）。

## 四、效果对比（实测）

实验设置：`deepseek-flash`，2026-12-23 当日数据，每种方案 3 次试验取统计值（脚本：`backend/scripts/benchmark_report.py`）。

| 方案 | 平均耗时 | 平均 tokens（入 / 出，其中推理） | 无法核验数字占比（均值 / 最大） | 关键指标命中 | 被校验门拦截 |
| --- | --- | --- | --- | --- | --- |
| 朴素 LLM 直出（原始 CSV → 自己算 → 总结） | **12666 ms**（9539–15356） | 2570 / 4791（推理 4184） | **12.2% / 18.5%** | 3.7 / 4 | — |
| 预计算 + LLM 解读 + 回填校验 | **3109 ms**（2536–3559） | 1130 / 754（推理 161） | **0.5% / 1.6%** | 3.7 / 4 | 0 / 3（阈值 20%） |
| 确定性模板（兜底） | 0 ms | 0 / 0 | 0% | 4 / 4 | — |

**怎么解读这组数据：**

1. **速度**：预计算方案平均快 **4.1 倍**。朴素方案把 7 天 CSV（2570 prompt tokens）交给模型算，模型是推理型模型，光推理过程就消耗了 2722–5340 个 reasoning tokens（占总输出 80% 以上）；预计算方案输入只有 1130 tokens 的指标 JSON，推理 tokens 降到 118–227。
2. **可核验性**：朴素方案每篇正文有 2–10 个数字无法与预计算的权威口径对上。典型例子：
   - 同一期数据，三次运行里“7 日累计营收”分别写成 `5555`、`5554.7`、`5555`，分业务 7 日累计营收在另一次运行里集体偏移（`7866` vs `7865.71`、`10991.76` vs `10992`）——连模型自己都不稳定；
   - `交易笔数环比 -15.4%`、`近 7 日累计 38883 万元` 这类指标，在朴素方案里即便算对了，也无从与权威口径核对；而在预计算方案里，所有出现在正文中的数字都必须来自指标 JSON，无法核验的只剩 0.5%（一次试验中的 `2,313.93`，推测为模型自行求和的派生值，已在前端以黄色警示条标出）。
3. **关键指标覆盖**：两方案都能覆盖 4 个核心口径中的 3.7 个——说明预计算并没有让摘要“少说信息”；它改变的是**说出来的数字是否可信、可追溯**。
4. **成本**：按输出 tokens 计，朴素方案平均 4791 vs 预计算 754（约 6.4 倍差距），大部分是花在推理上的无效开销。
5. **兜底方案**：模板 0 耗时、0 token、0 幻觉、关键指标 100% 覆盖，但文字可读性不如 LLM 解读——所以它只做兜底。当 LLM 失败或校验不通过时，流程会无缝回退，而不是给出一份“可能编了数字”的日报。

**另一个真实发现（推理型模型的 token 预算坑）**：如果用 `max_tokens=1400` 让 `deepseek-flash` 做朴素方案，它会先把 1400 个 token 全花在 `reasoning_content` 上，`content` 为空且 `finish_reason=length`。我们最初只看到“LLM 返回了空内容”；后来在错误信息中显式识别 `reasoning_tokens`，并把报表生成的 `max_tokens` 提高到 3000，问题才彻底解决。这也是为什么报表生成失败时**必须**有模板回退——否则一次预算耗尽就会让当天日报空缺。

## 五、踩坑记录

| # | 现象 | 根因 | 修复 |
| --- | --- | --- | --- |
| 1 | 启动报 `TypeError: unsupported operand type(s) for |: 'NoneType' and 'NoneType'`，无法求值注解 `date | None` | `from __future__ import annotations` 下，Pydantic 在类命名空间求值注解；字段名 `date` 覆盖了导入的 `date` 类型，变成 `None \| None` | 导入别名为 `DateType` |
| 2 | 首次 `python -m app.seed` 报 `unable to open database file` | 创建 SQLite 引擎时 `./data` 目录尚不存在 | `init_db()` 先从 `DATABASE_URL` 解析路径并创建父目录；容器内由 `ensure_dirs()` 提前建目录 |
| 3 | RAG 问“出差住宿标准是多少”零召回 | 切块把不同章节合并成 450+ 字大块，`section` 错位且短查询与长块余弦被稀释（0.07 < 阈值 0.12） | 按章节独立成块、标题拼入向量文本、阈值 0.05；顺带修复了“重叠后块长超限”（片段上限改为 `max_chars - overlap - 1`） |
| 4 | 校验门放过了编造的 `99999` | 容差用了相对值 0.5%，对 99952 这样的大数容差达到 ±500 | 改为绝对容差 ±0.55，覆盖四舍五入误差，不放过大幅偏差 |
| 5 | 一篇 7 个数字全是编造的报告被判 `success` | 拦截条件写成了“数字总数 ≥ 8 且未支持占比 > 20%”，7 个数字直接绕过 | 阈值降为 ≥ 5 |
| 6 | 合规的 LLM 报告被标了 1 个未核验数字 `19` | 正文引用了趋势数据里的“12 月 19 日”，允许集合只包含报告日期的年月日 | 从指标 JSON 的字符串中正则解析所有 `YYYY-MM-DD`，把年月日加入允许集合 |
| 7 | 朴素方案全部返回“LLM 返回了空内容” | 推理型模型把 `max_tokens=1400` 全用在 reasoning 上，`content` 为空、`finish_reason=length` | 错误信息识别 `reasoning_tokens` 并提示；报表 `max_tokens` 提到 3000；保留模板回退 |
| 8 | 管理员注入“数据缺失”故障后，点「立即巡检」却显示通过 | seed 已生成当天数据，只改设置不改数据，巡检读文件当然通过 | 应用故障设置时立即对当天数据执行一次模拟拉取（缺失时删除当日 raw/processed）；恢复为“无故障”不自动补数，由「拉取今日数据」或定时任务完成，更贴近真实演练 |
| 9 | （部署设计）流式对话在 Nginx 后“卡住后一次性吐出” | 默认 `proxy_buffering on` 会缓冲整个上游响应 | SSE 正则 location 单独关闭 `proxy_buffering/cache/gzip`，读超时 300s，应用层加 `X-Accel-Buffering: no` |
| 10 | （部署设计）加了静态资源 `add_header` 后安全响应头消失 | Nginx `add_header` 一旦在某 location 出现就不再继承上层 | 静态资源只用 `expires` 指令，不写 `add_header` |
| 11 | `python -m app.worker` 启动即崩溃：`'Job' object has no attribute 'next_run_time'` | APScheduler 3.11 中，调度器 `start()` 之前 Job 还没有 `next_run_time` 属性，而启动日志在 `start()` 前就打印了下次运行时间（单测没覆盖 worker 入口） | `describe_jobs()` 改为 `getattr(job, "next_run_time", None)`，缺失时用 `job.trigger.get_next_fire_time(None, now)` 推算；新增 `test_scheduler.py` 覆盖任务注册、描述与心跳写入 |
| 12 | 文档写明测试环境用 `console` 渠道，但本地 `.env` 里配了真实飞书 Webhook，担心单测误推送 | pydantic-settings 的优先级：进程环境变量 > `.env` 文件 | `conftest.py` 在导入 app 前把 `NOTIFY_CHANNELS=console`、`FEISHU_WEBHOOK_URL=""` 写入 `os.environ`，49 个用例全部零外呼；生产环境相反，由 Compose 注入真实值 |

## 六、上线清单与后续演进

**上线前**：更换 `SECRET_KEY`、数据库密码和演示账号密码；启用 HTTPS 与 HSTS；Uptime Kuma 仅绑定回环地址；完成一次备份恢复演练；用「发送测试消息」验证机器人与签名。

**如果继续演进，我会做这些**：

1. 引入 Alembic 管理表结构迁移（当前用 `create_all`，只适合只增不改的 v1）；
2. 把进程内限流器换成 Redis（多副本 API 下限流才有意义），并把聊天任务队列化；
3. Embedding 切换到 `bge-m3` 等语义模型（或混合检索：哈希向量 + BM25），用 30 条标注问答评测召回率与 MRR；
4. 可观测性：Prometheus 指标（LLM 延迟 / token / 回退率 / 告警数 / 任务耗时）+ Grafana；
5. 日报支持多数据源（真实数据库 / 对象存储 / 开放金融数据 API），指标 DSL 化；
6. 会话级审计与内容安全：敏感词、提示注入检测、输出水印。

## 七、总结

这个项目没有发明新算法，它的价值在于把几件“看起来简单”的事做扎实：

- **数据与生成分离**：pandas 算指标，LLM 写解读，再用数字回填校验兜底——实测把无法核验数字占比从 12.2% 降到 0.5%，耗时从 12.7 秒降到 3.1 秒；
- **告警是闭环**：巡检 → 冷却去重 → 恢复通知，每一步都能在界面上看到、在飞书群里收到、也能通过故障注入反复演练；
- **权限与审计在服务端**：前端只是展示层，检索层的密级过滤与接口层的角色校验一致；
- **可恢复**：备份带着校验和与保留策略，恢复脚本能真正还原数据，而不是只写不练。

完整代码、部署文档与复现实验脚本都在仓库中，欢迎按 `docs/DEPLOYMENT.md` 一键拉起体验。

---

*复现实验：*

```bash
# 1) 安装依赖并初始化本地数据
pip install -r backend/requirements-dev.txt
PYTHONPATH=backend python -m app.seed
# 2) 在 .env 中配置 LLM_API_KEY 后运行对比实验（会真实调用大模型 6 次）
PYTHONPATH=backend python backend/scripts/benchmark_report.py --trials 3
```
