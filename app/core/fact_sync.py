"""把导入数据源并入分析主表 ad_stat，让「导入的数据」直接参与取数分析。

以前导入只落在 imp_* 独立表里，ad_stat 停在旧日期，于是出现「我导了 12/10 的
数据，为什么最近 7 天还是 12-08」这类问题。这里按「数据源 + 日期」把导入表
重写成 ad_stat 口径（同一数据源同一天先删后插，幂等），并把计划补进 ad_plan。

约定：
- ad_stat 增加 source_table 列标识来源；手工种子数据 source_table 为空。
- 导入数据通常是计划粒度，没有创意，creative_id 统一写 0；
- 平台名映射到 ad_plan.channel，映射不到的平台原样小写作为 channel；
- 只要导入/同步的数据标注了平台就并入主表（含「巨量引擎（模拟）」等
  模拟源：内置 mock 数据源是默认可用数据源，不能让它同步后分析主表
  仍停在旧日期）。未标注平台的表仍不并入，避免渠道维度出现 unknown。
"""

from __future__ import annotations

import logging
import zlib
from datetime import date
from typing import Any

from sqlalchemy import text

from app.core import db

logger = logging.getLogger(__name__)

# 平台名（可能带后缀）→ ad_plan.channel 取值
CHANNEL_BY_PLATFORM = (
    ("哔哩哔哩", "bilibili"),
    ("bilibili", "bilibili"),
    ("b站", "bilibili"),
    ("巨量", "douyin"),
    ("抖音", "douyin"),
    ("douyin", "douyin"),
    ("快手", "kuaishou"),
    ("kuaishou", "kuaishou"),
    ("小红书", "xiaohongshu"),
    ("xiaohongshu", "xiaohongshu"),
)
METRIC_COLUMNS = ("cost", "impression", "click", "leads", "conversion", "revenue")
# 导入表里同一指标可能出现的列名变体
METRIC_ALIASES = {
    "cost": ("cost", "spend", "消耗"),
    "impression": ("impression", "show", "曝光"),
    "click": ("click", "点击"),
    "leads": ("leads", "clue", "线索"),
    "conversion": ("conversion", "convert", "转化"),
    "revenue": ("revenue", "gmv", "income", "成交", "收入"),
}

_SOURCE_COLUMN = "source_table"
_CREATIVE_SENTINEL = 0


class FactSyncError(RuntimeError):
    """并入主表失败（表结构/字段不满足主表口径）。"""


def channel_for(platform: str) -> str:
    """平台名映射到渠道码；映射不到时返回小写规范名，保证能落 ad_plan.channel。"""
    raw = (platform or "").strip()
    lowered = raw.lower()
    for keyword, channel in CHANNEL_BY_PLATFORM:
        if keyword in lowered:
            return channel
    slug = "".join(ch if ch.isascii() and ch.isalnum() else "_" for ch in lowered)
    return (slug.strip("_") or "unknown")[:32]


def invalidate_analysis_caches() -> None:
    """数据主表或导入表变化后，清理所有依赖「数据截止日/表结构」的缓存。

    之前各模块各自清理一部分（schema/date/allowed），漏了 coverage 与
    freshness 的日期缓存，导致刚导完数据仍按旧截止日回答「最近 N 天」。
    """
    try:
        from app.core import answer_cache, coverage, freshness, sql_guard

        coverage.reset_cache()
        freshness.reset_cache()
        answer_cache.clear()
        sql_guard.reset_allowed_cache()
    except Exception as exc:  # noqa: BLE001 - 缓存清理失败不应阻断数据写入结果
        logger.warning("invalidate analysis caches failed: %s", exc)
    try:
        from app.core import nodes

        nodes.reset_schema_cache()
        nodes.reset_date_cache()
    except Exception as exc:  # noqa: BLE001
        logger.warning("invalidate nodes caches failed: %s", exc)


def _ensure_source_column(conn) -> None:
    exists = conn.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = 'ad_stat' "
            f"AND column_name = '{_SOURCE_COLUMN}'"
        )
    ).scalar()
    if not exists:
        conn.execute(
            text(f"ALTER TABLE ad_stat ADD COLUMN {_SOURCE_COLUMN} VARCHAR(64) NULL")
        )
        conn.execute(
            text(f"ALTER TABLE ad_stat ADD KEY idx_source_date ({_SOURCE_COLUMN}, stat_date)")
        )


def _registry(conn, table: str) -> dict[str, Any] | None:
    row = conn.execute(
        text(
            "SELECT table_name, display_name, platform, columns_json "
            "FROM imported_table WHERE table_name = :t"
        ),
        {"t": table},
    ).mappings().first()
    return dict(row) if row else None


