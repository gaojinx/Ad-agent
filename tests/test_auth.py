from __future__ import annotations

import time

import pytest

from app.core import auth


def test_password_hash_roundtrip():
    hashed = auth.hash_password("abc12345")
    assert hashed.startswith("scrypt$")
    assert auth.verify_password("abc12345", hashed)
    assert not auth.verify_password("abc12346", hashed)
    assert not auth.verify_password("abc12345", "garbage")


def test_password_policy():
    """默认只限制长度：6 位起，纯数字也允许。"""
    assert auth.validate_password("abc12345") == ""
    assert auth.validate_password("123456") == ""
    assert auth.validate_password("aaaaaa") == ""
    assert auth.validate_password("12345") != ""
    assert auth.validate_password("x" * 65) != ""


def test_password_policy_can_require_complexity(monkeypatch):
    from types import SimpleNamespace

    settings = SimpleNamespace(
        auth_password_min_length=8, auth_password_require_complexity=True
    )
    monkeypatch.setattr(auth, "get_settings", lambda: settings)
    assert "至少 8 位" in auth.validate_password("abc12345"[:7])
    assert "字母和数字" in auth.validate_password("abcdefgh")
    assert auth.validate_password("abc12345") == ""


def test_token_roundtrip_and_tamper():
    user = auth.User(id="u_test", username="tester", role="admin", status="active", token_version=1)
    token = auth.issue_token(user)
    payload = auth.decode_token(token)
    assert payload and payload["sub"] == "u_test"
    assert auth.decode_token(token + "x") is None
    assert auth.decode_token("") is None


def test_captcha_is_one_time():
    data = auth.create_captcha()
    code = auth._captchas[data["captcha_id"]]["code"]
    assert auth.verify_captcha(data["captcha_id"], code) is True
    assert auth.verify_captcha(data["captcha_id"], code) is False


def test_captcha_rejects_wrong_code():
    data = auth.create_captcha()
    assert auth.verify_captcha(data["captcha_id"], "ZZZZ") is False
    # 校验失败即作废，防止枚举
    code = auth._captchas.get(data["captcha_id"], {}).get("code", "")
    assert code == ""


def test_login_flow():
    auth.create_user("alice", "abc12345", "user")
    captcha = auth.create_captcha()
    code = auth._captchas[captcha["captcha_id"]]["code"]
    user, token = auth.login("alice", "abc12345", captcha["captcha_id"], code)
    assert user.username == "alice"
    assert auth.decode_token(token)["sub"] == user.id
    assert auth.user_from_token(token) is not None


def test_login_rejects_wrong_password():
    auth.create_user("bob", "abc12345", "user")
    captcha = auth.create_captcha()
    code = auth._captchas[captcha["captcha_id"]]["code"]
    with pytest.raises(ValueError):
        auth.login("bob", "wrongpass1", captcha["captcha_id"], code)


def test_duplicate_username_rejected():
    auth.create_user("carol", "abc12345", "user")
    with pytest.raises(ValueError):
        auth.create_user("carol", "abc12345", "user")


def test_disable_user_blocks_login_and_token():
    user = auth.create_user("dave", "abc12345", "user")
    captcha = auth.create_captcha()
    code = auth._captchas[captcha["captcha_id"]]["code"]
    _, token = auth.login("dave", "abc12345", captcha["captcha_id"], code)
    assert auth.user_from_token(token) is not None
    auth.update_user(user.id, status="disabled")
    assert auth.user_from_token(token) is None
    captcha = auth.create_captcha()
    code = auth._captchas[captcha["captcha_id"]]["code"]
    with pytest.raises(ValueError):
        auth.login("dave", "abc12345", captcha["captcha_id"], code)


def test_last_super_admin_cannot_be_deleted():
    admin = auth.create_user("root1", "abc12345", "super_admin")
    only_super = [item for item in auth.list_users() if item.role == "super_admin"]
    if len(only_super) == 1:
        with pytest.raises(ValueError):
            auth.delete_user(admin.id)


