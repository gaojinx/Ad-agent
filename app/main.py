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
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from app import __version__
from app.config import (
    active_context_window,
    active_model_profile,
    get_settings,
    model_profiles,
    update_runtime_settings,
)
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
)
from app.core.attachments import MAX_FILE_BYTES, AttachmentError, parse_upload
from app.core.data_import import DataImportError
from app.core.graph import public_response, run_agent, stream_agent
from app.core.llm import llm_client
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
    scheduler.start()
    try:
        yield
    finally:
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


_RATE_LIMIT_PATHS = {"/chat", "/chat/stream", "/files/parse", "/report", "/export", "/feedback"}


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    settings = get_settings()
    limit = int(settings.rate_limit_per_min)
    if limit > 0 and request.method == "POST" and request.url.path in _RATE_LIMIT_PATHS:
        forwarded = request.headers.get("x-real-ip") or (
            request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        )
        client = forwarded or (request.client.host if request.client else "-")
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


# CORS 最后注册（Starlette 后注册的中间件在外层），保证 429 也带跨域头
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatReference(BaseModel):
    """输入框显式引用的上下文项，仅用于提示词，不参与 SQL 拼接。"""

    type: Literal["skill", "metric", "table", "knowledge", "task"]
    label: str = Field(..., min_length=1, max_length=32)
    value: str = Field(..., min_length=1, max_length=64)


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


class ModelProfileUpdate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    base_url: str = Field(..., max_length=255)
    model: str = Field(..., max_length=128)
    api_key: str | None = Field(default=None, max_length=255, description="留空表示不修改")
    timeout_sec: int = Field(default=60, ge=5, le=300)
    context_window: int = Field(default=128000, ge=2048, le=2000000)


class SettingsUpdate(BaseModel):
    llm_base_url: str | None = Field(default=None, max_length=255)
    llm_api_key: str | None = Field(default=None, max_length=255)
    llm_model: str | None = Field(default=None, max_length=128)
    llm_timeout_sec: int | None = Field(default=None, ge=5, le=300)
    llm_models: list[ModelProfileUpdate] | None = Field(default=None, max_length=20)
    llm_active_model: str | None = Field(default=None, max_length=64)
    vision_model: str | None = Field(default=None, max_length=128)
    sql_timeout_sec: int | None = Field(default=None, ge=1, le=120)
    sql_max_rows: int | None = Field(default=None, ge=1, le=5000)
    mysql_host: str | None = Field(default=None, max_length=255)
    mysql_port: int | None = Field(default=None, ge=1, le=65535)
    mysql_db: str | None = Field(default=None, max_length=64)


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


LLM_KEYS = (
    "llm_base_url",
    "llm_api_key",
    "llm_model",
    "llm_timeout_sec",
    "llm_models",
    "llm_active_model",
)
MYSQL_KEYS = ("mysql_host", "mysql_port", "mysql_db")


def require_settings_token(
    x_settings_token: Annotated[str | None, Header()] = None,
) -> None:
    """SETTINGS_TOKEN 非空时校验 X-Settings-Token 请求头；留空表示关闭鉴权。"""
    expected = get_settings().settings_token
    if expected and not secrets.compare_digest(x_settings_token or "", expected):
        raise HTTPException(status_code=401, detail="设置访问令牌缺失或不正确")


def require_api_token(
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    """API_TOKEN 非空时校验 Bearer Token；留空表示关闭鉴权。"""
    expected = get_settings().api_token
    if not expected:
        return
    scheme, _, provided = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not secrets.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="访问令牌缺失或不正确")


def _mask_secret(secret: str) -> str:
    if not secret:
        return ""
    if len(secret) <= 8:
        return "*" * len(secret)
    return f"{secret[:4]}****{secret[-4:]}"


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
        "llm_context_window": active_context_window(settings),
        "vision_model": settings.vision_model,
        "vision_configured": bool(
            settings.vision_model
            and (settings.vision_base_url or settings.llm_base_url)
            and (settings.vision_api_key or settings.llm_api_key)
        ),
        "sql_timeout_sec": settings.sql_timeout_sec,
        "sql_max_rows": settings.sql_max_rows,
        "mysql_host": settings.mysql_host,
        "mysql_port": settings.mysql_port,
        "mysql_db": settings.mysql_db,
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


