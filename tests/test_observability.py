from types import SimpleNamespace

import app.core.observability as obs


def _settings(**overrides):
    values = {
        "langfuse_enabled": True,
        "langfuse_public_key": "pk",
        "langfuse_secret_key": "sk",
        "langfuse_host": "https://langfuse.example.com",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_langfuse_disabled_skips_request(monkeypatch):
    monkeypatch.setattr(obs, "get_settings", lambda: _settings(langfuse_enabled=False))
    called = []
    monkeypatch.setattr(obs.httpx, "post", lambda *a, **k: called.append(1))
    assert obs.send_langfuse_trace({"request_id": "r1"}) is False
    assert called == []


def test_langfuse_missing_keys_skips_request(monkeypatch):
    monkeypatch.setattr(
        obs, "get_settings", lambda: _settings(langfuse_secret_key="")
    )
    called = []
    monkeypatch.setattr(obs.httpx, "post", lambda *a, **k: called.append(1))
    assert obs.send_langfuse_trace({"request_id": "r1"}) is False
    assert called == []


def test_langfuse_success_payload(monkeypatch):
    monkeypatch.setattr(obs, "get_settings", lambda: _settings())
    captured = {}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured["json"] = kwargs["json"]
        captured["auth"] = kwargs["auth"]
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(obs.httpx, "post", fake_post)
    record = {
        "request_id": "req-1",
        "session_id": "sess-1",
        "question": "上周消耗",
        "intent": "in_scope",
        "sql": "SELECT 1",
        "sql_valid": True,
        "retry_count": 0,
        "row_count": 2,
        "anomaly_count": 1,
        "model": "LongCat-2.5",
        "latency_ms": 12.3,
        "report": "结论",
        "trace": [{"node": "gen_sql", "status": "ok"}],
    }

    assert obs.send_langfuse_trace(record) is True
    body = captured["json"]["batch"][0]["body"]
    assert captured["url"].endswith("/api/public/ingestion")
    assert captured["auth"] == ("pk", "sk")
    assert body["id"] == "req-1"
    assert body["userId"] == "sess-1"
    assert body["metadata"]["sql_valid"] is True
    assert body["output"]["row_count"] == 2
