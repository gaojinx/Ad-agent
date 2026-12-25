"""主应用与域路由共享的接口层助手（从 main.py 下沉，避免路由间相互导入）。

- require_credits     AI 调用前的积分拦截（402/503）
- 用户目录与组织范围   会话/任务列表的归属人展示与可见范围
"""

from __future__ import annotations

# ruff: noqa: E402
import time
from typing import Any

from fastapi import HTTPException, Request, Response

from app.config import get_settings  # noqa: F401 - 兼容测试 monkeypatch app.api_common.get_settings
from app.core import auth as auth_store
from app.core import credits as credit_store
from app.core.credits import CreditStorageError, InsufficientCreditsError


def require_credits(user_id: str) -> None:
    """AI 调用前的积分拦截：余额为 0 直接 402，不发起任何模型调用。"""
    try:
        credit_store.ensure_can_use(user_id)
    except InsufficientCreditsError as exc:
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except CreditStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


_USER_DIR_CACHE: tuple[float, dict[str, str], dict[str, str]] | None = None
_USER_DIR_TTL = 5.0


def _user_directory() -> tuple[dict[str, str], dict[str, str]]:
    """账号 id → 用户名 / 角色；列表页逐行调用，5 秒内复用一次查询结果。"""
    global _USER_DIR_CACHE
    now = time.time()
    cached = _USER_DIR_CACHE
    if cached and now - cached[0] < _USER_DIR_TTL:
        return cached[1], cached[2]
    try:
        users = auth_store.list_users()
        names = {user.id: user.username for user in users}
        roles = {user.id: user.role for user in users}
    except Exception:  # 账号体系不可用时不阻断业务列表
        names, roles = {}, {}
    _USER_DIR_CACHE = (now, names, roles)
    return names, roles


def org_scope_ids(user: auth_store.User) -> set[str] | None:
    """当前用户可见的账号范围：超管/单机模式返回 None（全部），否则为本组织成员 id 集合。"""
    if not settings().auth_enabled or auth_store.is_super_admin(user.role):
        return None
    org_id = user.org_id or auth_store.DEFAULT_ORG_ID
    return {item.id for item in auth_store.list_users() if (item.org_id or auth_store.DEFAULT_ORG_ID) == org_id}


def user_names() -> dict[str, str]:
    """账号 id → 用户名，用于会话/任务列表展示归属人。"""
    return _user_directory()[0]


def user_roles() -> dict[str, str]:
    """账号 id → 角色，列表里据此渲染管理员/普通用户头像。"""
    return _user_directory()[1]


def sees_all_tasks(user: auth_store.User) -> bool:
    """未启用登录（单机模式）或管理员及以上可以看全部任务。"""
    return not settings().auth_enabled or auth_store.is_admin_role(user.role)


# ---------------------------------------------------------------- 共享请求助手（从 main.py 下沉，供各域路由复用）
AUTH_COOKIE = "ad_agent_token"


def cors_origins() -> list[str]:
    origins = [item.strip() for item in settings().cors_origins.split(",") if item.strip()]
    return ["*"] if not origins or "*" in origins else origins


def client_ip(request: Request) -> str:
    """限流用客户端标识。

    只有显式开启 trust_proxy_headers 才读取转发头，否则一律用 TCP 对端地址，
    避免客户端自带 X-Forwarded-For 伪造不同 IP 绕过限流。转发头只取最右侧
    一项（最近一层可信代理追加的地址），左侧可被客户端随意伪造。
    """
    if settings().trust_proxy_headers:
        real_ip = request.headers.get("x-real-ip", "").strip()
        if real_ip:
            return real_ip
        forwarded = request.headers.get("x-forwarded-for", "")
        last = forwarded.split(",")[-1].strip()
        if last:
            return last
    return request.client.host if request.client else "-"


def mask_secret(secret: str) -> str:
    if not secret:
        return ""
    if len(secret) <= 8:
        return "*" * len(secret)
    return f"{secret[:4]}****{secret[-4:]}"


