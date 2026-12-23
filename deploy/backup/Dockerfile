# 备份守护容器：基于与数据库同大版本的 postgres 客户端镜像（pg_dump 16）
FROM postgres:16-alpine

RUN apk add --no-cache bash coreutils tzdata

COPY backup.sh restore.sh entrypoint.sh /scripts/
RUN chmod +x /scripts/backup.sh /scripts/restore.sh /scripts/entrypoint.sh

ENV BACKUP_DIR=/data/backups \
    DATA_DIR=/data

VOLUME ["/data"]

ENTRYPOINT ["/scripts/entrypoint.sh"]
