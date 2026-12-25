"""业务指标主动巡检：规则校验、连续超标判定、去重通知与每日调度。"""

from __future__ import annotations

import datetime as dt

import pytest

from app.core import metric_alerts as ma
from app.core import notices

D_END = dt.date(2026, 12, 17)


def _row(day: str, *, cost: float, leads: float, plan: str = "计划A", channel: str = "douyin",
         impression: float = 10000, click: float = 200, conversion: float = 10, revenue: float = 100) -> dict:
    return {
        "stat_date": day,
        "channel": channel,
        "plan_name": plan,
        "cost": cost,
        "impression": impression,
        "click": click,
        "conversion": conversion,
        "leads": leads,
        "revenue": revenue,
    }


def _rule(**overrides) -> dict:
    base = {
        "id": "mr_test",
        "name": "线索成本偏高",
        "metric": "cpl",
        "op": "gt",
        "threshold": 100.0,
        "scope_type": "all",
        "scope_value": "",
        "consecutive_days": 2,
        "enabled": True,
        "created_at": "2026-12-18 00:00:00",
        "updated_at": "2026-12-18 00:00:00",
    }
    base.update(overrides)
    return base


def test_evaluate_detects_consecutive_breach(monkeypatch):
    rows = [
        _row("2026-12-15", cost=300, leads=3),  # cpl 100 not > 100
        _row("2026-12-16", cost=360, leads=3),  # cpl 120 breach 1
        _row("2026-12-17", cost=360, leads=3),  # cpl 120 breach 2
    ]
    monkeypatch.setattr(ma, "_fetch_daily", lambda start, end: rows)
    result = ma.evaluate(D_END, rules=[_rule()], metrics_cfg={})
    assert result["error"] == ""
    assert len(result["breaches"]) == 1
    breach = result["breaches"][0]
    assert breach["rule_id"] == "mr_test"
    assert breach["streak"] == 2
    assert breach["value"] == pytest.approx(120.0)
    assert breach["object_name"] == "全部投放"
    assert "连续 2 天" in breach["message"]


def test_evaluate_requires_full_streak(monkeypatch):
    rows = [
        _row("2026-12-16", cost=200, leads=3),  # cpl 66.7 ok
        _row("2026-12-17", cost=360, leads=3),  # 只有最后一天超标
    ]
    monkeypatch.setattr(ma, "_fetch_daily", lambda start, end: rows)
    result = ma.evaluate(D_END, rules=[_rule()], metrics_cfg={})
    assert result["breaches"] == []


def test_evaluate_respects_sample_floor(monkeypatch):
    # leads=1 未达 yaml min_sample=3，不下结论
    rows = [
        _row("2026-12-16", cost=360, leads=1),
        _row("2026-12-17", cost=360, leads=1),
    ]
    monkeypatch.setattr(ma, "_fetch_daily", lambda start, end: rows)
    cfg = {"cpl": {"min_sample_field": "leads", "min_sample": 3}}
    result = ma.evaluate(D_END, rules=[_rule()], metrics_cfg=cfg)
    assert result["breaches"] == []


def test_evaluate_scope_filter(monkeypatch):
    rows = [
        _row("2026-12-16", cost=360, leads=3, plan="计划A"),
        _row("2026-12-17", cost=360, leads=3, plan="计划A"),
        _row("2026-12-16", cost=100, leads=5, plan="计划B"),
        _row("2026-12-17", cost=100, leads=5, plan="计划B"),
    ]
    monkeypatch.setattr(ma, "_fetch_daily", lambda start, end: rows)
    hit = ma.evaluate(D_END, rules=[_rule(scope_type="plan", scope_value="计划A")], metrics_cfg={})
    assert len(hit["breaches"]) == 1
    assert hit["breaches"][0]["object_name"] == "计划A"
    miss = ma.evaluate(D_END, rules=[_rule(scope_type="plan", scope_value="计划B")], metrics_cfg={})
    assert miss["breaches"] == []


def test_run_check_dedupes_notifications(tmp_path, monkeypatch):
    monkeypatch.setattr(ma, "_STATE_FILE", tmp_path / "metric_alert_state.json")
    monkeypatch.setattr(ma, "_admin_owners", lambda: ["admin-1"])
    breach = {
        "rule_id": "mr_test",
        "rule_name": "线索成本偏高",
        "metric": "cpl",
        "metric_label": "线索成本",
        "op": "gt",
        "threshold": 100.0,
        "threshold_text": "100.00元",
        "scope_type": "all",
        "scope_value": "",
        "object_name": "全部投放",
        "data_date": "2026-12-17",
        "streak": 2,
        "value": 120.0,
        "value_text": "120.00元",
        "message": "全部投放的线索成本为 120.00元，已连续 2 天高于阈值 100.00元（线索成本偏高）",
    }
    monkeypatch.setattr(
        ma, "evaluate", lambda *args, **kwargs: {"data_date": "2026-12-17", "breaches": [dict(breach)], "rule_count": 1, "error": ""}
    )
    sent: list[tuple] = []
    monkeypatch.setattr(notices, "add_notice", lambda owner, kind, title, detail, **kw: sent.append((owner, kind, title, detail)))

    first = ma.run_check(dt.date(2026, 12, 18), notify=True)
    assert first["notified"] == 1 and first["new_count"] == 1
    assert first["skipped"] is False
    assert sent and sent[0][0] == "admin-1" and sent[0][1] == "anomaly"

    # 同一天再次强制巡检：结果仍返回，但不重复推送
    second = ma.run_check(dt.date(2026, 12, 18), notify=True, force=True)
    assert second["notified"] == 0 and second["new_count"] == 0
    assert len(second["breaches"]) == 1
    assert len(sent) == 1

    # 不强制且当天已检查：直接短路
    skipped = ma.run_check(dt.date(2026, 12, 18), notify=True)
    assert skipped["skipped"] is True


