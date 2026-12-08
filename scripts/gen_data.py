"""生成 90 天模拟投放数据，并埋入 4 类可验证异常。

用法：
    python scripts/gen_data.py            # 重建（先清空）
    python scripts/gen_data.py --append   # 追加
    python scripts/gen_data.py --url sqlite:///./dev.db
"""

from __future__ import annotations

import argparse
import random
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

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

    fake = Faker("zh_CN")
    Faker.seed(SEED)
except Exception:  # pragma: no cover - faker 不可用时退回词表
    fake = None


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
            if fake is not None:
                word = f"{word}{fake.word()[:4]}"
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


def build_stats(plans: list[dict], creatives: list[dict], today: date) -> list[dict]:
    by_plan: dict[int, list[dict]] = defaultdict(list)
    for creative in creatives:
        by_plan[creative["plan_id"]].append(creative)

    # 异常窗口：文档要求的第 60~63 天 + 最近 7 天（含数据最新日，保证“昨天/最近7天”都能命中）
    cpl_anomaly_dates = {
        today - timedelta(days=offset) for offset in (60, 61, 62, 63, 0, 1, 2, 3, 4, 5, 6)
    }
    zero_leads_dates = {today - timedelta(days=1), today - timedelta(days=2)}
    recent_dates = {today - timedelta(days=offset) for offset in range(1, 7)}

    rows: list[dict] = []
    for plan in plans:
        start = date.fromisoformat(plan["start_date"])
        end = date.fromisoformat(plan["end_date"]) if plan["end_date"] else today
        config = CHANNEL_CONFIG[plan["channel"]]

        current = start
        while current <= end:
            for creative in by_plan[plan["plan_id"]]:
                if random.random() > 0.75:
                    continue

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

                rows.append(
                    {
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
                )
            current += timedelta(days=1)
    return rows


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


def insert_rows(connection, sql: str, rows: list[dict], batch_size: int = 1000) -> None:
    for start in range(0, len(rows), batch_size):
        connection.execute(text(sql), rows[start : start + batch_size])


def main() -> None:
    parser = argparse.ArgumentParser(description="生成模拟投放数据")
    parser.add_argument("--url", default="", help="覆盖数据库 URL，例如 sqlite:///./dev.db")
    parser.add_argument("--append", action="store_true", help="追加数据，不清空已有数据")
    args = parser.parse_args()

    random.seed(SEED)
    today = date.today()
    engine = create_engine(args.url) if args.url else db.get_rw_engine()

    plans = build_plans(today)
    creatives = build_creatives(plans)
    stats = build_stats(plans, creatives, today)

    with engine.begin() as connection:
        if not args.append:
            connection.execute(text("DELETE FROM ad_stat"))
            connection.execute(text("DELETE FROM ad_creative"))
            connection.execute(text("DELETE FROM ad_plan"))
        insert_rows(connection, INSERT_PLAN, plans)
        insert_rows(connection, INSERT_CREATIVE, creatives)
        insert_rows(connection, INSERT_STAT, stats)

    print(
        f"[gen_data] plans={len(plans)} creatives={len(creatives)} stats={len(stats)} "
        f"range={today - timedelta(days=90)} ~ {today}"
    )
    print("[gen_data] 已埋异常：1003 CPL x5（第 60~63 天及最近 7 天）、快手渠道 CTR<1%、1005 两天有消耗无线索、1009 低转化、1011 低投产比")


if __name__ == "__main__":
    main()
