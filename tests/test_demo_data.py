"""模拟数据生成测试：确定性生成、重建/追加语义、定时任务 demo 通道、部署种子数据。"""

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.core import demo_data, scheduler


class _FakeConn:
    def __init__(self, statements):
        self.statements = statements

    def execute(self, sql, params=None):
        self.statements.append((str(sql), params))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeEngine:
    def __init__(self):
        self.statements: list = []

    def begin(self):
        return _FakeConn(self.statements)


@pytest.fixture()
def fake_engine(monkeypatch):
    engine = _FakeEngine()
    monkeypatch.setattr(demo_data.db, "get_rw_engine", lambda: engine)
    return engine


def test_generate_rebuild_wipes_core_tables(fake_engine):
    result = demo_data.generate_demo_data()
    joined = "\n".join(sql for sql, _p in fake_engine.statements)
    assert "DELETE FROM ad_stat" in joined
    assert "DELETE FROM ad_creative" in joined
    assert "DELETE FROM ad_plan" in joined
    assert "INSERT INTO ad_plan" in joined
    assert "INSERT INTO ad_stat" in joined
    # 结构固定：12 计划；日统计量级 1w+；异常说明齐
    assert result["plans"] == 12
    assert result["stats"] > 10000
    assert "1003" in result["anomalies"] and "1011" in result["anomalies"]


def test_generate_append_keeps_existing_rows(fake_engine):
    demo_data.generate_demo_data(append=True)
    joined = "\n".join(sql for sql, _p in fake_engine.statements)
    assert "DELETE FROM" not in joined
    assert "INSERT INTO ad_stat" in joined


def test_generate_is_deterministic(fake_engine):
    first = demo_data.generate_demo_data()
    second_engine = _FakeEngine()
    original = demo_data.db.get_rw_engine
    demo_data.db.get_rw_engine = lambda: second_engine
    try:
        second = demo_data.generate_demo_data()
    finally:
        demo_data.db.get_rw_engine = original
    assert first["stats"] == second["stats"]
    assert first["creatives"] == second["creatives"]


def test_scheduler_accepts_demo_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "TASKS_FILE", tmp_path / "tasks.json")
    task = scheduler.upsert_task(
        {
            "name": "每日生成模拟数据",
            "question": "生成模拟数据",
            "time": "05:00",
            "frequency": "daily",
            "enabled": True,
        }
    )
    switched = scheduler.set_task_mode(task["id"], "demo")
    assert switched["execution_mode"] == "demo"


def test_execute_demo_task_generates_and_records(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "TASKS_FILE", tmp_path / "tasks.json")
    monkeypatch.setattr(scheduler, "RUNS_FILE", tmp_path / "runs.json")
    monkeypatch.setattr(scheduler, "_notify", lambda *args, **kwargs: None)
    monkeypatch.setattr(scheduler.time, "sleep", lambda _seconds: None)

    reset_calls: list[str] = []
    generated: dict[str, Any] = {}

    def fake_generate(*, append=False, url=""):
        generated["append"] = append
        return {
            "plans": 12, "creatives": 304, "stats": 18960,
            "date_start": "2026-09-15", "date_end": "2026-12-15",
            "append": append, "anomalies": "1003 CPL x5 等 5 类",
        }

    monkeypatch.setattr(demo_data, "generate_demo_data", fake_generate)
    monkeypatch.setattr(
        demo_data, "reset_query_caches", lambda: reset_calls.append("reset")
    )

    task = scheduler.upsert_task(
        {
            "name": "每日生成模拟数据",
            "question": "生成模拟数据",
            "time": "05:00",
            "frequency": "daily",
            "enabled": True,
        }
    )
    scheduler.set_task_mode(task["id"], "demo")

    result = scheduler._execute_locked(task["id"], trigger="manual")
    assert result is not None
    assert result["last_status"] == "success"
    assert result["last_execution"] == "demo"
    assert "18960" in result["last_report"] and "模拟数据已生成" in result["last_report"]
    assert generated["append"] is False
    assert reset_calls == ["reset"]
    runs = scheduler.list_runs(task["id"])
    assert runs and runs[-1]["status"] == "success"


