"""取数区间对齐：最近 N 天要落到库里真正有数据的那几天。"""

from datetime import date

from app.core import coverage


def test_rolling_window_detected():
    assert coverage.is_rolling_window("最近 7 天抖音各计划的线索成本", time_matched=True)
    assert coverage.is_rolling_window("近一周消耗", time_matched=True)
    # 没识别到时间时按默认最近 7 天处理，同属滚动窗口
    assert coverage.is_rolling_window("抖音计划线索成本", time_matched=False)


def test_fixed_range_not_shifted():
    # 用户写了具体日期 / 「上周 / 昨天」这类固定区间，不自动改口径
    assert not coverage.is_rolling_window("12/14 的数据", time_matched=True)
    assert not coverage.is_rolling_window("上周投产比最差的计划", time_matched=True)
    assert not coverage.is_rolling_window("2026-12-10 消耗", time_matched=True)


def test_align_shifts_to_last_available_day(monkeypatch):
    monkeypatch.setattr(
        coverage, "_query_span", lambda channel: (date(2026, 9, 14), date(2026, 12, 8))
    )
    start, end, note = coverage.align(
        date(2026, 12, 9), date(2026, 12, 15), "最近 7 天抖音各计划的线索成本"
    )
    assert (start, end) == (date(2026, 12, 2), date(2026, 12, 8))
    assert "2026-12-08" in note and "7 天" in note


def test_align_keeps_range_when_data_is_fresh(monkeypatch):
    monkeypatch.setattr(
        coverage, "_query_span", lambda channel: (date(2026, 9, 14), date(2026, 12, 15))
    )
    start, end, note = coverage.align(
        date(2026, 12, 9), date(2026, 12, 15), "最近 7 天各渠道消耗"
    )
    assert (start, end, note) == (date(2026, 12, 9), date(2026, 12, 15), "")


def test_align_uses_explicit_imported_span(monkeypatch):
    # 点名命中导入表时，滚动窗口应落到该导入表自己的日期范围，而不是 core ad_stat 的日期
    monkeypatch.setattr(
        coverage, "_query_span", lambda channel: (date(2026, 9, 14), date(2026, 12, 20))
    )
    start, end, note = coverage.align(
        date(2026, 12, 15),
        date(2026, 12, 21),
        "查一下宝可梦最近7天消耗",
        time_matched=True,
        span=(date(2026, 12, 8), date(2026, 12, 10)),
    )
    assert (start, end) == (date(2026, 12, 8), date(2026, 12, 10))
    assert "2026-12-10" in note and "3 天" in note


def test_align_does_not_touch_explicit_date(monkeypatch):
    monkeypatch.setattr(
        coverage, "_query_span", lambda channel: (date(2026, 9, 14), date(2026, 12, 8))
    )
    start, end, note = coverage.align(date(2026, 12, 14), date(2026, 12, 14), "12/14 的数据")
    assert (start, end, note) == (date(2026, 12, 14), date(2026, 12, 14), "")
