"""账户自适应基线测试：分位数计算、双轨异常判定、节点集成。"""

from datetime import date

from app.core import anomalies, baselines, nodes


def _fake_rows(plan_id: int, days: int, base_cost: float) -> list[dict]:
    return [
        {
            "dim_value": plan_id,
            "object_name": f"计划-{plan_id}",
            "stat_date": f"2026-11-{day:02d}",
            "cost": base_cost + day * 10,
            "leads": 10,
            "click": 100,
            "impression": 10000,
            "conversion": 2,
            "revenue": base_cost,
        }
        for day in range(1, days + 1)
    ]


def test_percentile_interpolates():
    assert baselines._percentile([1.0, 2.0, 3.0, 4.0], 0.5) == 2.5
    assert baselines._percentile([5.0], 0.9) == 5.0


def test_compute_baselines_builds_object_and_account(monkeypatch):
    rows = _fake_rows(1001, days=6, base_cost=100)
    monkeypatch.setattr(
        baselines.db,
        "execute_select",
        lambda sql, max_rows=None: (["dim_value"], rows),
    )
    result = baselines.compute_baselines("plan_id", date(2026, 12, 2), date(2026, 12, 8))
    assert result["window"] == "2026-11-02~2026-12-01"
    own = result["by_object"]["1001"]
    # cost 100..160 → cpl 10..16，中位数应为 13 左右
    assert 12 <= own["cpl"]["median"] <= 14
    assert own["cpl"]["samples"] == 6
    assert result["account"]["cpl"]["samples"] == 6


def test_compute_baselines_swallows_db_failure(monkeypatch):
    def _boom(*_args, **_kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(baselines.db, "execute_select", _boom)
    result = baselines.compute_baselines("plan_id", date(2026, 12, 2), date(2026, 12, 8))
    assert result["by_object"] == {} and result["account"] == {}


def test_baseline_deviation_flagged_without_yaml_hit(monkeypatch):
    rows = _fake_rows(1001, days=6, base_cost=100)
    monkeypatch.setattr(
        baselines.db,
        "execute_select",
        lambda sql, max_rows=None: (["dim_value"], rows),
    )
    baselines_data = baselines.compute_baselines("plan_id", date(2026, 12, 2), date(2026, 12, 8))
    # 当前 cpl=30：低于 yaml 阈值 120（不报），但高于自身 P75 且 >1.25×中位 → 基线异常
    current = [{"plan_id": 1001, "plan_name": "计划-1001", "cost": 300.0, "leads": 10, "cpl": 30.0}]
    items = anomalies.detect_anomalies(current, baselines=baselines_data)
    baseline_hits = [item for item in items if item.get("kind") == "baseline"]
    assert any(item["metric"] == "cpl" for item in baseline_hits)
    hit = next(item for item in baseline_hits if item["metric"] == "cpl")
    assert hit["baseline"]["window"] == baselines_data["window"]
    assert hit["deviation"] == round(30.0 / hit["baseline"]["median"], 2)


def test_stable_value_not_flagged_by_baseline(monkeypatch):
    rows = _fake_rows(1001, days=6, base_cost=100)
    monkeypatch.setattr(
        baselines.db,
        "execute_select",
        lambda sql, max_rows=None: (["dim_value"], rows),
    )
    baselines_data = baselines.compute_baselines("plan_id", date(2026, 12, 2), date(2026, 12, 8))
    # cpl=13.5 落在自身 P25~P75 内，且低于 yaml 阈值 → 不应报任何 cpl 异常
    current = [{"plan_id": 1001, "plan_name": "计划-1001", "cost": 135.0, "leads": 10, "cpl": 13.5}]
    items = anomalies.detect_anomalies(current, baselines=baselines_data)
    assert not any(item["metric"] == "cpl" for item in items)


def test_yaml_anomaly_carries_baseline_context(monkeypatch):
    rows = _fake_rows(1001, days=6, base_cost=100)
    monkeypatch.setattr(
        baselines.db,
        "execute_select",
        lambda sql, max_rows=None: (["dim_value"], rows),
    )
    baselines_data = baselines.compute_baselines("plan_id", date(2026, 12, 2), date(2026, 12, 8))
    # cpl=130 越过 yaml 阈值 120：走固定阈值分支，但应附带自身基线供报告对照
    current = [{"plan_id": 1001, "plan_name": "计划-1001", "cost": 1300.0, "leads": 10, "cpl": 130.0}]
    items = anomalies.detect_anomalies(current, baselines=baselines_data)
    yaml_hit = next(item for item in items if item["metric"] == "cpl" and not item.get("kind"))
    assert yaml_hit["threshold"] == 120
    assert "median" in yaml_hit.get("baseline", {})


def test_check_result_integrates_baselines(monkeypatch):
    baseline_rows = _fake_rows(1001, days=6, base_cost=100)

    def fake_execute(sql, max_rows=None):
        if "object_name" in sql:  # 基线探针的日聚合 SQL
            return ["dim_value"], baseline_rows
        return [], []  # 环比回查等其余查询

    monkeypatch.setattr(nodes.db, "execute_select", fake_execute)
    state = {
        "question": "最近7天有没有线索成本异常的计划",
        "original_question": "最近7天有没有线索成本异常的计划",
        "date_start": "2026-12-02",
        "date_end": "2026-12-08",
        "rows": [
            {"plan_id": 1001, "plan_name": "计划-1001", "cost": 300.0, "leads": 10, "cpl": 30.0}
        ],
        "columns": ["plan_id", "plan_name", "cost", "leads", "cpl"],
        "anomalies": [],
        "retry_count": 0,
        "trace": [],
    }
    result = nodes.check_result_node(state)
    assert result["result_ok"] is True
    assert result["baselines"]["by_object"]
    assert any(item.get("kind") == "baseline" for item in result["anomalies"])
