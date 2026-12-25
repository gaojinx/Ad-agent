"""数据看板聚合：KPI、趋势、渠道、计划与异常。

只读查询 ad_stat / ad_plan，输出前端图表所需的扁平结构。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from app.core import db, targets
from app.core.anomalies import detect_anomalies

CHANNEL_LABELS = {
    "douyin": "抖音",
    "kuaishou": "快手",
    "xiaohongshu": "小红书",
}

ALLOWED_DAYS = (7, 30, 90)
MAX_RANGE_DAYS = 366


def _num(value: Any, digits: int = 2) -> float:
    try:
        return round(float(value or 0), digits)
    except (TypeError, ValueError):
        return 0.0


def _ratio(numerator: Any, denominator: Any, digits: int = 4) -> float | None:
    denominator_value = float(denominator or 0)
    if not denominator_value:
        return None
    return round(float(numerator or 0) / denominator_value, digits)


def _delta(current: float | None, previous: float | None) -> float | None:
    if previous is None or current is None or previous == 0:
        return None
    return round((current - previous) / abs(previous) * 100, 1)


def _derive(row: dict[str, Any]) -> dict[str, Any]:
    """在原始聚合字段上补齐口径指标。"""
    cost = _num(row.get("cost"))
    leads = _num(row.get("leads"))
    click = _num(row.get("click"))
    impression = _num(row.get("impression"))
    revenue = _num(row.get("revenue"))
    conversion = _num(row.get("conversion"))
    return {
        "cost": cost,
        "leads": leads,
        "click": click,
        "impression": impression,
        "revenue": revenue,
        "conversion": conversion,
        "cpl": _ratio(cost, leads, 2),
        "ctr": _ratio(click, impression, 4),
        "cvr": _ratio(conversion, click, 4),
        "roi": _ratio(revenue, cost, 2),
    }


def _totals(start: dt.date, end: dt.date) -> dict[str, Any]:
    _, rows = db.execute_select(
        "SELECT SUM(cost) AS cost, SUM(leads) AS leads, SUM(click) AS click, "
        "SUM(impression) AS impression, SUM(revenue) AS revenue, SUM(conversion) AS conversion "
        f"FROM ad_stat WHERE stat_date BETWEEN '{start.isoformat()}' AND '{end.isoformat()}'",
        max_rows=1,
    )
    return _derive(rows[0]) if rows else _derive({})


def _daily(start: dt.date, end: dt.date) -> list[dict[str, Any]]:
    _, rows = db.execute_select(
        "SELECT DATE_FORMAT(stat_date, '%Y-%m-%d') AS date, SUM(cost) AS cost, "
        "SUM(leads) AS leads, SUM(click) AS click, SUM(impression) AS impression, "
        "SUM(revenue) AS revenue, SUM(conversion) AS conversion "
        f"FROM ad_stat WHERE stat_date BETWEEN '{start.isoformat()}' AND '{end.isoformat()}' "
        "GROUP BY stat_date ORDER BY stat_date",
        max_rows=400,
    )
    return [
        {"date": str(row.get("date") or ""), **_derive(row)}
        for row in rows
    ]


def _channels(start: dt.date, end: dt.date) -> list[dict[str, Any]]:
    _, rows = db.execute_select(
        "SELECT p.channel AS channel, SUM(s.cost) AS cost, SUM(s.leads) AS leads, "
        "SUM(s.click) AS click, SUM(s.impression) AS impression, SUM(s.revenue) AS revenue, "
        "SUM(s.conversion) AS conversion "
        "FROM ad_stat s JOIN ad_plan p ON p.plan_id = s.plan_id "
        f"WHERE s.stat_date BETWEEN '{start.isoformat()}' AND '{end.isoformat()}' "
        "GROUP BY p.channel ORDER BY cost DESC",
        max_rows=50,
    )
    items = []
    for row in rows:
        derived = _derive(row)
        channel = str(row.get("channel") or "")
        items.append(
            {
                "channel": channel,
                "label": CHANNEL_LABELS.get(channel, channel or "未知"),
                **{key: derived[key] for key in ("cost", "leads", "cpl", "ctr", "roi")},
            }
        )
    return items


def _creative_counts_by_plan() -> dict[tuple[str, str], int]:
    """按 (计划名, 渠道) 统计创意数（M13：计划明细创意数量下钻）。"""
    creative_counts: dict[tuple[str, str], int] = {}
    try:
        _, rows = db.execute_select(
            "SELECT p.plan_name AS plan_name, p.channel AS channel, COUNT(*) AS cnt "
            "FROM ad_creative c JOIN ad_plan p ON p.plan_id = c.plan_id "
            "GROUP BY p.plan_name, p.channel",
            max_rows=500,
        )
        for row in rows:
            key = (str(row.get("plan_name") or ""), str(row.get("channel") or ""))
            creative_counts[key] = int(_num(row.get("cnt")))
    except Exception:  # noqa: BLE001 - 统计失败不影响主看板
        return creative_counts
    return creative_counts


def _plans(start: dt.date, end: dt.date, limit: int = 12) -> list[dict[str, Any]]:
    _, rows = db.execute_select(
        "SELECT p.plan_name AS plan_name, p.channel AS channel, SUM(s.cost) AS cost, "
        "SUM(s.leads) AS leads, SUM(s.click) AS click, SUM(s.impression) AS impression, "
        "SUM(s.revenue) AS revenue, SUM(s.conversion) AS conversion "
        "FROM ad_stat s JOIN ad_plan p ON p.plan_id = s.plan_id "
        f"WHERE s.stat_date BETWEEN '{start.isoformat()}' AND '{end.isoformat()}' "
        "GROUP BY p.plan_name, p.channel ORDER BY cost DESC "
        f"LIMIT {int(limit)}",
        max_rows=int(limit),
    )
    creative_counts = _creative_counts_by_plan()
    items = []
    for row in rows:
        derived = _derive(row)
        channel = str(row.get("channel") or "")
        plan_name = str(row.get("plan_name") or "")
        counts_key = (plan_name, channel)
        items.append(
            {
                "plan_name": plan_name,
                "channel": channel,
                "channel_label": CHANNEL_LABELS.get(channel, channel),
                "creative_count": creative_counts.get(counts_key, 0),
                **{
                    field: derived[field]
                    for field in ("cost", "leads", "cpl", "ctr", "cvr", "roi")
                },
            }
        )
    return items


def _anomalies(plans: list[dict[str, Any]], limit: int = 12) -> list[dict[str, Any]]:
    detected = detect_anomalies(plans, limit=limit * 3)
    items = [
        {
            "metric": item.get("metric", ""),
            "metric_label": item.get("metric_name") or item.get("metric", ""),
            "object": item.get("object", "整体"),
            "value": item.get("value", 0),
            "threshold": item.get("threshold", 0),
            "threshold_op": item.get("threshold_op", "gt"),
            "kind": item.get("kind", ""),
            "level": item.get("level", "high"),
            "ratio": item.get("deviation"),
            "unit": item.get("unit", ""),
        }
        for item in detected
    ]
    items.sort(key=lambda item: (item["level"] != "high", -(item["ratio"] or 0)))
    return items[:limit]


def _kpis(current: dict[str, Any], previous: dict[str, Any]) -> list[dict[str, Any]]:
    cost = current["cost"]
    cost_display = f"{cost / 10000:.1f} 万元" if cost >= 10000 else f"{cost:.2f} 元"
    return [
        {
            "key": "cost",
            "label": "消耗",
            "value": cost,
            "display": cost_display,
            "unit": "元",
            "good_when": "up",
            "delta": _delta(cost, previous["cost"]),
        },
        {
            "key": "leads",
            "label": "线索数",
            "value": current["leads"],
            "display": f"{int(current['leads']):,}",
            "unit": "条",
            "good_when": "up",
            "delta": _delta(current["leads"], previous["leads"]),
        },
        {
            "key": "cpl",
            "label": "线索成本",
            "value": current["cpl"] or 0,
            "display": f"{current['cpl']:.2f}" if current["cpl"] is not None else "-",
            "unit": "元",
            "good_when": "down",
            "delta": _delta(current["cpl"], previous["cpl"]),
        },
        {
            "key": "roi",
            "label": "投产比",
            "value": current["roi"] or 0,
            "display": f"{current['roi']:.2f}" if current["roi"] is not None else "-",
            "unit": "",
            "good_when": "up",
            "delta": _delta(current["roi"], previous["roi"]),
        },
        {
            "key": "ctr",
            "label": "点击率",
            "value": current["ctr"] or 0,
            "display": f"{(current['ctr'] or 0) * 100:.2f}%",
            "unit": "%",
            "good_when": "up",
            "delta": _delta(current["ctr"], previous["ctr"]),
        },
        {
            "key": "cvr",
            "label": "转化率",
            "value": current["cvr"] or 0,
            "display": f"{(current['cvr'] or 0) * 100:.2f}%",
            "unit": "%",
            "good_when": "up",
            "delta": _delta(current["cvr"], previous["cvr"]),
        },
    ]


def _empty(days: int, start: dt.date | None = None, end: dt.date | None = None) -> dict[str, Any]:
    return {
        "ok": True,
        "days": days,
        "start_date": start.isoformat() if start else "",
        "end_date": end.isoformat() if end else "",
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "kpis": _kpis(_derive({}), _derive({})),
        "trend": [],
        "channels": [],
        "plans": [],
        "anomalies": [],
        "targets": [],
    }


def _parse_range(start_date: str | None, end_date: str | None) -> tuple[dt.date, dt.date] | None:
    """解析自定义区间；两端都为空表示按预设天数取。"""
    if not start_date and not end_date:
        return None
    if not start_date or not end_date:
        raise ValueError("start_date 与 end_date 需要同时提供")
    try:
        start = dt.date.fromisoformat(str(start_date)[:10])
        end = dt.date.fromisoformat(str(end_date)[:10])
    except ValueError as exc:
        raise ValueError("日期格式应为 YYYY-MM-DD") from exc
    if end < start:
        start, end = end, start
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise ValueError(f"自定义区间最长 {MAX_RANGE_DAYS} 天")
    return start, end


def build_summary(
    days: int = 7,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """返回看板聚合结果。

    默认按数据表最大日期向前取 N 天；传 start_date/end_date 时严格按自定义区间统计，
    上期取等长且紧邻的前一段，用于环比。
    """
    custom = _parse_range(start_date, end_date)
    if custom:
        start, end = custom
        days = (end - start).days + 1
    else:
        if days not in ALLOWED_DAYS:
            days = 7
        _, anchor_rows = db.execute_select(
            "SELECT MAX(stat_date) AS anchor FROM ad_stat", max_rows=1
        )
        anchor_raw = anchor_rows[0].get("anchor") if anchor_rows else None
        if not anchor_raw:
            return _empty(days)
        end = dt.date.fromisoformat(str(anchor_raw))
        start = end - dt.timedelta(days=days - 1)

    previous_end = start - dt.timedelta(days=1)
    previous_start = previous_end - dt.timedelta(days=days - 1)

    current = _totals(start, end)
    previous = _totals(previous_start, previous_end)
    plans = _plans(start, end)
    try:
        # 目标按自身周期（月/周/自定义）评估，参照日取看板区间结束日
        target_rows = targets.evaluate_targets(ref_date=end)
    except Exception:  # noqa: BLE001 - 目标表未初始化/取数失败不影响看板主体
        target_rows = []

    return {
        "ok": True,
        "days": days,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "kpis": _kpis(current, previous),
        "trend": _daily(start, end),
        "channels": _channels(start, end),
        "plans": plans,
        "anomalies": _anomalies(plans),
        "targets": target_rows,
    }
