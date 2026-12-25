"""网关 Key 管理：外部 AI 会话的鉴权凭据（Key → 会话名 + 角色）。

- Key 清单存 Settings.mcp_gateway_keys，随 runtime_settings.json 持久化（已 gitignore，
  与 MCP server 密钥同通道）；管理接口需设置令牌（见 router.py）。
- 落盘只存 SHA-256 哈希 + 前 8 位前缀摘要：配置文件被读取/备份/误提交时不泄露
  可用凭据；完整 Key 仅创建响应返回一次（高熵随机串无需加盐）。
- 可选有效期（expires_days）：到期即失效，轮换不必依赖人工删除；空 = 永久。
- 查找先哈希再常数时间比较（hmac.compare_digest），避免按位泄露。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import secrets
import time
from typing import Any

from app.config import get_settings, update_runtime_settings
from app.gateway.policy import known_roles

_KEY_PREFIX_LEN = 8


def _hash_key(raw: str) -> str:
    return hashlib.sha256(str(raw or "").strip().encode("utf-8")).hexdigest()


def _expired(expires_at: str) -> bool:
    """expires_at（YYYY-MM-DD HH:MM:SS）是否已过；空/格式非法视为永久有效。"""
    text = str(expires_at or "").strip()
    if not text:
        return False
    try:
        return dt.datetime.strptime(text, "%Y-%m-%d %H:%M:%S") <= dt.datetime.now()
    except ValueError:
        return False


def _normalize(raw: dict[str, Any]) -> dict[str, Any] | None:
    """收敛一条 Key 记录；兼容历史手写的明文 key 字段（读入即转哈希口径）。"""
    if not isinstance(raw, dict):
        return None
    name = str(raw.get("name") or "").strip()
    role = str(raw.get("role") or "analyst").strip()
    if not name or role not in known_roles():
        return None
    key_hash = str(raw.get("key_hash") or "").strip().lower()
    prefix = str(raw.get("key_prefix") or "").strip()
    if not key_hash and str(raw.get("key") or "").strip():
        # 兼容：把旧明文字段折算成哈希与前缀（不回写，仅读取口径）
        legacy = str(raw["key"]).strip()
        key_hash = _hash_key(legacy)
        prefix = legacy[:_KEY_PREFIX_LEN]
    if not key_hash:
        return None
    return {
        "key_hash": key_hash,
        "key_prefix": prefix,
        "name": name,
        "role": role,
        "enabled": bool(raw.get("enabled", True)),
        "created_at": str(raw.get("created_at") or ""),
        "expires_at": str(raw.get("expires_at") or ""),
    }


def list_keys(*, only_enabled: bool = False) -> list[dict[str, Any]]:
    keys: list[dict[str, Any]] = []
    for raw in get_settings().mcp_gateway_keys or []:
        item = _normalize(raw)
        if item and (item["enabled"] or not only_enabled):
            # 对外只给前缀摘要，不回显完整 Key（落盘本来也没有）
            keys.append(
                {
                    "name": item["name"],
                    "role": item["role"],
                    "enabled": item["enabled"],
                    "created_at": item["created_at"],
                    "expires_at": item["expires_at"],
                    "expired": _expired(item["expires_at"]),
                    "key": (item["key_prefix"] + "…") if item["key_prefix"] else "",
                }
            )
    return keys


def find_key(token: str) -> dict[str, Any] | None:
    """按原始 Key 查会话（enabled 且未过期）；不存在/停用/过期返回 None。"""
    token = str(token or "").strip()
    if not token:
        return None
    digest = _hash_key(token)
    for raw in get_settings().mcp_gateway_keys or []:
        item = _normalize(raw)
        if (
            item
            and item["enabled"]
            and not _expired(item["expires_at"])
            and hmac.compare_digest(item["key_hash"], digest)
        ):
            return item
    return None


def create_key(name: str, role: str = "analyst", expires_days: int | None = None) -> dict[str, Any]:
    """创建网关 Key（角色必须在白名单内），完整 Key 只在返回值里出现一次。

    expires_days：可选有效期（天），到期自动失效；None = 永久。
    """
    name = str(name or "").strip()
    role = str(role or "analyst").strip()
    if not name:
        raise ValueError("Key 名称不能为空")
    if role not in known_roles():
        raise ValueError(f"角色 {role!r} 不存在，可选：{'、'.join(known_roles())}")
    if any(item.get("name") == name for item in get_settings().mcp_gateway_keys or []):
        raise ValueError(f"Key 名称已存在：{name}")
    expires_at = ""
    if expires_days not in (None, ""):
        try:
            days = int(expires_days)
        except (TypeError, ValueError) as exc:
            raise ValueError("有效期必须是 ≥1 的整数（天），留空表示永久") from exc
        if days < 1:
            raise ValueError("有效期必须是 ≥1 的整数（天），留空表示永久")
        expires_at = (dt.datetime.now() + dt.timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    raw_key = f"mcp_{secrets.token_urlsafe(24)}"
    record = {
        "key_hash": _hash_key(raw_key),
        "key_prefix": raw_key[:_KEY_PREFIX_LEN],
        "name": name,
        "role": role,
        "enabled": True,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "expires_at": expires_at,
    }
    update_runtime_settings({"mcp_gateway_keys": [*(get_settings().mcp_gateway_keys or []), record]})
    # 明文只随本次返回值出一次，持久层不再含有可用凭据
    return {**record, "key": raw_key}


def delete_key(name: str) -> bool:
    """按名称删除 Key；不存在返回 False。"""
    current = get_settings().mcp_gateway_keys or []
    remaining = [item for item in current if str(item.get("name") or "") != str(name).strip()]
    if len(remaining) == len(current):
        return False
    update_runtime_settings({"mcp_gateway_keys": remaining})
    return True


def set_key_enabled(name: str, enabled: bool) -> bool:
    """启停 Key（停用后立即失效，审计里保留历史记录）。"""
    current = get_settings().mcp_gateway_keys or []
    updated = False
    for item in current:
        if str(item.get("name") or "") == str(name).strip():
            item["enabled"] = bool(enabled)
            updated = True
    if updated:
        update_runtime_settings({"mcp_gateway_keys": current})
    return updated
