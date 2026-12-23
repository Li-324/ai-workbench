# Insight Workbench · 企业级 AI 工作台

> 多模型对话 + RAG 知识库 + 自动化经营日报 + 监控告警闭环 —— FastAPI · Vue 3 · pgvector · APScheduler · Docker Compose

![Python](https://img.shields.io/badge/Python-3.12-3776ab?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.168-009688?logo=fastapi&logoColor=white)
![Vue](https://img.shields.io/badge/Vue-3.5-42b883?logo=vue.js&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-4169e1?logo=postgresql&logoColor=white)
![Docker Compose](https://img.shields.io/badge/Docker%20Compose-one--command%20up-2496ed?logo=docker&logoColor=white)
![Tests](https://img.shields.io/badge/tests-49%20passed-0aac23)

![演示动图：登录 → 智能助手(RAG) → 知识库 → 报表中心 → 故障注入 → 监控面板](docs/images/demo.gif)

## 项目简介

一个可以直接部署到内网/云服务器的 AI 生产力平台，把「聊天、知识库、自动化报表、监控告警」放进同一条可靠、可观测的工程链路：

| 模块 | 能力 |
| --- | --- |
| 💬 **智能助手** | OpenAI 兼容多模型切换（DeepSeek 等）、SSE 流式输出、会话持久化、中断即停；RAG 知识库增强，答案带 `[1]` 引用标签与可展开的来源片段 |
| 📚 **知识库** | 上传 txt / md / csv / json / pdf / docx → 按章节切块 → 向量化入库；相同内容去重；按角色密级过滤检索；检索测试面板 |
| 📊 **报表中心** | 每日经营简报：pandas 预计算全部指标 → LLM 只做解读 → **数字回填校验**（未验证数字占比超阈值自动回退确定性模板）→ 一键/定时推送到飞书/企微 |
| 🚨 **监控面板** | 每 30 分钟数据质量巡检（缺失 / 不完整 / 空值 / 非法值 / 异常波动）；告警冷却去重、恢复通知；任务执行记录；趋势图；`/health` `/ready` 分級探针 + Uptime Kuma |
| 🔐 **权限与审计** | JWT（access + 轮换 refresh）+ Argon2id；三级角色 `viewer < analyst < admin`；文档密级；登录限流；全链路审计日志 |
| 🛠 **运维** | 登录后「系统管理」：用户/角色管理、通知渠道测试、**故障注入演练**、审计日志；独立 `backup` 容器每日备份数据库与文件并带保留策略 |
| 🚀 **部署** | `docker compose up -d --build` 一键启动（web / api / worker / init / db / uptime-kuma / backup）；Nginx 配置、HTTPS 模板、部署与运维文档齐全 |

## 效果对比（实测）

> `deepseek-flash`，同日数据，3 次试验取统计值；脚本 `backend/scripts/benchmark_report.py`，原始数据见 [`docs/benchmark_results.json`](docs/benchmark_results.json)。

| 方案 | 平均耗时 | 平均 tokens（入 / 出，其中推理） | 无法核验数字占比（均值 / 最大） | 被校验门拦截 |
| --- | --- | --- | --- | --- |
| 朴素 LLM 直出（原始 CSV → 自己算 → 总结） | 12666 ms | 2570 / 4791（推理 4184） | 12.2% / 18.5% | — |
| **预计算 + LLM 解读 + 数字回填校验** | **3109 ms** | **1130 / 754（推理 161）** | **0.5% / 1.6%** | 0 / 3 |
| 确定性模板（兜底） | 0 ms | 0 / 0 | 0% | — |

- 让大模型「自己算」比「读预计算结果」慢 **4.1 倍**、输出 tokens 多 **6.4 倍**，仍有约 1/8 的数字无法与权威口径核对；
- 预计算方案中，数字校验门会把编造数字的报告拦截并自动回退模板，日报永不空缺；
- 完整分析与踩坑记录见技术博客：[docs/BLOG.md](docs/BLOG.md)。

## 架构

```mermaid
flowchart LR
    U["浏览器 · Vue 3 SPA"] -->|:80/:443| NG["Nginx 网关<br/>静态资源 / 反代 / 限流 / SSE 透传"]
    NG --> API["FastAPI API ×2<br/>认证 · 对话 · 知识库 · 报表 · 监控"]
    API --> DB[("PostgreSQL 16 + pgvector")]
    API --> VOL[("appdata 卷<br/>raw/processed/reports/uploads/backups")]
    API -->|OpenAI 兼容| LLM["大模型服务<br/>DeepSeek 等"]
    API -->|Webhook| IM["飞书 / 企微机器人"]
    WK["worker · APScheduler"] -->|每日 09:15| PIPE["数据流水线<br/>拉取→清洗→指标→报表→推送"]
    WK -->|每 30 分钟| QC["数据质量巡检<br/>告警去重 / 恢复"]
    PIPE --> DB & VOL & LLM & IM
    QC --> DB & IM
    UM["Uptime Kuma<br/>127.0.0.1:3001"] -->|/health| NG
    BK["backup · 每日 03:00"] --> DB & VOL
    INIT["init（一次性 seed）"] --> DB & VOL
```

详细设计（ER 图、事件协议、校验算法、RBAC 矩阵、关键取舍）见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 快速开始（Docker Compose）

```bash
git clone <your-repo-url> ai-workbench && cd ai-workbench

# 1) 准备配置
cp .env.example .env
#    必须修改：SECRET_KEY（openssl rand -hex 32）、POSTGRES_PASSWORD、LLM_API_KEY
#    按需修改：LLM_MODELS / LLM_DEFAULT_MODEL、FEISHU_WEBHOOK_URL、FEISHU_SECRET、NOTIFY_CHANNELS

# 2) 一键启动（首次会构建镜像并生成 400 天模拟数据 + 内置知识库）
docker compose up -d --build
docker compose ps

# 3) 验证
curl -s http://127.0.0.1/health    # {"status":"ok",...}
curl -s http://127.0.0.1/ready     # {"status":"ready",...}
```

打开 `http://<服务器IP>/`，使用演示账号登录（**生产部署请先在 `.env` 中修改密码**）：

| 角色 | 用户名 | 默认密码 | 能做什么 |
| --- | --- | --- | --- |
| 系统管理员 | `admin` | `Admin@12345` | 全部功能 + 用户管理 / 审计日志 / 故障注入 / 通知测试 |
| 数据分析师 | `analyst` | `Analyst@12345` | 对话、知识库上传管理、生成/推送报表、立即巡检、拉取数据 |
| 普通成员 | `viewer` | `Viewer@12345` | 对话、检索全员可见知识库、查看报表与监控面板 |

> 演示账号可在登录页点击自动填充。首次登录后建议在「系统管理」重置密码或新建账号并停用演示账号。

### 监控告警闭环演练（3 分钟）

1. 用 `admin` 登录 → **系统管理** → 演示故障注入选择「数据缺失」→ 应用（当日模拟数据立即被清除）；
2. 用 `analyst` 或 `admin` → **监控面板** → 点击「立即巡检」：`今日数据` 变为「未到达」，`开放告警` 出现严重告警，**飞书群收到红色告警卡片**；
3. 再点一次「立即巡检」：告警仍为 open、`count` 累加，但**冷却期内不重复推送**；
4. 回到 **系统管理** 选择「无故障」→ **监控面板** 点击「拉取今日数据」→「立即巡检」：巡检通过，告警消失，**飞书群收到绿色「已恢复」卡片**；
5. 想验证脏数据：注入「脏数据」后同样执行拉取 + 巡检，会同时触发 `data_nulls / data_invalid_values / data_anomaly` 多条告警。演练后记得改回「无故障」并拉取数据。

### 本地开发（无需 Docker）

**Windows 首次使用（配置向导）**：双击项目根目录的 **`setup-and-start.bat`**，在弹出的窗口里填写一次：

| 字段 | 是否必填 | 说明 |
| --- | --- | --- |
| 大模型 API Key | 选填 | DeepSeek 等，`sk-` 开头；留空也能启动（聊天暂不可用、日报自动回退模板） |
| 飞书群机器人 Webhook | 选填 | 填了会自动启用飞书通知渠道 |
| 飞书签名密钥 | 选填 | 仅当机器人开启了「签名校验」时填写 |

点「保存并启动」后：配置写入本机 `.env`（**不会进入 Git 或压缩包**；若 `.env` 不存在会自动从 `.env.example` 生成，并自动补全随机 `SECRET_KEY` / `POSTGRES_PASSWORD`）→ 重启后端使新配置生效 → 启动全部服务并打开浏览器。只想保存不启动可点「仅保存」。之后要更换 Key / Webhook，再双击一次本程序即可（窗口会回显已保存的值）。

**Windows 日常启动**：双击 **`start-local.bat`**（逻辑在 `scripts/start-local.ps1`）。自动完成：幂等 `seed` → 启动后端 `127.0.0.1:8000` → 启动 worker → 启动前端 `127.0.0.1:5173` → 打开浏览器；已运行的组件自动跳过；缺 `.venv` / `node_modules` 时首次会自动创建并安装依赖。会弹出三个服务窗口（`IW-backend / IW-worker / IW-frontend`），关闭对应窗口即停止服务。

> 本地开发时页面入口是 **http://127.0.0.1:5173**（Vite 已代理 `/api` 到 8000）；`http://127.0.0.1:8000` 只是 API（接口文档在 `/api/docs`），不是页面。请用 `127.0.0.1` 而不是 `localhost`。

**手动启动（macOS / Linux / 自定义）**：

```bash
python -m venv .venv
.venv/Scripts/pip install -r backend/requirements-dev.txt      # Linux/macOS: .venv/bin/pip

cp .env.example .env    # 本地：DATABASE_URL=sqlite:///./data/app.db、NOTIFY_CHANNELS=console
PYTHONPATH=backend .venv/Scripts/python -m app.seed            # 建表 + 演示账号 + 模拟数据 + 内置文档
PYTHONPATH=backend .venv/Scripts/python -m uvicorn app.main:app --port 8000
PYTHONPATH=backend .venv/Scripts/python -m app.worker          # 可选：本地运行定时任务与心跳

cd frontend && npm install && npm run dev                      # http://127.0.0.1:5173（已代理 /api）
```

## 界面预览

| 智能助手（RAG + 引用溯源） | 报表中心（数字回填校验） |
| --- | --- |
| ![chat](docs/images/chat.png) | ![reports](docs/images/reports.png) |
| **监控面板（健康态）** | **监控面板（故障注入后）** |
| ![monitor](docs/images/monitor.png) | ![monitor-fault](docs/images/monitor-fault.png) |
| **知识库（上传 / 检索测试 / 密级）** | **系统管理（故障演练 / 渠道 / 用户 / 审计）** |
| ![knowledge](docs/images/knowledge.png) | ![admin](docs/images/admin.png) |

## 主要配置项（`.env`）

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `SECRET_KEY` | — | JWT 签名密钥（生产必须更换） |
| `LLM_BASE_URL` / `LLM_API_KEY` | DeepSeek / 空 | 任意 OpenAI 兼容接口 |
| `LLM_MODELS` | `deepseek-flash`、`deepseek-v4-pro` | JSON 数组：`id / name / tag / description` |
| `EMBEDDING_PROVIDER` | `hash` | `hash`=离线特征哈希向量（零依赖）；`openai`=OpenAI 兼容 `/embeddings` |
| `NOTIFY_CHANNELS` | `feishu,console` | 逗号分隔：`feishu` / `wecom` / `console` |
| `FEISHU_WEBHOOK_URL` / `FEISHU_SECRET` | 空 | 飞书群机器人 Webhook 与签名密钥（可选） |
| `WECOM_WEBHOOK_URL` | 空 | 企微群机器人 Webhook |
| `REPORT_CRON_HOUR` / `REPORT_CRON_MINUTE` | `9` / `15` | 每日定时报表时间（`TIMEZONE`，默认 Asia/Shanghai） |
| `DATA_DEADLINE_HOUR` / `DATA_DEADLINE_MINUTE` | `9` / `0` | 数据到达截止时间：之后巡检期望「今日」数据 |
| `QUALITY_INTERVAL_MINUTES` | `30` | 数据质量巡检间隔 |
| `ALERT_COOLDOWN_MINUTES` | `360` | 同一告警的推送冷却期（期间只累加次数） |
| `GROUNDING_MAX_UNSUPPORTED_RATIO` | `0.2` | 数字回填校验拦截阈值 |
| `BACKUP_HOUR` / `BACKUP_MINUTE` | `3` / `0` | 每日自动备份时间；保留策略见 `BACKUP_KEEP_*` |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | — | Compose 内数据库凭据（密码必填） |

## 测试与工具

```bash
# 后端测试（SQLite + 临时数据目录，49 个用例，约 5 秒）
.venv/Scripts/python -m pytest backend/tests -q

# 真实 LLM 端到端冒烟（健康检查 → 登录 → RAG 流式聊天 → 监控状态 → 可选生成报表）
.venv/Scripts/python backend/scripts/e2e_smoke.py --base-url http://127.0.0.1:8000 --with-report

# 效果对比实验（真实调用大模型 2×N 次，写入 docs/benchmark_results.json）
PYTHONPATH=backend .venv/Scripts/python backend/scripts/benchmark_report.py --trials 3

# 重新生成 README 截图与动图（需要本机浏览器；脚本会回退到系统 Edge）
cd frontend && node scripts/screenshots.mjs && cd ..
.venv/Scripts/python backend/scripts/make_demo_gif.py
```

## 项目结构

```
ai-workbench/
├── backend/
│   ├── app/                 FastAPI 应用（routers / services / llm / rag / jobs）
│   ├── tests/               49 个 pytest 用例（流水线、校验、通知、RAG、API、调度）
│   ├── scripts/             e2e_smoke.py / benchmark_report.py / make_demo_gif.py
│   ├── Dockerfile
│   └── requirements.txt
├── frontend/                Vue 3 + Vite（Login / Chat / Knowledge / Reports / Monitor / Admin）
│   └── scripts/screenshots.mjs
├── deploy/
│   ├── nginx/               nginx.conf、conf.d/default.conf、snippets、https 模板、Dockerfile
│   ├── backup/              backup.sh / restore.sh / entrypoint.sh / Dockerfile
│   └── uptime-kuma/         Uptime Kuma 配置说明
├── scripts/                 backup.sh / restore.sh（宿主机快捷入口）
│                            start-local.ps1（Windows 启动）、setup-wizard.ps1（配置向导）
├── start-local.bat          Windows 日常一键启动
├── setup-and-start.bat      Windows 首次配置向导（填 API Key / 飞书 Webhook → 保存 .env → 启动）
├── docs/
│   ├── ARCHITECTURE.md      架构与设计
│   ├── DEPLOYMENT.md        部署、Nginx、HTTPS、Uptime Kuma、备份恢复、运维手册
│   ├── BLOG.md              技术博客（架构图 + 踩坑 + 效果对比）
│   ├── benchmark_results.json
│   └── images/              demo.gif 与页面截图
├── docker-compose.yml
├── .env.example
└── README.md
```

## 文档

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — 架构设计、数据模型、权限矩阵、关键取舍
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — 部署步骤、Nginx 配置与 HTTPS、飞书/企微机器人、Uptime Kuma、备份恢复、升级与运维手册
- [docs/BLOG.md](docs/BLOG.md) — 技术博客：从 0 到 1 搭建、实测对比、12 条踩坑记录
- [deploy/uptime-kuma/README.md](deploy/uptime-kuma/README.md) — Uptime Kuma 监控项配置

## 已知限制与后续演进

- **默认 Embedding 为离线特征哈希向量**：零依赖、零成本、可离线演示，但语义泛化有限；生产建议设置 `EMBEDDING_PROVIDER=openai` 接入语义 embedding 服务（注意同步修改 `EMBEDDING_DIM`）。
- **数据为模拟生成**（6 条业务线 × 每日指标，日期作随机种子可复现）；接入真实数仓时替换 `app/services/data_pipeline.py` 中的 `fetch_upstream` 即可，其余清洗/校验/报表链路不变。
- **表结构管理**：v1.0.0 使用 `create_all` 只增不改；修改已有列前请引入 Alembic。
- **限流器为进程内内存实现**：`api` 以 2 个 uvicorn worker 运行时阈值按进程叠加；多副本部署请换 Redis 计数或收紧 Nginx `limit_req`。
- **Uptime Kuma** 管理端口仅绑定 `127.0.0.1:3001`，通过 SSH 隧道访问。
- 仓库中的 `.env` 已被 `.gitignore` 忽略；请勿提交真实 API Key、Webhook 或密码。

## License

[MIT](LICENSE)
