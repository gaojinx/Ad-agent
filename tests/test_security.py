
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.core import security
from app.main import app


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "gopher://127.0.0.1:6379",
        "http://169.254.169.254/latest/meta-data/",
        "http://169.254.1.1/v1",
        "http://metadata.google.internal/v1",
        "http://user:pass@api.example.com/v1",
        "http:///v1",
    ],
)
def test_outbound_url_rejects_dangerous_targets(url):
    with pytest.raises(security.UnsafeUrlError):
        security.validate_outbound_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://api.longcat.chat/openai/v1",
        "http://127.0.0.1:11434/v1",
        "http://localhost:8000/v1",
    ],
)
def test_outbound_url_allows_model_gateways_and_local_llm(url):
    assert security.validate_outbound_url(url) == url


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", True),
        ("::1", True),
        ("localhost", True),
        ("192.168.1.20", False),
        ("10.0.0.1", False),
        ("", False),
    ],
)
def test_is_loopback_host(host, expected):
    assert security.is_loopback_host(host) is expected


def _fake_request(host: str) -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [],
            "client": (host, 12345),
            "server": ("127.0.0.1", 8000),
            "scheme": "http",
            "query_string": b"",
        }
    )


def test_unauthenticated_lan_request_is_denied(monkeypatch):
    from app.config import get_settings
    from app.main import _require_local_without_token

    settings = get_settings()
    settings.api_token = ""
    settings.unauth_local_only = True
    monkeypatch.setattr("app.main.get_settings", lambda: settings)

    with pytest.raises(HTTPException) as exc:
        _require_local_without_token(
            _fake_request("192.168.1.9"), token_name="API_TOKEN", scope="业务接口"
        )
    assert exc.value.status_code == 403
    assert "API_TOKEN" in exc.value.detail

    # 本机请求不受影响
    _require_local_without_token(
        _fake_request("127.0.0.1"), token_name="API_TOKEN", scope="业务接口"
    )


def test_unauthenticated_local_only_can_be_disabled(monkeypatch):
    from app.config import get_settings
    from app.main import _require_local_without_token

    settings = get_settings()
    settings.unauth_local_only = False
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    _require_local_without_token(
        _fake_request("192.168.1.9"), token_name="API_TOKEN", scope="业务接口"
    )


def test_spoofed_forwarded_ip_does_not_bypass_rate_limit(monkeypatch):
    from app.config import get_settings
    from app.core.ratelimit import rate_limiter

    rate_limiter.reset()
    settings = get_settings()
    settings.api_token = ""
    settings.rate_limit_per_min = 2
    settings.trust_proxy_headers = False
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    with TestClient(app) as client:
        statuses = []
        for index in range(3):
            response = client.post(
                "/files/parse", headers={"X-Forwarded-For": f"10.0.0.{index}"}
            )
            statuses.append(response.status_code)
    assert statuses[2] == 429, statuses


def test_security_headers_present():
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.headers.get("x-content-type-options") == "nosniff"
    assert response.headers.get("x-frame-options") == "DENY"
    assert response.headers.get("referrer-policy") == "no-referrer"


def test_cors_only_allows_configured_origin(monkeypatch):
    from app.config import get_settings

    settings = get_settings()
    settings.cors_origins = "http://127.0.0.1:5173"
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    # CORS 中间件在启动时读取配置，这里直接验证解析函数
    from app.main import _cors_origins

    assert _cors_origins() == ["http://127.0.0.1:5173"]


def test_oversized_body_is_rejected(monkeypatch):
    from app.config import get_settings

    settings = get_settings()
    settings.max_request_bytes = 512
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    with TestClient(app) as client:
        response = client.post("/chat", json={"question": "长" * 600})
    assert response.status_code == 413
    assert "请求体超过" in response.json()["code"]
    assert response.json()["code"] == response.json()["detail"]


def test_error_message_redacts_db_password(monkeypatch):
    from app.config import get_settings
    from app.main import _redact_secrets

    settings = get_settings()
    settings.mysql_password_rw = "root_pass_123"
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    text = _redact_secrets("connect mysql://root:root_pass_123@127.0.0.1/ad_agent failed")
    assert "root_pass_123" not in text
    assert "******" in text


def test_client_ip_uses_rightmost_forwarded_value(monkeypatch):
    from app.config import get_settings
    from app.main import _client_ip

    settings = get_settings()
    settings.trust_proxy_headers = True
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [
                (b"x-forwarded-for", b"1.2.3.4, 10.0.0.7"),
            ],
            "client": ("172.18.0.5", 50000),
            "server": ("127.0.0.1", 8000),
            "scheme": "http",
            "query_string": b"",
        }
    )
    # 只信任最近一层代理追加的最右地址，客户端伪造的左侧地址无效
    assert _client_ip(request) == "10.0.0.7"

    settings.trust_proxy_headers = False
    assert _client_ip(request) == "172.18.0.5"
