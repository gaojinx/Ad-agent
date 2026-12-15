from __future__ import annotations

import pytest

from app.core import auth


def test_password_hash_roundtrip():
    hashed = auth.hash_password("abc12345")
    assert hashed.startswith("scrypt$")
    assert auth.verify_password("abc12345", hashed)
    assert not auth.verify_password("abc12346", hashed)
    assert not auth.verify_password("abc12345", "garbage")


def test_password_policy():
    """只限制长度：6 位起，纯数字也允许。"""
    assert auth.validate_password("abc12345") == ""
    assert auth.validate_password("123456") == ""
    assert auth.validate_password("aaaaaa") == ""
    assert auth.validate_password("12345") != ""
    assert auth.validate_password("x" * 65) != ""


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


def test_last_admin_cannot_be_deleted():
    admin = auth.create_user("root1", "abc12345", "admin")
    only_admins = [item for item in auth.list_users() if item.role == "admin"]
    if len(only_admins) == 1:
        with pytest.raises(ValueError):
            auth.delete_user(admin.id)
