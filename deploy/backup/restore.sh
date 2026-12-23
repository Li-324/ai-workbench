#!/usr/bin/env bash
# =============================================================================
# Insight Workbench 恢复脚本
#
# 用法：
#   docker compose exec backup /scripts/restore.sh <备份目录名>      # 交互确认
#   docker compose exec backup /scripts/restore.sh <备份目录名> --yes
#   docker compose exec backup /scripts/restore.sh --list            # 查看可用备份
#
# 恢复内容：PostgreSQL（pg_restore --clean --if-exists）+ /data 业务文件
# 恢复完成后请重启 api / worker：docker compose restart api worker
# =============================================================================
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/data/backups}"
DATA_DIR="${DATA_DIR:-/data}"
PGHOST="${PGHOST:-db}"
PGPORT="${PGPORT:-5432}"
PGUSER="${POSTGRES_USER:-workbench}"
PGDATABASE="${POSTGRES_DB:-workbench}"
export PGPASSWORD="${POSTGRES_PASSWORD:-}"

NAME="${1:-}"
ASSUME_YES="no"
[ "${2:-}" = "--yes" ] && ASSUME_YES="yes"

if [ "$NAME" = "--list" ] || [ -z "$NAME" ]; then
    echo "可用备份（$BACKUP_DIR）："
    for d in "$BACKUP_DIR"/20*; do
        [ -d "$d" ] || continue
        printf "  %-22s" "$(basename "$d")"
        if [ -f "$d/manifest.txt" ]; then
            grep -E '^(db_bytes|files_bytes)=' "$d/manifest.txt" | tr '\n' ' '
        fi
        echo
    done
    if [ "$NAME" = "--list" ]; then exit 0; fi
    [ -z "$NAME" ] && { echo "用法: $0 <备份目录名> [--yes]"; exit 1; }
fi

DIR="$BACKUP_DIR/$NAME"
[ -d "$DIR" ] || { echo "[restore] 备份目录不存在: $DIR"; exit 1; }
[ -f "$DIR/db.dump" ] && [ -f "$DIR/files.tar.gz" ] || { echo "[restore] 备份不完整：缺少 db.dump 或 files.tar.gz"; exit 1; }

echo "[restore] 目标备份：$NAME"
[ -f "$DIR/manifest.txt" ] && sed 's/^/    /' "$DIR/manifest.txt"
if [ -f "$DIR/SHA256SUMS" ]; then
    echo "[restore] 校验文件完整性..."
    ( cd "$DIR" && sha256sum -c SHA256SUMS ) || { echo "[restore] 校验失败，终止恢复"; exit 1; }
else
    echo "[restore] 警告：备份中没有 SHA256SUMS，跳过完整性校验"
fi

if [ "$ASSUME_YES" != "yes" ]; then
    echo "[restore] 恢复将【覆盖】当前数据库与业务文件（uploads / reports / raw / processed）。"
    read -r -p "输入 RESTORE 确认恢复: " answer
    [ "$answer" = "RESTORE" ] || { echo "[restore] 已取消"; exit 1; }
fi

echo "[restore] 1/2 恢复数据库（pg_restore --clean --if-exists）..."
# 断开其它会话，避免 DROP/CREATE 被占用阻塞
psql -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d postgres -v ON_ERROR_STOP=1 -q \
    -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$PGDATABASE' AND pid <> pg_backend_pid();" >/dev/null
pg_restore -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$PGDATABASE" \
    --clean --if-exists --no-owner --no-privileges --single-transaction "$DIR/db.dump"

echo "[restore] 2/2 恢复业务文件（只清理业务子目录后解包）..."
for sub in uploads reports raw processed; do
    rm -rf -- "${DATA_DIR:?}/$sub"
done
tar -C "$DATA_DIR" -xzf "$DIR/files.tar.gz"
# 初始数据（seed）会保证目录存在；这里补建一次，避免空目录缺失
mkdir -p "$DATA_DIR/uploads" "$DATA_DIR/reports" "$DATA_DIR/raw" "$DATA_DIR/processed"

echo "[restore] 完成。请执行：docker compose restart api worker"