def redact_secrets(message: str) -> str:
    """把错误信息里可能出现的数据库口令替换掉，避免经 /health 外泄。"""
    current = settings()
    text = str(message or "")
    for secret in (current.mysql_password_ro, current.mysql_password_rw):
        if secret and len(secret) >= 4:
            text = text.replace(secret, "******")
    return text


def user_public(user: auth_store.User) -> dict[str, Any]:
    """账号公开信息 + 积分余额（前端头像/列表/顶栏共用同一份结构）。"""
    public = user.as_public()
    try:
        info = credit_store.balance_info(user.id)
    except Exception:
        info = {"balance_tokens": 0, "credits": 0.0, "total_granted_credits": 0.0,
                "total_used_credits": 0.0, "exempt": False}
    public.update(
        {
            "credits": info.get("credits", 0.0),
            "credit_tokens": info.get("balance_tokens", 0),
            "credits_exempt": bool(info.get("exempt", False)),
            "total_used_credits": info.get("total_used_credits", 0.0),
        }
    )
    return public


def auth_cookie_max_age() -> int:
    return max(1, settings().auth_token_ttl_hours) * 3600


def set_auth_cookie(response: Response, request: Request, token: str) -> None:
    if not token:
        return
    response.set_cookie(
        AUTH_COOKIE,
        token,
        max_age=auth_cookie_max_age(),
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
    )


def bearer_token(authorization: str | None) -> str:
    scheme, _, provided = (authorization or "").partition(" ")
    return provided.strip() if scheme.lower() == "bearer" else ""


def public_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"


# ---------------------------------------------------------------- 兼容层：测试常 monkeypatch app.main 上的配置/模型助手
def settings():
    """取当前配置：兼容 app.main / app.api_common 上 get_settings 被测试替换的情况。"""
    import sys

    from app.config import get_settings as _orig

    for modname in ("app.main", "app.api_common"):
        mod = sys.modules.get(modname)
        if mod is None:
            continue
        getter = getattr(mod, "get_settings", None)
        if getter is not None and getter is not _orig:
            return getter()
    return _orig()


def _main_override(name: str, fallback: Any) -> Any:
    """若 app.main 上同名属性被测试替换过则返回替换值，否则返回 fallback。"""
    import sys

    main_mod = sys.modules.get("app.main")
    if main_mod is not None:
        value = getattr(main_mod, name, None)
        if value is not None and value is not fallback:
            return value
    return fallback


class _CompatProxy:
    """按名解析：优先 app.main 上被替换的实例/函数，否则用默认对象。"""

    def __init__(self, name: str, fallback: Any) -> None:
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_fallback", fallback)

    def _target(self) -> Any:
        return _main_override(
            object.__getattribute__(self, "_name"),
            object.__getattribute__(self, "_fallback"),
        )

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._target(), attr)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._target()(*args, **kwargs)


from app.config import (  # noqa: E402
    model_profiles as _orig_model_profiles,
)
from app.config import (
    update_runtime_settings as _orig_update_runtime_settings,
)
from app.config import (
    video_model_profile as _orig_video_model_profile,
)
from app.config import (
    vision_model_profile as _orig_vision_model_profile,
)
from app.core.attachments import parse_video_file as _orig_parse_video_file  # noqa: E402
from app.core.graph import (  # noqa: E402
    stream_agent as _orig_stream_agent,
)
from app.core.llm import (  # noqa: E402
    list_available_models_catalog as _orig_list_models_catalog,
)
from app.core.llm import (
    llm_client as _orig_llm_client,
)

compat_llm_client = _CompatProxy("llm_client", _orig_llm_client)
compat_list_available_models_catalog = _CompatProxy(
    "list_available_models_catalog", _orig_list_models_catalog
)
compat_model_profiles = _CompatProxy("model_profiles", _orig_model_profiles)
compat_update_runtime_settings = _CompatProxy(
    "update_runtime_settings", _orig_update_runtime_settings
)
compat_video_model_profile = _CompatProxy("video_model_profile", _orig_video_model_profile)
compat_vision_model_profile = _CompatProxy("vision_model_profile", _orig_vision_model_profile)
compat_stream_agent = _CompatProxy("stream_agent", _orig_stream_agent)
compat_parse_video_file = _CompatProxy("parse_video_file", _orig_parse_video_file)
