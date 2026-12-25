"""公开访问域路由：IM 回调 / 报告分享公开页。

从 main.py 按领域拆分（行为不变）；核心逻辑在 app/core 模块。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import Response

from app.api_common import (
    client_ip as _client_ip,
)
from app.core import (
    im_bot,
    shares,
)
from app.core.ratelimit import rate_limiter

router = APIRouter()


@router.post("/im/webhook/{platform}")
async def im_webhook(platform: str, request: Request) -> dict[str, Any]:
    """IM 双向机器人公开回调：飞书/钉钉/企业微信/通用 JSON，校验令牌后调用 Agent 回复。"""

    raw = await request.body()
    if len(raw) > 256 * 1024:
        raise HTTPException(status_code=413, detail="回调内容过大")
    try:
        payload = json.loads(raw.decode("utf-8") or "{}")
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="仅支持 JSON 格式的 IM 回调") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="IM 回调内容需为 JSON 对象")
    token = str(request.headers.get("X-Im-Token") or "")
    try:
        return await asyncio.to_thread(
            im_bot.handle_event, platform, payload, presented_token=token
        )
    except im_bot.ImBotError as exc:
        text = str(exc)
        status = 403 if ("未启用" in text or "令牌" in text) else 400
        raise HTTPException(status_code=status, detail=text) from exc


@router.get("/share/{token}")
def public_share(
    token: str,
    request: Request,
    response: Response,
    x_share_password: str = Header(default="", alias="X-Share-Password"),
) -> dict[str, Any]:
    """公开只读访问分享的报告快照（无需登录，按 IP 与链接限流并禁止缓存/索引）。

    设置了访问密码的链接需在请求头 X-Share-Password 带上密码；未带返回 401，错误返回 403。
    """
    client = _client_ip(request)
    allowed, retry_after = rate_limiter.hit(f"share:ip:{client}", 120, 60)
    if allowed:
        allowed, retry_after = rate_limiter.hit(
            f"share:token:{client}:{token[:24]}", 30, 60
        )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="分享链接访问过于频繁，请稍后再试",
            headers={"Retry-After": str(retry_after)},
        )
    try:
        data = shares.get_public_share(
            token,
            password=x_share_password,
            ip=client,
            user_agent=request.headers.get("user-agent", ""),
        )
    except shares.SharePasswordRequired as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except shares.SharePasswordInvalid as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except shares.ShareError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return data
