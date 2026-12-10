"""MySQL 备份：mysqldump -> reports/backups/ad_agent-YYYYMMDD-HHMMSS.sql.gz，保留最近 N 份。

用法：
    python scripts/backup_db.py            # 默认保留 10 份
    python scripts/backup_db.py --keep 5
    make backup
"""

from __future__ import annotations

import argparse
import gzip
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings

BACKUP_DIR = Path("reports/backups")


def find_mysqldump() -> str:
    """优先 MYSQLDUMP_PATH 环境变量与 PATH，其次常见安装位置。"""
    import os

    override = os.getenv("MYSQLDUMP_PATH", "").strip()
    if override and Path(override).exists():
        return override
    found = shutil.which("mysqldump")
    if found:
        return found
    candidates = [
        r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysqldump.exe",
        r"C:\Program Files\MySQL\MySQL Server 8.4\bin\mysqldump.exe",
        "/usr/local/mysql/bin/mysqldump",
        "/usr/bin/mysqldump",
    ]
    for path in candidates:
        if Path(path).exists():
            return path
    # 自定义安装根目录（如 D:\MySql\mysql-8.x-winx64\bin）
    for root in (Path("D:/MySql"), Path("C:/MySql")):
        if root.exists():
            for path in sorted(root.glob("mysql*/bin/mysqldump.exe"), reverse=True):
                return str(path)
    raise SystemExit(
        "找不到 mysqldump：请安装 MySQL 客户端工具并加入 PATH，"
        "或设置 MYSQLDUMP_PATH 指向 mysqldump 可执行文件"
    )


def prune_old(keep: int) -> int:
    files = sorted(BACKUP_DIR.glob("ad_agent-*.sql.gz"))
    removed = 0
    for path in files[: max(len(files) - keep, 0)]:
        path.unlink(missing_ok=True)
        removed += 1
    return removed


def main() -> None:
    parser = argparse.ArgumentParser(description="备份数据库到 reports/backups")
    parser.add_argument("--keep", type=int, default=10, help="保留最近 N 份备份")
    args = parser.parse_args()

    settings = get_settings()
    mysqldump = find_mysqldump()
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = BACKUP_DIR / f"ad_agent-{stamp}.sql.gz"

    command = [
        mysqldump,
        f"-h{settings.mysql_host}",
        f"-P{settings.mysql_port}",
        f"-u{settings.mysql_user_rw}",
        f"-p{settings.mysql_password_rw}",
        "--single-transaction",
        "--routines",
        "--triggers",
        settings.mysql_db,
    ]
    with target.open("wb") as raw:
        with gzip.open(raw, "wb") as compressed:
            result = subprocess.run(command, stdout=compressed, stderr=subprocess.PIPE, check=False)
    if result.returncode != 0 or target.stat().st_size < 200:
        target.unlink(missing_ok=True)
        raise SystemExit(f"备份失败：{result.stderr.decode('utf-8', errors='replace')[:300]}")

    removed = prune_old(args.keep)
    size_kb = target.stat().st_size // 1024
    note = f"，清理旧备份 {removed} 份" if removed else ""
    print(f"[backup] {target}（{size_kb} KB{note}）")


if __name__ == "__main__":
    main()
