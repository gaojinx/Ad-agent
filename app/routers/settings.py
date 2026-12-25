"""系统配置域路由：模型配置 / 连通性测试 / 联网检索 / 通知 / MCP 服务。。

从 main.py 按领域拆分（行为不变）；核心逻辑在 app/core 模块。
"""

from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api_common import (
    compat_list_available_models_catalog,
    compat_llm_client,
    compat_model_profiles,
    compat_update_runtime_settings,
    compat_video_model_profile,
    compat_vision_model_profile,
)
from app.api_common import (
    mask_secret as _mask_secret,
)
from app.api_common import (
    redact_secrets as _redact_secrets,
)
from app.api_common import (
    settings as _settings,
)
from app.config import (
    ROLE_CAPABILITY_RULES,
    active_context_window,
    active_model_profile,
    model_has_capability,
    model_profile_by_name,
    normalize_model_capabilities,
    role_capability_error,
)
from app.core import (
    bilibili_api,
    db,
    mcp_hub,
    security,
    web_search,
)
from app.core import credits as credit_store
from app.core import notifier as notify_channel
from app.core.api_auth import (
    _request_user,
    require_settings_super_admin,
)
from app.core.llm import ModelListError

logger = logging.getLogger("ad_agent.http")

router = APIRouter()


def _settings_payload() -> dict[str, Any]:
    """测试兼容：若 app.main._settings_payload 被替换过则优先使用它。"""
    import sys

    main_mod = sys.modules.get("app.main")
    override = getattr(main_mod, "_settings_payload", None) if main_mod is not None else None
    if override is not None and override is not _settings_payload:
        return override()
    return _settings_payload_impl()



class ModelProfileUpdate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    # 改名前的配置名：用于按旧名称找回已保存的 API Key，避免改名保存时密钥丢失
    original_name: str | None = Field(default=None, max_length=64)
    base_url: str = Field(..., max_length=255)
    model: str = Field(..., max_length=128)
    api_key: str | None = Field(default=None, max_length=255, description="留空表示不修改")
    timeout_sec: int = Field(default=60, ge=5, le=300)
    context_window: int = Field(default=128000, ge=2048, le=2000000)
    # 计费权重：1.0 = 按原始 tokens 计费，2.0 = 同样 tokens 扣 2 倍额度
    credit_weight: float = Field(default=1.0, ge=0.1, le=20.0)
    # 支持能力：text 文本对话 / vision 图片视觉 / video 视频理解；不传沿用已保存值或默认 text
    capabilities: list[str] | None = Field(default=None, max_length=3)


class ModelKeyUpdate(BaseModel):
    """填写模型 API Key 后立即保存，不需要等整页设置保存。"""

    name: str = Field(..., min_length=1, max_length=64)
    api_key: str = Field(..., min_length=1, max_length=255)


class WebSearchKeyUpdate(BaseModel):
    """填写联网搜索 API Key 后立即保存（不下发、不回显完整密钥）。"""

    provider: str = Field(default="", max_length=32)
    api_key: str = Field(..., min_length=1, max_length=255)


class ModelListRequest(BaseModel):
    """从 OpenAI 兼容服务读取模型列表；编辑已有配置时可用已保存密钥。"""

    base_url: str = Field(..., min_length=1, max_length=255)
    api_key: str = Field(default="", max_length=255)
    profile_name: str | None = Field(default=None, max_length=64)


class SettingsTestRequest(BaseModel):
    """测试单条模型配置；不传时测试当前激活模型。"""

    profile_name: str | None = Field(default=None, max_length=64)
    base_url: str | None = Field(default=None, max_length=255)
    api_key: str | None = Field(default=None, max_length=255)
    model: str | None = Field(default=None, max_length=128)
    timeout_sec: int | None = Field(default=None, ge=5, le=300)


