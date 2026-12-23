# 部署与运维文档

> 面向 Linux 服务器（Ubuntu 22.04 / 24.04 LTS 验证路径），使用 Docker Compose 一键部署。
> 本地 Windows / macOS 开发同样适用（Docker Desktop）。

## 1. 前置条件

| 项目 | 要求 |
| --- | --- |
| 服务器 | 2 vCPU / 4 GB 内存 / 20 GB 磁盘起步（LLM 走云端 API，无需 GPU） |
| 软件 | Docker Engine 24+，Docker Compose v2（`docker compose version`） |
| 网络 | 入方向开放 80（启用 HTTPS 后加 443）；服务器能访问大模型 API、`open.feishu.cn` / `qyapi.weixin.qq.com` |
| 代码 | 仓库已上传到服务器，例如 `/opt/ai-workbench` |

```bash
# Ubuntu 安装 Docker（官方脚本，生产环境可改用 apt 源）
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER" && newgrp docker
docker compose version
```

## 2. 配置 `.env`

```bash
cd /opt/ai-workbench
cp .env.example .env
chmod 600 .env
```

必须修改的项：

| 变量 | 说明 | 生成 / 获取方式 |
| --- | --- | --- |
| `SECRET_KEY` | JWT 签名密钥 | `openssl rand -hex 32` |
| `POSTGRES_PASSWORD` | 数据库密码（Compose 强依赖） | `openssl rand -base64 18 \| tr -d '/+='` |
| `LLM_API_KEY` | 大模型 API Key | DeepSeek 等控制台 |
| `LLM_BASE_URL` / `LLM_MODELS` / `LLM_DEFAULT_MODEL` | OpenAI 兼容接口地址与模型列表 | 默认指向 DeepSeek：`deepseek-flash`、`deepseek-v4-pro` |
| `FEISHU_WEBHOOK_URL` | 飞书群机器人 Webhook | 见 §6 |
| `FEISHU_SECRET` | 机器人开启「签名校验」时填写 | 见 §6 |
| `NOTIFY_CHANNELS` | 启用的通知渠道，如 `feishu,console` | 逗号分隔 |
| `ADMIN_PASSWORD` / `ANALYST_PASSWORD` / `VIEWER_PASSWORD` | 初始演示账号密码 | **仅首次 seed 生效**，务必修改 |

可选：`WECOM_WEBHOOK_URL`（企微群机器人）、`EMBEDDING_PROVIDER=openai` + `EMBEDDING_BASE_URL/API_KEY/MODEL`（使用语义 embedding，注意 `EMBEDDING_DIM` 要与模型维度一致）、`REPORT_CRON_HOUR/MINUTE`、`QUALITY_INTERVAL_MINUTES`、`ALERT_COOLDOWN_MINUTES`、`BACKUP_HOUR/MINUTE`、`HTTP_PORT`、`TIMEZONE`。

> `.env` 含密钥，已被 `.gitignore` 忽略；不要提交、不要贴到聊天工具。

## 3. 一键启动

```bash
docker compose up -d --build
docker compose ps
```

启动顺序由健康检查自动编排：`db` 健康 → `init` 执行 `python -m app.seed`（建表、启用 pgvector 扩展、创建三个演示账号、生成最近 400 天模拟经营数据并清洗、入库 3 篇内置知识库文档）→ `api`、`worker` 启动 → `web`（等 `api` 健康后启动）→ `uptime-kuma`、`backup`。

验证：

```bash
docker compose logs -f init          # 看到 [seed] users_created=... 后退出
curl -s http://127.0.0.1/health      # {"status":"ok",...}
curl -s http://127.0.0.1/ready       # {"status":"ready","checks":{"database":{"ok":true},"data_dir":{...},"worker":{"ok":true,...}}}
docker compose exec web nginx -t     # Nginx 配置语法检查
```

浏览器访问 `http://<服务器IP>/`，使用 `.env` 中的管理员账号登录（默认 `admin / Admin@12345`，首次登录后建议在「系统管理」中重置密码或新建账号并停用演示账号）。

首次启动后会立即触发一次数据质量巡检（worker 启动约 8 秒后），随后每 30 分钟一次；每日 09:15 自动生成并推送经营简报。

### 服务与端口

