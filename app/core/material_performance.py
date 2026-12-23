"""素材投放效果分析：把素材/渲染成片与 ad_creative × ad_stat 效果数据打通。

素材分析的主菜不是文件体检，而是"这条素材投出去效果如何"：
1. 创意检索与素材绑定（素材库 material_id ↔ ad_creative.creative_id）；
2. 单创意近 N 天效果（当前 vs 上一等长周期环比 + 阈值异常 + 每日趋势）；
3. 效果总览（TOP/BOTTOM 榜 + 体检分 × ROI 四象限行动建议）；
4. 高效素材共性提炼（供「按此特征生成」注入工坊 AI 生成分镜）。

数据库不可用时抛异常，由接口层转 503；素材侧信息（绑定/体检分）缺失时降级为
"未关联/无体检"，不影响效果数据本身返回。
"""

from __future__ import annotations

import statistics
from datetime import date, timedelta
from typing import Any

from app.core import ab_stats, db
from app.core.anomalies import detect_anomalies

# 参与效果排名的最低消耗门槛（元）：低于该值的效果比率不稳定，不进入榜单
MIN_COST_FOR_RANK = 100.0
# 四象限的"高效"门槛：ROI ≥ 投产比阈值（metrics.yaml roi threshold，缺省 1.2）
DEFAULT_ROI_FLOOR = 1.2
# 四象限的"高质"门槛：体检分及格线
SCORE_FLOOR = 60
ALLOWED_DAYS = (7, 14, 30)


def _query(sql: str, max_rows: int = 500) -> list[dict[str, Any]]:
    _, rows = db.execute_select(sql, max_rows=max_rows)
    return [dict(row) for row in rows]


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


def _delta(current: float | None, previous: float | None) -> float | None:
    if previous is None or current is None or previous == 0:
        return None
    return round((current - previous) / abs(previous) * 100, 1)


def _like_escape(keyword: str) -> str:
    return keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _anchor_window(days: int) -> tuple[date, date, date, date]:
    """以 MAX(stat_date) 为基准取当前窗口与上一等长窗口（适配 ETL T+1）。"""
    rows = _query("SELECT MAX(stat_date) AS anchor FROM ad_stat", max_rows=1)
    anchor_raw = rows[0].get("anchor") if rows else None
    anchor = date.fromisoformat(str(anchor_raw)[:10]) if anchor_raw else date.today()
    current_start = anchor - timedelta(days=days - 1)
    previous_end = current_start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=days - 1)
    return current_start, anchor, previous_start, previous_end


def _aggregate(start: date, end: date) -> list[dict[str, Any]]:
    """窗口内按创意聚合原始量（不含比率，比率由 _derive 统一口径）。"""
    return _query(
        "SELECT creative_id, SUM(cost) AS cost, SUM(impression) AS impression, "
        "SUM(click) AS click, SUM(leads) AS leads, SUM(conversion) AS conversion, "
        f"SUM(revenue) AS revenue FROM ad_stat "
        f"WHERE stat_date BETWEEN '{start.isoformat()}' AND '{end.isoformat()}' "
        "GROUP BY creative_id",
        max_rows=2000,
    )


def _derive(row: dict[str, Any]) -> dict[str, Any]:
    cost = _num(row.get("cost"))
    impression = _num(row.get("impression"))
    return {
        "cost": round(cost, 2),
        "impression": int(impression),
        "click": int(_num(row.get("click"))),
        "leads": int(_num(row.get("leads"))),
        "conversion": int(_num(row.get("conversion"))),
        "revenue": round(_num(row.get("revenue")), 2),
        "cpl": _ratio(cost, row.get("leads"), 2),
        "ctr": _ratio(row.get("click"), impression),
        "cvr": _ratio(row.get("conversion"), row.get("click")),
        "cpm": round(cost / impression * 1000, 2) if impression else None,
        "roi": _ratio(row.get("revenue"), cost, 2),
    }


