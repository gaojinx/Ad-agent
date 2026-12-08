"""演示 staging 层重复数据清洗：重复主键保留最新一条，再幂等写回事实表。

用法：
    python scripts/etl_demo.py
    python scripts/etl_demo.py --keep   # 保留 staging 表便于查看
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text

from app.core import db

COLUMNS = (
    "stat_date, plan_id, creative_id, cost, impression, click, "
    "leads, conversion, revenue"
)

CREATE_STAGING = """
CREATE TABLE IF NOT EXISTS ad_stat_staging (
  staging_id  BIGINT AUTO_INCREMENT PRIMARY KEY,
  stat_date   DATE NOT NULL,
  plan_id     BIGINT NOT NULL,
  creative_id BIGINT NOT NULL,
  cost        DECIMAL(12,2) NOT NULL DEFAULT 0,
  impression  INT NOT NULL DEFAULT 0,
  click       INT NOT NULL DEFAULT 0,
  leads       INT NOT NULL DEFAULT 0,
  conversion  INT NOT NULL DEFAULT 0,
  revenue     DECIMAL(12,2) NOT NULL DEFAULT 0,
  loaded_at   DATETIME DEFAULT CURRENT_TIMESTAMP
) COMMENT='ETL 演示：无唯一键的原始层'
"""

DEDUP_SQL = f"""
INSERT INTO ad_stat ({COLUMNS})
SELECT {COLUMNS}
FROM (
  SELECT {COLUMNS},
         ROW_NUMBER() OVER (
           PARTITION BY stat_date, plan_id, creative_id
           ORDER BY staging_id DESC
         ) AS rn
  FROM ad_stat_staging
) ranked
WHERE rn = 1
ON DUPLICATE KEY UPDATE
  cost = VALUES(cost),
  impression = VALUES(impression),
  click = VALUES(click),
  leads = VALUES(leads),
  conversion = VALUES(conversion),
  revenue = VALUES(revenue)
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="ETL 去重演示")
    parser.add_argument("--plan-id", type=int, default=1001, help="取哪个计划的数据做演示")
    parser.add_argument("--rows", type=int, default=20, help="每次装载行数")
    parser.add_argument("--keep", action="store_true", help="保留 staging 表")
    args = parser.parse_args()

    engine = db.get_rw_engine()
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS ad_stat_staging"))
        connection.execute(text(CREATE_STAGING))

        load_sql = text(
            f"INSERT INTO ad_stat_staging ({COLUMNS}) "
            f"SELECT {COLUMNS} FROM ad_stat WHERE plan_id = :plan_id LIMIT :rows"
        )
        params = {"plan_id": args.plan_id, "rows": args.rows}
        connection.execute(load_sql, params)
        connection.execute(load_sql, params)  # 模拟重复投递

        raw = connection.execute(text("SELECT COUNT(*) FROM ad_stat_staging")).scalar() or 0
        distinct = (
            connection.execute(
                text(
                    "SELECT COUNT(DISTINCT stat_date, plan_id, creative_id) "
                    "FROM ad_stat_staging"
                )
            ).scalar()
            or 0
        )
        before = connection.execute(text("SELECT COUNT(*) FROM ad_stat")).scalar() or 0
        connection.execute(text(DEDUP_SQL))
        after = connection.execute(text("SELECT COUNT(*) FROM ad_stat")).scalar() or 0

        print(f"staging 原始行数：{raw}")
        print(f"按主键去重后行数：{distinct}")
        print(f"重复行数：{raw - distinct}")
        print(f"事实表行数：{before} -> {after}（幂等写回）")

        if not args.keep:
            connection.execute(text("DROP TABLE IF EXISTS ad_stat_staging"))


if __name__ == "__main__":
    main()