| 服务 | 端口 | 暴露范围 |
| --- | --- | --- |
| `web`（Nginx + 前端 + API 反代） | 80 / 443 | 公网（防火墙放行） |
| `uptime-kuma` | 3001 | 仅 `127.0.0.1`，通过 SSH 隧道访问 |
| `db` / `api` / `worker` / `backup` | 5432 / 8000 / - / - | 仅 Compose 内部网络 `backend` |

## 4. Nginx 配置

配置位于 `deploy/nginx/`，由镜像构建时拷贝进容器：

| 文件 | 作用 |
| --- | --- |
| `nginx.conf` | 全局：gzip、日志格式、`limit_req_zone`、`upstream api:8000`（keepalive）、`client_max_body_size 20m` |
| `conf.d/default.conf` | 80 端口站点：安全响应头、`/health` `/ready` 探针、登录限流、SSE 流式 location、`/api/` 反代、静态资源缓存、SPA 回退 |
| `snippets/proxy_common.conf` | 公共反代头（`Host / X-Real-IP / X-Forwarded-For / X-Forwarded-Proto`、HTTP/1.1 keepalive） |
| `https-server.conf.example` | HTTPS 站点模板（复制为 `conf.d/https.conf` 使用） |

关键设计（也是踩坑点）：

1. **SSE 流式输出**：`location ~ ^/api/chat/conversations/[0-9]+/messages/stream$` 单独设置 `proxy_buffering off; proxy_cache off; gzip off; proxy_read_timeout 300s;`。否则浏览器会等到整段回答生成完才一次性显示。应用层同时返回 `X-Accel-Buffering: no` 作为兜底。
2. **上传大小**：`client_max_body_size 20m` 对应后端 `MAX_UPLOAD_MB=10`（multipart 有开销）；超限返回 413。
3. **限流**：`/api/auth/login` 12 次/分钟（burst 5）；其余 `/api/` 40 次/秒（burst 80）。应用层另有 10 次 / 5 分钟 的 `IP+用户名` 登录限流与 30 次/分钟 的聊天频控。注意应用层限流器在进程内存中，`api` 以 2 个 uvicorn worker 运行，实际阈值约为配置值 × 2；需精确限流请改为 Redis 或在 Nginx 层收紧。
4. **add_header 继承陷阱**：Nginx 的 `add_header` 一旦在某个 location 内出现就不再继承 server 级配置。因此静态资源配置只使用 `expires` 指令而不写 `add_header`，保证安全响应头始终生效。
5. **SPA 路由**：`try_files $uri $uri/ /index.html`；`index.html` 使用 `expires -1` 不缓存，`/assets/`（带内容 hash）缓存 30 天。

### 启用 HTTPS

**方式 A：certbot（webroot 模式，推荐）**

```bash
# 1) 在 compose 中准备好证书目录挂载（compose 文件内已写好注释，取消注释）：
#      web.ports:  - "443:443"
#      web.volumes: - ./deploy/nginx/certs:/etc/nginx/certs:ro
#                   - ./deploy/nginx/certbot-www:/var/www/certbot:ro
# 2) 先让 HTTP 站点跑起来（default.conf 已监听 80），再签发证书：
sudo apt install -y certbot
sudo certbot certonly --webroot -w /opt/ai-workbench/deploy/nginx/certbot-www -d workbench.example.com
# 或使用 standalone（需临时停掉 web 占用 80 端口）：
# sudo certbot certonly --standalone -d workbench.example.com
sudo cp /etc/letsencrypt/live/workbench.example.com/fullchain.pem deploy/nginx/certs/
sudo cp /etc/letsencrypt/live/workbench.example.com/privkey.pem   deploy/nginx/certs/
sudo chmod 644 deploy/nginx/certs/*
```

然后：

```bash
cp deploy/nginx/https-server.conf.example deploy/nginx/conf.d/https.conf
sed -i 's/workbench.example.com/你的域名/g' deploy/nginx/conf.d/https.conf
docker compose up -d --build web      # 取消 compose 注释后重建 web
docker compose exec web nginx -t && docker compose exec web nginx -s reload
```

续期：`certbot renew --deploy-hook "cp ... && docker compose exec web nginx -s reload"`，写入 root crontab 每日执行一次。

**方式 B：自签证书（内网 / 演示）**

```bash
openssl req -x509 -nodes -newkey rsa:2048 -days 365 \
  -keyout deploy/nginx/certs/privkey.pem -out deploy/nginx/certs/fullchain.pem \
  -subj "/CN=workbench.local"
```

后续步骤同上。启用 HTTPS 后，可在 `https.conf` 中打开 HSTS（已写好），并取消 compose 里 80 端口以外的额外说明。

