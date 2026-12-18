"""模拟投放数据生成：可复现（固定种子）、按运行日滚动 90 天、埋 5 类可验证异常。

供 scripts/gen_data.py（CLI）、/demo-data/generate（数据源页按钮）与
定时任务 execution_mode=demo 三处复用；只重建 ad_* 三张核心表，
不触碰导入的 imp_* 表与元信息。
"""

from __future__ import annotations

import random
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from sqlalchemy import create_engine, text

from app.core import db

SEED = 42
CHANNELS = ["douyin", "kuaishou", "xiaohongshu"]
CHANNEL_CN = {"douyin": "抖音", "kuaishou": "快手", "xiaohongshu": "小红书"}
CHANNEL_CONFIG = {
    "douyin": {"cpl": (55, 95), "ctr": (0.018, 0.032)},
    "kuaishou": {"cpl": (45, 85), "ctr": (0.010, 0.020)},
    "xiaohongshu": {"cpl": (70, 115), "ctr": (0.015, 0.030)},
}
VIDEO_TYPES = ["口播", "剧情", "图文"]
TITLE_WORDS = ["三招", "实测", "避坑", "对比", "新手必看", "真实测评", "效率翻倍", "干货"]

try:
    from faker import Faker

    _fake = Faker("zh_CN")
except Exception:  # pragma: no cover - faker 不可用时退回词表
    _fake = None