class SettingsUpdate(BaseModel):
    llm_base_url: str | None = Field(default=None, max_length=255)
    llm_api_key: str | None = Field(default=None, max_length=255)
    llm_model: str | None = Field(default=None, max_length=128)
    llm_timeout_sec: int | None = Field(default=None, ge=5, le=300)
    llm_models: list[ModelProfileUpdate] | None = Field(default=None, max_length=20)
    llm_active_model: str | None = Field(default=None, max_length=64)
    llm_vision_profile: str | None = Field(default=None, max_length=64)
    llm_video_profile: str | None = Field(default=None, max_length=64)
    llm_web_profile: str | None = Field(default=None, max_length=64)
    llm_fallback_profile: str | None = Field(default=None, max_length=64)
    web_search_enabled: bool | None = None
    web_search_provider: str | None = Field(default=None, max_length=32)
    web_search_api_key: str | None = Field(default=None, max_length=255)
    web_search_keys: dict[str, str] | None = None
    web_search_max_results: int | None = Field(default=None, ge=1, le=20)
    web_search_recency: str | None = Field(default=None, max_length=32)
    web_search_doubao_model: str | None = Field(default=None, max_length=128)
    vision_model: str | None = Field(default=None, max_length=128)
    sql_timeout_sec: int | None = Field(default=None, ge=1, le=120)
    sql_max_rows: int | None = Field(default=None, ge=1, le=5000)
    mysql_host: str | None = Field(default=None, max_length=255)
    mysql_port: int | None = Field(default=None, ge=1, le=65535)
    mysql_db: str | None = Field(default=None, max_length=64)
    # MCP 网关（热生效；Key 管理走 /mcp/gateway/keys 专用接口。
    # 注意 DATA_CHANNEL 不在此列：graph 按 lru_cache 编译，切通道需改 .env 后重启）
    mcp_gateway_enabled: bool | None = None
    mcp_gateway_rate_per_min: int | None = Field(default=None, ge=0, le=100000)
    mcp_gateway_allowed_hosts: str | None = Field(default=None, max_length=512)
    # 强制改密开关（热生效）：关闭后退回「仅提醒不拦截」
    auth_force_password_change: bool | None = None
    # 通知外发地址；留空表示不修改，"-" 表示清除（前端只回显掩码）
    notify_webhook_url: str | None = Field(default=None, max_length=1024)
    # 通知外发开关：关闭后保留地址，仅停止自动外发（站内通知照常记录）
    notify_webhook_enabled: bool | None = None
    # 真实巨量引擎 API（在数据源页面配置；令牌留空表示保留已保存值）
    oceanengine_base_url: str | None = Field(default=None, max_length=255)
    oceanengine_access_token: str | None = Field(default=None, max_length=512)
    oceanengine_advertiser_id: str | None = Field(default=None, max_length=64)
    oceanengine_timeout_sec: int | None = Field(default=None, ge=5, le=120)
    # 哔哩哔哩商业化 MAPI（OAuth 2.0 + 自定义报表）；密钥类字段留空保留、"-" 清除
    bilibili_base_url: str | None = Field(default=None, max_length=255)
    bilibili_client_id: str | None = Field(default=None, max_length=128)
    bilibili_client_secret: str | None = Field(default=None, max_length=512)
    bilibili_redirect_uri: str | None = Field(default=None, max_length=500)
    bilibili_access_token: str | None = Field(default=None, max_length=2048)
    bilibili_refresh_token: str | None = Field(default=None, max_length=2048)
    bilibili_account_ids: str | None = Field(default=None, max_length=4096)
    bilibili_subject_type: str | None = Field(default=None, max_length=8)
    bilibili_subject_id: str | None = Field(default=None, max_length=64)
    bilibili_scope: str | None = Field(default=None, max_length=512)
    bilibili_timeout_sec: int | None = Field(default=None, ge=5, le=120)
    # IM 双向机器人：令牌与回复 Webhook 留空保留、"-" 清除
    im_bot_enabled: bool | None = None
    im_bot_verify_token: str | None = Field(default=None, max_length=256)
    im_bot_reply_webhook: str | None = Field(default=None, max_length=1024)
    im_bot_allowed_users: str | None = Field(default=None, max_length=1000)
    im_bot_account_username: str | None = Field(default=None, max_length=64)


LLM_KEYS = (
    "llm_base_url",
    "llm_api_key",
    "llm_model",
    "llm_timeout_sec",
    "llm_models",
    "llm_active_model",
    "llm_vision_profile",
    "llm_video_profile",
    "llm_web_profile",
    "llm_fallback_profile",
)


MYSQL_KEYS = ("mysql_host", "mysql_port", "mysql_db")


@router.get("/settings", dependencies=[Depends(require_settings_super_admin)])
def read_settings() -> dict[str, Any]:
    """设置页读取：回显当前生效配置（密钥打码）。"""
    return _settings_payload()