def _actual_columns(conn, table: str) -> list[str]:
    rows = conn.execute(
        text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = :t"
        ),
        {"t": table},
    ).scalars().all()
    return [str(item).lower() for item in rows]


def _pick(columns: list[str], aliases: tuple[str, ...]) -> str | None:
    for alias in aliases:
        if alias in columns:
            return alias
    return None


def _stable_plan_id(channel: str, plan_name: str) -> int:
    """没有计划ID时，用渠道+计划名生成稳定的正整数ID，保证每日导入对上同一计划。"""
    digest = zlib.crc32(f"{channel}|{plan_name}".encode("utf-8")) % 900_000_000
    return 900_000_000 + digest


def _ensure_plan(conn, plan_id: int, plan_name: str, channel: str, first_date: date) -> None:
    conn.execute(
        text(
            "INSERT INTO ad_plan (plan_id, plan_name, channel, budget, status, start_date) "
            "VALUES (:id, :name, :channel, 0, 'running', :start) "
            "ON DUPLICATE KEY UPDATE plan_name = VALUES(plan_name), channel = VALUES(channel)"
        ),
        {
            "id": plan_id,
            "name": (plan_name or f"{channel}-计划-{plan_id}")[:64],
            "channel": channel,
            "start": first_date,
        },
    )


def sync_table(table_name: str, *, force: bool = False) -> dict[str, Any]:
    """把一张导入表并入 ad_stat；返回写入统计（跳过时 rows=0 并带 reason）。"""
    table = (table_name or "").strip().lower()
    if not table:
        raise FactSyncError("表名不能为空")

    engine = db.get_rw_engine()
    with engine.begin() as conn:
        reg = _registry(conn, table)
        if not reg:
            raise FactSyncError(f"{table} 不在导入表登记里")
        platform = str(reg.get("platform") or "").strip()
        if not platform and not force:
            # 没有平台标签的表（手工周报等）不并入，避免渠道维度出现 unknown 污染大盘
            return {
                "table": table,
                "platform": platform,
                "rows": 0,
                "skipped": True,
                "reason": "该表未标注平台，未并入分析主表",
            }

        columns = _actual_columns(conn, table)
        date_column = _pick(columns, ("stat_date", "date", "data_date", "stat_day", "dt", "day"))
        if not date_column:
            return {
                "table": table,
                "platform": platform,
                "rows": 0,
                "skipped": True,
                "reason": "没有日期列，无法按日并入主表",
            }
        plan_name_column = _pick(columns, ("plan_name", "ad_name", "campaign_name", "计划名称"))
        if not plan_name_column:
            return {
                "table": table,
                "platform": platform,
                "rows": 0,
                "skipped": True,
                "reason": "没有计划名称列，无法对齐到 ad_plan",
            }
        plan_id_column = _pick(columns, ("plan_id", "ad_id"))

        metric_sql: dict[str, str] = {}
        for metric, aliases in METRIC_ALIASES.items():
            col = _pick(columns, aliases)
            if col:
                metric_sql[metric] = f"SUM(`{col}`)"
            else:
                metric_sql[metric] = "0"
        if not _pick(columns, METRIC_ALIASES["cost"]):
            return {
                "table": table,
                "platform": platform,
                "rows": 0,
                "skipped": True,
                "reason": "没有消耗列，无法并入主表",
            }

        channel = channel_for(platform)
        id_expr = f"`{plan_id_column}`" if plan_id_column else "NULL"
        account_column = _pick(columns, ("account_name", "账号名称", "账户名称"))
        account_expr = f"`{account_column}`" if account_column else "NULL"
        group_by = f"`{date_column}`, `{plan_name_column}`, {id_expr}"
        if account_column:
            group_by += f", `{account_column}`"
        sql = (
            f"SELECT `{date_column}` AS stat_date, `{plan_name_column}` AS plan_name, "
            f"{id_expr} AS plan_id, {account_expr} AS account_name, "
            + ", ".join(f"{expr} AS {metric}" for metric, expr in metric_sql.items())
            + f" FROM `{table}` WHERE `{date_column}` IS NOT NULL GROUP BY {group_by}"
        )
        rows = conn.execute(text(sql)).mappings().all()
        if not rows:
            return {
                "table": table,
                "platform": platform,
                "rows": 0,
                "skipped": True,
                "reason": "表里没有数据",
            }

        _ensure_source_column(conn)
        dates = sorted({row["stat_date"] for row in rows if row["stat_date"] is not None})

        # 同数据源同日先删后插：重复导入或补数都不会叠加
        # 只删本次文件里出现的日期，避免把历史其它日期一起删掉
        date_params = {f"d{index}": value for index, value in enumerate(dates)}
        placeholders = ", ".join(f":{key}" for key in date_params)
        conn.execute(
            text(
                "DELETE FROM ad_stat WHERE source_table = :s "
                f"AND stat_date IN ({placeholders})"
            ),
            {"s": table, **date_params},
        )

        payload: dict[tuple[Any, int], dict[str, Any]] = {}
        plans: dict[int, tuple[str, str, date]] = {}
        for row in rows:
            # 有的文件是账户粒度（没有计划名列值），退回账号名；再退回平台整体，
            # 保证「导进来的每一分钱」都能进主表，而不是被静默丢掉
            label = str(row["plan_name"] or "").strip() or str(row.get("account_name") or "").strip()
            if not label:
                label = f"{channel}-账户汇总"
            raw_plan_id = row["plan_id"]
            plan_id = (
                int(raw_plan_id)
                if raw_plan_id not in (None, 0)
                else _stable_plan_id(channel, label)
            )
            plans.setdefault(plan_id, (label, channel, row["stat_date"]))
            key = (row["stat_date"], plan_id)
            bucket = payload.get(key)
            if bucket is None:
                payload[key] = {
                    "stat_date": row["stat_date"],
                    "plan_id": plan_id,
                    "cost": float(row["cost"] or 0),
                    "impression": int(row["impression"] or 0),
                    "click": int(row["click"] or 0),
                    "leads": int(row["leads"] or 0),
                    "conversion": int(row["conversion"] or 0),
                    "revenue": float(row["revenue"] or 0),
                    "source": table,
                }
            else:
                # 同一计划同一天出现多行时合并，避免主键冲突
                bucket["cost"] += float(row["cost"] or 0)
                bucket["impression"] += int(row["impression"] or 0)
                bucket["click"] += int(row["click"] or 0)
                bucket["leads"] += int(row["leads"] or 0)
                bucket["conversion"] += int(row["conversion"] or 0)
                bucket["revenue"] += float(row["revenue"] or 0)

        items = list(payload.values())
        for plan_id, (plan_name, plan_channel, first_date) in plans.items():
            _ensure_plan(conn, plan_id, plan_name, plan_channel, first_date)

        if items:
            conn.execute(
                text(
                    "INSERT INTO ad_stat (stat_date, plan_id, creative_id, cost, impression, "
                    "click, leads, conversion, revenue, source_table) VALUES "
                    "(:stat_date, :plan_id, :creative_id, :cost, :impression, :click, "
                    ":leads, :conversion, :revenue, :source)"
                ),
                [{**item, "creative_id": _CREATIVE_SENTINEL} for item in items],
            )

    invalidate_analysis_caches()
    return {
        "table": table,
        "platform": platform,
        "rows": len(items),
        "dates": [str(item) for item in dates],
        "plans": len(plans),
        "skipped": False,
    }


