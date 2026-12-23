# Uptime Kuma 监控配置

Uptime Kuma 已包含在 `docker-compose.yml` 中，作为**独立于业务进程**的外部探活层：即使 API 崩溃、容器 OOM 或磁盘写满导致挂起，Kuma 仍然存活并能发出告警。

## 访问

管理端口只绑定在宿主机回环地址 `127.0.0.1:3001`（`KUMA_PORT` 可改），不要直接暴露到公网。通过 SSH 隧道访问：

```bash
ssh -L 3001:127.0.0.1:3001 ubuntu@<服务器IP>
# 浏览器打开 http://127.0.0.1:3001 ，首次访问创建 Kuma 管理员账号
```

## 推荐监控项

Kuma 与 `api`、`web` 位于同一个 Compose 网络 `backend`，可直接按服务名探测：

| 名称 | 监控类型 | 地址 | 参数 |
| --- | --- | --- | --- |
| Insight Workbench · 存活 | HTTP(s) | `http://api:8000/health` | 心跳间隔 60s；重试 2；超时 5s；接受状态码 200；可选关键字 `"status":"ok"` |
| Insight Workbench · 入口（可选） | HTTP(s) | `http://web/health` | 同上，覆盖 Nginx 链路 |
| Insight Workbench · 就绪（可选） | HTTP(s) | `http://api:8000/ready` | 期望 200；503 表示数据库 / 数据目录 / worker 心跳异常（`REQUIRE_WORKER=true`） |
| PostgreSQL（可选） | TCP 端口 | `db`，端口 `5432` | 心跳 60s |

> `/health` 只检查进程是否存活，不查库、不调大模型，适合 30–60 秒高频探测；`/ready` 会检查数据库、数据目录可写性与 worker 心跳，依赖较多，建议作为辅助监控。

## 通知

在 Kuma 右上角头像 →「设置」→「通知」中添加通知方式（原生支持飞书、企业微信、钉钉、邮件、Webhook 等 90+ 种），然后绑定到上面的监控项。

两级监控分工：

- **Uptime Kuma**：进程 / 端口 / HTTP 探针 / 证书过期 → 面向「服务挂了」
- **应用内巡检（worker）**：数据是否到达、完整、合法、异常波动 → 面向「服务活着但数据不对」，告警推送到飞书/企微并带冷却去重与恢复通知

## 数据持久化

Kuma 的配置保存在命名卷 `kuma_data`（`/app/data`）。升级镜像：

```bash
docker compose pull uptime-kuma && docker compose up -d uptime-kuma
```

建议在 Kuma 后台定期「备份」导出配置 JSON，与项目备份一并保存。