def _settings_payload_impl() -> dict[str, Any]:
    settings = _settings()
    active = active_model_profile(settings)
    models = [
        {
            "name": str(profile.get("name", "")),
            "base_url": str(profile.get("base_url", "")),
            "model": str(profile.get("model", "")),
            "timeout_sec": int(profile.get("timeout_sec") or 60),
            "context_window": int(
                profile.get("context_window") or settings.llm_context_window or 128000
            ),
            "credit_weight": float(profile.get("credit_weight") or 1.0),
            "capabilities": normalize_model_capabilities(profile.get("capabilities")),
            "api_key_masked": _mask_secret(str(profile.get("api_key") or "")),
            "configured": bool(profile.get("api_key")),
        }
        for profile in compat_model_profiles(settings)
    ]
    return {
        "llm_base_url": settings.llm_base_url,
        "llm_model": settings.llm_model,
        "llm_timeout_sec": settings.llm_timeout_sec,
        "llm_api_key_masked": _mask_secret(settings.llm_api_key),
        "llm_configured": settings.llm_configured,
        "llm_models": models,
        "llm_active_model": str(active.get("name", "")),
        "llm_vision_profile": settings.llm_vision_profile,
        "llm_video_profile": settings.llm_video_profile,
        "llm_web_profile": settings.llm_web_profile,
        "llm_fallback_profile": settings.llm_fallback_profile,
        "llm_context_window": active_context_window(settings),
        # 联网检索：密钥只回传掩码，开关与参数原样回传
        "web_search_enabled": bool(settings.web_search_enabled),
        "web_search_provider": settings.web_search_provider,
        "web_search_api_key_masked": _mask_secret(settings.web_search_api_key),
        "web_search_keys_masked": {
            str(name): _mask_secret(str(value))
            for name, value in (settings.web_search_keys or {}).items()
            if str(value or "").strip()
        },
        "web_search_configured": bool(
            str((settings.web_search_keys or {}).get(settings.web_search_provider) or "").strip()
            or (
                settings.web_search_provider == "bocha"
                and str(settings.web_search_api_key or "").strip()
            )
        ),
        "web_search_max_results": int(settings.web_search_max_results),
        "web_search_recency": settings.web_search_recency,
        "web_search_doubao_model": settings.web_search_doubao_model,
        "vision_model": settings.vision_model,
        "vision_configured": bool(
            (vision := compat_vision_model_profile(settings))
            and vision.get("model")
            and vision.get("base_url")
            and vision.get("api_key")
        ),
        "video_model": str((compat_video_model_profile(settings) or {}).get("model") or ""),
        "video_configured": bool(
            (video := compat_video_model_profile(settings))
            and video.get("model")
            and video.get("base_url")
            and video.get("api_key")
        ),
        "sql_timeout_sec": settings.sql_timeout_sec,
        "sql_max_rows": settings.sql_max_rows,
        "mysql_host": settings.mysql_host,
        "mysql_port": settings.mysql_port,
        "mysql_db": settings.mysql_db,
        # 通知外发：地址含密钥，只回显掩码；已配置与否单独给字段
        "notify_webhook_masked": notify_channel.mask_webhook(settings.notify_webhook_url),
        "notify_webhook_configured": bool(str(settings.notify_webhook_url or "").strip()),
        "notify_webhook_enabled": bool(getattr(settings, "notify_webhook_enabled", True)),
        "notify_webhook_platform": notify_channel.platform_of(settings.notify_webhook_url),
        # 真实巨量引擎 API：令牌只回显掩码，页面可配置
        "oceanengine_base_url": settings.oceanengine_base_url,
        "oceanengine_access_token_masked": _mask_secret(settings.oceanengine_access_token),
        "oceanengine_access_token_configured": bool(
            str(settings.oceanengine_access_token or "").strip()
        ),
        "oceanengine_advertiser_id": settings.oceanengine_advertiser_id,
        "oceanengine_timeout_sec": int(settings.oceanengine_timeout_sec or 30),
        # 哔哩哔哩 MAPI：客户端密钥与令牌只回显掩码，页面可配置
        "bilibili_base_url": settings.bilibili_base_url,
        "bilibili_client_id": settings.bilibili_client_id,
        "bilibili_client_secret_masked": _mask_secret(settings.bilibili_client_secret),
        "bilibili_client_secret_configured": bool(
            str(settings.bilibili_client_secret or "").strip()
        ),
        "bilibili_redirect_uri": settings.bilibili_redirect_uri,
        "bilibili_access_token_masked": _mask_secret(settings.bilibili_access_token),
        "bilibili_access_token_configured": bool(
            str(settings.bilibili_access_token or "").strip()
        ),
        "bilibili_refresh_token_masked": _mask_secret(settings.bilibili_refresh_token),
        "bilibili_refresh_token_configured": bool(
            str(settings.bilibili_refresh_token or "").strip()
        ),
        "bilibili_token_expires_at": settings.bilibili_token_expires_at,
        "bilibili_refresh_expires_at": settings.bilibili_refresh_expires_at,
        "bilibili_account_ids": settings.bilibili_account_ids,
        "bilibili_subject_type": settings.bilibili_subject_type,
        "bilibili_subject_id": settings.bilibili_subject_id,
        "bilibili_scope": settings.bilibili_scope,
        "bilibili_timeout_sec": int(settings.bilibili_timeout_sec or 30),
        # IM 双向机器人（令牌/回复地址只回显掩码）
        "im_bot_enabled": bool(getattr(settings, "im_bot_enabled", False)),
        "im_bot_verify_token_masked": _mask_secret(getattr(settings, "im_bot_verify_token", "")),
        "im_bot_verify_token_configured": bool(
            str(getattr(settings, "im_bot_verify_token", "") or "").strip()
        ),
        "im_bot_reply_webhook_masked": notify_channel.mask_webhook(
            getattr(settings, "im_bot_reply_webhook", "") or ""
        ),
        "im_bot_reply_webhook_configured": bool(
            str(getattr(settings, "im_bot_reply_webhook", "") or "").strip()
        ),
        "im_bot_allowed_users": str(getattr(settings, "im_bot_allowed_users", "") or ""),
        "im_bot_account_username": str(getattr(settings, "im_bot_account_username", "") or ""),
        "source": "backend",
    }


