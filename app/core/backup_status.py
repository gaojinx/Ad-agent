"""数据库备份状态与恢复演练记录。

读取 ``reports/backups/ad_agent-*.sql.gz``（可用 BACKUP_DIR 覆盖），
提供备份概览、只读可恢复性校验与恢复演练登记；不执行备份或恢复命令，
避免 Web 进程误覆盖生产库。元信息写入备份目录下的 JSON 文件。
"""

from __future__ import annotations

import gzip
import json
import os
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BACKUP_DIR = ROOT / "reports" / "backups"

DRILLS_FILE = "restore_drills.json"
VERIFY_FILE = "backup_verify.json"
BACKUP_GLOB = "ad_agent-*.sql.gz"
STALE_BACKUP_DAYS = 7
DRILL_INTERVAL_DAYS = 30
MAX_RECORDS = 100
VERIFY_SCAN_LIMIT = 64 * 1024 * 1024
HEAD_SAMPLE = 64 * 1024


class BackupStorageError(RuntimeError):
    """备份目录或演练记录文件不可写。"""


def backup_dir() -> Path:
    override = os.getenv("BACKUP_DIR", "").strip()
    if not override:
        return DEFAULT_BACKUP_DIR
    path = Path(override)
    return path if path.is_absolute() else ROOT / path


def _display_dir(folder: Path) -> str:
    try:
        return folder.resolve().relative_to(ROOT.resolve()).as_posix()
    except (ValueError, OSError):
        return str(folder)


def _backup_files() -> list[Path]:
    folder = backup_dir()
    try:
        if not folder.is_dir():
            return []
        files = [path for path in folder.glob(BACKUP_GLOB) if path.is_file()]
        files.sort(key=lambda path: (path.stat().st_mtime, path.name), reverse=True)
        return files
    except OSError:
        return []


def _file_info(path: Path, now_ts: float) -> dict[str, Any]:
    stat = path.stat()
    age_seconds = max(0.0, now_ts - stat.st_mtime)
    return {
        "name": path.name,
        "size_bytes": int(stat.st_size),
        "size_label": _size_label(int(stat.st_size)),
        "created_at": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        "age_days": int(age_seconds // 86400),
        "age_hours": round(age_seconds / 3600, 1),
    }


def _size_label(size_bytes: int) -> str:
    size = max(0, int(size_bytes))
    if size >= 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024 * 1024):.2f} GB"
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.2f} MB"
    if size >= 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size} B"


def _read_json(path: Path, default: Any) -> Any:
    try:
        if not path.is_file():
            return default
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, path)
    finally:
        if temp.exists():
            try:
                temp.unlink()
            except OSError:
                pass


def _load_drills() -> list[dict[str, Any]]:
    data = _read_json(backup_dir() / DRILLS_FILE, [])
    if isinstance(data, dict):
        data = data.get("items", [])
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)][:MAX_RECORDS]


def _load_verifications() -> dict[str, dict[str, Any]]:
    """按文件名记录每份备份最近一次校验结果；兼容旧的单条记录文件。"""
    raw = _read_json(backup_dir() / VERIFY_FILE, {})
    if not isinstance(raw, dict):
        return {}
    files = raw.get("files")
    if isinstance(files, dict):
        records = {
            str(name): item
            for name, item in files.items()
            if isinstance(item, dict) and item
        }
    elif raw.get("filename") and "ok" in raw:
        records = {str(raw.get("filename")): raw}
    else:
        records = {}
    return dict(
        sorted(
            records.items(),
            key=lambda pair: str(pair[1].get("checked_at", "")),
            reverse=True,
        )[:20]
    )


def _find_backup(filename: str) -> Path | None:
    name = (filename or "").strip()
    if not name or name != Path(name).name:
        return None
    for path in _backup_files():
        if path.name == name:
            return path
    return None


