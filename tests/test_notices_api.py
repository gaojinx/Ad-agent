from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.core import auth, notices
from app.main import app


@pytest.fixture(autouse=True)
def enabled_auth(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    get_settings.cache_clear()
    auth.clear()
    notices.reset_memory()
    yield
    auth.clear()
    notices.reset_memory()
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    get_settings.cache_clear()


def _login(client: TestClient, username: str, password: str) -> dict:
    captcha = client.get("/auth/captcha").json()
    code = auth._captchas[captcha["captcha_id"]]["code"]
    response = client.post(
        "/auth/login",
        json={
            "username": username,
            "password": password,
            "captcha_id": captcha["captcha_id"],
            "captcha_code": code,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_login_sets_httponly_cookie():
    auth.create_user("cookie-user", "abc12345", "admin")
    client = TestClient(app)
    _login(client, "cookie-user", "abc12345")
    set_cookie = client.cookies.get("ad_agent_token")
    assert set_cookie
    # 只带 Cookie 也能识别登录用户
    me = client.get("/auth/me")
    assert me.status_code == 200
    assert me.json()["user"]["username"] == "cookie-user"


def test_session_promotes_header_token():
    user = auth.create_user("header-user", "abc12345", "admin")
    token = auth.issue_token(user)
    client = TestClient(app)
    promoted = client.post("/auth/session", headers={"X-Auth-Token": token})
    assert promoted.status_code == 200
    assert promoted.json()["cookie"] is True
    assert client.cookies.get("ad_agent_token")
    client.headers.pop("X-Auth-Token", None)
    assert client.get("/auth/me").status_code == 200


def test_logout_clears_cookie():
    auth.create_user("bye-user", "abc12345", "admin")
    client = TestClient(app)
    _login(client, "bye-user", "abc12345")
    out = client.post("/auth/logout")
    assert out.status_code == 200
    assert not client.cookies.get("ad_agent_token")
    assert client.get("/auth/me").status_code == 401


def test_notice_crud_and_user_scope():
    auth.create_user("notice-a", "abc12345", "admin")
    client = TestClient(app)
    _login(client, "notice-a", "abc12345")

    created = client.post(
        "/notices",
        json={"id": "n-1", "type": "error", "title": "请求失败", "detail": "超时", "ts": 1700000000000},
    )
    assert created.status_code == 201, created.text
    assert created.json()["item"]["read"] is False

    items = client.get("/notices").json()["items"]
    assert [item["id"] for item in items] == ["n-1"]
    assert items[0]["title"] == "请求失败"

    assert client.patch("/notices/n-1").json()["updated"] == 1
    assert client.get("/notices").json()["items"][0]["read"] is True

    assert client.delete("/notices/n-1").json()["ok"] is True
    assert client.get("/notices").json()["items"] == []

    client.post("/notices", json={"type": "skill", "title": "技能学习完成"})
    assert client.delete("/notices").json()["removed"] == 1
    assert client.get("/notices").json()["items"] == []

    # 另一个账号看不到前一个账号的通知
    other = TestClient(app)
    auth.create_user("notice-b", "abc12345", "user")
    _login(other, "notice-b", "abc12345")
    client.post("/notices", json={"type": "anomaly", "title": "CPL 异常"})
    assert other.get("/notices").json()["items"] == []