@router.post("/settings/models", dependencies=[Depends(require_settings_super_admin)])
def read_settings_models(payload: ModelListRequest) -> dict[str, Any]:
    """读取模型服务的 /models，供设置页自动填充模型名。"""
    try:
        base_url = security.validate_outbound_url(payload.base_url, field="Base URL")
    except security.UnsafeUrlError as exc:
        return {"ok": False, "models": [], "error": str(exc)}

    api_key = payload.api_key.strip()
    if not api_key and payload.profile_name:
        profile = next(
            (
                item
                for item in compat_model_profiles(_settings())
                if str(item.get("name")) == payload.profile_name
            ),
            None,
        )
        if profile:
            api_key = str(profile.get("api_key") or "")

    if not api_key:
        return {"ok": False, "models": [], "error": "请先填写 API Key", "capabilities": {}}

    try:
        models, capability_hints = compat_list_available_models_catalog(
            base_url, api_key, timeout=20.0
        )
    except ModelListError as exc:
        return {"ok": False, "models": [], "error": str(exc), "capabilities": {}}
    except Exception:
        logger.exception("读取模型列表失败")
        return {
            "ok": False,
            "models": [],
            "error": "获取模型列表失败，请稍后重试",
            "capabilities": {},
        }

    if not models:
        return {
            "ok": False,
            "models": [],
            "error": "服务返回的模型列表为空，请手动填写模型名",
            "capabilities": {},
        }
    return {
        "ok": True,
        "models": models,
        "error": "",
        "capabilities": capability_hints,
    }


def _apply_bilibili_values(values: dict[str, Any]) -> None:
    """规范化/校验哔哩哔哩 MAPI 配置（密钥类留空保留、"-" 清除）。"""
    for secret_key in (
        "bilibili_client_secret",
        "bilibili_access_token",
        "bilibili_refresh_token",
    ):
        raw = values.get(secret_key)
        if isinstance(raw, str):
            clean = raw.strip()
            if clean == "-":
                values[secret_key] = ""
            elif not clean:
                values.pop(secret_key, None)
            else:
                values[secret_key] = clean
    if values.get("bilibili_access_token") == "":
        values["bilibili_token_expires_at"] = ""
    if values.get("bilibili_refresh_token") == "":
        values["bilibili_refresh_expires_at"] = ""

    for text_field in ("bilibili_client_id", "bilibili_redirect_uri", "bilibili_scope"):
        raw_text = values.get(text_field)
        if isinstance(raw_text, str):
            values[text_field] = raw_text.strip()

    raw_base = values.get("bilibili_base_url")
    if isinstance(raw_base, str):
        clean_base = raw_base.strip().rstrip("/")
        if not clean_base:
            values.pop("bilibili_base_url", None)
        else:
            try:
                values["bilibili_base_url"] = security.validate_outbound_url(
                    clean_base, field="哔哩哔哩 MAPI 地址"
                ).rstrip("/")
            except security.UnsafeUrlError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

    current = _settings()
    for pair_field in ("bilibili_subject_type", "bilibili_subject_id"):
        raw_pair = values.get(pair_field)
        if isinstance(raw_pair, str):
            values[pair_field] = raw_pair.strip()
    eff_type = str(
        values.get("bilibili_subject_type", current.bilibili_subject_type) or ""
    ).strip()
    eff_id = str(
        values.get("bilibili_subject_id", current.bilibili_subject_id) or ""
    ).strip()
    if bool(eff_type) != bool(eff_id):
        raise HTTPException(
            status_code=400, detail="哔哩哔哩主体参数 subject_type 与 subject_id 必须成对填写"
        )
    if eff_type and eff_type not in {"1", "3"}:
        raise HTTPException(
            status_code=400,
            detail="哔哩哔哩主体类型仅支持 1（品牌银行组织）或 3（代理商）",
        )
    if eff_id and not eff_id.isdigit():
        raise HTTPException(status_code=400, detail="哔哩哔哩主体 ID 必须为数字")

    raw_ids = values.get("bilibili_account_ids")
    if isinstance(raw_ids, str):
        try:
            values["bilibili_account_ids"] = ",".join(
                bilibili_api.parse_account_ids(raw_ids)
            )
        except bilibili_api.BilibiliApiError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/settings", dependencies=[Depends(require_settings_super_admin)])
