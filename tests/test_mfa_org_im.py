from types import SimpleNamespace

import pytest

from app.core import auth, graph, im_bot, mfa


def test_totp_rfc6238_vector_and_verify():
    # RFC 6238 附录 B 测试密钥（ASCII "12345678901234567890"），T=59 时 8 位码 94287082，6 位为后 6 位
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert mfa.totp_code(secret, timestamp=59) == "287082"
    assert mfa.verify_totp(secret, "287082", now=59) is True
    assert mfa.verify_totp(secret, "000000", now=59) is False
    assert mfa.verify_totp(secret, "abc", now=59) is False


def test_mfa_setup_enable_login_disable(monkeypatch):
    monkeypatch.setattr(auth.get_settings(), "auth_enabled", False)
    user = auth.create_user("mfa_user", "abc12345", "user")
    assert user.mfa_enabled is False
    setup = auth.mfa_setup(user.id)
    assert setup["secret"] and setup["otpauth_uri"].startswith("otpauth://totp/")
    code = mfa.totp_code(setup["secret"])
    enabled = auth.mfa_enable(user.id, code)
    assert enabled.mfa_enabled is True
    # 再次登录未带动态码：提示输入二次验证码
    captcha = auth.create_captcha()
    with pytest.raises(ValueError, match="二次验证"):
        auth.login_with_first(
            "mfa_user", "abc12345", captcha["captcha_id"],
            auth._captchas[captcha["captcha_id"]]["code"],
        )
    captcha = auth.create_captcha()
    with pytest.raises(ValueError, match="动态验证码"):
        auth.login_with_first(
            "mfa_user", "abc12345", captcha["captcha_id"],
            auth._captchas[captcha["captcha_id"]]["code"], "000000",
        )
    captcha = auth.create_captcha()
    logged, token, _ = auth.login_with_first(
        "mfa_user", "abc12345", captcha["captcha_id"],
        auth._captchas[captcha["captcha_id"]]["code"], mfa.totp_code(setup["secret"]),
    )
    assert logged.id == user.id and token
    disabled = auth.mfa_disable(user.id, mfa.totp_code(setup["secret"]))
    assert disabled.mfa_enabled is False

    # 管理员重置二次验证（手机丢失场景）
    setup2 = auth.mfa_setup(user.id)
    auth.mfa_enable(user.id, mfa.totp_code(setup2["secret"]))
    reset = auth.reset_mfa(user.id)
    assert reset is not None and reset.mfa_enabled is False


def test_user_public_org_fields_and_org_validation(monkeypatch):
    monkeypatch.setattr(auth.get_settings(), "auth_enabled", False)
    user = auth.create_user("org_user", "abc12345", "user")
    public = user.as_public()
    assert public["org_id"] == "default"
    assert public["mfa_enabled"] is False
    with pytest.raises(ValueError, match="组织不存在"):
        auth.update_user(user.id, org_id="not-exist")
    assert auth.list_orgs()[0]["id"] == "default"


def test_im_bot_generic_and_feishu_verify(monkeypatch):
    settings = SimpleNamespace(
        im_bot_enabled=True,
        im_bot_verify_token="secret-token",
        im_bot_reply_webhook="",
        im_bot_allowed_users="",
        im_bot_account_username="",
        auth_enabled=False,
        reply_timeout_sec=30,
    )
    monkeypatch.setattr(im_bot, "get_settings", lambda: settings)
    captured = {}

    def fake_run_agent(question, **kwargs):
        captured.update({"question": question, **kwargs})
        return {"report": "昨日消耗最高的是计划 A", "request_id": "rid_im"}

    monkeypatch.setattr(graph, "run_agent", fake_run_agent)

    with pytest.raises(im_bot.ImBotError, match="校验令牌"):
        im_bot.handle_event("generic", {"question": "hi", "user_id": "u1"}, presented_token="bad")

    result = im_bot.handle_event(
        "generic",
        {
            "question": "@_user_1 昨天消耗最高的计划",
            "chat_id": "chat-1",
            "user_id": "u1",
            "message_id": "msg-1",
        },
        presented_token="secret-token",
    )
    assert result["ok"] is True and "计划 A" in result["reply"]
    assert captured["session_id"] == "im_generic_chat-1"
    assert captured["question"] == "昨天消耗最高的计划"
    # 同一 message_id 的平台重试去重，不再重复调用 Agent
    dup = im_bot.handle_event(
        "generic",
        {"question": "昨天消耗最高的计划", "chat_id": "chat-1", "message_id": "msg-1"},
        presented_token="secret-token",
    )
    assert dup.get("duplicate") is True and "reply" in dup

    # 白名单限制
    settings.im_bot_allowed_users = "allowed-user"
    blocked = im_bot.handle_event(
        "generic", {"question": "hi", "user_id": "other"}, presented_token="secret-token"
    )
    assert blocked["ok"] is False and "白名单" in blocked["reply"]

    # 飞书 URL 校验
    settings.im_bot_allowed_users = ""
    challenge = im_bot.handle_event(
        "feishu",
        {"type": "url_verification", "challenge": "abc123", "token": "secret-token"},
    )
    assert challenge == {"challenge": "abc123"}

    settings.im_bot_enabled = False
    with pytest.raises(im_bot.ImBotError, match="未启用"):
        im_bot.handle_event("generic", {"question": "hi"})