@app.get("/health")
def health() -> dict[str, Any]:
    settings = get_settings()
    db_ok, db_message = db.ping()
    vision_ready = bool(
        settings.vision_model
        and (settings.vision_base_url or settings.llm_base_url)
        and (settings.vision_api_key or settings.llm_api_key)
    )
    security_warnings: list[str] = []
    if not settings.api_token:
        security_warnings.append("API_TOKEN 未配置：/chat、/files/parse 等业务接口无鉴权")
    if not settings.settings_token:
        security_warnings.append("SETTINGS_TOKEN 未配置：设置接口无鉴权")
    if "*" in [item.strip() for item in settings.cors_origins.split(",")]:
        security_warnings.append("CORS allow_origins=*：公网演示前请收紧来源")
    if settings.rate_limit_per_min <= 0:
        security_warnings.append("RATE_LIMIT_PER_MIN=0：接口未限流")
    try:
        data_health = freshness.check()
    except Exception as exc:  # noqa: BLE001 - 健康检查不应因新鲜度查询失败而 500
        data_health = {"ok": False, "latest": "", "lag_days": None, "message": str(exc)}
    return {
        "status": "ok" if db_ok else "degraded",
        "version": __version__,
        "database": {"ok": db_ok, "message": db_message},
        "llm": {"configured": settings.llm_configured, "model": settings.llm_model},
        "vision": {"configured": vision_ready, "model": settings.vision_model},
        "embedding": {"enabled": settings.embedding_enabled, "status": meta_store.embedder.status},
        "data": data_health,
        "security": {"warnings": security_warnings},
    }


@app.get("/metrics")
def metrics() -> dict[str, Any]:
    return {
        "metrics": meta_store.load_metrics_config(),
        "tables": meta_store.load_tables_config(),
    }


@app.get("/dashboard/summary")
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


@app.get("/eval/summary")
def eval_summary() -> dict[str, Any]:
    """评估报告：Markdown 报告 + 结构化指标 + 最新运行记录。"""
    try:
        return eval_report.load_summary()
    except Exception as exc:  # pragma: no cover - 兜底
        raise HTTPException(status_code=500, detail=f"评估报告读取失败：{exc}") from exc


@app.get("/skills")
def read_skills() -> dict[str, Any]:
    """技能注册表：标题、关键词、优先级、启停状态与指引正文。"""
    return {"items": list_skills()}


@app.get("/knowledge")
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


@app.put("/settings", dependencies=[Depends(require_settings_token)])
def write_settings(payload: SettingsUpdate) -> dict[str, Any]:
    values = payload.model_dump(exclude_none=True)
    api_key = values.get("llm_api_key")
    if isinstance(api_key, str) and not api_key.strip():
        values.pop("llm_api_key", None)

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
    elif active is not None:
        values["llm_active_model"] = active

    if values:
        update_runtime_settings(values)
        if any(key in values for key in LLM_KEYS):
            llm_client.reset()
        if any(key in values for key in MYSQL_KEYS):
            db.reset_engines()
    return _settings_payload()


@app.post("/settings/test", dependencies=[Depends(require_settings_token)])
def test_settings() -> dict[str, Any]:
    """用当前配置发送一次最小 LLM 请求，验证连通性。"""
    settings = get_settings()
    model = settings.llm_model
    if not settings.llm_configured:
        return {"ok": False, "latency_ms": 0, "model": model, "error": "尚未配置 API Key"}

    started = time.perf_counter()
    try:
        llm_client.chat("你是连通性测试助手。", "收到请只回复：ok", max_tokens=256)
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
        "message": message,
    }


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
def chat(request: ChatRequest) -> dict[str, Any]:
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

    def producer(_session):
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
            )
        except ValueError as exc:
            yield {"type": "error", "message": str(exc)}

    try:
        session = stream_registry.get_or_start(stream_id, fingerprint, producer)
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
def submit_feedback(payload: FeedbackRequest) -> dict[str, Any]:
    """记录回答反馈：好评建议回流为生成正例，点踩回流为负例。"""
    suggestions = feedback.extract_suggestions(payload.report)
    ok = feedback.save_feedback(
        request_id=payload.request_id,
        question=payload.question,
        answer=payload.report,
        suggestions=suggestions,
        rating=payload.rating,
        reason=payload.reason,
    )
    return {"ok": ok, "recorded_suggestions": len(suggestions)}


@app.get("/feedback/stats", dependencies=[Depends(require_api_token)])
def feedback_stats() -> dict[str, Any]:
    """反馈规模统计（好/差评条数与回流状态）。"""
    return feedback.stats()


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

    return record


@app.post("/data/import", dependencies=[Depends(require_settings_token)])
def import_data(
    file: UploadFile = File(...),
    table_name: str = Form(default=""),
    display_name: str = Form(default=""),
) -> dict[str, Any]:
    """导入真实数据：Excel/CSV → 建表（imp_ 前缀）→ 登记动态白名单并注入元信息。"""
    content = file.file.read(MAX_FILE_BYTES + 1)
    try:
        record = data_import.import_table(
            file.filename or "data.csv",
            content,
            table_name=table_name.strip(),
            display_name=display_name.strip(),
        )
    except DataImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    logger.info(
        "data import ok table=%s rows=%s file=%s",
        record["table_name"], record["row_count"], file.filename,
    )
    return record


