"""哔哩哔哩 MAPI 接入测试：OAuth 授权/刷新、主体与账户分页、自定义报表与数据源同步。"""

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app import main
from app.config import Settings
from app.core import bilibili_api
from app.core import data_sources as ds
from app.routers import bilibili as bili_router


@pytest.fixture
def mock_http(monkeypatch):
    """按 handler 拦截 httpx.Client 请求；返回记录列表。"""

    def install(handler):
        calls: list[dict] = []

        def wrapped(request: httpx.Request) -> httpx.Response:
            calls.append(
                {
                    "method": request.method,
                    "url": str(request.url.copy_with(query=None)),
                    "params": dict(request.url.params),
                    "headers": dict(request.headers),
                    "content": request.content.decode("utf-8") if request.content else "",
                }
            )
            return handler(request)

        transport = httpx.MockTransport(wrapped)
        orig_client = httpx.Client
        monkeypatch.setattr(
            httpx, "Client", lambda **kw: orig_client(**{**kw, "transport": transport})
        )
        return calls

    return install


def test_build_authorize_url_encodes_redirect_and_scope():
    url = bilibili_api.build_authorize_url(
        client_id="app-123",
        redirect_uri="https://agent.example/api/bilibili/callback?from=oauth",
        state="ad-agent",
        scope="1,3",
    )
    assert url.startswith(f"{bilibili_api.AUTHORIZE_URL}?")
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert query["client_id"] == ["app-123"]
    assert query["redirect_uri"] == ["https://agent.example/api/bilibili/callback?from=oauth"]
    assert query["state"] == ["ad-agent"]
    assert query["scope"] == ["1,3"]


def test_extract_authorization_code_accepts_callback_url():
    assert (
        bilibili_api.extract_authorization_code(
            "https://agent.example/cb?code=abc123&state=ad-agent"
        )
        == "abc123"
    )
    assert bilibili_api.extract_authorization_code("  raw-code-456 ") == "raw-code-456"
    with pytest.raises(bilibili_api.BilibiliApiError, match="授权码不能为空"):
        bilibili_api.extract_authorization_code("   ")


def test_oauth_exchange_and_refresh_persist_tokens(monkeypatch, mock_http):
    settings = Settings(_env_file=None)
    settings.bilibili_base_url = "https://cm.bilibili.com"
    settings.bilibili_client_id = "app-123"
    settings.bilibili_client_secret = "secret-xyz"
    settings.bilibili_redirect_uri = "https://agent.example/cb"
    settings.bilibili_timeout_sec = 10
    persisted: dict[str, str] = {}

    def apply_fields(fields: dict[str, str]) -> None:
        persisted.update(fields)
        for key, value in fields.items():
            setattr(settings, key, value)

    monkeypatch.setattr(bili_router, "_settings", lambda: settings)
    monkeypatch.setattr(bili_router, "compat_update_runtime_settings", apply_fields)

    def handler(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode("utf-8"))
        if form.get("grant_type") == ["authorization_code"]:
            assert form["client_id"] == ["app-123"]
            assert form["client_secret"] == ["secret-xyz"]
            assert form["code"] == ["good-code"]
            assert form["redirect_uri"] == ["https://agent.example/cb"]
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "message": "success",
                    "data": {
                        "access_token": "access-1",
                        "refresh_token": "refresh-1",
                        "token_type": "Bearer",
                        "expires_in": 86400,
                        "scope": "1,3",
                    },
                },
            )
        assert form.get("grant_type") == ["refresh_token"]
        assert form.get("refresh_token") == ["refresh-1"]
        assert "client_secret" not in form
        return httpx.Response(
            200,
            json={
                "code": 0,
                "message": "success",
                "data": {
                    "access_token": "access-2",
                    "refresh_token": "refresh-1",
                    "token_type": "Bearer",
                    "expires_in": 86400,
                    "scope": "1,3",
                },
            },
        )

    calls = mock_http(handler)

    result = bili_router.oauth_exchange(
        bili_router.BilibiliCodeRequest(code="https://agent.example/cb?code=good-code")
    )
    assert result["access_token_configured"] is True
    assert result["refresh_token_configured"] is True
    assert "access-1" not in json.dumps(result, ensure_ascii=False)
    assert "refresh-1" not in json.dumps(result, ensure_ascii=False)
    assert persisted["bilibili_access_token"] == "access-1"
    assert persisted["bilibili_refresh_token"] == "refresh-1"
    assert persisted["bilibili_token_expires_at"]
    assert persisted["bilibili_refresh_expires_at"]
    assert calls[0]["url"] == "https://cm.bilibili.com/takumi/api/open_api/oauth2/token"
    assert "application/x-www-form-urlencoded" in calls[0]["headers"]["content-type"]

    refreshed = bili_router.oauth_refresh()
    assert refreshed["access_token_configured"] is True
    assert persisted["bilibili_access_token"] == "access-2"
    assert persisted["bilibili_refresh_token"] == "refresh-1"
    assert len(calls) == 2


