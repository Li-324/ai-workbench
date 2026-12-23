#!/usr/bin/env bash
# 宿主机快捷入口：立即触发一次备份（在 docker compose 项目目录下执行）
#   ./scripts/backup.sh            → 立即备份一次
#   ./scripts/backup.sh --list     → 查看已有备份
set -euo pipefail
cd "$(dirname "$0")/.."

if [ "${1:-}" = "--list" ]; then
    docker compose exec -T backup /scripts/restore.sh --list
    exit 0
fi

echo "[backup] 触发 backup 容器立即执行备份..."
docker compose exec -T backup /scripts/backup.sh
echo "[backup] 完成。备份位于 appdata 卷的 /data/backups/ 下（容器内路径）"
echo "         查看：./scripts/backup.sh --list"