def write_settings(payload: SettingsUpdate) -> dict[str, Any]:
    values = payload.model_dump(exclude_none=True)
    # 通知外发地址：空表示保留已保存值（前端只回显掩码），"-" 表示清除
    webhook = values.get("notify_webhook_url")
    if isinstance(webhook, str):
        clean = webhook.strip()
        if clean == "-":
            values["notify_webhook_url"] = ""
        elif not clean:
            values.pop("notify_webhook_url", None)
        else:
            # SSRF 防护：通知地址不允许指向本机/内网/云元数据
            try:
                values["notify_webhook_url"] = security.validate_webhook_url(
                    clean, field="通知 Webhook 地址"
                )
            except security.UnsafeUrlError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
    api_key = values.get("llm_api_key")
    if isinstance(api_key, str) and not api_key.strip():
        values.pop("llm_api_key", None)
    # 模型地址同样做外发地址校验，与 /settings/models、/settings/test 的口径保持一致
    llm_base = values.get("llm_base_url")
    if isinstance(llm_base, str):
        clean_llm_base = llm_base.strip().rstrip("/")
        if not clean_llm_base:
            values.pop("llm_base_url", None)
        else:
            try:
                values["llm_base_url"] = security.validate_outbound_url(
                    clean_llm_base, field="模型 Base URL"
                ).rstrip("/")
            except security.UnsafeUrlError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
    # 巨量引擎 API 配置：令牌留空保留已保存值，"-" 清除；Base URL 做外发地址校验
    oe_token = values.get("oceanengine_access_token")
    if isinstance(oe_token, str):
        clean_token = oe_token.strip()
        if clean_token == "-":
            values["oceanengine_access_token"] = ""
        elif not clean_token:
            values.pop("oceanengine_access_token", None)
        else:
            values["oceanengine_access_token"] = clean_token
    oe_adv = values.get("oceanengine_advertiser_id")
    if isinstance(oe_adv, str):
        values["oceanengine_advertiser_id"] = oe_adv.strip()
    oe_base = values.get("oceanengine_base_url")
    if isinstance(oe_base, str):
        clean_base = oe_base.strip().rstrip("/")
        if not clean_base:
            values.pop("oceanengine_base_url", None)
        else:
            try:
                values["oceanengine_base_url"] = security.validate_outbound_url(
                    clean_base, field="巨量引擎 API 地址"
                ).rstrip("/")
            except security.UnsafeUrlError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
    # 哔哩哔哩 MAPI 配置：密钥/令牌留空保留，"-" 清除；Base URL 与主体参数校验
    _apply_bilibili_values(values)
    # IM 双向机器人配置：密钥类留空保留，"-" 清除
    im_token = values.get("im_bot_verify_token")
    if isinstance(im_token, str):
        clean_im_token = im_token.strip()
        if clean_im_token == "-":
            values["im_bot_verify_token"] = ""
        elif not clean_im_token:
            values.pop("im_bot_verify_token", None)
        else:
            values["im_bot_verify_token"] = clean_im_token
    im_reply = values.get("im_bot_reply_webhook")
    if isinstance(im_reply, str):
        clean_im_reply = im_reply.strip()
        if clean_im_reply == "-":
            values["im_bot_reply_webhook"] = ""
        elif not clean_im_reply:
            values.pop("im_bot_reply_webhook", None)
        else:
            try:
                values["im_bot_reply_webhook"] = security.validate_webhook_url(clean_im_reply)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
    for text_field in ("im_bot_allowed_users", "im_bot_account_username"):
        raw_text = values.get(text_field)
        if isinstance(raw_text, str):
            values[text_field] = raw_text.strip()
    # 联网检索 Key 留空表示保留已保存值（前端只回显掩码，不回传明文）
    web_key = values.get("web_search_api_key")
    if isinstance(web_key, str) and not web_key.strip():
        values.pop("web_search_api_key", None)
    keys = values.get("web_search_keys")
    if isinstance(keys, dict):
        incoming = {
            str(name): str(value).strip()
            for name, value in keys.items()
            if str(value or "").strip()
        }
        merged = dict(_settings().web_search_keys or {})
        merged.update(incoming)
        if merged:
            values["web_search_keys"] = merged
        else:
            values.pop("web_search_keys", None)

    models = values.pop("llm_models", None)
    active = values.pop("llm_active_model", None)
    if models is not None:
        existing = {
            str(item.get("name")): item for item in compat_model_profiles(_settings())
        }
        merged: list[dict[str, Any]] = []
        for item in models:
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            original_name = str(item.get("original_name") or "").strip()
            # 优先按当前名称找旧配置；模型在弹窗里改过名时按 original_name 找回，避免密钥/参数丢失
            old = existing.get(name) or (existing.get(original_name) if original_name else None) or {}
            key = str(item.get("api_key") or "").strip()
            if not key:
                key = str(old.get("api_key") or "")
            context_window = int(
                item.get("context_window")
                or old.get("context_window")
                or _settings().llm_context_window
                or 128000
            )
            raw_weight = item.get("credit_weight")
            if raw_weight is None:
                raw_weight = old.get("credit_weight", 1.0)
            try:
                credit_weight = float(raw_weight)
            except (TypeError, ValueError):
                credit_weight = 1.0
            credit_weight = max(0.1, min(credit_weight, 20.0))
            raw_capabilities = item.get("capabilities")
            if raw_capabilities is None:
                raw_capabilities = old.get("capabilities")
            profile_base = str(item.get("base_url") or "").strip().rstrip("/")
            try:
                profile_base = security.validate_outbound_url(
                    profile_base, field=f"模型「{name}」Base URL"
                ).rstrip("/")
            except security.UnsafeUrlError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            merged.append(
                {
                    "name": name,
                    "base_url": profile_base,
                    "model": str(item.get("model") or "").strip(),
                    "api_key": key,
                    "timeout_sec": int(item.get("timeout_sec") or 60),
                    "context_window": max(2048, min(context_window, 2000000)),
                    "credit_weight": round(credit_weight, 2),
                    "capabilities": normalize_model_capabilities(raw_capabilities),
                }
            )
        if not merged:
            raise HTTPException(status_code=400, detail="至少需要保留一个模型配置")
        names = {item["name"] for item in merged}
        values["llm_models"] = merged
        values["llm_active_model"] = active if active in names else merged[0]["name"]
        # 外部调用只改模型列表、未显式传角色时，清掉指向已删除配置的旧角色
        current_settings = _settings()
        for role_key in (
            "llm_vision_profile",
            "llm_video_profile",
            "llm_web_profile",
            "llm_fallback_profile",
        ):
            current_role = str(getattr(current_settings, role_key, "") or "").strip()
            if role_key not in values and current_role and current_role not in names:
                values[role_key] = ""
    elif active is not None:
        values["llm_active_model"] = active

    valid_profile_names = {
        str(item.get("name"))
        for item in (values.get("llm_models") or compat_model_profiles(_settings()))
    }
    for role_key in (
        "llm_vision_profile",
        "llm_video_profile",
        "llm_web_profile",
        "llm_fallback_profile",
    ):
        if role_key not in values:
            continue
        role_name = str(values.get(role_key) or "").strip()
        # 引用的配置被删除时自动清空，避免角色停留在不存在的档位
        values[role_key] = role_name if role_name in valid_profile_names else ""

    current_settings = _settings()
    active_name = str(
        values.get("llm_active_model") or current_settings.llm_active_model or ""
    ).strip()
    fallback_name = str(
        values.get("llm_fallback_profile")
        if "llm_fallback_profile" in values
        else current_settings.llm_fallback_profile or ""
    ).strip()
    # 兜底模型必须是另一条配置；切主模型后原兜底撞车时自动清空
    if active_name and fallback_name == active_name:
        values["llm_fallback_profile"] = ""

    # 角色能力校验：视觉/视频/文本角色必须指向已标识对应能力的模型，避免把文本模型选成视觉模型。
    # 历史配置里已经失效的角色（例如视觉模型指向的档位不再具备视觉能力）自动清空并随本次保存落盘，
    # 不阻塞切换主模型等无关修改；只有本次显式改成的无效角色、或本次改动模型能力才导致角色失效时才报错。
    role_keys = ("llm_vision_profile", "llm_video_profile", "llm_web_profile", "llm_fallback_profile")
    if "llm_models" in values or "llm_active_model" in values or any(key in values for key in role_keys):
        final_profiles = values.get("llm_models") or compat_model_profiles(current_settings)
        final_by_name = {
            str(item.get("name") or ""): item for item in final_profiles if isinstance(item, dict)
        }
        existing_profiles = compat_model_profiles(current_settings)
        for role_key, capability, _label in ROLE_CAPABILITY_RULES:
            role_name = str(
                values.get(role_key)
                if role_key in values
                else getattr(current_settings, role_key, "") or ""
            ).strip()
            if not role_name:
                continue
            profile = final_by_name.get(role_name)
            if not profile or model_has_capability(profile, capability):
                continue
            existing_role = str(getattr(current_settings, role_key, "") or "").strip()
            existing_profile = next(
                (
                    item
                    for item in existing_profiles
                    if str(item.get("name") or "") == existing_role
                ),
                None,
            )
            already_stale = bool(existing_role) and not model_has_capability(
                existing_profile, capability
            )
            explicitly_changed = role_key in values and role_name != existing_role
            if explicitly_changed or not already_stale:
                error = role_capability_error(final_profiles, {role_key: role_name})
                if error:
                    raise HTTPException(status_code=400, detail=error)
            values[role_key] = ""

    if values:
        compat_update_runtime_settings(values)
        if any(key in values for key in LLM_KEYS):
            compat_llm_client.reset()
        if any(key in values for key in MYSQL_KEYS):
            db.reset_engines()
    return _settings_payload()


