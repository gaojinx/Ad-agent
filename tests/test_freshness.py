from datetime import date, timedelta
from types import SimpleNamespace

from app.core import freshness


def test_freshness_warns_when_lag_exceeds_limit(monkeypatch):
    latest = date.today() - timedelta(days=5)
    monkeypatch.setattr(
        freshness, "get_settings", lambda: SimpleNamespace(data_max_lag_days=2)
    )
    monkeypatch.setattr(freshness, "latest_stat_date", lambda force=False: latest)
    result = freshness.check()
    assert result["ok"] is False
    assert result["lag_days"] == 5
    assert latest.isoformat() in result["message"]


def test_freshness_warns_when_range_end_after_latest(monkeypatch):
    latest = date.today() - timedelta(days=1)
    monkeypatch.setattr(
        freshness, "get_settings", lambda: SimpleNamespace(data_max_lag_days=2)
    )
    monkeypatch.setattr(freshness, "latest_stat_date", lambda force=False: latest)
    result = freshness.check(date.today().isoformat())
    assert result["ok"] is False
    assert "超出数据截止日" in result["message"]


def test_freshness_ok_when_fresh(monkeypatch):
    monkeypatch.setattr(
        freshness, "get_settings", lambda: SimpleNamespace(data_max_lag_days=2)
    )
    monkeypatch.setattr(
        freshness, "latest_stat_date", lambda force=False: date.today()
    )
    result = freshness.check(date.today().isoformat())
    assert result["ok"] is True
    assert result["message"] == ""


def test_freshness_warns_at_exact_threshold(monkeypatch):
    # 滞后恰好等于阈值（2 天）也要提示：此时“前天”按数据锚定已与自然日错位，
    # 静默返回错误区间的数据比空结果更误导（追踪码 ebcf8e96 的连带发现）
    latest = date.today() - timedelta(days=2)
    monkeypatch.setattr(
        freshness, "get_settings", lambda: SimpleNamespace(data_max_lag_days=2)
    )
    monkeypatch.setattr(freshness, "latest_stat_date", lambda force=False: latest)
    result = freshness.check()
    assert result["ok"] is False
    assert "已滞后 2 天" in result["message"]


def test_freshness_silent_below_threshold(monkeypatch):
    # 日常 ETL 场景（滞后 1 天 < 阈值 2）保持安静
    latest = date.today() - timedelta(days=1)
    monkeypatch.setattr(
        freshness, "get_settings", lambda: SimpleNamespace(data_max_lag_days=2)
    )
    monkeypatch.setattr(freshness, "latest_stat_date", lambda force=False: latest)
    result = freshness.check()
    assert result["ok"] is True


def test_imported_table_uses_its_own_date_column(monkeypatch):
    """查询 B 站导入表时，应按 imp_bilibili.stat_date 判断，而不是 ad_stat。"""
    latest = date.today() - timedelta(days=1)

    def fake_select(sql, max_rows=None, params=None):
        if "FROM imported_table" in sql:
            return (
                ["columns_json"],
                [
                    {
                        "columns_json": (
                            '[{"name": "stat_date", "type": "DATE"}, '
                            '{"name": "cost", "type": "DOUBLE"}]'
                        )
                    }
                ],
            )
        assert "MAX(`stat_date`)" in sql and "`imp_bilibili`" in sql
        return ["latest"], [{"latest": latest.isoformat()}]

    monkeypatch.setattr(freshness.db, "execute_select", fake_select)
    monkeypatch.setattr(
        freshness, "get_settings", lambda: SimpleNamespace(data_max_lag_days=2)
    )
    result = freshness.check(latest.isoformat(), tables=["imp_bilibili"])
    assert result["ok"] is True
    assert result["message"] == ""
    assert result["latest"] == latest.isoformat()


def test_imported_table_range_end_after_latest_warns(monkeypatch):
    latest = date(2026, 12, 10)

    def fake_select(sql, max_rows=None, params=None):
        if "FROM imported_table" in sql:
            return ["columns_json"], [{"columns_json": '[{"name": "stat_date", "type": "DATE"}]'}]
        return ["latest"], [{"latest": latest.isoformat()}]

    monkeypatch.setattr(freshness.db, "execute_select", fake_select)
    monkeypatch.setattr(
        freshness, "get_settings", lambda: SimpleNamespace(data_max_lag_days=2)
    )
    result = freshness.check("2026-12-11", tables=["imp_bilibili"])
    assert result["ok"] is False
    assert "超出数据截止日 2026-12-10" in result["message"]


def test_multiple_fact_tables_use_earlier_latest(monkeypatch):
    """ad_stat 与导入表一起查询时，任一表旧数都要提示，不能被新表掩盖。"""
    values = {"ad_stat": "2026-12-08", "imp_bilibili": "2026-12-10"}

    def fake_select(sql, max_rows=None, params=None):
        if "FROM imported_table" in sql:
            return ["columns_json"], [{"columns_json": '[{"name": "stat_date", "type": "DATE"}]'}]
        if "`ad_stat`" in sql:
            return ["latest"], [{"latest": values["ad_stat"]}]
        if "`imp_bilibili`" in sql:
            return ["latest"], [{"latest": values["imp_bilibili"]}]
        raise AssertionError(sql)

    monkeypatch.setattr(freshness.db, "execute_select", fake_select)
    monkeypatch.setattr(
        freshness, "get_settings", lambda: SimpleNamespace(data_max_lag_days=2)
    )
    result = freshness.check("2026-12-10", tables=["ad_stat", "imp_bilibili"])
    assert result["latest"] == "2026-12-08"
    assert "超出数据截止日 2026-12-08" in result["message"]


def test_empty_table_scope_does_not_fall_back_to_ad_stat(monkeypatch):
    """只查维表/无日期表时不应拿 ad_stat 的旧日期误报。"""
    monkeypatch.setattr(
        freshness, "latest_stat_date", lambda force=False: date(2026, 12, 8)
    )
    result = freshness.check("2026-12-10", tables=["ad_plan"])
    assert result == {"ok": True, "latest": "", "lag_days": None, "message": ""}


def test_legacy_imported_table_uses_information_schema(monkeypatch):
    """老导入表没有 columns_json 时，从 information_schema 找 stat_date。"""

    def fake_select(sql, max_rows=None, params=None):
        if "FROM imported_table" in sql:
            return ["columns_json"], [{"columns_json": None}]
        if "information_schema.columns" in sql:
            return ["name", "type"], [{"name": "stat_date", "type": "date"}]
        return ["latest"], [{"latest": "2026-12-07"}]

    monkeypatch.setattr(freshness.db, "execute_select", fake_select)
    monkeypatch.setattr(
        freshness, "get_settings", lambda: SimpleNamespace(data_max_lag_days=2, mysql_db="ad_agent")
    )
    result = freshness.check("2026-12-10", tables=["imp_oceanengine_week"])
    assert result["latest"] == "2026-12-07"
    assert "超出数据截止日 2026-12-07" in result["message"]
