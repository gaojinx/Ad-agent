"""安全工具：出站地址校验、本机来源判断与统一安全响应头。

集中放置这些纯函数，避免各处重复实现导致规则漂移。
"""

from __future__ import annotations

import ipaddress
import socket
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


def _is_public_ip(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """只有全局可路由单播地址才允许作为通知外发目标。"""
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return bool(
        address.is_global
        and not address.is_private
        and not address.is_loopback
        and not address.is_link_local
        and not address.is_multicast
        and not address.is_reserved
        and not address.is_unspecified
    )


def validate_webhook_url(url: str, *, field: str = "Webhook 地址") -> str:
    """校验通知类出站地址，防止 SSRF：仅 http/https，禁止账号密码与内网/回环目标。

    与 validate_outbound_url 的区别：模型网关允许指向本地 Ollama，而通知
    webhook 没有任何理由访问本机或内网，因此解析域名后要求全部落到公网地址。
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
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise UnsafeUrlError(f"{field} 端口不合法")
    if (
        host in _METADATA_HOSTS
        or host in {"localhost", "metadata"}
        or host.endswith((".localhost", ".local", ".internal"))
    ):
        raise UnsafeUrlError(f"{field} 指向本机或内网地址，已拒绝")
    # 先按字面量判断 IP，域名再解析后逐个校验（含 IPv4 映射的 IPv6 地址）
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        if not _is_public_ip(literal):
            raise UnsafeUrlError(f"{field} 指向非公网地址（{literal}），已拒绝")
        return raw
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise UnsafeUrlError(f"{field} 域名无法解析：{host}") from exc
    addresses = []
    for info in infos or []:
        sockaddr = info[4] if len(info) > 4 else None
        if not sockaddr:
            continue
        try:
            address = ipaddress.ip_address(str(sockaddr[0]).split("%")[0])
        except ValueError:
            continue
        addresses.append(address)
        if not _is_public_ip(address):
            raise UnsafeUrlError(f"{field} 解析到非公网地址（{address}），已拒绝")
    if not addresses:
        raise UnsafeUrlError(f"{field} 域名无法解析：{host}")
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
