"""账号体系：用户名/密码、图形验证码、登录令牌、用户管理。

设计要点：
- 密码用标准库 ``hashlib.scrypt`` 加盐哈希，不引入额外依赖；
- 登录令牌为 HMAC-SHA256 签名的无状态 token，携带 user_id / role / 版本号，
  禁用、改密、删除账号会通过 ``token_version`` 立即让旧令牌失效；
- 图形验证码由服务端生成 SVG，一次性使用，默认 3 分钟有效，防脚本爆破；
- 连续登录失败按用户名计数并临时锁定；
- 所有用户数据（记忆、会话）按认证主体 user_id 隔离；
- 三种角色：``super_admin``（超级管理员）/ ``admin``（管理员）/ ``user``（普通用户）。
  管理类功能（系统设置、数据管理等）由管理员及以上使用；用户管理与积分分配
  仅超级管理员可用；普通用户只能访问自己的数据；
- 支持自助注册：注册即普通用户，由积分模块赠送 10 积分；
- 历史上只有 admin 一种管理员，升级后首次启动自动把旧 admin 迁移为 super_admin。

存储优先 MySQL ``app_user`` 表；数据库不可用时降级为进程内用户表，保证
本地演示仍可登录。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text

from app.config import BASE_DIR, get_settings
from app.core import db, mfa

logger = logging.getLogger(__name__)

_TABLE = "app_user"
_META_TABLE = "app_auth_meta"
_ORG_TABLE = "app_org"
DEFAULT_ORG_ID = "default"
_DEFAULT_ORG_NAME = "默认组织"
ROLE_SUPER_ADMIN = "super_admin"
ROLE_ADMIN = "admin"
ROLE_USER = "user"
_ROLES = {ROLE_SUPER_ADMIN, ROLE_ADMIN, ROLE_USER}
# 管理类功能（设置、数据管理、脚本通道等）对管理员与超级管理员开放
ADMIN_ROLES = {ROLE_SUPER_ADMIN, ROLE_ADMIN}
_STATUSES = {"active", "disabled"}
_SECRET_FILE = BASE_DIR / "config" / ".auth_secret"

_secret_lock = threading.Lock()
_ensure_lock = threading.Lock()
_ensured = False
_fallback_role_migrated = False

_fallback_lock = threading.RLock()
_fallback_users: dict[str, dict[str, Any]] = {}

_captcha_lock = threading.Lock()
_captchas: dict[str, dict[str, Any]] = {}

_fail_lock = threading.Lock()
_fails: dict[str, dict[str, Any]] = {}

_USER_CACHE_LOCK = threading.Lock()
_user_cache: dict[str, tuple[float, "User | None"]] = {}
_USER_CACHE_TTL_SEC = 30
_USER_CACHE_KEY_PREFIX = "ad:auth:user:"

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
    must_change_password: bool = False
    org_id: str = DEFAULT_ORG_ID
    mfa_enabled: bool = False

    def as_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "username": self.username,
            "role": self.role,
            "status": self.status,
            "created_at": self.created_at,
            "last_login_at": self.last_login_at,
            "must_change_password": self.must_change_password,
            "org_id": self.org_id,
            "mfa_enabled": self.mfa_enabled,
        }


# 初始超级管理员若仍在使用这些内置弱口令，标记为“必须改密”（中间件按设置强制拦截）
_WEAK_BOOTSTRAP_PASSWORDS = ("admin123456", "admin", "123456", "password")


def is_admin_role(role: str | None) -> bool:
    """管理员及以上（admin / super_admin）。"""
    return str(role or "") in ADMIN_ROLES


def is_super_admin(role: str | None) -> bool:
    return str(role or "") == ROLE_SUPER_ADMIN


# ---------------------------------------------------------------- 密钥与哈希
def _acquire_secret_file_lock(timeout_sec: float = 10.0) -> Any | None:
    """跨进程互斥锁文件（O_EXCL 创建；超过时限视为残留锁强制接管）。"""
    lock_path = _SECRET_FILE.with_suffix(".lock")
    deadline = time.time() + max(1.0, timeout_sec)
    while True:
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(lock_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            return os.fdopen(fd, "w", encoding="utf-8")
        except FileExistsError:
            try:
                stale = time.time() - lock_path.stat().st_mtime > max(1.0, timeout_sec)
            except OSError:
                stale = True
            if stale or time.time() >= deadline:
                # 持锁进程崩溃留下的残留锁：接管（先删再重建，仍有极小竞争窗口但远好于永久卡死）
                try:
                    lock_path.unlink()
                except OSError:
                    pass
                continue
            time.sleep(0.02)
        except OSError:
            return None


def _write_secret_atomic(value: str) -> None:
    """临时文件 + os.replace 原子落盘，读方永远不会看到半个密钥。"""
    _SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _SECRET_FILE.with_name(f"{_SECRET_FILE.name}.{os.getpid()}.tmp")
    tmp.write_text(value, encoding="utf-8")
    os.replace(tmp, _SECRET_FILE)


def _read_secret_file(wait_sec: float = 2.0) -> str:
    """读取密钥文件；刚创建还没写满时短暂等待，避免把空文件当终态。"""
    deadline = time.time() + max(0.1, wait_sec)
    while True:
        try:
            stored = _SECRET_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            stored = ""
        if stored:
            return stored
        if time.time() >= deadline:
            return ""


def _secret() -> str:
    """令牌签名密钥：优先 env，其次本地文件，最后生成并持久化。

    进程内加 _secret_lock，进程间用锁文件互斥 + 原子替换写入：
    多 worker 并发首次启动只会落一份密钥，不会出现各进程密钥不一致。
    """
    global _SECRET
    if _SECRET:
        return _SECRET
    configured = str(get_settings().auth_secret or "").strip()
    if configured:
        _SECRET = configured
        return _SECRET
    with _secret_lock:
        if _SECRET:
            return _SECRET
        lock_handle = None
        try:
            lock_handle = _acquire_secret_file_lock()
            stored = _read_secret_file()
            if not stored:
                stored = secrets.token_hex(32)
                _write_secret_atomic(stored)
            _SECRET = stored
            return _SECRET
        except Exception:
            # 文件系统不可用：进程内仍需可用（重启后令牌会失效，属可接受的降级）
            _SECRET = secrets.token_hex(32)
            return _SECRET
        finally:
            if lock_handle is not None:
                try:
                    lock_handle.close()
                    _SECRET_FILE.with_suffix(".lock").unlink(missing_ok=True)
                except OSError:
                    pass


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
    """返回错误提示；空串表示通过。

    默认只限制长度（6~64 位，纯数字也可）；通过 AUTH_PASSWORD_MIN_LENGTH 与
    AUTH_PASSWORD_REQUIRE_COMPLEXITY 可按部署要求收紧。
    """
    settings = get_settings()
    min_len = max(6, int(getattr(settings, "auth_password_min_length", 6) or 6))
    if len(password) < min_len:
        return f"密码至少 {min_len} 位"
    if len(password) > 64:
        return "密码不超过 64 位"
    if getattr(settings, "auth_password_require_complexity", False):
        has_letter = any(ch.isalpha() for ch in password)
        has_digit = any(ch.isdigit() for ch in password)
        if not (has_letter and has_digit):
            return "密码需同时包含字母和数字"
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
                        "must_change_password TINYINT(1) NOT NULL DEFAULT 0, "
                        "org_id VARCHAR(40) NOT NULL DEFAULT 'default', "
                        "mfa_secret VARCHAR(64) NOT NULL DEFAULT '', "
                        "mfa_enabled TINYINT(1) NOT NULL DEFAULT 0, "
                        "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                        "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
                        "ON UPDATE CURRENT_TIMESTAMP, "
                        "last_login_at DATETIME NULL, "
                        "UNIQUE KEY uq_app_user_name (username), "
                        "KEY idx_app_user_role (role))"
                    )
                )
                conn.execute(
                    text(
                        f"CREATE TABLE IF NOT EXISTS {_META_TABLE} ("
                        "name VARCHAR(64) PRIMARY KEY, "
                        "applied_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)"
                    )
                )
                conn.execute(
                    text(
                        f"CREATE TABLE IF NOT EXISTS {_ORG_TABLE} ("
                        "id VARCHAR(40) PRIMARY KEY, "
                        "name VARCHAR(64) NOT NULL, "
                        "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                        "UNIQUE KEY uq_app_org_name (name))"
                    )
                )
                conn.execute(
                    text(
                        f"INSERT IGNORE INTO {_ORG_TABLE} (id, name) VALUES (:id, :name)"
                    ),
                    {"id": DEFAULT_ORG_ID, "name": _DEFAULT_ORG_NAME},
                )
                applied = conn.execute(
                    text(f"SELECT COUNT(*) FROM {_META_TABLE} WHERE name = :name"),
                    {"name": "role_super_admin_v1"},
                ).scalar()
                if not applied:
                    # 旧版本只有 admin 一种管理员：首次升级时全部提升为超级管理员，
                    # 之后新建的 admin 保持为「管理员」，不会被重复提升。
                    conn.execute(
                        text(f"UPDATE {_TABLE} SET role = :super WHERE role = :admin"),
                        {"super": ROLE_SUPER_ADMIN, "admin": ROLE_ADMIN},
                    )
                    conn.execute(
                        text(f"INSERT INTO {_META_TABLE} (name) VALUES (:name)"),
                        {"name": "role_super_admin_v1"},
                    )
            _ensured = True
        except Exception as exc:
            logger.warning("用户表初始化失败，降级为进程内用户表：%s", exc)
            _migrate_fallback_roles()
        if _ensured:
            # 旧表补列（幂等；已存在或权限不足都不影响启动）
            extra_columns = {
                "must_change_password": "TINYINT(1) NOT NULL DEFAULT 0",
                "org_id": "VARCHAR(40) NOT NULL DEFAULT 'default'",
                "mfa_secret": "VARCHAR(64) NOT NULL DEFAULT ''",
                "mfa_enabled": "TINYINT(1) NOT NULL DEFAULT 0",
            }
            try:
                with _rw_engine().begin() as conn:
                    for column, ddl in extra_columns.items():
                        has_column = conn.execute(
                            text(
                                "SELECT COUNT(*) FROM information_schema.COLUMNS "
                                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t "
                                "AND COLUMN_NAME = :col"
                            ),
                            {"t": _TABLE, "col": column},
                        ).scalar()
                        if not has_column:
                            conn.execute(text(f"ALTER TABLE {_TABLE} ADD COLUMN {column} {ddl}"))
                    conn.execute(
                        text(f"INSERT IGNORE INTO {_ORG_TABLE} (id, name) VALUES (:id, :name)"),
                        {"id": DEFAULT_ORG_ID, "name": _DEFAULT_ORG_NAME},
                    )
            except Exception as exc:
                logger.warning("补用户表扩展列失败（可能已存在或权限不足）：%s", exc)
        return _ensured


def _migrate_fallback_roles() -> None:
    """进程内降级用户表的一次性角色迁移（与数据库迁移口径一致）。"""
    global _fallback_role_migrated
    if _fallback_role_migrated:
        return
    _fallback_role_migrated = True
    with _fallback_lock:
        has_super = any(item.get("role") == ROLE_SUPER_ADMIN for item in _fallback_users.values())
        if has_super:
            return
        for item in _fallback_users.values():
            if item.get("role") == ROLE_ADMIN:
                item["role"] = ROLE_SUPER_ADMIN


def _token_version_of(raw: Any) -> int:
    """精确读取 token_version：0 也是合法值（旧表默认 0），不能被 `or 1` 抹成 1，
    否则吊销令牌时的版本号会与库里对不上。"""
    value = dict(raw).get("token_version")
    return int(value) if value is not None else 1


def _row_to_user(row: Any) -> User:
    item = dict(row)
    return User(
        id=str(item.get("id") or ""),
        username=str(item.get("username") or ""),
        role=str(item.get("role") or "user"),
        status=str(item.get("status") or "active"),
        token_version=_token_version_of(item),
        created_at=str(item.get("created_at") or ""),
        last_login_at=str(item.get("last_login_at") or ""),
        must_change_password=bool(item.get("must_change_password")),
        org_id=str(item.get("org_id") or DEFAULT_ORG_ID),
        mfa_enabled=bool(item.get("mfa_enabled")),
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
                            f"must_change_password, org_id, mfa_secret, mfa_enabled, created_at, last_login_at "
                            f"FROM {_TABLE} WHERE username = :name"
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


def _get_raw_by_id(user_id: str) -> dict[str, Any] | None:
    if _ensure_table():
        try:
            with _ro_engine().connect() as conn:
                row = (
                    conn.execute(
                        text(
                            f"SELECT id, username, password_hash, role, status, token_version, "
                            f"must_change_password, org_id, mfa_secret, mfa_enabled, created_at, last_login_at "
                            f"FROM {_TABLE} WHERE id = :uid"
                        ),
                        {"uid": user_id},
                    )
                    .mappings()
                    .first()
                )
            if row is not None:
                return dict(row)
            return None
        except Exception as exc:
            logger.warning("用户查询失败，降级进程内存：%s", exc)
    return _fallback_by_id(user_id)


def _user_cache_key(user_id: str) -> str:
    return f"{_USER_CACHE_KEY_PREFIX}{user_id}"


def _user_to_cache(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "role": user.role,
        "status": user.status,
        "token_version": user.token_version,
        "created_at": user.created_at,
        "last_login_at": user.last_login_at,
        "must_change_password": user.must_change_password,
        "org_id": user.org_id,
        "mfa_enabled": user.mfa_enabled,
    }


def _user_from_cache(data: Any) -> User | None:
    if not isinstance(data, dict) or not data.get("id"):
        return None
    try:
        return User(
            id=str(data.get("id") or ""),
            username=str(data.get("username") or ""),
            role=str(data.get("role") or "user"),
            status=str(data.get("status") or "active"),
            token_version=int(data["token_version"]) if data.get("token_version") is not None else 1,
            created_at=str(data.get("created_at") or ""),
            last_login_at=str(data.get("last_login_at") or ""),
            must_change_password=bool(data.get("must_change_password")),
            org_id=str(data.get("org_id") or DEFAULT_ORG_ID),
            mfa_enabled=bool(data.get("mfa_enabled")),
        )
    except (TypeError, ValueError):
        return None


def get_user(user_id: str) -> User | None:
    """带 30 秒缓存，避免每个请求都查库；禁用/改密会清理缓存。

    配置 Redis 后缓存键存 Redis（跨 worker 共享），变更时由
    ``_invalidate_cache`` 删除对应键，其他 worker 立即失效而不是等本地 TTL。
    """
    now = time.time()
    with _USER_CACHE_LOCK:
        cached = _user_cache.get(user_id)
        if cached and now - cached[0] < _USER_CACHE_TTL_SEC:
            return cached[1]
    from app.core import shared_state

    client = shared_state.get_redis()
    if client is not None:
        try:
            raw_cached = client.get(_user_cache_key(user_id))
            if raw_cached:
                cached_user = _user_from_cache(json.loads(raw_cached))
                if cached_user is not None:
                    with _USER_CACHE_LOCK:
                        _user_cache[user_id] = (now, cached_user)
                    return cached_user
        except Exception as exc:  # noqa: BLE001 - 缓存异常回退查库
            logger.warning("读取用户缓存失败，回退查库：%s", exc)
    raw = None
    if _ensure_table():
        try:
            with _ro_engine().connect() as conn:
                row = (
                    conn.execute(
                        text(
                            f"SELECT id, username, password_hash, role, status, token_version, "
                            f"must_change_password, org_id, mfa_secret, mfa_enabled, created_at, last_login_at "
                            f"FROM {_TABLE} WHERE id = :uid"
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
            token_version=_token_version_of(raw),
            created_at=str(raw.get("created_at") or ""),
            last_login_at=str(raw.get("last_login_at") or ""),
            must_change_password=bool(raw.get("must_change_password")),
            org_id=str(raw.get("org_id") or DEFAULT_ORG_ID),
            mfa_enabled=bool(raw.get("mfa_enabled")),
        )
    with _USER_CACHE_LOCK:
        _user_cache[user_id] = (now, user)
    if user is not None and client is not None:
        try:
            client.set(
                _user_cache_key(user_id),
                json.dumps(_user_to_cache(user), ensure_ascii=False),
                ex=_USER_CACHE_TTL_SEC,
            )
        except Exception as exc:  # noqa: BLE001 - 写缓存失败不影响返回
            logger.warning("写入用户缓存失败：%s", exc)
    return user


def _invalidate_cache(user_id: str = "") -> None:
    with _USER_CACHE_LOCK:
        if user_id:
            _user_cache.pop(user_id, None)
        else:
            _user_cache.clear()
    from app.core import shared_state

    client = shared_state.get_redis()
    if client is None:
        return
    try:
        if user_id:
            client.delete(_user_cache_key(user_id))
            return
        if hasattr(client, "scan_iter"):
            for key in client.scan_iter(match=f"{_USER_CACHE_KEY_PREFIX}*"):
                client.delete(key)
    except Exception as exc:  # noqa: BLE001 - 删除失败由 30 秒 TTL 兜底
        logger.warning("清理用户缓存失败：%s", exc)


def list_users() -> list[User]:
    if _ensure_table():
        try:
            with _ro_engine().connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            f"SELECT id, username, role, status, token_version, must_change_password, "
                            f"org_id, mfa_enabled, created_at, last_login_at "
                            f"FROM {_TABLE} ORDER BY role DESC, created_at"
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


def _insert_user(
    username: str,
    password_hash: str,
    role: str,
    *,
    must_change_password: bool = False,
    org_id: str = DEFAULT_ORG_ID,
) -> User:
    user = User(
        id=f"u_{secrets.token_hex(12)}",
        username=username,
        role=role if role in _ROLES else "user",
        status="active",
        token_version=1,
        created_at=datetime.now().isoformat(timespec="seconds"),
        must_change_password=bool(must_change_password),
        org_id=org_id or DEFAULT_ORG_ID,
    )
    if _ensure_table():
        try:
            with _rw_engine().begin() as conn:
                conn.execute(
                    text(
                        f"INSERT INTO {_TABLE} "
                        "(id, username, password_hash, role, status, token_version, must_change_password, org_id) "
                        "VALUES (:id, :username, :password_hash, :role, 'active', :token_version, :must_change, :org_id)"
                    ),
                    {
                        "id": user.id,
                        "username": username,
                        "password_hash": password_hash,
                        "role": user.role,
                        "token_version": user.token_version,
                        "must_change": 1 if user.must_change_password else 0,
                        "org_id": user.org_id,
                    },
                )
            _invalidate_cache()
            return user
        except Exception as exc:
            logger.warning("用户写入失败，降级进程内存：%s", exc)
    _migrate_fallback_roles()
    with _fallback_lock:
        _fallback_users[user.id] = {
            **user.as_public(),
            "password_hash": password_hash,
            "token_version": 1,
            "must_change_password": bool(must_change_password),
            "org_id": user.org_id,
            "mfa_enabled": False,
            "mfa_secret": "",
        }
    return user


def create_user(
    username: str, password: str, role: str = "user", *, org_id: str = DEFAULT_ORG_ID
) -> User:
    name = normalize_username(username)
    if not name:
        raise ValueError("用户名不能为空")
    if any(ch.isspace() for ch in name):
        raise ValueError("用户名不能包含空格")
    message = validate_password(password)
    if message:
        raise ValueError(message)
    if role not in _ROLES:
        raise ValueError("角色只支持 super_admin / admin / user")
    if _get_raw_by_username(name) is not None:
        raise ValueError("用户名已存在")
    target_org = (org_id or DEFAULT_ORG_ID).strip()
    if get_org(target_org) is None:
        raise ValueError("所属组织不存在")
    return _insert_user(name, hash_password(password), role, org_id=target_org)


def register(
    username: str,
    password: str,
    captcha_id: str,
    captcha_code: str,
    invite_code: str = "",
) -> tuple[User, str]:
    """自助注册：只能注册为普通用户，成功后赠送注册积分并直接签发登录令牌。"""
    settings = get_settings()
    if not getattr(settings, "auth_register_enabled", True):
        raise ValueError("当前未开放注册，请联系管理员")
    expected_invite = str(getattr(settings, "auth_register_invite_code", "") or "").strip()
    if expected_invite and not hmac.compare_digest(str(invite_code or "").strip(), expected_invite):
        raise ValueError("邀请码不正确")
    name = normalize_username(username)
    if not name:
        raise ValueError("用户名不能为空")
    if len(name) < 2:
        raise ValueError("用户名至少 2 个字符")
    if any(ch.isspace() for ch in name):
        raise ValueError("用户名不能包含空格")
    message = validate_password(password)
    if message:
        raise ValueError(message)
    if not verify_captcha(captcha_id, captcha_code):
        raise ValueError("验证码不正确或已过期")
    if _get_raw_by_username(name) is not None:
        raise ValueError("用户名已存在")
    user = _insert_user(name, hash_password(password), ROLE_USER)
    # 注册赠送积分（默认 10 积分 = 100,000 tokens，可通过 AUTH_REGISTER_BONUS_CREDITS 配置）
    try:
        from app.core import credits as credit_store

        bonus = credit_store.register_bonus_credits()
        if bonus > 0:
            credit_store.grant(
                user.id,
                bonus,
                operator_id="system",
                operator_name="系统",
                note=f"新用户注册赠送 {credits_text(bonus)} 积分",
                kind="register",
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("注册赠送积分失败：%s", exc)
    mark_login(user.id)
    _invalidate_cache(user.id)
    refreshed = get_user(user.id) or user
    return refreshed, issue_token(refreshed)


def credits_text(value: float) -> str:
    """积分展示文案：整数不带小数点。"""
    number = float(value or 0)
    return str(int(number)) if number == int(number) else f"{number:g}"


def change_password(user_id: str, old_password: str, new_password: str) -> None:
    """本人修改密码：需校验旧密码；改密后旧令牌全部失效，需要重新登录。"""
    raw = _get_raw_by_id(user_id)
    if raw is None:
        raise ValueError("用户不存在")
    if not verify_password(old_password or "", str(raw.get("password_hash") or "")):
        raise ValueError("原密码不正确")
    message = validate_password(new_password or "")
    if message:
        raise ValueError(message)
    if old_password == new_password:
        raise ValueError("新密码不能与原密码相同")
    updated = update_user(user_id, password=new_password, must_change_password=False)
    if updated is None:
        raise ValueError("用户不存在")


def bootstrap_admin() -> User | None:
    """空库时创建初始超级管理员，账号密码来自 env（默认 admin / admin123456）。"""
    if not get_settings().auth_enabled:
        return None
    if count_users() > 0:
        return None
    username = normalize_username(get_settings().auth_bootstrap_admin) or "admin"
    password = str(get_settings().auth_bootstrap_password or "admin123456")
    if validate_password(password):
        password = "admin123456"
    weak = password in _WEAK_BOOTSTRAP_PASSWORDS
    user = _insert_user(
        username, hash_password(password), ROLE_SUPER_ADMIN, must_change_password=weak
    )
    if weak:
        logger.warning(
            "已创建初始超级管理员：%s（默认口令，需在改密后才能使用业务接口）", user.username
        )
    else:
        logger.warning("已创建初始超级管理员：%s", user.username)
    return user


def flag_weak_passwords() -> int:
    """启动时扫描：仍在用内置弱口令的超管账号打上提醒标记（返回命中数）。

    标记供启动日志、/health、前端提醒与中间件强制拦截使用（AUTH_FORCE_PASSWORD_CHANGE 默认开启）。
    """
    if not get_settings().auth_enabled:
        return 0
    matched = 0
    for user in list_users():
        if user.role != ROLE_SUPER_ADMIN:
            continue
        raw = _get_raw_by_id(user.id)
        if not raw:
            continue
        stored = str(raw.get("password_hash") or "")
        if stored and any(
            verify_password(candidate, stored) for candidate in _WEAK_BOOTSTRAP_PASSWORDS
        ):
            matched += 1
            if not user.must_change_password:
                update_user(user.id, must_change_password=True)
    if matched:
        logger.warning(
            "检测到 %s 个超级管理员仍在使用默认/弱口令（已标记强制改密，改密前业务接口将被拦截；"
            "可在「账号 → 修改密码」中自行更换）",
            matched,
        )
    return matched


def _other_active_super_admins(user_id: str) -> int:
    return sum(
        1
        for item in list_users()
        if item.role == ROLE_SUPER_ADMIN and item.status == "active" and item.id != user_id
    )


def update_user(
    user_id: str,
    *,
    role: str | None = None,
    status: str | None = None,
    password: str | None = None,
    must_change_password: bool | None = None,
    org_id: str | None = None,
) -> User | None:
    current = get_user(user_id)
    if current is None:
        return None
    sets: list[str] = []
    params: dict[str, Any] = {"uid": user_id}
    if role is not None:
        if role not in _ROLES:
            raise ValueError("角色只支持 super_admin / admin / user")
        if (
            current.role == ROLE_SUPER_ADMIN
            and role != ROLE_SUPER_ADMIN
            and _other_active_super_admins(user_id) <= 0
        ):
            raise ValueError("至少保留一个启用状态的超级管理员账号")
        sets.append("role = :role")
        params["role"] = role
    if status is not None:
        if status not in _STATUSES:
            raise ValueError("状态只支持 active / disabled")
        if (
            status == "disabled"
            and current.role == ROLE_SUPER_ADMIN
            and _other_active_super_admins(user_id) <= 0
        ):
            raise ValueError("至少保留一个启用状态的超级管理员账号")
        sets.append("status = :status")
        params["status"] = status
    if password is not None and password != "":
        message = validate_password(password)
        if message:
            raise ValueError(message)
        sets.append("password_hash = :password_hash")
        params["password_hash"] = hash_password(password)
    if must_change_password is not None:
        sets.append("must_change_password = :must_change")
        params["must_change"] = 1 if must_change_password else 0
    if org_id is not None:
        clean_org = org_id.strip() or DEFAULT_ORG_ID
        if get_org(clean_org) is None:
            raise ValueError("所属组织不存在")
        sets.append("org_id = :org_id")
        params["org_id"] = clean_org
    if not sets:
        return current
    # 角色/状态/密码变更才提升令牌版本，旧 token 立即失效；
    # 仅调整 must_change_password 提醒标记不应把已登录用户踢下线
    bump_token = any(key in params for key in ("role", "status", "password_hash"))
    if bump_token:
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
        for key in ("role", "status", "password_hash", "must_change", "org_id"):
            if key in params:
                item["must_change_password" if key == "must_change" else key] = params[key]
        if bump_token:
            item["token_version"] = int(item.get("token_version") or 1) + 1
    _invalidate_cache(user_id)
    if password:
        revoke_issued(user_id)
    return get_user(user_id)


def delete_user(user_id: str) -> bool:
    current = get_user(user_id)
    if current is None:
        return False
    if current.role == ROLE_SUPER_ADMIN and _other_active_super_admins(user_id) <= 0:
        raise ValueError("至少保留一个超级管理员账号")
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
    now = int(time.time())
    payload = {
        "sub": user.id,
        "role": user.role,
        "tv": user.token_version,
        "iat": now,
        "exp": now + max(1, get_settings().auth_token_ttl_hours) * 3600,
    }
    body = _b64(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = _b64(hmac.new(_secret().encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    return f"v1.{body}.{sig}"


def token_needs_renew(payload: dict[str, Any] | None) -> bool:
    """滑动续期判断：合法且未过期的令牌，距上次签发/续期已满 renew 周期则需要换新。

    兼容旧版没有 iat 的令牌：按 exp - 默认 TTL 反推签发时间。
    """
    if not payload:
        return False
    settings = get_settings()
    renew_sec = max(1, int(getattr(settings, "auth_token_renew_hours", 168))) * 3600
    now = int(time.time())
    issued = int(payload.get("iat") or 0)
    if issued <= 0:
        issued = int(payload.get("exp") or 0) - max(1, settings.auth_token_ttl_hours) * 3600
    return now - issued >= renew_sec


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


def revoke_all_sessions(user_id: str) -> User | None:
    """让该账号所有已签发令牌立即失效（提升 token_version），用于「退出全部设备」。"""
    current = get_user(user_id)
    if current is None:
        return None
    if _ensure_table():
        try:
            with _rw_engine().begin() as conn:
                conn.execute(
                    text(f"UPDATE {_TABLE} SET token_version = token_version + 1 WHERE id = :uid"),
                    {"uid": user_id},
                )
            _invalidate_cache(user_id)
            return get_user(user_id)
        except Exception as exc:
            logger.warning("全端退出更新令牌版本失败：%s", exc)
    with _fallback_lock:
        item = _fallback_users.get(user_id)
        if item:
            item["token_version"] = int(item.get("token_version") or 1) + 1
    _invalidate_cache(user_id)
    return get_user(user_id)


# ---------------------------------------------------------------- 登录失败限制
def _fail_state(username: str) -> dict[str, Any]:
    with _fail_lock:
        state = _fails.setdefault(
            username, {"count": 0, "locked_until": 0.0, "locked_once": False}
        )
        state.setdefault("locked_once", False)
        return state


def _fail_redis_key(username: str) -> str:
    return f"ad:auth:fail:{username}"


def _fail_state_redis(username: str) -> dict[str, Any]:
    """Redis 后端的失败状态（空则初始化）；异常向上抛由调用方回退内存。"""
    from app.core import shared_state

    client = shared_state.get_redis()
    if client is None:
        raise RuntimeError("redis disabled")
    raw = client.get(_fail_redis_key(username))
    if raw:
        try:
            state = json.loads(raw)
        except (TypeError, ValueError):
            state = {}
    else:
        state = {}
    state.setdefault("count", 0)
    state.setdefault("locked_until", 0.0)
    state.setdefault("locked_once", False)
    return {"client": client, "state": state}


def _save_fail_state_redis(client: Any, username: str, state: dict[str, Any]) -> None:
    client.set(
        _fail_redis_key(username),
        json.dumps(state),
        ex=30 * 24 * 3600,  # 锁定状态最多保留 30 天，自动清理
    )


def locked_remaining(username: str) -> int:
    from app.core import shared_state

    if shared_state.get_redis() is not None:
        try:
            wrapper = _fail_state_redis(username)
            return max(0, int(float(wrapper["state"].get("locked_until") or 0) - time.time()))
        except Exception as exc:  # noqa: BLE001 - Redis 异常回退内存
            logger.warning("Redis 读取锁定状态失败，回退进程内：%s", exc)
    state = _fail_state(username)
    remaining = int(float(state.get("locked_until") or 0) - time.time())
    return max(0, remaining)


def register_failure(username: str) -> None:
    """连续失败锁定策略：
    - 首次连续失败达到 AUTH_MAX_LOGIN_FAIL 次：锁定 AUTH_LOCK_MINUTES 分钟（默认 5）；
    - 之后每再失败一次：在现有锁定基础上再叠加 AUTH_LOCK_EXTRA_MINUTES 分钟（默认 10）。
    登录成功即清零。配置 Redis 后状态跨 worker 共享、重启不丢。
    """
    from app.core import shared_state

    now = time.time()
    settings = get_settings()
    limit = max(1, int(settings.auth_max_login_fail))
    if shared_state.get_redis() is not None:
        try:
            wrapper = _fail_state_redis(username)
            state = wrapper["state"]
            state["count"] = int(state.get("count") or 0) + 1
            if not state.get("locked_once"):
                if state["count"] >= limit:
                    state["locked_once"] = True
                    state["locked_until"] = now + max(1, int(settings.auth_lock_minutes)) * 60
            else:
                extra = max(1, int(settings.auth_lock_extra_minutes)) * 60
                state["locked_until"] = max(now, float(state.get("locked_until") or 0)) + extra
            _save_fail_state_redis(wrapper["client"], username, state)
            return
        except Exception as exc:  # noqa: BLE001 - Redis 异常回退内存
            logger.warning("Redis 写入锁定状态失败，回退进程内：%s", exc)
    with _fail_lock:
        state = _fails.setdefault(
            username, {"count": 0, "locked_until": 0.0, "locked_once": False}
        )
        state.setdefault("locked_once", False)
        state["count"] = int(state.get("count") or 0) + 1
        if not state["locked_once"]:
            if state["count"] >= limit:
                state["locked_once"] = True
                state["locked_until"] = now + max(1, int(settings.auth_lock_minutes)) * 60
        else:
            extra = max(1, int(settings.auth_lock_extra_minutes)) * 60
            state["locked_until"] = max(now, float(state.get("locked_until") or 0)) + extra


def reset_failures(username: str) -> None:
    from app.core import shared_state

    client = shared_state.get_redis()
    if client is not None:
        try:
            client.delete(_fail_redis_key(username))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Redis 清理锁定状态失败：%s", exc)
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
    stored = False
    from app.core import shared_state

    client = shared_state.get_redis()
    if client is not None:
        try:
            # 多 worker 场景验证码必须共享：创建在 A、登录打到 B 也能校验
            client.set(
                f"ad:captcha:{captcha_id}",
                json.dumps({"code": code, "expires": expiry}),
                ex=ttl,
            )
            stored = True
        except Exception as exc:  # noqa: BLE001 - Redis 异常回退内存
            logger.warning("Redis 写入验证码失败，回退进程内：%s", exc)
    if not stored:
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
    from app.core import shared_state

    client = shared_state.get_redis()
    if client is not None:
        try:
            key = f"ad:captcha:{clean_id}"
            # GETDEL 原子取出并删除：并发请求同一验证码时只有一个能拿到值
            if hasattr(client, "getdel"):
                raw = client.getdel(key)
            else:  # pragma: no cover - 兼容不支持 GETDEL 的旧客户端/测试桩
                raw = client.get(key)
                client.delete(key)
            if raw:
                item = json.loads(raw)
                if float(item.get("expires") or 0) < time.time():
                    return False
                return hmac.compare_digest(str(item.get("code") or ""), clean_code)
            return False
        except Exception as exc:  # noqa: BLE001 - Redis 异常时继续查内存
            logger.warning("Redis 校验验证码失败，回退进程内：%s", exc)
    with _captcha_lock:
        item = _captchas.get(clean_id)
        if not item:
            return False
        _captchas.pop(clean_id, None)
    if item["used"] or item["expires"] < time.time():
        return False
    return hmac.compare_digest(item["code"], clean_code)


# ---------------------------------------------------------------- 登录
def login_with_first(
    username: str,
    password: str,
    captcha_id: str,
    captcha_code: str,
    mfa_code: str = "",
) -> tuple[User, str, bool]:
    """返回用户、令牌与该账号是否首次成功登录；失败抛 ValueError，不泄露账号是否存在。"""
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
    # 先校验密码再判断停用状态：否则无需密码就能枚举出“账号已停用”的已有用户名
    if not verify_password(password or "", str(raw.get("password_hash") or "")):
        register_failure(name)
        raise ValueError("用户名或密码不正确")
    if raw.get("status") != "active":
        raise ValueError("账号已停用，请联系管理员")
    if bool(raw.get("mfa_enabled")):
        submitted_code = (mfa_code or "").strip()
        if not submitted_code:
            raise ValueError("该账号已开启二次验证，请输入 6 位动态验证码")
        if not mfa.verify_totp(str(raw.get("mfa_secret") or ""), submitted_code):
            register_failure(name)
            raise ValueError("动态验证码不正确或已过期")
    reset_failures(name)
    first_login = not str(raw.get("last_login_at") or "").strip()
    user = User(
        id=str(raw["id"]),
        username=str(raw["username"]),
        role=str(raw.get("role") or "user"),
        status=str(raw.get("status") or "active"),
        token_version=_token_version_of(raw),
        must_change_password=bool(raw.get("must_change_password")),
        org_id=str(raw.get("org_id") or DEFAULT_ORG_ID),
        mfa_enabled=bool(raw.get("mfa_enabled")),
    )
    mark_login(user.id)
    _invalidate_cache(user.id)
    refreshed = get_user(user.id) or user
    return refreshed, issue_token(refreshed), first_login


def login(
    username: str,
    password: str,
    captcha_id: str,
    captcha_code: str,
    mfa_code: str = "",
) -> tuple[User, str]:
    """返回用户与令牌；失败抛 ValueError，消息不含账号是否存在等敏感信息。"""
    user, token, _ = login_with_first(username, password, captcha_id, captcha_code, mfa_code)
    return user, token


# ---------------------------------------------------------------- 二次验证（MFA）
def _write_mfa_fields(user_id: str, *, secret: str, enabled: bool) -> None:
    if _ensure_table():
        try:
            with _rw_engine().begin() as conn:
                conn.execute(
                    text(
                        f"UPDATE {_TABLE} SET mfa_secret = :secret, mfa_enabled = :enabled "
                        "WHERE id = :uid"
                    ),
                    {"secret": secret, "enabled": 1 if enabled else 0, "uid": user_id},
                )
            _invalidate_cache(user_id)
            return
        except Exception as exc:
            logger.warning("更新二次验证字段失败，降级进程内存：%s", exc)
    with _fallback_lock:
        item = _fallback_users.get(user_id)
        if item:
            item["mfa_secret"] = secret
            item["mfa_enabled"] = bool(enabled)
    _invalidate_cache(user_id)


def mfa_setup(user_id: str) -> dict[str, str]:
    """生成新的 TOTP 密钥（此时尚未启用，需用验证码确认后生效）。"""
    raw = _get_raw_by_id(user_id)
    if raw is None:
        raise ValueError("用户不存在")
    if bool(raw.get("mfa_enabled")):
        raise ValueError("已开启二次验证，如需更换请先关闭")
    secret = mfa.generate_secret()
    _write_mfa_fields(user_id, secret=secret, enabled=False)
    username = str(raw.get("username") or "")
    return {
        "secret": secret,
        "otpauth_uri": mfa.provisioning_uri(secret, username),
        "manual_entry_key": " ".join(secret[i : i + 4] for i in range(0, len(secret), 4)),
    }


def mfa_enable(user_id: str, code: str) -> User:
    """校验动态验证码后正式启用二次验证。"""
    raw = _get_raw_by_id(user_id)
    if raw is None:
        raise ValueError("用户不存在")
    if bool(raw.get("mfa_enabled")):
        raise ValueError("二次验证已开启")
    secret = str(raw.get("mfa_secret") or "")
    if not secret:
        raise ValueError("请先获取二次验证密钥")
    if not mfa.verify_totp(secret, code):
        raise ValueError("验证码不正确或已过期，请确认手机时间已同步后重试")
    _write_mfa_fields(user_id, secret=secret, enabled=True)
    user = get_user(user_id)
    if user is None:
        raise ValueError("用户不存在")
    return user


def mfa_disable(user_id: str, code: str) -> User:
    """校验动态验证码后关闭二次验证并清空密钥。"""
    raw = _get_raw_by_id(user_id)
    if raw is None:
        raise ValueError("用户不存在")
    if not bool(raw.get("mfa_enabled")):
        raise ValueError("当前未开启二次验证")
    if not mfa.verify_totp(str(raw.get("mfa_secret") or ""), code):
        raise ValueError("验证码不正确或已过期")
    _write_mfa_fields(user_id, secret="", enabled=False)
    user = get_user(user_id)
    if user is None:
        raise ValueError("用户不存在")
    return user


def reset_mfa(user_id: str) -> User | None:
    """超级管理员重置某账号的二次验证（手机丢失/验证器无法使用时救急）。"""
    raw = _get_raw_by_id(user_id)
    if raw is None:
        return None
    _write_mfa_fields(user_id, secret="", enabled=False)
    return get_user(user_id)


# ---------------------------------------------------------------- 组织（多租户基础）
def list_orgs() -> list[dict[str, Any]]:
    """组织列表与成员数量；数据库不可用时返回默认组织。"""
    default = {"id": DEFAULT_ORG_ID, "name": _DEFAULT_ORG_NAME, "created_at": "", "user_count": 0}
    if _ensure_table():
        try:
            with _ro_engine().connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            f"SELECT o.id, o.name, o.created_at, "
                            f"(SELECT COUNT(*) FROM {_TABLE} u WHERE u.org_id = o.id) AS user_count "
                            f"FROM {_ORG_TABLE} o ORDER BY o.created_at, o.id"
                        )
                    )
                    .mappings()
                    .all()
                )
            items = [
                {
                    "id": str(row.get("id") or ""),
                    "name": str(row.get("name") or ""),
                    "created_at": str(row.get("created_at") or ""),
                    "user_count": int(row.get("user_count") or 0),
                }
                for row in rows
            ]
            if items:
                return items
        except Exception as exc:
            logger.warning("组织列表查询失败，降级默认组织：%s", exc)
    return [default]


def get_org(org_id: str) -> dict[str, Any] | None:
    clean = (org_id or "").strip()
    if not clean:
        return None
    return next((item for item in list_orgs() if item["id"] == clean), None)


def create_org(name: str) -> dict[str, Any]:
    """新建组织（仅超级管理员）；名称 2~32 个字符且不可重复。"""
    clean = " ".join((name or "").split())
    if len(clean) < 2 or len(clean) > 32:
        raise ValueError("组织名称需为 2~32 个字符")
    if any(item["name"] == clean for item in list_orgs()):
        raise ValueError("同名组织已存在")
    org = {
        "id": f"org_{secrets.token_hex(6)}",
        "name": clean,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "user_count": 0,
    }
    if not _ensure_table():
        raise ValueError("数据库不可用，暂时无法新建组织")
    try:
        with _rw_engine().begin() as conn:
            conn.execute(
                text(f"INSERT INTO {_ORG_TABLE} (id, name) VALUES (:id, :name)"),
                {"id": org["id"], "name": clean},
            )
    except Exception as exc:
        logger.warning("新建组织失败：%s", exc)
        raise ValueError("组织名称已存在或数据库写入失败") from exc
    return org


def clear() -> None:
    """测试隔离：只清理进程内降级数据与缓存。"""
    global _fallback_role_migrated
    with _fallback_lock:
        _fallback_users.clear()
    _fallback_role_migrated = False
    with _captcha_lock:
        _captchas.clear()
    with _fail_lock:
        _fails.clear()
    _invalidate_cache()


def rename_org(org_id: str, name: str) -> dict[str, Any]:
    """重命名组织（默认组织保留名称，避免管理员误改后找不到默认归属）。"""
    clean_id = (org_id or "").strip()
    if not clean_id:
        raise FileNotFoundError("组织不存在")
    current = get_org(clean_id)
    if current is None:
        raise FileNotFoundError("组织不存在")
    if clean_id == DEFAULT_ORG_ID:
        raise ValueError("默认组织不允许重命名")
    clean = " ".join((name or "").split())
    if len(clean) < 2 or len(clean) > 32:
        raise ValueError("组织名称需为 2~32 个字符")
    if any(item["name"] == clean and item["id"] != clean_id for item in list_orgs()):
        raise ValueError("同名组织已存在")
    if not _ensure_table():
        raise ValueError("数据库不可用，暂时无法修改组织")
    try:
        with _rw_engine().begin() as conn:
            conn.execute(
                text(f"UPDATE {_ORG_TABLE} SET name = :name WHERE id = :id"),
                {"name": clean, "id": clean_id},
            )
    except Exception as exc:
        logger.warning("重命名组织失败：%s", exc)
        raise ValueError("组织名称已存在或数据库写入失败") from exc
    return next(item for item in list_orgs() if item["id"] == clean_id)


def delete_org(org_id: str) -> None:
    """删除空组织：默认组织与仍有成员的组织不可删除。"""
    clean_id = (org_id or "").strip()
    current = get_org(clean_id)
    if current is None:
        raise FileNotFoundError("组织不存在")
    if clean_id == DEFAULT_ORG_ID:
        raise ValueError("默认组织不允许删除")
    if int(current.get("user_count") or 0) > 0:
        raise ValueError("该组织下仍有用户，请先在用户管理中调整成员所属组织")
    if not _ensure_table():
        raise ValueError("数据库不可用，暂时无法删除组织")
    try:
        with _rw_engine().begin() as conn:
            conn.execute(text(f"DELETE FROM {_ORG_TABLE} WHERE id = :id"), {"id": clean_id})
    except Exception as exc:
        logger.warning("删除组织失败：%s", exc)
        raise ValueError("删除组织失败，请稍后重试") from exc
