"""从 gzip SQL 备份恢复 MySQL 数据库（配套 scripts/backup_db.py）。

用法：
    python scripts/restore_db.py reports/backups/ad_agent-20261217-020000.sql.gz --yes
    python scripts/restore_db.py --latest --yes
    make restore file=reports/backups/ad_agent-xxx.sql.gz

安全说明：恢复会覆盖备份中同名数据库的现有表与数据，必须显式带 --yes 才会执行。
脚本会先校验 gzip 可读且包含 SQL 内容，再通过 mysql 客户端导入。
"""

from __future__ import annotations

import argparse
import gzip
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings

BACKUP_DIR = Path("reports/backups")


def find_mysql() -> str:
    """优先 MYSQL_PATH 环境变量与 PATH，其次常见安装位置。"""
    import os

    override = os.getenv("MYSQL_PATH", "").strip()
    if override and Path(override).exists():
        return override
    found = shutil.which("mysql")
    if found:
        return found
    candidates = [
        r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe",
        r"C:\Program Files\MySQL\MySQL Server 8.4\bin\mysql.exe",
        "/usr/local/mysql/bin/mysql",
        "/usr/bin/mysql",
    ]
    for path in candidates:
        if Path(path).exists():
            return path
    for root in (Path("D:/MySql"), Path("C:/MySql")):
        if root.exists():
            for path in sorted(root.glob("mysql*/bin/mysql.exe"), reverse=True):
                return str(path)
    raise SystemExit(
        "找不到 mysql 客户端：请安装 MySQL 客户端并加入 PATH，"
        "或设置 MYSQL_PATH 指向 mysql 可执行文件"
    )


def pick_backup(path_arg: str, latest: bool) -> Path:
    if latest:
        files = sorted(BACKUP_DIR.glob("ad_agent-*.sql.gz"))
        if not files:
            raise SystemExit(f"{BACKUP_DIR} 下没有可用备份文件")
        return files[-1]
    if not path_arg:
        raise SystemExit("请指定备份文件路径，或使用 --latest 选择最新一份")
    path = Path(path_arg)
    if not path.exists():
        raise SystemExit(f"备份文件不存在：{path}")
    return path


def validate_backup(path: Path) -> bytes:
    if not path.name.endswith(".sql.gz"):
        raise SystemExit("只支持 .sql.gz 备份文件")
    try:
        with gzip.open(path, "rb") as handle:
            head = handle.read(4096)
    except OSError as exc:
        raise SystemExit(f"备份文件无法解压：{exc}") from exc
    if b"CREATE TABLE" not in head and b"CREATE DATABASE" not in head:
        raise SystemExit("备份内容不像 MySQL SQL 导出，已拒绝恢复")
    return head


def main() -> None:
    parser = argparse.ArgumentParser(description="从 gzip SQL 备份恢复 MySQL 数据库")
    parser.add_argument("file", nargs="?", default="", help="备份文件路径（.sql.gz）")
    parser.add_argument("--latest", action="store_true", help="使用 reports/backups 中最新一份")
    parser.add_argument("--yes", action="store_true", help="确认覆盖恢复（必须显式传入）")
    parser.add_argument(
        "--target-db",
        default="",
        help="覆盖备份中 USE 的库名，恢复到指定数据库（可选，用于演练）",
    )
    args = parser.parse_args()

    backup = pick_backup(args.file, args.latest)
    validate_backup(backup)
    if not args.yes:
        raise SystemExit(f"即将从 {backup} 覆盖恢复数据库；确认后请在命令末尾加 --yes")

    settings = get_settings()
    mysql = find_mysql()
    command = [
        mysql,
        f"-h{settings.mysql_host}",
        f"-P{settings.mysql_port}",
        f"-u{settings.mysql_user_rw}",
        f"-p{settings.mysql_password_rw}",
        "--default-character-set=utf8mb4",
    ]
    if args.target_db:
        command.append(args.target_db)

    print(f"[restore] 正在从 {backup} 恢复到 {settings.mysql_host}/{args.target_db or settings.mysql_db} ...")
    with gzip.open(backup, "rb") as handle:
        result = subprocess.run(command, stdin=handle, stderr=subprocess.PIPE, check=False)
    if result.returncode != 0:
        raise SystemExit(
            f"恢复失败：{result.stderr.decode('utf-8', errors='replace')[:400]}"
        )
    print(f"[restore] 完成：{backup}（{backup.stat().st_size // 1024} KB）")


if __name__ == "__main__":
    main()
