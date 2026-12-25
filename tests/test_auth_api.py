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
    assert client.get("/auth/config").json()["password_min_length"] >= 6
    guarded = client.get("/sessions")
    assert guarded.status_code == 401
    assert client.get("/auth/config").json()["password_require_complexity"] is False


def test_login_and_me():
    admin = auth.create_user("root", "abc12345", "super_admin")
    client = TestClient(app)
    data = _login(client, "root", "abc12345")
    assert data["user"]["role"] == "super_admin"
    assert "credits" in data["user"]
    headers = {"X-Auth-Token": data["token"]}
    me = client.get("/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["user"]["id"] == admin.id


def test_login_reports_first_login_only_once():
    auth.create_user("firstflag", "abc12345", "user")
    client = TestClient(app)
    first = _login(client, "firstflag", "abc12345")
    assert first["first_login"] is True
    second = _login(client, "firstflag", "abc12345")
    assert second["first_login"] is False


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


def test_super_admin_only_user_management():
    auth.create_user("root2", "abc12345", "super_admin")
    auth.create_user("middle2", "abc12345", "admin")
    auth.create_user("member", "abc12345", "user")
    client = TestClient(app)

    user_token = _login(client, "member", "abc12345")["token"]
    assert client.get("/auth/users", headers={"X-Auth-Token": user_token}).status_code == 403

    # 管理员（admin）可以进入部分运营页，但不能管理用户，也不能访问高敏感系统配置
    middle_token = _login(client, "middle2", "abc12345")["token"]
    middle_headers = {"X-Auth-Token": middle_token}
    assert client.get("/auth/users", headers=middle_headers).status_code == 403
    assert client.get("/settings", headers=middle_headers).status_code == 403
    assert client.post("/settings/test-db", headers=middle_headers).status_code == 403
    assert client.get("/mcp/servers", headers=middle_headers).status_code == 403
    assert client.put("/mcp/servers", headers=middle_headers, json={"servers": []}).status_code == 403
    assert client.put("/settings", headers=middle_headers, json={"llm_model": "x"}).status_code == 403
    script_denied = client.post("/tasks/fake-task/script", headers=middle_headers)
    assert script_denied.status_code == 403
    assert "仅超级管理员可用" in script_denied.json()["detail"]

    # 超级管理员可以管理用户，也可以访问系统配置（只读验证，不改运行配置）
    admin_token = _login(client, "root2", "abc12345")["token"]
    admin_headers = {"X-Auth-Token": admin_token}
    assert client.get("/settings", headers=admin_headers).status_code == 200
    assert client.get("/mcp/servers", headers=admin_headers).status_code == 200
    listed = client.get("/auth/users", headers=admin_headers)
    assert listed.status_code == 200
    items = listed.json()["items"]
    assert any(item["username"] == "member" for item in items)
    assert all("credits" in item for item in items)

    created = client.post(
        "/auth/users",
        headers=admin_headers,
        json={"username": "newbie", "password": "abc12345", "role": "user", "initial_credits": 25},
    )
    assert created.status_code == 201
    assert created.json()["user"]["credits"] == 25


def _register(client, username: str, password: str = "abc12345"):
    captcha = client.get("/auth/captcha").json()
    code = auth._captchas[captcha["captcha_id"]]["code"]
    return client.post(
        "/auth/register",
        json={
            "username": username,
            "password": password,
            "captcha_id": captcha["captcha_id"],
            "captcha_code": code,
        },
    )


def test_register_api_creates_default_user_with_bonus():
    client = TestClient(app)
    rep = _register(client, "fresh_user")
    assert rep.status_code == 200
    body = rep.json()
    assert body["user"]["role"] == "user"
    assert body["user"]["credits"] == 10
    assert body["bonus_credits"] == 10
    assert body["first_login"] is True
    assert body["token"]
    me = client.get("/auth/me", headers={"X-Auth-Token": body["token"]})
    assert me.status_code == 200
    assert me.json()["user"]["username"] == "fresh_user"
    # 重复注册同名账号被拒绝
    dup = _register(client, "fresh_user")
    assert dup.status_code == 400


def test_credit_grant_only_super_admin_and_user_balance_flow():
    super_user = auth.create_user("boss", "abc12345", "super_admin")
    auth.create_user("staff", "abc12345", "admin")
    member = auth.create_user("worker", "abc12345", "user")
    client = TestClient(app)

    super_headers = {"X-Auth-Token": _login(client, "boss", "abc12345")["token"]}
    staff_headers = {"X-Auth-Token": _login(client, "staff", "abc12345")["token"]}
    member_headers = {"X-Auth-Token": _login(client, "worker", "abc12345")["token"]}

    # 普通用户与管理员都不能分配积分
    body = {"credits": 100, "note": "充值"}
    assert client.post(f"/auth/users/{member.id}/credits", headers=member_headers, json=body).status_code == 403
    assert client.post(f"/auth/users/{member.id}/credits", headers=staff_headers, json=body).status_code == 403

    # 超级管理员分配 100 积分（100 万 token）
    grant = client.post(f"/auth/users/{member.id}/credits", headers=super_headers, json=body)
    assert grant.status_code == 200
    assert grant.json()["user"]["credits"] == 100
    assert grant.json()["user"]["credit_tokens"] == 1_000_000

    # 用户本人可查看余额与流水
    mine = client.get("/auth/credits/me", headers=member_headers)
    assert mine.status_code == 200
    assert mine.json()["balance"]["credits"] == 100
    assert mine.json()["logs"][0]["delta_credits"] == 100
    assert mine.json()["logs"][0]["operator_name"] == "boss"

    # 超级管理员查看流水；普通用户查别人只能看到自己的
    logs = client.get(f"/auth/credits/logs?user_id={member.id}", headers=super_headers)
    assert logs.status_code == 200 and logs.json()["count"] >= 1
    own_logs = client.get(
        f"/auth/credits/logs?user_id={super_user.id}", headers=member_headers
    )
    assert own_logs.status_code == 200
    assert all(item["user_id"] == member.id for item in own_logs.json()["items"])

    # 超管可扣回，余额不为负
    revoke = client.post(
        f"/auth/users/{member.id}/credits",
        headers=super_headers,
        json={"credits": -1000, "note": "清零"},
    )
    assert revoke.status_code == 200
    assert revoke.json()["user"]["credits"] == 0

    # 余额为 0 时调用 AI 被 402 拦截
    blocked = client.post("/chat", headers=member_headers, json={"question": "昨天消耗"})
    assert blocked.status_code == 402
    assert blocked.json()["code"] == "积分不足，请联系超级管理员分配积分"
    assert blocked.json()["detail"] == "积分不足，请联系超级管理员分配积分"


def test_change_password_api_invalidates_session():
    auth.create_user("pwd_api", "abc12345", "user")
    client = TestClient(app)
    token = _login(client, "pwd_api", "abc12345")["token"]
    headers = {"X-Auth-Token": token}
    bad = client.post(
        "/auth/password", headers=headers, json={"old_password": "nope", "new_password": "newpass123"}
    )
    assert bad.status_code == 400
    ok = client.post(
        "/auth/password", headers=headers, json={"old_password": "abc12345", "new_password": "newpass123"}
    )
    assert ok.status_code == 200
    # 旧令牌失效
    assert client.get("/auth/me", headers=headers).status_code == 401
    assert _login(client, "pwd_api", "newpass123")["token"]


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


def test_must_change_password_blocks_business_apis():
    user = auth.create_user("temp_user", "abc12345", "user")
    auth.update_user(user.id, must_change_password=True)
    client = TestClient(app)
    data = _login(client, "temp_user", "abc12345")
    assert data["user"]["must_change_password"] is True
    headers = {"X-Auth-Token": data["token"]}
    # 强制改密：标记未清除前，业务接口 403 + code，认证类接口照常放行
    blocked = client.get("/auth/credits/logs", headers=headers)
    assert blocked.status_code == 200, "/auth/* 属放行前缀"
    blocked = client.get("/examples", headers=headers)
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "must_change_password"
    assert client.get("/auth/me", headers=headers).status_code == 200
    # 用户可自行修改密码，改密后拦截解除
    changed = client.post(
        "/auth/password",
        headers=headers,
        json={"old_password": "abc12345", "new_password": "newpass123"},
    )
    assert changed.status_code == 200
    fresh = _login(client, "temp_user", "newpass123")
    assert fresh["user"]["must_change_password"] is False
    fresh_headers = {"X-Auth-Token": fresh["token"]}
    assert client.get("/auth/credits/logs", headers=fresh_headers).status_code == 200
    assert client.get("/examples", headers=fresh_headers).status_code == 200


def test_must_change_password_can_be_downgraded_to_reminder(monkeypatch):
    """AUTH_FORCE_PASSWORD_CHANGE=false 时退回旧「仅提醒」行为（部署可选）。"""
    monkeypatch.setattr(get_settings(), "auth_force_password_change", False)
    user = auth.create_user("temp_user2", "abc12345", "user")
    auth.update_user(user.id, must_change_password=True)
    client = TestClient(app)
    data = _login(client, "temp_user2", "abc12345")
    headers = {"X-Auth-Token": data["token"]}
    assert client.get("/examples", headers=headers).status_code == 200


def test_admin_reset_password_sets_change_flag():
    auth.create_user("boss_reset", "abc12345", "super_admin")
    target = auth.create_user("reset_target", "abc12345", "user")
    client = TestClient(app)
    boss_token = _login(client, "boss_reset", "abc12345")["token"]
    resp = client.patch(
        f"/auth/users/{target.id}",
        headers={"X-Auth-Token": boss_token},
        json={"password": "temp123456"},
    )
    assert resp.status_code == 200
    assert resp.json()["user"]["must_change_password"] is True
    data = _login(client, "reset_target", "temp123456")
    assert data["user"]["must_change_password"] is True


def test_register_invite_and_daily_limit(monkeypatch):
    monkeypatch.setenv("AUTH_REGISTER_DAILY_LIMIT_PER_IP", "1")
    monkeypatch.setenv("AUTH_REGISTER_INVITE_CODE", "invite-88")
    get_settings.cache_clear()
    client = TestClient(app)
    assert client.get("/auth/config").json()["register_invite_required"] is True

    # 邀请码错误：注册失败，且不占每日名额
    wrong = _register(client, "limit_a")
    assert wrong.status_code == 400
    assert "邀请码" in wrong.json()["detail"]

    captcha = client.get("/auth/captcha").json()
    code = auth._captchas[captcha["captcha_id"]]["code"]
    ok = client.post(
        "/auth/register",
        json={
            "username": "limit_a",
            "password": "abc12345",
            "captcha_id": captcha["captcha_id"],
            "captcha_code": code,
            "invite_code": "invite-88",
        },
    )
    assert ok.status_code == 200, ok.text

    # 同一 IP 今日第二次注册被拒（限流按成功注册计数）
    second = _register(client, "limit_b")
    assert second.status_code == 429
    assert "今日注册次数已达上限" in second.json()["detail"]

def test_usage_summary_scoped_by_user(monkeypatch, tmp_path):
    import json
    from datetime import date

    monkeypatch.setenv("LOG_DIR", str(tmp_path))
    get_settings.cache_clear()
    member = auth.create_user("u_member", "abc12345", "user")
    auth.create_user("root", "abc12345", "super_admin")
    client = TestClient(app)
    member_token = _login(client, "u_member", "abc12345")["token"]
    root_token = _login(client, "root", "abc12345")["token"]

    today = date.today().strftime("%Y%m%d")
    rows = [
        {"user_id": member.id, "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}},
        {"user_id": "someone-else", "usage": {"prompt_tokens": 300, "completion_tokens": 50, "total_tokens": 350}},
        {"usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}},
    ]
    (tmp_path / f"trace-{today}.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8"
    )

    mine = client.get("/usage/summary?days=1", headers={"X-Auth-Token": member_token})
    assert mine.status_code == 200, mine.text
    assert mine.json()["total_tokens"] == 120
    assert mine.json()["requests"] == 1

    all_scope = client.get("/usage/summary?days=1", headers={"X-Auth-Token": root_token})
    assert all_scope.status_code == 200, all_scope.text
    assert all_scope.json()["total_tokens"] == 485
    assert all_scope.json()["requests"] == 3


def test_logout_all_invalidates_existing_tokens():
    auth.create_user("multi_dev", "abc12345", "user")
    client = TestClient(app)
    first = _login(client, "multi_dev", "abc12345")
    second = _login(client, "multi_dev", "abc12345")
    headers_a = {"X-Auth-Token": first["token"]}
    headers_b = {"X-Auth-Token": second["token"]}
    assert client.get("/auth/me", headers=headers_a).status_code == 200

    out = client.post("/auth/logout-all", headers=headers_a)
    assert out.status_code == 200
    assert out.json()["relogin"] is True
    assert client.get("/auth/me", headers=headers_a).status_code == 401
    assert client.get("/auth/me", headers=headers_b).status_code == 401