# ---------------------------------------------------------------- 创意检索
def creative_options(keyword: str = "", limit: int = 20, days: int = 7) -> list[dict[str, Any]]:
    """按标题检索 ad_creative，附带近 N 天消耗帮助区分同名/确认在投。"""
    keyword = (keyword or "").strip()
    limit = max(1, min(int(limit or 20), 50))
    days = days if days in ALLOWED_DAYS else 7
    current_start, anchor, _prev_start, _prev_end = _anchor_window(days)
    window = f"s.stat_date BETWEEN '{current_start.isoformat()}' AND '{anchor.isoformat()}'"
    where = ""
    if keyword:
        escaped = _like_escape(keyword)
        where = f"WHERE c.title LIKE '%{escaped}%' ESCAPE '\\\\' "
    rows = _query(
        "SELECT c.creative_id AS creative_id, c.title AS title, c.video_type AS video_type, "
        "c.duration_sec AS duration_sec, COALESCE(SUM(s.cost), 0) AS recent_cost "
        "FROM ad_creative c LEFT JOIN ad_stat s ON s.creative_id = c.creative_id "
        f"AND {window} "
        f"{where}"
        "GROUP BY c.creative_id, c.title, c.video_type, c.duration_sec "
        "ORDER BY recent_cost DESC, c.creative_id LIMIT 200",
        max_rows=200,
    )
    return [
        {
            "creative_id": int(row["creative_id"]),
            "title": str(row.get("title") or ""),
            "video_type": str(row.get("video_type") or ""),
            "duration_sec": int(_num(row.get("duration_sec"))),
            "recent_cost": round(_num(row.get("recent_cost")), 2),
            "in_flight": _num(row.get("recent_cost")) > 0,
        }
        for row in rows[:limit]
    ]


def creative_info(creative_id: int) -> dict[str, Any] | None:
    rows = _query(
        "SELECT creative_id, title, video_type, duration_sec FROM ad_creative "
        f"WHERE creative_id = {int(creative_id)}",
        max_rows=1,
    )
    if not rows:
        return None
    row = rows[0]
    return {
        "creative_id": int(row["creative_id"]),
        "title": str(row.get("title") or ""),
        "video_type": str(row.get("video_type") or ""),
        "duration_sec": int(_num(row.get("duration_sec"))),
    }


# ---------------------------------------------------------------- 单创意效果
def creative_performance(creative_id: int, days: int = 7) -> dict[str, Any] | None:
    """近 N 天效果：当前窗口 vs 上一等长窗口 + 阈值异常 + 每日趋势。"""
    info = creative_info(creative_id)
    if info is None:
        return None
    days = days if days in ALLOWED_DAYS else 7
    current_start, anchor, previous_start, previous_end = _anchor_window(days)

    current_row = next(
        (row for row in _aggregate(current_start, anchor) if int(row.get("creative_id") or 0) == creative_id),
        {},
    )
    previous_rows = _aggregate(previous_start, previous_end)
    previous_row = next(
        (row for row in previous_rows if int(row.get("creative_id") or 0) == creative_id),
        {},
    )
    current = _derive(current_row)
    previous = _derive(previous_row)
    deltas = {
        key: _delta(current.get(key), previous.get(key))
        for key in ("cost", "leads", "cpl", "ctr", "cvr", "roi")
    }

    trend_rows = _query(
        "SELECT DATE_FORMAT(stat_date, '%Y-%m-%d') AS date, SUM(cost) AS cost, "
        "SUM(impression) AS impression, SUM(click) AS click, SUM(leads) AS leads, "
        "SUM(conversion) AS conversion, SUM(revenue) AS revenue "
        f"FROM ad_stat WHERE creative_id = {int(creative_id)} "
        f"AND stat_date BETWEEN '{current_start.isoformat()}' AND '{anchor.isoformat()}' "
        "GROUP BY stat_date ORDER BY stat_date",
        max_rows=90,
    )
    trend = []
    for row in trend_rows:
        day = _derive(row)
        trend.append(
            {
                "date": str(row.get("date") or ""),
                "cost": day["cost"],
                "leads": day["leads"],
                "cpl": day["cpl"],
                "roi": day["roi"],
            }
        )

    # 阈值异常：复用投放域 anomalies 引擎（cpl/ctr/cvr/cpm/roi + 有消耗零线索）
    anomalies = detect_anomalies([current]) if current["cost"] > 0 else []

    return {
        "ok": True,
        "creative": info,
        "days": days,
        "date_start": current_start.isoformat(),
        "date_end": anchor.isoformat(),
        "previous_period": f"{previous_start.isoformat()} ~ {previous_end.isoformat()}",
        "has_data": current["cost"] > 0 or current["impression"] > 0,
        "current": current,
        "previous": previous,
        "deltas": deltas,
        "anomalies": anomalies,
        "trend": trend,
    }


