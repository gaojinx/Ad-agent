"""通知中心：失败提醒、异常提醒、技能学习提醒落库。

以前这些提醒只存在浏览器 localStorage，清缓存或换浏览器就彻底丢失；
这里按账号持久化，前端只做投影缓存。
"""

from __future__ import annotations

import datetime as dt
import json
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
                        # 跳转与处理动作（M06）：对象类型/对象 ID/前端路由/可用动作 JSON
                        "entity_type VARCHAR(32) NOT NULL DEFAULT '', "
                        "entity_id VARCHAR(128) NOT NULL DEFAULT '', "
                        "route VARCHAR(255) NOT NULL DEFAULT '', "
                        "actions JSON NULL, "
                        "snooze_until DATETIME NULL, "
                        "dismissed TINYINT NOT NULL DEFAULT 0, "
                        "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                        "KEY idx_notice_owner_time (owner_id, created_at), "
                        "KEY idx_notice_owner_read (owner_id, read_flag))"
                    )
                )
                # 老库补列：entity_type / entity_id / route / actions / snooze_until / dismissed
                existing = {
                    row[0]
                    for row in conn.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_schema = DATABASE() AND table_name = :table"
                        ),
                        {"table": _TABLE},
                    ).fetchall()
                }
                for column, ddl in (
                    ("entity_type", "VARCHAR(32) NOT NULL DEFAULT ''"),
                    ("entity_id", "VARCHAR(128) NOT NULL DEFAULT ''"),
                    ("route", "VARCHAR(255) NOT NULL DEFAULT ''"),
                    ("actions", "JSON NULL"),
                    ("snooze_until", "DATETIME NULL"),
                    ("dismissed", "TINYINT NOT NULL DEFAULT 0"),
                ):
                    if column not in existing:
                        conn.execute(text(f"ALTER TABLE {_TABLE} ADD COLUMN {column} {ddl}"))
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
    raw_actions = mapping.get("actions")
    if isinstance(raw_actions, str):
        try:
            raw_actions = json.loads(raw_actions)
        except ValueError:
            raw_actions = None
    actions = [
        {
            "key": str(item.get("key") or ""),
            "label": str(item.get("label") or ""),
        }
        for item in (raw_actions or [])
        if isinstance(item, dict) and item.get("key")
    ]
    return {
        "id": str(mapping.get("id") or ""),
        "ts": ts,
        "type": _kind(str(mapping.get("kind") or "")),
        "title": str(mapping.get("title") or ""),
        "detail": str(mapping.get("detail") or ""),
        "read": bool(mapping.get("read_flag")),
        "entity_type": str(mapping.get("entity_type") or ""),
        "entity_id": str(mapping.get("entity_id") or ""),
        "route": str(mapping.get("route") or ""),
        "actions": actions,
        "snooze_until": _iso(mapping.get("snooze_until")),
        "dismissed": bool(mapping.get("dismissed")),
    }


def _iso(value: Any) -> str:
    if isinstance(value, dt.datetime):
        return value.isoformat(timespec="seconds")
    return str(value or "")[:19]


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
                    f"SELECT id, kind, title, detail, read_flag, created_at, "
                    "entity_type, entity_id, route, actions, snooze_until, dismissed "
                    f"FROM {_TABLE} "
                    "WHERE owner_id = :owner ORDER BY created_at DESC, id DESC LIMIT :limit"
                ),
                {"owner": owner_id, "limit": limit},
            ).fetchall()
        return [_row(row) for row in rows]
    except Exception as exc:
        logger.warning("通知读取失败，回退进程内存：%s", exc)
        return _memory_list(owner_id)[:limit]


# 可用动作：M06 通知支持「立即处理 / 稍后提醒 / 忽略」，由各通知来源按对象类型声明
DEFAULT_ACTIONS = [
    {"key": "handle", "label": "立即处理"},
    {"key": "snooze", "label": "稍后提醒"},
    {"key": "dismiss", "label": "忽略"},
]


