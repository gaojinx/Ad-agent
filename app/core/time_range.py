"""自然语言时间范围解析。

相对时间必须以数据表最大日期为基准，避免模型自行猜日期。
未命中任何规则时返回 matched=False，由调用方标注“默认最近 7 天”。
"""

from __future__ import annotations

import re
from datetime import date, timedelta

DEFAULT_DAYS = 7
_CN_DIGITS = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_NUM_PATTERN = r"(\d+|[一二两三四五六七八九十]+)"
_MONTH_NUM = r"(\d{1,2}|[一二三四五六七八九十]{1,3})"
_COMPARE_CUES = ("对比", "相比", "比较", "vs", "VS", "环比", "同比")
_COMPARE_SPLIT_RE = re.compile(r"(?:对比|相比|比较|vs|VS|环比|同比|和|与|跟|同|、)")

# 问“今天几号 / 现在几点”这类日历问题，不是投放取数，也不能被多轮追问改写。
_CALENDAR_QUESTION = re.compile(
    r"^(?:请问|问一下)?(?:今天|今日|现在|当前|此刻)?(?:是)?(?:的)?"
    r"(?:几号|几月几[日号]?|多少号|星期几|礼拜几|周几|几点(?:钟)?|几时|"
    r"什么日期|什么时间|多少点|日期|时间)"
    r"[了呀啊呢钟?？。！!\s]*$"
)


def is_calendar_question(text: str) -> bool:
    """是否在问日期 / 星期 / 当前时间等日历信息。"""
    return _CALENDAR_QUESTION.fullmatch((text or "").strip()) is not None


def _to_int(value: str) -> int | None:
    if value.isdigit():
        return int(value)
    if value == "十":
        return 10
    if "十" in value:
        tens, _, ones = value.partition("十")
        tens_value = _CN_DIGITS.get(tens, 1) if tens else 1
        ones_value = _CN_DIGITS.get(ones, 0) if ones else 0
        return tens_value * 10 + ones_value
    return _CN_DIGITS.get(value)


def _month_range(year: int, month: int) -> tuple[date, date]:
    first = date(year, month, 1)
    next_month = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return first, next_month - timedelta(days=1)


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def _parse_abs_date(year: str, month: str, day: str) -> date | None:
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


# 绝对日期区间：2026-12-01 到 2026-12-23（连接词 到/至/~/—/→/止于/直到/之间）
_ABS_RANGE_RE = re.compile(
    r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})\s*[日号]?\s*"
    r"(?:到|至|~|～|—|–|→|-|止于|直到|之间)\s*"
    r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})\s*[日号]?"
)


def _resolve_abs_range(text: str) -> tuple[date, date] | None:
    """「2026-12-01 到 2026-12-23」这类显式起止区间；无法成对解析时返回 None。"""
    for match in _ABS_RANGE_RE.finditer(text):
        first = _parse_abs_date(match.group(1), match.group(2), match.group(3))
        second = _parse_abs_date(match.group(4), match.group(5), match.group(6))
        if first and second:
            return min(first, second), max(first, second)
    return None


