"""生成部署用的模拟数据初始化 SQL（deploy/mysql/init/03_seed_demo.sql）。

MySQL 容器首次初始化空数据卷时会按文件名顺序执行 /docker-entrypoint-initdb.d 下的脚本，
本脚本生成的 03_seed_demo.sql 会自动写入 1000 行投放日统计及配套的计划/创意，
部署完成登录后即可直接体验问数、看板与异常诊断。

日期全部写成相对 @today 的偏移表达式（@today = MySQL 初始化当天，按北京时间 UTC+8 计算），
因此无论哪天部署，数据都覆盖“当天及之前约 80 天”，不会因静态日期过期。

用法：
    python scripts/gen_seed_sql.py
    python scripts/gen_seed_sql.py --rows 1000 --out deploy/mysql/init/03_seed_demo.sql
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.demo_data import SEED, build_seed_data

DEFAULT_OUT = Path(__file__).resolve().parent.parent / "deploy" / "mysql" / "init" / "03_seed_demo.sql"
BATCH_SIZE = 200


def _sql_str(value: object) -> str:
    text = str(value).replace("\\", "\\\\").replace("'", "''")
    return f"'{text}'"


def _date_expr(today: date, iso: str) -> str:
    offset = (today - date.fromisoformat(iso)).days
    if offset < 0:
        return _sql_str(iso)
    return f"DATE_SUB(@today, INTERVAL {offset} DAY)"


def _batched_insert(table: str, columns: str, values: list[str]) -> list[str]:
    statements: list[str] = []
    for start in range(0, len(values), BATCH_SIZE):
        chunk = values[start : start + BATCH_SIZE]
        body = ",\n".join(f"  ({item})" for item in chunk)
        statements.append(f"INSERT IGNORE INTO {table} ({columns}) VALUES\n{body};\n")
    return statements


def build_seed_sql(data: dict) -> str:
    today: date = data["today"]
    plans = data["plans"]
    creatives = data["creatives"]
    stats = sorted(data["stats"], key=lambda row: (row["stat_date"], row["plan_id"], row["creative_id"]))

    header = [
        "-- 自动生成，请勿手改；重新生成：python scripts/gen_seed_sql.py",
        f"-- 部署种子数据（固定种子 {SEED}）：{len(plans)} 个投放计划、{len(creatives)} 个创意、"
        f"{len(stats)} 行投放日统计（ad_stat）。",
        "-- 覆盖约 80 天（含当天与最近 7 天），并埋入 5 类可验证异常：",
        "--   1003 线索成本 x5、快手渠道 CTR<1%、1005 有消耗无线索、1009 低转化、1011 低投产比。",
        "-- 日期相对 MySQL 初始化当天（北京时间 UTC+8）偏移，避免静态日期过期；",
        "-- 仅在空数据卷首次初始化时由 mysql 容器自动执行，不会覆盖已有数据。",
        "SET NAMES utf8mb4;",
        "USE ad_agent;",
        "SET @today = DATE(DATE_ADD(UTC_TIMESTAMP(), INTERVAL 8 HOUR));",
        "",
    ]

    plan_values = [
        ", ".join(
            [
                str(plan["plan_id"]),
                _sql_str(plan["plan_name"]),
                _sql_str(plan["channel"]),
                f"{float(plan['budget']):.2f}",
                _sql_str(plan["status"]),
                _date_expr(today, plan["start_date"]),
                _date_expr(today, plan["end_date"]) if plan["end_date"] else "NULL",
            ]
        )
        for plan in plans
    ]

    creative_values = [
        ", ".join(
            [
                str(item["creative_id"]),
                str(item["plan_id"]),
                _sql_str(item["title"]),
                _sql_str(item["video_type"]),
                str(item["duration_sec"]),
            ]
        )
        for item in creatives
    ]

    stat_values = [
        ", ".join(
            [
                _date_expr(today, row["stat_date"]),
                str(row["plan_id"]),
                str(row["creative_id"]),
                f"{float(row['cost']):.2f}",
                str(int(row["impression"])),
                str(int(row["click"])),
                str(int(row["leads"])),
                str(int(row["conversion"])),
                f"{float(row['revenue']):.2f}",
            ]
        )
        for row in stats
    ]

    parts = [
        "\n".join(header),
        f"-- 投放计划（{len(plans)}）",
        *_batched_insert(
            "ad_plan",
            "plan_id, plan_name, channel, budget, status, start_date, end_date",
            plan_values,
        ),
        f"-- 投放创意（{len(creatives)}）",
        *_batched_insert(
            "ad_creative",
            "creative_id, plan_id, title, video_type, duration_sec",
            creative_values,
        ),
        f"-- 投放日统计（{len(stats)} 行）",
        *_batched_insert(
            "ad_stat",
            "stat_date, plan_id, creative_id, cost, impression, click, leads, conversion, revenue",
            stat_values,
        ),
    ]
    return "\n".join(parts)


def main() -> None:
    parser = argparse.ArgumentParser(description="生成部署用模拟数据初始化 SQL")
    parser.add_argument("--rows", type=int, default=1000, help="ad_stat 行数（默认 1000）")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="输出 SQL 路径")
    args = parser.parse_args()

    data = build_seed_data(total_stats=args.rows)
    sql = build_seed_sql(data)
    out_path = Path(args.out)
    out_path.write_text(sql, encoding="utf-8", newline="\n")
    print(
        f"[gen_seed_sql] {out_path}: plans={len(data['plans'])} creatives={len(data['creatives'])} "
        f"stats={len(data['stats'])} range={data['date_start']} ~ {data['date_end']} "
        f"(@today = 部署初始化当天)"
    )


if __name__ == "__main__":
    main()
