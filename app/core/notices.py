"""通知中心：失败提醒、异常提醒、技能学习提醒落库。

以前这些提醒只存在浏览器 localStorage，清缓存或换浏览器就彻底丢失；
这里按账号持久化，前端只做投影缓存。
"""

from __future__ import annotations

import datetime as dt
import logging
import threading
import uuid
from typing import Any

from sqlalchemy import text

from app.core import db

logger = logging.getLogger("ad_agent.notices")

_TABLE = "user_notice"
MAX_KEEP = 200
_DEFAULT_LIMIT = 50

_ensured = False
_ensure_lock = threading.Lock()
# 数据库不可用时（测试 / 演示）退化为进程内存，接口行为保持一致
_memory: dict[str, list[dict[str, Any]]] = {}
_memory_lock = threading.Lock()

_ALLOWED_KINDS = {"anomaly", "error", "skill", "digest"}


def _rw_engine():
    return db.get_rw_engine()


def _ro_engine():
    return db.get_read_engine()


def ensure_table() -> bool:
    """懒建表；失败时本进程走内存降级。"""
    global _ensured
    if _ensured:
        return True
    with _ensure_lock:
        if _ensured:
            return True
        try:
            with _rw_engine().begin() as conn:
                conn.execute(
                    text(
                        f"CREATE TABLE IF NOT EXISTS {_TABLE} ("
                        "id VARCHAR(64) PRIMARY KEY, "
                        "owner_id VARCHAR(64) NOT NULL, "
                        "kind VARCHAR(16) NOT NULL DEFAULT 'error', "
                        "title VARCHAR(200) NOT NULL DEFAULT '', "
                        "detail VARCHAR(500) NOT NULL DEFAULT '', "
                        "read_flag TINYINT NOT NULL DEFAULT 0, "
                        "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                        "KEY idx_notice_owner_time (owner_id, created_at), "
                        "KEY idx_notice_owner_read (owner_id, read_flag))"
                    )
                )
            _ensured = True
        except Exception as exc:  # 建表失败不阻断业务
            logger.warning("通知表初始化失败，降级为进程内存：%s", exc)
        return _ensured


def _kind(value: str) -> str:
    return value if value in _ALLOWED_KINDS else "error"


def _row(row: Any) -> dict[str, Any]:
    mapping = row._mapping if hasattr(row, "_mapping") else row
    created = mapping.get("created_at")
    if isinstance(created, dt.datetime):
        ts = int(created.timestamp() * 1000)
    else:
        ts = int(dt.datetime.now().timestamp() * 1000)
    return {
        "id": str(mapping.get("id") or ""),
        "ts": ts,
        "type": _kind(str(mapping.get("kind") or "")),
        "title": str(mapping.get("title") or ""),
        "detail": str(mapping.get("detail") or ""),
        "read": bool(mapping.get("read_flag")),
    }


def _memory_list(owner_id: str) -> list[dict[str, Any]]:
    with _memory_lock:
        return list(_memory.get(owner_id, []))


def list_notices(owner_id: str, limit: int = _DEFAULT_LIMIT) -> list[dict[str, Any]]:
    """按时间倒序返回该账号的通知，最多 limit 条。"""
    limit = max(1, min(int(limit or _DEFAULT_LIMIT), MAX_KEEP))
    if not ensure_table():
        return _memory_list(owner_id)[:limit]
    try:
        with _ro_engine().connect() as conn:
            rows = conn.execute(
                text(
                    f"SELECT id, kind, title, detail, read_flag, created_at FROM {_TABLE} "
                    "WHERE owner_id = :owner ORDER BY created_at DESC, id DESC LIMIT :limit"
                ),
                {"owner": owner_id, "limit": limit},
            ).fetchall()
        return [_row(row) for row in rows]
    except Exception as exc:
        logger.warning("通知读取失败，回退进程内存：%s", exc)
        return _memory_list(owner_id)[:limit]


def _push(notice: dict[str, Any], owner_id: str) -> None:
    """站内通知落库后旁路外发；任何异常都不能影响主流程。"""
    try:
        from app.core import notifier

        notifier.push_notice(
            notice["type"],
            notice["title"],
            notice["detail"],
            owner_id,
            notice["id"],
        )
    except Exception as exc:  # 外发是增强能力，失败只记日志
        logger.debug("通知外发跳过：%s", exc)


