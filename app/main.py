"""FastAPI 入口。"""

from __future__ import annotations

import json
import logging
import secrets
import time
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app import __version__
from app.config import (
    active_model_profile,
    get_settings,
    model_profiles,
    update_runtime_settings,
)
from app.core import context as context_store
from app.core import dashboard, db, eval_report, freshness, meta_store, scheduler
from app.core.attachments import MAX_FILE_BYTES, AttachmentError, parse_upload
from app.core.graph import public_response, run_agent, stream_agent
from app.core.llm import llm_client
from app.core.ratelimit import rate_limiter
from app.skills import (
    empty_skill_trash,
    list_skills,
    list_trashed_skills,
    purge_skill,
    reload_skills,
    restore_skill,
    trash_skill,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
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


def _cors_origins() -> list[str]:
    origins = [item.strip() for item in get_settings().cors_origins.split(",") if item.strip()]
    return ["*"] if not origins or "*" in origins else origins


_RATE_LIMIT_PATHS = {"/chat", "/chat/stream", "/files/parse", "/report"}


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


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500, description="自然语言投放问题")
    request_id: str | None = Field(default=None, max_length=64)
    session_id: str | None = Field(default=None, max_length=64, description="多轮会话标识")
    attachment_ids: list[str] | None = Field(
        default=None, max_length=5, description="先调用 /files/parse 获得附件 ID"
    )


class ReportRequest(BaseModel):
    question: str = Field(default="生成昨日投放日报", min_length=1, max_length=500)
    attachment_ids: list[str] | None = Field(default=None, max_length=5)


class ModelProfileUpdate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    base_url: str = Field(..., max_length=255)
    model: str = Field(..., max_length=128)
    api_key: str | None = Field(default=None, max_length=255, description="留空表示不修改")
    timeout_sec: int = Field(default=60, ge=5, le=300)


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
def dashboard_summary(days: int = Query(default=7, ge=7, le=90)) -> dict[str, Any]:
    """数据看板聚合：KPI、每日趋势、渠道、计划与异常。"""
    try:
        return dashboard.build_summary(days)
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
            merged.append(
                {
                    "name": name,
                    "base_url": str(item.get("base_url") or "").strip(),
                    "model": str(item.get("model") or "").strip(),
                    "api_key": key,
                    "timeout_sec": int(item.get("timeout_sec") or 60),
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


@app.post("/chat", dependencies=[Depends(require_api_token)])
def chat(request: ChatRequest) -> dict[str, Any]:
    try:
        result = run_agent(
            request.question,
            request_id=request.request_id,
            session_id=request.session_id,
            attachment_ids=request.attachment_ids,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # pragma: no cover - 兜底
        raise HTTPException(status_code=500, detail=f"Agent 执行失败：{exc}") from exc

    return public_response(result)


@app.post("/chat/stream", dependencies=[Depends(require_api_token)])
def chat_stream(request: ChatRequest) -> StreamingResponse:
    def event_stream():
        try:
            for event in stream_agent(
                request.question,
                request_id=request.request_id,
                session_id=request.session_id,
                attachment_ids=request.attachment_ids,
            ):
                payload = json.dumps(event, ensure_ascii=False, default=str)
                yield f"data: {payload}\n\n"
        except ValueError as exc:
            yield f"data: {json.dumps({'type': 'error', 'message': str(exc)}, ensure_ascii=False)}\n\n"
        except Exception as exc:  # pragma: no cover - 兜底
            message = json.dumps(
                {"type": "error", "message": f"Agent 执行失败：{exc}"}, ensure_ascii=False
            )
            yield f"data: {message}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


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


@app.post("/files/parse", dependencies=[Depends(require_api_token)])
def parse_file(file: UploadFile = File(...)) -> dict[str, Any]:
    """解析前端上传的文件或图片，返回文本/表格预览并缓存 30 分钟。"""
    content = file.file.read(MAX_FILE_BYTES + 1)
    try:
        record = parse_upload(
            file.filename or "unnamed",
            content,
            file.content_type or "",
        )
    except AttachmentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return record


@app.get("/sessions", dependencies=[Depends(require_api_token)])
def list_sessions(limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    """会话列表（chat_session 表，按最近活跃排序）。"""
    try:
        return {"items": context_store.list_sessions(limit)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"会话列表读取失败：{exc}") from exc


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
        "name": task.get("name", ""),
        "question": task.get("question", ""),
        "frequency": task.get("frequency", "daily"),
        "time": task.get("time", "09:00"),
        "enabled": bool(task.get("enabled")),
        "next_run_at": task.get("next_run_at", ""),
        "last_run_at": task.get("last_run_at", ""),
        "last_status": task.get("last_status", ""),
        "last_error": task.get("last_error", ""),
        "last_report": task.get("last_report", ""),
        "last_latency_ms": int(task.get("last_latency_ms") or 0),
        "deleted_at": task.get("deleted_at", ""),
    }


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
