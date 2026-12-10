from fastapi.testclient import TestClient

from app.main import app


def test_chat_stream_emits_progress_and_done():
    with TestClient(app) as client:
        with client.stream(
            "POST", "/chat/stream", json={"question": "把 ad_stat 表删了"}
        ) as response:
            assert response.status_code == 200
            body = "".join(response.iter_text())

    assert '"type": "node"' in body
    assert '"type": "done"' in body
    assert "拦截" in body


def test_rate_limit_returns_429(monkeypatch):
    from app.config import get_settings
    from app.core.ratelimit import rate_limiter

    rate_limiter.reset()
    settings = get_settings()
    settings.api_token = ""
    settings.rate_limit_per_min = 2
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    with TestClient(app) as client:
        headers = {"Origin": "http://example.com"}
        first = client.post("/files/parse", headers=headers)
        second = client.post("/files/parse", headers=headers)
        third = client.post("/files/parse", headers=headers)
    assert first.status_code != 429
    assert second.status_code != 429
    assert third.status_code == 429
    assert third.json()["code"] == "rate_limited"
    assert third.headers.get("access-control-allow-origin") == "*"


def test_export_endpoint_returns_xlsx(monkeypatch):
    from app.config import get_settings

    settings = get_settings()
    settings.api_token = ""
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    payload = {
        "format": "xlsx",
        "filename": "渠道对比",
        "title": "渠道消耗与线索成本",
        "question": "上周各渠道消耗",
        "report": "结论：抖音最高",
        "date_start": "2026-12-01",
        "date_end": "2026-12-07",
        "columns": [
            {"key": "channel", "label": "渠道", "type": "string"},
            {"key": "cost", "label": "消耗", "type": "currency"},
        ],
        "rows": [{"channel": "抖音", "cost": 1234.5}],
    }
    with TestClient(app) as client:
        response = client.post("/export", json=payload)
    assert response.status_code == 200
    assert response.content[:2] == b"PK"
    assert "attachment" in response.headers["content-disposition"]
    assert ".xlsx" in response.headers["content-disposition"]


def test_export_endpoint_rejects_empty_rows_and_empty_report():
    with TestClient(app) as client:
        response = client.post(
            "/export", json={"format": "csv", "columns": [], "rows": [], "report": ""}
        )
    assert response.status_code == 400


def test_export_endpoint_allows_report_only(monkeypatch):
    from app.config import get_settings

    settings = get_settings()
    settings.api_token = ""
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    payload = {
        "format": "pdf",
        "title": "最近30天ROI低于1的计划",
        "question": "最近30天ROI低于1的计划",
        "report": "**回答**\n当前窗口没有符合条件的计划。",
        "columns": [],
        "rows": [],
    }
    with TestClient(app) as client:
        response = client.post("/export", json=payload)
    assert response.status_code == 200
    assert response.content.startswith(b"%PDF")


def test_auth_tokens_are_enforced(monkeypatch):
    from app.config import get_settings

    settings = get_settings()
    settings.api_token = "api-secret"
    settings.settings_token = "settings-secret"
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    with TestClient(app) as client:
        assert client.post("/chat", json={"question": "上周消耗"}).status_code == 401
        assert (
            client.post(
                "/chat",
                json={"question": "上周消耗"},
                headers={"Authorization": "Bearer wrong"},
            ).status_code
            == 401
        )
        assert client.get("/settings").status_code == 401
        assert (
            client.get("/settings", headers={"X-Settings-Token": "settings-secret"}).status_code
            == 200
        )


def test_health_reports_security_warnings():
    with TestClient(app) as client:
        data = client.get("/health").json()
    assert isinstance(data["security"]["warnings"], list)


def test_settings_test_db(monkeypatch):
    """/settings/test-db 返回连通性与延迟。"""
    from app.core import db as db_module

    monkeypatch.setattr(db_module, "ping", lambda: (True, "ok"))
    with TestClient(app) as client:
        response = client.post("/settings/test-db")
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["message"] == "ok"


def test_context_compact_uses_model(monkeypatch):
    """/context/compact 用当前模型压缩任务对话最近消息。"""
    from types import SimpleNamespace

    from app.core import context as context_store

    monkeypatch.setattr(
        context_store,
        "llm_client",
        SimpleNamespace(
            available=True,
            chat=lambda *_args, **_kwargs: "昨日消耗 79.39 万元，投产比 1.12",
        ),
    )
    with TestClient(app) as client:
        response = client.post(
            "/context/compact",
            json={
                "messages": [
                    {"role": "user", "text": "昨天日报结论"},
                    {"role": "assistant", "text": "消耗 79.39 万元，投产比 1.12"},
                ],
                "task_name": "日报",
                "task_code": "#1",
            },
        )
    assert response.status_code == 200
    payload = response.json()
    assert payload["compressed"] is True
    assert "79.39" in payload["summary"]
    assert payload["count"] == 2
