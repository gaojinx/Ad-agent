"""M08 对象选择器：计划搜索、计划存在性校验。"""

from __future__ import annotations

import pytest

from app.core import targets


def test_search_plans_returns_channel_and_status(monkeypatch):
    rows = [
        {
            "plan_id": 101,
            "plan_name": "抖音-新品A",
            "channel": "douyin",
            "budget": 5000,
            "status": "running",
            "start_date": "2026-12-01",
            "end_date": "",
        }
    ]

    def fake_select(sql, max_rows=500, params=None):
        assert "FROM ad_plan" in sql
        return ["plan_id"], rows

    monkeypatch.setattr(targets.db, "execute_select", fake_select)
    items = targets.search_plans("新品", limit=10)
    assert items[0]["plan_name"] == "抖音-新品A"
    assert items[0]["channel_label"] == "抖音"
    assert items[0]["status_label"] == "投放中"


def test_search_plans_degrades_when_db_unavailable(monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(targets.db, "execute_select", boom)
    assert targets.search_plans("x") == []


def test_plan_scope_validates_existence(monkeypatch):
    def no_rows(sql, max_rows=500, params=None):
        assert "WHERE plan_name = :name" in sql
        return ["plan_id"], []

    monkeypatch.setattr(targets.db, "execute_select", no_rows)
    with pytest.raises(targets.TargetError, match="不存在"):
        targets._clean_payload(
            {
                "metric": "cpl",
                "op": "lte",
                "target_value": 80,
                "scope_type": "plan",
                "scope_value": "不存在的计划",
                "period_type": "monthly",
            }
        )


def test_plan_scope_skips_validation_when_db_unavailable(monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(targets.db, "execute_select", boom)
    cleaned = targets._clean_payload(
        {
            "metric": "cpl",
            "op": "lte",
            "target_value": 80,
            "scope_type": "plan",
            "scope_value": "离线计划",
            "period_type": "monthly",
        }
    )
    assert cleaned["scope_value"] == "离线计划"
