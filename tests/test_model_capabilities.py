"""模型能力标识与角色能力校验测试。"""

import pytest

from app.config import (
    infer_model_capabilities,
    model_has_capability,
    model_profiles,
    normalize_model_capabilities,
    role_capability_error,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, ["text"]),
        ([], ["text"]),
        ("vision", ["vision"]),
        (["vision", "text", "vision", "unknown"], ["text", "vision"]),
        (["video"], ["vision", "video"]),
        (["text", "video"], ["text", "vision", "video"]),
    ],
)
def test_normalize_model_capabilities(raw, expected):
    assert normalize_model_capabilities(raw) == expected


@pytest.mark.parametrize(
    ("model_name", "expected"),
    [
        # flash 系列通常支持图片输入（Gemini Flash / Qwen Flash / DeepSeek Flash / GLM Flash 等）
        ("deepseek-flash", ["text", "vision"]),
        ("deepseek-v4.1-flash-1214", ["text", "vision"]),
        ("qwen-flash", ["text", "vision"]),
        ("glm-4-flash", ["text", "vision"]),
        ("gemini-2.5-flash", ["text", "vision", "video"]),
        ("qwen-vl-max", ["text", "vision"]),
        ("gpt-4o-mini", ["text", "vision"]),
        ("gemini-2.5-pro", ["text", "vision", "video"]),
        ("qwen-omni-turbo", ["text", "vision", "video"]),
    ],
)
def test_infer_model_capabilities(model_name, expected):
    assert infer_model_capabilities(model_name) == expected


def test_model_profiles_normalize_capabilities():
    profiles = model_profiles(
        type(
            "S",
            (),
            {
                "llm_models": [
                    {"name": "纯文本", "model": "chat"},
                    {"name": "视觉", "model": "vl", "capabilities": ["video"]},
                    {"name": "历史视觉", "model": "qwen-vl-max"},
                    {"name": "叫视觉但其实是文本", "model": "deepseek-chat"},
                ],
                "llm_model": "",
                "llm_base_url": "",
                "llm_api_key": "",
                "llm_timeout_sec": 60,
                "llm_context_window": 128000,
            },
        )()
    )
    by_name = {item["name"]: item for item in profiles}
    assert by_name["纯文本"]["capabilities"] == ["text"]
    assert by_name["视觉"]["capabilities"] == ["vision", "video"]
    assert by_name["历史视觉"]["capabilities"] == ["text", "vision"]
    # 只按模型名判断，不按配置名称：配置名带「视觉」但模型名是纯文本时仍只算文本
    assert by_name["叫视觉但其实是文本"]["capabilities"] == ["text"]
    assert model_has_capability(by_name["纯文本"], "text") is True
    assert model_has_capability(by_name["纯文本"], "vision") is False


def test_role_capability_error_blocks_text_model_as_vision():
    profiles = [
        {"name": "文本模型", "capabilities": ["text"]},
        {"name": "视觉模型", "capabilities": ["text", "vision"]},
        {"name": "视频模型", "capabilities": ["text", "vision", "video"]},
    ]

    error = role_capability_error(profiles, {"llm_vision_profile": "文本模型"})
    assert error is not None
    assert "视觉模型" in error and "文本模型" in error and "视觉" in error

    assert role_capability_error(profiles, {"llm_vision_profile": "视觉模型"}) is None
    assert role_capability_error(profiles, {"llm_vision_profile": ""}) is None
    assert role_capability_error(profiles, {"llm_vision_profile": "不存在"}) is None


def test_role_capability_error_covers_video_web_fallback_and_active():
    profiles = [
        {"name": "文本模型", "capabilities": ["text"]},
        {"name": "视觉模型", "capabilities": ["text", "vision"]},
        {"name": "视频模型", "capabilities": ["vision", "video"]},
    ]

    # 视频读取模型必须标识 video；仅有 vision 不够
    assert role_capability_error(profiles, {"llm_video_profile": "视觉模型"}) is not None
    assert role_capability_error(profiles, {"llm_video_profile": "视频模型"}) is None

    # 主模型 / 联网 / 兜底必须标识 text
    assert role_capability_error(profiles, {"llm_active_model": "视频模型"}) is not None
    assert role_capability_error(profiles, {"llm_web_profile": "视频模型"}) is not None
    assert role_capability_error(profiles, {"llm_fallback_profile": "视频模型"}) is not None
    assert role_capability_error(profiles, {"llm_web_profile": "文本模型"}) is None


