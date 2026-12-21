"""投放目标 / 预算设定：校验、周期区间、达成率与提示词注入。"""

from __future__ import annotations

import datetime as dt

import pytest

from app.core import targets as tg


def _target(**overrides) -> dict:
    base = {
        "id": "tg_test",
        "name": "本月线索成本目标",
        "metric": "cpl",
        "op": "lte",
        "target_value": 80.0,
        "scope_type": "all",
        "scope_value": "",
        "period_type": "monthly",
        "start_date": None,
        "end_date": None,
        "note": "",
        "enabled": True,
        "created_by": "",
        "created_at": "2026-12-18 00:00:00",
        "updated_at": "2026-12-18 00:00:00",
    }
    base.update(overrides)
    return base


def test_period_window_month_week_custom():
    ref = dt.date(2026, 12, 17)  # 周四
    assert tg.period_window(_target(), ref) == (dt.date(2026, 12, 1), dt.date(2026, 12, 31))
    assert tg.period_window(_target(period_type="weekly"), ref) == (
        dt.date(2026, 12, 14),
        dt.date(2026, 12, 20),
    )
    custom = _target(period_type="custom", start_date="2026-12-01", end_date="2026-12-15")
    assert tg.period_window(custom, ref) == (dt.date(2026, 12, 1), dt.date(2026, 12, 15))


def test_evaluate_target_lte_ratio_and_gap(monkeypatch):
    totals = {
        "cost": 2000.0,
        "leads": 20.0,
        "impression": 100000.0,
        "click": 2000.0,
        "conversion": 100.0,
        "revenue": 3000.0,
        "rows_count": 300,
        "data_end": "2026-12-17",
    }
    monkeypatch.setattr(tg, "_fetch_totals", lambda *args, **kwargs: totals)
    result = tg.evaluate_target(_target(), ref_date=dt.date(2026, 12, 17), metrics_cfg={})
    assert result["status"] == "behind"
    assert result["achieved"] is False
    assert result["actual"] == pytest.approx(100.0)
    assert result["pct"] == pytest.approx(80.0)
    assert result["gap_value"] == pytest.approx(20.0)
    assert "超出目标" in result["gap_text"]
    assert result["period_start"] == "2026-12-01" and result["period_end"] == "2026-12-31"
    assert result["data_end"] == "2026-12-17"

    # 达成：线索成本 100 但目标 120
    ok = tg.evaluate_target(_target(target_value=120.0), ref_date=dt.date(2026, 12, 17), metrics_cfg={})
    assert ok["achieved"] is True and ok["status"] == "achieved"
    assert ok["pct"] == pytest.approx(120.0)
    assert ok["gap_text"].startswith("已达标")


def test_evaluate_target_gte_and_no_data(monkeypatch):
    totals = {
        "cost": 1000.0,
        "leads": 10.0,
        "impression": 50000.0,
        "click": 1000.0,
        "conversion": 50.0,
        "revenue": 1000.0,
        "rows_count": 120,
        "data_end": "2026-12-17",
    }
    monkeypatch.setattr(tg, "_fetch_totals", lambda *args, **kwargs: totals)
    roi_target = _target(metric="roi", op="gte", target_value=1.5)
    result = tg.evaluate_target(roi_target, ref_date=dt.date(2026, 12, 17), metrics_cfg={})
    assert result["actual"] == pytest.approx(1.0)
    assert result["achieved"] is False
    assert result["pct"] == pytest.approx(66.7)
    assert result["gap_value"] == pytest.approx(0.5)
    assert "还差" in result["gap_text"]

    cost_target = _target(metric="cost", op="gte", target_value=800.0)
    cost_result = tg.evaluate_target(cost_target, ref_date=dt.date(2026, 12, 17), metrics_cfg={})
    assert cost_result["achieved"] is True
    assert cost_result["pct"] == pytest.approx(125.0)

    monkeypatch.setattr(tg, "_fetch_totals", lambda *args, **kwargs: {"rows_count": 0})
    empty = tg.evaluate_target(cost_target, ref_date=dt.date(2026, 12, 17), metrics_cfg={})
    assert empty["status"] == "no_data" and empty["actual"] is None


def test_evaluate_target_projection_and_risk_message(monkeypatch):
    totals = {
        "cost": 1000.0,
        "leads": 10.0,
        "impression": 50000.0,
        "click": 1000.0,
        "conversion": 50.0,
        "revenue": 1000.0,
        "rows_count": 120,
        "data_end": "2026-12-10",
    }
    monkeypatch.setattr(tg, "_fetch_totals", lambda *args, **kwargs: totals)
    target = _target(metric="cost", op="gte", target_value=2000.0)
    result = tg.evaluate_target(target, ref_date=dt.date(2026, 12, 10), metrics_cfg={})
    projection = result["projection"]
    assert projection is not None
    assert projection["days_total"] == 31 and projection["days_elapsed"] == 10 and projection["days_left"] == 21
    assert projection["value"] == pytest.approx(3100.0)
    assert projection["will_achieve"] is True and projection["finished"] is False
    assert projection["pct"] == pytest.approx(155.0)
    assert "按当前节奏" in projection["text"] and "可保持达标" in projection["text"]

    message = tg._risk_message(
        {
            "period_label": "12月",
            "pct": 50.0,
            "actual_text": "1000.00元",
            "target_text": "2000.00元",
            "gap_text": "还差 1000.00 元",
            "days_left": 2,
            "projection_text": projection["text"],
        }
    )
    assert "还剩 2 天" in message and "按当前节奏" in message