def resolve_date_range_detail(
    question: str, base_date: date | None = None
) -> tuple[date, date, bool]:
    """返回 (start, end, matched)；matched=False 表示按默认最近 7 天兜底。"""
    base = base_date or date.today()
    text = question or ""

    # 绝对日期区间优先：2026-12-01 到 2026-12-23（看板自定义区间下钻等）
    abs_range = _resolve_abs_range(text)
    if abs_range:
        return abs_range[0], abs_range[1], True

    # 绝对日期：2026-11-20 / 2026年11月20日
    match = re.search(r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})", text)
    if match:
        value = _parse_abs_date(match.group(1), match.group(2), match.group(3))
        if value:
            return value, value, True

    # 绝对月份：2026-11 / 2026年11月
    match = re.search(r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*月?(?!\s*[-/]?\s*\d)", text)
    if match:
        try:
            start, end = _month_range(int(match.group(1)), int(match.group(2)))
            return start, end, True
        except ValueError:
            pass

    # 不带年份的月/日：12/7、12-7、12月7日（多个日期视为区间，如 12/1-12/7）
    day_matches = re.findall(
        r"(?<!\d)(\d{1,2})\s*[/\-月]\s*(\d{1,2})\s*[日号]?(?!\d)", text
    )
    if day_matches:
        parsed: list[date] = []
        for month_text, day_text in day_matches:
            month, day = int(month_text), int(day_text)
            if not (1 <= month <= 12 and 1 <= day <= 31):
                continue
            # 未来月份视为上一年，避免 1 月问 11 月时算到今年
            year = base.year if month <= base.month else base.year - 1
            try:
                parsed.append(date(year, month, day))
            except ValueError:
                continue
        if parsed:
            return min(parsed), max(parsed), True

    # 多日组合：以数据最新日作为“今天”，避免只取到今天
    if ("今天" in text) and ("昨天" in text or "昨日" in text):
        return base - timedelta(days=1), base, True

    if "前天" in text:
        target = base - timedelta(days=2)
        return target, target, True

    if "今天" in text:
        return base, base, True

    if "昨天" in text or "昨日" in text:
        # 数据最新一天是今天时，“昨天”= 今天-1；数据本身只到昨天时直接用最新一天
        end = base - timedelta(days=1) if base == date.today() else base
        return end, end, True

    # “上上周”必须先于“上周”判断
    if "上上周" in text:
        monday = base - timedelta(days=base.weekday())
        return monday - timedelta(days=14), monday - timedelta(days=8), True

    if "上周" in text:
        monday = base - timedelta(days=base.weekday())
        return monday - timedelta(days=7), monday - timedelta(days=1), True

    if "本周" in text:
        return base - timedelta(days=base.weekday()), base, True

    if "上月" in text or "上个月" in text:
        first_this_month = base.replace(day=1)
        last_prev_month = first_this_month - timedelta(days=1)
        return last_prev_month.replace(day=1), last_prev_month, True

    if "本月" in text or "这个月" in text:
        return base.replace(day=1), base, True

    if any(word in text for word in ("近两周", "最近两周", "过去两周")):
        return base - timedelta(days=13), base, True

    if "最近一个月" in text or "近一个月" in text:
        return base - timedelta(days=29), base, True

    # 最近 N 个月 / 近 N 个月（支持“最近三个月”）
    match = re.search(rf"(?:最近|近|过去)\s*{_NUM_PATTERN}\s*个?月", text)
    if match:
        months = _to_int(match.group(1)) or 1
        year, month = _shift_month(base.year, base.month, -(max(1, months) - 1))
        return date(year, month, 1), base, True

    match = re.search(rf"(?:最近|近|过去)\s*{_NUM_PATTERN}\s*天", text)
    if match:
        days = _to_int(match.group(1)) or 1
        return base - timedelta(days=max(1, days) - 1), base, True

    # 裸月份：11月（含跨年，取下一年才有意义的年份）
    match = re.search(
        rf"(?<![0-9一二三四五六七八九十]){_MONTH_NUM}\s*月(?!\s*[-/]?\s*\d)", text
    )
    if match:
        month = _to_int(match.group(1))
        if month and 1 <= month <= 12:
            year = base.year if month <= base.month else base.year - 1
            start, end = _month_range(year, month)
            return start, end, True

    return base - timedelta(days=DEFAULT_DAYS - 1), base, False


def resolve_compare_periods(
    question: str, base_date: date | None = None
) -> list[dict[str, object]]:
    """识别「本周和上周对比」这类多时段对比问句，返回按问句顺序排列的时段。

    仅在有明确对比语义（对比/相比/比较/vs/环比/同比）且至少解析出两个时段时返回；
    普通单时段问句返回空列表，调用方继续沿用 ``resolve_date_range_detail``。
    """
    text = question or ""
    if not any(cue in text for cue in _COMPARE_CUES):
        return []
    base = base_date or date.today()
    parts = _COMPARE_SPLIT_RE.split(text)
    periods: list[dict[str, object]] = []
    pending_previous: list[tuple[str, int]] = []
    for raw in parts:
        segment = raw.strip()
        if not segment:
            continue
        expr = find_time_expression(segment)
        if expr:
            if expr in ("昨天", "昨日") and "今天" in text:
                target = base - timedelta(days=1)
                periods.append({"label": expr, "start": target, "end": target})
                continue
            start, end, matched = resolve_date_range_detail(segment, base)
            if matched:
                periods.append({"label": expr, "start": start, "end": end})
                continue
        previous_days = re.search(
            rf"(?:前|之前|上一个|上个)\s*{_NUM_PATTERN}\s*天", segment
        )
        if previous_days:
            days = _to_int(previous_days.group(1)) or 0
            if days > 0:
                pending_previous.append((previous_days.group(0).replace(" ", ""), days))
    for label, days in pending_previous:
        if not periods:
            break
        anchor = periods[-1]["start"]
        if not isinstance(anchor, date):
            continue
        end = anchor - timedelta(days=1)
        periods.append({"label": label, "start": end - timedelta(days=days - 1), "end": end})
    deduped: list[dict[str, object]] = []
    seen: set[tuple[date, date]] = set()
    for item in periods:
        key = (item["start"], item["end"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    if len(deduped) < 2:
        return []
    return deduped[:3]


def find_time_expression(text: str) -> str | None:
    """返回问句中命中的时间表达原文（与 resolve_date_range_detail 同一判定顺序）。

    供上下文槽位使用：继承/替换时保留自然语言表达而不是日期。
    """
    t = text or ""
    if not t:
        return None
    match = re.search(r"\d{4}\s*[-/年]\s*\d{1,2}\s*[-/月]\s*\d{1,2}", t)
    if match:
        return match.group(0)
    match = re.search(r"\d{4}\s*[-/年]\s*\d{1,2}\s*月?", t)
    if match:
        return match.group(0)
    # 12/7、12-7、12月7日；多个日期返回整段，保留区间语义
    day_matches = list(
        re.finditer(r"(?<!\d)\d{1,2}\s*[/\-月]\s*\d{1,2}\s*[日号]?(?!\d)", t)
    )
    if day_matches:
        return t[day_matches[0].start(): day_matches[-1].end()]
    if ("今天" in t) and ("昨天" in t or "昨日" in t):
        return "昨天和今天"
    for word in (
        "今天", "前天", "昨天", "昨日", "上上周", "上周", "本周", "上月", "上个月",
        "本月", "这个月", "近两周", "最近两周", "过去两周", "最近一个月", "近一个月",
    ):
        if word in t:
            return word
    match = re.search(rf"(?:最近|近|过去)\s*{_NUM_PATTERN}\s*个?月", t)
    if match:
        return match.group(0)
    match = re.search(rf"(?:最近|近|过去)\s*{_NUM_PATTERN}\s*天", t)
    if match:
        return match.group(0)
    match = re.search(
        rf"(?<![0-9一二三四五六七八九十]){_MONTH_NUM}\s*月(?!\s*[-/]?\s*\d)", t
    )
    if match:
        return match.group(0)
    return None


def resolve_date_range(question: str, base_date: date | None = None) -> tuple[date, date]:
    start, end, _ = resolve_date_range_detail(question, base_date)
    return start, end


def find_reversed_date_range(
    question: str, base_date: date | None = None
) -> tuple[date, date] | None:
    """找出写反的起止日期，如「12/8到10/7」。

    只处理问句里恰好两个日期、且第一个晚于第二个的情况。返回值保留
    用户原始顺序（first, second），调用方可用 sorted 得到实际查询区间。
    """
    text = question or ""
    base = base_date or date.today()

    absolute = re.findall(
        r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})", text
    )
    if len(absolute) == 2:
        try:
            first = date(int(absolute[0][0]), int(absolute[0][1]), int(absolute[0][2]))
            second = date(int(absolute[1][0]), int(absolute[1][1]), int(absolute[1][2]))
        except ValueError:
            return None
        return (first, second) if first > second else None

    day_matches = re.findall(
        r"(?<!\d)(\d{1,2})\s*[/\-月]\s*(\d{1,2})\s*[日号]?(?!\d)", text
    )
    if len(day_matches) != 2:
        return None

    parsed: list[date] = []
    for month_text, day_text in day_matches:
        month, day = int(month_text), int(day_text)
        if not (1 <= month <= 12 and 1 <= day <= 31):
            return None
        year = base.year if month <= base.month else base.year - 1
        try:
            parsed.append(date(year, month, day))
        except ValueError:
            return None
    return (parsed[0], parsed[1]) if parsed[0] > parsed[1] else None


def to_sql_filter(start: date, end: date, alias: str = "s") -> str:
    return f"{alias}.stat_date BETWEEN '{start.isoformat()}' AND '{end.isoformat()}'"
