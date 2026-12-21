"""目标达成趋势：按日累计值、达成率、周期窗口与边界。"""

from datetime import date

import pytest

from app.core import targets
from app.core.targets import TargetError


def _target(**overrides):
    base = {
        "id": "t1",
        "name": "12月线索成本目标",
        "metric": "cpl",
        "op": "lte",
        "target_value": 80.0,
        "period_type": "monthly",
        "scope_type": "all",
        "scope_value": "",
        "start_date": None,
        "end_date": None,
    }
    base.update(overrides)
    return base


def _rows(*items):
    keys = ("cost", "impression", "click", "conversion", "leads", "revenue")
    out = []
    for day, values in items:
        row = {"day": day}
        for key, value in zip(keys, values):
            row[key] = value
        out.append(row)
    return out


def test_trend_cpl_cumulative(monkeypatch):
    calls = []

    def fake(start, end, scope_type, scope_value):
        calls.append((start, end, scope_type, scope_value))
        return _rows(
            ("2026-12-01", (400, 10000, 500, 4, 5, 1000)),
            ("2026-12-02", (500, 10000, 500, 4, 5, 1200)),
            ("2026-12-03", (300, 10000, 500, 4, 5, 800)),
        )

    monkeypatch.setattr(targets, "_fetch_daily_totals", fake)
    result = targets.target_trend("t1", ref_date=date(2026, 12, 3), metrics_cfg={}, target_rows=[_target()])
    assert calls == [(date(2026, 12, 1), date(2026, 12, 3), "all", "")]
    assert result["period_start"] == "2026-12-01" and result["period_end"] == "2026-12-31"
    assert result["period_label"] == "2026年12月"
    assert result["metric_label"] == "线索成本" and result["target_text"] == "80.00元"
    points = result["points"]
    assert [p["date"] for p in points] == ["2026-12-01", "2026-12-02", "2026-12-03"]
    assert points[0]["actual"] == 80.0 and points[0]["pct"] == 100.0 and points[0]["achieved"] is True
    assert points[1]["actual"] == 90.0 and points[1]["pct"] == 88.9 and points[1]["achieved"] is False
    assert points[2]["actual"] == 80.0
    assert points[2]["pct"] == 100.0 and points[2]["achieved"] is True
    # 周期末预测：比率指标按同比例外推，节奏不变时预测值等于当前值
    projection = result["projection"]
    assert projection["days_total"] == 31 and projection["days_elapsed"] == 3 and projection["days_left"] == 28
    assert projection["value"] == 80.0 and projection["pct"] == 100.0
    assert projection["will_achieve"] is True and projection["finished"] is False
    assert "可保持达标" in projection["text"]


def test_trend_roi_gte(monkeypatch):
    monkeypatch.setattr(
        targets,
        "_fetch_daily_totals",
        lambda *_a: _rows(
            ("2026-12-01", (100, 0, 0, 0, 1, 100)),
            ("2026-12-02", (100, 0, 0, 0, 1, 200)),
        ),
    )
    target = _target(metric="roi", op="gte", target_value=1.2)
    result = targets.target_trend("t1", ref_date=date(2026, 12, 2), metrics_cfg={}, target_rows=[target])
    points = result["points"]
    # 累计：day1 100/100=1.0 → 83.3%；day2 300/200=1.5 → 125%
    assert result["metric_label"] == "投产比"
    assert points[0]["actual"] == 1.0 and points[0]["pct"] == 83.3 and points[0]["achieved"] is False
    assert points[1]["actual"] == 1.5 and points[1]["pct"] == 125.0 and points[1]["achieved"] is True


def test_trend_weekly_stops_at_ref_day(monkeypatch):
    calls = []

    def fake(start, end, scope_type, scope_value):
        calls.append((start, end, scope_type, scope_value))
        return _rows(("2026-12-16", (100, 0, 0, 0, 2, 0)))

    monkeypatch.setattr(targets, "_fetch_daily_totals", fake)
    # 2026-12-17 周四；周目标从周一 12-14 开始，趋势只取到参照日
    target = _target(metric="leads", op="gte", target_value=10, period_type="weekly", scope_type="channel", scope_value="douyin")
    result = targets.target_trend("t1", ref_date=date(2026, 12, 17), metrics_cfg={}, target_rows=[target])
    assert calls == [(date(2026, 12, 14), date(2026, 12, 17), "channel", "douyin")]
    assert result["period_start"] == "2026-12-14" and result["period_end"] == "2026-12-20"
    assert result["period_label"] == "12/14–12/20 周"
    assert result["scope_label"]
    points = result["points"]
    assert len(points) == 1
    assert points[0]["actual"] == 2.0 and points[0]["pct"] == 20.0 and points[0]["achieved"] is False
    projection = result["projection"]
    assert projection["days_total"] == 7 and projection["days_elapsed"] == 4 and projection["days_left"] == 3
    # 2 条 × 7/4 = 3.5 条，低于周目标 10 条
    assert projection["value"] == 3.5 and projection["pct"] == 35.0
    assert projection["will_achieve"] is False
    assert "将未达标" in projection["text"] and "12-20" in projection["text"]


def test_trend_custom_period_and_no_data(monkeypatch):
    monkeypatch.setattr(targets, "_fetch_daily_totals", lambda *_a: [])
    target = _target(
        period_type="custom",
        start_date="2026-12-01",
        end_date="2026-12-10",
    )
    result = targets.target_trend("t1", ref_date=date(2026, 12, 18), metrics_cfg={}, target_rows=[target])
    assert result["period_start"] == "2026-12-01" and result["period_end"] == "2026-12-10"
    assert result["period_label"] == "2026-12-01 ~ 2026-12-10"
    assert result["points"] == []
    assert result["projection"] is None


def test_trend_projection_finished_period(monkeypatch):
    monkeypatch.setattr(
        targets,
        "_fetch_daily_totals",
        lambda *_a: _rows(("2026-12-31", (900, 0, 0, 0, 10, 0))),
    )
    result = targets.target_trend(
        "t1", ref_date=date(2026, 12, 31), metrics_cfg={}, target_rows=[_target()]
    )
    projection = result["projection"]
    assert projection["finished"] is True and projection["days_left"] == 0
    assert projection["value"] == 90.0 and projection["will_achieve"] is False
    assert projection["pct"] == 88.9
    assert "周期已结束" in projection["text"] and "未达标" in projection["text"]


def test_trend_projection_for_gte_sum_metric(monkeypatch):
    monkeypatch.setattr(
        targets,
        "_fetch_daily_totals",
        lambda *_a: _rows(("2026-12-01", (0, 0, 0, 0, 4, 0))),
    )
    target = _target(metric="leads", op="gte", target_value=10)
    result = targets.target_trend("t1", ref_date=date(2026, 12, 1), metrics_cfg={}, target_rows=[target])
    projection = result["projection"]
    # 1 天 4 条线索 × 31 天 = 124 条，可超额达标
    assert projection["value"] == 124.0 and projection["will_achieve"] is True
    assert projection["pct"] == 999.9


def test_trend_fetch_failure_returns_empty(monkeypatch):
    def boom(*_args):
        raise RuntimeError("db down")

    monkeypatch.setattr(targets, "_fetch_daily_totals", boom)
    result = targets.target_trend("t1", ref_date=date(2026, 12, 18), metrics_cfg={}, target_rows=[_target()])
    assert result["points"] == []


def test_trend_missing_target_raises():
    with pytest.raises(TargetError):
        targets.target_trend("nope", ref_date=date(2026, 12, 18), metrics_cfg={}, target_rows=[_target()])
