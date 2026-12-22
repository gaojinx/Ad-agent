"""报告/会话分享链接：把会话轮次固化为只读快照，生成免登录只读链接。

存储使用 JSON 文件 config/shares.json（单机/小团队规模足够），记录包含：
token（随机不可枚举）、owner_id、标题、快照 turns、创建/过期时间、撤销标记、
访问次数、可选访问密码（仅存哈希）与最近访问记录。
公开访问只返回标题与快照内容，不暴露账号、内部会话 id 等敏感信息。
过期超过保留期的记录会自动清理，避免文件无限增长。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import secrets
import threading
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parents[2]
SHARES_FILE = BASE_DIR / "config" / "shares.json"
MAX_SHARES = 500
MAX_ACCESS_LOG = 30
# 过期/撤销后保留多久再自动清理（期间创建人仍可在分享管理里看到「已失效」记录）
CLEANUP_GRACE_DAYS = 7
_LOCK = threading.Lock()


class ShareError(Exception):
    """分享链接业务错误（携带 HTTP 友好的中文原因）。"""


class SharePasswordRequired(ShareError):
    """分享链接设置了访问密码，但本次请求未提供。"""


class SharePasswordInvalid(ShareError):
    """分享链接访问密码不正确。"""


def _load() -> list[dict[str, Any]]:
    try:
        raw = json.loads(SHARES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(raw, dict):
        raw = raw.get("items")
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def _save(items: list[dict[str, Any]]) -> None:
    SHARES_FILE.parent.mkdir(parents=True, exist_ok=True)
    # 只保留最近 MAX_SHARES 条（按创建时间倒序）
    trimmed = sorted(items, key=lambda x: str(x.get("created_at") or ""), reverse=True)[:MAX_SHARES]
    tmp = SHARES_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"items": trimmed}, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(SHARES_FILE)


def _parse_iso(value: Any) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _is_expired(record: dict[str, Any], now: dt.datetime | None = None) -> bool:
    now = now or dt.datetime.now()
    expires = _parse_iso(record.get("expires_at"))
    return bool(expires and expires <= now)


def _hash_password(token: str, password: str) -> str:
    """密码哈希：以 token 作为盐 + scrypt 慢哈希，避免同密码跨链接可比对与离线爆破。"""
    salt = hashlib.sha256(token.encode("utf-8")).digest()[:16]
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32
    )
    return f"scrypt$16384$8$1${digest.hex()}"


def _verify_password(token: str, password: str, stored: str) -> bool:
    """校验分享密码；兼容旧版 sha256(token:password) 哈希，验证通过后可平滑升级。"""
    if stored.startswith("scrypt$"):
        parts = stored.split("$")
        if len(parts) != 5:
            return False
        try:
            n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
            digest = hashlib.scrypt(
                password.encode("utf-8"),
                salt=hashlib.sha256(token.encode("utf-8")).digest()[:16],
                n=n,
                r=r,
                p=p,
                dklen=32,
            )
        except (ValueError, TypeError):
            return False
        return hmac.compare_digest(digest.hex(), parts[4])
    legacy = hashlib.sha256(f"{token}:{password}".encode("utf-8")).hexdigest()
    return hmac.compare_digest(legacy, stored)


def _cleanup_items(items: list[dict[str, Any]], now: dt.datetime | None = None) -> tuple[list[dict[str, Any]], int]:
    """移除过期/撤销超过保留期的记录，返回 (保留项, 清理数)。"""
    now = now or dt.datetime.now()
    cutoff = now - dt.timedelta(days=CLEANUP_GRACE_DAYS)
    kept: list[dict[str, Any]] = []
    removed = 0
    for item in items:
        expires = _parse_iso(item.get("expires_at"))
        revoked_at = _parse_iso(item.get("revoked_at"))
        expired_long = bool(expires and expires <= cutoff)
        revoked_long = bool(item.get("revoked") and revoked_at and revoked_at <= cutoff)
        # 旧数据没有 revoked_at：按创建时间兜底判断是否已远超保留期
        legacy_revoked_long = False
        if item.get("revoked") and not revoked_at:
            created = _parse_iso(item.get("created_at"))
            legacy_revoked_long = bool(created and created <= cutoff)
        if expired_long or revoked_long or legacy_revoked_long:
            removed += 1
            continue
        kept.append(item)
    return kept, removed


def cleanup_expired(now: dt.datetime | None = None) -> int:
    """主动清理过期/撤销已久的分享记录，返回清理条数。"""
    with _LOCK:
        items = _load()
        kept, removed = _cleanup_items(items, now)
        if removed:
            _save(kept)
        return removed


def _snapshot_turn(turn: dict[str, Any]) -> dict[str, Any]:
    return {
        "seq": turn.get("seq"),
        "question": str(turn.get("question") or ""),
        "answer": str(turn.get("answer") or ""),
        "created_at": str(turn.get("created_at") or ""),
    }


def create_share(
    *,
    owner_id: str,
    owner_name: str,
    session_id: str,
    title: str,
    turns: list[dict[str, Any]],
    expires_days: int = 7,
    password: str = "",
) -> dict[str, Any]:
    """创建只读分享快照；expires_days 范围 1~30，password 选填（1~32 位）。"""
    if not turns:
        raise ShareError("该会话还没有可分享的对话内容")
    days = max(1, min(int(expires_days or 7), 30))
    secret = (password or "").strip()[:32]
    now = dt.datetime.now()
    token = secrets.token_urlsafe(18)
    record: dict[str, Any] = {
        "token": token,
        "owner_id": owner_id,
        "owner_name": owner_name,
        "session_id": session_id,
        "title": (title or "投放分析报告").strip()[:120],
        "turns": [_snapshot_turn(turn) for turn in turns[:100]],
        "created_at": now.isoformat(timespec="seconds"),
        "expires_at": (now + dt.timedelta(days=days)).isoformat(timespec="seconds"),
        "revoked": False,
        "views": 0,
        "access_log": [],
    }
    if secret:
        record["password_hash"] = _hash_password(token, secret)
    with _LOCK:
        items, _ = _cleanup_items(_load(), now)
        items.append(record)
        _save(items)
    return _meta(record)


def _meta(record: dict[str, Any]) -> dict[str, Any]:
    logs = record.get("access_log") if isinstance(record.get("access_log"), list) else []
    clean_logs = [
        {
            "at": str(item.get("at") or ""),
            "ip": str(item.get("ip") or ""),
            "ua": str(item.get("ua") or ""),
        }
        for item in logs[:MAX_ACCESS_LOG]
        if isinstance(item, dict)
    ]
    return {
        "token": record["token"],
        "title": record.get("title") or "",
        "owner_name": record.get("owner_name") or "",
        "session_id": record.get("session_id") or "",
        "created_at": record.get("created_at") or "",
        "expires_at": record.get("expires_at") or "",
        "revoked": bool(record.get("revoked")),
        "revoked_at": record.get("revoked_at") or "",
        "views": int(record.get("views") or 0),
        "expired": _is_expired(record) or bool(record.get("revoked")),
        "turn_count": len(record.get("turns") or []),
        "path": f"/share/{record['token']}",
        "protected": bool(record.get("password_hash")),
        "last_viewed_at": record.get("last_viewed_at") or "",
        "access_log": clean_logs,
    }


def list_shares(
    owner_id: str, *, is_admin: bool = False, owner_ids: set[str] | None = None
) -> list[dict[str, Any]]:
    with _LOCK:
        items = _load()
        kept, removed = _cleanup_items(items)
        if removed:
            _save(kept)
            items = kept
    visible = [
        item
        for item in items
        if is_admin
        or item.get("owner_id") == owner_id
        or (owner_ids is not None and item.get("owner_id") in owner_ids)
    ]
    visible.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    return [_meta(item) for item in visible]


def revoke_share(
    token: str,
    *,
    owner_id: str,
    is_admin: bool = False,
    allowed_owner_ids: set[str] | None = None,
) -> bool:
    with _LOCK:
        items = _load()
        found = False
        for item in items:
            if item.get("token") != token:
                continue
            allowed = (
                is_admin
                or item.get("owner_id") == owner_id
                or (
                    allowed_owner_ids is not None
                    and item.get("owner_id") in allowed_owner_ids
                )
            )
            if not allowed:
                raise ShareError("无权撤销该分享链接")
            item["revoked"] = True
            item.setdefault("revoked_at", dt.datetime.now().isoformat(timespec="seconds"))
            found = True
        if found:
            _save(items)
        return found


def get_public_share(
    token: str,
    *,
    touch: bool = True,
    password: str = "",
    ip: str = "",
    user_agent: str = "",
) -> dict[str, Any]:
    """公开读取分享快照；失效/过期/撤销/密码校验失败抛 ShareError 子类。

    scrypt 校验在锁外执行：公开匿名端点打错密码也会各花几十毫秒 CPU，
    放在全局锁内会把所有分享的读/建/撤一起拖住。
    """
    clean = (token or "").strip()
    if not clean or len(clean) > 128:
        raise ShareError("分享链接不存在")
    presented = (password or "").strip()
    with _LOCK:
        items = _load()
        record = next((item for item in items if item.get("token") == clean), None)
        if record is None:
            raise ShareError("分享链接不存在或已被删除")
        if record.get("revoked"):
            raise ShareError("分享链接已被撤销")
        if _is_expired(record):
            raise ShareError("分享链接已过期，请联系分享人重新生成")
        stored_hash = str(record.get("password_hash") or "")
    if stored_hash:
        if not presented:
            raise SharePasswordRequired("该分享链接已设置访问密码，请输入后查看")
        if not _verify_password(clean, presented, stored_hash):
            raise SharePasswordInvalid("访问密码错误，请重新输入")
    if touch:
        upgraded_hash = ""
        if stored_hash and not stored_hash.startswith("scrypt$"):
            # 旧版弱哈希验证通过后顺带升级为 scrypt
            upgraded_hash = _hash_password(clean, presented)
        with _LOCK:
            items = _load()
            record = next((item for item in items if item.get("token") == clean), None)
            if record is None or record.get("revoked") or _is_expired(record):
                raise ShareError("分享链接不存在或已失效")
            if upgraded_hash:
                record["password_hash"] = upgraded_hash
            now = dt.datetime.now()
            record["views"] = int(record.get("views") or 0) + 1
            record["last_viewed_at"] = now.isoformat(timespec="seconds")
            logs = record.get("access_log") if isinstance(record.get("access_log"), list) else []
            logs.insert(
                0,
                {
                    "at": record["last_viewed_at"],
                    "ip": str(ip or "")[:64],
                    "ua": str(user_agent or "")[:160],
                },
            )
            record["access_log"] = logs[:MAX_ACCESS_LOG]
            _save(items)
    return {
        "title": record.get("title") or "投放分析报告",
        "created_at": record.get("created_at") or "",
        "expires_at": record.get("expires_at") or "",
        "views": int(record.get("views") or 0),
        "turns": [
            {
                "seq": turn.get("seq"),
                "question": turn.get("question") or "",
                "answer": turn.get("answer") or "",
                "created_at": turn.get("created_at") or "",
            }
            for turn in (record.get("turns") or [])
        ],
    }
