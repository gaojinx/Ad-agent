"""目标达成风险每日提醒（P1-2）。"""

import datetime as dt
import json

from app.core import notices, targets


def _target(**overrides):
    base = {
        "id": "tg_demo",
        "name": "12月线索成本目标",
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
        "created_at": "2026-12-01 09:00:00",
        "updated_at": "2026-12-01 09:00:00",
    }
    base.update(overrides)
    return base


def _totals(cost=1000.0, leads=10.0):
    return {
        "cost": cost,
        "impression": 10000,
        "click": 500,
        "conversion": 20,
        "leads": leads,
        "revenue": 2000,
        "rows_count": 5,
        "data_end": "2026-12-18",
    }


def _patch(monkeypatch, tmp_path):
    monkeypatch.setattr(targets, "_RISK_STATE_FILE", tmp_path / "target_risk_state.json")
    sent = []
    monkeypatch.setattr(
        notices,
        "add_notice",
        lambda owner, kind, title, detail, **kw: sent.append((owner, kind, title, detail)),
    )
    monkeypatch.setattr(targets, "_risk_owners", lambda: ["admin_1"])
    return sent


def test_month_end_behind_notifies_once_per_period(monkeypatch, tmp_path):
    sent = _patch(monkeypatch, tmp_path)
    monkeypatch.setattr(targets, "_fetch_totals", lambda *a, **kw: _totals())
    row = _target()

    first = targets.check_risks(dt.date(2026, 12, 30), target_rows=[row], metrics_cfg={})
    assert first["skipped"] is False
    assert first["risk_count"] == 1 and first["notified_count"] == 1
    assert len(sent) == 1
    owner, kind, title, detail = sent[0]
    assert owner == "admin_1" and kind == "anomaly"
    assert "目标风险" in title and "12月线索成本目标" in title
    assert "还剩 1 天" in detail and "达成率" in detail

    # 同一天重复调用：直接跳过
    same_day = targets.check_risks(dt.date(2026, 12, 30), target_rows=[row], metrics_cfg={})
    assert same_day["skipped"] is True
    assert len(sent) == 1

    # 次日同一周期：继续识别为风险，但不重复通知
    next_day = targets.check_risks(dt.date(2026, 12, 31), target_rows=[row], metrics_cfg={})
    assert next_day["skipped"] is False
    assert next_day["risk_count"] == 1 and next_day["notified_count"] == 0
    assert len(sent) == 1


def test_not_in_risk_window_no_notice(monkeypatch, tmp_path):
    sent = _patch(monkeypatch, tmp_path)
    monkeypatch.setattr(targets, "_fetch_totals", lambda *a, **kw: _totals())
    result = targets.check_risks(dt.date(2026, 12, 20), target_rows=[_target()], metrics_cfg={})
    assert result["skipped"] is False
    assert result["risk_count"] == 0 and result["notified_count"] == 0
    assert sent == []


def test_achieved_or_no_data_no_risk(monkeypatch, tmp_path):
    sent = _patch(monkeypatch, tmp_path)
    monkeypatch.setattr(targets, "_fetch_totals", lambda *a, **kw: _totals(cost=500.0, leads=10.0))
    achieved = targets.check_risks(dt.date(2026, 12, 30), target_rows=[_target()], metrics_cfg={})
    assert achieved["risk_count"] == 0
    assert sent == []


def test_no_data_target_not_risk(monkeypatch, tmp_path):
    sent = _patch(monkeypatch, tmp_path)
    monkeypatch.setattr(
        targets,
        "_fetch_totals",
        lambda *a, **kw: {"rows_count": 0, "cost": 0, "leads": 0, "data_end": None},
    )
    result = targets.check_risks(dt.date(2026, 12, 30), target_rows=[_target()], metrics_cfg={})
    assert result["risk_count"] == 0
    assert sent == []


def test_weekly_target_risk_only_in_last_two_days(monkeypatch, tmp_path):
    sent = _patch(monkeypatch, tmp_path)
    monkeypatch.setattr(targets, "_fetch_totals", lambda *a, **kw: _totals())
    row = _target(id="tg_week", name="本周线索成本", period_type="weekly")

    # 2026-12-18 周五：距离周日结束还有 2 天，未进入风险窗口
    friday = targets.check_risks(dt.date(2026, 12, 18), target_rows=[row], metrics_cfg={})
    assert friday["risk_count"] == 0 and sent == []

    # 2026-12-19 周六：还剩 1 天，进入风险窗口并通知
    saturday = targets.check_risks(dt.date(2026, 12, 19), target_rows=[row], metrics_cfg={})
    assert saturday["risk_count"] == 1 and saturday["notified_count"] == 1
    assert len(sent) == 1
    assert "还剩 1 天" in sent[0][3]


def test_disabled_target_is_ignored_in_daily_check(monkeypatch, tmp_path):
    _patch(monkeypatch, tmp_path)
    monkeypatch.setattr(targets, "list_targets", lambda enabled_only=False: [])
    result = targets.check_risks(dt.date(2026, 12, 30))
    assert result["risk_count"] == 0


def test_maybe_run_daily_skips_when_already_checked(monkeypatch, tmp_path):
    state_file = tmp_path / "target_risk_state.json"
    monkeypatch.setattr(targets, "_RISK_STATE_FILE", state_file)
    today = dt.date.today().isoformat()
    state_file.write_text(
        json.dumps({"last_check_date": today, "last_result": {"date": today}}),
        encoding="utf-8",
    )
    assert targets.maybe_run_daily() is None
