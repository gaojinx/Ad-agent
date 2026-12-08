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


def test_health_reports_security_warnings():
    with TestClient(app) as client:
        data = client.get("/health").json()
    assert isinstance(data["security"]["warnings"], list)
