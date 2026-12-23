"""预算建议（只读建议卡）：基于确定性规则给出 降/观察/稳/加 四档建议与理由。

明确边界：本 Agent 不做自动调价 / 改预算——建议只输出「怎么调 + 为什么 + 预期影响」，
由优化师在投放平台人工执行。规则全部确定性可单测：

- 加预算：ROI ≥ 放量线（盈亏线 × 放量倍数）且 CPL 未超阈值且环比未大幅下滑；
- 降预算：ROI 已低于盈亏线，或 CPL 超阈值 30% 以上；
- 观察：信号矛盾（ROI 达标但环比明显下滑，或 CPL 略超但 ROI 健康）；
- 稳：其余情况。
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from app.core import db

# 放量倍数：ROI 达到盈亏线的该倍数以上才建议加预算
SCALE_MULTIPLIER = 1.5
# CPL 超过阈值该比例以上建议降预算
CPL_REDUCE_RATIO = 1.3
# 环比下滑超过该比例视为明显下滑
DELTA_FALL = -0.30
# 参与建议的最低窗口消耗（元）
MIN_COST = 100.0

ACTION_LABELS = {
    "scale": "加预算",
    "hold": "保持",
    "watch": "观察",
    "reduce": "降预算",
}


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _ratio(numerator: Any, denominator: Any, digits: int = 4) -> float | None:
    denominator_value = float(denominator or 0)
    if not denominator_value:
        return None
    return round(float(numerator or 0) / denominator_value, digits)


def _thresholds() -> tuple[float, float]:
    """(roi_floor, cpl_threshold) 取自指标口径配置。"""
    try:
        from app.core.meta_store import load_metrics_config

        metrics = load_metrics_config()
        roi_floor = float(metrics.get("roi", {}).get("threshold") or 1.2)
        cpl_threshold = float(metrics.get("cpl", {}).get("threshold") or 120)
        return roi_floor, cpl_threshold
    except Exception:  # noqa: BLE001
        return 1.2, 120.0


def _plan_rows(start: date, end: date) -> list[dict[str, Any]]:
    _, rows = db.execute_select(
        "SELECT p.plan_id AS plan_id, p.plan_name AS plan_name, p.channel AS channel, "
        "p.budget AS budget, SUM(s.cost) AS cost, SUM(s.leads) AS leads, "
        "SUM(s.revenue) AS revenue, SUM(s.impression) AS impression, SUM(s.click) AS click "
        "FROM ad_plan p LEFT JOIN ad_stat s ON s.plan_id = p.plan_id "
        f"AND s.stat_date BETWEEN '{start.isoformat()}' AND '{end.isoformat()}' "
        "GROUP BY p.plan_id, p.plan_name, p.channel, p.budget",
        max_rows=500,
    )
    return [dict(row) for row in rows]


def _metrics(row: dict[str, Any]) -> dict[str, Any]:
    cost = _num(row.get("cost"))
    return {
        "cost": round(cost, 2),
        "leads": int(_num(row.get("leads"))),
        "roi": _ratio(row.get("revenue"), cost, 2),
        "cpl": _ratio(cost, row.get("leads"), 2),
    }


def _verdict(
    current: dict[str, Any],
    previous: dict[str, Any],
    roi_floor: float,
    cpl_threshold: float,
) -> tuple[str, list[str], list[str]]:
    """返回 (动作, 理由列表, 预期影响列表)。"""
    roi = current.get("roi")
    cpl = current.get("cpl")
    scale_line = roi_floor * SCALE_MULTIPLIER
    reasons: list[str] = []
    impact: list[str] = []

    if current["cost"] < MIN_COST:
        return "watch", [f"窗口消耗仅 ¥{current['cost']:.0f}，样本太小，先观察再调"], ["维持现预算，跑够数据再评估"]

    roi_bad = roi is not None and roi < roi_floor
    roi_scale = roi is not None and roi >= scale_line
    cpl_bad = cpl is not None and cpl > cpl_threshold * CPL_REDUCE_RATIO
    cpl_ok = cpl is not None and cpl <= cpl_threshold
    cost_delta = (
        (current["cost"] - previous["cost"]) / previous["cost"]
        if previous["cost"]
        else None
    )
    falling = cost_delta is not None and cost_delta <= DELTA_FALL

    if roi_bad or cpl_bad:
        action = "reduce"
        if roi_bad:
            reasons.append(f"ROI {roi} 低于盈亏线 {roi_floor}")
            impact.append("按 10%~20% 递减预算，把量让给高 ROI 计划")
        if cpl_bad:
            reasons.append(f"CPL ¥{cpl} 超过阈值 ¥{cpl_threshold} 的 30%")
            impact.append("优先排查定向与素材，3 天无改善继续降")
        return action, reasons, impact

    if roi_scale and cpl_ok and not falling:
        action = "scale"
        reasons.append(f"ROI {roi} 达到放量线 {scale_line:g} 且 CPL ¥{cpl} 健康")
        if cost_delta is not None and cost_delta > 0:
            reasons.append(f"环比消耗 +{cost_delta * 100:.0f}% 仍保持盈利")
        impact.append("可按 10%~20% 幅度逐步加预算，每次观察 2~3 天")
        return action, reasons, impact

    if falling and roi is not None and roi < scale_line:
        action = "watch"
        reasons.append(f"环比消耗 {cost_delta * 100:.0f}%，量在收缩")
        impact.append("先排查是否素材衰退或出价竞争力下降，再决定加减")
        return action, reasons, impact

    action = "hold"
    if roi is not None:
        reasons.append(f"ROI {roi} 处于盈亏区间内")
    if cpl is not None:
        reasons.append(f"CPL ¥{cpl} 未超阈值")
    impact.append("保持当前预算与节奏")
    return action, reasons or ["各项指标处于正常区间"], impact


def _plan_fatigue() -> dict[int, dict[str, Any]]:
    """计划 → 衰退/待换新创意信息，供加预算建议交叉降档。

    预算建议（计划口径）与素材生命周期（创意口径）读同一批 ad_stat 数据；
    若不交叉校验，同一天可能一边说「该计划该加预算」、一边说「该计划
    主力创意待换新」——两条建议互相打架。这里把生命周期结论折算到计划
    维度：计划内创意衰退中时不建议加预算，先换素材再放量。
    """
    from app.core.material_lifecycle import creative_stages

    try:
        stages = creative_stages()
    except Exception:  # noqa: BLE001 - 生命周期模块异常时预算建议照常输出
        return {}
    if not stages:
        return {}
    _, rows = db.execute_select(
        "SELECT creative_id, plan_id, title FROM ad_creative", max_rows=2000
    )
    result: dict[int, dict[str, Any]] = {}
    for row in rows:
        creative_id = int(row.get("creative_id") or 0)
        info = stages.get(creative_id)
        if info is None or info.get("stage") not in {"declining", "exhausted"}:
            continue
        plan_id = int(row.get("plan_id") or 0)
        if plan_id <= 0:
            continue
        entry = result.setdefault(plan_id, {"items": []})
        entry["items"].append(
            {
                "creative_id": creative_id,
                "title": str(row.get("title") or "") or str(creative_id),
                "stage": info.get("stage"),
                "stage_label": info.get("stage_label") or info.get("stage"),
                "roi_decay": info.get("roi_decay"),
                "recent_cost": _num(info.get("recent_cost")),
            }
        )
    return result


def build_suggestions(*, days: int = 7) -> dict[str, Any]:
    """近 N 天 vs 上一等长周期的计划级预算建议（确定性规则，不调用模型）。"""
    _, anchor_rows = db.execute_select(
        "SELECT MAX(stat_date) AS anchor FROM ad_stat", max_rows=1
    )
    anchor_raw = anchor_rows[0].get("anchor") if anchor_rows else None
    if not anchor_raw:
        return {"ok": True, "items": [], "summary": {}, "note": "暂无投放数据"}
    anchor = date.fromisoformat(str(anchor_raw)[:10])
    current_start = anchor - timedelta(days=days - 1)
    previous_end = current_start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=days - 1)

    roi_floor, cpl_threshold = _thresholds()
    current_rows = _plan_rows(current_start, anchor)
    previous_map = {
        int(row["plan_id"]): _metrics(row) for row in _plan_rows(previous_start, previous_end)
    }

    channel_labels = {"douyin": "抖音", "kuaishou": "快手", "xiaohongshu": "小红书"}
    plan_fatigue = _plan_fatigue()
    # 分渠道阈值：metrics.yaml 的 platforms 覆盖，缺省回全局线（不配时行为不变）
    platform_lines: dict[str, dict[str, Any]] = {}

    def _channel_thresholds(channel: str) -> tuple[float, float]:
        """按渠道取盈亏线 / CPL 阈值，并把生效的平台线记录进 platform_lines。"""
        from app.core.meta_store import platform_threshold

        roi_override = platform_threshold("roi", channel)
        cpl_override = platform_threshold("cpl", channel)
        if channel and (roi_override is not None or cpl_override is not None):
            platform_lines.setdefault(
                channel,
                {
                    "label": channel_labels.get(channel, channel),
                    "roi_floor": roi_override or roi_floor,
                    "cpl_threshold": cpl_override or cpl_threshold,
                },
            )
        return (roi_override or roi_floor, cpl_override or cpl_threshold)

    items: list[dict[str, Any]] = []
    for row in current_rows:
        current = _metrics(row)
        if current["cost"] <= 0:
            continue
        previous = previous_map.get(int(row["plan_id"]), {"cost": 0, "leads": 0, "roi": None, "cpl": None})
        channel = str(row.get("channel") or "")
        line_roi_floor, line_cpl_threshold = _channel_thresholds(channel)
        action, reasons, impact = _verdict(current, previous, line_roi_floor, line_cpl_threshold)
        if action == "scale":
            # 交叉降档：计划内创意衰退中时先换素材再放量，避免两条建议打架
            fatigue = plan_fatigue.get(int(row.get("plan_id") or 0)) or {}
            tired = sorted(
                fatigue.get("items") or [], key=lambda x: -_num(x.get("recent_cost"))
            )[:2]
            if tired:
                names = "、".join(str(item["title"]) for item in tired)
                action = "watch"
                reasons.append(f"计划内素材衰退中（{names}），ROI 达标但素材在走下坡路")
                impact.append("先在素材分析 → 素材健康度生成换新需求，替换后再考虑加预算")
        items.append(
            {
                "plan_id": int(row.get("plan_id") or 0),
                "plan_name": str(row.get("plan_name") or ""),
                "channel": channel,
                "channel_label": channel_labels.get(channel, channel or "未知"),
                "budget": _num(row.get("budget")),
                "action": action,
                "action_label": ACTION_LABELS[action],
                "reasons": reasons,
                "impact": impact,
                "metrics": current,
                "previous_cost": previous["cost"],
                "date_start": current_start.isoformat(),
                "date_end": anchor.isoformat(),
            }
        )

    order = {"reduce": 0, "scale": 1, "watch": 2, "hold": 3}
    items.sort(key=lambda item: (order[item["action"]], -item["metrics"]["cost"]))
    summary = {
        action: sum(1 for item in items if item["action"] == action)
        for action in ACTION_LABELS
    }
    return {
        "ok": True,
        "days": days,
        "date_start": current_start.isoformat(),
        "date_end": anchor.isoformat(),
        "roi_floor": roi_floor,
        "cpl_threshold": cpl_threshold,
        # 有平台覆盖时透出各渠道生效线（不配 platforms 时为空，行为不变）
        "platform_thresholds": platform_lines,
        "summary": {**summary, "total": len(items)},
        "items": items,
        "note": "建议为只读参考：请在投放平台人工执行调整，本系统不代操作",
    }