def creative_window_metrics(
    creative_id: int, date_start: str, date_end: str
) -> dict[str, Any]:
    """按任意日期窗口聚合单创意指标（工坊投放数据「从投放数据拉取」用）。"""
    start = str(date_start or "").strip()[:10]
    end = str(date_end or "").strip()[:10]
    if not (start and end):
        raise ValueError("请先选择开始与结束日期")
    from datetime import date as _date

    try:
        _date.fromisoformat(start), _date.fromisoformat(end)
    except ValueError as exc:
        raise ValueError("日期格式不正确") from exc
    if start > end:
        raise ValueError("开始日期不能晚于结束日期")

    rows = _query(
        "SELECT SUM(cost) AS cost, SUM(impression) AS impression, SUM(click) AS click, "
        "SUM(leads) AS leads, SUM(conversion) AS conversion, SUM(revenue) AS revenue "
        f"FROM ad_stat WHERE creative_id = {int(creative_id)} "
        f"AND stat_date BETWEEN '{start}' AND '{end}'",
        max_rows=1,
    )
    if not rows:
        raise ValueError("窗口内没有该创意的投放数据")
    metrics = _derive(rows[0])
    if metrics["cost"] <= 0 and metrics["impression"] <= 0:
        return {
            "ok": False,
            "reason": f"{start} ~ {end} 该创意没有投放数据（可能未起量或已停投）",
            "metrics": metrics,
        }
    return {"ok": True, "date_start": start, "date_end": end, "metrics": metrics}


# ---------------------------------------------------------------- 效果总览
def _linked_materials() -> dict[int, dict[str, Any]]:
    """creative_id → 已绑定素材（含体检分），供总览/榜单/象限关联。"""
    from app.core import material_analysis

    try:
        result = material_analysis.list_materials(limit=500)
    except Exception:
        return {}
    linked: dict[int, dict[str, Any]] = {}
    for item in result.get("items", []):
        creative_id = item.get("creative_id")
        if not creative_id:
            continue
        # 同一创意绑定多条素材时保留质量代表分更高的一条（内容分优先，无则技术体检分）
        def _quality_of(entry: dict[str, Any]) -> int:
            return int(entry.get("content_score") or entry.get("score") or 0)

        existing = linked.get(int(creative_id))
        if existing is not None and _quality_of(existing) >= _quality_of(item):
            continue
        linked[int(creative_id)] = item
    return linked


def _roi_floor() -> float:
    try:
        from app.core.meta_store import load_metrics_config

        threshold = load_metrics_config().get("roi", {}).get("threshold")
        return float(threshold) if threshold is not None else DEFAULT_ROI_FLOOR
    except Exception:
        return DEFAULT_ROI_FLOOR


QUADRANT_LABELS = {
    "high_quality_high_roi": "高质高效 · 可放量",
    "high_quality_low_roi": "高质低效 · 优化定向或文案",
    "low_quality_high_roi": "低质高效 · 翻新画质再放量",
    "low_quality_low_roi": "低质低效 · 建议淘汰",
}


