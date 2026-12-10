"""账户自适应基线：用查询区间之前的自身历史分布，判断"这个对象偏离自己多少"。

与固定 yaml 阈值互补：老对象的指标常年偏高/偏低时，固定阈值要么常年误报、
要么漏掉"相对自身恶化"的信号。基线取查询区间向前推 N 天（默认 30），
按对象 × 日粒度聚合后计算各指标的中位数与四分位。

只做确定性计算，不调 LLM；数据库不可用时返回空结构，链路退回固定阈值。
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from app.config import get_settings
from app.core import db
from app.core.anomalies import METRIC_FORMULAS, _formula_value

# 可作为基线维度的事实列（与结果表格中的对象列一致）
DIMENSION_KEYS = ("plan_id", "channel", "creative_id")

# 样本天数不足时不算基线，避免小样本抖动当成异常
MIN_SAMPLES = 5

# 指标别名复用 anomalies 的公式表：cpl/ctr/cvr/cpm/roi 均可由原始列推得
BASELINE_METRICS = tuple(METRIC_FORMULAS)


def _percentile(sorted_values: list[float], q: float) -> float:
    """线性插值分位数；输入必须已排序。"""
    if not sorted_values:
        return float("nan")
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = q * (len(sorted_values) - 1)
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    ratio = position - lower
    return sorted_values[lower] * (1 - ratio) + sorted_values[upper] * ratio


def _summarize(values: list[float]) -> dict[str, Any]:
    ordered = sorted(v for v in values if v is not None)
    return {
        "median": round(_percentile(ordered, 0.5), 4),
        "p25": round(_percentile(ordered, 0.25), 4),
        "p75": round(_percentile(ordered, 0.75), 4),
        "samples": len(ordered),
    }


def _baseline_sql(dimension: str, start: date, end: date) -> str:
    """按对象 × 日聚合原始列；始终 JOIN 计划表取名称/渠道。"""
    column = "p.channel" if dimension == "channel" else f"s.{dimension}"
    name_column = {
        "plan_id": "MAX(p.plan_name)",
        "creative_id": "MAX(c.title)",
        "channel": "p.channel",
    }.get(dimension, "")
    extra = f", {name_column} AS object_name" if name_column else ""
    creative_join = (
        "JOIN ad_creative c ON c.creative_id = s.creative_id"
        if dimension == "creative_id"
        else ""
    )
    return (
        f"SELECT {column} AS dim_value, s.stat_date{extra}, "
        "SUM(s.cost) AS cost, SUM(s.leads) AS leads, SUM(s.click) AS click, "
        "SUM(s.impression) AS impression, SUM(s.conversion) AS conversion, "
        "SUM(s.revenue) AS revenue "
        f"FROM ad_stat s JOIN ad_plan p ON p.plan_id = s.plan_id {creative_join} "
        f"WHERE s.stat_date BETWEEN '{start.isoformat()}' AND '{end.isoformat()}' "
        f"GROUP BY {column}, s.stat_date"
    )


def compute_baselines(
    dimension: str, date_start: date, date_end: date, *, days: int | None = None
) -> dict[str, Any]:
    """返回 {by_object, account, window}；无数据/异常时 by_object 与 account 为空。"""
    window_days = days if days is not None else get_settings().baseline_days
    baseline_end = date_start - timedelta(days=1)
    baseline_start = baseline_end - timedelta(days=window_days - 1)
    result: dict[str, Any] = {
        "dimension": dimension,
        "window": f"{baseline_start.isoformat()}~{baseline_end.isoformat()}",
        "by_object": {},
        "account": {},
    }
    if dimension not in DIMENSION_KEYS:
        return result
    try:
        _, rows = db.execute_select(
            _baseline_sql(dimension, baseline_start, baseline_end),
            max_rows=2000,
        )
    except Exception:
        return result

    per_object: dict[str, dict[str, list[float]]] = {}
    names: dict[str, str] = {}
    pooled: dict[str, list[float]] = {metric: [] for metric in BASELINE_METRICS}
    for row in rows:
        key = row.get("dim_value")
        if key is None:
            continue
        key = str(key)
        if row.get("object_name"):
            names[key] = str(row["object_name"])
        buckets = per_object.setdefault(key, {metric: [] for metric in BASELINE_METRICS})
        for metric in BASELINE_METRICS:
            value = _formula_value(metric, row)
            if value is None:
                continue
            buckets[metric].append(value)
            pooled[metric].append(value)

    result["by_object"] = {
        key: {
            metric: _summarize(values)
            for metric, values in metrics.items()
            if len(values) >= MIN_SAMPLES
        }
        for key, metrics in per_object.items()
    }
    result["account"] = {
        metric: _summarize(values)
        for metric, values in pooled.items()
        if len(values) >= MIN_SAMPLES
    }
    result["names"] = names
    return result


def account_baseline_note(
    baselines: dict[str, Any] | None,
    metric_meta: dict[str, tuple[str, str]],
) -> str:
    """把账户级分位数整理成报告提示词用的一行式说明。

    metric_meta: {metric_key: (中文名, 单位)}，由调用方从 metrics.yaml 取。
    """
    if not baselines:
        return "无"
    account = baselines.get("account") or {}
    parts: list[str] = []
    for metric, stats in account.items():
        label, unit = metric_meta.get(metric, (metric, ""))
        parts.append(
            f"{label}中位 {stats['median']:g}{unit}"
            f"（P25~P75：{stats['p25']:g}~{stats['p75']:g}{unit}，{stats['samples']} 天）"
        )
    return "；".join(parts) if parts else "无"
