"""数据源同步测试：Provider 分页/限流/鉴权、run_sync 幂等与水位窗口。"""

import httpx
import pytest

from app.core import data_sources as ds


def _ok_page(rows, total_page=1, page=1):
    return httpx.Response(
        200,
        json={
            "code": 0,
            "message": "success",
            "data": {
                "list": rows,
                "page_info": {
                    "page": page,
                    "page_size": 100,
                    "total_page": total_page,
                    "total_number": len(rows) * total_page,
                },
            },
        },
    )


def _row(stat_time="2026-12-10", ad_name="计划A", cost=100.5):
    return {
        "stat_time": stat_time,
        "ad_id": "1001",
        "ad_name": ad_name,
        "show_cnt": 50000,
        "click_cnt": 1200,
        "cost": cost,
        "leads_cnt": 12,
        "pay_amount": 180.0,
    }


def test_provider_paginates_all_pages(monkeypatch):
    calls: list[int] = []

    def handler(request):
        page = int(request.url.params.get("page", "1"))
        calls.append(page)
        if page == 1:
            return _ok_page([_row(ad_name="A")], total_page=3, page=1)
        if page == 2:
            return _ok_page([_row(ad_name="B")], total_page=3, page=2)
        return _ok_page([_row(ad_name="C")], total_page=3, page=3)

    transport = httpx.MockTransport(handler)
    provider = ds.MockOceanEngineProvider(base_url="http://mock", token="t")
    _orig_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: _orig_client(**{**kw, "transport": transport}))

    batches = list(provider.fetch_window(__import__("datetime").date(2026, 12, 1), __import__("datetime").date(2026, 12, 7)))
    assert calls == [1, 2, 3]
    assert [b[0]["plan_name"] for b in batches] == ["A", "B", "C"]
    # 巨量原始字段已转换为语义列
    assert batches[0][0]["cost"] == 100.5
    assert "show_cnt" not in batches[0][0] and "impression" in batches[0][0]


def test_provider_backs_off_on_429(monkeypatch):
    import time as time_mod

    attempts = {"n": 0}
    sleeps: list[float] = []

    def handler(request):
        attempts["n"] += 1
        if attempts["n"] <= 2:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return _ok_page([_row()])

    monkeypatch.setattr(time_mod, "sleep", lambda s: sleeps.append(s))
    transport = httpx.MockTransport(handler)
    _orig_client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: _orig_client(**{**kw, "transport": transport})
    )
    provider = ds.MockOceanEngineProvider(base_url="http://mock", token="t")

    batches = list(provider.fetch_window(__import__("datetime").date(2026, 12, 10), __import__("datetime").date(2026, 12, 10)))
    assert len(batches) == 1 and len(batches[0]) == 1
    assert sleeps == [1.0, 1.0]  # 尊重 Retry-After


def test_provider_raises_after_persistent_429(monkeypatch):
    def handler(request):
        return httpx.Response(429, headers={"Retry-After": "0"})

    transport = httpx.MockTransport(handler)
    _orig_client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: _orig_client(**{**kw, "transport": transport})
    )
    provider = ds.MockOceanEngineProvider(base_url="http://mock", token="t")
    with pytest.raises(ds.DataSourceError, match="限流"):
        list(provider.fetch_window(__import__("datetime").date(2026, 12, 10), __import__("datetime").date(2026, 12, 10)))


def test_provider_business_error(monkeypatch):
    def handler(request):
        if request.url.params.get("access_token") != "right":
            return httpx.Response(200, json={"code": 40105, "message": "access_token invalid"})
        return _ok_page([_row()])

    transport = httpx.MockTransport(handler)
    _orig_client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: _orig_client(**{**kw, "transport": transport})
    )
    bad = ds.MockOceanEngineProvider(base_url="http://mock", token="wrong")
    with pytest.raises(ds.DataSourceError, match="access_token invalid"):
        list(bad.fetch_window(__import__("datetime").date(2026, 12, 10), __import__("datetime").date(2026, 12, 10)))


def test_sync_window_watermark_semantics():
    from datetime import date, timedelta

    yesterday = date.today() - timedelta(days=1)
    # 无水位：回看窗口
    start, end = ds._sync_window(None, 7)
    assert end == yesterday and (end - start).days == 6
    # 水位在窗口内：从水位+1 起
    watermark = (yesterday - timedelta(days=4)).isoformat()
    start, end = ds._sync_window(watermark, 7)
    assert start == yesterday - timedelta(days=3) and end == yesterday
    # 水位已到昨天：退化为重拉昨天（幂等可重跑）
    start, end = ds._sync_window(yesterday.isoformat(), 7)
    assert start == yesterday and end == yesterday


def test_run_sync_uses_merge_import(monkeypatch):
    """run_sync 把拉取结果经 import_table(platform, merge=True) 写回。"""
    import datetime as dt

    captured: dict = {}

    def fake_fetch(self, start, end):
        yield [
            {
                "stat_date": start.isoformat(),
                "plan_id": "1001",
                "plan_name": "计划A",
                "account_name": "账户A",
                "impression": 1000,
                "click": 30,
                "cost": 88.5,
                "leads": 5,
                "revenue": 120.0,
            }
        ]

    def fake_import_table(filename, content, **kwargs):
        captured.update(kwargs)
        captured["filename"] = filename
        captured["columns"] = content.decode("utf-8").splitlines()[0]
        return {
            "table_name": kwargs.get("table_name") or "imp_x",
            "row_count": 1,
            "imported_rows": 1,
            "replaced_rows": 0,
            "created": True,
        }

    monkeypatch.setattr(ds.MockOceanEngineProvider, "fetch_window", fake_fetch)
    monkeypatch.setattr(ds, "data_import", type("DI", (), {"import_table": staticmethod(fake_import_table)}))

    result, watermark = ds.run_sync(
        "mock_oceanengine", "imp_oe_daily", display_name="测试", last_synced=None, lookback_days=3
    )
    assert captured["platform"] == "巨量引擎（模拟）"
    assert captured["merge"] is True
    assert "plan_name" in captured["columns"]  # 语义列进了 CSV 头
    assert result.created and result.imported_rows == 1
    assert watermark == (dt.date.today() - dt.timedelta(days=1)).isoformat()
