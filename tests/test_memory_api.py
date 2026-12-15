from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app


def test_memory_api_crud_and_user_isolation():
    client = TestClient(app)
    headers_a = {"X-User-Id": "api-user-a"}
    headers_b = {"X-User-Id": "api-user-b"}

    created = client.post(
        "/memory",
        headers=headers_a,
        json={"content": "记住我只看抖音渠道", "kind": "preference"},
    )
    assert created.status_code == 201, created.text
    memory_id = created.json()["id"]

    listed = client.get("/memory", headers=headers_a)
    assert listed.status_code == 200
    assert any(item["id"] == memory_id for item in listed.json()["items"])

    other = client.get("/memory", headers=headers_b)
    assert other.status_code == 200
    assert other.json()["items"] == []

    deleted = client.delete(f"/memory/{memory_id}", headers=headers_a)
    assert deleted.status_code == 200
    assert client.get("/memory", headers=headers_a).json()["items"] == []


def test_memory_api_rejects_sensitive_content():
    client = TestClient(app)
    response = client.post(
        "/memory",
        headers={"X-User-Id": "api-user-a"},
        json={"content": "记住我的手机号 13800138000"},
    )
    assert response.status_code == 422