def test_oauth_accounts_paginates_and_checks_bearer(monkeypatch, mock_http):
    settings = Settings(_env_file=None)
    settings.bilibili_base_url = "https://cm.bilibili.com"
    settings.bilibili_access_token = "access-1"
    settings.bilibili_subject_type = ""
    settings.bilibili_subject_id = ""

    page1 = [
        {"account_id": 1000 + i, "account_name": f"账户{i}", "account_role": "ADMIN"}
        for i in range(100)
    ]
    page2 = [{"account_id": 2000, "account_name": "账户2000", "account_role": "ADMIN"}]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer access-1"
        if request.url.path.endswith("/oauth2/subjects"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "message": "success",
                    "data": [
                        {"subject_type": 1, "subject_id": 88, "subject_name": "品牌组织"},
                        {"subject_type": 2, "subject_id": 99, "subject_name": "不支持主体"},
                    ],
                },
            )
        assert request.url.path.endswith("/oauth2/advertisers")
        assert request.url.params.get("subject_type") == "1"
        assert request.url.params.get("subject_id") == "88"
        page = int(request.url.params.get("page", "1"))
        records = page1 if page == 1 else page2
        return httpx.Response(
            200,
            json={
                "code": 0,
                "message": "success",
                "data": {"records": records, "total": 101, "page": page, "size": 100},
            },
        )

    calls = mock_http(handler)

    client = bilibili_api.BilibiliClient(
        base_url=settings.bilibili_base_url,
        access_token=settings.bilibili_access_token,
        timeout=10,
    )
    accounts = client.list_all_advertisers()
    assert len(accounts) == 101
    assert accounts[0]["subject_type"] == 1
    assert accounts[-1]["account_id"] == 2000
    advertiser_pages = [
        c["params"]["page"] for c in calls if c["url"].endswith("/oauth2/advertisers")
    ]
    assert advertiser_pages == ["1", "2"]


