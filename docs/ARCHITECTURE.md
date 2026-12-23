# 架构设计

> 对应版本：v1.0.0 · 技术栈：FastAPI + Vue 3 + PostgreSQL(pgvector) + APScheduler + Nginx + Docker Compose

## 1. 总览

```mermaid
flowchart LR
    U["浏览器<br/>Vue 3 SPA"] -->|HTTP :80/:443| NG["Nginx 网关<br/>静态资源 / 反向代理 / 限流 / SSE 透传"]
    NG -->|/api /health /ready| API["FastAPI API<br/>uvicorn ×2<br/>认证 · 对话 · 知识库 · 报表 · 监控"]
    NG -->|静态文件| ST["Vue 构建产物<br/>/usr/share/nginx/html"]

    subgraph DATA["数据层"]
        DB[("PostgreSQL 16<br/>+ pgvector")]
        VOL[("appdata 卷<br/>raw / processed / reports / uploads / backups")]
    end

    API --> DB
    API --> VOL
    API -->|OpenAI 兼容协议| LLM["大模型服务<br/>DeepSeek 等"]
    API -->|Webhook| IM["飞书 / 企微群机器人"]

    subgraph SCHED["调度层（独立进程）"]
        WK["worker 容器<br/>APScheduler"] -->|每日 09:15 日报| PIPE["数据流水线<br/>拉取 → 清洗 → 指标 → 报表 → 推送"]
        WK -->|每 30 分钟| QC["数据质量巡检<br/>告警去重 / 恢复"]
        WK -->|每 20s| HB["心跳写入"]
    end

    PIPE --> DB
    PIPE --> VOL
    PIPE --> LLM
    PIPE --> IM
    QC --> DB
    QC --> IM

    UM["Uptime Kuma<br/>127.0.0.1:3001"] -->|探测 /health| NG
    BK["backup 容器<br/>每日 03:00"] -->|pg_dump + tar| DB
    BK --> VOL

    DB --> INIT["init 容器（一次性）<br/>seed：建表 / 账号 / 历史数据 / 内置知识库"]
```

### 容器清单

| 服务 | 镜像 / 构建 | 对外端口 | 职责 |
| --- | --- | --- | --- |
| `web` | `deploy/nginx/Dockerfile`（Node 构建 → Nginx 托管） | 80（可选 443） | 前端静态资源、API 反向代理、边缘限流、安全响应头 |
| `api` | `backend/Dockerfile`（uvicorn ×2） | 仅内网 8000 | REST + SSE 流式对话、RAG 检索、认证与 RBAC、监控聚合 |
| `worker` | 同上，命令 `python -m app.worker` | 无 | APScheduler：每日报表、质量巡检、心跳；**独立进程避免多 worker 重复触发** |
| `init` | 同上，命令 `python -m app.seed` | 无 | 一次性初始化，退出即完成；`api` / `worker` 等待其成功后再启动 |
| `db` | `pgvector/pgvector:pg16` | 仅内网 5432 | 业务数据 + 向量（`vector(384)`） |
| `backup` | `deploy/backup/Dockerfile`（postgres:16-alpine + 脚本） | 无 | 每日 03:00 备份数据库与文件卷，保留策略 7 天 / 4 周 / 3 个月 |
| `uptime-kuma` | `louislam/uptime-kuma:1` | `127.0.0.1:3001` | 外部探活（与业务进程隔离，挂了也能告警） |

## 2. 核心链路

### 2.1 聊天（多模型 + SSE 流式 + 可选 RAG）

1. 前端 `POST /api/chat/conversations/{id}/messages/stream`（fetch + ReadableStream 解析 `data:` 帧，支持 `AbortController` 停止）。
2. 后端先落库用户消息，RAG 开启时在线程池中对问题做向量检索（避免阻塞事件循环），写入 `citations` 事件；随后组装 `system + 最近 10 条历史 + （检索结果 + 用户问题）` 调用 OpenAI 兼容的 `/chat/completions (stream=true)`。
3. 事件协议：`start → citations → delta* → done`，失败时追加 `error`；`done` 携带 `message_id / usage / latency_ms / title / partial`。
4. 客户端中断（`CancelledError` / 连接关闭）时保存已生成的部分内容并记录审计，保证「看到的就是存下来的」。
5. Nginx 对匹配 `^/api/chat/conversations/[0-9]+/messages/stream$` 的 location 单独关闭 `proxy_buffering / cache / gzip` 并放宽读超时到 300s。

