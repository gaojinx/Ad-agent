"""哔哩哔哩商业化 MAPI OAuth 2.0 路由。

仅超级管理员可操作（与其它数据源密钥配置一致）：
- POST /bilibili/oauth/url：生成授权链接（redirect_uri 必须与应用后台完全一致）
- POST /bilibili/oauth/exchange：授权码/完整回调 URL 换取 access_token / refresh_token
- POST /bilibili/oauth/refresh：手动刷新访问令牌（同步时也会自动刷新并回写）
- GET  /bilibili/oauth/accounts：拉取授权主体与授权广告账户列表，用于确认授权范围
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api_common import (
    compat_update_runtime_settings,
    mask_secret,
)
from app.api_common import (
    settings as _settings,
)
from app.core import bilibili_api
from app.core.api_auth import require_settings_super_admin

logger = logging.getLogger("ad_agent.bilibili")

router = APIRouter(prefix="/bilibili", tags=["bilibili"])


class BilibiliAuthorizeUrlRequest(BaseModel):
    state: str | None = Field(default=None, max_length=128)
    scope: str | None = Field(default=None, max_length=512)
    redirect_uri: str | None = Field(default=None, max_length=500)


class BilibiliCodeRequest(BaseModel):
    code: str = Field(min_length=1, max_length=4096)


def _client(settings: Any) -> bilibili_api.BilibiliClient:
    return bilibili_api.BilibiliClient(
        base_url=settings.bilibili_base_url or bilibili_api.DEFAULT_BASE_URL,
        access_token=settings.bilibili_access_token,
        refresh_token=settings.bilibili_refresh_token,
        timeout=int(settings.bilibili_timeout_sec or 30),
        subject_type=settings.bilibili_subject_type,
        subject_id=settings.bilibili_subject_id,
        on_token_refresh=compat_update_runtime_settings,
    )


def _token_status(settings: Any, *, message: str = "") -> dict[str, Any]:
    payload: dict[str, Any] = {
        "access_token_masked": mask_secret(settings.bilibili_access_token),
        "access_token_configured": bool(str(settings.bilibili_access_token or "").strip()),
        "refresh_token_masked": mask_secret(settings.bilibili_refresh_token),
        "refresh_token_configured": bool(str(settings.bilibili_refresh_token or "").strip()),
        "token_expires_at": settings.bilibili_token_expires_at,
        "refresh_expires_at": settings.bilibili_refresh_expires_at,
        "account_ids": settings.bilibili_account_ids,
    }
    if message:
        payload["message"] = message
    return payload


@router.post("/oauth/url", dependencies=[Depends(require_settings_super_admin)])
def oauth_url(payload: BilibiliAuthorizeUrlRequest) -> dict[str, Any]:
    settings = _settings()
    redirect_uri = (payload.redirect_uri or settings.bilibili_redirect_uri or "").strip()
    if not redirect_uri:
        raise HTTPException(
            status_code=400,
            detail="请先填写回调地址 redirect_uri（需与 B站开发者后台配置完全一致）",
        )
    scope = payload.scope if payload.scope is not None else settings.bilibili_scope
    state = (payload.state or "ad-agent").strip()
    try:
        url = bilibili_api.build_authorize_url(
            client_id=settings.bilibili_client_id,
            redirect_uri=redirect_uri,
            state=state,
            scope=scope or "",
        )
    except bilibili_api.BilibiliApiError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "authorize_url": url,
        "redirect_uri": redirect_uri,
        "state": state,
        "scope": (scope or "").strip(),
    }


@router.post("/oauth/exchange", dependencies=[Depends(require_settings_super_admin)])
def oauth_exchange(payload: BilibiliCodeRequest) -> dict[str, Any]:
    settings = _settings()
    try:
        data = bilibili_api.exchange_code(
            base_url=settings.bilibili_base_url or bilibili_api.DEFAULT_BASE_URL,
            client_id=settings.bilibili_client_id,
            client_secret=settings.bilibili_client_secret,
            code=payload.code,
            redirect_uri=settings.bilibili_redirect_uri,
            timeout=int(settings.bilibili_timeout_sec or 30),
        )
    except bilibili_api.BilibiliApiError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    fields = bilibili_api.token_expiry_fields(data)
    compat_update_runtime_settings(fields)
    fresh = _settings()
    result = _token_status(fresh, message="授权成功，访问令牌与刷新令牌已保存")
    result.update(
        {
            "token_type": str(data.get("token_type") or "Bearer"),
            "expires_in": int(data.get("expires_in") or 86400),
            "scope": str(data.get("scope") or ""),
        }
    )
    return result


@router.post("/oauth/refresh", dependencies=[Depends(require_settings_super_admin)])
def oauth_refresh() -> dict[str, Any]:
    settings = _settings()
    try:
        data = bilibili_api.refresh_access_token(
            base_url=settings.bilibili_base_url or bilibili_api.DEFAULT_BASE_URL,
            refresh_token=settings.bilibili_refresh_token,
            timeout=int(settings.bilibili_timeout_sec or 30),
        )
    except bilibili_api.BilibiliApiError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    fields = bilibili_api.token_expiry_fields(data)
    compat_update_runtime_settings(fields)
    fresh = _settings()
    result = _token_status(fresh, message="访问令牌已刷新并保存")
    result.update(
        {
            "token_type": str(data.get("token_type") or "Bearer"),
            "expires_in": int(data.get("expires_in") or 86400),
            "scope": str(data.get("scope") or ""),
        }
    )
    return result


@router.get("/oauth/accounts", dependencies=[Depends(require_settings_super_admin)])
def oauth_accounts() -> dict[str, Any]:
    settings = _settings()
    client = _client(settings)
    subject_type = str(settings.bilibili_subject_type or "").strip()
    subject_id = str(settings.bilibili_subject_id or "").strip()
    try:
        subjects: list[dict[str, Any]] = []
        if not (subject_type and subject_id):
            raw_subjects = client.list_subjects()
            subjects = [
                {
                    "subject_type": item.get("subject_type"),
                    "subject_id": item.get("subject_id"),
                    "subject_name": item.get("subject_name") or "",
                }
                for item in raw_subjects
            ]
        accounts = client.list_all_advertisers(subjects=subjects)
    except bilibili_api.BilibiliApiError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    safe_accounts = [
        {
            "account_id": item.get("account_id"),
            "account_name": item.get("account_name") or "",
            "account_role": item.get("account_role"),
            "subject_type": item.get("subject_type"),
            "subject_id": item.get("subject_id"),
        }
        for item in accounts
    ]
    return {
        "subjects": subjects,
        "accounts": safe_accounts,
        "count": len(safe_accounts),
        "subject_type": subject_type,
        "subject_id": subject_id,
    }
