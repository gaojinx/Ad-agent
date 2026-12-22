"""素材生命周期监控：起量 / 稳定 / 衰退 / 待换新 四阶段与换新提醒。

素材效果会随消耗自然衰减（素材疲劳），等 ROI 跌穿阈值再换新就晚了。
以每条创意自身「起量期（首个 7 个投放日）」为基准，对比近 3 天表现：

- roi_decay  = (起量期 ROI − 近期 ROI) / 起量期 ROI
- 阶段判定：投放史 <7 天=新品；decay<15%=稳定；15%~35%=衰退；>35% 或
  近期 ROI 已低于盈亏线=待换新；
- days_to_floor：按投放史逐日 ROI 线性外推跌破盈亏线的天数（粗估，仅排序参考）。

换新提醒写入管理员站内通知（与指标巡检同机制），同日去重。
"""

from __future__ import annotations

import logging
import threading
from datetime import date, timedelta
from typing import Any

from app.config import BASE_DIR
from app.core import db

logger = logging.getLogger(__name__)

STATE_FILE = BASE_DIR / "config" / "material_lifecycle_state.json"
# 状态文件读-改-写锁：调度线程 / 手动检查 / 登记替换并发时不互相覆盖
_STATE_LOCK = threading.Lock()
# 参与判定的最低近期消耗（元）：低于该值波动过大，不下衰退结论
MIN_RECENT_COST = 50.0
RECENT_DAYS = 3
LAUNCH_DAYS = 7
DECAY_WARN = 0.15
DECAY_CRITICAL = 0.35
# 同一创意换新提醒的冷却天数（持续衰退不每日重发）
ALERT_COOLDOWN_DAYS = 3