def overview(days: int = 7) -> dict[str, Any]:
    """全部在投创意效果榜 + 已绑定素材的体检分 × ROI 四象限。"""
    days = days if days in ALLOWED_DAYS else 7
    current_start, anchor, _previous_start, _previous_end = _anchor_window(days)
    rows = _aggregate(current_start, anchor)
    linked = _linked_materials()
    roi_floor = _roi_floor()

    items: list[dict[str, Any]] = []
    for row in rows:
        metrics = _derive(row)
        creative_id = int(row.get("creative_id") or 0)
        material = linked.get(creative_id)
        items.append(
            {
                "creative_id": creative_id,
                "title": (material or {}).get("name") or str(creative_id),
                "creative_title": "",
                "video_type": "",
                **metrics,
                # 样本充足度角标：小消耗/少转化的比率排名大概率是噪音，结论需谨慎
                "sample_note": ab_stats.sample_note(
                    metrics["cost"], metrics["conversion"], metrics["leads"]
                ),
                "material_id": (material or {}).get("id") or "",
                "material_name": (material or {}).get("name") or "",
                "score": (material or {}).get("score"),
                "grade": (material or {}).get("grade") or "",
                "content_score": (material or {}).get("content_score"),
                "content_grade": (material or {}).get("content_grade") or "",
                "thumbnail_url": (material or {}).get("thumbnail_url") or "",
                "linked": material is not None,
            }
        )

    # 补齐创意元信息（标题/类型/时长），让未绑定素材的创意也可识别
    meta_rows = _query(
        "SELECT creative_id, title, video_type, duration_sec FROM ad_creative",
        max_rows=1000,
    )
    meta = {int(row["creative_id"]): row for row in meta_rows}
    for item in items:
        row = meta.get(item["creative_id"])
        if row:
            item["creative_title"] = str(row.get("title") or "")
            item["video_type"] = str(row.get("video_type") or "")
            item["duration_sec"] = int(_num(row.get("duration_sec")))
        if not item["linked"]:
            item["title"] = item["creative_title"] or item["title"]

    items.sort(key=lambda item: (-_num(item.get("roi")), -_num(item.get("cost"))))
    ranked = [item for item in items if _num(item.get("cost")) >= MIN_COST_FOR_RANK]

    quadrants: dict[str, list[dict[str, Any]]] = {key: [] for key in QUADRANT_LABELS}
    for item in ranked:
        # 内容分优先（素材分析主口径），未做过 AI 内容评估的回退技术体检分
        quality_score = item.get("content_score")
        if quality_score is None:
            quality_score = item.get("score")
        if not item["linked"] or quality_score is None:
            continue
        item["quality_score"] = quality_score
        high_quality = int(quality_score) >= SCORE_FLOOR
        high_roi = _num(item.get("roi")) >= roi_floor
        key = (
            ("high_quality" if high_quality else "low_quality")
            + ("_high_roi" if high_roi else "_low_roi")
        )
        quadrants[key].append(item)

    return {
        "ok": True,
        "days": days,
        "date_start": current_start.isoformat(),
        "date_end": anchor.isoformat(),
        "roi_floor": roi_floor,
        "score_floor": SCORE_FLOOR,
        "min_cost_for_rank": MIN_COST_FOR_RANK,
        "summary": {
            "creatives_with_cost": len(items),
            "ranked": len(ranked),
            "insufficient_sample": sum(1 for item in ranked if item.get("sample_note")),
            "linked": sum(1 for item in items if item["linked"]),
            "linked_with_score": sum(
                1
                for item in items
                if item["linked"] and (item.get("content_score") is not None or item.get("score") is not None)
            ),
        },
        "items": items[:100],
        "top": ranked[:5],
        "bottom": list(reversed(ranked[-5:])),
        "quadrants": {
            key: {"label": label, "count": len(values), "items": values[:10]}
            for key, label, values in (
                (key, QUADRANT_LABELS[key], quadrants[key]) for key in QUADRANT_LABELS
            )
        },
    }


