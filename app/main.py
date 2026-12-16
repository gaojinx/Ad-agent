"""FastAPI 入口。"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
import time
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import __version__
from app.config import (
    active_context_window,
    active_model_profile,
    get_settings,
    model_profile_by_name,
    model_profiles,
    update_runtime_settings,
    vision_model_profile,
)
from app.core import auth as auth_store
from app.core import context as context_store
from app.core import (
    dashboard,
    data_import,
    db,
    eval_report,
    exporter,
    feedback,
    freshness,
    knowledge,
    mcp_hub,
    meta_store,
    scheduler,
    security,
    stream_bus,
    web_search,
)
from app.core import memory as memory_store
from app.core import notices as notice_store
from app.core import notifier as notify_channel
from app.core.attachments import MAX_FILE_BYTES, AttachmentError, parse_upload
from app.core.data_import import DataImportError
from app.core.graph import public_response, run_agent, stream_agent, timeout_result
from app.core.llm import ModelListError, list_available_models, llm_client
from app.core.ratelimit import rate_limiter
from app.core.stream_sessions import stream_registry
from app.skills import (
    empty_skill_trash,
    list_skills,
    list_trashed_skills,
    purge_skill,
    reload_skills,
    restore_skill,
    trash_skill,
)


def _prewarm_embedding() -> None:
    """启动时后台预载本地 embedding 模型，避免首个请求承担加载与延迟。"""
    if not getattr(get_settings(), "embedding_enabled", False):
        return

    def _load() -> None:
        try:
            from app.core import meta_store

            meta_store.embedder.encode(["预热"])
        except Exception:
            pass

    threading.Thread(target=_load, name="embed-prewarm", daemon=True).start()


@asynccontextmanager
async def lifespan(_: FastAPI):
    _prewarm_embedding()
    # 老库自动补 chat_turn.request_id，让历史对话也能显示追踪码
    try:
        context_store.ensure_turn_request_id_column()
    except Exception:  # 启动不因迁移失败中断
        pass
    # 老库自动补 chat_session.pinned / deleted_at，会话置顶与回收站改为服务端持久化
    try:
        context_store.ensure_session_meta_columns()
    except Exception:  # 启动不因迁移失败中断
        pass
    # 老库自动补 chat_session.owner_id，登录后按用户隔离会话
    try:
        context_store.ensure_session_owner_column()
    except Exception:
        pass
    # 账号体系：建表 + 空库创建初始管理员 + 历史会话归属
    try:
        admin = auth_store.bootstrap_admin()
        if admin:
            context_store.claim_legacy_sessions(admin.id)
        if get_settings().auth_enabled:
            first_admin = next(
                (item for item in auth_store.list_users() if item.role == "admin"), None
            )
            if first_admin:
                context_store.claim_legacy_sessions(first_admin.id)
                # 历史定时任务没有归属时划给首个管理员，普通用户只看到自己创建的任务
                scheduler.claim_legacy_task_owners(first_admin.id)
    except Exception:  # 账号初始化失败不阻断服务启动
        pass
    # 通知中心建表：提醒不再只存在浏览器本地
    try:
        notice_store.ensure_table()
    except Exception:
        pass
    scheduler.start()
    # 文件夹半自动通道：CSV 丢 config/import_drop/ 自动入库（可 FOLDER_WATCH_ENABLED 关）
    from app.core import folder_watch

    folder_watch.start()
    try:
        yield
    finally:
        folder_watch.stop()
        await scheduler.stop()


app = FastAPI(
    title="短视频投放数据分析 Agent",
    description="自然语言取数：受控 SELECT + 结果校验 + 投放日报",
    version=__version__,
    lifespan=lifespan,
)

logger = logging.getLogger("ad_agent.http")
# 追踪码入口日志需要 INFO 级别；uvicorn 默认只给 uvicorn.* logger 配 handler
if not logger.handlers:
    _log_handler = logging.StreamHandler()
    _log_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(_log_handler)
logger.setLevel(logging.INFO)


def _cors_origins() -> list[str]:
    origins = [item.strip() for item in get_settings().cors_origins.split(",") if item.strip()]
    return ["*"] if not origins or "*" in origins else origins


_RATE_LIMIT_PATHS = {
    "/chat",
    "/chat/stream",
    "/files/parse",
    "/report",
    "/export",
    "/feedback",
    # 设置类接口会触发外部模型调用或写库，同样纳入限流
    "/settings",
    "/settings/models",
    "/settings/test",
    "/settings/test-db",
    "/settings/web-search/test",
    "/data/import",
}


def _client_ip(request: Request) -> str:
    """限流用客户端标识。

    只有显式开启 trust_proxy_headers 才读取转发头，否则一律用 TCP 对端地址，
    避免客户端自带 X-Forwarded-For 伪造不同 IP 绕过限流。转发头只取最右侧
    一项（最近一层可信代理追加的地址），左侧可被客户端随意伪造。
    """
    if get_settings().trust_proxy_headers:
        real_ip = request.headers.get("x-real-ip", "").strip()
        if real_ip:
            return real_ip
        forwarded = request.headers.get("x-forwarded-for", "")
        last = forwarded.split(",")[-1].strip()
        if last:
            return last
    return request.client.host if request.client else "-"


# ---------------------------------------------------------------- 统一错误包络
# 每请求生成追踪码：错误响应三键 {detail, code, request_id}，前端 ApiError 可按 code 分支
_ERROR_CODE_BY_STATUS = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    422: "validation_error",
    429: "rate_limited",
    500: "internal_error",
    502: "bad_gateway",
    503: "unavailable",
    504: "timeout",
}


def _error_code(status_code: int) -> str:
    return _ERROR_CODE_BY_STATUS.get(status_code, f"http_{status_code}")


@app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    """每请求生成 X-Request-Id + Prometheus 指标 + 写操作审计日志。"""
    import time as time_mod

    from app.core import audit as audit_store
    from app.core import metrics as prom

    request_id = (
        request.headers.get("x-request-id", "").strip()[:64]
        or uuid.uuid4().hex[:12]
    )
    request.state.request_id = request_id
    started = time_mod.perf_counter()
    response = await call_next(request)
    duration = time_mod.perf_counter() - started
    response.headers["X-Request-Id"] = request_id

    # Prometheus：请求计数与延迟（path 用路由模板避免高基数）
    try:
        prom.record_http(request.method, prom.route_path(request), response.status_code, duration)
    except Exception:
        pass  # 指标不能阻断请求

    # 审计：只记写操作且成功（<400）的请求；失败已有错误包络与日志
    if audit_store.should_audit(request.method, request.url.path) and response.status_code < 400:
        user = getattr(request.state, "user", None)
        audit_store.record(
            user_id=str(getattr(user, "id", "") or ""),
            username=str(getattr(user, "username", "") or ""),
            method=request.method,
            path=request.url.path,
            status_code=response.status_code,
            request_id=request_id,
        )
    return response


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    """把 FastAPI 默认 {detail} 扩展为三键包络；detail 保持原文案不变。"""
    detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "detail": detail,
            "code": _error_code(exc.status_code),
            "request_id": getattr(request.state, "request_id", ""),
        },
        headers=getattr(exc, "headers", None) or {},
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """422 校验错误：detail 保持 FastAPI 数组格式（前端 detailText 已兼容），补 code + request_id。"""
    return JSONResponse(
        status_code=422,
        content={
            "detail": exc.errors(),
            "code": "validation_error",
            "request_id": getattr(request.state, "request_id", ""),
        },
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """兜底 500：不泄内部错误，完整堆栈进日志（带追踪码）。"""
    logger.exception("unhandled error request_id=%s path=%s", getattr(request.state, "request_id", ""), request.url.path)
    return JSONResponse(
        status_code=500,
        content={
            "detail": "服务内部错误，请稍后重试",
            "code": "internal_error",
            "request_id": getattr(request.state, "request_id", ""),
        },
    )


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    settings = get_settings()
    limit = int(settings.rate_limit_per_min)
    if limit > 0 and request.method == "POST" and request.url.path in _RATE_LIMIT_PATHS:
        client = _client_ip(request)
        allowed, retry_after = rate_limiter.hit(f"ip:{client}", limit)
        if not allowed:
            logger.warning("rate limited path=%s client=%s", request.url.path, client)
            return JSONResponse(
                status_code=429,
                content={
                    "detail": f"请求过于频繁，请 {retry_after} 秒后再试",
                    "code": "rate_limited",
                    "retry_after": retry_after,
                },
                headers={"Retry-After": str(retry_after)},
            )
    return await call_next(request)


@app.middleware("http")
async def body_size_middleware(request: Request, call_next):
    """拦截超大请求体：只按声明的 Content-Length 判断，不额外读取请求流。"""
    limit = int(get_settings().max_request_bytes)
    declared = request.headers.get("content-length")
    if limit > 0 and declared:
        try:
            length = int(declared)
        except ValueError:
            return JSONResponse(status_code=400, content={"detail": "Content-Length 不合法"})
        if length > limit:
            return JSONResponse(
                status_code=413,
                content={
                    "detail": f"请求体超过 {limit // (1024 * 1024)}MB 限制",
                    "code": "payload_too_large",
                },
            )
    return await call_next(request)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    if get_settings().security_headers_enabled:
        for name, value in security.SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
    return response


# 登录守卫：开启账号体系后，除公开端点外一律要求有效登录令牌
_PUBLIC_PATHS = {
    "/health",
    "/auth/config",
    "/auth/captcha",
    "/auth/login",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/prometheus/metrics",
}
_PUBLIC_PREFIXES = ("/assets/", "/static/")

# 登录态用的 HttpOnly Cookie：令牌不再必须落在 localStorage，降低 XSS 窃取风险
_AUTH_COOKIE = "ad_agent_token"


def _auth_cookie_max_age() -> int:
    return max(1, get_settings().auth_token_ttl_hours) * 3600


def _set_auth_cookie(response: Response, request: Request, token: str) -> None:
    if not token:
        return
    response.set_cookie(
        _AUTH_COOKIE,
        token,
        max_age=_auth_cookie_max_age(),
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
    )


def _bearer_token(authorization: str | None) -> str:
    scheme, _, provided = (authorization or "").partition(" ")
    return provided.strip() if scheme.lower() == "bearer" else ""


@app.middleware("http")
async def auth_guard_middleware(request: Request, call_next):
    settings = get_settings()
    if not settings.auth_enabled or request.method == "OPTIONS":
        return await call_next(request)
    path = request.url.path
    if path in _PUBLIC_PATHS or path.startswith(_PUBLIC_PREFIXES):
        return await call_next(request)

    token = (
        request.headers.get("X-Auth-Token")
        or _bearer_token(request.headers.get("Authorization"))
        or request.cookies.get(_AUTH_COOKIE, "").strip()
    )
    user = auth_store.user_from_token(token)
    if user is None:
        return JSONResponse(
            status_code=401,
            content={"detail": "请先登录", "code": "unauthorized"},
        )
    request.state.user = user
    return await call_next(request)


# CORS 最后注册（Starlette 后注册的中间件在外层），保证 429 也带跨域头
origins = _cors_origins()
# 精确白名单时才允许携带 Cookie；通配 * 与凭据不能共存
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=origins != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatReference(BaseModel):
    """输入框显式引用的上下文项，仅用于提示词，不参与 SQL 拼接。"""

    type: Literal["skill", "metric", "table", "knowledge", "task"]
    label: str = Field(..., min_length=1, max_length=32)
    value: str = Field(..., min_length=1, max_length=64)


class SessionMetaPatch(BaseModel):
    """会话元信息：重命名、置顶；留空字段表示不修改。"""

    title: str | None = Field(default=None, max_length=128)
    pinned: bool | None = None


class NoticeCreate(BaseModel):
    """通知落库请求；id/ts 可由前端补传，用于迁移历史本地通知。"""

    id: str | None = Field(default=None, max_length=64)
    type: Literal["anomaly", "error", "skill"] = "error"
    title: str = Field(..., min_length=1, max_length=200)
    detail: str = Field(default="", max_length=500)
    ts: int | None = Field(default=None, ge=0)


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500, description="自然语言投放问题")
    request_id: str | None = Field(default=None, max_length=64)
    session_id: str | None = Field(default=None, max_length=64, description="多轮会话标识")
    attachment_ids: list[str] | None = Field(
        default=None, max_length=5, description="先调用 /files/parse 获得附件 ID"
    )
    skill: str | None = Field(default=None, max_length=64, description="显式引用的技能名")
    references: list[ChatReference] | None = Field(
        default=None, max_length=6, description="显式引用的指标 / 数据表 / 技能 / 任务"
    )
    context_seed: str | None = Field(
        default=None,
        max_length=2000,
        description="从上一段任务对话带入的最近上下文摘要",
    )
    source: str | None = Field(
        default=None, max_length=16, description="问题来源：app=软件内跳转（下钻/试问）"
    )
    thinking_mode: str = Field(
        default="fast",
        max_length=8,
        description=(
            "回答模式：fast=快速（默认），deep=深度思考，auto=按问句难度与"
            "异常/环比/行数自行判断，必要时中途升级"
        ),
    )


class ReportRequest(BaseModel):
    question: str = Field(default="生成昨日投放日报", min_length=1, max_length=500)
    attachment_ids: list[str] | None = Field(default=None, max_length=5)


class ContextMessage(BaseModel):
    role: Literal["user", "assistant"]
    text: str = Field(default="", max_length=8000)


class ContextCompactRequest(BaseModel):
    messages: list[ContextMessage] = Field(default_factory=list, max_length=20)
    task_name: str = Field(default="", max_length=64)
    task_code: str = Field(default="", max_length=16)
    max_chars: int = Field(default=1800, ge=400, le=4000)


class MemoryCreateRequest(BaseModel):
    content: str = Field(..., min_length=4, max_length=500)
    kind: Literal["preference", "profile", "instruction", "fact"] | None = None
    importance: float | None = Field(default=None, ge=0, le=1)
    ttl_days: int | None = Field(default=None, ge=1, le=3650)


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=64)
    captcha_id: str = Field(..., min_length=8, max_length=64)
    captcha_code: str = Field(..., min_length=4, max_length=8)


class UserCreateRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=64)
    password: str = Field(..., min_length=6, max_length=64)
    role: Literal["admin", "user"] = "user"


class UserUpdateRequest(BaseModel):
    role: Literal["admin", "user"] | None = None
    status: Literal["active", "disabled"] | None = None
    password: str | None = Field(default=None, min_length=0, max_length=64)


class ExportRequest(BaseModel):
    format: str = Field(..., pattern="^(csv|xlsx|docx|pdf)$")
    filename: str = Field(default="ad-agent-export", max_length=100)
    title: str = Field(default="投放数据", max_length=120)
    question: str = Field(default="", max_length=500)
    report: str = Field(default="", max_length=30000)
    date_start: str = Field(default="", max_length=20)
    date_end: str = Field(default="", max_length=20)
    columns: list[dict[str, Any]] = Field(default_factory=list, max_length=60)
    rows: list[dict[str, Any]] = Field(default_factory=list, max_length=2000)


class FeedbackRequest(BaseModel):
    request_id: str = Field(default="", max_length=64)
    question: str = Field(default="", max_length=500)
    report: str = Field(default="", max_length=8000)
    rating: str = Field(..., pattern="^(good|bad)$")
    reason: str = Field(default="", max_length=200)


class FeedbackPatchRequest(BaseModel):
    advice_quality: str | None = Field(default=None, max_length=16)
    adopted: str | None = Field(default=None, max_length=16)
    outcome: str | None = Field(default=None, max_length=16)


class ModelProfileUpdate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    base_url: str = Field(..., max_length=255)
    model: str = Field(..., max_length=128)
    api_key: str | None = Field(default=None, max_length=255, description="留空表示不修改")
    timeout_sec: int = Field(default=60, ge=5, le=300)
    context_window: int = Field(default=128000, ge=2048, le=2000000)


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
    # 通知外发地址；留空表示不修改，"-" 表示清除（前端只回显掩码）
    notify_webhook_url: str | None = Field(default=None, max_length=1024)


class SkillUpdate(BaseModel):
    enabled: bool


class McpServerPayload(BaseModel):
    """单个 MCP server 配置；env/headers 中空字符串值表示“沿用已保存值”（密钥不回显）。"""

    name: str = Field(..., min_length=1, max_length=64)
    transport: str = Field(default="stdio", pattern="^(stdio|http)$")
    command: str | None = Field(default=None, max_length=255)
    args: list[str] | None = Field(default=None, max_length=32)
    env: dict[str, str] | None = Field(default=None)
    url: str | None = Field(default=None, max_length=1024)
    headers: dict[str, str] | None = Field(default=None)
    enabled: bool = True
    timeout_sec: int = Field(default=30, ge=5, le=120)
    allowed_tools: list[str] | None = Field(default=None, max_length=100)


class ScheduledTaskPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    question: str = Field(default="生成昨日投放日报", min_length=1, max_length=500)
    frequency: str = Field(default="daily", pattern="^(daily|weekdays)$")
    time: str = Field(default="09:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    enabled: bool = True
    # 数据同步任务（execution_mode=sync）：数据源/目标表/展示名/回看天数
    sync: dict[str, Any] | None = Field(default=None)


LLM_KEYS = (
    "llm_base_url",
    "llm_api_key",
    "llm_model",
    "llm_timeout_sec",
    "llm_models",
    "llm_active_model",
    "llm_vision_profile",
    "llm_web_profile",
    "llm_fallback_profile",
)
MYSQL_KEYS = ("mysql_host", "mysql_port", "mysql_db")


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


def _request_user(request: Request) -> auth_store.User | None:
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
        if user.role != "admin":
            raise HTTPException(status_code=403, detail="该操作仅管理员可用")
        return
    expected = get_settings().settings_token
    if not expected:
        _require_local_without_token(
            request, token_name="SETTINGS_TOKEN", scope="设置与数据管理接口"
        )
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
        _require_local_without_token(
            request, token_name="API_TOKEN", scope="业务接口"
        )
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


def current_user(request: Request) -> auth_store.User:
    """需要登录的接口依赖：返回当前用户，未启用登录时给本机管理员身份。"""
    if not get_settings().auth_enabled:
        return auth_store.User(id="local", username="local", role="admin", status="active")
    user = _request_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    return user


def require_admin(user: auth_store.User = Depends(current_user)) -> auth_store.User:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="该操作仅管理员可用")
    return user


def _mask_secret(secret: str) -> str:
    if not secret:
        return ""
    if len(secret) <= 8:
        return "*" * len(secret)
    return f"{secret[:4]}****{secret[-4:]}"


def _redact_secrets(message: str) -> str:
    """把错误信息里可能出现的数据库口令替换掉，避免经 /health 外泄。"""
    settings = get_settings()
    text = str(message or "")
    for secret in (settings.mysql_password_ro, settings.mysql_password_rw):
        if secret and len(secret) >= 4:
            text = text.replace(secret, "******")
    return text


def _settings_payload() -> dict[str, Any]:
    settings = get_settings()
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
            "api_key_masked": _mask_secret(str(profile.get("api_key") or "")),
            "configured": bool(profile.get("api_key")),
        }
        for profile in model_profiles(settings)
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
            (vision := vision_model_profile(settings))
            and vision.get("model")
            and vision.get("base_url")
            and vision.get("api_key")
        ),
        "sql_timeout_sec": settings.sql_timeout_sec,
        "sql_max_rows": settings.sql_max_rows,
        "mysql_host": settings.mysql_host,
        "mysql_port": settings.mysql_port,
        "mysql_db": settings.mysql_db,
        # 通知外发：地址含密钥，只回显掩码；已配置与否单独给字段
        "notify_webhook_masked": notify_channel.mask_webhook(settings.notify_webhook_url),
        "notify_webhook_configured": bool(str(settings.notify_webhook_url or "").strip()),
        "notify_webhook_platform": notify_channel.platform_of(settings.notify_webhook_url),
        "source": "backend",
    }


@app.get("/")
def root() -> dict[str, Any]:
    return {
        "name": "ad-agent",
        "version": __version__,
        "endpoints": [
            "POST /chat",
            "POST /chat/stream",
            "POST /context/compact",
            "POST /report",
            "POST /files/parse",
            "GET /health",
            "GET /metrics",
            "GET /dashboard/summary",
            "GET /eval/summary",
            "GET /skills",
            "PUT /skills/{name}",
            "DELETE /skills/{name}",
            "POST /skills/reload",
            "GET /skills/trash",
            "POST /skills/trash/{name}/restore",
            "DELETE /skills/trash/{name}",
            "GET/PUT /settings",
            "GET/POST /tasks",
            "PUT/DELETE /tasks/{id}",
            "POST /tasks/{id}/run",
            "GET /tasks/trash",
            "POST /tasks/trash/{id}/restore",
            "DELETE /tasks/trash/{id}",
        ],
    }


@app.get("/usage/summary", dependencies=[Depends(require_settings_token)])
def usage_summary(days: int = Query(default=7, ge=1, le=30)) -> dict[str, Any]:
    """LLM 用量：近 N 天按天 tokens 与请求数（本地 trace 日志聚合）。"""
    from app.core import usage as usage_stats

    return usage_stats.summary(days)


@app.get("/audit", dependencies=[Depends(require_settings_token)])
def audit_logs(
    limit: int = Query(default=50, ge=1, le=200),
    user_id: str = Query(default="", max_length=64),
    path_prefix: str = Query(default="", max_length=128),
) -> dict[str, Any]:
    """审计日志查询：谁在什么时候对什么做了什么（写操作）。"""
    from app.core import audit as audit_store

    return {"items": audit_store.query_logs(limit, user_id, path_prefix)}


@app.get("/prometheus/metrics")
def prometheus_metrics() -> Response:
    """Prometheus 抓取端点（业务 /metrics 已被指标口径占用，故用此路径）。

    auth_guard 会拦截——部署时把 /prometheus/metrics 加入 _PUBLIC_PATHS
    或在 Prometheus scraper 配 Authorization 头。
    """
    from app.core.metrics import get_metrics

    return Response(
        content=get_metrics(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


@app.get("/health")
def health() -> dict[str, Any]:
    settings = get_settings()
    db_ok, db_message = db.ping()
    vision = vision_model_profile(settings)
    vision_ready = bool(
        vision
        and vision.get("model")
        and vision.get("base_url")
        and vision.get("api_key")
    )
    security_warnings: list[str] = []
    if not settings.api_token:
        security_warnings.append(
            "API_TOKEN 未配置：业务接口仅允许本机访问，局域网/公网调用会被拒绝"
        )
    if not settings.settings_token:
        security_warnings.append(
            "SETTINGS_TOKEN 未配置：设置与数据管理接口仅允许本机访问"
        )
    if "*" in [item.strip() for item in settings.cors_origins.split(",")]:
        security_warnings.append("CORS allow_origins=*：公网演示前请收紧来源")
    if settings.rate_limit_per_min <= 0:
        security_warnings.append("RATE_LIMIT_PER_MIN=0：接口未限流")
    # 弱口令 / 高权限账号只提示，不阻断；生产环境应按最低权限单独建账号
    if settings.mysql_user_rw.strip().lower() == "root":
        security_warnings.append("读写账号使用 root：建议单独创建仅含业务库权限的账号")
    if settings.mysql_password_rw in {"", "root_pass_123", "123456", "password"}:
        security_warnings.append("读写账号使用默认/弱口令：请更换为强口令")
    if settings.mysql_password_ro in {"", "ro_pass_123", "123456", "password"}:
        security_warnings.append("只读账号使用默认/弱口令：请更换为强口令")
    if settings.auth_enabled and settings.auth_bootstrap_password in {
        "",
        "admin",
        "admin123456",
        "123456",
        "password",
    }:
        security_warnings.append(
            "管理员引导口令为默认/弱口令：请设置 AUTH_BOOTSTRAP_PASSWORD，"
            "并在首次登录后立即修改密码"
        )
    if settings.trust_proxy_headers:
        security_warnings.append(
            "TRUST_PROXY_HEADERS 已开启：请确认只有可信反向代理能直连本服务，"
            "否则客户端可伪造来源 IP 绕过限流"
        )
    try:
        data_health = freshness.check()
    except Exception as exc:  # noqa: BLE001 - 健康检查不应因新鲜度查询失败而 500
        data_health = {"ok": False, "latest": "", "lag_days": None, "message": str(exc)}
    return {
        "status": "ok" if db_ok else "degraded",
        "version": __version__,
        "database": {"ok": db_ok, "message": _redact_secrets(db_message)},
        "llm": {"configured": settings.llm_configured, "model": settings.llm_model},
        "vision": {"configured": vision_ready, "model": settings.vision_model},
        "embedding": {"enabled": settings.embedding_enabled, "status": meta_store.embedder.status},
        "data": data_health,
        "security": {"warnings": security_warnings},
    }


@app.get("/metrics", dependencies=[Depends(require_api_token)])
def metrics() -> dict[str, Any]:
    return {
        "metrics": meta_store.load_metrics_config(),
        "tables": meta_store.load_tables_config(),
    }


@app.get("/dashboard/summary", dependencies=[Depends(require_api_token)])
def dashboard_summary(
    days: int = Query(default=7, ge=1, le=dashboard.MAX_RANGE_DAYS),
    start_date: str | None = Query(default=None, description="自定义区间开始，YYYY-MM-DD"),
    end_date: str | None = Query(default=None, description="自定义区间结束，YYYY-MM-DD"),
) -> dict[str, Any]:
    """数据看板聚合：KPI、每日趋势、渠道、计划与异常。

    默认按预设天数取数；同时传 start_date/end_date 时按自定义区间取数。
    """
    try:
        return dashboard.build_summary(days, start_date, end_date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"看板数据查询失败：{exc}") from exc


@app.get("/eval/summary", dependencies=[Depends(require_api_token)])
def eval_summary() -> dict[str, Any]:
    """评估报告：Markdown 报告 + 结构化指标 + 最新运行记录。"""
    try:
        return eval_report.load_summary()
    except Exception as exc:  # pragma: no cover - 兜底
        raise HTTPException(status_code=500, detail=f"评估报告读取失败：{exc}") from exc


@app.get("/skills", dependencies=[Depends(require_api_token)])
def read_skills() -> dict[str, Any]:
    """技能注册表：标题、关键词、优先级、启停状态与指引正文。"""
    return {"items": list_skills()}


@app.get("/knowledge", dependencies=[Depends(require_api_token)])
def read_knowledge() -> dict[str, Any]:
    """行业知识库清单（含自动学习条目），供输入框引用后强制注入报告阶段。"""
    if not get_settings().knowledge_enabled:
        return {"items": []}
    items = []
    for doc in knowledge.load_knowledge():
        summary = " ".join(doc.body.split())
        items.append(
            {
                "name": doc.name,
                "title": doc.title,
                "keywords": list(doc.keywords),
                "summary": summary[:80],
                "auto": doc.auto,
            }
        )
    return {"items": items}


def _knowledge_payload(doc: knowledge.KnowledgeDoc) -> dict[str, Any]:
    return {
        "name": doc.name,
        "title": doc.title,
        "keywords": list(doc.keywords),
        "summary": " ".join(doc.body.split())[:80],
        "body": doc.body,
        "auto": doc.auto,
        "created_at": doc.created_at,
        "sources": list(doc.sources),
    }


@app.get("/knowledge/pending", dependencies=[Depends(require_settings_token)])
def read_pending_knowledge() -> dict[str, Any]:
    """自动学习生成、尚未审核的知识；默认不参与报告检索。"""
    return {"items": [_knowledge_payload(doc) for doc in knowledge.list_pending()]}


@app.post("/knowledge/pending/{name}/approve", dependencies=[Depends(require_settings_token)])
def approve_pending_knowledge(name: str) -> dict[str, Any]:
    """审核通过：移入正式知识库，之后才会被 select_knowledge 选中。"""
    try:
        doc = knowledge.approve_pending(name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "item": _knowledge_payload(doc)}


@app.delete("/knowledge/pending/{name}", dependencies=[Depends(require_settings_token)])
def reject_pending_knowledge(name: str) -> dict[str, Any]:
    """丢弃待审核知识，不进入正式库。"""
    try:
        knowledge.delete_pending(name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True}


@app.delete("/knowledge/{name}", dependencies=[Depends(require_settings_token)])
def delete_auto_knowledge(name: str) -> dict[str, Any]:
    """删除已启用的自动知识；静态行业知识不可通过接口删除。"""
    try:
        knowledge.delete_auto(name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True}


@app.put("/skills/{name}", dependencies=[Depends(require_settings_token)])
def update_skill(name: str, payload: SkillUpdate) -> dict[str, Any]:
    """启用/停用技能；停用后保留定义但不再参与关键词路由。"""
    if not any(item["name"] == name for item in list_skills()):
        raise HTTPException(status_code=404, detail="技能不存在")

    settings = get_settings()
    disabled = {str(item) for item in (settings.disabled_skills or [])}
    if payload.enabled:
        disabled.discard(name)
    else:
        disabled.add(name)
    update_runtime_settings({"disabled_skills": sorted(disabled)})
    return {"items": list_skills()}


@app.post("/skills/reload", dependencies=[Depends(require_settings_token)])
def refresh_skills() -> dict[str, Any]:
    """重新扫描 app/skills/library，新增或修改 SKILL.md 后无需重启服务。"""
    reload_skills()
    return {"items": list_skills()}


@app.get("/skills/trash")
def read_skill_trash() -> dict[str, Any]:
    """技能回收站：删除的技能目录保留 30 天。"""
    return {"items": list_trashed_skills()}


@app.post("/skills/trash/{name}/restore", dependencies=[Depends(require_settings_token)])
def restore_skill_from_trash(name: str) -> dict[str, Any]:
    item = restore_skill(name)
    if item is None:
        raise HTTPException(status_code=404, detail="回收站中没有该技能")
    return item


@app.delete("/skills/trash", dependencies=[Depends(require_settings_token)])
def empty_skill_trash_endpoint() -> dict[str, Any]:
    return {"ok": True, "removed": empty_skill_trash()}


@app.delete("/skills/trash/{name}", dependencies=[Depends(require_settings_token)])
def purge_skill_from_trash(name: str) -> dict[str, Any]:
    if not purge_skill(name):
        raise HTTPException(status_code=404, detail="回收站中没有该技能")
    return {"ok": True}


@app.delete("/skills/{name}", dependencies=[Depends(require_settings_token)])
def delete_skill(name: str) -> dict[str, Any]:
    """删除技能：目录移入回收站保留 30 天，期间可恢复。"""
    if not trash_skill(name):
        raise HTTPException(status_code=404, detail="技能不存在")
    return {"items": list_skills()}


@app.get("/settings", dependencies=[Depends(require_settings_token)])
def read_settings() -> dict[str, Any]:
    return _settings_payload()


@app.post("/settings/models", dependencies=[Depends(require_settings_token)])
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
                for item in model_profiles(get_settings())
                if str(item.get("name")) == payload.profile_name
            ),
            None,
        )
        if profile:
            api_key = str(profile.get("api_key") or "")

    if not api_key:
        return {"ok": False, "models": [], "error": "请先填写 API Key"}

    try:
        models = list_available_models(base_url, api_key, timeout=20.0)
    except ModelListError as exc:
        return {"ok": False, "models": [], "error": str(exc)}
    except Exception:
        logger.exception("读取模型列表失败")
        return {"ok": False, "models": [], "error": "获取模型列表失败，请稍后重试"}

    if not models:
        return {
            "ok": False,
            "models": [],
            "error": "服务返回的模型列表为空，请手动填写模型名",
        }
    return {"ok": True, "models": models, "error": ""}


@app.put("/settings", dependencies=[Depends(require_settings_token)])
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
            values["notify_webhook_url"] = clean
    api_key = values.get("llm_api_key")
    if isinstance(api_key, str) and not api_key.strip():
        values.pop("llm_api_key", None)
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
        merged = dict(get_settings().web_search_keys or {})
        merged.update(incoming)
        if merged:
            values["web_search_keys"] = merged
        else:
            values.pop("web_search_keys", None)

    models = values.pop("llm_models", None)
    active = values.pop("llm_active_model", None)
    if models is not None:
        existing = {
            str(item.get("name")): item for item in model_profiles(get_settings())
        }
        merged: list[dict[str, Any]] = []
        for item in models:
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            key = str(item.get("api_key") or "").strip()
            if not key:
                key = str(existing.get(name, {}).get("api_key") or "")
            context_window = int(
                item.get("context_window")
                or existing.get(name, {}).get("context_window")
                or get_settings().llm_context_window
                or 128000
            )
            merged.append(
                {
                    "name": name,
                    "base_url": str(item.get("base_url") or "").strip(),
                    "model": str(item.get("model") or "").strip(),
                    "api_key": key,
                    "timeout_sec": int(item.get("timeout_sec") or 60),
                    "context_window": max(2048, min(context_window, 2000000)),
                }
            )
        if not merged:
            raise HTTPException(status_code=400, detail="至少需要保留一个模型配置")
        names = {item["name"] for item in merged}
        values["llm_models"] = merged
        values["llm_active_model"] = active if active in names else merged[0]["name"]
        # 外部调用只改模型列表、未显式传角色时，清掉指向已删除配置的旧角色
        current_settings = get_settings()
        for role_key in ("llm_vision_profile", "llm_web_profile", "llm_fallback_profile"):
            current_role = str(getattr(current_settings, role_key, "") or "").strip()
            if role_key not in values and current_role and current_role not in names:
                values[role_key] = ""
    elif active is not None:
        values["llm_active_model"] = active

    valid_profile_names = {
        str(item.get("name"))
        for item in (values.get("llm_models") or model_profiles(get_settings()))
    }
    for role_key in ("llm_vision_profile", "llm_web_profile", "llm_fallback_profile"):
        if role_key not in values:
            continue
        role_name = str(values.get(role_key) or "").strip()
        # 引用的配置被删除时自动清空，避免角色停留在不存在的档位
        values[role_key] = role_name if role_name in valid_profile_names else ""

    current_settings = get_settings()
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

    if values:
        update_runtime_settings(values)
        if any(key in values for key in LLM_KEYS):
            llm_client.reset()
        if any(key in values for key in MYSQL_KEYS):
            db.reset_engines()
    return _settings_payload()


@app.post("/settings/test", dependencies=[Depends(require_settings_token)])
def test_settings(payload: SettingsTestRequest | None = None) -> dict[str, Any]:
    """测试当前模型或指定的一条模型配置（不启用兜底，避免掩盖单条失败）。"""
    settings = get_settings()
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
        llm_client.chat(
            "你是连通性测试助手。",
            "收到请只回复：ok",
            max_tokens=256,
            profile=profile,
            allow_fallback=False,
        )
    except Exception as exc:
        latency_ms = int((time.perf_counter() - started) * 1000)
        return {"ok": False, "latency_ms": latency_ms, "model": model, "error": str(exc)[:200]}
    return {
        "ok": True,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "model": model,
        "error": "",
    }


@app.post("/settings/test-db", dependencies=[Depends(require_settings_token)])
def test_db_connection() -> dict[str, Any]:
    """用当前数据源配置做一次数据库连通性检查。"""
    started = time.perf_counter()
    ok, message = db.ping()
    return {
        "ok": ok,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "message": _redact_secrets(message),
    }

@app.post("/settings/web-search/test", dependencies=[Depends(require_settings_token)])
def test_web_search(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """用传入或已保存的检索 Key 试跑一次联网检索。"""
    body = payload or {}
    settings = get_settings()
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


@app.post("/settings/notify/test", dependencies=[Depends(require_settings_token)])
def test_notify_webhook(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """测试通知外发地址：同步发一条测试消息，失败原因直接回给设置页。"""
    body = payload or {}
    url = str(body.get("url") or "").strip()
    return notify_channel.test_push(url or None)


# ---------------------------------------------------------------- MCP 外部工具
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


@app.get("/mcp/servers", dependencies=[Depends(require_settings_token)])
def read_mcp_servers() -> dict[str, Any]:
    """MCP server 列表（env/headers 密钥打码）。"""
    return {"items": [_mcp_payload(item) for item in mcp_hub.list_servers()]}


@app.put("/mcp/servers", dependencies=[Depends(require_settings_token)])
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

    update_runtime_settings({"mcp_servers": merged})
    mcp_hub.invalidate_tool_cache()
    return {"items": [_mcp_payload(item) for item in mcp_hub.list_servers()]}


@app.post("/mcp/servers/{name}/test", dependencies=[Depends(require_settings_token)])
def test_mcp_server(name: str) -> dict[str, Any]:
    """连接 MCP server 并列出工具；返回耗时与工具清单。"""
    if not any(item["name"] == name for item in mcp_hub.list_servers()):
        raise HTTPException(status_code=404, detail="MCP 服务不存在")
    return mcp_hub.test_server(name)


def _public_memory(item: dict[str, Any]) -> dict[str, Any]:
    """不把向量和归一化哈希暴露给前端。"""
    return {
        key: value
        for key, value in item.items()
        if key not in {"embedding", "normalized_hash"}
    }


@app.get("/memory", dependencies=[Depends(require_api_token)])
def list_memory(user_id: str = Depends(memory_user)) -> dict[str, Any]:
    items = [_public_memory(item) for item in memory_store.list_memories(user_id)]
    return {"items": items, "count": len(items), "user_id": user_id}


@app.post("/memory", dependencies=[Depends(require_api_token)], status_code=201)
def create_memory(
    payload: MemoryCreateRequest,
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    item = memory_store.remember(
        user_id,
        payload.content,
        kind=payload.kind,
        importance=payload.importance,
        ttl_days=payload.ttl_days,
    )
    if not item:
        raise HTTPException(
            status_code=422,
            detail="内容太短、含敏感信息，或重要度未达到记忆阈值",
        )
    return _public_memory(item)


@app.delete("/memory/{memory_id}", dependencies=[Depends(require_api_token)])
def remove_memory(memory_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    if not memory_store.delete_memory(user_id, memory_id):
        raise HTTPException(status_code=404, detail="记忆不存在")
    return {"deleted": True, "id": memory_id}


@app.delete("/memory", dependencies=[Depends(require_api_token)])
def clear_memory(user_id: str = Depends(memory_user)) -> dict[str, Any]:
    return {"deleted": memory_store.clear_memories(user_id)}


@app.get("/auth/config")
def auth_config() -> dict[str, Any]:
    """登录页启动信息：是否启用账号体系（公开端点，不含敏感数据）。"""
    settings = get_settings()
    return {
        "auth_enabled": settings.auth_enabled,
        "captcha_ttl_sec": settings.auth_captcha_ttl_sec,
        "token_ttl_hours": settings.auth_token_ttl_hours,
    }


@app.get("/auth/captcha")
def auth_captcha() -> dict[str, Any]:
    """生成一次性图形验证码，返回 SVG 文本与 captcha_id。"""
    return auth_store.create_captcha()


@app.post("/auth/login")
def auth_login(payload: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
    """用户名 + 密码 + 图形验证码登录；同时下发 HttpOnly Cookie。"""
    try:
        user, token = auth_store.login(
            payload.username,
            payload.password,
            payload.captcha_id,
            payload.captcha_code,
        )
    except ValueError as exc:
        logger.info("登录失败 username=%s", payload.username[:64])
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    _set_auth_cookie(response, request, token)
    return {
        "token": token,
        "user": user.as_public(),
        "expires_in": _auth_cookie_max_age(),
        "cookie": True,
    }


@app.post("/auth/session")
def auth_promote_session(request: Request, response: Response) -> dict[str, Any]:
    """把请求头里的令牌换成 HttpOnly Cookie，供旧版前端一次性迁移登录态。"""
    user = _request_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    token = request.headers.get("X-Auth-Token") or _bearer_token(
        request.headers.get("Authorization")
    )
    _set_auth_cookie(response, request, token)
    return {"ok": bool(token), "cookie": bool(token), "user": user.as_public()}


@app.get("/auth/me")
def auth_me(user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    return {"user": user.as_public()}


@app.post("/auth/logout")
def auth_logout(response: Response, user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    """退出登录：清除 HttpOnly Cookie，客户端同时丢弃本地令牌。"""
    response.delete_cookie(_AUTH_COOKIE, path="/")
    return {"ok": True, "user": user.as_public()}


@app.get("/auth/users", dependencies=[Depends(require_settings_token)])
def auth_users(admin: auth_store.User = Depends(require_admin)) -> dict[str, Any]:
    items = [item.as_public() for item in auth_store.list_users()]
    return {"items": items, "count": len(items)}


@app.post("/auth/users", dependencies=[Depends(require_settings_token)], status_code=201)
def auth_create_user(
    payload: UserCreateRequest,
    admin: auth_store.User = Depends(require_admin),
) -> dict[str, Any]:
    try:
        user = auth_store.create_user(payload.username, payload.password, payload.role)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"user": user.as_public()}


@app.patch("/auth/users/{user_id}", dependencies=[Depends(require_settings_token)])
def auth_update_user(
    user_id: str,
    payload: UserUpdateRequest,
    admin: auth_store.User = Depends(require_admin),
) -> dict[str, Any]:
    try:
        user = auth_store.update_user(
            user_id,
            role=payload.role,
            status=payload.status,
            password=payload.password,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    return {"user": user.as_public()}


@app.delete("/auth/users/{user_id}", dependencies=[Depends(require_settings_token)])
def auth_delete_user(
    user_id: str,
    admin: auth_store.User = Depends(require_admin),
) -> dict[str, Any]:
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="不能删除当前登录的管理员账号")
    try:
        ok = auth_store.delete_user(user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=404, detail="用户不存在")
    return {"deleted": True, "id": user_id}


@app.post("/context/compact", dependencies=[Depends(require_api_token)])
def compact_context(payload: ContextCompactRequest) -> dict[str, Any]:
    """用当前模型压缩任务对话的最近消息，供新对话续开使用。"""
    title = " ".join(part for part in (payload.task_code, payload.task_name) if part).strip()
    return context_store.compact_messages(
        [item.model_dump() for item in payload.messages],
        task_name=title,
        max_chars=payload.max_chars,
    )


@app.post("/chat", dependencies=[Depends(require_api_token)])
def chat(request: ChatRequest, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    try:
        result = run_agent(
            request.question,
            request_id=request.request_id,
            session_id=request.session_id,
            attachment_ids=request.attachment_ids,
            skill=request.skill,
            references=[item.model_dump() for item in request.references or []],
            source=request.source,
            context_seed=request.context_seed or "",
            user_id=user_id,
            thinking_mode=request.thinking_mode,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # pragma: no cover - 兜底
        raise HTTPException(status_code=500, detail=f"Agent 执行失败：{exc}") from exc

    return public_response(result)


@app.post("/chat/stream", dependencies=[Depends(require_api_token)])
def chat_stream(
    request: ChatRequest,
    last_event_id: int = Header(default=0, alias="Last-Event-ID"),
    user_id: str = Depends(memory_user),
) -> StreamingResponse:
    """流式对话：Agent 在后台线程执行，连接断开后可用同一 request_id 续传。

    客户端重连时带上 ``Last-Event-ID``，只补发缺失事件；执行本身不会重跑。
    """
    stream_id = (request.request_id or "").strip() or uuid.uuid4().hex
    # 先落一条入口日志：即使请求在 trace_log 节点前失败，也能用追踪码反查问句和会话
    logger.info(
        "chat stream start request_id=%s session_id=%s question=%s",
        stream_id,
        request.session_id or "-",
        request.question[:200],
    )
    fingerprint = hashlib.sha256(
        json.dumps(request.model_dump(mode="json"), sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:16]

    # 单轮硬超时（默认 30 分钟）：到点先由看门狗给出「已完成 / 未完成 / 预计耗时」收尾，
    # 让客户端立即拿到结果，后台线程随节点边界止损退出
    timeout_sec = max(0, int(get_settings().reply_timeout_sec or 0))
    progress: dict[str, Any] = {}

    def producer(_session):
        # 节点产出的 thinking / content / tool 事件直接写进会话缓冲，
        # 与图节点的进度事件共用同一个 seq 序列，断线后仍可从 Last-Event-ID 续传
        def sink(event: dict[str, Any]) -> None:
            if _session.cancelled:
                return
            _session.append(event)

        token = stream_bus.bind(sink)
        try:
            yield from stream_agent(
                request.question,
                request_id=stream_id,
                session_id=request.session_id,
                attachment_ids=request.attachment_ids,
                skill=request.skill,
                references=[item.model_dump() for item in request.references or []],
                source=request.source,
                context_seed=request.context_seed or "",
                user_id=user_id,
                thinking_mode=request.thinking_mode,
                timeout_sec=timeout_sec,
                progress=progress,
            )
        except ValueError as exc:
            yield {"type": "error", "message": str(exc)}
        except TimeoutError:
            # 已到截止时间：由看门狗统一收口并回传超时说明，这里不再重复报错
            return
        finally:
            stream_bus.unbind(token)

    def on_timeout(_session) -> dict[str, Any]:
        result = timeout_result(
            question=request.question,
            request_id=stream_id,
            session_id=request.session_id,
            started=progress.get("started") or time.perf_counter(),
            timeout_sec=timeout_sec,
            snapshot=progress.get("snapshot") or {},
            current_node=str(progress.get("current_node") or ""),
            resolved=progress.get("resolved"),
            user_id=user_id,
        )
        return {"type": "done", "response": public_response(result)}

    try:
        session = stream_registry.get_or_start(
            stream_id,
            fingerprint,
            producer,
            timeout_sec=timeout_sec,
            on_timeout=on_timeout,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc

    def event_stream():
        seq = max(0, int(last_event_id or 0))
        if seq > session.count:
            seq = 0
        while True:
            batch, done = session.wait_after(seq, timeout=10.0)
            if batch:
                for item_seq, event in batch:
                    seq = item_seq
                    payload = json.dumps(event, ensure_ascii=False, default=str)
                    yield f"id: {item_seq}\ndata: {payload}\n\n"
            elif not done:
                # SSE 注释帧：保持连接，同时让代理知道连接仍活着
                yield ": keep-alive\n\n"
            if done and seq >= session.count:
                break

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "X-Stream-Id": stream_id,
        },
    )


@app.post("/chat/stream/{stream_id}/cancel", dependencies=[Depends(require_api_token)])
def cancel_chat_stream(stream_id: str) -> dict[str, bool]:
    """停止后台生成；会话会保留“已停止生成”事件供重连方读取。"""
    return {"cancelled": stream_registry.cancel(stream_id)}


@app.post("/report", dependencies=[Depends(require_api_token)])
def report(request: ReportRequest) -> dict[str, Any]:
    result = run_agent(request.question, attachment_ids=request.attachment_ids)
    return {
        "request_id": result.get("request_id"),
        "question": result.get("question"),
        "attachments": result.get("attachment_names", []),
        "report": result.get("report", ""),
        "anomaly_count": len(result.get("anomalies", [])),
        "row_count": len(result.get("rows", [])),
        "latency_ms": result.get("latency_ms"),
    }


@app.post("/export", dependencies=[Depends(require_api_token)])
def export_result(payload: ExportRequest) -> Response:
    """把当前表格导出为 CSV / Excel / Word / PDF；也支持纯报告导出。"""
    if not payload.rows and not payload.report.strip():
        raise HTTPException(status_code=400, detail="没有可导出的数据或报告")
    # 文件名缺省或仍是通用占位时，按问句/列头/统计区间推导贴合内容的名字
    name = payload.filename.strip()
    if not name or name == "ad-agent-export":
        name = exporter.derive_filename(
            payload.question,
            payload.date_start,
            payload.date_end,
            payload.columns,
        )
    try:
        content, media_type, ext = exporter.build_export(
            payload.format,
            title=payload.title,
            question=payload.question,
            report=payload.report,
            date_start=payload.date_start,
            date_end=payload.date_end,
            columns=payload.columns,
            rows=payload.rows,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": exporter.content_disposition(name, ext),
            "Content-Length": str(len(content)),
            "Cache-Control": "no-store",
        },
    )


@app.post("/feedback", dependencies=[Depends(require_api_token)])
def submit_feedback(
    payload: FeedbackRequest, user_id: str = Depends(memory_user)
) -> dict[str, Any]:
    """记录回答反馈：好评建议回流为生成正例，点踩回流为负例。"""
    suggestions = feedback.extract_suggestions(payload.report)
    ok = feedback.save_feedback(
        request_id=payload.request_id,
        question=payload.question,
        answer=payload.report,
        suggestions=suggestions,
        rating=payload.rating,
        reason=payload.reason,
        owner_id=user_id,
    )
    return {"ok": ok, "recorded_suggestions": len(suggestions)}


@app.get("/feedback/stats", dependencies=[Depends(require_api_token)])
def feedback_stats() -> dict[str, Any]:
    """反馈规模统计（好/差评条数与回流状态）。"""
    return feedback.stats()


@app.get("/feedback/records", dependencies=[Depends(require_api_token)])
def feedback_records(
    rating: str = Query(default="", max_length=8, description="good / bad / 留空=全部"),
    q: str = Query(default="", max_length=120, description="追踪码或问题片段"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """反馈明细：设置页「回答反馈」用，返回全量统计 + 当前页记录 + 是否还有下一页。"""
    return feedback.list_records(rating=rating, limit=limit, offset=offset, keyword=q)


@app.patch("/feedback/records/{record_id}", dependencies=[Depends(require_api_token)])
def feedback_update(record_id: int, payload: FeedbackPatchRequest) -> dict[str, Any]:
    """回填建议评价 / 是否照做 / 实际效果，供反馈页逐条标注（空串=清除）。"""
    try:
        ok = feedback.update_record(
            record_id,
            advice_quality=payload.advice_quality,
            adopted=payload.adopted,
            outcome=payload.outcome,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=404, detail="反馈不存在、已删除或没有可更新字段")
    return {"ok": True, "id": record_id, **feedback.stats()}


@app.delete("/feedback/records", dependencies=[Depends(require_api_token)])
def feedback_clear(rating: str = Query(..., max_length=8, description="good / bad")) -> dict[str, Any]:
    """按评分清空反馈（如清空历史点踩负例）。"""
    if rating not in {"good", "bad"}:
        raise HTTPException(status_code=400, detail="rating 只支持 good / bad")
    deleted = feedback.clear_records(rating=rating)
    return {"ok": True, "deleted": deleted}


@app.delete("/feedback/records/{record_id}", dependencies=[Depends(require_api_token)])
def feedback_delete(record_id: int) -> dict[str, Any]:
    """删除单条反馈，同时解除它的回流作用（好评正例 / 点踩负例）。"""
    if not feedback.delete_record(record_id):
        raise HTTPException(status_code=404, detail="反馈不存在或已删除")
    return {"ok": True, "id": record_id}


@app.delete("/feedback/request/{request_id}", dependencies=[Depends(require_api_token)])
def feedback_cancel(request_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """撤回答反馈（取消点赞/点踩），只删当前账号在该轮的评分。"""
    return {"removed": feedback.delete_by_request(request_id, owner_id=user_id)}


@app.post("/files/parse", dependencies=[Depends(require_api_token)])
def parse_file(
    file: UploadFile = File(...),
    x_request_id: str = Header(default="", alias="X-Request-Id"),
) -> dict[str, Any]:
    """解析前端上传的文件或图片，返回文本/表格预览并缓存 30 分钟。"""
    content = file.file.read(MAX_FILE_BYTES + 1)
    logger.info(
        "file parse start request_id=%s filename=%s bytes=%s",
        x_request_id or "-",
        file.filename or "unnamed",
        len(content),
    )
    try:
        record = parse_upload(
            file.filename or "unnamed",
            content,
            file.content_type or "",
        )
    except AttachmentError as exc:
        logger.warning(
            "file parse failed request_id=%s filename=%s error=%s",
            x_request_id or "-",
            file.filename or "unnamed",
            exc,
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - 兜底记录，避免 500 无追踪线索
        logger.exception(
            "file parse crashed request_id=%s filename=%s",
            x_request_id or "-",
            file.filename or "unnamed",
        )
        raise HTTPException(status_code=500, detail="附件解析失败，请稍后重试") from exc

    return record


@app.post("/data/import", dependencies=[Depends(require_settings_token)])
def import_data(
    file: UploadFile = File(...),
    table_name: str = Form(default=""),
    display_name: str = Form(default=""),
    platform: str = Form(default=""),
    merge: bool = Form(default=False),
    replace: bool = Form(default=False),
) -> dict[str, Any]:
    """导入真实数据：Excel/CSV → 建表（imp_ 前缀）→ 登记动态白名单并注入元信息。

    platform 非空或 merge=true 时按“平台 + 日期”增量合并：同一天覆盖、不同日期追加。
    replace=true 时同名旧表连同数据、登记与元信息一并替换（仅非合并模式）。
    """
    content = file.file.read(MAX_FILE_BYTES + 1)
    try:
        record = data_import.import_table(
            file.filename or "data.csv",
            content,
            table_name=table_name.strip(),
            display_name=display_name.strip(),
            platform=platform.strip(),
            merge=merge,
            replace=replace,
        )
    except DataImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    logger.info(
        "data import ok table=%s rows=%s file=%s platform=%s merge=%s replace=%s",
        record["table_name"],
        record["row_count"],
        file.filename,
        platform,
        merge,
        replace,
    )
    return record


@app.get("/data/tables", dependencies=[Depends(require_settings_token)])
def data_tables() -> dict[str, Any]:
    """已导入表列表（动态白名单来源；加载时顺带清理到期表）。"""
    return {"items": data_import.list_imported()}


@app.get("/data/tables/{table_name}/preview", dependencies=[Depends(require_settings_token)])
def preview_data_table(
    table_name: str, limit: int = Query(default=20, ge=1, le=100)
) -> dict[str, Any]:
    """预览导入表前 N 行（仅 imp_ 前缀且已登记）。"""
    try:
        return data_import.preview_imported(table_name, limit)
    except DataImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/demo-data/generate", dependencies=[Depends(require_settings_token)])
def generate_demo_data(append: bool = Form(default=False)) -> dict[str, Any]:
    """立即重建模拟投放数据（仅 ad_* 核心表；imp_* 导入表不受影响）。"""
    from app.core import demo_data

    result = demo_data.generate_demo_data(append=append)
    demo_data.reset_query_caches()
    logger.info(
        "demo data generated plans=%s creatives=%s stats=%s append=%s",
        result["plans"], result["creatives"], result["stats"], append,
    )
    return result


@app.delete("/data/tables/{table_name}", dependencies=[Depends(require_settings_token)])
def delete_data_table(table_name: str) -> dict[str, Any]:
    """删除导入表（仅 imp_ 前缀且已登记）。"""
    try:
        removed = data_import.drop_imported(table_name)
    except DataImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not removed:
        raise HTTPException(status_code=404, detail=f"导入表 {table_name} 不存在")
    return {"removed": table_name}


@app.get("/notices", dependencies=[Depends(require_api_token)])
def list_notices(
    limit: int = Query(default=50, ge=1, le=200),
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    """通知中心列表（按账号落库，换浏览器 / 清缓存不丢）。"""
    try:
        return {"items": notice_store.list_notices(user_id, limit)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"通知读取失败：{exc}") from exc


@app.post("/notices", dependencies=[Depends(require_api_token)], status_code=201)
def create_notice(payload: NoticeCreate, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """写入一条通知（失败提醒、异常提醒、技能学习提醒）。"""
    try:
        item = notice_store.add_notice(
            user_id, payload.type, payload.title, payload.detail, payload.id, payload.ts
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"通知写入失败：{exc}") from exc
    return {"item": item}


@app.post("/notices/read", dependencies=[Depends(require_api_token)])
def mark_notices_read(user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """全部标记已读。"""
    return {"updated": notice_store.mark_read(user_id)}


@app.patch("/notices/{notice_id}", dependencies=[Depends(require_api_token)])
def mark_notice_read(notice_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """单条标记已读。"""
    return {"updated": notice_store.mark_read(user_id, notice_id), "id": notice_id}


@app.delete("/notices/{notice_id}", dependencies=[Depends(require_api_token)])
def delete_notice(notice_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    return {"ok": notice_store.remove_notice(user_id, notice_id)}


@app.delete("/notices", dependencies=[Depends(require_api_token)])
def clear_notices(user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """清空通知。"""
    return {"removed": notice_store.clear_notices(user_id)}


@app.get("/sessions", dependencies=[Depends(require_api_token)])
def list_sessions(
    limit: int = Query(default=50, ge=1, le=200),
    scope: Literal["mine", "all"] = Query(default="mine"),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """会话列表（chat_session 表，按最近活跃排序）；管理员可传 scope=all 看全部账号。"""
    owner: str | None = user.id
    if scope == "all":
        if get_settings().auth_enabled and user.role != "admin":
            raise HTTPException(status_code=403, detail="该操作仅管理员可用")
        owner = None
    try:
        items = context_store.list_sessions(limit, owner_id=owner)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"会话列表读取失败：{exc}") from exc
    if scope == "all":
        names = _user_names()
        roles = _user_roles()
        for item in items:
            owner_id = str(item.get("owner_id") or "")
            item["owner_name"] = names.get(owner_id, "")
            item["owner_role"] = roles.get(owner_id, "")
    return {"items": items}


@app.get("/sessions/trash", dependencies=[Depends(require_api_token)])
def list_session_trash(
    limit: int = Query(default=100, ge=1, le=200),
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    """回收站会话（保留 30 天，仅元信息；只返回当前账号的会话）。"""
    try:
        return {"items": context_store.list_trash_sessions(limit, owner_id=user_id)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"回收站读取失败：{exc}") from exc


@app.delete("/sessions/trash", dependencies=[Depends(require_api_token)])
def clear_session_trash(user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """清空回收站（物理删除当前账号已标记删除的会话）。"""
    try:
        return {"removed": context_store.empty_trash_sessions(owner_id=user_id)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"清空回收站失败：{exc}") from exc


@app.delete("/sessions/trash/{session_id}", dependencies=[Depends(require_api_token)])
def purge_session_permanently(
    session_id: str, user_id: str = Depends(memory_user)
) -> dict[str, Any]:
    """彻底删除单个会话（不可恢复，仅限当前账号的会话）。"""
    try:
        return {"ok": context_store.purge_session(session_id, owner_id=user_id)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"删除会话失败：{exc}") from exc


@app.patch("/sessions/{session_id}", dependencies=[Depends(require_api_token)])
def patch_session(
    session_id: str,
    payload: SessionMetaPatch,
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    """更新会话标题 / 置顶状态（服务端持久化，换浏览器不丢）。"""
    try:
        ok = context_store.update_session_meta(
            session_id,
            title=payload.title,
            pinned=payload.pinned,
            owner_id=user_id,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"会话更新失败：{exc}") from exc
    if not ok:
        raise HTTPException(status_code=404, detail="会话不存在或没有可更新字段")
    return {"ok": True}


@app.delete("/sessions/{session_id}", dependencies=[Depends(require_api_token)])
def delete_session(session_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """移入回收站（软删除，30 天内可恢复）。"""
    try:
        ok = context_store.soft_delete_session(session_id, owner_id=user_id)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"删除会话失败：{exc}") from exc
    if not ok:
        raise HTTPException(status_code=404, detail="会话不存在或已在回收站")
    return {"ok": True}


@app.post("/sessions/{session_id}/restore", dependencies=[Depends(require_api_token)])
def restore_session(session_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """从回收站恢复会话。"""
    try:
        ok = context_store.restore_session(session_id, owner_id=user_id)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"恢复会话失败：{exc}") from exc
    if not ok:
        raise HTTPException(status_code=404, detail="会话不在回收站")
    return {"ok": True}


@app.get("/sessions/search", dependencies=[Depends(require_api_token)])
def search_sessions(
    q: str = Query(default="", max_length=100),
    limit: int = Query(default=50, ge=1, le=100),
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    """跨会话搜索历史问题/回答（chat_turn LIKE 匹配，只搜当前账号的会话）。"""
    keyword = q.strip()
    if not keyword:
        return {"items": []}
    try:
        return {"items": context_store.search_turns(keyword, limit, owner_id=user_id)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"会话搜索失败：{exc}") from exc


@app.get("/sessions/{session_id}/turns", dependencies=[Depends(require_api_token)])
def session_turns(
    session_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    scope: Literal["mine", "all"] = Query(default="mine"),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """单个会话的轮次记录（数据库为准，用于前端恢复历史；管理员可读任意账号）。"""
    owner: str | None = user.id
    if scope == "all":
        if get_settings().auth_enabled and user.role != "admin":
            raise HTTPException(status_code=403, detail="该操作仅管理员可用")
        owner = None
    try:
        turns = context_store.load_turns(session_id, limit, owner_id=owner)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"会话记录读取失败：{exc}") from exc
    if turns is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"session_id": session_id, "turns": turns}


def _task_payload(task: dict[str, Any], users: dict[str, str] | None = None) -> dict[str, Any]:
    owner_id = str(task.get("owner_id") or "")
    if users is None:
        users = _user_names()
    roles = _user_roles()
    return {
        "id": task.get("id", ""),
        "code": scheduler.task_code(task),
        "name": task.get("name", ""),
        "question": task.get("question", ""),
        "frequency": task.get("frequency", "daily"),
        "weekday": int(task.get("weekday") or 0),
        "time": task.get("time", "09:00"),
        "enabled": bool(task.get("enabled")),
        "next_run_at": task.get("next_run_at", ""),
        "last_run_at": task.get("last_run_at", ""),
        "last_request_id": task.get("last_request_id", ""),
        "last_status": task.get("last_status", ""),
        "last_error": task.get("last_error", ""),
        "last_report": task.get("last_report", ""),
        "last_latency_ms": int(task.get("last_latency_ms") or 0),
        "last_execution": task.get("last_execution", ""),
        "execution_mode": task.get("execution_mode", "smart"),
        "sync": task.get("sync"),
        "sync_last_date": task.get("sync_last_date", ""),
        "script": task.get("script"),
        "script_status": task.get("script_status", ""),
        "script_error": task.get("script_error", ""),
        "deleted_at": task.get("deleted_at", ""),
        "owner_id": owner_id,
        "owner_name": users.get(owner_id, ""),
        "owner_role": roles.get(owner_id, ""),
    }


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


def _user_names() -> dict[str, str]:
    """账号 id → 用户名，用于会话/任务列表展示归属人。"""
    return _user_directory()[0]


def _user_roles() -> dict[str, str]:
    """账号 id → 角色，列表里据此渲染管理员/普通用户头像。"""
    return _user_directory()[1]


def _sees_all_tasks(user: auth_store.User) -> bool:
    """未启用登录（单机模式）或管理员可以看全部任务。"""
    return not get_settings().auth_enabled or user.role == "admin"


def _task_for_user(task_id: str, user: auth_store.User) -> dict[str, Any]:
    """取任务并校验归属：非管理员访问他人任务一律 404，不暴露存在性。"""
    owner = None if _sees_all_tasks(user) else user.id
    task = scheduler.get_task(task_id, owner_id=owner)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task


class TaskModePayload(BaseModel):
    mode: Literal["smart", "script", "sync", "demo"]


@app.get("/tasks", dependencies=[Depends(require_api_token)])
def read_tasks(user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    owner = None if _sees_all_tasks(user) else user.id
    users = _user_names()
    return {"items": [_task_payload(item, users) for item in scheduler.list_tasks(owner)]}


@app.post("/tasks", dependencies=[Depends(require_api_token)])
def create_task(
    payload: ScheduledTaskPayload, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    body = payload.model_dump()
    body["owner_id"] = user.id
    task = scheduler.upsert_task(body)
    # 同名同频任务已存在时不再新建，直接回已有任务并标记，前端可提示「已存在」
    duplicate = bool(task.pop("_duplicate", False))
    return {**_task_payload(task), "duplicate": duplicate}


@app.put("/tasks/{task_id}", dependencies=[Depends(require_api_token)])
def update_task(
    task_id: str,
    payload: ScheduledTaskPayload,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    _task_for_user(task_id, user)
    return _task_payload(scheduler.upsert_task(payload.model_dump(), task_id=task_id))


@app.post("/tasks/{task_id}/script", dependencies=[Depends(require_api_token)])
def create_task_script(
    task_id: str, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    """把任务最近一次成功 SQL 固化成脚本草稿；不会自动切换执行通道。"""
    _task_for_user(task_id, user)
    try:
        return _task_payload(scheduler.build_task_script(task_id))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.put("/tasks/{task_id}/mode", dependencies=[Depends(require_api_token)])
def update_task_mode(
    task_id: str,
    payload: TaskModePayload,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """人工确认后切换智能 / 脚本通道。"""
    _task_for_user(task_id, user)
    try:
        return _task_payload(scheduler.set_task_mode(task_id, payload.mode))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/tasks/trash", dependencies=[Depends(require_api_token)])
def read_task_trash(user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    owner = None if _sees_all_tasks(user) else user.id
    return {"items": [_task_payload(item) for item in scheduler.list_trashed_tasks(owner)]}


@app.post("/tasks/trash/{task_id}/restore", dependencies=[Depends(require_api_token)])
def restore_task(
    task_id: str, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    owner = None if _sees_all_tasks(user) else user.id
    task = scheduler.restore_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="回收站中没有该任务")
    if not _sees_all_tasks(user) and scheduler.task_owner(task) not in ("", owner):
        raise HTTPException(status_code=404, detail="回收站中没有该任务")
    return _task_payload(task)


@app.delete("/tasks/trash", dependencies=[Depends(require_api_token)])
def empty_task_trash(user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    owner = None if _sees_all_tasks(user) else user.id
    return {"ok": True, "removed": scheduler.empty_trash(owner)}


@app.delete("/tasks/trash/{task_id}", dependencies=[Depends(require_api_token)])
def purge_task(
    task_id: str, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    _task_for_user(task_id, user)
    if not scheduler.purge_task(task_id):
        raise HTTPException(status_code=404, detail="回收站中没有该任务")
    return {"ok": True}


@app.delete("/tasks/{task_id}", dependencies=[Depends(require_api_token)])
def remove_task(
    task_id: str, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    """删除任务：移入回收站保留 30 天，期间可恢复。"""
    _task_for_user(task_id, user)
    if not scheduler.delete_task(task_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"ok": True}


@app.post("/tasks/{task_id}/run", dependencies=[Depends(require_api_token)])
def run_task_now(
    task_id: str, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    _task_for_user(task_id, user)
    task = scheduler.execute_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return _task_payload(task)


@app.get("/tasks/{task_id}/runs", dependencies=[Depends(require_api_token)])
def task_runs(
    task_id: str,
    limit: int = Query(20, ge=1, le=100),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """任务执行历史（最近 N 次，含重试次数与错误）。"""
    _task_for_user(task_id, user)
    return {"items": scheduler.list_runs(task_id, limit)}