@router.post("/settings/model-key", dependencies=[Depends(require_settings_super_admin)])
def save_model_api_key(payload: ModelKeyUpdate, request: Request) -> dict[str, Any]:
    """填写模型 API Key 后立即保存；只更新该配置的密钥，不依赖整页设置提交。"""
    name = payload.name.strip()
    key = payload.api_key.strip()
    if not key:
        raise HTTPException(status_code=400, detail="API Key 不能为空")
    settings = _settings()
    profiles = compat_model_profiles(settings)
    target = next((item for item in profiles if str(item.get("name") or "") == name), None)
    if target is None:
        raise HTTPException(status_code=404, detail=f"模型配置「{name}」不存在，请先保存模型配置")
    target["api_key"] = key
    compat_update_runtime_settings({"llm_models": profiles})
    compat_llm_client.reset()
    masked = _mask_secret(key)
    request.state.audit_detail = {
        "operation": "自动保存模型 API Key",
        "model": name,
        "summary": f"自动保存模型「{name}」的 API Key（{masked}）",
    }
    return {"ok": True, "name": name, "api_key_masked": masked, "configured": True}


@router.post("/settings/web-search-key", dependencies=[Depends(require_settings_super_admin)])
def save_web_search_api_key(payload: WebSearchKeyUpdate, request: Request) -> dict[str, Any]:
    """填写联网搜索 API Key 后立即保存到对应搜索源；只更新密钥，不影响其他未保存修改。"""
    key = payload.api_key.strip()
    if not key:
        raise HTTPException(status_code=400, detail="API Key 不能为空")
    settings = _settings()
    provider = (payload.provider or settings.web_search_provider or "bocha").strip().lower()
    if provider not in {"bocha", "doubao"}:
        raise HTTPException(status_code=400, detail=f"不支持的搜索源：{provider}")
    merged = dict(settings.web_search_keys or {})
    merged[provider] = key
    compat_update_runtime_settings({"web_search_keys": merged})
    masked = _mask_secret(key)
    request.state.audit_detail = {
        "operation": "自动保存联网搜索 API Key",
        "provider": provider,
        "summary": f"自动保存联网搜索源「{provider}」的 API Key（{masked}）",
    }
    return {"ok": True, "provider": provider, "api_key_masked": masked, "configured": True}


