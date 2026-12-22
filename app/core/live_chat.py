"""对话进行中状态（排队追问 + 正在回复的一轮）：按账号落库。

页面刷新 / 换标签后前端从这里拉回恢复所需的轻量快照：
- ``queue``：输入框上方排队中的追问；
- ``active``：当前正在回复的一轮（所在会话、问题与回答气泡、原始请求参数、request_id、已上传附件 ID）。

真正执行中的流式会话仍由 ``stream_sessions``（进程内或 Redis）承载，这里只保存
“刷新后界面如何还原、续传该用哪个 request_id”的索引；TTL 30 分钟，过期自动清理。
数据库不可用时退化为进程内存，接口行为不变。
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

from sqlalchemy import text

from app.core import db

logger = logging.getLogger("ad_agent.live_chat")

_TABLE = "chat_live_state"
_TTL_MS = 30 * 60 * 1000
_MAX_BYTES = 200_000
_MAX_QUEUE = 50
_MAX_ATTACHMENTS = 20

_ensured = False
_ensure_lock = threading.Lock()
_memory: dict[str, dict[str, Any]] = {}
_memory_lock = threading.Lock()

# 附件里不允许进快照的字段：本地 File、临时 blob 预览地址、内联内容
_DROP_ATTACHMENT_KEYS = {"file", "preview_url", "base64", "data", "content", "bytes"}


def _rw_engine():
    return db.get_rw_engine()


def _ro_engine():
    return db.get_read_engine()


def _now_ms() -> int:
    return int(time.time() * 1000)


def clear_memory() -> None:
    """测试隔离：清空进程内降级数据。"""
    with _memory_lock:
        _memory.clear()


def ensure_schema() -> bool:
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
                        "owner_id VARCHAR(64) PRIMARY KEY, "
                        "state_json MEDIUMTEXT NOT NULL, "
                        "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
                        "ON UPDATE CURRENT_TIMESTAMP)"
                    )
                )
            _ensured = True
        except Exception as exc:
            logger.warning("对话实时状态表初始化失败，降级为进程内存：%s", exc)
        return _ensured


def _owner(owner_id: str) -> str:
    return (owner_id or "local").strip()[:64] or "local"


def _clean_text(value: Any, max_len: int) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:max_len]


def _clean_attachments(value: Any) -> list[dict[str, Any]] | None:
    """只保留已上传（有 file_id 或 f_ 前缀 id）的附件元数据，剥离本地 File / 预览地址。"""
    if not isinstance(value, list):
        return None
    cleaned: list[dict[str, Any]] = []
    for item in value[:_MAX_ATTACHMENTS]:
        if not isinstance(item, dict):
            continue
        file_id = _clean_text(item.get("file_id"), 128)
        item_id = _clean_text(item.get("id"), 128)
        if not file_id and not item_id.startswith("f_"):
            continue
        record = {
            key: val
            for key, val in item.items()
            if key not in _DROP_ATTACHMENT_KEYS and isinstance(val, (str, int, float, bool, type(None)))
        }
        if file_id:
            record["file_id"] = file_id
        if item_id:
            record["id"] = item_id
        cleaned.append(record)
    return cleaned or None


def _clean_message(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    message_id = _clean_text(value.get("id"), 128)
    role = _clean_text(value.get("role"), 16)
    if not message_id or role not in {"user", "assistant"}:
        return None
    result: dict[str, Any] = {
        "id": message_id,
        "role": role,
        "text": value.get("text") if isinstance(value.get("text"), str) else "",
        "status": _clean_text(value.get("status"), 16) or "success",
        "ts": value.get("ts") if isinstance(value.get("ts"), (int, float)) else _now_ms(),
    }
    for key in ("question", "skill", "source", "contextSeed", "thinkingMode", "requestId"):
        text_value = _clean_text(value.get(key), 200)
        if text_value:
            result[key] = text_value
    if value.get("requestId"):
        result["requestId"] = _clean_text(value.get("requestId"), 64)
    for key in ("quote", "references"):
        if isinstance(value.get(key), (dict, list)):
            result[key] = value[key]
    attachments = _clean_attachments(value.get("attachments"))
    if attachments:
        result["attachments"] = attachments
    return result


def _clean_payload(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    question = value.get("question")
    if not isinstance(question, str) or not question.strip():
        return None
    payload: dict[str, Any] = {"question": question[:4000]}
    for key in ("session_id", "skill", "context_seed", "source", "thinking_mode"):
        raw = value.get(key)
        if isinstance(raw, str) and raw:
            payload[key] = raw[:4000]
    if isinstance(value.get("references"), list):
        payload["references"] = value["references"][:30]
    return payload


def _clean_active(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    conversation_id = _clean_text(value.get("conversationId"), 64)
    request_id = _clean_text(value.get("requestId"), 64)
    payload = _clean_payload(value.get("payload"))
    assistant = _clean_message(value.get("assistantMessage"))
    if not conversation_id or not request_id or not payload or not assistant:
        return None
    if assistant.get("role") != "assistant":
        return None
    user = _clean_message(value.get("userMessage"))
    if not user or user.get("role") != "user":
        user = {
            "id": f"{assistant['id']}:u",
            "role": "user",
            "text": str(payload.get("question") or ""),
            "status": "success",
            "ts": assistant.get("ts") or _now_ms(),
        }
    attachment_ids = value.get("attachmentIds")
    cleaned_ids: list[str] = []
    if isinstance(attachment_ids, list):
        cleaned_ids = [_clean_text(item, 128) for item in attachment_ids[: _MAX_ATTACHMENTS] if _clean_text(item, 128)]
    active: dict[str, Any] = {
        "conversationId": conversation_id,
        "conversationTitle": _clean_text(value.get("conversationTitle"), 128) or "对话",
        "userMessage": user,
        "assistantMessage": assistant,
        "payload": payload,
        "requestId": request_id,
        "attachmentIds": cleaned_ids,
    }
    if isinstance(value.get("savedAt"), (int, float)):
        active["savedAt"] = int(value["savedAt"])
    return active


def _clean_queue_item(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    text_value = value.get("text") if isinstance(value.get("text"), str) else ""
    attachments = _clean_attachments(value.get("attachments"))
    if not text_value.strip() and not attachments:
        return None
    item: dict[str, Any] = {
        "id": _clean_text(value.get("id"), 128) or f"q-{_now_ms()}",
        "text": text_value[:4000],
    }
    if isinstance(value.get("references"), list):
        item["references"] = value["references"][:30]
    for key in ("skill", "source", "thinkingMode"):
        raw = value.get(key)
        if isinstance(raw, str) and raw:
            item[key] = raw[:64]
    # 入队时所在会话：恢复后出队必须回到原会话，否则会发到当前选中的其他会话里
    conversation_id = _clean_text(value.get("conversationId"), 64)
    if conversation_id:
        item["conversationId"] = conversation_id
    if isinstance(value.get("quote"), dict):
        item["quote"] = value["quote"]
    if attachments:
        item["attachments"] = attachments
    return item


def normalize_state(raw: Any) -> dict[str, Any]:
    """只接受白名单结构与大小上限，返回带服务端时间戳快照；空状态返回 {}。"""
    if not isinstance(raw, dict):
        raise ValueError("状态格式不正确")
    state: dict[str, Any] = {}
    active_id = _clean_text(raw.get("activeConversationId"), 64)
    if active_id:
        state["activeConversationId"] = active_id
    active = _clean_active(raw.get("active"))
    if active:
        state["active"] = active
    queue: list[dict[str, Any]] = []
    if isinstance(raw.get("queue"), list):
        for item in raw["queue"][:_MAX_QUEUE]:
            cleaned = _clean_queue_item(item)
            if cleaned:
                queue.append(cleaned)
    state["queue"] = queue
    if not active and not queue:
        return {}
    state["savedAt"] = _now_ms()
    if active:
        active["savedAt"] = state["savedAt"]
    serialized = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    if len(serialized.encode("utf-8")) > _MAX_BYTES:
        raise ValueError("对话状态内容过大")
    return state


def _expired(state: dict[str, Any]) -> bool:
    saved_at = state.get("savedAt")
    if not isinstance(saved_at, (int, float)) or saved_at <= 0:
        return True
    return _now_ms() - int(saved_at) > _TTL_MS


def _memory_get(owner: str) -> dict[str, Any]:
    with _memory_lock:
        state = _memory.get(owner)
        if not state:
            return {}
        if _expired(state):
            _memory.pop(owner, None)
            return {}
        return dict(state)


def _memory_save(owner: str, state: dict[str, Any]) -> dict[str, Any]:
    with _memory_lock:
        _memory[owner] = state
    return dict(state)


def _memory_clear(owner: str) -> None:
    with _memory_lock:
        _memory.pop(owner, None)


def get_state(owner_id: str) -> dict[str, Any]:
    owner = _owner(owner_id)
    if not ensure_schema():
        return _memory_get(owner)
    try:
        with _ro_engine().connect() as conn:
            raw = conn.execute(
                text(f"SELECT state_json FROM {_TABLE} WHERE owner_id = :owner"),
                {"owner": owner},
            ).scalar()
        if not raw:
            return {}
        parsed = json.loads(str(raw))
        if not isinstance(parsed, dict):
            return {}
        if _expired(parsed):
            clear_state(owner)
            return {}
        return parsed
    except Exception as exc:
        logger.warning("对话实时状态读取失败，回退进程内存：%s", exc)
        return _memory_get(owner)


def save_state(owner_id: str, raw: Any) -> dict[str, Any]:
    owner = _owner(owner_id)
    state = normalize_state(raw)
    if not state:
        clear_state(owner)
        return {}
    if not ensure_schema():
        return _memory_save(owner, state)
    payload = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    try:
        with _rw_engine().begin() as conn:
            conn.execute(
                text(
                    f"INSERT INTO {_TABLE} (owner_id, state_json) VALUES (:owner, :payload) "
                    "ON DUPLICATE KEY UPDATE state_json = VALUES(state_json)"
                ),
                {"owner": owner, "payload": payload},
            )
        return state
    except Exception as exc:
        logger.warning("对话实时状态写入失败，回退进程内存：%s", exc)
        return _memory_save(owner, state)


def clear_state(owner_id: str) -> None:
    owner = _owner(owner_id)
    _memory_clear(owner)
    if not ensure_schema():
        return
    try:
        with _rw_engine().begin() as conn:
            conn.execute(
                text(f"DELETE FROM {_TABLE} WHERE owner_id = :owner"),
                {"owner": owner},
            )
    except Exception as exc:
        logger.warning("对话实时状态清理失败：%s", exc)
