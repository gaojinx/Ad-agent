"""HTTP 接口鉴权依赖：从 main.py 下沉到 core，供主应用与 MCP 网关路由共用。

- require_api_token            业务接口（登录中间件放行 / API_TOKEN）
- require_settings_token       设置与数据管理接口（管理员或 SETTINGS_TOKEN）
- require_settings_super_admin 高敏感配置接口（超级管理员或 SETTINGS_TOKEN）
- current_user / require_admin / require_super_admin / memory_user
  登录态主体解析（未启用账号体系时给本机管理员身份）
- _require_local_without_token 未配置令牌时只放行本机回环请求
- _request_user                中间件解析出的当前登录用户

行为与原先内联在 main.py 的实现完全一致；main.py 以 ``from app.core.api_auth import ...``
保持全部装饰器引用不变。
"""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request

from app.config import get_settings
from app.core import memory as memory_store
from app.core import security
from app.core.auth import User, is_admin_role, is_super_admin


def _require_local_without_token(request: Request, *, token_name: str, scope: str) -> None:
    """令牌为空时只放行本机请求，避免服务被同网段设备直接调用。"""
    if not get_settings().unauth_local_only:
        return
    host = request.client.host if request.client else None
    if security.is_loopback_host(host):
        return
    raise HTTPException(
        status_code=403,
        detail=(
            f"未配置 {token_name}：{scope}仅允许本机访问。"
            f"请在上方环境变量配置 {token_name} 后重试。"
        ),
    )


def _request_user(request: Request) -> User | None:
    """中间件解析出的当前登录用户；未启用账号体系时为 None。"""
    return getattr(request.state, "user", None)


def require_settings_token(
    request: Request,
    x_settings_token: Annotated[str | None, Header()] = None,
) -> None:
    """设置与数据管理接口：登录体系开启时要求管理员角色。"""
    if get_settings().auth_enabled:
        user = _request_user(request)
        if user is None:
            raise HTTPException(status_code=401, detail="请先登录")
        if not is_admin_role(user.role):
            raise HTTPException(status_code=403, detail="该操作仅管理员可用")
        return
    expected = get_settings().settings_token
    if not expected:
        _require_local_without_token(request, token_name="SETTINGS_TOKEN", scope="设置与数据管理接口")
        return
    if not secrets.compare_digest(x_settings_token or "", expected):
        raise HTTPException(status_code=401, detail="设置访问令牌缺失或不正确")


def require_settings_super_admin(
    request: Request,
    x_settings_token: Annotated[str | None, Header()] = None,
) -> None:
    """高敏感配置接口（模型/API Key、数据库连接、MCP、通知外发）：仅超级管理员可用。"""
    if get_settings().auth_enabled:
        user = _request_user(request)
        if user is None:
            raise HTTPException(status_code=401, detail="请先登录")
        if not is_super_admin(user.role):
            raise HTTPException(
                status_code=403,
                detail="该操作仅超级管理员可用（模型与密钥配置、数据源连接、MCP 等系统配置已收紧权限）",
            )
        return
    expected = get_settings().settings_token
    if not expected:
        _require_local_without_token(request, token_name="SETTINGS_TOKEN", scope="系统配置接口")
        return
    if not secrets.compare_digest(x_settings_token or "", expected):
        raise HTTPException(status_code=401, detail="设置访问令牌缺失或不正确")


def require_api_token(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    """业务接口：登录体系开启时由全局中间件校验登录态，这里直接放行。"""
    if get_settings().auth_enabled:
        return
    expected = get_settings().api_token
    if not expected:
        _require_local_without_token(request, token_name="API_TOKEN", scope="业务接口")
        return
    scheme, _, provided = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not secrets.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="访问令牌缺失或不正确")


def memory_user(request: Request) -> str:
    """业务数据（记忆、会话）的用户主体：登录后一律取认证用户 ID。"""
    if get_settings().auth_enabled:
        user = _request_user(request)
        if user is None:
            raise HTTPException(status_code=401, detail="请先登录")
        return user.id
    # 未启用登录时，单机演示允许浏览器设备 ID 兜底
    user_id = memory_store.normalize_user_id(request.headers.get("X-User-Id"))
    if get_settings().memory_require_user and not user_id:
        raise HTTPException(status_code=400, detail="长期记忆需要有效的用户标识")
    return user_id or "local"


def current_user(request: Request) -> User:
    """需要登录的接口依赖：返回当前用户，未启用登录时给本机管理员身份。

    单机模式的 id 与 memory_user 保持同一主体（浏览器设备 ID 或 local），
    否则会话列表/历史按 id="local" 过滤，匹配不到按设备 ID 落库的会话。
    """
    if not get_settings().auth_enabled:
        owner_id = memory_store.normalize_user_id(request.headers.get("X-User-Id")) or "local"
        return User(id=owner_id, username="local", role="admin", status="active")
    user = _request_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    return user


def require_admin(user: User = Depends(current_user)) -> User:
    if not is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="该操作仅管理员可用")
    return user


def require_super_admin(user: User = Depends(current_user)) -> User:
    """用户管理、积分分配仅超级管理员可用。"""
    if not is_super_admin(user.role):
        raise HTTPException(status_code=403, detail="该操作仅超级管理员可用")
    return user
