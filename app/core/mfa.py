"""TOTP 二次验证（MFA）：纯标准库实现 RFC 6238，兼容 Google Authenticator / 微软验证器 / 1Password 等。

- 密钥使用 base32（去掉填充）保存，数据库只存密钥，不在任何接口回显；
- 验证码 6 位、30 秒窗口，允许前后各 1 个时间片（±30s）容忍设备时钟偏差；
- 不依赖第三方库，避免给离线/内网部署增加新依赖。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode


def generate_secret() -> str:
    """生成 160 位随机密钥（base32，无填充），用于 HmacSHA1 TOTP。"""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _decode_secret(secret: str) -> bytes:
    clean = (secret or "").strip().upper().replace(" ", "")
    padding = "=" * (-len(clean) % 8)
    return base64.b32decode(clean + padding, casefold=True)


def totp_code(secret: str, *, timestamp: float | None = None, step: int = 30, digits: int = 6) -> str:
    """按 RFC 6238 计算指定时间戳的动态验证码。"""
    key = _decode_secret(secret)
    counter = int((time.time() if timestamp is None else timestamp) // step)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(binary % (10**digits)).zfill(digits)


def verify_totp(secret: str, code: str, *, now: float | None = None, drift: int = 1) -> bool:
    """校验动态验证码，允许前后 drift 个时间片（默认 ±30 秒）。"""
    clean = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(clean) != 6 or not secret:
        return False
    base = time.time() if now is None else now
    for delta in range(-drift, drift + 1):
        candidate = totp_code(secret, timestamp=base + delta * 30)
        if hmac.compare_digest(candidate, clean):
            return True
    return False


def provisioning_uri(secret: str, username: str, *, issuer: str = "Ad Agent") -> str:
    """生成 otpauth:// 链接（可转二维码供手机验证器扫码）。"""
    label = quote(f"{issuer}:{username}", safe="")
    query = urlencode(
        {
            "secret": secret,
            "issuer": issuer,
            "algorithm": "SHA1",
            "digits": 6,
            "period": 30,
        }
    )
    return f"otpauth://totp/{label}?{query}"