# ---------------------------------------------------------------- 高效特征
def winning_patterns(days: int = 7, top_n: int = 8) -> dict[str, Any]:
    """提炼 TOP 创意共性：类型分布、时长区间、已绑定素材的节奏/画面特征。

    brief 是可直接注入「AI 生成分镜」的一句话需求，把分析结论变成创作约束。
    """
    days = days if days in ALLOWED_DAYS else 7
    result = overview(days)
    ranked = [item for item in result["items"] if _num(item.get("cost")) >= MIN_COST_FOR_RANK]
    tops = ranked[: max(1, min(int(top_n or 8), 20))]
    if not tops:
        return {"ok": False, "days": days, "reason": "窗口内没有满足消耗门槛的创意", "brief": "", "tops": []}

    video_types: dict[str, int] = {}
    durations: list[float] = []
    for item in tops:
        kind = item.get("video_type") or "未知"
        video_types[kind] = video_types.get(kind, 0) + 1
        if _num(item.get("duration_sec")) > 0:
            durations.append(_num(item["duration_sec"]))

    # 已绑定素材的体检维度共性（镜头数/单镜时长/亮度/时长）
    shot_counts: list[float] = []
    shot_durations: list[float] = []
    brightness: list[float] = []
    material_durations: list[float] = []
    from app.core import material_analysis

    for item in tops:
        material_id = item.get("material_id")
        if not material_id:
            continue
        desc = material_analysis._resolve_material(str(material_id))
        if desc is None:
            continue
        analysis = material_analysis._load_cached_analysis(desc)
        if not isinstance(analysis, dict):
            continue
        shots = analysis.get("shots") or {}
        if _num(shots.get("count")) > 0:
            shot_counts.append(_num(shots["count"]))
            shot_durations.append(_num(shots.get("avg_duration")))
        average = (analysis.get("visual") or {}).get("average") or {}
        if _num(average.get("brightness")) > 0:
            brightness.append(_num(average["brightness"]))
        if _num((analysis.get("probe") or {}).get("duration")) > 0:
            material_durations.append(_num(analysis["probe"]["duration"]))

    def _median(values: list[float]) -> float | None:
        return round(statistics.median(values), 2) if values else None

    def _mean(values: list[float]) -> float | None:
        return round(statistics.fmean(values), 2) if values else None

    patterns = {
        "top_count": len(tops),
        "video_types": video_types,
        "creative_duration_median": _median(durations),
        "shot_count_mean": _mean(shot_counts),
        "shot_duration_mean": _mean(shot_durations),
        "brightness_mean": _mean(brightness),
        "material_duration_mean": _mean(material_durations),
        "roi_median": _median([_num(item.get("roi")) for item in tops]),
        "cpl_median": _median([_num(item.get("cpl")) for item in tops if item.get("cpl")]),
        # 样本不足的 TOP 条数：占比高时共性提炼出的是噪音特征
        "insufficient_sample_count": sum(1 for item in tops if item.get("sample_note")),
    }

    parts: list[str] = [f"参考近 {days} 天 ROI 最高的一批投流素材（中位 ROI {patterns['roi_median']}）："]
    if video_types:
        main_type = max(video_types.items(), key=lambda pair: pair[1])[0]
        parts.append(f"以{main_type}创意为主")
    if patterns["creative_duration_median"]:
        parts.append(f"成片时长约 {patterns['creative_duration_median']:.0f} 秒")
    if patterns["shot_count_mean"]:
        parts.append(f"{patterns['shot_count_mean']:.1f} 个镜头")
    if patterns["shot_duration_mean"]:
        parts.append(f"平均单镜 {patterns['shot_duration_mean']:.1f} 秒")
    if patterns["brightness_mean"]:
        parts.append(f"画面亮度中等偏亮（{patterns['brightness_mean']:.0f}/255）")
    if patterns["insufficient_sample_count"]:
        # 样本偏小时的免责说明：防止小消耗素材的噪音特征污染下游「按此特征生成」
        parts.append(
            f"注意 {patterns['insufficient_sample_count']}/{len(tops)} 条样本偏小"
            "（消耗不足 300 或转化/线索偏少），以上特征仅供参考"
        )
    parts.append("按以上节奏生成一条新的投流短视频分镜，前 3 秒强钩子、卖点前置、结尾带行动引导")
    brief = "，".join(parts[:-1]) + "。" + parts[-1] + "。"

    return {
        "ok": True,
        "days": days,
        "tops": [
            {
                "creative_id": item["creative_id"],
                "title": item["creative_title"] or item["title"],
                "roi": item.get("roi"),
                "cpl": item.get("cpl"),
                "cost": item.get("cost"),
                "video_type": item.get("video_type") or "",
                "linked": item["linked"],
                "sample_note": item.get("sample_note") or "",
            }
            for item in tops
        ],
        "patterns": patterns,
        "brief": brief,
    }


# ---------------------------------------------------------------- 共性沉淀进知识库
_KNOWLEDGE_NAME = "auto_material_winning_patterns"