def test_last_super_admin_cannot_be_demoted_or_disabled():
    root = auth.create_user("root_demote", "abc12345", "super_admin")
    others = [
        item
        for item in auth.list_users()
        if item.role == "super_admin" and item.status == "active" and item.id != root.id
    ]
    if not others:
        with pytest.raises(ValueError):
            auth.update_user(root.id, role="admin")
        with pytest.raises(ValueError):
            auth.update_user(root.id, status="disabled")
    # 普通管理员（admin）可以被降级，不受超级管理员保护
    middle = auth.create_user("middle", "abc12345", "admin")
    updated = auth.update_user(middle.id, role="user")
    assert updated is not None and updated.role == "user"


def test_three_roles_accepted_and_validated():
    assert auth.create_user("super1", "abc12345", "super_admin").role == "super_admin"
    assert auth.create_user("middle1", "abc12345", "admin").role == "admin"
    assert auth.create_user("plain1", "abc12345", "user").role == "user"
    with pytest.raises(ValueError):
        auth.create_user("badrole", "abc12345", "root")


def test_register_creates_default_user_with_bonus_credits():
    from app.core import credits

    captcha = auth.create_captcha()
    code = auth._captchas[captcha["captcha_id"]]["code"]
    user, token = auth.register("newbie1", "abc12345", captcha["captcha_id"], code)
    assert user.role == "user"
    assert auth.user_from_token(token) is not None
    info = credits.balance_info(user.id)
    assert info["credits"] == credits.REGISTER_BONUS_CREDITS
    assert info["balance_tokens"] == 100_000
    # 同名注册被拒绝
    captcha = auth.create_captcha()
    code = auth._captchas[captcha["captcha_id"]]["code"]
    with pytest.raises(ValueError):
        auth.register("newbie1", "abc12345", captcha["captcha_id"], code)


def test_change_password_requires_old_password():
    user = auth.create_user("pwduser", "abc12345", "user")
    with pytest.raises(ValueError):
        auth.change_password(user.id, "wrong-old", "newpass123")
    auth.change_password(user.id, "abc12345", "newpass123")
    assert auth.verify_password("newpass123", auth._get_raw_by_id(user.id)["password_hash"])


def test_password_change_invalidates_old_token():
    """改密后旧令牌立即失效：新账号第一次改密也必须吊销。"""
    user = auth.create_user("erin", "abc12345", "user")
    captcha = auth.create_captcha()
    code = auth._captchas[captcha["captcha_id"]]["code"]
    _, token = auth.login("erin", "abc12345", captcha["captcha_id"], code)
    assert auth.user_from_token(token) is not None
    auth.update_user(user.id, password="newpass123")
    assert auth.user_from_token(token) is None
    # 新密码可以正常登录
    captcha = auth.create_captcha()
    code = auth._captchas[captcha["captcha_id"]]["code"]
    fresh, new_token = auth.login("erin", "newpass123", captcha["captcha_id"], code)
    assert fresh.id == user.id
    assert auth.user_from_token(new_token) is not None


def test_must_change_flag_update_keeps_session():
    """仅更新改密提醒标记不应吊销已登录令牌；角色/状态变更仍然吊销。"""
    user = auth.create_user("flaguser", "abc12345", "user")
    captcha = auth.create_captcha()
    code = auth._captchas[captcha["captcha_id"]]["code"]
    _, token = auth.login("flaguser", "abc12345", captcha["captcha_id"], code)
    auth.update_user(user.id, must_change_password=True)
    refreshed = auth.get_user(user.id)
    assert refreshed is not None and refreshed.must_change_password is True
    assert auth.user_from_token(token) is not None
    auth.update_user(user.id, status="disabled")
    assert auth.user_from_token(token) is None


def test_token_version_zero_is_not_promoted_to_one():
    """库里 token_version=0（旧表默认值）是合法值，不能被 `or 1` 抹成 1。"""
    assert auth._token_version_of({"token_version": 0}) == 0
    assert auth._token_version_of({"token_version": 3}) == 3
    assert auth._token_version_of({}) == 1