def _settings_for_put():
    from app.config import Settings

    settings = Settings(_env_file=None)
    settings.llm_models = [
        {
            "name": "文本模型",
            "base_url": "https://text.example/v1",
            "model": "chat",
            "api_key": "key",
            "capabilities": ["text"],
        }
    ]
    settings.llm_active_model = "文本模型"
    settings.llm_vision_profile = ""
    settings.llm_video_profile = ""
    settings.llm_web_profile = ""
    settings.llm_fallback_profile = ""
    return settings


def test_write_settings_rejects_vision_role_on_text_only_model(monkeypatch):
    from fastapi import HTTPException

    from app import main

    settings = _settings_for_put()
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    payload = main.SettingsUpdate(
        llm_models=[
            main.ModelProfileUpdate(
                name="文本模型", base_url="https://text.example/v1", model="chat"
            )
        ],
        llm_active_model="文本模型",
        llm_vision_profile="文本模型",
    )
    with pytest.raises(HTTPException) as exc:
        main.write_settings(payload)
    assert exc.value.status_code == 400
    assert "视觉模型" in str(exc.value.detail)


def test_write_settings_persists_capabilities_and_accepts_supported_role(monkeypatch):
    from app import main

    settings = _settings_for_put()
    captured: dict = {}
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(
        main, "update_runtime_settings", lambda values: captured.update(values) or settings
    )
    monkeypatch.setattr(main, "_settings_payload", lambda: {"ok": True})

    payload = main.SettingsUpdate(
        llm_models=[
            main.ModelProfileUpdate(
                name="视觉模型",
                base_url="https://vision.example/v1",
                model="qwen-vl-max",
                capabilities=["video"],
            ),
            main.ModelProfileUpdate(
                name="文本模型", base_url="https://text.example/v1", model="chat"
            ),
        ],
        llm_active_model="文本模型",
        llm_vision_profile="视觉模型",
        llm_video_profile="视觉模型",
    )
    assert main.write_settings(payload) == {"ok": True}

    merged = {item["name"]: item for item in captured["llm_models"]}
    # video 自动包含 vision；未传 capabilities 时沿用已有值/推断
    assert merged["视觉模型"]["capabilities"] == ["vision", "video"]
    assert merged["文本模型"]["capabilities"] == ["text"]
    assert captured["llm_vision_profile"] == "视觉模型"
    assert captured["llm_video_profile"] == "视觉模型"


def test_write_settings_clears_stale_vision_role_when_switching_active_model(monkeypatch):
    """历史遗留的失效视觉角色不应阻塞切换主模型：保存时自动清空该角色。"""
    from app import main

    settings = _settings_for_put()
    settings.llm_models = [
        {
            "name": "文本模型",
            "base_url": "https://text.example/v1",
            "model": "chat",
            "api_key": "key",
            "capabilities": ["text"],
        },
        {
            "name": "备用模型",
            "base_url": "https://backup.example/v1",
            "model": "chat-backup",
            "api_key": "key",
            "capabilities": ["text"],
        },
    ]
    # 老配置：视觉角色指向只有文本能力的模型（已失效）
    settings.llm_vision_profile = "文本模型"
    captured: dict = {}
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(
        main, "update_runtime_settings", lambda values: captured.update(values) or settings
    )
    monkeypatch.setattr(main, "_settings_payload", lambda: {"ok": True})

    # 场景一：只切主模型（不带角色字段）
    payload = main.SettingsUpdate(llm_active_model="备用模型")
    assert main.write_settings(payload) == {"ok": True}
    assert captured["llm_active_model"] == "备用模型"
    assert captured["llm_vision_profile"] == ""

    # 场景二：前端整表单保存，仍把旧的失效视觉角色原样带上来
    captured.clear()
    payload = main.SettingsUpdate(
        llm_active_model="备用模型",
        llm_vision_profile="文本模型",
        llm_models=[
            main.ModelProfileUpdate(
                name="文本模型", base_url="https://text.example/v1", model="chat"
            ),
            main.ModelProfileUpdate(
                name="备用模型", base_url="https://backup.example/v1", model="chat-backup"
            ),
        ],
    )
    assert main.write_settings(payload) == {"ok": True}
    assert captured["llm_vision_profile"] == ""


def test_write_settings_still_rejects_new_explicit_invalid_role(monkeypatch):
    """本次显式把角色改成不具备能力的模型仍应报错。"""
    from fastapi import HTTPException

    from app import main

    settings = _settings_for_put()
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main, "update_runtime_settings", lambda values: settings)
    monkeypatch.setattr(main, "_settings_payload", lambda: {"ok": True})
    payload = main.SettingsUpdate(llm_video_profile="文本模型")
    with pytest.raises(HTTPException) as exc:
        main.write_settings(payload)
    assert exc.value.status_code == 400
    assert "视频读取模型" in str(exc.value.detail)
