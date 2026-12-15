#!/bin/sh
# MySQL 定时备份（compose 的 backup 服务入口）
# 每 BACKUP_INTERVAL_SEC 秒导一次全库，gzip 压缩，只保留最近 BACKUP_KEEP 份。
# 注意：/bin/sh 是 dash，不支持 pipefail，所以先落临时文件再压缩，避免管道吞掉 mysqldump 的失败。
set -eu

HOST="${MYSQL_HOST:-mysql}"
DB="${MYSQL_DATABASE:-ad_agent}"
PASS="${MYSQL_PASSWORD_RW:?缺少 MYSQL_PASSWORD_RW}"
DIR="${BACKUP_DIR:-/backups}"
KEEP="${BACKUP_KEEP:-10}"
INTERVAL="${BACKUP_INTERVAL_SEC:-86400}"

mkdir -p "$DIR"

dump_once() {
  stamp=$(date +%Y%m%d-%H%M%S)
  tmp="$DIR/.${DB}-${stamp}.sql"
  target="$DIR/${DB}-${stamp}.sql.gz"

  if mysqldump \
      --host="$HOST" \
      --user=root \
      --password="$PASS" \
      --single-transaction \
      --quick \
      --default-character-set=utf8mb4 \
      --databases "$DB" >"$tmp" 2>"/tmp/dump.err"; then
    gzip -c "$tmp" >"$target"
    rm -f "$tmp"
    echo "[backup] $(date '+%F %T') 完成 $target ($(du -h "$target" | cut -f1))"
  else
    echo "[backup] $(date '+%F %T') 失败：$(cat /tmp/dump.err)" >&2
    rm -f "$tmp" "$target"
    return 1
  fi

  # 只保留最近 KEEP 份（按修改时间倒序，删掉多余的）
  ls -1t "$DIR"/"$DB"-*.sql.gz 2>/dev/null | tail -n +$((KEEP + 1)) | while read -r old; do
    rm -f "$old"
    echo "[backup] 清理旧备份 $old"
  done
}

echo "[backup] 目标 $HOST/$DB → $DIR，间隔 ${INTERVAL}s，保留 ${KEEP} 份"
while :; do
  dump_once || true
  sleep "$INTERVAL"
done