def test_expired_token_auto_refreshes_and_retries_report(monkeypatch, mock_http):
    persisted: list[dict[str, str]] = []
    report_attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth2/token"):
            form = parse_qs(request.content.decode("utf-8"))
            assert form == {"grant_type": ["refresh_token"], "refresh_token": ["refresh-old"]}
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "message": "success",
                    "data": {
                        "access_token": "access-new",
                        "refresh_token": "refresh-old",
                        "token_type": "Bearer",
                        "expires_in": 86400,
                    },
                },
            )
        report_attempts["n"] += 1
        auth = request.headers.get("Authorization")
        if auth == "Bearer access-old":
            return httpx.Response(
                200, json={"status": "error", "code": 227009, "message": "token expired"}
            )
        assert auth == "Bearer access-new"
        body = json.loads(request.content.decode("utf-8"))
        assert body["start_time"] == body["end_time"] == "2026-12-23"
        assert body["account_id"] == 123
        assert body["dimensions"] == ["account_id", "date"]
        assert body["order_by"] == [{"field": "charged_cost", "type": "2"}]
        assert body["page"] == 1 and body["size"] == 100
        return httpx.Response(
            200,
            json={
                "status": "success",
                "code": 200,
                "result": {
                    "page": 1,
                    "total_count": 1,
                    "data": [
                        {
                            "dimensions": {"account_id": 123, "date": "2026-12-23"},
                            "metrics": {
                                "show_count": "1000",
                                "click_count": "20",
                                "charged_cost": "12.3400",
                                "clue_valid_count": "3",
                                "form_submit_count": "5",
                            },
                        }
                    ],
                },
            },
        )

    calls = mock_http(handler)
    client = bilibili_api.BilibiliClient(
        base_url="https://cm.bilibili.com",
        access_token="access-old",
        refresh_token="refresh-old",
        timeout=10,
        on_token_refresh=persisted.append,
    )
    rows = client.fetch_report_day(account_id=123, day=date(2026, 12, 23), account_name="测试账户")
    assert report_attempts["n"] == 2
    assert len(rows) == 1
    row = rows[0]
    assert row["stat_date"] == "2026-12-23"
    assert row["platform"] == "哔哩哔哩"
    assert row["account_id"] == "123"
    assert row["plan_id"] == "123"
    assert row["plan_name"] == "测试账户"
    assert row["impression"] == 1000
    assert row["click"] == 20
    assert row["cost"] == 12.34
    assert row["leads"] == 3
    assert row["conversion"] == 5
    assert persisted and persisted[0]["bilibili_access_token"] == "access-new"
    assert persisted[0]["bilibili_token_expires_at"]
    assert len(calls) == 3


def test_provider_fetches_each_day_and_maps_ad_stat_columns(monkeypatch, mock_http):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth2/subjects"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": [{"subject_type": 1, "subject_id": 88, "subject_name": "品牌组织"}],
                },
            )
        if request.url.path.endswith("/oauth2/advertisers"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "records": [
                            {"account_id": 123, "account_name": "B站投放账户", "account_role": "ADMIN"}
                        ],
                        "total": 1,
                        "page": 1,
                        "size": 100,
                    },
                },
            )
        body = json.loads(request.content.decode("utf-8"))
        day = body["start_time"]
        return httpx.Response(
            200,
            json={
                "status": "success",
                "code": 200,
                "result": {
                    "page": 1,
                    "total_count": 1,
                    "data": [
                        {
                            "dimensions": {"account_id": 123, "date": day},
                            "metrics": {
                                "show_count": "500",
                                "click_count": "10",
                                "charged_cost": "9.5000",
                                "clue_valid_count": "2",
                                "form_submit_count": "1",
                            },
                        }
                    ],
                },
            },
        )

    mock_http(handler)
    provider = ds.BilibiliProvider(
        base_url="https://cm.bilibili.com",
        access_token="access-1",
        refresh_token="",
        account_ids="",
        subject_type="",
        subject_id="",
        timeout=10,
        on_token_refresh=lambda fields: None,
    )
    batches = list(provider.fetch_window(date(2026, 12, 22), date(2026, 12, 23)))
    assert len(batches) == 2
    assert [batch[0]["stat_date"] for batch in batches] == ["2026-12-22", "2026-12-23"]
    row = batches[0][0]
    assert row["platform"] == "哔哩哔哩"
    assert row["account_name"] == "B站投放账户"
    assert row["plan_id"] == "123"
    assert row["plan_name"] == "B站投放账户"
    assert row["cost"] == 9.5
    assert ds.PROVIDERS["bilibili"] is ds.BilibiliProvider
    monkeypatch.setattr(
        ds,
        "get_settings",
        lambda: SimpleNamespace(
            bilibili_base_url="https://cm.bilibili.com",
            bilibili_access_token="access-1",
            bilibili_refresh_token="",
            bilibili_account_ids="",
            bilibili_subject_type="",
            bilibili_subject_id="",
            bilibili_timeout_sec=10,
        ),
    )
    assert isinstance(ds.get_provider("bilibili"), ds.BilibiliProvider)


