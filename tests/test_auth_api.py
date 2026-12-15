from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.core import auth
from app.core import context as context_store
from app.main import app


@pytest.fixture(autouse=True)
def enabled_auth(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    get_settings.cache_clear()
    auth.clear()
    yield
    auth.clear()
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


def test_public_config_and_guard():
    client = TestClient(app)
    assert client.get("/auth/config").json()["auth_enabled"] is True
    guarded = client.get("/sessions")
    assert guarded.status_code == 401


def test_login_and_me():
    admin = auth.create_user("root", "abc12345", "admin")
    client = TestClient(app)
    data = _login(client, "root", "abc12345")
    assert data["user"]["role"] == "admin"
    headers = {"X-Auth-Token": data["token"]}
    me = client.get("/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["user"]["id"] == admin.id


def test_wrong_captcha_rejected():
    auth.create_user("u1", "abc12345", "user")
    client = TestClient(app)
    captcha = client.get("/auth/captcha").json()
    response = client.post(
        "/auth/login",
        json={
            "username": "u1",
            "password": "abc12345",
            "captcha_id": captcha["captcha_id"],
            "captcha_code": "ZZZZ",
        },
        )
    assert response.status_code == 401


def test_admin_only_user_management():
    auth.create_user("root2", "abc12345", "admin")
    auth.create_user("member", "abc12345", "user")
    client = TestClient(app)

    user_token = _login(client, "member", "abc12345")["token"]
    assert client.get("/auth/users", headers={"X-Auth-Token": user_token}).status_code == 403

    admin_token = _login(client, "root2", "abc12345")["token"]
    admin_headers = {"X-Auth-Token": admin_token}
    listed = client.get("/auth/users", headers=admin_headers)
    assert listed.status_code == 200
    assert any(item["username"] == "member" for item in listed.json()["items"])

    created = client.post(
        "/auth/users",
        headers=admin_headers,
        json={"username": "newbie", "password": "abc12345", "role": "user"},
    )
    assert created.status_code == 201


def test_memory_and_session_are_user_scoped():
    auth.create_user("alpha", "abc12345", "user")
    auth.create_user("beta", "abc12345", "user")
    client = TestClient(app)
    alpha_token = _login(client, "alpha", "abc12345")["token"]
    beta_token = _login(client, "beta", "abc12345")["token"]

    created = client.post(
        "/memory",
        headers={"X-Auth-Token": alpha_token},
        json={"content": "记住我只看抖音渠道", "kind": "preference"},
    )
    assert created.status_code == 201
    assert client.get("/memory", headers={"X-Auth-Token": beta_token}).json()["items"] == []

    context_store.clear_memory()
    context_store.record_turn("sess-a", question="抖音消耗", owner_id="alpha-id")
    assert context_store.load("sess-a", "alpha-id") is not None
    assert context_store.load("sess-a", "beta-id") is None
