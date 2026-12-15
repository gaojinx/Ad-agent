"""安全工具：出站地址校验、本机来源判断与统一安全响应头。

集中放置这些纯函数，避免各处重复实现导致规则漂移。
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

# 云厂商元数据地址：被 SSRF 命中可读取实例凭证，一律禁止
_METADATA_HOSTS = {
    "169.254.169.254",
    "100.100.100.200",
    "metadata",
    "metadata.google.internal",
    "fd00:ec2::254",
}
_ALLOWED_SCHEMES = {"http", "https"}

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "X-Permitted-Cross-Domain-Policies": "none",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
}


class UnsafeUrlError(ValueError):
    """出站地址不符合安全要求（协议、地址或格式）。"""


def _is_link_local(host: str) -> bool:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_link_local or address.is_multicast or address.is_unspecified


def validate_outbound_url(url: str, *, field: str = "Base URL") -> str:
    """校验管理员可编辑的出站地址，拦截非 HTTP 协议与云元数据地址。

    允许回环地址（本地 Ollama / 私有网关常见），但拒绝 link-local 与
    元数据网段，避免把服务端请求变成读取实例凭证的跳板。
    """
    raw = str(url or "").strip()
    if not raw:
        raise UnsafeUrlError(f"{field} 不能为空")
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise UnsafeUrlError(f"{field} 只支持 http:// 或 https://")
    if parsed.username or parsed.password:
        raise UnsafeUrlError(f"{field} 不允许携带账号密码")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise UnsafeUrlError(f"{field} 缺少主机名")
    if host in _METADATA_HOSTS or host.startswith("169.254."):
        raise UnsafeUrlError(f"{field} 指向云元数据地址，已拒绝")
    if _is_link_local(host):
        raise UnsafeUrlError(f"{field} 指向不可路由地址，已拒绝")
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise UnsafeUrlError(f"{field} 端口不合法")
    return raw


def is_loopback_host(host: str | None) -> bool:
    """请求来源是否为本机回环（含 IPv6 与 localhost）。"""
    value = str(host or "").strip().strip("[]").lower()
    if not value:
        return False
    if value in {"localhost", "testclient", "testserver"}:
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False
