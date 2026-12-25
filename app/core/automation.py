"""自动化与告警统一入口（M06）。

把分散在各处的自动化配置收敛到一处管理：
- 定时任务（scheduler）：用户自定义的定时问数任务；
- 定时简报（report_digest）：内置模板（日报 / 周报），不再只是看板里的一个弹窗；
- 目标风险（targets.maybe_run_daily）；
- 指标巡检（metric_alerts）：规则列表 + 最近巡检。

每个自动化项统一输出 {key, name, category, enabled, schedule, last_run_at,
last_status, last_summary, run_url, manage_route, route}，前端「自动化与告警」
页面按业务域分组展示，并支持立即执行 / 跳转管理。
"""

from __future__ import annotations

from typing import Any

from app.core import (
    data_alerts,
    metric_alerts,
    report_digest,
    scheduler,
    targets,
)

# 看板定时简报收敛为定时任务的一种内置模板：模板清单给前端「从模板新建任务」用
BUILTIN_TEMPLATES: list[dict[str, Any]] = [
    {
        "key": "digest_daily",
        "name": "昨日投放日报",
        "category": "digest",
        "question": "生成昨日投放日报",
        "frequency": "daily",
        "time": "09:00",
        "description": "按最新数据日生成日报并推送（核心指标、渠道表现、目标达成、异常）",
    },
    {
        "key": "digest_weekly",
        "name": "周度投放周报",
        "category": "digest",
        "question": "生成本周投放周报（近 7 天各渠道消耗、线索成本与投产比对比）",
        "frequency": "weekly",
        "time": "09:00",
        "weekday": 0,
        "description": "每周一生成上周投放周报并推送",
    },
    {
        "key": "metric_patrol",
        "name": "指标异常巡检",
        "category": "alert",
        "question": "最近 7 天有没有线索成本异常的计划",
        "frequency": "daily",
        "time": "08:30",
        "description": "按巡检规则扫描 ad_stat，超阈值写通知",
    },
]


def _task_summary(task: dict[str, Any]) -> dict[str, Any]:
    """把调度任务压成统一自动化条目。"""
    last_status = str(task.get("last_status") or "")
    status = "ok" if last_status == "success" else "failed" if last_status == "failed" else "idle"
    return {
        "key": f"task:{task.get('id', '')}",
        "name": str(task.get("name") or "未命名任务"),
        "category": "task",
        "enabled": bool(task.get("enabled")),
        "schedule": _schedule_text(task),
        "last_run_at": str(task.get("last_run_at") or ""),
        "last_status": status,
        "last_summary": str(task.get("last_error") or task.get("last_report") or "")[:160],
        "manage_route": "/tasks",
        "run_url": f"/tasks?highlight={task.get('id', '')}",
        "task_id": str(task.get("id") or ""),
    }


def _schedule_text(task: dict[str, Any]) -> str:
    frequency = str(task.get("frequency") or "daily")
    weekday = int(task.get("weekday") or 0)
    time_text = str(task.get("time") or "09:00")
    if frequency == "weekdays":
        return f"工作日 {time_text}"
    if frequency == "weekly":
        names = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
        return f"每{names[weekday % 7]} {time_text}"
    return f"每天 {time_text}"


def _digest_entry() -> dict[str, Any]:
    """定时简报作为内置自动化项（模板来自 BUILTIN_TEMPLATES）。"""
    overview = report_digest.overview()
    sub = overview.get("subscription") or {}
    last = overview.get("last_result") or {}
    enabled = bool(sub.get("enabled"))
    frequency = str(sub.get("frequency") or "daily")
    time_text = str(sub.get("time") or "09:00")
    schedule = f"{'每天' if frequency == 'daily' else '每周一'} {time_text}"
    last_status = "ok" if last.get("ok") else "failed" if last else "idle"
    return {
        "key": "digest",
        "name": "定时投放简报",
        "category": "digest",
        "enabled": enabled,
        "schedule": schedule,
        "last_run_at": str(last.get("sent_at") or overview.get("last_sent_date") or ""),
        "last_status": last_status,
        "last_summary": str(last.get("title") or last.get("detail") or "")[:160],
        "manage_route": "/dashboard",
        "run_url": "/dashboard?digest=1",
        "templates": BUILTIN_TEMPLATES,
    }


