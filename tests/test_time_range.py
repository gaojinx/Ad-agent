from datetime import date, timedelta

from app.core.time_range import (
    find_reversed_date_range,
    resolve_compare_periods,
    resolve_date_range,
    resolve_date_range_detail,
    to_sql_filter,
)


def test_default_last_7_days():
    assert resolve_date_range("看一下消耗", date(2026, 12, 7)) == (
        date(2026, 12, 1),
        date(2026, 12, 7),
    )


def test_last_n_days():
    assert resolve_date_range("最近30天各计划消耗", date(2026, 12, 7)) == (
        date(2026, 11, 8),
        date(2026, 12, 7),
    )


def test_yesterday_uses_latest_when_data_ends_before_today():
    today = date.today()
    latest = today - timedelta(days=2)
    assert resolve_date_range("昨日投放日报", latest) == (latest, latest)


def test_yesterday_when_base_is_today():
    today = date.today()
    assert resolve_date_range("昨天消耗", today) == (
        today - timedelta(days=1),
        today - timedelta(days=1),
    )


def test_last_week():
    assert resolve_date_range("上周各计划消耗", date(2026, 12, 9)) == (
        date(2026, 11, 30),
        date(2026, 12, 6),
    )


def test_this_month_and_last_month():
    assert resolve_date_range("本月消耗", date(2026, 12, 9)) == (
        date(2026, 12, 1),
        date(2026, 12, 9),
    )
    assert resolve_date_range("上月消耗", date(2026, 12, 9)) == (
        date(2026, 11, 1),
        date(2026, 11, 30),
    )


def test_sql_filter():
    assert (
        to_sql_filter(date(2026, 12, 1), date(2026, 12, 7))
        == "s.stat_date BETWEEN '2026-12-01' AND '2026-12-07'"
    )


def test_week_before_last():
    assert resolve_date_range("上上周各计划消耗", date(2026, 12, 9)) == (
        date(2026, 11, 23),
        date(2026, 11, 29),
    )


def test_last_two_weeks():
    assert resolve_date_range("近两周各渠道消耗", date(2026, 12, 9)) == (
        date(2026, 11, 26),
        date(2026, 12, 9),
    )


def test_last_n_months_with_chinese_number():
    assert resolve_date_range("最近三个月各计划消耗", date(2026, 12, 9)) == (
        date(2026, 10, 1),
        date(2026, 12, 9),
    )


def test_bare_month_and_cross_year():
    assert resolve_date_range("11月各计划消耗", date(2026, 12, 9)) == (
        date(2026, 11, 1),
        date(2026, 11, 30),
    )
    # 1 月问 11 月，应回到上一年
    assert resolve_date_range("11月各计划消耗", date(2026, 1, 9)) == (
        date(2025, 11, 1),
        date(2025, 11, 30),
    )


def test_absolute_date_and_month():
    assert resolve_date_range("2026-11-20 当天消耗", date(2026, 12, 9)) == (
        date(2026, 11, 20),
        date(2026, 11, 20),
    )
    assert resolve_date_range("2026-11 的消耗", date(2026, 12, 9)) == (
        date(2026, 11, 1),
        date(2026, 11, 30),
    )


def test_month_day_without_year():
    base = date(2026, 12, 8)
    for question in ("重新把数据发我12/7的数据", "12-7 的消耗", "12月7日消耗"):
        assert resolve_date_range(question, base) == (
            date(2026, 12, 7),
            date(2026, 12, 7),
        ), question


def test_month_day_range_and_cross_year():
    assert resolve_date_range("12/1-12/7的消耗", date(2026, 12, 8)) == (
        date(2026, 12, 1),
        date(2026, 12, 7),
    )
    # 1 月问 11/20，应回到上一年
    assert resolve_date_range("11/20 的消耗", date(2026, 1, 5)) == (
        date(2025, 11, 20),
        date(2025, 11, 20),
    )


def test_reversed_date_range_detection():
    base = date(2026, 12, 9)
    assert find_reversed_date_range("算一下12/8到10/7号的消耗", base) == (
        date(2026, 12, 8),
        date(2026, 10, 7),
    )
    assert find_reversed_date_range("算一下10/7到12/8号的消耗", base) is None
    assert find_reversed_date_range("2026-12-08 到 2026-10-07 的消耗", base) == (
        date(2026, 12, 8),
        date(2026, 10, 7),
    )
    assert find_reversed_date_range("12/1-12/7的消耗", base) is None


def test_yesterday_and_today_combined():
    # 以数据最新日作为“今天”，组合表达应返回两天而不是只取今天
    assert resolve_date_range("昨天和今天的消耗对比", date(2026, 12, 9)) == (
        date(2026, 12, 8),
        date(2026, 12, 9),
    )


def test_day_before_yesterday():
    assert resolve_date_range("前天消耗", date(2026, 12, 9)) == (
        date(2026, 12, 7),
        date(2026, 12, 7),
    )


def test_unmatched_expression_is_marked():
    start, end, matched = resolve_date_range_detail("双十一各计划消耗", date(2026, 12, 9))
    assert matched is False
    assert (start, end) == (date(2026, 12, 3), date(2026, 12, 9))
    assert resolve_date_range_detail("最近7天消耗", date(2026, 12, 9))[2] is True


def test_compare_periods_parse_this_week_and_last_week():
    periods = resolve_compare_periods("本周和上周的消耗对比", date(2026, 12, 21))
    assert periods == [
        {"label": "本周", "start": date(2026, 12, 21), "end": date(2026, 12, 21)},
        {"label": "上周", "start": date(2026, 12, 14), "end": date(2026, 12, 20)},
    ]
    # 顺序按问句原样保留
    reversed_periods = resolve_compare_periods("上周和本周消耗对比", date(2026, 12, 21))
    assert [item["label"] for item in reversed_periods] == ["上周", "本周"]


def test_compare_periods_parse_recent_days_and_previous_days():
    periods = resolve_compare_periods("最近7天和前7天消耗对比", date(2026, 12, 21))
    assert periods == [
        {"label": "最近7天", "start": date(2026, 12, 15), "end": date(2026, 12, 21)},
        {"label": "前7天", "start": date(2026, 12, 8), "end": date(2026, 12, 14)},
    ]


def test_compare_periods_requires_compare_cue_and_two_periods():
    assert resolve_compare_periods("本周消耗", date(2026, 12, 21)) == []
    assert resolve_compare_periods("昨天和今天的消耗对比", date(2026, 12, 9)) == [
        {"label": "昨天", "start": date(2026, 12, 8), "end": date(2026, 12, 8)},
        {"label": "今天", "start": date(2026, 12, 9), "end": date(2026, 12, 9)},
    ]
