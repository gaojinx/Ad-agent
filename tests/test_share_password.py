from __future__ import annotations

import datetime as dt
import json

import pytest

from app.core import shares


def _turns():
    return [{"seq": 1, "question": "昨天消耗多少", "answer": "**1000 元**", "created_at": "2026-12-17T09:00:00"}]


def test_share_password_and_access_log(monkeypatch, tmp_path):
    share_file = tmp_path / "shares.json"
    monkeypatch.setattr(shares, "SHARES_FILE", share_file)
    meta = shares.create_share(
        owner_id="u1",
        owner_name="alice",
        session_id="s1",
        title="加密报告",
        turns=_turns(),
        expires_days=7,
        password="secret888",
    )
    assert meta["protected"] is True
    raw_text = share_file.read_text(encoding="utf-8")
    assert "secret888" not in raw_text, "密码不能明文落盘"

    with pytest.raises(shares.SharePasswordRequired):
        shares.get_public_share(meta["token"])
    with pytest.raises(shares.SharePasswordInvalid):
        shares.get_public_share(meta["token"], password="wrong")

    public = shares.get_public_share(
        meta["token"], password="secret888", ip="10.0.0.8", user_agent="Mozilla/5.0 Chrome/120"
    )
    assert public["title"] == "加密报告"
    assert public["views"] == 1

    listed = shares.list_shares("u1")[0]
    assert listed["protected"] is True
    assert listed["views"] == 1
    assert listed["last_viewed_at"]
    assert listed["access_log"][0]["ip"] == "10.0.0.8"
    assert "Chrome" in listed["access_log"][0]["ua"]
    assert "password_hash" not in listed


def test_share_auto_cleanup_old_expired_and_revoked(monkeypatch, tmp_path):
    share_file = tmp_path / "shares.json"
    monkeypatch.setattr(shares, "SHARES_FILE", share_file)
    keep = shares.create_share(
        owner_id="u1", owner_name="alice", session_id="s1", title="正常", turns=_turns(), expires_days=7
    )
    recent_expired = shares.create_share(
        owner_id="u1", owner_name="alice", session_id="s2", title="刚过期", turns=_turns(), expires_days=1
    )
    old_expired = shares.create_share(
        owner_id="u1", owner_name="alice", session_id="s3", title="过期很久", turns=_turns(), expires_days=1
    )
    old_revoked = shares.create_share(
        owner_id="u1", owner_name="alice", session_id="s4", title="撤销很久", turns=_turns(), expires_days=7
    )
    now = dt.datetime.now()
    items = json.loads(share_file.read_text(encoding="utf-8"))["items"]
    for item in items:
        if item["token"] == recent_expired["token"]:
            item["expires_at"] = (now - dt.timedelta(days=1)).isoformat(timespec="seconds")
        if item["token"] == old_expired["token"]:
            item["expires_at"] = (now - dt.timedelta(days=10)).isoformat(timespec="seconds")
        if item["token"] == old_revoked["token"]:
            item["revoked"] = True
            item["revoked_at"] = (now - dt.timedelta(days=9)).isoformat(timespec="seconds")
    share_file.write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")

    listed = shares.list_shares("u1")
    tokens = {item["token"] for item in listed}
    assert keep["token"] in tokens
    # 刚过期 1 天仍在保留期，方便创建人看到失效状态；过期/撤销超过 7 天的被自动清理
    assert recent_expired["token"] in tokens
    assert old_expired["token"] not in tokens
    assert old_revoked["token"] not in tokens
    assert len(listed) == 2


def test_share_password_scrypt_and_legacy_upgrade(monkeypatch, tmp_path):
    """分享密码用 scrypt 慢哈希；旧版 sha256 记录仍可验证，并在验证通过后升级。"""
    import hashlib

    share_file = tmp_path / "shares.json"
    monkeypatch.setattr(shares, "SHARES_FILE", share_file)
    meta = shares.create_share(
        owner_id="u1",
        owner_name="alice",
        session_id="s1",
        title="scrypt 校验",
        turns=_turns(),
        expires_days=7,
        password="pass999",
    )
    items = json.loads(share_file.read_text(encoding="utf-8"))["items"]
    stored = items[0]["password_hash"]
    assert stored.startswith("scrypt$16384$8$1$")
    # 旧版 sha256 记录兼容：手工改成老格式后仍能验证通过，并自动升级
    token = meta["token"]
    legacy = hashlib.sha256(f"{token}:pass999".encode("utf-8")).hexdigest()
    items[0]["password_hash"] = legacy
    share_file.write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")
    public = shares.get_public_share(token, password="pass999")
    assert public["title"] == "scrypt 校验"
    upgraded = json.loads(share_file.read_text(encoding="utf-8"))["items"][0]["password_hash"]
    assert upgraded.startswith("scrypt$")