def test_build_seed_data_has_exact_1000_rows():
    today = date(2026, 12, 16)
    data = demo_data.build_seed_data(today=today)
    assert len(data["plans"]) == 12
    assert len(data["stats"]) == 1000

    keys = [(row["stat_date"], row["plan_id"], row["creative_id"]) for row in data["stats"]]
    assert len(set(keys)) == 1000

    dates = {row["stat_date"] for row in data["stats"]}
    # 最近 7 天（含当天）每天都有数据，最新日期为当天
    for offset in range(7):
        assert (today - timedelta(days=offset)).isoformat() in dates
    assert data["date_end"] == today.isoformat()
    # 12 个计划、3 个渠道、304 个创意全部有数据
    assert {row["plan_id"] for row in data["stats"]} == {plan["plan_id"] for plan in data["plans"]}
    assert {plan["channel"] for plan in data["plans"]} == {"douyin", "kuaishou", "xiaohongshu"}
    assert {row["creative_id"] for row in data["stats"]} == {
        item["creative_id"] for item in data["creatives"]
    }


def test_build_seed_data_keeps_five_anomalies():
    today = date(2026, 12, 16)
    data = demo_data.build_seed_data(today=today)
    stats = data["stats"]
    recent_start = (today - timedelta(days=6)).isoformat()
    prev_start = (today - timedelta(days=13)).isoformat()
    prev_end = (today - timedelta(days=7)).isoformat()

    def agg(plan_id: int, start: str, end: str) -> dict[str, float]:
        rows = [r for r in stats if r["plan_id"] == plan_id and start <= r["stat_date"] <= end]
        cost = sum(r["cost"] for r in rows)
        click = sum(r["click"] for r in rows)
        leads = sum(r["leads"] for r in rows)
        impression = sum(r["impression"] for r in rows)
        conversion = sum(r["conversion"] for r in rows)
        revenue = sum(r["revenue"] for r in rows)
        return {
            "cost": cost,
            "click": click,
            "leads": leads,
            "impression": impression,
            "cpl": cost / leads if leads else 0.0,
            "ctr": click / impression if impression else 0.0,
            "cvr": conversion / click if click else 0.0,
            "roi": revenue / cost if cost else 0.0,
        }

    latest = today.isoformat()
    # ① 1003 最近 7 天线索成本暴涨（>120 阈值，且明显高于前一周）
    recent_1003 = agg(1003, recent_start, latest)
    prev_1003 = agg(1003, prev_start, prev_end)
    assert recent_1003["cpl"] > 120
    assert recent_1003["cpl"] > prev_1003["cpl"] * 2

    # ② 快手渠道点击率低于 1%
    kuaishou = [r for r in stats if r["plan_id"] in (1005, 1006, 1007, 1008)]
    kuaishou_ctr = sum(r["click"] for r in kuaishou) / sum(r["impression"] for r in kuaishou)
    assert kuaishou_ctr < 0.01

    # ③ 1005 昨天、前天有消耗但线索为 0
    for offset in (1, 2):
        day = (today - timedelta(days=offset)).isoformat()
        rows = [r for r in stats if r["plan_id"] == 1005 and r["stat_date"] == day]
        assert rows and all(r["leads"] == 0 and r["cost"] > 0 for r in rows)

    # ④ 1009 最近 7 天转化率低于 1.5%；⑤ 1011 最近 7 天投产比低于 1.2
    assert agg(1009, recent_start, latest)["cvr"] < 0.015
    assert agg(1011, recent_start, latest)["roi"] < 1.2


def test_build_seed_stats_supports_other_row_counts():
    today = date(2026, 12, 16)
    data = demo_data.build_seed_data(today=today)
    for total in (300, 1500):
        rows = demo_data.build_seed_stats(data["plans"], data["creatives"], today, total=total)
        assert len(rows) == total
        assert len({(r["stat_date"], r["plan_id"], r["creative_id"]) for r in rows}) == total
        assert max(r["stat_date"] for r in rows) == today.isoformat()


def test_deploy_seed_sql_has_exact_1000_stat_rows():
    sql_path = (
        Path(__file__).resolve().parents[1] / "deploy" / "mysql" / "init" / "03_seed_demo.sql"
    )
    sql = sql_path.read_text(encoding="utf-8")
    assert "SET @today = DATE(DATE_ADD(UTC_TIMESTAMP(), INTERVAL 8 HOUR));" in sql
    assert "INSERT IGNORE INTO ad_plan" in sql
    assert "INSERT IGNORE INTO ad_creative" in sql

    stat_part = sql.split("INSERT IGNORE INTO ad_stat", 1)[1]
    stat_rows = [line for line in stat_part.splitlines() if line.startswith("  (")]
    assert len(stat_rows) == 1000
    assert stat_part.count("DATE_SUB(@today, INTERVAL") == 1000
