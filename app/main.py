"""FastAPI 入口：应用装配、中间件、健康检查与域路由挂载。

按领域拆分的路由位于 app/routers/*（chat / feedback / files_data / notices /
sessions / public / tasks / auth / knowledge / settings / memory / analytics /
eval / playbooks / ops），共享接口层助手在
app/api_common.py 与 app/core/api_auth.py。
"""

from __future__ import annotations

# ruff: noqa: E402
import asyncio
import logging
import secrets
import threading
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware

from app import __version__
from app.config import (
    get_settings,
    model_profiles,  # noqa: F401 - 兼容测试 monkeypatch app.main.*
    update_runtime_settings,  # noqa: F401
    video_model_profile,  # noqa: F401
    vision_model_profile,  # noqa: F401
)
from app.core import auth as auth_store
from app.core import context as context_store
from app.core import credits as credit_store
from app.core import (
    db,
    freshness,
    mcp_hub,  # noqa: F401 - 兼容测试 monkeypatch app.main.mcp_hub
    meta_store,
    scheduler,
    security,
)
from app.core import live_chat as live_chat_store  # noqa: F401
from app.core import notices as notice_store
from app.core import preferences as preference_store
from app.core.api_auth import (
    _require_local_without_token,  # noqa: F401
    current_user,  # noqa: F401
    memory_user,  # noqa: F401
    require_api_token,  # noqa: F401
)
from app.core.attachments import parse_video_file  # noqa: F401 - 兼容测试 monkeypatch
from app.core.graph import stream_agent  # noqa: F401 - 兼容测试 monkeypatch
from app.core.llm import (
    list_available_models_catalog,  # noqa: F401 - 兼容测试 monkeypatch
    llm_client,  # noqa: F401 - 兼容测试 monkeypatch
)
from app.core.ratelimit import rate_limiter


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
        # 老库中仍在使用默认/弱口令的超管：打上强制改密标记（中间件按设置拦截）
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
    # schema 版本对账：数据库落后于代码迁移头时启动日志明确提醒（make migrate）。
    # 迁移策略：新变更必须写 Alembic 迁移；上方 ensure_* 仅是幂等降级自愈路径
    try:
        from app.core.schema_version import check_schema_version

        check_schema_version()
    except Exception:  # 对账失败不阻断启动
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
    # MCP 网关审计日志同一套保留策略（logs/mcp_audit-*.jsonl）
    try:
        from app.gateway.audit import prune_old_audit

        prune_old_audit(get_settings().log_retention_days)
    except Exception:  # 清理失败不阻断启动
        pass
    # MCP 网关：启动 streamable-http 会话管理器（协议端点挂在 /mcp/report/mcp）
    mcp_session_manager = None
    if get_settings().mcp_gateway_enabled:
        try:
            from app.gateway.router import session_manager as _mcp_session_manager

            mcp_session_manager = _mcp_session_manager()
        except Exception as exc:  # 网关托管失败不阻断主服务
            logger.warning("MCP 网关会话管理器启动失败：%s", exc)
    try:
        if mcp_session_manager is not None:
            async with mcp_session_manager.run():
                yield
        else:
            yield
    finally:
        if getattr(get_settings(), "scheduler_in_web", True):
            from app.core import folder_watch

            folder_watch.stop()
            await scheduler.stop()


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


def _configure_json_logging() -> None:
    """LOG_JSON=true 时把应用 logger 的输出格式换成单行 JSON，便于集中采集与检索。"""
    if not get_settings().log_json:
        return
    import json as _json
    import time as _time

    class _JsonFormatter(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str:
            payload = {
                "ts": _time.strftime("%Y-%m-%dT%H:%M:%S", _time.localtime(record.created)),
                "level": record.levelname,
                "logger": record.name,
                "msg": record.getMessage(),
            }
            if record.exc_info:
                payload["exc"] = self.formatException(record.exc_info)
            return _json.dumps(payload, ensure_ascii=False)

    formatter = _JsonFormatter()
    for name in ("app", "app.core", "ad_agent"):
        target = logging.getLogger(name)
        if not target.handlers:
            target.addHandler(logging.StreamHandler())
        for handler in target.handlers:
            handler.setFormatter(formatter)


_configure_json_logging()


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
    "/corrections",
    "/notices",
}


_RATE_LIMIT_PREFIXES = (
    "/tasks",
    "/auth/users",
    "/skills",
    "/knowledge",
    "/data/",
    "/demo-data",
    "/mcp/",
)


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


_PUBLIC_PATHS = {
    "/health",
    "/auth/config",
    "/auth/captcha",
    "/auth/login",
    "/auth/register",
    # MCP 网关健康探测（只暴露启停状态，不带任何数据）
    "/mcp/gateway/health",
}