def record_drill(
    *,
    backup_file: str,
    result: str,
    duration_sec: int = 0,
    target_db: str = "ad_agent_drill",
    note: str = "",
    stats_rows: int | None = None,
    latest_date: str = "",
    operator_id: str = "",
    operator_name: str = "",
) -> dict[str, Any]:
    """登记一次恢复演练记录；备份文件必须仍存在于备份目录中。"""
    target = _find_backup(backup_file)
    if target is None:
        raise LookupError("备份文件不存在或已被清理，请刷新备份列表后重试")
    if result not in {"success", "failed"}:
        raise ValueError("演练结果只能是成功或失败")
    if not isinstance(duration_sec, int) or duration_sec < 0 or duration_sec > 86400:
        raise ValueError("恢复用时需在 0~86400 秒之间")
    db_name = (target_db or "").strip() or "ad_agent_drill"
    if len(db_name) > 64 or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" for ch in db_name):
        raise ValueError("演练目标库名只能包含字母、数字和下划线，最长 64 个字符")
    if stats_rows is not None and (not isinstance(stats_rows, int) or stats_rows < 0):
        raise ValueError("核对行数不能为负数")
    info = _file_info(target, time.time())
    item = {
        "id": uuid.uuid4().hex[:12],
        "backup_file": target.name,
        "backup_size_bytes": info["size_bytes"],
        "result": result,
        "duration_sec": int(duration_sec),
        "target_db": db_name,
        "stats_rows": stats_rows,
        "latest_date": (latest_date or "").strip()[:32],
        "note": (note or "").strip()[:500],
        "operator_id": str(operator_id or "")[:64],
        "operator_name": str(operator_name or "")[:64],
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    drills = _load_drills()
    drills.insert(0, item)
    try:
        _write_json(backup_dir() / DRILLS_FILE, drills[:MAX_RECORDS])
    except OSError as exc:
        raise BackupStorageError(f"无法写入恢复演练记录：{exc}") from exc
    return item


def verify_backup(filename: str = "") -> dict[str, Any]:
    """只读校验备份：能完整解压（或读取前 64MB）且包含 MySQL 建表语句。"""
    files = _backup_files()
    if filename:
        target = _find_backup(filename)
        if target is None:
            raise LookupError("备份文件不存在或已被清理，请刷新备份列表后重试")
    else:
        if not files:
            raise LookupError("尚未发现数据库备份文件，请先执行备份")
        target = files[0]

    checked_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    result: dict[str, Any] = {
        "ok": False,
        "filename": target.name,
        "size_bytes": target.stat().st_size,
        "size_label": _size_label(target.stat().st_size),
        "checked_at": checked_at,
        "full_scan": False,
        "message": "",
    }
    try:
        head = bytearray()
        total = 0
        full_scan = True
        with gzip.open(target, "rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if len(head) < HEAD_SAMPLE:
                    head.extend(chunk[: HEAD_SAMPLE - len(head)])
                if total > VERIFY_SCAN_LIMIT:
                    full_scan = False
                    break
        has_schema = b"CREATE TABLE" in head or b"CREATE DATABASE" in head
        result["full_scan"] = full_scan
        if has_schema:
            result["ok"] = True
            if full_scan:
                result["message"] = "备份文件可正常解压并包含建表语句，可读性校验通过"
            else:
                result["message"] = (
                    f"备份文件前 {VERIFY_SCAN_LIMIT // (1024 * 1024)}MB 可正常解压且包含建表语句"
                    "（文件较大，未做完整 CRC 校验）"
                )
        else:
            result["message"] = "备份文件可解压，但前 64KB 未见建表语句，可能不是完整的 MySQL 导出"
    except Exception as exc:  # gzip/zlib/OS 异常统一转成中文说明，不向前端抛 500
        result["message"] = f"备份文件无法解压或已损坏：{exc}"

    try:
        records = _load_verifications()
        records[target.name] = result
        trimmed = dict(
            sorted(
                records.items(),
                key=lambda pair: str(pair[1].get("checked_at", "")),
                reverse=True,
            )[:20]
        )
        _write_json(backup_dir() / VERIFY_FILE, {"files": trimmed})
    except OSError:
        # 校验结果本身仍有效，元信息落盘失败不阻断返回
        pass
    return result


def status(now_ts: float | None = None) -> dict[str, Any]:
    """备份概览、恢复演练状态与风险提示。"""
    now = time.time() if now_ts is None else now_ts
    folder = backup_dir()
    files = _backup_files()
    try:
        backups = [_file_info(path, now) for path in files[:10]]
        total_size = sum(path.stat().st_size for path in files)
    except OSError:
        backups = []
        total_size = 0
    latest = backups[0] if backups else None

    drills = _load_drills()
    last_drill = drills[0] if drills else None
    last_success = next(
        (item for item in drills if item.get("result") == "success" and item.get("created_at")),
        None,
    )
    last_success_at = str(last_success.get("created_at")) if last_success else ""
    days_since_success: int | None = None
    if last_success_at:
        try:
            success_dt = datetime.strptime(last_success_at[:19], "%Y-%m-%d %H:%M:%S")
            days_since_success = max(0, int((datetime.fromtimestamp(now) - success_dt).total_seconds() // 86400))
        except ValueError:
            days_since_success = None
    overdue = last_success is None or days_since_success is None or days_since_success > DRILL_INTERVAL_DAYS

    verifications = _load_verifications()
    last_verify = verifications.get(latest["name"]) if latest else None

    warnings: list[str] = []
    if latest is None:
        if folder.is_dir():
            warnings.append("备份目录中没有 ad_agent-*.sql.gz 备份文件，请先执行 make backup")
        else:
            warnings.append("尚未发现备份目录或备份文件，请先执行 make backup")
    elif latest["age_days"] > STALE_BACKUP_DAYS:
        warnings.append(f"最新备份已是 {latest['age_days']} 天前，建议重新执行一次备份")

    if latest is not None:
        if last_verify is None or last_verify.get("filename") != latest["name"]:
            warnings.append("最新备份尚未做可读性校验，可点击「校验最新备份」检查")
        elif not last_verify.get("ok"):
            warnings.append(f"最新备份校验未通过：{last_verify.get('message') or '请重新备份'}")

    if not drills:
        warnings.append("还没有恢复演练记录，建议每月至少演练一次并在此登记结果")
    elif last_drill and last_drill.get("result") != "success":
        warnings.append("最近一次恢复演练结果为失败，请排查后重新演练")
    elif overdue:
        warnings.append("距上次成功恢复演练已超过 30 天，建议尽快安排恢复演练")

    level = "ok" if not warnings else ("danger" if latest is None else "warning")
    return {
        "backup_dir": _display_dir(folder),
        "backup_dir_exists": folder.is_dir(),
        "level": level,
        "warnings": warnings,
        "count": len(files),
        "total_size_bytes": int(total_size),
        "total_size_label": _size_label(int(total_size)),
        "latest": latest,
        "backups": backups,
        "last_verify": last_verify,
        "verifications": verifications,
        "drills": {
            "items": drills[:10],
            "total": len(drills),
            "last_drill": last_drill,
            "last_success_at": last_success_at,
            "days_since_last_success": days_since_success,
            "overdue": overdue,
            "interval_days": DRILL_INTERVAL_DAYS,
        },
        "stale_days": STALE_BACKUP_DAYS,
        "generated_at": datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S"),
    }
