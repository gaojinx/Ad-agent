from __future__ import annotations

import datetime as dt

import pytest

from app.core import dashboard


def test_parse_range_requires_both_ends() -> None:
    with pytest.raises(ValueError):
        dashboard._parse_range("2026-12-01", None)
    with pytest.raises(ValueError):
        dashboard._parse_range(None, "2026-12-01")


def test_parse_range_swaps_and_limits() -> None:
    assert dashboard._parse_range("2026-12-05", "2026-12-01") == (
        dt.date(2026, 12, 1),
        dt.date(2026, 12, 5),
    )
    with pytest.raises(ValueError):
        dashboard._parse_range("2024-01-01", "2026-12-01")


def test_build_summary_custom_range(monkeypatch: pytest.MonkeyPatch) -> None:
    totals_calls: list[tuple[dt.date, dt.date]] = []

    def fake_totals(start: dt.date, end: dt.date) -> dict:
        totals_calls.append((start, end))
        return dashboard._derive({})

    monkeypatch.setattr(dashboard, "_totals", fake_totals)
    monkeypatch.setattr(dashboard, "_daily", lambda start, end: [])
    monkeypatch.setattr(dashboard, "_channels", lambda start, end: [])
    monkeypatch.setattr(dashboard, "_plans", lambda start, end: [])
    monkeypatch.setattr(dashboard, "_anomalies", lambda plans: [])

    result = dashboard.build_summary(
        days=7, start_date="2026-12-01", end_date="2026-12-05"
    )

    assert result["start_date"] == "2026-12-01"
    assert result["end_date"] == "2026-12-05"
    assert result["days"] == 5
    # 当前区间 + 等长紧邻上期（11-26 ~ 11-30）
    assert totals_calls == [
        (dt.date(2026, 12, 1), dt.date(2026, 12, 5)),
        (dt.date(2026, 11, 26), dt.date(2026, 11, 30)),
    ]


def test_dashboard_api_accepts_short_custom_range(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from app.main import app

    def fake_build_summary(days: int, start_date: str | None, end_date: str | None) -> dict:
        return {
            "ok": True,
            "days": days,
            "start_date": start_date,
            "end_date": end_date,
            "generated_at": "",
            "kpis": [],
            "trend": [],
            "channels": [],
            "plans": [],
            "anomalies": [],
        }

    monkeypatch.setattr(dashboard, "build_summary", fake_build_summary)
    with TestClient(app) as client:
        response = client.get(
            "/dashboard/summary",
            params={
                "days": 3,
                "start_date": "2026-12-03",
                "end_date": "2026-12-05",
            },
        )

    assert response.status_code == 200
    assert response.json()["days"] == 3
    assert response.json()["start_date"] == "2026-12-03"
