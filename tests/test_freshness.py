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