### 2.2 RAG 知识库

- **解析**：txt / md / csv / json（UTF-8/GB18030 自动识别）、PDF（pypdf）、DOCX（python-docx，保留标题层级与表格行）。
- **切块**（`app/rag/service.py::chunk_text`）：按 Markdown 标题识别章节 → 同章节段落归组 → **不跨章节合并**（保证块内语义完整、`section` 准确）→ 章节内按 `max_chars=480`、`overlap=80` 切分；片段上限 `max_chars - overlap - 1`，保证重叠后仍不超长。
- **向量化**：入库时对 `"{section}\n{content}"` 编码，短查询命中标题词也能获得较高相似度。
  - 默认 `EMBEDDING_PROVIDER=hash`：中文按字 / 二元 / 三元组 + 英文按词做带符号特征哈希（blake2b，跨进程确定），384 维、L2 归一化——离线、零费用、零依赖；语义泛化有限，已在代码与 README 中注明。
  - 可切换 `openai`：任意 OpenAI 兼容 `/embeddings` 服务，只需改三个环境变量。
- **存储与检索**：`VectorType(TypeDecorator)` 在 PostgreSQL 上映射为 `pgvector` 的 `Vector(384)`，用 `<=>` 余弦距离排序；SQLite（本地开发/测试）退化为 JSON 文本 + Python 侧余弦。检索时按 `Document.min_role` 过滤文档密级（`viewer < analyst < admin`），阈值 `RAG_MIN_SCORE=0.05`，`top_k=5`。
- **引用**：检索结果以 `[1]…[n]` 注入上下文并在系统提示中要求句末标注来源；回答消息持久化 `citations`（文档、章节、片段、相似度），前端展示引用标签与可展开片段。

### 2.3 每日经营简报流水线

```mermaid
sequenceDiagram
    participant W as worker(APScheduler 09:15)
    participant P as 数据流水线
    participant L as 大模型
    participant D as PostgreSQL
    participant F as 飞书/企微

    W->>P: run_daily_report(trigger=schedule)
    P->>D: 查 TaskRun(daily_report, 日期) —— 已成功则幂等跳过
    P->>P: fetch_upstream() 拉取模拟上游 → raw_YYYY-MM-DD.csv
    P->>P: process_raw() 类型规范化 / 去重 / 派生毛利字段 → processed_*.csv
    P->>P: compute_metrics() pandas 预计算全部指标
    P->>P: evaluate_quality() 质量巡检
    P->>L: chat_completion(metrics JSON) 仅“解读”，不负责计算
    L-->>P: Markdown 正文
    P->>P: verify_numbers() 数字回填校验
    alt 校验通过（未支持数字占比 ≤ 20% 或数字总数 < 5）
        P->>D: Report(status=success) + 落盘 report_*.md
    else LLM 失败 / 超阈值
        P->>P: render_template_report() 确定性模板兜底
        P->>D: Report(status=fallback)
    end
    P->>F: push_report_with_alerts() 互动卡片 / Markdown
    P->>D: 更新 TaskRun(success/failed) + 推送状态 + 告警
```

**数字回填校验**（`app/services/report_service.py`）：

1. 递归收集指标 JSON 中所有数值，生成允许集合：原值、绝对值、保留 1 位 / 2 位 / 取整变体；日期数字（指标中出现的 `YYYY-MM-DD` 的年/月/日、报告日期）；结构性常量 `6 / 7 / 30`（业务线数、近 7 日、近 30 日）。
2. 抽取正文数字（先剔除有序列表序号），与允许集合做**绝对容差 ±0.55** 比较——覆盖四舍五入到整数或一位小数的误差；**不使用百分比容差**（否则 `99952` 会放过编造的 `99999`）。
3. 当抽取到的数字 ≥ 5 个且未支持占比 > `GROUNDING_MAX_UNSUPPORTED_RATIO`（默认 0.2）→ 拒绝 LLM 输出并回退模板；未超阈值则保留原文并在 `grounding_json` 中记录未核验数字，前端以警示条展示。

