"""统一错误包络测试：三键响应、code 映射、X-Request-Id 追踪头。"""

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_404_has_envelope_three_keys(client):
    response = client.get("/nonexistent-endpoint")
    assert response.status_code == 404
    body = response.json()
    assert set(body.keys()) >= {"detail", "code", "request_id"}
    assert body["code"] == "not_found"
    assert len(body["request_id"]) == 12


def test_x_request_id_header_echoed(client):
    response = client.get("/health")
    assert response.headers.get("x-request-id")
    # 客户端自带沿用
    response2 = client.get("/health", headers={"X-Request-Id": "custom-rid-123"})
    assert response2.headers.get("x-request-id") == "custom-rid-123"


def test_validation_error_422_code(client):
    response = client.post("/chat", json={})  # 缺 question 字段
    assert response.status_code == 422
    body = response.json()
    assert body.get("code") == "validation_error"
    assert body.get("request_id")


def test_unauthorized_401_code(client, monkeypatch):
    """auth 开启 + 无 token -> 401 code=unauthorized（前端据此广播登出）。"""
    from types import SimpleNamespace

    from app.main import get_settings

    monkeypatch.setattr(
        "app.main.get_settings",
        lambda: SimpleNamespace(
            auth_enabled=True,
            api_token="",
            settings_token="",
            rate_limit_per_min=0,
            max_request_bytes=0,
            security_headers_enabled=False,
            trust_proxy_headers=False,
        ),
    )
    response = client.get("/settings")
    # auth 中间件先拦（自带 code）或走 handler 包装——两种路径都必须有 code=unauthorized
    assert response.status_code == 401
    assert response.json().get("code") == "unauthorized"


def test_http_exception_detail_preserved(client):
    """业务异常的中文 detail 原样保留。"""
    response = client.post(
        "/files/parse",
        files={"file": ("virus.exe", b"binary", "application/octet-stream")},
    )
    assert response.status_code == 400
    body = response.json()
    assert "不支持" in body.get("detail", "") or "解析" in body.get("detail", "")
    assert body.get("code") == "bad_request"
    assert body.get("request_id")
