"""取数区间对齐：把「最近 N 天」落到库里真正有数据的那几天。

此前口径问题很隐蔽：库里只到 12-08，用户问「最近 7 天」，SQL 取 12-09~12-15
返回空，或取 12-04~12-10 只命中 5 天却当 7 天用，结论会系统性偏低。这里统一
在生成 SQL 前把滚动窗口整体前移到最后可用日，并把「实际用了哪几天、缺哪几天」
交给回答前缀，保证数字和口径对得上。

只对**滚动窗口**（最近 N 天 / 近一周 / 未给时间时的默认 7 天）生效；用户写了
具体日期或「上周、昨天」这类固定区间时不改区间，只由新鲜度提醒兜底。
"""

from __future__ import annotations

import re
import time
from datetime import date, timedelta

from app.core import db

_CACHE_TTL_SEC = 120
CHANNEL_LABELS = {
    "douyin": "抖音",
    "kuaishou": "快手",
    "xiaohongshu": "小红书",
    "bilibili": "哔哩哔哩",
}
_cache: dict[str, tuple[float, date | None, date | None]] = {}

# 问句里出现这些词，说明问的是某个具体渠道的覆盖
_CHANNEL_WORDS = (
    ("douyin", ("抖音", "douyin")),
    ("kuaishou", ("快手", "kuaishou")),
    ("xiaohongshu", ("小红书", "xiaohongshu")),
    ("bilibili", ("哔哩哔哩", "b站", "bilibili")),
)

_ROLLING_WINDOW = re.compile(
    r"(最近|近|过去|这)\s*(?:[0-9一二三四五六七八九十百]+\s*天|一周|1\s*周|七天|30\s*天)"
)
_EXPLICIT_DATE = re.compile(
    r"\d{4}\s*[-/年]\s*\d{1,2}|\d{1,2}\s*[/\-月]\s*\d{1,2}|\d{1,2}\s*[日号]"
)


def detect_channel(question: str) -> str:
    """问句里指定的渠道（空表示整体账户）。"""
    lowered = (question or "").lower()
    for channel, words in _CHANNEL_WORDS:
        if any(word in lowered for word in words):
            return channel
    return ""


def _query_span(channel: str) -> tuple[date | None, date | None]:
    """某个渠道（或全账户）的起止日；失败返回 (None, None)。"""
    now = time.time()
    cached = _cache.get(channel)
    if cached and now - cached[0] < _CACHE_TTL_SEC:
        return cached[1], cached[2]
    if channel:
        sql = (
            "SELECT MIN(s.stat_date) AS started, MAX(s.stat_date) AS latest "
            "FROM ad_stat AS s JOIN ad_plan AS p ON p.plan_id = s.plan_id "
            "WHERE p.channel = :channel"
        )
        params = {"channel": channel}
    else:
        sql = "SELECT MIN(stat_date) AS started, MAX(stat_date) AS latest FROM ad_stat"
        params = None
    started = latest = None
    try:
        _columns, rows = db.execute_select(sql, 1, params)
        if rows:
            started = _as_date(rows[0].get("started"))
            latest = _as_date(rows[0].get("latest"))
    except Exception:
        started = latest = None
    _cache[channel] = (now, started, latest)
    return started, latest


def _as_date(value) -> date | None:
    if isinstance(value, date):
        return value
    if value is None:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def reset_cache() -> None:
    _cache.clear()


def is_rolling_window(question: str, time_matched: bool) -> bool:
    """相对滚动窗口（且没写具体日期）才允许整体前移。"""
    text = (question or "").strip()
    if _EXPLICIT_DATE.search(text):
        return False
    if _ROLLING_WINDOW.search(text):
        return True
    # 没识别到时间时走默认「最近 7 天」，同样属于滚动窗口
    return not time_matched


def align(
    start: date,
    end: date,
    question: str,
    *,
    time_matched: bool = True,
    today: date | None = None,
    span: tuple[date | None, date | None] | None = None,
) -> tuple[date, date, str]:
    """把不能覆盖的尾段整体前移，返回 (新起始, 新结束, 口径说明)。

    span 用于指定目标数据源的真实起止日（如命中的用户导入表），不传则按核心表 /
    渠道的 ad_stat 覆盖范围对齐。
    """
    if not is_rolling_window(question, time_matched):
        return start, end, ""
    channel = detect_channel(question)
    if span is not None:
        first, latest = span
    else:
        first, latest = _query_span(channel)
    if latest is None or end <= latest:
        return start, end, ""
    days = (end - start).days + 1
    new_end = latest
    new_start = latest - timedelta(days=days - 1)
    if first and new_start < first:
        new_start = first
    if new_start == start and new_end == end:
        return start, end, ""
    actual_days = (new_end - new_start).days + 1
    today = today or date.today()
    missing_from = new_end + timedelta(days=1)
    missing_to = max(end, today - timedelta(days=1))
    scope = f"{CHANNEL_LABELS.get(channel, channel)}数据" if channel else "数据"
    if missing_from <= missing_to:
        gap = f"{missing_from:%m-%d} 至 {missing_to:%m-%d} 还没导入"
    else:
        gap = f"{new_end:%m-%d} 之后还没导入"
    note = (
        f"库内{scope}只到 {new_end.isoformat()}，已按最近 {actual_days} 天"
        f"（{new_start.isoformat()} 至 {new_end.isoformat()}）计算；{gap}。"
    )
    return new_start, new_end, note
