"""结果侧异常检测：阈值规则 + 数值一致性。

只做确定性规则，语义判断交给可选 LLM；规则结果可单测、可复现。
"""

from __future__ import annotations

from typing import Any

from app.core.meta_store import load_metrics_config

# 指标 -> (分子字段列表, 分母字段)
METRIC_FORMULAS: dict[str, tuple[tuple[str, ...], str]] = {
    "ctr": (("click",), "impression"),
    "cpl": (("cost",), "leads"),
    "cvr": (("conversion",), "click"),
    "cpm": (("cost",), "impression"),
    "roi": (("revenue",), "cost"),
}

# SQL 已按固定小数位 ROUND，比对时需要容纳末位舍入误差（绝对量）
_ABS_TOLERANCE = {
    "ctr": 1e-4,  # 4 位小数
    "cvr": 1e-4,
    "cpl": 1e-2,  # 2 位小数
    "cpm": 1e-2,
    "roi": 1e-2,
}


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _formula_value(metric_key: str, row: dict[str, Any]) -> float | None:
    formula = METRIC_FORMULAS.get(metric_key)
    if not formula:
        return None
    numerator_keys, denominator_key = formula
    numerator = 0.0
    for key in numerator_keys:
        value = _to_float(row.get(key))
        if value is None:
            return None
        numerator += value
    denominator = _to_float(row.get(denominator_key))
    if not denominator:
        return None

    value = numerator / denominator
    if metric_key == "cpm":
        value *= 1000
    return value


def _metric_value(metric_key: str, row: dict[str, Any]) -> float | None:
    direct = _to_float(row.get(metric_key))
    if direct is not None:
        return direct
    return _formula_value(metric_key, row)


def check_metric_consistency(
    rows: list[dict[str, Any]],
    metrics: dict[str, dict[str, Any]] | None = None,
    *,
    tolerance: float = 0.02,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """校验结果中的指标是否与口径公式一致，防止模型算错口径。"""
    if not rows:
        return []

    metrics = metrics or load_metrics_config()
    issues: list[dict[str, Any]] = []
    for row in rows:
        for metric_key in METRIC_FORMULAS:
            actual = _to_float(row.get(metric_key))
            expected = _formula_value(metric_key, row)
            if actual is None or expected is None or expected == 0:
                continue
            deviation = abs(actual - expected) / abs(expected)
            if deviation <= tolerance:
                continue
            # 原始分子/分母齐全时现场重算，末位舍入误差不应误报
            if abs(actual - expected) <= _ABS_TOLERANCE.get(metric_key, 0):
                continue

            metric = metrics.get(metric_key, {})
            issues.append(
                {
                    "kind": "consistency",
                    "metric": metric_key,
                    "metric_name": f"{metric.get('display_name', metric_key)}口径",
                    "object": _object_label(row),
                    "value": round(actual, 4),
                    "threshold": round(expected, 4),
                    "threshold_op": "consistency",
                    "level": "high",
                    "unit": metric.get("unit", ""),
                    "deviation": round(deviation, 4),
                }
            )
            if len(issues) >= limit:
                return issues
    return issues


def _object_label(row: dict[str, Any]) -> str:
    for key in ("plan_name", "creative_title", "title", "plan_id", "channel"):
        value = row.get(key)
        if value not in (None, ""):
            return str(value)
    return "整体"


def format_metric_value(metric_key: str, value: float | None, metrics: dict[str, dict] | None = None) -> str:
    if value is None:
        return "-"
    metrics = metrics or load_metrics_config()
    unit = (metrics.get(metric_key) or {}).get("unit", "")
    if unit == "%":
        return f"{value * 100:.2f}%"
    if unit:
        return f"{value:.2f}{unit}"
    return f"{value:.2f}"


def detect_anomalies(
    rows: list[dict[str, Any]],
    metrics: dict[str, dict[str, Any]] | None = None,
    *,
    thresholds: dict[str, dict[str, Any]] | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """按 yaml 阈值判定异常；用户显式指定的阈值优先。"""
    if not rows:
        return []

    metrics = metrics or load_metrics_config()
    thresholds = thresholds or {}
    anomalies: list[dict[str, Any]] = []

    for row in rows:
        for metric_key, metric in metrics.items():
            threshold = _to_float(metric.get("threshold"))
            # 只覆盖本身有异常阈值的指标（cost/leads 等过滤型指标不参与异常判定）
            if threshold is None:
                continue
            op = metric.get("threshold_op") or "gt"
            user = thresholds.get(metric_key)
            if user and _to_float(user.get("value")) is not None:
                threshold = float(user["value"])
                op = str(user.get("op") or op)
            value = _metric_value(metric_key, row)
            if value is None:
                continue

            breached = value > threshold if op == "gt" else value < threshold
            if not breached:
                continue

            if op == "gt":
                deviation = round(value / threshold, 2) if threshold else None
            else:
                deviation = round(threshold / value, 2) if value > 0 else None

            anomalies.append(
                {
                    "metric": metric_key,
                    "metric_name": metric.get("display_name", metric_key),
                    "object": _object_label(row),
                    "value": round(value, 4),
                    "threshold": threshold,
                    "threshold_op": op,
                    "level": metric.get("level", "high" if op == "gt" else "low"),
                    "unit": metric.get("unit", ""),
                    "deviation": deviation,
                }
            )
            if len(anomalies) >= limit:
                return anomalies

        # 有消耗无线索，是典型投放事故
        cost = _to_float(row.get("cost"))
        leads = _to_float(row.get("leads"))
        if cost and cost > 0 and leads == 0:
            anomalies.append(
                {
                    "metric": "leads",
                    "metric_name": "线索数",
                    "object": _object_label(row),
                    "value": 0.0,
                    "threshold": 1.0,
                    "threshold_op": "lt",
                    "level": "low",
                    "unit": "条",
                    "deviation": None,
                }
            )
            if len(anomalies) >= limit:
                return anomalies

    return anomalies
