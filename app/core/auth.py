"""账号体系：用户名/密码、图形验证码、登录令牌、用户管理。

设计要点：
- 密码用标准库 ``hashlib.scrypt`` 加盐哈希，不引入额外依赖；
- 登录令牌为 HMAC-SHA256 签名的无状态 token，携带 user_id / role / 版本号，
  禁用、改密、删除账号会通过 ``token_version`` 立即让旧令牌失效；
- 图形验证码由服务端生成 SVG，一次性使用，默认 3 分钟有效，防脚本爆破；
- 连续登录失败按用户名计数并临时锁定；
- 所有用户数据（记忆、会话）按认证主体 user_id 隔离，管理员与普通用户
  通过角色区分：管理员可管理用户，普通用户只能访问自己的数据。

存储优先 MySQL ``app_user`` 表；数据库不可用时降级为进程内用户表，保证
本地演示仍可登录。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import string
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import text

from app.config import BASE_DIR, get_settings
from app.core import db

logger = logging.getLogger(__name__)

_TABLE = "app_user"
_ROLES = {"admin", "user"}
_STATUSES = {"active", "disabled"}
_SECRET_FILE = BASE_DIR / "config" / ".auth_secret"

_ensure_lock = threading.Lock()
_ensured = False

_fallback_lock = threading.RLock()
_fallback_users: dict[str, dict[str, Any]] = {}

_captcha_lock = threading.Lock()
_captchas: dict[str, dict[str, Any]] = {}

_fail_lock = threading.Lock()
_fails: dict[str, dict[str, Any]] = {}

_USER_CACHE_LOCK = threading.Lock()
_user_cache: dict[str, tuple[float, "User | None"]] = {}

CAPTCHA_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"

_SECRET: str | None = None


@dataclass
class User:
    id: str
    username: str
    role: str
    status: str
    token_version: int = 1
    created_at: str = ""
    last_login_at: str = ""

    def as_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "username": self.username,
            "role": self.role,
            "status": self.status,
            "created_at": self.created_at,
            "last_login_at": self.last_login_at,
        }


# ---------------------------------------------------------------- 密钥与哈希
def _secret() -> str:
    """令牌签名密钥：优先 env，其次本地文件，最后生成并持久化。"""
    global _SECRET
    if _SECRET:
        return _SECRET
    configured = str(get_settings().auth_secret or "").strip()
    if configured:
        _SECRET = configured
        return _SECRET
    try:
        if _SECRET_FILE.exists():
            stored = _SECRET_FILE.read_text(encoding="utf-8").strip()
            if stored:
                _SECRET = stored
                return _SECRET
        generated = secrets.token_hex(32)
        _SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
        _SECRET_FILE.write_text(generated, encoding="utf-8")
        _SECRET = generated
        return _SECRET
    except Exception:
        _SECRET = secrets.token_hex(32)
        return _SECRET


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32
    )
    return f"scrypt$16384$8$1${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_hex, digest_hex = (stored or "").split("$")
        if scheme != "scrypt":
            return False
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(bytes.fromhex(digest_hex)),
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except Exception:
        return False


def normalize_username(raw: str | None) -> str:
    return (raw or "").strip()[:64]


def validate_password(password: str) -> str:
    """返回错误提示；空串表示通过。只限制长度，不做字符组合要求（纯数字也可）。"""
    if len(password) < 6:
        return "密码至少 6 位"
    if len(password) > 64:
        return "密码不超过 64 位"
    return ""


# ---------------------------------------------------------------- 数据访问
def _ro_engine():
    return db.get_read_engine()


def _rw_engine():
    return db.get_rw_engine()


def _ensure_table() -> bool:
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
                        "id VARCHAR(40) PRIMARY KEY, "
                        "username VARCHAR(64) NOT NULL, "
                        "password_hash VARCHAR(255) NOT NULL, "
                        "role VARCHAR(16) NOT NULL DEFAULT 'user', "
                        "status VARCHAR(16) NOT NULL DEFAULT 'active', "
                        "token_version INT NOT NULL DEFAULT 1, "
                        "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                        "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
                        "ON UPDATE CURRENT_TIMESTAMP, "
                        "last_login_at DATETIME NULL, "
                        "UNIQUE KEY uq_app_user_name (username), "
                        "KEY idx_app_user_role (role))"
                    )
                )
            _ensured = True
        except Exception as exc:
            logger.warning("用户表初始化失败，降级为进程内用户表：%s", exc)
        return _ensured


def _row_to_user(row: Any) -> User:
    item = dict(row)
    return User(
        id=str(item.get("id") or ""),
        username=str(item.get("username") or ""),
        role=str(item.get("role") or "user"),
        status=str(item.get("status") or "active"),
        token_version=int(item.get("token_version") or 1),
        created_at=str(item.get("created_at") or ""),
        last_login_at=str(item.get("last_login_at") or ""),
    )


def _fallback_get(username: str) -> dict[str, Any] | None:
    with _fallback_lock:
        for item in _fallback_users.values():
            if item["username"] == username:
                return dict(item)
    return None


def _fallback_by_id(user_id: str) -> dict[str, Any] | None:
    with _fallback_lock:
        item = _fallback_users.get(user_id)
        return dict(item) if item else None


def _get_raw_by_username(username: str) -> dict[str, Any] | None:
    if _ensure_table():
        try:
            with _ro_engine().connect() as conn:
                row = (
                    conn.execute(
                        text(
                            f"SELECT id, username, password_hash, role, status, token_version, "
                            f"created_at, last_login_at FROM {_TABLE} WHERE username = :name"
                        ),
                        {"name": username},
                    )
                    .mappings()
                    .first()
                )
            if row is not None:
                return dict(row)
            return None
        except Exception as exc:
            logger.warning("用户查询失败，降级进程内存：%s", exc)
    return _fallback_get(username)


def get_user(user_id: str) -> User | None:
    """带 30 秒缓存，避免每个请求都查库；禁用/改密会清理缓存。"""
    now = time.time()
    with _USER_CACHE_LOCK:
        cached = _user_cache.get(user_id)
        if cached and now - cached[0] < 30:
            return cached[1]
    raw = None
    if _ensure_table():
        try:
            with _ro_engine().connect() as conn:
                row = (
                    conn.execute(
                        text(
                            f"SELECT id, username, password_hash, role, status, token_version, "
                            f"created_at, last_login_at FROM {_TABLE} WHERE id = :uid"
                        ),
                        {"uid": user_id},
                    )
                    .mappings()
                    .first()
                )
            raw = dict(row) if row is not None else None
        except Exception:
            raw = None
    if raw is None:
        raw = _fallback_by_id(user_id)
    user = None
    if raw:
        user = User(
            id=str(raw.get("id") or ""),
            username=str(raw.get("username") or ""),
            role=str(raw.get("role") or "user"),
            status=str(raw.get("status") or "active"),
            token_version=int(raw.get("token_version") or 1),
            created_at=str(raw.get("created_at") or ""),
            last_login_at=str(raw.get("last_login_at") or ""),
        )
    with _USER_CACHE_LOCK:
        _user_cache[user_id] = (now, user)
    return user


def _invalidate_cache(user_id: str = "") -> None:
    with _USER_CACHE_LOCK:
        if user_id:
            _user_cache.pop(user_id, None)
        else:
            _user_cache.clear()


def list_users() -> list[User]:
    if _ensure_table():
        try:
            with _ro_engine().connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            f"SELECT id, username, role, status, token_version, created_at, "
                            f"last_login_at FROM {_TABLE} ORDER BY role DESC, created_at"
                        )
                    )
                    .mappings()
                    .all()
                )
            return [_row_to_user(item) for item in rows]
        except Exception as exc:
            logger.warning("用户列表查询失败，降级进程内存：%s", exc)
    with _fallback_lock:
        return [User(**{k: v for k, v in item.items() if k in User.__dataclass_fields__})
                for item in _fallback_users.values()]


def count_users() -> int:
    return len(list_users())


def _insert_user(username: str, password_hash: str, role: str) -> User:
    user = User(
        id=f"u_{secrets.token_hex(12)}",
        username=username,
        role=role if role in _ROLES else "user",
        status="active",
        token_version=1,
        created_at=datetime.now().isoformat(timespec="seconds"),
    )
    if _ensure_table():
        try:
            with _rw_engine().begin() as conn:
                conn.execute(
                    text(
                        f"INSERT INTO {_TABLE} (id, username, password_hash, role, status) "
                        "VALUES (:id, :username, :password_hash, :role, 'active')"
                    ),
                    {"id": user.id, "username": username, "password_hash": password_hash, "role": user.role},
                )
            _invalidate_cache()
            return user
        except Exception as exc:
            logger.warning("用户写入失败，降级进程内存：%s", exc)
    with _fallback_lock:
        _fallback_users[user.id] = {
            **user.as_public(),
            "password_hash": password_hash,
            "token_version": 1,
        }
    return user


def create_user(username: str, password: str, role: str = "user") -> User:
    name = normalize_username(username)
    if not name:
        raise ValueError("用户名不能为空")
    if any(ch.isspace() for ch in name):
        raise ValueError("用户名不能包含空格")
    message = validate_password(password)
    if message:
        raise ValueError(message)
    if role not in _ROLES:
        raise ValueError("角色只支持 admin / user")
    if _get_raw_by_username(name) is not None:
        raise ValueError("用户名已存在")
    return _insert_user(name, hash_password(password), role)


def bootstrap_admin() -> User | None:
    """空库时创建初始管理员，账号密码来自 env（默认 admin / admin123456）。"""
    if not get_settings().auth_enabled:
        return None
    if count_users() > 0:
        return None
    username = normalize_username(get_settings().auth_bootstrap_admin) or "admin"
    password = str(get_settings().auth_bootstrap_password or "admin123456")
    if validate_password(password):
        password = "admin123456"
    user = _insert_user(username, hash_password(password), "admin")
    logger.warning(
        "已创建初始管理员：%s；请立即在用户管理中修改密码", user.username
    )
    return user


def update_user(
    user_id: str,
    *,
    role: str | None = None,
    status: str | None = None,
    password: str | None = None,
) -> User | None:
    current = get_user(user_id)
    if current is None:
        return None
    sets: list[str] = []
    params: dict[str, Any] = {"uid": user_id}
    if role is not None:
        if role not in _ROLES:
            raise ValueError("角色只支持 admin / user")
        sets.append("role = :role")
        params["role"] = role
    if status is not None:
        if status not in _STATUSES:
            raise ValueError("状态只支持 active / disabled")
        sets.append("status = :status")
        params["status"] = status
    if password is not None and password != "":
        message = validate_password(password)
        if message:
            raise ValueError(message)
        sets.append("password_hash = :password_hash")
        params["password_hash"] = hash_password(password)
    if not sets:
        return current
    # 任何资料变更都提升令牌版本：旧 token 立即失效
    sets.append("token_version = token_version + 1")
    if _ensure_table():
        try:
            with _rw_engine().begin() as conn:
                result = conn.execute(
                    text(f"UPDATE {_TABLE} SET {', '.join(sets)} WHERE id = :uid"), params
                )
            if not result.rowcount:
                return None
            _invalidate_cache(user_id)
            refreshed = get_user(user_id)
            # 改密后让当前会话重新登录，符合安全预期
            if password:
                revoke_issued(user_id)
            return refreshed
        except Exception as exc:
            logger.warning("用户更新失败：%s", exc)
    with _fallback_lock:
        item = _fallback_users.get(user_id)
        if not item:
            return None
        for key in ("role", "status", "password_hash"):
            if key in params:
                item[key] = params[key]
        item["token_version"] = int(item.get("token_version") or 1) + 1
    _invalidate_cache(user_id)
    if password:
        revoke_issued(user_id)
    return get_user(user_id)


def delete_user(user_id: str) -> bool:
    current = get_user(user_id)
    if current is None:
        return False
    admins = [item for item in list_users() if item.role == "admin" and item.status == "active"]
    if current.role == "admin" and len(admins) <= 1:
        raise ValueError("至少保留一个管理员账号")
    if _ensure_table():
        try:
            with _rw_engine().begin() as conn:
                result = conn.execute(
                    text(f"DELETE FROM {_TABLE} WHERE id = :uid"), {"uid": user_id}
                )
            _invalidate_cache(user_id)
            revoke_issued(user_id)
            return bool(result.rowcount)
        except Exception as exc:
            logger.warning("用户删除失败：%s", exc)
    with _fallback_lock:
        _fallback_users.pop(user_id, None)
    revoke_issued(user_id)
    return True


def mark_login(user_id: str) -> None:
    if _ensure_table():
        try:
            with _rw_engine().begin() as conn:
                conn.execute(
                    text(f"UPDATE {_TABLE} SET last_login_at = NOW() WHERE id = :uid"),
                    {"uid": user_id},
                )
            return
        except Exception:
            pass
    with _fallback_lock:
        item = _fallback_users.get(user_id)
        if item:
            item["last_login_at"] = datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------- 令牌
def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64(raw: str) -> bytes:
    padding = "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode(raw + padding)


def issue_token(user: User) -> str:
    payload = {
        "sub": user.id,
        "role": user.role,
        "tv": user.token_version,
        "exp": int(time.time()) + max(1, get_settings().auth_token_ttl_hours) * 3600,
    }
    body = _b64(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = _b64(hmac.new(_secret().encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    return f"v1.{body}.{sig}"


def decode_token(token: str | None) -> dict[str, Any] | None:
    try:
        version, body, sig = (token or "").strip().split(".")
        if version != "v1":
            return None
        expected = _b64(
            hmac.new(_secret().encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(sig, expected):
            return None
        payload = json.loads(_unb64(body).decode("utf-8"))
        if int(payload.get("exp") or 0) <= int(time.time()):
            return None
        return payload
    except Exception:
        return None


def user_from_token(token: str | None) -> User | None:
    payload = decode_token(token)
    if not payload:
        return None
    user = get_user(str(payload.get("sub") or ""))
    if user is None or user.status != "active":
        return None
    if int(payload.get("tv") or 0) != user.token_version:
        return None
    if str(payload.get("role") or "") != user.role:
        # 角色变更后旧令牌同样失效
        return None
    return user


def revoke_issued(user_id: str) -> None:
    """令牌版本已在库中提升；这里让缓存立刻失效。"""
    _invalidate_cache(user_id)


# ---------------------------------------------------------------- 登录失败限制
def _fail_state(username: str) -> dict[str, Any]:
    with _fail_lock:
        return _fails.setdefault(username, {"count": 0, "locked_until": 0.0})


def locked_remaining(username: str) -> int:
    state = _fail_state(username)
    remaining = int(state["locked_until"] - time.time())
    return max(0, remaining)


def register_failure(username: str) -> None:
    state = _fail_state(username)
    with _fail_lock:
        state["count"] = int(state["count"]) + 1
        limit = max(1, get_settings().auth_max_login_fail)
        if state["count"] >= limit:
            state["count"] = 0
            state["locked_until"] = time.time() + max(1, get_settings().auth_lock_minutes) * 60


def reset_failures(username: str) -> None:
    with _fail_lock:
        _fails.pop(username, None)


# ---------------------------------------------------------------- 验证码
def _noise_lines() -> str:
    parts = []
    for _ in range(3):
        y1 = secrets.randbelow(34) + 5
        y2 = secrets.randbelow(34) + 5
        c1 = y1 + secrets.randbelow(12) - 6
        c2 = y2 + secrets.randbelow(12) - 6
        parts.append(
            f'<path d="M4 {y1} C 32 {c1}, 80 {c2}, 116 {y2}" '
            'stroke="#9aa4b2" stroke-width="1" fill="none" opacity="0.55"/>'
        )
    return "".join(parts)


def create_captcha() -> dict[str, str]:
    settings = get_settings()
    code = "".join(secrets.choice(CAPTCHA_CHARS) for _ in range(4))
    captcha_id = secrets.token_hex(16)
    ttl = max(30, settings.auth_captcha_ttl_sec)
    expiry = time.time() + ttl
    with _captcha_lock:
        # 顺手清理过期项，避免内存堆积
        for key in [k for k, v in _captchas.items() if v["expires"] < time.time()]:
            _captchas.pop(key, None)
        _captchas[captcha_id] = {"code": code, "expires": expiry, "used": False}

    chars = []
    for index, char in enumerate(code):
        x = 16 + index * 26 + secrets.randbelow(4)
        y = 27 + secrets.randbelow(6)
        rotate = secrets.randbelow(36) - 18
        color = secrets.choice(["#3b82f6", "#0ea5e9", "#14b8a6", "#8b5cf6", "#f97316"])
        chars.append(
            f'<text x="{x}" y="{y}" fill="{color}" font-size="26" font-family="Consolas, monospace" '
            f'font-weight="700" transform="rotate({rotate} {x} {y})">{char}</text>'
        )
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="44" viewBox="0 0 120 44">'
        '<rect width="120" height="44" rx="8" fill="#f3f6fb"/>'
        f"{_noise_lines()}"
        f'<g>{"".join(chars)}</g>'
        "</svg>"
    )
    return {"captcha_id": captcha_id, "svg": svg, "expires_in": str(ttl)}


def verify_captcha(captcha_id: str, code: str) -> bool:
    """一次性校验：无论成功失败都作废，防止重放。"""
    clean_id = (captcha_id or "").strip()
    clean_code = (code or "").strip().upper()
    if not clean_id or not clean_code:
        return False
    with _captcha_lock:
        item = _captchas.get(clean_id)
        if not item:
            return False
        _captchas.pop(clean_id, None)
    if item["used"] or item["expires"] < time.time():
        return False
    return hmac.compare_digest(item["code"], clean_code)


# ---------------------------------------------------------------- 登录
def login(username: str, password: str, captcha_id: str, captcha_code: str) -> tuple[User, str]:
    """返回用户与令牌；失败抛 ValueError，消息不含账号是否存在等敏感信息。"""
    name = normalize_username(username)
    remaining = locked_remaining(name) if name else 0
    if remaining > 0:
        raise ValueError(f"尝试过多，请 {max(1, remaining // 60 + 1)} 分钟后再试")
    if not verify_captcha(captcha_id, captcha_code):
        raise ValueError("验证码不正确或已过期")
    raw = _get_raw_by_username(name) if name else None
    if not raw:
        register_failure(name)
        raise ValueError("用户名或密码不正确")
    if raw.get("status") != "active":
        raise ValueError("账号已停用，请联系管理员")
    if not verify_password(password or "", str(raw.get("password_hash") or "")):
        register_failure(name)
        raise ValueError("用户名或密码不正确")
    reset_failures(name)
    user = User(
        id=str(raw["id"]),
        username=str(raw["username"]),
        role=str(raw.get("role") or "user"),
        status=str(raw.get("status") or "active"),
        token_version=int(raw.get("token_version") or 1),
    )
    mark_login(user.id)
    _invalidate_cache(user.id)
    refreshed = get_user(user.id) or user
    return refreshed, issue_token(refreshed)


def clear() -> None:
    """测试隔离：只清理进程内降级数据与缓存。"""
    with _fallback_lock:
        _fallback_users.clear()
    with _captcha_lock:
        _captchas.clear()
    with _fail_lock:
        _fails.clear()
    _invalidate_cache()