@router.post("/settings/test", dependencies=[Depends(require_settings_super_admin)])
def test_settings(
    request: Request, payload: SettingsTestRequest | None = None
) -> dict[str, Any]:
    """测试当前模型或指定的一条模型配置（不启用兜底，避免掩盖单条失败）。"""
    settings = _settings()
    profile: dict[str, Any] | None = None
    model = settings.llm_model

    if payload and (payload.base_url or payload.model):
        try:
            base_url = security.validate_outbound_url(payload.base_url or "", field="Base URL")
        except security.UnsafeUrlError as exc:
            return {
                "ok": False,
                "latency_ms": 0,
                "model": str(payload.model or "").strip(),
                "error": str(exc),
            }
        model = str(payload.model or "").strip()
        if not base_url or not model:
            return {
                "ok": False,
                "latency_ms": 0,
                "model": model,
                "error": "Base URL 和模型名不能为空",
            }
        api_key = str(payload.api_key or "").strip()
        saved: dict[str, Any] | None = None
        if payload.profile_name:
            saved = model_profile_by_name(settings, payload.profile_name)
            if saved and not api_key:
                api_key = str(saved.get("api_key") or "").strip()
        if not api_key:
            return {
                "ok": False,
                "latency_ms": 0,
                "model": model,
                "error": "请先填写 API Key",
            }
        profile = {
            "name": payload.profile_name or "临时测试",
            "base_url": base_url,
            "api_key": api_key,
            "model": model,
            "timeout_sec": int(
                payload.timeout_sec
                or (saved or {}).get("timeout_sec")
                or settings.llm_timeout_sec
            ),
        }
    elif not settings.llm_configured:
        return {"ok": False, "latency_ms": 0, "model": model, "error": "尚未配置 API Key"}

    started = time.perf_counter()
    try:
        compat_llm_client.chat(
            "你是连通性测试助手。",
            "收到请只回复：ok",
            max_tokens=256,
            profile=profile,
            allow_fallback=False,
        )
        # 超管测试模型同样记入用量流水（超管不限额度但照常统计），单机模式无登录主体则跳过
        try:
            actor = _request_user(request)
            if actor is not None and actor.id:
                credit_store.bill_ai_usage(
                    actor.id,
                    getattr(compat_llm_client, "last_usage", None),
                    model_info=getattr(compat_llm_client, "last_call_model", None),
                    note="模型连通性测试",
                )
        except Exception as bill_exc:  # noqa: BLE001 - 记账失败不影响测试结果
            logger.warning("模型连通性测试计费失败：%s", bill_exc)
    except Exception as exc:
        latency_ms = int((time.perf_counter() - started) * 1000)
        return {"ok": False, "latency_ms": latency_ms, "model": model, "error": str(exc)[:200]}
    return {
        "ok": True,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "model": model,
        "error": "",
    }


@router.post("/settings/test-db", dependencies=[Depends(require_settings_super_admin)])
def test_db_connection() -> dict[str, Any]:
    """用当前数据源配置做一次数据库连通性检查。"""
    started = time.perf_counter()
    ok, message = db.ping()
    return {
        "ok": ok,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "message": _redact_secrets(message),
    }


