"""分析域路由：看板 / 目标 / 简报 / 指标巡检 / 自动化入口 / 全局搜索 / 数据质量。。

从 main.py 按领域拆分（行为不变）；核心逻辑在 app/core 模块。
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.api_common import (
    sees_all_tasks as _sees_all_tasks,
)
from app.api_common import (
    settings as _settings,
)
from app.core import auth as auth_store
from app.core import (
    automation,
    dashboard,
    data_alerts,
    global_search,
    meta_store,
    metric_alerts,
    report_digest,
    targets,
)
from app.core.api_auth import (
    current_user,
    require_api_token,
    require_settings_token,
)

logger = logging.getLogger("ad_agent.http")

router = APIRouter()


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


@router.get("/data/quality", dependencies=[Depends(require_api_token)])
def data_quality() -> dict[str, Any]:
    """当前数据质量问题清单（只读，不发通知）。"""
    try:
        issues = data_alerts.collect_issues()
    except Exception as exc:  # noqa: BLE001 - 质量检查失败不返回 500
        return {"issues": [], "error": str(exc)}
    return {"issues": issues, "checked_at": datetime.now().isoformat(timespec="seconds")}


@router.post("/data/quality/check", dependencies=[Depends(require_settings_token)])
def data_quality_check() -> dict[str, Any]:
    """立即执行一次数据质量检查并发送未提醒过的告警（管理员及以上）。"""
    return data_alerts.run_check(force=True, notify=True)


@router.get("/alerts/rules", dependencies=[Depends(require_settings_token)])
def alerts_rules_overview() -> dict[str, Any]:
    """指标巡检规则列表 + 最近一次巡检结果 + 历史记录。"""
    return metric_alerts.overview()


@router.post("/alerts/rules", dependencies=[Depends(require_settings_token)])
def alerts_rule_create(payload: MetricAlertRuleRequest) -> dict[str, Any]:
    """新增一条指标巡检规则。"""
    try:
        rule = metric_alerts.create_rule(payload.model_dump())
    except metric_alerts.MetricAlertError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {**rule, "description": metric_alerts.describe_rule(rule)}


@router.put("/alerts/rules/{rule_id}", dependencies=[Depends(require_settings_token)])
def alerts_rule_update(rule_id: str, payload: MetricAlertRuleRequest) -> dict[str, Any]:
    """更新一条指标巡检规则（支持只改启用状态）。"""
    try:
        rule = metric_alerts.update_rule(rule_id, payload.model_dump())
    except metric_alerts.MetricAlertError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {**rule, "description": metric_alerts.describe_rule(rule)}


@router.delete("/alerts/rules/{rule_id}", dependencies=[Depends(require_settings_token)])
def alerts_rule_delete(rule_id: str) -> dict[str, Any]:
    """删除一条指标巡检规则。"""
    try:
        removed = metric_alerts.delete_rule(rule_id)
    except metric_alerts.MetricAlertError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not removed:
        raise HTTPException(status_code=404, detail="规则不存在或已被删除")
    return {"ok": True, "deleted": rule_id}


@router.post("/alerts/run", dependencies=[Depends(require_settings_token)])
def alerts_run_now() -> dict[str, Any]:
    """立即按当前规则巡检一次（忽略当日已检查标记；已提醒过的同日不重复推送）。"""
    return metric_alerts.run_check(force=True, notify=True)


class AutomationRunRequest(BaseModel):
    """自动化项立即执行请求：key 为 automation.overview 返回的条目 key。"""

    key: str = Field(..., max_length=64)


@router.get("/search/global", dependencies=[Depends(require_api_token)])
def search_global(
    q: str = Query(default="", max_length=64),
    limit: int = Query(default=5, ge=1, le=10),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """全局对象搜索（M12）：定时任务 / 知识条目 / 投放计划。"""
    owner = user.id if not _sees_all_tasks(user) else None
    is_admin = not _settings().auth_enabled or auth_store.is_admin_role(user.role)
    return global_search.search(
        q, owner_id=owner, limit=limit, include_knowledge=is_admin
    )


@router.get("/automation/overview", dependencies=[Depends(require_api_token)])
def automation_overview(
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """自动化与告警统一总览：定时任务 + 简报 + 目标风险 + 指标巡检。"""
    owner = user.id if not _sees_all_tasks(user) else None
    return automation.overview(owner)


@router.post("/automation/run", dependencies=[Depends(require_settings_token)])
def automation_run(payload: AutomationRunRequest) -> dict[str, Any]:
    """从统一入口立即执行某项自动化（管理员及以上，与各原接口权限一致）。"""
    try:
        return automation.run_now(payload.key, owner_id=None)
    except Exception as exc:  # noqa: BLE001 - 执行失败返回原因而不是 500
        logger.exception("automation run failed key=%s", payload.key)
        return {"ok": False, "reason": f"执行失败：{exc}"}


@router.get("/targets", dependencies=[Depends(require_api_token)])
def targets_overview() -> dict[str, Any]:
    """目标列表与可选项（数据看板与目标管理共用）。"""
    return targets.overview()


@router.get("/targets/plans/search", dependencies=[Depends(require_api_token)])
def targets_plan_search(
    q: str = Query(default="", max_length=64),
    limit: int = Query(default=20, ge=1, le=50),
) -> dict[str, Any]:
    """按计划名检索投放计划（M08）：目标配置用对象选择器替代手输计划名。"""
    return {"items": targets.search_plans(q, limit=limit)}


@router.get("/targets/{target_id}/trend", dependencies=[Depends(require_api_token)])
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


@router.post("/targets", dependencies=[Depends(require_settings_token)])
def target_create(payload: TargetRequest) -> dict[str, Any]:
    """新增一个投放目标/预算（管理员及以上）。"""
    try:
        target = targets.create_target(payload.model_dump())
    except targets.TargetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {**target, "description": targets.describe_target(target)}


@router.put("/targets/{target_id}", dependencies=[Depends(require_settings_token)])
def target_update(target_id: str, payload: TargetRequest) -> dict[str, Any]:
    """更新一个投放目标（支持只改启用状态）。"""
    try:
        target = targets.update_target(target_id, payload.model_dump())
    except targets.TargetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {**target, "description": targets.describe_target(target)}


@router.delete("/targets/{target_id}", dependencies=[Depends(require_settings_token)])
def target_delete(target_id: str) -> dict[str, Any]:
    """删除一个投放目标。"""
    try:
        removed = targets.delete_target(target_id)
    except targets.TargetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not removed:
        raise HTTPException(status_code=404, detail="目标不存在或已被删除")
    return {"ok": True, "deleted": target_id}


@router.get("/reports/digest/subscription", dependencies=[Depends(require_api_token)])
def digest_subscription() -> dict[str, Any]:
    """当前投放简报订阅配置、上次发送结果与历史。"""
    return report_digest.overview()


@router.put("/reports/digest/subscription", dependencies=[Depends(require_settings_token)])
def digest_subscription_save(payload: DigestSubscriptionRequest) -> dict[str, Any]:
    """保存投放简报订阅（管理员及以上）：日报/周报、推送时间、周几、启停。"""
    try:
        report_digest.save_subscription(payload.model_dump())
    except report_digest.DigestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return report_digest.overview()


@router.post("/reports/digest/preview", dependencies=[Depends(require_settings_token)])
def digest_preview(frequency: str = Query(default="")) -> dict[str, Any]:
    """按最新数据日生成简报预览（不发送）。"""
    freq = frequency or str(report_digest.get_subscription().get("frequency") or "daily")
    return report_digest.build_digest(freq)


@router.post("/reports/digest/send", dependencies=[Depends(require_settings_token)])
def digest_send(frequency: str = Query(default="")) -> dict[str, Any]:
    """立即发送一次简报：写管理员站内通知，并按通知外发配置推送 webhook。"""
    try:
        return report_digest.run_digest(frequency or None)
    except Exception as exc:  # noqa: BLE001
        logger.exception("report digest send failed")
        raise HTTPException(status_code=503, detail="简报发送失败，请稍后重试") from exc


@router.get("/metrics", dependencies=[Depends(require_api_token)])
def metrics() -> dict[str, Any]:
    return {
        "metrics": meta_store.load_metrics_config(),
        "tables": meta_store.load_tables_config(),
    }


@router.get("/dashboard/summary", dependencies=[Depends(require_api_token)])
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
