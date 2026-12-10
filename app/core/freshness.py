"""数据新鲜度检查：判断 ad_stat 是否按时更新，避免拿旧数/半截数当结论。"""

from __future__ import annotations

import time
from datetime import date
from typing import Any

from app.config import get_settings
from app.core import db

_CACHE_TTL_SEC = 300
_cache: dict[str, Any] = {"at": 0.0, "value": None}


def _as_date(value: Any) -> date | None:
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
            value = _as_date(rows[0].get("latest"))
    except Exception:
        value = None
    _cache["at"] = now
    _cache["value"] = value
    return value


def reset_cache() -> None:
    _cache["at"] = 0.0
    _cache["value"] = None


def check(date_end: str | None = None, *, force: bool = False) -> dict[str, Any]:
    """返回新鲜度状态；date_end 为本次查询区间末尾，用于识别半截区间。"""
    latest = latest_stat_date(force=force)
    if latest is None:
        return {"ok": True, "latest": "", "lag_days": None, "message": ""}

    today = date.today()
    lag_days = max((today - latest).days, 0)
    max_lag = max(int(get_settings().data_max_lag_days), 0)
    messages: list[str] = []

    # 达到阈值即提示（含等于）：滞后恰为 DATA_MAX_LAG_DAYS 天时，“前天/昨天”这类
    # 数据锚定的相对时间已和自然日错位 1~2 天，静默回答会误导（追踪码 ebcf8e96）
    if lag_days and lag_days >= max_lag:
        messages.append(
            f"数据只更新到 {latest.isoformat()}，已滞后 {lag_days} 天，结论可能不代表最新投放情况。"
        )

    requested_end = _as_date(date_end)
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
