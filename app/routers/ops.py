"""运维域路由：用量 / 运营看板 / 备份 / 审计 / Prometheus 指标。。

从 main.py 按领域拆分（行为不变）；核心逻辑在 app/core 模块。
"""

from __future__ import annotations

import secrets
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api_common import (
    bearer_token as _bearer_token,
)
from app.api_common import (
    org_scope_ids as _org_scope_ids,
)
from app.api_common import (
    settings as _settings,
)
from app.core import auth as auth_store
from app.core.api_auth import (
    _require_local_without_token,
    current_user,
    require_admin,
    require_api_token,
    require_settings_token,
)

router = APIRouter()


@router.get("/usage/summary")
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
    if _settings().auth_enabled and not auth_store.is_super_admin(user.role):
        scope_user_id = user.id
    return usage_stats.summary(days, user_id=scope_user_id)


@router.get("/admin/ops/overview", dependencies=[Depends(require_api_token)])
def admin_ops_overview(
    days: int = Query(default=7, ge=1, le=90),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """管理员运营看板：近 N 天按用户/模型聚合积分消耗、Token、活跃会话与点踩率。

    超管看全站；普通管理员按所属组织账号范围统计；普通用户返回 403。
    """
    from app.core import ops as ops_store

    if _settings().auth_enabled and not auth_store.is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="该操作仅管理员可用")
    allowed: set[str] | None = None
    if _settings().auth_enabled and not auth_store.is_super_admin(user.role):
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


@router.get("/admin/backup/status", dependencies=[Depends(require_api_token)])
def admin_backup_status(_: auth_store.User = Depends(require_admin)) -> dict[str, Any]:
    """管理员查看数据库备份状态、最近校验与恢复演练记录。"""
    from app.core import backup_status

    return backup_status.status()


@router.post("/admin/backup/verify", dependencies=[Depends(require_api_token)])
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


@router.post("/admin/backup/drills", dependencies=[Depends(require_api_token)])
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


@router.get("/audit", dependencies=[Depends(require_settings_token)])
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


@router.get("/audit/export", dependencies=[Depends(require_settings_token)])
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


@router.get("/prometheus/metrics")
def prometheus_metrics(request: Request) -> Response:
    """Prometheus 抓取端点（业务 /metrics 已被指标口径占用，故用此路径）。

    登录体系开启时由 auth_guard 校验登录；单机模式（登录关闭）下若未开启
    METRICS_PUBLIC，则必须携带 API_TOKEN / SETTINGS_TOKEN（或仅本机访问），
    避免配置了访问令牌仍被同网段匿名抓取。
    """
    settings = _settings()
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
