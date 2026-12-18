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


def to_float(value: Any) -> float | None:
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
        value = to_float(row.get(key))
        if value is None:
            return None
        numerator += value
    denominator = to_float(row.get(denominator_key))
    if not denominator:
        return None

    value = numerator / denominator
    if metric_key == "cpm":
        value *= 1000
    return value


def _metric_value(metric_key: str, row: dict[str, Any]) -> float | None:
    direct = to_float(row.get(metric_key))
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
            actual = to_float(row.get(metric_key))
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


# 漏斗阶段：先定位问题出在哪一段，再决定给什么动作
_STAGE_BY_METRIC: dict[str, str] = {
    "ctr": "曝光→点击",
    "cpm": "曝光→点击",
    "cvr": "点击→转化",
    "leads": "点击→转化",
    "cpl": "点击→转化",
    "roi": "转化→成交",
}

# 小样本闸门：样本不足时指标波动是噪声，不给结论（阈值可在 metrics.yaml 覆盖）
_SAMPLE_RULES: dict[str, tuple[str, float]] = {
    "ctr": ("impression", 1000),
    "cpm": ("impression", 1000),
    "cvr": ("click", 30),
    "cpl": ("leads", 3),
    "roi": ("cost", 300),
}


def sample_floor(metric_key: str, metric: dict[str, Any], row: dict[str, Any]) -> tuple[str, float] | None:
    """返回该指标要求的最小样本（列名, 阈值）；metrics.yaml 可逐指标覆盖。"""
    default = _SAMPLE_RULES.get(metric_key)
    field = str(metric.get("min_sample_field") or (default[0] if default else ""))
    value = to_float(metric.get("min_sample"))
    if not field:
        return None
    if value is None:
        value = default[1] if default else 0.0
    return field, value


def _sample_not_enough(metric_key: str, metric: dict[str, Any], row: dict[str, Any]) -> bool:
    rule = sample_floor(metric_key, metric, row)
    if not rule:
        return False
    field, value = rule
    if value <= 0:
        return False
    actual = to_float(row.get(field))
    if actual is None:
        # 分子分母列缺失时无法判断样本，按“样本不足”处理，避免凭单点值下结论
        return True
    return actual < value


SAMPLE_LABELS = {"impression": "曝光", "click": "点击", "leads": "线索", "cost": "消耗"}


def sample_requirement(
    metric_key: str, metrics: dict[str, dict[str, Any]] | None = None
) -> tuple[str, float] | None:
    """该指标的最小样本要求（中文列名, 阈值），用于给建议写“验证前提”。"""
    metrics = metrics or load_metrics_config()
    metric = metrics.get(metric_key) or {}
    rule = sample_floor(metric_key, metric, {})
    if not rule:
        return None
    field, value = rule
    if value <= 0:
        return None
    return SAMPLE_LABELS.get(field, field), value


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
    baselines: dict[str, Any] | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """判定异常：固定 yaml 阈值兜底 + 账户自身基线偏离，用户显式阈值优先。

    baselines 来自 app.core.baselines.compute_baselines：
    - 命中 yaml 阈值的项会附带 baseline 分位数，供报告对照；
    - 未命中 yaml 但显著偏离自身近 N 天分布（>P75 且 >1.25×中位，或 <P25 且 <0.75×中位）
      的项补一条 kind=baseline 异常，避免"常年偏高对象漏报相对恶化"。
    """
    if not rows:
        return []

    metrics = metrics or load_metrics_config()
    thresholds = thresholds or {}
    dimension = str((baselines or {}).get("dimension") or "")
    by_object = (baselines or {}).get("by_object") or {}
    window = str((baselines or {}).get("window") or "")
    anomalies: list[dict[str, Any]] = []

    for row in rows:
        object_key = str(row.get(dimension)) if dimension and row.get(dimension) is not None else ""
        label = _object_label(row)
        for metric_key, metric in metrics.items():
            threshold = to_float(metric.get("threshold"))
            # 只覆盖本身有异常阈值的指标（cost/leads 等过滤型指标不参与异常判定）
            if threshold is None:
                continue
            op = metric.get("threshold_op") or "gt"
            user = thresholds.get(metric_key)
            if user and to_float(user.get("value")) is not None:
                threshold = float(user["value"])
                op = str(user.get("op") or op)
            value = _metric_value(metric_key, row)
            if value is None:
                continue
            # 小样本闸门：曝光/点击/线索量不够时不下越界结论
            if _sample_not_enough(metric_key, metric, row):
                continue

            breached = value > threshold if op == "gt" else value < threshold
            if not breached:
                continue

            if op == "gt":
                deviation = round(value / threshold, 2) if threshold else None
            else:
                deviation = round(threshold / value, 2) if value > 0 else None

            item = {
                "metric": metric_key,
                "metric_name": metric.get("display_name", metric_key),
                "object": label,
                "value": round(value, 4),
                "threshold": threshold,
                "threshold_op": op,
                "level": metric.get("level", "high" if op == "gt" else "low"),
                "unit": metric.get("unit", ""),
                "deviation": deviation,
                "stage": _STAGE_BY_METRIC.get(metric_key, ""),
            }
            stats = by_object.get(object_key, {}).get(metric_key)
            if stats:
                item["baseline"] = {**stats, "window": window}
            anomalies.append(item)
            if len(anomalies) >= limit:
                return anomalies

        # 自身基线偏离：补报"相对自己恶化/改善"的对象（yaml 未命中的才补）
        if object_key:
            own = by_object.get(object_key) or {}
            for metric_key, stats in own.items():
                if any(
                    item.get("metric") == metric_key and item.get("object") == label
                    for item in anomalies
                ):
                    continue
                metric = metrics.get(metric_key, {})
                op = metric.get("threshold_op") or "gt"
                value = _metric_value(metric_key, row)
                median = to_float(stats.get("median"))
                if value is None or not median:
                    continue
                if _sample_not_enough(metric_key, metric, row):
                    continue
                if op == "gt":
                    breached = value > to_float(stats.get("p75")) and value > median * 1.25
                    deviation = round(value / median, 2)
                else:
                    breached = value < to_float(stats.get("p25")) and value < median * 0.75
                    deviation = round(median / value, 2) if value > 0 else None
                if not breached:
                    continue
                anomalies.append(
                    {
                        "kind": "baseline",
                        "metric": metric_key,
                        "metric_name": metric.get("display_name", metric_key),
                        "object": label,
                        "value": round(value, 4),
                        "threshold": round(median, 4),
                        "threshold_op": op,
                        "level": metric.get("level", "high" if op == "gt" else "low"),
                        "unit": metric.get("unit", ""),
                        "deviation": deviation,
                        "baseline": {**stats, "window": window},
                        "stage": _STAGE_BY_METRIC.get(metric_key, ""),
                    }
                )
                if len(anomalies) >= limit:
                    return anomalies

        # 有消耗无线索，是典型投放事故
        cost = to_float(row.get("cost"))
        leads = to_float(row.get("leads"))
        if cost and cost > 0 and leads == 0:
            # 曝光/点击太小时不下"事故"结论，先补样本
            impression = to_float(row.get("impression")) or 0.0
            click = to_float(row.get("click")) or 0.0
            if impression and impression < _SAMPLE_RULES["cpm"][1]:
                pass
            elif click and click < _SAMPLE_RULES["cvr"][1]:
                pass
            else:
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
                        "stage": _STAGE_BY_METRIC["leads"],
                    }
                )
                if len(anomalies) >= limit:
                    return anomalies

    return anomalies
