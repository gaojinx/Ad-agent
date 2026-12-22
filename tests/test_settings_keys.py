"""AI 配置页 API Key 自动保存与改名保留密钥测试。"""

from types import SimpleNamespace

import pytest

from app import main
from app.config import Settings


def _settings() -> Settings:
    settings = Settings(_env_file=None)
    settings.llm_models = [
        {
            "name": "旧模型",
            "base_url": "https://text.example/v1",
            "model": "chat",
            "api_key": "sk-existing-key",
            "capabilities": ["text"],
        }
    ]
    settings.llm_active_model = "旧模型"
    return settings


def test_write_settings_rename_keeps_saved_api_key(monkeypatch):
    settings = _settings()
    captured: dict = {}
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(
        main, "update_runtime_settings", lambda values: captured.update(values) or settings
    )
    monkeypatch.setattr(main, "_settings_payload", lambda: {"ok": True})

    payload = main.SettingsUpdate(
        llm_models=[
            main.ModelProfileUpdate(
                name="新模型",
                original_name="旧模型",
                base_url="https://text.example/v1",
                model="chat",
                api_key=None,
            )
        ],
        llm_active_model="新模型",
    )
    assert main.write_settings(payload) == {"ok": True}
    merged = {item["name"]: item for item in captured["llm_models"]}
    assert merged["新模型"]["api_key"] == "sk-existing-key"


def test_save_model_api_key_persists_without_plaintext_audit(monkeypatch):
    settings = _settings()
    captured: dict = {}
    reset_called = {"value": False}
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(
        main, "update_runtime_settings", lambda values: captured.update(values) or settings
    )
    monkeypatch.setattr(main.llm_client, "reset", lambda: reset_called.update(value=True))
    request = SimpleNamespace(state=SimpleNamespace())

    result = main.save_model_api_key(
        main.ModelKeyUpdate(name="旧模型", api_key="sk-new-secret"), request
    )
    assert result["ok"] is True
    assert result["api_key_masked"] == "sk-n****cret"
    assert result["configured"] is True
    profiles = {item["name"]: item for item in captured["llm_models"]}
    assert profiles["旧模型"]["api_key"] == "sk-new-secret"
    assert reset_called["value"] is True
    assert "sk-new-secret" not in request.state.audit_detail["summary"]
    assert request.state.audit_detail["model"] == "旧模型"


def test_save_model_api_key_rejects_unknown_profile(monkeypatch):
    from fastapi import HTTPException

    monkeypatch.setattr(main, "get_settings", _settings)
    request = SimpleNamespace(state=SimpleNamespace())
    with pytest.raises(HTTPException) as exc:
        main.save_model_api_key(
            main.ModelKeyUpdate(name="不存在的模型", api_key="sk-new-secret"), request
        )
    assert exc.value.status_code == 404


def test_save_web_search_key_persists_per_provider(monkeypatch):
    settings = _settings()
    settings.web_search_keys = {"bocha": "old-bocha"}
    captured: dict = {}
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(
        main, "update_runtime_settings", lambda values: captured.update(values) or settings
    )
    request = SimpleNamespace(state=SimpleNamespace())

    result = main.save_web_search_api_key(
        main.WebSearchKeyUpdate(provider="doubao", api_key="ark-secret-1234"), request
    )
    assert result["ok"] is True
    assert result["provider"] == "doubao"
    assert result["api_key_masked"] == "ark-****1234"
    assert captured["web_search_keys"] == {
        "bocha": "old-bocha",
        "doubao": "ark-secret-1234",
    }
    assert "ark-secret-1234" not in request.state.audit_detail["summary"]
