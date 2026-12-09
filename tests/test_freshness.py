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