def _metric_alerts_entry() -> dict[str, Any]:
    overview = metric_alerts.overview()
    last = overview.get("last_result") or {}
    rules = overview.get("rules") or []
    enabled_count = sum(1 for rule in rules if rule.get("enabled"))
    last_status = "failed" if last.get("error") else "ok" if last else "idle"
    last_summary = "尚未巡检"
    if last:
        if last.get("error"):
            last_summary = f"巡检异常：{str(last.get('error'))[:80]}"
        else:
            breach_count = len(last.get("breaches") or [])
            last_summary = f"发现 {breach_count} 项指标超标" if breach_count else "未发现指标超标"
    return {
        "key": "metric_alerts",
        "name": "指标异常巡检",
        "category": "alert",
        "enabled": enabled_count > 0,
        "schedule": "每日自动巡检",
        "last_run_at": str(last.get("checked_at") or ""),
        "last_status": last_status,
        "last_summary": last_summary,
        "manage_route": "/settings/ai-data?tab=datasource&section=alerts",
        "run_url": "/automation?tab=alerts",
        "rule_count": len(rules),
        "enabled_rule_count": enabled_count,
    }


def _target_risk_entry() -> dict[str, Any]:
    overview = targets.overview()
    enabled_targets = [item for item in (overview.get("targets") or []) if item.get("enabled")]
    return {
        "key": "target_risk",
        "name": "目标达成风险",
        "category": "alert",
        "enabled": len(enabled_targets) > 0,
        "schedule": "周期尾声每日检查",
        "last_run_at": "",
        "last_status": "idle",
        "last_summary": f"{len(enabled_targets)} 个启用中目标",
        "manage_route": "/dashboard",
        "run_url": "/dashboard",
    }


def _data_quality_entry() -> dict[str, Any]:
    state = data_alerts._load_state()  # noqa: SLF001 - 统一自动化入口读取最近状态
    last_checked = str(state.get("checked_at") or "")
    return {
        "key": "data_quality",
        "name": "数据质量告警",
        "category": "alert",
        "enabled": True,
        "schedule": "每日检查（新鲜度 / 空表 / 行数突变）",
        "last_run_at": last_checked,
        "last_status": "ok" if last_checked else "idle",
        "last_summary": "检查核心表新鲜度与行数突变",
        "manage_route": "/settings/ai-data?tab=datasource&section=connect",
        "run_url": "/automation?tab=alerts",
    }


def _revisit_entry() -> dict[str, Any]:
    return {
        "key": "suggestion_revisit",
        "name": "建议回访",
        "category": "task",
        "enabled": True,
        "schedule": "每日检查（采纳建议 3 / 7 天回访）",
        "last_run_at": "",
        "last_status": "idle",
        "last_summary": "到期重算建议目标指标并回填前后变化",
        "manage_route": "/settings/conversations?tab=feedback",
        "run_url": "/settings/conversations?tab=feedback",
    }


def overview(owner_id: str | None = None) -> dict[str, Any]:
    """统一自动化与告警总览：定时任务 + 各类巡检与提醒 + 内置模板。"""
    tasks = scheduler.list_tasks(owner_id)
    items: list[dict[str, Any]] = [_task_summary(task) for task in tasks]
    items.extend(
        [
            _digest_entry(),
            _metric_alerts_entry(),
            _target_risk_entry(),
            _data_quality_entry(),
            _revisit_entry(),
        ]
    )
    # 分组：定时任务 / 简报 / 告警与巡检
    groups = [
        {"key": "tasks", "label": "定时任务", "items": [item for item in items if item["category"] == "task" and item["key"].startswith("task:")]},
        {"key": "digest", "label": "简报", "items": [item for item in items if item["category"] == "digest"]},
        {"key": "alerts", "label": "告警与巡检", "items": [item for item in items if item["category"] == "alert"]},
        {"key": "builtin", "label": "其他自动任务", "items": [item for item in items if item["category"] == "task" and not item["key"].startswith("task:")]},
    ]
    return {
        "ok": True,
        "items": items,
        "groups": groups,
        "templates": BUILTIN_TEMPLATES,
    }


def run_now(key: str, owner_id: str | None = None) -> dict[str, Any]:
    """从统一页面立即执行某项自动化（仅支持可由接口触发的几类）。"""
    clean = str(key or "").strip()[:64]
    if clean.startswith("task:"):
        task_id = clean.split(":", 1)[1]
        task = scheduler.get_task(task_id, owner_id=owner_id)
        if task is None:
            return {"ok": False, "reason": "任务不存在或无权操作"}
        result = scheduler.execute_task(task_id, "manual")
        return {"ok": bool(result), "item": result}
    if clean == "digest":
        return report_digest.run_digest()
    if clean == "metric_alerts":
        return metric_alerts.run_check(force=True, notify=True)
    if clean == "data_quality":
        return data_alerts.run_check(force=True, notify=True)
    return {"ok": False, "reason": "该自动化项暂不支持手动执行"}