def add_notice(
    owner_id: str,
    kind: str,
    title: str,
    detail: str,
    notice_id: str | None = None,
    ts: int | None = None,
) -> dict[str, Any]:
    """写入一条通知；id/ts 可由前端补传，用于迁移历史本地通知。"""
    notice = {
        "id": (notice_id or uuid.uuid4().hex)[:64],
        "ts": int(ts or int(1000 * dt.datetime.now().timestamp())),
        "type": _kind(kind),
        "title": (title or "")[:200],
        "detail": (detail or "")[:500],
        "read": False,
    }
    created_at = dt.datetime.fromtimestamp(notice["ts"] / 1000)

    if not ensure_table():
        with _memory_lock:
            items = [notice, *_memory.get(owner_id, [])]
            _memory[owner_id] = items[:MAX_KEEP]
        _push(notice, owner_id)
        return notice

    try:
        with _rw_engine().begin() as conn:
            # 主键是客户端可传的 id：仅当记录归属同一 owner 时才覆盖，避免越过账号改写他人通知
            conn.execute(
                text(
                    f"INSERT INTO {_TABLE} (id, owner_id, kind, title, detail, read_flag, created_at) "
                    "VALUES (:id, :owner, :kind, :title, :detail, 0, :created_at) "
                    "ON DUPLICATE KEY UPDATE "
                    "title = IF(owner_id = VALUES(owner_id), VALUES(title), title), "
                    "detail = IF(owner_id = VALUES(owner_id), VALUES(detail), detail)"
                ),
                {
                    "id": notice["id"],
                    "owner": owner_id,
                    "kind": notice["type"],
                    "title": notice["title"],
                    "detail": notice["detail"],
                    "created_at": created_at,
                },
            )
            # 单账号最多保留 MAX_KEEP 条，超出部分按时间淘汰
            conn.execute(
                text(
                    f"DELETE FROM {_TABLE} WHERE owner_id = :owner AND created_at < ("
                    f"SELECT cutoff FROM (SELECT created_at AS cutoff FROM {_TABLE} "
                    "WHERE owner_id = :owner ORDER BY created_at DESC LIMIT 1 OFFSET :offset"
                    ") AS t)"
                ),
                {"owner": owner_id, "offset": MAX_KEEP - 1},
            )
    except Exception as exc:
        logger.warning("通知写入失败，回退进程内存：%s", exc)
        with _memory_lock:
            _memory[owner_id] = [notice, *_memory.get(owner_id, [])][:MAX_KEEP]
    _push(notice, owner_id)
    return notice


def mark_read(owner_id: str, notice_id: str | None = None) -> int:
    """标记已读；notice_id 为空表示全部已读。返回受影响条数。"""
    if not ensure_table():
        with _memory_lock:
            count = 0
            for item in _memory.get(owner_id, []):
                if notice_id and item["id"] != notice_id:
                    continue
                if not item["read"]:
                    item["read"] = True
                    count += 1
            return count
    try:
        sql = f"UPDATE {_TABLE} SET read_flag = 1 WHERE owner_id = :owner AND read_flag = 0"
        params: dict[str, Any] = {"owner": owner_id}
        if notice_id:
            sql += " AND id = :id"
            params["id"] = notice_id
        with _rw_engine().begin() as conn:
            result = conn.execute(text(sql), params)
        return int(result.rowcount or 0)
    except Exception as exc:
        logger.warning("通知已读更新失败：%s", exc)
        return 0


def remove_notice(owner_id: str, notice_id: str) -> bool:
    if not ensure_table():
        with _memory_lock:
            items = _memory.get(owner_id, [])
            kept = [item for item in items if item["id"] != notice_id]
            _memory[owner_id] = kept
            return len(kept) != len(items)
    try:
        with _rw_engine().begin() as conn:
            result = conn.execute(
                text(f"DELETE FROM {_TABLE} WHERE owner_id = :owner AND id = :id"),
                {"owner": owner_id, "id": notice_id},
            )
        return bool(result.rowcount)
    except Exception as exc:
        logger.warning("通知删除失败：%s", exc)
        return False


def clear_notices(owner_id: str) -> int:
    if not ensure_table():
        with _memory_lock:
            count = len(_memory.get(owner_id, []))
            _memory[owner_id] = []
            return count
    try:
        with _rw_engine().begin() as conn:
            result = conn.execute(
                text(f"DELETE FROM {_TABLE} WHERE owner_id = :owner"), {"owner": owner_id}
            )
        return int(result.rowcount or 0)
    except Exception as exc:
        logger.warning("通知清空失败：%s", exc)
        return 0


def reset_memory() -> None:
    """测试辅助：清空进程内降级数据。"""
    with _memory_lock:
        _memory.clear()
