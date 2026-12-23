#!/usr/bin/env bash
# 宿主机快捷入口：从备份恢复数据库与业务文件
#   ./scripts/restore.sh --list
#   ./scripts/restore.sh 20261223_030000
#   ./scripts/restore.sh 20261223_030000 --yes   （跳过交互确认）
#   RESTORE_RESTART=no ./scripts/restore.sh ...  （恢复后不自动重启 api/worker）
set -euo pipefail
cd "$(dirname "$0")/.."

if [ "${1:-}" = "--list" ] || [ -z "${1:-}" ]; then
    docker compose exec -T backup /scripts/restore.sh --list || true
    [ -z "${1:-}" ] && { echo "用法: $0 <备份目录名> [--yes]"; exit 1; }
    exit 0
fi

NAME="$1"
shift || true
# 恢复过程中 api/worker 若持有数据库连接会阻塞 DROP，先停止它们（backup/db 保持运行）
echo "[restore] 停止 api 与 worker..."
docker compose stop api worker >/dev/null 2>&1 || true
trap 'if [ "${RESTORE_RESTART:-yes}" != "no" ]; then echo "[restore] 重新启动 api 与 worker..."; docker compose start api worker >/dev/null 2>&1 || true; fi' EXIT

docker compose exec backup /scripts/restore.sh "$NAME" "$@"
echo "[restore] 完成"