> 证书目录与 `certbot-www` 均被 `.gitignore` 忽略（保留 `.gitkeep`）。

## 5. 配置核对清单（上线前）

- [ ] `.env` 中 `SECRET_KEY`、`POSTGRES_PASSWORD`、演示账号密码均已更换
- [ ] `APP_ENV=production`（Compose 已强制）
- [ ] HTTPS 已启用，HTTP 已 301 跳转
- [ ] Uptime Kuma 仅监听 `127.0.0.1:3001`，已修改默认管理员密码
- [ ] 防火墙仅放行 22 / 80 / 443（`sudo ufw allow OpenSSH && sudo ufw allow 'Nginx Full' && sudo ufw enable`）
- [ ] `.env` 权限 `600`；服务器 SSH 使用密钥登录
- [ ] 已按 §8 完成一次备份并演练恢复
- [ ] 飞书/企微机器人已通过「系统管理 → 通知渠道 → 发送测试消息」验证

## 6. 配置飞书 / 企微群机器人

**飞书（自定义机器人，互动卡片）**

1. 目标群 → 设置 → 群机器人 → 添加机器人 → **自定义机器人**，复制 Webhook 地址，形如 `https://open.feishu.cn/open-apis/bot/v2/hook/<token>`。
2. 安全设置二选一或同时开启：**签名校验**（把密钥填到 `FEISHU_SECRET`，代码按官方算法 `HMAC-SHA256(key=timestamp+"\n"+secret, msg="")` 计算 `sign`）或 **IP 白名单**（填服务器出口 IP）。
3. 写入 `.env`：`FEISHU_WEBHOOK_URL=...`、`NOTIFY_CHANNELS=feishu,console`（或加 `wecom`）。
4. 应用配置：`docker compose up -d api worker`（`init` 不需要重跑）。
5. 验证：管理员登录 → 系统管理 → 通知渠道 → 「发送测试消息（飞书）」。常见错误：`19021 sign match fail` → 密钥与服务端时间不同步；`19024` → IP 不在白名单。

**企业微信群机器人（Markdown）**

1. 群聊 → 右上角 → 添加群机器人 → 复制 Webhook：`https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=<key>`。
2. `.env` 设置 `WECOM_WEBHOOK_URL=...`，`NOTIFY_CHANNELS=wecom,feishu,console`，重启 `api` 与 `worker`。
3. 应用侧已处理：Markdown 按 **3900 字节**安全截断（企微上限 4096 字节，按 UTF-8 字节切分不会截断汉字）并追加「完整版请登录 AI 工作台查看」；遇到 429/5xx/网络错误指数退避重试 3 次。企微机器人限 20 条/分钟，告警冷却（默认 360 分钟）天然规避刷屏。

**推送内容**：日报为蓝色卡片（标题 + 四段式正文 + 页脚：数据日期 / 模型 / 数字校验结果）；告警为红色（critical）/ 橙色（warning）卡片，包含级别、首次发现时间、详情与处理入口；恢复通知为绿色卡片。正文中的 Markdown 表格在 IM 中自动转换为逐行文本（飞书 `lark_md` 与企微 Markdown 均不支持表格语法）。

## 7. Uptime Kuma 监控

Kuma 在 Compose 内网中运行，**不要**把 3001 暴露到公网。本地访问：

```bash
ssh -L 3001:127.0.0.1:3001 ubuntu@<服务器IP>
# 浏览器打开 http://127.0.0.1:3001 ，首次访问创建管理员账号
```

添加监控项（右上角 `+`）：

| 名称 | 类型 | 地址 | 建议参数 |
| --- | --- | --- | --- |
| Insight Workbench · API 存活 | HTTP(s) | `http://api:8000/health`（或 `http://web/health`） | 间隔 60s，重试 2，超时 5s，接受状态码 `200`；可加关键字 `"status":"ok"` |
| Insight Workbench · 就绪（可选） | HTTP(s) | `http://api:8000/ready` | 期望 200；若返回 503 表示数据库 / 数据目录 / worker 心跳有异常 |
| PostgreSQL（可选） | TCP 端口 | `db` / `5432` | 间隔 60s |

> 为什么用 `http://api:8000/health`：Kuma 与 api 在同一 Docker 网络 `backend` 中，直接探测容器，不经过 Nginx，少一个故障点；如果希望连同 Nginx 一起探测，使用 `http://web/health`。

两级监控分工：

