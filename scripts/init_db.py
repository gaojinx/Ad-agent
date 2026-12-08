"""初始化数据库：建库建表 + 建只读账号。

用法：
    python scripts/init_db.py
    python scripts/init_db.py --schema deploy/mysql/init/01_schema.sql
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pymysql

from app.config import get_settings


def split_statements(sql: str) -> list[str]:
    lines = []
    for line in sql.splitlines():
        if line.strip().startswith("--"):
            continue
        lines.append(line)
    raw = "\n".join(lines)
    return [statement.strip() for statement in raw.split(";") if statement.strip()]


def main() -> None:
    parser = argparse.ArgumentParser(description="建库建表并创建只读账号")
    parser.add_argument(
        "--schema",
        default=str(Path(__file__).resolve().parent.parent / "deploy" / "mysql" / "init" / "01_schema.sql"),
    )
    args = parser.parse_args()

    settings = get_settings()
    schema_path = Path(args.schema)
    statements = split_statements(schema_path.read_text(encoding="utf-8"))
    if not statements:
        raise SystemExit(f"schema 文件为空：{schema_path}")

    connection = pymysql.connect(
        host=settings.mysql_host,
        port=settings.mysql_port,
        user=settings.mysql_user_rw,
        password=settings.mysql_password_rw,
        autocommit=True,
        charset="utf8mb4",
    )
    try:
        with connection.cursor() as cursor:
            for statement in statements:
                cursor.execute(statement)

            # 兼容已存在的库：补创意维度复合索引
            cursor.execute(
                "SELECT COUNT(*) FROM information_schema.statistics "
                "WHERE table_schema=%s AND table_name='ad_stat' "
                "AND index_name='idx_creative_date'",
                (settings.mysql_db,),
            )
            if cursor.fetchone()[0] == 0:
                cursor.execute(
                    "ALTER TABLE ad_stat ADD INDEX idx_creative_date (creative_id, stat_date)"
                )

            # 同步只读账号密码为 .env 中的配置
            cursor.execute(
                f"CREATE USER IF NOT EXISTS '{settings.mysql_user_ro}'@'%' IDENTIFIED BY "
                f"'{settings.mysql_password_ro}'"
            )
            cursor.execute(
                f"ALTER USER '{settings.mysql_user_ro}'@'%' IDENTIFIED BY "
                f"'{settings.mysql_password_ro}'"
            )
            cursor.execute(
                f"GRANT SELECT ON `{settings.mysql_db}`.* TO '{settings.mysql_user_ro}'@'%'"
            )
            cursor.execute("FLUSH PRIVILEGES")
        print(
            f"[init_db] 完成：{len(statements)} 条 DDL，数据库 {settings.mysql_db}，"
            f"只读账号 {settings.mysql_user_ro}"
        )
    finally:
        connection.close()


if __name__ == "__main__":
    main()
