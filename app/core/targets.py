"""投放目标 / 预算设定与达成率计算。

管理员可为全部投放 / 指定渠道 / 指定计划设定目标（如「本月线索成本 ≤ 80 元」
「本月消耗 ≥ 30000 元」）。数据看板展示当前值、达成率与缺口；
问数与日报提示词自动带上生效中的目标，回答「目标完成多少」时可直接对照。

目标存 MySQL 表 ``metric_target``（数据库不可用时退化为进程内存，接口行为不变）。
"""

from __future__ import annotations

import calendar
import datetime as dt
import json
import logging
import math
import threading
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import text

from app.core import anomalies, db, notices
from app.core.meta_store import load_metrics_config

logger = logging.getLogger("ad_agent.targets")

_TABLE = "metric_target"
_ensured = False
_ensure_lock = threading.Lock()
_MEMORY_LOCK = threading.Lock()
_memory_targets: list[dict[str, Any]] | None = None

_MAX_NAME_LEN = 80
_MAX_SCOPE_LEN = 128
_MAX_NOTE_LEN = 120
_MAX_RANGE_DAYS = 366

METRICS: dict[str, dict[str, str]] = {
    "cpl": {"label": "线索成本", "unit": "元", "default_op": "lte"},
    "roi": {"label": "投产比", "unit": "", "default_op": "gte"},
    "ctr": {"label": "点击率", "unit": "%", "default_op": "gte"},
    "cvr": {"label": "转化率", "unit": "%", "default_op": "gte"},
    "cpm": {"label": "千次曝光成本", "unit": "元", "default_op": "lte"},
    "cost": {"label": "消耗", "unit": "元", "default_op": "gte"},
    "leads": {"label": "线索数", "unit": "条", "default_op": "gte"},
    "conversion": {"label": "转化数", "unit": "个", "default_op": "gte"},
    "revenue": {"label": "成交金额", "unit": "元", "default_op": "gte"},
}
OPS: dict[str, str] = {"lte": "≤", "gte": "≥"}
SCOPES: dict[str, str] = {"all": "全部", "channel": "渠道", "plan": "计划"}
PERIODS: dict[str, str] = {"monthly": "每月", "weekly": "每周", "custom": "自定义区间"}
CHANNEL_LABELS: dict[str, str] = {
    "douyin": "抖音",
    "kuaishou": "快手",
    "xiaohongshu": "小红书",
}
_DIRECT_METRICS = {"cost", "leads", "conversion", "revenue"}
_RATIO_METRICS = {"ctr", "cvr"}


class TargetError(ValueError):
    """目标校验失败（可直接作为 400 响应）。"""


def _rw_engine():
    return db.get_rw_engine()


def _ro_engine():
    return db.get_read_engine()


def reset_memory_for_tests() -> None:
    global _ensured, _memory_targets
    with _MEMORY_LOCK:
        _memory_targets = None
    with _ensure_lock:
        _ensured = False


def _now() -> dt.datetime:
    return dt.datetime.now().replace(microsecond=0)


# ------------------------------------------------------------------ 存储


def ensure_schema() -> bool:
    """懒建目标表；失败时本进程走内存降级。"""
    global _ensured
    if _ensured:
        return True
    with _ensure_lock:
        if _ensured:
            return True
        try:
            with _rw_engine().begin() as conn:
                conn.execute(
                    text(
                        f"CREATE TABLE IF NOT EXISTS {_TABLE} ("
                        "id VARCHAR(32) PRIMARY KEY, "
                        "name VARCHAR(80) NOT NULL, "
                        "metric VARCHAR(16) NOT NULL, "
                        "op VARCHAR(8) NOT NULL, "
                        "target_value DOUBLE NOT NULL, "
                        "scope_type VARCHAR(16) NOT NULL DEFAULT 'all', "
                        "scope_value VARCHAR(128) NOT NULL DEFAULT '', "
                        "period_type VARCHAR(16) NOT NULL DEFAULT 'monthly', "
                        "start_date DATE NULL, "
                        "end_date DATE NULL, "
                        "note VARCHAR(120) NOT NULL DEFAULT '', "
                        "enabled TINYINT NOT NULL DEFAULT 1, "
                        "created_by VARCHAR(64) NOT NULL DEFAULT '', "
                        "created_at DATETIME NOT NULL, "
                        "updated_at DATETIME NOT NULL)"
                    )
                )
            _ensured = True
        except Exception as exc:  # noqa: BLE001 - DB 不可用走内存
            logger.warning("目标表初始化失败，降级为进程内存：%s", exc)
        return _ensured


def _date_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()[:10]
    raw = str(value).strip()
    return raw[:10] if raw else None


def _row_to_target(row: Any) -> dict[str, Any]:
    mapping = row._mapping if hasattr(row, "_mapping") else row
    return {
        "id": str(mapping.get("id") or ""),
        "name": str(mapping.get("name") or ""),
        "metric": str(mapping.get("metric") or ""),
        "op": str(mapping.get("op") or "lte"),
        "target_value": float(mapping.get("target_value") or 0),
        "scope_type": str(mapping.get("scope_type") or "all"),
        "scope_value": str(mapping.get("scope_value") or ""),
        "period_type": str(mapping.get("period_type") or "monthly"),
        "start_date": _date_text(mapping.get("start_date")),
        "end_date": _date_text(mapping.get("end_date")),
        "note": str(mapping.get("note") or ""),
        "enabled": bool(mapping.get("enabled")),
        "created_by": str(mapping.get("created_by") or ""),
        "created_at": str(mapping.get("created_at") or ""),
        "updated_at": str(mapping.get("updated_at") or ""),
    }