STAGE_LABELS = {
    "new": "新品期",
    "stable": "稳定期",
    "declining": "衰退期",
    "exhausted": "待换新",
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


def _roi_floor() -> float:
    try:
        from app.core.meta_store import load_metrics_config

        threshold = load_metrics_config().get("roi", {}).get("threshold")
        return float(threshold) if threshold is not None else 1.2
    except Exception:  # noqa: BLE001 - 配置异常用默认盈亏线
        return 1.2


def _query(sql: str, max_rows: int = 2000) -> list[dict[str, Any]]:
    _, rows = db.execute_select(sql, max_rows=max_rows)
    return [dict(row) for row in rows]


def _daily_rows() -> list[dict[str, Any]]:
    """全部创意的逐日聚合（creative_id, stat_date, cost, leads, revenue, click, impression）。"""
    return _query(
        "SELECT creative_id, stat_date, SUM(cost) AS cost, SUM(leads) AS leads, "
        "SUM(revenue) AS revenue, SUM(click) AS click, SUM(impression) AS impression "
        "FROM ad_stat GROUP BY creative_id, stat_date ORDER BY creative_id, stat_date"
    )


def _aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    cost = sum(_num(row.get("cost")) for row in rows)
    # roi 在零消耗（停投/空窗口）时返回 None 而不是 0.0：
    # 0.0 会把「没投放」误判成「跌破盈亏线」
    return {
        "cost": round(cost, 2),
        "leads": sum(_num(row.get("leads")) for row in rows),
        "revenue": round(sum(_num(row.get("revenue")) for row in rows), 2),
        "roi": _ratio(sum(_num(row.get("revenue")) for row in rows), cost, 2),
        "cpl": _ratio(cost, sum(_num(row.get("leads")) for row in rows), 2),
    }


def _extrapolate_days_to_floor(
    daily: list[dict[str, Any]], roi_floor: float
) -> int | None:
    """按逐日 ROI 线性拟合外推跌破盈亏线的天数；数据不足或不满足下降趋势返回 None。"""
    points: list[tuple[int, float]] = []
    for index, row in enumerate(daily):
        day_roi = _ratio(row.get("revenue"), row.get("cost"), 4)
        if day_roi is None:
            continue
        points.append((index, day_roi))
    if len(points) < 5:
        return None
    n = len(points)
    mean_x = sum(x for x, _y in points) / n
    mean_y = sum(y for _x, y in points) / n
    variance = sum((x - mean_x) ** 2 for x, _y in points)
    if variance == 0:
        return None
    slope = sum((x - mean_x) * (y - mean_y) for x, y in points) / variance
    intercept = mean_y - slope * mean_x
    if slope >= 0 or intercept + slope * (n - 1) <= roi_floor:
        return None  # 无下降趋势，或已经低于盈亏线（阶段判定会兜住）
    remaining = (intercept + slope * (n - 1) - roi_floor) / -slope
    return max(1, min(90, round(remaining)))


def _stage_items(days: int = 7) -> tuple[date | None, dict[int, dict[str, Any]]]:
    """核心判定：数据锚点 + creative_id → 阶段效果数据（不含素材关联/标题元信息）。

    抽成独立函数供两处共用同一套口径：
    - lifecycle_overview：补素材关联与标题后输出总览；
    - creative_stages：预算建议等下游按创意维度直接消费阶段数据。
    """
    rows = _daily_rows()
    if not rows:
        return None, {}

    by_creative: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        by_creative.setdefault(int(row.get("creative_id") or 0), []).append(row)

    anchor_raw = max(str(row.get("stat_date")) for row in rows)
    anchor = date.fromisoformat(anchor_raw[:10])
    window_start = anchor - timedelta(days=days - 1)
    recent_start = anchor - timedelta(days=RECENT_DAYS - 1)
    roi_floor = _roi_floor()

    stage_map: dict[int, dict[str, Any]] = {}
    for creative_id, daily in by_creative.items():
        in_window = [
            row
            for row in daily
            if date.fromisoformat(str(row.get("stat_date"))[:10]) >= window_start
        ]
        if not in_window:
            continue
        recent_rows = [
            row
            for row in daily
            if date.fromisoformat(str(row.get("stat_date"))[:10]) >= recent_start
        ]
        recent_cost = sum(_num(row.get("cost")) for row in recent_rows)
        launch = _aggregate(daily[:LAUNCH_DAYS])
        recent = _aggregate(recent_rows)
        if recent_cost < MIN_RECENT_COST and launch["cost"] < MIN_RECENT_COST:
            continue

        launch_roi = launch["roi"]
        recent_roi = recent["roi"]
        # 近期消耗不足门槛：不下衰退结论（停投/预算收缩的小样本噪音），
        # 停投创意（近期零消耗、roi=None）同样只会落在 new/stable
        roi_decay: float | None = None
        if launch_roi and recent_roi is not None and recent_cost >= MIN_RECENT_COST:
            roi_decay = round((launch_roi - recent_roi) / launch_roi, 4)

        if len(daily) < LAUNCH_DAYS:
            stage = "new"
        elif roi_decay is None:
            stage = "stable"
        elif recent_roi is not None and recent_roi < roi_floor and launch_roi >= roi_floor:
            stage = "exhausted"
        elif roi_decay >= DECAY_CRITICAL:
            stage = "exhausted"
        elif roi_decay >= DECAY_WARN:
            stage = "declining"
        else:
            stage = "stable"

        stage_map[creative_id] = {
            "stage": stage,
            "stage_label": STAGE_LABELS[stage],
            "active_days": len(daily),
            "launch": launch,
            "recent": recent,
            "recent_cost": round(recent_cost, 2),
            "roi_decay": roi_decay,
            "cpl_rise": (
                round((recent["cpl"] - launch["cpl"]) / launch["cpl"], 4)
                if launch["cpl"] and recent["cpl"]
                else None
            ),
            "days_to_floor": _extrapolate_days_to_floor(daily, roi_floor),
        }
    return anchor, stage_map


def creative_stages(*, days: int = 7) -> dict[int, dict[str, Any]]:
    """公开口径：创意 → 当前生命周期阶段效果数据（供预算建议等下游消费）。"""
    return _stage_items(days)[1]


def lifecycle_overview(*, days: int = 7) -> dict[str, Any]:
    """素材生命周期总览：近期有消耗的创意按四阶段归类 + 换新优先级。"""
    anchor, stage_map = _stage_items(days)
    if not stage_map:
        # 空数据早退也要带全字段：前端模板无条件访问 need_refresh / decay_thresholds
        return {
            "ok": True,
            "days": days,
            "anchor_date": anchor.isoformat() if anchor else "",
            "roi_floor": _roi_floor(),
            "decay_thresholds": {"warn": DECAY_WARN, "critical": DECAY_CRITICAL},
            "min_recent_cost": MIN_RECENT_COST,
            "summary": {key: 0 for key in STAGE_LABELS},
            "items": [],
            "need_refresh": [],
        }

    from app.core.material_performance import _linked_materials

    try:
        linked = _linked_materials()
    except Exception:  # noqa: BLE001 - 素材库异常不影响生命周期判定
        linked = {}

    items: list[dict[str, Any]] = []
    for creative_id, base in stage_map.items():
        material = linked.get(creative_id)
        items.append(
            {
                **base,
                "creative_id": creative_id,
                "title": (material or {}).get("name") or "",
                "creative_title": "",
                "material_id": (material or {}).get("id") or "",
                "material_name": (material or {}).get("name") or "",
                "linked": material is not None,
            }
        )

    meta = {
        int(row["creative_id"]): str(row.get("title") or "")
        for row in _query(
            "SELECT creative_id, title FROM ad_creative", max_rows=1000
        )
    }
    for item in items:
        item["creative_title"] = meta.get(item["creative_id"], "")
        if not item["title"]:
            item["title"] = item["creative_title"] or str(item["creative_id"])

    order = {"exhausted": 0, "declining": 1, "stable": 2, "new": 3}
    items.sort(key=lambda item: (order[item["stage"]], -_num(item.get("recent_cost"))))

    summary = {
        stage: sum(1 for item in items if item["stage"] == stage)
        for stage in STAGE_LABELS
    }
    return {
        "ok": True,
        "days": days,
        "anchor_date": anchor.isoformat() if anchor else "",
        "roi_floor": _roi_floor(),
        "decay_thresholds": {"warn": DECAY_WARN, "critical": DECAY_CRITICAL},
        "min_recent_cost": MIN_RECENT_COST,
        "summary": summary,
        "items": items,
        "need_refresh": [
            {**item, "brief": refresh_brief(item)}
            for item in items
            if item["stage"] in {"declining", "exhausted"}
        ][:12],
    }


def refresh_brief(item: dict[str, Any]) -> str:
    """衰退/待换新创意的换新需求一句话，供工坊 AI 生成分镜预填。"""
    title = item.get("creative_title") or item.get("title") or str(item.get("creative_id"))
    launch_roi = _num((item.get("launch") or {}).get("roi"))
    decay = item.get("roi_decay")
    parts = [f"替换衰退素材「{title}」"]
    if launch_roi:
        parts.append(f"它起量期 ROI 曾达 {launch_roi:g}")
    if decay is not None:
        parts.append(f"近期已衰减 {decay * 100:.0f}%")
    parts.append("请生成一条同品类新投流素材：换新的前 3 秒钩子、保留原卖点结构、节奏 1.5~4 秒/镜、结尾明确行动引导")
    return "，".join(parts[:-1]) + "。" + parts[-1] + "。"


# ---------------------------------------------------------------- 每日换新提醒
def _load_state() -> dict[str, Any]:
    try:
        import json

        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(state: dict[str, Any]) -> None:
    import json

    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp = STATE_FILE.with_suffix(".json.tmp")
        temp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        temp.replace(STATE_FILE)
    except OSError:
        logger.warning("素材生命周期状态写入失败", exc_info=True)


def check_declining(*, notify: bool = True, force: bool = False) -> dict[str, Any]:
    """每日检查：新进入衰退/待换新的创意写入管理员站内通知，同日去重。"""
    result = lifecycle_overview()
    with _STATE_LOCK:
        return _check_declining_locked(result, notify=notify, force=force)


def _check_declining_locked(
    result: dict[str, Any], *, notify: bool, force: bool
) -> dict[str, Any]:
    state = _load_state()
    today = result.get("anchor_date") or ""
    if not force and state.get("last_check_date") == today:
        return {"ok": True, "notified": 0, "skipped": True, "summary": result.get("summary")}

    refreshed = result.get("need_refresh") or []
    # alerted: creative_id -> 上次提醒日期；同一创意 ALERT_COOLDOWN_DAYS 天内不重发，
    # 避免持续衰退的素材每天刷屏
    alerted: dict[str, str] = state.get("alerted") if isinstance(state.get("alerted"), dict) else {}
    cooldown_cutoff = (
        (date.fromisoformat(today) - timedelta(days=ALERT_COOLDOWN_DAYS)).isoformat()
        if today
        else ""
    )
    fresh = [
        item
        for item in refreshed
        if str(alerted.get(str(item["creative_id"]), "")) < cooldown_cutoff
    ]

    notified = 0
    if notify and fresh:
        from app.core import notices
        from app.core.metric_alerts import _admin_owners  # noqa: SLF001 - 复用巡检接收人口径

        owners = _admin_owners() or ["local"]
        for item in fresh:
            stage = item["stage_label"]
            decay = item.get("roi_decay")
            decay_text = f"，较起量期衰减 {decay * 100:.0f}%" if decay is not None else ""
            title = f"素材{stage}：{item['creative_title'] or item['title']}"
            detail = (
                f"近 3 天消耗 ¥{item['recent_cost']:.0f}、ROI {item['recent']['roi']}"
                f"{decay_text}，建议准备换新素材（可在素材分析 → 素材健康度一键生成换新需求）"
            )
            for owner in owners:
                try:
                    notices.add_notice(owner, "anomaly", title[:200], detail[:500])
                    notified += 1
                except Exception as exc:  # noqa: BLE001
                    logger.warning("素材换新通知写入失败：%s", exc)
            alerted[str(item["creative_id"])] = today

    # 冷却期之外且 30 天内提醒过的记录保留（冷却判断需要历史日期）
    cutoff = (date.fromisoformat(today) - timedelta(days=30)).isoformat() if today else ""
    alerted = {key: value for key, value in alerted.items() if str(value) >= cutoff}
    _save_state({"last_check_date": today, "alerted": alerted})
    return {
        "ok": True,
        "notified": notified,
        "new_count": len(fresh),
        "summary": result.get("summary"),
        "skipped": False,
    }


# ---------------------------------------------------------------- 换新替换回访
# 新创意投放满 REVISIT_DAYS 个投放日后，对比新旧创意「首个 7 投放日」口径，回访换新是否成功
REVISIT_DAYS = LAUNCH_DAYS


def _creative_titles() -> dict[int, str]:
    rows = _query("SELECT creative_id, title FROM ad_creative", max_rows=2000)
    return {int(row["creative_id"]): str(row.get("title") or "") for row in rows}


def _first_stat_dates() -> dict[int, date]:
    """各创意首个投放日（替换回访需要新创意投满 REVISIT_DAYS 天）。"""
    rows = _query(
        "SELECT creative_id, MIN(stat_date) AS first_day FROM ad_stat "
        "GROUP BY creative_id",
        max_rows=2000,
    )
    result: dict[int, date] = {}
    for row in rows:
        raw = row.get("first_day")
        if raw:
            try:
                result[int(row["creative_id"])] = date.fromisoformat(str(raw)[:10])
            except ValueError:
                continue
    return result


def _window_metrics(
    creative_id: int, start: date, end: date, title: str
) -> dict[str, Any] | None:
    """单创意 [start, end] 窗口聚合，字段口径对齐 ab_stats.verdict 消费。"""
    rows = _query(
        "SELECT SUM(cost) AS cost, SUM(impression) AS impression, SUM(click) AS click, "
        "SUM(conversion) AS conversion, SUM(leads) AS leads, SUM(revenue) AS revenue "
        f"FROM ad_stat WHERE creative_id = {int(creative_id)} "
        f"AND stat_date BETWEEN '{start.isoformat()}' AND '{end.isoformat()}'",
        max_rows=1,
    )
    row = rows[0] if rows else {}
    cost = _num(row.get("cost"))
    if cost <= 0:
        return None
    return {
        "title": title,
        "creative_title": title,
        "cost": round(cost, 2),
        "impression": int(_num(row.get("impression"))),
        "click": int(_num(row.get("click"))),
        "conversion": int(_num(row.get("conversion"))),
        "roi": _ratio(row.get("revenue"), cost, 2),
        "cpl": _ratio(cost, row.get("leads"), 2),
    }


def record_replacement(old_creative_id: int, new_creative_id: int) -> dict[str, Any]:
    """登记换新替换关系（old → new）：此后每日回访，新创意投满 7 天做新旧对比。

    换新提醒的最后一环：衰退创意生成新素材、绑新创意投放后，在这里标记
    「谁替换了谁」，系统自动在新素材跑满一周时对比新旧创意并回写通知。
    """
    old_id, new_id = int(old_creative_id), int(new_creative_id)
    if old_id == new_id:
        raise ValueError("新旧创意不能相同")
    titles = _creative_titles()
    for label, cid in (("旧创意", old_id), ("新创意", new_id)):
        if cid not in titles:
            raise ValueError(f"{label} {cid} 不在投放创意中，请确认创意 ID")

    with _STATE_LOCK:
        state = _load_state()
        replacements = (
            state.get("replacements")
            if isinstance(state.get("replacements"), dict)
            else {}
        )
        replacements[str(old_id)] = {
            "new_creative_id": new_id,
            "since": date.today().isoformat(),
            "reported": False,
        }
        # 同一新创意再次替换别的旧创意时，旧记录一并清理，避免重复回访
        replacements = {
            key: info
            for key, info in replacements.items()
            if int(info.get("new_creative_id") or 0) != new_id or key == str(old_id)
        }
        state["replacements"] = replacements
        _save_state(state)
    return {
        "ok": True,
        "old_creative_id": old_id,
        "new_creative_id": new_id,
        "revisit_days": REVISIT_DAYS,
        "note": f"新创意投满 {REVISIT_DAYS} 个投放日后自动对比新旧创意并写通知",
    }


def check_replacements(*, notify: bool = True) -> dict[str, Any]:
    """回访已登记替换：新创意投满 REVISIT_DAYS 天后做新旧对比（起量期口径），结论写通知（一次性）。"""
    from app.core import ab_stats

    with _STATE_LOCK:
        state = _load_state()
        replacements = (
            state.get("replacements")
            if isinstance(state.get("replacements"), dict)
            else {}
        )
    if not replacements:
        return {"ok": True, "checked": 0, "reported": 0}

    anchor_raw_rows = _query("SELECT MAX(stat_date) AS anchor FROM ad_stat", max_rows=1)
    anchor_raw = anchor_raw_rows[0].get("anchor") if anchor_raw_rows else None
    if not anchor_raw:
        return {"ok": True, "checked": len(replacements), "reported": 0}
    anchor = date.fromisoformat(str(anchor_raw)[:10])

    titles = _creative_titles()
    first_days = _first_stat_dates()
    reported = 0

    for old_id_text, info in list(replacements.items()):
        if info.get("reported"):
            continue
        try:
            old_id = int(old_id_text)
        except ValueError:
            continue
        new_id = int(info.get("new_creative_id") or 0)
        old_first = first_days.get(old_id)
        new_first = first_days.get(new_id)
        if not new_first:
            continue  # 新创意还没投放数据，等它跑起来
        # 新旧创意统一取「首个 REVISIT_DAYS 投放日」口径，公平对比起量期表现
        new_metrics = _window_metrics(
            new_id,
            new_first,
            new_first + timedelta(days=REVISIT_DAYS - 1),
            titles.get(new_id) or str(new_id),
        )
        old_metrics = (
            _window_metrics(
                old_id,
                old_first,
                old_first + timedelta(days=REVISIT_DAYS - 1),
                titles.get(old_id) or str(old_id),
            )
            if old_first
            else None
        )
        if not new_metrics:
            continue  # 新创意还没有消耗：可能尚未起量，等下一轮重试（不标记）
        if not old_metrics:
            info["reported"] = True  # 旧创意无投放记录，无从对比，跳过不再重试
            continue
        # 新创意投满回访窗口才下结论
        if new_first + timedelta(days=REVISIT_DAYS - 1) > anchor:
            continue

        verdict = ab_stats.verdict(new_metrics, old_metrics)
        tests = [
            t
            for t in verdict.get("tests", [])
            if t.get("testable") and t.get("significant")
        ]
        new_wins = any(t.get("direction") == "a" for t in tests)
        old_wins = any(t.get("direction") == "b" for t in tests)
        if new_wins:
            head = "换新成功：新素材显著跑赢"
        elif old_wins:
            head = "换新未起效：旧素材仍占优"
        else:
            head = "换新待观察：暂无显著差异"
        new_title = titles.get(new_id) or str(new_id)
        old_title = titles.get(old_id) or str(old_id)
        side_a = verdict.get("a") or {}
        side_b = verdict.get("b") or {}

        def _fmt_roi(value: Any) -> str:
            return f"{float(value):g}" if isinstance(value, (int, float)) else "—"

        detail = (
            f"「{new_title}」替换「{old_title}」已投满 {REVISIT_DAYS} 个投放日："
            f"新创意 ROI {_fmt_roi(side_a.get('roi'))} / 成本 ¥{float(side_a.get('cost') or 0):.0f}，"
            f"旧创意起量期 ROI {_fmt_roi(side_b.get('roi'))} / 成本 ¥{float(side_b.get('cost') or 0):.0f}。"
            f"{verdict.get('conclusion') or ''}"
        )
        if notify:
            from app.core import notices
            from app.core.metric_alerts import _admin_owners  # noqa: SLF001 - 复用巡检接收人口径

            for owner in _admin_owners() or ["local"]:
                try:
                    notices.add_notice(owner, "anomaly", f"素材换新回访：{head}", detail[:500])
                except Exception as exc:  # noqa: BLE001
                    logger.warning("换新回访通知写入失败：%s", exc)
        info["reported"] = True
        reported += 1

        _save_state(state)
    return {"ok": True, "checked": len(replacements), "reported": reported}


def check_declining_daily() -> dict[str, Any]:
    """调度注册入口：换新提醒检查 + 替换回访（各自幂等，同日去重/单次回访）。"""
    declining = check_declining(notify=True, force=False)
    try:
        revisit = check_replacements(notify=True)
    except Exception:  # noqa: BLE001 - 回访失败不影响换新提醒
        logger.warning("换新替换回访失败", exc_info=True)
        revisit = {"ok": False}
    return {"ok": True, "declining": declining, "revisit": revisit}