def test_maybe_run_daily_marks_day(tmp_path, monkeypatch):
    monkeypatch.setattr(ma, "_STATE_FILE", tmp_path / "metric_alert_state.json")
    monkeypatch.setattr(
        ma, "evaluate", lambda *args, **kwargs: {"data_date": "", "breaches": [], "rule_count": 0, "error": "暂无投放数据，无法巡检"}
    )
    result = ma.maybe_run_daily()
    assert result is not None
    assert ma._load_state().get("last_check_date") == dt.date.today().isoformat()
    assert ma.maybe_run_daily() is None


def test_rule_crud_in_memory_fallback(monkeypatch):
    monkeypatch.setattr(ma, "ensure_schema", lambda: False)
    ma.reset_memory_for_tests()
    defaults = ma.list_rules()
    # 默认规则由 metrics.yaml 阈值生成：cpl/ctr/cvr/cpm/roi 共 5 条
    assert {rule["metric"] for rule in defaults} == {"cpl", "ctr", "cvr", "cpm", "roi"}

    created = ma.create_rule(
        {"metric": "cost", "op": "gt", "threshold": 5000, "scope_type": "channel", "scope_value": "Douyin", "consecutive_days": 3}
    )
    assert created["scope_value"] == "douyin"
    assert "抖音" in created["name"] or "消耗" in created["name"]
    assert any(rule["id"] == created["id"] for rule in ma.list_rules())

    updated = ma.update_rule(created["id"], {"enabled": False, "metric": "cost", "op": "gt", "threshold": 5000, "scope_type": "channel", "scope_value": "douyin", "consecutive_days": 3})
    assert updated["enabled"] is False

    assert ma.delete_rule(created["id"]) is True
    assert ma.delete_rule(created["id"]) is False
    with pytest.raises(ma.MetricAlertError):
        ma.update_rule("missing", {"metric": "cpl", "threshold": 100})


def test_rule_validation_errors():
    with pytest.raises(ma.MetricAlertError, match="不支持的指标"):
        ma.create_rule({"metric": "nope", "threshold": 1})
    with pytest.raises(ma.MetricAlertError, match="阈值"):
        ma.create_rule({"metric": "cpl", "threshold": 0})
    with pytest.raises(ma.MetricAlertError, match="连续天数"):
        ma.create_rule({"metric": "cpl", "threshold": 100, "consecutive_days": 30})
    with pytest.raises(ma.MetricAlertError, match="渠道"):
        ma.create_rule({"metric": "cpl", "threshold": 100, "scope_type": "channel"})
    with pytest.raises(ma.MetricAlertError, match="比较方式"):
        ma.create_rule({"metric": "cpl", "threshold": 100, "op": "eq"})


def test_describe_rule_uses_unit_and_channel_label():
    text_value = ma.describe_rule(_rule(scope_type="channel", scope_value="douyin", consecutive_days=3))
    assert "线索成本" in text_value and ">" in text_value and "连续 3 天" in text_value and "抖音" in text_value


def test_prompt_block_lists_rules(monkeypatch):
    monkeypatch.setattr(ma, "ensure_schema", lambda: False)
    ma.reset_memory_for_tests()
    text_value = ma.prompt_block()
    assert "巡检规则" in text_value and "线索成本" in text_value and "启用" in text_value


def test_prompt_block_empty_when_no_rules(monkeypatch):
    monkeypatch.setattr(ma, "list_rules", lambda: [])
    assert ma.prompt_block() == ""


def test_list_rules_does_not_reseed_after_all_deleted(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(ma, "_STATE_FILE", tmp_path / "metric_alert_state.json")
    ma.reset_state_for_tests()
    state = {"rows": []}

    class _Result:
        def __init__(self, rows=None):
            self._rows = rows or []

        def fetchall(self):
            return self._rows

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            sql_text = str(sql)
            if "SELECT id, name" in sql_text:
                return _Result(list(state["rows"]))
            if "INSERT INTO metric_alert_rule" in sql_text and params:
                state["rows"].append(SimpleNamespace(_mapping=dict(params)))
                return _Result()
            return _Result()

    class _Engine:
        def connect(self):
            return _Conn()

        def begin(self):
            return _Conn()

    monkeypatch.setattr(ma, "ensure_schema", lambda: True)
    monkeypatch.setattr(ma, "_ro_engine", lambda: _Engine())
    monkeypatch.setattr(ma, "_rw_engine", lambda: _Engine())
    first = ma.list_rules()
    assert len(first) == 5
    assert ma._defaults_seed_flag_path().exists()
    # 模拟管理员把规则全部删光后再读取：不应自动补回默认规则
    state["rows"].clear()
    assert ma.list_rules() == []