@router.post("/settings/web-search/test", dependencies=[Depends(require_settings_super_admin)])
def test_web_search(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """用传入或已保存的检索 Key 试跑一次联网检索。"""
    body = payload or {}
    settings = _settings()
    provider = str(body.get("provider") or settings.web_search_provider or "bocha").lower()
    api_key = str(body.get("api_key") or "").strip() or web_search._key_for(provider, settings)
    if not api_key:
        name = "火山方舟" if provider == "doubao" else "博查"
        return {"ok": False, "count": 0, "error": f"未配置{name} API Key"}
    count = int(body.get("max_results") or settings.web_search_max_results or 8)
    if provider == "doubao":
        model = str(
            body.get("model") or settings.web_search_doubao_model or ""
        ).strip()
        result = web_search._search_doubao("今天的热点新闻", api_key, count, model)
    else:
        recency = str(body.get("recency") or settings.web_search_recency or "oneMonth")
        result = web_search._search_bocha("今天的热点新闻", api_key, count, recency)
    return {
        "ok": result.ok,
        "provider": provider,
        "count": len(result.results),
        "error": result.error,
    }


@router.post("/settings/notify/test", dependencies=[Depends(require_settings_super_admin)])
def test_notify_webhook(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """测试通知外发地址：同步发一条测试消息，失败原因直接回给设置页。"""
    body = payload or {}
    url = str(body.get("url") or "").strip()
    return notify_channel.test_push(url or None)


def _mask_secret_map(raw: dict[str, str] | None) -> dict[str, str]:
    return {str(key): _mask_secret(str(value)) for key, value in (raw or {}).items()}


def _mcp_payload(server: dict[str, Any]) -> dict[str, Any]:
    """脱敏输出单个 server：env/headers 只回显掩码。"""
    return {
        "name": server.get("name", ""),
        "transport": server.get("transport", "stdio"),
        "command": server.get("command", ""),
        "args": list(server.get("args") or []),
        "env": _mask_secret_map(server.get("env")),
        "url": server.get("url", ""),
        "headers": _mask_secret_map(server.get("headers")),
        "enabled": bool(server.get("enabled", True)),
        "timeout_sec": int(server.get("timeout_sec") or 30),
        "allowed_tools": list(server.get("allowed_tools") or []),
    }


@router.get("/mcp/servers", dependencies=[Depends(require_settings_super_admin)])
def read_mcp_servers() -> dict[str, Any]:
    """MCP server 列表（env/headers 密钥打码）。"""
    return {"items": [_mcp_payload(item) for item in mcp_hub.list_servers()]}


@router.put("/mcp/servers", dependencies=[Depends(require_settings_super_admin)])
def write_mcp_servers(payload: dict[str, Any]) -> dict[str, Any]:
    """整体保存 MCP server 列表。

    env/headers 中空字符串值按 key 继承已保存的密钥（前端不回显明文，重提交不丢配置）。
    """
    raw_items = payload.get("servers")
    if not isinstance(raw_items, list):
        raise HTTPException(status_code=422, detail="请求体需要 {servers: [...]}")
    if len(raw_items) > 20:
        raise HTTPException(status_code=422, detail="最多支持 20 个 MCP 服务")

    existing = {
        str(item.get("name")): item for item in mcp_hub.list_servers()
    }
    merged: list[dict[str, Any]] = []
    names: set[str] = set()
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=422, detail="MCP 服务缺少名称")
        if name in names:
            raise HTTPException(status_code=422, detail=f"MCP 服务名称重复：{name}")
        names.add(name)
        old = existing.get(name, {})
        item = {
            "name": name,
            "transport": str(raw.get("transport") or "stdio"),
            "command": str(raw.get("command") or ""),
            "args": [str(arg) for arg in (raw.get("args") or [])][:32],
            "url": str(raw.get("url") or ""),
            "enabled": bool(raw.get("enabled", True)),
            "timeout_sec": raw.get("timeout_sec") or 30,
            "allowed_tools": [str(t) for t in (raw.get("allowed_tools") or [])][:100],
        }
        for secret_field in ("env", "headers"):
            incoming = raw.get(secret_field)
            if not isinstance(incoming, dict):
                incoming = {}
            old_map = old.get(secret_field) or {}
            preserved = {
                str(key): (str(value) if str(value) else str(old_map.get(key, "")))
                for key, value in incoming.items()
            }
            item[secret_field] = preserved
        normalized = mcp_hub.normalize_server(item)
        if normalized is None:
            raise HTTPException(
                status_code=422,
                detail=f"MCP 服务「{name}」配置不完整：stdio 需要 command，http 需要以 http(s) 开头的 url",
            )
        merged.append(normalized)

    compat_update_runtime_settings({"mcp_servers": merged})
    mcp_hub.invalidate_tool_cache()
    return {"items": [_mcp_payload(item) for item in mcp_hub.list_servers()]}


@router.post("/mcp/servers/{name}/test", dependencies=[Depends(require_settings_super_admin)])
def test_mcp_server(name: str) -> dict[str, Any]:
    """连接 MCP server 并列出工具；返回耗时与工具清单。"""
    if not any(item["name"] == name for item in mcp_hub.list_servers()):
        raise HTTPException(status_code=404, detail="MCP 服务不存在")
    return mcp_hub.test_server(name)
