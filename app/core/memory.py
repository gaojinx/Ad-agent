"""用户级长期记忆：写入筛选、去重、过期、可删除、按相关度读取。

与会话上下文（``app/core/context.py``）分开：
- 会话上下文按 ``session_id`` 保存最近几轮，解决“这轮在说什么”；
- 长期记忆按 ``user_id`` 保存稳定偏好/画像，解决“这个用户长期怎么用”。

存储优先 MySQL ``user_memory`` 表；DB 不可用时退化为进程内存，保证主链路
不因记忆服务失败而中断。所有查询都必须带 user_id，禁止跨用户读取。
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text

from app.config import get_settings
from app.core import db
from app.core.meta_store import embedder

logger = logging.getLogger(__name__)

_TABLE = "user_memory"
_MAX_CONTENT = 500
_DEFAULT_TOP_K = 6
_NEAR_DUPLICATE = 0.92
_RECENCY_HALF_LIFE_DAYS = 90.0

_ensure_lock = threading.Lock()
_ensured = False
_fallback_lock = threading.RLock()
_fallback: dict[str, list[dict[str, Any]]] = {}

_USER_RE = re.compile(r"[^A-Za-z0-9_.:@-]+")
_HASH_PUNCT_RE = re.compile(r"[\W_]+", re.UNICODE)

_EXPLICIT_RE = re.compile(
    r"(记住|请记|记一下|以后|今后|下次|默认|偏好|习惯|不要|别用|优先)"
)
_PROFILE_RE = re.compile(r"(我是|我叫|我们公司|我们团队|我负责|我的业务|我的账号|主要投|主要做)")
_STYLE_PREF_RE = re.compile(
    r"(回答|回复|分析|给我).{0,8}(简短|简洁|详细|展开|精简|别太长|少一点|说重点|用表格|分点)"
    r"|(简短|简洁|详细|精简)(一?点|些).{0,4}(回答|回复)"
)
_PREFERENCE_RE = re.compile(
    r"(喜欢|偏好|习惯|默认|优先|不要|别用|只看|都用|都用|固定|统一|更关注|最关心)"
)
_TRANSIENT_RE = re.compile(
    r"(昨天|今天|明天|前天|后天|上周|本周|最近\s*\d+\s*天|本月|这个月|\d{1,2}\s*月|\d{4}-\d{1,2}-\d{1,2})"
)
_SENSITIVE_RE = re.compile(
    r"(?i)(api[_-]?key|secret|password|passwd|access[_-]?token|密码|密钥)\s*[:=：]\s*\S+"
    r"|1[3-9]\d{9}"
    r"|\b\d{17}[\dXx]\b"
    r"|\b\d{16,19}\b"
    r"|[\w.+-]+@[\w-]+\.[\w.]+"
)


def normalize_user_id(raw: str | None) -> str:
    """只保留安全字符；空值返回空串，由调用方决定是否拒绝。"""
    return _USER_RE.sub("", (raw or "").strip())[:64]



def normalize_content(content: str) -> str:
    text = re.sub(r"^(请)?(帮我)?记住[：:，,\s]*", "", (content or "").strip())
    text = re.sub(r"\s+", " ", text).strip()
    return text[:_MAX_CONTENT]


def content_hash(content: str) -> str:
    normalized = _HASH_PUNCT_RE.sub("", normalize_content(content).lower())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def is_sensitive(content: str) -> bool:
    return bool(_SENSITIVE_RE.search(content or ""))


def _clip(text: str, limit: int) -> str:
    return (text or "").strip()[:limit]


def score_importance(content: str, *, explicit: bool = False) -> float:
    """轻量重要度：显式记忆 > 稳定偏好 > 用户画像 > 普通事实；临时信息降权。"""
    text = (content or "").strip()
    if not text or is_sensitive(text):
        return 0.0
    score = 0.5
    if explicit or "记住" in text or "记一下" in text:
        score = 0.9
    elif _PREFERENCE_RE.search(text):
        score = 0.78
    elif _PROFILE_RE.search(text):
        score = 0.68
    if len(text) >= 40:
        score += 0.03
    if _TRANSIENT_RE.search(text):
        score -= 0.25
    if text.endswith(("?", "？")) and not explicit:
        score -= 0.15
    return round(max(0.0, min(1.0, score)), 3)


def infer_kind(content: str) -> str:
    if _PREFERENCE_RE.search(content or "") or _STYLE_PREF_RE.search(content or ""):
        return "preference"
    if _PROFILE_RE.search(content or ""):
        return "profile"
    if _EXPLICIT_RE.search(content or ""):
        return "instruction"
    return "fact"


def extract_candidate(question: str) -> str | None:
    """只从用户的稳定陈述中抽取，避免把一次性问句/查询结果写成记忆。"""
    raw = (question or "").strip()
    if len(raw) < 4 or is_sensitive(raw):
        return None
    if raw.endswith(("?", "？")):
        return None
    explicit = bool(_EXPLICIT_RE.search(raw) or _STYLE_PREF_RE.search(raw))
    profile = bool(_PROFILE_RE.search(raw))
    if not explicit and not profile:
        return None
    text = normalize_content(raw)
    return text if len(text) >= 4 else None


def ttl_for_kind(kind: str) -> int:
    settings = get_settings()
    base = {
        "preference": max(settings.memory_ttl_days, 180),
        "profile": max(settings.memory_ttl_days, 180),
        "instruction": max(settings.memory_ttl_days, 90),
        "fact": max(30, min(settings.memory_ttl_days, 180)),
    }.get(kind, settings.memory_ttl_days)
    return max(1, min(int(base), 3650))


def _now() -> datetime:
    return datetime.now()


def _expires_at(ttl_days: int) -> datetime:
    return _now() + timedelta(days=max(1, int(ttl_days)))


def _ro_engine():
    return db.get_read_engine()


def _rw_engine():
    return db.get_rw_engine()


def _ensure_table() -> bool:
    """懒建表；失败时本进程走内存降级。"""
    global _ensured
    if not get_settings().memory_enabled:
        return False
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
                        "id VARCHAR(40) PRIMARY KEY, "
                        "user_id VARCHAR(64) NOT NULL, "
                        "content VARCHAR(500) NOT NULL, "
                        "normalized_hash CHAR(64) NOT NULL, "
                        "kind VARCHAR(24) NOT NULL DEFAULT 'fact', "
                        "importance DECIMAL(4,3) NOT NULL DEFAULT 0.500, "
                        "embedding JSON NULL, "
                        "source_session_id VARCHAR(64) NOT NULL DEFAULT '', "
                        "source_request_id VARCHAR(64) NOT NULL DEFAULT '', "
                        "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                        "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
                        "ON UPDATE CURRENT_TIMESTAMP, "
                        "last_used_at DATETIME NULL, "
                        "expires_at DATETIME NULL, "
                        "deleted_at DATETIME NULL, "
                        "UNIQUE KEY uq_memory_user_hash (user_id, normalized_hash), "
                        "KEY idx_memory_user_active (user_id, deleted_at, expires_at), "
                        "KEY idx_memory_user_updated (user_id, updated_at))"
                    )
                )
            _ensured = True
        except Exception as exc:
            logger.warning("长期记忆表初始化失败，降级为进程内存：%s", exc)
        return _ensured


def _embed(texts: list[str]) -> list[list[float]] | None:
    try:
        vectors = embedder.encode(texts)
        if vectors and len(vectors) == len(texts):
            return [[float(value) for value in vector] for vector in vectors]
    except Exception:
        pass
    return None


def _cosine(left: list[float] | None, right: list[float] | None) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    lnorm = math.sqrt(sum(a * a for a in left))
    rnorm = math.sqrt(sum(b * b for b in right))
    if not lnorm or not rnorm:
        return 0.0
    return max(-1.0, min(1.0, dot / (lnorm * rnorm)))


def _keyword_score(query: str, content: str) -> float:
    chars = {item for item in re.findall(r"[\u4e00-\u9fff]|[a-zA-Z0-9]+", query.lower())}
    if not chars:
        return 0.0
    body = content.lower()
    hit = sum(1 for item in chars if item in body)
    return min(1.0, hit / len(chars))


def _parse_embedding(value: Any) -> list[float] | None:
    if not value:
        return None
    if isinstance(value, list):
        return [float(item) for item in value]
    try:
        parsed = json.loads(str(value))
        return [float(item) for item in parsed] if isinstance(parsed, list) else None
    except (TypeError, ValueError):
        return None


def _row_dict(row: Any) -> dict[str, Any]:
    item = dict(row)
    item["importance"] = float(item.get("importance") or 0)
    item["embedding"] = _parse_embedding(item.get("embedding"))
    return item


def _fallback_rows(user_id: str) -> list[dict[str, Any]]:
    now = _now()
    with _fallback_lock:
        rows = [
            item
            for item in _fallback.get(user_id, [])
            if not item.get("deleted_at")
            and (not item.get("expires_at") or item["expires_at"] > now)
        ]
        _fallback[user_id] = rows
        return [dict(item) for item in rows]


def _load_rows(user_id: str, *, include_deleted: bool = False) -> list[dict[str, Any]]:
    if _ensure_table():
        try:
            sql = (
                f"SELECT id, user_id, content, normalized_hash, kind, importance, "
                f"embedding, source_session_id, source_request_id, created_at, "
                f"updated_at, last_used_at, expires_at, deleted_at FROM {_TABLE} "
                "WHERE user_id = :uid"
            )
            if not include_deleted:
                sql += " AND deleted_at IS NULL AND (expires_at IS NULL OR expires_at > NOW())"
            with _ro_engine().connect() as conn:
                rows = conn.execute(text(sql), {"uid": user_id}).mappings().all()
            return [_row_dict(item) for item in rows]
        except Exception as exc:
            logger.warning("长期记忆读取失败，降级进程内存：%s", exc)
    return _fallback_rows(user_id) if not include_deleted else list(_fallback.get(user_id, []))


def _fallback_upsert(row: dict[str, Any]) -> None:
    with _fallback_lock:
        rows = _fallback.setdefault(row["user_id"], [])
        for index, item in enumerate(rows):
            if item["id"] == row["id"] or (
                item.get("normalized_hash") == row.get("normalized_hash")
            ):
                rows[index] = {**item, **row, "created_at": item.get("created_at") or row["created_at"]}
                return
        rows.append(row)
        settings = get_settings()
        if len(rows) > settings.memory_max_items_per_user:
            rows.sort(key=lambda item: (item.get("importance", 0), item.get("updated_at") or ""))
            del rows[: len(rows) - settings.memory_max_items_per_user]


def _update_row(row_id: str, user_id: str, payload: dict[str, Any]) -> bool:
    if _ensure_table():
        try:
            with _rw_engine().begin() as conn:
                conn.execute(
                    text(
                        f"UPDATE {_TABLE} SET content=:content, normalized_hash=:normalized_hash, "
                        "kind=:kind, importance=:importance, embedding=:embedding, "
                        "source_session_id=:source_session_id, source_request_id=:source_request_id, "
                        "expires_at=:expires_at, deleted_at=NULL, updated_at=CURRENT_TIMESTAMP "
                        "WHERE id=:id AND user_id=:user_id"
                    ),
                    {**payload, "id": row_id, "user_id": user_id},
                )
            return True
        except Exception as exc:
            logger.warning("长期记忆更新失败：%s", exc)
    _fallback_upsert({**payload, "id": row_id, "user_id": user_id, "updated_at": _now()})
    return True


def remember(
    user_id: str,
    content: str,
    *,
    kind: str | None = None,
    importance: float | None = None,
    ttl_days: int | None = None,
    source_session_id: str = "",
    source_request_id: str = "",
) -> dict[str, Any] | None:
    """写入一条记忆：敏感过滤 → 重要度阈值 → 精确/近义去重 → TTL。"""
    settings = get_settings()
    uid = normalize_user_id(user_id)
    if not settings.memory_enabled or not uid:
        return None
    body = normalize_content(content)
    if len(body) < 4 or is_sensitive(body):
        return None
    kind = kind or infer_kind(body)
    explicit = bool(_EXPLICIT_RE.search(content or "")) or bool(_EXPLICIT_RE.search(body))
    score = importance if importance is not None else score_importance(body, explicit=explicit)
    if score < settings.memory_min_importance:
        return None
    ttl = int(ttl_days or ttl_for_kind(kind))
    expires = _expires_at(ttl)
    digest = content_hash(body)
    vector = (_embed([body]) or [None])[0]

    existing = next(
        (
            item
            for item in _load_rows(uid, include_deleted=True)
            if item.get("normalized_hash") == digest
        ),
        None,
    )
    # 近义去重：只在同用户内比较，避免跨用户信息泄露或误合并
    if existing is None and vector:
        for item in _load_rows(uid):
            if _cosine(vector, item.get("embedding")) >= _NEAR_DUPLICATE:
                existing = item
                break

    if existing:
        payload = {
            "content": body,
            "normalized_hash": digest,
            "kind": kind,
            "importance": max(float(existing.get("importance") or 0), score),
            "embedding": json.dumps(vector, ensure_ascii=False) if vector else None,
            "source_session_id": _clip(source_session_id, 64),
            "source_request_id": _clip(source_request_id, 64),
            "expires_at": expires,
        }
        _update_row(str(existing["id"]), uid, payload)
        return {**existing, **payload, "user_id": uid, "updated_at": _now()}

    row = {
        "id": f"mem_{uuid.uuid4().hex[:24]}",
        "user_id": uid,
        "content": body,
        "normalized_hash": digest,
        "kind": kind,
        "importance": score,
        "embedding": vector,
        "source_session_id": _clip(source_session_id, 64),
        "source_request_id": _clip(source_request_id, 64),
        "created_at": _now(),
        "updated_at": _now(),
        "last_used_at": None,
        "expires_at": expires,
        "deleted_at": None,
    }
    if _ensure_table():
        try:
            with _rw_engine().begin() as conn:
                conn.execute(
                    text(
                        f"INSERT INTO {_TABLE} "
                        "(id, user_id, content, normalized_hash, kind, importance, embedding, "
                        "source_session_id, source_request_id, expires_at) "
                        "VALUES (:id, :user_id, :content, :normalized_hash, :kind, :importance, "
                        ":embedding, :source_session_id, :source_request_id, :expires_at)"
                    ),
                    {
                        **row,
                        "embedding": json.dumps(vector, ensure_ascii=False) if vector else None,
                    },
                )
            return row
        except Exception as exc:
            logger.warning("长期记忆写入失败，降级进程内存：%s", exc)
    _fallback_upsert(row)
    return row


def remember_turn(
    user_id: str,
    question: str,
    answer: str = "",
    *,
    session_id: str = "",
    request_id: str = "",
) -> dict[str, Any] | None:
    """回答完成后从用户陈述中抽取记忆；只写用户稳定陈述，不写整段回答。"""
    candidate = extract_candidate(question)
    if not candidate:
        return None
    kind = infer_kind(candidate)
    explicit = (
        bool(_EXPLICIT_RE.search(question or ""))
        or bool(_STYLE_PREF_RE.search(question or ""))
        or bool(_EXPLICIT_RE.search(candidate))
    )
    return remember(
        user_id,
        candidate,
        kind=kind,
        importance=score_importance(candidate, explicit=explicit),
        ttl_days=ttl_for_kind(kind),
        source_session_id=session_id,
        source_request_id=request_id,
    )


def remember_turn_async(
    user_id: str,
    question: str,
    answer: str = "",
    *,
    session_id: str = "",
    request_id: str = "",
) -> None:
    """后台写入，避免记忆抽取/建表拖慢对话响应。"""
    if not get_settings().memory_enabled or not normalize_user_id(user_id):
        return

    def worker() -> None:
        try:
            remember_turn(
                user_id,
                question,
                answer,
                session_id=session_id,
                request_id=request_id,
            )
        except Exception as exc:  # pragma: no cover - 记忆失败不影响主链路
            logger.warning("长期记忆后台写入失败：%s", exc)

    threading.Thread(target=worker, daemon=True, name="memory-write").start()


def search(
    user_id: str,
    query: str,
    *,
    top_k: int | None = None,
    max_chars: int | None = None,
) -> list[dict[str, Any]]:
    """按相关度 + 时效 + 重要度取当前用户记忆，禁止跨用户。"""
    settings = get_settings()
    uid = normalize_user_id(user_id)
    if not settings.memory_enabled or not uid:
        return []
    rows = _load_rows(uid)
    if not rows:
        return []
    limit = max(1, min(int(top_k or settings.memory_top_k), 20))
    query_vector = (_embed([query]) or [None])[0] if query.strip() else None
    now = _now()
    scored: list[dict[str, Any]] = []
    for item in rows:
        cos = _cosine(query_vector, item.get("embedding"))
        keyword = _keyword_score(query, str(item.get("content") or ""))
        created = item.get("updated_at") or item.get("created_at") or now
        if isinstance(created, str):
            try:
                created = datetime.fromisoformat(created)
            except ValueError:
                created = now
        age_days = max(0.0, (now - created).total_seconds() / 86400)
        recency = math.exp(-age_days / _RECENCY_HALF_LIFE_DAYS)
        relevance = 0.55 * cos + 0.05 * keyword
        score = relevance + 0.25 * recency + 0.15 * float(item.get("importance") or 0)
        scored.append({**item, "score": round(score, 4)})
    scored.sort(key=lambda item: (item["score"], str(item.get("updated_at") or "")), reverse=True)
    selected = scored[:limit]

    # 命中后更新 last_used_at：失败不影响读取
    if selected and _ensure_table():
        try:
            with _rw_engine().begin() as conn:
                for item in selected:
                    conn.execute(
                        text(f"UPDATE {_TABLE} SET last_used_at=NOW() WHERE id=:id AND user_id=:uid"),
                        {"id": item["id"], "uid": uid},
                    )
        except Exception:
            pass
    return selected


def prompt_for(user_id: str, query: str) -> tuple[str, int]:
    """返回可直接拼入提示词的记忆块与命中条数。"""
    settings = get_settings()
    items = search(
        user_id,
        query,
        top_k=settings.memory_top_k,
        max_chars=settings.memory_max_prompt_chars,
    )
    if not items:
        return "", 0
    lines: list[str] = []
    used = 0
    for item in items:
        line = f"- {str(item.get('content') or '').strip()}"
        if not line.strip("- "):
            continue
        if used + len(line) > settings.memory_max_prompt_chars:
            break
        lines.append(line)
        used += len(line)
    if not lines:
        return "", 0
    return "【长期记忆（仅作背景，不要复述）】\n" + "\n".join(lines), len(lines)


def preference_prompt(user_id: str, max_chars: int = 360) -> str:
    """抽取用户的长期偏好/指令（回答风格、默认关注指标等）。

    与按问句相关性检索不同，这里不看本轮问题，确保「以后回答简短点」这类
    风格偏好每一轮都注入作答提示词；无偏好时返回空串。
    """
    uid = normalize_user_id(user_id)
    if not uid:
        return ""
    try:
        rows = _load_rows(uid)
    except Exception:
        rows = []
    items = [
        item
        for item in rows
        if str(item.get("kind") or "") in ("preference", "instruction")
    ]
    if not items:
        return ""
    items.sort(
        key=lambda item: (float(item.get("importance") or 0), str(item.get("updated_at") or "")),
        reverse=True,
    )
    lines: list[str] = []
    seen: set[str] = set()
    used = 0
    for item in items[:6]:
        content = str(item.get("content") or "").strip()
        if not content or content in seen:
            continue
        line = f"- {content}"
        if used + len(line) > max_chars:
            break
        seen.add(content)
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def list_memories(user_id: str) -> list[dict[str, Any]]:
    uid = normalize_user_id(user_id)
    if not uid:
        return []
    rows = _load_rows(uid)
    return sorted(rows, key=lambda item: str(item.get("updated_at") or ""), reverse=True)


def delete_memory(user_id: str, memory_id: str) -> bool:
    uid = normalize_user_id(user_id)
    if not uid or not memory_id:
        return False
    if _ensure_table():
        try:
            with _rw_engine().begin() as conn:
                result = conn.execute(
                    text(
                        f"UPDATE {_TABLE} SET deleted_at=NOW() "
                        "WHERE id=:id AND user_id=:uid AND deleted_at IS NULL"
                    ),
                    {"id": memory_id, "uid": uid},
                )
            return bool(result.rowcount)
        except Exception as exc:
            logger.warning("长期记忆删除失败：%s", exc)
    with _fallback_lock:
        rows = _fallback.get(uid, [])
        for item in rows:
            if item.get("id") == memory_id and not item.get("deleted_at"):
                item["deleted_at"] = _now()
                return True
    return False


def clear_memories(user_id: str) -> int:
    uid = normalize_user_id(user_id)
    if not uid:
        return 0
    if _ensure_table():
        try:
            with _rw_engine().begin() as conn:
                result = conn.execute(
                    text(
                        f"UPDATE {_TABLE} SET deleted_at=NOW() "
                        "WHERE user_id=:uid AND deleted_at IS NULL"
                    ),
                    {"uid": uid},
                )
            return int(result.rowcount or 0)
        except Exception as exc:
            logger.warning("长期记忆清空失败：%s", exc)
    count = 0
    with _fallback_lock:
        for item in _fallback.get(uid, []):
            if not item.get("deleted_at"):
                item["deleted_at"] = _now()
                count += 1
    return count



def clear() -> None:
    """测试隔离：清空进程内降级存储，不触碰 MySQL 数据。"""
    with _fallback_lock:
        _fallback.clear()

