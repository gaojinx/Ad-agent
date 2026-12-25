from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.core import auth
from app.core import preferences as pref_store
from app.main import app


@pytest.fixture(autouse=True)
def isolated_preferences(monkeypatch):
    # 单测不连真实数据库：走进程内存分支，清空后互不影响
    monkeypatch.setattr(pref_store, "ensure_schema", lambda: False)
    pref_store.clear()
    yield
    pref_store.clear()


def test_preferences_validate_merge_and_isolate():
    first = pref_store.update_preferences(
        "u1",
        {
            "theme": "dark",
            "thinking_mode": "deep",
            "sider_collapsed": True,
            "dashboard_view": {"days": 30, "custom": False, "metrics": ["cost", "leads"]},
            "known_auto_skills": ["自动技能A", " 自动技能A ", "自动技能B"],
            "notified_task_failures": ["t1"],
            "send_key": "ctrl_enter",
            "auto_scroll": False,
            "reasoning_expanded": True,
            "default_page": "dashboard",
            "table_page_size": 100,
            "table_density": "compact",
            "reduced_motion": True,
            "show_trace_rows": False,
            "unknown_field": "ignored",
        },
    )
    assert first["theme"] == "dark" and first["sider_collapsed"] is True
    assert first["known_auto_skills"] == ["自动技能A", "自动技能B"]
    assert first["send_key"] == "ctrl_enter"
    assert first["auto_scroll"] is False
    assert first["reasoning_expanded"] is True
    assert first["default_page"] == "dashboard"
    assert first["table_page_size"] == 100
    assert first["table_density"] == "compact"
    assert first["reduced_motion"] is True
    assert first["show_trace_rows"] is False
    assert "unknown_field" not in first

    merged = pref_store.update_preferences("u1", {"thinking_mode": "fast"})
    assert merged["theme"] == "dark"  # 增量更新不清掉其他偏好
    assert merged["thinking_mode"] == "fast"

    # 不同账号隔离
    assert pref_store.get_preferences("u2") == {}


@pytest.mark.parametrize(
    "patch",
    [
        {"theme": "blue"},
        {"thinking_mode": "slow"},
        {"sider_collapsed": "yes"},
        {"dashboard_view": {"days": 999}},
        {"known_auto_skills": "not-a-list"},
        {"send_key": "space"},
        {"auto_scroll": "yes"},
        {"reasoning_expanded": 1},
        {"default_page": "/admin"},
        {"table_page_size": 77},
        {"table_density": "ultra"},
        {"reduced_motion": 1},
        {"show_trace_rows": "no"},
        {"default_page": "materials"},
    ],
)
def test_preferences_reject_bad_payload(patch):
    with pytest.raises(ValueError):
        pref_store.update_preferences("u1", patch)


def test_preferences_caps_long_lists():
    saved = pref_store.update_preferences(
        "u1", {"notified_task_failures": [str(i) for i in range(1000)]}
    )
    assert len(saved["notified_task_failures"]) == 200


def test_preferences_api_requires_login_and_persists(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    get_settings.cache_clear()
    auth.clear()
    try:
        auth.create_user("prefuser", "abc12345", "user")
        auth.create_user("other", "abc12345", "user")
        client = TestClient(app)
        assert client.get("/auth/preferences").status_code == 401

        captcha = client.get("/auth/captcha").json()
        code = auth._captchas[captcha["captcha_id"]]["code"]
        login = client.post(
            "/auth/login",
            json={
                "username": "prefuser",
                "password": "abc12345",
                "captcha_id": captcha["captcha_id"],
                "captcha_code": code,
            },
        )
        assert login.status_code == 200
        headers = {"X-Auth-Token": login.json()["token"]}

        read = client.get("/auth/preferences", headers=headers)
        assert read.status_code == 200
        assert read.json()["preferences"] == {}

        saved = client.patch(
            "/auth/preferences",
            headers=headers,
            json={"theme": "light", "thinking_mode": "auto", "onboarding_seen": True},
        )
        assert saved.status_code == 200
        prefs = saved.json()["preferences"]
        assert prefs["theme"] == "light"
        assert prefs["thinking_mode"] == "auto"
        assert prefs["onboarding_seen"] is True

        bad = client.patch("/auth/preferences", headers=headers, json={"theme": "neon"})
        assert bad.status_code == 422

        # 另一个账号看不到上面的偏好
        captcha2 = client.get("/auth/captcha").json()
        code2 = auth._captchas[captcha2["captcha_id"]]["code"]
        login2 = client.post(
            "/auth/login",
            json={
                "username": "other",
                "password": "abc12345",
                "captcha_id": captcha2["captcha_id"],
                "captcha_code": code2,
            },
        )
        headers2 = {"X-Auth-Token": login2.json()["token"]}
        assert client.get("/auth/preferences", headers=headers2).json()["preferences"] == {}
    finally:
        auth.clear()
        monkeypatch.delenv("AUTH_ENABLED", raising=False)
        get_settings.cache_clear()


def test_general_preferences_persist_through_api():
    from app.core import preferences as pref_store
    from app.main import app

    pref_store.clear()
    client = TestClient(app)
    # 单机模式（AUTH_ENABLED 未开启）也能读写该设备偏好
    saved = client.patch(
        "/auth/preferences",
        headers={"X-User-Id": "device-general"},
        json={
            "send_key": "ctrl_enter",
            "default_page": "automation",
            "table_page_size": 20,
            "table_density": "compact",
            "reduced_motion": True,
            "show_trace_rows": False,
        },
    )
    assert saved.status_code == 200
    prefs = saved.json()["preferences"]
    assert prefs["send_key"] == "ctrl_enter"
    assert prefs["default_page"] == "automation"
    assert prefs["table_page_size"] == 20
    assert prefs["table_density"] == "compact"
    assert prefs["reduced_motion"] is True
    assert prefs["show_trace_rows"] is False
    again = client.get("/auth/preferences", headers={"X-User-Id": "device-general"})
    assert again.json()["preferences"]["send_key"] == "ctrl_enter"
