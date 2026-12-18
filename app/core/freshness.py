"""数据新鲜度检查：判断本次查询用到的表是否按时更新，避免拿旧数/半截数当结论。

回答链路会传入 SQL 实际引用的事实表：查询导入表时按导入表的日期列判断，
不再用 ad_stat 的截止日误报；未提供表清单（如健康检查）时才回落到 ad_stat。
"""

from __future__ import annotations

import json
import re
import time
from datetime import date, timedelta
from typing import Any

from app.config import get_settings
from app.core import db

_CACHE_TTL_SEC = 300
_cache: dict[str, Any] = {"at": 0.0, "value": None}

_TABLE_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_CORE_DATE_COLUMNS = {"ad_stat": "stat_date"}
_PREFERRED_DATE_COLUMNS = (
    "stat_date",
    "date",
    "data_date",
    "stat_day",
    "dt",
    "day",
)
# 时间戳类字段不是业务统计日，不能作为数据截止日
_NON_STAT_DATE_COLUMNS = {
    "created_at",
    "updated_at",
    "imported_at",
    "last_import_at",
    "start_date",
    "end_date",
}


def as_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if value is None:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def latest_stat_date(force: bool = False) -> date | None:
    """ad_stat 的最新统计日；查询失败返回 None，缓存 5 分钟。"""
    now = time.time()
    if not force and now - float(_cache.get("at") or 0) < _CACHE_TTL_SEC:
        return _cache.get("value")
    value: date | None = None
    try:
        _columns, rows = db.execute_select("SELECT MAX(stat_date) AS latest FROM ad_stat", 1)
        if rows:
            value = as_date(rows[0].get("latest"))
    except Exception:
        value = None
    _cache["at"] = now
    _cache["value"] = value
    return value


def reset_cache() -> None:
    """数据导入/同步后清空截止日缓存，避免继续用旧日期报缺口。"""
    _cache["at"] = 0.0
    _cache["value"] = None



def _pick_date_column(columns: list[dict[str, Any]]) -> str | None:
    """从导入表登记列里选业务日期列，优先 stat_date/date，忽略时间戳列。"""
    candidates: list[str] = []
    for item in columns:
        name = str(item.get("name") or "").lower()
        sql_type = str(item.get("type") or "").upper()
        if not name or not sql_type.startswith(("DATE", "DATETIME")):
            continue
        if name in _NON_STAT_DATE_COLUMNS:
            continue
        candidates.append(name)
    if not candidates:
        return None
    for preferred in _PREFERRED_DATE_COLUMNS:
        if preferred in candidates:
            return preferred
    return candidates[0]


def _imported_date_column(table: str) -> str | None:
    """读取导入表登记的列结构，失败时用 information_schema 兜底。"""
    try:
        _columns, rows = db.execute_select(
            "SELECT columns_json FROM imported_table WHERE table_name = :table",
            1,
            {"table": table},
        )
        raw = rows[0].get("columns_json") if rows else None
        if isinstance(raw, str):
            raw = json.loads(raw)
        if isinstance(raw, list):
            picked = _pick_date_column(raw)
            if picked:
                return picked
    except Exception:
        pass

    try:
        _columns, rows = db.execute_select(
            "SELECT column_name AS name, data_type AS type FROM information_schema.columns "
            "WHERE table_schema = :db AND table_name = :table "
            "AND data_type IN ('date', 'datetime', 'timestamp')",
            64,
            {"db": get_settings().mysql_db, "table": table},
        )
        items = [
            {"name": str(row.get("name") or ""), "type": str(row.get("type") or "")}
            for row in rows
        ]
        return _pick_date_column(items)
    except Exception:
        return None


def _max_table_date(table: str, date_column: str) -> date | None:
    """读取单表业务日期最大值；表名/列名均来自白名单与登记结构。"""
    if not _TABLE_RE.match(table) or not _TABLE_RE.match(date_column):
        return None
    try:
        _columns, rows = db.execute_select(
            f"SELECT MAX(`{date_column}`) AS latest FROM `{table}`", 1
        )
        return as_date(rows[0].get("latest")) if rows else None
    except Exception:
        return None


def _latest_for_tables(tables: list[str]) -> date | None:
    """取本次查询各事实表截止日的较早值；任一表缺数都应提醒，不能被新表掩盖。"""
    dates: list[date] = []
    for table in sorted({str(item).lower() for item in tables if str(item).strip()}):
        date_column = _CORE_DATE_COLUMNS.get(table)
        if date_column is None:
            # 核心维表（ad_plan/ad_creative）没有统计日，不参与新鲜度判断
            if table in {"ad_plan", "ad_creative", "ad_metric_meta"}:
                continue
            date_column = _imported_date_column(table)
        if not date_column:
            continue
        value = _max_table_date(table, date_column)
        if value is not None:
            dates.append(value)
    return min(dates) if dates else None


def _missing_note(latest: date, today: date) -> str:
    """缺口提示：把「还差哪几天」说清楚，用户才知道要补导什么。"""
    end = today - timedelta(days=1)
    if end <= latest:
        return ""
    days = (end - latest).days
    if days == 1:
        return f"，{end.strftime('%m-%d')} 的数据还没有导入"
    return f"，{latest + timedelta(days=1):%m-%d} 至 {end:%m-%d} 共 {days} 天数据还没有导入"


def check(
    date_end: str | None = None,
    *,
    force: bool = False,
    tables: list[str] | None = None,
) -> dict[str, Any]:
    """返回新鲜度状态；date_end 为本次查询区间末尾，tables 为 SQL 实际引用表。"""
    latest = (
        _latest_for_tables(tables)
        if tables is not None
        else latest_stat_date(force=force)
    )
    if latest is None:
        return {"ok": True, "latest": "", "lag_days": None, "message": ""}

    today = date.today()
    lag_days = max((today - latest).days, 0)
    max_lag = max(int(get_settings().data_max_lag_days), 0)
    messages: list[str] = []
    # 缺口只算到昨天：当天的数据通常次日才产出，算进缺口会让人以为漏导
    missing_note = _missing_note(latest, today)

    # 达到阈值即提示（含等于）：滞后恰为 DATA_MAX_LAG_DAYS 天时，“前天/昨天”这类
    # 数据锚定的相对时间已和自然日错位 1~2 天，静默回答会误导（追踪码 ebcf8e96）
    if lag_days and lag_days >= max_lag:
        messages.append(
            f"数据只更新到 {latest.isoformat()}，已滞后 {lag_days} 天"
            f"{missing_note}，结论只覆盖到 {latest.isoformat()}。"
        )

    requested_end = as_date(date_end)
    if requested_end and requested_end > latest:
        messages.append(
            f"查询区间末尾 {requested_end.isoformat()} 超出数据截止日 {latest.isoformat()}，"
            f"{latest.isoformat()} 之后按 0 或空值统计。"
        )

    return {
        "ok": not messages,
        "latest": latest.isoformat(),
        "lag_days": lag_days,
        "message": " ".join(messages),
    }