@app.get("/data/tables", dependencies=[Depends(require_settings_token)])
def data_tables() -> dict[str, Any]:
    """已导入表列表（动态白名单来源）。"""
    return {"items": data_import.list_imported()}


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


@app.get("/sessions", dependencies=[Depends(require_api_token)])
def list_sessions(limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    """会话列表（chat_session 表，按最近活跃排序）。"""
    try:
        return {"items": context_store.list_sessions(limit)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"会话列表读取失败：{exc}") from exc


@app.get("/sessions/search", dependencies=[Depends(require_api_token)])
def search_sessions(q: str = Query(default="", max_length=100), limit: int = Query(default=50, ge=1, le=100)) -> dict[str, Any]:
    """跨会话搜索历史问题/回答（chat_turn LIKE 匹配）。"""
    keyword = q.strip()
    if not keyword:
        return {"items": []}
    try:
        return {"items": context_store.search_turns(keyword, limit)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"会话搜索失败：{exc}") from exc


@app.get("/sessions/{session_id}/turns", dependencies=[Depends(require_api_token)])
def session_turns(session_id: str, limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    """单个会话的轮次记录（数据库为准，用于前端恢复历史）。"""
    try:
        turns = context_store.load_turns(session_id, limit)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"会话记录读取失败：{exc}") from exc
    if turns is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"session_id": session_id, "turns": turns}


def _task_payload(task: dict[str, Any]) -> dict[str, Any]:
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
        "script": task.get("script"),
        "script_status": task.get("script_status", ""),
        "script_error": task.get("script_error", ""),
        "deleted_at": task.get("deleted_at", ""),
    }


class TaskModePayload(BaseModel):
    mode: Literal["smart", "script"]


@app.get("/tasks", dependencies=[Depends(require_settings_token)])
def read_tasks() -> dict[str, Any]:
    return {"items": [_task_payload(item) for item in scheduler.list_tasks()]}


@app.post("/tasks", dependencies=[Depends(require_settings_token)])
def create_task(payload: ScheduledTaskPayload) -> dict[str, Any]:
    return _task_payload(scheduler.upsert_task(payload.model_dump()))


@app.put("/tasks/{task_id}", dependencies=[Depends(require_settings_token)])
def update_task(task_id: str, payload: ScheduledTaskPayload) -> dict[str, Any]:
    if scheduler.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return _task_payload(scheduler.upsert_task(payload.model_dump(), task_id=task_id))


@app.post("/tasks/{task_id}/script", dependencies=[Depends(require_settings_token)])
def create_task_script(task_id: str) -> dict[str, Any]:
    """把任务最近一次成功 SQL 固化成脚本草稿；不会自动切换执行通道。"""
    try:
        return _task_payload(scheduler.build_task_script(task_id))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.put("/tasks/{task_id}/mode", dependencies=[Depends(require_settings_token)])
def update_task_mode(task_id: str, payload: TaskModePayload) -> dict[str, Any]:
    """人工确认后切换智能 / 脚本通道。"""
    try:
        return _task_payload(scheduler.set_task_mode(task_id, payload.mode))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/tasks/trash", dependencies=[Depends(require_settings_token)])
def read_task_trash() -> dict[str, Any]:
    return {"items": [_task_payload(item) for item in scheduler.list_trashed_tasks()]}


@app.post("/tasks/trash/{task_id}/restore", dependencies=[Depends(require_settings_token)])
def restore_task(task_id: str) -> dict[str, Any]:
    task = scheduler.restore_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="回收站中没有该任务")
    return _task_payload(task)


@app.delete("/tasks/trash", dependencies=[Depends(require_settings_token)])
def empty_task_trash() -> dict[str, Any]:
    return {"ok": True, "removed": scheduler.empty_trash()}


@app.delete("/tasks/trash/{task_id}", dependencies=[Depends(require_settings_token)])
def purge_task(task_id: str) -> dict[str, Any]:
    if not scheduler.purge_task(task_id):
        raise HTTPException(status_code=404, detail="回收站中没有该任务")
    return {"ok": True}


@app.delete("/tasks/{task_id}", dependencies=[Depends(require_settings_token)])
def remove_task(task_id: str) -> dict[str, Any]:
    """删除任务：移入回收站保留 30 天，期间可恢复。"""
    if not scheduler.delete_task(task_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"ok": True}


@app.post("/tasks/{task_id}/run", dependencies=[Depends(require_settings_token)])
def run_task_now(task_id: str) -> dict[str, Any]:
    task = scheduler.execute_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return _task_payload(task)


@app.get("/tasks/{task_id}/runs", dependencies=[Depends(require_settings_token)])
def task_runs(
    task_id: str, limit: int = Query(20, ge=1, le=100)
) -> dict[str, Any]:
    """任务执行历史（最近 N 次，含重试次数与错误）。"""
    if scheduler.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"items": scheduler.list_runs(task_id, limit)}