def save_winning_patterns_knowledge(days: int = 7, top_n: int = 8) -> dict[str, Any]:
    """把高效素材共性提炼沉淀为一条知识（覆盖更新同名条目）。

    沉淀后对话里问「高效素材有什么共性 / 按什么特征生成」会经知识库
    关键词路由直接引用这份结论，不用再跑一遍提炼；共性随数据滚动，
    每次沉淀删除旧条目写入新条目。
    """
    result = winning_patterns(days, top_n=top_n)
    if not result.get("ok"):
        reason = result.get("reason") or "窗口内没有满足消耗门槛的创意"
        return {"ok": False, "reason": reason}

    from app.core import knowledge

    patterns = result["patterns"]
    tops = result["tops"]
    insufficient = int(patterns.get("insufficient_sample_count") or 0)
    video_types = patterns.get("video_types") or {}
    main_type = max(video_types.items(), key=lambda pair: pair[1])[0] if video_types else ""

    feature_lines = [f"- 主类型：{main_type or '类型分散'}（{video_types or '{}'}）"]
    for label, key in (
        ("成片时长中位数", "creative_duration_median"),
        ("镜头数均值", "shot_count_mean"),
        ("平均单镜时长", "shot_duration_mean"),
        ("画面亮度均值", "brightness_mean"),
        ("素材总时长均值", "material_duration_mean"),
        ("ROI 中位数", "roi_median"),
        ("CPL 中位数", "cpl_median"),
    ):
        value = patterns.get(key)
        if value is not None:
            feature_lines.append(f"- {label}：{value}")
    if insufficient:
        feature_lines.append(
            f"- 样本充足度：{len(tops) - insufficient}/{len(tops)} 条达标"
            f"（{insufficient} 条消耗或转化偏小，结论以达标样本为准）"
        )

    top_lines = [
        f"| {index + 1} | {item.get('title')} | {item.get('roi') or '—'} | "
        f"{item.get('cpl') or '—'} | ¥{round(_num(item.get('cost'))):.0f} |"
        f"{'⚠ ' + item.get('sample_note', '') if item.get('sample_note') else '—'} |"
        for index, item in enumerate(tops)
    ]
    body = "\n".join(
        [
            f"## 高效素材共性（近 {days} 天 ROI TOP {len(tops)}）",
            "",
            *feature_lines,
            "",
            "**按此特征生成的注入需求**（视频工坊「AI 生成分镜」直接粘贴）：",
            "",
            f"> {result['brief']}",
            "",
            "**TOP 明细**（⚠ 为样本不足提示）",
            "",
            "| # | 创意 | ROI | CPL | 消耗 | 样本 |",
            "| --- | --- | --- | --- | --- | --- |",
            *top_lines,
        ]
    )
    from datetime import date as _date

    try:
        # 同名旧条目先删后写：共性随数据滚动更新，不堆积历史版本
        try:
            knowledge.delete_auto(_KNOWLEDGE_NAME)
        except FileNotFoundError:
            pass
        knowledge.write_auto(
            name=_KNOWLEDGE_NAME,
            title=f"高效素材共性（近{days}天TOP{len(tops)}）",
            keywords=[
                "高效素材",
                "素材共性",
                "素材特征",
                "爆款素材",
                "爆款特征",
                "投流素材共性",
                "按此特征生成",
                "视频类型怎么选",
                "成片多长",
            ],
            body=body,
            sources=["material_performance.winning_patterns"],
            created_at=_date.today().isoformat(),
            learned_by="material_performance",
        )
    except ValueError as exc:
        return {"ok": False, "reason": f"知识条目格式不合法：{exc}"}
    docs = knowledge.load_knowledge()
    saved = next((item for item in docs if item.name == _KNOWLEDGE_NAME), None)
    return {
        "ok": True,
        "name": _KNOWLEDGE_NAME,
        "title": saved.title if saved else "",
        "keywords": list(saved.keywords) if saved else [],
        "days": days,
        "top_count": len(tops),
        "note": "已沉淀为知识：对话里问「高效素材有什么共性 / 按什么特征生成」会直接引用这份结论",
    }