**幂等与持久化**：`TaskRun(job_name, run_key)` 唯一约束；定时触发遇到当日已成功直接跳过，手动触发允许重跑覆盖；无论成功失败，TaskRun / 告警 / 报表都会在 `finally` 中提交。推送失败（全部渠道失败）会抛 `PushError` 让任务标记失败并触发 `pipeline:push_failed` 告警，下次定时重跑会重新生成并重试推送。

### 2.4 数据质量巡检与告警闭环

- 规则（`evaluate_quality`）：

  | key | 级别 | 触发条件 |
  | --- | --- | --- |
  | `data_missing` | critical | 期望日期的原始数据文件不存在 / 为空 |
  | `data_incomplete` | critical | 业务线不足 6 条或记录数异常 |
  | `data_nulls` | warning（≥3 个为 critical） | 数值字段为空或无法解析 |
  | `data_invalid_values` | critical | 营收 ≤ 0、成本 < 0、不良率超出 0~30%、客户/用户/交易为负 |
  | `data_anomaly` | warning | 单业务线营收较前 30 日中位数偏离超过 ±45% |

- 期望日期：过每日数据截止时间（默认 09:00）后期望当天，否则期望昨天；手动「立即巡检」始终检查当天。
- 告警生命周期（`alerts` 表）：`raise_alert(key)` 首次触发立即推送；`open` 状态在冷却期（默认 360 分钟）内只累加 `count` 不推送；巡检恢复后由 `resolve_missing()` 置为 `resolved` 并推送一次绿色「已恢复」卡片。`PUT /api/admin/settings` 注入演示故障时立即作用于当日数据；恢复为 `none` 不自动补数，需手动「拉取今日数据」或等定时任务——这样巡检 → 告警 → 补数 → 恢复的闭环与真实运维一致。

### 2.5 健康检查分级

| 端点 | 依赖检查 | 用途 |
| --- | --- | --- |
| `GET /health` | 无（只证明进程存活） | Uptime Kuma / 负载均衡高频探活；不查库、不调 LLM |
| `GET /ready` | 数据库 `SELECT 1`、数据目录可写、worker 心跳（20s 写入，>120s 视为过期） | 就绪判断；`REQUIRE_WORKER=true` 且心跳过期时返回 503 |

## 3. 数据模型

```mermaid
erDiagram
    users ||--o{ refresh_tokens : has
    users ||--o{ conversations : owns
    conversations ||--o{ messages : contains
    users ||--o{ documents : uploads
    documents ||--o{ document_chunks : "split into"
    users ||--o{ audit_logs : "acts (logical)"
    reports ||--o{ task_runs : "logical link via detail"

    users { int id PK string username string role string password_hash bool is_active }
    refresh_tokens { string jti PK int user_id datetime expires_at datetime revoked_at }
    conversations { int id PK int user_id string title string model bool rag_enabled }
    messages { int id PK int conversation_id string role text content json citations int prompt_tokens int completion_tokens int latency_ms }
    documents { int id PK string title string filename string stored_path string sha256 string status int chunk_count string min_role int uploaded_by }
    document_chunks { int id PK int document_id int chunk_index string section text content vector embedding }
    reports { int id PK date report_date string status text summary_md json metrics_json json grounding_json string model int latency_ms datetime pushed_at string push_status }
    task_runs { int id PK string job_name string run_key string status string trigger json detail }
    alerts { int id PK string key string level string status int count datetime last_notified_at datetime resolved_at }
    audit_logs { int id PK string username string action string resource json detail string ip }
    system_settings { string key PK json value }
```

要点：

- `conversations` / `messages` / `documents` 删除时级联清理子表；文档同时删除磁盘源文件。
- `TaskRun` 对 `(job_name, run_key)` 唯一约束，是幂等的最后一道防线（并发插入冲突时回滚重查）。
- 业务文件与数据库分离：`data/raw`、`data/processed`、`data/reports`、`data/uploads` 在卷上，数据库只存元数据与向量；备份脚本同时覆盖两者。
- `system_settings` 存放 `demo_fault`、`last_quality_check`、`worker_heartbeat` 等运行时状态。

## 4. 权限矩阵（RBAC）

角色等级 `viewer(1) < analyst(2) < admin(3)`，JWT 携带角色，后端依赖 `require_min_role()` 强制校验，前端仅做展示层隐藏。