def test_write_settings_persists_and_clears_bilibili_secrets(monkeypatch):
    settings = Settings(_env_file=None)
    captured: dict = {}
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(
        main, "update_runtime_settings", lambda values: captured.update(values) or settings
    )
    monkeypatch.setattr(main, "_settings_payload", lambda: {"ok": True})

    payload = main.SettingsUpdate(
        bilibili_client_id=" app-123 ",
        bilibili_client_secret=" secret-1234 ",
        bilibili_redirect_uri=" https://agent.example/cb ",
        bilibili_account_ids="100, 200, 100，300",
        bilibili_subject_type="1",
        bilibili_subject_id=" 88 ",
        bilibili_access_token=" access-1234 ",
        bilibili_refresh_token=" refresh-1234 ",
    )
    assert main.write_settings(payload) == {"ok": True}
    assert captured["bilibili_client_id"] == "app-123"
    assert captured["bilibili_client_secret"] == "secret-1234"
    assert captured["bilibili_redirect_uri"] == "https://agent.example/cb"
    assert captured["bilibili_account_ids"] == "100,200,300"
    assert captured["bilibili_subject_type"] == "1"
    assert captured["bilibili_subject_id"] == "88"
    assert captured["bilibili_access_token"] == "access-1234"
    assert captured["bilibili_refresh_token"] == "refresh-1234"

    # 留空保留、"-" 清除；清除令牌同时清空过期时间
    captured.clear()
    cleared = main.SettingsUpdate(
        bilibili_client_secret="",
        bilibili_access_token="-",
        bilibili_refresh_token="-",
    )
    assert main.write_settings(cleared) == {"ok": True}
    assert "bilibili_client_secret" not in captured
    assert captured["bilibili_access_token"] == ""
    assert captured["bilibili_refresh_token"] == ""
    assert captured["bilibili_token_expires_at"] == ""
    assert captured["bilibili_refresh_expires_at"] == ""

    # 主体参数必须成对出现
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        main.write_settings(
            main.SettingsUpdate(bilibili_subject_type="1", bilibili_subject_id="")
        )
    assert exc.value.status_code == 400


def test_bilibili_api_error_hints_include_reauthorize_action():
    message = bilibili_api._error_message(227027, "refresh token invalid")
    assert "重新发起授权" in message
    assert "227027" in message
    unauthorized = bilibili_api._error_message(227021, "")
    assert "无权访问" in unauthorized and "227021" in unauthorized


def test_convert_report_item_prefers_milli_cost():
    row = bilibili_api.convert_report_item(
        {
            "dimensions": {"account_id": 456, "date": "2026-12-23"},
            "metrics": {
                "show_count": "10",
                "click_count": "2",
                "charged_cost": "1.0000",
                "charged_cost_milli": "1234567",
                "clue_valid_count": "1",
                "form_submit_count": "0",
            },
        },
        account_id=456,
        day=date(2026, 12, 23),
    )
    assert row["cost"] == pytest.approx(12.34567)
    assert row["plan_name"] == "账户456"


def test_settings_payload_masks_bilibili_secrets_and_exposes_flags(monkeypatch):
    from app.routers import settings as settings_router

    settings = Settings(_env_file=None)
    settings.bilibili_client_id = "app-123"
    settings.bilibili_client_secret = "secret-abcdef"
    settings.bilibili_redirect_uri = "https://agent.example/cb"
    settings.bilibili_access_token = "access-1234"
    settings.bilibili_refresh_token = "refresh-5678"
    settings.bilibili_subject_type = "1"
    settings.bilibili_subject_id = "88"
    settings.bilibili_account_ids = "100,200"
    monkeypatch.setattr(settings_router, "_settings", lambda: settings)

    payload = settings_router._settings_payload_impl()
    serialized = json.dumps(payload, ensure_ascii=False)
    assert "secret-abcdef" not in serialized
    assert "access-1234" not in serialized
    assert "refresh-5678" not in serialized
    assert payload["bilibili_client_id"] == "app-123"
    assert payload["bilibili_client_secret_configured"] is True
    assert payload["bilibili_access_token_configured"] is True
    assert payload["bilibili_refresh_token_configured"] is True
    assert payload["bilibili_subject_type"] == "1"
    assert payload["bilibili_subject_id"] == "88"
    assert payload["bilibili_account_ids"] == "100,200"
