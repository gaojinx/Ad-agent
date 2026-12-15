#!/bin/bash
# 只读账号初始化：密码来自 .env（MYSQL_PASSWORD_RO），不写死在 SQL 里。
# mysql 官方镜像会按文件名顺序执行 /docker-entrypoint-initdb.d 下的脚本，仅首次初始化时运行。
set -e

RO_USER="${MYSQL_USER_RO:-ad_ro}"
RO_PASS="${MYSQL_PASSWORD_RO:-}"
DB_NAME="${MYSQL_DATABASE:-ad_agent}"

if [ -z "$RO_PASS" ]; then
  echo "[init] MYSQL_PASSWORD_RO 为空，跳过只读账号创建" >&2
  exit 1
fi

# 用户名/库名限定为字母数字下划线，避免拼进 SQL 出问题；密码用单引号包裹并转义
case "$RO_USER" in
  *[!A-Za-z0-9_]*)
    echo "[init] MYSQL_USER_RO 只支持字母、数字和下划线" >&2
    exit 1
    ;;
esac

SAFE_PASS=$(printf '%s' "$RO_PASS" | sed "s/'/''/g")

mysql --protocol=socket -uroot -p"${MYSQL_ROOT_PASSWORD}" <<SQL
CREATE USER IF NOT EXISTS '${RO_USER}'@'%' IDENTIFIED BY '${SAFE_PASS}';
ALTER USER '${RO_USER}'@'%' IDENTIFIED BY '${SAFE_PASS}';
GRANT SELECT ON \`${DB_NAME}\`.* TO '${RO_USER}'@'%';
FLUSH PRIVILEGES;
SQL

echo "[init] 只读账号 ${RO_USER} 已就绪（仅 SELECT 权限，库 ${DB_NAME}）"