def _clean_actions(actions: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    if not actions:
        return [dict(item) for item in DEFAULT_ACTIONS]
    cleaned: list[dict[str, str]] = []
    for item in actions[:5]:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()[:16]
        label = str(item.get("label") or "").strip()[:32]
        if key and label:
            cleaned.append({"key": key, "label": label})
    return cleaned or [dict(item) for item in DEFAULT_ACTIONS]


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
    *,
    entity_type: str = "",
    entity_id: str = "",
    route: str = "",
    actions: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """写入一条通知；id/ts 可由前端补传，用于迁移历史本地通知。

    M06 扩展：entity_type / entity_id / route / actions 让点击通知直达对应对象
    （任务报告 / 简报正文 / 目标等），actions 声明「立即处理 / 稍后提醒 / 忽略」。
    """
    clean_actions = _clean_actions(actions)
    notice = {
        "id": (notice_id or uuid.uuid4().hex)[:64],
        "ts": int(ts or int(1000 * dt.datetime.now().timestamp())),
        "type": _kind(kind),
        "title": (title or "")[:200],
        "detail": (detail or "")[:500],
        "read": False,
        "entity_type": str(entity_type or "")[:32],
        "entity_id": str(entity_id or "")[:128],
        "route": str(route or "")[:255],
        "actions": clean_actions,
        "snooze_until": "",
        "dismissed": False,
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
                    f"INSERT INTO {_TABLE} (id, owner_id, kind, title, detail, read_flag, created_at, "
                    "entity_type, entity_id, route, actions) "
                    "VALUES (:id, :owner, :kind, :title, :detail, 0, :created_at, "
                    ":entity_type, :entity_id, :route, :actions) "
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
                    "entity_type": notice["entity_type"],
                    "entity_id": notice["entity_id"],
                    "route": notice["route"],
                    "actions": json.dumps(clean_actions, ensure_ascii=False) if clean_actions else None,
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


def snooze_notice(owner_id: str, notice_id: str, minutes: int = 60) -> dict[str, Any]:
    """稍后提醒（M06）：把通知标记为未读并设置 snooze_until，到期前不计入未读判断。"""
    minutes = max(5, min(int(minutes or 60), 7 * 24 * 60))
    until = dt.datetime.now() + dt.timedelta(minutes=minutes)
    if not ensure_table():
        with _memory_lock:
            for item in _memory.get(owner_id, []):
                if item["id"] == notice_id:
                    item["read"] = False
                    item["snooze_until"] = until.isoformat(timespec="seconds")
                    return {
                        "ok": True,
                        "snooze_until": item["snooze_until"],
                        "item": item,
                    }
        return {"ok": False, "reason": "通知不存在"}
    try:
        with _rw_engine().begin() as conn:
            result = conn.execute(
                text(
                    f"UPDATE {_TABLE} SET read_flag = 0, snooze_until = :until "
                    "WHERE owner_id = :owner AND id = :id"
                ),
                {"until": until, "owner": owner_id, "id": notice_id},
            )
        return {"ok": bool(result.rowcount), "snooze_until": until.isoformat(timespec="seconds")}
    except Exception as exc:  # noqa: BLE001 - 更新失败返回失败原因
        logger.warning("通知稍后提醒设置失败：%s", exc)
        return {"ok": False, "reason": "稍后提醒设置失败"}


def dismiss_notice(owner_id: str, notice_id: str) -> bool:
    """忽略（M06）：标记 dismissed 并置已读，列表中保留但不再提醒。"""
    if not ensure_table():
        with _memory_lock:
            for item in _memory.get(owner_id, []):
                if item["id"] == notice_id:
                    item["read"] = True
                    item["dismissed"] = True
                    return True
        return False
    try:
        with _rw_engine().begin() as conn:
            result = conn.execute(
                text(
                    f"UPDATE {_TABLE} SET read_flag = 1, dismissed = 1 "
                    "WHERE owner_id = :owner AND id = :id"
                ),
                {"owner": owner_id, "id": notice_id},
            )
        return bool(result.rowcount)
    except Exception as exc:  # noqa: BLE001
        logger.warning("通知忽略失败：%s", exc)
        return False


def reset_memory() -> None:
    """测试辅助：清空进程内降级数据。"""
    with _memory_lock:
        _memory.clear()
