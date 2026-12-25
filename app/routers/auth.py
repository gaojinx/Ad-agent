"""账号域路由：登录注册 / 账号管理 / 组织 / MFA / 积分 / 偏好。。

从 main.py 按领域拆分（行为不变）；核心逻辑在 app/core 模块。
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api_common import (
    AUTH_COOKIE as _AUTH_COOKIE,
)
from app.api_common import (
    auth_cookie_max_age as _auth_cookie_max_age,
)
from app.api_common import (
    bearer_token as _bearer_token,
)
from app.api_common import (
    client_ip as _client_ip,
)
from app.api_common import (
    set_auth_cookie as _set_auth_cookie,
)
from app.api_common import (
    settings as _settings,
)
from app.api_common import (
    user_names as _user_names,
)
from app.api_common import (
    user_public as _user_public,
)
from app.core import auth as auth_store
from app.core import credits as credit_store
from app.core import (
    deploy,
)
from app.core import preferences as preference_store
from app.core.api_auth import (
    _request_user,
    current_user,
    memory_user,
    require_api_token,
    require_settings_token,
    require_super_admin,
)
from app.core.credits import CreditStorageError
from app.core.ratelimit import rate_limiter

logger = logging.getLogger("ad_agent.http")

router = APIRouter()


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=64)
    captcha_id: str = Field(..., min_length=8, max_length=64)
    captcha_code: str = Field(..., min_length=4, max_length=8)
    # 已开启二次验证的账号需要填写手机验证器 6 位动态码
    mfa_code: str = Field(default="", max_length=8)


class MfaCodeRequest(BaseModel):
    code: str = Field(..., min_length=6, max_length=8)


class OrgCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=32)


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=64)
    password: str = Field(..., min_length=6, max_length=64)
    captcha_id: str = Field(..., min_length=8, max_length=64)
    captcha_code: str = Field(..., min_length=4, max_length=8)
    invite_code: str = Field(default="", max_length=64)


class PasswordChangeRequest(BaseModel):
    old_password: str = Field(..., min_length=1, max_length=64)
    new_password: str = Field(..., min_length=6, max_length=64)


class UserCreateRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=64)
    password: str = Field(..., min_length=6, max_length=64)
    role: Literal["super_admin", "admin", "user"] = "user"
    org_id: str = Field(default="default", max_length=40)
    # 创建时直接分配的初始积分（可选，不填为 0）
    initial_credits: float | None = Field(default=None, ge=0, le=1_000_000)


class UserUpdateRequest(BaseModel):
    role: Literal["super_admin", "admin", "user"] | None = None
    status: Literal["active", "disabled"] | None = None
    password: str | None = Field(default=None, min_length=0, max_length=64)
    org_id: str | None = Field(default=None, max_length=40)


class CreditGrantRequest(BaseModel):
    """超级管理员给用户分配（正数）或扣回（负数）积分。"""

    credits: float = Field(..., ge=-1_000_000, le=1_000_000)
    note: str = Field(default="", max_length=200)


class UserPreferencesPatch(BaseModel):
    theme: Literal["light", "dark", "system"] | None = None
    thinking_mode: Literal["fast", "deep", "auto"] | None = None
    send_key: Literal["enter", "ctrl_enter"] | None = None
    auto_scroll: bool | None = None
    reasoning_expanded: bool | None = None
    default_page: Literal["chat", "dashboard", "tasks", "automation", "skills"] | None = None
    table_page_size: int | None = None
    table_density: Literal["comfortable", "compact"] | None = None
    reduced_motion: bool | None = None
    show_trace_rows: bool | None = None
    sider_collapsed: bool | None = None
    onboarding_seen: bool | None = None
    dashboard_view: dict[str, Any] | None = None
    known_auto_skills: list[str] | None = None
    notified_task_failures: list[str] | None = None


@router.get("/auth/config")
def auth_config() -> dict[str, Any]:
    """登录页启动信息：是否启用账号体系 / 是否开放注册（公开端点，不含敏感数据）。"""
    settings = _settings()
    return {
        "auth_enabled": settings.auth_enabled,
        "captcha_ttl_sec": settings.auth_captcha_ttl_sec,
        "token_ttl_hours": settings.auth_token_ttl_hours,
        "register_enabled": bool(getattr(settings, "auth_register_enabled", True)),
        "register_bonus_credits": credit_store.register_bonus_credits(),
        "register_invite_required": bool(
            str(getattr(settings, "auth_register_invite_code", "") or "").strip()
        ),
        "tokens_per_credit": credit_store.TOKENS_PER_CREDIT,
        # 密码策略（前端注册/改密提示与本地校验对齐后端）
        "password_min_length": max(6, int(getattr(settings, "auth_password_min_length", 6) or 6)),
        "password_require_complexity": bool(
            getattr(settings, "auth_password_require_complexity", False)
        ),
        # 本轮部署标识：前端据此在新部署后的首次进入重新展示一次新手引导
        "deploy_id": deploy.current(),
    }


@router.get("/auth/captcha")
def auth_captcha() -> dict[str, Any]:
    """生成一次性图形验证码，返回 SVG 文本与 captcha_id。"""
    return auth_store.create_captcha()


@router.post("/auth/login")
def auth_login(payload: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
    """用户名 + 密码 + 图形验证码登录；同时下发 HttpOnly Cookie。"""
    try:
        user, token, first_login = auth_store.login_with_first(
            payload.username,
            payload.password,
            payload.captcha_id,
            payload.captcha_code,
            payload.mfa_code,
        )
    except ValueError as exc:
        logger.info("登录失败 username=%s", payload.username[:64])
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    _set_auth_cookie(response, request, token)
    return {
        "token": token,
        "user": _user_public(user),
        "expires_in": _auth_cookie_max_age(),
        "cookie": True,
        "first_login": first_login,
    }


@router.post("/auth/register")
def auth_register(payload: RegisterRequest, request: Request, response: Response) -> dict[str, Any]:
    """自助注册：注册即普通用户并赠送注册积分（默认 10 积分），成功后直接登录（下发 Cookie）。"""
    settings = _settings()
    client = _client_ip(request)
    daily_limit = max(0, int(getattr(settings, "auth_register_daily_limit_per_ip", 0) or 0))
    daily_bucket = f"register:day:ip:{client}"
    if daily_limit > 0 and rate_limiter.count(daily_bucket, 86400) >= daily_limit:
        raise HTTPException(status_code=429, detail="今日注册次数已达上限，请明天再试")
    try:
        user, token = auth_store.register(
            payload.username,
            payload.password,
            payload.captcha_id,
            payload.captcha_code,
            invite_code=payload.invite_code,
        )
    except ValueError as exc:
        logger.info("注册失败 username=%s", payload.username[:64])
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if daily_limit > 0:
        # 只有注册成功才计入每日限额，避免验证码输错等失败尝试耗尽配额
        rate_limiter.hit(daily_bucket, daily_limit, window_sec=86400)
    _set_auth_cookie(response, request, token)
    logger.info("新用户注册 username=%s", user.username)
    return {
        "token": token,
        "user": _user_public(user),
        "expires_in": _auth_cookie_max_age(),
        "cookie": True,
        "first_login": True,
        "bonus_credits": credit_store.register_bonus_credits(),
    }


@router.post("/auth/session")
def auth_promote_session(request: Request, response: Response) -> dict[str, Any]:
    """把请求头里的令牌换成 HttpOnly Cookie，供旧版前端一次性迁移登录态。"""
    user = _request_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    token = request.headers.get("X-Auth-Token") or _bearer_token(
        request.headers.get("Authorization")
    )
    _set_auth_cookie(response, request, token)
    return {"ok": bool(token), "cookie": bool(token), "user": _user_public(user)}


@router.get("/auth/me")
def auth_me(user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    return {"user": _user_public(user)}


@router.get("/auth/preferences", dependencies=[Depends(require_api_token)])
def auth_read_preferences(user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """当前账号的界面偏好与提醒去重状态（按账号入库，换浏览器不丢）。"""
    return {"preferences": preference_store.get_preferences(user_id)}


@router.patch("/auth/preferences", dependencies=[Depends(require_api_token)])
def auth_update_preferences(
    payload: UserPreferencesPatch,
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    """增量更新当前账号偏好；只接受白名单字段，未知字段忽略。"""
    patch = payload.model_dump(exclude_none=True, exclude_unset=True)
    try:
        prefs = preference_store.update_preferences(user_id, patch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"preferences": prefs}


@router.get("/auth/orgs", dependencies=[Depends(require_api_token)])
def auth_list_orgs(user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    """组织列表：登录用户可读组织 id/名称/人数（用于用户管理、归属展示）。"""
    return {"items": auth_store.list_orgs()}


@router.post("/auth/orgs", dependencies=[Depends(require_settings_token)], status_code=201)
def auth_create_org(
    payload: OrgCreateRequest,
    admin: auth_store.User = Depends(require_super_admin),
) -> dict[str, Any]:
    """新建组织：仅超级管理员可用。"""
    try:
        org = auth_store.create_org(payload.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"org": org, "items": auth_store.list_orgs()}


@router.patch("/auth/orgs/{org_id}", dependencies=[Depends(require_settings_token)])
def auth_rename_org(
    org_id: str,
    payload: OrgCreateRequest,
    admin: auth_store.User = Depends(require_super_admin),
) -> dict[str, Any]:
    """重命名组织（仅超级管理员，默认组织不可改名）。"""
    try:
        org = auth_store.rename_org(org_id, payload.name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"org": org, "items": auth_store.list_orgs()}


@router.delete("/auth/orgs/{org_id}", dependencies=[Depends(require_settings_token)])
def auth_delete_org(
    org_id: str,
    admin: auth_store.User = Depends(require_super_admin),
) -> dict[str, Any]:
    """删除空组织（仅超级管理员；默认组织与仍有成员的组织不可删除）。"""
    try:
        auth_store.delete_org(org_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"deleted": True, "id": org_id, "items": auth_store.list_orgs()}


@router.post("/auth/mfa/setup")
def auth_mfa_setup(user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    """生成 TOTP 密钥与 otpauth 链接（尚未启用，需用动态验证码确认）。"""
    try:
        return auth_store.mfa_setup(user.id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/auth/mfa/enable")
def auth_mfa_enable(
    payload: MfaCodeRequest, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    """校验验证器动态码后启用二次验证。"""
    try:
        updated = auth_store.mfa_enable(user.id, payload.code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"user": _user_public(updated)}


@router.post("/auth/mfa/disable")
def auth_mfa_disable(
    payload: MfaCodeRequest, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    """校验动态码后关闭二次验证。"""
    try:
        updated = auth_store.mfa_disable(user.id, payload.code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"user": _user_public(updated)}


@router.post("/auth/password")
def auth_change_password(
    payload: PasswordChangeRequest,
    response: Response,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """本人修改密码：校验旧密码，成功后旧令牌全部失效，需要重新登录。"""
    try:
        auth_store.change_password(user.id, payload.old_password, payload.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    response.delete_cookie(_AUTH_COOKIE, path="/")
    return {"ok": True, "relogin": True}


@router.post("/auth/logout")
def auth_logout(response: Response, user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    """退出登录：清除 HttpOnly Cookie，客户端同时丢弃本地令牌。"""
    response.delete_cookie(_AUTH_COOKIE, path="/")
    return {"ok": True, "user": _user_public(user)}


@router.post("/auth/logout-all")
def auth_logout_all(response: Response, user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    """退出全部设备：提升 token_version，使该账号所有已签发令牌立即失效。"""
    updated = auth_store.revoke_all_sessions(user.id)
    response.delete_cookie(_AUTH_COOKIE, path="/")
    return {"ok": True, "relogin": True, "user": _user_public(updated or user)}


@router.get("/auth/credits/me")
def auth_my_credits(
    limit: int = Query(default=20, ge=1, le=100),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """当前账号的积分余额、最近流水与本月用量汇总（顶栏积分弹层用）。"""
    summary = credit_store.monthly_summary(user.id)
    return {
        "balance": credit_store.balance_info(user.id),
        "logs": credit_store.list_logs(user.id, limit),
        "monthly": summary,
    }


@router.get("/auth/credits/summary")
def auth_credit_summary(
    user_id: str = Query(default="", max_length=40),
    month: str = Query(default="", max_length=7),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """月度积分用量汇总（按模型维度）：超管可查任意/全站，其他人只能查自己。"""
    target = user_id.strip() if auth_store.is_super_admin(user.role) else user.id
    try:
        return credit_store.monthly_summary(target or None, month.strip() or None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/auth/users/{user_id}/credits", dependencies=[Depends(require_settings_token)])
def auth_grant_credits(
    user_id: str,
    payload: CreditGrantRequest,
    admin: auth_store.User = Depends(require_super_admin),
) -> dict[str, Any]:
    """分配（正数）或扣回（负数）用户积分：仅超级管理员可用。"""
    target = auth_store.get_user(user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if target.role == "super_admin":
        raise HTTPException(
            status_code=400, detail="超级管理员不限额度且用量照常记录，无需分配或扣回积分"
        )
    try:
        result = credit_store.grant(
            user_id,
            payload.credits,
            operator_id=admin.id,
            operator_name=admin.username,
            note=payload.note,
            kind="grant",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except CreditStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    logger.info(
        "积分分配 operator=%s target=%s delta=%s balance_tokens=%s",
        admin.username,
        target.username,
        payload.credits,
        result.get("balance_tokens"),
    )
    return {"user": _user_public(target), "result": result}


@router.get("/auth/credits/logs")
def auth_credit_logs(
    user_id: str = Query(default="", max_length=40),
    limit: int = Query(default=50, ge=1, le=200),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """积分流水：超级管理员可查任意用户（留空为全部），其他人只能查自己。"""
    if auth_store.is_super_admin(user.role):
        target = user_id.strip()
    else:
        target = user.id
    items = credit_store.list_logs(target, limit)
    names = _user_names()
    for item in items:
        item["user_name"] = names.get(item.get("user_id", ""), "")
    return {"items": items, "count": len(items)}


@router.get("/auth/users", dependencies=[Depends(require_settings_token)])
def auth_users(admin: auth_store.User = Depends(require_super_admin)) -> dict[str, Any]:
    items = [_user_public(item) for item in auth_store.list_users()]
    return {"items": items, "count": len(items)}


@router.post("/auth/users", dependencies=[Depends(require_settings_token)], status_code=201)
def auth_create_user(
    payload: UserCreateRequest,
    admin: auth_store.User = Depends(require_super_admin),
) -> dict[str, Any]:
    try:
        user = auth_store.create_user(
            payload.username, payload.password, payload.role, org_id=payload.org_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if payload.initial_credits and payload.initial_credits > 0:
        try:
            credit_store.grant(
                user.id,
                payload.initial_credits,
                operator_id=admin.id,
                operator_name=admin.username,
                note="创建用户时分配",
                kind="grant",
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except CreditStorageError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"user": _user_public(user)}


@router.patch("/auth/users/{user_id}", dependencies=[Depends(require_settings_token)])
def auth_update_user(
    user_id: str,
    payload: UserUpdateRequest,
    admin: auth_store.User = Depends(require_super_admin),
) -> dict[str, Any]:
    try:
        user = auth_store.update_user(
            user_id,
            role=payload.role,
            status=payload.status,
            password=payload.password,
            # 超管重置密码后，对方下次登录必须先改掉临时密码
            must_change_password=True if payload.password else None,
            org_id=payload.org_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    return {"user": _user_public(user)}


@router.post("/auth/users/{user_id}/mfa/reset", dependencies=[Depends(require_settings_token)])
def auth_reset_user_mfa(
    user_id: str,
    admin: auth_store.User = Depends(require_super_admin),
) -> dict[str, Any]:
    """超级管理员重置某账号的二次验证（手机丢失等无法登录时使用）。"""
    try:
        user = auth_store.reset_mfa(user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    logger.info("超级管理员重置二次验证 operator=%s target=%s", admin.username, user.username)
    return {"user": _user_public(user)}


@router.delete("/auth/users/{user_id}", dependencies=[Depends(require_settings_token)])
def auth_delete_user(
    user_id: str,
    admin: auth_store.User = Depends(require_super_admin),
) -> dict[str, Any]:
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="不能删除当前登录的超级管理员账号")
    try:
        ok = auth_store.delete_user(user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=404, detail="用户不存在")
    return {"deleted": True, "id": user_id}
