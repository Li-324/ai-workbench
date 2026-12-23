#!/usr/bin/env bash
# =============================================================================
# Insight Workbench 备份脚本（在 backup 容器内或具备 pg_dump 的宿主机上运行）
#
# 产物：${BACKUP_DIR}/<YYYYMMDD_HHMMSS>/
#   ├── db.dump        PostgreSQL 逻辑备份（pg_dump -Fc）
#   ├── files.tar.gz   /data 下业务文件（uploads / reports / raw / processed）
#   ├── SHA256SUMS     校验和，供 restore.sh 验证
#   └── manifest.txt   备份清单
#
# 保留策略：最近 N 天全部保留；周日备份保留 K 周；每月 1–7 日的备份保留 M 天。
# 建议再把 BACKUP_DIR 同步到异地对象存储（见 docs/DEPLOYMENT.md）。
# =============================================================================
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/data/backups}"
DATA_DIR="${DATA_DIR:-/data}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-7}"
KEEP_WEEKS="${BACKUP_KEEP_WEEKS:-28}"
KEEP_MONTHS="${BACKUP_KEEP_MONTHS:-90}"
PGHOST="${PGHOST:-db}"
PGPORT="${PGPORT:-5432}"
PGUSER="${POSTGRES_USER:-workbench}"
PGDATABASE="${POSTGRES_DB:-workbench}"
export PGPASSWORD="${POSTGRES_PASSWORD:-}"

mkdir -p "$BACKUP_DIR"
LOCK_DIR="$BACKUP_DIR/.lock"
if ! mkdir "$LOCK_DIR" 2>/dev/null; then
    # 并发保护：若锁目录超过 6 小时视为上次异常退出留下的陈旧锁
    if [ -n "$(find "$LOCK_DIR" -maxdepth 0 -mmin +360 2>/dev/null)" ]; then
        rm -rf "$LOCK_DIR" && mkdir "$LOCK_DIR"
    else
        echo "[backup] 已有备份任务在执行，退出"
        exit 0
    fi
fi
trap 'rm -rf "$LOCK_DIR"' EXIT

TS="$(date +%Y%m%d_%H%M%S)"
OUT="$BACKUP_DIR/$TS"
mkdir -p "$OUT"
echo "[backup] ===== 开始备份 $TS（时区 $(date +%Z)）====="

# 1) 数据库逻辑备份（custom 格式支持 pg_restore 并行/选择性恢复）
echo "[backup] 1/3 导出数据库 $PGDATABASE@$PGHOST:$PGPORT"
pg_dump -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$PGDATABASE" -Fc --no-owner --no-privileges -f "$OUT/db.dump"

# 2) 业务文件（排除备份目录自身与临时探针文件）
echo "[backup] 2/3 打包业务文件 $DATA_DIR"
tar -C "$DATA_DIR" --exclude=./backups --exclude=./.ready_probe -czf "$OUT/files.tar.gz" .

# 3) 校验和与清单
( cd "$OUT" && sha256sum db.dump files.tar.gz > SHA256SUMS )
cat > "$OUT/manifest.txt" <<EOF
created_at=$(date -Iseconds)
host=$(hostname)
database=$PGDATABASE@$PGHOST:$PGPORT
db_bytes=$(wc -c < "$OUT/db.dump" | tr -d ' ')
files_bytes=$(wc -c < "$OUT/files.tar.gz" | tr -d ' ')
data_dir=$DATA_DIR
EOF
echo "[backup] 3/3 校验和已生成；db=$(du -h "$OUT/db.dump" | cut -f1) files=$(du -h "$OUT/files.tar.gz" | cut -f1)"

# 4) 保留策略
now="$(date +%s)"
shopt -s nullglob
for dir in "$BACKUP_DIR"/20*; do
    [ -d "$dir" ] || continue
    name="$(basename "$dir")"
    d="${name%%_*}"
    [ "${#d}" -eq 8 ] || continue
    y="${d:0:4}"; m="${d:4:2}"; day="${d:6:2}"
    created="$(date -d "$y-$m-$day" +%s 2>/dev/null || continue)"
    age_days=$(( (now - created) / 86400 ))
    dow="$(date -d "$y-$m-$day" +%u)"     # 7 = 周日
    day_num=$((10#$day))
    keep=0
    if   [ "$age_days" -le "$KEEP_DAYS" ];   then keep=1
    elif [ "$dow" = "7" ] && [ "$age_days" -le "$KEEP_WEEKS" ];  then keep=1
    elif [ "$day_num" -le 7 ] && [ "$age_days" -le "$KEEP_MONTHS" ]; then keep=1
    fi
    if [ "$keep" -eq 0 ]; then
        rm -rf -- "$dir"
        echo "[backup] 清理过期备份 $name（age=${age_days}d, dow=${dow}）"
    fi
done
shopt -u nullglob
echo "[backup] ===== 备份完成 $TS ====="