def sync_all(*, force: bool = False) -> list[dict[str, Any]]:
    """把所有导入表并入主表（补历史用）。"""
    engine = db.get_read_engine()
    with engine.connect() as conn:
        tables = conn.execute(
            text("SELECT table_name FROM imported_table ORDER BY created_at")
        ).scalars().all()
    results: list[dict[str, Any]] = []
    for table in tables:
        try:
            results.append(sync_table(str(table), force=force))
        except Exception as exc:  # 单表失败不影响其它表
            logger.warning("fact sync failed for %s: %s", table, exc)
            results.append({"table": str(table), "rows": 0, "skipped": True, "reason": str(exc)[:120]})
    return results


def remove_source(table_name: str, *, dates: list[str] | None = None) -> int:
    """删除某张导入表写入 ad_stat 的来源行（撤销导入 / 删除导入表时调用）。

    dates 为空表示删除该来源的全部日期；否则只删指定日期。返回受影响行数。
    """
    table = (table_name or "").strip().lower()
    if not table:
        return 0
    engine = db.get_rw_engine()
    with engine.begin() as conn:
        _ensure_source_column(conn)
        if dates:
            params = {f"d{index}": value for index, value in enumerate(dates)}
            placeholders = ", ".join(f":{key}" for key in params)
            result = conn.execute(
                text(
                    "DELETE FROM ad_stat WHERE source_table = :s "
                    f"AND stat_date IN ({placeholders})"
                ),
                {"s": table, **params},
            )
        else:
            result = conn.execute(
                text("DELETE FROM ad_stat WHERE source_table = :s"), {"s": table}
            )
    invalidate_analysis_caches()
    return int(getattr(result, "rowcount", 0) or 0)