def build_plans(today: date) -> list[dict]:
    plans = []
    for index in range(12):
        channel = CHANNELS[index // 4]
        plan_id = 1001 + index
        status = "finished" if index in (5, 11) else "running"
        plans.append(
            {
                "plan_id": plan_id,
                "plan_name": f"{CHANNEL_CN[channel]}-线索-{index + 1:02d}",
                "channel": channel,
                "budget": float(random.choice([500, 800, 1000, 1500, 2000])),
                "status": status,
                "start_date": (today - timedelta(days=random.randint(80, 86))).isoformat(),
                "end_date": (today - timedelta(days=random.randint(1, 8))).isoformat()
                if status == "finished"
                else None,
            }
        )
    return plans


def build_creatives(plans: list[dict]) -> list[dict]:
    creatives = []
    for plan in plans:
        for index in range(random.randint(20, 28)):
            word = random.choice(TITLE_WORDS)
            if _fake is not None:
                word = f"{word}{_fake.word()[:4]}"
            title = f"{word}｜{plan['plan_name']}-创意{index + 1:02d}"
            creatives.append(
                {
                    "creative_id": plan["plan_id"] * 100 + index + 1,
                    "plan_id": plan["plan_id"],
                    "title": title,
                    "video_type": random.choice(VIDEO_TYPES),
                    "duration_sec": random.randint(15, 60),
                }
            )
    return creatives


def _anomaly_windows(today: date) -> tuple[set[date], set[date], set[date]]:
    # 异常窗口：第 60~63 天 + 最近 7 天（含数据最新日，保证“昨天/最近7天”都能命中）
    cpl_anomaly_dates = {
        today - timedelta(days=offset) for offset in (60, 61, 62, 63, 0, 1, 2, 3, 4, 5, 6)
    }
    zero_leads_dates = {today - timedelta(days=1), today - timedelta(days=2)}
    recent_dates = {today - timedelta(days=offset) for offset in range(1, 7)}
    return cpl_anomaly_dates, zero_leads_dates, recent_dates


def _build_stat_row(
    plan: dict,
    creative: dict,
    current: date,
    cpl_anomaly_dates: set[date],
    zero_leads_dates: set[date],
    recent_dates: set[date],
) -> dict:
    config = CHANNEL_CONFIG[plan["channel"]]
    impression = int(random.uniform(3000, 60000))
    ctr = random.uniform(*config["ctr"])

    # 异常②：快手渠道点击率长期低于 1%
    if plan["channel"] == "kuaishou":
        ctr = 0.008

    click = max(1, int(impression * ctr))
    cvr = random.uniform(0.025, 0.075)
    leads = max(1, int(click * cvr))
    conversion = int(leads * random.uniform(0.3, 0.7))
    cpl = random.uniform(*config["cpl"])
    cost = leads * cpl + click * 0.2
    revenue = conversion * random.uniform(180, 480)

    # 异常①：某计划线索成本涨 5 倍
    if plan["plan_id"] == 1003 and current in cpl_anomaly_dates:
        cost *= 5

    # 异常③：某计划两天 leads=0 但 cost>0
    if plan["plan_id"] == 1005 and current in zero_leads_dates:
        conversion = 0
        revenue = 0.0
        leads = 0

    # 评估补充异常：低转化率、低投产比，保证 anomaly 用例可稳定复现
    if plan["plan_id"] == 1009 and current in recent_dates:
        conversion = max(0, int(leads * 0.005))
        revenue = conversion * random.uniform(180, 480)
    if plan["plan_id"] == 1011 and current in recent_dates:
        revenue *= 0.2

    return {
        "stat_date": current.isoformat(),
        "plan_id": plan["plan_id"],
        "creative_id": creative["creative_id"],
        "cost": round(cost, 2),
        "impression": impression,
        "click": click,
        "leads": leads,
        "conversion": conversion,
        "revenue": round(revenue, 2),
    }


def build_stats(plans: list[dict], creatives: list[dict], today: date) -> list[dict]:
    by_plan: dict[int, list[dict]] = defaultdict(list)
    for creative in creatives:
        by_plan[creative["plan_id"]].append(creative)
    cpl_anomaly_dates, zero_leads_dates, recent_dates = _anomaly_windows(today)

    rows: list[dict] = []
    for plan in plans:
        start = date.fromisoformat(plan["start_date"])
        end = date.fromisoformat(plan["end_date"]) if plan["end_date"] else today

        current = start
        while current <= end:
            for creative in by_plan[plan["plan_id"]]:
                if random.random() > 0.75:
                    continue
                rows.append(
                    _build_stat_row(
                        plan, creative, current, cpl_anomaly_dates, zero_leads_dates, recent_dates
                    )
                )
            current += timedelta(days=1)
    return rows


# 部署种子数据的事实表行数（deploy/mysql/init/03_seed_demo.sql）
SEED_STATS_ROWS = 1000


def _seed_plan_days(plans: list[dict], today: date) -> list[tuple[dict, int, date]]:
    plan_days: list[tuple[dict, int, date]] = []
    for plan in plans:
        start = date.fromisoformat(plan["start_date"])
        end = date.fromisoformat(plan["end_date"]) if plan["end_date"] else today
        current = start
        day_index = 0
        while current <= end:
            plan_days.append((plan, day_index, current))
            current += timedelta(days=1)
            day_index += 1
    return plan_days


def _protected_seed_keys(
    cpl_anomaly_dates: set[date], zero_leads_dates: set[date], recent_dates: set[date]
) -> set[tuple[int, str]]:
    """裁剪时不可删除的 (plan_id, stat_date)：5 类异常的复现样例。"""
    protected: set[tuple[int, str]] = set()
    for day in cpl_anomaly_dates:
        protected.add((1003, day.isoformat()))
    for day in zero_leads_dates:
        protected.add((1005, day.isoformat()))
    for day in recent_dates:
        protected.add((1009, day.isoformat()))
        protected.add((1011, day.isoformat()))
    return protected


def build_seed_stats(
    plans: list[dict], creatives: list[dict], today: date, *, total: int = SEED_STATS_ROWS
) -> list[dict]:
    """部署种子用的紧凑事实表：每计划每天 1 条（创意轮换），再补齐/裁剪到精确 total 行。

    行数远小于全量模式（约 1.9 万行），但仍保留 12 个计划 × 约 80 天的完整日期覆盖、
    每个创意可查、以及 5 类可验证异常，保证部署后问数/看板/异常诊断都能直接用。
    """
    if total <= 0:
        raise ValueError("total 必须大于 0")
    by_plan: dict[int, list[dict]] = defaultdict(list)
    for creative in creatives:
        by_plan[creative["plan_id"]].append(creative)
    cpl_anomaly_dates, zero_leads_dates, recent_dates = _anomaly_windows(today)

    def make_row(plan: dict, creative: dict, current: date) -> dict:
        return _build_stat_row(
            plan, creative, current, cpl_anomaly_dates, zero_leads_dates, recent_dates
        )

    plan_days = _seed_plan_days(plans, today)
    rows: list[dict] = []
    used: set[tuple[str, int, int]] = set()

    # 每个计划每天 1 条：创意按下标轮换，保证每个创意都会分到数据
    for plan, day_index, current in plan_days:
        pool = by_plan[plan["plan_id"]]
        if not pool:
            continue
        creative = pool[day_index % len(pool)]
        rows.append(make_row(plan, creative, current))
        used.add((current.isoformat(), plan["plan_id"], creative["creative_id"]))

    # 不足 total：从最近日期开始，为同计划同日追加第 2、3… 个创意
    max_pool = max((len(pool) for pool in by_plan.values()), default=0)
    ordered_recent_first = sorted(
        plan_days, key=lambda item: (item[2], item[0]["plan_id"]), reverse=True
    )
    extra_round = 1
    while len(rows) < total and extra_round < max_pool:
        progressed = False
        for plan, day_index, current in ordered_recent_first:
            if len(rows) >= total:
                break
            pool = by_plan[plan["plan_id"]]
            if not pool:
                continue
            creative = pool[(day_index + extra_round) % len(pool)]
            key = (current.isoformat(), plan["plan_id"], creative["creative_id"])
            if key in used:
                continue
            rows.append(make_row(plan, creative, current))
            used.add(key)
            progressed = True
        if not progressed:
            break
        extra_round += 1

    # 超过 total：从最早的非异常观测开始裁剪，异常样例与最近日期保持完整
    if len(rows) > total:
        protected = _protected_seed_keys(cpl_anomaly_dates, zero_leads_dates, recent_dates)
        rows.sort(key=lambda row: (row["stat_date"], row["plan_id"], row["creative_id"]))
        excess = len(rows) - total
        kept: list[dict] = []
        for row in rows:
            if excess > 0 and (row["plan_id"], row["stat_date"]) not in protected:
                excess -= 1
                continue
            kept.append(row)
        rows = kept
    return rows


def build_seed_data(
    *, total_stats: int = SEED_STATS_ROWS, today: date | None = None
) -> dict[str, Any]:
    """构建部署种子数据（固定种子；日期相对 today）：plans / creatives / stats。"""
    random.seed(SEED)
    if _fake is not None:
        from faker import Faker

        Faker.seed(SEED)
    today = today or date.today()
    plans = build_plans(today)
    creatives = build_creatives(plans)
    stats = build_seed_stats(plans, creatives, today, total=total_stats)
    stat_dates = [row["stat_date"] for row in stats]
    return {
        "plans": plans,
        "creatives": creatives,
        "stats": stats,
        "today": today,
        "date_start": min(stat_dates) if stat_dates else today.isoformat(),
        "date_end": max(stat_dates) if stat_dates else today.isoformat(),
    }


INSERT_PLAN = (
    "INSERT INTO ad_plan (plan_id, plan_name, channel, budget, status, start_date, end_date) "
    "VALUES (:plan_id, :plan_name, :channel, :budget, :status, :start_date, :end_date)"
)
INSERT_CREATIVE = (
    "INSERT INTO ad_creative (creative_id, plan_id, title, video_type, duration_sec) "
    "VALUES (:creative_id, :plan_id, :title, :video_type, :duration_sec)"
)
INSERT_STAT = (
    "INSERT INTO ad_stat (stat_date, plan_id, creative_id, cost, impression, click, leads, "
    "conversion, revenue) VALUES (:stat_date, :plan_id, :creative_id, :cost, :impression, "
    ":click, :leads, :conversion, :revenue)"
)


def _insert_rows(connection, sql: str, rows: list[dict], batch_size: int = 1000) -> None:
    for start in range(0, len(rows), batch_size):
        connection.execute(text(sql), rows[start : start + batch_size])


def generate_demo_data(*, append: bool = False, url: str = "") -> dict[str, Any]:
    """生成并写入模拟数据；返回统计（plans/creatives/stats/区间/异常说明）。

    append=False（默认）先清空 ad_stat/ad_creative/ad_plan 再重建；
    append=True 仅追加。固定种子保证同 Faker 版本下结果可复现。
    """
    random.seed(SEED)
    if _fake is not None:
        from faker import Faker

        Faker.seed(SEED)
    today = date.today()
    engine = create_engine(url) if url else db.get_rw_engine()

    plans = build_plans(today)
    creatives = build_creatives(plans)
    stats = build_stats(plans, creatives, today)

    with engine.begin() as connection:
        if not append:
            connection.execute(text("DELETE FROM ad_stat"))
            connection.execute(text("DELETE FROM ad_creative"))
            connection.execute(text("DELETE FROM ad_plan"))
        _insert_rows(connection, INSERT_PLAN, plans)
        _insert_rows(connection, INSERT_CREATIVE, creatives)
        _insert_rows(connection, INSERT_STAT, stats)

    return {
        "plans": len(plans),
        "creatives": len(creatives),
        "stats": len(stats),
        "date_start": (today - timedelta(days=90)).isoformat(),
        "date_end": today.isoformat(),
        "append": append,
        "anomalies": (
            "1003 CPL x5（第 60~63 天及最近 7 天）、快手渠道 CTR<1%、"
            "1005 两天有消耗无线索、1009 低转化、1011 低投产比"
        ),
    }


def reset_query_caches() -> None:
    """生成后失效进程内缓存：相对时间基准（MAX(stat_date)）必须立刻看到新日期。"""
    from app.core import nodes

    nodes.reset_date_cache()
    nodes.reset_schema_cache()
