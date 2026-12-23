#!/usr/bin/env bash
# backup 容器入口：
#   - 传入命令时直接执行（如 docker compose exec backup /scripts/backup.sh）
#   - 无参数时进入守护循环：每天 BACKUP_HOUR:BACKUP_MINUTE 执行一次备份
set -euo pipefail

if [ "$#" -gt 0 ]; then
    exec "$@"
fi

HOUR="${BACKUP_HOUR:-3}"
MINUTE="${BACKUP_MINUTE:-0}"
echo "[backup] 守护模式启动：每日 $(printf '%02d:%02d' "$HOUR" "$MINUTE") 备份，时区 ${TZ:-UTC}"

trap 'echo "[backup] 收到停止信号，退出"; exit 0' TERM INT

while true; do
    now="$(date +%s)"
    today_target="$(date -d "today $HOUR:$MINUTE" +%s)"
    if [ "$today_target" -le "$now" ]; then
        next="$(date -d "tomorrow $HOUR:$MINUTE" +%s)"
    else
        next="$today_target"
    fi
    wait_s=$(( next - now ))
    echo "[backup] 下次备份时间：$(date -d "@$next" '+%F %T %Z')（等待 ${wait_s}s）"
    sleep "$wait_s" &
    wait $! || true
    # 被信号打断时 wait 提前返回：循环重算等待
    if [ "$(date +%s)" -lt "$next" ]; then
        continue
    fi
    /scripts/backup.sh || echo "[backup] 本次备份失败，将于明日重试（请检查日志与磁盘空间）"
done