def _fresh_captcha() -> tuple[str, str]:
    captcha = auth.create_captcha()
    return captcha["captcha_id"], auth._captchas[captcha["captcha_id"]]["code"]


def test_bootstrap_with_default_password_requires_change(monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.delenv("AUTH_BOOTSTRAP_PASSWORD", raising=False)
    get_settings.cache_clear()
    try:
        admin = auth.bootstrap_admin()
        assert admin is not None
        assert admin.must_change_password is True
        assert admin.as_public()["must_change_password"] is True
        # 本人改密后标记清除
        auth.change_password(admin.id, "admin123456", "StrongPass123")
        refreshed = auth.get_user(admin.id)
        assert refreshed is not None and refreshed.must_change_password is False
    finally:
        get_settings.cache_clear()


def test_flag_weak_passwords_marks_legacy_super_admin(monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("AUTH_ENABLED", "true")
    get_settings.cache_clear()
    try:
        boss = auth.create_user("legacy_boss", "admin123456", "super_admin")
        assert boss.must_change_password is False
        assert auth.flag_weak_passwords() >= 1
        marked = auth.get_user(boss.id)
        assert marked is not None and marked.must_change_password is True
    finally:
        get_settings.cache_clear()


def test_register_requires_invite_code_and_bonus_configurable(monkeypatch):
    from app.config import get_settings
    from app.core import credits

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_REGISTER_INVITE_CODE", "secret-2026")
    monkeypatch.setenv("AUTH_REGISTER_BONUS_CREDITS", "3")
    get_settings.cache_clear()
    try:
        cid, code = _fresh_captcha()
        with pytest.raises(ValueError, match="邀请码"):
            auth.register("invite_user", "abc12345", cid, code)
        cid, code = _fresh_captcha()
        user, _ = auth.register(
            "invite_user", "abc12345", cid, code, invite_code="secret-2026"
        )
        info = credits.balance_info(user.id)
        assert info["credits"] == 3
        assert info["balance_tokens"] == 30_000

        # 赠送积分可配置为 0：注册成功但不送积分
        monkeypatch.setenv("AUTH_REGISTER_BONUS_CREDITS", "0")
        get_settings.cache_clear()
        cid, code = _fresh_captcha()
        zero_user, _ = auth.register(
            "invite_zero", "abc12345", cid, code, invite_code="secret-2026"
        )
        assert credits.balance_info(zero_user.id)["credits"] == 0
    finally:
        get_settings.cache_clear()


def test_login_cache_sliding_expiry(monkeypatch):
    """登录态默认 30 天有效，使用中每 7 天自动续期一次。"""
    from app.config import get_settings

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.delenv("AUTH_TOKEN_TTL_HOURS", raising=False)
    monkeypatch.delenv("AUTH_TOKEN_RENEW_HOURS", raising=False)
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.auth_token_ttl_hours == 720
        assert settings.auth_token_renew_hours == 168
        user = auth.create_user("ttl_user", "abc12345", "user")
        token = auth.issue_token(user)
        payload = auth.decode_token(token)
        assert payload is not None
        now = int(time.time())
        assert now - 5 <= payload["iat"] <= now
        assert payload["exp"] - payload["iat"] == 720 * 3600
        # 刚签发/续期：不触发续期
        assert auth.token_needs_renew(payload) is False
        # 已用满 7 天且未过期：需要续期
        stale = {**payload, "iat": now - 168 * 3600 - 1, "exp": now + 20 * 86400}
        assert auth.token_needs_renew(stale) is True
        # 旧版无 iat 的令牌按 exp - TTL 反推：剩余 25 天 = 已签发 5 天，不需要续期
        legacy_old = {"exp": now + 25 * 86400}
        assert auth.token_needs_renew(legacy_old) is False
        # 剩余 1 小时 = 已签发约 30 天，需要续期
        legacy_aged = {"exp": now + 1 * 3600}
        assert auth.token_needs_renew(legacy_aged) is True
    finally:
        get_settings.cache_clear()