| 能力 | viewer | analyst | admin |
| --- | --- | --- | --- |
| 多模型对话 / 会话管理（仅自己的会话） | ✅ | ✅ | ✅ |
| 检索「全员可见」「分析师及以上」知识库文档 | ✅ | ✅ | ✅ |
| 检索「仅管理员」知识库文档 | ❌ | ❌ | ✅ |
| 上传 / 删除 / 重建索引知识库文档 | ❌ | ✅ | ✅ |
| 查看报表、监控面板 | ✅ | ✅ | ✅ |
| 生成报表、推送报表、立即巡检、拉取数据 | ❌ | ✅ | ✅ |
| 用户管理、审计日志、系统设置、故障注入、通知测试 | ❌ | ❌ | ✅ |

其他安全措施：Argon2id 密码哈希；access token 60 分钟 + refresh token 7 天且每次刷新轮换、旧令牌立即失效（`refresh_tokens.jti` 落库支持吊销）；修改密码 / 停用账号 / 重置密码时吊销该用户全部刷新令牌；登录失败按 `IP+用户名` 10 次 / 5 分钟限流（应用层）+ Nginx 12 次/分钟边缘限流；Webhook 地址在接口与日志中脱敏；全部请求通过 `X-Forwarded-For` 还原客户端 IP（uvicorn `--proxy-headers` + Nginx）。

## 5. 关键取舍

| 决策 | 原因 |
| --- | --- |
| 调度器独立成 `worker` 容器而非在 API 进程内起 APScheduler | uvicorn 多 worker 下每个进程都会触发一次定时任务，造成重复生成与重复推送；独立进程 + TaskRun 唯一约束双重保险 |
| 指标由 pandas 预计算，LLM 只做解读 | 实测朴素直出方案无法核验数字占比 9.7%~12.2%、耗时约 10~12.7s；预计算方案 0.5%~0.6%、约 3.1s（见 docs/BLOG.md） |
| 离线哈希向量作为默认 embedding | 仅有一个对话模型 Key 时也能开箱即用 RAG 演示；接口抽象为 provider，可一行配置切换 OpenAI 兼容 embedding |
| SQLite 回退 + `VectorType` 方言适配 | 本地开发、单测无需 Docker/PostgreSQL，CI 秒级跑完；生产走 pgvector |
| 不使用 Alembic（v1.0.0） | 演示项目保持依赖精简，启动用 `create_all` 幂等建表；后续演进建议引入 Alembic（见部署文档「升级」） |
| 进程内限流器 | 单实例部署足够；水平扩展 API 时替换为 Redis 计数器（部署文档已标注） |
| 健康检查拆成 `/health` 与 `/ready` | `/health` 不能被数据库/大模型拖慢或拖挂，否则探活本身会误报 |

## 6. 代码结构

```
backend/app/
├── main.py              FastAPI 入口、/health、/ready、异常处理
├── config.py            pydantic-settings 配置（.env / 环境变量）
├── db.py                引擎、会话、VectorType（pgvector / SQLite 双路径）
├── models.py            ORM 模型
├── schemas.py           Pydantic 请求/响应模型
├── security.py          Argon2、JWT、RBAC 依赖、client_ip
├── ratelimit.py         滑动窗口限流器
├── settings_store.py    system_settings 读写
├── audit.py             审计日志
├── seed.py              python -m app.seed 幂等初始化
├── worker.py            python -m app.worker 调度进程入口
├── llm/client.py        OpenAI 兼容客户端（同步重试 + 异步流式）
├── rag/                 embeddings / parser / service（切块、入库、检索）
├── services/
│   ├── data_pipeline.py 模拟上游、清洗、质量巡检、指标预计算
│   ├── report_service.py 数字回填校验、模板、LLM 报表、推送
│   ├── notifier.py      飞书卡片 / 企微 Markdown / 控制台，重试与截断
│   ├── alerts.py        告警触发 / 冷却去重 / 恢复
│   └── monitoring.py    巡检流程编排
├── jobs/
│   ├── runner.py        任务执行器（TaskRun、幂等、失败告警）
│   └── scheduler.py     APScheduler 任务注册
└── routers/             auth / chat / knowledge / reports / monitor / admin
frontend/src/
├── views/               Login / Chat / Knowledge / Reports / Monitor / Admin
├── components/          MarkdownView（marked + DOMPurify）、TrendChart（SVG 柱状图）
├── api.js               请求封装、401 自动刷新重试、SSE 流解析
├── router.js            路由与角色守卫
└── styles.css           设计系统
```
