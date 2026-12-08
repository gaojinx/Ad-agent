"""自然语言时间范围解析。

相对时间必须以数据表最大日期为基准，避免模型自行猜日期。
"""

from __future__ import annotations

import re
from datetime import date, timedelta


def resolve_date_range(question: str, base_date: date | None = None) -> tuple[date, date]:
    base = base_date or date.today()
    text = question or ""

    if "今天" in text:
        return base, base

    if "昨天" in text or "昨日" in text:
        # 数据最新一天是今天时，“昨天”= 今天-1；数据本身只到昨天时直接用最新一天
        end = base - timedelta(days=1) if base == date.today() else base
        return end, end

    if "上周" in text:
        monday = base - timedelta(days=base.weekday())
        return monday - timedelta(days=7), monday - timedelta(days=1)

    if "本周" in text:
        return base - timedelta(days=base.weekday()), base

    if "上月" in text or "上个月" in text:
        first_this_month = base.replace(day=1)
        last_prev_month = first_this_month - timedelta(days=1)
        return last_prev_month.replace(day=1), last_prev_month

    if "本月" in text or "这个月" in text:
        return base.replace(day=1), base

    if "最近一个月" in text or "近一个月" in text:
        return base - timedelta(days=29), base

    match = re.search(r"(?:最近|近|过去)\s*(\d+)\s*天", text)
    if match:
        days = max(1, int(match.group(1)))
        return base - timedelta(days=days - 1), base

    return base - timedelta(days=6), base


def to_sql_filter(start: date, end: date, alias: str = "s") -> str:
    return f"{alias}.stat_date BETWEEN '{start.isoformat()}' AND '{end.isoformat()}'"
