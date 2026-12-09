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