- **Uptime Kuma（外部）**：独立容器，负责进程存活、端口、HTTP 探针、证书过期。即使 API 进程崩溃、容器 OOM、磁盘写满导致挂起，Kuma 仍能报警（可配置邮件 / Webhook 通知）。
- **应用内巡检（业务）**：`worker` 每 30 分钟检查数据是否到达、是否完整、是否含非法值与异常波动，异常时推送到飞书/企微并去重，恢复后发恢复通知；状态可在「监控面板」查看。

可选：在 Kuma 中启用证书过期提醒（HTTPS 启用后），以及把 Kuma 自身的通知也接到同一飞书群机器人（Kuma 原生支持飞书/企微/SMTP 等 90+ 通知方式）。

## 8. 备份与恢复

### 自动备份

`backup` 容器每日 `BACKUP_HOUR:BACKUP_MINUTE`（默认 03:00，时区 `TIMEZONE`）执行 `deploy/backup/backup.sh`：

```
/data/backups/<YYYYMMDD_HHMMSS>/
├── db.dump         pg_dump -Fc（PostgreSQL 自定义格式，支持 pg_restore 选择性/并行恢复）
├── files.tar.gz    /data 下业务文件：uploads / reports / raw / processed
├── SHA256SUMS      两个产物的校验和
└── manifest.txt    时间、主机、大小等清单
```

- 保留策略：最近 **7 天**全部保留；**周日**的备份保留 **4 周**（`BACKUP_KEEP_WEEKS=28`）；**每月 1–7 日**的备份保留 **90 天**（`BACKUP_KEEP_MONTHS=90`）。可用 `BACKUP_KEEP_DAYS / BACKUP_KEEP_WEEKS / BACKUP_KEEP_MONTHS` 调整。
- 并发保护：`backups/.lock` 目录锁，陈旧锁超过 6 小时自动清理。
- 备份文件位于命名卷 `insight-workbench_appdata` 的 `/data/backups` 下，与数据库卷分离；`docker compose down -v` 会删除卷，请先异地拷贝。

### 手动备份 / 查看

```bash
./scripts/backup.sh            # 立即备份一次（docker compose exec -T backup /scripts/backup.sh）
./scripts/backup.sh --list     # 查看已有备份与大小
docker compose logs --tail=50 backup
```

### 恢复（务必先演练）

```bash
./scripts/restore.sh --list
./scripts/restore.sh 20261223_030000
# 脚本会：停止 api / worker → 校验 SHA256 → 提示输入 RESTORE 确认
#        → pg_restore --clean --if-exists --single-transaction → 只清理并还原 4 个业务子目录
#        → 自动重新启动 api / worker
./scripts/restore.sh 20261223_030000 --yes    # 跳过交互确认（自动化演练用）
```

恢复后验证：`curl /health`、`curl /ready`、登录后查看最近报表与知识库文档、`docker compose logs --tail=50 api worker`。

### 异地备份建议

```bash
# 示例：每天 04:10 用 rclone 把 backups 卷同步到对象存储（需先配置 rclone remote）
10 4 * * * docker run --rm -v insight-workbench_appdata:/data:ro -v /root/.config/rclone:/root/.config/rclone:ro rclone/rclone sync /data/backups oss:my-bucket/insight-workbench-backups >> /var/log/iw-offsite-backup.log 2>&1
```

> 建议每季度做一次「从异地备份恢复到演练环境」的演练并记录耗时；备份不验证等于没有备份。

## 9. 升级、回滚与迁移

```bash
./scripts/backup.sh                    # 1) 升级前先备份
git pull                               # 2) 拉取新代码
docker compose build api web           # 3) 重新构建后端与前端镜像
docker compose up -d                   # 4) 滚动重建（db 数据卷不受影响）
docker compose ps && curl -s http://127.0.0.1/ready
```

- 回滚代码：`git checkout <上一个 tag>` 后重新 `docker compose up -d --build`；数据库结构回滚需使用升级前备份执行 `restore.sh`。
- 数据库迁移：v1.0.0 使用 `Base.metadata.create_all` 幂等建表（只新增表，不修改已有列）。后续若修改已有表结构，请引入 Alembic 并让 `init` 容器执行 `alembic upgrade head`；在此之前，变更表结构的升级需要手工 SQL 或恢复备份。
- 修改 `.env` 后：`docker compose up -d api worker`（`web`/`backup` 视情况）；环境变量在容器创建时注入，`restart` 不会重新读取 `.env`，必须 `up -d`。