def test_evaluate_target_projection_finished_period(monkeypatch):
    totals = {"cost": 100.0, "leads": 5.0, "impression": 1000.0, "click": 10.0, "conversion": 1.0, "revenue": 0.0, "rows_count": 5, "data_end": "2026-12-15"}
    monkeypatch.setattr(tg, "_fetch_totals", lambda *args, **kwargs: totals)
    target = _target(
        metric="leads", op="gte", target_value=10.0, period_type="custom", start_date="2026-12-01", end_date="2026-12-15"
    )
    result = tg.evaluate_target(target, ref_date=dt.date(2026, 12, 20), metrics_cfg={})
    projection = result["projection"]
    assert projection["finished"] is True and projection["days_left"] == 0
    assert projection["will_achieve"] is False and projection["value"] == pytest.approx(5.0)
    assert "周期已结束" in projection["text"] and "未达标" in projection["text"]


def test_evaluate_target_fetches_only_until_ref_date(monkeypatch):
    calls: list[tuple[dt.date, dt.date]] = []

    def fake_fetch(start, end, scope_type, scope_value):
        calls.append((start, end))
        return {"cost": 100.0, "leads": 2.0, "impression": 1000.0, "click": 10.0, "conversion": 1.0, "revenue": 0.0, "rows_count": 2, "data_end": end.isoformat()}

    monkeypatch.setattr(tg, "_fetch_totals", fake_fetch)
    target = _target(metric="cost", op="gte", target_value=100.0)
    tg.evaluate_target(target, ref_date=dt.date(2026, 12, 10), metrics_cfg={})
    assert calls[-1] == (dt.date(2026, 12, 1), dt.date(2026, 12, 10))

    past_custom = _target(
        metric="cost", op="gte", target_value=100.0, period_type="custom", start_date="2026-12-01", end_date="2026-12-15"
    )
    tg.evaluate_target(past_custom, ref_date=dt.date(2026, 12, 20), metrics_cfg={})
    assert calls[-1] == (dt.date(2026, 12, 1), dt.date(2026, 12, 15))

    before = len(calls)
    future_custom = _target(
        metric="cost", op="gte", target_value=100.0, period_type="custom", start_date="2026-12-20", end_date="2026-12-31"
    )
    result = tg.evaluate_target(future_custom, ref_date=dt.date(2026, 12, 18), metrics_cfg={})
    assert result["status"] == "no_data" and result["projection"] is None
    assert len(calls) == before


def test_target_crud_in_memory_fallback(monkeypatch):
    monkeypatch.setattr(tg, "ensure_schema", lambda: False)
    tg.reset_memory_for_tests()

    created = tg.create_target(
        {"metric": "cpl", "op": "lte", "target_value": 80, "scope_type": "channel", "scope_value": "Douyin"}
    )
    assert created["scope_value"] == "douyin"
    assert "抖音" in created["name"] or "线索成本" in created["name"]
    assert created["period_type"] == "monthly"
    assert len(tg.list_targets()) == 1

    updated = tg.update_target(
        created["id"],
        {"enabled": False, "metric": "cpl", "op": "lte", "target_value": 90, "scope_type": "channel", "scope_value": "douyin"},
    )
    assert updated["enabled"] is False
    assert updated["target_value"] == 90
    assert tg.list_targets(enabled_only=True) == []

    assert tg.delete_target(created["id"]) is True
    assert tg.delete_target(created["id"]) is False
    with pytest.raises(tg.TargetError):
        tg.update_target("missing", {"metric": "cpl", "target_value": 80})


def test_target_validation_errors():
    with pytest.raises(tg.TargetError, match="不支持的指标"):
        tg.create_target({"metric": "nope", "target_value": 10})
    with pytest.raises(tg.TargetError, match="目标值"):
        tg.create_target({"metric": "cpl", "target_value": 0})
    with pytest.raises(tg.TargetError, match="小数"):
        tg.create_target({"metric": "ctr", "target_value": 2})
    with pytest.raises(tg.TargetError, match="自定义区间"):
        tg.create_target({"metric": "cpl", "target_value": 80, "period_type": "custom"})
    with pytest.raises(tg.TargetError, match="早于"):
        tg.create_target(
            {"metric": "cpl", "target_value": 80, "period_type": "custom", "start_date": "2026-12-10", "end_date": "2026-12-01"}
        )
    with pytest.raises(tg.TargetError, match="渠道"):
        tg.create_target({"metric": "cpl", "target_value": 80, "scope_type": "channel"})


def test_prompt_block_lists_active_targets(monkeypatch):
    monkeypatch.setattr(
        tg,
        "list_targets",
        lambda enabled_only=False: [
            _target(name="本月线索成本目标", target_value=80),
            _target(id="tg_2", metric="roi", op="gte", target_value=1.5, scope_type="channel", scope_value="douyin", name="抖音 ROI 目标"),
        ],
    )
    text_value = tg.prompt_block(ref_date=dt.date(2026, 12, 17))
    assert "线索成本目标" in text_value and "≤" in text_value and "80.00元" in text_value
    assert "抖音" in text_value and "≥" in text_value and "每月" in text_value
    assert "2026-12-17" in text_value


def test_prompt_block_empty_when_no_targets(monkeypatch):
    monkeypatch.setattr(tg, "list_targets", lambda enabled_only=False: [])
    assert tg.prompt_block() == ""