_PUBLIC_PREFIXES = (
    "/assets/",
    "/static/",
    "/share/",
    "/im/webhook/",
    # MCP 协议端点自带网关 Key 鉴权（ASGI 层校验），外部 AI 会话无登录态
    "/mcp/report/",
)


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
    # 强制改密：带弱口令/重置标记的账号在改密前只放行认证与公开路径，
    # 其余业务接口一律 403（AUTH_FORCE_PASSWORD_CHANGE=false 退回仅提醒的旧行为）
    if (
        getattr(user, "must_change_password", False)
        and settings.auth_force_password_change
        and not path.startswith("/auth/")
        and path not in _PUBLIC_PATHS
    ):
        return JSONResponse(
            status_code=403,
            content={
                "detail": "当前账号使用初始/弱口令，请先在「账号 → 修改密码」完成改密后再使用",
                "code": "must_change_password",
            },
        )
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
app.add_middleware(
    GZipMiddleware,
    minimum_size=1024,
    compresslevel=5,
    exclude_content_types=("text/event-stream",),
)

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


def _public_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"

# ---------------------------------------------------------------- 域路由装配（按领域拆分，路径与行为与拆分前一致）
from app.gateway import router as mcp_gateway_router  # noqa: E402

app.include_router(mcp_gateway_router.router)
app.mount("/mcp/report", mcp_gateway_router.mcp_endpoint_app())

from app.routers import (  # noqa: E402
    analytics as analytics_router,
)
from app.routers import (
    auth as auth_router,
)
from app.routers import (
    bilibili as bilibili_router,
)
from app.routers import (
    chat as chat_router,
)
from app.routers import (
    corrections as corrections_router,
)
from app.routers import (
    eval as eval_router,
)
from app.routers import (
    feedback as feedback_router,
)
from app.routers import (
    files_data as files_data_router,
)
from app.routers import (
    knowledge as knowledge_router,
)
from app.routers import (
    memory as memory_router,
)
from app.routers import (
    notices as notices_router,
)
from app.routers import (
    ops as ops_router,
)
from app.routers import (
    playbooks as playbooks_router,
)
from app.routers import (
    public as public_router,
)
from app.routers import (
    sessions as sessions_router,
)
from app.routers import (
    settings as settings_router,
)
from app.routers import (
    tasks as tasks_router,
)

app.include_router(chat_router.router)
app.include_router(feedback_router.router)
app.include_router(files_data_router.router)
app.include_router(notices_router.router)
app.include_router(sessions_router.router)
app.include_router(public_router.router)
app.include_router(tasks_router.router)
app.include_router(auth_router.router)
app.include_router(bilibili_router.router)
app.include_router(knowledge_router.router)
app.include_router(settings_router.router)
app.include_router(memory_router.router)
app.include_router(corrections_router.router)
app.include_router(analytics_router.router)
app.include_router(eval_router.router)
app.include_router(playbooks_router.router)
app.include_router(ops_router.router)

# ---------------------------------------------------------------- 兼容旧引用（测试 / 脚本按 app.main 导入符号）
from app.routers.analytics import (  # noqa: E402,F401
    automation_overview,
    dashboard_summary,
    metrics,
    search_global,
    targets_overview,
)
from app.routers.auth import (  # noqa: E402,F401
    LoginRequest,
    PasswordChangeRequest,
    RegisterRequest,
    UserCreateRequest,
    UserUpdateRequest,
    auth_change_password,
    auth_login,
    auth_register,
)
from app.routers.chat import (  # noqa: E402,F401
    ChatRequest,
    ReportRequest,
    chat,
    chat_stream,
    compact_context,
    export_result,
    report,
)
from app.routers.eval import (  # noqa: E402,F401
    eval_case_list,
    eval_summary,
)
from app.routers.feedback import (  # noqa: E402,F401
    SuggestionActionRequest,
    list_suggestion_actions,
    submit_suggestion_action,
)
from app.routers.files_data import (  # noqa: E402,F401
    get_file_detail,
    import_data,
    parse_file,
    preview_import_data,
    promote_file,
)
from app.routers.knowledge import (  # noqa: E402,F401
    approve_pending_knowledge,
    delete_auto_knowledge,
    read_pending_knowledge,
    reject_pending_knowledge,
    set_knowledge_enabled,
)
from app.routers.memory import (  # noqa: E402,F401
    clear_memory,
    create_memory,
    list_memory,
    remove_memory,
)
from app.routers.notices import (  # noqa: E402,F401
    clear_notices,
    create_notice,
    list_notices,
    notice_action,
)
from app.routers.ops import (  # noqa: E402,F401
    audit_export,
)
from app.routers.playbooks import (  # noqa: E402,F401
    create_playbook_route,
    read_playbooks,
)
from app.routers.sessions import (  # noqa: E402,F401
    TurnDeleteRequest,
    delete_session_turns,
    session_turns,
)
from app.routers.settings import (  # noqa: E402,F401
    ModelKeyUpdate,
    ModelListRequest,
    ModelProfileUpdate,
    SettingsTestRequest,
    SettingsUpdate,
    WebSearchKeyUpdate,
    _settings_payload,
    read_settings,
    save_model_api_key,
    save_web_search_api_key,
    test_settings,
    write_settings,
)
from app.routers.tasks import (  # noqa: E402,F401
    ScheduledTaskPayload,
    TaskRunPayload,
    TaskRunRequest,
    create_task,
    empty_task_trash,
    purge_task,
    read_tasks,
    restore_task,
)