## 10. 运维手册（常见问题速查）

| 现象 | 排查 |
| --- | --- |
| `/ready` 返回 503，`worker.ok=false` | `docker compose ps worker`、`docker compose logs --tail=100 worker`；worker 每 20 秒写心跳，超 120 秒视为过期。`/health` 200 而 `/ready` 503 通常就是 worker 挂了或数据库不可用 |
| 聊天回答「卡住后一次性显示」 | 检查 `deploy/nginx/conf.d/default.conf` 的 SSE location 是否存在、是否包含 `proxy_buffering off`；`docker compose exec web nginx -T \| grep -A5 messages/stream`；改完 `nginx -s reload` |
| 大模型报 402 / 401 / 超时 | 余额不足 / Key 错误 / 网络不通；报表会自动回退模板（状态 `fallback`，正文仍含完整预计算数字）；修复后重新「生成今日报表」即可 |
| 报表一直是「模板回退」 | 查看报表详情页的原因是「数字校验未通过」还是调用错误。若是推理型模型，可能输出预算被 reasoning 占满（日志有 `reasoning_tokens` 提示），调大 `LLM_TIMEOUT_SECONDS` 不会解决，需换非推理模型或调大代码中的 `max_tokens`（默认 3000） |
| 飞书测试失败 `19021` | `FEISHU_SECRET` 与机器人后台的签名密钥不一致；或机器人未开启签名校验却填了 secret |
| 企微消息被截断/报 40058 | 超过 4096 字节上限；代码已截断，若仍失败检查是否自建了其他推送脚本 |
| 登录 429 | 触发应用层（10 次/5 分钟）或 Nginx（12 次/分钟）限流；等待窗口过期，或重启 `api` 清空内存限流器：`docker compose restart api` |
| 上传返回 413 | 文件超过 10 MB（`MAX_UPLOAD_MB`）或反代 `client_max_body_size` 过小 |
| 日志占满磁盘 | Compose 已为所有服务配置 json-file 轮转（10 MB × 3）；Nginx 访问日志在 `nginx_logs` 卷，可按需 `truncate -s 0` 或配置 logrotate |
| 忘记管理员密码 | 见下方命令重置（同时吊销其全部刷新令牌） |
| 重置演示环境 | `docker compose down -v` 会清空数据库与数据卷（**数据丢失**），再 `docker compose up -d` 重新 seed |

重置管理员密码：

```bash
docker compose exec api python - <<'PY'
from app.db import SessionLocal
from app.models import User, RefreshToken, utcnow
from app.security import hash_password
db = SessionLocal()
u = db.query(User).filter(User.username == "admin").one()
u.password_hash = hash_password("NewAdmin@2026")
db.query(RefreshToken).filter(RefreshToken.user_id == u.id).update({"revoked_at": utcnow()})
db.commit()
print("admin password reset")
PY
```

查看日志与状态：

```bash
docker compose ps
docker compose logs -f --tail=200 api worker
docker compose logs --tail=100 web
docker compose exec web tail -n 100 /var/log/nginx/access.log
docker compose exec db psql -U workbench -d workbench -c "select count(*) from messages;"
docker compose exec api python -c "from app.db import engine; from sqlalchemy import text; print(engine.connect().execute(text('select version()')).scalar())"
```

## 11. 本地开发（不依赖 Docker）

```bash
# 后端（SQLite 回退 + 本地文件目录）
python -m venv .venv && .venv/Scripts/pip install -r backend/requirements-dev.txt   # Linux/macOS 用 .venv/bin/pip
cp .env.example .env    # 本地开发：DATABASE_URL=sqlite:///./data/app.db，NOTIFY_CHANNELS=console
PYTHONPATH=backend .venv/Scripts/python -m app.seed
PYTHONPATH=backend .venv/Scripts/python -m uvicorn app.main:app --port 8000
PYTHONPATH=backend .venv/Scripts/python -m app.worker          # 可选：本地跑调度与心跳

# 前端（Vite 代理 /api、/health、/ready 到 8000）
cd frontend && npm install && npm run dev                      # http://127.0.0.1:5173

# 测试与工具脚本
.venv/Scripts/python -m pytest backend/tests -q
.venv/Scripts/python backend/scripts/e2e_smoke.py --with-report       # 真实 LLM 冒烟
.venv/Scripts/python backend/scripts/benchmark_report.py --trials 3   # 效果对比实验
```
