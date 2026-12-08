from datetime import date, timedelta

from app.core.time_range import resolve_date_range, to_sql_filter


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