def _fmt(metric: str, value: float | None, metrics_cfg: dict[str, Any] | None = None) -> str:
    return anomalies.format_metric_value(metric, value, metrics_cfg)


def _scope_label(scope_type: str, scope_value: str) -> str:
    if scope_type == "channel":
        return f"渠道：{CHANNEL_LABELS.get(scope_value, scope_value)}"
    if scope_type == "plan":
        return f"计划：{scope_value}"
    return "全部"


def _auto_name(metric: str, op: str, target_value: float, scope_type: str, scope_value: str) -> str:
    label = METRICS[metric]["label"]
    text_value = _fmt(metric, target_value, None)
    prefix = "" if scope_type == "all" else f"{scope_value} · "
    return f"{prefix}{label}目标 {OPS.get(op, op)} {text_value}"[:_MAX_NAME_LEN]


def _parse_iso_date(value: Any, label: str) -> str | None:
    if value is None or not str(value).strip():
        return None
    raw = str(value).strip()[:10]
    try:
        return dt.date.fromisoformat(raw).isoformat()
    except ValueError as exc:
        raise TargetError(f"{label}格式应为 YYYY-MM-DD") from exc


def _clean_payload(payload: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    merged: dict[str, Any] = dict(base or {})
    merged.update({key: value for key, value in (payload or {}).items() if value is not None})

    metric = str(merged.get("metric") or "").strip().lower()
    if metric not in METRICS:
        raise TargetError(f"不支持的指标：{metric or '（空）'}")
    default_op = METRICS[metric]["default_op"]
    op = str(merged.get("op") or default_op).strip().lower()
    if op not in OPS:
        raise TargetError(f"不支持的比较方式：{op}")
    target_value = anomalies.to_float(merged.get("target_value"))
    if target_value is None or not math.isfinite(target_value) or target_value <= 0:
        raise TargetError("目标值必须是大于 0 的数字")
    if metric in _RATIO_METRICS and target_value > 1.5:
        raise TargetError("点击率/转化率目标请填小数（如 0.02 表示 2%）")

    scope_type = str(merged.get("scope_type") or "all").strip().lower()
    if scope_type not in SCOPES:
        raise TargetError(f"不支持的对象范围：{scope_type}")
    scope_value = str(merged.get("scope_value") or "").strip()
    if scope_type == "all":
        scope_value = ""
    elif not scope_value:
        label = "渠道" if scope_type == "channel" else "计划名称"
        raise TargetError(f"请填写要设定目标的{label}")
    elif len(scope_value) > _MAX_SCOPE_LEN:
        raise TargetError(f"对象名称过长（最多 {_MAX_SCOPE_LEN} 个字符）")
    if scope_type == "channel":
        scope_value = scope_value.lower()
    elif scope_type == "plan":
        # M08：统一校验对象存在性——计划目标必须对应 ad_plan 中的计划，失败给可读提示
        exists = _plan_exists(scope_value)
        if exists is False:
            raise TargetError(f"投放计划「{scope_value}」不存在，请从计划列表中选择")

    period_type = str(merged.get("period_type") or "monthly").strip().lower()
    if period_type not in PERIODS:
        raise TargetError(f"不支持的目标周期：{period_type}")
    start_date = _parse_iso_date(merged.get("start_date"), "开始日期")
    end_date = _parse_iso_date(merged.get("end_date"), "结束日期")
    if period_type == "custom":
        if not start_date or not end_date:
            raise TargetError("自定义区间需要同时填写开始日期与结束日期")
        start_obj = dt.date.fromisoformat(start_date)
        end_obj = dt.date.fromisoformat(end_date)
        if end_obj < start_obj:
            raise TargetError("结束日期不能早于开始日期")
        if (end_obj - start_obj).days > _MAX_RANGE_DAYS:
            raise TargetError(f"自定义区间最长 {_MAX_RANGE_DAYS} 天")
    else:
        start_date = None
        end_date = None

    note = str(merged.get("note") or "").strip()
    if len(note) > _MAX_NOTE_LEN:
        raise TargetError(f"备注最多 {_MAX_NOTE_LEN} 个字符")
    name = str(merged.get("name") or "").strip()
    if not name:
        name = _auto_name(metric, op, target_value, scope_type, scope_value)
    if len(name) > _MAX_NAME_LEN:
        raise TargetError(f"目标名称最多 {_MAX_NAME_LEN} 个字符")
    enabled = merged.get("enabled", True)
    if isinstance(enabled, str):
        enabled = enabled.strip().lower() not in {"0", "false", "off", "no"}
    return {
        "name": name,
        "metric": metric,
        "op": op,
        "target_value": float(target_value),
        "scope_type": scope_type,
        "scope_value": scope_value,
        "period_type": period_type,
        "start_date": start_date,
        "end_date": end_date,
        "note": note,
        "enabled": bool(enabled),
    }


_PLAN_STATUS_LABELS = {
    "running": "投放中",
    "active": "投放中",
    "finished": "已结束",
    "paused": "已暂停",
    "deleted": "已删除",
}


def search_plans(keyword: str = "", limit: int = 20) -> list[dict[str, Any]]:
    """按计划名检索 ad_plan（M08）：返回计划名 / 渠道 / 状态，供目标配置选择器使用。"""
    keyword = str(keyword or "").strip()[:64]
    limit = max(1, min(int(limit or 20), 50))
    where = ""
    params: dict[str, Any] = {"limit": limit}
    if keyword:
        escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where = "WHERE plan_name LIKE :kw ESCAPE '\\\\' "
        params["kw"] = f"%{escaped}%"
    try:
        _columns, rows = db.execute_select(
            "SELECT plan_id, plan_name, channel, budget, status, start_date, end_date "
            f"FROM ad_plan {where}ORDER BY plan_id DESC LIMIT :limit",
            max_rows=limit,
            params=params,
        )
    except Exception:  # noqa: BLE001 - 数据库不可用时选择器返回空列表，不阻断页面
        return []
    items: list[dict[str, Any]] = []
    for row in rows[:limit]:
        record = dict(row)
        raw_status = str(record.get("status") or "").strip().lower()
        channel = str(record.get("channel") or "").strip().lower()
        items.append(
            {
                "plan_id": int(record.get("plan_id") or 0),
                "plan_name": str(record.get("plan_name") or ""),
                "channel": channel,
                "channel_label": CHANNEL_LABELS.get(channel, channel or "未知渠道"),
                "status": raw_status,
                "status_label": _PLAN_STATUS_LABELS.get(raw_status, raw_status or "未知状态"),
                "budget": float(record.get("budget") or 0),
                "start_date": str(record.get("start_date") or "")[:10],
                "end_date": str(record.get("end_date") or "")[:10],
            }
        )
    return items


def _plan_exists(plan_name: str) -> bool | None:
    """计划名是否存在：True/False；数据库不可用返回 None（跳过校验，不拦截提交）。"""
    name = str(plan_name or "").strip()
    if not name:
        return None
    try:
        _columns, rows = db.execute_select(
            "SELECT plan_id FROM ad_plan WHERE plan_name = :name LIMIT 1",
            max_rows=1,
            params={"name": name},
        )
    except Exception:  # noqa: BLE001
        return None
    return bool(rows)


def _target_params(target: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": target["id"],
        "name": target["name"],
        "metric": target["metric"],
        "op": target["op"],
        "target_value": float(target["target_value"]),
        "scope_type": target["scope_type"],
        "scope_value": target["scope_value"],
        "period_type": target["period_type"],
        "start_date": target.get("start_date"),
        "end_date": target.get("end_date"),
        "note": target.get("note", ""),
        "enabled": 1 if target["enabled"] else 0,
        "created_by": target.get("created_by", ""),
        "created_at": target["created_at"],
        "updated_at": target["updated_at"],
    }


_SELECT_COLUMNS = (
    "id, name, metric, op, target_value, scope_type, scope_value, period_type, "
    "start_date, end_date, note, enabled, created_by, created_at, updated_at"
)


def list_targets(*, enabled_only: bool = False) -> list[dict[str, Any]]:
    """目标列表：启用中的排前面，其余按创建顺序。"""
    global _memory_targets
    if not ensure_schema():
        with _MEMORY_LOCK:
            items = [dict(item) for item in (_memory_targets or [])]
            if enabled_only:
                items = [item for item in items if item["enabled"]]
            return sorted(items, key=lambda item: (not item["enabled"], item["created_at"]))
    with _ro_engine().connect() as conn:
        rows = conn.execute(text(f"SELECT {_SELECT_COLUMNS} FROM {_TABLE}")).fetchall()
    targets = [_row_to_target(row) for row in rows]
    if enabled_only:
        targets = [item for item in targets if item["enabled"]]
    return sorted(targets, key=lambda item: (not item["enabled"], item["created_at"], item["id"]))


def create_target(payload: dict[str, Any], *, created_by: str = "") -> dict[str, Any]:
    global _memory_targets
    cleaned = _clean_payload(payload)
    now = _now().isoformat(sep=" ")
    target = {
        "id": f"tg_{uuid.uuid4().hex[:10]}",
        **cleaned,
        "created_by": (created_by or "")[:64],
        "created_at": now,
        "updated_at": now,
    }
    if not ensure_schema():
        with _MEMORY_LOCK:
            if _memory_targets is None:
                _memory_targets = []
            _memory_targets.append(dict(target))
        return target
    try:
        with _rw_engine().begin() as conn:
            conn.execute(
                text(
                    f"INSERT INTO {_TABLE} (id, name, metric, op, target_value, scope_type, scope_value, "
                    "period_type, start_date, end_date, note, enabled, created_by, created_at, updated_at) "
                    "VALUES (:id, :name, :metric, :op, :target_value, :scope_type, :scope_value, "
                    ":period_type, :start_date, :end_date, :note, :enabled, :created_by, :created_at, :updated_at)"
                ),
                _target_params(target),
            )
    except Exception as exc:  # noqa: BLE001
        raise TargetError(f"保存目标失败：{exc}") from exc
    return target


def _find_memory_target(rule_id: str) -> dict[str, Any] | None:
    for item in _memory_targets or []:
        if item["id"] == rule_id:
            return item
    return None


def update_target(target_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    global _memory_targets
    if not ensure_schema():
        with _MEMORY_LOCK:
            existing = _find_memory_target(target_id)
            if existing is None:
                raise TargetError("目标不存在或已被删除")
            cleaned = _clean_payload(payload, base=existing)
            existing.update(cleaned)
            existing["updated_at"] = _now().isoformat(sep=" ")
            return dict(existing)
    with _ro_engine().connect() as conn:
        row = conn.execute(
            text(f"SELECT {_SELECT_COLUMNS} FROM {_TABLE} WHERE id = :id"), {"id": target_id}
        ).fetchone()
    if row is None:
        raise TargetError("目标不存在或已被删除")
    existing = _row_to_target(row)
    cleaned = _clean_payload(payload, base=existing)
    updated = {**existing, **cleaned, "updated_at": _now().isoformat(sep=" ")}
    try:
        with _rw_engine().begin() as conn:
            conn.execute(
                text(
                    f"UPDATE {_TABLE} SET name = :name, metric = :metric, op = :op, "
                    "target_value = :target_value, scope_type = :scope_type, scope_value = :scope_value, "
                    "period_type = :period_type, start_date = :start_date, end_date = :end_date, "
                    "note = :note, enabled = :enabled, updated_at = :updated_at WHERE id = :id"
                ),
                _target_params(updated),
            )
    except Exception as exc:  # noqa: BLE001
        raise TargetError(f"更新目标失败：{exc}") from exc
    return updated


def delete_target(target_id: str) -> bool:
    global _memory_targets
    if not ensure_schema():
        with _MEMORY_LOCK:
            before = len(_memory_targets or [])
            _memory_targets = [item for item in (_memory_targets or []) if item["id"] != target_id]
            return len(_memory_targets) < before
    with _rw_engine().begin() as conn:
        result = conn.execute(text(f"DELETE FROM {_TABLE} WHERE id = :id"), {"id": target_id})
    return bool(getattr(result, "rowcount", 0))


# ------------------------------------------------------------------ 区间与达成率


def period_window(target: dict[str, Any], ref_date: dt.date) -> tuple[dt.date, dt.date]:
    """计算目标在当前参照日所处的统计区间。"""
    period_type = target.get("period_type") or "monthly"
    if period_type == "weekly":
        start = ref_date - dt.timedelta(days=ref_date.weekday())
        return start, start + dt.timedelta(days=6)
    if period_type == "custom":
        start = dt.date.fromisoformat(target["start_date"])
        end = dt.date.fromisoformat(target["end_date"])
        return start, end
    last_day = calendar.monthrange(ref_date.year, ref_date.month)[1]
    return ref_date.replace(day=1), ref_date.replace(day=last_day)


def _period_label(period_type: str, start: dt.date, end: dt.date) -> str:
    if period_type == "weekly":
        return f"{start.month}/{start.day}–{end.month}/{end.day} 周"
    if period_type == "custom":
        return f"{start.isoformat()} ~ {end.isoformat()}"
    return f"{start.year}年{start.month}月"


def _fetch_totals(start: dt.date, end: dt.date, scope_type: str, scope_value: str) -> dict[str, Any]:
    filters = ["s.stat_date BETWEEN :start AND :end"]
    params: dict[str, Any] = {"start": start.isoformat(), "end": end.isoformat()}
    if scope_type == "channel":
        filters.append("p.channel = :channel")
        params["channel"] = scope_value
    elif scope_type == "plan":
        filters.append("p.plan_name = :plan")
        params["plan"] = scope_value
    sql = (
        "SELECT COALESCE(SUM(s.cost), 0) AS cost, COALESCE(SUM(s.impression), 0) AS impression, "
        "COALESCE(SUM(s.click), 0) AS click, COALESCE(SUM(s.conversion), 0) AS conversion, "
        "COALESCE(SUM(s.leads), 0) AS leads, COALESCE(SUM(s.revenue), 0) AS revenue, "
        "COUNT(*) AS rows_count, MAX(s.stat_date) AS data_end "
        "FROM ad_stat s LEFT JOIN ad_plan p ON p.plan_id = s.plan_id "
        f"WHERE {' AND '.join(filters)}"
    )
    _columns, rows = db.execute_select(sql, max_rows=1, params=params)
    return dict(rows[0]) if rows else {}


def _metric_value(metric_key: str, row: dict[str, Any]) -> float | None:
    if metric_key in _DIRECT_METRICS:
        return anomalies.to_float(row.get(metric_key))
    return anomalies._metric_value(metric_key, row)


def _project_value(
    metric: str,
    value: float,
    *,
    op: str,
    target_value: float,
    start: dt.date,
    end: dt.date,
    ref: dt.date,
    metrics_cfg: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """按当前节奏线性外推周期末值：累计类按天数放大，比率类保持当前水平。"""
    days_total = (end - start).days + 1
    last_day = min(end, ref)
    days_elapsed = max(0, (last_day - start).days + 1) if last_day >= start else 0
    if days_total <= 0 or days_elapsed <= 0:
        return None
    days_left = max(0, days_total - days_elapsed)
    factor = 1.0 if days_left <= 0 else days_total / days_elapsed
    projected_value = value * factor if metric in _DIRECT_METRICS else value
    digits = 4 if metric in _RATIO_METRICS else 2
    will_achieve = projected_value <= target_value if op == "lte" else projected_value >= target_value
    if op == "lte":
        proj_pct = (
            (100.0 if will_achieve else None)
            if projected_value <= 0
            else target_value / projected_value * 100.0
        )
    else:
        proj_pct = projected_value / target_value * 100.0 if target_value else None
    if proj_pct is not None:
        proj_pct = round(min(proj_pct, 999.9), 1)
    proj_text = _fmt(metric, projected_value, metrics_cfg)
    label = METRICS.get(metric, {}).get("label", metric)
    if days_left <= 0:
        text = (
            f"周期已结束：{label} {proj_text}，已达标"
            if will_achieve
            else f"周期已结束：{label} {proj_text}，未达标"
        )
    else:
        pct_part = f"（预计达成率 {proj_pct:.1f}%）" if proj_pct is not None else ""
        if will_achieve:
            text = f"按当前节奏预计到 {end.isoformat()} {label} {proj_text}，可保持达标{pct_part}"
        else:
            text = f"按当前节奏预计到 {end.isoformat()} {label} {proj_text}，将未达标{pct_part}"
    return {
        "days_total": days_total,
        "days_elapsed": days_elapsed,
        "days_left": days_left,
        "value": round(projected_value, digits),
        "value_text": proj_text,
        "pct": proj_pct,
        "will_achieve": will_achieve,
        "finished": days_left <= 0,
        "text": text,
    }


def evaluate_target(
    target: dict[str, Any],
    *,
    ref_date: dt.date | None = None,
    metrics_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """计算单个目标在参照日所处区间的实际值与达成率。"""
    ref = ref_date or dt.date.today()
    period_type = target.get("period_type") or "monthly"
    start, end = period_window(target, ref)
    metric = target["metric"]
    op = target["op"]
    target_value = float(target["target_value"])
    meta = METRICS.get(metric, {"label": metric, "unit": ""})

    base: dict[str, Any] = {
        "id": target["id"],
        "name": target["name"],
        "metric": metric,
        "metric_label": meta["label"],
        "unit": meta["unit"],
        "op": op,
        "target_value": target_value,
        "target_text": _fmt(metric, target_value, metrics_cfg),
        "scope_type": target.get("scope_type") or "all",
        "scope_value": target.get("scope_value") or "",
        "scope_label": _scope_label(target.get("scope_type") or "all", target.get("scope_value") or ""),
        "period_type": period_type,
        "period_label": _period_label(period_type, start, end),
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "note": target.get("note", ""),
        "actual": None,
        "actual_text": "—",
        "achieved": False,
        "status": "no_data",
        "pct": None,
        "gap_value": None,
        "gap_text": "暂无数据",
        "data_end": None,
        "projection": None,
    }
    # 只统计到参照日为止：避免自定义/当前周期里提前导入的未来日期数据被算进实际值，保持与趋势图口径一致
    fetch_end = min(end, ref)
    if fetch_end < start:
        return base
    try:
        totals = _fetch_totals(start, fetch_end, target.get("scope_type") or "all", target.get("scope_value") or "")
    except Exception as exc:  # noqa: BLE001 - 单个目标取数失败不影响其它目标
        logger.warning("目标取数失败 %s：%s", target.get("id"), exc)
        base["status"] = "error"
        base["gap_text"] = "取数失败"
        return base
    if not totals or not anomalies.to_float(totals.get("rows_count")):
        return base

    value = _metric_value(metric, totals)
    data_end = _date_text(totals.get("data_end"))
    base["data_end"] = data_end
    if value is None:
        return base

    achieved = value <= target_value if op == "lte" else value >= target_value
    if op == "lte":
        if value <= 0:
            pct: float | None = 100.0 if achieved else None
        else:
            pct = target_value / value * 100.0
        gap = value - target_value  # >0 表示超出目标
    else:
        pct = value / target_value * 100.0 if target_value else None
        gap = target_value - value  # >0 表示还差
    if pct is not None:
        pct = round(min(pct, 999.9), 1)

    digits = 4 if metric in _RATIO_METRICS else 2
    gap = round(gap, digits)
    if achieved:
        gap_text = "已达标"
        if op == "lte" and gap < 0:
            gap_text = f"已达标，低于目标 {_fmt(metric, abs(gap), metrics_cfg)}"
        elif op == "gte" and gap < 0:
            gap_text = f"已达标，超出目标 {_fmt(metric, abs(gap), metrics_cfg)}"
    elif op == "lte":
        gap_text = f"超出目标 {_fmt(metric, gap, metrics_cfg)}"
    else:
        gap_text = f"还差 {_fmt(metric, gap, metrics_cfg)}"

    base.update(
        {
            "actual": round(value, digits),
            "actual_text": _fmt(metric, value, metrics_cfg),
            "achieved": achieved,
            "status": "achieved" if achieved else "behind",
            "pct": pct,
            "gap_value": gap,
            "gap_text": gap_text,
            "projection": _project_value(
                metric,
                value,
                op=op,
                target_value=target_value,
                start=start,
                end=end,
                ref=ref,
                metrics_cfg=metrics_cfg,
            ),
        }
    )
    return base


def evaluate_targets(
    *,
    ref_date: dt.date | None = None,
    metrics_cfg: dict[str, Any] | None = None,
    targets: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """评估全部启用中的目标（看板与问答共用）。"""
    if metrics_cfg is None:
        try:
            metrics_cfg = load_metrics_config()
        except Exception:  # noqa: BLE001
            metrics_cfg = {}
    items = targets if targets is not None else list_targets(enabled_only=True)
    return [evaluate_target(target, ref_date=ref_date, metrics_cfg=metrics_cfg) for target in items]


def prompt_block(*, ref_date: dt.date | None = None) -> str:
    """生成注入问数 / 报告提示词的目标说明；没有启用中的目标时返回空串。"""
    try:
        targets = list_targets(enabled_only=True)
    except Exception:  # noqa: BLE001
        return ""
    if not targets:
        return ""
    try:
        metrics_cfg = load_metrics_config()
    except Exception:  # noqa: BLE001
        metrics_cfg = {}
    lines = ["【管理员设定的投放目标（用户问目标完成情况时按此对照，不要臆造目标）】"]
    for target in targets[:12]:
        metric = target["metric"]
        label = METRICS.get(metric, {}).get("label", metric)
        period = PERIODS.get(target.get("period_type") or "monthly", "每月")
        scope = _scope_label(target.get("scope_type") or "all", target.get("scope_value") or "")
        note = f"；备注：{target['note']}" if target.get("note") else ""
        lines.append(
            f"- {label}目标：{label} {OPS.get(target['op'], target['op'])} "
            f"{_fmt(metric, float(target['target_value']), metrics_cfg)}，"
            f"范围：{scope}，周期：{period}{note}"
        )
    if ref_date:
        lines.append(f"当前参照日期：{ref_date.isoformat()}")
    lines.append(
        "回答目标完成情况时：先按对应周期与范围聚合实际值，再说明是否达成、达成率与缺口；"
        "如需预测周期末表现，可按当前累计值 ÷ 已过天数线性外推（比率类指标按当前水平保持）。"
    )
    return "\n".join(lines)


def overview() -> dict[str, Any]:
    """目标列表 + 选项字典（前端管理面板用）。"""
    targets = list_targets()
    return {
        "targets": [
            {**target, "description": describe_target(target)} for target in targets
        ],
        "metrics": [
            {"value": key, "label": meta["label"], "unit": meta["unit"], "default_op": meta["default_op"]}
            for key, meta in METRICS.items()
        ],
        "ops": [{"value": key, "label": label} for key, label in OPS.items()],
        "scopes": [{"value": key, "label": label} for key, label in SCOPES.items()],
        "periods": [{"value": key, "label": label} for key, label in PERIODS.items()],
        "channels": [{"value": key, "label": label} for key, label in CHANNEL_LABELS.items()],
    }


def describe_target(target: dict[str, Any]) -> str:
    """一行文字描述：线索成本 ≤ 80.00元 · 全部 · 每月。"""
    metric = target["metric"]
    label = METRICS.get(metric, {}).get("label", metric)
    period = PERIODS.get(target.get("period_type") or "monthly", "每月")
    scope = _scope_label(target.get("scope_type") or "all", target.get("scope_value") or "")
    return (
        f"{label} {OPS.get(target['op'], target['op'])} "
        f"{_fmt(metric, float(target['target_value']), None)} · {scope} · {period}"
    )


# ------------------------------------------------------------------ 目标达成风险提醒

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_RISK_STATE_FILE = _PROJECT_ROOT / "config" / "target_risk_state.json"
_RISK_STATE_LOCK = threading.Lock()
_RISK_KEEP = 200
_RISK_HISTORY = 10
# 周期最后 N 天仍未达成才提醒：月度最后 3 天、周度最后 2 天（周六/周日）、自定义区间最后 3 天
_RISK_WINDOW_DAYS = {"monthly": 3, "weekly": 2, "custom": 3}


def reset_risk_state_for_tests() -> None:
    _RISK_STATE_FILE.unlink(missing_ok=True)


def _load_risk_state() -> dict[str, Any]:
    try:
        data = json.loads(_RISK_STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def _save_risk_state(state: dict[str, Any]) -> None:
    try:
        _RISK_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _RISK_STATE_FILE.write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:  # pragma: no cover - 磁盘不可写时只记日志
        logger.warning("保存目标风险状态失败：%s", exc)


def _risk_owners() -> list[str]:
    """与指标巡检共用接收人规则：启用中的管理员 / 未启用鉴权时落到本地账号。"""
    try:
        from app.core import metric_alerts

        return metric_alerts._admin_owners()
    except Exception:  # pragma: no cover
        return ["local"]


def _risk_message(risk: dict[str, Any]) -> str:
    pct = risk.get("pct")
    pct_text = f"达成率 {pct:.1f}%" if isinstance(pct, (int, float)) else "达成率 —"
    left = int(risk.get("days_left") or 0)
    left_text = "今天到期" if left <= 0 else f"还剩 {left} 天"
    message = (
        f"{risk.get('period_label') or ''} {pct_text}，当前 {risk.get('actual_text') or '—'}，"
        f"目标 {risk.get('target_text') or '—'}，{risk.get('gap_text') or ''}（{left_text}）"
    )
    forecast = str(risk.get("projection_text") or "").strip()
    if forecast:
        message = f"{message}。{forecast}"
    return message


def check_risks(
    today: dt.date | None = None,
    *,
    notify: bool = True,
    metrics_cfg: dict[str, Any] | None = None,
    target_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """周期进入尾声（月最后 3 天 / 周最后 2 天）仍未达成的目标 → 写管理员通知。

    同一目标在同一周期内只提醒一次（去重键 目标 id + 周期起止），每天最多检查一次。
    """
    ref = today or dt.date.today()
    ref_text = ref.isoformat()
    with _RISK_STATE_LOCK:
        state = _load_risk_state()
        if state.get("last_check_date") == ref_text:
            last = state.get("last_result")
            if isinstance(last, dict):
                return {**last, "skipped": True}
            return {
                "date": ref_text,
                "risk_count": 0,
                "notified_count": 0,
                "risks": [],
                "skipped": True,
            }

        if target_rows is None:
            try:
                target_rows = list_targets(enabled_only=True)
            except Exception as exc:  # noqa: BLE001 - 读取失败按无目标处理，不阻断调度
                logger.warning("目标风险巡检读取目标失败：%s", exc)
                target_rows = []
        if metrics_cfg is not None:
            evaluated = evaluate_targets(ref_date=ref, metrics_cfg=metrics_cfg, targets=target_rows)
        else:
            evaluated = evaluate_targets(ref_date=ref, targets=target_rows)

        risks: list[dict[str, Any]] = []
        for item in evaluated:
            if item.get("status") != "behind":
                continue
            try:
                period_end = dt.date.fromisoformat(str(item.get("period_end") or ""))
            except ValueError:
                continue
            days_left = (period_end - ref).days
            window = _RISK_WINDOW_DAYS.get(str(item.get("period_type") or "monthly"), 3)
            if days_left < 0 or days_left >= window:
                continue
            risks.append(
                {
                    "id": item.get("id"),
                    "name": item.get("name"),
                    "metric": item.get("metric"),
                    "scope_label": item.get("scope_label"),
                    "period_type": item.get("period_type"),
                    "period_label": item.get("period_label"),
                    "period_start": item.get("period_start"),
                    "period_end": item.get("period_end"),
                    "pct": item.get("pct"),
                    "actual_text": item.get("actual_text"),
                    "target_text": item.get("target_text"),
                    "gap_text": item.get("gap_text"),
                    "days_left": days_left,
                    "projection": item.get("projection"),
                    "projection_text": (item.get("projection") or {}).get("text", ""),
                }
            )

        alerted = state.get("alerted") if isinstance(state.get("alerted"), dict) else {}
        notified: list[dict[str, Any]] = []
        if notify and risks:
            owners = _risk_owners()
            for risk in risks:
                key = f"{risk['id']}:{risk['period_start']}:{risk['period_end']}"
                if key in alerted:
                    continue
                title = f"目标风险：{risk['name']}"
                detail = _risk_message(risk)[:480]
                target_id = str(risk.get("id") or "")
                for owner in owners:
                    try:
                        # M06：点击通知打开看板并定位到该目标
                        notices.add_notice(
                            owner,
                            "anomaly",
                            title,
                            detail,
                            entity_type="target",
                            entity_id=target_id,
                            route=f"/dashboard?target={target_id}",
                        )
                    except Exception as exc:  # noqa: BLE001 - 单个接收人失败不影响其它人
                        logger.warning("写入目标风险通知失败 %s：%s", owner, exc)
                alerted[key] = ref_text
                notified.append({"title": title, "detail": detail, **risk})

        if len(alerted) > _RISK_KEEP:
            kept = sorted(alerted.items(), key=lambda pair: str(pair[1]))[-_RISK_KEEP:]
            alerted = dict(kept)

        last_result: dict[str, Any] = {
            "date": ref_text,
            "risk_count": len(risks),
            "notified_count": len(notified),
            "risks": risks[:30],
        }
        history = state.get("history") if isinstance(state.get("history"), list) else []
        history = [
            *history,
            {"date": ref_text, "risk_count": len(risks), "notified_count": len(notified)},
        ][-_RISK_HISTORY:]
        state.update(
            {
                "alerted": alerted,
                "last_check_date": ref_text,
                "last_result": last_result,
                "history": history,
            }
        )
        _save_risk_state(state)
        return {"skipped": False, **last_result, "notified": notified}


def maybe_run_daily() -> dict[str, Any] | None:
    """调度循环每天调用一次；当天检查过直接跳过。"""
    today = dt.date.today()
    with _RISK_STATE_LOCK:
        state = _load_risk_state()
        if state.get("last_check_date") == today.isoformat():
            return None
    return check_risks(today)


# ------------------------------------------------------------------ 目标达成趋势


def _fetch_daily_totals(
    start: dt.date, end: dt.date, scope_type: str, scope_value: str
) -> list[dict[str, Any]]:
    filters = ["s.stat_date BETWEEN :start AND :end"]
    params: dict[str, Any] = {"start": start.isoformat(), "end": end.isoformat()}
    if scope_type == "channel":
        filters.append("p.channel = :channel")
        params["channel"] = scope_value
    elif scope_type == "plan":
        filters.append("p.plan_name = :plan")
        params["plan"] = scope_value
    sql = (
        "SELECT DATE_FORMAT(s.stat_date, '%Y-%m-%d') AS day, "
        "COALESCE(SUM(s.cost), 0) AS cost, COALESCE(SUM(s.impression), 0) AS impression, "
        "COALESCE(SUM(s.click), 0) AS click, COALESCE(SUM(s.conversion), 0) AS conversion, "
        "COALESCE(SUM(s.leads), 0) AS leads, COALESCE(SUM(s.revenue), 0) AS revenue "
        "FROM ad_stat s LEFT JOIN ad_plan p ON p.plan_id = s.plan_id "
        f"WHERE {' AND '.join(filters)} "
        "GROUP BY s.stat_date ORDER BY s.stat_date"
    )
    _columns, rows = db.execute_select(sql, max_rows=400, params=params)
    return [dict(row) for row in rows]


def target_trend(
    target_id: str,
    *,
    ref_date: dt.date | None = None,
    metrics_cfg: dict[str, Any] | None = None,
    target_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """单个目标在当前周期内按日累计的实际值与达成率（折线图数据）。"""
    rows = target_rows if target_rows is not None else list_targets()
    target = next((item for item in rows if item.get("id") == target_id), None)
    if target is None:
        raise TargetError("目标不存在或已被删除")
    ref = ref_date or dt.date.today()
    if metrics_cfg is None:
        try:
            metrics_cfg = load_metrics_config()
        except Exception:  # noqa: BLE001
            metrics_cfg = {}
    period_type = target.get("period_type") or "monthly"
    start, end = period_window(target, ref)
    metric = target["metric"]
    op = target["op"]
    target_value = float(target["target_value"])
    meta = METRICS.get(metric, {"label": metric, "unit": ""})
    digits = 4 if metric in _RATIO_METRICS else 2
    last_day = min(end, ref)

    points: list[dict[str, Any]] = []
    daily: list[dict[str, Any]] = []
    cumulative = {
        "cost": 0.0,
        "impression": 0.0,
        "click": 0.0,
        "conversion": 0.0,
        "leads": 0.0,
        "revenue": 0.0,
    }
    if start <= last_day:
        try:
            daily = _fetch_daily_totals(
                start, last_day, target.get("scope_type") or "all", target.get("scope_value") or ""
            )
        except Exception as exc:  # noqa: BLE001 - 趋势取数失败不影响目标卡片
            logger.warning("目标趋势取数失败 %s：%s", target_id, exc)
            daily = []
        for row in daily:
            for key in cumulative:
                cumulative[key] += anomalies.to_float(row.get(key)) or 0.0
            value = _metric_value(metric, cumulative)
            if value is None:
                continue
            achieved = value <= target_value if op == "lte" else value >= target_value
            if op == "lte":
                pct = (100.0 if achieved else None) if value <= 0 else target_value / value * 100.0
            else:
                pct = value / target_value * 100.0 if target_value else None
            if pct is not None:
                pct = round(min(pct, 999.9), 1)
            points.append(
                {
                    "date": str(row.get("day") or "")[:10],
                    "actual": round(value, digits),
                    "actual_text": _fmt(metric, value, metrics_cfg),
                    "pct": pct,
                    "achieved": achieved,
                }
            )

    # 周期末预测：按当前「累计值 / 已过天数」的节奏线性外推整个周期
    projection: dict[str, Any] | None = None
    current_value = _metric_value(metric, cumulative) if daily else None
    if daily and current_value is not None:
        projection = _project_value(
            metric,
            current_value,
            op=op,
            target_value=target_value,
            start=start,
            end=end,
            ref=ref,
            metrics_cfg=metrics_cfg,
        )
    return {
        "id": target["id"],
        "name": target["name"],
        "metric": metric,
        "metric_label": meta["label"],
        "unit": meta["unit"],
        "op": op,
        "target_value": target_value,
        "target_text": _fmt(metric, target_value, metrics_cfg),
        "period_type": period_type,
        "period_label": _period_label(period_type, start, end),
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "scope_type": target.get("scope_type") or "all",
        "scope_value": target.get("scope_value") or "",
        "scope_label": _scope_label(target.get("scope_type") or "all", target.get("scope_value") or ""),
        "points": points,
        "projection": projection,
    }
