"""FastAPI 入口。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import tempfile
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware

from app import __version__
from app.config import (
    ROLE_CAPABILITY_RULES,
    active_context_window,
    active_model_profile,
    get_settings,
    model_has_capability,
    model_profile_by_name,
    model_profiles,
    normalize_model_capabilities,
    role_capability_error,
    update_runtime_settings,
    video_model_profile,
    vision_model_profile,
)
from app.core import (
    ab_stats,
    budget_advice,
    dashboard,
    data_alerts,
    data_import,
    db,
    deploy,
    eval_report,
    exporter,
    feedback,
    freshness,
    im_bot,
    knowledge,
    llm_budget,
    material_ai,
    material_analysis,
    material_lifecycle,
    material_performance,
    mcp_hub,
    meta_store,
    metric_alerts,
    playbooks,
    report_digest,
    scheduler,
    security,
    shares,
    stream_bus,
    targets,
    task_repair,
    video_auto,
    video_brand,
    video_delivery,
    video_edit,
    video_quality,
    video_render,
    video_review,
    video_script,
    video_studio,
    web_search,
)
from app.core import auth as auth_store
from app.core import context as context_store
from app.core import credits as credit_store
from app.core import live_chat as live_chat_store
from app.core import memory as memory_store
from app.core import notices as notice_store
from app.core import notifier as notify_channel
from app.core import preferences as preference_store
from app.core.attachments import (
    IMAGE_EXTENSIONS,
    MAX_FILE_BYTES,
    AttachmentError,
    describe_attachment,
    parse_upload,
    parse_video_file,
    promote_to_table,
)
from app.core.credits import CreditStorageError, InsufficientCreditsError
from app.core.data_import import DataImportError
from app.core.graph import (
    AgentBusyError,
    public_response,
    run_agent,
    stream_agent,
    timeout_result,
)
from app.core.llm import ModelListError, list_available_models_catalog, llm_client
from app.core.llm_budget import TurnBudgetExceeded
from app.core.ratelimit import rate_limiter
from app.core.stream_sessions import stream_registry
from app.core.video_reader import MAX_VIDEO_FILE_BYTES, VIDEO_EXTENSIONS
from app.skills import (
    empty_skill_trash,
    list_skill_versions,
    list_skills,
    list_trashed_skills,
    purge_skill,
    reload_skills,
    restore_skill,
    restore_skill_version,
    save_skill,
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
    # 账号体系：建表 + 空库创建初始超级管理员 + 历史会话归属
    try:
        admin = auth_store.bootstrap_admin()
        if admin:
            context_store.claim_legacy_sessions(admin.id)
        # 老库中仍在使用默认/弱口令的超管：启动时打提醒标记（仅提醒，不强制改密）
        auth_store.flag_weak_passwords()
        # 积分表：余额与流水（数据库不可用时自动降级为进程内存储）
        credit_store.ensure_schema()
        if get_settings().auth_enabled:
            # 历史任务/会话优先归到超级管理员名下
            first_admin = next(
                (item for item in auth_store.list_users() if item.role == "super_admin"),
                None,
            ) or next(
                (item for item in auth_store.list_users() if auth_store.is_admin_role(item.role)),
                None,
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
    # 用户偏好建表：主题/回答模式/看板筛选等按账号入库
    try:
        preference_store.ensure_schema()
    except Exception:
        pass
    # 老库自动补 chat_turn.response_json，历史会话可还原完整回答卡片
    try:
        context_store.ensure_turn_response_column()
    except Exception:
        pass
    if getattr(get_settings(), "scheduler_in_web", True):
        # 默认随 Web 进程启动调度；分离部署时设 SCHEDULER_IN_WEB=false，
        # 由独立调度进程 scripts/run_scheduler.py 负责（两者用 MySQL GET_LOCK 互斥）
        started_scheduler = scheduler.start()
        # 文件夹半自动通道：CSV 丢 config/import_drop/ 自动入库（可 FOLDER_WATCH_ENABLED 关）
        # 只在取得调度实例锁的进程里启动，避免多 worker/多副本同时扫描同一目录重复导入
        if started_scheduler:
            from app.core import folder_watch

            folder_watch.start()
    # trace 日志按保留天数清理，避免 logs 卷无限增长
    try:
        from app.core import usage as usage_stats

        usage_stats.prune_old_traces(get_settings().log_retention_days)
    except Exception:  # 清理失败不阻断启动
        pass
    try:
        yield
    finally:
        if getattr(get_settings(), "scheduler_in_web", True):
            from app.core import folder_watch

            folder_watch.stop()
            await scheduler.stop()


# 接口文档默认关闭（公网不暴露 Swagger / OpenAPI），需要时显式设置 DOCS_ENABLED=true
_DOCS_ENABLED = bool(get_settings().docs_enabled)
app = FastAPI(
    title="短视频投放数据分析 Agent",
    description="自然语言取数：受控 SELECT + 结果校验 + 投放日报",
    version=__version__,
    lifespan=lifespan,
    docs_url="/docs" if _DOCS_ENABLED else None,
    redoc_url="/redoc" if _DOCS_ENABLED else None,
    openapi_url="/openapi.json" if _DOCS_ENABLED else None,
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
    "/memory",
    "/notices",
}
# 敏感写接口前缀：同样命中 rate_limit_per_min（默认 30/分钟），防跑任务/建脚本刷爆额度
_RATE_LIMIT_PREFIXES = (
    "/tasks",
    "/auth/users",
    "/skills",
    "/knowledge",
    "/data/",
    "/demo-data",
    "/mcp/",
    "/video-render",
    "/materials",
)
# 登录与验证码：按 IP 独立限速，防爆破与刷验证码
_LOGIN_RATE_PATHS = {"/auth/login", "/auth/captcha", "/auth/register"}
_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}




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
# 每请求生成追踪码：错误响应三键 {detail, code, request_id}
# code 与 detail 一样直接给面向用户的中文报错信息（不再暴露英文机器码）：
# 优先用业务实际的报错文案，框架内置的英文默认文案则回退到中文状态提示
_ERROR_MESSAGE_BY_STATUS = {
    400: "请求参数不正确，请检查输入后重试",
    401: "请先登录",
    402: "积分不足，请联系超级管理员分配积分",
    403: "没有权限执行此操作",
    404: "请求的资源不存在",
    405: "请求方法不允许",
    409: "与当前状态冲突，例如同名资源已存在",
    413: "请求内容超过大小限制",
    422: "参数校验未通过，请检查必填项与格式",
    429: "请求过于频繁，请稍后再试",
    500: "服务内部错误，请稍后重试",
    502: "后端服务未就绪或正在重启，请稍后重试",
    503: "服务暂不可用，请稍后重试",
    504: "请求超时，请稍后重试",
}

# Starlette/FastAPI 内置英文默认 detail（不算实际业务报错），命中时改给中文提示
_GENERIC_EN_DETAILS = {
    "bad request",
    "unauthorized",
    "forbidden",
    "not found",
    "method not allowed",
    "conflict",
    "payload too large",
    "unprocessable entity",
    "too many requests",
    "internal server error",
    "bad gateway",
    "service unavailable",
    "gateway timeout",
    "there was an error parsing the body",
}


def _fallback_error_message(status_code: int) -> str:
    return _ERROR_MESSAGE_BY_STATUS.get(status_code, f"请求失败（HTTP {status_code}）")


def _error_message(status_code: int, detail: str) -> str:
    text = (detail or "").strip()
    if text and text.lower() not in _GENERIC_EN_DETAILS:
        return text
    return _fallback_error_message(status_code)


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

    # 审计：只记写操作且成功（<400）的请求；知识库操作额外记录失败请求（额度不足/并发/参数错误等）。
    # 审计写库是同步 I/O，放到线程池执行，避免阻塞事件循环（SSE 流与并发请求会卡顿）
    path = request.url.path
    is_knowledge_op = path.startswith("/knowledge")
    if audit_store.should_audit(request.method, path) and (
        response.status_code < 400 or is_knowledge_op
    ):
        user = getattr(request.state, "user", None)
        audit_args = {
            "user_id": str(getattr(user, "id", "") or ""),
            "username": str(getattr(user, "username", "") or ""),
            "method": request.method,
            "path": path,
            "status_code": response.status_code,
            "request_id": request_id,
            "action": str(getattr(request.state, "audit_action", "") or ""),
            "detail": getattr(request.state, "audit_detail", None),
        }
        try:
            await asyncio.to_thread(audit_store.record, **audit_args)
        except Exception:
            pass  # 审计失败不能影响业务响应
    return response


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    """把 FastAPI 默认 {detail} 扩展为三键包络；detail 与 code 统一为实际中文报错文案。"""
    raw_detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    message = _error_message(exc.status_code, raw_detail)
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "detail": message,
            "code": message,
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
            "code": "参数校验未通过，请检查必填项与格式",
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
            "code": "服务内部错误，请稍后重试",
            "request_id": getattr(request.state, "request_id", ""),
        },
    )


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    settings = get_settings()
    path = request.url.path
    # 写操作一律限流；GET /auth/captcha 也要限流（每次都会生成 SVG 并写存储）
    if request.method not in _WRITE_METHODS and path not in _LOGIN_RATE_PATHS:
        return await call_next(request)
    client = _client_ip(request)
    if path in _LOGIN_RATE_PATHS:
        limit = int(settings.auth_login_rate_per_min)
        bucket = f"login:ip:{client}"
    elif path in _RATE_LIMIT_PATHS or path.startswith(_RATE_LIMIT_PREFIXES):
        limit = int(settings.rate_limit_per_min)
        bucket = f"sensitive:ip:{client}"
    else:
        # 其余写操作（会话重命名、通知已读、删除回收站等）走较宽松的总量上限
        limit = int(settings.write_rate_limit_per_min)
        bucket = f"write:ip:{client}"
    if limit > 0:
        # 限流计数可能走同步 Redis / 进程锁：放线程池执行，避免阻塞事件循环
        allowed, retry_after = await asyncio.to_thread(rate_limiter.hit, bucket, limit)
        if not allowed:
            logger.warning("rate limited path=%s client=%s", path, client)
            retry_message = f"请求过于频繁，请 {retry_after} 秒后再试"
            return JSONResponse(
                status_code=429,
                content={
                    "detail": retry_message,
                    "code": retry_message,
                    "retry_after": retry_after,
                },
                headers={"Retry-After": str(retry_after)},
            )
    return await call_next(request)


@app.middleware("http")
async def body_size_middleware(request: Request, call_next):
    """拦截超大请求体：只按声明的 Content-Length 判断，不额外读取请求流。"""
    limit = int(get_settings().max_request_bytes)
    # 素材上传按素材自身限制（视频 200MB / 图片 20MB）在接口内流式校验，不受全局请求体上限约束
    if request.url.path.startswith("/materials/upload"):
        limit = material_analysis.MAX_VIDEO_BYTES + 1024 * 1024
    declared = request.headers.get("content-length")
    if limit > 0 and declared:
        try:
            length = int(declared)
        except ValueError:
            return JSONResponse(
                status_code=400,
                content={"detail": "Content-Length 不合法", "code": "Content-Length 不合法"},
            )
        if length > limit:
            too_large_message = f"请求体超过 {limit // (1024 * 1024)}MB 限制"
            return JSONResponse(
                status_code=413,
                content={
                    "detail": too_large_message,
                    "code": too_large_message,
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
# 注意：/docs、/redoc、/openapi.json 仅在显式开启 DOCS_ENABLED 时公开；
# /prometheus/metrics 默认需要登录或携带 API_TOKEN，见 auth_guard_middleware
_PUBLIC_PATHS = {
    "/health",
    "/auth/config",
    "/auth/captcha",
    "/auth/login",
    "/auth/register",
}
if _DOCS_ENABLED:
    _PUBLIC_PATHS |= {"/docs", "/redoc", "/openapi.json"}
_PUBLIC_PREFIXES = ("/assets/", "/static/", "/share/", "/review/", "/im/webhook/")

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
    if path == "/prometheus/metrics" and settings.metrics_public:
        return await call_next(request)

    token = (
        request.headers.get("X-Auth-Token")
        or _bearer_token(request.headers.get("Authorization"))
        or request.cookies.get(_AUTH_COOKIE, "").strip()
    )
    # 令牌校验会查库/查 Redis 缓存（同步 I/O）：放线程池，避免阻塞事件循环
    user = await asyncio.to_thread(auth_store.user_from_token, token)
    if user is None:
        # Prometheus 抓取：不允许匿名，但可用 API_TOKEN / SETTINGS_TOKEN 作为 Bearer
        if path == "/prometheus/metrics":
            provided = (
                _bearer_token(request.headers.get("Authorization"))
                or request.headers.get("X-Metrics-Token", "").strip()
            )
            expected = [settings.api_token, settings.settings_token]
            if provided and any(
                item and secrets.compare_digest(provided, item) for item in expected
            ):
                return await call_next(request)
        return JSONResponse(
            status_code=401,
            content={"detail": "请先登录", "code": "请先登录"},
        )
    # 弱口令标记（must_change_password）仅用于提示提醒，不拦截任何接口
    request.state.user = user
    response = await call_next(request)
    # 登录态滑动续期：Cookie 会话使用中每满 renew 周期（默认 7 天）自动换新并顺延 30 天，
    # 超过 30 天未登录才需要重新登录
    cookie_token = request.cookies.get(_AUTH_COOKIE, "").strip()
    if cookie_token == token:
        payload = auth_store.decode_token(token)
        if auth_store.token_needs_renew(payload):
            try:
                _set_auth_cookie(response, request, auth_store.issue_token(user))
            except Exception:  # noqa: BLE001 - 续期失败不影响本次请求
                logger.debug("登录态自动续期失败", exc_info=True)
    return response


# JSON / 文本响应压缩（SSE 保持不压缩，否则流式会被缓冲）
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5, exclude_content_types=("text/event-stream",))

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


class TurnDeleteRequest(BaseModel):
    """删除对话轮次：按追踪码或轮次序号定位，至少提供一个。"""

    request_ids: list[str] = Field(default_factory=list, max_length=20)
    seqs: list[int] = Field(default_factory=list, max_length=20)


class NoticeCreate(BaseModel):
    """通知落库请求；id/ts 可由前端补传，用于迁移历史本地通知。"""

    id: str | None = Field(default=None, max_length=64)
    type: Literal["anomaly", "error", "skill"] = "error"
    title: str = Field(..., min_length=1, max_length=200)
    detail: str = Field(default="", max_length=500)
    ts: int | None = Field(default=None, ge=0)


class MetricAlertRuleRequest(BaseModel):
    """指标巡检规则（新增/更新共用；更新时未传字段沿用旧值）。"""

    name: str | None = Field(default=None, max_length=80)
    metric: str = Field(..., max_length=16)
    op: str = Field(default="gt", max_length=8)
    threshold: float
    scope_type: str = Field(default="all", max_length=16)
    scope_value: str = Field(default="", max_length=128)
    consecutive_days: int = Field(default=1, ge=1, le=14)
    enabled: bool = True


class TargetRequest(BaseModel):
    """投放目标/预算设定（新增/更新共用；更新时未传字段沿用旧值）。"""

    name: str | None = Field(default=None, max_length=80)
    metric: str = Field(..., max_length=16)
    op: str = Field(default="lte", max_length=8)
    target_value: float
    scope_type: str = Field(default="all", max_length=16)
    scope_value: str = Field(default="", max_length=128)
    period_type: str = Field(default="monthly", max_length=16)
    start_date: str | None = Field(default=None, max_length=10)
    end_date: str | None = Field(default=None, max_length=10)
    note: str = Field(default="", max_length=120)
    enabled: bool = True


class DigestSubscriptionRequest(BaseModel):
    """投放简报（日报 / 周报）订阅配置。"""

    enabled: bool = False
    frequency: str = Field(default="daily", max_length=16)
    time: str = Field(default="09:00", max_length=5)
    weekday: int = Field(default=0, ge=0, le=6)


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
            "回答模式：fast=快速（默认，不开启深度思考），deep=深度思考，auto=按问句难度与"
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


class ExportRequest(BaseModel):
    format: str = Field(..., pattern="^(csv|xlsx|docx|pdf)$")
    filename: str = Field(default="ad-agent-export", max_length=100)
    title: str = Field(default="投放数据", max_length=120)
    question: str = Field(default="", max_length=500)
    report: str = Field(default="", max_length=30000)
    date_start: str = Field(default="", max_length=20)
    date_end: str = Field(default="", max_length=20)
    source_note: str = Field(default="", max_length=1000)
    columns: list[dict[str, Any]] = Field(default_factory=list, max_length=60)
    rows: list[dict[str, Any]] = Field(default_factory=list, max_length=2000)


class UserPreferencesPatch(BaseModel):
    theme: Literal["light", "dark", "system"] | None = None
    thinking_mode: Literal["fast", "deep", "auto"] | None = None
    sider_collapsed: bool | None = None
    onboarding_seen: bool | None = None
    dashboard_view: dict[str, Any] | None = None
    known_auto_skills: list[str] | None = None
    notified_task_failures: list[str] | None = None


class ChatLiveStatePayload(BaseModel):
    """当前账号正在回复/排队的对话状态快照（结构由 live_chat 模块清洗校验）。"""

    state: dict[str, Any] = Field(default_factory=dict)


class FeedbackRequest(BaseModel):
    request_id: str = Field(default="", max_length=64)
    question: str = Field(default="", max_length=2000)
    report: str = Field(default="", max_length=50000)
    rating: str = Field(..., pattern="^(good|bad)$")
    reason: str = Field(default="", max_length=200)


class FeedbackPatchRequest(BaseModel):
    advice_quality: str | None = Field(default=None, max_length=16)
    adopted: str | None = Field(default=None, max_length=16)
    outcome: str | None = Field(default=None, max_length=16)


class EvalCaseRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)
    case_type: str = Field(default="normal", max_length=16)
    expected_check: str = Field(default="row_count>0", max_length=255)
    expected_sql: str = Field(default="", max_length=4000)


class FollowupClickRequest(BaseModel):
    request_id: str = Field(default="", max_length=64)
    question: str = Field(..., min_length=1, max_length=300)
    label: str = Field(default="", max_length=40)
    index: int = Field(default=0, ge=0, le=50)
    total: int = Field(default=0, ge=0, le=50)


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
    # 通知外发地址；留空表示不修改，"-" 表示清除（前端只回显掩码）
    notify_webhook_url: str | None = Field(default=None, max_length=1024)
    # 通知外发开关：关闭后保留地址，仅停止自动外发（站内通知照常记录）
    notify_webhook_enabled: bool | None = None
    # 真实巨量引擎 API（在数据源页面配置；令牌留空表示保留已保存值）
    oceanengine_base_url: str | None = Field(default=None, max_length=255)
    oceanengine_access_token: str | None = Field(default=None, max_length=512)
    oceanengine_advertiser_id: str | None = Field(default=None, max_length=64)
    oceanengine_timeout_sec: int | None = Field(default=None, ge=5, le=120)
    # IM 双向机器人：令牌与回复 Webhook 留空保留、"-" 清除
    im_bot_enabled: bool | None = None
    im_bot_verify_token: str | None = Field(default=None, max_length=256)
    im_bot_reply_webhook: str | None = Field(default=None, max_length=1024)
    im_bot_allowed_users: str | None = Field(default=None, max_length=1000)
    im_bot_account_username: str | None = Field(default=None, max_length=64)


class ShareRequest(BaseModel):
    expires_days: int = Field(default=7, ge=1, le=30)
    title: str | None = Field(default=None, max_length=120)
    # 选填访问密码：设置后访客需输入正确密码才能查看快照
    password: str = Field(default="", max_length=32)


class SkillUpdate(BaseModel):
    enabled: bool | None = None
    title: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    keywords: list[str] | None = None
    priority: int | None = Field(default=None, ge=-100, le=1000)
    guidance: str | None = Field(default=None, max_length=20000)


class SkillCreate(SkillUpdate):
    name: str = Field(..., min_length=2, max_length=64, pattern=r"^[a-z][a-z0-9_]{1,63}$")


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
    frequency: str = Field(default="daily", pattern="^(daily|weekdays|weekly)$")
    # 每周任务的执行星期（0=周一 … 6=周日），与 scheduler.FREQUENCIES 的 weekly 对齐
    weekday: int = Field(default=0, ge=0, le=6)
    time: str = Field(default="09:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    enabled: bool = True
    # 数据同步任务（execution_mode=sync）：数据源/目标表/展示名/回看天数
    sync: dict[str, Any] | None = Field(default=None)


class TaskRunRequest(BaseModel):
    """手动运行数据同步任务时可选传入补数区间；不传则按原有水位窗口运行。"""

    date_start: str | None = Field(default=None, max_length=10)
    date_end: str | None = Field(default=None, max_length=10)


# 兼容旧引用：部分测试/脚本可能按这个名字导入
TaskRunPayload = TaskRunRequest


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
        if not auth_store.is_admin_role(user.role):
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


def require_settings_super_admin(
    request: Request,
    x_settings_token: Annotated[str | None, Header()] = None,
) -> None:
    """高敏感配置接口（模型/API Key、数据库连接、MCP、通知外发）：仅超级管理员可用。"""
    if get_settings().auth_enabled:
        user = _request_user(request)
        if user is None:
            raise HTTPException(status_code=401, detail="请先登录")
        if not auth_store.is_super_admin(user.role):
            raise HTTPException(
                status_code=403,
                detail="该操作仅超级管理员可用（模型与密钥配置、数据源连接、MCP 等系统配置已收紧权限）",
            )
        return
    expected = get_settings().settings_token
    if not expected:
        _require_local_without_token(
            request, token_name="SETTINGS_TOKEN", scope="系统配置接口"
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
    """需要登录的接口依赖：返回当前用户，未启用登录时给本机管理员身份。

    单机模式的 id 与 memory_user 保持同一主体（浏览器设备 ID 或 local），
    否则会话列表/历史按 id="local" 过滤，匹配不到按设备 ID 落库的会话。
    """
    if not get_settings().auth_enabled:
        owner_id = memory_store.normalize_user_id(request.headers.get("X-User-Id")) or "local"
        return auth_store.User(id=owner_id, username="local", role="admin", status="active")
    user = _request_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    return user


def require_admin(user: auth_store.User = Depends(current_user)) -> auth_store.User:
    if not auth_store.is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="该操作仅管理员可用")
    return user


def require_super_admin(user: auth_store.User = Depends(current_user)) -> auth_store.User:
    """用户管理、积分分配仅超级管理员可用。"""
    if not auth_store.is_super_admin(user.role):
        raise HTTPException(status_code=403, detail="该操作仅超级管理员可用")
    return user


def _user_public(user: auth_store.User) -> dict[str, Any]:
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


def _require_credits(user_id: str) -> None:
    """AI 调用前的积分拦截：余额为 0 直接 402，不发起任何模型调用。"""
    try:
        credit_store.ensure_can_use(user_id)
    except InsufficientCreditsError as exc:
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except CreditStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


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
            "credit_weight": float(profile.get("credit_weight") or 1.0),
            "capabilities": normalize_model_capabilities(profile.get("capabilities")),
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
            (vision := vision_model_profile(settings))
            and vision.get("model")
            and vision.get("base_url")
            and vision.get("api_key")
        ),
        "video_model": str((video_model_profile(settings) or {}).get("model") or ""),
        "video_configured": bool(
            (video := video_model_profile(settings))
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
            "POST /tasks/{id}/ai-fix",
            "GET /tasks/trash",
            "POST /tasks/trash/{id}/restore",
            "DELETE /tasks/trash/{id}",
        ],
    }


@app.get("/examples")
def read_examples() -> dict[str, Any]:
    """首页推荐问题示例（与前端 FALLBACK_EXAMPLES 保持一致，供无前端构建/外部调用方使用）。"""
    return {
        "items": [
            {
                "label": "上周计划消耗与线索成本",
                "question": "上周各计划的消耗和线索成本是多少",
                "category": "normal",
            },
            {
                "label": "找出线索成本异常",
                "question": "最近 7 天有没有线索成本异常的计划",
                "category": "anomaly",
            },
            {
                "label": "渠道点击率对比",
                "question": "最近 7 天各渠道的点击率对比怎么样",
                "category": "normal",
            },
            {
                "label": "投产比最差的计划",
                "question": "上周投产比最差的三个计划是哪些",
                "category": "normal",
            },
        ]
    }


# ---------------------------------------------------------------- 自定义流程（Playbook）
class PlaybookCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=40)
    steps: list[str] = Field(..., min_length=1, max_length=10)
    keywords: list[str] | None = Field(default=None, max_length=12)


class PlaybookUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    steps: list[str] | None = Field(default=None, min_length=1, max_length=10)
    keywords: list[str] | None = Field(default=None, max_length=12)
    enabled: bool | None = None


@app.get("/playbooks", dependencies=[Depends(require_api_token)])
def read_playbooks(
    scope: Literal["mine", "all"] = Query(default="mine"),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """流程列表；管理员传 scope=all 可查看全部账号的流程。"""
    include_all = scope == "all" and (
        not get_settings().auth_enabled or auth_store.is_admin_role(user.role)
    )
    return {"items": playbooks.list_playbooks(user.id, include_all=include_all)}


@app.post("/playbooks", dependencies=[Depends(require_api_token)], status_code=201)
def create_playbook_route(
    payload: PlaybookCreateRequest, user_id: str = Depends(memory_user)
) -> dict[str, Any]:
    """新建/同名覆盖一个自定义流程。"""
    try:
        item = playbooks.create_playbook(
            payload.name,
            payload.steps,
            keywords=payload.keywords or [],
            owner_id=user_id,
            source="api",
        )
    except playbooks.PlaybookError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"item": item}


@app.put("/playbooks/{playbook_id}", dependencies=[Depends(require_api_token)])
def update_playbook_route(
    playbook_id: str,
    payload: PlaybookUpdateRequest,
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    try:
        item = playbooks.update_playbook(
            playbook_id,
            name=payload.name,
            steps=payload.steps,
            keywords=payload.keywords,
            enabled=payload.enabled,
            owner_id=user_id,
        )
    except playbooks.PlaybookError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="流程不存在")
    return {"item": item}


@app.delete("/playbooks/{playbook_id}", dependencies=[Depends(require_api_token)])
def delete_playbook_route(
    playbook_id: str, user_id: str = Depends(memory_user)
) -> dict[str, Any]:
    if not playbooks.delete_playbook(playbook_id, owner_id=user_id):
        raise HTTPException(status_code=404, detail="流程不存在")
    return {"ok": True, "id": playbook_id}


@app.post("/playbooks/{playbook_id}/run", dependencies=[Depends(require_api_token)])
def run_playbook_route(
    playbook_id: str, user_id: str = Depends(memory_user)
) -> dict[str, Any]:
    """手动执行一个流程：逐步跑完并返回合成报告（同步接口，耗时随步骤数增长）。"""
    _require_credits(user_id)
    item = playbooks.get_playbook(playbook_id, owner_id=user_id)
    if item is None:
        raise HTTPException(status_code=404, detail="流程不存在")
    if not item.get("enabled", True):
        raise HTTPException(status_code=400, detail="流程已停用")
    try:
        result = playbooks.run_playbook(item, user_id=user_id)
    except InsufficientCreditsError as exc:
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except CreditStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return public_response(result)


@app.get("/usage/summary")
def usage_summary(
    days: int = Query(default=7, ge=1, le=30),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """LLM 用量：近 N 天按天 tokens 与请求数（本地 trace 日志聚合）。

    登录体系开启时：普通用户与管理员只统计本人消耗，超级管理员统计系统全部；
    单机模式（未启用登录）保持全站口径。
    """
    from app.core import usage as usage_stats

    scope_user_id: str | None = None
    if get_settings().auth_enabled and not auth_store.is_super_admin(user.role):
        scope_user_id = user.id
    return usage_stats.summary(days, user_id=scope_user_id)


@app.get("/admin/ops/overview", dependencies=[Depends(require_api_token)])
def admin_ops_overview(
    days: int = Query(default=7, ge=1, le=90),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """管理员运营看板：近 N 天按用户/模型聚合积分消耗、Token、活跃会话与点踩率。

    超管看全站；普通管理员按所属组织账号范围统计；普通用户返回 403。
    """
    from app.core import ops as ops_store

    if get_settings().auth_enabled and not auth_store.is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="该操作仅管理员可用")
    allowed: set[str] | None = None
    if get_settings().auth_enabled and not auth_store.is_super_admin(user.role):
        org_scope = _org_scope_ids(user)
        if org_scope is not None:
            allowed = set(org_scope)
    return ops_store.overview(days, allowed_user_ids=allowed)


class BackupVerifyRequest(BaseModel):
    filename: str = Field(default="", max_length=255)


class BackupDrillCreate(BaseModel):
    backup_file: str = Field(min_length=1, max_length=255)
    result: Literal["success", "failed"] = "success"
    duration_sec: int = Field(default=0, ge=0, le=86400)
    target_db: str = Field(default="ad_agent_drill", max_length=64)
    note: str = Field(default="", max_length=500)
    stats_rows: int | None = Field(default=None, ge=0, le=10**12)
    latest_date: str = Field(default="", max_length=32)


@app.get("/admin/backup/status", dependencies=[Depends(require_api_token)])
def admin_backup_status(_: auth_store.User = Depends(require_admin)) -> dict[str, Any]:
    """管理员查看数据库备份状态、最近校验与恢复演练记录。"""
    from app.core import backup_status

    return backup_status.status()


@app.post("/admin/backup/verify", dependencies=[Depends(require_api_token)])
def admin_backup_verify(
    payload: BackupVerifyRequest,
    _: auth_store.User = Depends(require_admin),
) -> dict[str, Any]:
    """只读校验备份文件可解压且包含建表语句（不恢复数据库）。"""
    from app.core import backup_status

    try:
        return backup_status.verify_backup(payload.filename.strip())
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/admin/backup/drills", dependencies=[Depends(require_api_token)])
def admin_backup_drill_create(
    payload: BackupDrillCreate,
    user: auth_store.User = Depends(require_admin),
) -> dict[str, Any]:
    """登记一次恢复演练结果（含备份文件、耗时、核对行数与备注）。"""
    from app.core import backup_status

    try:
        item = backup_status.record_drill(
            backup_file=payload.backup_file.strip(),
            result=payload.result,
            duration_sec=payload.duration_sec,
            target_db=payload.target_db,
            note=payload.note,
            stats_rows=payload.stats_rows,
            latest_date=payload.latest_date,
            operator_id=user.id,
            operator_name=user.username,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except backup_status.BackupStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"item": item}


@app.get("/audit", dependencies=[Depends(require_settings_token)])
def audit_logs(
    limit: int = Query(default=50, ge=1, le=200),
    user_id: str = Query(default="", max_length=64),
    path_prefix: str = Query(default="", max_length=128),
    action: str = Query(default="", max_length=32),
    keyword: str = Query(default="", max_length=64),
) -> dict[str, Any]:
    """审计日志查询：谁在什么时候对什么做了什么（写操作）。"""
    from app.core import audit as audit_store

    return {"items": audit_store.query_logs(limit, user_id, path_prefix, action, keyword)}


@app.get("/audit/export", dependencies=[Depends(require_settings_token)])
def audit_export(
    limit: int = Query(default=2000, ge=1, le=5000),
    user_id: str = Query(default="", max_length=64),
    path_prefix: str = Query(default="", max_length=128),
    action: str = Query(default="", max_length=32),
    keyword: str = Query(default="", max_length=64),
    format: str = Query(default="csv", max_length=8),
) -> Response:
    """按当前筛选条件导出审计记录，支持 CSV / Excel / JSON（最多 5000 条）。"""
    from app.core import audit as audit_store

    fmt = str(format if isinstance(format, str) else "csv").strip().lower() or "csv"
    if fmt not in audit_store.EXPORT_FORMATS:
        raise HTTPException(
            status_code=400,
            detail="不支持的导出格式：仅支持 csv / xlsx / json",
        )
    rows = audit_store.query_logs(limit, user_id, path_prefix, action, keyword)
    media_type, ext = audit_store.EXPORT_FORMATS[fmt]
    if fmt == "csv":
        content = audit_store.export_csv(rows).encode("utf-8")
    elif fmt == "xlsx":
        content = audit_store.export_xlsx(rows)
    else:
        content = audit_store.export_json(rows).encode("utf-8")
    filename = f"audit_logs_{datetime.now().strftime('%Y%m%d_%H%M%S')}.{ext}"
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Export-Count": str(len(rows)),
        },
    )


@app.get("/prometheus/metrics")
def prometheus_metrics(request: Request) -> Response:
    """Prometheus 抓取端点（业务 /metrics 已被指标口径占用，故用此路径）。

    登录体系开启时由 auth_guard 校验登录；单机模式（登录关闭）下若未开启
    METRICS_PUBLIC，则必须携带 API_TOKEN / SETTINGS_TOKEN（或仅本机访问），
    避免配置了访问令牌仍被同网段匿名抓取。
    """
    settings = get_settings()
    if not bool(getattr(settings, "metrics_public", False)) and not settings.auth_enabled:
        expected_tokens = [
            token for token in (settings.api_token, settings.settings_token) if token
        ]
        if expected_tokens:
            provided = (
                _bearer_token(request.headers.get("Authorization"))
                or request.headers.get("X-Metrics-Token", "").strip()
                or request.headers.get("X-Settings-Token", "").strip()
            )
            if not provided or not any(
                secrets.compare_digest(provided, item) for item in expected_tokens
            ):
                raise HTTPException(status_code=401, detail="监控指标访问令牌缺失或不正确")
        else:
            _require_local_without_token(
                request, token_name="API_TOKEN", scope="监控指标接口"
            )
    from app.core.metrics import get_metrics

    return Response(
        content=get_metrics(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


def _health_full_allowed(request: Request, settings: Any) -> bool:
    """完整健康详情只给已登录用户或持有 API_TOKEN 的调用方（如监控）。

    匿名访问 /health 只返回 {status}，不暴露安全告警、数据日期与内部报错。
    未启用账号体系（单机模式）时视为本机管理员，保持完整输出。
    """
    if not settings.auth_enabled:
        return True
    token = (
        request.headers.get("X-Auth-Token")
        or _bearer_token(request.headers.get("Authorization"))
        or request.cookies.get(_AUTH_COOKIE, "").strip()
    )
    if token and auth_store.user_from_token(token) is not None:
        return True
    provided = _bearer_token(request.headers.get("Authorization"))
    return bool(provided and settings.api_token and secrets.compare_digest(provided, settings.api_token))


@app.get("/health")
def health(request: Request) -> dict[str, Any]:
    settings = get_settings()
    db_ok, db_message = db.ping()
    if not _health_full_allowed(request, settings):
        return {"status": "ok" if db_ok else "degraded"}
    vision = vision_model_profile(settings)
    vision_ready = bool(
        vision
        and vision.get("model")
        and vision.get("base_url")
        and vision.get("api_key")
    )
    video = video_model_profile(settings)
    video_ready = bool(
        video
        and video.get("model")
        and video.get("base_url")
        and video.get("api_key")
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
            "管理员引导口令为默认/弱口令：建议设置 AUTH_BOOTSTRAP_PASSWORD，"
            "并在登录后修改密码（仅提醒，不强制）"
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
        "vision": {"configured": vision_ready, "model": str((vision or {}).get("model") or "")},
        "video": {"configured": video_ready, "model": str((video or {}).get("model") or "")},
        "embedding": {"enabled": settings.embedding_enabled, "status": meta_store.embedder.status},
        "data": data_health,
        "security": {"warnings": security_warnings},
    }


@app.get("/data/quality", dependencies=[Depends(require_api_token)])
def data_quality() -> dict[str, Any]:
    """当前数据质量问题清单（只读，不发通知）。"""
    try:
        issues = data_alerts.collect_issues()
    except Exception as exc:  # noqa: BLE001 - 质量检查失败不返回 500
        return {"issues": [], "error": str(exc)}
    return {"issues": issues, "checked_at": datetime.now().isoformat(timespec="seconds")}


@app.post("/data/quality/check", dependencies=[Depends(require_settings_token)])
def data_quality_check() -> dict[str, Any]:
    """立即执行一次数据质量检查并发送未提醒过的告警（管理员及以上）。"""
    return data_alerts.run_check(force=True, notify=True)


# ---------------------------------------------------------------- 指标主动巡检


@app.get("/alerts/rules", dependencies=[Depends(require_settings_token)])
def alerts_rules_overview() -> dict[str, Any]:
    """指标巡检规则列表 + 最近一次巡检结果 + 历史记录。"""
    return metric_alerts.overview()


@app.post("/alerts/rules", dependencies=[Depends(require_settings_token)])
def alerts_rule_create(payload: MetricAlertRuleRequest) -> dict[str, Any]:
    """新增一条指标巡检规则。"""
    try:
        rule = metric_alerts.create_rule(payload.model_dump())
    except metric_alerts.MetricAlertError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {**rule, "description": metric_alerts.describe_rule(rule)}


@app.put("/alerts/rules/{rule_id}", dependencies=[Depends(require_settings_token)])
def alerts_rule_update(rule_id: str, payload: MetricAlertRuleRequest) -> dict[str, Any]:
    """更新一条指标巡检规则（支持只改启用状态）。"""
    try:
        rule = metric_alerts.update_rule(rule_id, payload.model_dump())
    except metric_alerts.MetricAlertError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {**rule, "description": metric_alerts.describe_rule(rule)}


@app.delete("/alerts/rules/{rule_id}", dependencies=[Depends(require_settings_token)])
def alerts_rule_delete(rule_id: str) -> dict[str, Any]:
    """删除一条指标巡检规则。"""
    try:
        removed = metric_alerts.delete_rule(rule_id)
    except metric_alerts.MetricAlertError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not removed:
        raise HTTPException(status_code=404, detail="规则不存在或已被删除")
    return {"ok": True, "deleted": rule_id}


@app.post("/alerts/run", dependencies=[Depends(require_settings_token)])
def alerts_run_now() -> dict[str, Any]:
    """立即按当前规则巡检一次（忽略当日已检查标记；已提醒过的同日不重复推送）。"""
    return metric_alerts.run_check(force=True, notify=True)


# ---------------------------------------------------------------- 投放目标 / 预算


@app.get("/targets", dependencies=[Depends(require_api_token)])
def targets_overview() -> dict[str, Any]:
    """目标列表与可选项（数据看板与目标管理共用）。"""
    return targets.overview()


@app.get("/targets/{target_id}/trend", dependencies=[Depends(require_api_token)])
def target_trend(target_id: str, ref_date: str = Query(default="")) -> dict[str, Any]:
    """单个目标在当前周期内按日累计的实际值与达成率（趋势折线图数据）。"""
    parsed: date | None = None
    if ref_date.strip():
        try:
            parsed = date.fromisoformat(ref_date.strip()[:10])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="ref_date 格式应为 YYYY-MM-DD") from exc
    try:
        return targets.target_trend(target_id, ref_date=parsed)
    except targets.TargetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/targets", dependencies=[Depends(require_settings_token)])
def target_create(payload: TargetRequest) -> dict[str, Any]:
    """新增一个投放目标/预算（管理员及以上）。"""
    try:
        target = targets.create_target(payload.model_dump())
    except targets.TargetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {**target, "description": targets.describe_target(target)}


@app.put("/targets/{target_id}", dependencies=[Depends(require_settings_token)])
def target_update(target_id: str, payload: TargetRequest) -> dict[str, Any]:
    """更新一个投放目标（支持只改启用状态）。"""
    try:
        target = targets.update_target(target_id, payload.model_dump())
    except targets.TargetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {**target, "description": targets.describe_target(target)}


@app.delete("/targets/{target_id}", dependencies=[Depends(require_settings_token)])
def target_delete(target_id: str) -> dict[str, Any]:
    """删除一个投放目标。"""
    try:
        removed = targets.delete_target(target_id)
    except targets.TargetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not removed:
        raise HTTPException(status_code=404, detail="目标不存在或已被删除")
    return {"ok": True, "deleted": target_id}


# ---------------------------------------------------------------- 投放简报订阅（日报 / 周报）


@app.get("/reports/digest/subscription", dependencies=[Depends(require_api_token)])
def digest_subscription() -> dict[str, Any]:
    """当前投放简报订阅配置、上次发送结果与历史。"""
    return report_digest.overview()


@app.put("/reports/digest/subscription", dependencies=[Depends(require_settings_token)])
def digest_subscription_save(payload: DigestSubscriptionRequest) -> dict[str, Any]:
    """保存投放简报订阅（管理员及以上）：日报/周报、推送时间、周几、启停。"""
    try:
        report_digest.save_subscription(payload.model_dump())
    except report_digest.DigestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return report_digest.overview()


@app.post("/reports/digest/preview", dependencies=[Depends(require_settings_token)])
def digest_preview(frequency: str = Query(default="")) -> dict[str, Any]:
    """按最新数据日生成简报预览（不发送）。"""
    freq = frequency or str(report_digest.get_subscription().get("frequency") or "daily")
    return report_digest.build_digest(freq)


@app.post("/reports/digest/send", dependencies=[Depends(require_settings_token)])
def digest_send(frequency: str = Query(default="")) -> dict[str, Any]:
    """立即发送一次简报：写管理员站内通知，并按通知外发配置推送 webhook。"""
    try:
        return report_digest.run_digest(frequency or None)
    except Exception as exc:  # noqa: BLE001
        logger.exception("report digest send failed")
        raise HTTPException(status_code=503, detail="简报发送失败，请稍后重试") from exc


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
        logger.exception("dashboard summary failed")
        raise HTTPException(status_code=503, detail="看板数据查询失败，请稍后重试") from exc


@app.get("/eval/summary", dependencies=[Depends(require_api_token), Depends(require_admin)])
def eval_summary() -> dict[str, Any]:
    """评估报告：Markdown 报告 + 结构化指标 + 最新运行记录。"""
    try:
        return eval_report.load_summary()
    except Exception as exc:  # pragma: no cover - 兜底
        logger.exception("eval summary load failed")
        raise HTTPException(status_code=500, detail="评估报告读取失败，请稍后重试") from exc


@app.get("/eval/cases/suggestion", dependencies=[Depends(require_api_token)])
def eval_case_suggestion(
    question: str = Query(default="", max_length=500),
    reason: str = Query(default="", max_length=200),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """根据点踩问题与原因，给出评测用例的默认类型和断言（管理员可用）。"""
    from app.core import eval_cases

    if get_settings().auth_enabled and not auth_store.is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="该操作仅管理员可用")
    return eval_cases.suggest_case(question, reason)


@app.get("/eval/cases", dependencies=[Depends(require_api_token)])
def eval_case_list(
    limit: int = Query(default=200, ge=1, le=500),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """列出评测用例库（管理员可用），用于反馈页判断是否已沉淀。"""
    from app.core import eval_cases

    if get_settings().auth_enabled and not auth_store.is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="该操作仅管理员可用")
    try:
        items = eval_cases.list_cases(limit)
    except Exception as exc:  # noqa: BLE001
        logger.warning("eval cases list failed: %s", exc)
        raise HTTPException(status_code=503, detail="评测用例库暂时不可用，请确认数据库已初始化") from exc
    return {"items": items, "total": len(items)}


@app.post("/eval/cases/from-feedback", dependencies=[Depends(require_api_token)])
def eval_case_from_feedback(
    payload: EvalCaseRequest,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """把一条点踩反馈沉淀为评测集用例：相同问题去重更新，不重复新增。"""
    from app.core import eval_cases

    if get_settings().auth_enabled and not auth_store.is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="该操作仅管理员可用")
    try:
        saved = eval_cases.save_case(
            payload.question,
            case_type=payload.case_type,
            expected_check=payload.expected_check,
            expected_sql=payload.expected_sql,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.warning("eval case save failed: %s", exc)
        raise HTTPException(status_code=503, detail="评测用例库暂时不可用，请确认数据库已初始化") from exc
    return {"ok": True, "case": saved, "created": saved["created"], "updated": saved["updated"]}


@app.put("/eval/cases/{case_id}", dependencies=[Depends(require_api_token)])
def eval_case_update(
    case_id: int,
    payload: EvalCaseRequest,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """编辑评测用例（管理员）；问题改成与其他用例重复时返回 400。"""
    from app.core import eval_cases

    if get_settings().auth_enabled and not auth_store.is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="该操作仅管理员可用")
    try:
        saved = eval_cases.update_case(
            case_id,
            payload.question,
            case_type=payload.case_type,
            expected_check=payload.expected_check,
            expected_sql=payload.expected_sql,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.warning("eval case update failed: %s", exc)
        raise HTTPException(status_code=503, detail="评测用例库暂时不可用，请确认数据库已初始化") from exc
    return {"ok": True, "case": saved}


@app.delete("/eval/cases/{case_id}", dependencies=[Depends(require_api_token)])
def eval_case_delete(
    case_id: int,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """删除评测用例（管理员）；如删除的是脚本内置基线用例，下次评估运行会重新写入基线。"""
    from app.core import eval_cases

    if get_settings().auth_enabled and not auth_store.is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="该操作仅管理员可用")
    try:
        deleted = eval_cases.delete_case(case_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("eval case delete failed: %s", exc)
        raise HTTPException(status_code=503, detail="评测用例库暂时不可用，请确认数据库已初始化") from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="评测用例不存在或已删除")
    return {"ok": True, "case_id": case_id}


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


def _audit_knowledge(request: Request, action: str, detail: dict[str, Any]) -> None:
    """给知识库写操作挂上审计动作与详情，响应结束后由中间件统一落库。"""
    request.state.audit_action = action
    request.state.audit_detail = detail


@app.post("/knowledge/pending/{name}/approve", dependencies=[Depends(require_settings_token)])
def approve_pending_knowledge(name: str, request: Request) -> dict[str, Any]:
    """审核通过：移入正式知识库，之后才会被 select_knowledge 选中。"""
    from app.core import knowledge_consolidate

    detail: dict[str, Any] = {
        "operation": "通过待审核知识",
        "name": name,
        "summary": f"通过待审核知识「{name}」",
    }
    _audit_knowledge(request, "knowledge_manage", detail)
    if knowledge_consolidate.is_running():
        detail["summary"] = f"通过待审核知识「{name}」失败：AI 整合进行中"
        raise HTTPException(
            status_code=409,
            detail="AI 整合进行中，暂不能通过待审核知识，请等待整合完成后再试",
        )
    try:
        doc = knowledge.approve_pending(name)
    except FileNotFoundError as exc:
        detail["summary"] = f"通过待审核知识「{name}」失败：{exc}"
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileExistsError as exc:
        detail["summary"] = f"通过待审核知识「{name}」失败：{exc}"
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        detail["summary"] = f"通过待审核知识「{name}」失败：{exc}"
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    detail.update({"title": doc.title, "auto": bool(doc.auto), "summary": f"通过待审核知识「{doc.title}」"})
    return {"ok": True, "item": _knowledge_payload(doc)}


@app.delete("/knowledge/pending/{name}", dependencies=[Depends(require_settings_token)])
def reject_pending_knowledge(name: str, request: Request) -> dict[str, Any]:
    """丢弃待审核知识，不进入正式库。"""
    detail: dict[str, Any] = {
        "operation": "丢弃待审核知识",
        "name": name,
        "summary": f"丢弃待审核知识「{name}」",
    }
    _audit_knowledge(request, "knowledge_manage", detail)
    try:
        knowledge.delete_pending(name)
    except FileNotFoundError as exc:
        detail["summary"] = f"丢弃待审核知识「{name}」失败：{exc}"
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        detail["summary"] = f"丢弃待审核知识「{name}」失败：{exc}"
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True}


@app.delete("/knowledge/{name}", dependencies=[Depends(require_settings_token)])
def delete_auto_knowledge(name: str, request: Request) -> dict[str, Any]:
    """删除已启用的自动知识；静态行业知识不可通过接口删除。"""
    title = next(
        (doc.title for doc in knowledge.load_knowledge() if doc.name == name),
        name,
    )
    detail: dict[str, Any] = {
        "operation": "删除自动知识",
        "name": name,
        "title": title,
        "summary": f"删除自动知识「{title}」",
    }
    _audit_knowledge(request, "knowledge_manage", detail)
    try:
        knowledge.delete_auto(name)
    except FileNotFoundError as exc:
        detail["summary"] = f"删除自动知识「{title}」失败：{exc}"
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        detail["summary"] = f"删除自动知识「{title}」失败：{exc}"
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True}


@app.get("/knowledge/web-learn/status", dependencies=[Depends(require_settings_token)])
def read_knowledge_web_learn_status() -> dict[str, Any]:
    """AI 外部学习额度与方式：每 7 天 1 次、每月最多 3 次；online=true 用联网检索，false 用 AI 推荐链接。"""
    from app.core import knowledge_web_learn

    return knowledge_web_learn.status()


class KnowledgeWebLearnMode(BaseModel):
    online: bool = False


@app.post("/knowledge/web-learn/mode", dependencies=[Depends(require_settings_token)])
def set_knowledge_web_learn_mode(payload: KnowledgeWebLearnMode, request: Request) -> dict[str, Any]:
    """切换 AI 学习获取外部数据的方式：联网检索 / AI 自身推荐链接（不消耗学习次数）。"""
    from app.core import knowledge_web_learn

    mode_label = "联网检索" if payload.online else "AI 能力推荐链接"
    detail: dict[str, Any] = {
        "operation": "切换 AI 学习方式",
        "online": bool(payload.online),
        "mode": mode_label,
        "summary": f"AI 学习方式切换为「{mode_label}」",
    }
    _audit_knowledge(request, "knowledge_learn_mode", detail)
    result = knowledge_web_learn.set_online(payload.online)
    detail["ready"] = bool(result.get("ready", False)) if isinstance(result, dict) else False
    return result


@app.post("/knowledge/web-learn/run", dependencies=[Depends(require_settings_token)])
def run_knowledge_web_learn(request: Request) -> dict[str, Any]:
    """触发一次 AI 外部学习：AI 自动检索网站、筛选较新的新媒体电商知识并写入已启用知识库。"""
    from app.core import knowledge_web_learn

    actor = _request_user(request)
    owner = actor.id if actor is not None else ""
    before = knowledge_web_learn.status()
    mode_label = "联网检索" if before.get("online") else "AI 能力推荐链接"
    detail: dict[str, Any] = {
        "operation": "触发 AI 学习",
        "mode": mode_label,
        "status": "running",
        "summary": f"触发 AI 学习（{mode_label}）",
    }
    _audit_knowledge(request, "knowledge_learn", detail)
    if owner:
        try:
            _require_credits(owner)
        except HTTPException as exc:
            detail.update(
                {
                    "status": "failed",
                    "code": "insufficient_credits",
                    "error": str(exc.detail),
                    "summary": f"触发 AI 学习失败：{exc.detail}",
                }
            )
            raise
    try:
        result = knowledge_web_learn.learn(owner=owner)
    except knowledge_web_learn.WebLearnError as exc:
        detail.update(
            {
                "status": "failed",
                "code": exc.code,
                "error": str(exc),
                "summary": f"触发 AI 学习失败：{exc}",
            }
        )
        status_code = {"rate_limited": 429, "busy": 409}.get(exc.code, 400)
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc

    quota = result.get("quota") if isinstance(result.get("quota"), dict) else {}
    items = result.get("items") if isinstance(result.get("items"), list) else []
    titles = [str(item.get("title") or "").strip() for item in items if isinstance(item, dict)]
    titles = [title for title in titles if title]
    learned = int(result.get("learned") or 0)
    if result.get("cancelled"):
        cancelled_reason = str(result.get("cancelled_reason") or "")
        if cancelled_reason == "timeout":
            status_text = "timeout"
            summary = "AI 学习超过 1 小时，已强制退出暂停（本次未写入知识，点击额度已消耗）"
        else:
            status_text = "cancelled"
            summary = "AI 学习已手动暂停（本次未写入知识，点击额度已消耗）"
    elif learned > 0:
        status_text = "success"
        summary = f"AI 学习完成：新增 {learned} 条已启用知识（{'、'.join(titles)}）"
    else:
        status_text = "no_result"
        summary = f"AI 学习完成：未新增知识（{result.get('message') or '无可用新资料'}）"
    remaining_bits = []
    if quota:
        remaining_bits.append(
            f"本周剩余 {quota.get('weekly_remaining', quota.get('weekly_remaining_after', '—'))} 次"
        )
        remaining_bits.append(
            f"本月剩余 {quota.get('monthly_remaining', quota.get('monthly_remaining_after', '—'))} 次"
        )
    if remaining_bits:
        summary += "；" + "，".join(remaining_bits)
    detail.update(
        {
            "status": status_text,
            "result": "cancelled" if result.get("cancelled") else ("learned" if learned else "no_result"),
            "cancelled": bool(result.get("cancelled")),
            "cancelled_reason": str(result.get("cancelled_reason") or ""),
            "learned": learned,
            "titles": titles,
            "items": [
                {"name": str(item.get("name") or ""), "title": str(item.get("title") or "")}
                for item in items
                if isinstance(item, dict)
            ],
            "mode": mode_label,
            "queries": [str(q) for q in (result.get("queries") or [])][:5]
            if isinstance(result.get("queries"), list)
            else [],
            "links": [str(u) for u in (result.get("links") or [])][:5]
            if isinstance(result.get("links"), list)
            else [],
            "sources_found": int(result.get("sources_found") or 0),
            "pages_read": int(result.get("pages_read") or 0),
            "message": str(result.get("message") or ""),
            "weekly_remaining": quota.get("weekly_remaining"),
            "monthly_remaining": quota.get("monthly_remaining"),
            "summary": summary,
        }
    )
    return result


@app.post("/knowledge/web-learn/cancel", dependencies=[Depends(require_settings_token)])
def cancel_knowledge_web_learn(request: Request) -> dict[str, Any]:
    """手动暂停正在执行的 AI 学习；已消耗的点击额度不退回。"""
    from app.core import knowledge_web_learn

    before = knowledge_web_learn.status()
    detail: dict[str, Any] = {
        "operation": "手动暂停 AI 学习",
        "running_before": bool(before.get("running")),
        "summary": "请求手动暂停 AI 学习",
    }
    _audit_knowledge(request, "knowledge_learn_pause", detail)
    result = knowledge_web_learn.request_cancel()
    paused = bool(result.get("ok"))
    detail.update(
        {
            "paused": paused,
            "message": str(result.get("message") or ""),
            "summary": (
                f"已发出手动暂停请求：{result.get('message')}"
                if paused
                else f"暂停请求未生效：{result.get('message')}"
            ),
        }
    )
    return result


class KnowledgeConsolidateItem(BaseModel):
    name: str
    title: str
    keywords: list[str] = []
    body: str
    source_names: list[str] = []


class KnowledgeConsolidateApply(BaseModel):
    items: list[KnowledgeConsolidateItem] = []


@app.post("/knowledge/consolidate/preview", dependencies=[Depends(require_settings_token)])
def preview_knowledge_consolidate(request: Request) -> dict[str, Any]:
    """调用大模型生成自动知识整合方案（只预览，不改动知识库）。"""
    from app.core import knowledge_consolidate

    detail: dict[str, Any] = {
        "operation": "AI 整合知识预览",
        "summary": "发起 AI 整合知识预览",
    }
    _audit_knowledge(request, "knowledge_consolidate", detail)
    actor = _request_user(request)
    owner = actor.id if actor is not None else ""
    if owner:
        _require_credits(owner)
    try:
        result = knowledge_consolidate.preview(owner=owner)
    except knowledge_consolidate.ConsolidateError as exc:
        detail["summary"] = f"AI 整合知识预览失败：{exc}"
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    before = result.get("before_count") if isinstance(result, dict) else None
    after = result.get("after_count") if isinstance(result, dict) else None
    detail.update(
        {
            "before_count": before,
            "after_count": after,
            "summary": f"AI 整合知识预览完成：{before} 条合并为 {after} 条（仅预览，未改动）",
        }
    )
    return result


@app.post("/knowledge/consolidate/apply", dependencies=[Depends(require_settings_token)])
def apply_knowledge_consolidate(payload: KnowledgeConsolidateApply, request: Request) -> dict[str, Any]:
    """应用确认后的整合方案：改写合并后的自动知识并删除被合并的冗余条目（改动前自动备份）。"""
    from app.core import knowledge_consolidate

    names = [item.name for item in payload.items]
    detail: dict[str, Any] = {
        "operation": "应用 AI 整合方案",
        "items": names[:30],
        "summary": f"应用 AI 整合方案：{len(names)} 条",
    }
    _audit_knowledge(request, "knowledge_consolidate", detail)
    try:
        result = knowledge_consolidate.apply([item.model_dump() for item in payload.items])
    except knowledge_consolidate.ConsolidateError as exc:
        detail["summary"] = f"应用 AI 整合方案失败：{exc}"
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(result, dict):
        detail.update(
            {
                "removed": result.get("removed"),
                "updated": result.get("updated"),
                "unchanged": result.get("unchanged"),
                "backup": result.get("backup"),
                "summary": (
                    f"应用 AI 整合方案完成：更新 {result.get('updated', 0)} 条、"
                    f"删除 {result.get('removed', 0)} 条、未变 {result.get('unchanged', 0)} 条"
                ),
            }
        )
    return result


@app.post("/skills", dependencies=[Depends(require_settings_token)])
def create_skill(payload: SkillCreate) -> dict[str, Any]:
    """在线新建技能：写入 SKILL.md front matter 与指引正文并立即生效。"""
    try:
        item = save_skill(
            payload.name,
            title=payload.title,
            description=payload.description,
            keywords=payload.keywords,
            priority=payload.priority,
            guidance=payload.guidance,
            enabled=True if payload.enabled is None else payload.enabled,
            create=True,
        )
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"item": item, "items": list_skills()}


@app.put("/skills/{name}", dependencies=[Depends(require_settings_token)])
def update_skill(name: str, payload: SkillUpdate) -> dict[str, Any]:
    """编辑技能内容与启停状态；内容变更自动备份上一版本，可回滚。"""
    if not any(item["name"] == name for item in list_skills()):
        raise HTTPException(status_code=404, detail="技能不存在")
    content_fields = ("title", "description", "keywords", "priority", "guidance")
    if any(getattr(payload, field) is not None for field in content_fields):
        try:
            save_skill(
                name,
                title=payload.title,
                description=payload.description,
                keywords=payload.keywords,
                priority=payload.priority,
                guidance=payload.guidance,
                enabled=payload.enabled,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    elif payload.enabled is not None:
        save_skill(name, enabled=payload.enabled)
    return {"items": list_skills()}


@app.get("/skills/{name}/versions", dependencies=[Depends(require_settings_token)])
def read_skill_versions(name: str) -> dict[str, Any]:
    """技能历史版本列表（最新在前）。"""
    if not any(item["name"] == name for item in list_skills()):
        raise HTTPException(status_code=404, detail="技能不存在")
    return {"items": list_skill_versions(name)}


@app.post("/skills/{name}/versions/{version}/restore", dependencies=[Depends(require_settings_token)])
def rollback_skill(name: str, version: str) -> dict[str, Any]:
    """回滚技能到指定历史版本；当前内容会先备份，可再次回滚。"""
    try:
        item = restore_skill_version(name, version)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"item": item, "items": list_skills()}


@app.post("/skills/reload", dependencies=[Depends(require_settings_token)])
def refresh_skills() -> dict[str, Any]:
    """重新扫描 app/skills/library，新增或修改 SKILL.md 后无需重启服务。"""
    reload_skills()
    return {"items": list_skills()}


@app.get("/skills/trash", dependencies=[Depends(require_settings_token)])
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


# ---------------------------------------------------------------- 视频渲染（分镜 JSON → 渲染 → 校验）
class VideoRenderStoryboardRequest(BaseModel):
    storyboard: dict[str, Any]
    # 素材目录（相对 config/video_render，留空使用默认 assets 目录）
    asset_dir: str = ""
    # 多尺寸套件：可选 ["9:16", "4:5", "1:1", "16:9"]，留空按分镜原画幅渲染
    aspects: list[str] = Field(default_factory=list)


class VideoRenderPreflightRequest(BaseModel):
    storyboard: dict[str, Any] | None = None
    template: str = ""
    asset_dir: str = ""
    platform: str = "douyin"


class VideoRenderSaveRequest(BaseModel):
    storyboard: dict[str, Any]
    name: str = ""


class VideoStoryboardGenerateRequest(BaseModel):
    product: str
    selling_points: Any = ""
    audience: str = ""
    brand_name: str = ""
    platform: str = "douyin"
    aspect: str = "9:16"
    duration: int = 30
    scene_count: int = 5
    tone: str = "高能种草"
    offer: str = ""
    cta: str = ""
    extra: str = ""


class VideoBrandSaveRequest(BaseModel):
    id: str = ""
    name: str
    logo: str = ""
    logo_position: str = "top-left"
    logo_scale: float = 0.12
    logo_opacity: float = 1.0
    watermark_text: str = ""
    watermark_opacity: float = 0.22
    brand_color: str = "#2563EB"
    disclaimer: str = ""
    outro: dict[str, Any] = Field(default_factory=dict)


class VideoStoryboardOptimizeRequest(BaseModel):
    storyboard: dict[str, Any]
    instruction: str = ""
    mode: str = "optimize"


class VideoAutoProduceRequest(BaseModel):
    prompt: str = ""
    product: str = ""
    selling_points: Any = ""
    audience: str = ""
    brand_name: str = ""
    platform: str = "auto"
    aspect: str = ""
    duration: int | None = None
    scene_count: int | None = None
    tone: str = ""
    offer: str = ""
    cta: str = ""
    extra: str = ""
    brand_id: str = "auto"
    use_brand: bool = True
    voice: str = "auto"
    polish: bool = True
    auto_render: bool = True


class VideoAutoEditRequest(BaseModel):
    storyboard: dict[str, Any]
    materials: list[str] = Field(default_factory=list)
    platform: str = "douyin"
    transition: str = "fade"
    source_volume: float | None = None
    brand_id: str = "auto"
    voice: str = "auto"
    bgm: str = "auto"
    bgm_keyword: str = ""
    tone: str = "高能种草"
    auto_render: bool = False


class VideoQualityCheckRequest(BaseModel):
    storyboard: dict[str, Any] | None = None
    template: str = ""
    asset_dir: str = ""
    platform: str = "douyin"
    job_id: str = ""
    file: str = ""


class VideoRenderMatrixRequest(BaseModel):
    storyboard: dict[str, Any] | None = None
    template: str = ""
    variables: list[dict[str, Any]] = Field(default_factory=list)
    aspects: list[str] = Field(default_factory=list)
    asset_dir: str = ""


class VideoRenderBatchRequest(BaseModel):
    storyboards: list[dict[str, Any]] = Field(default_factory=list)
    # 也可以指定 config/video_render 内的分镜目录，批量读取其中的 *.json
    directory: str = ""
    asset_dir: str = ""
    names: list[str] = Field(default_factory=list)


class VideoReviewShareRequest(BaseModel):
    title: str = ""
    note: str = ""
    expires_days: int = 7
    password: str = ""


class VideoPerformanceRequest(BaseModel):
    job_id: str
    file: str = ""
    platform: str = "douyin"
    date_start: str = ""
    date_end: str = ""
    note: str = ""
    impressions: Any = 0
    clicks: Any = 0
    conversions: Any = 0
    spend: Any = 0
    revenue: Any = 0


class VideoReviewFeedbackRequest(BaseModel):
    reviewer: str = ""
    decision: str = "approve"
    comment: str = ""


def _video_render_base_dir(asset_dir: str) -> Path | None:
    try:
        return video_render.resolve_asset_dir(asset_dir)
    except video_render.VideoRenderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _video_render_manifest_payload(manifest: dict[str, Any]) -> dict[str, Any]:
    """把 manifest 补上下载地址与对外输出目录，统一单条/批量/查询接口的返回结构。"""
    job_id = str(manifest.get("job_id") or "")
    output_dir = str(manifest.get("output_dir") or job_id)
    items: list[dict[str, Any]] = []
    for item in manifest.get("items") or []:
        if not isinstance(item, dict):
            continue
        payload = dict(item)
        file_name = str(item.get("file") or "")
        payload["download_url"] = (
            f"/video-render/jobs/{job_id}/videos/{quote(file_name)}" if file_name else ""
        )
        items.append(payload)
    return {
        "ok": bool(items) and all(bool(item.get("ok")) for item in items),
        "job_id": job_id,
        "created_at": manifest.get("created_at", ""),
        "schema_version": manifest.get("schema_version", video_render.SCHEMA_VERSION),
        "summary": manifest.get("summary") or {"total": 0, "ok": 0, "failed": 0},
        "output_dir": f"config/video_render/output/{output_dir}",
        "items": items,
    }


@app.get("/video-render/status", dependencies=[Depends(require_api_token)])
def read_video_render_status() -> dict[str, Any]:
    """视频渲染能力状态：ffmpeg / 字体 / TTS 可用性、投放平台预设与限制说明。"""
    video_render.ensure_dirs()
    payload = video_render.status()
    payload["platforms"] = video_studio.list_platforms()
    payload["compliance_word_count"] = len(video_studio.COMPLIANCE_TERMS)
    payload["storyboard_tones"] = video_script.TONE_OPTIONS
    return payload


@app.get("/video-render/platforms", dependencies=[Depends(require_api_token)])
def read_video_render_platforms() -> dict[str, Any]:
    """投放平台预设（画幅、时长、体积、安全区）与可选多尺寸画幅。"""
    return {
        "platforms": video_studio.list_platforms(),
        "aspects": [
            {"value": key, "width": size[0], "height": size[1], "tag": video_render.ASPECT_TAGS[key]}
            for key, size in video_render.ASPECT_SIZES.items()
        ],
    }


@app.post("/video-render/storyboard/generate", dependencies=[Depends(require_api_token)])
def generate_video_storyboard(
    payload: VideoStoryboardGenerateRequest, request: Request
) -> dict[str, Any]:
    """AI 生成分镜：按商品简报调用当前模型生成可编辑、可渲染的分镜草稿。"""
    actor = _request_user(request)
    owner = actor.id if actor is not None else ""
    if owner:
        _require_credits(owner)
    request.state.audit_action = "video_render"
    request.state.audit_detail = {
        "operation": "AI 生成分镜",
        "product": payload.product[:80],
        "platform": payload.platform,
        "aspect": payload.aspect,
        "duration": payload.duration,
    }
    try:
        return video_script.generate_storyboard(payload.model_dump(), owner=owner)
    except video_script.VideoScriptError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/video-render/storyboard/optimize", dependencies=[Depends(require_api_token)])
def optimize_video_storyboard(
    payload: VideoStoryboardOptimizeRequest, request: Request
) -> dict[str, Any]:
    """AI 优化分镜文案 / 一键合规修复：保留镜头结构、时长、素材与品牌/配音配置。"""
    actor = _request_user(request)
    owner = actor.id if actor is not None else ""
    if owner:
        _require_credits(owner)
    request.state.audit_action = "video_render"
    request.state.audit_detail = {
        "operation": "AI 优化分镜" if payload.mode != "fix" else "AI 合规修复",
        "mode": payload.mode,
        "scenes": len(payload.storyboard.get("scenes") or []),
    }
    try:
        return video_script.optimize_storyboard(payload.model_dump(), owner=owner)
    except video_script.VideoScriptError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/video-render/auto-produce", dependencies=[Depends(require_api_token)])
def auto_produce_video(payload: VideoAutoProduceRequest, request: Request) -> dict[str, Any]:
    """AI 一键成片：一句话需求自动规划、生成/润色分镜、套品牌包、配音、配乐、修复预检并渲染。"""
    actor = _request_user(request)
    owner = actor.id if actor is not None else ""
    if owner:
        _require_credits(owner)
    request.state.audit_action = "video_render"
    request.state.audit_detail = {
        "operation": "AI 一键成片",
        "prompt": (payload.prompt or payload.product or "")[:80],
        "platform": payload.platform,
        "brand_id": payload.brand_id,
        "auto_render": payload.auto_render,
    }
    try:
        return video_auto.auto_produce(payload.model_dump(), owner=owner)
    except video_script.VideoScriptError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/video-render/auto-edit", dependencies=[Depends(require_api_token)])
def auto_edit_video_storyboard(
    payload: VideoAutoEditRequest, request: Request
) -> dict[str, Any]:
    """按拍摄脚本从公司自拍素材自动粗剪（选段/起点/倍速/原声/配乐），可选自动渲染。"""
    request.state.audit_action = "video_render"
    request.state.audit_detail = {
        "operation": "按脚本素材粗剪",
        "scenes": len(payload.storyboard.get("scenes") or []),
        "materials": len(payload.materials),
        "platform": payload.platform,
        "auto_render": payload.auto_render,
    }
    try:
        return video_edit.auto_edit(payload.model_dump())
    except (video_edit.VideoEditError, video_render.VideoRenderError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/video-render/quality-check", dependencies=[Depends(require_api_token)])
def check_video_quality(payload: VideoQualityCheckRequest, request: Request) -> dict[str, Any]:
    """视频质量检测：对分镜做渲染前评估，或对已渲染成片做实测检测 + 脚本综合评估。"""
    request.state.audit_action = "video_render"
    request.state.audit_detail = {
        "operation": "视频质量检测",
        "job_id": payload.job_id,
        "platform": payload.platform,
    }
    if payload.job_id.strip():
        try:
            return video_quality.evaluate_rendered_job(
                payload.job_id, file=payload.file, platform=payload.platform
            )
        except video_quality.QualityError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    base_dir: Path | None = None
    try:
        if payload.template.strip():
            storyboard: dict[str, Any] | None = video_studio.load_template(payload.template)
            base_dir = _video_render_base_dir(payload.asset_dir) or video_render.STORYBOARD_DIR
        else:
            storyboard = payload.storyboard
        if not isinstance(storyboard, dict):
            raise HTTPException(status_code=400, detail="请提供 storyboard、template 或 job_id")
        if payload.asset_dir:
            base_dir = _video_render_base_dir(payload.asset_dir)
        preflight = video_studio.preflight_storyboard(
            storyboard, platform=payload.platform, base_dir=base_dir
        )
        quality = preflight.get("quality") or {}
        return {
            **quality,
            "mode": "storyboard",
            "preflight": {
                key: preflight.get(key)
                for key in (
                    "ok",
                    "publishable",
                    "verdict",
                    "score",
                    "errors",
                    "warnings",
                    "checks",
                    "platform",
                    "compliance",
                )
            },
        }
    except video_render.VideoRenderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/video-render/assets", dependencies=[Depends(require_api_token)])
def read_video_render_assets(kind: str = "all", keyword: str = "") -> dict[str, Any]:
    """视频工坊素材库：列出 assets 下的图片 / 视频 / 音频及体积上限。"""
    try:
        return video_studio.list_assets(kind=kind, keyword=keyword)
    except video_render.VideoRenderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/video-render/assets", dependencies=[Depends(require_api_token)])
def upload_video_render_asset(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
    """上传图片 / 视频 / 音频到工坊素材库（图片≤20MB、视频≤120MB、音频≤30MB）。"""
    try:
        item = video_studio.save_asset_stream(file.filename or "asset", file.file)
    except video_render.VideoRenderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        try:
            file.file.close()
        except Exception:  # noqa: BLE001
            pass
    request.state.audit_action = "video_render"
    request.state.audit_detail = {
        "operation": "上传工坊素材",
        "name": item.get("name"),
        "kind": item.get("kind"),
        "size_bytes": item.get("size_bytes"),
    }
    return {"item": item}


@app.get("/video-render/assets/{filename}", dependencies=[Depends(require_api_token)])
def read_video_render_asset(filename: str) -> FileResponse:
    """读取 / 下载工坊素材库文件。"""
    try:
        path, media_type = video_studio.resolve_asset_file(filename)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="素材不存在") from exc
    except video_render.VideoRenderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "private, max-age=60"})


@app.delete("/video-render/assets/{filename}", dependencies=[Depends(require_api_token)])
def delete_video_render_asset(filename: str, request: Request) -> dict[str, Any]:
    """删除工坊素材库中的素材（不影响已渲染成片）。"""
    try:
        result = video_studio.delete_asset(filename)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="素材不存在") from exc
    except video_render.VideoRenderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_action = "video_render"
    request.state.audit_detail = {"operation": "删除工坊素材", "name": result.get("name")}
    return result


@app.get("/video-render/brands", dependencies=[Depends(require_api_token)])
def read_video_brand_presets() -> dict[str, Any]:
    """品牌包预设列表（Logo / 水印 / 主色 / 免责声明 / 片尾）。"""
    items = video_brand.list_brands()
    return {"items": items, "count": len(items)}


@app.post("/video-render/brands", dependencies=[Depends(require_api_token)])
def save_video_brand_preset(payload: VideoBrandSaveRequest, request: Request) -> dict[str, Any]:
    """新增或更新品牌包预设。"""
    try:
        item = video_brand.save_brand(payload.model_dump())
    except video_brand.BrandNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except video_brand.BrandError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_action = "video_render"
    request.state.audit_detail = {
        "operation": "保存品牌预设",
        "id": item.get("id"),
        "name": item.get("name"),
    }
    return {"item": item, "items": video_brand.list_brands()}


@app.delete("/video-render/brands/{brand_id}", dependencies=[Depends(require_api_token)])
def delete_video_brand_preset(brand_id: str, request: Request) -> dict[str, Any]:
    """删除品牌包预设。"""
    try:
        video_brand.delete_brand(brand_id)
    except video_brand.BrandNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except video_brand.BrandError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_action = "video_render"
    request.state.audit_detail = {"operation": "删除品牌预设", "id": brand_id}
    return {"ok": True, "items": video_brand.list_brands()}


@app.post("/video-render/preflight", dependencies=[Depends(require_api_token)])
def preflight_video_render_storyboard(payload: VideoRenderPreflightRequest) -> dict[str, Any]:
    """渲染前预检：平台规格、文字安全区、广告法高风险词、口播/BGM 与首镜钩子。"""
    base_dir: Path | None = None
    try:
        if payload.template.strip():
            storyboard: dict[str, Any] | None = video_studio.load_template(payload.template)
            base_dir = _video_render_base_dir(payload.asset_dir) or video_render.STORYBOARD_DIR
        else:
            storyboard = payload.storyboard
        if not isinstance(storyboard, dict):
            raise HTTPException(status_code=400, detail="请提供 storyboard 或 template")
        if payload.asset_dir:
            base_dir = _video_render_base_dir(payload.asset_dir)
        return video_studio.preflight_storyboard(
            storyboard, platform=payload.platform, base_dir=base_dir
        )
    except video_render.VideoRenderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/video-render/templates", dependencies=[Depends(require_api_token)])
def read_video_render_templates() -> dict[str, Any]:
    """分镜模板列表（config/video_render/storyboards/ 下的 *.json，含占位符与时长摘要）。"""
    return {"items": video_studio.list_templates()}


@app.get("/video-render/templates/{name}", dependencies=[Depends(require_api_token)])
def read_video_render_template(name: str) -> dict[str, Any]:
    """读取单个分镜模板原文（用于可视化编辑）。"""
    try:
        storyboard = video_studio.load_template(name)
    except video_render.VideoRenderError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "name": str(storyboard.get("name") or name),
        "storyboard": storyboard,
        "asset_dir": "storyboards",
        "placeholders": video_studio.find_placeholders(storyboard),
    }


@app.post("/video-render/storyboards/save", dependencies=[Depends(require_api_token)])
def save_video_render_storyboard(payload: VideoRenderSaveRequest, request: Request) -> dict[str, Any]:
    """把可视化编辑器里的分镜校验后保存到 config/video_render/storyboards/（同名自动追加序号）。"""
    try:
        saved = video_studio.save_storyboard_file(payload.storyboard, payload.name)
    except video_render.VideoRenderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_action = "video_render"
    request.state.audit_detail = {"mode": "save_storyboard", "name": saved["name"]}
    return saved


@app.post("/video-render/render-matrix", dependencies=[Depends(require_api_token)])
def render_video_matrix(payload: VideoRenderMatrixRequest, request: Request) -> dict[str, Any]:
    """模板变量批量：{{占位符}} 按变量表逐行替换后批量渲染，可叠加多尺寸画幅。"""
    base_dir = _video_render_base_dir(payload.asset_dir)
    try:
        if payload.template.strip():
            template = video_studio.load_template(payload.template)
            if base_dir is None:
                base_dir = video_render.STORYBOARD_DIR
        elif isinstance(payload.storyboard, dict):
            template = payload.storyboard
        else:
            raise HTTPException(status_code=400, detail="请提供 storyboard 或 template")
        video_render.ensure_dirs()
        manifest = video_studio.render_matrix(
            template, payload.variables, aspects=payload.aspects, base_dir=base_dir
        )
    except video_render.VideoRenderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_action = "video_render"
    request.state.audit_detail = {
        "mode": "matrix",
        "job_id": manifest.get("job_id"),
        "rows": len(payload.variables),
        "summary": manifest.get("summary") or {},
    }
    return _video_render_manifest_payload(manifest)


@app.post("/video-render/storyboards/validate", dependencies=[Depends(require_api_token)])
def validate_video_render_storyboard(payload: VideoRenderStoryboardRequest) -> dict[str, Any]:
    """只校验分镜 JSON，不渲染。返回逐条中文错误与规范化摘要。"""
    base_dir = _video_render_base_dir(payload.asset_dir)
    checked = video_render.validate_storyboard(payload.storyboard, base_dir=base_dir)
    return {
        "ok": checked["ok"],
        "errors": checked["errors"],
        "warnings": checked["warnings"],
        "storyboard": video_render.storyboard_summary(checked["storyboard"]),
    }


@app.post("/video-render/render", dependencies=[Depends(require_api_token)])
def render_video_storyboard(payload: VideoRenderStoryboardRequest, request: Request) -> dict[str, Any]:
    """渲染单条分镜并校验成片；分镜校验失败返回 400，成片校验失败在 items[0].validation 里给出。"""
    base_dir = _video_render_base_dir(payload.asset_dir)
    checked = video_render.validate_storyboard(payload.storyboard, base_dir=base_dir)
    if not checked["ok"]:
        raise HTTPException(
            status_code=400, detail="分镜校验失败：" + "；".join(checked["errors"][:5])
        )
    video_render.ensure_dirs()
    try:
        aspects = video_render.validate_aspects(payload.aspects)
        if aspects:
            manifest = video_render.render_variants(payload.storyboard, aspects, base_dir=base_dir)
        else:
            manifest = video_render.render_single(payload.storyboard, base_dir=base_dir)
    except video_render.VideoRenderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_action = "video_render"
    request.state.audit_detail = {
        "mode": "variants" if payload.aspects else "single",
        "job_id": manifest.get("job_id"),
        "aspects": list(payload.aspects or []),
        "summary": manifest.get("summary") or {},
    }
    return _video_render_manifest_payload(manifest)


@app.post("/video-render/batch", dependencies=[Depends(require_api_token)])
def render_video_batch(payload: VideoRenderBatchRequest, request: Request) -> dict[str, Any]:
    """批量渲染分镜（storyboards 列表或 config/video_render 内的 directory），单条失败不影响其他分镜。"""
    base_dir = _video_render_base_dir(payload.asset_dir)
    entries: list[dict[str, Any]] = []
    if payload.directory.strip():
        try:
            folder = video_render.resolve_storyboard_dir(payload.directory)
        except video_render.VideoRenderError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        entries = video_render.load_storyboards_dir(folder)
        if not entries:
            raise HTTPException(status_code=400, detail="分镜目录下没有可用的分镜 JSON")
    elif payload.storyboards:
        for index, storyboard in enumerate(payload.storyboards):
            label = ""
            if index < len(payload.names) and str(payload.names[index]).strip():
                label = str(payload.names[index]).strip()
            entries.append({"label": label, "storyboard": storyboard, "base_dir": base_dir})
    else:
        raise HTTPException(status_code=400, detail="请提供 storyboards 列表或 directory")
    if len(entries) > video_render.MAX_BATCH_ITEMS:
        raise HTTPException(
            status_code=400,
            detail=f"单次批量最多 {video_render.MAX_BATCH_ITEMS} 条分镜，当前 {len(entries)} 条",
        )
    video_render.ensure_dirs()
    try:
        manifest = video_render.render_batch(entries, max_workers=2)
    except video_render.VideoRenderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_action = "video_render"
    request.state.audit_detail = {
        "mode": "batch",
        "job_id": manifest.get("job_id"),
        "summary": manifest.get("summary") or {},
    }
    return _video_render_manifest_payload(manifest)


@app.get("/video-render/jobs", dependencies=[Depends(require_api_token)])
def read_video_render_jobs(limit: int = Query(30, ge=1, le=100)) -> dict[str, Any]:
    """最近渲染任务列表（按创建时间倒序）。"""
    return {"items": video_render.list_jobs(limit)}


@app.get("/video-render/jobs/{job_id}", dependencies=[Depends(require_api_token)])
def read_video_render_job(job_id: str) -> dict[str, Any]:
    """单个渲染任务的完整结果（含每条分镜的校验明细与下载地址）。"""
    manifest = video_render.get_job(job_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail="渲染任务不存在")
    return _video_render_manifest_payload(manifest)


@app.post("/video-render/jobs/{job_id}/validate", dependencies=[Depends(require_api_token)])
def revalidate_video_render_job(job_id: str, request: Request) -> dict[str, Any]:
    """对已有任务重新做一次成片校验并回写 manifest。"""
    manifest = video_render.revalidate_job(job_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail="渲染任务不存在")
    request.state.audit_action = "video_render"
    request.state.audit_detail = {
        "mode": "revalidate",
        "job_id": job_id,
        "summary": manifest.get("summary") or {},
    }
    return _video_render_manifest_payload(manifest)


@app.get("/video-render/jobs/{job_id}/videos/{filename}", dependencies=[Depends(require_api_token)])
def download_video_render_video(job_id: str, filename: str) -> FileResponse:
    """下载/预览任务内的成片（仅允许 manifest 中登记的文件名）。"""
    path = video_render.job_video_path(job_id, filename)
    if path is None:
        raise HTTPException(status_code=404, detail="成片不存在")
    return FileResponse(path, media_type="video/mp4")


@app.post("/video-render/jobs/{job_id}/review-share", dependencies=[Depends(require_api_token)])
def create_video_review_share(
    job_id: str,
    request: Request,
    payload: VideoReviewShareRequest | None = None,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """为渲染任务生成免登录审片链接（默认 7 天有效，可选访问密码）。"""
    body = payload or VideoReviewShareRequest()
    owner_name = _user_names().get(user.id, user.username)
    try:
        meta = video_review.create_review_share(
            job_id,
            owner_id=user.id,
            owner_name=owner_name,
            title=body.title,
            note=body.note,
            expires_days=body.expires_days,
            password=body.password,
        )
    except video_review.ReviewError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_action = "video_render"
    request.state.audit_detail = {
        "mode": "review_share",
        "job_id": job_id,
        "title": meta.get("title"),
        "expires_at": meta.get("expires_at"),
    }
    return {"share": meta}


@app.get("/video-render/reviews", dependencies=[Depends(require_api_token)])
def read_video_review_shares(
    job_id: str = Query(default="", max_length=80),
) -> dict[str, Any]:
    """审片分享列表（带评审意见与访问次数），可按渲染任务过滤。"""
    return {"items": video_review.list_review_shares(job_id)}


@app.delete("/video-render/reviews/{token}", dependencies=[Depends(require_api_token)])
def revoke_video_review_share(
    token: str,
    request: Request,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """撤销审片链接（创建人或管理员）。"""
    auth_on = get_settings().auth_enabled
    global_admin = (not auth_on) or auth_store.is_super_admin(user.role)
    allowed_owner_ids: set[str] | None = None
    if auth_on and not global_admin and auth_store.is_admin_role(user.role):
        allowed_owner_ids = _org_scope_ids(user)
    try:
        ok = video_review.revoke_review_share(
            token,
            owner_id=user.id,
            is_admin=global_admin,
            allowed_owner_ids=allowed_owner_ids,
        )
    except video_review.ReviewError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=404, detail="审片链接不存在")
    request.state.audit_action = "video_render"
    request.state.audit_detail = {"mode": "review_revoke", "token_prefix": token[:8]}
    return {"ok": True}


@app.get("/video-render/jobs/{base_job_id}/compare/{target_job_id}", dependencies=[Depends(require_api_token)])
def compare_video_render_jobs(base_job_id: str, target_job_id: str) -> dict[str, Any]:
    """版本对比：成片参数、分镜文本/镜头差异与投放回流指标变化。"""
    try:
        return video_review.compare_jobs(base_job_id, target_job_id)
    except video_review.ReviewError as exc:
        status_code = 404 if "不存在" in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc


@app.get("/video-render/jobs/{job_id}/package", dependencies=[Depends(require_api_token)])
def package_video_render_job(job_id: str, request: Request) -> FileResponse:
    """打包下载渲染任务交付 ZIP（成片 / 分镜 / SRT 字幕 / 清单 / 投放数据 / 审片意见）。"""
    try:
        package = video_delivery.build_delivery_package(job_id)
    except video_delivery.DeliveryError as exc:
        status_code = 404 if "不存在" in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    request.state.audit_action = "video_render"
    request.state.audit_detail = {
        "mode": "package",
        "job_id": job_id,
        "size_bytes": package.get("size_bytes"),
        "summary": package.get("summary"),
    }
    path = package["path"]
    return FileResponse(
        path,
        media_type="application/zip",
        filename=package["filename"],
        headers={"Cache-Control": "no-store"},
        background=BackgroundTask(path.unlink, missing_ok=True),
    )


@app.get("/video-render/jobs/{job_id}/storyboard", dependencies=[Depends(require_api_token)])
def read_video_render_job_storyboard(
    job_id: str,
    file: str = Query(default="", max_length=255),
) -> dict[str, Any]:
    """读取渲染任务的源分镜（用于按审片意见修订后重新渲染）。"""
    try:
        return video_delivery.editable_storyboard(job_id, file)
    except video_delivery.DeliveryError as exc:
        status_code = 404 if "不存在" in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc


@app.get("/video-render/performance/insights", dependencies=[Depends(require_api_token)])
def read_video_performance_insights() -> dict[str, Any]:
    """投放复盘洞察：成片排名、画幅/平台分组与优化建议。"""
    return video_review.performance_insights()


class PerformanceLinkRequest(BaseModel):
    """成片 ↔ 投放创意绑定（creative_id 为空表示解绑）。"""

    job_id: str = Field(..., min_length=1, max_length=80)
    file: str = Field(..., min_length=1, max_length=255)
    creative_id: int | None = Field(default=None, ge=1)
    title: str = Field(default="", max_length=128)


class PerformanceFetchRequest(BaseModel):
    """按绑定创意 + 日期窗口从 ad_stat 聚合投放数据。"""

    creative_id: int = Field(..., ge=1)
    date_start: str = Field(..., max_length=10)
    date_end: str = Field(..., max_length=10)


class PerformanceParseRequest(BaseModel):
    """粘贴平台报表片段解析为表单指标。"""

    text: str = Field(..., min_length=4, max_length=8000)


@app.get("/video-render/performance/link", dependencies=[Depends(require_api_token)])
def read_video_performance_link(
    job_id: str = Query(..., max_length=80),
    file: str = Query(..., max_length=255),
) -> dict[str, Any]:
    """查询成片绑定的投放创意（经由素材库绑定，与素材分析同源）。"""
    try:
        return video_review.get_performance_link(job_id, file)
    except video_review.ReviewError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.put("/video-render/performance/link", dependencies=[Depends(require_api_token)])
def bind_video_performance_link(payload: PerformanceLinkRequest) -> dict[str, Any]:
    """绑定/解绑成片与投放创意。"""
    try:
        return video_review.set_performance_link(
            payload.job_id, payload.file, payload.creative_id, title=payload.title
        )
    except video_review.ReviewError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/video-render/performance/fetch", dependencies=[Depends(require_api_token)])
def fetch_video_performance_data(payload: PerformanceFetchRequest) -> dict[str, Any]:
    """从投放数据（ad_stat）按绑定创意聚合窗口指标，回填工坊投放表单。"""
    try:
        return material_performance.creative_window_metrics(
            payload.creative_id, payload.date_start, payload.date_end
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"投放数据查询失败：{exc}") from exc


@app.post("/video-render/performance/parse-row", dependencies=[Depends(require_api_token)])
def parse_video_performance_row(payload: PerformanceParseRequest) -> dict[str, Any]:
    """解析粘贴的平台报表片段（CSV/TSV），返回曝光/点击/转化/消耗/成交与日期区间。"""
    try:
        return data_import.parse_metrics_row(payload.text)
    except data_import.DataImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/video-render/performance", dependencies=[Depends(require_api_token)])
def read_video_performance(
    job_id: str = Query(default="", max_length=80),
) -> dict[str, Any]:
    """投放数据回流列表与汇总（CTR / CVR / CPC / CPA / ROI / CPM）。"""
    return video_review.list_performance(job_id)


@app.post("/video-render/performance", dependencies=[Depends(require_api_token)])
def save_video_performance(
    payload: VideoPerformanceRequest,
    request: Request,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """按渲染任务 + 成片文件录入/更新投放数据，自动计算投放指标。"""
    updated_by = _user_names().get(user.id, user.username)
    try:
        item = video_review.upsert_performance(payload.model_dump(), updated_by=updated_by)
    except video_review.ReviewError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_action = "video_render"
    request.state.audit_detail = {
        "mode": "performance",
        "job_id": item.get("job_id"),
        "file": item.get("file"),
        "roi": (item.get("metrics") or {}).get("roi"),
    }
    return {"ok": True, "item": item}


@app.delete("/video-render/performance/{record_id}", dependencies=[Depends(require_api_token)])
def delete_video_performance(record_id: str, request: Request) -> dict[str, Any]:
    """删除一条投放回流记录。"""
    if not video_review.delete_performance(record_id):
        raise HTTPException(status_code=404, detail="投放数据记录不存在")
    request.state.audit_action = "video_render"
    request.state.audit_detail = {"mode": "performance_delete", "record_id": record_id}
    return {"ok": True}


# ---------------------------------------------------------------- 素材分析（投流视频/图片素材体检，衔接视频渲染）
class MaterialStoryboardSaveRequest(BaseModel):
    # 可选：保存到 config/video_render/storyboards/<name>.json，留空使用草稿自带名称
    name: str = ""
    # 可选：页面编辑后的分镜 JSON；留空保存素材还原草稿
    storyboard: dict[str, Any] | None = None


class MaterialAIReviewRequest(BaseModel):
    # 目标投放平台（douyin / qianchuan / tencent / kuaishou）
    platform: str = "douyin"


class MaterialAIFixRequest(BaseModel):
    # 目标投放平台；修复画幅/时长/文案时按该平台预设
    platform: str = "douyin"
    # 可选：针对单条阻断项的修复指令（由前端按问题项拼装）
    instruction: str = ""
    # 可选：指定 AI 视觉审查问题 id，仅标记对应问题为已改写
    issue_ids: list[str] = Field(default_factory=list)


@app.get("/materials/status", dependencies=[Depends(require_api_token)])
def read_materials_status() -> dict[str, Any]:
    """素材分析能力状态：ffmpeg 可用性与上传限制。"""
    return material_analysis.status()


@app.get("/materials", dependencies=[Depends(require_api_token)])
def read_materials(
    keyword: str = Query(default="", max_length=100),
    source: str = Query(default="all"),
    kind: str = Query(default="all"),
    limit: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    """素材库列表：视频渲染成片 + 上传素材，带汇总统计与已缓存分析摘要。"""
    if source not in {"all", "render", "upload"}:
        raise HTTPException(status_code=400, detail="source 仅支持 all / render / upload")
    if kind not in {"all", "video", "image"}:
        raise HTTPException(status_code=400, detail="kind 仅支持 all / video / image")
    return material_analysis.list_materials(keyword=keyword, source=source, kind=kind, limit=limit)


class MaterialCreativeBind(BaseModel):
    """素材 ↔ 投放创意绑定。creative_id 为空表示解绑。"""

    creative_id: int | None = Field(default=None, ge=1)


@app.get("/materials/creatives/search", dependencies=[Depends(require_api_token)])
def search_material_creatives(
    q: str = Query(default="", max_length=64),
    limit: int = Query(default=20, ge=1, le=50),
    days: int = Query(default=7),
) -> dict[str, Any]:
    """按标题检索投放创意（ad_creative），附带近 N 天消耗，供素材绑定选择。"""
    try:
        return {"items": material_performance.creative_options(q, limit=limit, days=days)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"创意检索失败：{exc}") from exc


@app.get("/materials/performance/overview", dependencies=[Depends(require_api_token)])
def read_material_performance_overview(days: int = Query(default=7)) -> dict[str, Any]:
    """素材效果总览：在投创意效果榜 + 已绑定素材的体检分 × ROI 四象限。"""
    try:
        return material_performance.overview(days)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"素材效果总览查询失败：{exc}") from exc


@app.get("/materials/performance/winning-patterns", dependencies=[Depends(require_api_token)])
def read_material_winning_patterns(
    days: int = Query(default=7), top_n: int = Query(default=8, ge=1, le=20)
) -> dict[str, Any]:
    """高效素材共性提炼：类型/时长/节奏特征 + 可注入 AI 生成分镜的一句话需求。"""
    try:
        return material_performance.winning_patterns(days, top_n=top_n)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"高效素材特征提炼失败：{exc}") from exc


class WinningPatternsSave(BaseModel):
    """共性沉淀参数：窗口与 TOP 数（0 表示用接口默认值）。"""

    days: int = Field(default=7, ge=1, le=90)
    top_n: int = Field(default=0, ge=0, le=20)


@app.post(
    "/materials/performance/winning-patterns/knowledge",
    dependencies=[Depends(require_api_token)],
)
def save_winning_patterns_as_knowledge(payload: WinningPatternsSave) -> dict[str, Any]:
    """把高效素材共性沉淀为知识（覆盖更新）：对话里问共性时直接引用，不再重复提炼。"""
    try:
        return material_performance.save_winning_patterns_knowledge(
            days=payload.days, top_n=payload.top_n or 8
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"共性沉淀失败：{exc}") from exc


@app.get("/materials/lifecycle/overview", dependencies=[Depends(require_api_token)])
def read_material_lifecycle(days: int = Query(default=7)) -> dict[str, Any]:
    """素材生命周期总览：起量/稳定/衰退/待换新四阶段 + 换新优先级与换新需求 brief。"""
    try:
        return material_lifecycle.lifecycle_overview(days=days)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"素材生命周期查询失败：{exc}") from exc


@app.post("/materials/lifecycle/check", dependencies=[Depends(require_api_token)])
def check_material_lifecycle() -> dict[str, Any]:
    """手动触发换新提醒检查（新进入衰退/待换新的创意写站内通知）。"""
    try:
        return material_lifecycle.check_declining(notify=True, force=True)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"换新提醒检查失败：{exc}") from exc


class MaterialReplaceBind(BaseModel):
    """换新替换关系登记：new 创意接替 old（衰退）创意，开启每日回访对比。"""

    old_creative_id: int = Field(..., ge=1)
    new_creative_id: int = Field(..., ge=1)


@app.post("/materials/lifecycle/replace", dependencies=[Depends(require_api_token)])
def replace_material_creative(payload: MaterialReplaceBind) -> dict[str, Any]:
    """标记换新替换关系（新创意接替衰退创意）：满 7 个投放日自动回访对比新旧并写通知。"""
    try:
        return material_lifecycle.record_replacement(
            payload.old_creative_id, payload.new_creative_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"替换关系登记失败：{exc}") from exc


@app.get("/materials/performance/ab", dependencies=[Depends(require_api_token)])
def read_material_ab(
    creative_a: int = Query(..., ge=1), creative_b: int = Query(..., ge=1)
) -> dict[str, Any]:
    """两个创意的 A/B 显著性判定（CTR/CVR z 检验 + 最小样本量提示）。"""
    try:
        overview = material_performance.overview(7)
        items = {item["creative_id"]: item for item in overview.get("items", [])}
        item_a, item_b = items.get(creative_a), items.get(creative_b)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"A/B 判定查询失败：{exc}") from exc
    if item_a is None or item_b is None:
        raise HTTPException(status_code=404, detail="创意不在近 7 天效果数据中（可能无消耗）")
    return ab_stats.verdict(item_a, item_b)


@app.get("/budget/suggestions", dependencies=[Depends(require_api_token)])
def read_budget_suggestions(days: int = Query(default=7)) -> dict[str, Any]:
    """计划级预算建议（只读）：降/观察/稳/加四档 + 理由与预期影响，人工在平台执行。"""
    try:
        return budget_advice.build_suggestions(days=days)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"预算建议查询失败：{exc}") from exc


@app.post("/materials/upload", dependencies=[Depends(require_api_token)])
def upload_material_file(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
    """上传视频/图片素材到素材库并立即分析（视频≤200MB/180s，图片≤20MB）。"""
    try:
        result = material_analysis.upload_material(file.filename or "material", file.file)
    except material_analysis.MaterialError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        try:
            file.file.close()
        except Exception:  # noqa: BLE001
            pass
    material = result.get("material") or {}
    request.state.audit_action = "material_upload"
    request.state.audit_detail = {
        "material_id": material.get("id"),
        "name": material.get("name"),
        "kind": material.get("kind"),
        "size_bytes": material.get("size_bytes"),
    }
    return result


@app.get("/materials/{material_id}", dependencies=[Depends(require_api_token)])
def read_material(material_id: str) -> dict[str, Any]:
    """素材详情（基础信息 + 已缓存的分析结果；未分析时 analysis 为 null）。"""
    try:
        return material_analysis.get_material(material_id)
    except material_analysis.MaterialError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/materials/{material_id}/performance", dependencies=[Depends(require_api_token)])
def read_material_performance(
    material_id: str, days: int = Query(default=7)
) -> dict[str, Any]:
    """素材关联创意的投放效果：当前 vs 上一等长周期 + 阈值异常 + 每日趋势。"""
    binding = material_analysis.get_creative_binding(material_id)
    if binding is None:
        raise HTTPException(status_code=400, detail="该素材尚未关联投放创意，请先绑定")
    try:
        result = material_performance.creative_performance(binding["creative_id"], days)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"投放效果查询失败：{exc}") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="关联的投放创意不存在")
    return result


@app.put("/materials/{material_id}/creative", dependencies=[Depends(require_api_token)])
def bind_material_creative(material_id: str, payload: MaterialCreativeBind) -> dict[str, Any]:
    """绑定/解绑素材与投放创意；绑定成功返回素材摘要与该创意投放效果。"""
    if material_analysis._resolve_material(material_id) is None:
        raise HTTPException(status_code=404, detail="素材不存在或已删除")
    if payload.creative_id is None:
        material_analysis.set_creative_binding(material_id, None)
        return {"ok": True, "binding": None, "performance": None}
    try:
        info = material_performance.creative_info(payload.creative_id)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"创意查询失败：{exc}") from exc
    if info is None:
        raise HTTPException(status_code=404, detail=f"投放创意 {payload.creative_id} 不存在")
    binding = material_analysis.set_creative_binding(
        material_id, payload.creative_id, title=info["title"]
    )
    return {"ok": True, "binding": binding, "creative": info, "performance": None}


@app.post("/materials/{material_id}/analyze", dependencies=[Depends(require_api_token)])
def analyze_material(
    material_id: str,
    request: Request,
    force: bool = Query(default=False),
) -> dict[str, Any]:
    """执行素材分析（规格/画面/音频/节奏评分、关键帧、镜头切分与分镜还原），force=true 强制重算。"""
    try:
        result = material_analysis.analyze_material(material_id, force=force)
    except material_analysis.MaterialError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_action = "material_manage"
    request.state.audit_detail = {
        "action": "analyze",
        "material_id": material_id,
        "force": bool(force),
        "score": (result.get("analysis") or {}).get("score"),
    }
    return result


@app.post("/materials/{material_id}/ai-review", dependencies=[Depends(require_api_token)])
def review_material_compliance(
    material_id: str,
    request: Request,
    payload: MaterialAIReviewRequest | None = None,
) -> dict[str, Any]:
    """AI 画面合规审查：抽检关键帧识别广告法/站外引流/违禁内容风险，并重算上传准入。"""
    actor = _request_user(request)
    owner = actor.id if actor is not None else ""
    if owner:
        _require_credits(owner)
    platform = (payload.platform if payload else "douyin") or "douyin"
    request.state.audit_action = "material_manage"
    request.state.audit_detail = {"action": "ai_review", "material_id": material_id, "platform": platform}
    try:
        return material_ai.review_compliance(material_id, owner=owner, platform=platform)
    except (material_ai.MaterialAIError, material_analysis.MaterialError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/materials/{material_id}/ai-quality", dependencies=[Depends(require_api_token)])
def review_material_quality(material_id: str, request: Request) -> dict[str, Any]:
    """AI 内容质量评估：钩子/卖点/文案/视觉/节奏/CTA 六维打分与改进建议（消耗视觉模型额度）。"""
    actor = _request_user(request)
    owner = actor.id if actor is not None else ""
    if owner:
        _require_credits(owner)
    request.state.audit_action = "material_manage"
    request.state.audit_detail = {"action": "ai_quality", "material_id": material_id}
    try:
        return material_ai.review_content_quality(material_id, owner=owner)
    except (material_ai.MaterialAIError, material_analysis.MaterialError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/materials/{material_id}/ai-fix", dependencies=[Depends(require_api_token)])
def fix_material_with_ai(
    material_id: str,
    request: Request,
    payload: MaterialAIFixRequest | None = None,
) -> dict[str, Any]:
    """AI 自动修复：按平台修正画幅/帧率/时长并改写分镜合规文案，写回分镜草稿。"""
    actor = _request_user(request)
    owner = actor.id if actor is not None else ""
    if owner:
        _require_credits(owner)
    data = payload or MaterialAIFixRequest()
    request.state.audit_action = "material_manage"
    request.state.audit_detail = {
        "action": "ai_fix",
        "material_id": material_id,
        "platform": data.platform,
        "issue_ids": data.issue_ids[:6],
    }
    try:
        return material_ai.fix_material(
            material_id,
            owner=owner,
            platform=data.platform or "douyin",
            instruction=data.instruction or "",
            issue_ids=data.issue_ids,
        )
    except (material_ai.MaterialAIError, material_analysis.MaterialError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/materials/{material_id}", dependencies=[Depends(require_api_token)])
def delete_material(material_id: str, request: Request) -> dict[str, Any]:
    """删除上传素材（原文件+抽帧+分析缓存）；渲染成片只读不可删除。"""
    try:
        result = material_analysis.delete_material(material_id)
    except material_analysis.MaterialError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_action = "material_manage"
    request.state.audit_detail = {"action": "delete", "material_id": material_id}
    return result


@app.post("/materials/{material_id}/storyboard/save", dependencies=[Depends(require_api_token)])
def save_material_storyboard(
    material_id: str,
    request: Request,
    payload: MaterialStoryboardSaveRequest | None = None,
) -> dict[str, Any]:
    """把素材还原的分镜草稿保存到 config/video_render/storyboards/，供视频渲染批量出片。"""
    try:
        result = material_analysis.save_storyboard(
            material_id,
            (payload.name if payload else "") or "",
            storyboard=payload.storyboard if payload else None,
        )
    except material_analysis.MaterialError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_action = "material_manage"
    request.state.audit_detail = {
        "action": "save_storyboard",
        "material_id": material_id,
        "storyboard": result.get("name"),
    }
    return result


@app.get("/materials/{material_id}/file", dependencies=[Depends(require_api_token)])
def download_material_file(material_id: str) -> FileResponse:
    """预览/下载素材原文件（上传素材或渲染成片）。"""
    resolved = material_analysis.material_file_path(material_id)
    if resolved is None:
        raise HTTPException(status_code=404, detail="素材文件不存在")
    path, media_type = resolved
    return FileResponse(path, media_type=media_type)


@app.get("/materials/{material_id}/frames/{frame_name}", dependencies=[Depends(require_api_token)])
def read_material_frame(material_id: str, frame_name: str) -> FileResponse:
    """读取素材抽帧图（thumb 缩略图 / k0..k5 关键帧 / s0..s11 镜头画面）。"""
    path = material_analysis.material_frame_path(material_id, frame_name)
    if path is None:
        raise HTTPException(status_code=404, detail="素材抽帧不存在")
    return FileResponse(path, media_type="image/jpeg")


@app.get("/settings", dependencies=[Depends(require_settings_super_admin)])
def read_settings() -> dict[str, Any]:
    return _settings_payload()


@app.post("/settings/models", dependencies=[Depends(require_settings_super_admin)])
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
        return {"ok": False, "models": [], "error": "请先填写 API Key", "capabilities": {}}

    try:
        models, capability_hints = list_available_models_catalog(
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


@app.put("/settings", dependencies=[Depends(require_settings_super_admin)])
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
            original_name = str(item.get("original_name") or "").strip()
            # 优先按当前名称找旧配置；模型在弹窗里改过名时按 original_name 找回，避免密钥/参数丢失
            old = existing.get(name) or (existing.get(original_name) if original_name else None) or {}
            key = str(item.get("api_key") or "").strip()
            if not key:
                key = str(old.get("api_key") or "")
            context_window = int(
                item.get("context_window")
                or old.get("context_window")
                or get_settings().llm_context_window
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
        current_settings = get_settings()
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
        for item in (values.get("llm_models") or model_profiles(get_settings()))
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

    # 角色能力校验：视觉/视频/文本角色必须指向已标识对应能力的模型，避免把文本模型选成视觉模型。
    # 历史配置里已经失效的角色（例如视觉模型指向的档位不再具备视觉能力）自动清空并随本次保存落盘，
    # 不阻塞切换主模型等无关修改；只有本次显式改成的无效角色、或本次改动模型能力才导致角色失效时才报错。
    role_keys = ("llm_vision_profile", "llm_video_profile", "llm_web_profile", "llm_fallback_profile")
    if "llm_models" in values or "llm_active_model" in values or any(key in values for key in role_keys):
        final_profiles = values.get("llm_models") or model_profiles(current_settings)
        final_by_name = {
            str(item.get("name") or ""): item for item in final_profiles if isinstance(item, dict)
        }
        existing_profiles = model_profiles(current_settings)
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
        update_runtime_settings(values)
        if any(key in values for key in LLM_KEYS):
            llm_client.reset()
        if any(key in values for key in MYSQL_KEYS):
            db.reset_engines()
    return _settings_payload()


@app.post("/settings/model-key", dependencies=[Depends(require_settings_super_admin)])
def save_model_api_key(payload: ModelKeyUpdate, request: Request) -> dict[str, Any]:
    """填写模型 API Key 后立即保存；只更新该配置的密钥，不依赖整页设置提交。"""
    name = payload.name.strip()
    key = payload.api_key.strip()
    if not key:
        raise HTTPException(status_code=400, detail="API Key 不能为空")
    settings = get_settings()
    profiles = model_profiles(settings)
    target = next((item for item in profiles if str(item.get("name") or "") == name), None)
    if target is None:
        raise HTTPException(status_code=404, detail=f"模型配置「{name}」不存在，请先保存模型配置")
    target["api_key"] = key
    update_runtime_settings({"llm_models": profiles})
    llm_client.reset()
    masked = _mask_secret(key)
    request.state.audit_detail = {
        "operation": "自动保存模型 API Key",
        "model": name,
        "summary": f"自动保存模型「{name}」的 API Key（{masked}）",
    }
    return {"ok": True, "name": name, "api_key_masked": masked, "configured": True}


@app.post("/settings/web-search-key", dependencies=[Depends(require_settings_super_admin)])
def save_web_search_api_key(payload: WebSearchKeyUpdate, request: Request) -> dict[str, Any]:
    """填写联网搜索 API Key 后立即保存到对应搜索源；只更新密钥，不影响其他未保存修改。"""
    key = payload.api_key.strip()
    if not key:
        raise HTTPException(status_code=400, detail="API Key 不能为空")
    settings = get_settings()
    provider = (payload.provider or settings.web_search_provider or "bocha").strip().lower()
    if provider not in {"bocha", "doubao"}:
        raise HTTPException(status_code=400, detail=f"不支持的搜索源：{provider}")
    merged = dict(settings.web_search_keys or {})
    merged[provider] = key
    update_runtime_settings({"web_search_keys": merged})
    masked = _mask_secret(key)
    request.state.audit_detail = {
        "operation": "自动保存联网搜索 API Key",
        "provider": provider,
        "summary": f"自动保存联网搜索源「{provider}」的 API Key（{masked}）",
    }
    return {"ok": True, "provider": provider, "api_key_masked": masked, "configured": True}


@app.post("/settings/test", dependencies=[Depends(require_settings_super_admin)])
def test_settings(
    request: Request, payload: SettingsTestRequest | None = None
) -> dict[str, Any]:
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
        # 超管测试模型同样记入用量流水（超管不限额度但照常统计），单机模式无登录主体则跳过
        try:
            actor = _request_user(request)
            if actor is not None and actor.id:
                credit_store.bill_ai_usage(
                    actor.id,
                    getattr(llm_client, "last_usage", None),
                    model_info=getattr(llm_client, "last_call_model", None),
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


@app.post("/settings/test-db", dependencies=[Depends(require_settings_super_admin)])
def test_db_connection() -> dict[str, Any]:
    """用当前数据源配置做一次数据库连通性检查。"""
    started = time.perf_counter()
    ok, message = db.ping()
    return {
        "ok": ok,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "message": _redact_secrets(message),
    }

@app.post("/settings/web-search/test", dependencies=[Depends(require_settings_super_admin)])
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


@app.post("/settings/notify/test", dependencies=[Depends(require_settings_super_admin)])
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


@app.get("/mcp/servers", dependencies=[Depends(require_settings_super_admin)])
def read_mcp_servers() -> dict[str, Any]:
    """MCP server 列表（env/headers 密钥打码）。"""
    return {"items": [_mcp_payload(item) for item in mcp_hub.list_servers()]}


@app.put("/mcp/servers", dependencies=[Depends(require_settings_super_admin)])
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


@app.post("/mcp/servers/{name}/test", dependencies=[Depends(require_settings_super_admin)])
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
    """登录页启动信息：是否启用账号体系 / 是否开放注册（公开端点，不含敏感数据）。"""
    settings = get_settings()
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
        # 本轮部署标识：前端据此在新部署后的首次进入重新展示一次新手引导
        "deploy_id": deploy.current(),
    }


@app.get("/auth/captcha")
def auth_captcha() -> dict[str, Any]:
    """生成一次性图形验证码，返回 SVG 文本与 captcha_id。"""
    return auth_store.create_captcha()


@app.post("/auth/login")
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


@app.post("/auth/register")
def auth_register(payload: RegisterRequest, request: Request, response: Response) -> dict[str, Any]:
    """自助注册：注册即普通用户并赠送注册积分（默认 10 积分），成功后直接登录（下发 Cookie）。"""
    settings = get_settings()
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
    return {"ok": bool(token), "cookie": bool(token), "user": _user_public(user)}


@app.get("/auth/me")
def auth_me(user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    return {"user": _user_public(user)}


@app.get("/auth/preferences", dependencies=[Depends(require_api_token)])
def auth_read_preferences(user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """当前账号的界面偏好与提醒去重状态（按账号入库，换浏览器不丢）。"""
    return {"preferences": preference_store.get_preferences(user_id)}


@app.patch("/auth/preferences", dependencies=[Depends(require_api_token)])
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


# ---------------------------------------------------------------- 组织（多租户基础）
@app.get("/auth/orgs", dependencies=[Depends(require_api_token)])
def auth_list_orgs(user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    """组织列表：登录用户可读组织 id/名称/人数（用于用户管理、归属展示）。"""
    return {"items": auth_store.list_orgs()}


@app.post("/auth/orgs", dependencies=[Depends(require_settings_token)], status_code=201)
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


@app.patch("/auth/orgs/{org_id}", dependencies=[Depends(require_settings_token)])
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


@app.delete("/auth/orgs/{org_id}", dependencies=[Depends(require_settings_token)])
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


# ---------------------------------------------------------------- 二次验证（MFA）
@app.post("/auth/mfa/setup")
def auth_mfa_setup(user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    """生成 TOTP 密钥与 otpauth 链接（尚未启用，需用动态验证码确认）。"""
    try:
        return auth_store.mfa_setup(user.id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/auth/mfa/enable")
def auth_mfa_enable(
    payload: MfaCodeRequest, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    """校验验证器动态码后启用二次验证。"""
    try:
        updated = auth_store.mfa_enable(user.id, payload.code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"user": _user_public(updated)}


@app.post("/auth/mfa/disable")
def auth_mfa_disable(
    payload: MfaCodeRequest, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    """校验动态码后关闭二次验证。"""
    try:
        updated = auth_store.mfa_disable(user.id, payload.code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"user": _user_public(updated)}


@app.post("/auth/password")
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


@app.post("/auth/logout")
def auth_logout(response: Response, user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    """退出登录：清除 HttpOnly Cookie，客户端同时丢弃本地令牌。"""
    response.delete_cookie(_AUTH_COOKIE, path="/")
    return {"ok": True, "user": _user_public(user)}


@app.get("/auth/credits/me")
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


@app.get("/auth/credits/summary")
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


@app.post("/auth/users/{user_id}/credits", dependencies=[Depends(require_settings_token)])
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


@app.get("/auth/credits/logs")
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


@app.get("/auth/users", dependencies=[Depends(require_settings_token)])
def auth_users(admin: auth_store.User = Depends(require_super_admin)) -> dict[str, Any]:
    items = [_user_public(item) for item in auth_store.list_users()]
    return {"items": items, "count": len(items)}


@app.post("/auth/users", dependencies=[Depends(require_settings_token)], status_code=201)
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


@app.patch("/auth/users/{user_id}", dependencies=[Depends(require_settings_token)])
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


@app.post("/auth/users/{user_id}/mfa/reset", dependencies=[Depends(require_settings_token)])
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


@app.delete("/auth/users/{user_id}", dependencies=[Depends(require_settings_token)])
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


@app.post("/context/compact", dependencies=[Depends(require_api_token)])
def compact_context(
    payload: ContextCompactRequest, user_id: str = Depends(memory_user)
) -> dict[str, Any]:
    """用当前模型压缩任务对话的最近消息，供新对话续开使用。"""
    _require_credits(user_id)
    rid = f"compact_{uuid.uuid4().hex[:12]}"
    try:
        reserve = credit_store.reserve_turn(user_id, request_id=rid)
    except InsufficientCreditsError as exc:
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except CreditStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    settled = False
    try:
        from app.core import llm_budget

        title = " ".join(part for part in (payload.task_code, payload.task_name) if part).strip()
        with llm_budget.turn_budget(int((reserve or {}).get("budget_tokens") or 0)):
            result = context_store.compact_messages(
                [item.model_dump() for item in payload.messages],
                task_name=title,
                max_chars=payload.max_chars,
            )
        if result.get("compressed"):
            usage = dict(llm_client.last_usage or {})
            used_raw = int(usage.get("total_tokens", 0) or 0)
            model_info = dict(llm_client.last_call_model or {})
            model_name = str(model_info.get("name") or "")
            weight = credit_store.model_credit_weight(
                model_name, str(model_info.get("model") or "")
            )
            billed = int(round(used_raw * weight))
            charge = credit_store.settle_turn(
                user_id,
                billed,
                request_id=rid,
                note=f"上下文压缩消耗 {billed:,} tokens",
                model=model_name,
                prompt_tokens=int(usage.get("prompt_tokens", 0) or 0),
                completion_tokens=int(usage.get("completion_tokens", 0) or 0),
                weight=weight,
            )
            settled = True
            if charge and not charge.get("exempt"):
                result["credit"] = charge
        return result
    except CreditStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    finally:
        if not settled:
            # 未压缩 / 异常中断：退回预扣额度
            credit_store.release_turn(user_id, request_id=rid)


@app.post("/chat", dependencies=[Depends(require_api_token)])
def chat(request: ChatRequest, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    _require_credits(user_id)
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
    except AgentBusyError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except InsufficientCreditsError as exc:
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except CreditStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # pragma: no cover - 兜底
        logger.exception("chat failed request_id=%s", request.request_id or "-")
        raise HTTPException(status_code=500, detail="Agent 执行失败，请稍后重试") from exc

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
    # 断线重连：同 request_id 的会话已存在时不重复扣积分检查——首轮预扣可能已把
    # 余额扣到 0，重连若再走 402 拦截会让用户永远接不上已经在跑的回答
    existing_session = stream_registry.get(stream_id)
    existing_owner = str(getattr(existing_session, "owner_id", "") or "") if existing_session else ""
    is_resume = bool(
        existing_session is not None
        and not existing_session.done
        and (not existing_owner or existing_owner == user_id)
    )
    if not is_resume:
        # 积分余额为 0 直接 402 拦截：不进入流式队列、不发起任何 LLM 调用
        _require_credits(user_id)
    # 先落一条入口日志：即使请求在 trace_log 节点前失败，也能用追踪码反查会话；
    # 不再打印问句原文（日志文件可能被运维或第三方看到，问句属业务敏感内容）
    logger.info(
        "chat stream start request_id=%s session_id=%s question_len=%s",
        stream_id,
        request.session_id or "-",
        len(request.question or ""),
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
        except AgentBusyError as exc:
            yield {"type": "error", "message": str(exc)}
        except InsufficientCreditsError as exc:
            yield {"type": "error", "message": str(exc)}
        except CreditStorageError as exc:
            yield {"type": "error", "message": str(exc)}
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
            owner_id=user_id,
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
def cancel_chat_stream(
    stream_id: str, user_id: str = Depends(memory_user)
) -> dict[str, bool]:
    """停止后台生成；会话会保留“已停止生成”事件供重连方读取。只能取消自己的会话。"""
    return {"cancelled": stream_registry.cancel(stream_id, owner_id=user_id)}


@app.get("/chat/stream/{stream_id}/status", dependencies=[Depends(require_api_token)])
def chat_stream_status(
    stream_id: str, user_id: str = Depends(memory_user)
) -> dict[str, bool]:
    """查询流式会话是否仍在后端：页面刷新后据此判断原回答能否续传（仅本人会话）。"""
    session = stream_registry.get(stream_id)
    session_owner = str(getattr(session, "owner_id", "") or "") if session is not None else ""
    if session is None or (session_owner and session_owner != user_id):
        return {"exists": False, "done": False, "cancelled": False, "timed_out": False}
    return {
        "exists": True,
        "done": bool(session.done),
        "cancelled": bool(session.cancelled),
        "timed_out": bool(getattr(session, "timed_out", False)),
    }


@app.get("/chat/live-state", dependencies=[Depends(require_api_token)])
def read_chat_live_state(user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """当前账号进行中的回答与排队追问（按账号落库，刷新/换标签后可恢复）。"""
    return {"state": live_chat_store.get_state(user_id)}


@app.put("/chat/live-state", dependencies=[Depends(require_api_token)])
def save_chat_live_state(
    payload: ChatLiveStatePayload,
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    """覆盖保存当前账号的对话实时状态；空状态等价于清空。"""
    try:
        state = live_chat_store.save_state(user_id, payload.state)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"state": state}


@app.delete("/chat/live-state", dependencies=[Depends(require_api_token)])
def clear_chat_live_state(user_id: str = Depends(memory_user)) -> dict[str, bool]:
    """清空当前账号的对话实时状态（退出登录 / 主动放弃恢复时调用）。"""
    live_chat_store.clear_state(user_id)
    return {"cleared": True}


@app.post("/report", dependencies=[Depends(require_api_token)])
def report(request: ReportRequest, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    _require_credits(user_id)
    try:
        result = run_agent(
            request.question, attachment_ids=request.attachment_ids, user_id=user_id
        )
    except AgentBusyError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except InsufficientCreditsError as exc:
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except CreditStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "request_id": result.get("request_id"),
        "question": result.get("question"),
        "attachments": result.get("attachment_names", []),
        "report": result.get("report", ""),
        "anomaly_count": len(result.get("anomalies", [])),
        "row_count": len(result.get("rows", [])),
        "latency_ms": result.get("latency_ms"),
        "credit": result.get("credit"),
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
            source_note=payload.source_note,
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


@app.get("/feedback/stats", dependencies=[Depends(require_api_token), Depends(require_admin)])
def feedback_stats() -> dict[str, Any]:
    """反馈规模统计（好/差评条数与回流状态），仅管理员可用。"""
    return feedback.stats()


@app.get("/feedback/records", dependencies=[Depends(require_api_token), Depends(require_admin)])
def feedback_records(
    rating: str = Query(default="", max_length=8, description="good / bad / 留空=全部"),
    q: str = Query(default="", max_length=120, description="追踪码或问题片段"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """反馈明细：设置页「回答反馈」用，返回全量统计 + 当前页记录 + 是否还有下一页。"""
    return feedback.list_records(rating=rating, limit=limit, offset=offset, keyword=q)


@app.get("/feedback/quality", dependencies=[Depends(require_api_token), Depends(require_admin)])
def feedback_quality(
    days: int = Query(default=7, ge=1, le=31, description="统计最近 N 天"),
) -> dict[str, Any]:
    """回答质量看板：好评/点踩率、点踩原因分类、P50/P95 耗时、降级率、重试率、缓存命中率。"""
    from app.core import quality

    return quality.quality_report(days)


@app.get("/feedback/trace/{request_id}", dependencies=[Depends(require_api_token), Depends(require_admin)])
def feedback_trace(request_id: str) -> dict[str, Any]:
    """按追踪码查看该轮回答的各节点耗时与降级/缓存命中情况。"""
    from app.core import quality

    return quality.trace_detail(request_id[:64])


@app.post("/followups/click", dependencies=[Depends(require_api_token)])
def followup_click(payload: FollowupClickRequest, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """记录一条追问推荐点击事件，用于按点击率优化推荐排序与质量看板。"""
    from app.core import followup_events

    recorded = followup_events.record_click(
        user_id=user_id,
        request_id=payload.request_id,
        question=payload.question,
        label=payload.label,
        index=payload.index,
        total=payload.total,
    )
    return {"ok": bool(recorded)}


@app.patch("/feedback/records/{record_id}", dependencies=[Depends(require_api_token), Depends(require_admin)])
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


@app.delete("/feedback/records", dependencies=[Depends(require_api_token), Depends(require_admin)])
def feedback_clear(rating: str = Query(..., max_length=8, description="good / bad")) -> dict[str, Any]:
    """按评分清空反馈（如清空历史点踩负例）。"""
    if rating not in {"good", "bad"}:
        raise HTTPException(status_code=400, detail="rating 只支持 good / bad")
    deleted = feedback.clear_records(rating=rating)
    return {"ok": True, "deleted": deleted}


@app.delete("/feedback/records/{record_id}", dependencies=[Depends(require_api_token), Depends(require_admin)])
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
    question: str = Form(default=""),
    conversation_context: str = Form(default=""),
    x_request_id: str = Header(default="", alias="X-Request-Id"),
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    """解析前端上传的文件、图片或短视频，返回文本/表格预览并缓存（附件绑定上传者）。

    图片与短视频会调用视觉模型，属于用户可见的 AI 调用：先按对应模型权重预扣单轮预算，
    激活 llm_budget 截断 max_tokens，解析完成后按实际 usage 结算/入待结算队列；
    其他类型附件纯本地解析，不占用积分。视频流式落临时文件、解析完立即删除，不保留原视频。
    """
    filename = file.filename or "unnamed"
    question = str(question or "").strip()[:1000]
    conversation_context = str(conversation_context or "").strip()[:3000]
    suffix = Path(filename).suffix.lower()
    is_video = suffix in VIDEO_EXTENSIONS
    is_image = suffix in IMAGE_EXTENSIONS
    max_bytes = MAX_VIDEO_FILE_BYTES if is_video else MAX_FILE_BYTES
    content = b""
    size = 0
    temp_path: Path | None = None
    try:
        if is_video:
            try:
                with tempfile.NamedTemporaryFile(
                    prefix="adagent_upload_", suffix=suffix, delete=False
                ) as handle:
                    temp_path = Path(handle.name)
                    while True:
                        chunk = file.file.read(1024 * 1024)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > max_bytes:
                            raise AttachmentError(
                                f"视频超过 {max_bytes // (1024 * 1024)}MB 限制"
                            )
                        handle.write(chunk)
                if size <= 0:
                    raise AttachmentError("文件内容为空")
            except AttachmentError as exc:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except OSError as exc:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)
                logger.exception(
                    "video upload save failed request_id=%s filename=%s",
                    x_request_id or "-",
                    filename,
                )
                raise HTTPException(status_code=500, detail="视频上传暂存失败，请稍后重试") from exc
        else:
            content = file.file.read(MAX_FILE_BYTES + 1)
            size = len(content)
    except HTTPException:
        raise

    logger.info(
        "file parse start request_id=%s filename=%s bytes=%s kind=%s",
        x_request_id or "-",
        filename,
        size,
        "video" if is_video else "image" if is_image else "file",
    )
    needs_model = is_image or is_video
    profile = (
        (video_model_profile(get_settings()) if is_video else vision_model_profile(get_settings()))
        if needs_model
        else None
    )
    model_ready = bool(
        profile
        and str(profile.get("base_url") or "").strip()
        and str(profile.get("api_key") or "").strip()
        and str(profile.get("model") or "").strip()
    )
    if is_video and not model_ready and temp_path is not None:
        temp_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=400,
            detail="未配置视频读取模型：请在「设置 → AI 模型配置 → 模型角色」中选择视频读取模型，或先配置可用的视觉模型",
        )

    usage_sink: dict[str, Any] = {}
    reserve: dict[str, Any] | None = None
    rid = ""
    if needs_model and model_ready:
        weight = credit_store.clamp_credit_weight((profile or {}).get("credit_weight"))
        budget = max(
            credit_store.MIN_TURN_BUDGET_TOKENS,
            int(round(credit_store.turn_reserve_tokens() * weight)),
        )
        # 不可复用前端传来的 streamId：同一 id 还会用于随后的 /chat 请求，必须独立记账
        rid = f"{'video' if is_video else 'vision'}_{uuid.uuid4().hex[:12]}"
        try:
            reserve = credit_store.reserve_turn(user_id, request_id=rid, tokens=budget)
        except InsufficientCreditsError as exc:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
            raise HTTPException(status_code=402, detail=str(exc)) from exc
        except CreditStorageError as exc:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    media_label = "视频" if is_video else "图片"

    def _release_reserve() -> None:
        if reserve is None or not rid:
            return
        try:
            credit_store.release_turn(user_id, request_id=rid)
        except Exception as exc:  # noqa: BLE001 - 释放失败只记日志，不覆盖原始错误
            logger.warning(
                "%s解析释放预扣失败 user=%s req=%s：%s", media_label, user_id, rid, exc
            )

    try:
        with llm_budget.turn_budget(int((reserve or {}).get("budget_tokens") or 0)):
            if is_video and temp_path is not None:
                record = parse_video_file(
                    filename,
                    temp_path,
                    size,
                    owner_id=user_id,
                    usage_sink=usage_sink,
                    question=question,
                    conversation_context=conversation_context,
                )
            else:
                record = parse_upload(
                    filename,
                    content,
                    file.content_type or "",
                    owner_id=user_id,
                    usage_sink=usage_sink,
                    question=question,
                    conversation_context=conversation_context,
                )
    except AttachmentError as exc:
        _release_reserve()
        logger.warning(
            "file parse failed request_id=%s filename=%s error=%s",
            x_request_id or "-",
            filename,
            exc,
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except TurnBudgetExceeded as exc:
        _release_reserve()
        logger.warning(
            "file parse budget exhausted request_id=%s filename=%s error=%s",
            x_request_id or "-",
            filename,
            exc,
        )
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - 兜底记录，避免 500 无追踪线索
        _release_reserve()
        logger.exception(
            "file parse crashed request_id=%s filename=%s",
            x_request_id or "-",
            filename,
        )
        raise HTTPException(status_code=500, detail="附件解析失败，请稍后重试") from exc
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)

    charge: dict[str, Any] | None = None
    if reserve is not None:
        raw_tokens = max(0, int(usage_sink.get("total_tokens") or 0))
        weight = credit_store.clamp_credit_weight(usage_sink.get("weight"))
        billed_tokens = int(round(raw_tokens * weight)) if raw_tokens > 0 else 0
        if billed_tokens > 0:
            note = f"{media_label}解析消耗 {billed_tokens:,} tokens"
            if billed_tokens != raw_tokens:
                note += f"（原始 {raw_tokens:,} tokens，按模型计费权重折算）"
            # 记账失败会进入待结算队列并保留预扣，不打断已完成的解析
            charge = credit_store.settle_usage(
                user_id,
                billed_tokens,
                request_id=rid,
                note=note,
                model=str(usage_sink.get("model") or ""),
                prompt_tokens=int(usage_sink.get("prompt_tokens") or 0),
                completion_tokens=int(usage_sink.get("completion_tokens") or 0),
                weight=weight,
            )
        else:
            _release_reserve()

    response = dict(record)
    if charge and not charge.get("exempt"):
        response["credit"] = charge
    return response


@app.get("/files/{file_id}", dependencies=[Depends(require_api_token)])
def get_file_detail(file_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """查看附件当前识别文本与多轮补充笔记（用于前端「已重新识别」摘要弹窗）。"""
    try:
        return describe_attachment(file_id, owner_id=user_id)
    except AttachmentError as exc:
        detail = str(exc)
        status = 403 if "无权" in detail else 404 if "不存在" in detail else 400
        raise HTTPException(status_code=status, detail=detail) from exc


@app.post("/files/{file_id}/promote", dependencies=[Depends(require_api_token)])
def promote_file(file_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """把表格附件导入为可 SQL 查询的临时数据表（全量数据，可继续自然语言提问）。"""
    try:
        return promote_to_table(file_id, owner_id=user_id)
    except AttachmentError as exc:
        detail = str(exc)
        status = 404 if "不存在" in detail or "无权" in detail else 400
        raise HTTPException(status_code=status, detail=detail) from exc
    except Exception as exc:  # noqa: BLE001 - 导入失败返回中文提示
        logger.exception("promote attachment failed file_id=%s", file_id)
        raise HTTPException(status_code=400, detail="导入为数据表失败，请稍后重试") from exc


@app.post("/data/import/preview", dependencies=[Depends(require_settings_super_admin)])
def preview_import_data(
    file: UploadFile = File(...),
    sheet_name: str = Form(default=""),
    header_row: int | None = Form(default=None),
    platform: str = Form(default=""),
    table_name: str = Form(default=""),
) -> dict[str, Any]:
    """导入前预览：工作表列表 / 表头行建议 / 列映射建议 / 合计行检测 / 样例数据。"""
    content = file.file.read(MAX_FILE_BYTES + 1)
    try:
        return data_import.preview_import_file(
            file.filename or "data.csv",
            content,
            sheet_name=sheet_name.strip() or None,
            header_row=header_row,
            platform=platform.strip(),
            table_name=table_name.strip(),
        )
    except DataImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/data/import", dependencies=[Depends(require_settings_super_admin)])
def import_data(
    file: UploadFile = File(...),
    table_name: str = Form(default=""),
    display_name: str = Form(default=""),
    platform: str = Form(default=""),
    merge: bool = Form(default=False),
    replace: bool = Form(default=False),
    sheet_name: str = Form(default=""),
    header_row: int | None = Form(default=None),
    column_map: str = Form(default=""),
    skip_total_rows: bool = Form(default=True),
    operator: str = Depends(memory_user),
) -> dict[str, Any]:
    """导入真实数据：Excel/CSV → 建表（imp_ 前缀）→ 登记动态白名单并注入元信息。

    platform 非空或 merge=true 时按“平台 + 日期”增量合并：同一天覆盖、不同日期追加。
    replace=true 时同名旧表连同数据、登记与元信息一并替换（仅非合并模式）。
    sheet_name / header_row / column_map / skip_total_rows 来自导入预览确认界面。
    """
    content = file.file.read(MAX_FILE_BYTES + 1)
    parsed_map: dict[str, str] | None = None
    if column_map.strip():
        try:
            loaded_map = json.loads(column_map)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="列映射格式不正确") from exc
        if not isinstance(loaded_map, dict):
            raise HTTPException(status_code=400, detail="列映射格式不正确")
        parsed_map = {str(key): str(value) for key, value in loaded_map.items()}
    try:
        record = data_import.import_table(
            file.filename or "data.csv",
            content,
            table_name=table_name.strip(),
            display_name=display_name.strip(),
            platform=platform.strip(),
            merge=merge,
            replace=replace,
            sheet_name=sheet_name.strip() or None,
            header_row=header_row,
            column_map=parsed_map,
            skip_total_rows=skip_total_rows,
            operator=operator or "",
        )
    except DataImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    logger.info(
        "data import ok table=%s rows=%s file=%s platform=%s merge=%s replace=%s sheet=%s",
        record["table_name"],
        record["row_count"],
        file.filename,
        platform,
        merge,
        replace,
        sheet_name or "-",
    )
    return record


@app.get("/data/tables", dependencies=[Depends(require_settings_token)])
def data_tables() -> dict[str, Any]:
    """已导入表列表（动态白名单来源；加载时顺带清理到期表与过期附件临时表）。"""
    return {"items": data_import.list_imported()}


@app.get("/data/import/history", dependencies=[Depends(require_settings_token)])
def import_history(limit: int = Query(default=30, ge=1, le=100)) -> dict[str, Any]:
    """最近的导入批次记录（含能否一键撤销与原因）。"""
    return {"items": data_import.list_import_batches(limit)}


@app.post("/data/import/history/{batch_id}/undo", dependencies=[Depends(require_settings_super_admin)])
def import_history_undo(batch_id: str, operator: str = Depends(memory_user)) -> dict[str, Any]:
    """撤销一个导入批次：新建表批次删表，增量追加批次删本次日期行，并清理分析主表来源行。"""
    try:
        return data_import.undo_import_batch(batch_id, operator=operator or "")
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DataImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post(
    "/data/attachment-tables/cleanup",
    dependencies=[Depends(require_settings_super_admin)],
)
def cleanup_attachment_tables() -> dict[str, Any]:
    """立即清理原附件已过期/被清理的 imp_att_ 临时表。"""
    dropped = data_import.purge_orphan_attachment_tables()
    return {"dropped": dropped, "count": len(dropped)}


@app.get("/data/tables/{table_name}/preview", dependencies=[Depends(require_settings_token)])
def preview_data_table(
    table_name: str, limit: int = Query(default=20, ge=1, le=100)
) -> dict[str, Any]:
    """预览导入表前 N 行（仅 imp_ 前缀且已登记）。"""
    try:
        return data_import.preview_imported(table_name, limit)
    except DataImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/demo-data/generate", dependencies=[Depends(require_settings_super_admin)])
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


@app.delete("/data/tables/{table_name}", dependencies=[Depends(require_settings_super_admin)])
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
        logger.exception("notices list failed")
        raise HTTPException(status_code=503, detail="通知读取失败，请稍后重试") from exc


@app.post("/notices", dependencies=[Depends(require_api_token)], status_code=201)
def create_notice(payload: NoticeCreate, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """写入一条通知（失败提醒、异常提醒、技能学习提醒）。"""
    try:
        item = notice_store.add_notice(
            user_id, payload.type, payload.title, payload.detail, payload.id, payload.ts
        )
    except Exception as exc:
        logger.exception("notice create failed")
        raise HTTPException(status_code=503, detail="通知写入失败，请稍后重试") from exc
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
    offset: int = Query(default=0, ge=0, le=100000),
    scope: Literal["mine", "all"] = Query(default="mine"),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """会话列表（chat_session 表，按最近活跃排序）；管理员可传 scope=all 看全部账号。"""
    owner: str | None = user.id
    org_scope = _org_scope_ids(user) if scope == "all" else None
    if scope == "all":
        if get_settings().auth_enabled and not auth_store.is_admin_role(user.role):
            raise HTTPException(status_code=403, detail="该操作仅管理员可用")
        owner = None
    try:
        if org_scope is not None:
            items = context_store.list_sessions(limit, owner_id=None, owner_ids=org_scope, offset=offset)
        else:
            items = context_store.list_sessions(limit, owner_id=owner, offset=offset)
    except Exception as exc:
        logger.exception("sessions list failed")
        raise HTTPException(status_code=503, detail="会话列表读取失败，请稍后重试") from exc
    if scope == "all":
        names = _user_names()
        roles = _user_roles()
        for item in items:
            owner_id = str(item.get("owner_id") or "")
            item["owner_name"] = names.get(owner_id, "")
            item["owner_role"] = roles.get(owner_id, "")
    return {"items": items, "has_more": len(items) >= limit}


@app.get("/sessions/trash", dependencies=[Depends(require_api_token)])
def list_session_trash(
    limit: int = Query(default=100, ge=1, le=200),
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    """回收站会话（保留 30 天，仅元信息；只返回当前账号的会话）。"""
    try:
        return {"items": context_store.list_trash_sessions(limit, owner_id=user_id)}
    except Exception as exc:
        logger.exception("session trash list failed")
        raise HTTPException(status_code=503, detail="回收站读取失败，请稍后重试") from exc


@app.delete("/sessions/trash", dependencies=[Depends(require_api_token)])
def clear_session_trash(user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """清空回收站（物理删除当前账号已标记删除的会话）。"""
    try:
        return {"removed": context_store.empty_trash_sessions(owner_id=user_id)}
    except Exception as exc:
        logger.exception("session trash clear failed")
        raise HTTPException(status_code=503, detail="清空回收站失败，请稍后重试") from exc


@app.delete("/sessions/trash/{session_id}", dependencies=[Depends(require_api_token)])
def purge_session_permanently(
    session_id: str, user_id: str = Depends(memory_user)
) -> dict[str, Any]:
    """彻底删除单个会话（不可恢复，仅限当前账号的会话）。"""
    try:
        return {"ok": context_store.purge_session(session_id, owner_id=user_id)}
    except Exception as exc:
        logger.exception("session delete failed")
        raise HTTPException(status_code=503, detail="删除会话失败，请稍后重试") from exc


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
        logger.exception("session patch failed")
        raise HTTPException(status_code=503, detail="会话更新失败，请稍后重试") from exc
    if not ok:
        raise HTTPException(status_code=404, detail="会话不存在或没有可更新字段")
    return {"ok": True}


@app.delete("/sessions/{session_id}", dependencies=[Depends(require_api_token)])
def delete_session(session_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """移入回收站（软删除，30 天内可恢复）。"""
    try:
        ok = context_store.soft_delete_session(session_id, owner_id=user_id)
    except Exception as exc:
        logger.exception("session delete failed")
        raise HTTPException(status_code=503, detail="删除会话失败，请稍后重试") from exc
    if not ok:
        raise HTTPException(status_code=404, detail="会话不存在或已在回收站")
    return {"ok": True}


@app.post("/sessions/{session_id}/restore", dependencies=[Depends(require_api_token)])
def restore_session(session_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """从回收站恢复会话。"""
    try:
        ok = context_store.restore_session(session_id, owner_id=user_id)
    except Exception as exc:
        logger.exception("session restore failed")
        raise HTTPException(status_code=503, detail="恢复会话失败，请稍后重试") from exc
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
        logger.exception("session search failed")
        raise HTTPException(status_code=503, detail="会话搜索失败，请稍后重试") from exc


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
        if get_settings().auth_enabled and not auth_store.is_admin_role(user.role):
            raise HTTPException(status_code=403, detail="该操作仅管理员可用")
        org_scope = _org_scope_ids(user)
        if org_scope is not None:
            # 普通管理员仅可查看本组织成员的会话（未归属会话也不放行）
            ctx = context_store._db_load(session_id)
            if ctx is None or str(ctx.owner_id or "") not in org_scope:
                raise HTTPException(status_code=404, detail="会话不存在")
        owner = None
    try:
        turns = context_store.load_turns(session_id, limit, owner_id=owner)
    except Exception as exc:
        logger.exception("session turns load failed")
        raise HTTPException(status_code=503, detail="会话记录读取失败，请稍后重试") from exc
    if turns is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    if scope == "all":
        # 管理员「全部会话」只读查看问题与回答，不向前端返回 SQL/改写语句
        safe_response_fields = {
            "question",
            "report",
            "intent",
            "intent_reason",
            "intent_title",
            "invalid_question",
            "clarify_question",
            "general_answer",
            "attachments",
            "follow_up",
            "suggestions",
            "timed_out",
            "thinking_mode",
            "request_id",
            "created_at",
        }

        def _strip_sensitive(turn: dict[str, Any]) -> dict[str, Any]:
            cleaned = {key: value for key, value in turn.items() if key not in {"sql", "rewritten"}}
            response = cleaned.get("response")
            if isinstance(response, dict):
                # 完整响应里含结果行、SQL、思考过程与上下文元数据，管理员视图只需要问题与回答本身
                cleaned["response"] = {
                    key: value
                    for key, value in response.items()
                    if key in safe_response_fields
                }
            return cleaned

        turns = [_strip_sensitive(turn) for turn in turns]
    return {"session_id": session_id, "turns": turns}


@app.delete("/sessions/{session_id}/turns", dependencies=[Depends(require_api_token)])
def delete_session_turns(
    session_id: str,
    payload: TurnDeleteRequest | None = None,
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    """删除当前账号会话里的指定轮次（编辑重发、删除问答、重新生成时保持数据库一致）。"""
    body = payload or TurnDeleteRequest()
    if not body.request_ids and not body.seqs:
        raise HTTPException(status_code=400, detail="请指定要删除的问答轮次")
    try:
        removed = context_store.delete_turns(
            session_id,
            request_ids=body.request_ids,
            seqs=body.seqs,
            owner_id=user_id,
        )
    except Exception as exc:
        logger.exception("session turns delete failed")
        raise HTTPException(status_code=503, detail="删除对话记录失败，请稍后重试") from exc
    if not removed:
        raise HTTPException(status_code=404, detail="会话或对应问答记录不存在")
    return {"removed": removed}


@app.post("/sessions/{session_id}/share", dependencies=[Depends(require_api_token)])
def create_session_share(
    session_id: str,
    payload: ShareRequest | None = None,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """为会话生成只读分享链接（快照当前轮次，默认 7 天有效）。"""
    body = payload or ShareRequest()
    auth_on = get_settings().auth_enabled
    global_admin = (not auth_on) or auth_store.is_super_admin(user.role)
    # 读取会话快照时的归属过滤：普通用户只能读自己的；超管/单机不限
    turn_owner: str | None = None if global_admin else user.id
    org_scope = _org_scope_ids(user) if auth_on and auth_store.is_admin_role(user.role) else None
    if org_scope is not None:
        # 普通管理员只能分享本组织成员的会话，不能越权分享其他组织的数据
        ctx = context_store._db_load(session_id)
        if ctx is None or str(ctx.owner_id or "") not in org_scope:
            raise HTTPException(status_code=404, detail="会话不存在")
        turn_owner = None
    try:
        turns = context_store.load_turns(session_id, 100, owner_id=turn_owner)
    except Exception as exc:
        logger.exception("session turns load failed")
        raise HTTPException(status_code=503, detail="会话记录读取失败，请稍后重试") from exc
    if turns is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    title = (body.title or "").strip()
    if not title:
        try:
            sessions = context_store.list_sessions(200, owner_id=turn_owner)
            meta = next((item for item in sessions if item.get("session_id") == session_id), None)
            title = str((meta or {}).get("title") or "投放分析报告")
        except Exception:
            title = "投放分析报告"
    owner_name = _user_names().get(user.id, user.username)
    try:
        meta = shares.create_share(
            # 分享记录的归属始终是创建者本人，保证“我的分享”能看到且可撤销
            owner_id=user.id,
            owner_name=owner_name,
            session_id=session_id,
            title=title,
            turns=list(turns),
            expires_days=body.expires_days,
            password=body.password,
        )
    except shares.ShareError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"share": meta}


@app.get("/shares", dependencies=[Depends(require_api_token)])
def read_shares(
    scope: Literal["mine", "all"] = Query(default="mine"),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """分享链接列表；管理员传 scope=all 可查看全部账号创建的分享（普通管理员仅限本组织）。"""
    auth_on = get_settings().auth_enabled
    if scope == "all" and auth_on and not auth_store.is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="该操作仅管理员可用")
    if not auth_on:
        items = shares.list_shares(user.id, is_admin=True)
    elif scope == "all":
        org_scope = _org_scope_ids(user)
        if org_scope is None:
            items = shares.list_shares(user.id, is_admin=True)
        else:
            items = shares.list_shares(user.id, owner_ids=org_scope)
    else:
        items = shares.list_shares(user.id)
    return {"items": items}


@app.delete("/shares/{token}", dependencies=[Depends(require_api_token)])
def revoke_share_link(token: str, user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    """撤销分享链接；创建人或管理员可操作（普通管理员仅限本组织成员创建的分享）。"""
    auth_on = get_settings().auth_enabled
    global_admin = (not auth_on) or auth_store.is_super_admin(user.role)
    allowed_owner_ids: set[str] | None = None
    if auth_on and not global_admin and auth_store.is_admin_role(user.role):
        allowed_owner_ids = _org_scope_ids(user)
    try:
        ok = shares.revoke_share(
            token,
            owner_id=user.id,
            is_admin=global_admin,
            allowed_owner_ids=allowed_owner_ids,
        )
    except shares.ShareError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=404, detail="分享链接不存在")
    return {"ok": True}


@app.post("/im/webhook/{platform}")
async def im_webhook(platform: str, request: Request) -> dict[str, Any]:
    """IM 双向机器人公开回调：飞书/钉钉/企业微信/通用 JSON，校验令牌后调用 Agent 回复。"""
    import asyncio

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


def _public_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"


def _review_http_status(exc: Exception) -> int:
    text = str(exc)
    if isinstance(exc, video_review.ReviewPasswordRequired):
        return 401
    if isinstance(exc, video_review.ReviewPasswordInvalid):
        return 403
    if "不存在" in text or "已过期" in text or "已被撤销" in text or "已失效" in text:
        return 404
    return 400


@app.get("/review/{token}")
def public_video_review(
    token: str,
    request: Request,
    response: Response,
    x_review_password: str = Header(default="", alias="X-Review-Password"),
) -> dict[str, Any]:
    """公开只读审片页数据（无需登录，按 IP 与链接限流并禁止缓存/索引）。"""
    client = _client_ip(request)
    allowed, retry_after = rate_limiter.hit(f"review:ip:{client}", 120, 60)
    if allowed:
        allowed, retry_after = rate_limiter.hit(f"review:token:{client}:{token[:24]}", 60, 60)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="审片链接访问过于频繁，请稍后再试",
            headers={"Retry-After": str(retry_after)},
        )
    try:
        data = video_review.get_public_review(
            token,
            password=x_review_password,
            ip=client,
            user_agent=request.headers.get("user-agent", ""),
        )
    except video_review.ReviewError as exc:
        raise HTTPException(status_code=_review_http_status(exc), detail=str(exc)) from exc
    _public_headers(response)
    return data


@app.post("/review/{token}/feedback")
def public_video_review_feedback(
    token: str,
    payload: VideoReviewFeedbackRequest,
    request: Request,
    response: Response,
    x_review_password: str = Header(default="", alias="X-Review-Password"),
) -> dict[str, Any]:
    """评审人提交审片意见（通过 / 需修改 / 评论）。"""
    client = _client_ip(request)
    allowed, retry_after = rate_limiter.hit(f"review-fb:ip:{client}", 40, 60)
    if allowed:
        allowed, retry_after = rate_limiter.hit(f"review-fb:token:{client}:{token[:24]}", 15, 60)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="提交过于频繁，请稍后再试",
            headers={"Retry-After": str(retry_after)},
        )
    try:
        data = video_review.add_review_feedback(
            token,
            reviewer=payload.reviewer,
            decision=payload.decision,
            comment=payload.comment,
            password=x_review_password,
        )
    except video_review.ReviewError as exc:
        raise HTTPException(status_code=_review_http_status(exc), detail=str(exc)) from exc
    _public_headers(response)
    return data


@app.get("/review/{token}/videos/{filename}")
def public_video_review_video(
    token: str,
    filename: str,
    request: Request,
    pwd: str = Query(default="", max_length=64),
) -> FileResponse:
    """公开审片成片播放地址（token + 可选密码校验，只允许快照内登记的成片）。"""
    client = _client_ip(request)
    allowed, retry_after = rate_limiter.hit(f"review-video:ip:{client}", 240, 60)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="访问过于频繁，请稍后再试",
            headers={"Retry-After": str(retry_after)},
        )
    try:
        path = video_review.review_video_path(token, filename, password=pwd)
    except video_review.ReviewError as exc:
        raise HTTPException(status_code=_review_http_status(exc), detail=str(exc)) from exc
    if path is None:
        raise HTTPException(status_code=404, detail="成片不存在")
    headers = {
        "Cache-Control": "no-store",
        "X-Robots-Tag": "noindex, nofollow, noarchive",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    }
    return FileResponse(path, media_type="video/mp4", headers=headers)


@app.get("/share/{token}")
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


def _org_scope_ids(user: auth_store.User) -> set[str] | None:
    """当前用户可见的账号范围：超管/单机模式返回 None（全部），否则为本组织成员 id 集合。"""
    if not get_settings().auth_enabled or auth_store.is_super_admin(user.role):
        return None
    org_id = user.org_id or auth_store.DEFAULT_ORG_ID
    return {item.id for item in auth_store.list_users() if (item.org_id or auth_store.DEFAULT_ORG_ID) == org_id}


def _user_names() -> dict[str, str]:
    """账号 id → 用户名，用于会话/任务列表展示归属人。"""
    return _user_directory()[0]


def _user_roles() -> dict[str, str]:
    """账号 id → 角色，列表里据此渲染管理员/普通用户头像。"""
    return _user_directory()[1]


def _sees_all_tasks(user: auth_store.User) -> bool:
    """未启用登录（单机模式）或管理员及以上可以看全部任务。"""
    return not get_settings().auth_enabled or auth_store.is_admin_role(user.role)


def _task_visible(task: dict[str, Any], user: auth_store.User) -> bool:
    """任务归属校验（含回收站）：超管/单机全部；普通管理员仅本组织；普通用户仅本人。"""
    if not get_settings().auth_enabled or auth_store.is_super_admin(user.role):
        return True
    owner = scheduler.task_owner(task)
    if auth_store.is_admin_role(user.role):
        org_scope = _org_scope_ids(user)
        return org_scope is None or owner in org_scope
    return owner == user.id


def _task_for_user(task_id: str, user: auth_store.User) -> dict[str, Any]:
    """取任务并校验归属：普通用户只能看自己，管理员仅限本组织，超管全部；越权一律 404。"""
    owner = None if _sees_all_tasks(user) else user.id
    task = scheduler.get_task(task_id, owner_id=owner)
    if task is None or not _task_visible(task, user):
        raise HTTPException(status_code=404, detail="任务不存在")
    return task


class TaskModePayload(BaseModel):
    mode: Literal["smart", "script", "sync", "demo"]


@app.get("/tasks", dependencies=[Depends(require_api_token)])
def read_tasks(user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    owner = None if _sees_all_tasks(user) else user.id
    users = _user_names()
    items = scheduler.list_tasks(owner)
    org_scope = _org_scope_ids(user)
    if org_scope is not None:
        items = [item for item in items if str(item.get("owner_id") or "") in org_scope]
    return {"items": [_task_payload(item, users) for item in items]}


@app.post("/tasks", dependencies=[Depends(require_api_token)])
def create_task(
    payload: ScheduledTaskPayload, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    body = payload.model_dump()
    body["owner_id"] = user.id
    try:
        task = scheduler.upsert_task(body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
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
    try:
        # exclude_unset：只覆盖前端显式传入的字段，避免省略 sync / weekday 时被默认值清空
        updated = scheduler.upsert_task(payload.model_dump(exclude_unset=True), task_id=task_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _task_payload(updated)


@app.post("/tasks/{task_id}/script", dependencies=[Depends(require_api_token)])
def create_task_script(
    task_id: str, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    """把任务最近一次成功 SQL 固化成脚本草稿；不会自动切换执行通道。

    script 通道会在服务端执行 Python 代码，仅超级管理员可用（降低多用户场景的滥用面）；
    未启用账号体系的单机模式视为本机管理员，与 ai-fix 的豁免口径保持一致。
    """
    if get_settings().auth_enabled and not auth_store.is_super_admin(user.role):
        raise HTTPException(status_code=403, detail="任务脚本通道仅超级管理员可用")
    _task_for_user(task_id, user)
    try:
        return _task_payload(scheduler.build_task_script(task_id, user_id=user.id))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.put("/tasks/{task_id}/mode", dependencies=[Depends(require_api_token)])
def update_task_mode(
    task_id: str,
    payload: TaskModePayload,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """人工确认后切换智能 / 脚本通道（脚本通道仅超级管理员可用；单机模式豁免）。

    demo 模式会重建 ad_* 演示数据（清空现有数据），与数据管理同属管理员操作，仅超管可用。
    """
    if get_settings().auth_enabled:
        if payload.mode == "script" and not auth_store.is_super_admin(user.role):
            raise HTTPException(status_code=403, detail="任务脚本通道仅超级管理员可用")
        if payload.mode == "demo" and not auth_store.is_super_admin(user.role):
            raise HTTPException(status_code=403, detail="演示数据重建仅超级管理员可用")
    _task_for_user(task_id, user)
    try:
        return _task_payload(scheduler.set_task_mode(task_id, payload.mode))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/tasks/trash", dependencies=[Depends(require_api_token)])
def read_task_trash(user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    owner = None if _sees_all_tasks(user) else user.id
    items = scheduler.list_trashed_tasks(owner)
    org_scope = _org_scope_ids(user)
    if org_scope is not None:
        items = [item for item in items if str(item.get("owner_id") or "") in org_scope]
    return {"items": [_task_payload(item) for item in items]}


@app.post("/tasks/trash/{task_id}/restore", dependencies=[Depends(require_api_token)])
def restore_task(
    task_id: str, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    """从回收站恢复任务：先校验归属再恢复，避免越权状态变更。"""
    candidate = scheduler.get_trashed_task(task_id)
    if candidate is None or not _task_visible(candidate, user):
        raise HTTPException(status_code=404, detail="回收站中没有该任务")
    task = scheduler.restore_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="回收站中没有该任务")
    return _task_payload(task)


@app.delete("/tasks/trash", dependencies=[Depends(require_api_token)])
def empty_task_trash(user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    """清空任务回收站：超管/单机清全部，普通管理员只清本组织，普通用户只清自己。"""
    auth_on = get_settings().auth_enabled
    if not auth_on or auth_store.is_super_admin(user.role):
        removed = scheduler.empty_trash()
    elif auth_store.is_admin_role(user.role):
        org_scope = _org_scope_ids(user)
        removed = scheduler.empty_trash() if org_scope is None else scheduler.empty_trash(owner_ids=org_scope)
    else:
        removed = scheduler.empty_trash(owner_ids={user.id})
    return {"ok": True, "removed": removed}


@app.delete("/tasks/trash/{task_id}", dependencies=[Depends(require_api_token)])
def purge_task(
    task_id: str, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    """彻底删除回收站里的任务；get_task 不包含回收站任务，这里必须按回收站记录校验。"""
    candidate = scheduler.get_trashed_task(task_id)
    if candidate is None or not _task_visible(candidate, user):
        raise HTTPException(status_code=404, detail="回收站中没有该任务")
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
    task_id: str,
    payload: TaskRunRequest | None = None,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    _task_for_user(task_id, user)
    sync_range: tuple[str, str] | None = None
    if payload and (payload.date_start or payload.date_end):
        if not (payload.date_start and payload.date_end):
            raise HTTPException(status_code=400, detail="补数需要同时填写开始日期和结束日期")
        try:
            start = date.fromisoformat(payload.date_start[:10])
            end = date.fromisoformat(payload.date_end[:10])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="补数日期格式应为 YYYY-MM-DD") from exc
        if start > end:
            raise HTTPException(status_code=400, detail="补数开始日期不能晚于结束日期")
        if end > date.today():
            raise HTTPException(status_code=400, detail="补数结束日期不能晚于今天")
        if (end - start).days > 90:
            raise HTTPException(status_code=400, detail="单次补数范围不能超过 90 天，请分段补数")
        current = scheduler.get_task(task_id)
        if current is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        if not current.get("sync"):
            raise HTTPException(status_code=400, detail="该任务未配置数据源同步，不能按日期补数")
        sync_range = (start.isoformat(), end.isoformat())
    task = scheduler.execute_task(task_id, sync_range=sync_range)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return _task_payload(task)


@app.post("/tasks/{task_id}/ai-fix", dependencies=[Depends(require_api_token)])
def ai_fix_task(
    task_id: str, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    """AI 读取任务报错并尝试安全修复；脚本修复仅超级管理员/单机模式可用。"""
    _task_for_user(task_id, user)
    allow_script_fix = not get_settings().auth_enabled or auth_store.is_super_admin(user.role)
    try:
        result = task_repair.repair_task(
            task_id, user_id=user.id, allow_script_fix=allow_script_fix
        )
    except task_repair.TaskRepairError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    task = result.get("task")
    if not isinstance(task, dict):
        task = scheduler.get_task(task_id) or {}
    return {**{key: value for key, value in result.items() if key != "task"}, "task": _task_payload(task)}


@app.get("/tasks/{task_id}/runs", dependencies=[Depends(require_api_token)])
def task_runs(
    task_id: str,
    limit: int = Query(20, ge=1, le=100),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """任务执行历史（最近 N 次，含重试次数与错误）。"""
    _task_for_user(task_id, user)
    return {"items": scheduler.list_runs(task_id, limit)}
